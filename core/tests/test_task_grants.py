# 权限页「这件事里不再问」（T-188）：还在做的事里的临时授权列得出来（对谁、什么动作、怎么批的、哪件事）、能撤，撤了重新出卡；事做完就不列。
# 跑：uv run pytest tests/test_task_grants.py
import asyncio
import json
from types import SimpleNamespace

from pam.phone import phone_use
from pam.entry.rpc import Rpc
from test_sentinel import send, wait_pending
from _switches import mail_send_on  # noqa: F401  send 走 message.use 发邮件，归「发邮件」模块（默认关）


async def _pending(app, seen: set) -> dict:
    for _ in range(100):
        new = [r for r in app.sentinel.list("pending") if r["approval_id"] not in seen]
        if new:
            seen.add(new[0]["approval_id"])
            return new[0]
        await asyncio.sleep(0.05)
    raise AssertionError("no new pending approval")


async def test_explicit_task_grant_listed_and_revoke_asks_again(app, fake_llm):
    rpc = Rpc(app, asyncio.create_task)
    fake_llm.push(send(), send("carol@example.com"), send(body="再发一条"), "好了")
    t = asyncio.create_task(app.agent.run_turn("给 bob 和 carol 发", session_id="main"))
    seen: set = set()
    a = await _pending(app, seen)
    app.sentinel.decide(a["approval_id"], "allow_session", by={"via": "card", "platform": "android"})
    b = await _pending(app, seen)  # 卡在 carol 那张：这一轮还在跑
    [g] = (await rpc.call("grants.task.list", {}))["grants"]
    assert (g["effect"], g["what"], g["channel"], g["target"], g["how"]) == ("allow", "send", "email", "bob@example.com", "task")
    assert g["task"]["kind"] == "chat" and g["task"]["session_id"] == "main" and g["decided_where"] and g["at"]
    assert (await rpc.call("grants.revoke", {"grant_id": g["grant_id"]})) == {}
    assert (await rpc.call("grants.task.list", {}))["grants"] == []
    app.sentinel.decide(b["approval_id"], "deny")
    c = await _pending(app, seen)  # 撤了：再发给 bob 重新出卡
    assert json.loads(c["payload"])["body"] == "再发一条"
    app.sentinel.decide(c["approval_id"], "deny")
    await t
    assert (await rpc.call("grants.task.list", {}))["grants"] == []


async def test_finished_turn_grant_is_not_listed(app, fake_llm):
    rpc = Rpc(app, asyncio.create_task)
    fake_llm.push(send(), "好了")
    t = asyncio.create_task(app.agent.run_turn("给 bob 发", session_id="main"))
    [a] = await wait_pending(app)
    app.sentinel.decide(a["approval_id"], "allow_session")
    await t
    assert app.db.one("SELECT COUNT(*) AS n FROM grants WHERE scope_type='turn'")["n"] == 1  # 行还在，但那件事做完了
    assert (await rpc.call("grants.task.list", {}))["grants"] == []


def _phone_card(app, aid, run_id, decision, app_name="微信", risk="outbound"):
    scope = {"channel": "app", "recipient": f"com.tencent.mm:{risk}", "risk": risk}
    card = {"kind": "send", "channel": "app", "recipient": "com.tencent.mm", "recipient_display": app_name}
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,decision,created_at,card,turn_id)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?)", (aid, "phone.task.tap", "{}", json.dumps(scope), "chat", "s1", "pending", None, 1.0,
                                                    json.dumps(card), run_id))
    app.sentinel.decide(aid, decision, scope_kind="batch" if decision == "allow_always" else None, by={"via": "card", "platform": "android"})


async def test_phone_batch_grant_lists_app_and_action_until_the_task_ends(app, monkeypatch):
    rpc = Rpc(app, asyncio.create_task)
    runs = [SimpleNamespace(run_id="prun_1", goal="给妈妈发照片", session_id="s1")]
    monkeypatch.setattr(phone_use, "active", lambda **kw: list(runs))
    _phone_card(app, "apr_b", "prun_1", "allow_always")
    _phone_card(app, "apr_old", "prun_gone", "allow_always", risk="destructive")  # 已结束那件事的不列
    [g] = (await rpc.call("grants.task.list", {}))["grants"]
    assert (g["what"], g["target"], g["risk"], g["how"], g["effect"]) == ("phone", "微信", "outbound", "batch", "allow")
    assert g["task"] == {"kind": "phone", "title": "给妈妈发照片", "session_id": "s1"}
    runs.clear()
    assert (await rpc.call("grants.task.list", {}))["grants"] == []
