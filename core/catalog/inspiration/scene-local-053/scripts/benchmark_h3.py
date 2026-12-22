#!/usr/bin/env python3
# What: measure one authorized H3 text case against an OpenAI-compatible endpoint.
# Run: python -I scripts/benchmark_h3.py --suite SUITE.json --case-id ID --fresh-service-note NOTE --output report.json.
# Needs: Python standard library, approved fixture, isolated service, and API key in the configured environment variable.
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

VERSION = "h3-inference-benchmark@1"
HISTORY_BOUNDARY = (
    "The recorded historical source measures H3 video generation and has no text completion-token usage or context tiers. "
    "It is not comparable to this text benchmark."
)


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
        raise ValueError("suite must be a regular non-symlink file")
    return json.loads(path.read_text(encoding="utf-8"), parse_constant=reject_constant,
                      parse_float=finite_float, object_pairs_hook=reject_duplicate_keys)


def _positive_int(value, label, allow_zero=False):
    low = 0 if allow_zero else 1
    if type(value) is not int or value < low:
        raise ValueError(f"{label} must be an integer >= {low}")


def validate_suite(suite):
    if not isinstance(suite, dict) or suite.get("schema_version") != 1:
        raise ValueError("unsupported suite schema_version")
    study = suite.get("study")
    cases = suite.get("cases")
    if not isinstance(study, dict) or not isinstance(cases, list) or not cases:
        raise ValueError("suite needs study metadata and cases")
    for key in ("id", "model", "endpoint", "auth_env", "parameters", "fixture",
                "warmup_repeats", "measurement_repeats", "timeout_seconds"):
        if key not in study:
            raise ValueError(f"study is missing {key}")
    if not isinstance(study["id"], str) or not study["id"].strip():
        raise ValueError("study id must be nonempty")
    model = study["model"]
    if not isinstance(model, dict) or any(not isinstance(model.get(k), str) or not model[k].strip()
                                          for k in ("name", "version")):
        raise ValueError("model name and version must be explicit; use 'unknown' when unreported")
    if not isinstance(study["auth_env"], str) or not study["auth_env"].strip():
        raise ValueError("auth_env must name an environment variable")
    endpoint = urlsplit(study["endpoint"] if isinstance(study["endpoint"], str) else "")
    if endpoint.scheme not in ("https", "http") or not endpoint.hostname or endpoint.username or endpoint.password \
            or endpoint.query or endpoint.fragment or not endpoint.path.endswith("/chat/completions"):
        raise ValueError("endpoint must be an OpenAI-compatible chat/completions URL without userinfo, query, or fragment")
    try:
        endpoint.port
    except ValueError:
        raise ValueError("endpoint port is invalid") from None
    if endpoint.scheme == "http" and endpoint.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("non-loopback endpoints must use HTTPS")
    parameters = study["parameters"]
    if not isinstance(parameters, dict) or not ({"max_tokens", "max_completion_tokens"} & set(parameters)):
        raise ValueError("parameters must set max_tokens or max_completion_tokens")
    if {"model", "messages", "stream", "stream_options"} & set(parameters):
        raise ValueError("model, messages, stream, and stream_options are controlled by the runner")
    for key in ("max_tokens", "max_completion_tokens"):
        if key in parameters:
            _positive_int(parameters[key], key)
    fixture = study["fixture"]
    if not isinstance(fixture, dict) or any(not isinstance(fixture.get(k), str) or not fixture[k].strip()
                                            for k in ("id", "version", "permission")):
        raise ValueError("fixture id, version, and permission must be recorded")
    if fixture["permission"] != "approved_for_model_submission":
        raise ValueError("fixture is not approved for model submission")
    _positive_int(study["warmup_repeats"], "warmup_repeats", allow_zero=True)
    _positive_int(study["measurement_repeats"], "measurement_repeats")
    timeout = study["timeout_seconds"]
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout_seconds must be finite and positive")

    ids = set()
    for case in cases:
        if not isinstance(case, dict) or any(key not in case for key in (
                "id", "context_tier", "target_prompt_tokens", "tolerance_tokens", "messages")):
            raise ValueError("each case needs id, context_tier, target_prompt_tokens, tolerance_tokens, and messages")
        if any(not isinstance(case[key], str) or not case[key].strip() for key in ("id", "context_tier")):
            raise ValueError("case id and context_tier must be nonempty strings")
        if case["id"] in ids:
            raise ValueError("case ids must be unique")
        ids.add(case["id"])
        _positive_int(case["target_prompt_tokens"], "target_prompt_tokens")
        _positive_int(case["tolerance_tokens"], "tolerance_tokens", allow_zero=True)
        messages = case["messages"]
        if not isinstance(messages, list) or not messages:
            raise ValueError("case messages must be a nonempty list")
        for message in messages:
            if not isinstance(message, dict) or message.get("role") not in ("system", "user", "assistant") \
                    or not isinstance(message.get("content"), str):
                raise ValueError("messages must use system/user/assistant roles and string content")
    return study


def _valid_count(value):
    return type(value) is int and value >= 0


def _usage(value):
    if not isinstance(value, dict):
        return None
    prompt = value.get("prompt_tokens")
    completion = value.get("completion_tokens")
    total = value.get("total_tokens")
    if not _valid_count(prompt) or not _valid_count(completion):
        return None
    if total is not None and (not _valid_count(total) or total != prompt + completion):
        return None
    return {"prompt_tokens": prompt, "completion_tokens": completion,
            "total_tokens": total if total is not None else prompt + completion}


def parse_sse(lines, clock):
    output_parts = []
    first_output_at = None
    last_output_at = None
    usage = None
    cached_prompt_tokens = None
    response_model = None
    finish_reason = None
    done = False
    for raw_line in lines:
        if not raw_line.startswith(b"data:"):
            continue
        raw_data = raw_line[5:].strip()
        if raw_data == b"[DONE]":
            done = True
            break
        try:
            chunk = json.loads(raw_data.decode("utf-8"), parse_constant=reject_constant,
                               object_pairs_hook=reject_duplicate_keys)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            raise ValueError("malformed SSE data") from None
        if not isinstance(chunk, dict):
            raise ValueError("SSE event must be an object")
        if "error" in chunk:
            raise ValueError("provider returned an SSE error event")
        if isinstance(chunk.get("model"), str):
            response_model = chunk["model"]
        if chunk.get("usage") is not None:
            usage = _usage(chunk["usage"])
            details = chunk["usage"].get("prompt_tokens_details") if isinstance(chunk["usage"], dict) else None
            cached = details.get("cached_tokens") if isinstance(details, dict) else None
            cached_prompt_tokens = cached if _valid_count(cached) else None
        choices = chunk.get("choices", [])
        if not isinstance(choices, list):
            raise ValueError("malformed SSE choices")
        for choice in choices:
            if not isinstance(choice, dict):
                raise ValueError("malformed SSE choice")
            if choice.get("finish_reason") is not None:
                finish_reason = choice["finish_reason"]
            delta = choice.get("delta")
            if delta is not None and not isinstance(delta, dict):
                raise ValueError("malformed SSE delta")
            content = (delta or {}).get("content")
            if isinstance(content, str) and content:
                now = clock()
                if first_output_at is None:
                    first_output_at = now
                last_output_at = now
                output_parts.append(content)
    if not done:
        raise ValueError("SSE stream ended without [DONE]")
    output = "".join(output_parts).encode("utf-8")
    generation_seconds = None
    if first_output_at is not None and last_output_at is not None and last_output_at > first_output_at:
        generation_seconds = last_output_at - first_output_at
    return {
        "output_sha256": hashlib.sha256(output).hexdigest(),
        "output_characters": len(output.decode("utf-8")),
        "first_output_at": first_output_at,
        "last_output_at": last_output_at,
        "generation_seconds": generation_seconds,
        "usage": usage,
        "cached_prompt_tokens": cached_prompt_tokens,
        "response_model": response_model,
        "finish_reason": finish_reason,
    }


def _request_once(study, case, key, attempt_kind, condition, cold_note):
    model = study["model"]["name"]
    body = {"model": model, "messages": case["messages"], **study["parameters"],
            "stream": True, "stream_options": {"include_usage": True}}
    encoded = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
    input_digest = hashlib.sha256(json.dumps(case["messages"], ensure_ascii=False, sort_keys=True,
                                            separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
    started = time.monotonic()
    base = {
        "case_id": case["id"], "context_tier": case["context_tier"], "condition": condition,
        "attempt_kind": attempt_kind, "cold_state_evidence": cold_note if condition == "cold" else None,
        "cold_state_verified_by_script": False if condition == "cold" else None,
        "requested_model": model, "model_version": study["model"]["version"],
        "fixture_id": study["fixture"]["id"], "fixture_version": study["fixture"]["version"],
        "input_sha256": input_digest, "target_prompt_tokens": case["target_prompt_tokens"],
        "tolerance_tokens": case["tolerance_tokens"], "http_status": None,
        "response_model": None, "finish_reason": None, "prompt_tokens": None,
        "completion_tokens": None, "total_tokens": None, "cached_prompt_tokens": None, "request_seconds": None,
        "time_to_first_output_seconds": None, "generation_seconds": None,
        "completion_tokens_per_second": None, "context_target_match": None,
        "output_sha256": None, "output_characters": None, "status": "failed", "error_code": None,
    }
    request = Request(study["endpoint"], data=encoded, headers={
        "Content-Type": "application/json", "Accept": "text/event-stream",
        "Authorization": f"Bearer {key}",
    }, method="POST")
    try:
        with urlopen(request, timeout=float(study["timeout_seconds"])) as response:
            base["http_status"] = response.status
            parsed = parse_sse(response, time.monotonic)
        base.update({
            "response_model": parsed["response_model"], "finish_reason": parsed["finish_reason"],
            "output_sha256": parsed["output_sha256"], "output_characters": parsed["output_characters"],
            "generation_seconds": parsed["generation_seconds"],
            "cached_prompt_tokens": parsed["cached_prompt_tokens"],
        })
        if parsed["first_output_at"] is not None:
            base["time_to_first_output_seconds"] = parsed["first_output_at"] - started
        usage = parsed["usage"]
        if usage is not None:
            base.update(prompt_tokens=usage["prompt_tokens"], completion_tokens=usage["completion_tokens"],
                        total_tokens=usage["total_tokens"])
            delta = abs(usage["prompt_tokens"] - case["target_prompt_tokens"])
            base["context_target_match"] = delta <= case["tolerance_tokens"]
        if parsed["output_characters"] == 0:
            base["error_code"] = "missing_output"
        elif not isinstance(parsed["finish_reason"], str) or not parsed["finish_reason"].strip():
            base["error_code"] = "missing_finish_reason"
        else:
            base["status"] = "completed"
            if parsed["generation_seconds"] and usage and usage["completion_tokens"] > 0:
                base["completion_tokens_per_second"] = usage["completion_tokens"] / parsed["generation_seconds"]
            if usage is None:
                base["error_code"] = "missing_actual_usage"
            elif parsed["generation_seconds"] is None:
                base["error_code"] = "missing_output_timing_interval"
    except HTTPError as error:
        base["http_status"] = error.code
        base["error_code"] = f"http_{error.code}"
    except (URLError, TimeoutError, OSError):
        base["error_code"] = "connection_or_timeout"
    except ValueError:
        base["error_code"] = "invalid_stream"
    finally:
        base["request_seconds"] = time.monotonic() - started
    return base


def _median(values):
    return statistics.median(values) if values else None


def summarize(records, cases, study):
    grouped = defaultdict(list)
    for row in records:
        if row["attempt_kind"].startswith("measurement"):
            grouped[(row["case_id"], row["condition"])].append(row)
    tiers = []
    for case in cases:
        for condition in ("cold", "warm"):
            rows = grouped.get((case["id"], condition), [])
            completed = [row for row in rows if row["status"] == "completed"]
            token_rows = [row for row in rows if row["completion_tokens"] is not None]
            throughput_rows = [row for row in rows if row["completion_tokens_per_second"] is not None]
            context_rows = [row for row in rows if row["context_target_match"] is not None]
            tiers.append({
                "case_id": case["id"], "condition": condition, "context_tier": case["context_tier"],
                "planned_measurements": 1 if condition == "cold" else study["measurement_repeats"],
                "attempted_measurements": len(rows), "completed_measurements": len(completed),
                "failed_measurements": sum(row["status"] != "completed" for row in rows),
                "missing_completion_token_count": len(rows) - len(token_rows),
                "throughput_denominator": len(throughput_rows),
                "context_match_denominator": len(context_rows),
                "context_matches": sum(row["context_target_match"] is True for row in context_rows),
                "cached_prompt_tokens": [row.get("cached_prompt_tokens") for row in rows],
                "median_time_to_first_output_seconds": _median(
                    [row.get("time_to_first_output_seconds") for row in completed
                     if row.get("time_to_first_output_seconds") is not None]),
                "median_prompt_tokens": _median([row["prompt_tokens"] for row in token_rows]),
                "median_completion_tokens": _median([row["completion_tokens"] for row in token_rows]),
                "median_request_seconds": _median([row["request_seconds"] for row in completed]),
                "median_completion_tokens_per_second": _median(
                    [row["completion_tokens_per_second"] for row in throughput_rows]),
            })
    return {
        "suite_id": study["id"], "suite_sha256": hashlib.sha256(
            json.dumps({"cases": cases, "study": study}, sort_keys=True, ensure_ascii=False,
                       separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest(),
        "measurement_count": sum(row["attempt_kind"].startswith("measurement") for row in records),
        "warmup_count": sum(row["condition"] == "warmup" for row in records),
        "groups": tiers,
        "context_scoring_scope": "actual prompt_tokens versus suite target and tolerance only; response quality is not scored",
        "historical_comparison": {"status": "not_comparable", "reason": HISTORY_BOUNDARY},
    }


def run_case(suite, study, case, key, fresh_service_note):
    records = [_request_once(study, case, key, "measurement_cold", "cold", fresh_service_note)]
    for index in range(study["warmup_repeats"]):
        records.append(_request_once(study, case, key, f"warmup_{index + 1}", "warmup", None))
    for index in range(study["measurement_repeats"]):
        records.append(_request_once(study, case, key, f"measurement_warm_{index + 1}", "warm", None))
    return {
        "schema_version": 1, "tool_version": VERSION, "run_id": None, "familiar_run_id": None,
        "run_kind": "local_model_service_measurement", "publish_state": "blocked",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "study": {key: study[key] for key in ("id", "model", "endpoint", "parameters", "fixture")},
        "cold_state_attestation": {"source": "operator", "note": fresh_service_note,
                                   "verified_by_script": False},
        "records": records, "summary": summarize(records, suite["cases"], study),
        "limitations": [
            "The runner does not restart or independently inspect the model service.",
            "A successful local endpoint call is not a Familiar run or integration acceptance.",
            "Historical H3 video measurements are not a text token/context baseline.",
        ],
    }


def write_report(output: Path, report):
    if output.is_symlink() or output.exists():
        raise ValueError("output already exists or is a symlink")
    if not output.parent.is_dir() or output.parent.is_symlink():
        raise ValueError("output parent must be an existing non-symlink directory")
    with output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", type=Path, required=True)
    parser.add_argument("--case-id", required=True)
    parser.add_argument("--fresh-service-note", required=True,
                        help="operator statement of the isolated service restart before the cold request")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        suite = load_json(args.suite)
        study = validate_suite(suite)
        case = next((item for item in suite["cases"] if item["id"] == args.case_id), None)
        if case is None:
            raise ValueError("case-id is not present in suite")
        if not args.fresh_service_note.strip():
            raise ValueError("fresh-service-note must not be empty")
        key = os.environ.get(study["auth_env"])
        if not key:
            raise ValueError(f"API key environment variable is missing: {study['auth_env']}")
        report = run_case(suite, study, case, key, args.fresh_service_note.strip())
        write_report(args.output, report)
    except (OSError, ValueError, StopIteration) as error:
        print(json.dumps({"status": "not_run_or_incomplete", "error": str(error)}, ensure_ascii=False),
              file=sys.stderr)
        return 2
    failed = sum(row["status"] != "completed" for row in report["records"])
    print(json.dumps({"status": "recorded", "familiar_run_id": None, "failed_records": failed,
                      "output": str(args.output)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
