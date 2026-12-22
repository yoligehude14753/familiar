# Evaluate structured memory responses against independently sourced temporal events.
# Run: python3 -I evaluate_memory.py --events EVENTS --queries QUERIES --responses RESPONSES --evidence-root ROOT --output REPORT
# Requires Python 3.10+ standard library and authorized JSON/JSONL inputs. No model calls.
"""Integer `at` is a conversation turn index, inclusive at query time."""
import argparse
import hashlib
import json
from pathlib import Path


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def turn(value):
    return type(value) is int and value >= 0


def unique(rows, label):
    if not isinstance(rows, list):
        raise ValueError(f"{label} must be an array")
    result = {}
    for row in rows:
        if not isinstance(row, dict) or not nonempty(row.get("id")):
            raise ValueError(f"invalid {label} id")
        if row["id"] in result:
            raise ValueError(f"duplicate {label} id: {row['id']}")
        result[row["id"]] = row
    return result


def verified_events(events, evidence_root):
    """Verify actual local source bytes, not a response's claimed citation."""
    index = unique(events, "event")
    root = Path(evidence_root).resolve(strict=True)
    snapshots = {}
    for event in events:
        if (not nonempty(event.get("conversation_id")) or
                not nonempty(event.get("key")) or not turn(event.get("at")) or
                event.get("op") not in ("assert", "retract")):
            raise ValueError("invalid event fields")
        if event["op"] == "assert":
            if not nonempty(event.get("value")) or "target" in event:
                raise ValueError("assert requires value and no target")
        elif not nonempty(event.get("target")) or "value" in event:
            raise ValueError("retract requires target and no value")
        source = event.get("source")
        if (not isinstance(source, dict) or not nonempty(source.get("path")) or
                type(source.get("line")) is not int or source["line"] < 1 or
                not nonempty(source.get("sha256"))):
            raise ValueError("event needs independent source path, line and sha256")
        if Path(source["path"]).is_absolute():
            raise ValueError("source path must be relative to evidence root")
        path = (root / source["path"]).resolve(strict=True)
        if not path.is_relative_to(root):
            raise ValueError("source escapes evidence root")
        if path not in snapshots:
            blob = path.read_bytes()
            snapshots[path] = (hashlib.sha256(blob).hexdigest(), blob.decode("utf-8").splitlines())
        digest, lines = snapshots[path]
        if digest != source["sha256"]:
            raise ValueError("source hash mismatch")
        if source["line"] > len(lines):
            raise ValueError("source line does not exist")
        actual = json.loads(lines[source["line"] - 1])
        expected = {k: v for k, v in event.items() if k != "source"}
        if actual != expected:
            raise ValueError("source record differs from event")
    ordered = sorted(events, key=lambda e: (e["conversation_id"], e["at"]))
    occupied = set()
    for event in ordered:
        position = (event["conversation_id"], event["at"])
        if position in occupied:
            raise ValueError("ambiguous events at the same conversation turn")
        occupied.add(position)
        if event["op"] == "retract":
            target = index.get(event["target"])
            if (target is None or target["op"] != "assert" or
                    target["conversation_id"] != event["conversation_id"] or
                    target["key"] != event["key"] or target["at"] >= event["at"]):
                raise ValueError("retraction must reference an earlier assertion for the same key and conversation")
    return ordered


def state_at(events, query):
    current = None
    withdrawn = None
    for event in events:
        if (event["conversation_id"] != query["conversation_id"] or
                event["key"] != query["key"] or event["at"] > query["at"]):
            continue
        if event["op"] == "assert":
            current, withdrawn = event, None
        elif current is not None and event["target"] == current["id"]:
            current, withdrawn = None, event
    return current, withdrawn


def evaluate(events, queries, responses, evidence_root):
    ordered = verified_events(events, evidence_root)
    query_index = unique(queries, "query")
    response_index = unique(responses, "response")
    if set(response_index) - set(query_index):
        raise ValueError("response references an unknown query")
    counts = {k: 0 for k in ("total", "scored", "missing", "failed", "invalid", "answer_correct", "evidence_correct", "correct")}
    rows = []
    for query in queries:
        if (not nonempty(query.get("conversation_id")) or not nonempty(query.get("key")) or
                not turn(query.get("at"))):
            raise ValueError("invalid query fields")
        current, withdrawn = state_at(ordered, query)
        expected = current["value"] if current else None
        support = current or withdrawn
        expected_ids = [support["id"]] if support else []
        row = {"id": query["id"], "conversation_id": query["conversation_id"], "at": query["at"],
               "key": query["key"], "expected_answer": expected, "expected_evidence_ids": expected_ids,
               "source": support["source"] if support else None,
               "unknown_reason": None if current else ("withdrawn" if withdrawn else "no_evidence"),
               "answer_correct": False, "evidence_correct": False, "correct": False}
        response = response_index.get(query["id"])
        if response is None:
            row["state"] = "missing"
        elif response.get("status", "ok") == "failed":
            row["state"] = "failed"
        elif response.get("status", "ok") == "missing":
            row["state"] = "missing"
        elif (response.get("status", "ok") != "ok" or "answer" not in response or
                (response["answer"] is not None and not nonempty(response["answer"])) or
                not isinstance(response.get("evidence_ids"), list) or
                any(not nonempty(x) for x in response["evidence_ids"]) or
                len(set(response["evidence_ids"])) != len(response["evidence_ids"])):
            row["state"] = "invalid"
        else:
            row["state"] = "scored"
            row["answer_correct"] = response["answer"] == expected
            row["evidence_correct"] = response["evidence_ids"] == expected_ids
            row["correct"] = row["answer_correct"] and row["evidence_correct"]
        counts["total"] += 1
        counts[row["state"]] += 1
        for metric in ("answer_correct", "evidence_correct", "correct"):
            counts[metric] += int(row[metric])
        rows.append(row)
    total = counts["total"]
    return {"schema_version": 1, "kind": "local_memory_event_scoring", "run_id": None,
            "verified": False, "is_familiar_run": False, "source_validation": "sha256_and_exact_jsonl_record",
            "counts": counts, "accuracy": counts["correct"] / total if total else None,
            "answer_accuracy": counts["answer_correct"] / total if total else None,
            "denominator": "all queries, including failed, missing and invalid responses",
            "rows": rows, "omissions": [r["id"] for r in rows if not r["correct"]]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("events", "queries", "responses", "evidence-root", "output"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    try:
        report = evaluate(read_json(args.events), read_json(args.queries), read_json(args.responses), args.evidence_root)
        report["inputs"] = {name: {"sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest()}
                            for name, path in (("events", args.events), ("queries", args.queries), ("responses", args.responses))}
        Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.exit(2, f"input rejected: {exc}\n")


if __name__ == "__main__":
    main()
