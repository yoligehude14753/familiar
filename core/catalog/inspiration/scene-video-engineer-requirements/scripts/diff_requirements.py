#!/usr/bin/env python3
"""Diff two revisions of a Markdown evaluation section and re-check declared thresholds.

Run: python3 -I scripts/diff_requirements.py --baseline OLD.md --change NEW.md \
         --thresholds fixtures/thresholds.json --config fixtures/synth_area_top.v --out DIR
The script reads the 'Evaluation' section of both files, parses the timing and utilization
tables row by row with exact line references, reports every changed cell, checks that each
MHz figure equals floor(1000 / period), evaluates each threshold against both revisions, and
flags prose that disagrees with the synthesis configuration as an unresolved conflict.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from pathlib import Path

_SECTION = "Evaluation: Timing and Utilization on Xilinx 7-Series FPGAs"
_TOOL = re.compile(r"performed with (Vivado \d{4}\.\d+)")
_PERIOD = re.compile(r"^\s*([\d.]+) ns \((\d+) MHz\)\s*$")
_VARIANT = re.compile(r"^- \*\*(PicoRV32 \([a-z]+\)):\*\* (.*)$")
_TOP = re.compile(r"module (top_[a-z]+)\b(.*?)endmodule", re.S)
_PARAM = re.compile(r"\.([A-Z_]+)\((\d+)\)")
FEATURES = {"PCPI": "ENABLE_PCPI", "IRQ": "ENABLE_IRQ", "MUL": "ENABLE_MUL", "DIV": "ENABLE_DIV",
            "BARREL_SHIFTER": "BARREL_SHIFTER", "COMPRESSED_ISA": "COMPRESSED_ISA"}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def parse(path: Path) -> dict:
    lines = path.read_text(encoding="utf-8").splitlines()
    try:
        start = lines.index(_SECTION)
    except ValueError as exc:
        raise ValueError(f"{path.name}: section '{_SECTION}' not found") from exc
    tool, timing, area, variants = None, {}, {}, {}
    current = None
    for number in range(start, len(lines)):
        line = lines[number]
        if number > start + 1 and line and number + 1 < len(lines) and set(lines[number + 1]) == {"-"}:
            break  # next setext-style section heading
        match = _TOOL.search(line)
        if match:
            tool = {"value": match.group(1), "line": number + 1}
        if line.startswith("#### Timing"):
            current = "timing"
        elif line.startswith("#### Utilization"):
            current = "area"
        match = _VARIANT.match(line)
        if match:
            text = match.group(2)
            follow = number + 1
            while follow < len(lines) and lines[follow].startswith("  "):
                text += " " + lines[follow].strip()
                follow += 1
            variants[match.group(1)] = {"text": text, "line": number + 1}
        if not line.startswith("|") or set(line.replace("|", "").strip()) <= set(":- "):
            continue
        cells = _cells(line)
        if current == "timing" and len(cells) == 4 and cells[1] != "Device":
            period = _PERIOD.match(cells[3])
            if not period:
                raise ValueError(f"{path.name}:{number + 1} timing cell not understood: {cells[3]}")
            timing[cells[1]] = {"family": cells[0], "speedgrade": cells[2], "period_ns": float(period.group(1)),
                                "fmax_mhz": int(period.group(2)), "line": number + 1, "text": line}
        elif current == "area" and len(cells) == 4 and cells[0] != "Core Variant":
            area[cells[0]] = {"slice_luts": int(cells[1]), "luts_as_memory": int(cells[2]),
                              "slice_registers": int(cells[3]), "line": number + 1, "text": line}
    if not tool or not timing or not area:
        raise ValueError(f"{path.name}: tool version, timing table or utilization table missing")
    return {"file": path.name, "sha256": sha256(path), "tool": tool, "timing": timing, "area": area, "variants": variants}


def consistency(doc: dict) -> list[dict]:
    problems = []
    for device, row in doc["timing"].items():
        expected = math.floor(1000 / row["period_ns"] + 1e-9)
        if expected != row["fmax_mhz"]:
            problems.append({"file": doc["file"], "line": row["line"], "device": device,
                             "stated_mhz": row["fmax_mhz"], "floor_1000_over_period": expected})
    return problems


def diff(old: dict, new: dict) -> list[dict]:
    changes = []
    if old["tool"]["value"] != new["tool"]["value"]:
        changes.append({"kind": "tool_version", "from": old["tool"]["value"], "to": new["tool"]["value"],
                        "baseline_ref": f"{old['file']}:{old['tool']['line']}", "change_ref": f"{new['file']}:{new['tool']['line']}"})
    for table, fields in (("timing", ("period_ns", "fmax_mhz")), ("area", ("slice_luts", "luts_as_memory", "slice_registers"))):
        for key in sorted(set(old[table]) | set(new[table])):
            before, after = old[table].get(key), new[table].get(key)
            if before is None or after is None:
                changes.append({"kind": f"{table}_row_{'added' if before is None else 'removed'}", "subject": key})
                continue
            for field in fields:
                if before[field] != after[field]:
                    changes.append({"kind": f"{table}_value", "subject": key, "field": field,
                                    "from": before[field], "to": after[field],
                                    "baseline_ref": f"{old['file']}:{before['line']}", "change_ref": f"{new['file']}:{after['line']}",
                                    "change_text": after["text"]})
    return changes


def _value(doc: dict, threshold: dict):
    metric, subject = threshold["metric"], threshold["subject"]
    if metric == "fmax":
        if threshold["unit"] != "MHz":
            raise ValueError(f"{threshold['id']}: fmax must be in MHz")
        row = doc["timing"].get(subject)
        return (row["fmax_mhz"], f"{doc['file']}:{row['line']}") if row else (None, None)
    units = {"slice_luts": "LUT", "luts_as_memory": "LUT", "slice_registers": "FF"}
    if units.get(metric) != threshold["unit"]:
        raise ValueError(f"{threshold['id']}: {metric} must be in {units.get(metric)}")
    row = doc["area"].get(subject)
    return (row[metric], f"{doc['file']}:{row['line']}") if row else (None, None)


def check(old: dict, new: dict, thresholds: list[dict]) -> list[dict]:
    results = []
    for item in thresholds:
        if item["operator"] not in ("<=", ">="):
            raise ValueError(f"{item['id']}: operator must be <= or >=")
        row = {"id": item["id"], "metric": item["metric"], "subject": item["subject"],
               "rule": f"{item['operator']} {item['value']} {item['unit']}"}
        for label, doc in (("baseline", old), ("change", new)):
            value, ref = _value(doc, item)
            if value is None:
                row[label] = {"status": "unresolved", "reason": "subject not found"}
            else:
                ok = value <= item["value"] if item["operator"] == "<=" else value >= item["value"]
                row[label] = {"status": "pass" if ok else "fail", "value": value, "ref": ref}
        row["transition"] = f"{row['baseline']['status']}->{row['change']['status']}"
        results.append(row)
    return results


def config_conflicts(doc: dict, config: Path) -> list[dict]:
    text = re.sub(r"//[^\n]*", "", config.read_text(encoding="utf-8"))
    tops = {name: dict((key, int(val)) for key, val in _PARAM.findall(body)) for name, body in _TOP.findall(text)}
    conflicts = []
    for variant, info in doc["variants"].items():
        top = "top_" + variant.split("(")[1].rstrip(")")
        if top not in tops or "enabled" not in info["text"]:
            continue
        clause = info["text"].split("enabled", 1)[1]
        for word, parameter in FEATURES.items():
            if re.search(rf"\b{word}\b", clause) and tops[top].get(parameter) != 1:
                conflicts.append({"status": "unresolved", "subject": variant, "feature": word,
                                  "readme_ref": f"{doc['file']}:{info['line']}", "readme_text": info["text"],
                                  "config_ref": f"{config.name}:{top}", "config_value": tops[top].get(parameter, "not set (module default)"),
                                  "note": "README prose and synthesis script disagree, owner must decide which one the area numbers describe"})
    return conflicts


def run(baseline: Path, change: Path, thresholds_path: Path, config: Path, out_dir: Path) -> dict:
    old, new = parse(baseline), parse(change)
    thresholds = json.loads(thresholds_path.read_text(encoding="utf-8"))
    report = {"schema_version": 1,
              "baseline": {"file": old["file"], "sha256": old["sha256"], "tool": old["tool"]["value"]},
              "change": {"file": new["file"], "sha256": new["sha256"], "tool": new["tool"]["value"]},
              "thresholds_revision": thresholds["revision"],
              "changes": diff(old, new),
              "consistency_problems": consistency(old) + consistency(new),
              "threshold_results": check(old, new, thresholds["thresholds"]),
              "unresolved_conflicts": config_conflicts(new, config)}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "requirements-diff.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"status": "compared", "change_count": len(report["changes"]),
            "changed_subjects": sorted({c.get("subject", c["kind"]) for c in report["changes"]}),
            "transitions": {r["id"]: r["transition"] for r in report["threshold_results"]},
            "consistency_problems": len(report["consistency_problems"]),
            "unresolved_conflicts": [f"{c['subject']}:{c['feature']}" for c in report["unresolved_conflicts"]],
            "output_sha256": sha256(out_dir / "requirements-diff.json")}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--change", required=True, type=Path)
    parser.add_argument("--thresholds", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        summary = run(args.baseline, args.change, args.thresholds, args.config, args.out)
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps({"status": "blocked", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
