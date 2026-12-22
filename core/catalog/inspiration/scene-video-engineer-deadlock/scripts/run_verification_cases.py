#!/usr/bin/env python3
# Run actual compiled verification cases and preserve process results without inferring deadlock.
# Run: python3 run_verification_cases.py --image model.vvp --cases cases.json --timeout 30
# Requires vvp and case rows [{"id":"project-case","plusargs":["+project_defined=value"]}].
import argparse
import json
import math
import shutil
import subprocess
from pathlib import Path


def main():
    p = argparse.ArgumentParser(description="Run project-defined cases on a real VVP verification image")
    p.add_argument("--image", type=Path, required=True)
    p.add_argument("--cases", type=Path, required=True)
    p.add_argument("--timeout", type=float, default=30)
    a = p.parse_args()
    runner = shutil.which("vvp")
    if not runner:
        p.error("vvp is not installed")
    image = a.image.expanduser().resolve()
    if not image.is_file() or not a.cases.is_file():
        p.error("a real compiled image and project-defined case file are required")
    if not math.isfinite(a.timeout) or a.timeout <= 0 or a.timeout > 60:
        p.error("timeout must be finite, positive and at most 60 seconds per case")
    cases = json.loads(a.cases.read_text(encoding="utf-8"))
    if not isinstance(cases, list) or not cases or len(cases) > 10:
        p.error("provide 1 to 10 actual project cases per lightweight batch")
    ids = set()
    for case in cases:
        if not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"] or case["id"] in ids:
            p.error("case IDs must be nonempty and unique")
        ids.add(case["id"])
        if not isinstance(case.get("plusargs"), list) or not all(isinstance(x, str) and x.startswith("+") for x in case["plusargs"]):
            p.error("plusargs must be a list of project-defined strings beginning with +")
    results = []
    for case in cases:
        command = [runner, "-n", str(image), *case["plusargs"]]
        try:
            proc = subprocess.run(command, capture_output=True, text=True, timeout=a.timeout, check=False, encoding="utf-8", errors="replace")
            results.append({"id": case["id"], "command": command, "status": "process_completed",
                            "returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr,
                            "deadlock_verdict": "not_determined"})
        except subprocess.TimeoutExpired:
            results.append({"id": case["id"], "command": command, "status": "timeout",
                            "deadlock_verdict": "not_determined"})
    print(json.dumps({"results": results, "familiar_run": "not_run", "coverage": "supplied cases only"}, indent=2))
    return 0 if all(r.get("returncode") == 0 for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
