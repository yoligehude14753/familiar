#!/usr/bin/env python3
"""Capture reproducible local adapter-boundary checks without importing demo data."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import platform
import subprocess
import sys
import uuid
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
REPO = PACKAGE.parents[3]
CLI = PACKAGE / "scripts" / "story_ops.py"
TEST = REPO / "core" / "tests" / "test_inspiration_b_258.py"
MANIFEST = PACKAGE / "assets" / "manifest.json"


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO).as_posix()
    except ValueError:
        return "external-inputs/" + path.name


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    output = args.out.resolve()
    runs_dir = PACKAGE / "examples" / "demo" / "runs"
    if output.parent != runs_dir.resolve() or output.exists():
        parser.error("--out must be a new JSON file directly under examples/demo/runs/")

    run_id = "b-258-local-" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    started = dt.datetime.now(dt.timezone.utc).isoformat()
    preflight_command = [sys.executable, "-I", str(CLI), "preflight", "--asset-manifest", str(MANIFEST)]
    preflight = subprocess.run(preflight_command, capture_output=True, text=True, check=False, encoding="utf-8", errors="replace")
    test_command = [sys.executable, "-I", str(TEST)]
    tests = subprocess.run(test_command, capture_output=True, text=True, check=False, encoding="utf-8", errors="replace")
    try:
        preflight_report = json.loads(preflight.stdout)
    except json.JSONDecodeError:
        preflight_report = None

    checked_files = [CLI, TEST, MANIFEST]
    evidence = {
        "run_id": run_id,
        "started_at": started,
        "finished_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "runtime": {"python": sys.version, "platform": platform.platform()},
        "input_hashes": [{"path": relative(path), "sha256": digest(path)} for path in checked_files],
        "runs": [
            {"case": "asset-permission-preflight", "command": ["python3", "-I", relative(CLI), "preflight", "--asset-manifest", relative(MANIFEST)],
             "exit_code": preflight.returncode, "status": "passed" if preflight.returncode == 0 and preflight_report and preflight_report["status"] == "blocked_pending_permission" else "failed",
             "observed": preflight_report, "artifacts": []},
            {"case": "adapter-method-boundaries", "command": ["python3", "-I", relative(TEST)],
             "exit_code": tests.returncode, "status": "passed" if tests.returncode == 0 else "failed",
             "output": tests.stdout + tests.stderr, "artifacts": "Temporary method probes were removed by unittest."},
        ],
        "fixture_status": "blocked_pending_permission",
        "authorized_fixture_run": False,
        "generalization_run": False,
        "recording": None,
        "recording_missing_reason": "No licensed story/profile input or same-version Familiar session was available; no demo run was performed or recorded.",
        "familiar_verified": False,
        "publish_state": "blocked",
        "verification_scope": ["Python CLI asset permission preflight", "temporary in-memory adapter boundary tests"],
        "not_verified": ["story generation", "authorized story/audio output", "audio listening", "Familiar integration", "GUI", "scheduler", "Android", "continuous recording"],
    }
    passed = all(case["status"] == "passed" for case in evidence["runs"])
    evidence["cli_checks_passed"] = passed
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"run_id": run_id, "evidence": relative(output), "checks_passed": passed}, ensure_ascii=False))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
