#!/usr/bin/env python3
# What: regenerate the fictional generalization backup fixtures/generalize/ahe-backup-2026-12-06.json.
# Run: python3 -I scripts/make_generalize_materials.py [--out fixtures/generalize/ahe-backup-2026-12-06.json]
# Needs: Python 3 standard library only; all people, tasks and records are invented.
"""Write the deterministic, de-identified two-week backup used by the generalization run."""

import argparse
import json
from datetime import date, timedelta
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
TASKS = [
    {"id": "h-water", "name": "喝水", "category": "其他", "target": "8 杯", "createdOn": "2026-11-23"},
    {"id": "h-walk", "name": "散步", "category": "运动", "target": "30 分钟", "createdOn": "2026-11-23"},
    {"id": "h-words", "name": "背单词", "category": "学习", "target": "20 个", "createdOn": "2026-11-23"},
]
TIMES = {"h-water": "21:00", "h-walk": "19:40", "h-words": "22:10"}
# 11-28 (Sat) walk missed -> streak breaks; 12-04 words was ticked late on 12-05.
MISSED = {("h-walk", "2026-11-28")}
LATE = {("h-words", "2026-12-04"): "2026-12-05T08:15:00+08:00"}


def build() -> dict:
    records = []
    day = date(2026, 11, 23)
    while day <= date(2026, 12, 6):
        for task in TASKS:
            key = (task["id"], day.isoformat())
            if key in MISSED:
                continue
            records.append({"date": day.isoformat(), "taskId": task["id"], "late": key in LATE,
                            "checkedAt": LATE.get(key, f"{day.isoformat()}T{TIMES[task['id']]}:00+08:00")})
        day += timedelta(days=1)
    return {"app": "study-checkin", "version": 1, "exportedAt": "2026-12-06T22:30:00+08:00",
            "nickname": "阿禾", "tasks": TASKS, "records": records}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=PACKAGE / "fixtures" / "generalize" / "ahe-backup-2026-12-06.json")
    args = parser.parse_args()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(build(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
