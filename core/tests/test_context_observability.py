# W3-T5：上下文可观测（context.assembled / context.inspect）、manifest 持久化、纯预览、隐私脱敏与 fail closed。
from __future__ import annotations

import hashlib
import json
import types

import pytest

from pam.chat.session_store import MAIN
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import ALLOW_ALL, ToolContext
from pam.conf.config import Provider, SRC_PREFIX
from pam.mem import privacy_scope
from pam.model.tokens import estimate_budget, estimate_text_budget
from pam.store.db import new_id
from pam.store.events import CONTEXT_ASSEMBLED, INTERNAL
from pam.turn.context_assembler import (
    BLOCK_SPECS, ContextAssembler, TurnContext, canonical_manifest_sha256, clip_text_to_tokens,
    named_block_names, turn_block_budgets, window_budget_plan,
)
from pam.turn.turn_prompt import with_turn_context
from pam.tasking import forget_card
from pam.mem.forget import PLAN_KV

SECRET = "sk-proj-AbCdEfGhIjKlMnOpQrStUv123456"
MARK = "UNIQUE_STANDING_MARKER_7f31"


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def _manifest_blocks(names: set[str]):
    return {spec.name for spec in BLOCK_SPECS if spec.name in names}


async def test_assembled_event_and_persisted_manifest_are_redacted_and_complete(app, fake_llm):
    app.ws.write("SOUL.md", f"# SOUL\n- {MARK}\n- key {SECRET}\n")
    fake_llm.push("好的。")
    await app.agent.run_turn("你好", session_id=MAIN)

    events = [e for e in app.internal_events if e.get("event") == CONTEXT_ASSEMBLED]
    assert events, "应该发出 context.assembled 内部事件"
    assert CONTEXT_ASSEMBLED in INTERNAL
    ev = events[-1]
    p = ev["payload"]
    assert {"session_id", "turn_id", "message_id", "step", "layout", "origin", "lang", "manifest", "manifest_sha256"} <= set(p)
    assert p["session_id"] == MAIN and p["message_id"] and p["step"] == 0
    assert p["layout"] == "user_chat" and p["origin"] == "chat" and p["lang"] in ("zh", "en")
    manifest = p["manifest"]
    assert manifest["schema"] == "context-assembler/v1"
    assert p["manifest_sha256"] == canonical_manifest_sha256(manifest)
    assert {"system_prefix_sha256", "tools_sha256", "turn_context_sha256"} <= set(manifest)
    names = {b["name"] for b in manifest["blocks"]}
    assert {"core-identity", "core-rules", "time-policy", "capability-manifest", "skill-catalog", "standing-context"} <= names
    assert {"time-context", "memory-context", "work-context", "turn-directives"} <= names
    for b in manifest["blocks"]:
        assert {"name", "scope", "source", "included", "skip_reason", "chars", "tokens", "sha256", "truncated", "cache_class"} <= set(b)
        assert isinstance(b["chars"], int) and isinstance(b["tokens"], int) and b["sha256"]
    # 事件 / 持久 meta 都不带提示词原文与密钥明文
    blob = json.dumps(p, ensure_ascii=False)
    assert MARK not in blob and SECRET not in blob
    assert "你是 Familiar" not in blob

    row = app.db.one("SELECT meta FROM messages WHERE message_id=?", (p["message_id"],))
    meta = json.loads(row["meta"] or "{}")
    cm = meta.get("context_manifest")
    assert isinstance(cm, dict)
    assert {"schema", "layout", "origin", "lang", "manifest", "manifest_sha256", "at"} <= set(cm)
    assert cm["manifest_sha256"] == p["manifest_sha256"]
    assert cm["manifest"] == manifest
    assert isinstance(cm["at"], int)

    # 同一个 (session, message, manifest_sha) 去重后只发一次
    same = [e for e in events if e["payload"]["message_id"] == p["message_id"]
            and e["payload"]["manifest_sha256"] == p["manifest_sha256"]]
    assert len(same) == 1


async def test_context_inspect_returns_manifest_without_raw_text_by_default(app, fake_llm):
    app.ws.write("SOUL.md", f"# SOUL\n- {MARK}\n- key {SECRET}\n")
    fake_llm.push("好的。")
    await app.agent.run_turn("你好", session_id=MAIN)

    r = await rpc(app).call("context.inspect", {"session_id": MAIN}, None)
    assert r["session_id"] == MAIN and r["message_id"]
    assert r["layout"] == "user_chat" and r["origin"] == "chat"
    assert r["redacted"] is True
    assert r["manifest"]["schema"] == "context-assembler/v1"
    assert r["manifest_sha256"] == canonical_manifest_sha256(r["manifest"])
    assert r["blocks"]
    assert all(b["text_redacted"] is None for b in r["blocks"])
    assert r["redaction_note"] is None
    blob = json.dumps(r, ensure_ascii=False)
    assert MARK not in blob and SECRET not in blob
    names = {b["name"] for b in r["blocks"]}
    assert {"core-identity", "core-rules", "time-context", "memory-context", "work-context"} <= names

    # include_text：返回脱敏后的块文本（密钥遮掉，每块最多 4000 字）
    rt = await rpc(app).call("context.inspect", {"session_id": MAIN, "message_id": r["message_id"], "include_text": True}, None)
    assert rt["redaction_note"] is None
    standing = next(b for b in rt["blocks"] if b["name"] == "standing-context")
    assert standing["text_redacted"] and MARK in standing["text_redacted"]
    assert SECRET not in standing["text_redacted"]
    assert all(len(b["text_redacted"] or "") <= 4000 for b in rt["blocks"])


async def test_context_inspect_fail_closed_when_privacy_scope_unavailable(app, fake_llm, monkeypatch):
    fake_llm.push("好的。")
    await app.agent.run_turn("你好", session_id=MAIN)

    def boom(_app):
        raise privacy_scope.PrivacyScopeUnavailable("forgotten_unreadable")

    monkeypatch.setattr(privacy_scope, "load", boom)
    r = await rpc(app).call("context.inspect", {"session_id": MAIN, "include_text": True}, None)
    assert r["redaction_note"] == "privacy_scope_unavailable"
    assert r["manifest"] is not None
    assert all(b["text_redacted"] is None for b in r["blocks"])


async def test_context_inspect_scrubs_privacy_scope_sentences(app, fake_llm, monkeypatch):
    app.ws.write("SOUL.md", "# SOUL\n- keep-me SCRUBME remove this sentence\n- keep-me\n")
    fake_llm.push("好的。")
    await app.agent.run_turn("你好", session_id=MAIN)

    class Scope:
        def scrub(self, text: str, at=None) -> str:
            return text.replace("SCRUBME remove this sentence", "").strip()

    monkeypatch.setattr(privacy_scope, "load", lambda _app: Scope())
    r = await rpc(app).call("context.inspect", {"session_id": MAIN, "include_text": True}, None)
    standing = next(b for b in r["blocks"] if b["name"] == "standing-context")
    assert "keep-me" in standing["text_redacted"] and "SCRUBME" not in standing["text_redacted"]


async def test_context_inspect_missing_session_and_empty_session(app):
    with pytest.raises(RpcError) as e:
        await rpc(app).call("context.inspect", {"session_id": "nope"}, None)
    assert e.value.code == "not_found"

    sid = app.session_store.new_session("side", title="空旁聊")
    r = await rpc(app).call("context.inspect", {"session_id": sid}, None)
    assert r["manifest"] is None and r["message_id"] is None and r["blocks"] == []
    assert r["redacted"] is True and r["redaction_note"] is None


async def test_preview_prompt_is_side_effect_free(app, monkeypatch):
    app.db.kv_set("compacted:main", "1")
    app.db.kv_set("resume:main", "restart_resume")
    app.db.kv_set("stuck:main", json.dumps({"name": "file", "n": 1, "cmd": "x", "err": "y"}))
    logs: list = []
    real_log = app.memory.log_recall

    def log_recall(rows, **kw):
        logs.append((rows, kw))
        return real_log(rows, **kw)

    monkeypatch.setattr(app.memory, "log_recall", log_recall)
    n_before = len(app.internal_events)
    system, turn = app.agent.prompt.build_prompt(MAIN, "今天怎么样", None, preview=True)
    assert system and "<turn-context>" in turn
    assert app.db.kv_get("compacted:main") == "1"
    assert app.db.kv_get("resume:main") == "restart_resume"
    assert app.db.kv_get("stuck:main")
    assert logs == []
    assert len([e for e in app.internal_events[n_before:] if e.get("event") == CONTEXT_ASSEMBLED]) == 0
    # 预览不污染上一次正式装配
    before = app.agent.prompt.last_assembly
    assert app.agent.prompt.build_prompt(MAIN, "x", None, preview=True)[0]
    assert app.agent.prompt.last_assembly is before


async def test_preview_fixed_overhead_is_pure_and_returns_tools(app, fake_llm):
    system, tools = app.agent.preview_fixed_overhead(MAIN)
    assert system and tools and any("file" in (t.get("function") or {}).get("name", "") or (t.get("function") or {}).get("name") == "file" for t in tools)
    assert not [e for e in app.internal_events if e.get("event") == CONTEXT_ASSEMBLED]
    # 真正跑一轮时才发事件
    fake_llm.push("好")
    await app.agent.run_turn("你好", session_id=MAIN)
    assert [e for e in app.internal_events if e.get("event") == CONTEXT_ASSEMBLED]


def test_with_turn_context_tags_fold_and_user_text_unchanged():
    base = [{"message_id": "u1", "role": "user", "content": "用户原话", "meta": "{}"}]
    rows = with_turn_context(base, "u1", "# 本轮上下文\n现在：09:00")
    assert rows[0]["meta"].find("turn_context") >= 0 and rows[1]["content"] == "用户原话"
    assert rows[0]["content"].startswith("# 本轮上下文")
    assert "<turn-context>" in rows[0]["content"] and "</turn-context>" in rows[0]["content"]
    folded = with_turn_context(base, "u1", "# 本轮上下文\n现在：09:00", fold=True)
    assert len(folded) == 1 and folded[0]["role"] == "user"
    assert folded[0]["content"].startswith("<turn-context>")
    assert "</turn-context>\n\n用户原话" in folded[0]["content"]
    assert folded[0]["content"].endswith("用户原话")
    assert base[0]["content"] == "用户原话"  # 不改入参


def test_small_window_compacts_system_and_tools_within_fixed_cap(app, monkeypatch):
    from pam.model import model_profile

    monkeypatch.setattr(model_profile, "context_window", lambda cfg, model, learned=None: 32768)
    plan = app.agent.prompt.fixed_window_plan()
    assert plan and plan["window"] == 32768 and 0 < plan["fixed_cap"] < 20000
    system, tools = app.agent.preview_fixed_overhead(MAIN)
    assert estimate_text_budget(system) <= plan["system_budget"]
    assert estimate_text_budget(json.dumps(tools, ensure_ascii=False)) <= plan["tools_budget"]
    real_system, _turn = app.agent.prompt.build_prompt(MAIN, "你好", None)
    assert estimate_text_budget(real_system) <= plan["system_budget"]
    assert app.agent.prompt.last_assembly.manifest.get("compacted") is True


# ---------------------------------------------------------------------------
# 独立复审（rev_w3_t5）P0 / P1 / P2 回归
# ---------------------------------------------------------------------------

def _conn(who: dict):
    return types.SimpleNamespace(who=who, platform=who.get("platform", ""), node_ids=set(), public=False, origin=None)


async def test_context_inspect_owner_gate_denies_non_owner_planes(app, fake_llm):
    fake_llm.push("好")
    await app.agent.run_turn("你好", session_id=MAIN)
    r = rpc(app)
    assert r.route("context.inspect").auth_policy == "owner_device"
    codes = {}
    for who in ({"platform": "core", "node_id": "core-1"},
                {"platform": "web", "node_id": "ops", "internal": True}):
        with pytest.raises(RpcError) as e:
            await r.call("context.inspect", {"session_id": MAIN}, _conn(who))
        codes[who["node_id"]] = e.value.code
    assert codes == {"core-1": "denied", "ops": "forbidden"}  # 混合对端被统一拦截；内部登录不是 owner 设备
    # 进程内调用（conn=None）照旧放行
    got = await r.call("context.inspect", {"session_id": MAIN}, None)
    assert got["manifest"] is not None


async def test_context_inspect_project_and_group_session_authorization(app, monkeypatch):
    r = rpc(app)
    psid = app.session_store.new_session("side", title="项目旁聊", context={"project_chat": True, "project_id": "prj_1",
                                                                       "project_root": "/tmp/prj_1"})
    monkeypatch.setattr(app.modules, "enabled", lambda _mid: False)
    with pytest.raises(RpcError) as e:
        await r.call("context.inspect", {"session_id": psid}, None)
    assert e.value.code == "module_disabled"
    gsid = app.session_store.new_session("group", title="群聊")
    with pytest.raises(RpcError) as e:
        await r.call("context.inspect", {"session_id": gsid}, None)
    assert e.value.code == "module_disabled"


async def test_after_turn_runs_after_finish_with_watermark_and_captured_fixed(app, fake_llm, monkeypatch):
    seen: dict = {}
    real = app.agent.compaction.after_turn

    def spy(sid: str, *, system=None, tools=None, turn_input_id=None):
        seen["settled"] = app.db.one("SELECT settled_turn_seq AS s FROM sessions WHERE session_id=?", (sid,))["s"]
        seen["max"] = app.db.one("SELECT MAX(session_seq) AS m FROM messages WHERE session_id=?", (sid,))["m"]
        seen["kw"] = {"system": system, "tools": tools, "turn_input_id": turn_input_id}
        seen["rows"] = [r["message_id"] for r in app.agent.compaction._compact_rows(sid)]
        return real(sid, system=system, tools=tools, turn_input_id=turn_input_id)

    monkeypatch.setattr(app.agent.compaction, "after_turn", spy)
    fake_llm.push("好的。")
    await app.agent.run_turn("你好", session_id=MAIN)
    assert seen and seen["settled"] == seen["max"] and seen["settled"] > 0
    uid = app.db.one("SELECT message_id FROM messages WHERE session_id=? AND role='user' ORDER BY created_at DESC, rowid DESC LIMIT 1", (MAIN,))["message_id"]
    assert seen["kw"].get("turn_input_id") == uid and uid in seen["rows"]
    assert seen["kw"].get("system") and isinstance(seen["kw"].get("tools"), list)


async def test_bind_input_links_normal_chat_turn_without_explicit_input_message_id(app, fake_llm):
    seen: list = []

    async def hook(messages):
        seen.append(app.agent.turns.running_input(MAIN))

    fake_llm.hook = hook
    fake_llm.push("好的。")
    await app.agent.run_turn("普通聊天", session_id=MAIN)
    uid = app.db.one("SELECT message_id FROM messages WHERE session_id=? AND role='user' ORDER BY created_at DESC, rowid DESC LIMIT 1", (MAIN,))["message_id"]
    row = app.db.one("SELECT input_message_id FROM turns WHERE session_id=? ORDER BY created_at DESC LIMIT 1", (MAIN,))
    assert row["input_message_id"] == uid
    assert seen and seen[0] == uid


async def test_context_inspect_assistant_message_resolves_turn_manifest_and_old_text_unavailable(app, fake_llm):
    r = rpc(app)
    fake_llm.push("第一轮回答")
    await app.agent.run_turn("第一轮问题", session_id=MAIN)
    u1 = app.db.one("SELECT message_id FROM messages WHERE session_id=? AND role='user' ORDER BY created_at DESC, rowid DESC LIMIT 1", (MAIN,))["message_id"]
    a1 = app.db.one("SELECT message_id FROM messages WHERE session_id=? AND role='assistant' ORDER BY created_at DESC, rowid DESC LIMIT 1", (MAIN,))["message_id"]
    turn1 = app.db.one("SELECT turn_id FROM turns WHERE input_message_id=?", (u1,))["turn_id"]
    m1 = (await r.call("context.inspect", {"session_id": MAIN, "message_id": u1}, None))["manifest"]

    fake_llm.push("第二轮回答")
    await app.agent.run_turn("第二轮问题", session_id=MAIN)
    u2 = app.db.one("SELECT message_id FROM messages WHERE session_id=? AND role='user' ORDER BY created_at DESC, rowid DESC LIMIT 1", (MAIN,))["message_id"]
    assert u2 != u1

    # 助手消息通过 reply_to 指回本轮输入消息的 manifest；turn_id 是该轮的，不是当前/空
    got = await r.call("context.inspect", {"session_id": MAIN, "message_id": a1}, None)
    assert got["message_id"] == u1 and got["manifest"] == m1 and got["turn_id"] == turn1

    # 重启后（内存 last_assembly 清空）仍然解析得到
    app.agent.prompt.last_assembly = None
    app.agent.prompt.last_assembly_sid = None
    app.agent.prompt.last_assembly_mid = None
    got2 = await r.call("context.inspect", {"session_id": MAIN, "message_id": a1}, None)
    assert got2["message_id"] == u1 and got2["manifest"] == m1 and got2["turn_id"] == turn1

    # 历史消息要文本：不冒用当前（第二轮）的 assembly，明确返回不可用
    got3 = await r.call("context.inspect", {"session_id": MAIN, "message_id": a1, "include_text": True}, None)
    assert got3["redaction_note"] == "block_text_unavailable"
    assert all(b["text_redacted"] is None for b in got3["blocks"])


async def test_context_inspect_include_text_requires_same_session_and_strict_bool(app, fake_llm, monkeypatch):
    r = rpc(app)
    fake_llm.push("A 回答")
    await app.agent.run_turn("A 问题", session_id=MAIN)
    ua = app.db.one("SELECT message_id FROM messages WHERE session_id=? AND role='user' ORDER BY created_at DESC, rowid DESC LIMIT 1", (MAIN,))["message_id"]
    sid_b = app.session_store.new_session("side", title="B")
    fake_llm.push("B 回答")
    await app.agent.run_turn("B 问题", session_id=sid_b)
    ub = app.db.one("SELECT message_id FROM messages WHERE session_id=? AND role='user' ORDER BY created_at DESC, rowid DESC LIMIT 1", (sid_b,))["message_id"]
    fake_llm.push("A 再答")
    await app.agent.run_turn("A 再问", session_id=MAIN)
    ua = app.db.one("SELECT message_id FROM messages WHERE session_id=? AND role='user' ORDER BY created_at DESC, rowid DESC LIMIT 1", (MAIN,))["message_id"]
    meta_a = json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (ua,))["meta"])["context_manifest"]
    current_asm = app.agent.prompt.last_assembly
    current_sha = canonical_manifest_sha256(current_asm.manifest)
    # 伪造 B 的 manifest 与当前 A 的装配完全一致：没有 sid 校验就会把 A 的块文本泄漏给 B
    with app.db.write() as c:
        c.execute("UPDATE messages SET meta=? WHERE message_id=?", (json.dumps({"context_manifest": meta_a}), ub))
    monkeypatch.setattr(app.agent.prompt, "last_assembly_mid", ub)
    got = await r.call("context.inspect", {"session_id": sid_b, "message_id": ub, "include_text": True}, None)
    assert got["manifest"] == current_asm.manifest and got["manifest_sha256"] == current_sha
    assert got["redaction_note"] == "block_text_unavailable"
    assert all(b["text_redacted"] is None for b in got["blocks"])
    # asm_sid is None 也不再兜底
    monkeypatch.setattr(app.agent.prompt, "last_assembly_sid", None)
    got2 = await r.call("context.inspect", {"session_id": sid_b, "message_id": ub, "include_text": True}, None)
    assert got2["redaction_note"] == "block_text_unavailable"
    monkeypatch.setattr(app.agent.prompt, "last_assembly_sid", MAIN)
    monkeypatch.setattr(app.agent.prompt, "last_assembly_mid", ua)

    # 严格布尔：字符串 "false" 不能当 True；非布尔 1 拒绝
    off = await r.call("context.inspect", {"session_id": MAIN, "message_id": ua, "include_text": "false"}, None)
    assert all(b["text_redacted"] is None for b in off["blocks"]) and off["redaction_note"] is None
    on = await r.call("context.inspect", {"session_id": MAIN, "message_id": ua, "include_text": "true"}, None)
    assert on["redaction_note"] is None and any(b["text_redacted"] for b in on["blocks"])
    with pytest.raises(RpcError) as e:
        await r.call("context.inspect", {"session_id": MAIN, "message_id": ua, "include_text": 1}, None)
    assert e.value.code == "bad_request"


async def test_turn1_32k_trim_respects_selected_model_when_default_chat_is_256k(app, fake_llm, monkeypatch):
    from pam.model import model_profile

    app.cfg.providers.append(Provider("local-32k", "http://127.0.0.1:8001/v1", None, ["local-32k"], engine_ctx=32768))
    assert model_profile.context_window(app.cfg, app.cfg.model_for("chat")) > 49152
    assert app.agent.prompt.fixed_window_plan() is None
    plan = window_budget_plan(32768)
    assert app.agent.prompt.fixed_window_plan("local-32k") == plan

    fake_llm.push("好的。")
    await app.agent.run_turn("你好", session_id=MAIN, model="local-32k")
    call = fake_llm.calls[-1]
    assert estimate_text_budget(call["messages"][0]["content"]) <= plan["system_budget"]
    assert estimate_text_budget(json.dumps(call.get("tools") or [], ensure_ascii=False)) <= plan["tools_budget"]
    assert estimate_budget(call["messages"], call.get("tools")) <= plan["hard"] <= 32768

    # Bot 选 32K 模型（不给 run_turn(model=)）同样走模型感知裁剪
    monkeypatch.setattr(app.bots, "bot_of_session", lambda sid: {"name": "小助手", "model": "local-32k", "tools": "[]"})
    fake_llm.push("好的。")
    await app.agent.run_turn("再问一句", session_id=MAIN)
    call2 = fake_llm.calls[-1]
    assert estimate_budget(call2["messages"], call2.get("tools")) <= plan["hard"]


async def test_model_profile_unknown_local_user_source_uses_conservative_window(app, monkeypatch):
    from pam.model import model_profile

    local = Provider("local-src", "http://127.0.0.1:8000/v1", None, [SRC_PREFIX + "loc"], user=True)
    remote = Provider("remote-src", "https://api.example.com/v1", None, [SRC_PREFIX + "rem"], user=True)
    monkeypatch.setattr(app.cfg, "providers_for", lambda m: [local] if m == SRC_PREFIX + "loc" else [remote] if m == SRC_PREFIX + "rem" else [])
    # 无 n_ctx 的本地代理不再被粗暴夹到 32K；未知模型先按档位，等真实溢出再学习缩小。
    assert model_profile.context_window(app.cfg, SRC_PREFIX + "loc", None) == model_profile.tier_window(app.cfg)
    local.engine_ctx = 16384
    assert model_profile.context_window(app.cfg, SRC_PREFIX + "loc", None) == 16384
    assert model_profile.context_window(app.cfg, SRC_PREFIX + "rem", None) == model_profile.tier_window(app.cfg)


def test_turn_context_blocks_and_total_are_capped_from_window_plan():
    plan = window_budget_plan(32768)
    budgets = turn_block_budgets(plan)
    big = "很长的内容 " * 4000
    kw = {
        "identity_name": "Familiar", "user_call_name": "你", "tz": "Asia/Shanghai", "now": "2026-12-09 09:00 周三",
        "time_tag_example": "[x]", "device_tag_example": "[y]", "tz_label": "时区：", "tz_fixed_note": "",
        "capability_manifest": "", "memory_hits": big, "goals": big, "tracking": "（无）", "todo": big, "brief": big,
        "skills_list": "（无）", "connectors_list": "（无）", "runtime_files": "", "output_cards": True,
        "mac_online": "", "phone_paired": "", "supervisor_snapshot": big, "runtime_context": big,
    }
    asm = ContextAssembler().assemble(TurnContext(
        layout="user_chat", vars=kw, directives="# 本轮指令\n" + big, sections={"supervisor-snapshot": big},
        plan=plan,
    ))
    blocks = {b.name: b for b in asm.turn_blocks}
    for name in ("memory-context", "work-context", "supervisor-snapshot", "turn-directives"):
        assert blocks[name].truncated is True and blocks[name].tokens <= budgets[name]
    assert estimate_text_budget(asm.turn_text) <= plan["turn_budget"]
    assert asm.manifest["compacted"] is True and asm.manifest["window"] == 32768


async def test_compacted_system_manifest_matches_exact_text_and_turn1_total_fits_32k(app, monkeypatch):
    from pam.model import model_profile

    monkeypatch.setattr(model_profile, "context_window", lambda cfg, model, learned=None: 32768)
    plan = app.agent.prompt.fixed_window_plan()
    big = "很长的一段内容 " * 4000
    app.ws.write("SOUL.md", "# SOUL\n" + big)
    monkeypatch.setattr(app.agent.prompt, "memory_hits", lambda *a, **k: big)
    monkeypatch.setattr(app.agent.prompt, "todo_text", lambda *a, **k: big)
    monkeypatch.setattr("pam.runtime.capabilities.render_supervisor", lambda *a, **k: big)
    system, turn = app.agent.prompt.build_prompt(MAIN, "你好", None)
    asm = app.agent.prompt.last_assembly
    assert asm.manifest.get("compacted") is True
    assert estimate_text_budget(system) <= plan["system_budget"]
    assert estimate_text_budget(turn) <= plan["turn_budget"]
    assert asm.system_text == system and asm.turn_text == turn
    assert asm.manifest["system_prefix_sha256"] == hashlib.sha256(system.encode()).hexdigest()
    assert asm.manifest["turn_context_sha256"] == hashlib.sha256(turn.encode()).hexdigest()
    # 每个系统块 manifest 与 last_assembly 的块内容 / 尺寸 / 哈希一致（不再记录未裁剪的原文）
    manifest_blocks = {b["name"]: b for b in asm.manifest["blocks"] if b["scope"] == "system"}
    for rb in asm.system_blocks:
        mb = manifest_blocks[rb.name]
        assert mb["chars"] == len(rb.content) and mb["tokens"] == estimate_text_budget(rb.content)
        assert mb["sha256"] == hashlib.sha256(rb.content.encode()).hexdigest()
        assert mb["truncated"] == rb.truncated
    assert any(b.truncated for b in asm.system_blocks)
    assert estimate_text_budget(system) + plan["tools_budget"] + estimate_text_budget(turn) <= 32768
    _sys, tools = app.agent.preview_fixed_overhead(MAIN)
    assert estimate_budget([{"role": "system", "content": system}, {"role": "user", "content": turn}], tools) <= plan["hard"]


def test_clip_tokens_is_strict_with_marker_and_oversized_first_line():
    text = "\n".join(f"第{i}行 " + "字" * 40 for i in range(30))
    for limit in (1, 5, 20, 80, 200):
        out, cut = clip_text_to_tokens(text, limit)
        assert cut is True and estimate_text_budget(out) <= limit
    out, cut = clip_text_to_tokens(text, 200)
    assert out.endswith("...（按当前模型窗口截断）") and estimate_text_budget(out) <= 200
    one = "超长第一行" * 1000
    clipped, cut = clip_text_to_tokens(one, 50)
    assert cut is True and estimate_text_budget(clipped) <= 50 and len(clipped) < len(one)
    same, cut2 = clip_text_to_tokens("短文本", None)
    assert same == "短文本" and cut2 is False


def test_input_actions_live_in_turn_context_not_static_system(app):
    p = app.agent.prompt
    click_mid = app.session_store.add_message(MAIN, "user", "点卡", meta={"input": {"via": "click", "ref": {"card": "p1"}}})
    typed_mid = app.session_store.add_message(MAIN, "user", "打字", meta={"input": {"via": "typed"}})
    sys_click, turn_click = p.build_prompt(MAIN, "点卡", None, turn_ref=click_mid)
    asm_click = p.last_assembly
    sys_typed, turn_typed = p.build_prompt(MAIN, "打字", None, turn_ref=typed_mid)
    asm_typed = p.last_assembly
    assert sys_click == sys_typed
    assert asm_click.manifest["system_prefix_sha256"] == asm_typed.manifest["system_prefix_sha256"]
    assert "用户点卡时 / User actions" not in sys_click
    assert "用户点卡时 / User actions" in turn_click and "用户点卡时 / User actions" not in turn_typed
    td = next(b for b in asm_click.turn_blocks if b.name == "turn-directives")
    assert "用户点卡时 / User actions" in td.content


async def test_annual_report_branch_does_not_note_empty_fixed_system(app, monkeypatch):
    calls: list[tuple] = []
    real = app.agent.compaction.note_fixed

    def spy(sid, system, tools=None):
        calls.append((sid, system))
        return real(sid, system, tools)

    monkeypatch.setattr(app.agent.compaction, "note_fixed", spy)
    fake = types.SimpleNamespace()
    await app.agent.run_turn("生成年报", session_id=MAIN, annual_report_trigger=True, annual_report_trigger_year=1999)
    assert all(s for _sid, s in calls), f"空系统提示不应写进固定开销缓存: {calls}"


async def test_reallocate_seq_only_for_queued_input_reuse(app, monkeypatch):
    calls: list = []
    monkeypatch.setattr(app.session_store, "reallocate_seq", lambda mid, c=None: calls.append((mid, c is not None)))
    mid = app.session_store.add_message(MAIN, "user", "已有消息", meta={"old": 1})
    ctx = ToolContext(session_id=MAIN, origin="chat", turn_id=None, allow=ALLOW_ALL, audience="chat")
    opts = {"layout": "user_chat", "hidden": False, "meta": {}, "mid": mid, "reply_target": None}
    uid = app.agent._save_input(MAIN, "已有消息", ctx, {"all_ids": [], "ack": []}, opts)
    assert uid == mid and calls == []  # 非排队复用历史消息不重排
    opts2 = {**opts, "meta": {"queued_input": True}}
    uid2 = app.agent._save_input(MAIN, "已有消息", ToolContext(session_id=MAIN, origin="chat", turn_id=None, allow=ALLOW_ALL, audience="chat"),
                                 {"all_ids": [], "ack": []}, opts2)
    assert uid2 == mid and calls == [(mid, True)]  # 排队复用与 meta 更新同一事务


async def test_forget_card_decide_persists_verified_clean_errors_and_residue(app, monkeypatch):
    def card():
        plan_id = new_id("pl")
        app.db.kv_set(PLAN_KV + plan_id, json.dumps({"terms": ["测试词"], "sid": MAIN, "created_at": 1}))
        made = app.presentations.create(forget_card.KIND, {
            "plan_id": plan_id, "topic": "测试词", "status": "pending", "categories": [{"key": "memory", "count": 1, "items": []}],
            "followups": False, "block": True, "expires_at": 1e18,
        }, MAIN)
        return made["presentation_id"]

    monkeypatch.setattr(app.forget, "topic", lambda *a, **k: {
        "verified_clean": False, "errors": ["hook_failed:memory_items"], "residue": ["portrait"],
    })
    st = (await rpc(app).call("forget.card.decide", {"presentation_id": card(), "decision": "forget"}, None))["state"]
    assert st["status"] == "residue" and st["verified_clean"] is False
    assert st["errors"] == ["hook_failed:memory_items"] and st["residue"] == ["portrait"]
    monkeypatch.setattr(app.forget, "topic", lambda *a, **k: {"verified_clean": True, "errors": [], "residue": []})
    st2 = (await rpc(app).call("forget.card.decide", {"presentation_id": card(), "decision": "forget"}, None))["state"]
    assert st2["status"] == "forgotten" and st2["verified_clean"] is True and st2["errors"] == [] and st2["residue"] == []
