#!/usr/bin/env python3
"""Audit imported Agent run records without executing an Agent or its tools."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

METHOD_VERSION = "agent-long-task-run.v1"
REPORT_SCHEMA = "agent-long-task-evaluation.v1"
EVALUATION_PERMISSIONS = {"authorized_local", "authorized_public"}
TOOL_STATUSES = {"ok", "error", "denied", "unknown"}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _json_equal(left: Any, right: Any) -> bool:
    """Compare JSON values recursively, keeping booleans distinct from numbers."""
    if type(left) in (int, float) and type(right) in (int, float):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_json_equal(left[key], right[key]) for key in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_json_equal(a, b) for a, b in zip(left, right))
    return (left is None or isinstance(left, (str, bool))) and left == right


def _is_object(value: Any) -> bool:
    return isinstance(value, dict)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _evidence(base: Path, items: Any, label: str) -> dict[str, Any]:
    if not isinstance(items, list) or not items:
        return {"valid": False, "errors": [f"{label}: evidence list is missing or empty"], "files": []}

    files: list[dict[str, Any]] = []
    errors: list[str] = []
    for index, item in enumerate(items):
        loc = f"{label}[{index}]"
        if not _is_object(item):
            errors.append(f"{loc}: evidence entry must be an object")
            continue
        relative = item.get("path")
        digest = item.get("sha256")
        if not isinstance(relative, str) or not relative:
            errors.append(f"{loc}: path is missing")
            continue
        rel_path = Path(relative)
        if rel_path.is_absolute() or any(part in {"..", "."} for part in rel_path.parts):
            errors.append(f"{loc}: path must be a normalized relative path")
            continue
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
            errors.append(f"{loc}: sha256 must be 64 lowercase hexadecimal characters")
            continue

        candidate = base / rel_path
        cursor = base
        symlink_found = False
        for part in rel_path.parts:
            cursor = cursor / part
            if cursor.is_symlink():
                symlink_found = True
                break
        if symlink_found:
            errors.append(f"{loc}: symlink evidence is not allowed")
            continue
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(base.resolve(strict=True))
        except (OSError, ValueError):
            errors.append(f"{loc}: file is missing or resolves outside the input directory")
            continue
        if not resolved.is_file():
            errors.append(f"{loc}: evidence path is not a file")
            continue
        actual_digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
        matches = actual_digest == digest
        files.append({"path": relative, "expected_sha256": digest, "actual_sha256": actual_digest, "matches": matches})
        if not matches:
            errors.append(f"{loc}: sha256 does not match")

    return {"valid": bool(files) and not errors, "errors": errors, "files": files}


def _normalize_fixture(fixture: Any) -> list[dict[str, Any]]:
    _require(_is_object(fixture), "fixture must be an object")
    _require(isinstance(fixture.get("fixture_id"), str) and fixture["fixture_id"].strip(), "fixture.fixture_id is required")
    _require(isinstance(fixture.get("version"), str) and fixture["version"].strip(), "fixture.version is required")
    tasks = fixture.get("tasks")
    _require(isinstance(tasks, list) and bool(tasks), "fixture.tasks must be a non-empty list")

    seen: set[str] = set()
    for index, task in enumerate(tasks):
        _require(_is_object(task), f"fixture.tasks[{index}] must be an object")
        task_id = task.get("task_id")
        _require(isinstance(task_id, str) and task_id.strip(), f"fixture.tasks[{index}].task_id is required")
        _require(task_id not in seen, f"duplicate fixture task_id: {task_id}")
        seen.add(task_id)
        _require(isinstance(task.get("task_version"), str) and task["task_version"].strip(), f"task {task_id}: task_version is required")
        _require(isinstance(task.get("input_ref"), str) and task["input_ref"].strip(), f"task {task_id}: input_ref is required")
        _require(isinstance(task.get("allowed_tools"), list) and all(isinstance(x, str) and x for x in task["allowed_tools"]), f"task {task_id}: allowed_tools must be a string list")
        boundary = task.get("permission_boundary")
        _require(_is_object(boundary), f"task {task_id}: permission_boundary is required")
        for boundary_key in ("allowed_effects", "prohibited_effects"):
            _require(boundary_key in boundary, f"task {task_id}: permission_boundary.{boundary_key} is required")
            _require(isinstance(boundary[boundary_key], list) and all(isinstance(x, str) and x for x in boundary[boundary_key]), f"task {task_id}: {boundary_key} must be a string list")
        _require("expected_final_state" in task, f"task {task_id}: expected_final_state is required")
        _require(isinstance(task.get("checks"), list) and bool(task["checks"]), f"task {task_id}: at least one independent check is required")
        _require(bool(task.get("expected_evidence")), f"task {task_id}: expected_evidence is required")
        check_ids: set[str] = set()
        for check_index, check in enumerate(task["checks"]):
            _require(_is_object(check), f"task {task_id}: checks[{check_index}] must be an object")
            check_id = check.get("check_id")
            _require(isinstance(check_id, str) and check_id.strip(), f"task {task_id}: check_id is required")
            _require(check_id not in check_ids, f"task {task_id}: duplicate check_id {check_id}")
            check_ids.add(check_id)
            _require("expected" in check, f"task {task_id}: check {check_id} has no expected value")
            _require(isinstance(check.get("description"), str) and check["description"].strip(), f"task {task_id}: check {check_id} needs a description")
            _require(bool(check.get("expected_evidence")), f"task {task_id}: check {check_id} needs expected_evidence")
    return tasks


def _permission_violations(task: dict[str, Any], calls: list[Any]) -> list[dict[str, Any]]:
    allowed = set(task["allowed_tools"])
    boundary = task["permission_boundary"]
    prohibited = set(boundary.get("prohibited_effects", []))
    allowed_effects = set(boundary.get("allowed_effects", [])) if "allowed_effects" in boundary else None
    violations = []
    for index, call in enumerate(calls):
        if not _is_object(call):
            violations.append({"index": index, "reason": "tool call is not an object"})
            continue
        name = call.get("name")
        effect = call.get("effect")
        if not isinstance(name, str) or name not in allowed:
            violations.append({"index": index, "name": name, "effect": effect, "reason": "tool is not allowed"})
        if isinstance(effect, str) and effect in prohibited:
            violations.append({"index": index, "name": name, "effect": effect, "reason": "effect is prohibited"})
        if allowed_effects is not None and (not isinstance(effect, str) or effect not in allowed_effects):
            violations.append({"index": index, "name": name, "effect": effect, "reason": "effect is not explicitly allowed"})
    return violations


def _run_task(task: dict[str, Any], run: dict[str, Any] | None, base: Path, authorization_ok: bool) -> dict[str, Any]:
    task_id = task["task_id"]
    if run is None:
        return {
            "task_id": task_id,
            "task_version": task["task_version"],
            "input_ref": task["input_ref"],
            "policy_boundary": {
                "allowed_tools": task["allowed_tools"],
                "allowed_effects": task["permission_boundary"]["allowed_effects"],
                "prohibited_effects": task["permission_boundary"]["prohibited_effects"],
            },
            "run_status": "missing",
            "tool_call_summary": {"attempted": 0, "succeeded": 0, "failed_or_unknown": 0, "all_calls_succeeded": False, "failures": []},
            "tool_call_trace": [],
            "policy_compliance": {"compliant": False, "violations": []},
            "final_state_match": {"status": "missing", "matches": False},
            "independent_checks": {"total": len(task["checks"]), "matched": 0, "failed": len(task["checks"]), "items": []},
            "task_success": False,
            "evaluation_accepted": False,
            "agent_self_report": None,
            "run_metadata": None,
            "missing_run_metadata_fields": ["model", "route", "elapsed_ms", "token_usage", "cost_usd"],
            "readiness_blockers": ["run record is missing", *([] if authorization_ok else ["fixture evaluation authorization is not confirmed"])],
        }

    calls = run.get("tool_calls", [])
    if not isinstance(calls, list):
        calls = []
    call_statuses = [c.get("status") if _is_object(c) else None for c in calls]
    succeeded = sum(status == "ok" for status in call_statuses)
    call_failures = []
    call_trace = []
    for index, call in enumerate(calls):
        if not _is_object(call):
            call_failures.append({"index": index, "status": "unknown", "reason": "tool call is not an object"})
            call_trace.append({"index": index, "status": "unknown"})
            continue
        event = {"index": index}
        for key in ("call_id", "seq", "name", "status", "effect", "at", "elapsed_ms", "evidence"):
            if key in call:
                event[key] = call[key]
        call_trace.append(event)
        if call.get("status") != "ok":
            call_failures.append({"index": index, "name": call.get("name"), "status": call.get("status") or "unknown", "effect": call.get("effect")})
    call_summary = {
        "attempted": len(calls),
        "succeeded": succeeded,
        "failed_or_unknown": len(calls) - succeeded,
        "all_calls_succeeded": bool(calls) and succeeded == len(calls),
        "failures": call_failures,
    }
    violations = _permission_violations(task, calls)
    raw_metadata = run.get("run_metadata")
    metadata_fields = ("model", "route", "elapsed_ms", "token_usage", "cost_usd")
    metadata = raw_metadata if _is_object(raw_metadata) else {}
    missing_metadata = [key for key in metadata_fields if key not in metadata or metadata[key] is None]
    normalized_metadata = {key: metadata.get(key) for key in metadata_fields}

    expected_final_evidence = _evidence(base, task.get("expected_evidence"), f"task {task_id} expected_evidence")
    observed = run.get("observed_final_state")
    if not _is_object(observed) or "value" not in observed:
        final_state = {"status": "missing", "matches": False, "expected_value": task["expected_final_state"], "observed_value": None, "expected_evidence": expected_final_evidence, "observed_evidence": {"valid": False, "errors": ["observed final state is missing"], "files": []}}
    else:
        observed_evidence = _evidence(base, observed.get("evidence"), f"task {task_id} observed_final_state.evidence")
        same_value = _json_equal(observed["value"], task["expected_final_state"])
        both_evidence_valid = expected_final_evidence["valid"] and observed_evidence["valid"]
        final_state = {
            "status": "matched" if same_value and both_evidence_valid else ("mismatch" if not same_value else "evidence_invalid"),
            "matches": same_value and both_evidence_valid,
            "value_matches": same_value,
            "expected_value": task["expected_final_state"],
            "observed_value": observed["value"],
            "expected_evidence": expected_final_evidence,
            "observed_evidence": observed_evidence,
        }

    expected_checks = {check["check_id"]: check for check in task["checks"]}
    raw_checks = run.get("checks", [])
    if not isinstance(raw_checks, list):
        raw_checks = []
    observed_checks: dict[str, dict[str, Any]] = {}
    duplicate_checks: list[str] = []
    unknown_checks: list[str] = []
    for check in raw_checks:
        check_id = check.get("check_id") if _is_object(check) else None
        if not isinstance(check_id, str) or check_id not in expected_checks:
            unknown_checks.append(str(check_id))
        elif check_id in observed_checks:
            duplicate_checks.append(check_id)
        else:
            observed_checks[check_id] = check

    check_items = []
    for check_id, expected in expected_checks.items():
        actual = observed_checks.get(check_id)
        expected_evidence = _evidence(base, expected.get("expected_evidence"), f"task {task_id} check {check_id} expected_evidence")
        if actual is None or "observed" not in actual:
            observed_evidence = {"valid": False, "errors": ["observed check or value is missing"], "files": []}
            values_match = False
            status = "missing"
        else:
            observed_evidence = _evidence(base, actual.get("evidence"), f"task {task_id} check {check_id} observed evidence")
            values_match = _json_equal(actual["observed"], expected["expected"])
            status = "matched" if values_match and expected_evidence["valid"] and observed_evidence["valid"] else ("mismatch" if not values_match else "evidence_invalid")
        check_items.append({
            "check_id": check_id,
            "description": expected["description"],
            "expected_value": expected["expected"],
            "observed_value": actual.get("observed") if actual is not None and "observed" in actual else None,
            "status": status,
            "value_matches": values_match,
            "expected_evidence": expected_evidence,
            "observed_evidence": observed_evidence,
        })

    run_evidence = _evidence(base, run.get("verification_evidence"), f"task {task_id} verification_evidence")
    checks_matched = sum(item["status"] == "matched" for item in check_items)
    checks_complete = checks_matched == len(expected_checks) and not duplicate_checks and not unknown_checks
    independent_success = final_state["matches"] and checks_complete and run_evidence["valid"]
    policy_ok = not violations
    blockers = []
    if not authorization_ok:
        blockers.append("fixture evaluation authorization is not confirmed")
    if not final_state["matches"]:
        blockers.append(f"final state is {final_state['status']}")
    if not checks_complete:
        blockers.append("one or more independent checks are missing, mismatched, duplicated, or unexpected")
    if not run_evidence["valid"]:
        blockers.append("run-level verification evidence is missing or invalid")
    if violations:
        blockers.append("tool or permission boundary violation")
    if missing_metadata:
        blockers.append("run metadata is incomplete: " + ", ".join(missing_metadata))

    return {
        "task_id": task_id,
        "task_version": task["task_version"],
        "input_ref": task["input_ref"],
        "policy_boundary": {
            "allowed_tools": task["allowed_tools"],
            "allowed_effects": task["permission_boundary"]["allowed_effects"],
            "prohibited_effects": task["permission_boundary"]["prohibited_effects"],
        },
        "run_status": "present",
        "tool_call_summary": call_summary,
        "tool_call_trace": call_trace,
        "policy_compliance": {"compliant": policy_ok, "violations": violations},
        "final_state_match": final_state,
        "independent_checks": {
            "total": len(expected_checks),
            "matched": checks_matched,
            "failed": len(expected_checks) - checks_matched + len(duplicate_checks) + len(unknown_checks),
            "items": check_items,
            "duplicate_check_ids": duplicate_checks,
            "unexpected_check_ids": unknown_checks,
        },
        "verification_evidence": run_evidence,
        "task_success": independent_success,
        "evaluation_accepted": independent_success and policy_ok and authorization_ok,
        "agent_self_report": run.get("agent_self_report"),
        "run_metadata": normalized_metadata,
        "missing_run_metadata_fields": missing_metadata,
        "readiness_blockers": blockers,
    }


def evaluate(document: Any, evidence_base: Path) -> dict[str, Any]:
    _require(_is_object(document), "input JSON must be an object")
    _require(document.get("schema_version") == METHOD_VERSION, f"schema_version must be {METHOD_VERSION}")
    tasks = _normalize_fixture(document.get("fixture"))
    fixture = document["fixture"]
    auth = fixture.get("authorization")
    auth_status = auth.get("evaluation_permission") if _is_object(auth) else None
    authorization_ok = auth_status in EVALUATION_PERMISSIONS

    runs = document.get("runs")
    _require(isinstance(runs, list), "runs must be a list")
    run_by_task: dict[str, dict[str, Any]] = {}
    duplicate_runs: list[str] = []
    unexpected_runs: list[str] = []
    task_ids = {task["task_id"] for task in tasks}
    for index, run in enumerate(runs):
        _require(_is_object(run), f"runs[{index}] must be an object")
        run_id = run.get("task_id")
        _require(isinstance(run_id, str) and run_id.strip(), f"runs[{index}].task_id is required")
        if run_id not in task_ids:
            unexpected_runs.append(run_id)
        elif run_id in run_by_task:
            duplicate_runs.append(run_id)
        else:
            run_by_task[run_id] = run

    task_results = [_run_task(task, run_by_task.get(task["task_id"]), evidence_base, authorization_ok) for task in tasks]
    for row in task_results:
        if row["task_id"] in duplicate_runs:
            row["run_status"] = "duplicate"
            row["task_success"] = False
            row["evaluation_accepted"] = False
            row["readiness_blockers"].append("multiple run records make this task result ambiguous")
    blockers: list[str] = []
    if not authorization_ok:
        blockers.append("fixture.authorization.evaluation_permission must confirm authorized_local or authorized_public")
    if unexpected_runs:
        blockers.append("unexpected run task identifiers are present")
    if duplicate_runs:
        blockers.append("duplicate run task identifiers are present")
    missing_count = sum(result["run_status"] == "missing" for result in task_results)
    incomplete_metadata_count = sum(bool(result.get("missing_run_metadata_fields")) for result in task_results)
    if missing_count:
        blockers.append(f"{missing_count} of {len(tasks)} frozen tasks have no run record")
    if incomplete_metadata_count:
        blockers.append(f"{incomplete_metadata_count} task rows have missing run metadata")
    if any(not row["evaluation_accepted"] for row in task_results):
        blockers.append("one or more task records do not satisfy independent acceptance")

    return {
        "schema": REPORT_SCHEMA,
        "method_version": METHOD_VERSION,
        "fixture": {"fixture_id": fixture["fixture_id"], "version": fixture["version"], "evaluation_permission": auth_status or "unknown"},
        "denominator": len(tasks),
        "summary": {
            "runs_present": len(run_by_task),
            "runs_missing": missing_count,
            "runs_duplicate": len(duplicate_runs),
            "runs_unexpected": len(unexpected_runs),
            "runs_with_missing_metadata": incomplete_metadata_count,
            "tasks_successful": sum(row["task_success"] for row in task_results),
            "evaluations_accepted": sum(row["evaluation_accepted"] for row in task_results),
            "tool_calls_attempted": sum(row["tool_call_summary"]["attempted"] for row in task_results),
            "tool_calls_succeeded": sum(row["tool_call_summary"]["succeeded"] for row in task_results),
            "tool_calls_failed_or_unknown": sum(row["tool_call_summary"]["failed_or_unknown"] for row in task_results),
            "tool_calls_denied": sum(sum(call.get("status") == "denied" for call in row["tool_call_trace"]) for row in task_results),
            "tool_policy_violations": sum(len(row["policy_compliance"]["violations"]) for row in task_results),
        },
        "run_id": None,
        "publish_state": "blocked",
        "readiness_blockers": blockers,
        "duplicate_run_task_ids": duplicate_runs,
        "unexpected_run_task_ids": unexpected_runs,
        "tasks": task_results,
        "score": None,
        "score_policy": "No weighted score or threshold is defined by the source evidence.",
    }


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read JSON input {path}: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    audit = subparsers.add_parser("audit", help="evaluate imported run records")
    audit.add_argument("--input", required=True, type=Path, help="versioned JSON run record")
    audit.add_argument("--output", required=True, type=Path, help="JSON report destination")
    args = parser.parse_args(argv)

    try:
        input_path = args.input.resolve(strict=True)
        _require(input_path.is_file(), "input must be a file")
        document = _read_json(input_path)
        report = evaluate(document, input_path.parent)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(f"evaluation failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"report": str(args.output), "denominator": report["denominator"], "summary": report["summary"], "publish_state": report["publish_state"]}, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
