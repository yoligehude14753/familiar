# 每条回复标出实际由哪个来源提供（MVP A1「来源标记」）：助手回复的 delta.message_done 与 chat.history 带 model_source，
# 切到下一个来源后标的是真正答的那个；平台组标「平台模型」；共享来源 / 官方免费算力标各自的名字；付费来源带 paid。
from __future__ import annotations

import json

from test_paid_fallback import server, set_sources, use_real_llm  # noqa: F401  （server 是夹具）

from pam.store.events import DELTA_MESSAGE_DONE
from pam.entry.rpc import Rpc


def drain(q) -> list[dict]:
    out = []
    while not q.empty():
        out.append(q.get_nowait()["payload"])
    return out


async def last_reply(app) -> dict:
    msgs = (await Rpc(app, background=lambda c: None).call("chat.history", {"session_id": "main"}))["messages"]
    return [m for m in msgs if m["role"] == "assistant" and m["text"]][-1]


async def test_reply_labels_actual_source_after_failover(app, server, monkeypatch):
    llm = use_real_llm(app)
    set_sources(app, server, ["a", "b"], {"b"}, monkeypatch)
    app.db.kv_set("models.paid_fallback", "allow")
    q = app.bus.subscribe(lambda e: e["event"] == DELTA_MESSAGE_DONE)
    await app.agent.run_turn("你好", session_id="main")
    done = [p for p in drain(q) if p.get("session_id") == "main" and p.get("model_source")]
    assert done and done[-1]["model_source"] == {"id": "a", "kind": "user", "name": "来源A", "paid": False}
    m = await last_reply(app)
    assert m["text"] == "来自 a" and m["model_source"] == {"id": "a", "kind": "user", "name": "来源A", "paid": False, "model": "m-a"}
    server.mode["a"] = "down"  # 主力挂了、用户之前选了「换」：这条由付费来源 B 答，标的是 B
    await app.agent.run_turn("再说一句", session_id="main")
    m = await last_reply(app)
    assert m["text"] == "来自 b" and m["model_source"]["id"] == "b" and m["model_source"]["paid"] is True and m["model_source"]["name"] == "来源B"
    await llm.aclose()


async def test_platform_and_share_labels(app):
    ms = app.model_sources
    assert ms.source_of("heyi-strata") == {"id": "platform", "kind": "platform", "name": "平台模型", "paid": False}
    assert ms.source_of("") is None
    items = [{"id": "s1", "type": "share", "name": "老王", "relay": "http://r", "key": None},
             {"id": "s2", "type": "share", "name": "官方免费算力", "relay": "http://r", "key": None, "official": True}]
    app.db.kv_set("models.sources", json.dumps({"items": items, "order": ["s1", "s2", "platform"], "disabled": []}))
    assert ms.source_of("share:老王#s1") == {"id": "s1", "kind": "share", "name": "老王", "paid": False}
    assert ms.source_of("share:官方免费算力#s2") == {"id": "s2", "kind": "share", "name": "官方免费算力", "paid": False, "official": True}
    # 假模型（provider 为空）答的：不标，客户端不显示
    app.session_store.main_session_id()
    await app.agent.run_turn("你好", session_id="main")
    assert "model_source" not in await last_reply(app)
