"""Validate and append project task-state events. Run: python3 -I run.py STATE.json validate|report|set-status. Python 3.10+, standard library only."""
import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

STATUSES = {"todo", "in_progress", "blocked", "done", "cancelled"}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def check(state):
    tasks = state.get("tasks")
    events = state.get("events")
    if not isinstance(tasks, list) or not isinstance(events, list):
        raise ValueError("state requires tasks and events arrays")
    by_id = {}
    for task in tasks:
        tid = task.get("id")
        if not tid or tid in by_id:
            raise ValueError("task IDs must be unique and non-empty")
        if not task.get("source"):
            raise ValueError(f"task {tid} requires its source")
        if task.get("status") not in STATUSES:
            raise ValueError(f"task {tid} has invalid status")
        if task.get("owner") is None: task["owner"] = "未明确"
        if task.get("due") is None: task["due"] = "未明确"
        deps = task.get("depends_on", [])
        if not isinstance(deps, list) or tid in deps:
            raise ValueError(f"task {tid} has invalid dependencies")
        by_id[tid] = task
    for task in tasks:
        missing = set(task.get("depends_on", [])) - by_id.keys()
        if missing: raise ValueError(f"task {task['id']} has unknown dependencies: {sorted(missing)}")
    visiting, visited = set(), set()
    def visit(tid):
        if tid in visiting: raise ValueError(f"dependency cycle contains {tid}")
        if tid in visited: return
        visiting.add(tid)
        for dep in by_id[tid].get("depends_on", []): visit(dep)
        visiting.remove(tid)
        visited.add(tid)
    for tid in by_id: visit(tid)
    previous = "0" * 64
    for index, event in enumerate(events):
        payload = {k: v for k, v in event.items() if k != "hash"}
        if event.get("previous_hash") != previous or event.get("hash") != digest(payload):
            raise ValueError(f"event chain invalid at position {index}")
        previous = event["hash"]
    return by_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path, help="user-provided state JSON")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("validate")
    sub.add_parser("report")
    update = sub.add_parser("set-status")
    update.add_argument("task_id")
    update.add_argument("status", choices=sorted(STATUSES))
    update.add_argument("--source", required=True)
    update.add_argument("--note", required=True)
    args = parser.parse_args()
    try:
        state = json.loads(args.state.read_text(encoding="utf-8"))
        tasks = check(state)
        if args.command == "set-status":
            task = tasks.get(args.task_id)
            if not task: raise ValueError("unknown task ID")
            old = task["status"]
            if old == args.status: raise ValueError("status is unchanged; no event appended")
            previous_hash = state["events"][-1]["hash"] if state["events"] else "0" * 64
            event = {"task_id": args.task_id, "from": old, "to": args.status, "source": args.source,
                     "note": args.note, "at": datetime.now(timezone.utc).isoformat(), "previous_hash": previous_hash}
            event["hash"] = digest(event)
            state["events"].append(event)
            task["status"] = args.status
            check(state)
            args.state.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({"status": "updated", "task_id": args.task_id, "from": old, "to": args.status, "event_hash": event["hash"]}))
        elif args.command == "report":
            for task in tasks.values():
                blockers = [dep for dep in task.get("depends_on", []) if tasks[dep]["status"] != "done"]
                print(f"{task['id']} [{task['status']}] {task.get('title', '')} | owner={task['owner']} | due={task['due']} | blocked_by={','.join(blockers) or 'none'} | source={task['source']}")
        else:
            print(json.dumps({"status": "valid", "task_count": len(tasks), "event_count": len(state["events"])}))
    except (ValueError, OSError, TypeError, KeyError) as exc:
        parser.exit(2, f"blocked: {exc}\n")


if __name__ == "__main__":
    main()
