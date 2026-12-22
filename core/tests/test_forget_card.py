# 「忘掉 X」预览卡（T-097）：forget.plan 出三类预览卡（没有的类不显示、敏感打点、材料不露正文）；卡上「忘掉」走整主题遗忘并屏蔽，
# 结果写回卡（核对干净才是已忘掉），预览原文清掉；「不忘了」/ 过期 / 另一台设备已处理；文字同意走同一条路；没找到 / 说法太宽；
# 记忆页「不再记的话题」按话题一行（哪天说的）、解除、10 分钟内撤销，不能借撤销新增。
# 跑：PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_forget_card.py
from __future__ import annotations

import json

import pytest

from conftest import tool_call
from pam.tasking import forget_card
from pam.store.db import now
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


def seed(app):
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 近况\n- 他在准备换工作，期望月薪 30000\n- 养了一只橘猫\n")
    app.ingest.register_source("android.sms", platform="android", origin_kind="message")
    app.ingest.put_observations("android.sms", [{"kind": "sms", "text": "【某某招聘】换工作面试邀请，周五 14:00"}, {"kind": "sms", "text": "【快递】包裹到了"}])
    app.session_store.add_message("main", "user", "帮我想想换工作的事。顺便提醒我喂猫")
    app.memory.reindex()
    return Rpc(app, background=lambda c: None)


async def plan_card(app, fake_llm, words=("换工作",)):
    fake_llm.push(tool_call("forget__plan", queries=list(words)), "你看看卡上这些，要忘掉就点「忘掉」。")
    await app.agent.run_turn(f"把{words[0]}的事忘掉吧", session_id="main")
    return app.db.one("SELECT * FROM presentations WHERE kind='forget' ORDER BY created_at DESC LIMIT 1")


async def test_plan_shows_three_kinds_and_forget_from_card(app, fake_llm):
    rpc = seed(app)
    row = await plan_card(app, fake_llm)
    assert row and row["message_id"]  # 没写 token 也挂到回复上
    d = json.loads(row["data"])
    assert d["status"] == "pending" and d["topic"] == "换工作" and d["block"] is True
    cats = {c["key"]: c for c in d["categories"]}
    assert set(cats) == {"memory", "chat", "material"} and cats["material"]["count"] == 1
    mem = cats["memory"]["items"][0]
    assert mem["sensitive"] and "30000" not in mem["text"] and "••" in mem["text"]  # 敏感的打点
    assert cats["material"]["items"][0]["text"] == "短信" and "面试" not in json.dumps(cats["material"], ensure_ascii=False)  # 材料不显示正文
    assert "换工作" in cats["chat"]["items"][0]["text"] and "喂猫" not in cats["chat"]["items"][0]["text"]  # 只取说到它的那一句
    assert "换工作" in app.ws.read("MEMORY.md")  # 只是预览

    r = await rpc.call("forget.card.decide", {"presentation_id": row["presentation_id"], "decision": "forget"}, None)
    assert r["state"]["status"] == "forgotten" and r["state"]["cold_until"] > now() * 1000
    assert "换工作" not in app.ws.read("MEMORY.md") and "橘猫" in app.ws.read("MEMORY.md")
    assert not any("换工作" in x["text"] for x in app.db.all("SELECT text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id"))
    after = json.loads(app.db.one("SELECT data FROM presentations WHERE presentation_id=?", (row["presentation_id"],))["data"])
    assert all(c["items"] == [] for c in after["categories"]) and [c["count"] for c in after["categories"]] == [c["count"] for c in d["categories"]]
    topics = (await rpc.call("memory.topics.blocked", {}, None))["topics"]
    assert [t["label"] for t in topics] == ["换工作"] and topics[0]["at"]
    assert "换工作" in app.forget.no_record()  # 以后不再记：交给写记忆的那几步模型
    # 模型下一轮知道卡上已经处理过
    note = app.db.one("SELECT content FROM messages WHERE json_extract(meta,'$.runtime')='forget_card'")
    assert note and "换工作" not in note["content"]
    # 另一台设备再点：已经处理过
    with pytest.raises(RpcError) as e:
        await rpc.call("forget.card.decide", {"presentation_id": row["presentation_id"], "decision": "cancel"}, None)
    assert e.value.code == "not_pending"


async def test_cancel_and_expired(app, fake_llm):
    rpc = seed(app)
    row = await plan_card(app, fake_llm)
    r = await rpc.call("forget.card.decide", {"presentation_id": row["presentation_id"], "decision": "cancel"}, None)
    assert r["state"]["status"] == "cancelled" and "换工作" in app.ws.read("MEMORY.md")
    row2 = await plan_card(app, fake_llm)
    with app.db.write() as c:
        d = json.loads(row2["data"])
        c.execute("UPDATE presentations SET data=? WHERE presentation_id=?", (json.dumps({**d, "expires_at": 1}), row2["presentation_id"]))
    r = await rpc.call("forget.card.decide", {"presentation_id": row2["presentation_id"], "decision": "forget"}, None)
    assert r["state"]["status"] == "expired" and "换工作" in app.ws.read("MEMORY.md")


async def test_text_consent_goes_through_card(app, fake_llm):
    seed(app)
    row = await plan_card(app, fake_llm)
    plan_id = json.loads(row["data"])["plan_id"]
    fake_llm.push(tool_call("forget__confirm", plan_id=plan_id), "忘掉了。")
    await app.agent.run_turn("好，忘掉吧", session_id="main")
    st = json.loads(app.db.one("SELECT state FROM presentations WHERE presentation_id=?", (row["presentation_id"],))["state"])
    assert st["status"] == "forgotten" and "换工作" not in app.ws.read("MEMORY.md")
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE json_extract(meta,'$.runtime')='forget_card'")  # 文字确认的不另留说明


async def test_not_found_and_too_broad(app, fake_llm):
    seed(app)
    row = await plan_card(app, fake_llm, ("装修",))
    assert json.loads(row["data"])["status"] == "not_found" and json.loads(row["data"])["categories"] == []
    app.ws.write("MEMORY.md", "# MEMORY\n\n" + "".join(f"- 工作第{i}件事\n" for i in range(20)))
    row = await plan_card(app, fake_llm, ("工作",))
    assert json.loads(row["data"])["status"] == "too_broad"
    with pytest.raises(RpcError):
        await Rpc(app, background=lambda c: None).call("forget.card.decide", {"presentation_id": row["presentation_id"], "decision": "forget"}, None)


async def test_failed_then_retry(app, fake_llm, monkeypatch):
    rpc = seed(app)
    row = await plan_card(app, fake_llm)
    real = app.forget.topic

    def boom(*a, **k):
        raise RuntimeError("disk")

    monkeypatch.setattr(app.forget, "topic", boom)
    r = await rpc.call("forget.card.decide", {"presentation_id": row["presentation_id"], "decision": "forget"}, None)
    assert r["state"]["status"] == "failed" and "换工作" in app.ws.read("MEMORY.md")
    monkeypatch.setattr(app.forget, "topic", real)
    r = await rpc.call("forget.card.decide", {"presentation_id": row["presentation_id"], "decision": "retry"}, None)
    assert r["state"]["status"] == "forgotten"


async def test_topics_unblock_and_undo(app):
    rpc = Rpc(app, background=lambda c: None)
    app.forget.block(["换工作", "跳槽"], label="换工作")
    app.db.kv_set("forget.blocked_topics", json.dumps({"terms": ["体检报告"]}, ensure_ascii=False))  # 老版本只记了说法的 kv：搬进禁用表时归成一条、没有日期
    old = "和体检报告有关的事"
    topics = (await rpc.call("memory.topics.blocked", {}, None))["topics"]
    assert [(t["label"], bool(t["at"])) for t in topics] == [("换工作", True), (old, False)]
    r = await rpc.call("memory.topics.unblock", {"label": "换工作"}, None)
    assert r["removed"]["label"] == "换工作" and "跳槽" not in app.forget.blocked()["terms"]
    assert [t["label"] for t in r["topics"]] == [old]
    r = await rpc.call("memory.topics.undo", {"label": "换工作"}, None)
    assert sorted(t["label"] for t in r["topics"]) == sorted(["换工作", old]) and "跳槽" in app.forget.blocked()["terms"]
    with pytest.raises(RpcError):  # 只能撤销刚解除的，不能新增
        await rpc.call("memory.topics.undo", {"label": "新话题"}, None)
    with pytest.raises(RpcError) as e:
        await rpc.call("memory.topics.unblock", {"label": "没有这个"}, None)
    assert e.value.code == "not_found"
