#!/usr/bin/env python3
"""Record a package-integrity check; this does not create a Familiar run."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", required=True, type=Path)
    args = parser.parse_args()
    package = Path(__file__).resolve().parents[1]
    receipt = args.receipt.absolute()
    if receipt.exists() or receipt.is_symlink() or not receipt.resolve().is_relative_to(package):
        parser.error("receipt must be a new non-symlink path inside this package")
    required = [package / "skill.yaml", package / "SKILL.md", package / "catalog.json",
                package / "references/work-contract.md", package / "references/acceptance.md",
                package / "references/sources.json", package / "scripts/evaluate.py",
                package / "scripts/check_package.py", package / "tests/test_evaluate.py"]
    missing = [p.relative_to(package).as_posix() for p in required if not p.is_file()]
    source_data = json.loads((package / "references/sources.json").read_text(encoding="utf-8"))
    catalog = json.loads((package / "catalog.json").read_text(encoding="utf-8"))
    test_run = subprocess.run(
        [sys.executable, "-I", "-m", "unittest", "discover", "-s", str(package / "tests"), "-v"],
        cwd=package.parent.parent.parent.parent,
        text=True, capture_output=True, check=False, encoding="utf-8", errors="replace"
    )
    checks = {
        "required_files_present": not missing,
        "source_records_present": bool(source_data.get("method_sources")) and bool(source_data.get("fixture_sources")),
        "isolated_boundary_tests_pass": test_run.returncode == 0,
        "run_disabled": catalog["fixture"] is None,
        "show_disabled": catalog["media"] is None,
        "run_id_null": catalog["evidence"]["run_id"] is None,
        "publish_blocked": catalog["entry"]["publish_state"] == "blocked",
    }
    data = {
        "schema": "a-372-local-package-check.v1",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "check_kind": "package_integrity_and_synthetic_boundary_tests_not_model_evaluation",
        "files": {p.relative_to(package).as_posix(): sha256(p) for p in required if p.is_file()},
        "checks": checks,
        "test_command": [sys.executable, "-I", "-m", "unittest", "discover", "-s", "tests", "-v"],
        "test_exit_code": test_run.returncode,
        "test_output": test_run.stdout + test_run.stderr,
        "missing_files": missing,
        "result": "pass" if all(checks.values()) else "fail",
        "familiar_run_id": None,
        "is_familiar_run": False,
        "publish_state": "blocked",
    }
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"receipt": str(receipt), "result": data["result"],
                      "familiar_run_id": None, "publish_state": "blocked"}, ensure_ascii=False))
    return 0 if data["result"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
