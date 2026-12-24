# chat.history：历史工具项如实透传 started_at / ended_at（结果 meta 或持久事件里有）。
from __future__ import annotations

import asyncio
import json

from pam.entry.rpc import Rpc


def test_chat_history_passes_through_tool_timestamps(app):
    app.session_store.add_message("main", "user", "跑一下", message_id="u1")
    app.session_store.add_message(
        "main", "assistant", "", message_id="a1", reply_to="u1",
        tool_calls=[{"id": "c1", "type": "function", "function": {"name": "cron.list", "arguments": "{}"}}])
    app.session_store.add_message(
        "main", "tool", "ok", tool_call_id="c1", name="cron.list",
        meta={"status": "ok", "started_at": 111, "ended_at": 222})
    app.session_store.add_message(
        "main", "assistant", "", message_id="a2", reply_to="u1",
        tool_calls=[{"id": "c2", "type": "function", "function": {"name": "cron.list", "arguments": "{}"}}])
    app.session_store.add_message("main", "tool", "ok", tool_call_id="c2", name="cron.list", meta={"status": "ok"})
    app.session_store.add_message("main", "assistant", "完成了", message_id="a3", reply_to="u1")
    with app.db.write() as c:
        for event, ts in (("delta.tool_started", 100.0), ("delta.tool_completed", 104.5)):
            payload = {"session_id": "main", "tool_call_id": "c2", "name": "cron.list",
                       "message_id": "a2"}
            c.execute("INSERT INTO events(origin_core,type,payload,ts,session_id) VALUES('local',?,?,?,?)",
                      (event, json.dumps(payload), ts, "main"))

    rpc = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    hist = asyncio.run(rpc.call("chat.history", {}))
    tools = {t["tool_call_id"]: t for m in hist["messages"] for t in (m.get("tools") or [])}
    assert (tools["c1"]["started_at"], tools["c1"]["ended_at"]) == (111, 222)
    assert (tools["c2"]["started_at"], tools["c2"]["ended_at"]) == (100000, 104500)
