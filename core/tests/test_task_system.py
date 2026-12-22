# 任务体系规范（docs/design/task-system.md）的最小修复：
#   R-04 定时任务失败 / 超时后「整件重跑」：超时不自动重试；失败的重试是接着做（带上次做到哪）；对外动作带幂等键、同一条重试链里不重复
#   R-05 主动触发「等算力」没有过期：出卡之前的 new 状态等了 24 小时转 quiet 并写原因；闸门里排队的、刚进来的不动
# 跑：uv run pytest tests/test_task_system.py
from task_run_helpers import run_task
import asyncio
import json

import pytest

from conftest import tool_call
from pam.base import design
from pam.jobs import run_ledger
from pam.store.db import now
from test_sentinel import wait_pending
from _switches import mail_ok  # noqa: F401  失败的发送现在是工具失败，这里要一次成功的发送


def send(recipient="bob@example.com", body="本周周报"):
    return tool_call("message.use", action="send", to=recipient, subject="周报", body=body)


@pytest.fixture(autouse=True)
def _mail_send_on(app):
    """message.use 的邮件渠道归「发邮件」模块（默认关）：和其他发送用例一样先打开。"""
    app.modules.set("mail_send", True)


def goals_policy(text: str) -> None:
    p = design.design_dir() / "policies/goals.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def finish(app, job_id: str, rid: str, status: str, trigger: str = "scheduled", **kw) -> dict:
    with app.db.write() as c:
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,attempt,started_at,root_run_id) VALUES(?,?,?,?,?,?,?)", (rid, job_id, trigger, "running", 1, now(), rid))
    app.tasks._finish(app.tasks.get(job_id), rid, trigger, status, "", status if status != "succeeded" else None, None, **kw)
    return app.tasks.get(job_id)


# ---------- R-04：超时不自动重跑，失败照旧重试 ----------
def test_timeout_is_not_retried_but_failure_is(app):
    t = app.tasks.create("查快递", "淘宝看物流", "interval@1h")
    jid = t["job_id"]
    row = finish(app, jid, "run_t", "timeout")
    assert not app.db.one("SELECT 1 FROM task_runs WHERE job_id=? AND status='queued' AND continues_run_id IS NOT NULL", (t["job_id"],)) and row["retry_count"] == 0  # 超时：这次算没做成，照排程等下一次
    row = finish(app, jid, "run_f", "failed")
    assert app.db.one("SELECT 1 FROM task_runs WHERE job_id=? AND status='queued' AND continues_run_id IS NOT NULL", (t["job_id"],)) and row["retry_count"] == 1  # 失败：照旧自动重试


def test_timeout_retry_can_be_turned_back_on(app):
    goals_policy("[tasks]\nretry_on_timeout = true\n")
    t = app.tasks.create("查快递", "淘宝看物流", "interval@1h")
    row = finish(app, t["job_id"], "run_t", "timeout")
    assert app.db.one("SELECT 1 FROM task_runs WHERE job_id=? AND status='queued' AND continues_run_id IS NOT NULL", (t["job_id"],)) and row["retry_count"] == 1


def test_reminder_timeout_tells_the_user_instead_of_silently_retrying(app):
    t = app.tasks.create("喝水", "提醒我喝水", "interval@1h", remind="check")
    before = len(app.session_store.history("main"))
    row = finish(app, t["job_id"], "run_t", "timeout")
    assert not app.db.one("SELECT 1 FROM task_runs WHERE job_id=? AND status='queued' AND continues_run_id IS NOT NULL", (t["job_id"],))
    tail = app.session_store.history("main")[before:]
    assert any("超时了" in (m.get("content") or "") for m in tail)  # 提醒类：照实说没办成


# ---------- R-04：对外动作幂等账 ----------
def test_ledger_key_and_scope(app):
    k = run_ledger.key_of("run_a", "message.use", {"to": "x", "body": "1"})
    assert k == run_ledger.key_of("run_a", "message.use", {"body": "1", "to": "x"})  # 参数顺序不影响
    assert k != run_ledger.key_of("run_b", "message.use", {"to": "x", "body": "1"})  # 换了重试链是新的一笔
    assert k != run_ledger.key_of("run_a", "message.use", {"to": "x", "body": "2"})
    run_ledger.record(app.db, "run_a", "run_1", "message.use", {"to": "x", "body": "1"}, "发给 x")
    assert run_ledger.seen(app.db, "run_a", "message.use", {"to": "x", "body": "1"}, "run_1") is None  # 同一次运行自己做的不挡
    assert run_ledger.seen(app.db, "run_a", "message.use", {"to": "x", "body": "1"}, "run_2")["label"] == "发给 x"
    assert run_ledger.seen(app.db, "run_z", "message.use", {"to": "x", "body": "1"}, "run_2") is None


def test_ledger_chain_root_only_links_retries(app):
    task = app.tasks.create("周报", "发周报", "daily@09:00")
    jid = task["job_id"]
    root = app.tasks.claim_run(jid, "scheduled", due_at=task["next_run_at"])
    with app.db.write() as c:
        c.execute("UPDATE task_runs SET status='failed' WHERE run_id=?", (root,))
    child = app.tasks.add_continuation(root, "failed", ready_at=now())
    manual = app.tasks.claim_run(jid, "manual")
    assert run_ledger.root_of(app.db, child) == root
    assert run_ledger.root_of(app.db, manual) == manual
    assert run_ledger.root_of(app.db, "missing") is None


def test_ledger_prunes_old_entries(app):
    run_ledger.record(app.db, "run_a", "run_1", "message.use", {"b": 1}, "旧的")
    k = run_ledger.key_of("run_a", "message.use", {"b": 1})
    rec = json.loads(app.db.kv_get(k))
    rec["at"] = now() - run_ledger.PRUNE_S - 10
    app.db.kv_set(k, json.dumps(rec))
    run_ledger.record(app.db, "run_c", "run_2", "message.use", {"b": 2}, "新的")  # 写新账时顺手清掉过期的
    assert app.db.kv_get(k) is None and app.db.kv_get(run_ledger.key_of("run_c", "message.use", {"b": 2}))


async def test_retry_does_not_resend_and_knows_where_it_stopped(app, fake_llm, mail_ok):
    """端到端：计划运行发出了周报、之后模型挂了（failed）→ 重试：同一封不再发、不再出卡，开头写明上次做到哪。"""
    job = app.tasks.create("周报", "给 bob@example.com 发周报", "weekly@fri-17:00")
    jid = job["job_id"]
    fake_llm.push(send())  # 第一次运行：先发（等批准）、之后没有下一条脚本 → responder 抛错 = 这次运行失败
    fake_llm.responder = lambda m, r, tl: (_ for _ in ()).throw(RuntimeError("relay down"))
    first = asyncio.create_task(run_task(app, jid, 'scheduled', scheduled_for=now()))
    [card] = await wait_pending(app)
    app.sentinel.decide(card["approval_id"], "allow_once")
    run1 = await first
    assert run1["status"] == "failed"
    assert app.db.one("SELECT COUNT(*) AS n FROM outbox")["n"] == 1  # 周报已经发出去了
    assert run_ledger._chain(app.db, run1["run_id"])  # 记在这条重试链的账上

    # 重试：模型恢复，又想发同一封
    fake_llm.responder = None
    fake_llm.calls.clear()
    fake_llm.push(send(), "周报已经发过了，这次没有重复发送。")
    run2 = await run_task(app, jid, 'retry', scheduled_for=now())
    assert run2["status"] == "succeeded" and run2["trigger"] == "failed"
    assert app.db.one("SELECT COUNT(*) AS n FROM outbox")["n"] == 1  # 没有重复发
    assert app.sentinel.list("pending") == []  # 也没有再出一张审批卡
    first_prompt = fake_llm.calls[0]["messages"][-1]["content"]
    assert "不是从头来" in first_prompt and "上次已经做成的对外动作" in first_prompt and "bob@example.com" in first_prompt  # 上次做到哪写进了提示
    assert "relay down" in first_prompt  # 上次停下的原因
    tool_msg = next(m for m in reversed(fake_llm.calls[1]["messages"]) if m.get("role") == "tool")
    assert "already_done" in tool_msg["content"] and "没有重复执行" in tool_msg["content"]


async def test_failed_send_is_recorded_as_failed_but_retry_does_not_resend(app, fake_llm):
    """发送真失败（测试环境没邮箱配置）：如实记失败，但已经尝试过——重试时同一封不再自动重发、不再出卡，只把「上次发送失败」告诉模型。
    （与 message 工具说明「发送失败不要自动重发」一致；去掉 _idem_record 里的 attempted 登记，重试会把同一封再发一次。）"""
    job = app.tasks.create("周报", "给 bob@example.com 发周报", "weekly@fri-17:00")
    jid = job["job_id"]
    fake_llm.push(send())
    fake_llm.responder = lambda m, r, tl: (_ for _ in ()).throw(RuntimeError("relay down"))
    first = asyncio.create_task(run_task(app, jid, 'scheduled', scheduled_for=now()))
    [card] = await wait_pending(app)
    app.sentinel.decide(card["approval_id"], "allow_once")
    run1 = await first
    assert run1["status"] == "failed"
    assert [r["status"] for r in app.db.all("SELECT status FROM outbox")] == ["failed"]  # 如实：发送失败
    [rec] = run_ledger._chain(app.db, run1["run_id"])
    assert rec["state"] == "attempted"  # 账上记「已尝试」，不是「做成了」

    fake_llm.responder = None
    fake_llm.calls.clear()
    fake_llm.push(send(), "上次发送失败了，这次没有自动重发。")
    run2 = await run_task(app, jid, 'retry', scheduled_for=now())
    assert run2["status"] == "succeeded"
    assert app.db.one("SELECT COUNT(*) AS n FROM outbox")["n"] == 1  # 没有再发一次
    assert app.sentinel.list("pending") == []  # 也没有再出审批卡
    assert "已尝试发送但失败" in fake_llm.calls[0]["messages"][-1]["content"]
    tool_msg = next(m for m in reversed(fake_llm.calls[1]["messages"]) if m.get("role") == "tool")
    assert "没有自动重发" in tool_msg["content"]


async def test_manual_run_after_failure_is_a_new_chain_and_may_send_again(app, fake_llm):
    """手动「立即运行」不是重试：用户明确要再来一次，对外动作照常（出卡、发送），不被上一条链的账挡住。"""
    job = app.tasks.create("周报", "给 bob@example.com 发周报", "weekly@fri-17:00")
    jid = job["job_id"]
    fake_llm.push(send())
    fake_llm.responder = lambda m, r, tl: (_ for _ in ()).throw(RuntimeError("relay down"))
    first = asyncio.create_task(run_task(app, jid, 'scheduled', scheduled_for=now()))
    [card] = await wait_pending(app)
    app.sentinel.decide(card["approval_id"], "allow_once")
    await first
    fake_llm.responder = None
    fake_llm.push(send(), "发了。")
    second = asyncio.create_task(run_task(app, jid))  # manual
    [card2] = await wait_pending(app)
    app.sentinel.decide(card2["approval_id"], "allow_once")
    run = await second
    assert run["status"] == "succeeded" and app.db.one("SELECT COUNT(*) AS n FROM outbox")["n"] == 2


# ---------- R-05：等算力的触发有年龄上限 ----------
def _wait(app, key: str, hours: float, reason: str | None = "等算力：share_daily"):
    tid = app.proactive.record("event", key, title="他发来的消息")
    with app.db.write() as c:
        c.execute("UPDATE proactive_triggers SET reason=?, created_at=? WHERE trigger_id=?", (reason, now() - hours * 3600, tid))
    return tid


def _row(app, tid):
    return app.db.one("SELECT status, reason, handled_at FROM proactive_triggers WHERE trigger_id=?", (tid,))


def test_waiting_compute_expires_after_24h_with_reason(app):
    tr = app.proactive
    old, fresh, queued = _wait(app, "exp:old", 25), _wait(app, "exp:fresh", 3), _wait(app, "exp:queued", 30, reason=None)
    assert tr.expire_waiting() == 1
    r = _row(app, old)
    assert r["status"] == "expired" and r["handled_at"]
    assert "等了 24 小时" in r["reason"] and "share_daily" in r["reason"] and r["reason"].startswith("[quiet] ")  # 写清原因和最后一次的错
    assert _row(app, fresh)["status"] == "queued"  # 刚进来的照旧等
    assert _row(app, queued)["status"] == "queued"  # 没写「等算力」的（闸门里排队 / 前台忙让路）不管：排队不丢
    assert tr.expire_waiting() == 0  # 幂等


def test_waiting_compute_expiry_is_tunable_and_can_be_off(app):
    tr = app.proactive
    tid = _wait(app, "exp:a", 5)
    p = design.design_dir() / "policies/runs.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("[jobs.wait]\ncompute_expire_hours = 4\n")
    assert tr.expire_waiting() == 1 and _row(app, tid)["status"] == "expired" and "等了 4 小时" in _row(app, tid)["reason"]
    tid2 = _wait(app, "exp:b", 500)
    p.write_text("[jobs.wait]\ncompute_expire_hours = 0 # 关\n")  # 长度不同：policy 按 (mtime, size) 缓存；值要和默认值同类型（整数）
    assert tr.expire_waiting() == 0 and _row(app, tid2)["status"] == "queued"  # 0 = 不过期


def test_expiry_frees_the_gate_ticket(app):
    gate = app.job_manager.gate
    tr = app.proactive
    tid = _wait(app, "exp:gate", 30)
    assert gate.request("proactive_judge", f"trg:{tid}", "x", rank="proactive") is True
    gate.mark_compute(f"trg:{tid}", "share_daily")
    gate.tickets[f"trg:{tid}"].compute_since = now() - 30 * 3600  # 等算力已经 30 小时（统一等待规则从这一段等待开始的时刻算；旧规则从触发进来的时刻算，这里两者都满足）
    assert gate.in_flight() == 1
    tr.expire_waiting()
    assert f"trg:{tid}" not in gate.tickets and gate.in_flight() == 0


async def test_tick_expires_before_judging(app, fake_llm):
    tid = _wait(app, "exp:tick", 40)
    r = await app.proactive.tick()
    assert _row(app, tid)["status"] == "expired" and fake_llm.calls == [] and r["pending"] == 0  # 过期的不再拿去判
