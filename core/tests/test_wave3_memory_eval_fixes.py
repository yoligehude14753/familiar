# W3-T3：记忆评测根修（about/topic 落库与来源分级、MEMORY.md / USER.md 保持用户可编辑、async flush 不阻塞事件循环、
# 删死向量路径、memory snippet/top_k 按窗口比例对齐）。
# 跑：core/.venv/bin/python -m pytest core/tests/test_wave3_memory_eval_fixes.py -q
from __future__ import annotations

import asyncio
import importlib.util

import pytest

from conftest import finish, step_of

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.entry.rpc import Rpc
from pam.mem import memory_provenance as provenance
from pam.mem import memory_source
from pam.mem import memory as memory_mod


# ---------- 1) about / topic 规范化与 memory.note / memory.note 工具 ----------
def test_normalize_claim_fields_shared_rules():
    assert provenance.normalize_claim_fields(" OTHER ", "  酒店   预订 ") == ("other", "酒店 预订")
    assert provenance.normalize_claim_fields(None, None) == (None, None)
    assert provenance.normalize_claim_fields("", "   ") == (None, None)
    assert provenance.normalize_claim_fields("third_party", "ＡＢＣ　预订") == ("other", "ABC 预订")
    assert provenance.normalize_claim_fields("nonsense", None) == (None, None)
    with pytest.raises(ValueError):
        provenance.normalize_claim_fields("nonsense", None, strict_about=True)
    with pytest.raises(ValueError):
        provenance.normalize_about("nonsense")


async def test_memory_note_persists_normalized_topic_and_uses_about_for_provenance(app):
    res = await app.memory.note("同事老周家的门牌是文体路12号", kind="fact", quote="老周住文体路12号",
                                about=" OTHER ", topic="  地址   信息 ")
    assert res["stored"] is True
    row = app.db.one("SELECT topic, provenance, status, valid_until, text FROM memory_claims WHERE claim_id=?", (res["claim_id"],))
    assert row["topic"] == "地址 信息"
    # about=other 不是他亲口说：来源分级落 transient_third_party（demoted + 短到期日），和 consolidate 同一套判定
    assert row["provenance"] == "transient_third_party" and row["status"] == "demoted" and row["valid_until"] is not None
    # 明说「记住」仍然压过 about=other：user_explicit / accepted
    res2 = await app.memory.note("他的手机号是 13800000000", kind="fact", quote="记住我手机号", explicit=True,
                                 about="other", topic=" 联系方式 ")
    row2 = app.db.one("SELECT topic, provenance, status, valid_until FROM memory_claims WHERE claim_id=?", (res2["claim_id"],))
    assert row2["topic"] == "联系方式" and row2["provenance"] == "user_explicit" and row2["status"] == "accepted" and row2["valid_until"] is None
    # 主题词进入检索入口（2 字中文 topic 也经 memory_fts bigrams 命中）
    hit = {h["ref"]: h for h in app.memory.search("联系方式", top_k=8)}
    assert res2["claim_id"] in hit
    hit2 = {h["ref"]: h for h in app.memory.search("地址信息", top_k=8)}
    assert res["claim_id"] in hit2 or res2["claim_id"] in hit2


async def test_memory_note_rejects_unknown_about(app):
    before = app.db.one("SELECT COUNT(*) AS n FROM memory_claims")["n"]
    res = await app.memory.note("同事老周家的门牌是文体路12号", kind="fact", quote="老周住文体路12号", about="nonsense")
    assert res["stored"] is False and res["note_status"] == "rejected" and res["reason_code"] == "bad_about"
    assert res["error"] and "self" in res["error"] and "other" in res["error"] and "unsure" in res["error"]
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_claims")["n"] == before
    with pytest.raises(ValueError):
        memory_source.add_claim(app.db, {"claim_id": "clm_bad_about", "kind": "fact", "text": "不该落库",
                                         "status": "pending", "about": "nonsense"})
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_claims")["n"] == before


async def test_memory_note_reinforce_applies_topic(app):
    first = await app.memory.note("他常去楼下的咖啡店", kind="preference", quote="我常去楼下咖啡店", about="self")
    assert first["stored"] is True and first["reason_code"] == "written"
    cid = first["claim_id"]
    assert app.db.one("SELECT topic FROM memory_claims WHERE claim_id=?", (cid,))["topic"] is None
    second = await app.memory.note("他常去楼下的咖啡店", kind="preference", quote="我还是常去楼下咖啡店",
                                   about="self", topic="  常去   咖啡店 ")
    assert second["stored"] is True and second["reason_code"] == "reinforced" and second["claim_id"] == cid
    assert app.db.one("SELECT topic FROM memory_claims WHERE claim_id=?", (cid,))["topic"] == "常去 咖啡店"
    third = await app.memory.note("他常去楼下的咖啡店", kind="preference", quote="常去楼下咖啡店", about="self")
    assert third["stored"] is True and third["reason_code"] == "reinforced"
    assert app.db.one("SELECT topic FROM memory_claims WHERE claim_id=?", (cid,))["topic"] == "常去 咖啡店"


def test_set_claim_normalizes_topic(app):
    with app.db.write() as c:
        memory_source.add_claim(app.db, {"claim_id": "clm_topic_norm", "kind": "fact", "text": "他出差住酒店",
                                         "status": "kept", "created_at": 1}, c)
    memory_source.set_claim(app.db, "clm_topic_norm", topic="  ＡＢＣ   预订 ")
    assert app.db.one("SELECT topic FROM memory_claims WHERE claim_id=?", ("clm_topic_norm",))["topic"] == "ABC 预订"


async def test_memory_note_tool_schema_and_handler_pass_about_topic(app, monkeypatch):
    tool = app.tools.get("memory.note")
    props = tool.parameters["properties"]
    assert props["about"]["enum"] == ["self", "other", "unsure"]
    assert props["topic"]["type"] == "string"
    seen: dict = {}

    def fake_evidence(app_, ctx, text, quote, kind):
        return {"basis": "user", "evidence": [], "turn_ref": None}, {}

    async def fake_note(*args, **kwargs):
        seen.update(kwargs)
        return {"stored": True, "note_status": "stored", "status": "pending", "claim_id": "clm_test"}

    monkeypatch.setattr(memory_source, "note_evidence", fake_evidence)
    monkeypatch.setattr(app.memory, "note", fake_note)
    ctx = ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    out = await tool.handler(app, ctx, {"text": "他下周三去杭州", "kind": "event", "quote": "我下周三去杭州",
                                        "about": "self", "topic": " 出差  行程 "})
    assert out["stored"] is True
    assert seen["about"] == "self" and seen["topic"] == " 出差  行程 "
    # 规范化在 memory.note / add_claim 里统一做（工具原样把字段交进去）
    assert memory_mod.provenance.normalize_claim_fields(seen["about"], seen["topic"]) == ("self", "出差 行程")


async def test_memory_note_tool_handler_rejects_unknown_about(app, monkeypatch):
    called: list[str] = []

    def fake_evidence(*args, **kwargs):
        called.append("evidence")
        return {"basis": "user", "evidence": [], "turn_ref": None}, {}

    async def fake_note(*args, **kwargs):
        called.append("note")
        return {"stored": True}

    monkeypatch.setattr(memory_source, "note_evidence", fake_evidence)
    monkeypatch.setattr(app.memory, "note", fake_note)
    tool = app.tools.get("memory.note")
    ctx = ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    out = await tool.handler(app, ctx, {"text": "他下周三去杭州", "kind": "event", "quote": "我下周三去杭州",
                                        "about": "nonsense"})
    assert out["stored"] is False and out["note_status"] == "rejected" and out["reason_code"] == "bad_about"
    assert called == []


# ---------- 2) MEMORY.md / USER.md 保持用户可编辑 ----------
async def test_memory_md_and_user_md_stay_user_editable(app):
    mem = "# MEMORY\n\n## 近况\n\n## 偏好\n- 喜欢喝手冲咖啡\n\n## 长期事实\n\n## 进行中\n\n## 边界\n"
    usr = "# USER\n\n名字：\n称呼：\n\n## 他在意的事\n- 喜欢在周末去爬山\n"
    app.ws.write("MEMORY.md", mem)
    app.ws.write("USER.md", usr)
    rpc = Rpc(app, background=lambda c: None)
    mem2 = mem.replace("## 偏好\n", "## 偏好\n- 不吃香菜\n")
    usr2 = usr + "- 正在准备马拉松\n"
    r1 = await rpc.call("memory.files.put", {"name": "MEMORY.md", "content": mem2}, None)
    r2 = await rpc.call("memory.files.put", {"name": "USER.md", "content": usr2}, None)
    assert app.ws.read("MEMORY.md") == mem2 and app.ws.read("USER.md") == usr2
    assert r1["hash"] and r2["hash"]
    claims = {(r["text"], r["target"], r["status"]) for r in app.db.all("SELECT text, target, status FROM memory_claims")}
    assert ("不吃香菜", "memory", "kept") in claims
    assert ("正在准备马拉松", "user", "kept") in claims
    # 文件仍是用户编辑源：改回一行也同步（未被改成只读投影）
    mem3 = mem2.replace("- 不吃香菜\n", "- 不吃香菜和葱\n")
    await rpc.call("memory.files.put", {"name": "MEMORY.md", "content": mem3}, None)
    assert app.ws.read("MEMORY.md") == mem3
    texts = {r["text"] for r in app.db.all("SELECT text FROM memory_claims WHERE target='memory'")}
    assert "不吃香菜和葱" in texts


# ---------- 3) async flush 不再在事件循环线程里同步 reindex ----------
async def test_async_flush_defers_reindex_to_areindex_without_blocking_loop(app, fake_llm, monkeypatch):
    flags: list[bool] = []
    heavy_calls: list[str] = []
    ticks = 0

    real_append = memory_mod.Memory.append_diary

    def spy_append(self, lines, header, *, reindex=True):
        flags.append(reindex)
        return real_append(self, lines, header, reindex=reindex)

    def forbid_sync_reindex(self):
        raise AssertionError("flush 不应在事件循环线程里同步 reindex()")

    async def fake_heavy(self):
        heavy_calls.append("areindex")
        await asyncio.sleep(0.03)  # 若被同步阻塞，探针没有机会跑到
        return 0

    monkeypatch.setattr(memory_mod.Memory, "append_diary", spy_append)
    monkeypatch.setattr(memory_mod.Memory, "reindex", forbid_sync_reindex)
    monkeypatch.setattr(memory_mod.Memory, "_reindex_heavy", fake_heavy)

    def responder(m, role, t):
        assert step_of(m) == "memory_flush/flush"
        return finish(entries=[{"kind": "event", "text": "周五交报告"}])

    fake_llm.responder = responder
    stop = False

    async def probe():
        nonlocal ticks
        while not stop:
            ticks += 1
            await asyncio.sleep(0)

    task = asyncio.create_task(probe())
    try:
        assert await app.memory.flush("user: 周五交报告") == 1
    finally:
        stop = True
        task.cancel()
    assert flags == [False]  # flush 写入日记时显式 reindex=False
    assert heavy_calls == ["areindex"]  # 由 await areindex() 在事件循环外完成
    assert ticks > 0
    assert "周五交报告" in app.ws.read(f"memory/{app.memory.today()}.md")


def test_append_diary_reindex_flag_default_and_deferred(app, monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(app.memory, "reindex", lambda: calls.append(1) or 0)
    app.memory.append_diary(["- 默认重建"], "记一笔")
    assert calls == [1]
    app.memory.append_diary(["- 延后重建"], "记一笔", reindex=False)
    assert calls == [1]
    diary = app.ws.read(f"memory/{app.memory.today()}.md")
    assert "默认重建" in diary and "延后重建" in diary


# ---------- 4) 死向量路径已删除；_embed() 仍为 nearest() 去重保留 ----------
def test_memory_vectors_removed_and_embed_kept():
    assert importlib.util.find_spec("pam.mem.memory_vectors") is None
    assert callable(getattr(memory_mod.Memory, "_embed", None))
    assert callable(getattr(memory_mod.Memory, "nearest", None))
    assert not hasattr(memory_mod, "memory_vectors")


# ---------- 5) memory snippet / top_k 按窗口比例对齐 ----------
def test_recall_limits_scale_with_context_window(app, monkeypatch):
    from pam.conf.config import Provider

    assert app.memory.recall_budget_tokens(32768) == 983
    assert app.memory.recall_budget_tokens(262144) == 4000
    assert app.memory.recall_budget_tokens(1048576) == 4000
    # 默认 Qwen 没有引擎自报时用家族窗口。引擎明确报告 256K 时才吃满档位预算。
    assert app.memory.context_window_tokens() == 131072
    assert app.memory.recall_limits() == (10, 492)
    provider = Provider("local", "http://127.0.0.1:1/v1", None, [app.cfg.model_for("chat")], engine_ctx=262144)
    monkeypatch.setattr(app.cfg, "providers", [provider])
    assert app.memory.context_window_tokens() == 262144
    assert app.memory.recall_limits() == (10, 500)
    monkeypatch.setattr(app.memory, "context_window_tokens", lambda: 32768)
    assert app.memory.recall_limits() == (3, 123)
    assert app.memory.recall_limits(top_k=2) == (2, 123)  # 显式条数保留，只缩片段长度
    assert app.memory.recall_limits(top_k=8) == (8, 123)
    monkeypatch.setattr(app.memory, "context_window_tokens", lambda: 65536)
    assert app.memory.recall_limits() == (5, 246)
    monkeypatch.setattr(app.memory, "context_window_tokens", lambda: 262144)
    assert app.memory.recall_limits(top_k=3) == (3, 500)


async def test_memory_search_tool_uses_window_scaled_limits(app, monkeypatch):
    seen = []
    async_tool = app.tools.get("memory.search")
    monkeypatch.setattr(app.memory, "context_window_tokens", lambda: 32768)
    monkeypatch.setattr(app.memory, "search_many", lambda qs, top_k: seen.append((list(qs), top_k)) or [
        {"ref": "a", "kind": "file", "text": "x" * 1000, "hits": 1, "cov": 1.0, "tier": "bm25", "score": 1.0}])
    ctx = ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    out = await async_tool.handler(app, ctx, {"queries": ["咖啡"], "top_k": None})
    assert seen == [(["咖啡"], 3)]
    assert len(out["hits"][0]["text"]) == 123
    seen.clear()
    out = await async_tool.handler(app, ctx, {"queries": ["咖啡"], "top_k": 2})
    assert seen == [(["咖啡"], 2)]
    assert len(out["hits"][0]["text"]) == 123
