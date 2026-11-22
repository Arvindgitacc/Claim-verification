#!/usr/bin/env python3
"""Check incident-report claims against machine records. Offline only."""
from __future__ import annotations

import sys
from pathlib import Path

from plearun.pipeline import dumps, run


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: python3 plearun_cli.py REPORT RECORDS_DIR", file=sys.stderr)
        return 2
    report = Path(argv[1])
    records = Path(argv[2])
    if not report.is_file():
        print(f"report not found: {report}", file=sys.stderr)
        return 2
    if not records.is_dir():
        print(f"records dir not found: {records}", file=sys.stderr)
        return 2
    try:
        result = run(report, records)
    except Exception as exc:
        print(f"failed: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
