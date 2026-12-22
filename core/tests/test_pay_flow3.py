# 11-20 携程付款"反复过不去"的三个根因（付款修复-3）：
#   5  chat.vet 事实表只认本轮工具调用和卡 → 后台手机任务「正在付 / 已提交」和交回的结果文本被当成编造改写掉（8 次）
#   6  列表标签页读到「暂无相关订单」就判 infeasible，其实订单还在「全部」里（刷新延迟）
#   7  携程每个 run 先走一步节点树引擎打开 App 再换截图；让路暂停的 run 没有期限，永远占着队列
# 每个用例都是「去掉对应修复就变红」的行为测试。
# 跑：cd core && uv run pytest -q tests/test_pay_flow3.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin
from pam.phone.phone_knowledge import NO_CONSTRAINTS

import asyncio
import json

import pytest

from pam.base.tool_api import ToolContext
from pam.phone import llm_proxy, phone_center, phone_knowledge, phone_use, phone_vision
from pam.turn import vet

from test_phone_center import Phone as CenterPhone, NEW, drain, rpc as center_rpc, until, use  # noqa: F401
from test_phone_center import on as center_on  # noqa: F401
from test_phone_knowledge import Phone as KnPhone, run as kn_run, done as kn_done  # noqa: F401


BG = [{"goal": "在携程点「去支付」付 ¥64", "state": "running", "step": 12, "last": "点「普通支付」", "message": ""}]


# ---------- 根因 5：事实表纳入后台任务状态与交回结果 ----------


def _faithful_vet(fake_llm, needle: str, seen: list[str]):
    """一个只看事实表的核对模型：回复说在付，事实表里有 needle（后台任务 / 交回结果）才算一致，没有就按「本轮没有工具调用」改写——
    这正是线上那 8 次改写的判法。"""
    def responder(messages, role, tools):
        sys_ = str(messages[0].get("content"))
        if "回复发出前的核对员" in sys_:
            seen.append(sys_)
            ok = needle in sys_
            return json.dumps({"consistent": ok, "issues": [] if ok else ["说在付款，本轮没有工具调用"], "reply": "" if ok else "我这边没有记录。"}, ensure_ascii=False)
        if "你只回答一件事" in sys_:
            return json.dumps({"claims": ["background"]})
        return "好的。"
    fake_llm.responder = responder


async def test_reply_about_a_running_background_phone_task_is_not_rewritten(app, fake_llm, vet_on, monkeypatch):
    monkeypatch.setattr(phone_use, "session_facts", lambda app, sid, now=None: BG)
    seen: list[str] = []
    _faithful_vet(fake_llm, "在携程点「去支付」付 ¥64", seen)
    fake_llm.push("正在付款，手机上已经点到普通支付了。")
    res = await app.agent.run_turn("付了吗", session_id="main")
    assert seen and "后台手机任务" in seen[0] and "第 12 步" in seen[0]  # 去掉修复：事实表里没有这一项
    assert res["text"] == "正在付款，手机上已经点到普通支付了。"


async def test_reply_that_reports_the_handed_back_result_is_not_rewritten(app, fake_llm, vet_on):
    seen: list[str] = []
    _faithful_vet(fake_llm, "支付剩余 07分23秒", seen)
    fake_llm.push("订单占座成功，还剩 7 分多钟可以付。")
    handed = "手机任务结果：G1063 订单详情页状态「占座成功」，支付剩余 07分23秒，未付款。"
    res = await app.agent.run_turn(handed, session_id="main", hidden_input=True, input_meta={"handoff": "x1"}, origin="handoff", layout="proactive_delivery", llm_kind="chat.handoff", buffered=True)
    assert seen and "后台交回的结果文本" in seen[0] and "支付剩余 07分23秒" in seen[0]
    assert res["text"] == "订单占座成功，还剩 7 分多钟可以付。"


def test_background_fact_is_standing_not_a_full_vet_every_turn():
    f = vet.build_facts([], [], acting=lambda n: True, background=BG)
    assert vet.standing(f) == ["background"] and vet.plan(f) == "scope"  # 手机任务在跑不让每个聊天回合都多一次完整核对
    assert "第 12 步" in vet.render(f) and vet.only(f, [])["background"] == []


async def test_session_facts_reads_running_and_recent_runs_of_this_session_only(center_on, monkeypatch):
    app = center_on
    ctx = lambda s: ToolContext(session_id=s, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)  # noqa: E731
    mk = lambda tok, s, goal: phone_use.Run(token=tok, run_id=f"prun_{tok}", node_id="phone-1", goal=goal, ctx=ctx(s), message_id=None, params={})  # noqa: E731
    mine, other, old = mk("a", "main", "付 ¥64"), mk("b", "other", "别人的"), mk("c", "main", "很久以前的")
    mine.job = asyncio.create_task(asyncio.sleep(30))
    mine.progress.append({"step": 3, "text": "点「去支付」"})
    old.result, old.phase, old.ended_at = {"outcome": "done", "answer": "旧结果"}, phone_center.ENDED, 1.0
    for r in (mine, other, old):
        phone_use.RUNS[r.token] = r
    rows = phone_use.session_facts(app, "main")
    mine.job.cancel()
    assert [r["goal"] for r in rows] == ["付 ¥64"] and rows[0]["step"] == 3 and rows[0]["last"] == "点「去支付」"
    old.ended_at = __import__("time").time() - 60  # 刚收尾的保留，带结果
    rows = phone_use.session_facts(app, "main")
    assert [r["goal"] for r in rows] == ["付 ¥64", "很久以前的"] and "旧结果" in rows[1]["message"]


# ---------- 根因 6：读到「空」不能直接判 infeasible ----------


def test_infeasible_on_an_empty_list_is_sent_back_once():
    kn = phone_knowledge.Use(constraints=list(NO_CONSTRAINTS))
    a = {"action": "infeasible", "reason": "「待付款」标签显示「暂无相关订单」，未找到订单号 …0869"}
    first = phone_knowledge.recheck_before_infeasible(kn, a)
    assert first and "全部" in first and "刷新" in first  # 去掉修复：直接放行 infeasible
    assert phone_knowledge.recheck_before_infeasible(kn, a) is None  # 每个任务只退一次：重读后坚持的照实交回


def test_infeasible_for_other_reasons_or_other_actions_is_left_alone():
    kn = phone_knowledge.Use(constraints=list(NO_CONSTRAINTS))
    assert phone_knowledge.recheck_before_infeasible(kn, {"action": "infeasible", "reason": "约束冲突：任务要求不付款却要点支付"}) is None
    assert phone_knowledge.recheck_before_infeasible(kn, {"action": "tap", "reason": "暂无相关订单"}) is None
    assert phone_knowledge.recheck_before_infeasible(None, {"action": "infeasible", "reason": "暂无"}) is None
    assert kn.empty_nudged is False


async def test_vision_engine_gets_the_recheck_on_infeasible_empty():
    kn = phone_knowledge.Use(constraints=list(NO_CONSTRAINTS))
    g = type("G", (), {"calls": 0, "session_id": "main"})()
    a = {"action": "infeasible", "reason": "待付款里暂无相关订单"}
    redo = await phone_knowledge.on_vision_action(None, kn, g, a, {})
    assert redo and "全部" in redo
    assert await phone_knowledge.on_vision_action(None, kn, g, a, {}) is None


async def test_tree_engine_reasks_instead_of_accepting_infeasible_empty(app, fake_llm):
    kn = phone_knowledge.Use(constraints=list(NO_CONSTRAINTS))
    g = type("G", (), {"calls": 0, "session_id": "main"})()
    bad = json.dumps({"action": "infeasible", "reason": "待付款标签暂无相关订单"}, ensure_ascii=False)
    fake_llm.push(json.dumps({"action": "tap", "ref": "@e2", "label": "全部"}, ensure_ascii=False))
    out = await phone_knowledge.on_reply(app, kn, g, "系统", [{"role": "user", "content": "屏幕"}], bad, 512)
    assert json.loads(out)["action"] == "tap" and kn.empty_nudged  # 去掉修复：原样回 infeasible
    assert "全部" in json.dumps(fake_llm.calls[-1]["messages"], ensure_ascii=False)


# ---------- 根因 7：一开始就用截图引擎 ----------


async def _vision_ok(app):
    return {"available": True, "reason": "", "models": ["m-vl"], "model": "m-vl"}


async def _vision_no(app):
    return {"available": False, "reason": "没有能看图的模型"}


def _ph(app, monkeypatch, vision):
    monkeypatch.setattr(phone_vision, "status", vision)
    ph = KnPhone(app, [], {"ok": True, "outcome": "done", "answer": "好了", "engine": "s1", "steps": 1})
    monkeypatch.setattr(app, "nodes", ph)
    return ph


@pytest.fixture
def on_kn(app, monkeypatch):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)
    return app


async def test_vision_first_app_starts_on_the_screenshot_engine(on_kn, monkeypatch, read_says_not_pay):
    ph = _ph(on_kn, monkeypatch, _vision_ok)
    await kn_run(on_kn, ph, "在携程查 G1063 的订单", app_hint="携程旅行")
    assert ph.params["engine"] == "s1"  # 去掉修复：auto，手机先走节点树引擎打开 App 再换


async def test_other_apps_and_no_vision_keep_auto(on_kn, monkeypatch, read_says_not_pay):
    ph = _ph(on_kn, monkeypatch, _vision_ok)
    await kn_run(on_kn, ph, "在小红书看我的主页", app_hint="小红书")
    assert ph.params["engine"] == "auto"
    ph = _ph(on_kn, monkeypatch, _vision_no)  # 看不了图：不钉 s1（s1 会直接失败），仍交给手机自己排
    await kn_run(on_kn, ph, "在携程查 G1063 的订单", app_hint="携程旅行")
    assert ph.params["engine"] == "auto"
    ph = _ph(on_kn, monkeypatch, _vision_ok)
    await kn_run(on_kn, ph, "在携程查订单", app_hint="携程旅行", engine="mika")  # 模型点名的引擎不改
    assert ph.params["engine"] == "mika"


# ---------- 根因 7：让路暂停有期限 ----------


async def _hang(ph, params):
    await asyncio.Event().wait()


async def test_a_run_paused_for_too_long_is_closed_with_a_clear_state(center_on, monkeypatch):
    app = center_on
    ph = CenterPhone(center_rpc(app), {"携程": _hang}, cmds=NEW, parallel={"sdk": 35, "low_ram": False, "user_max": 2, "exclusive": True, "pausable": True})
    monkeypatch.setattr(app, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    monkeypatch.setattr(phone_use, "STOP_GRACE_S", 0.05)
    monkeypatch.setattr(phone_use, "STALL_S", 600.0)
    monkeypatch.setattr(phone_use, "STALL_TICK_S", 0.03)
    monkeypatch.setattr(phone_use, "PAUSE_MAX_S", 0.2)
    out = await use(app)(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "携程只读查订单"})
    run = phone_use._by_id(out["run_id"])
    assert await until(lambda: run.job is not None)
    run.phase, run.yielded, run.paused_for = phone_center.PAUSED, True, "用户交办的事"  # 让路后一直没人把它续上
    assert await until(lambda: run.terminal, n=1500)  # 去掉修复：永远 paused，ended_at 为空
    assert run.result["paused_out"] is True and "让路暂停" in run.result["message"] and run.result["outcome"] == "failed"
    await drain()


async def test_a_held_run_is_not_closed_by_the_pause_deadline(center_on, monkeypatch):
    app = center_on
    ph = CenterPhone(center_rpc(app), {"携程": _hang}, cmds=NEW, parallel={"sdk": 35, "low_ram": False, "user_max": 2, "exclusive": True, "pausable": True})
    monkeypatch.setattr(app, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    monkeypatch.setattr(phone_use, "STALL_S", 600.0)
    monkeypatch.setattr(phone_use, "STALL_TICK_S", 0.03)
    monkeypatch.setattr(phone_use, "PAUSE_MAX_S", 0.1)
    monkeypatch.setattr(phone_use, "CONFIRM_WAIT_S", 0.2)  # 收尾时手机还没确认结束，会起等确认的上限计时；drain 要等它，默认 10 分钟
    out = await use(app)(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "携程只读查订单"})
    run = phone_use._by_id(out["run_id"])
    assert await until(lambda: run.job is not None)
    run.held, run.phase, run.yielded = "后台总暂停", phone_center.PAUSED, True  # 用户 / 系统有意扣着的，不算没人管
    await asyncio.sleep(0.5)
    assert not run.terminal
    run.job.cancel()
    await drain()
