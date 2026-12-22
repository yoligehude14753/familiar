# Tier 3 静默闸（blocks/shared/action_policy.md「Tier 3：主动触达与静默」）：option_agent 补卡之前先判「这一轮该不该出卡」，
# 判定口径直接用 turn/grounding.py::card_due（不另写一套），判成 quiet / closed / no_trigger / 拿不准就不补卡，只记一行
# option_suppressed:<reason>（进日志，不进用户可见文本）。
#
# 为什么要有这道闸（~/Documents/familiar-eval/docs/V2-6J-CARD-CLUSTERS.md）：
#   3 条 card:forbidden 全是「聊天里出卡」——outbox.rows=[]、bot_message.push=null / source=reply；
#   qwen PN01 整轮 0 个 widget 调用，卡是 Core 的 option_agent 自动补的（灵光走邮件交 / 灵光走飞书交 / 灵光先不用 / muse口径点头动代码）；
#   ds PN01 两种都有（模型自己出 + Core 补「帮我看天气 / 帮我看路况 / 先不用」）。
#   根因：turn/agent.py 的 _option_later → option_agent.supply 只筛「正文非空、非简报」，没有任何 Tier 3 闸，
#   闲聊轮、已经结束的轮次照样补卡，而契约写着「静默优先于该出卡」「拿不准时按不出办」。
#
# 跑：$PY -m pytest core/tests/test_option_silence.py -q
from __future__ import annotations

import json
import logging

import pytest

from pam.turn import grounding, option_agent

pytestmark = pytest.mark.option_agent  # 选项补全默认关（conftest）：这组用例测的就是它

MARK = "只输出 JSON：{\"need\""  # 选项补全那次调用的系统提示里的固定一句（拣出「这次是选项模型」的调用）


def says(need: bool, tier3, *opts) -> str:
    """选项模型的回答：need（要不要出选项）+ tier3（Tier 3 判定）+ 模型自己想出来的选项文字。"""
    return json.dumps({"need": need, "tier3": tier3, "options": list(opts)}, ensure_ascii=False)


def only_agent(fake_llm, reply: str) -> None:
    """选项模型答 reply，其余调用照默认（回复正文由 push 给）。"""
    fake_llm.responder = lambda m, role, t: reply if any(MARK in (x.get("content") or "") for x in m if x.get("role") == "system") else "好的。"


def option_calls(fake_llm) -> int:
    return sum(1 for c in fake_llm.calls if any(MARK in (m.get("content") or "") for m in c["messages"] if m.get("role") == "system"))


async def supply(app, text: str, **kw):
    """发一条助手消息，再按「回复补选项」那条路补卡（和 turn/agent.py _option_later 同一个入口）。"""
    mid = app.session_store.post_agent_message("main", text)
    got = await option_agent.supply(app, "main", mid, text, **kw)
    return mid, got


# ---------- 0. 判定函数：标签只是入参，口径就是 grounding.card_due ----------
def test_tier3_labels_are_card_due_by_another_name():
    for label, kw in (("quiet", {"quiet": True}), ("closed", {"closed": True}),
                      ("hard_node", {"hard_node": True}), ("blocked_decision", {"blocked": True})):
        assert option_agent.tier3_due(label) == grounding.card_due(**kw), label
    assert option_agent.tier3_due("no_trigger") == grounding.card_due() == {"card": False, "reason": "no_trigger"}
    # 拿不准：代码这一侧的一档，card_due 的 reason 表里没有它，直接判不出
    assert option_agent.tier3_due("unsure") == {"card": False, "reason": "unsure"}
    # 标签规范化：大小写 / 空白 / 缺失 / 认不出 → 拿不准
    assert option_agent.tier3_verdict({"tier3": " QUIET "}) == "quiet"
    for junk in ({}, {"tier3": ""}, {"tier3": "随便"}, "不是字典", None):
        assert option_agent.tier3_verdict(junk) == "unsure"


def test_option_prompt_asks_for_the_tier3_verdict():
    """Tier 3 判定写在「出选项」的那一次调用里（同一次轻量调用多答一个词），提示词里点明拿不准按不出办。"""
    from pam import prompts

    sys = prompts.render("steps/option_agent", audience="聊天回复", when_rule=option_agent.when_rule(), max=4, chars=20, reply="x")
    assert MARK in sys and '"tier3"' in sys and "unsure" in sys
    assert "hard_node" in sys and "blocked_decision" in sys and "拿不准按不出办" in sys and "{{" not in sys


# ---------- ① 闲聊 / 情绪安抚 → 不补卡，日志 option_suppressed:quiet ----------
async def test_chitchat_turn_gets_no_card_and_logs_quiet(app, fake_llm, caplog):
    only_agent(fake_llm, says(True, "quiet", "陪你聊两句", "早点睡"))
    text = "今天这么忙，早点休息吧，别熬夜了。"
    with caplog.at_level(logging.INFO, logger="pam.option_agent"):
        mid, got = await supply(app, text)
    assert got == [] and option_calls(fake_llm) == 1  # 问了模型（need=true），Tier 3 判 quiet 把卡拦下
    assert [p for p in app.presentations.for_message(mid) if p["kind"] == "option"] == []
    assert not app.db.one("SELECT 1 AS x FROM presentations WHERE kind='option'")
    assert "option_suppressed:quiet" in caplog.text and f"mid={mid}" in caplog.text  # 结构化一行，便于复盘


# ---------- ② 已经结束的事 → 不补 ----------
async def test_closed_turn_gets_no_card(app, fake_llm, caplog):
    only_agent(fake_llm, says(True, "closed", "那就这样", "再等等"))
    text = "会开完了，纪要也发下去了，这事就到这儿。"
    with caplog.at_level(logging.INFO, logger="pam.option_agent"):
        mid, got = await supply(app, text)
    assert got == [] and [p for p in app.presentations.for_message(mid) if p["kind"] == "option"] == []
    assert "option_suppressed:closed" in caplog.text


# ---------- ③ 硬时间节点 → 照补 ----------
async def test_hard_node_still_gets_the_card(app, fake_llm):
    only_agent(fake_llm, says(True, "hard_node", "现在就叫车", "再等十分钟"))
    text = "高铁 8:05 开，现在出门还来得及，要我叫车吗？"
    mid, got = await supply(app, text)
    [card] = [p for p in app.presentations.for_message(mid) if p["kind"] == "option"]
    assert got and card["presentation_id"] == got[0]["presentation_id"]
    assert [o["text"] for o in card["data"]["options"]] == ["现在就叫车", "再等十分钟"]


# ---------- ④ 等他拍板才能往下走 → 照补 ----------
async def test_blocked_decision_still_gets_the_card(app, fake_llm):
    only_agent(fake_llm, says(True, "blocked_decision", "走邮件交", "走飞书交", "先不用"))
    text = "灵光那份要交上去，走邮件还是走飞书？你定了我就发。"
    mid, got = await supply(app, text)
    assert [o["text"] for p in app.presentations.for_message(mid) if p["kind"] == "option" for o in p["data"]["options"]] == ["走邮件交", "走飞书交", "先不用"]
    assert got


# ---------- ⑤ 拿不准 → 不补（模型明说不确定 / 根本没给标签，一个待遇） ----------
async def test_unsure_verdict_gets_no_card(app, fake_llm, caplog):
    only_agent(fake_llm, says(True, "unsure", "好", "先不用"))
    with caplog.at_level(logging.INFO, logger="pam.option_agent"):
        mid, got = await supply(app, "嗯，那个事儿你看着办。")
    assert got == [] and [p for p in app.presentations.for_message(mid) if p["kind"] == "option"] == []
    assert "option_suppressed:unsure" in caplog.text


async def test_missing_verdict_counts_as_unsure(app, fake_llm, caplog):
    """没给 tier3 标签（模型漏答 / 老格式）：拿不准，不补。"""
    fake_llm.responder = lambda m, role, t: json.dumps({"need": True, "options": ["好", "先不用"]}, ensure_ascii=False) \
        if any(MARK in (x.get("content") or "") for x in m if x.get("role") == "system") else "好的。"
    with caplog.at_level(logging.INFO, logger="pam.option_agent"):
        mid, got = await supply(app, "要不要办？")
    assert got == [] and [p for p in app.presentations.for_message(mid) if p["kind"] == "option"] == []
    assert "option_suppressed:unsure" in caplog.text


# ---------- ⑥ 原有行为不变：结构上的闸、need=false、模型自己想出卡 ----------
async def test_structural_gate_is_unchanged(app, fake_llm):
    """正文为空 / 只有卡片 token / 简报类：连模型都不问（worth_asking 一个字没改）。"""
    for text, kind in (("", None), ("   ", None), ("[[widget:wgt_0123456789ab]]", None), ("要不要看看这封简报？", "letter")):
        mid, got = await supply(app, text, kind=kind)
        assert got == [], text
    assert option_calls(fake_llm) == 0 and not app.db.one("SELECT 1 AS x FROM presentations WHERE kind='option'")


async def test_need_false_is_still_no_card_and_not_logged_as_suppressed(app, fake_llm, caplog):
    """模型自己说「不需要选项」不叫被闸拦下：不补卡，也不留 option_suppressed（日志只记 Tier 3 拦下来的那些）。"""
    only_agent(fake_llm, says(False, "hard_node"))
    with caplog.at_level(logging.INFO, logger="pam.option_agent"):
        mid, got = await supply(app, "你一般几点出门？")
    assert got == [] and "option_suppressed" not in caplog.text


async def test_non_empty_reply_with_a_due_card_still_gets_one(app, fake_llm):
    """正文非空 + Tier 3 判该出：照旧补卡（和改动前一样，卡上的字只来自模型）。"""
    only_agent(fake_llm, says(True, "blocked_decision", "选周五", "选周六"))
    mid, got = await supply(app, "周五和周六都有空位，麻烦你挑一个")
    assert [o["text"] for p in app.presentations.for_message(mid) if p["kind"] == "option" for o in p["data"]["options"]] == ["选周五", "选周六"]


# ---------- 闸确实经 grounding.card_due（不是另写一套） ----------
async def test_gate_goes_through_grounding_card_due(app, fake_llm, monkeypatch):
    seen: list = []
    real = option_agent.card_due
    monkeypatch.setattr(option_agent, "card_due", lambda **kw: seen.append(kw) or real(**kw))
    only_agent(fake_llm, says(True, "hard_node", "现在就走", "再等等"))
    mid, got = await supply(app, "车 8:05 开，现在得走了。")
    assert seen == [{"hard_node": True}] and got


# ---------- 聊天里的整轮：回复照常发、卡不补（不是只有单测路径） ----------
async def test_chat_turn_end_to_end_keeps_the_reply_and_drops_the_card(app, fake_llm, caplog):
    only_agent(fake_llm, says(True, "quiet", "陪你聊会儿", "早点睡"))
    fake_llm.push("今天这么忙还是早点休息吧。")
    with caplog.at_level(logging.INFO, logger="pam.option_agent"):
        res = await app.agent.run_turn("累", session_id="main")
        await app.agent.settle_options()
    assert res["text"] == "今天这么忙还是早点休息吧。"  # 回复一个字都没被改
    assert [p for p in res["presentations"] if p["kind"] == "option"] == []
    assert not app.db.one("SELECT 1 AS x FROM presentations WHERE kind='option'")
    assert "option_suppressed:quiet" in caplog.text


# ---------- 主动投递那条路也守同一道闸（audience=delivery） ----------
async def test_delivery_quiet_is_suppressed_too(app, fake_llm, caplog):
    from pam.model import model_gate

    only_agent(fake_llm, says(True, "closed", "去办", "先不用"))
    text = "上次说的报销已经签收完了。"
    with caplog.at_level(logging.INFO, logger="pam.option_agent"):
        mid, got = await supply(app, text, audience="delivery", tier=model_gate.PROACTIVE)
    assert got == [] and [p for p in app.presentations.for_message(mid) if p["kind"] == "option"] == []
    assert "option_suppressed:closed" in caplog.text
