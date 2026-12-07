"""Stdlib HTTP server for Project Perseverance."""
from __future__ import annotations

import errno
import json
import mimetypes
import os
import threading
import time
import traceback
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from scripts.expense_csv import review_csv

from . import __version__
from .audit import audit_workflow
from .engine import RunControl, WorkflowEngine
from .expense_compare import compare_reports
from .llm import OllamaClient
from .security import validate_workflow
from .replay import ReplayService
from .store import Store
from .templates import BUILDERS, TEMPLATE_META, architect_workflow, catalog, instantiate


ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = ROOT / "frontend"
DATA_DIR = ROOT / "data"
MAX_BODY = 4 * 1024 * 1024
MAX_EXPENSE_CSV_BYTES = 256 * 1024


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class RunManager:
    """Owns background run threads and their cancellation/approval controls."""

    def __init__(self, store: Store, llm: OllamaClient, data_dir: Path) -> None:
        self.store = store
        self.llm = llm
        self.data_dir = data_dir
        self.lock = threading.Lock()
        self.controls: dict[str, RunControl] = {}
        self.workers: dict[str, threading.Thread] = {}
        self.closing = False
        self.approval_timers: dict[str, threading.Timer] = {}

    def restore_approvals(self) -> None:
        self.store.recover_approval_checkpoints()
        with self.lock:
            for run_id in self.store.waiting_approval_runs():
                self._dispatch_approval_locked(run_id)

    def start(self, workflow: dict[str, Any], objective: str = "") -> dict[str, Any]:
        workflow = validate_workflow(workflow, require_trigger=True)
        objective = WorkflowEngine.run_objective(workflow, objective)
        with self.lock:
            if self.closing:
                raise RuntimeError("Studio is shutting down")
            run = self.store.create_run(workflow["id"], workflow["name"], objective, workflow=workflow)
            self._spawn_locked(run["id"], workflow, objective)
        return run

    def _spawn_locked(self, run_id: str, workflow: dict[str, Any], objective: str,
                      checkpoint: dict[str, Any] | None = None, approval: dict[str, Any] | None = None) -> None:
        control = RunControl()
        self.controls[run_id] = control
        thread = threading.Thread(
            target=self._worker,
            args=(run_id, workflow, objective, control, checkpoint, approval),
            name=f"run-{run_id}",
            daemon=True,
        )
        self.workers[run_id] = thread
        try:
            thread.start()
        except BaseException:
            self.workers.pop(run_id, None)
            self.controls.pop(run_id, None)
            raise

    def stop(self) -> list[threading.Thread]:
        with self.lock:
            self.closing = True
            for run_id in list(self.approval_timers):
                self._clear_timer_locked(run_id)
            return list(self.workers.values())

    def _clear_timer_locked(self, run_id: str) -> None:
        timer = self.approval_timers.pop(run_id, None)
        if timer is not None:
            timer.cancel()

    def _dispatch_approval_locked(self, run_id: str) -> None:
        self._clear_timer_locked(run_id)
        if self.closing or run_id in self.controls:
            # The pausing worker's finally block checks again before releasing its control.
            return
        claim = self.store.claim_approval(run_id, time.time())
        if claim is not None:
            checkpoint, approval = claim
            self._spawn_locked(run_id, checkpoint["workflow"], checkpoint["objective"], checkpoint, approval)
            return
        deadline = self.store.approval_deadline(run_id)
        if deadline is not None:
            timer = threading.Timer(max(0.01, deadline - time.time()), self._wake_approval, args=(run_id,))
            timer.daemon = True
            self.approval_timers[run_id] = timer
            timer.start()

    def _wake_approval(self, run_id: str) -> None:
        with self.lock:
            self._dispatch_approval_locked(run_id)

    def _worker(self, run_id: str, workflow: dict[str, Any], objective: str, control: RunControl,
                checkpoint: dict[str, Any] | None = None, approval: dict[str, Any] | None = None) -> None:
        try:
            engine = WorkflowEngine(self.store, self.llm, self.data_dir, control)
            engine.execute(run_id, workflow, objective, checkpoint=checkpoint, approval=approval)
        except Exception as exc:
            trace = traceback.format_exc(limit=5)
            try:
                self.store.add_event(run_id, "run_failed", f"Run worker crashed: {exc}", data={"trace": trace[-2500:]})
                self.store.update_run(
                    run_id,
                    status="failed",
                    finished_at=datetime.now(timezone.utc).isoformat(),
                    error=str(exc),
                )
            except Exception:
                pass
        finally:
            with self.lock:
                # A newer parked approval has state 'waiting', so cleanup can't remove it.
                if checkpoint is not None:
                    self.store.clear_claimed_approval(run_id)
                if control.cancel_event.is_set():
                    self._cancel_parked_locked(run_id)
                self.controls.pop(run_id, None)
                self.workers.pop(run_id, None)
                self._dispatch_approval_locked(run_id)

    def _cancel_parked_locked(self, run_id: str) -> bool:
        if not self.store.cancel_waiting_approval(run_id):
            return False
        self._clear_timer_locked(run_id)
        self.store.add_event(run_id, "run_cancelled", "Run cancelled by user")
        return True

    def cancel(self, run_id: str) -> bool:
        with self.lock:
            if self._cancel_parked_locked(run_id):
                return True
            control = self.controls.get(run_id)
            if not control:
                return False
            control.cancel()
            return True

    def resolve_approval(self, approval: dict[str, Any], decision: str, note: str = "") -> dict[str, Any] | None:
        with self.lock:
            updated = self.store.record_approval_decision(str(approval["id"]), decision, note, time.time())
            self._dispatch_approval_locked(str(approval["run_id"]))
            return updated

    def active_count(self) -> int:
        with self.lock:
            return len(self.controls) + len(self.approval_timers)


class ServerApp:
    def __init__(self, root: Path = ROOT, data_dir: Path = DATA_DIR) -> None:
        self.root = root
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.static_dir = root / "frontend"
        self.store = Store(data_dir / "perseverance.db")
        self.llm = OllamaClient(
            base_url=os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434"),
            default_model=os.environ.get("OLLAMA_MODEL", "qwen2.5:7b"),
        )
        self.started_at = time.time()
        self.replays = ReplayService(self.store)
        self.runs = RunManager(self.store, self.llm, data_dir)

    def health(self) -> dict[str, Any]:
        return {
            "ok": True,
            "version": __version__,
            "uptime_seconds": round(time.time() - self.started_at, 1),
            "ollama": self.llm.status(),
            "stats": self.store.stats(),
            "active_runs": self.runs.active_count(),
        }

    def list_recent_approvals(self, status: str = "pending", limit: int = 20) -> list[dict[str, Any]]:
        with self.store.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM approvals WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                (status, max(1, min(100, limit))),
            ).fetchall()
        return [dict(row) for row in rows]


class Handler(BaseHTTPRequestHandler):
    server_version = "Perseverance/1.0"
    protocol_version = "HTTP/1.1"
    timeout = 5  # Prevent idle keep-alive clients from blocking shutdown indefinitely.

    @property
    def app(self) -> ServerApp:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        print(f"[{self.log_date_time_string()}] {self.address_string()} {fmt % args}")

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Allow", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _dispatch(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        try:
            if path == "/api" or path.startswith("/api/"):
                self._api(method, path, query)
            elif method == "GET":
                self._static(path)
            else:
                raise ApiError(405, "Method not allowed")
        except ApiError as exc:
            self._send_json({"error": exc.message}, status=exc.status)
        except BrokenPipeError:
            return
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"error": f"Internal server error: {exc}"}, status=500)

    def _api(self, method: str, path: str, query: dict[str, list[str]]) -> None:
        parts = [part for part in path.split("/") if part]
        if len(parts) < 2:
            raise ApiError(404, "Unknown API route")
        resource = parts[1]
        if method == "GET":
            self._api_get(resource, parts, query)
        elif method == "POST":
            self._api_post(resource, parts, query)
        elif method == "PUT":
            self._api_put(resource, parts, query)
        elif method == "DELETE":
            self._api_delete(resource, parts, query)
        else:
            raise ApiError(405, "Method not allowed")

    def _api_get(self, resource: str, parts: list[str], query: dict[str, list[str]]) -> None:
        if resource == "workflows" and len(parts) == 4 and parts[3] in {"fixtures", "evaluations"}:
            key = parts[3]
            operation = self.app.replays.list_fixtures if key == "fixtures" else self.app.replays.list_evaluations
            self._send_json({key: self._replay_call(operation, parts[2])})
            return
        if resource == "expenses" and parts[2:] == ["sample"]:
            examples = self.app.root / "examples"
            self._send_json({
                "current_csv": (examples / "sample-expenses.csv").read_text(encoding="utf-8"),
                "previous_csv": (examples / "sample-expenses-previous.csv").read_text(encoding="utf-8"),
            })
            return
        if resource == "health" and len(parts) == 2:
            self._send_json(self.app.health())
            return
        if resource == "catalog" and len(parts) == 2:
            data = catalog()
            data["version"] = __version__
            self._send_json(data)
            return
        if resource == "templates" and len(parts) == 2:
            self._send_json({"templates": TEMPLATE_META})
            return
        if resource == "system" and len(parts) == 2:
            self._send_json({
                "version": __version__,
                "ollama": self.app.llm.status(),
                "stats": self.app.store.stats(),
                "active_runs": self.app.runs.active_count(),
                "data_dir": str(self.app.data_dir),
                "node_types": len(catalog().get("nodeTypes", [])),
                "templates": len(TEMPLATE_META),
            })
            return
        if resource == "workflows":
            if len(parts) == 2:
                self._send_json({"workflows": self.app.store.list_workflows()})
                return
            workflow = self.app.store.get_workflow(parts[2])
            if not workflow:
                raise ApiError(404, "Workflow not found")
            if len(parts) == 4 and parts[3] == "runs":
                self._send_json({"runs": self.app.store.list_runs(parts[2], limit=self._int_query(query, "limit", 30))})
                return
            if len(parts) == 4 and parts[3] == "versions":
                self._send_json({
                    "workflow_id": parts[2],
                    "versions": self.app.store.list_workflow_versions(parts[2], limit=self._int_query(query, "limit", 30)),
                })
                return
            if len(parts) == 4 and parts[3] == "audit":
                self._send_json({"audit": audit_workflow(workflow), "workflow": workflow})
                return
            self._send_json({"workflow": workflow})
            return
        if resource == "runs":
            if len(parts) == 2:
                workflow_id = self._query(query, "workflow_id") or None
                self._send_json({"runs": self.app.store.list_runs(workflow_id, limit=self._int_query(query, "limit", 30))})
                return
            run = self.app.store.get_run(parts[2], after_seq=self._int_query(query, "after", 0))
            if not run:
                raise ApiError(404, "Run not found")
            if len(parts) == 4 and parts[3] == "events":
                self._send_json({"run_id": run["id"], "status": run["status"], "events": run["events"]})
                return
            self._send_json({"run": run})
            return
        if resource == "approvals":
            if len(parts) == 2:
                status = self._query(query, "status") or "pending"
                self._send_json({"approvals": self.app.list_recent_approvals(status, self._int_query(query, "limit", 20))})
                return
            approval = self.app.store.get_approval(parts[2])
            if not approval:
                raise ApiError(404, "Approval not found")
            self._send_json({"approval": approval})
            return
        if resource == "memories":
            search = self._query(query, "q")
            scope = self._query(query, "scope") or None
            limit = self._int_query(query, "limit", 40)
            memories = self.app.store.search_memories(search, scope=scope, limit=limit) if search else self.app.store.list_memories(scope=scope, limit=limit)
            self._send_json({"memories": memories})
            return
        raise ApiError(404, "Unknown API route")

    @staticmethod
    def _query(query: dict[str, list[str]], key: str) -> str:
        values = query.get(key) or []
        return values[0] if values else ""

    def _int_query(self, query: dict[str, list[str]], key: str, default: int) -> int:
        try:
            return int(self._query(query, key) or default)
        except (TypeError, ValueError):
            return default

    def _api_post(self, resource: str, parts: list[str], query: dict[str, list[str]]) -> None:
        if resource == "workflows" and len(parts) == 4 and parts[3] == "fixtures":
            if self.headers.get_content_type() != "application/json":
                raise ApiError(415, "Saving a fixture requires application/json")
            fixture = self._replay_call(self.app.replays.save_fixture, parts[2], self._body())
            self._send_json({"fixture": fixture}, status=201)
            return
        if len(parts) == 4 and (resource, parts[3]) in {("fixtures", "run"), ("runs", "replay")}:
            if self.headers.get_content_type() != "application/json":
                raise ApiError(415, "Evaluating a fixture or replay requires application/json")
            self._body()  # Validate size and JSON; settings come from the saved snapshot.
            operation = self.app.replays.run_fixture if resource == "fixtures" else self.app.replays.replay_run
            evaluation = self._replay_call(operation, parts[2])
            self._send_json({"evaluation": evaluation}, status=201)
            return
        if resource == "expenses" and parts[2:] == ["review"]:
            if self.headers.get_content_type() != "application/json":
                raise ApiError(415, "Expense review requires application/json")
            self._send_json(self._expense_review(self._body()))
            return
        body = self._body()
        if resource == "workflows" and len(parts) == 3 and parts[2] == "import":
            candidate = body.get("workflow") if isinstance(body.get("workflow"), dict) else body
            if not isinstance(candidate, dict) or not isinstance(candidate.get("nodes"), list) or not isinstance(candidate.get("edges"), list):
                raise ApiError(400, "Import needs a workflow object with nodes and edges")
            copy = json.loads(json.dumps(candidate))
            copy.pop("id", None)
            copy.pop("created_at", None)
            copy.pop("updated_at", None)
            copy["name"] = str(body.get("name") or copy.get("name") or "Imported workflow").strip()[:120]
            try:
                created = self.app.store.create_workflow(copy)
            except ValueError as exc:
                raise ApiError(400, f"Could not import workflow: {exc}")
            self._send_json({"workflow": created}, status=201)
            return
        if resource == "workflows" and len(parts) == 2:
            template_id = str(body.get("template_id") or body.get("template") or "blank")
            try:
                workflow = instantiate(template_id)
            except KeyError:
                raise ApiError(400, f"Unknown template: {template_id}")
            name = str(body.get("name") or "").strip()
            if name:
                workflow["name"] = name[:120]
            objective = str(body.get("objective") or "").strip()
            if objective:
                self._apply_objective(workflow, objective)
            created = self.app.store.create_workflow(workflow)
            self._send_json({"workflow": created}, status=201)
            return
        if resource == "workflows" and len(parts) == 4 and parts[3] == "duplicate":
            source = self.app.store.get_workflow(parts[2])
            if not source:
                raise ApiError(404, "Workflow not found")
            copy = json.loads(json.dumps(source))
            copy["name"] = f"{source["name"]} (copy)"[:120]
            copy.pop("id", None)
            created = self.app.store.create_workflow(copy)
            self._send_json({"workflow": created}, status=201)
            return
        if resource == "workflows" and len(parts) == 4 and parts[3] == "checkpoint":
            workflow = self.app.store.get_workflow(parts[2])
            if not workflow:
                raise ApiError(404, "Workflow not found")
            try:
                saved = self.app.store.update_workflow(parts[2], workflow, checkpoint=True, reason="checkpoint")
            except ValueError as exc:
                raise ApiError(400, str(exc))
            if not saved:
                raise ApiError(404, "Workflow not found")
            versions = self.app.store.list_workflow_versions(parts[2])
            self._send_json({"workflow": saved, "versions": versions}, status=201)
            return
        if resource == "workflows" and len(parts) == 6 and parts[3] == "versions" and parts[5] == "restore":
            try:
                version = int(parts[4])
            except (TypeError, ValueError):
                raise ApiError(400, "Version must be an integer")
            try:
                restored = self.app.store.restore_workflow_version(parts[2], version)
            except ValueError as exc:
                raise ApiError(400, f"Could not restore version: {exc}")
            if not restored:
                raise ApiError(404, "Version not found")
            self._send_json({"workflow": restored, "restored_version": version})
            return
        if resource == "workflows" and len(parts) == 4 and parts[3] == "run":
            workflow = self.app.store.get_workflow(parts[2])
            if not workflow:
                raise ApiError(404, "Workflow not found")
            objective = str(body.get("objective") or "").strip()[:1000]
            try:
                run = self.app.runs.start(workflow, objective)
            except ValueError as exc:
                raise ApiError(400, f"Workflow cannot run: {exc}")
            self._send_json({"run": run}, status=202)
            return
        if resource == "runs" and len(parts) == 4 and parts[3] == "cancel":
            run = self.app.store.get_run(parts[2], include_events=False)
            if not run:
                raise ApiError(404, "Run not found")
            if run["status"] in {"completed", "completed_with_errors", "failed", "cancelled"}:
                raise ApiError(409, f"Run is already {run["status"]}")
            cancelled = self.app.runs.cancel(parts[2])
            if not cancelled:
                raise ApiError(409, "Run is no longer active")
            self._send_json({"ok": True, "cancelled": True})
            return
        if resource == "approvals" and len(parts) == 4 and parts[3] == "decide":
            approval = self.app.store.get_approval(parts[2])
            if not approval:
                raise ApiError(404, "Approval not found")
            if approval["status"] != "pending":
                raise ApiError(409, f"Approval is already {approval["status"]}")
            decision = str(body.get("decision") or "").strip().lower()
            if decision not in {"approved", "rejected"}:
                raise ApiError(400, "decision must be approved or rejected")
            note = str(body.get("note") or "").strip()[:1000]
            updated = self.app.runs.resolve_approval(approval, decision, note)
            if not updated:
                raise ApiError(409, "Approval already decided, cancelled, or expired")
            self._send_json({"approval": updated, "decision": decision})
            return
        if resource == "memories" and len(parts) == 2:
            title = str(body.get("title") or "").strip()
            content = str(body.get("content") or "").strip()
            if not content:
                raise ApiError(400, "content is required")
            memory = self.app.store.add_memory(
                title=title or "Untitled memory",
                content=content,
                scope=str(body.get("scope") or "business"),
                tags=body.get("tags") if isinstance(body.get("tags"), list) else [],
                metadata={"source": "manual"},
            )
            self._send_json({"memory": memory}, status=201)
            return
        if resource == "architect" and len(parts) == 2:
            objective = str(body.get("objective") or "").strip()
            if len(objective) < 12:
                raise ApiError(400, "Describe the business objective in at least 12 characters")
            industry = str(body.get("industry") or "General business").strip()[:80]
            try:
                workflow = architect_workflow(objective, industry)
            except Exception as exc:
                raise ApiError(400, f"Could not build a workflow: {exc}")
            name = str(body.get("name") or workflow["name"]).strip()
            if name:
                workflow["name"] = name[:120]
            created = self.app.store.create_workflow(workflow)
            self._send_json({"workflow": created, "explanation": workflow.get("description", "")}, status=201)
            return
        raise ApiError(404, "Unknown API route")

    def _api_put(self, resource: str, parts: list[str], query: dict[str, list[str]]) -> None:
        body = self._body()
        if resource == "workflows" and len(parts) == 3:
            workflow = body.get("workflow") if isinstance(body.get("workflow"), dict) else body
            if not isinstance(workflow, dict) or "nodes" not in workflow or "edges" not in workflow:
                raise ApiError(400, "A workflow with nodes and edges is required")
            workflow = dict(workflow)
            workflow["id"] = parts[2]
            checkpoint = bool(body.get("checkpoint"))
            reason = str(body.get("reason") or ("checkpoint" if checkpoint else "autosave"))[:40]
            try:
                updated = self.app.store.update_workflow(parts[2], workflow, checkpoint=checkpoint, reason=reason)
            except ValueError as exc:
                raise ApiError(400, str(exc))
            if not updated:
                raise ApiError(404, "Workflow not found")
            self._send_json({"workflow": updated})
            return
        raise ApiError(404, "Unknown API route")

    def _api_delete(self, resource: str, parts: list[str], query: dict[str, list[str]]) -> None:
        if resource == "workflows" and len(parts) == 3:
            if not self.app.store.delete_workflow(parts[2]):
                raise ApiError(404, "Workflow not found")
            self._send_json({"ok": True})
            return
        if resource == "memories" and len(parts) == 3:
            if not self.app.store.delete_memory(parts[2]):
                raise ApiError(404, "Memory not found")
            self._send_json({"ok": True})
            return
        raise ApiError(404, "Unknown API route")

    @staticmethod
    def _replay_call(operation: Any, *args: Any) -> Any:
        try:
            return operation(*args)
        except KeyError as exc:
            raise ApiError(404, str(exc.args[0])) from exc
        except ValueError as exc:
            raise ApiError(400, str(exc)) from exc

    @staticmethod
    def _expense_review(body: dict[str, Any]) -> dict[str, Any]:
        def checked_csv(key: str, *, optional: bool = False) -> str | None:
            value = body.get(key)
            if value is None and optional:
                return None
            if not isinstance(value, str) or not value.strip():
                raise ApiError(400, f"{key} must be a nonempty CSV string")
            try:
                length = len(value.encode("utf-8"))
            except UnicodeEncodeError as exc:
                raise ApiError(400, f"{key} must contain valid Unicode") from exc
            if length > MAX_EXPENSE_CSV_BYTES:
                raise ApiError(413, f"{key} cannot exceed 256 KiB")
            return value

        current_csv = checked_csv("current_csv")
        previous_csv = checked_csv("previous_csv", optional=True)
        choices = body.get("choices", {})
        if not isinstance(choices, dict) or choices.keys() - {"current", "previous"}:
            raise ApiError(400, "choices must specify current and/or previous review selections")
        if any(not isinstance(value, dict) for value in choices.values()):
            raise ApiError(400, "Review selections must map transaction IDs to CSV line numbers")
        if previous_csv is None and choices.get("previous"):
            raise ApiError(400, "Previous review selections require a previous CSV")
        assert current_csv is not None

        def review(csv_text: str, key: str) -> dict[str, Any]:
            try:
                return review_csv(csv_text, choices.get(key))
            except ValueError as exc:
                raise ApiError(400, f"{key.capitalize()} CSV: {exc}") from exc

        current = review(current_csv, "current")
        previous = review(previous_csv, "previous") if previous_csv is not None else None
        if current["status"] != "ready" or (previous is not None and previous["status"] != "ready"):
            # No period totals are published until all conflicting IDs are reviewed.
            current["report"] = None
            if previous is not None:
                previous["report"] = None
            return {"status": "needs_review", "current": current, "previous": previous, "comparison": None}

        comparison = compare_reports(current["report"], previous["report"]) if previous is not None else None
        return {"status": "ready", "current": current, "previous": previous, "comparison": comparison}

    def _apply_objective(self, workflow: dict[str, Any], objective: str) -> None:
        for node in workflow.get("nodes", []):
            if node.get("type") == "trigger":
                node.setdefault("config", {})["objective"] = objective[:1000]
        workflow["description"] = objective[:240]

    def _body(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            raise ApiError(400, "Invalid Content-Length")
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise ApiError(413, "Request body is too large")
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError(400, "Request body must be valid JSON")
        if not isinstance(payload, dict):
            raise ApiError(400, "Request body must be a JSON object")
        return payload

    def _static(self, path: str) -> None:
        relative = unquote(path).lstrip("/")
        if not relative:
            relative = "index.html"
        if relative.endswith("/"):
            relative += "index.html"
        if relative == "favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        root = self.app.static_dir.resolve()
        candidate = (root / relative).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            raise ApiError(404, "Not found")
        if candidate.is_dir():
            candidate = candidate / "index.html"
        if not candidate.is_file():
            raise ApiError(404, "Not found")
        content_type = mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"
        if candidate.suffix == ".js":
            content_type = "text/javascript; charset=utf-8"
        elif candidate.suffix == ".css":
            content_type = "text/css; charset=utf-8"
        elif candidate.suffix == ".html":
            content_type = "text/html; charset=utf-8"
        elif content_type.startswith("text/") or content_type in {"application/json", "image/svg+xml"}:
            content_type += "; charset=utf-8"
        self._send_bytes(candidate.read_bytes(), content_type, cache="no-cache")

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self._send_bytes(body, "application/json; charset=utf-8", status=status, cache="no-store")

    def _send_bytes(self, body: bytes, content_type: str, status: int = 200, cache: str = "no-store") -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            return


def _lock_data_dir(data_dir: Path):
    data_dir.mkdir(parents=True, exist_ok=True)
    # Keep the inode stable across starts. Closing releases the OS lock; never unlink it.
    handle = (data_dir / ".perseverance.lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        if exc.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
            raise OSError(f"Another studio is already using this data folder: {data_dir}") from exc
        raise
    return handle


class PerseveranceHTTPServer(ThreadingHTTPServer):
    # Join bounded-time HTTP handlers so the lock is not released during a request mutation.
    daemon_threads = False
    allow_reuse_address = True
    data_lock = None

    def server_close(self) -> None:
        super().server_close()
        handle = self.data_lock
        if handle is None:
            return
        self.data_lock = None
        app = getattr(self, "app", None)
        workers = app.runs.stop() if app is not None else []
        if not workers:
            handle.close()
            return

        def release_after_workers() -> None:
            try:
                for worker in workers:
                    worker.join()
            finally:
                handle.close()

        # Do not stall Ctrl+C on a model call. The process retains its lock while any
        # worker can still write; the kernel also releases it on process exit.
        threading.Thread(target=release_after_workers, daemon=True).start()


def create_server(
    host: str = "127.0.0.1",
    port: int = 8787,
    root: Path = ROOT,
    data_dir: Path = DATA_DIR,
) -> PerseveranceHTTPServer:
    data_dir = data_dir.expanduser().resolve()
    handle = _lock_data_dir(data_dir)
    try:
        httpd = PerseveranceHTTPServer((host, port), Handler)
    except BaseException:
        handle.close()
        raise
    httpd.data_lock = handle
    try:
        httpd.app = ServerApp(root=root, data_dir=data_dir)  # type: ignore[attr-defined]
        httpd.app.runs.restore_approvals()  # type: ignore[attr-defined]
    except BaseException:
        httpd.server_close()
        raise
    return httpd


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Project Perseverance local workflow engine")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--data-dir", default=str(DATA_DIR))
    args = parser.parse_args()
    data_dir = Path(args.data_dir).resolve()
    httpd = create_server(args.host, args.port, ROOT, data_dir)
    address, port = httpd.server_address[:2]
    print("")
    print("  PROJECT PERSEVERANCE  ·  autonomous workflow studio")
    print(f"  Local studio:  http://{address}:{port}")
    print(f"  Data folder:   {data_dir}")
    ollama = httpd.app.llm.status()  # type: ignore[attr-defined]
    if ollama.get("available"):
        print(f"  Local AI:      Ollama online · {len(ollama.get("models", []))} model(s)")
    else:
        print("  Local AI:      deterministic mode (Ollama offline)")
    print("  Press Ctrl+C to stop.")
    print("")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Perseverance.")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
