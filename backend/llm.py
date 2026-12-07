"""Small Ollama client. Perseverance works fully offline without it."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any


DEFAULT_MODEL = "qwen2.5:7b"
LEGACY_AUTO_MODELS = {"", "auto", "default", "llama3.2"}


class OllamaClient:
    def __init__(self, base_url: str = "http://127.0.0.1:11434", default_model: str = DEFAULT_MODEL) -> None:
        self.base_url = base_url.rstrip("/")
        self.default_model = default_model
        self._status: dict[str, Any] = {"available": False, "models": [], "checked_at": 0.0}

    def status(self, force: bool = False) -> dict[str, Any]:
        now = time.time()
        if not force and now - float(self._status.get("checked_at", 0)) < 12:
            return {**self._status, "cached": True}
        result: dict[str, Any] = {
            "available": False,
            "models": [],
            "default_model": self.default_model,
            "base_url": self.base_url,
            "checked_at": now,
            "cached": False,
        }
        try:
            request = urllib.request.Request(self.base_url + "/api/tags", headers={"Accept": "application/json"})
            with urllib.request.urlopen(request, timeout=1.6) as response:
                payload = json.loads(response.read().decode("utf-8"))
            details = [
                {"name": item.get("name", ""), "size": item.get("size", 0)}
                for item in payload.get("models", [])
                if item.get("name")
            ]
            models = [item["name"] for item in details]
            result["available"] = True
            result["models"] = models
            result["model_details"] = details
            small_markers = ("qwen2.5:7b", "qwen2.5:3b", "llama3.2", "llama3.1:8b", "mistral", "phi3", "phi4", "gemma2:2b")
            suggested = next((m for m in models if any(marker in m for marker in small_markers)), None)
            result["suggested_model"] = suggested or ""
            result["selected_model"] = self.default_model if self.default_model in models else (suggested or "")
            result["ready"] = bool(result["selected_model"])
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
            result["error"] = str(exc)[:240]
        self._status = result
        return result

    def choose_model(self, requested: str | None = None) -> str:
        """Resolve a node's model choice. A blank or legacy default means auto."""
        status = self.status()
        models = status.get("models", [])
        requested = str(requested or "").strip()
        if requested and requested not in LEGACY_AUTO_MODELS:
            if requested in models:
                return requested
            for model in models:
                if model.split(":")[0] == requested.split(":")[0]:
                    return model
            return requested
        if self.default_model in models:
            return self.default_model
        suggestion = status.get("suggested_model")
        if suggestion:
            return str(suggestion)
        return self.default_model

    def generate(self, prompt: str, system: str = "", model: str | None = None, temperature: float = 0.2, timeout: int = 60, json_mode: bool = False) -> dict[str, Any]:
        status = self.status()
        if not status.get("available"):
            return {"ok": False, "error": "Ollama is not running", "fallback": True}
        chosen = self.choose_model(model)
        if chosen not in status.get("models", []):
            return {
                "ok": False,
                "error": f"Local model {chosen!r} is not installed. Pull it with: ollama pull {chosen}",
                "model": chosen,
                "fallback": True,
            }
        payload_body: dict[str, Any] = {
            "model": chosen,
            "prompt": prompt,
            "system": system,
            "stream": False,
            "keep_alive": "10m",
            "options": {
                "temperature": max(0.0, min(2.0, float(temperature or 0.2))),
                "num_ctx": 8192,
            },
        }
        if json_mode:
            payload_body["format"] = "json"
        body = json.dumps(payload_body).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + "/api/generate",
            data=body,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
            text = (payload.get("response") or "").strip()
            if not text:
                return {"ok": False, "error": "The local model returned an empty response", "fallback": True}
            return {"ok": True, "text": text, "model": chosen, "provider": "ollama", "fallback": False}
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
            return {"ok": False, "error": str(exc)[:300], "model": chosen, "fallback": True}
