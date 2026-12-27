import json
from datetime import datetime, timedelta, timezone

import pytest

from pam.agent_ingest.sources import AGENT_PARSERS, BY_ID, roots
from pam.annual_report import census, pricing
from pam.annual_report.parsers import iter_files, parse_file
from pam.annual_report.types import Usage

SOURCE = BY_ID["workbuddy"]
ZONE = timezone(timedelta(hours=8))
START = int(datetime(2026, 1, 1, tzinfo=ZONE).timestamp() * 1000)
RAW = {"prompt_tokens": 34743, "completion_tokens": 366, "total_tokens": 35109,
       "completion_tokens_details": {"reasoning_tokens": 290}, "prompt_tokens_details": {"cached_tokens": 9216},
       "prompt_cache_hit_tokens": 9216, "prompt_cache_miss_tokens": 25527, "cache_read_input_tokens": 0,
       "cache_creation_input_tokens": 0, "prompt_cache_write_tokens": 0, "credit": 0, "original_credit": 0.49}
CAMEL = {"requests": 1, "inputTokens": 34743, "outputTokens": 366, "totalTokens": 35109,
         "inputTokensDetails": [{"cached_tokens": 9216}], "outputTokensDetails": [{"reasoning_tokens": 290}]}


def write_log(path, *events):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n{broken\n" + "\n".join(json.dumps({"timestamp": START, **event}) for event in events))
    return path


def user(text, **provider):
    return {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}], "providerData": provider}


def read(path):
    return parse_file(SOURCE, path, year=2026, tz=ZONE)


def test_discovery_and_census_dedup(tmp_path, monkeypatch):
    monkeypatch.setenv("PAM_AGENT_HOME", str(tmp_path))
    assert AGENT_PARSERS["workbuddy"] == ("workbuddy",)
    for platform in ("win", "mac", "linux"):
        assert roots(SOURCE, platform, tmp_path, {}) == [tmp_path / ".workbuddy-ai/projects", tmp_path / ".workbuddy/projects"]
    assert SOURCE.accepts(r"C:\Users\fixture\.workbuddy-ai\projects\demo\file.jsonl")
    new, old = roots(SOURCE, h=tmp_path)
    paths = [write_log(root / "demo" / name, dict(user(name), sessionId=sid)) for root, name, sid in
             ((new, "one.jsonl", "shared"), (old, "copy.jsonl", "shared"), (old, "other.jsonl", "unique"))]
    for extra in ("one.meta.json", "one.file-rollback.ndjson", "sessions/pid.json", "traces/span.jsonl",
                  "workspace/aux.jsonl", "audit-log/log.jsonl", "tool-results/tool.jsonl"):
        write_log(new / "demo" / extra, user("ignored"))
    files = list(iter_files(tmp_path, since=0, until=float("inf"), only_source_ids=None))
    assert files == [(SOURCE, path) for path in paths]
    assert not list(iter_files(tmp_path, since=0, until=float("inf"), disabled=frozenset({"workbuddy"}), only_source_ids=None))
    for _ in range(2):
        sessions = census._collect(files, year=2026, tz_name="Asia/Shanghai", workers=1, progress=None,
                                   cache=str(tmp_path / "scan.sqlite"))
        assert [session.path for session in sessions] == [str(paths[0]), str(paths[2])]


def test_per_call_and_text(tmp_path):
    provider = {"model": "hy4-flash-free", "requestModelName": "Alias", "messageId": "shared", "stepSeq": 0, "rawUsage": RAW}
    tool = {"type": "function_call", "id": "tool", "providerData": provider}
    log = write_log(tmp_path / "sample.jsonl", {"type": "session-meta", "sessionId": "sid", "cwd": "/demo"},
                    user("生成图表", startsNewUserRequest=True), user("系统注入", startsNewUserRequest=False),
                    user("导出图表"), tool, tool,
                    {"type": "reasoning", "providerData": dict(provider, stepSeq=1)},
                    {"type": "model-usage", "providerData": {"messageId": "extra", "usage": CAMEL, "model": "glm-5.3-flash"}},
                    {"type": "function_call_result", "role": "user", "content": "hidden"},
                    {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "已导出"}],
                     "providerData": {"messageId": "end", "model": "hy4-flash-free"},
                     "usage": {"input_tokens": 139369, "output_tokens": 471, "total_tokens": 139840, "cache_read_input_tokens": 138752}})
    session, = read(log)
    assert session.session_id == "sid" and session.cwd == "/demo"
    assert session.turns == 2 and session.user_texts == ["生成图表", "导出图表"]
    assert not session.estimated and session.usage_missing == 0
    assert session.model == "hy4-flash-free" and len(session.slices) == 4
    assert {part.model for part in session.slices} == {"hy4-flash-free", "glm-5.3-flash"}
    assert session.usage == Usage(25527 * 3 + 617, 9216 * 3 + 138752, 0, 366 * 3 + 471, 290 * 3)


def test_unified_usage_precedes_raw(tmp_path):
    provider = dict(model="", requestModelId="fixture-unpriced", requestModelName="Alias",
                    usage=CAMEL, rawUsage=dict(RAW, completion_tokens=999))
    event = dict(type="function_call", providerData=provider)
    session, = read(write_log(tmp_path / "both.jsonl", event))
    assert session.model == "fixture-unpriced" and len(session.slices) == 1
    assert session.usage == Usage(25527, 9216, 0, 366, 290) and session.usage.total == 35109


def test_internal_messages(tmp_path):
    session, = read(write_log(tmp_path / "messages.jsonl", user("新请求", startsNewUserRequest=True), user("旧格式"),
                              user("续跑", startsNewUserRequest=False), user("元消息", isMeta=True),
                              user("子代理", isSubAgent=True, startsNewUserRequest=True),
                              user("队友", teammateMessage="message"), user("通知", __codebuddyInteractionType="notification"),
                              user("计划", __codebuddyInteractionType="schedule"), dict(user("代理"), __codebuddyInitiator="agent"),
                              dict(user("工具"), type="function_call_result")))
    assert session.turns == 2 and session.user_texts == ["新请求", "旧格式"]


def test_twenty_responses(tmp_path):
    def response(uncached, cached, output):
        usage = dict(requests=1, inputTokens=uncached + cached, outputTokens=output, totalTokens=uncached + cached + output,
                     inputTokensDetails=[dict(cached_tokens=cached)], outputTokensDetails=[dict(reasoning_tokens=100)])
        return dict(type="function_call", providerData=dict(requestId="same", stepSeq=1, usage=usage))

    answer = dict(response(3183, 47616, 394), type="message", role="assistant")
    session, = read(write_log(tmp_path / "sample.jsonl", user("请求"), *[response(2400, 43008, 280)] * 19, answer))
    assert len(session.slices) == 20 and session.usage == Usage(48783, 864768, 0, 5714, 2000)
    assert session.usage.total == 919265


def test_mac_aggregate_with_reused_message_ids(tmp_path):
    def share(total, count, index):
        return total // count + (index < total % count)

    events = []
    by_message = {}
    for index in range(23688):
        if index < 16:
            prompt, output = share(2657954, 16, index) - 500, 500
        else:
            prompt = share(2689613780 - 2657954 + 8000, 23672, index - 16)
            output = share(20289503 - 8000, 23672, index - 16)
        usage = dict(inputTokens=prompt, outputTokens=output, totalTokens=prompt + output)
        provider = dict(messageId=str(index % 22271) if index < 22287 else str(index), usage=usage)
        by_message[provider["messageId"]] = usage["totalTokens"]
        kind = "function_call" if index < 22287 else "message" if index < 23653 else "model-usage"
        event = dict(id=str(index), type=kind, providerData=provider)
        if kind == "message":
            event["role"] = "assistant"
        events.append(event)
    session, = read(write_log(tmp_path / "mac.jsonl", *events))
    assert len(session.slices) == 23688
    assert session.usage.input == 2689613780 and session.usage.output == 20289503
    assert session.usage.total == 2709903283
    assert sum(by_message.values()) == 2707245329
    assert session.usage.total - sum(by_message.values()) == 2657954


@pytest.mark.parametrize("patch,read_tokens,write", [
    ({"prompt_cache_hit_tokens": 0, "prompt_cache_write_tokens": 80}, 9216, 80),
    ({"prompt_tokens_details": {}, "cache_creation_input_tokens": 90}, 9216, 90),
    ({"prompt_cache_hit_tokens": 40000, "prompt_tokens_details": {}}, 0, 0),
])
def test_cache_and_credit(tmp_path, patch, read_tokens, write):
    event = {"type": "function_call_result", "providerData": {"model": "fixture-unpriced", "rawUsage": {**RAW, **patch, "credit": 13}}}
    session, = read(write_log(tmp_path / "usage.jsonl", event))
    assert session.turns == 0 and session.usage == Usage(34743 - read_tokens - write, read_tokens, write, 366, 290)
    assert session.usage.total == 35109 and pricing.price_session(session).usd == 0


def test_year_estimate_and_missing(tmp_path):
    path = tmp_path / "year.jsonl"
    path.touch()
    assert read(path) == []
    assert read(write_log(path, {"type": "ai-title"}, {"type": "reasoning"}, user("ignored", startsNewUserRequest=False))) == []
    answer = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "synthetic reply " * 50}]}
    session, = read(write_log(path, dict(user("old"), timestamp=START-1), answer, dict(user("next"), timestamp=START+365*86400000)))
    assert session.estimated and session.usage.total > 0 and not session.slices and session.turns == 0
    assert session.started_at == START / 1000
    session, = read(write_log(path, answer, {"type": "model-usage", "usage": {"input_tokens": 110, "output_tokens": 4}},
                              {"type": "file-history-snapshot"}, {"type": "credit-usage"}))
    assert session.usage_missing == 1 and session.usage.total == 114 and not session.estimated


@pytest.mark.parametrize('field,raw', [('usage', CAMEL), ('rawUsage', RAW)])
def test_shared_billing_event(tmp_path, field, raw):
    from pam.annual_report.parsers.workbuddy import billing_event
    row = dict(type='reasoning', id='step', providerData={field: raw, 'requestModelId': 'example'})
    session, = read(write_log(tmp_path / 'usage.jsonl', row))
    _, model, usage = billing_event(row, 0)
    assert model == session.model == 'example'
    assert usage == session.usage and usage.evidence == session.slices[0].usage.evidence
