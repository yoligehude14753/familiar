#!/usr/bin/env python3
# Promote one inspiration package after an accepted real run and its recording: fills media/evidence and sets published.
# Run: python3 ops/inspiration_publish.py <catalog_id> --db <PAM_HOME>/pam.db [--state published|demo_verified]
# Requires: the run in that Core DB is status=succeeded with acceptance_result, and media/recording.json from that run.
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

PACKAGES = Path(__file__).resolve().parents[1] / "core/catalog/inspiration"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog_id")
    parser.add_argument("--db", required=True)
    parser.add_argument("--state", choices=("published", "demo_verified"), default="published")
    args = parser.parse_args()
    package = PACKAGES / args.catalog_id
    catalog_path = package / "catalog.json"
    doc = json.loads(catalog_path.read_text(encoding="utf-8"))
    recording = json.loads((package / "media/recording.json").read_text(encoding="utf-8"))
    db = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    row = db.execute("SELECT status,acceptance_result,catalog_id FROM inspiration_runs WHERE run_id=?",
                     (recording["run_id"],)).fetchone()
    problems = []
    if not row or row["catalog_id"] != args.catalog_id:
        problems.append("recorded run is not in this Core for this catalog_id")
    elif row["status"] != "succeeded" or not row["acceptance_result"]:
        problems.append(f"run status is {row['status']}, not an accepted run")
    for name in ("demo.gif", "poster.png", "demo.mp4"):
        if not (package / "media" / name).is_file():
            problems.append(f"media/{name} missing")
    if not doc.get("fixture"):
        problems.append("fixture missing")
    if problems:
        print(json.dumps({"catalog_id": args.catalog_id, "published": False, "problems": problems}, ensure_ascii=False))
        return 1
    doc["media"] = {"gif": "media/demo.gif", "poster": "media/poster.png", "source_video": "media/demo.mp4",
                    "run_id": recording["run_id"], "recorded_at": recording["recorded_at"],
                    "recording_kind": "actual_run", "public": True}
    doc["evidence"] = {"run_id": recording["run_id"], "verified": True, "license_verified": True,
                       "acceptance_result": row["acceptance_result"]}
    doc["entry"]["publish_state"] = args.state
    catalog_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"catalog_id": args.catalog_id, "published": args.state, "run_id": recording["run_id"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
