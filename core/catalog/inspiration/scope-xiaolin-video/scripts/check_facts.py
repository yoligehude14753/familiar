#!/usr/bin/env python3
"""Check that every narrated number and on-screen value in an episode traces to a dated fact quote.
Run: python3 -I check_facts.py episode.json facts.json
Rules: each non-chapter beat lists facts[]; each cited fact has a source with a URL and date and a
quote; stage bar values must equal a cited fact value times its unit scale; overlay dates must match a cited fact date.
"""
import json
import re
import sys
from pathlib import Path


def check(episode_path, facts_path):
    ep = json.loads(Path(episode_path).read_text(encoding="utf-8"))
    fx = json.loads(Path(facts_path).read_text(encoding="utf-8"))
    sources = {s["id"]: s for s in fx["sources"]}
    facts = {f["id"]: f for f in fx["facts"]}
    problems = []
    for f in facts.values():
        s = sources.get(f["source"])
        if not s or not s.get("url", "").startswith("https://") or not s.get("published"):
            problems.append(f"{f['id']}: source missing https URL or publication date")
        if not f.get("quote"):
            problems.append(f"{f['id']}: no source quote")
        if "value" in f and f"{f['value']:.1f}" not in f["quote"]:
            problems.append(f"{f['id']}: value {f['value']} not present in quote")
    for b in ep["beats"]:
        if b.get("kind") == "chapter":
            continue
        cited = [facts[i] for i in b.get("facts", []) if i in facts]
        if not cited or len(cited) != len(b.get("facts", [])):
            problems.append(f"{b['id']}: beat must cite existing facts")
            continue
        values = {f["id"]: f["value"] for f in cited if "value" in f}
        for bar in (b.get("stage") or {}).get("bars", []):
            # bar.value must equal the cited fact value times an explicit unit scale (e.g. 209.0 billion -> 2090 yi)
            ref = values.get(bar.get("fact"))
            if ref is None or abs(ref * bar.get("scale", 1) - bar["value"]) > 1e-6:
                problems.append(f"{b['id']}: bar {bar['label']}={bar['value']} does not match its cited fact value")
        days = {f["date"][5:] for f in cited}
        for o in b.get("overlays", []):
            for item in o.get("items", []) if o["type"] == "datestack" else []:
                m = re.match(r"(\d+)月(\d+)日", item["date"])
                if m and f"{int(m.group(1)):02d}-{int(m.group(2)):02d}" not in days:
                    problems.append(f"{b['id']}: date {item['date']} not in cited facts")
    return {"beats_checked": sum(1 for b in ep["beats"] if b.get("kind") != "chapter"), "facts": len(facts),
            "ok": not problems, "problems": problems}


if __name__ == "__main__":
    result = check(sys.argv[1], sys.argv[2])
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result["ok"] else 1)
