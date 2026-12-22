# Parse allowed payment notifications from a capture file, dedupe, write them into an isolated SQLite test ledger and read back.
# Run: python3 -I record_ledger.py --capture capture.json --rules rules.json --ledger test-ledger.sqlite --readback readback.json
# Requires Python standard library. Writes only the given ledger file; never pays, clicks or sends.
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

CST = timezone(timedelta(hours=8))
SCHEMA = """CREATE TABLE IF NOT EXISTS entries(
  entry_id TEXT PRIMARY KEY, dedupe_key TEXT UNIQUE NOT NULL, occurred_at TEXT NOT NULL, direction TEXT NOT NULL,
  amount_cents INTEGER NOT NULL, currency TEXT NOT NULL, merchant TEXT NOT NULL, category TEXT NOT NULL,
  channel TEXT NOT NULL, source_key TEXT NOT NULL, source_text TEXT NOT NULL, recorded_at TEXT NOT NULL)"""


def source_for(note, rules):
    for source in rules["sources"]:
        if note["package"] in source["packages"] and (not source.get("tag_prefix") or (note.get("tag") or "").startswith(source["tag_prefix"])):
            return source
    return None


def parse(note, source, rules):
    text = " ".join(x for x in (note.get("title"), note.get("text"), note.get("big_text")) if x)
    amount = re.search(source["amount_pattern"], text)
    merchant = re.search(source["merchant_pattern"], text)
    if not amount or not merchant:
        return None, f"payment source but amount or merchant not found in: {text}"
    name = merchant.group(1).strip()
    category = next((c for c, words in rules["categories"].items() if any(w in name for w in words)), rules["fallback_category"])
    cents = round(float(amount.group(1).replace(",", "")) * 100)
    dedupe = hashlib.sha256(f"{note['key']}|{note.get('posted_at')}|{cents}|{name}".encode()).hexdigest()[:16]
    return {"dedupe_key": dedupe, "occurred_at": note.get("posted_at"), "direction": source["direction"], "amount_cents": cents,
            "currency": "CNY", "merchant": name, "category": category, "channel": source["channel"],
            "source_key": note["key"], "source_text": text}, None


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    for flag in ("--capture", "--rules", "--ledger", "--readback"):
        p.add_argument(flag, type=Path, required=True)
    a = p.parse_args()
    capture, rules = json.loads(a.capture.read_text(encoding="utf-8")), json.loads(a.rules.read_text(encoding="utf-8"))
    if capture.get("status") != "captured":
        print("capture is not a successful device capture", file=sys.stderr)
        return 2
    parsed, ignored, review = [], [], []
    for note in capture["notifications"]:
        source = source_for(note, rules)
        if source is None:
            ignored.append({"source_key": note["key"], "package": note["package"], "reason": "not an allowed payment source"})
            continue
        entry, problem = parse(note, source, rules)
        (review.append({"source_key": note["key"], "reason": problem}) if problem else parsed.append(entry))
    db = sqlite3.connect(a.ledger)
    db.execute(SCHEMA)
    now = datetime.now(CST).isoformat(timespec="seconds")
    inserted, duplicates = [], []
    with db:
        for e in parsed:
            entry_id = "led_" + e["dedupe_key"][:12]
            cur = db.execute("INSERT OR IGNORE INTO entries VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                             (entry_id, e["dedupe_key"], e["occurred_at"], e["direction"], e["amount_cents"], e["currency"],
                              e["merchant"], e["category"], e["channel"], e["source_key"], e["source_text"], now))
            (inserted if cur.rowcount else duplicates).append(entry_id)
    db.row_factory = sqlite3.Row
    rows = [dict(r) for r in db.execute("SELECT * FROM entries ORDER BY occurred_at, entry_id")]
    db.close()
    # read back each parsed entry by dedupe key and compare every field we wrote
    by_key = {r["dedupe_key"]: r for r in rows}
    mismatches = [e["dedupe_key"] for e in parsed
                  if not by_key.get(e["dedupe_key"]) or any(by_key[e["dedupe_key"]][k] != v for k, v in e.items())]
    result = {"status": "verified" if not mismatches else "readback_mismatch", "ledger": a.ledger.name, "capture_serial": capture["serial"],
              "captured_at": capture["captured_at"], "inserted": inserted, "duplicates_skipped": duplicates,
              "ignored": ignored, "needs_review": review, "readback_mismatches": mismatches, "entries": rows}
    a.readback.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "entries"} | {"entries": len(rows)}, ensure_ascii=False))
    return 0 if not mismatches else 1


if __name__ == "__main__":
    sys.exit(main())
