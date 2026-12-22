# PR #5 审阅里「作业 / 审批 / 配对」这 7 项的反例测试（每条照着审查给的最小复现写，只测根因修好以后不再发生的那件事）：
#   1. 远端审批：本机（显示端）的决定要把他点的那个选项原样记下来、转发给执行 Core（option_id 为准），
#      不能把范围置空后按「收件人有没有 @」在另一台机器上再猜一次（混合模式：本地已批准、远端 scope=None 拒绝、调用等到超时）；
#   2. 关停恢复：旧实例写成终态和建立接续在同一个事务里，接续建不起来时旧行仍是 running，下次恢复还找得到它（不会另起一根重跑外部动作）；
#   3. 准入票：手动和计划同池排队时共用 sched:<job_id>，谁先退出都不能把另一个已获准、还没开跑的运行手里的票放掉（在办计数失效）；
#   4. 本进程没有执行体的 running 行：写终态后要照统一入口发布收尾，运行中心不能还显示在跑（再点停止会回 not_found）；
#   5. 调度器派发：读运行行 / 取任务失败也要撤掉派发备忘，这一行不能从此被跳过直到重启；
#   6. 配对重放：提交成功后才更新重放记录里的令牌摘要，提交失败时旧令牌仍被下一次重放作废（不能两枚 access token 并存）；
#   7. permissions.grant 已经解析好的渠道（channel:call）不能被 propose_rule 按 @ 二次猜成 sms（电话授权 / 拒绝规则都记错）。
#
# 跑：cd core && ./.venv/bin/python -m pytest tests/test_review_jobs.py -q
from __future__ import annotations

import asyncio
import json
import sqlite3

import pytest

from approval_helpers import confirm_rule
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, Tool, ToolContext
from pam.store.events import TASKS_UPDATED
from pam.store.db import now
from pam.tasking.tasks import Scheduler
from test_desktop_hybrid import install, pair  # noqa: F401  pair 是两台 Core 的集成夹具（混合模式）


def make_task(app, key: str = "interval@1h", title: str = "每周整理") -> dict:
    return app.tasks.create(title, "整理一下资料", key)


def claim_scheduled(app, task: dict) -> str:
    rid = app.tasks.claim_run(task["job_id"], "scheduled", due_at=app.tasks.get(task["job_id"])["next_run_at"])
    assert rid
    return rid


def run_row(app, rid: str) -> dict:
    row = app.db.one("SELECT * FROM task_runs WHERE run_id=?", (rid,))
    assert row is not None
    return row


def mark_running(app, rid: str) -> None:
    with app.db.write() as c:
        c.execute("UPDATE task_runs SET status='running', started_at=? WHERE run_id=?", (now(), rid))


def queued_continuation(app, parent: str) -> dict | None:
    return app.db.one("SELECT * FROM task_runs WHERE continues_run_id=? AND status='queued'", (parent,))


# ---------- 1. 远端审批：本机选的那一项要原样转发（option_id 为准） ----------
def install_send(local, cloud, handler, approval="ask"):
    """云端执行的对外发送工具（带收件人范围）：卡上因此有「以后发给这个人 / 以后这个渠道」两档放权，
    只按 decision 还原选项的老做法在这种卡上分不清是哪一档。"""
    async def forbidden(*_):
        raise AssertionError("云端工具不能在 Mac 执行")

    params = {"type": "object", "properties": {"recipient": {"type": "string"}, "body": {"type": "string"}}}
    local_tool = Tool("test.send", "test", params, forbidden, approval=approval, scope_fields=("recipient", "to"))
    cloud_tool = Tool("test.send", "test", params, handler, approval=approval, scope_fields=("recipient", "to"))
    local_tool.placement = cloud_tool.placement = "cloud"
    local.tools.register(local_tool)
    cloud.tools.register(cloud_tool)


async def test_remote_approval_forwards_the_option_the_user_picked(pair):
    """Mac 上点「以后发给这个人」：决定里要留下这一项，转发时按 option_id 交给云端（不是把范围置空、让云端按 decision 猜）。"""
    local, cloud = pair
    hits = []

    async def handler(app, ctx, args):
        hits.append(args["recipient"])
        return "sent"

    async def labeler(card, slots, sid):
        return {s["id"]: f"选项-{s['id']}" for s in slots}

    cloud.sentinel.labeler = labeler
    install_send(local, cloud, handler)
    task = asyncio.create_task(local.tool_executor.exec_tool(
        "call_0", "test.send", {"recipient": "bob@example.com", "body": "周报"},
        ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), ""))

    async def pending():
        while not (row := local.db.one("SELECT * FROM approvals WHERE status='pending'")):
            await asyncio.sleep(0.02)
        return row

    row = await asyncio.wait_for(pending(), 10)
    assert row["executor"] == "remote"
    labels = json.loads(row["card"]).get("option_labels") or {}
    assert {"allow_always:recipient", "allow_always:channel"} <= set(labels)  # 这张卡上真有两档放权

    decided = local.sentinel.decide(row["approval_id"], "allow_always", option_id="allow_always:recipient", by={"via": "card"})
    assert decided["status"] == "approved"
    by = json.loads(decided["decided_by"])
    assert (by.get("rule") or {}).get("option_id") == "allow_always:recipient"  # 决定里持久保存了他点的那一项
    assert (by.get("rule") or {}).get("scope_kind") == "recipient"
    assert local.db.all("SELECT * FROM grants") == []  # 授权由执行它的那台 Core 写，本机不落 Grant

    await local.hybrid._send_approvals()  # 转发：option_id 一起交给云端
    result = await asyncio.wait_for(task, 10)
    assert result["status"] == "ok" and result["content"] == "sent" and hits == ["bob@example.com"]
    grant = cloud.db.one("SELECT * FROM grants WHERE effect='allow'")
    assert grant is not None and (grant["tool"], grant["scope_kind"], grant["scope_value"]) == ("channel:email", "recipient", "bob@example.com")


# ---------- 2. 关停恢复：终态和接续同一个事务 ----------
def test_recover_keeps_the_old_run_when_the_continuation_cannot_be_created(app, monkeypatch):
    """接续建不起来（库错）：旧实例不能已经提交成 cancelled，否则下次恢复找不到它、调度器另起一根重跑，外部动作会被再做一遍。"""
    task = make_task(app)
    rid = claim_scheduled(app, task)
    mark_running(app, rid)

    def boom(*_a, **_k):
        raise RuntimeError("db 故障：接续写不进去")

    monkeypatch.setattr(app.tasks, "claim_run", boom)
    with pytest.raises(RuntimeError):
        app.tasks.recover()
    row = run_row(app, rid)
    assert row["status"] == "running" and row["finished_at"] is None  # 同一个事务回滚：下次恢复还认得出这条中断
    assert queued_continuation(app, rid) is None

    monkeypatch.undo()
    assert app.tasks.recover() == 1
    row = run_row(app, rid)
    assert (row["status"], row["error"], row["reason_code"]) == ("cancelled", "interrupted", "interrupted")
    child = queued_continuation(app, rid)
    assert child is not None and child["trigger"] == "interrupted" and child["attempt"] == 2
    assert app.tasks.recover() == 0  # 幂等：不会多出第二条接续


# ---------- 3. 准入票归这一次执行：手动退出不替计划运行放票 ----------
async def test_manual_finish_keeps_the_ticket_a_scheduled_run_already_passed(app, monkeypatch):
    """手动这次先结束：计划那次已经凭同一张 sched:<job_id> 获准、还排在队里，票不能被手动那次放掉——
    放掉它就带着一张不存在的票开跑，闸门的在办计数从此少一份。"""
    gate = app.job_manager.gate
    assert gate is not None
    task = make_task(app)
    jid = task["job_id"]
    scheduled = claim_scheduled(app, task)
    manual = app.tasks.claim_run(jid, "manual")
    assert manual
    seen = {}

    async def execute(_task, trigger, _rid, _scheduled_for):
        seen[trigger] = gate.tickets.get(f"sched:{jid}") is not None
        return "ok", None

    monkeypatch.setattr(app.tasks, "_execute", execute)
    await asyncio.gather(app.tasks.run(manual), app.tasks.run(scheduled))
    assert seen == {"manual": True, "scheduled": True}  # 手动走过来时票在；计划开跑时票仍然在
    assert f"sched:{jid}" not in gate.tickets  # 两次都退出后票才还清


# ---------- 4. 没有本进程执行体的 running 行：写终态后统一发布收尾 ----------
def test_stopping_a_run_without_a_local_executor_publishes_its_end(app):
    from pam.jobs import registry as R
    from pam.jobs import ui as jobs_ui

    task = make_task(app)
    rid = claim_scheduled(app, task)
    mark_running(app, rid)
    app.tasks._book_run(task["job_id"], True)  # 上次进程留下的登记行：运行中心那一行还写着在跑
    row = next(r for r in jobs_ui.payload(app)["rows"] if r["key"] == f"sched:{task['job_id']}")
    assert row["state"] in (R.RUNNING, R.STARTING)

    finished = []
    app.bus.observe(lambda ev: finished.append(ev["payload"]) if ev["event"] == TASKS_UPDATED and ev["payload"].get("change") == "run_finished" else None)
    assert app.tasks.stop_run(rid) is True
    assert app.db.one("SELECT finished_at FROM task_runs WHERE run_id=?", (rid,))["finished_at"] is not None  # 取消已持久提交
    row = run_row(app, rid)
    assert (row["status"], row["error"]) == ("cancelled", "stopped")
    assert any(p.get("run_id") == rid and p.get("status") == "cancelled" for p in finished)  # 收尾状态发布了
    assert not [r for r in jobs_ui.payload(app)["rows"] if r["key"] == f"sched:{task['job_id']}" and r["state"] in (R.RUNNING, R.STARTING)]
    assert app.tasks.stop_run(rid) is True  # 再点一次照旧认得出这一次运行


# ---------- 5. 派发备忘：读运行行 / 取任务失败也要清理 ----------
async def test_scheduler_handoff_cleanup_covers_the_lookup_steps(app, monkeypatch):
    sch = Scheduler(app, app.db, app.cfg)
    task = make_task(app)
    rid = claim_scheduled(app, task)
    sch._handed.add(rid)

    def boom(job_id):
        raise KeyError(job_id)

    monkeypatch.setattr(app.tasks, "get", boom)
    with pytest.raises(KeyError):
        await sch._run(rid)
    assert rid not in sch._handed  # 取任务失败也要撤掉派发备忘
    monkeypatch.undo()
    assert rid in sch.claim()  # 下一拍还认领得到，不会一直跳过到进程重启

    sch._handed.add("run_gone")
    await sch._run("run_gone")  # 运行行已经不在了：同样清掉
    assert "run_gone" not in sch._handed


# ---------- 6. 配对重放：提交成功后才更新重放记录 ----------
class _CommitFails:
    """只让最外层 COMMIT 失败（磁盘满 / I/O 错的形状）：事务整体回滚，进程里的东西不能先改。"""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, *args):
        if sql.strip().upper().startswith("COMMIT"):
            raise sqlite3.OperationalError("disk I/O error")
        return self._conn.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def test_pairing_replay_record_follows_the_commit(app, monkeypatch):
    """重放时提交失败：库里的旧令牌因回滚仍然有效，重放记录也必须还指着它们；否则下一次重放作废的是一对从未提交过的摘要，
    旧令牌继续有效，同一个设备上两枚 access token 同时可用。"""
    token = app.auth.create_pairing("mac1")["token"]
    first = app.auth.redeem_pairing(token, "phone1", "android", "Pixel", "phone")
    assert app.auth.check_access(first["access_token"])["node_id"] == "phone1"

    real = app.db.conn
    monkeypatch.setattr(app.db, "conn", _CommitFails(real))
    with pytest.raises(sqlite3.Error):
        app.auth.redeem_pairing(token, "phone1", "android", "Pixel", "phone")
    monkeypatch.setattr(app.db, "conn", real)

    again = app.auth.redeem_pairing(token, "phone1", "android", "Pixel", "phone")
    assert again["access_token"] != first["access_token"]
    with pytest.raises(Exception):
        app.auth.check_access(first["access_token"])  # 上次重放失败不代表那一对能留下来：这次重放照旧把它作废
    live = app.db.all("SELECT kind FROM auth_tokens WHERE node_id='phone1' AND revoked=0")
    assert sorted(r["kind"] for r in live) == ["access", "refresh"]  # 只有一对有效令牌


# ---------- 7. 常设授权沿用已解析的渠道（电话不能被猜成短信） ----------
async def test_granting_a_call_keeps_the_resolved_channel(app):
    from pam.tools import permissions as misc

    phone = "+8613800138000"
    mid = app.session_store.add_message("main", "user", "以后给这个号码打电话不用问我")
    ctx = ToolContext(session_id="main", origin="chat", turn={"input_id": mid}, turn_id="turn_call", allow=ALLOW_ALL)
    out = await misc._perm_grant(app, ctx, {"recipient": phone, "channel": "call"})
    assert out["status"] == "confirm" and out["scope"] == {"recipient": phone}
    card = json.loads(app.db.one("SELECT card FROM approvals WHERE approval_id=?", (out["approval_id"],))["card"])
    assert card["channel"] == "call"  # 卡上写的是电话，不是按号码猜出来的短信

    await confirm_rule(app, out["approval_id"], "allow_always:recipient")
    allowed = app.db.all("SELECT * FROM grants WHERE effect='allow'")
    assert [(g["tool"], g["scope_kind"], g["scope_value"]) for g in allowed] == [("channel:call", "recipient", phone)]

    deny_mid = app.session_store.add_message("main", "user", "以后别再给这个号码打电话")
    deny_ctx = ToolContext(session_id="main", origin="chat", turn={"input_id": deny_mid}, turn_id="turn_call2", allow=ALLOW_ALL)
    deny = await misc._perm_grant(app, deny_ctx, {"recipient": phone, "channel": "call", "effect": "deny"})
    await confirm_rule(app, deny["approval_id"], "deny_always:recipient")
    denied = app.db.all("SELECT * FROM grants WHERE effect='deny'")
    assert [(g["tool"], g["scope_kind"], g["scope_value"]) for g in denied] == [("channel:call", "recipient", phone)]
    assert app.db.all("SELECT * FROM grants WHERE effect='allow' AND tool='channel:sms'") == []
