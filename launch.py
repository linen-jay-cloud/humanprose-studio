#!/usr/bin/env python3
"""
Cross-platform launcher for HumanProse Studio (macOS / Windows / Linux).

Starts the local HTTP backend on a free localhost port, optionally launches Ollama if not
running, waits for /api/health, and opens the studio UI in your default web browser.
"""
from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.server import _ensure_ollama_running, serve  # noqa: E402
from core.hardware import detect_hardware, load_config  # noqa: E402


def _find_free_port(preferred: int = 18421) -> int:
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    return 18421


def _wait_and_open(url: str) -> None:
    for _ in range(40):
        try:
            with urllib.request.urlopen(f"{url}/api/health", timeout=0.5) as r:
                if r.status == 200:
                    webbrowser.open(url)
                    return
        except Exception:
            time.sleep(0.2)


def main() -> int:
    ap = argparse.ArgumentParser(description="Launch HumanProse Studio locally")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=0, help="Port to bind (0 = auto free port)")
    ap.add_argument("--no-browser", action="store_true", help="Do not auto-open the web browser")
    args = ap.parse_args()

    hw = detect_hardware()
    cfg = load_config()
    print(f"[HumanProse Studio] Hardware : {hw['os']} ({hw['arch']}) | {hw['accelerator_summary']}")
    print(f"[HumanProse Studio] Tier     : {cfg['tier']} | Model: {cfg['humanizer_model']}")

    if _ensure_ollama_running():
        print("[HumanProse Studio] Ollama   : running")
    else:
        print("[HumanProse Studio] Ollama   : not detected (install from https://ollama.com)")

    port = args.port if args.port > 0 else _find_free_port(18421)
    url = f"http://{args.host}:{port}"
    print(f"[HumanProse Studio] UI URL   : {url}  (Press Ctrl+C to stop)")

    if not args.no_browser:
        threading.Thread(target=_wait_and_open, args=(url,), daemon=True).start()

    serve(host=args.host, port=port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
