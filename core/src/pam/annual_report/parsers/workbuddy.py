"""WorkBuddy projects：正文按真人请求，账单按模型调用，两者不一一对应。"""
from __future__ import annotations

from pathlib import Path

from ...agent_ingest.parse import WORKBUDDY_TYPES, workbuddy_text
from ..types import Session, Usage, UsageEvidence
from .common import year_window
from .jsonl_generic import Ledger, iter_rows, num


def _details(raw: dict, *names: str):
    for name in names:
        value = raw.get(name)
        yield from value[:1] if isinstance(value, list) else (value,)


def _usage(raw: dict) -> Usage | None:
    prompt = num(raw, "inputTokens", "prompt_tokens", "input_tokens")
    output = num(raw, "outputTokens", "completion_tokens", "output_tokens")
    if prompt is None and output is None:
        return None
    total = num(raw, "totalTokens")
    if total is not None and total >= (prompt or output or 0):
        if prompt is None:
            prompt = total - output
        elif output is None:
            output = total - prompt
    reads = [num(raw, key) for key in ("cache_read_input_tokens", "prompt_cache_hit_tokens", "cached_tokens")]
    reads.extend(num(detail, "cached_tokens", "cachedTokens") for detail in
                 _details(raw, "prompt_tokens_details", "inputTokensDetails", "input_tokens_details"))
    read = max((value for value in reads if value is not None and value <= (prompt or 0)), default=None)
    writes = [num(raw, key) for key in ("prompt_cache_write_tokens", "cache_creation_input_tokens")]
    write = max((value for value in writes if value is not None and value <= (prompt or 0) - (read or 0)), default=None)
    reasoning = max((num(detail, "reasoning_tokens", "reasoningTokens") or 0 for detail in
                     _details(raw, "completion_tokens_details", "outputTokensDetails", "output_tokens_details")), default=0)
    dims = dict(input=prompt, cached_input=read, cache_write=write, output=output)
    evidence = UsageEvidence(parser="workbuddy", reported=tuple(key for key, val in dims.items() if val is not None),
                             derived=("input",) if read or write else (), cache_in_input=True, raw_input=prompt)
    return Usage(input=(prompt or 0) - (read or 0) - (write or 0), cached_input=read or 0,
                 cache_write=write or 0, output=output or 0, reasoning=min(output or 0, reasoning), evidence=evidence)


def billing_event(row: dict, index: int) -> tuple[str, str, Usage | None] | None:
    """两条采集路径共用事件身份。messageId 和 requestId 可能跨调用复用。"""
    kind = row.get("type")
    assistant = kind == "message" and row.get("role") == "assistant"
    provider = row.get("providerData") if isinstance(row.get("providerData"), dict) else {}
    message = row.get("message") if isinstance(row.get("message"), dict) else {}
    candidates = (provider.get("usage"), provider.get("rawUsage"), row.get("usage"),
                  row.get("rawUsage"), message.get("usage"), row if kind == "model-usage" else None)
    usage = next((value for raw in candidates if isinstance(raw, dict) and (value := _usage(raw))), None)
    raw = provider.get("rawUsage")
    if isinstance(raw, dict):
        prompt, output, hit, miss, total = (num(raw, field) for field in (
            "prompt_tokens", "completion_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens", "total_tokens"))
        if (None not in (prompt, output, hit, miss, total) and prompt == hit + miss
                and total == prompt + output and (usage is None or total > usage.total)):
            usage = _usage(raw)
    if usage is None and not (assistant or kind in ("model-usage", "function_call")):
        return None
    event = row.get("id")
    key = f"id:{event!r}" if type(event) in (str, int) and event != "" else f"line:{index}"
    model = next((name.strip() for name in (provider.get("model"), provider.get("requestModelId"), row.get("model"))
                  if isinstance(name, str) and name.strip()), "")
    return key, model, usage


def parse(source, path: Path, *, year: int, tz=None) -> list[Session]:
    start, end = year_window(year, tz)
    ledger = Ledger.of(source, path, path.stem)
    cwds = set()
    for index, row in enumerate(iter_rows(path)):
        stamp = row.get("timestamp")
        if type(stamp) is not int or not start * 1000 <= stamp < end * 1000:
            continue
        kind = row.get("type")
        if kind not in WORKBUDDY_TYPES:
            continue
        if isinstance(row.get("sessionId"), str):
            ledger.note_sid(row["sessionId"])
        if isinstance(row.get("cwd"), str) and row["cwd"]:
            cwds.add(row["cwd"])
            ledger.note_cwd(row["cwd"])
        if kind == "session-meta":
            continue
        ts = stamp / 1000
        text = workbuddy_text(row)
        if kind == "message" and row.get("role") == "user":
            if text:
                ledger.user(ts, text)
                ledger.saw += 1
        assistant = kind == "message" and row.get("role") == "assistant"
        event = billing_event(row, index)
        if event is None:
            continue
        key, model, usage = event
        ledger.note_model(model)
        ledger.observe_assistant(key=key, usage=usage, model=model)
        if usage is not None:
            ledger.receipt_times.setdefault(key, ts)
        if (assistant and text) or usage is not None:
            ledger.saw += 1
            ledger.assistant(ts, text if assistant else "")
    session = ledger.session()
    if session is None:
        return []
    session.activity_cwds = tuple(sorted(cwds))
    return [session]
