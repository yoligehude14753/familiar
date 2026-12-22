# 定时任务的审批等满没人批（R-03，2026-11-15 用户定）：不作废，留成「待你批准」，下次打开仍能批准并接着做；重启也不作废。
# 付款卡、用户当面发起的请求照旧超时作废；expire_stale 只作废真正失效的。
from pam.base.tool_api import ALLOW_ALL
from task_run_helpers import run_task

import asyncio
import json

from approval_helpers import click
from conftest import tool_call
from pam.runtime import shutdown
from pam.jobs import bg
from pam.app import App
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import Tool, ToolContext

import pytest

ARGS = {"recipient": "bob@example.com", "subject": "周报", "body": "本周…"}


@pytest.fixture(autouse=True)
def _mail_send_on(app):
    """message.use 的邮件渠道归「发邮件」模块（默认关）：先打开。"""
    app.modules.set("mail_send", True)


def send_tool(app):
    """直接送审用的发送工具：别名的审批由 approval_fn 按参数算（exec_tool_body 送审前替换），这里照做一遍（04 TA-F3）。"""
    from dataclasses import replace

    tool = app.tools.get("message.use")
    return replace(tool, approval=tool.approval_fn(app, {"action": "send", "to": ARGS["recipient"], "body": ARGS["body"]}))


def send(recipient="bob@example.com", body="你好"):
    return tool_call("message.use", action="send", to=recipient, subject="hi", body=body)


def policy_later(**kw):
    """覆盖 policies/approvals.toml 的 [later] 段（运行时覆盖目录，下一次读取生效）。"""
    from pam.base import design

    p = design.design_dir() / "policies/approvals.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("[later]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in kw.items()))


def policy_file(text):
    from pam.base import design

    p = design.design_dir() / "policies/approvals.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def job_ctx(app, title="周报", **kw):
    job = app.tasks.create(title, f"给 bob 发{title}", "weekly@fri-17:00")
    rid = app.tasks.claim_run(job["job_id"], "manual")
    sid = app.session_store.new_session("task", parent_id=job["job_id"], context={"idem": {"run": rid, "root": rid}})
    with app.db.write() as c:
        c.execute("UPDATE task_runs SET status='succeeded' WHERE run_id=?", (rid,))
    return job, ToolContext(session_id=kw.pop("session_id", sid), origin="schedule", job_id=job["job_id"], turn_id="t1", **{'allow': ALLOW_ALL, **kw})


async def park(app, args=None, job=None, ctx=None):
    """送审一张定时任务的卡并等到它留成「待你批准」；返回 (GateResult, 卡行)。"""
    if ctx is None:
        job, ctx = job_ctx(app)
    app.sentinel.timeout_s = 0.15
    res = await app.sentinel.gate(send_tool(app), args or ARGS, ctx, later_ok=True)
    return res, app.db.one("SELECT * FROM approvals WHERE approval_id=?", (res.approval_id,)), ctx


def row_of(app, aid):
    return app.db.one("SELECT * FROM approvals WHERE approval_id=?", (aid,))


async def test_schedule_timeout_keeps_pending_later_card(app):
    res, row, _ = await park(app)
    assert not res.allowed and res.decision == "pending_later" and res.approval_id
    assert row["status"] == "pending" and row["decision"] is None  # 没作废，也没决定
    v = app.sentinel.view(row)
    assert v["status"] == "pending" and v["later"] is True and "待你批准" in v["later_label"]
    assert v["card"]["kind"] == "send" and v["card"]["recipient"] == "bob@example.com" and v["source"]["kind"] == "schedule"
    # 聊天（主聊天含定时任务来源的卡）、审批列表都带着这张可操作的卡
    assert [a["approval_id"] for a in app.sentinel.for_session("main")] == [row["approval_id"]]
    lst = (await Rpc(app, lambda c: asyncio.ensure_future(c)).call("approvals.list", {}, None))["approvals"]
    assert [a["approval_id"] for a in lst] == [row["approval_id"]] and lst[0]["later"] is True
    assert any(e["event"] == "approval.later" and e["payload"]["approval_id"] == row["approval_id"] for e in app.bus.since(0, 10000))
    assert app.db.one("SELECT COUNT(*) AS n FROM outbox")["n"] == 0  # 这一步这次没做


async def test_approve_later_continues_from_the_stopped_step(app, fake_llm):
    """端到端：定时任务要发邮件→等满没人批→运行收尾、卡留着→用户之后批准→在同一个运行会话里把那一步做了。"""
    job = app.tasks.create("周报", "给 bob@example.com 发周报", "weekly@fri-17:00")
    app.sentinel.timeout_s = 0.3
    fake_llm.push(send(body="本周周报"), "发送还没批准，先备好了。")
    run = await run_task(app, job['job_id'])
    assert run["status"] == "succeeded"
    assert app.db.one("SELECT COUNT(*) AS n FROM outbox")["n"] == 0
    row = app.db.one("SELECT * FROM approvals WHERE job_id=? AND audit=0", (job["job_id"],))
    assert row["status"] == "pending" and app.sentinel.view(row)["later"] is True
    run_sid = json.loads(row["later"])["sid"]
    assert app.db.one("SELECT kind FROM sessions WHERE session_id=?", (run_sid,))["kind"] == "task"
    # 用户打开后批准（可以改正文）
    out = await click(app, fake_llm, {"approval_id": row["approval_id"], "decision": "allow_once", "body": "改过的周报"}, others=["已发给 bob。"])
    assert out["approval"]["status"] == "approved"  # 点的那一下接口自己决定、回执里的卡已是决定后的状态（点完再发一条消息让模型回一句）
    assert row_of(app, row["approval_id"])["replaced_by"] == out["approval"]["approval_id"]
    row = row_of(app, out["approval"]["approval_id"])
    await asyncio.gather(*bg.pending("tasks."))
    ob = app.db.one("SELECT * FROM outbox")
    assert ob["body"] == "改过的周报" and ob["recipient"] == "bob@example.com"  # 做的是用户批准的那一份
    assert app.db.one("SELECT COUNT(*) AS n FROM approvals WHERE status='pending'")["n"] == 0  # 接着做时没有再出一张卡
    assert app.db.one("SELECT COUNT(*) AS n FROM approvals WHERE job_id=? AND execution_state IN ('succeeded','failed')", (job["job_id"],))["n"] == 1
    assert any(m["content"] == "已发给 bob。" for m in app.session_store.history("main")[-4:])  # 结果照常发给用户
    assert row_of(app, row["approval_id"])["consumed_at"]  # 这张批准只认一次
    assert app.tasks.resume_approved() == 0  # 不会再接第二遍
    # 接着做的那一轮在原来的运行会话里，输入写明是用户批准了停下的那一步
    assert any("已由 Familiar 执行" in str(c["messages"][-1]["content"]) for c in fake_llm.calls)
    # 批准之后那一步的结果写回卡上
    assert json.loads(row_of(app, row["approval_id"])["outcome"])["state"] in ("sent", "unsent", "failed")


async def test_still_there_after_restart_and_other_process(app, fake_llm):
    """Core 重启：还在等的（没到时限）留成待你批准；已经留成的原样；别的进程（新 App）看到的还是可批的卡。"""
    job, ctx = job_ctx(app)
    t = asyncio.create_task(app.sentinel.gate(send_tool(app), ARGS, ctx, later_ok=True))
    for _ in range(100):
        if app.sentinel.list("pending"):
            break
        await asyncio.sleep(0.05)
    row = app.sentinel.list("pending")[0]
    assert json.loads(row["later"]).get("parked_at") is None  # 600 秒还没到：普通待批
    shutdown.begin()  # 关停取消在等的回合：定时任务的卡不作废
    try:
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
    finally:
        shutdown.reset()
    assert row_of(app, row["approval_id"])["status"] == "pending"
    # 新进程启动
    other = App(app.cfg, llm=fake_llm)
    try:
        assert other.sentinel.expire_stale() == 0 and other.sentinel.stale_kept == 1
        r = other.db.one("SELECT * FROM approvals WHERE approval_id=?", (row["approval_id"],))
        assert r["status"] == "pending" and other.sentinel.view(r)["later"] is True
        # 已留成的再启动一次：原样
        assert other.sentinel.expire_stale() == 0 and other.sentinel.stale_kept == 1
    finally:
        await other.close()


async def test_expire_stale_only_voids_invalid(app):
    """expire_stale：聊天里的待批照旧作废；定时任务的卡只在任务已删 / 宿主消息不在时作废（不按时间），有效的留着。"""
    import time

    ok_job, _ = job_ctx(app, "有效")
    gone_job, _ = job_ctx(app, "将删")
    sid = app.session_store.new_session("task", title="x", parent_id=ok_job["job_id"])
    mid = app.session_store.post_agent_message(sid, "卡挂在这条消息后", meta={})

    def put(aid, job_id, message_id=None, later=True, origin="schedule", age=0.0, parked=True):
        info = json.dumps({"sid": sid, "tk": "[]", "payload": "{}", **({"parked_at": time.time()} if parked else {})}) if later else None
        with app.db.write() as c:
            c.execute("INSERT INTO approvals(approval_id,tool,payload,origin,session_id,status,created_at,job_id,message_id,later,card)"
                      " VALUES(?,?,?,?,?,'pending',?,?,?,?,?)",
                      (aid, "message.use", json.dumps(ARGS), origin, sid, time.time() - age, job_id, message_id, info,
                       json.dumps({"kind": "send", "channel": "email", "recipient": "bob@example.com"})))

    put("apr_keep", ok_job["job_id"], mid)
    put("apr_keep_nomsg", ok_job["job_id"], None)
    put("apr_gone_job", gone_job["job_id"], mid)
    with app.db.write() as c:
        c.execute("DELETE FROM tasks WHERE job_id=?", (gone_job["job_id"],))  # 直接删行：模拟任务已经不在
    put("apr_gone_msg", ok_job["job_id"], "msg_does_not_exist")
    put("apr_chat", None, None, later=False, origin="chat")
    put("apr_unparked", ok_job["job_id"], mid, parked=False)
    put("apr_old", ok_job["job_id"], mid, age=90 * 86400)  # 放了三个月也不过期
    assert app.sentinel.expire_stale() == 3  # apr_gone_job / apr_gone_msg / apr_chat
    st = {r["approval_id"]: r for r in app.db.all("SELECT * FROM approvals WHERE audit=0")}
    assert {a for a, r in st.items() if r["status"] == "pending"} == {"apr_keep", "apr_keep_nomsg", "apr_unparked", "apr_old"}
    assert json.loads(st["apr_gone_job"]["decided_by"])["via"] == "gone" and st["apr_gone_job"]["status"] == "timed_out"
    assert json.loads(st["apr_gone_msg"]["decided_by"])["via"] == "gone"
    assert st["apr_chat"]["status"] == "timed_out" and json.loads(st["apr_chat"]["decided_by"])["via"] == "timeout"
    assert json.loads(st["apr_unparked"]["later"]).get("parked_at")  # 启动时补留成待你批准
    v = app.sentinel.view(app.db.one("SELECT * FROM approvals WHERE approval_id='apr_gone_job'"))
    assert v["outcome"]["state"] == "voided" and "不在了" in v["outcome"]["label"]


async def test_payment_and_user_present_keep_original_timeout(app):
    """付款卡、用户当面发起的请求：等满照旧记 timed_out，不留成待你批准。"""
    app.sentinel.timeout_s = 0.15
    policy_file("payment_timeout_s = 1\n")
    job, ctx = job_ctx(app)

    def gate(*a, **k):  # 防挂住：哪一步等不到就在这一行报错，而不是卡到测试超时
        return asyncio.wait_for(app.sentinel.gate(*a, **k), 10)

    # 付款（定时任务来源也一样）
    pay = Tool("checkout.submit", "checkout.submit", {"type": "object"}, lambda *a: None, approval="payment")
    res = await gate(pay, {"merchant": "Shop", "amount_minor": 8000, "currency": "USD", "items": ["鞋"], "url": "https://www.shop.com/c"},
                                  ctx, later_ok=True)
    assert res.decision == "timed_out" and not res.allowed
    assert row_of(app, res.approval_id)["status"] == "timed_out"
    # 手机付款卡（工具在表里、卡是付款类）
    dev = app.tools.get("device.invoke")
    from dataclasses import replace

    res = await gate(replace(dev, approval="payment"), {"node_id": "p", "command": "payment.pay",
                                                                    "params": {"merchant": "咖啡店", "amount_minor": 1000, "currency": "jpy", "url": "https://cafe.jp/o"}},
                                  ctx, later_ok=True)
    assert res.decision == "timed_out"
    # 用户当面（聊天）：按原来的 timeout_s 作废
    chat = ToolContext(session_id="main", origin="chat", turn_id="t9", allow=ALLOW_ALL)
    res = await gate(send_tool(app), ARGS, chat, later_ok=True)
    assert res.decision == "timed_out" and row_of(app, res.approval_id)["status"] == "timed_out"
    assert row_of(app, res.approval_id)["later"] is None
    # 没传 later_ok 的调用方（浏览器、手机、工作流…）也不变
    res = await gate(send_tool(app), {**ARGS, "recipient": "c@example.com"}, ctx)
    assert res.decision == "timed_out"
    # 策略关掉（max_total = 0）：定时任务也照旧作废
    policy_file("payment_timeout_s = 1\n[later]\nmax_total = 0\n")
    res = await gate(send_tool(app), {**ARGS, "recipient": "d@example.com"}, ctx, later_ok=True)
    assert res.decision == "timed_out"


async def test_deny_and_dismiss_are_terminal(app, fake_llm):
    rpc = Rpc(app, lambda c: asyncio.ensure_future(c))
    _, row, _ = await park(app)
    await click(app, fake_llm, {"approval_id": row["approval_id"], "decision": "deny"}, rpc=rpc)
    out = {"approval": app.sentinel.view(row_of(app, row["approval_id"]))}
    assert out["approval"]["status"] == "denied" and "later" not in out["approval"]
    assert app.tasks.queue_approvals() == 0 and app.db.one("SELECT COUNT(*) AS n FROM outbox")["n"] == 0
    try:
        await rpc.call("approval.decide", {"approval_id": row["approval_id"], "decision": "allow_once"}, None)
        raise AssertionError("拒绝后不能再批")
    except RpcError as e:
        assert e.code == "not_pending"
    # 不用了：作废，不是拒绝；之后批不了
    _, row2, _ = await park(app, {**ARGS, "recipient": "c@example.com"})
    out = await rpc.call("approval.decide", {"approval_id": row2["approval_id"], "decision": "dismiss"}, None)
    assert out["approval"]["status"] == "timed_out" and out["approval"]["outcome"]["via"] == "dismissed" and "不用了" in out["approval"]["outcome"]["label"]
    assert app.tasks.queue_approvals() == 0
    for dec in ("dismiss", "allow_once"):
        try:
            await rpc.call("approval.decide", {"approval_id": row2["approval_id"], "decision": dec}, None)
            raise AssertionError("已作废的卡不能再决定")
        except RpcError as e:
            assert e.code == "not_pending"
    # 普通卡（没有待你批准）不接受「不用了」
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,origin,status,created_at) VALUES('apr_plain','message.use','{}','chat','pending',1)")
    try:
        await rpc.call("approval.decide", {"approval_id": "apr_plain", "decision": "dismiss"}, None)
        raise AssertionError("普通卡不能不用了")
    except RpcError as e:
        assert e.code == "bad_request"


async def test_one_card_per_task_action_and_total_cap(app):
    # 同一任务同一动作：内容没变沿用同一张；内容变了新的替掉旧的
    job, ctx = job_ctx(app)
    r1, row1, _ = await park(app, ARGS, job, ctx)
    r2 = await app.sentinel.gate(send_tool(app), ARGS, ctx, later_ok=True)
    assert r2.decision == "pending_later" and r2.approval_id != r1.approval_id  # 没有调用 ID 的两次动作是不同请求
    assert app.db.one("SELECT COUNT(*) AS n FROM approvals WHERE status='pending'")["n"] == 2
    r3, row3, _ = await park(app, {**ARGS, "body": "新内容"}, job, ctx)
    assert r3.approval_id != r1.approval_id
    old = row_of(app, r1.approval_id)
    assert old["status"] == "pending"
    assert len(app.sentinel.list("pending")) == 3
    # 总数上限：超出的作废最早的
    policy_later(max_total=2)
    ids = [r3.approval_id]
    for n in range(3):
        res, _, _ = await park(app, {**ARGS, "recipient": f"x{n}@example.com"}, job, ctx)
        ids.append(res.approval_id)
    pending = [r["approval_id"] for r in app.sentinel.list("pending")]
    assert sorted(pending) == sorted(ids[-2:])
    assert json.loads(row_of(app, ids[0])["decided_by"])["via"] == "overflow"
    # 不按时间过期：放了一个月的卡照样留着；旧策略文件里残留的 max_age_days 也不再起作用
    policy_later(max_total=5, max_age_days=1)
    with app.db.write() as c:
        c.execute("UPDATE approvals SET created_at=created_at-2592000 WHERE approval_id=?", (ids[-1],))
    assert app.sentinel.trim_later() == 0
    assert row_of(app, ids[-1])["status"] == "pending"


async def test_delete_task_voids_its_cards(app):
    job, ctx = job_ctx(app)
    res, row, _ = await park(app, ARGS, job, ctx)
    assert app.tasks.delete(job["job_id"])
    r = row_of(app, res.approval_id)
    assert r["status"] == "timed_out" and json.loads(r["decided_by"])["via"] == "gone"
