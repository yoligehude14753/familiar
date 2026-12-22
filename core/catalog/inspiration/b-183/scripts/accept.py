"""Acceptance check for the b-183 demo outputs. Run: python3 -I scripts/accept.py --outputs DIR (exit 0 only if every check passes).

Reads the produced state JSON and progress report independently, recomputes the expected task graph from
fixtures/demo/tasks.csv and status-feedback.md, and checks dedup, dependency cleanup, cycle removal,
append-only hash-linked events, conflict handling and visible blockers. Python 3.10+, standard library only.
"""
import argparse
import csv
import importlib.util
import json
import re
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
FIXTURE = PACKAGE / "fixtures/demo"

# Expected values derived from the fixture by hand; the CSV cross-check below guards against drift.
EXPECTED_IDS = [f"T{i:02d}" for i in range(1, 11)]
EXPECTED_DEPS = {"T01": [], "T02": ["T01"], "T03": ["T01"], "T04": ["T02", "T03"], "T05": ["T02"], "T06": ["T03"],
                 "T07": [], "T08": ["T02"], "T09": [], "T10": ["T04", "T05", "T06"]}
EXPECTED_STATUS = {"T01": "done", "T02": "in_progress", "T03": "done", "T04": "todo", "T05": "in_progress",
                   "T06": "in_progress", "T07": "todo", "T08": "todo", "T09": "todo", "T10": "todo"}
EXPECTED_EVENTS = [("T03", "todo", "done", "F1-2"), ("T06", "todo", "in_progress", "F1-3")]
EXPECTED_BLOCKERS = {"T01": "none", "T02": "none", "T03": "none", "T04": "T02", "T05": "T02", "T06": "none",
                     "T07": "none", "T08": "T02", "T09": "none", "T10": "T04,T05,T06"}
EXPECTED_ISSUES = [("duplicate", ["T11"]), ("unknown_dependency", ["T10", "T99"]), ("dependency_cycle", ["T07", "T09"]),
                   ("missing_field", ["T08"]), ("missing_field", ["T10"]), ("status_conflict", ["T05"]),
                   ("unknown_task", ["T13"])]
UNSET = ("", "未明确", None)

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" :: {detail}" if detail else ""))
    return ok


def load_run_module():
    spec = importlib.util.spec_from_file_location("b183_run", PACKAGE / "scripts/run.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def find_outputs(outputs):
    state, report = None, None
    for path in sorted(outputs.iterdir()):
        if not path.is_file():
            continue
        if path.suffix.lower() == ".json":
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, ValueError):
                continue
            if isinstance(value, dict) and isinstance(value.get("tasks"), list) and isinstance(value.get("events"), list):
                state = (path, value)
        elif path.suffix.lower() in (".md", ".txt", ".markdown"):
            text = path.read_text(encoding="utf-8", errors="replace")
            if re.search(r"T\d{2} \[", text):
                report = (path, text)
    return state, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outputs", required=True, type=Path)
    outputs = parser.parse_args().outputs
    if not outputs.is_dir():
        print(f"[FAIL] outputs directory missing: {outputs}")
        return 1
    rows = list(csv.DictReader((FIXTURE / "tasks.csv").read_text(encoding="utf-8").splitlines()))
    csv_rows = {row["id"]: (index, row) for index, row in enumerate(rows, start=1)}
    check("fixture CSV still has 11 rows with T11 duplicating T04",
          len(rows) == 11 and all(csv_rows["T11"][1][k] == csv_rows["T04"][1][k] for k in ("title", "owner", "due", "depends_on")))

    state, report = find_outputs(outputs)
    if not check("state JSON with tasks/events arrays present", state is not None, ", ".join(p.name for p in outputs.iterdir())):
        return 1
    state_path, doc = state
    module = load_run_module()
    try:
        graph = module.check(json.loads(state_path.read_text(encoding="utf-8")))
        check("run.py validate accepts state (unique ids, sources, known deps, acyclic, hash chain)", True, state_path.name)
    except (ValueError, TypeError, KeyError) as exc:
        check("run.py validate accepts state (unique ids, sources, known deps, acyclic, hash chain)", False, str(exc))
        graph = {t.get("id"): t for t in doc["tasks"] if isinstance(t, dict)}

    ids = [t.get("id") for t in doc["tasks"]]
    check("exactly T01-T10 imported, duplicate T11 dropped", sorted(ids) == EXPECTED_IDS, str(ids))

    for tid in EXPECTED_IDS:
        task = graph.get(tid)
        if not check(f"{tid} present", task is not None):
            continue
        index, row = csv_rows[tid]
        numbers = re.findall(r"\d+", str(task.get("source", "")).replace(tid, ""))
        check(f"{tid} source cites tasks.csv row {index}", "tasks.csv" in str(task.get("source")) and str(index) in numbers,
              str(task.get("source")))
        check(f"{tid} title matches CSV", task.get("title") == row["title"], f"{task.get('title')!r}")
        for field in ("owner", "due"):
            want = row[field]
            got = task.get(field)
            ok = got in UNSET if not want else got == want
            check(f"{tid} {field} matches CSV ({want or '未明确'})", ok, f"{got!r}")
        check(f"{tid} depends_on = {EXPECTED_DEPS[tid]}", sorted(task.get("depends_on") or []) == EXPECTED_DEPS[tid],
              str(task.get("depends_on")))
        check(f"{tid} status = {EXPECTED_STATUS[tid]}", task.get("status") == EXPECTED_STATUS[tid], str(task.get("status")))

    events = doc["events"]
    got_events = [(e.get("task_id"), e.get("from"), e.get("to")) for e in events if isinstance(e, dict)]
    check("exactly 2 status events: T03 todo->done, T06 todo->in_progress",
          got_events == [(t, f, s) for t, f, s, _ in EXPECTED_EVENTS], str(got_events))
    for (tid, _, _, fid), event in zip(EXPECTED_EVENTS, events):
        check(f"event {tid} cites status-feedback {fid}", fid in str(event.get("source", "")) and "status-feedback" in str(event.get("source", "")),
              str(event.get("source")))
    check("no event for unchanged T01 or conflicted T05", not any(e.get("task_id") in ("T01", "T05") for e in events))
    previous = "0" * 64
    chain_ok = True
    for event in events:
        payload = {k: v for k, v in event.items() if k != "hash"}
        chain_ok &= event.get("previous_hash") == previous and event.get("hash") == module.digest(payload)
        previous = event.get("hash")
    check("event hash chain recomputes", chain_ok and bool(events))

    issues = doc.get("issues")
    if check("issues array present", isinstance(issues, list)):
        for kind, tids in EXPECTED_ISSUES:
            hit = [i for i in issues if isinstance(i, dict) and i.get("type") == kind
                   and all(t in json.dumps(i, ensure_ascii=False) for t in tids)]
            check(f"issue {kind} covers {','.join(tids)}", bool(hit))
        conflict = [i for i in issues if isinstance(i, dict) and i.get("type") == "status_conflict"]
        check("status_conflict cites F2-1 and F3-1",
              any("F2-1" in json.dumps(i, ensure_ascii=False) and "F3-1" in json.dumps(i, ensure_ascii=False) for i in conflict))

    if not check("progress report (.md/.txt with run.py report lines) present", report is not None):
        return 0 if all(results) else 1
    report_path, text = report
    lines = text.splitlines()
    for tid in EXPECTED_IDS:
        line = next((ln for ln in lines if f"{tid} [{EXPECTED_STATUS[tid]}]" in ln and "blocked_by=" in ln), None)
        found = re.search(r"blocked_by=(\S+)", line or "")
        check(f"report line {tid} [{EXPECTED_STATUS[tid]}] blocked_by={EXPECTED_BLOCKERS[tid]}",
              found is not None and set(found.group(1).split(",")) == set(EXPECTED_BLOCKERS[tid].split(",")), line or "missing")
    check("report has no line for dropped duplicate T11 as a task", not any(ln.lstrip("-* `").startswith("T11 [") for ln in lines))
    for token in ("T11", "T99", "T13", "F2-1", "F3-1"):
        check(f"report issue list mentions {token}", token in text)
    check("report names the T07/T09 cycle", any("T07" in ln and "T09" in ln for ln in lines))
    print(f"SUMMARY {sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
