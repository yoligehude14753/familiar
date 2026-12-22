#!/usr/bin/env python3
"""Record a model-stability-trace.v1 for one tier: up to 3 calibration requests, then 5 cases x 4 serial formal requests.

Usage:
  python3 -I record_trace.py --url http://127.0.0.1:18792/v1 --model <model> --text-file passage.txt \
      --service-id <id> --tier-id 512 --target-tokens 512 --output trace.json

Non-streaming, client retries 0, concurrency 1. Stops at the first failed calibration or formal request.
The trace is rewritten after every request so a partial run is never lost. No response bodies are stored.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

COMPLETE_STATES = ["completed", "end_turn", "succeeded", "done"]
# Five fixed cases: same calibrated passage, five different questions of similar length.
QUESTIONS = [
    "Summarize the passage in one short sentence.",
    "Name the main characters in one short sentence.",
    "State where the passage is set in one short sentence.",
    "Describe the main conflict in one short sentence.",
    "Describe the overall tone in one short sentence.",
]


def chat_url(url: str) -> str:
    url = url.rstrip("/")
    return url if url.endswith("/chat/completions") else url + "/chat/completions"


def nonstream_chat(url: str, model: str, prompt: str, max_tokens: int, timeout: float) -> dict:
    payload = {"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": max_tokens,
               "stream": False, "chat_template_kwargs": {"enable_thinking": False}}
    req = Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            status = resp.status
            data = json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        return {"http_status": exc.code, "terminal_state": "failed", "error": "http_error"}
    except (URLError, OSError, ValueError) as exc:
        return {"terminal_state": "failed", "error": f"network_error: {type(exc).__name__}: {exc}"}
    choice = (data.get("choices") or [{}])[0]
    content = (choice.get("message") or {}).get("content") or ""
    usage = data.get("usage") or {}
    # Only finish_reason=stop is a complete terminal state; length is truncation, anything else stays empty.
    terminal = {"stop": "completed", "length": "truncated"}.get(choice.get("finish_reason"), "empty")
    return {"http_status": status, "terminal_state": terminal, "final_content_bytes": len(content.encode("utf-8")),
            "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens")}


def ok(result: dict) -> bool:
    return (result.get("http_status") == 200 and result.get("terminal_state") in COMPLETE_STATES
            and (result.get("final_content_bytes") or 0) > 0)


def build_prompt(passage: str, question: str) -> str:
    return f"Read the passage and answer. {question}\n\nPassage:\n{passage}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", required=True, help="OpenAI-compatible base URL (…/v1) or …/chat/completions")
    parser.add_argument("--model", required=True)
    parser.add_argument("--text-file", type=Path, required=True, help="public-domain passage text")
    parser.add_argument("--output", type=Path, required=True, help="trace JSON path (must not exist)")
    parser.add_argument("--service-id", required=True)
    parser.add_argument("--task-version", default="v2")
    parser.add_argument("--tier-id", default="512")
    parser.add_argument("--target-tokens", type=int, default=512)
    parser.add_argument("--tolerance", type=float, default=0.05)
    parser.add_argument("--max-calibration", type=int, default=3, choices=(1, 2, 3))
    parser.add_argument("--max-tokens", type=int, default=64)
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--chars-per-token", type=float, default=4.0, help="initial guess, corrected by calibration")
    args = parser.parse_args()
    if args.output.exists():
        print(f"error: output exists: {args.output}", file=sys.stderr)
        return 1

    raw = args.text_file.read_bytes()
    text = raw.decode("utf-8")
    start = text.find("It is a truth universally")
    text = text[start:] if start >= 0 else text
    url = chat_url(args.url)
    tier = {"id": args.tier_id, "case_count": 5, "repetitions_per_case": 4, "target_attempts": 20,
            "calibration_attempts": 0, "required": True, "extension": False,
            "target_prompt_tokens": args.target_tokens, "token_tolerance": args.tolerance}
    trace = {"schema": "model-stability-trace.v1",
             "run": {"input_version": "record_trace.py-v2", "sample_version": args.text_file.name,
                     "sample_set_sha256": hashlib.sha256(raw).hexdigest(), "service_id": args.service_id,
                     "model_id": args.model, "recorded_at": datetime.now(timezone.utc).isoformat(),
                     "task_version": args.task_version, "trace_ref": args.output.name, "client_retries": 0,
                     "concurrency": 1, "complete_terminal_states": COMPLETE_STATES, "tiers": [tier]},
             "requests": []}
    run_start = time.monotonic()

    def send(record: dict, prompt: str) -> dict:
        started = int((time.monotonic() - run_start) * 1000)
        result = nonstream_chat(url, args.model, prompt, args.max_tokens, args.timeout)
        finished = int((time.monotonic() - run_start) * 1000)
        record.update({"retry_count": 0, "transport": "nonstream", "started_at_ms": started,
                       "finished_at_ms": finished, "elapsed_ms": finished - started,
                       **{k: v for k, v in result.items() if k != "error"}})
        if "error" in result:
            record["client_error"] = result["error"]
        trace["requests"].append(record)
        args.output.write_text(json.dumps(trace, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({k: record.get(k) for k in ("request_id", "http_status", "terminal_state", "prompt_tokens",
                                                     "completion_tokens", "elapsed_ms", "client_error")}),
              file=sys.stderr, flush=True)
        return result

    target, tol = args.target_tokens, args.target_tokens * args.tolerance
    chars = int(args.target_tokens * args.chars_per_token)
    overhead = None
    passage = None
    for attempt in range(1, args.max_calibration + 1):
        tier["calibration_attempts"] = attempt
        candidate = text[:chars]
        result = send({"phase": "calibration", "request_id": f"{tier['id']}-cal-{attempt}", "tier_id": tier["id"],
                       "attempt": attempt}, build_prompt(candidate, QUESTIONS[0]))
        actual = result.get("prompt_tokens")
        if not ok(result) or type(actual) is not int or actual <= 0:
            print("calibration request failed; stopping", file=sys.stderr)
            break
        if abs(actual - target) <= tol:
            passage = candidate
            break
        # Fixed overhead (template + instruction) is estimated from a 30-token floor; passage scales linearly.
        overhead = 30 if overhead is None else overhead
        chars = max(1, int(chars * (target - overhead) / max(1, actual - overhead)))
    args.output.write_text(json.dumps(trace, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    stopped = passage is None
    if not stopped:
        for index, question in enumerate(QUESTIONS, start=1):
            for repeat in range(1, 5):
                result = send({"phase": "formal", "request_id": f"{tier['id']}-case-{index}-r{repeat}",
                               "tier_id": tier["id"], "case_id": f"case-{index}", "repeat_index": repeat},
                              build_prompt(passage, question))
                if not ok(result):
                    print("formal request failed; stopping tier", file=sys.stderr)
                    stopped = True
                    break
            if stopped:
                break
    print(json.dumps({"output": str(args.output), "total_requests": len(trace["requests"]),
                      "calibrated_passage_chars": len(passage) if passage else None, "stopped": stopped},
                     ensure_ascii=False))
    return 0 if not stopped else 2


if __name__ == "__main__":
    sys.exit(main())
