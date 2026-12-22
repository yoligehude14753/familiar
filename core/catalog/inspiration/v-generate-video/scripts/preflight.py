#!/usr/bin/env python3
"""Validate a package-local I2VA planning record without submitting it."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


FIELDS = {
    "task_type",
    "prompt",
    "first_frame",
    "duration_seconds",
    "width",
    "height",
    "fps",
    "steps",
    "seed",
    "model",
}
POSITIVE_NUMBERS = ("duration_seconds", "width", "height", "fps", "steps")
INTEGER_FIELDS = {"width", "height", "fps", "steps"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


def validate_planning_record(request: object, request_dir: Path) -> dict:
    if not isinstance(request, dict):
        raise ValueError("request must be a JSON object")

    unknown = sorted(set(request) - FIELDS)
    missing = sorted(FIELDS - set(request))
    errors = []
    if unknown:
        errors.append(f"unsupported fields: {', '.join(unknown)}")
    if missing:
        errors.append(f"missing fields: {', '.join(missing)}")
    if request.get("task_type") != "I2VA":
        errors.append("task_type must be I2VA")
    if not isinstance(request.get("prompt"), str) or not request["prompt"].strip():
        errors.append("prompt must be a non-empty string")
    if not isinstance(request.get("model"), str) or not request["model"].strip():
        errors.append("model must be a non-empty string")

    for field in POSITIVE_NUMBERS:
        value = request.get(field)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            errors.append(f"{field} must be a positive number")
        elif field in INTEGER_FIELDS and not isinstance(value, int):
            errors.append(f"{field} must be an integer")

    seed = request.get("seed")
    if isinstance(seed, bool) or not isinstance(seed, int):
        errors.append("seed must be an integer")

    first_frame = request.get("first_frame")
    if not isinstance(first_frame, str) or not first_frame:
        errors.append("first_frame must be a relative image path")
    else:
        relative = Path(first_frame)
        if relative.is_absolute() or "\\" in first_frame or ".." in relative.parts:
            errors.append("first_frame must stay inside the request directory")
        elif relative.suffix.lower() not in IMAGE_SUFFIXES:
            errors.append("first_frame must use a supported image extension")
        else:
            try:
                root = request_dir.resolve(strict=True)
                frame = (root / relative).resolve(strict=True)
                if not frame.is_relative_to(root) or not frame.is_file():
                    errors.append("first_frame must be a file inside the request directory")
            except (OSError, RuntimeError):
                errors.append("first_frame does not resolve to an accessible file")

    if errors:
        raise ValueError("; ".join(errors))
    return request


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path, help="path to the JSON request")
    args = parser.parse_args()

    try:
        request = json.loads(args.request.read_text(encoding="utf-8"))
        validated = validate_planning_record(request, args.request.resolve().parent)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"blocked: {exc}", file=sys.stderr)
        return 2

    print(json.dumps({
        "status": "planning_record_valid_not_submitted",
        "execution_performed": False,
        "planning_record": validated,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
