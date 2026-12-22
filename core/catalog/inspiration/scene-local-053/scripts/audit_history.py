#!/usr/bin/env python3
# What: inspect H3 history structure without exporting prompts or model outputs.
# Run: python -I scripts/audit_history.py --summary SUMMARY.json --batch BATCH.json --output evidence.json.
# Needs: Python standard library and read access to the historical JSON source.
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import sys

PACKAGE = Path(__file__).resolve().parents[1]
def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError(f"non-finite JSON number: {value}")


def finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite JSON number")
    return number


def load_json(path: Path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("summary must be a regular non-symlink file")
    return json.loads(path.read_text(encoding="utf-8"), parse_constant=reject_constant,
                      parse_float=finite_float, object_pairs_hook=reject_duplicate_keys)


def _contains_key(value, names):
    if isinstance(value, dict):
        return any(key in names or _contains_key(child, names) for key, child in value.items())
    if isinstance(value, list):
        return any(_contains_key(child, names) for child in value)
    return False


def inspect_history(summary: dict, source_sha256=None, source_batch_records=()):
    measured = summary.get("measured_batches")
    batches = summary.get("batches")
    warmup = summary.get("warmup_batch")
    if not isinstance(measured, list) or not measured or any(type(item) is not int for item in measured):
        raise ValueError("measured_batches must be a nonempty list of integer batch ids")
    if len(set(measured)) != len(measured) or type(warmup) is not int or warmup in measured:
        raise ValueError("warmup and measured batch ids must be distinct")
    if not isinstance(batches, list):
        raise ValueError("batches must be a list")

    by_id = {}
    for row in batches:
        if not isinstance(row, dict) or type(row.get("batch")) is not int or row["batch"] in by_id:
            raise ValueError("each batch needs a unique integer id")
        if not isinstance(row.get("workers", []), list):
            raise ValueError("batch workers must be a list")
        by_id[row["batch"]] = row

    missing = [batch for batch in measured if batch not in by_id]
    selected = [by_id[batch] for batch in measured if batch in by_id]
    workers = [worker for batch in selected for worker in batch.get("workers", [])
               if isinstance(worker, dict)]
    statuses = Counter(str(batch.get("status") or "missing") for batch in selected)
    metric_coverage = {
        field: sum(isinstance(worker.get(field), (int, float)) and math.isfinite(worker[field])
                   for worker in workers)
        for field in ("completion_seconds", "execution_seconds", "download_seconds")
    }
    frames = set()
    for worker in workers:
        value = (worker.get("ffprobe") or {}).get("frames")
        if isinstance(value, (str, int)) and str(value).isdigit():
            frames.add(int(value))

    token_fields = {"prompt_tokens", "completion_tokens", "input_tokens", "output_tokens"}
    context_fields = {"context_tier", "context_length_tokens", "target_prompt_tokens", "context_tokens"}
    return {
        "source_file": "run-01-measured-summary.json",
        "source_sha256": source_sha256 or hashlib.sha256(json.dumps(
            summary, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest(),
        "source_batch_records": list(source_batch_records),
        "method_kind": "historical_video_generation",
        "warmup_batch_ids": [warmup],
        "measured_batch_ids": measured,
        "matched_measured_batches": len(selected),
        "missing_measured_batch_ids": missing,
        "measured_batch_status_counts": dict(sorted(statuses.items())),
        "measured_worker_attempts": len(workers),
        "worker_successes": sum(worker.get("ok") is True for worker in workers),
        "worker_failures_or_unknown": sum(worker.get("ok") is not True for worker in workers),
        "timing_field_coverage": metric_coverage,
        "distinct_recorded_output_frame_counts": sorted(frames),
        "text_completion_token_fields_present": _contains_key(summary, token_fields),
        "context_tier_fields_present": _contains_key(summary, context_fields),
        "timing_scope_present": (
            isinstance(summary.get("timing_scope"), str) and bool(summary["timing_scope"].strip())
        ) or any(record["timing_scope_present"] for record in source_batch_records),
        "batch_timing_scope_record_count": sum(record["timing_scope_present"] for record in source_batch_records),
        "comparison": "not_comparable_to_text_completion_or_context_benchmarks",
        "limitations": [
            "Historical timings and video frame counts are not text token measurements.",
            "The source contains no text completion-token usage or context-tier definition.",
            "This structural audit does not authenticate the source or its redistribution rights.",
        ],
    }


def write_report(output: Path, report: dict):
    resolved = output.resolve()
    if not resolved.is_relative_to(PACKAGE.resolve()):
        raise ValueError("output must stay inside this skill package")
    if output.is_symlink() or output.exists():
        raise ValueError("output already exists or is a symlink")
    if not output.parent.is_dir() or output.parent.is_symlink():
        raise ValueError("output parent must be an existing non-symlink directory")
    with output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--batch", type=Path, action="append", default=[],
                        help="optional exact batch input, repeat once per file")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        summary = load_json(args.summary)
        warmup = summary.get("warmup_batch")
        measured = summary.get("measured_batches")
        if not isinstance(measured, list):
            raise ValueError("measured_batches must be a list")
        expected_ids = set(measured) | {warmup}
        seen_ids = set()
        source_batch_records = []
        for path in args.batch:
            batch = load_json(path)
            batch_id = batch.get("batch")
            workers = batch.get("workers")
            if type(batch_id) is not int or batch_id not in expected_ids:
                raise ValueError("batch input id is not listed by the summary")
            if batch_id in seen_ids:
                raise ValueError("duplicate batch input id")
            if not isinstance(workers, list) or any(not isinstance(worker, dict) for worker in workers):
                raise ValueError("batch input workers must be a list of objects")
            if summary.get("run_id") and batch.get("run_id") != summary["run_id"]:
                raise ValueError("batch input run id does not match summary")
            seen_ids.add(batch_id)
            source_batch_records.append({
                "source_file": path.name,
                "source_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "batch_id": batch_id,
                "status": str(batch.get("status") or "missing"),
                "warmup_batch": batch_id == warmup,
                "measured_batch": batch_id in measured,
                "worker_records": len(workers),
                "timing_scope_present": isinstance(batch.get("timing_scope"), str)
                    and bool(batch["timing_scope"].strip()),
            })
        source_hash = hashlib.sha256(args.summary.read_bytes()).hexdigest()
        result = inspect_history(summary, source_hash, source_batch_records)
        result.update({
            "verification_kind": "local_historical_structure_audit",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "run_id": None,
            "familiar_run_id": None,
            "publish_state": "blocked",
        })
        write_report(args.output, result)
    except (OSError, ValueError, TypeError) as error:
        print(json.dumps({"status": "invalid_history", "error": str(error)}), file=sys.stderr)
        return 2
    print(json.dumps({"status": "audited", "familiar_run_id": None, "output": str(args.output)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
