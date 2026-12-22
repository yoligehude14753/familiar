#!/usr/bin/env python3
"""Run package boundary tests and write a non-demo local check receipt."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shlex
import sys
import unittest
from datetime import datetime, timezone


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    package = Path(__file__).resolve().parents[1]
    receipt_path = args.receipt.absolute()
    if receipt_path.is_symlink() or receipt_path.exists():
        parser.error("receipt must be a new non-symlink path")
    if not receipt_path.is_relative_to(package):
        parser.error("receipt must stay inside this skill package")

    suite = unittest.defaultTestLoader.discover(str(package / "tests"))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    receipt = {
        "schema": "rtl-local-check-receipt.v1",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "command": shlex.join([sys.executable, "-I", str(Path(__file__).resolve()),
                               "--receipt", str(receipt_path)]),
        "test_scope": "synthetic algorithm boundary tests only; not a demo fixture, RTL simulation, model evaluation, or Familiar run",
        "tests_run": result.testsRun,
        "failures": len(result.failures),
        "errors": len(result.errors),
        "process_exit_code": 0 if result.wasSuccessful() else 1,
        "familiar_run_id": None,
        "run_id": None,
        "publish_state": "blocked",
        "publishable": False,
    }
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    with receipt_path.open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return receipt["process_exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
