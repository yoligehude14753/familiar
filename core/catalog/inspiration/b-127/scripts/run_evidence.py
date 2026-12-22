#!/usr/bin/env python3
# What: run b-127 on the demo and generalization fixtures, recompute results independently, write run records.
# Run: python3 -I scripts/run_evidence.py --work SCRATCH_DIR [--runs examples/demo/runs]
# Needs: Python 3 standard library; SCRATCH_DIR must be empty and outside the package (reports/exports land there).
"""Run the CLI per fixture group, reopen every report/export and recheck it against the source materials."""

import argparse
import hashlib
import json
import platform
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
CLI = PACKAGE / "scripts" / "checkin.py"
FX = PACKAGE / "fixtures"
GEN = FX / "generalize"

GROUPS = {
    "demo": {
        "backup": FX / "xiaolu-backup-2026-11-04.json", "operations": FX / "demo-operations.json",
        "today": "2026-11-05", "checked_at": "2026-11-05T18:30:00+08:00",
        "negative": [{"case": "broken-backup", "args": ["--backup", FX / "broken-backup.json", "--today", "2026-11-05"],
                      "inputs": [FX / "broken-backup.json"], "stderr_has": "invalid JSON"}],
    },
    "generalize": {
        "backup": GEN / "ahe-backup-2026-12-06.json", "operations": GEN / "confirmed-operations.json",
        "today": "2026-12-10", "checked_at": "2026-12-10T21:00:00+08:00",
        "negative": [{"case": "out-of-week-uncheck", "ops": GEN / "out-of-week-uncheck.json",
                      "stderr_has": "backfill is limited to the current ISO week"}],
    },
}


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rel(path: Path) -> str:
    try:
        return Path(path).resolve().relative_to(PACKAGE).as_posix()
    except ValueError:
        return "<scratch>/" + Path(path).name


def recompute(backup: dict, today: date) -> dict:
    """Independent recomputation from the raw export (does not import checkin.py)."""
    created = {t["id"]: date.fromisoformat(t["createdOn"]) for t in backup["tasks"]}
    done: dict[date, set] = {}
    for r in backup["records"]:
        d = date.fromisoformat(r["date"])
        if d <= today and d >= created[r["taskId"]]:
            done.setdefault(d, set()).add(r["taskId"])

    def full(d: date) -> bool:
        due = {t for t, c in created.items() if c <= d}
        return bool(due) and due <= done.get(d, set())

    monday = today - timedelta(days=today.weekday())
    week = [monday + timedelta(days=i) for i in range(7)]
    by_task = {t: sum(t in done.get(d, set()) for d in week) for t in created}
    d = today if full(today) else today - timedelta(days=1)
    current = 0
    while full(d):
        current, d = current + 1, d - timedelta(days=1)
    best = run = 0
    d = min(created.values())
    while d <= today:
        run = run + 1 if full(d) else 0
        best = max(best, run)
        d += timedelta(days=1)
    return {"week_start": monday.isoformat(), "completed_records": sum(by_task.values()),
            "full_days": sum(full(x) for x in week if x <= today), "by_task": by_task,
            "current_streak_days": current, "longest_streak_days": best,
            "late_records": sorted(f"{r['date']} {r['taskId']}" for r in backup["records"] if r["late"])}


def cli(args: list) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(CLI), *map(str, args)], capture_output=True, text=True, check=False, encoding="utf-8", errors="replace")


def run_group(name: str, spec: dict, work: Path) -> dict:
    out, export = work / f"{name}-report.json", work / f"{name}-export.json"
    inputs = [spec["backup"], spec["operations"]]
    before = {rel(p): sha(p) for p in inputs}
    args = ["--backup", spec["backup"], "--today", spec["today"], "--operations", spec["operations"],
            "--checked-at", spec["checked_at"], "--confirm-changes", "--export", export, "--out", out]
    result = cli(args)
    record = {"group": name, "command": ["python3", "-I", "scripts/checkin.py",
                                         *[rel(a) if isinstance(a, Path) else a for a in args]],
              "inputs_sha256": before, "exit_code": result.returncode, "stderr": result.stderr}
    report = json.loads(out.read_text(encoding="utf-8"))
    exported = json.loads(export.read_text(encoding="utf-8"))
    reread = cli(["--backup", export, "--today", spec["today"]])
    independent = recompute(exported, date.fromisoformat(spec["today"]))
    cli_view = {"week_start": report["week"]["start"], "completed_records": report["week"]["completed_records"],
                "full_days": report["week"]["full_days"],
                "by_task": {t["task_id"]: t["days"] for t in report["week"]["by_task"]},
                "current_streak_days": report["current_streak_days"],
                "longest_streak_days": report["longest_streak"]["days"]}
    checks = {
        "exit_code_zero": result.returncode == 0,
        "inputs_unchanged": all(sha(p) == before[rel(p)] for p in inputs),
        "export_sha256_matches_report": sha(export) == report["export_sha256"],
        "input_sha256_matches_report": report["input_sha256"] == before[rel(spec["backup"])],
        "reread_export_same_week": reread.returncode == 0 and json.loads(reread.stdout)["week"] == report["week"],
        "independent_recompute_matches": all(cli_view[k] == independent[k] for k in cli_view),
    }
    record.update({"report_summary": {**cli_view, "longest_streak_ending": report["longest_streak"]["ending"],
                                      "complete_days_this_week": [d for d in report["complete_days"]
                                                                  if d >= report["week"]["start"]]},
                   "independent_recompute": independent, "export_sha256": report["export_sha256"],
                   "export_records": len(exported["records"]), "checks": checks, "negative_cases": []})
    for neg in spec["negative"]:
        if "ops" in neg:
            neg_export = work / f"{name}-{neg['case']}.json"
            nargs = ["--backup", spec["backup"], "--today", spec["today"], "--operations", neg["ops"],
                     "--checked-at", spec["checked_at"], "--confirm-changes", "--export", neg_export]
            nin = [spec["backup"], neg["ops"]]
        else:
            neg_export, nargs, nin = None, neg["args"], neg["inputs"]
        r = cli(nargs)
        ok = r.returncode == 2 and neg["stderr_has"] in r.stderr and r.stdout == "" and \
            (neg_export is None or not neg_export.exists())
        record["negative_cases"].append({"case": neg["case"], "inputs_sha256": {rel(p): sha(p) for p in nin},
                                         "command": ["python3", "-I", "scripts/checkin.py",
                                                     *[rel(a) if isinstance(a, Path) else a for a in nargs]],
                                         "exit_code": r.returncode, "stderr": r.stderr.strip(), "passed": ok})
    record["passed"] = all(checks.values()) and all(n["passed"] for n in record["negative_cases"])
    return record


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--runs", type=Path, default=PACKAGE / "examples" / "demo" / "runs")
    args = parser.parse_args()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        parser.error("--work must be empty")
    args.runs.mkdir(parents=True, exist_ok=True)
    ok = True
    for name, spec in GROUPS.items():
        record = run_group(name, spec, work)
        record.update({"ran_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       "runtime": {"python": platform.python_version(), "platform": platform.system()},
                       "implementation_sha256": sha(CLI), "familiar_verified": False})
        (args.runs / f"{name}.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"group": name, "passed": record["passed"], **record["report_summary"]}, ensure_ascii=False))
        ok &= record["passed"]
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
