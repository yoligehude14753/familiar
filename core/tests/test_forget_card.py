# 「忘掉 X」预览卡（T-097）：forget.plan 出三类预览卡（没有的类不显示、敏感打点、材料不露正文）；卡上「忘掉」走整主题遗忘并屏蔽，
# 结果写回卡（核对干净才是已忘掉），预览原文清掉；「不忘了」/ 过期 / 另一台设备已处理；文字同意走同一条路；没找到 / 说法太宽；
# 记忆页「不再记的话题」按话题一行（哪天说的）、解除、10 分钟内撤销，不能借撤销新增。
# 跑：PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_forget_card.py
from __future__ import annotations

import json
import logging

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


async def test_forget_card_does_not_split_the_approved_queries_again(app, fake_llm):
    marker = "松林记录-j73"
    terms = [marker, "周会 发言顺序", "背景先写，再写建议"]
    app.ws.write("MEMORY.md", f"# MEMORY\n- {marker} 的发言顺序\n- 周会改到周二，再写建议\n")
    row = await plan_card(app, fake_llm, terms)
    plan = json.loads(app.db.one("SELECT content FROM messages WHERE role='tool' ORDER BY rowid DESC LIMIT 1")["content"])
    assert json.loads(row["data"])["status"] == "pending"
    fake_llm.push(tool_call("forget__confirm", plan_id=plan["plan_id"]), "清掉了。")
    turn = await app.agent.run_turn("确认忘掉", session_id="main")
    result = json.loads(turn["tool_calls"][0]["content"])
    assert result["verified_clean"] and result["deleted"] == sum(c["count"] for c in result["cleared"])
    assert {c["category"]: c["count"] for c in plan["categories"]} == {c["category"]: c["count"] for c in result["cleared"]}
    assert app.forget.blocked()["terms"] == terms
    assert marker not in app.ws.read("MEMORY.md") and "周会改到周二，再写建议" in app.ws.read("MEMORY.md")


async def test_not_found_and_too_broad(app, fake_llm):
    seed(app)
    row = await plan_card(app, fake_llm, ("装修",))
    assert json.loads(row["data"])["status"] == "not_found" and json.loads(row["data"])["categories"] == []
    plan = json.loads(app.db.one("SELECT content FROM messages WHERE role='tool' ORDER BY rowid DESC LIMIT 1")["content"])
    assert not plan["found"] and not plan["categories"]
    app.ws.write("MEMORY.md", "# MEMORY\n\n" + "".join(f"- 工作第{i}件事\n" for i in range(20)))
    row = await plan_card(app, fake_llm, ("工作",))
    assert json.loads(row["data"])["status"] == "too_broad"
    with pytest.raises(RpcError):
        await Rpc(app, background=lambda c: None).call("forget.card.decide", {"presentation_id": row["presentation_id"], "decision": "forget"}, None)


async def test_forget_two_chats_search_recall_and_confirm(app, fake_llm):
    from pam.mem.studying import TOPICS_KV

    marker = "琥珀信标-memory-valid-20261229-010110-32bca0"
    note = f"{marker}：会议纪要先写结论，再写风险"
    other = "周三会议纪要先写结论，再写风险"
    side = app.session_store.new_session()
    keep = app.session_store.add_message(side, "user", other)
    app.ingest.register_source("android.sms", platform="android", origin_kind="message")
    app.ingest.put_observations("android.sms", [{"kind": "sms", "text": other}])
    before = app.db.all("SELECT obs_id, text FROM observation_bodies")
    fake_llm.push(tool_call("memory__note", text=note, kind="fact", quote=note, explicit=True), "记住了。")
    turn = await app.agent.run_turn("请记住" + note, session_id="main")
    stored = json.loads(turn["tool_calls"][0]["content"])
    assert stored["stored"] and stored["claim_status"] == "accepted"
    for sid, prompt in [("main", "查一下" + marker), (side, "还记得我写会议纪要的偏好吗？")]:
        fake_llm.push(tool_call("memory__search", queries=[marker]), note)
        turn = await app.agent.run_turn(prompt, session_id=sid)
        hits = json.loads(turn["tool_calls"][0]["content"])["hits"]
        assert any(hit["ref"] == stored["claim_id"] and marker in hit["text"] for hit in hits)
    mid = app.db.one("SELECT message_id FROM messages WHERE role='user' AND content LIKE '查一下%'")["message_id"]
    app.memory.log_recall([{"ref": f"ref{i}"} for i in range(15)], session_id="main", turn_ref=mid, query=marker)
    app.db.kv_set(TOPICS_KV, json.dumps({"topics": [{"term": "阅读", "units": []}]}, ensure_ascii=False))
    app.bus.emit("delta.tool_started", {"name": marker, "tool_call_id": "independent"})
    fake_llm.push(tool_call("forget__plan", queries=[marker]), "请确认。")
    turn = await app.agent.run_turn("请忘掉" + marker, session_id=side)
    plan = json.loads(turn["tool_calls"][0]["content"])
    assert plan["card"] == "pending" and not plan.get("too_broad")
    card = app.presentations.get(forget_card.card_of(app, plan["plan_id"]))["data"]
    counts = {c["category"]: c["count"] for c in plan["categories"]}
    assert counts == {c["category"]: c["count"] for c in card["categories"]}
    assert counts[app.forget.label("memory")] == 1 and counts[app.forget.label("background")] == 1
    assert counts[app.forget.label("chats")] == 4
    assert [c["key"] for c in card["categories"]] == ["memory", "chat", "material"]
    # 预览后延迟采集刚写入的记忆。同一条记忆的后台副本不改变授权范围。
    app.proactive.collect()
    trigger = app.db.one("SELECT trigger_id, refs FROM proactive_triggers WHERE origin='claims'")
    assert json.loads(trigger["refs"]) == ["claim:" + stored["claim_id"]]
    fake_llm.push(tool_call("forget__confirm", plan_id=plan["plan_id"]), "已忘掉。")
    turn = await app.agent.run_turn("确认忘掉", session_id=side)
    out = json.loads(turn["tool_calls"][0]["content"])
    assert out["verified_clean"] and out["status"] == "forgotten"
    assert counts == {c["category"]: c["count"] for c in out["cleared"]}
    assert out["deleted"] == sum(counts.values())
    assert app.db.one("SELECT text, status FROM memory_claims WHERE claim_id=?", (stored["claim_id"],)) == {"text": "", "status": "forgotten"}
    assert not app.db.one("SELECT 1 FROM messages WHERE instr(content,?) OR instr(tool_calls,?) OR instr(meta,?)", [marker] * 3)
    assert not app.db.one("SELECT 1 FROM memory_recall_log WHERE instr(query,?)", (marker,))
    assert not app.db.one("SELECT 1 FROM proactive_triggers WHERE trigger_id=?", (trigger["trigger_id"],))
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (keep,))["content"] == other
    assert before and app.db.all("SELECT obs_id, text FROM observation_bodies") == before
    assert app.forget.blocked()["terms"] == [marker]
    assert not app.db.kv_get(TOPICS_KV)


def test_forget_new_trigger_with_another_claim_invalidates_plan(app):
    marker = "鹭舟4e26f45f3"
    with app.db.write() as c:
        c.executemany("INSERT INTO memory_claims(claim_id,kind,text,source,status,run_id,created_at)"
                      " VALUES(?,'fact',?,'chat','accepted','shared',?)",
                      [("target", marker, now()), ("other", "下周旅行", now())])
    plan = app.forget.plan([marker], None)
    app.proactive.collect()
    row = app.db.one("SELECT refs FROM proactive_triggers WHERE origin='claims'")
    assert set(json.loads(row["refs"])) == {"claim:target", "claim:other"}
    assert app.forget.confirm(plan["plan_id"], None)["reason"] == "scope_changed"
    assert not app.forget.blocked()["terms"]
    assert app.db.one("SELECT count(*) AS n FROM memory_claims WHERE status='accepted'")["n"] == 2


async def test_forget_confirm_reasoning_is_not_a_new_search(app, fake_llm):
    term = "他的私人读书记录用「鹭舟4e26f45f3」命名。"
    app.ws.write("MEMORY.md", f"# MEMORY\n- {term}\n")
    row = await plan_card(app, fake_llm, [term])
    plan_id = json.loads(row["data"])["plan_id"]
    fake_llm.push({**tool_call("forget__confirm", plan_id=plan_id), "reasoning": term}, "清掉了。")
    turn = await app.agent.run_turn("确认忘掉", session_id="main")
    result = json.loads(turn["tool_calls"][0]["content"])
    assert result["verified_clean"] and result["deleted"] == 1
    assert term not in app.ws.read("MEMORY.md")
    assert not app.db.one("SELECT 1 FROM messages WHERE instr(meta,?)", (term,))


def test_forget_distinct_message_fields_and_snapshot_preview(app, monkeypatch):
    term = "鹭舟4e26f45f3"
    calls = [{"function": {"name": "memory.search", "arguments": json.dumps({"queries": [term]}, ensure_ascii=False)}}]
    for _ in range(6):
        app.session_store.add_message("main", "assistant", term, tool_calls=calls, meta={"reasoning": term})
    plan = app.forget.plan([term], "main")
    assert plan["categories"] == [{"category": app.forget.label("chats"), "count": 6}]
    monkeypatch.setattr(app.forget, "_matches", lambda *_: pytest.fail("卡片不应重新扫描"))
    forget_card.attach(app, "main", plan, [term])
    cats = app.presentations.get(forget_card.card_of(app, plan["plan_id"]))["data"]["categories"]
    assert [(c["key"], c["count"]) for c in cats] == [("chat", 6)]
    app.session_store.add_message("main", "user", "同意")
    monkeypatch.undo()
    result = app.forget.confirm(plan["plan_id"], "main")
    assert result["verified_clean"] and result["deleted"] == 6
    assert result["cleared"] == plan["categories"]


async def test_forget_material_breakdown_includes_independent_background(app, fake_llm):
    seed(app)
    app.bus.emit("delta.tool_started", {"name": "换工作", "tool_call_id": "independent"})
    row = await plan_card(app, fake_llm)
    tool = json.loads(app.db.one("SELECT content FROM messages WHERE role='tool' ORDER BY rowid DESC LIMIT 1")["content"])
    cats = json.loads(row["data"])["categories"]
    assert [{k: v for k, v in c.items() if k not in ("key", "items")} for c in cats] == tool["categories"]
    material = next(c for c in cats if c["key"] == "material")
    assert material["count"] == 2
    assert {d["category"]: d["count"] for d in material["details"]} == {
        app.forget.label("background"): 1, app.forget.label("observations"): 1}


@pytest.mark.parametrize("same_session", [True, False])
async def test_forget_changed_scope_is_a_business_rejection(app, fake_llm, caplog, same_session):
    seed(app)
    row = await plan_card(app, fake_llm)
    pid = json.loads(row["data"])["plan_id"]
    fake_llm.push(tool_call("memory__search", queries=["换工作"]), "查到了。")
    search = await app.agent.run_turn("再查一次", session_id="main" if same_session else app.session_store.new_session())
    assert "换工作" in search["tool_calls"][0]["content"]
    fake_llm.push(tool_call("forget__confirm", plan_id=pid), "请重新预览。")
    with caplog.at_level(logging.INFO, logger="pam.forget"):
        turn = await app.agent.run_turn("确认忘掉", session_id="main")
    result = json.loads(turn["tool_calls"][0]["content"])
    state = app.presentations.get(row["presentation_id"])["state"]
    assert result["status"] == state["status"] == "expired" and not result["verified_clean"]
    assert result["reason"] == state["reason"] == "scope_changed"
    assert "重新预览" in result["note"] and result["note"] == state["note"]
    assert "fail" not in result and not forget_card.card_of(app, pid)
    with pytest.raises(ValueError, match="not_pending"):
        forget_card.retry(app, row["presentation_id"])
    assert not any(r.levelno >= logging.ERROR or r.exc_info for r in caplog.records)
    assert "Traceback" not in caplog.text
    assert "换工作" in app.ws.read("MEMORY.md") and not app.forget.blocked()["terms"]
    assert not app.db.one("SELECT 1 FROM forget_tombstones")


def test_forget_own_preview_metadata_and_unrelated_later_card(app):
    term = "鹭舟4e26f45f3"
    app.ws.write("MEMORY.md", f"# MEMORY\n- {term}\n")
    prior = app.session_store.add_message("main", "assistant", tool_calls=[
        {"function": {"name": "forget.plan", "arguments": '{"queries":["周末吃饭"]}'}}])
    req = app.session_store.add_message("main", "user", "忘掉" + term)
    plan = app.forget.plan([term], "main", request_id=req)
    forget_card.attach(app, "main", plan, [term], topic="读书记录")
    pid = forget_card.card_of(app, plan["plan_id"])
    host = app.session_store.add_message("main", "assistant", "请确认。", reply_to=req, meta={"reasoning": [{"text": term}]})
    app.presentations.attach_ids([pid], "main", host)
    other = app.session_store.add_message("main", "assistant", "今晚吃什么？")
    keep = app.presentations.create("option", {"options": [{"text": "面条"}]}, "main", message_id=other)
    state = forget_card.decide(app, pid, "forget")
    assert state["status"] == "forgotten" and state["verified_clean"]
    assert term not in app.db.one("SELECT meta FROM messages WHERE message_id=?", (host,))["meta"]
    assert "周末吃饭" in app.db.one("SELECT tool_calls FROM messages WHERE message_id=?", (prior,))["tool_calls"]
    assert app.presentations.get(keep["presentation_id"])["data"]["options"][0]["text"] == "面条"


async def test_failed_then_retry(app, fake_llm, monkeypatch):
    rpc = seed(app)
    row = await plan_card(app, fake_llm)
    real = app.forget.topic

    def boom(*a, **k):
        raise RuntimeError("disk")

    monkeypatch.setattr(app.forget, "topic", boom)
    with pytest.raises(RuntimeError, match="disk"):
        await rpc.call("forget.card.decide", {"presentation_id": row["presentation_id"], "decision": "forget"}, None)
    assert app.presentations.get(row["presentation_id"])["state"]["status"] == "failed"
    assert "换工作" in app.ws.read("MEMORY.md")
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
