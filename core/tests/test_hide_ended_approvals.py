# ops/hide_ended_approvals.py（线上临时操作，用户 11-16「录屏里不要出现已作废的付款卡」）：在隔离的 Core 数据目录里复现同类卡，验证
# 只藏主聊天里已结束且没执行的卡、进行中的 / 手机任务还在跑的 / 别的会话的不动；各端拉列表和重连补推都不再带它；备份可用、回滚能恢复。
from __future__ import annotations

import asyncio
import importlib.util
import json
import sqlite3
import sys
from argparse import Namespace
from pathlib import Path

import pytest

from pam.store.db import dumps, now
from pam.entry.rpc import Rpc

SCRIPT = Path(__file__).resolve().parents[2] / "ops" / "hide_ended_approvals.py"
# ops/hide_ended_approvals.py 是线上临时运维脚本，不进开源仓；没有脚本就没有被测对象，整模块跳过。
if not SCRIPT.is_file():
    pytest.skip("ops 私有运维脚本不在开源仓（私有覆盖层注入）", allow_module_level=True)

spec = importlib.util.spec_from_file_location("hide_ended_approvals", SCRIPT)
hide = importlib.util.module_from_spec(spec)
sys.modules["hide_ended_approvals"] = hide
spec.loader.exec_module(hide)

PAY = {"kind": "payment", "merchant": "美团 · 示例水到家", "amount_minor": 1650, "currency": "CNY", "items": ["x"], "summary": "付款", "stage": "pay"}


def card(app, aid, status="pending", sid="main", origin="chat", turn=None, age_min=60):
    t = now() - age_min * 60
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,created_at,card,turn_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (aid, "phone.pay", "{}", "{}", origin, sid, "pending", t, dumps(PAY), turn))
    if status == "voided":
        app.sentinel.void(aid, "stopped")
    elif status != "pending":
        app.sentinel.decide(aid, {"approved": "allow_once", "denied": "deny"}[status])
    with app.db.write() as c:  # 把结束时间也拨回去，免得被 min-age 挡
        c.execute("UPDATE approvals SET decided_at=? WHERE approval_id=? AND decided_at IS NOT NULL", (t + 5, aid))
    return aid


def args(app, tmp_path, **kw):
    return Namespace(db=str(app.db.path), backup_dir=str(tmp_path / "bak"), ids=None, statuses="timed_out,denied", min_age_min=10, apply=True, dry_run=False, restore=None, **kw)


def pick(app, a):
    c = hide.connect(a.db, rw=False)
    try:
        rows, skip = hide.candidates(c, a)
    finally:
        c.close()
    return [r["approval_id"] for r in rows], dict(skip)


async def listed(app):
    r = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    return [x["approval_id"] for x in (await r.call("approvals.list", {"session_id": "main"}))["approvals"]]


async def test_hides_only_ended_unexecuted_cards_in_main_chat(app, tmp_path):
    app.session_store.main_session_id()
    voided, denied, approved, pending = card(app, "apr_void", "voided"), card(app, "apr_deny", "denied"), card(app, "apr_ok", "approved"), card(app, "apr_wait")
    young = card(app, "apr_young", "voided", age_min=1)
    other = card(app, "apr_other", "voided", sid="s_other")
    sched = card(app, "apr_sched", "voided", sid="s_run", origin="schedule")  # 定时任务来源的卡本来就回主聊天
    with app.db.write() as c:  # 手机任务：一件还在跑、一件已结束
        for rid, ended in (("run_live", None), ("run_done", now() - 1800)):
            c.execute("INSERT INTO phone_runs(run_id,node_id,session_id,goal,status,started_at,updated_at,ended_at) VALUES(?,?,?,?,?,?,?,?)",
                      (rid, "n", "main", "g", "running" if ended is None else "done", now() - 3600, now(), ended))
    live, done = card(app, "apr_live", "voided", turn="run_live"), card(app, "apr_done", "voided", turn="run_done")
    a = args(app, tmp_path)
    ids, skip = pick(app, a)
    assert set(ids) == {voided, denied, sched, done}
    assert "--statuses" in skip[approved]  # 已批准的默认不动（可能正有一步在做）
    assert "不到 10 分钟" in skip[young] and "手机任务还在跑" in skip[live]
    assert other not in ids and pending not in ids and pending not in skip  # 别的会话的、待批的根本不在候选里
    assert {voided, denied, approved, pending, young, sched, live, done} <= set(await listed(app))

    # 执行：备份在、清单对、列表里只剩没动的
    s0 = app.bus.last_seq()
    assert any(e["event"] in ("approval.requested", "approval.decided") and e["payload"].get("approval_id") == voided for e in app.bus.since(0, 10000))
    hide.apply(a, [r for r in (lambda c: hide.candidates(c, a)[0])(hide.connect(a.db, rw=False))])
    left = await listed(app)
    assert set(left) == {approved, pending, young, live}
    assert not [e for e in app.bus.since(0, 10000) if e["payload"].get("approval_id") in (voided, denied, sched, done) and e["event"].startswith("approval.")]  # 重连补推不带它们
    assert app.db.one("SELECT status FROM approvals WHERE approval_id=?", (voided,))["status"] == "timed_out"  # 行和状态留着
    assert app.db.one("SELECT status FROM approvals WHERE approval_id='apr_wait'")["status"] == "pending"
    bak = sorted((tmp_path / "bak").glob("*.db"))[0]
    man = json.loads(bak.with_suffix(".json").read_text())
    assert set(man["ids"]) == {voided, denied, sched, done} and sqlite3.connect(bak).execute("SELECT COUNT(*) FROM approvals WHERE audit=0").fetchone()[0] >= 8

    # 不复活：再跑一遍没有可处理的；迟到的结果也不会把它们推回来（audit=1 的行 set_outcome 不写不推）
    assert pick(app, a)[0] == []
    app.sentinel.set_outcome(voided, "paid")
    assert not [e for e in app.bus.since(s0) if e["event"] == "approval.decided" and e["payload"].get("approval_id") == voided]

    # 回滚：清单里的行回到列表，补推事件补回
    hide.restore(Namespace(db=a.db, restore=str(bak.with_suffix(".json")), apply=True))
    assert set(await listed(app)) == {voided, denied, approved, pending, young, sched, live, done}
    assert any(e["event"] in ("approval.requested", "approval.decided") and e["payload"].get("approval_id") == voided for e in app.bus.since(0, 10000))


async def test_explicit_ids_still_refuse_pending_and_running(app, tmp_path):
    app.session_store.main_session_id()
    with app.db.write() as c:
        c.execute("INSERT INTO phone_runs(run_id,node_id,session_id,goal,status,started_at,updated_at) VALUES('run_live','n','main','g','running',?,?)", (now(), now()))
    wait, live, ok = card(app, "apr_wait"), card(app, "apr_live", "voided", turn="run_live"), card(app, "apr_ok", "approved", age_min=1)
    a = args(app, tmp_path, )
    a.ids = [wait, live, ok, "apr_nope"]
    ids, skip = pick(app, a)
    assert ids == [ok]  # 显式点名的已批准卡也能藏（用户点名），但待批的、手机任务还在跑的、不存在的不动
    assert "等批准" in skip[wait] and "手机任务还在跑" in skip[live] and skip["apr_nope"] == "不存在"
