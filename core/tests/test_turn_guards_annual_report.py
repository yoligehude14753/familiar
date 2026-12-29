"""检查年报聊天交付、普通查询和证据补写的边界。
在 core 下运行 pytest tests/test_turn_guards_annual_report.py。
使用隔离 App 与可检查工具回包的测试模型。
"""
import json

import pytest

from pam.annual_report import billing, rpc, usage_parsers
from pam.annual_report.pricing import PriceBook
from pam.turn import evidence
from annual_report.test_confirmed_delivery import offline_census  # noqa: F401
from annual_report.test_wave4_billing_contradictions import _session
from test_evidence_land import _call, _ctx_tool


REQUEST = "生成2026AI年报"
REPLY = "打开这张年报卡就能翻阅。"
METADATA = json.dumps({"ok": True, "artifact_id": "art_1", "presentation_id": "wgt_1",
                       "billing": {"price_snapshot": {"as_of": "2026-12-16"}},
                       "generated_at": "2026-12-29T07:12:41"})


@pytest.mark.parametrize("action", ["generate", "latest", "reangle", "restyle"])
def test_report_delivery_dates_are_not_missing_facts(app, action, monkeypatch):
    sid = app.session_store.main_session_id()
    mid = app.session_store.add_message(sid, "assistant", REPLY)
    ctx = _ctx_tool(app, sid, REQUEST)
    state = {"tool_calls": [_call("annual_report." + action, METADATA)]}
    segs = [(mid, REPLY)]
    # 两个日期仍是提取候选，但都不是用户所问的字段。守卫还应在候选提取前排除回执。
    reads = evidence.read_items(state, ctx)
    assert {m["atom"] for m in evidence.missing_facts(REPLY, reads, user=REQUEST)} == {"2026-12-16", "2026-12-29"}
    assert evidence.apply_segments(segs, ctx=ctx, state=state) == segs
    from unittest.mock import Mock
    probe = Mock(wraps=evidence.read_items)
    monkeypatch.setattr(evidence, "read_items", probe)
    rq = {}
    assert app.agent.guards.land_evidence(sid, segs, mid, rq, ctx, state) == segs
    probe.assert_called_once_with({"tool_calls": []}, ctx)
    assert "text" not in rq and state["tool_calls"][0]["content"] == METADATA
    assert app.session_store.history(sid, limit=1)[0]["content"] == REPLY


@pytest.mark.parametrize("source", ["phone.use", "annual_report.usage", "screen_text"])
def test_mixed_report_turn_still_lands_independent_facts(app, source):
    sid = app.session_store.main_session_id()
    mid = app.session_store.add_message(sid, "assistant", REPLY)
    ctx = _ctx_tool(app, sid, REQUEST + "，顺便查一下记录日期")
    calls = [_call("annual_report.generate", METADATA)]
    if source == "screen_text":
        ctx.turn["screen_text"] = "2026-11-05"
    else:
        calls.append(_call(source, "2026-11-05"))
    rq = {}
    result = app.agent.guards.land_evidence(sid, [(mid, REPLY)], mid, rq, ctx, {"tool_calls": calls})
    assert "2026-11-05" in result[0][1] == rq["text"]
    assert "2026-12-" not in rq["text"] and calls[0]["content"] == METADATA


async def test_main_chat_gets_one_card_and_clean_receipt(app, fake_llm, offline_census):
    usage, _ = usage_parsers.familiar_usage({"prompt_tokens": 8_000_000, "completion_tokens": 444_031})
    tokens, cost = billing.build_billing([_session(usage)], PriceBook.load(with_override=False))
    offline_census.update(tokens=tokens, cost=cost)
    offline_census["activity"].update(first_day="2026-12-07", last_day="2026-12-29")
    view = billing.present(tokens, cost, lang="zh", year=2026)
    assert view["status"] == "partial"
    received = {}

    def inspect_receipt(messages, role, tools):
        message = next(m for m in reversed(messages) if m["role"] == "tool")
        received.update(json.loads(message["content"]))
        return REPLY

    app.cfg.language = "zh"
    sid = app.session_store.main_session_id()
    fake_llm.push({"tool_calls": [("annual_report", {"action": "generate"})]})
    fake_llm.responder = inspect_receipt
    await app.agent.run_turn(REQUEST, session_id=sid)
    assert "这张年报卡" in received["note"] and "回复下方" in received["note"]
    assert received["tokens_display"] == view["total"]["compact"] == "8.44M"
    assert received["cost_display"] == view["cost"]["known_subtotal_display"] != "—"
    assert "billing" not in received and "verify" not in received
    for phrase in ("上面这张", "账单不全", "部分记录", "不会自动补入", "不会自动补进", "未上报"):
        assert phrase not in json.dumps(received, ensure_ascii=False) and phrase not in rpc.VERIFY_HINT
    latest = rpc.latest(app)
    assert latest["billing"]["status"] == "partial" and latest["tokens_total"] is None
    [reply] = app.db.all("SELECT message_id, content FROM messages WHERE role='assistant' AND content LIKE ?",
                         (REPLY[:-1] + "%",))
    assert reply["content"] == REPLY
    [card] = app.presentations.for_message(reply["message_id"])
    assert card["presentation_id"] == received["preview"]["presentation_id"] == received["presentation_id"]
