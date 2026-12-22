"""Validate a user-authorized appliance case and produce a conservative triage record."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path


HAZARDS = (
    "smoke_or_burning",
    "sparks",
    "gas_smell",
    "water_near_electricity",
    "abnormal_heat",
    "shock_or_injury",
    "unsafe_to_reach",
    "requires_disassembly_or_live_test",
)
ANSWERS = {"yes", "no", "unknown"}
SAFETY_QUESTION = (
    "Before checking the appliance, is there smoke or a burning smell, sparks, gas odor, water near electrical parts, "
    "abnormal heat, shock or injury, an unsafe place to reach, or any need to open the appliance or perform a live test?"
)


class CaseError(ValueError):
    pass


def load_case(path: Path) -> tuple[dict, str]:
    try:
        raw = path.read_bytes()
        case = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CaseError(f"cannot read UTF-8 JSON input: {exc}") from exc
    if not isinstance(case, dict):
        raise CaseError("top-level JSON must be an object")
    if case.get("schema_version") != 1:
        raise CaseError("schema_version must be 1")
    appliance = case.get("appliance")
    if not isinstance(appliance, dict) or not isinstance(appliance.get("type"), str) or not appliance["type"].strip():
        raise CaseError("appliance.type is required")
    for field in ("brand", "model"):
        if field in appliance and not isinstance(appliance[field], str):
            raise CaseError(f"appliance.{field} must be text")
    symptoms = case.get("symptoms")
    if not isinstance(symptoms, list) or not symptoms or any(not isinstance(x, str) or not x.strip() for x in symptoms):
        raise CaseError("symptoms must be a non-empty list of text")
    manual = case.get("manual")
    if not isinstance(manual, dict):
        raise CaseError("manual object is required; do not infer troubleshooting from an error code")
    for field in ("document", "section", "code_meaning"):
        if not isinstance(manual.get(field), str) or not manual[field].strip():
            raise CaseError(f"manual.{field} is required and must identify verified source content")
    notes = manual.get("safety_notes", [])
    if not isinstance(notes, list) or any(not isinstance(x, str) for x in notes):
        raise CaseError("manual.safety_notes must be a list of text")
    causes = manual.get("causes")
    if not isinstance(causes, list) or not causes:
        raise CaseError("manual.causes must list source-backed causes")
    seen = set()
    for index, cause in enumerate(causes):
        if not isinstance(cause, dict):
            raise CaseError(f"manual.causes[{index}] must be an object")
        for field in ("id", "label", "question", "check", "reference"):
            if not isinstance(cause.get(field), str) or not cause[field].strip():
                raise CaseError(f"manual.causes[{index}].{field} is required")
        if cause["id"] in seen:
            raise CaseError(f"duplicate cause id: {cause['id']}")
        seen.add(cause["id"])
    hazards = case.get("hazards", {})
    if not isinstance(hazards, dict) or set(hazards) - set(HAZARDS):
        raise CaseError(f"hazards may only use: {', '.join(HAZARDS)}")
    if any(type(value) is not bool for value in hazards.values()):
        raise CaseError("hazard values must be true or false; omit unknown signals")
    error_code = case.get("error_code", "")
    if not isinstance(error_code, str):
        raise CaseError("error_code must be text")
    answers = case.get("answers", {})
    if not isinstance(answers, dict):
        raise CaseError("answers must be an object keyed by cause id")
    unknown_ids = set(answers) - seen
    if unknown_ids:
        raise CaseError(f"answer references unknown cause id: {sorted(unknown_ids)[0]}")
    if any(not isinstance(value, str) or value not in ANSWERS for value in answers.values()):
        raise CaseError("answers must be yes, no, or unknown")
    return case, hashlib.sha256(raw).hexdigest()


def build_report(case: dict, input_sha256: str, input_name: str) -> dict:
    hazards = case.get("hazards", {})
    active_hazards = [key for key in HAZARDS if hazards.get(key) is True]
    answers = case.get("answers", {})
    checks = []
    for cause in case["manual"]["causes"]:
        answer = answers.get(cause["id"])
        if answer == "yes":
            status = "indicated_unconfirmed"
        elif answer == "no":
            status = "not_indicated_by_answer"
        else:
            status = "unresolved"
        checks.append({
            "cause_id": cause["id"],
            "manual_label": cause["label"],
            "question": cause["question"],
            "safe_observation": cause["check"],
            "reference": cause["reference"],
            "user_answer": answer or "not_answered",
            "status": status,
        })
    first_unresolved = next((row for row in checks if row["status"] == "unresolved"), None)
    hazards_unconfirmed = [key for key in HAZARDS if key not in hazards]
    if active_hazards:
        status = "stop"
        next_question = None
    elif hazards_unconfirmed:
        status = "safety_check_required"
        next_question = {"kind": "safety", "hazard_keys": hazards_unconfirmed, "question": SAFETY_QUESTION}
    elif first_unresolved:
        status = "in_progress"
        next_question = {"kind": "cause", "cause_id": first_unresolved["cause_id"], "question": first_unresolved["question"]}
    else:
        status = "review_needed"
        next_question = None
    visible_checks = [] if active_hazards or hazards_unconfirmed else checks
    return {
        "schema_version": 1,
        "run_id": f"b125-{uuid.uuid4().hex}",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": status,
        "input": {"filename": Path(input_name).name, "sha256": input_sha256},
        "appliance": case["appliance"],
        "symptoms": case["symptoms"],
        "error_code": case.get("error_code", ""),
        "manual_source": {
            "document": case["manual"]["document"],
            "section": case["manual"]["section"],
            "code_meaning": case["manual"]["code_meaning"],
            "safety_notes": case["manual"].get("safety_notes", []),
        },
        "hazards": {key: hazards.get(key, "unconfirmed") for key in HAZARDS},
        "active_hazards": active_hazards,
        "safety_stop_guidance": (
            "Stop troubleshooting. Do not approach or touch the appliance. Move away if safe and contact local emergency services or a qualified professional."
            if active_hazards else None
        ),
        "checks": visible_checks,
        "possible_causes": [
            {"cause_id": row["cause_id"], "label": row["manual_label"], "status": row["status"], "reference": row["reference"]}
            for row in visible_checks
        ],
        "next_question": next_question,
        "repair_handoff": {
            "brand": case["appliance"].get("brand", "not provided"),
            "model": case["appliance"].get("model", "not provided"),
            "error_code": case.get("error_code", "not provided"),
            "symptoms": case["symptoms"],
            "checks_and_user_answers": [
                {"question": row["question"], "answer": row["user_answer"]} for row in visible_checks if row["user_answer"] != "not_answered"
            ],
            "service_contact": "Use the manual, product label, or manufacturer website to verify official contact details.",
        },
        "limitations": [
            "Cause labels and instructions are user-provided and were not independently verified.",
            "Answers are observations, not a diagnosis or proof of repair.",
            "No appliance operation, repair, network request, or Familiar integration was performed.",
            "Unconfirmed hazards must be assessed before any physical action.",
        ],
        "familiar_verified": False,
        "publish_state": "blocked",
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build a source-cited, conservative appliance triage record")
    parser.add_argument("--input", required=True, type=Path, help="user-selected UTF-8 case JSON")
    parser.add_argument("--out", required=True, type=Path, help="new private report path; existing files are not overwritten")
    args = parser.parse_args(argv)
    try:
        source = args.input.resolve(strict=True)
        target = args.out.resolve()
        if not source.is_file() or source == target:
            raise CaseError("input must be a file and output must be a different path")
        if target.exists():
            raise CaseError("output already exists; choose a new path")
        case, digest = load_case(source)
        report = build_report(case, digest, source.name)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("x", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        print(json.dumps({"run_id": report["run_id"], "status": report["status"], "next_question": report["next_question"], "report": str(target)}, ensure_ascii=False))
        return 0
    except (OSError, ValueError, CaseError) as exc:
        print(f"triage error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
