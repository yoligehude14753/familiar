#!/usr/bin/env python3
# What: validate, update, and summarize study-checkin v1 data.
# Run: python3 -I scripts/checkin.py --backup INPUT --today YYYY-MM-DD.
# Needs: Python 3 standard library; edits require a confirmed batch and new export path.
"""Validate and summarize check-in backups or preflight source notes using Python 3 stdlib."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class InputError(ValueError):
    pass


def parse_date(value: object, where: str) -> date:
    if not isinstance(value, str) or not ISO_DATE.fullmatch(value):
        raise InputError(f"{where}: expected YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise InputError(f"{where}: invalid calendar date {value!r}") from exc


def load_backup(path: Path) -> tuple[dict, str]:
    raw = path.read_bytes()
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InputError(f"invalid JSON: {exc}") from exc
    return validate_backup(data), hashlib.sha256(raw).hexdigest()


def parse_timestamp(value: object, where: str) -> datetime:
    if not isinstance(value, str) or "T" not in value:
        raise InputError(f"{where}: expected ISO timestamp with timezone")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise InputError(f"{where}: invalid ISO timestamp") from exc
    if parsed.tzinfo is None:
        raise InputError(f"{where}: timezone offset required")
    return parsed


def validate_backup(data: object) -> dict:
    if (not isinstance(data, dict) or data.get("app") != "study-checkin"
            or type(data.get("version")) is not int or data["version"] != 1):
        raise InputError("expected app='study-checkin', version=1 object")
    tasks = data.get("tasks")
    records = data.get("records")
    if not isinstance(tasks, list) or not isinstance(records, list):
        raise InputError("tasks and records must be arrays")

    task_dates: dict[str, date] = {}
    for i, task in enumerate(tasks):
        where = f"tasks[{i}]"
        if not isinstance(task, dict):
            raise InputError(f"{where}: expected object")
        task_id = task.get("id")
        if not isinstance(task_id, str) or not task_id:
            raise InputError(f"{where}.id: expected non-empty string")
        if task_id in task_dates:
            raise InputError(f"{where}.id: duplicate task id {task_id!r}")
        if not isinstance(task.get("name"), str) or not task["name"].strip():
            raise InputError(f"{where}.name: expected non-empty string")
        task_dates[task_id] = parse_date(task.get("createdOn"), f"{where}.createdOn")

    seen: set[tuple[str, date]] = set()
    valid_records: list[tuple[str, date, bool]] = []
    for i, record in enumerate(records):
        where = f"records[{i}]"
        if not isinstance(record, dict):
            raise InputError(f"{where}: expected object")
        task_id = record.get("taskId")
        if not isinstance(task_id, str) or task_id not in task_dates:
            raise InputError(f"{where}.taskId: unknown task {task_id!r}")
        record_date = parse_date(record.get("date"), f"{where}.date")
        if not isinstance(record.get("late"), bool):
            raise InputError(f"{where}.late: expected boolean")
        parse_timestamp(record.get("checkedAt"), f"{where}.checkedAt")
        key = (task_id, record_date)
        if key in seen:
            raise InputError(f"{where}: duplicate record for {task_id!r} on {record_date}")
        seen.add(key)
        valid_records.append((task_id, record_date, record["late"]))

    return {"data": data, "task_dates": task_dates, "records": valid_records}


def apply_operations(loaded: dict, operations: object, today: date, checked_at: str) -> dict:
    """Apply explicit, idempotent changes to a copy; never mutate the input."""
    clock = parse_timestamp(checked_at, "--checked-at")
    if clock.date() != today:
        raise InputError("--checked-at local date must equal --today")
    if not isinstance(operations, list):
        raise InputError("operations must be an array")
    data = json.loads(json.dumps(loaded["data"]))
    for i, change in enumerate(operations):
        where = f"operations[{i}]"
        if not isinstance(change, dict):
            raise InputError(f"{where}: expected object")
        op = change.get("op")
        if op == "add_task":
            task = change.get("task")
            if not isinstance(task, dict):
                raise InputError(f"{where}.task: expected object")
            existing = next((t for t in data["tasks"] if t["id"] == task.get("id")), None)
            if existing:
                if existing != task:
                    raise InputError(f"{where}: task id already exists with different fields")
            else:
                data["tasks"].append(task)
        elif op in ("check", "uncheck", "delete_task"):
            task_id = change.get("taskId")
            task = next((t for t in data["tasks"] if t["id"] == task_id), None)
            if op == "delete_task":
                if change.get("confirmed") is not True:
                    raise InputError(f"{where}: delete_task needs confirmed=true")
                data["tasks"] = [t for t in data["tasks"] if t["id"] != task_id]
                data["records"] = [r for r in data["records"] if r["taskId"] != task_id]
            else:
                if task is None:
                    raise InputError(f"{where}: unknown task {task_id!r}")
                day = parse_date(change.get("date"), f"{where}.date")
                created = parse_date(task["createdOn"], "createdOn")
                if day > today or day < created:
                    raise InputError(f"{where}: date is future or before task creation")
                if day < today - timedelta(days=today.weekday()):
                    raise InputError(f"{where}: backfill is limited to the current ISO week")
                matching = [r for r in data["records"] if r["taskId"] == task_id and r["date"] == day.isoformat()]
                if op == "uncheck":
                    data["records"] = [r for r in data["records"] if r not in matching]
                elif not matching:
                    data["records"].append({"taskId": task_id, "date": day.isoformat(),
                                            "late": day < today, "checkedAt": checked_at})
        else:
            raise InputError(f"{where}: unknown operation {op!r}")
        validate_backup(data)
    data["exportedAt"] = checked_at
    return validate_backup(data)


def summarize(loaded: dict, digest: str, today: date) -> dict:
    task_dates = loaded["task_dates"]
    monday = today - timedelta(days=today.weekday())
    sunday = monday + timedelta(days=6)
    by_day: dict[date, set[str]] = {}
    week_by_task = {task_id: 0 for task_id in task_dates}
    week_records = 0
    future_records = 0
    for task_id, day, _late in loaded["records"]:
        if day > today:
            future_records += 1
            continue
        if day < task_dates[task_id]:
            continue
        by_day.setdefault(day, set()).add(task_id)
        if monday <= day <= sunday:
            week_by_task[task_id] += 1
            week_records += 1

    complete_days = []
    for day, checked in by_day.items():
        due = {task_id for task_id, created in task_dates.items() if created <= day}
        if due and due <= checked:
            complete_days.append(day)
    complete_days.sort()

    longest = current = 0
    longest_end = None
    previous = None
    for day in complete_days:
        current = current + 1 if previous == day - timedelta(days=1) else 1
        if current > longest:
            longest, longest_end = current, day
        previous = day

    current_streak = 0
    cursor = today if today in complete_days else today - timedelta(days=1)
    complete_set = set(complete_days)
    while cursor in complete_set:
        current_streak += 1
        cursor -= timedelta(days=1)

    labels = {task["id"]: task["name"] for task in loaded["data"]["tasks"]}
    weekly_status = []
    for offset in range(today.weekday() + 1):
        day = monday + timedelta(days=offset)
        checked = by_day.get(day, set())
        due = [(task_id, created) for task_id, created in task_dates.items() if created <= day]
        weekly_status.append({
            "date": day.isoformat(),
            "tasks": [{"task_id": task_id, "task": labels[task_id], "checked": task_id in checked,
                       "late": any(tid == task_id and rec_day == day and late for tid, rec_day, late in loaded["records"])}
                      for task_id, _created in due],
        })
    return {
        "input_sha256": digest,
        "app": "study-checkin",
        "version": 1,
        "today": today.isoformat(),
        "week": {"start": monday.isoformat(), "end": sunday.isoformat(),
                 "completed_records": week_records,
                 "full_days": sum(monday <= day <= today for day in complete_days),
                 "by_task": [{"task_id": task_id, "task": labels[task_id], "days": count}
                             for task_id, count in week_by_task.items()]},
        "daily_status": weekly_status,
        "complete_days": [day.isoformat() for day in complete_days],
        "current_streak_days": current_streak,
        "longest_streak": {"days": longest, "ending": longest_end.isoformat() if longest_end else None},
        "future_records_ignored": future_records,
        "limits": ["ISO Monday-Sunday week", "No notification integration", "No localStorage write"],
    }


def preflight_notes(paths: list[Path]) -> dict:
    if not paths:
        raise InputError("provide at least one --notes file")
    sources = []
    for path in paths:
        raw = path.read_bytes()
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InputError(f"{path}: notes must be UTF-8") from exc
        sources.append({"name": path.name, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)})
    return {
        "status": "blocked_pending_confirmation",
        "source_files": sources,
        "records_created": 0,
        "required_before_recording": [
            "confirm each habit name and effective date",
            "confirm week start and local timezone",
            "resolve every uncertain or conflicting date status",
            "provide original image/audio when OCR or transcription needs verification",
        ],
        "limits": ["Notes are not treated as confirmed check-in records", "No notification integration"],
    }


def write_report(report: dict, out: Path | None) -> None:
    serialized = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(serialized, encoding="utf-8")
    else:
        sys.stdout.write(serialized)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--backup", type=Path, help="study-checkin v1 JSON; read-only")
    source.add_argument("--notes", type=Path, nargs="+", help="UTF-8 notes; preflight only, never creates records")
    parser.add_argument("--today", help="user-local date in YYYY-MM-DD; required with --backup")
    parser.add_argument("--out", type=Path, help="write report JSON here; default stdout")
    parser.add_argument("--operations", type=Path, help="JSON array of explicit add_task/check/uncheck/delete_task changes")
    parser.add_argument("--export", type=Path, help="save changed v1 backup to a new file")
    parser.add_argument("--checked-at", help="ISO timestamp with offset for changes; its local date must match --today")
    parser.add_argument("--confirm-changes", action="store_true", help="apply only the user's confirmed change batch")
    args = parser.parse_args(argv)
    try:
        inputs = [args.backup] if args.backup else list(args.notes)
        if args.operations:
            inputs.append(args.operations)
        outputs = [p for p in (args.out, args.export) if p]
        if any(out.resolve() == inp.resolve() for out in outputs for inp in inputs):
            raise InputError("output paths must differ from every input path")
        if len(outputs) == 2 and outputs[0].resolve() == outputs[1].resolve():
            raise InputError("--out and --export must differ")
        if args.operations and not (args.backup and args.export and args.checked_at and args.confirm_changes):
            raise InputError("--operations requires --backup, --export, --checked-at and --confirm-changes")
        if not args.operations and (args.export or args.checked_at or args.confirm_changes):
            raise InputError("change options require --operations")
        if args.export and args.export.exists():
            raise InputError("--export must name a new file; existing backups are never overwritten")
        if args.backup:
            if not args.today:
                raise InputError("--today is required with --backup")
            today = parse_date(args.today, "--today")
            loaded, digest = load_backup(args.backup)
            if args.operations:
                try:
                    operations = json.loads(args.operations.read_bytes())
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise InputError(f"operations: invalid JSON: {exc}") from exc
                loaded = apply_operations(loaded, operations, today, args.checked_at)
            report = summarize(loaded, digest, today)
            if args.operations:
                exported = json.dumps(loaded["data"], ensure_ascii=False, indent=2) + "\n"
                args.export.parent.mkdir(parents=True, exist_ok=True)
                with args.export.open("x", encoding="utf-8") as stream:
                    stream.write(exported)
                report["operations_sha256"] = hashlib.sha256(args.operations.read_bytes()).hexdigest()
                report["export_sha256"] = hashlib.sha256(exported.encode()).hexdigest()
        else:
            if args.today:
                raise InputError("--today is not used with --notes")
            report = preflight_notes(args.notes)
        write_report(report, args.out)
    except (OSError, InputError) as exc:
        print(f"checkin: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
