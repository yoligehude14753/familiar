# 线上 11-15 那条主动消息：「示例同事发微信」其实是 2024-12-02 的截图（手机 11-14 首次连上时回填入库），
# 被当成今天的新事、又被记成「答应过提醒他」，到点发出来，问句还没有选项卡。两处根因、各自的修法：
#   A 旧材料不当新事：回填进来的旧材料（observed_at 比 created_at 早过 triggers.claim_fresh_minutes）只当背景；别人要求他做的事、助理的问句 / 提议、
#     主动消息里被引述的时间都不是「助理答应过提醒他」；记忆里「最近一次」按材料自己的日期。
#   B 主动消息在问他要不要办就必须带选项卡：模型漏写时单独问一次选项模型补（卡上的字只来自模型，没有写死的兜底），告知类不问；点「先不用」只收起。
# 跑：PYTHONPATH=core/src:diary/src python -m pytest tests/test_stale_reminder_options.py -q -p no:cacheprovider
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta

import pytest
from conftest import modules_on, tool_call
from test_proactive_pipeline import _companion_defaults, _restore_design_state, at, goal, policy, responder  # noqa: F401

from pam.initiative import proactive_settings as ps
from pam.turn import option_agent
from pam.entry.rpc import Rpc

pytestmark = pytest.mark.option_agent
_mods = modules_on("companion")

DAY = 86400
# 线上那条账本条目（11-14 23:43 扫描入账）的 what / quote 原样：quote 是 Familiar 自己 22:08 发的那条主动建议，里头的「明天下午」是 2024 年截图里的明天
INCIDENT_WHAT = "整理并修改“示例课题汇报_20241127.pptx”并于明天下午发送给用户"
INCIDENT_QUOTE = ("看到了：微信里示例同事发来了“示例课题汇报_20241127.pptx”，要求基于该版本修改并于明天下午发送。"
                  "建议：这是明天下午要交的课题汇报PPT，需要我帮你整理修改要点或备一份大纲吗？")


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="minutes")


def claim(app, cid: str, text: str, kind: str, observed_days_ago: float | None, status: str = "kept", origin: str = "image:android.screenshots", **extra) -> None:
    """入库时间 = 现在；材料上那件事发生在 observed_days_ago 天前（None = 他自己说的，没有发生时间）。"""
    t = time.time()
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,run_id,created_at,origin,observed_at,quote) VALUES(?,?,?,?,?,?,?,?,?)",
                  (cid, kind, text, status, "run_" + cid, t, origin, None if observed_days_ago is None else t - observed_days_ago * DAY, extra.get("quote", "")))
    app.proactive._cols.clear()


# ---------- A1 旧材料不触发「新背景」 ----------
def test_backfilled_old_material_is_not_new_background_but_fresh_is(app):
    """2024-12-02 的截图 2026-11-14 才入库：只留在记忆里，不触发主动判断；一天前的材料、他自己说的话照常算新背景。"""
    old = "示例用户收到示例同事发送的 pptx，要求基于该版本修改并于明天下午发送。"
    claim(app, "clm_old", old, "event", 712)
    claim(app, "clm_week", "周内发生的事", "event", 6.5)
    claim(app, "clm_said", "他自己说的", "fact", None, origin="chat")
    tr = app.proactive
    tr._set_cursor(claims=time.time() - 3600)
    assert tr._collect_claims() == 2
    keys = {r["key"] for r in app.db.all("SELECT key FROM proactive_triggers")}
    assert keys == {"claims:run_clm_week", "claims:run_clm_said"}
    # 旧的那条仍是有效记忆，检索、背景词读得到
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='clm_old'")["status"] == "kept"
    assert "示例" in tr.background_terms()  # 背景词按字切（二字 / 三字片段）


def test_old_material_with_relative_date_gets_its_own_date_in_the_trigger(app):
    """近一点的回填（比窗口短、比一天长）进触发时写明材料是哪天的事：里面的「明天」按那一天算。"""
    claim(app, "clm_3d", "对方要求明天下午发 PPT", "event", 3)
    tr = app.proactive
    tr._set_cursor(claims=time.time() - 3600)
    assert tr._collect_claims() == 1
    detail = app.db.one("SELECT detail FROM proactive_triggers")["detail"]
    day = (datetime.now(ps.tz(app)) - timedelta(days=3)).strftime("%Y-%m-%d")
    assert f"材料上是 {day} 的事" in detail and "按那一天算" in detail


def test_window_is_policy_and_zero_turns_it_off(app):
    claim(app, "clm_old", "旧事", "event", 712)
    tr = app.proactive
    tr._set_cursor(claims=time.time() - 3600)
    policy(app, "[triggers]\nclaim_fresh_minutes = 0\n")
    assert tr._collect_claims() == 1
    assert ps.backfilled(time.time() - 800 * DAY, time.time()) is False
    policy(app, "[triggers]\nclaim_fresh_minutes = 10080\n")
    assert ps.backfilled(time.time() - 800 * DAY, time.time()) and not ps.backfilled(time.time() - 6 * DAY, time.time()) and not ps.backfilled(None, time.time())


# ---------- A 记忆里「最近一次」按材料的日期 ----------
def test_claim_line_for_material_uses_material_date_not_the_day_it_was_noticed(app):
    """线上那条显示成「2024-12-02 记下，最近一次 2026-11-14」：reinforced_at 是整理那天。材料来的按材料的日期；他自己说的照旧。"""
    claim(app, "clm_375", "示例用户收到示例同事发送的 pptx。", "event", 712, status="kept")
    now = time.time()
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET reinforced_at=?, first_seen=? WHERE claim_id='clm_375'", (now, now))
        c.execute("INSERT INTO memory_evidence(claim_id, source_ref, origin, observed_at, stance, created_at) VALUES('clm_375','obs:1','image:android.screenshots',?, 'support', ?)",
                  (now - 712 * DAY, now))
    row = app.db.one("SELECT * FROM memory_claims WHERE claim_id='clm_375'")
    line = app.memory.claim_line(row)
    day = datetime.fromtimestamp(now - 712 * DAY, app.memory.tz).strftime("%Y-%m-%d")
    assert f"（{day} 记下）" in line and "最近一次" not in line
    # 又有一份更新的材料印证它：最近一次是那份材料的日期，不是整理日
    with app.db.write() as c:
        c.execute("INSERT INTO memory_evidence(claim_id, source_ref, origin, observed_at, stance, created_at) VALUES('clm_375','obs:2','image:android.screenshots',?, 'support', ?)",
                  (now - 5 * DAY, now))
    later = datetime.fromtimestamp(now - 5 * DAY, app.memory.tz).strftime("%Y-%m-%d")
    assert f"最近一次 {later}" in app.memory.claim_line(row)


# ---------- B 问句型主动消息必须带选项卡 ----------
ASK_TEXT = "接你让我提醒的那条：示例同事要 PPT。要不要我去微信把它取下来，整理一份修改要点给你过？你点了我再动手。"
INFORM_TEXT = "你的高铁 8:05 开，车次没变，G102 次，二等座。"


def test_no_wording_prefilter_only_structural_gates():
    """要不要出选项不再按词预筛：任何有正文的消息都交给模型判断 need；只有空正文、简报类这种结构上的情况不问。"""
    assert not hasattr(option_agent, "should_check") and not hasattr(option_agent, "_TRIGGER")
    for t in (ASK_TEXT, INFORM_TEXT, "今天这么忙还是早点休息吧。", "麻烦你挑一个", "Want me to open the repayment page?"):
        assert option_agent.worth_asking(t, "heads_up"), t
    for t in ("", "   ", "[[widget:wgt_0123456789ab]]"):
        assert not option_agent.worth_asking(t, "heads_up"), t
    assert not option_agent.worth_asking("要不要看看这封简报？", "letter")  # 简报自带卡，不问


ASK_MARK = "只输出 JSON：{\"need\""


def _is_option_call(m) -> bool:
    return any(ASK_MARK in (x.get("content") or "") for x in m if x.get("role") == "system")


def _options_json(*texts, need=True):
    return json.dumps({"need": need, "options": list(texts)}, ensure_ascii=False)


async def test_chat_decline_wording_is_no_longer_refused(app, fake_llm):
    """旧词表（不用 / 算了 / 先这样…）已删：聊天里模型写了「先不用」也是一个普通选项，工具不再拒绝。"""
    fake_llm.push(tool_call("widget.options", options=["订周五", "先不用"]), "要订周五吗？")
    res = await app.agent.run_turn("x", session_id="main")
    assert res["tool_calls"][0]["status"] == "ok"
    assert [o["text"] for p in res["presentations"] if p["kind"] == "option" for o in p["data"]["options"]] == ["订周五", "先不用"]


# ---------- B 点哪个选项都是同一条路：他说了那句话 ----------
def _rpc(app):
    return Rpc(app, background=lambda c: asyncio.ensure_future(c))


