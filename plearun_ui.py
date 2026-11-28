#!/usr/bin/env python3
"""Local web UI for the claim checker. Usage: python plearun_ui.py"""
from __future__ import annotations

import argparse

from plearun.webserver import serve


def main() -> int:
    p = argparse.ArgumentParser(description="Open a localhost UI for the claim checker")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true")
    args = p.parse_args()
    serve(host=args.host, port=args.port, open_browser=not args.no_browser)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
