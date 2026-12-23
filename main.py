"""Grading-sandbox entrypoint for Harborline Equity (predicted-stocks-week-01, Python 3.13).

The sandbox runs offline with no secrets, so this program does one thing: it checks that PREDICTED.json
(the bind-by-receipt file at the repository root) is well-formed and hands a copy to /output. The live
trading happens on the entrant's machine through bot/harborline.py.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REQUIRED = ("handle", "order", "receipt")


def main() -> int:
    repo = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    out_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    src = repo / "PREDICTED.json"
    try:
        raw = src.read_bytes()
        doc = json.loads(raw)
    except (OSError, ValueError) as exc:
        print(f"cannot read {src}: {exc}", file=sys.stderr)
        return 1
    missing = [k for k in REQUIRED if k not in doc]
    if missing:
        print(f"PREDICTED.json lacks {', '.join(missing)}", file=sys.stderr)
        return 1
    out_dir.mkdir(parents=True, exist_ok=True)
    # copy the exact bytes: the receipt's body hash is checked against the order as committed
    (out_dir / "PREDICTED.json").write_bytes(raw)
    print(f"PREDICTED.json for @{doc['handle']} copied to {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
