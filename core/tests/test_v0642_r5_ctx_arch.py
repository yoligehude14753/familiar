# v0.6.4.2 R5：上下文装配单通道 / 分层配额、D1 入站历史边界、W3 真实模型压缩 + 续写计费分离、
# C2 巨型旧摘要自动收口、glossary 内部词清零。
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from pam.model import context_budget, kind_call
from pam.model.llm import LLMClient, LLMResult
from pam.model.tokens import estimate_budget, estimate_text_budget
from pam.turn import compaction_summary as cs
from pam.turn import turn_prompt
from pam.turn.context_assembler import ContextAssembler, TurnContext, window_budget_plan
from pam.store.events import DELTA_COMPACTION_DONE


def _sha_json(obj) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


# ---------- 1. ContextAssembler：单通道块定义 + P0-P3 分层配额 + manifest 派生 ----------

def _kw(**extra):
    base = {
        "identity_name": "Familiar", "user_call_name": "你", "tz": "Asia/Shanghai",
        "now": "2026-12-09 09:00 周三", "time_tag_example": "[x]", "device_tag_example": "[y]",
        "tz_label": "时区：", "tz_fixed_note": "", "capability_manifest": "CAPABILITY_MANIFEST",
        "skills_list": "（无）", "connectors_list": "（无）", "runtime_files": "",
        "output_cards": True, "mac_online": "", "phone_paired": "",
    }
    base.update(extra)
    return base


def test_sections_cannot_override_rendered_blocks_and_manifest_matches_final_blocks():
    rendered_system = [
        ("user_chat/who_you_are", "IDENTITY_P0"),
        ("shared/hard_stops", "HARD_STOPS_P0"),
        ("shared/tools", "TOOLS_BODY\n\nCAPABILITY_MANIFEST"),
        ("shared/local_device", "STANDING_P3 " + "常" * 4000),
    ]
    rendered_turn = [
        ("context/runtime_context", "RUNTIME_P2"),
        ("context/memory_hits", "MEMORY_P2 " + "记" * 2000),
        ("runtime/supervisor_snapshot", '# 当前运行态快照\n说明\n{"schema":"capability-manifest/v2","pad":"' + "x" * 4000 + '"}'),
    ]
    asm = ContextAssembler().assemble(TurnContext(
        layout="user_chat", origin="chat", lang="zh", vars=_kw(), directives="# 指令\n- 做事",
        rendered_system=tuple(rendered_system), rendered_turn=tuple(rendered_turn),
        sections={"core-rules": "BAD_OVERRIDE", "runtime-context": "BAD_RUNTIME",
                  "supervisor-snapshot": "BAD_SUPERVISOR", "capability-manifest": "BAD_MANIFEST"},
        plan=window_budget_plan(8192),
        tools=[{"type": "function", "function": {"name": "demo"}}],
    ))
    assert "BAD_OVERRIDE" not in asm.system_text and "BAD_MANIFEST" not in asm.system_text
    assert "BAD_RUNTIME" not in asm.turn_text and "BAD_SUPERVISOR" not in asm.turn_text
    assert "IDENTITY_P0" in asm.system_text and "HARD_STOPS_P0" in asm.system_text
    assert "CAPABILITY_MANIFEST" in asm.system_text
    blocks = {b.name: b for b in (*asm.system_blocks, *asm.turn_blocks, *asm.session_blocks)}
    # P0 完整：身份 / 底线不截断
    assert blocks["core-identity"].content == "IDENTITY_P0" and blocks["core-identity"].truncated is False
    assert "HARD_STOPS_P0" in blocks["core-rules"].content and blocks["core-rules"].truncated is False
    # P1 必须可执行：能力清单 / 本轮指令保留
    assert blocks["capability-manifest"].content == "CAPABILITY_MANIFEST" and blocks["capability-manifest"].truncated is False
    assert blocks["turn-directives"].included
    # P2 按相关性裁剪：记忆被截断；supervisor 保留说明行且末尾仍是合法 JSON
    assert blocks["memory-context"].truncated is True
    sup = blocks["supervisor-snapshot"]
    assert sup.content.startswith("# 当前运行态快照") and sup.truncated is True
    json.loads(sup.content.splitlines()[-1])
    # P3 可延迟：整块放不下时被延迟（标记截断）
    assert blocks["standing-context"].truncated is True
    # manifest 100% 由最终块 / 文本 / 工具派生
    m = asm.manifest
    assert m["system_prefix_sha256"] == hashlib.sha256(asm.system_text.encode()).hexdigest()
    assert m["turn_context_sha256"] == hashlib.sha256(asm.turn_text.encode()).hexdigest()
    assert m["tools_sha256"] == _sha_json([{"type": "function", "function": {"name": "demo"}}])
    by_name = {b["name"]: b for b in m["blocks"]}
    for rb in (*asm.system_blocks, *asm.session_blocks, *asm.turn_blocks):
        mb = by_name[rb.name]
        assert mb["chars"] == len(rb.content) and mb["tokens"] == estimate_text_budget(rb.content)
        assert mb["sha256"] == hashlib.sha256(rb.content.encode()).hexdigest()
        assert mb["truncated"] == rb.truncated and mb["included"] == rb.included
        assert mb["priority"] in (0, 1, 2, 3)


async def test_manifest_refresh_uses_empty_tool_set_and_agent_last_step_records_empty_tools(app, fake_llm):
    asm = ContextAssembler().assemble(TurnContext(
        layout="user_chat", origin="chat", lang="zh", vars=_kw(),
    ))
    refreshed = asm.refresh(tools=[])
    assert refreshed.manifest["tools_sha256"] == hashlib.sha256(b"[]").hexdigest()
    assert refreshed.manifest["tools_count"] == 0

    fake_llm.push("最后一步没有工具")
    result = await app.agent.run_turn("你好", session_id="main", max_steps=1)
    assert result["status"] == "done"
    assert fake_llm.calls and fake_llm.calls[-1].get("tools") in (None, [])
    row = app.db.one("SELECT message_id FROM messages WHERE session_id='main' AND role='user' ORDER BY rowid DESC LIMIT 1")
    meta = json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (row["message_id"],))["meta"] or "{}")
    manifest = meta["context_manifest"]["manifest"]
    assert manifest["tools_sha256"] == hashlib.sha256(b"[]").hexdigest() and manifest["tools_count"] == 0
    sent_system = fake_llm.calls[-1]["messages"][0]["content"]
    assert manifest["system_prefix_sha256"] == hashlib.sha256(sent_system.encode()).hexdigest()


# ---------- 2. D1：入站历史边界 intake_seq 过滤并发兄弟未完成/新消息 ----------

def test_step_rows_filters_sibling_messages_after_intake_boundary(app):
    st = app.session_store
    sid = st.new_session("side", title="入站边界")
    old_u = st.add_message(sid, "user", "旧问题")
    old_a = st.add_message(sid, "assistant", "旧回答", reply_to=old_u)
    boundary = app.db.one("SELECT MAX(session_seq) AS m FROM messages WHERE session_id=?", (sid,))["m"]
    assert isinstance(boundary, int) and boundary > 0
    own = st.add_message(sid, "user", "B 本轮问题")
    sibling_u = st.add_message(sid, "user", "A 并发问题")
    sibling_a = st.add_message(sid, "assistant", "", reply_to=sibling_u,
                              tool_calls=[{"id": "call_sib", "type": "function",
                                           "function": {"name": "exec.run", "arguments": "{}"}}])
    sibling_t = st.add_message(sid, "tool", "A 的工具结果", tool_call_id="call_sib", name="exec.run")
    own_a = st.add_message(sid, "assistant", "B 自己的回复", reply_to=own)
    rows = app.agent.prompt.step_rows(sid, own, intake_seq=boundary, turn_id="turn_b")
    ids = [r["message_id"] for r in rows]
    assert ids == [old_u, old_a, own, own_a]
    assert sibling_u not in ids and sibling_a not in ids and sibling_t not in ids


async def test_agent_passes_intake_seq_to_prompt_history_and_hides_sibling_output(app, fake_llm):
    st = app.session_store
    sid = st.new_session("side", title="并发边界端到端")
    old_u = st.add_message(sid, "user", "旧问题")
    old_a = st.add_message(sid, "assistant", "旧回答", reply_to=old_u)
    boundary = app.db.one("SELECT MAX(session_seq) AS m FROM messages WHERE session_id=?", (sid,))["m"]
    own = st.add_message(sid, "user", "B 本轮问题")
    sib_u = st.add_message(sid, "user", "A 并发问题")
    sib_a = st.add_message(sid, "assistant", "A 还没完成的回复不应该继承", reply_to=sib_u)
    from pam.turn.turn_registry import Busy
    handle = app.agent.turns.claim(sid, "run_boundary_b", intake_seq=boundary)
    assert not isinstance(handle, Busy)
    fake_llm.push("B 的回答")
    await app.agent.run_turn("B 本轮问题", session_id=sid, input_message_id=own, handle=handle)
    sent = json.dumps(fake_llm.calls[-1]["messages"], ensure_ascii=False)
    assert "旧问题" in sent and "B 本轮问题" in sent
    assert "A 并发问题" not in sent and "A 还没完成的回复不应该继承" not in sent


# ---------- 3. W3：先定真实路由模型再压缩；续写累计计费与单次上下文占用分开 ----------

async def test_before_turn_uses_selected_route_model_budget_and_fixed_overhead(app, fake_llm, monkeypatch):
    st = app.session_store
    st.add_message("main", "user", "旧问题", created_at=1000.0)
    st.add_message("main", "assistant", "旧回答", created_at=1001.0)
    with app.db.write() as c:
        c.execute("UPDATE sessions SET settled_turn_seq=MAX(COALESCE(settled_turn_seq,0), 2) WHERE session_id='main'")
    seen_models = []
    seen_budget_models = []
    real_before = app.agent.compaction.before_turn
    real_budget_for = context_budget.budget_for

    async def spy_before(sid, **kw):
        seen_models.append(kw.get("model"))
        return await real_before(sid, **kw)

    def spy_budget_for(cfg, model, learned_tokens=None):
        seen_budget_models.append(model)
        return real_budget_for(cfg, model, learned_tokens)

    monkeypatch.setattr(app.agent.compaction, "before_turn", spy_before)
    monkeypatch.setattr(context_budget, "budget_for", spy_budget_for)
    fake_llm.push("好的")
    res = await app.agent.run_turn("你好", session_id="main", model="route-small-32k")
    assert res["status"] == "done"
    assert seen_models and seen_models[0] == "route-small-32k"
    assert seen_budget_models and seen_budget_models[0] == "route-small-32k"


async def test_cut_continue_billing_usage_and_single_request_context_usage_are_separate(tmp_path, monkeypatch):
    from pam.conf.config import Provider, load_config
    cfg = load_config(tmp_path / "pam")
    cfg.max_retries = 0
    cfg.probe_ttl_s = 0
    cfg.fallback = []
    cfg.providers = [Provider("local-proxy", "http://127.0.0.1:9009/v1", None, ["m"], user=True)]
    llm = LLMClient(cfg)
    res = LLMResult(text="第一行\n第二行半截而没有", finish_reason="stop",
                    usage={"prompt_tokens": 10, "completion_tokens": 5})

    async def fake_once(base, token, mdl, more, tools, jcb, *a, **k):
        await jcb("第二行半截而没有写完。")
        return LLMResult(text="第二行半截而没有写完。", finish_reason="stop",
                         usage={"prompt_tokens": 12, "completion_tokens": 3})

    monkeypatch.setattr(llm, "_once", fake_once)
    monkeypatch.setattr("pam.base.cutoff.looks_cut", lambda t: "mid_line" if "写完" not in t else None)

    async def cb(_t):
        return None

    out = await llm._continue_cut("chat", cfg.providers[0], False, "m", [{"role": "user", "content": "x"}],
                                  None, cb, None, None, None, None, None, res)
    # 计费用量仍是多次请求累计；上下文占用是最后一次实际请求（单次）
    assert out.usage == {"prompt_tokens": 22, "completion_tokens": 8}
    assert out.context_usage == {"prompt_tokens": 12, "completion_tokens": 3}
    rows = [
        {"role": "assistant", "content": "回答", "meta": json.dumps({
            "usage": {**out.usage, "model": "m", "context_prompt_tokens": 12, "context_completion_tokens": 3}})},
        {"role": "user", "content": "后面", "meta": "{}"},
    ]
    usage = context_budget.measure(rows, model="m", fixed_tokens=0)
    assert usage.source == "usage" and usage.usage_tokens == 15
    assert usage.tokens == 15 + usage.trailing_tokens
    assert usage.trailing_tokens >= estimate_budget([{"role": "user", "content": "后面"}])


# ---------- 4. C2：仅剩超限旧摘要且无新消息时自动分段再压缩收口（不重复 flush） ----------

async def test_summary_only_over_cap_auto_recompacts_without_flush(app, monkeypatch):
    st = app.session_store
    sid = st.new_session("side", title="巨型旧摘要")
    old_summary = "旧摘要内容" * 7000  # 约 35K 字，远超摘要硬上限
    summary_mid = st.add_message(sid, "user", "[早前对话摘要]\n" + old_summary,
                                 meta={"hidden": True, "compaction": True}, created_at=1000.0)
    with app.db.write() as c:
        seq = c.execute("SELECT session_seq FROM messages WHERE message_id=?", (summary_mid,)).fetchone()[0]
        c.execute("UPDATE sessions SET summary=?, settled_turn_seq=MAX(COALESCE(settled_turn_seq,0), ?) WHERE session_id=?",
                  (old_summary, seq, sid))
        c.execute("INSERT INTO compactions(compaction_id,session_id,first_message_id,last_message_id,replaced,summary_message_id,"
                  "summary_text,flushed,model,created_at,first_seq,last_seq) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  ("cmp_old", sid, summary_mid, summary_mid, 2, summary_mid, old_summary, 1, "old-model", 900.0, seq, seq))
    flush_calls = []
    real_flush = app.hybrid.flush_memory

    async def spy_flush(text, session_id=None, **kw):
        flush_calls.append(session_id)
        return await real_flush(text, session_id, **kw)

    monkeypatch.setattr(app.hybrid, "flush_memory", spy_flush)
    calls = []
    full = {"goal": ["收口后的目标"], "constraints_preferences": [], "progress": {"done": [], "in_progress": [], "blocked": []},
            "key_decisions": [], "next_steps": [], "critical_context": []}

    class Fake:
        plan_result = kind_call.Plan(None, None, False, 4000)

        async def plan(self, app_, kcfg, *, role, model=None, schema=None, with_input_max=False, auto_expanded=False):
            return self.plan_result

        async def chat(self, llm, cfg, messages, *, role, **kw):
            calls.append(messages)
            return LLMResult(text=json.dumps(full, ensure_ascii=False), model="fake", finish_reason="stop")

    monkeypatch.setattr(cs.kind_call, "plan", Fake().plan)
    monkeypatch.setattr(cs.kind_call, "chat", Fake().chat)
    # 旧摘要仅剩一条、无任何新消息：仍触发专门收口；输入上限较小使其按分段再压缩
    await app.agent.compaction.before_turn(sid, model=app.cfg.model_for("chat"))
    done = [e["payload"] for e in app.bus.since(0, limit=10000) if e["event"] == DELTA_COMPACTION_DONE]
    info = done[-1]
    assert info and info.get("compacted") == 1 and not info.get("failed")
    assert info.get("flushed") is False and info.get("mode") == "summary_recompact"
    assert len(calls) >= 2  # 分段再压缩
    assert flush_calls == []  # 不重复做长期记忆 flush
    cap = await cs.summary_tokens_cap(app)
    final_summary = cs.render_summary(full, "zh")
    assert estimate_text_budget(final_summary) <= cap
    rows = app.db.all("SELECT message_id, content, meta FROM messages WHERE session_id=? AND compacted=0", (sid,))
    assert len(rows) == 1 and rows[0]["message_id"] == summary_mid
    assert rows[0]["content"] == "[早前对话摘要]\n" + final_summary
    assert estimate_text_budget(rows[0]["content"].split("\n", 1)[-1]) <= cap
    assert app.db.one("SELECT summary FROM sessions WHERE session_id=?", (sid,))["summary"] == final_summary
    cs_rows = app.db.all("SELECT compaction_id, summary_text FROM compactions WHERE session_id=?", (sid,))
    assert len(cs_rows) == 1 and cs_rows[0]["compaction_id"] == "cmp_old" and cs_rows[0]["summary_text"] == final_summary


# ---------- 5. glossary：turn_prompt 不再出现内部词「连接器」 ----------

def test_turn_prompt_runtime_context_glossary_term_zeroed():
    src = Path(turn_prompt.__file__).read_text(encoding="utf-8")
    assert "连接器此刻" not in src
    assert "外部服务此刻的连接状态：" in src
