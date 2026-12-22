#!/usr/bin/env python3
# Score supplied ASR hypotheses against reference text; run with --input and --output.
# Requires Python 3.11+ and a caller-supplied meeting-asr-evaluation.v1 JSON file.
"""Deterministic character-level ASR evaluation without model or network calls."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import unicodedata
from pathlib import Path
from typing import Any

SCHEMA = "meeting-asr-evaluation.v1"
VERSION = "meeting-asr-cer.v1"


def normalize_chinese(text: str) -> str:
    """Apply NFKC, retain alphanumerics, lowercase, then score characters."""
    text = unicodedata.normalize("NFKC", text)
    return "".join(char.lower() for char in text if char.isalnum() or "一" <= char <= "鿿")


def alignment(reference: str, hypothesis: str) -> dict[str, Any]:
    """Return edit counts; ties backtrack as substitution, deletion, insertion."""
    rows, columns = len(reference), len(hypothesis)
    costs = [[0] * (columns + 1) for _ in range(rows + 1)]
    for i in range(1, rows + 1):
        costs[i][0] = i
    for j in range(1, columns + 1):
        costs[0][j] = j
    for i in range(1, rows + 1):
        for j in range(1, columns + 1):
            costs[i][j] = min(
                costs[i - 1][j - 1] + (reference[i - 1] != hypothesis[j - 1]),
                costs[i - 1][j] + 1,
                costs[i][j - 1] + 1,
            )

    substitutions = deletions = insertions = 0
    i, j = rows, columns
    while i or j:
        if i and j and reference[i - 1] == hypothesis[j - 1] and costs[i][j] == costs[i - 1][j - 1]:
            i -= 1
            j -= 1
        elif i and j and costs[i][j] == costs[i - 1][j - 1] + 1:
            substitutions += 1
            i -= 1
            j -= 1
        elif i and costs[i][j] == costs[i - 1][j] + 1:
            deletions += 1
            i -= 1
        elif j and costs[i][j] == costs[i][j - 1] + 1:
            insertions += 1
            j -= 1
        else:
            raise AssertionError("alignment backtrace reached an invalid state")

    return {
        "substitutions": substitutions,
        "deletions": deletions,
        "insertions": insertions,
        "edit_distance": substitutions + deletions + insertions,
    }


def _reference_text(segment: dict[str, Any]) -> str | None:
    reference = segment.get("reference")
    if reference is None:
        return None
    if not isinstance(reference, dict) or (reference.get("text") is not None and not isinstance(reference["text"], str)):
        raise ValueError(f"segment {segment.get('id')!r}: reference must contain string text or null")
    return reference.get("text")


def _hypothesis_text(segment: dict[str, Any]) -> str | None:
    hypothesis = segment.get("hypothesis")
    if hypothesis is None:
        return None
    if not isinstance(hypothesis, dict) or (hypothesis.get("text") is not None and not isinstance(hypothesis["text"], str)):
        raise ValueError(f"segment {segment.get('id')!r}: hypothesis must contain string text or null")
    return hypothesis.get("text")


def evaluate(document: dict[str, Any]) -> dict[str, Any]:
    if document.get("schema") != SCHEMA:
        raise ValueError(f"input schema must be {SCHEMA}")
    segments = document.get("segments")
    if not isinstance(segments, list) or not segments:
        raise ValueError("segments must be a non-empty array")

    rows = []
    sums = {"substitutions": 0, "deletions": 0, "insertions": 0, "edit_distance": 0, "reference_characters": 0}
    states = {key: [] for key in ("missing_hypothesis", "recognition_failed", "empty_hypothesis", "no_reference", "empty_reference", "explicit_silence", "uncovered")}
    seen_ids = set()
    for segment in segments:
        if not isinstance(segment, dict) or not isinstance(segment.get("id"), str) or not segment["id"].strip():
            raise ValueError("each segment must have a non-empty string id")
        segment_id = segment["id"]
        if segment_id in seen_ids:
            raise ValueError(f"duplicate segment id: {segment_id}")
        seen_ids.add(segment_id)
        ref_raw = _reference_text(segment)
        hyp_raw = _hypothesis_text(segment)
        hyp_record = segment.get("hypothesis") or {}
        explicit_status = hyp_record.get("status", "provided") if isinstance(hyp_record, dict) else "provided"
        if explicit_status not in {"provided", "recognized", "recognition_failed", "silence", "missing"}:
            raise ValueError(f"segment {segment_id!r}: unsupported hypothesis status {explicit_status!r}")

        ref = normalize_chinese(ref_raw) if ref_raw is not None else None
        hyp = normalize_chinese(hyp_raw) if hyp_raw is not None else None
        flags = []
        if ref_raw is None:
            states["no_reference"].append(segment_id)
            flags.append("reference_not_provided")
        elif not ref:
            states["empty_reference"].append(segment_id)
            flags.append("reference_has_no_scoreable_characters")
        if explicit_status == "recognition_failed":
            states["recognition_failed"].append(segment_id)
            flags.append("recognition_failed")
        elif explicit_status == "silence":
            states["explicit_silence"].append(segment_id)
            if hyp:
                flags.append("silence_status_has_nonempty_hypothesis")
        elif explicit_status == "missing" or hyp_raw is None:
            states["missing_hypothesis"].append(segment_id)
            flags.append("hypothesis_missing")
        elif not hyp:
            states["empty_hypothesis"].append(segment_id)
            flags.append("hypothesis_empty_not_assumed_silence")
        if ref is None or not ref:
            states["uncovered"].append(segment_id)

        counts = None
        cer = None
        if ref and hyp is not None and explicit_status not in {"recognition_failed", "missing"}:
            counts = alignment(ref, hyp)
            cer = round(counts["edit_distance"] / len(ref), 6)
            for key in ("substitutions", "deletions", "insertions", "edit_distance"):
                sums[key] += counts[key]
            sums["reference_characters"] += len(ref)
        rows.append({
            "id": segment_id,
            "audio_ref": segment.get("audio_ref"),
            "reference_ref": (segment.get("reference") or {}).get("source") if isinstance(segment.get("reference"), dict) else None,
            "hypothesis_ref": hyp_record.get("source") if isinstance(hyp_record, dict) else None,
            "benchmark_ref": segment.get("benchmark_ref"),
            "reference_characters": len(ref) if ref is not None else None,
            "hypothesis_characters": len(hyp) if hyp is not None else None,
            "counts": counts,
            "cer": cer,
            "status": explicit_status,
            "coverage_notes": flags,
        })

    scored = sums["reference_characters"] > 0
    return {
        "schema": "meeting-asr-evaluation-report.v1",
        "evaluator_version": VERSION,
        "execution_kind": "local_reference_scoring",
        "run_id": None,
        "publish_state": "blocked",
        "input_ref": document.get("record"),
        "segments": rows,
        "aggregate": {
            **sums,
            "segment_count": len(rows),
            "scored_segment_count": sum(row["cer"] is not None for row in rows),
            "cer": round(sums["edit_distance"] / sums["reference_characters"], 6) if scored else None,
            "counts_are_aggregated_only_over_segments_with_nonempty_reference": True,
        },
        "coverage": {key: {"count": len(ids), "segment_ids": ids} for key, ids in states.items()},
        "blockers": [
            "Familiar shared runner and run_id are unavailable; this local score is not a Familiar run.",
            "No authorized public fixed recording, independent expected transcript, or approved fixture is present.",
            "No verified recording/capture exists; Run and Show demo remain disabled.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="meeting-asr-evaluation.v1 JSON")
    parser.add_argument("--output", required=True, type=Path, help="destination JSON report")
    args = parser.parse_args()
    try:
        if args.input.resolve() == args.output.resolve():
            raise ValueError("input and output paths must differ")
        document = json.loads(args.input.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise ValueError("input must be a JSON object")
        report = evaluate(document)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"output": str(args.output), "report_sha256": hashlib.sha256(args.output.read_bytes()).hexdigest(),
                          "run_id": None, "publish_state": "blocked", "segment_count": len(report["segments"]),
                          "scored_segment_count": report["aggregate"]["scored_segment_count"]}, ensure_ascii=False))
        return 0
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        print(json.dumps({"error": type(exc).__name__, "detail": str(exc), "run_id": None,
                          "publish_state": "blocked"}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
