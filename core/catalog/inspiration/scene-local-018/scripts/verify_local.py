#!/usr/bin/env python3
# Check a local historical import without retaining its report or raw metrics.
# Run: python3 -I verify_local.py --status <status.json> --evidence-root <root> --receipt <path>
# Requires Python 3.11+ and the gradebook.py sibling script.
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from datetime import datetime, timezone


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", type=Path, required=True)
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    package = Path(__file__).resolve().parent.parent
    checker = Path(__file__).resolve().with_name("gradebook.py")
    receipt_path = args.receipt.absolute()
    if receipt_path.is_symlink() or receipt_path.resolve() in {checker.resolve(), args.status.resolve()}:
        parser.error("receipt must be a new non-symlink package-local path")
    if not receipt_path.resolve().is_relative_to(package):
        parser.error("receipt must stay inside this package")
    if receipt_path.exists():
        parser.error("receipt already exists; use a fresh receipt path")
    with tempfile.TemporaryDirectory(prefix="gradebook-check-", dir=package / "checks") as temp:
        out = Path(temp) / "report.json"
        proc = subprocess.run([
            sys.executable, "-I", str(checker), "--status", str(args.status),
            "--evidence-root", str(args.evidence_root), "--output", str(out)
        ], text=True, capture_output=True, check=False, encoding="utf-8", errors="replace")
        summary = None
        if out.is_file():
            report = json.loads(out.read_text(encoding="utf-8"))
            issue_codes = {}
            row_states = {}
            for row in report.get("benchmarks", []):
                row_states[row.get("validation", "missing")] = row_states.get(row.get("validation", "missing"), 0) + 1
                for item in row.get("issues", []):
                    code = item.get("code", "unknown")
                    issue_codes[code] = issue_codes.get(code, 0) + 1
            summary = {"benchmark_count": len(report.get("benchmarks", [])),
                       "row_validation_counts": row_states, "issue_code_counts": issue_codes,
                       "run_id": report.get("run_id"), "publish_state": report.get("publish_state"),
                       "execution_kind": report.get("execution_kind")}
    receipt = {
        "schema": "gradebook-local-check-receipt.v1",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "check": "historical native JSON import; no model call and no evaluator execution",
        "input_sha256": sha256(args.status),
        "checker_sha256": sha256(checker),
        "process_exit_code": proc.returncode,
        "expected_blocked_import_exit": proc.returncode == 2,
        "report_created": summary is not None,
        "report_summary_without_metrics": summary,
        "stderr_category": "empty" if not proc.stderr.strip() else "reported",
        "receipt_is_familiar_run": False
    }
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"receipt": str(receipt_path), "report_created": summary is not None,
                      "exit_code": proc.returncode, "run_id": None,
                      "publish_state": "blocked"}, ensure_ascii=False))
    return 0 if summary is not None and proc.returncode == 2 else 1


if __name__ == "__main__":
    raise SystemExit(main())
