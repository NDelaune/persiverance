#!/usr/bin/env python3
"""Project Perseverance launcher. No third-party dependencies required."""
from __future__ import annotations

import argparse
import socket
import threading
import webbrowser
from pathlib import Path

from backend.server import ROOT, create_server


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Launch the Project Perseverance workflow studio.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="Port to listen on (default: first free port from 8787)")
    parser.add_argument("--data-dir", default=str(ROOT / "data"), help="Where SQLite data and reports are stored")
    parser.add_argument("--no-open", action="store_true", help="Do not open the browser automatically")
    return parser


def find_free_port(host: str, start: int = 8787, attempts: int = 20) -> int:
    for candidate in range(start, start + attempts):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind((host, candidate))
            except OSError:
                continue
            return candidate
    raise OSError(f"No free port found from {start} to {start + attempts - 1}")


def main() -> None:
    args = build_parser().parse_args()
    data_dir = Path(args.data_dir).expanduser().resolve()
    port = args.port if args.port is not None else find_free_port(args.host)
    try:
        httpd = create_server(args.host, port, ROOT, data_dir)
    except OSError as exc:
        print("")
        print(f"  Could not start Perseverance on {args.host}:{port}")
        print(f"  {exc}")
        print("  Try a different port:  python run.py --port 8788")
        print("")
        raise SystemExit(1)

    host, port = httpd.server_address[:2]
    browser_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    url = f"http://{browser_host}:{port}"
    print("")
    print("  PROJECT PERSEVERANCE  ·  autonomous workflow studio")
    print(f"  Studio:       {url}")
    print(f"  Data folder:  {data_dir}")
    status = httpd.app.llm.status()  # type: ignore[attr-defined]
    if status.get("available"):
        models = status.get("models", [])
        selected = status.get("selected_model") or ""
        if selected:
            print(f"  Local AI:     Ollama online · {selected}")
        else:
            print("  Local AI:     Ollama online · no small model installed (deterministic mode)")
            default_model = status.get("default_model", "qwen2.5:7b")
            print(f"                Pull one with: ollama pull {default_model}")
    else:
        print("  Local AI:     deterministic mode (Ollama offline)")
    print("  Tests:        python -m pytest tests -q -p no:cacheprovider")
    print("  Stop:         Ctrl+C")
    print("")

    if not args.no_open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever(poll_interval=0.4)
    except KeyboardInterrupt:
        print("\n  Stopping Perseverance…")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
