#!/usr/bin/env python3
"""Analyze normalized per-request traces without calling a model service."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re
import statistics
import sys

SCHEMA = "model-stability-trace.v1"
REPORT_SCHEMA = "model-stability-report.v1"
INFRA_STATUSES = {408, 425, 429}
ALLOWED_COMPLETE_STATES = {"completed", "end_turn", "succeeded", "done"}
NON_TERMINAL_STATES = {"empty", "incomplete", "truncated", "usage_only", "started", "streaming"}


def reject_symlink_path(path: Path) -> None:
    path = path.absolute()
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError(f"symlink path is not accepted: {path}")


def read_document(path: Path) -> dict:
    reject_symlink_path(path)
    value = json.loads(path.read_text(encoding="utf-8"),
                       parse_constant=lambda item: (_ for _ in ()).throw(
                           ValueError(f"non-finite JSON value: {item}")))
    if not isinstance(value, dict):
        raise ValueError("trace root must be a JSON object")
    return value


def _nonempty_string(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _integer(value, minimum=0) -> bool:
    return type(value) is int and value >= minimum


def _percentile(values: list[float], percentile: float):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(percentile * len(ordered)) - 1)]


def _request_failure(request: dict, complete_states: set[str]) -> list[str]:
    reasons = []
    status = request.get("http_status")
    if not _integer(status, 100) or status > 599:
        reasons.append("http_status_missing_or_invalid")
    elif not 200 <= status < 300:
        reasons.append("http_status_not_success")
    state = request.get("terminal_state")
    if not isinstance(state, str) or state not in complete_states:
        reasons.append("complete_terminal_state_missing")
    if request.get("transport") == "stream" and request.get("stream_done") is not True:
        reasons.append("stream_terminal_marker_missing")
    if not _integer(request.get("final_content_bytes"), 1):
        reasons.append("final_content_missing")
    if not _integer(request.get("retry_count")) or request["retry_count"] != 0:
        reasons.append("client_retry_detected")
    return reasons


def _infra_error(request: dict) -> bool:
    status = request.get("http_status")
    return (request.get("infra_error") is True
            or (type(status) is int and (status in INFRA_STATUSES or status >= 500)))


def _within_target(value, tier: dict) -> bool:
    return _integer(value) and abs(value - tier["target_prompt_tokens"]) <= (
        tier["target_prompt_tokens"] * tier.get("token_tolerance", 0.05))


def _counts(records: list[dict]) -> dict:
    failed = sum(row["failed"] for row in records)
    retries = sum(row["retry_count"] for row in records if _integer(row["retry_count"]))
    return {"attempted": len(records), "succeeded": len(records) - failed,
            "failed": failed, "infra_errors": sum(row["infra_error"] for row in records),
            "without_retries": sum(row["retry_count"] == 0 and type(row["retry_count"]) is int
                                   for row in records),
            "with_retries": sum(_integer(row["retry_count"], 1) for row in records),
            "declared_retry_count": retries,
            "failures": [row for row in records if row["failed"]]}


def analyze(document: dict) -> dict:
    if document.get("schema") != SCHEMA:
        raise ValueError(f"unsupported trace schema, expected {SCHEMA}")
    run = document.get("run")
    requests = document.get("requests")
    if not isinstance(run, dict) or not isinstance(requests, list):
        raise ValueError("trace requires run object and requests array")

    required_run_fields = ("input_version", "sample_version", "sample_set_sha256", "service_id",
                           "model_id", "recorded_at", "task_version", "trace_ref")
    missing_run = [key for key in required_run_fields if not _nonempty_string(run.get(key))]
    sample_hash = run.get("sample_set_sha256")
    if _nonempty_string(sample_hash) and not re.fullmatch(r"[0-9a-fA-F]{64}", sample_hash):
        missing_run.append("sample_set_sha256_invalid")
    tiers = run.get("tiers")
    if not isinstance(tiers, list) or not tiers:
        raise ValueError("run.tiers must be a non-empty ordered array")
    complete_states = run.get("complete_terminal_states")
    if not isinstance(complete_states, list) or not complete_states or any(
            not _nonempty_string(state) or state not in ALLOWED_COMPLETE_STATES
            or state in NON_TERMINAL_STATES for state in complete_states):
        raise ValueError("run.complete_terminal_states must use normalized complete states only")

    tier_by_id = {}
    for tier in tiers:
        if not isinstance(tier, dict) or not _nonempty_string(tier.get("id")):
            raise ValueError("every tier needs a non-empty id")
        tier_id = tier["id"]
        if tier_id in tier_by_id:
            raise ValueError(f"duplicate tier id: {tier_id}")
        case_count = tier.get("case_count")
        repetitions = tier.get("repetitions_per_case")
        target_attempts = tier.get("target_attempts")
        if not _integer(case_count, 1) or not _integer(repetitions, 1):
            raise ValueError(f"tier {tier_id} needs positive case_count and repetitions_per_case")
        if not _integer(target_attempts, 1) or case_count * repetitions != target_attempts:
            raise ValueError(f"tier {tier_id} target_attempts must equal case_count times repetitions_per_case")
        if case_count != 5 or repetitions != 4 or target_attempts != 20:
            raise ValueError(f"tier {tier_id} formal sampling is five cases repeated four times")
        if type(tier.get("required")) is not bool or type(tier.get("extension")) is not bool:
            raise ValueError(f"tier {tier_id} needs boolean required and extension fields")
        calibration_attempts = tier.get("calibration_attempts")
        if not _integer(calibration_attempts, 1) or calibration_attempts > 3:
            raise ValueError(f"tier {tier_id} calibration_attempts must be 1 to 3")
        target = tier.get("target_prompt_tokens")
        tolerance = tier.get("token_tolerance", 0.05)
        if not _integer(target, 1):
            raise ValueError(f"tier {tier_id} needs measured target_prompt_tokens")
        if type(tolerance) not in (int, float) or not 0 < tolerance <= 0.05:
            raise ValueError(f"tier {tier_id} token_tolerance must be in (0, 0.05]")
        tier_by_id[tier_id] = tier

    order = {tier_id: position for position, tier_id in enumerate(tier_by_id)}
    rows = {tier_id: [] for tier_id in tier_by_id}
    calibration_rows = {tier_id: [] for tier_id in tier_by_id}
    auxiliary_rows = {tier_id: [] for tier_id in tier_by_id}
    cases = {tier_id: {} for tier_id in tier_by_id}
    tier_issues = {tier_id: [] for tier_id in tier_by_id}
    protocol_issues = []
    request_ids = set()
    last_tier = -1
    last_finished_ms = None
    stopped_at = None
    for index, request in enumerate(requests):
        if not isinstance(request, dict):
            raise ValueError(f"request {index + 1} must be an object")
        tier_id = request.get("tier_id")
        if tier_id not in tier_by_id:
            raise ValueError(f"request {index + 1} refers to unknown tier")
        phase = request.get("phase")
        if phase not in ("formal", "calibration", "health", "readiness", "preparation"):
            raise ValueError(f"request {index + 1} needs an explicit recognized phase")
        tier_index = order[tier_id]
        if tier_index < last_tier:
            tier_issues[tier_id].append({"code": "tier_order_violation", "request_id": request.get("request_id")})
        last_tier = max(last_tier, tier_index)
        if stopped_at is not None and tier_index >= stopped_at:
            tier_issues[tier_id].append({"code": "request_after_first_failure", "request_id": request.get("request_id"),
                                         "tier_id": tier_id})
        if not _nonempty_string(request.get("request_id")):
            raise ValueError(f"request {index + 1} needs request_id")
        request_id = request["request_id"]
        if request_id in request_ids:
            tier_issues[tier_id].append({"code": "duplicate_request_id", "request_id": request_id,
                                         "tier_id": tier_id})
        request_ids.add(request_id)
        if phase == "formal":
            calibration = calibration_rows[tier_id]
            if not calibration or calibration[-1]["failed"] or not _within_target(
                    calibration[-1]["prompt_tokens"], tier_by_id[tier_id]):
                tier_issues[tier_id].append({"code": "formal_before_calibration",
                                             "request_id": request_id, "tier_id": tier_id})
            if not _nonempty_string(request.get("case_id")):
                raise ValueError(f"request {index + 1} needs case_id")
            case_id = request["case_id"]
            seen_repeats = cases[tier_id].setdefault(case_id, set())
            repeat_index = request.get("repeat_index")
            if not _integer(repeat_index, 1) or repeat_index > tier_by_id[tier_id]["repetitions_per_case"]:
                tier_issues[tier_id].append({"code": "repeat_index_invalid", "request_id": request_id,
                                             "tier_id": tier_id})
            elif repeat_index in seen_repeats:
                tier_issues[tier_id].append({"code": "duplicate_case_repeat", "request_id": request_id,
                                             "tier_id": tier_id})
            else:
                seen_repeats.add(repeat_index)
        elif phase == "calibration":
            calibration = calibration_rows[tier_id]
            if rows[tier_id]:
                tier_issues[tier_id].append({"code": "calibration_after_formal", "request_id": request_id})
            if calibration and not calibration[-1]["failed"] and _within_target(
                    calibration[-1]["prompt_tokens"], tier_by_id[tier_id]):
                tier_issues[tier_id].append({"code": "calibration_after_target_reached", "request_id": request_id})
            if calibration and not _integer(calibration[-1]["prompt_tokens"], 1):
                tier_issues[tier_id].append({"code": "calibration_after_invalid_usage", "request_id": request_id})
            if request.get("attempt") != len(calibration) + 1 or type(request.get("attempt")) is not int:
                tier_issues[tier_id].append({"code": "calibration_attempt_index_invalid", "request_id": request_id})
        if request.get("transport") not in ("stream", "nonstream"):
            raise ValueError(f"request {index + 1} transport must be stream or nonstream")
        elapsed = request.get("elapsed_ms")
        started = request.get("started_at_ms")
        finished = request.get("finished_at_ms")
        if not _integer(elapsed) or not _integer(started) or not _integer(finished):
            tier_issues[tier_id].append({"code": "request_timing_missing_or_invalid",
                                          "request_id": request["request_id"], "tier_id": tier_id})
        elif finished - started != elapsed:
            tier_issues[tier_id].append({"code": "request_elapsed_conflict",
                                          "request_id": request["request_id"], "tier_id": tier_id})
        if last_finished_ms is not None and _integer(started) and started < last_finished_ms:
            tier_issues[tier_id].append({"code": "requests_not_serial",
                                          "request_id": request["request_id"], "tier_id": tier_id})
        if _integer(finished):
            last_finished_ms = max(last_finished_ms or 0, finished)
        for token_key in ("prompt_tokens", "completion_tokens"):
            if not _integer(request.get(token_key)):
                tier_issues[tier_id].append({"code": f"{token_key}_missing_or_invalid",
                                              "request_id": request["request_id"], "tier_id": tier_id})
        reasons = _request_failure(request, set(complete_states))
        if "client_retry_detected" in reasons:
            tier_issues[tier_id].append({"code": "client_retry_detected", "request_id": request_id})
        row = {"request_id": request_id, "case_id": request.get("case_id"), "phase": phase,
               "retry_count": request.get("retry_count"), "http_status": request.get("http_status"),
               "terminal_state": request.get("terminal_state"), "stream_done": request.get("stream_done"),
               "failed": bool(reasons), "failure_reasons": reasons,
               "infra_error": _infra_error(request), "elapsed_ms": elapsed,
               "prompt_tokens": request.get("prompt_tokens"),
               "completion_tokens": request.get("completion_tokens")}
        destination = rows if phase == "formal" else (
            calibration_rows if phase == "calibration" else auxiliary_rows)
        destination[tier_id].append(row)
        if reasons and phase in ("formal", "calibration") and stopped_at is None:
            stopped_at = tier_index

    for tier_id, tier in tier_by_id.items():
        if len(cases[tier_id]) != tier["case_count"]:
            tier_issues[tier_id].append({"code": "case_count_mismatch", "tier_id": tier_id,
                                         "expected": tier["case_count"], "observed": len(cases[tier_id])})
        for case_id, repeats in cases[tier_id].items():
            if len(repeats) != tier["repetitions_per_case"]:
                tier_issues[tier_id].append({"code": "case_repeat_count_mismatch", "tier_id": tier_id,
                                             "case_id": case_id, "expected": tier["repetitions_per_case"],
                                             "observed": len(repeats)})

    if not _integer(run.get("client_retries")) or run["client_retries"] != 0:
        protocol_issues.append({"code": "client_retries_not_zero"})
    if not _integer(run.get("concurrency"), 1) or run["concurrency"] != 1:
        protocol_issues.append({"code": "concurrency_not_serial"})

    tier_results = []
    for tier_id, tier in tier_by_id.items():
        records = rows[tier_id]
        attempted = len(records)
        failed = sum(item["failed"] for item in records)
        succeeded = attempted - failed
        prompt_values = [item["prompt_tokens"] for item in records if _integer(item["prompt_tokens"])]
        completion_values = [item["completion_tokens"] for item in records if _integer(item["completion_tokens"])]
        latencies = [item["elapsed_ms"] for item in records if _integer(item["elapsed_ms"])]
        target_attempts = tier["target_attempts"]
        target = tier["target_prompt_tokens"]
        tolerance = tier.get("token_tolerance", 0.05)
        calibration = calibration_rows[tier_id]
        if len(calibration) != tier["calibration_attempts"]:
            tier_issues[tier_id].append({"code": "calibration_count_mismatch", "tier_id": tier_id,
                                         "expected": tier["calibration_attempts"], "observed": len(calibration)})
        calibration_passed = (bool(calibration) and len(calibration) == tier["calibration_attempts"]
                              and not any(item["failed"] for item in calibration)
                              and _within_target(calibration[-1]["prompt_tokens"], tier))
        calibrated = (calibration_passed and bool(prompt_values) and len(prompt_values) == attempted
                      and all(_within_target(value, tier) for value in prompt_values))
        passed = attempted == target_attempts and attempted == succeeded and calibrated and not tier_issues[tier_id] and not protocol_issues
        state = "passed" if passed else ("failed" if failed else "blocked")
        tier_results.append({
            "id": tier_id,
            "required": tier["required"],
            "extension": tier["extension"],
            "target_attempts": target_attempts,
            "case_count": tier["case_count"],
            "repetitions_per_case": tier["repetitions_per_case"],
            "attempted": attempted,
            "succeeded": succeeded,
            "failed": failed,
            "infra_errors": sum(item["infra_error"] for item in records),
            "retry_accounting": {key: value for key, value in _counts(records).items()
                                 if key in ("without_retries", "with_retries", "declared_retry_count")},
            "calibration": {**_counts(calibration), "expected_attempts": tier["calibration_attempts"],
                            "prompt_tokens": [item["prompt_tokens"] for item in calibration],
                            "passed": calibration_passed},
            "excluded_requests": _counts(auxiliary_rows[tier_id]),
            "prompt_tokens_range": [min(prompt_values), max(prompt_values)] if prompt_values else None,
            "completion_tokens_range": [min(completion_values), max(completion_values)] if completion_values else None,
            "prompt_token_target": target,
            "prompt_token_tolerance": tolerance,
            "prompt_tokens_calibrated": calibrated,
            "latency_ms": {"median": statistics.median(latencies) if latencies else None,
                           "p95": _percentile(latencies, 0.95), "max": max(latencies) if latencies else None},
            "failures": [item for item in records if item["failed"]],
            "protocol_issues": tier_issues[tier_id],
            "state": state,
        })

    required_results = [item for item in tier_results if item["required"]]
    required_passed = bool(required_results) and all(item["state"] == "passed" for item in required_results)
    state = "passed" if required_passed else ("failed" if any(item["failed"] for item in required_results) else "blocked")
    if missing_run:
        state = "blocked"
    return {
        "schema": REPORT_SCHEMA,
        "state": state,
        "familiar_run_id": None,
        "run": {key: run.get(key) for key in required_run_fields},
        "required_tiers_passed": required_passed and not missing_run,
        "missing_run_fields": missing_run,
        "protocol_issues": protocol_issues,
        "total_recorded_attempts": len(requests),
        "formal_attempts": sum(len(items) for items in rows.values()),
        "calibration_attempts": sum(len(items) for items in calibration_rows.values()),
        "excluded_attempts": sum(len(items) for items in auxiliary_rows.values()),
        "tiers": tier_results,
        "limitations": ["Trace analysis only; this script did not call a service or create a Familiar run.",
                         "Stability does not establish answer quality."],
    }


def markdown_report(report: dict) -> str:
    lines = ["# Model service stability report", "", f"State: {report['state']}",
             f"Familiar run id: {report['familiar_run_id']}", ""]
    run = report["run"]
    for label, field in (("Service", "service_id"), ("Model", "model_id"),
                         ("Recorded at", "recorded_at"), ("Task version", "task_version"),
                         ("Trace reference", "trace_ref"), ("Input version", "input_version"),
                         ("Sample version", "sample_version"), ("Sample SHA256", "sample_set_sha256")):
        lines.append(f"{label}: {run.get(field) or 'missing'}")
    lines.extend(["", "## Tiers", ""])
    for tier in report["tiers"]:
        latency = tier["latency_ms"]
        lines.extend([f"### {tier['id']}", "",
                      f"State: {tier['state']}",
                      f"Attempted/succeeded/failed: {tier['attempted']}/{tier['succeeded']}/{tier['failed']}",
                      f"Expected attempts: {tier['target_attempts']} ({tier['case_count']} cases x {tier['repetitions_per_case']} repeats)",
                      f"Infrastructure errors: {tier['infra_errors']}",
                      f"Retry accounting: {tier['retry_accounting']}",
                      f"Calibration: {tier['calibration']}",
                      f"Excluded preparation/health/readiness: {tier['excluded_requests']}",
                      f"Prompt tokens range: {tier['prompt_tokens_range']}",
                      f"Completion tokens range: {tier['completion_tokens_range']}",
                      f"Latency ms median/p95/max: {latency['median']}/{latency['p95']}/{latency['max']}",
                      f"Prompt tokens calibrated: {tier['prompt_tokens_calibrated']}"])
        for failure in tier["failures"]:
            lines.append(f"Failure {failure['request_id']} ({failure['case_id']}): {', '.join(failure['failure_reasons'])}")
        for issue in tier["protocol_issues"]:
            lines.append(f"Protocol issue: {issue['code']} ({issue.get('request_id', '')})")
        lines.append("")
    if report["missing_run_fields"]:
        lines.append("Missing run fields: " + ", ".join(report["missing_run_fields"]))
    if report["protocol_issues"]:
        lines.append("Protocol issues:")
        lines.extend(f"- {issue['code']}: {issue.get('request_id', '')}" for issue in report["protocol_issues"])
    lines.extend(["", "## Limitations", ""])
    lines.extend(f"- {item}" for item in report["limitations"])
    return "\n".join(lines) + "\n"


def write_report(path: Path, content: str) -> None:
    reject_symlink_path(path)
    if not path.parent.is_dir():
        raise ValueError(f"output directory does not exist: {path.parent}")
    path.write_text(content, encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="normalized authorized trace JSON")
    parser.add_argument("--output", type=Path, required=True, help="private JSON report path")
    parser.add_argument("--markdown", type=Path, required=True, help="private Markdown report path")
    args = parser.parse_args(argv)
    try:
        paths = {args.input.resolve(), args.output.resolve(), args.markdown.resolve()}
        if len(paths) != 3:
            raise ValueError("input, JSON output and Markdown output paths must differ")
        report = analyze(read_document(args.input))
        write_report(args.output, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        write_report(args.markdown, markdown_report(report))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"state": report["state"], "output": str(args.output),
                      "markdown": str(args.markdown), "familiar_run_id": None}, ensure_ascii=False))
    return 0 if report["required_tiers_passed"] and not report["protocol_issues"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
