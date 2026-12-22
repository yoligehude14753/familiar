# LLM 任务管理器 · 步 8 契约 J19：「交办」只有一个意思（docs/design/task-system.md，开关 jobs.delegated.root，默认关）。
# 交办 ＝ 你这一次明确叫 Familiar 去办的一件事。判定：
#   · 起因：点「好，去办」/「就这么办」→ 是；你当面一问一答、系统自己想做的、你建的定时任务、你开的目标、提醒、朋友的请求 → 不是；
#   · 子项：派出时那一轮是你当面 / 交办的档 → 交办；系统 / 主动链路派的 → 不是（K4，不再一律写死交办档，也不再被当成交办计数）；
#   · 提醒排交办档、只计数不排队，但它不是交办（叫「提醒」）；
#   · 「好，去办」来源 card_confirm 排交办档；先不用 → 不登记；聊天里回「好」等同点按钮、只算一件；
#   · 开关关着：delegated_rows 就是 delegated_sources 原样（一字不变）。
from __future__ import annotations
from card_click import click, retry_click  # noqa: F401

import asyncio
import json

import pytest
from conftest import tool_call
from jobs_contract_helpers import set_flags, resync
from test_proactive_card_run import CARD, card, click_the_card, run_of, send  # noqa: F401
from _switches import mail_send_on  # noqa: F401  send 走 message.use 发邮件，归「发邮件」模块（默认关）
from test_proactive_exits import daytime  # noqa: F401  白天：卡直接进主聊天

from pam.model import model_gate
from pam.jobs import origins, run_center
from pam.jobs import admission, delegation, native
from pam.jobs import registry as R


def _row(kind, key, title="x", state="running", session_id="s1", started=1_000_000):
    return {"kind": kind, "key": key, "title": title, "tier": "delegated", "state": state, "position": 0, "started_at": started, "session_id": session_id, "resources": []}


# ---------- 起因：谁算交办 ----------
@pytest.mark.parametrize("origin,want", [("card_confirm", True), ("idea", True), ("chat", False), ("voice", False), ("schedule", False), ("proactive", False),
                                         ("proactive_work", False), ("subagent", False), ("workflow", False), ("handoff", False), (None, False)])
def test_only_an_explicit_go_ahead_is_a_delegation(origin, want):
    assert delegation.is_root_origin(origin) is want


def test_card_confirm_sits_in_the_delegated_tier_and_is_not_unattended():
    assert origins.tier("card_confirm") == origins.DELEGATED == origins.tier("idea")
    assert "card_confirm" not in origins.UNATTENDED_ORIGINS


@pytest.mark.parametrize("tier,want", [(None, True), (origins.USER, True), (origins.DELEGATED, True), (origins.PROACTIVE, False), (origins.EVENT, False), (origins.IDLE, False)])
def test_a_child_is_delegated_by_the_tier_of_the_turn_that_dispatched_it(tier, want):
    assert delegation.is_delegated_tier(tier) is want


# ---------- 修 K4：delegated_rows 不再写死交办档 ----------
def _patch_sources(app, monkeypatch, tiers):
    """三件各在自己 owner 那一路登记进登记表（这里直接叫登记口），派它的那一轮的档由 tiers 给。"""
    monkeypatch.setattr(delegation, "dispatch_tier", lambda app, kind, key: tiers[key])
    for kind, key, title in (("command", "p1", "用户让跑的命令"), ("subagent", "a1", "系统派的子任务"), ("workflow", "w1", "系统派的工作流")):
        native.put_delegated(app, kind, key, title=title, state="running", session_id="s1", started_at=1_000.0)


def test_system_dispatched_children_are_listed_but_not_counted_as_delegations(app, monkeypatch):
    set_flags(monkeypatch, delegated__root=True)
    _patch_sources(app, monkeypatch, {"p1": origins.USER, "a1": origins.PROACTIVE, "w1": origins.PROACTIVE})
    rows = {r["key"]: r for r in run_center.delegated_rows(app)}
    assert set(rows) == {"p1", "a1", "w1"}                                     # 都照列
    assert rows["p1"]["tier"] == "delegated" and rows["p1"].get("delegated", True) is True
    assert rows["a1"]["delegated"] is False and rows["a1"]["tier"] == "scheduled"  # 档位跟着派它的那一轮，不是写死交办档
    assert [j.key for j in app.job_manager.gate.observed()] == ["p1"]              # 闸门只把真交办的算进「交办几类」


def test_native_registers_system_children_as_not_delegated_and_unclaimed(app, monkeypatch):
    set_flags(monkeypatch, observe=True, delegated__root=True)
    _patch_sources(app, monkeypatch, {"p1": origins.USER, "a1": origins.PROACTIVE, "w1": origins.PROACTIVE})
    jm = app.job_manager
    resync(app)
    p, a = jm.registry.get("command", "p1"), jm.registry.get("subagent", "a1")
    assert p.delegated is True and p.owner == "user" and ("jobs", 1) in p.claims
    assert a.delegated is False and a.owner == "familiar" and ("jobs", 1) not in a.claims and ("subagent", 1) in a.claims


# ---------- 提醒排交办档，但不是交办 ----------
def test_a_reminder_ticket_is_in_the_delegated_tier_but_is_not_a_delegation(app, monkeypatch):
    g = app.job_manager.gate
    assert g.request("scheduled", "sched:r1", "提醒我喝水", rank="delegated") is True  # 只计数、不排队：排多前的规则不变
    j = app.job_manager.registry.get("scheduled_run", "sched:r1")
    assert j.delegated is False and j.owner == "user"               # 它叫提醒，不叫交办；仍是用户的事、排交办档


# ---------- 点按钮 ----------
async def test_go_ahead_registers_one_root_job_in_the_delegated_tier_and_runs_the_turn_at_that_tier(app, fake_llm, monkeypatch):
    set_flags(monkeypatch, delegated__root=True)
    it = card(app)
    seen: dict = {}

    async def hook(messages):
        seen.setdefault("tier", app.agent.turns.runs().get(app.session_store.main_session_id(), {}).get("tier"))
        seen.setdefault("root", delegation.live_roots(app))

    fake_llm.hook = hook
    fake_llm.push(send("收到，明天三点见"), "发好了。")
    await click(app.proactive_exits, it["item_id"], "confirm")
    await run_of(app, it["item_id"])
    assert seen["tier"] == model_gate.DELEGATED                                         # 「好，去办」这一轮排交办档（K2）
    [root] = seen["root"]
    assert root.kind == "delegated" and root.delegated is True and root.delegation_id == root.job_id
    assert root.origin == "card_confirm" and root.owner == "user" and model_gate.TIERS[root.tier] == "delegated"
    assert root.key == f"cf:{it['item_id']}" and root.session_id == app.session_store.main_session_id() and ("jobs", 1) in root.claims


async def test_declining_the_card_registers_no_delegation(app, monkeypatch):
    set_flags(monkeypatch, delegated__root=True)
    it = card(app)
    await app.proactive_exits.act(it["item_id"], "no")
    reg = app.job_manager.peek()
    assert reg is None or not [j for j in reg.jobs.values() if j.kind == "delegated"]


async def test_replying_yes_in_chat_is_the_same_one_delegation_as_the_button(app, fake_llm, monkeypatch):
    set_flags(monkeypatch, delegated__root=True)
    it = card(app)
    seen: list = []

    async def hook(messages):
        # 点卡按钮现在由接口当场落库（approval_decide.apply）：办事那一轮在点的当下就接着做完、根随之收掉；
        # 之后给他回一句「已批准」的点击回复轮（输入里带这张卡的点击说明）不属于交办，那一轮没有根是对的。所以只统计办事这几次模型调用。
        reply_turn = '"via": "click"' in str(messages[-1]["content"]) and '"approval_id"' in str(messages[-1]["content"])
        seen.append((reply_turn, sorted(j.key for j in delegation.live_roots(app))))

    fake_llm.hook = hook
    fake_llm.push(tool_call("proactivity", action="card_accept", item_id=it["item_id"]), send("收到，明天三点见"))
    t = asyncio.create_task(app.agent.run_turn("好", session_id=app.session_store.main_session_id()))   # 紧跟着卡回「好」，模型判断同意、调 card_accept：等同点按钮
    await click_the_card(app, fake_llm, send("收到，明天三点见"), "发好了。")
    await asyncio.wait_for(t, 10)
    work = [roots for reply, roots in seen[1:] if not reply]                               # 第 0 次是「好」这一轮：还没接受，没有根
    assert len(work) >= 2 and set(map(tuple, work)) == {(f"cf:{it['item_id']}",)}          # 接受之后办事的每一步都只有这一个根，不因为「接受」+「做这一轮」登记两次
    assert all(len(roots) <= 1 for _, roots in seen)                                       # 回复轮也不会另起一个根
    assert app.proactive_exits.get(it["item_id"])["progress"]["state"] == "done"


# ---------- 点子执行 ----------
def test_an_idea_go_ahead_is_a_delegation_and_a_retry_is_the_same_one(app, monkeypatch):
    set_flags(monkeypatch, delegated__root=True)
    delegation.on_idea_started(app, "i1", "整理行程", "s-i1")
    delegation.on_idea_started(app, "i1", "整理行程", "s-i1")
    [j] = delegation.live_roots(app)
    assert j.key == "idea:i1" and j.origin == "idea" and model_gate.TIERS[j.tier] == "delegated" and j.delegated is True
    delegation.on_idea_finished(app, "i1", "needs_user")
    assert j.state == R.PARKED and j.claims == []                                        # 停在等他回话：不占在办的名额
    delegation.on_idea_started(app, "i1", "整理行程", "s-i1")                            # 他回话了再办：还是同一件
    assert j.state == R.RUNNING and ("jobs", 1) in j.claims and len(delegation.live_roots(app)) == 1


# ---------- 重启 ----------
def test_a_root_left_by_the_previous_boot_is_closed_as_interrupted(app, monkeypatch):
    set_flags(monkeypatch, delegated__root=True)
    j = delegation.begin_root(app, "cf:old", "旧的一件", "s1")
    j.boot_id = "previous-boot"
    assert delegation.reap_stale(app) == 1
    assert j.state == R.FAILED and "重启" in j.reason and j.delivered_at > 0
    assert delegation.live_roots(app) == []
