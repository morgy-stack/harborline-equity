"""Harborline Equity: entrypoint for the make.fun grading sandbox (Python 3.13, stdlib only, offline).

Nothing trades here. The sandbox has no network and no keys; the live bot (bot/harborline.py) runs on the
entrant's own machine. This program only proves the bind-by-receipt file is present and sound, then hands the
grader an identical copy:

    $MAKEFUN_BOT_DIR/PREDICTED.json  ->  $MAKEFUN_OUTPUT_DIR/PREDICTED.json   (byte for byte)

Exit status is 0 on success and 1 if the file is missing, is not a JSON object, or lacks handle/order/receipt.
"""

import json
import os
import sys
from pathlib import Path

NEEDED_KEYS = ("handle", "order", "receipt")


def fail(message: str) -> int:
    print(f"harborline: {message}", file=sys.stderr)
    return 1


def run() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR") or "/bot")
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR") or "/output")
    source = bot_dir / "PREDICTED.json"

    try:
        payload = source.read_bytes()
    except OSError as err:
        return fail(f"could not read {source}: {err}")

    try:
        parsed = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        return fail(f"{source} is not valid JSON: {err}")

    if not isinstance(parsed, dict):
        return fail(f"{source} must hold a JSON object")
    absent = [key for key in NEEDED_KEYS if key not in parsed]
    if absent:
        return fail(f"{source} is missing: {', '.join(absent)}")

    # The receipt signs the order exactly as committed, so the copy must not be re-serialised.
    target = output_dir / "PREDICTED.json"
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        if target.read_bytes() != payload:
            return fail(f"copy at {target} does not match the source")
    except OSError as err:
        return fail(f"could not write {target}: {err}")

    print(f"harborline: copied PREDICTED.json for @{parsed['handle']} to {target} ({len(payload)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(run())
