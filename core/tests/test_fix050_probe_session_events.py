# 0.5.0 修复 03 R5（debug #9、#21）：带 origin_kind 标记的测试 / 探针会话，建会话、发消息、删除都不发 sessions.updated。
# 规则只在 EventBus._prepare 一处；删除时行已没了，删除入口自己按删前的行判断。
from __future__ import annotations

from pam.chat.sidechat import purge_tagged
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）


def _session_events(app, session_id: str) -> list[dict]:
    return app.db.all("SELECT type, payload FROM events WHERE type='sessions.updated' AND session_id=?", (session_id,))


def test_probe_session_emits_no_sessions_updated(app):
    probe = app.session_store.new_session("side", title="冒烟", context={"origin_kind": "probe"})
    app.session_store.add_message(probe, "user", "连通测试")
    app.session_store.session_patch(probe, change="titled", title="冒烟二")
    ordinary = app.session_store.new_session("side", title="真的")
    assert _session_events(app, probe) == []
    assert _session_events(app, ordinary), "普通会话照常发"
    purge_tagged(app, apply=True)
    assert _session_events(app, probe) == []


async def test_probe_session_delete_over_rpc_emits_nothing(client, app, fake_llm):  # noqa: F811
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])

    async def call(method, params=None):
        r = await w.req(method, params, timeout=10)
        assert r["ok"], (method, r.get("error"))
        return r["result"]

    fake_llm.push("收到")
    t = await call("chat.stream", {"text": "连通测试", "side": True, "origin_kind": "probe"})
    sid = t["session_id"]
    await w.until(lambda f: f.get("event") == "delta.turn_done" and f["payload"]["session_id"] == sid)
    await call("session.delete", {"session_id": sid})
    assert _session_events(app, sid) == []
