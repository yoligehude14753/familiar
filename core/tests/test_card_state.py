# 主动卡「点过 ≠ 办完」（11-19 天津往返车票：卡点了就记 acted，消息标签一律「已处理」；排队中被停的手机任务没把结果写回卡，卡永远在「在做」；
# 用户说「占我屏幕办」被插给排队任务，模型回「已经在办」）。
# ① 手机任务到终态（含排队中被停）卡状态跟着写回 ② 标签按真实办的情况取 ③ 对账兜底 ④ 往没开始的任务插话，工具结果明说这件没开始。
# 跑：uv run pytest tests/test_card_state.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import json
import time

import pytest

from pam.base.tool_api import ToolContext
from pam.chat import msg_label
from pam.initiative import card_state
from pam.browser.manager import Entry
from pam.phone import phone_card, phone_tasks, phone_use, steer_truth

from test_browser import Clock, mgr, mk  # noqa: F401  复用浏览器管理器 fixture

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _clean():
    phone_use.RUNS.clear()
    phone_use.CENTERS.clear()
    card_state._LAST["at"] = 0.0
    yield
    phone_use.RUNS.clear()
    phone_use.CENTERS.clear()


def _card(app, monkeypatch, refs: dict, run_state="running", note=None, acted_ago=3600.0, topic="天津往返车票") -> str:
    monkeypatch.setattr(app.proactive_exits, "_gate", lambda timely: None)
    it = app.proactive_exits.post(exit="one_step", seen=f"微信说{topic}", did="查到就推到付款前", button=("查到就推到付款前", "confirm"), topic=topic, kind="material")
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET status='acted', acted_at=?, run_state=?, run_note=?, run_refs=? WHERE item_id=?",
                  (time.time() - acted_ago, run_state, note, json.dumps(refs), it["item_id"]))
    return it["item_id"]


def _row(app, iid):
    return app.db.one("SELECT run_state, run_note, run_refs FROM proactive_exits WHERE item_id=?", (iid,))


def _label(app, iid) -> str:
    return msg_label._card(app, [iid])["status"]


def _queued_run(app, rid: str, iid: str | None, goal="12306 查去程") -> phone_use.Run:
    turn = {"proactive": {"item_id": iid}} if iid else {}
    session_id = app.session_store.main_session_id()
    phone_tasks.record(app, rid, "phone-1", session_id, "chat", goal, None, status="queued")  # 真实流程先写待执行记录再排队；收尾要更新这条
    run = phone_use.Run(token=f"q:{rid}", run_id=rid, node_id="phone-1", goal=goal, message_id=None, phase=phone_use.QUEUED,
                        ctx=ToolContext(session_id=session_id, turn_id=rid, turn=turn, origin=Origin.CHAT, allow=ALLOW_ALL), params={})
    phone_use.RUNS[run.token] = run
    return run


# ---------- ① 排队中被停：卡状态跟着写回 ----------
async def test_stopping_a_queued_phone_task_writes_stopped_back_to_the_card(app, monkeypatch):
    iid = _card(app, monkeypatch, {"prun_q1": {"kind": "phone", "state": "running", "note": None}})
    run = _queued_run(app, "prun_q1", iid)
    out = await phone_use.stop(app, run, "用户在任务卡上停掉", by="user")
    assert out["was"] == "queued"
    r = _row(app, iid)
    assert (r["run_state"], r["run_note"]) == ("failed", "被停下了")  # 去掉修复：停留在 running / 手机上在办
    assert json.loads(r["run_refs"])["prun_q1"]["state"] == "failed"
    assert _label(app, iid) == "被停下"


# ---------- ② 标签：点过 ≠ 办完 ----------
@pytest.mark.parametrize("state,note,refs,want", [
    (None, None, {}, "已处理"),  # 只是点开 / 看过
    ("queued", None, {}, "在办"),
    ("running", "手机上在办", {"p": {"kind": "phone", "state": "running"}}, "在办"),
    ("running", "等你在手机上接手", {"p": {"kind": "phone", "state": "waiting"}}, "要你处理"),
    ("failed", "被停下了", {}, "被停下"),
    ("failed", "手机上没做成", {}, "没办成"),
    ("done", None, {}, "已处理"),
    ("closed", None, {}, "已处理"),
])
async def test_acted_label_follows_the_real_state(app, monkeypatch, state, note, refs, want):
    iid = _card(app, monkeypatch, refs, run_state=state, note=note)
    assert _label(app, iid) == want


async def test_acted_label_english(app, monkeypatch):
    iid = _card(app, monkeypatch, {}, run_state="failed", note="Stopped")
    app.cfg.language = "en"
    assert _label(app, iid) == "Stopped"


# ---------- ③ 对账 ----------
async def test_reconcile_closes_running_cards_whose_phone_task_already_ended(app, monkeypatch, caplog):
    rid = "prun_done_cancelled"
    phone_tasks.record(app, rid, "phone-1", "main", "chat", "12306 查票", None, status="queued")
    phone_tasks.update(app, rid, status="cancelled", reason_code="stopped", outcome="stopped", message="还没开始就取消了")
    live = "prun_still_live"
    phone_tasks.record(app, live, "phone-1", "main", "chat", "12306 查回程", None, status="running")
    a = _card(app, monkeypatch, {rid: {"kind": "phone", "state": "running"}})
    b = _card(app, monkeypatch, {live: {"kind": "phone", "state": "running"}}, topic="北京回程")
    with caplog.at_level("INFO", logger="pam.card_state"):
        assert card_state.reconcile(app, force=True) == 1
    assert (_row(app, a)["run_state"], _row(app, a)["run_note"]) == ("failed", "被停下了")
    assert _row(app, b)["run_state"] == "running"  # 账上还在途的不动
    assert sum("主动卡对账" in r.message for r in caplog.records) == 1


async def test_reconcile_is_rate_limited_and_quiet_when_nothing_to_fix(app, monkeypatch, caplog):
    _card(app, monkeypatch, {"prun_x": {"kind": "phone", "state": "running"}}, acted_ago=10)  # 刚点的：账上暂时没有不算丢
    with caplog.at_level("INFO", logger="pam.card_state"):
        assert card_state.reconcile(app) == 0
        calls = []
        real = phone_tasks.lookup
        monkeypatch.setattr(phone_tasks, "lookup", lambda *a, **k: calls.append(a) or real(*a, **k))
        assert card_state.reconcile(app) == 0  # 一分钟内再来：不扫库
    assert calls == [] and not [r for r in caplog.records if "主动卡对账" in r.message]


async def test_reconcile_treats_a_task_missing_from_the_ledger_as_failed_after_grace(app, monkeypatch):
    iid = _card(app, monkeypatch, {"prun_gone": {"kind": "phone", "state": "running"}}, acted_ago=3600)
    assert card_state.reconcile(app, force=True) == 1
    assert _row(app, iid)["run_state"] == "failed"


async def test_boot_expire_unclaimed_also_settles_cards(app, monkeypatch):
    """Core 重启后没被手机认领的在途任务记中断：挂着它的卡同时收成没做完。"""
    rid = "prun_restart"
    phone_tasks.record(app, rid, "phone-1", "main", "chat", "12306 查票", None, status="running")
    iid = _card(app, monkeypatch, {rid: {"kind": "phone", "state": "running"}})
    await phone_use._expire_unclaimed(app, wait=0)
    r = _row(app, iid)
    assert r["run_state"] == "failed" and "中断" in r["run_note"]
    assert _label(app, iid) == "没办成"


# ---------- ④ 往没开始的任务插话：工具结果明说这件没开始 ----------
async def test_steering_a_queued_task_says_it_has_not_started(app, monkeypatch):
    run = _queued_run(app, "prun_q2", None, goal="天津去程")
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: True)
    out = await phone_use._reply(app, ToolContext(session_id=run.session_id, turn={}, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"run_id": run.run_id, "text": "现在可以，占我屏幕办"})
    assert out["status"] == "queued"
    assert "还没开始做" in out["note"] and "不要对用户说" in out["note"]  # 去掉修复：「操作器下一步起照做」
    assert "操作器下一步起照做" not in out["note"]
    assert "没开始" in out["steered_note"] and "已记下，任务还没开始" in out["steered_from_chat"][0]
    assert phone_use.PhoneSteerTarget(app, run).progress() == steer_truth.PROGRESS


async def test_steering_a_running_task_keeps_the_delivered_wording(app, monkeypatch):
    run = _queued_run(app, "prun_r1", None)
    run.phase = phone_use.RUNNING
    phone_card.steer(run, "改成两桶", "steer", "queued")
    note = phone_use._view(run, app)["steered_note"]
    assert "下一步起照做" in note and "没开始" not in note


# ---------- 浏览器任务：还没跑起来就被停，卡也要写回 ----------
async def test_stopping_a_browser_task_writes_stopped_back_to_the_card(app, mgr, monkeypatch):  # noqa: F811
    iid = _card(app, monkeypatch, {"tsk_b1": {"kind": "browser", "state": "running"}}, topic="订酒店")
    task = mk(Clock())
    e = Entry(task=task, parent_session_id="main")
    e.proactive = {"item_id": iid}
    mgr.entries[task.task_id] = e
    await mgr.stop(task.task_id)  # e.run 为空 = 协程根本没进 try，_finish 不会来
    r = _row(app, iid)
    assert (r["run_state"], r["run_note"]) == ("failed", "被停下了")
