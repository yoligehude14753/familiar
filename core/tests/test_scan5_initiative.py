# 全量扫描·核心 5（initiative）的两组根治：
# ① 多步计划的生命周期：一步没做成（取消排队 / 关主动消息 / 最后几步都排不上）计划都要跟着收尾，不能永远「进行中」占着自动目标名额；
# ② 主动卡「在办」要有人在办：做这件事的那一轮没了（重启、选了不接着做），对账把卡收成「中途中断了」，别永远写「在办」。
# 跑：cd core && nice -n 15 uv run pytest tests/test_scan5_initiative.py -q
from __future__ import annotations

import json
import time

import pytest
from conftest import finish

import pam.initiative.proactive_deliver as pd
from pam.initiative import card_state
from pam.initiative import proactive_work as pw
from test_proactive_deliver import BRIEF, FIRST, TRIGGER, auto_goal, by_title, claim, daytime, quiet_front, run  # noqa: F401

pytestmark = pytest.mark.asyncio


async def _plan_after_first_step(app, fake_llm, monkeypatch) -> dict:
    """第一步做完、后面的步骤还没排：计划 running，第二步 pending。"""
    auto_goal(app)
    monkeypatch.setattr(pd.ProactiveDeliver, "_enqueue_next", lambda self, pid: None)
    fake_llm.responder = by_title({"川藏线资料": FIRST})
    w = await run(app)
    monkeypatch.undo()
    return app.proactive_deliver.get_for_goal(w["goal_id"])


# ---------- ① 计划生命周期 ----------
async def test_cancelled_step_moves_plan_on(app, fake_llm, monkeypatch):
    plan = await _plan_after_first_step(app, fake_llm, monkeypatch)
    monkeypatch.setattr(pw.ProactiveWork, "pump", lambda self: 0)  # 排上但不开工
    app.proactive_deliver._enqueue_next(plan["plan_id"])
    step = app.proactive_deliver.get(plan["plan_id"])["steps"][1]
    assert step["status"] == "running"
    app.proactive_work.cancel_queued(step["work_id"])  # 用户在运行中心取消排队
    steps = app.proactive_deliver.get(plan["plan_id"])["steps"]
    assert [s["status"] for s in steps] == ["done", "skipped", "running"]  # 去掉修复：第二步一直 running，计划卡死


async def test_module_off_stops_plan_instead_of_leaving_it_running(app, fake_llm, monkeypatch):
    plan = await _plan_after_first_step(app, fake_llm, monkeypatch)
    monkeypatch.setattr(pw.ProactiveWork, "pump", lambda self: 0)
    app.proactive_deliver._enqueue_next(plan["plan_id"])
    monkeypatch.setattr(pw.ProactiveWork, "enabled", lambda self: False)  # 关了主动消息
    assert app.proactive_work.stop_for_module("因功能关闭停止") == 1
    p = app.proactive_deliver.get(plan["plan_id"])
    assert p["status"] == "stopped" and app.proactive_deliver.active_count() == 0


async def test_plan_finishes_when_no_step_could_be_queued(app, fake_llm, monkeypatch):
    plan = await _plan_after_first_step(app, fake_llm, monkeypatch)

    def refuse(self, trigger, claim_ids, brief):
        raise ValueError("排不上")

    monkeypatch.setattr(pw.ProactiveWork, "enqueue", refuse)
    app.proactive_deliver._enqueue_next(plan["plan_id"])
    p = app.proactive_deliver.get(plan["plan_id"])
    assert [s["status"] for s in p["steps"]] == ["done", "failed", "failed"] and p["status"] == "done"
    assert app.proactive_deliver.active_count() == 0  # 不再占自动目标的名额


async def test_running_step_keeps_plan_open(app, fake_llm, monkeypatch):
    """不误伤：还有一步在跑时，计划不能被收尾。"""
    plan = await _plan_after_first_step(app, fake_llm, monkeypatch)
    monkeypatch.setattr(pw.ProactiveWork, "pump", lambda self: 0)
    app.proactive_deliver._enqueue_next(plan["plan_id"])
    assert app.proactive_deliver.get(plan["plan_id"])["status"] == "running"
    assert app.proactive_deliver.active_count() == 1


# ---------- ② 主动卡「在办」要有人在办 ----------
@pytest.fixture(autouse=True)
def _reset_reconcile():
    card_state._LAST["at"] = 0.0


def _acted_card(app, monkeypatch, refs: dict, acted_ago=3600.0) -> str:
    monkeypatch.setattr(app.proactive_exits, "_gate", lambda timely: None)
    it = app.proactive_exits.post(exit="one_step", seen="微信说订票", did="查到就推到付款前", button=("查票", "confirm"), topic="订票", kind="material")
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET status='acted', acted_at=?, run_state='running', run_refs=? WHERE item_id=?",
                  (time.time() - acted_ago, json.dumps(refs), it["item_id"]))
    return it["item_id"]


def _state(app, iid):
    return app.db.one("SELECT run_state, run_note FROM proactive_exits WHERE item_id=?", (iid,))


async def test_card_with_nobody_working_on_it_is_closed_as_interrupted(app, monkeypatch):
    iid = _acted_card(app, monkeypatch, {})  # 点过 3600 秒了，没有这一轮、没有手机任务、排队里也没有
    assert card_state.reconcile(app, force=True) == 1
    st = _state(app, iid)
    assert st["run_state"] == "failed" and "中断" in st["run_note"]
    assert "Core" not in st["run_note"]


async def test_card_with_live_carriers_is_left_alone(app, monkeypatch):
    waiting = _acted_card(app, monkeypatch, {"_turn": {"state": "waiting", "note": "等你回话"}})  # 这一轮收过尾、在等他回话
    phone = _acted_card(app, monkeypatch, {"prun_x": {"kind": "browser", "state": "running"}})  # 浏览器任务还没收尾
    fresh = _acted_card(app, monkeypatch, {}, acted_ago=5.0)  # 刚点，还在缓冲期
    queued = _acted_card(app, monkeypatch, {})
    with app.db.write() as c:
        c.execute("INSERT INTO hybrid_inputs(message_id,session_id,text,meta,status,created_at) VALUES(?,?,?,?,?,?)",
                  ("m_q1", app.session_store.main_session_id(), "查票", json.dumps({"proactive_item": queued}), "queued", time.time()))
    card_state.reconcile(app, force=True)
    assert all(_state(app, i)["run_state"] == "running" for i in (waiting, phone, fresh, queued))
