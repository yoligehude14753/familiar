# 跨进程同时决定同一张审批卡：只有先到的算数，后到的拿到 not_pending、不留授权（T-038）
from pam.base.tool_api import ALLOW_ALL

import asyncio

from _switches import mail_send_on, send_tool  # noqa: F401  message.use 发邮件归「发邮件」模块（默认关）
import threading

from pam.app import App
from pam.tasking.sentinel import NotPending
from pam.base.tool_api import ToolContext


async def wait_pending(app, timeout=5):
    for _ in range(int(timeout / 0.05)):
        rows = app.sentinel.list("pending")
        if rows:
            return rows
        await asyncio.sleep(0.05)
    raise AssertionError("no pending approval")


async def test_two_processes_decide_same_card_only_first_counts(app, fake_llm):
    tool = send_tool(app)
    ctx = ToolContext(session_id="main", origin="chat", turn_id="t1", allow=ALLOW_ALL)
    args = {"recipient": "bob@example.com", "subject": "hi", "body": "你好"}
    g = asyncio.create_task(app.sentinel.gate(tool, args, ctx))
    aid = (await wait_pending(app))[0]["approval_id"]
    others = [App(app.cfg, llm=fake_llm), App(app.cfg, llm=fake_llm)]
    decisions = ["allow_always", "deny_always"]
    start = threading.Barrier(2)
    out: dict[str, object] = {}

    def run(i):
        start.wait()
        try:
            others[i].sentinel.decide(aid, decisions[i], scope_kind="recipient", strict=True)
            out[decisions[i]] = "ok"
        except NotPending as e:
            out[decisions[i]] = e

    ts = [threading.Thread(target=run, args=(i,)) for i in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    for o in others:  # 两个「别的进程」：close 是协程，要 await；它们没 init（recover 阶段的 db.close 服务没起），库自己关
        await o.close()
        o.db.close()
    won = [d for d, r in out.items() if r == "ok"]
    assert len(won) == 1, out
    assert isinstance(out[decisions[1 - decisions.index(won[0])]], NotPending)
    row = app.db.one("SELECT status, decision FROM approvals WHERE approval_id=?", (aid,))
    assert row["decision"] == won[0]
    grants = app.db.all("SELECT effect FROM grants WHERE lifetime='durable'")
    assert [x["effect"] for x in grants] == ["allow" if won[0] == "allow_always" else "deny"]
    r = await asyncio.wait_for(g, 5)
    assert r.allowed == (won[0] == "allow_always")


async def test_nested_write_joins_outer_transaction(app):
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,origin,session_id,status,created_at) "
                  "VALUES('apr_x','message.use','{}','chat','main','pending',0)")
        with app.db.write() as c2:
            assert c2 is c
    assert app.db.one("SELECT status FROM approvals WHERE approval_id='apr_x'")["status"] == "pending"
    try:
        with app.db.write() as c:
            c.execute("UPDATE approvals SET status='denied' WHERE approval_id='apr_x'")
            with app.db.write():
                raise RuntimeError("inner")
    except RuntimeError:
        pass
    assert app.db.one("SELECT status FROM approvals WHERE approval_id='apr_x'")["status"] == "pending"
