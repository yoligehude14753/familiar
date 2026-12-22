#!/usr/bin/env python3
"""Score JSONL math responses using explicit final-answer markers."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

MARKER = "####"
NUMBER = re.compile(
    r"^\s*(\$?)([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(?=$|\s|;|,(?!\d)|\.(?!\d))"
)


class InputError(ValueError):
    pass


def _number_text(value: Any, *, allow_marker: bool) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        return None
    if isinstance(value, (int, float, Decimal)):
        numeric = Decimal(str(value))
        if not numeric.is_finite():
            return None
        text = format(numeric, "f")
    else:
        text = value.strip()
    if allow_marker and MARKER in text:
        text = text.split(MARKER, 1)[1].strip()
    match = NUMBER.match(text)
    if not match:
        return None
    token = match.group(2)
    try:
        number = Decimal(token.replace(",", ""))
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    if number.is_zero():
        return "0"
    normalized = format(number, "f")
    if "." in normalized:
        normalized = normalized.rstrip("0").rstrip(".")
    return normalized


def extract_prediction(value: Any) -> str | None:
    if not isinstance(value, str) or MARKER not in value:
        return None
    return _number_text(value.split(MARKER, 1)[1], allow_marker=False)


def normalize_gold(value: Any) -> str | None:
    return _number_text(value, allow_marker=True)


def _load_records(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise InputError(f"cannot read input: {exc}") from exc
    for line_no, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise InputError(f"line {line_no}: invalid JSON: {exc.msg}") from exc
        if not isinstance(record, dict):
            raise InputError(f"line {line_no}: each record must be a JSON object")
        for key in ("id", "question", "gold_answer"):
            if key not in record or record[key] is None or str(record[key]).strip() == "":
                raise InputError(f"line {line_no}: missing required field {key}")
        sample_id = str(record["id"]).strip()
        if sample_id in seen_ids:
            raise InputError(f"line {line_no}: duplicate id {sample_id!r}")
        seen_ids.add(sample_id)
        status = record.get("status", "success")
        if status not in ("success", "failed"):
            raise InputError(f"line {line_no}: status must be success or failed")
        if not isinstance(record["question"], str):
            raise InputError(f"line {line_no}: question must be text")
        records.append(record)
    if not records:
        raise InputError("input contains no records")
    return records


def score_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    samples: list[dict[str, Any]] = []
    counts = {
        "total": len(records),
        "scored": 0,
        "correct": 0,
        "incorrect": 0,
        "failed": 0,
        "missing": 0,
        "invalid": 0,
    }
    for record in records:
        sample_id = str(record["id"])
        status = record.get("status", "success")
        row: dict[str, Any] = {"id": sample_id}
        if status == "failed":
            counts["failed"] += 1
            row.update(score_status="failed", correct=None, reason=str(record.get("error") or "request failed"))
        elif record.get("prediction") is None or (
            isinstance(record.get("prediction"), str) and not record["prediction"].strip()
        ):
            counts["missing"] += 1
            row.update(score_status="missing", correct=None, reason="prediction is absent or empty")
        else:
            gold = normalize_gold(record.get("gold_answer"))
            prediction = extract_prediction(record.get("prediction"))
            if gold is None or prediction is None:
                counts["invalid"] += 1
                reason = "gold answer is not a supported numeric value" if gold is None else "no valid numeric answer after ####"
                row.update(score_status="invalid", correct=None, reason=reason)
                row["gold_normalized"] = gold
                row["prediction_normalized"] = prediction
            else:
                correct = gold == prediction
                counts["scored"] += 1
                counts["correct" if correct else "incorrect"] += 1
                row.update(
                    score_status="scored",
                    correct=correct,
                    gold_normalized=gold,
                    prediction_normalized=prediction,
                )
        for key in ("model", "elapsed_ms"):
            if key in record:
                row[key] = record[key]
        samples.append(row)
    accuracy = counts["correct"] / counts["scored"] if counts["scored"] else None
    return {"schema": "math-reasoning-score.v1", "summary": {**counts, "accuracy": accuracy}, "samples": samples}


def run_self_check() -> dict[str, Any]:
    records = [
        {
            "id": "long-reasoning-correct",
            "question": "ephemeral boundary check",
            "gold_answer": "42",
            "prediction": "Several reasoning steps mention 9001 and 42, but the conclusion is #### 42.",
        },
        {
            "id": "reasoning-hit-final-wrong",
            "question": "ephemeral boundary check",
            "gold_answer": "42",
            "prediction": "An intermediate value is 42, but the conclusion is #### 41.",
        },
        {
            "id": "numeric-format-equivalence",
            "question": "ephemeral boundary check",
            "gold_answer": "1234",
            "prediction": "Computed total: #### $1,234.00.",
        },
        {
            "id": "missing-final-marker",
            "question": "ephemeral boundary check",
            "gold_answer": "42",
            "prediction": "The reasoning contains 42 but has no final marker.",
        },
        {"id": "missing-response", "question": "ephemeral boundary check", "gold_answer": "42"},
        {
            "id": "failed-request",
            "question": "ephemeral boundary check",
            "gold_answer": "42",
            "status": "failed",
            "error": "ephemeral transport failure",
        },
    ]
    report = score_records(records)
    expected = {"total": 6, "scored": 3, "correct": 2, "incorrect": 1, "failed": 1, "missing": 1, "invalid": 1}
    actual = {key: report["summary"][key] for key in expected}
    if actual != expected or report["summary"]["accuracy"] != 2 / 3:
        raise AssertionError(f"self-check mismatch: {report['summary']}")
    return {
        "check": "math-reasoning-local-method-self-check.v1",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "result": "passed",
        "cases": len(records),
        "assertions": [
            "reasoning numbers do not override the marked final answer",
            "thousands separators, currency marker, and decimal formatting normalize exactly",
            "no final marker is unscored",
            "failed and missing records remain separate from the scored denominator",
        ],
        "summary": report["summary"],
        "is_demo": False,
        "is_model_measurement": False,
        "is_familiar_run": False,
        "familiar_run_id": None,
        "publishable": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="JSONL evaluation records")
    parser.add_argument("--output", type=Path, help="write score report JSON")
    parser.add_argument("--self-check", action="store_true", help="run ephemeral in-memory boundary checks")
    parser.add_argument("--receipt", type=Path, help="write self-check receipt JSON")
    args = parser.parse_args(argv)
    try:
        if args.self_check:
            if args.input or args.output:
                raise InputError("--self-check cannot be combined with --input or --output")
            result = run_self_check()
            if args.receipt:
                args.receipt.parent.mkdir(parents=True, exist_ok=True)
                args.receipt.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        else:
            if not args.input or not args.output or args.receipt:
                raise InputError("provide --input and --output, or use --self-check")
            result = score_records(_load_records(args.input))
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (InputError, OSError, AssertionError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
