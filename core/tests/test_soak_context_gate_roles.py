# SOAK-FIX-CORE-2 回归：压缩等待时继承 USER 档、32K 小窗口裁剪超大工具调用参数/结果、严格角色服务商线上合并连续同角色。
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from pam.conf.config import Provider, load_config
from pam.model import context_budget, context_fit, model_gate as mg
from pam.model.llm import LLMClient, coalesce_wire_roles
from pam.model.tokens import estimate_budget


def _prov(name="p", concurrency=1, **kw):
    return SimpleNamespace(name=name, concurrency=concurrency, sign=kw.get("sign"), user=kw.get("user", False),
                           base_url=kw.get("base_url", ""))


@pytest.fixture
def fast_gate(monkeypatch):
    vals = {"poll_s": 0.02, "backoff_base_s": 0.02, "max_backoff_s": 0.1, "retry_after_cap_s": 1.0}
    monkeypatch.setattr(mg, "pol", lambda k, d: vals.get(k, d))


@pytest.fixture
def cfg(tmp_path):
    c = load_config(tmp_path)
    c.providers = [Provider("p", "http://10.0.0.5:8000/v1", None, ["*"])]
    c.max_retries = 0
    c.fallback = []
    c.probe_ttl_s = 0
    return c


def _sse_reply(text="好了。"):
    chunk = {"model": "m", "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": "stop"}]}
    return ("data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n").encode()


def _fixed_budget(monkeypatch, window, reserve):
    monkeypatch.setattr(context_budget, "budget_for",
                        lambda *a: SimpleNamespace(window=window, reserve=reserve))


async def _until(pred, timeout=1.0):
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.005)


async def test_compaction_scope_promotes_to_user_and_completes_under_competing_users(fast_gate):
    gate = mg.ModelGate()
    provider = _prov(concurrency=1)
    started: list[str] = []
    gates: dict[str, asyncio.Event] = {}

    def call(tag: str, *, with_prio: bool = False):
        async def go():
            started.append(tag)
            await gates.setdefault(tag, asyncio.Event()).wait()
            return mg.ENTRY.get().prio if with_prio else tag
        return go

    waiting = set()
    blocker = asyncio.create_task(gate.run(provider, call("first"), prio=mg.USER))
    await _until(lambda: started == ["first"])
    comp = asyncio.create_task(
        _compact(gate, provider, call("compact", with_prio=True), waiting))
    await _until(lambda: len(gate.lane(provider).waiting) == 1)
    assert [w[0] for w in gate.lane(provider).waiting] == [mg.IDLE]
    waiting.add("main")
    gate.wake_all()
    await _until(lambda: gate.lane(provider).waiting and gate.lane(provider).waiting[0][0] == mg.USER)
    assert [w[0] for w in gate.lane(provider).waiting] == [mg.USER]

    others = []
    for i in range(4):
        others.append(asyncio.create_task(gate.run(provider, call(f"u{i}"), prio=mg.USER)))
    await _until(lambda: len(gate.lane(provider).waiting) == 5)
    try:
        gates["first"].set()
        await _until(lambda: "compact" in started)
        assert "u0" not in started  # 同一档但压缩保留原排队号，排在后来居上的当面请求之前
        gates["compact"].set()
        assert await asyncio.wait_for(comp, 1) == mg.USER
        assert not any(tag in started for tag in ("u0", "u1", "u2", "u3"))
    finally:
        for tag, ev in gates.items():
            ev.set()
        for task in (blocker, comp, *others):
            if not task.done():
                task.cancel()
        await asyncio.gather(blocker, comp, *others, return_exceptions=True)


async def _compact(gate, provider, call, waiting):
    def waited():
        return "main" in waiting
    with mg.compaction_scope(waited=waited):
        return await gate.run(provider, call)


async def test_small_window_prunes_oversized_tool_call_arguments_and_keeps_normal_tool_calls(cfg, monkeypatch):
    _fixed_budget(monkeypatch, 32768, 4096)
    big_queries = ["记忆搜索" + "汉" * 300 + str(i) for i in range(180)]
    big_args = json.dumps({"queries": big_queries, "top_k": 3}, ensure_ascii=False)
    normal_args = json.dumps({"queries": ["寿司"], "top_k": 3}, ensure_ascii=False)
    big_row = {"role": "assistant", "content": "",
               "tool_calls": [{"id": "call_big", "type": "function",
                               "function": {"name": "memory.search", "arguments": big_args}}]}
    assert context_fit.size([big_row]) > 30000
    messages = [
        {"role": "system", "content": "系统提示"},
        {"role": "user", "content": "查一下记忆"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"id": "call_norm", "type": "function",
                         "function": {"name": "memory.search", "arguments": normal_args}}]},
        {"role": "tool", "tool_call_id": "call_norm", "name": "memory.search", "content": "普通工具结果"},
        big_row,
        {"role": "tool", "tool_call_id": "call_big", "name": "memory.search", "content": "超大参数的工具结果"},
    ]
    snapshot = json.dumps(messages, ensure_ascii=False)
    bodies: list[dict] = []
    llm = LLMClient(cfg, transport=httpx.MockTransport(
        lambda req: bodies.append(json.loads(req.content)) or httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=_sse_reply())))
    try:
        await llm.chat(messages, role="chat", model="soak-local-32k")
    finally:
        await llm.aclose()

    assert json.dumps(messages, ensure_ascii=False) == snapshot  # 只改请求副本，不动原消息
    assert len(bodies) == 1
    sent = bodies[0]
    wire = sent["messages"]
    calls = {}
    for m in wire:
        if m.get("role") == "assistant":
            for call in m.get("tool_calls") or []:
                calls[call["id"]] = call
    assert calls["call_norm"]["function"]["arguments"] == normal_args
    assert calls["call_norm"]["function"]["name"] == "memory.search"
    big_call = calls["call_big"]
    assert big_call["type"] == "function" and big_call["function"]["name"] == "memory.search"
    assert isinstance(big_call["function"]["arguments"], str)
    placeholder = json.loads(big_call["function"]["arguments"])
    assert placeholder["_truncated"] is True and placeholder["_orig_chars"] == len(big_args)
    assert isinstance(placeholder["preview"], str)
    tool_contents = {m["tool_call_id"]: m["content"] for m in wire if m.get("role") == "tool"}
    assert tool_contents == {"call_norm": "普通工具结果", "call_big": "超大参数的工具结果"}
    fields = {k: v for k, v in sent.items() if k not in ("messages", "tools")}
    assert estimate_budget(wire, sent.get("tools"), request_fields=fields) <= 32768 - 4096


async def test_strict_provider_wire_coalesces_users_and_plain_assistants_without_breaking_tools(cfg, monkeypatch):
    def messages():
        return [
            {"role": "system", "content": "系统"},
            {"role": "user", "content": "补充指示"},
            {"role": "user", "content": "当前问题"},
            {"role": "assistant", "content": "",
             "tool_calls": [{"id": "old", "type": "function",
                             "function": {"name": "memory.search", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "old", "content": "旧结果" * 1200},
            {"role": "assistant", "content": "",
             "tool_calls": [{"id": "c1", "type": "function",
                             "function": {"name": "date", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "ok"},
            {"role": "assistant", "content": "第一段"},
            {"role": "assistant", "content": "第二段"},
        ]

    _fixed_budget(monkeypatch, 2000, 100)

    def send(strict: bool):
        bodies: list[dict] = []
        llm = LLMClient(cfg, transport=httpx.MockTransport(
            lambda req: bodies.append(json.loads(req.content)) or httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content=_sse_reply())))
        if strict:
            monkeypatch.setattr(llm.sources, "chat_provider_caps",
                                lambda model, **kw: {"supports_system": True, "supports_consecutive_user": False},
                                raising=False)
        return llm, bodies

    async def run(strict: bool):
        llm, bodies = send(strict)
        try:
            await llm.chat(messages(), role="chat", model="Qwen3-32B")
        finally:
            await llm.aclose()
        assert len(bodies) == 1
        return bodies[0]["messages"]

    strict_wire = await run(True)
    strict_roles = [m["role"] for m in strict_wire]
    assert strict_roles == ["system", "user", "assistant", "tool", "assistant"]
    assert not any(a["role"] == b["role"] == "user" for a, b in zip(strict_wire, strict_wire[1:]))
    assert not any(a["role"] == b["role"] == "assistant"
                   and not a.get("tool_calls") and not b.get("tool_calls")
                   for a, b in zip(strict_wire, strict_wire[1:]))
    merged_user = next(m for m in strict_wire if m["role"] == "user")["content"]
    assert "[上下文]" in merged_user and "补充指示" in merged_user and "当前问题" in merged_user
    called = next(m for m in strict_wire if m.get("tool_calls"))["tool_calls"][0]["id"]
    tool_ids = [m["tool_call_id"] for m in strict_wire if m["role"] == "tool"]
    assert [called] == tool_ids == ["c1"]  # 工具调用 → 结果配对原样保留

    default_wire = await run(False)
    assert [m["role"] for m in default_wire] == [
        "system", "user", "user", "user", "assistant", "tool", "assistant", "assistant"]
    assert len(default_wire) == 8  # 非严格来源保持原结构（旧工具组按原 fit 删掉，但相邻同角色不合）

    # 多段 content 合并：图片和两段文字都保留，不丢图也不把 list 退化成字符串
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    merged = coalesce_wire_roles([
        {"role": "user", "content": "文字一"},
        {"role": "user", "content": [{"type": "text", "text": "文字二"}, image]},
    ])
    assert len(merged) == 1 and isinstance(merged[0]["content"], list)
    blob = json.dumps(merged, ensure_ascii=False)
    assert "文字一" in blob and "文字二" in blob and "image_url" in blob
    # 带 tool_calls 的 assistant 绝不与后面的 assistant 合并
    with_calls = [{"role": "assistant", "content": "", "tool_calls": [{"id": "x", "type": "function",
                                                                       "function": {"name": "t", "arguments": "{}"}}]},
                  {"role": "assistant", "content": "接话"}]
    assert len(coalesce_wire_roles(with_calls)) == 2


async def test_strict_provider_agent_folds_step_budget_note_into_user(app, fake_llm, monkeypatch):
    monkeypatch.setattr(app.model_sources, "chat_provider_caps",
                        lambda model: {"supports_system": True, "supports_consecutive_user": False})
    # max_steps=2 时 step 0 就会带步数预算说明；fold_turn_context 生效时它必须并进当前 user，不能多出一条 user。
    fake_llm.push("好的。")
    await app.agent.run_turn("用户问好", session_id="main", max_steps=2)
    sent = fake_llm.calls[0]["messages"]
    assert [m["role"] for m in sent] == ["system", "user"]
    content = sent[-1]["content"]
    assert "用户问好" in content and "[步数]" in content
    assert "<turn-context>" in content


def test_prune_tool_results_clips_oversized_arguments_and_results_without_mutating_originals():
    rows = [
        {"message_id": "a", "role": "assistant", "content": "",
         "tool_calls": json.dumps([{"id": "c1", "type": "function",
                                    "function": {"name": "exec", "arguments": "x" * 100000}}])},
        {"message_id": "t", "role": "tool", "tool_call_id": "c1", "content": "结果" * 20000},
        {"message_id": "n", "role": "assistant", "content": "",
         "tool_calls": json.dumps([{"id": "c2", "type": "function",
                                    "function": {"name": "date", "arguments": "{}"}}])},
    ]
    snapshot = json.dumps(rows, ensure_ascii=False)
    out, pruned = context_fit.prune_tool_results(rows, 32768)
    assert json.dumps(rows, ensure_ascii=False) == snapshot
    assert pruned == 2 and out[2] is rows[2]
    calls = json.loads(out[0]["tool_calls"])
    assert calls[0]["id"] == "c1" and calls[0]["type"] == "function" and calls[0]["function"]["name"] == "exec"
    placeholder = json.loads(calls[0]["function"]["arguments"])
    assert placeholder["_truncated"] is True and placeholder["_orig_chars"] == 100000
    assert out[1]["tool_call_id"] == "c1" and "省略" in out[1]["content"]
    assert context_fit._row_tokens(out[0]) <= context_fit.tool_result_limit(32768)
    assert context_fit._row_tokens(out[1]) <= context_fit.tool_result_limit(32768)


async def test_context_inspect_main_keeps_block_text_while_side_session_runs(app, fake_llm):
    from pam.entry.rpc import Rpc

    r = Rpc(app, background=lambda c: None)
    app.ws.write("SOUL.md", "# SOUL\n- SOAK_SIDE_ISOLATION_MARKER\n")
    fake_llm.push("主会话回答")
    await app.agent.run_turn("主会话问题", session_id="main")
    main_mid, main_asm = app.agent.prompt.get_last_assembly("main")
    assert main_mid and main_asm is not None
    before = await r.call("context.inspect", {"session_id": "main", "include_text": True}, None)
    assert before["message_id"] == main_mid and before["redaction_note"] is None
    main_blocks = {b["name"]: b["text_redacted"] for b in before["blocks"]}
    assert any("SOAK_SIDE_ISOLATION_MARKER" in (t or "") for t in main_blocks.values())

    sid_side = app.session_store.new_session("side", title="旁聊")
    fake_llm.push("旁聊回答")
    await app.agent.run_turn("旁聊问题", session_id=sid_side)
    side_mid, side_asm = app.agent.prompt.get_last_assembly(sid_side)
    assert side_mid and side_asm is not None and side_asm is not main_asm
    assert app.agent.prompt.get_last_assembly("main") == (main_mid, main_asm)

    after = await r.call("context.inspect", {"session_id": "main", "include_text": True}, None)
    assert after["message_id"] == before["message_id"]
    assert after["redaction_note"] is None
    assert {b["name"]: b["text_redacted"] for b in after["blocks"]} == main_blocks

    side = await r.call("context.inspect", {"session_id": sid_side, "include_text": True}, None)
    assert side["message_id"] == side_mid and side["redaction_note"] is None
    assert side["manifest"] != before["manifest"]


def test_choose_cut_does_not_stall_on_summary_only_prefix(app):
    """[summary_0, fresh_user, fresh_asst] with fresh turn <= keep_recent must not stall on cut=1 (summary only)."""
    from pam.model.context_budget import ContextBudget

    comp = app.agent.compaction
    rows = [
        {"message_id": "m_sum", "role": "user", "content": "先前摘要", "meta": '{"compaction": true}'},
        {"message_id": "m_u1", "role": "user", "content": "新的一轮用户输入", "meta": "{}"},
        {"message_id": "m_a1", "role": "assistant", "content": "新的一轮回复", "meta": "{}"},
    ]
    budget = ContextBudget(window=16384, reserve=2048, trigger=13107, hard=14336, input_max=14336, keep_recent=2293)
    # Overflow force=True with current turn outside settled rows -> must compact all 3 rows, not cut=1 (summary only)
    cut_force = comp._choose_cut(rows, force=True, turn_input_id="m_in_flight", budget=budget)
    assert cut_force == len(rows)
    # before_turn force=False with current turn outside settled rows -> must also advance past summary-only cut
    cut_before = comp._choose_cut(rows, force=False, turn_input_id="m_in_flight", budget=budget)
    assert cut_before == len(rows)


@pytest.mark.asyncio
async def test_overflow_retry_unwraps_paid_fallback_too_long():
    """paid_fallback_needs_ok wrapping inner=too_long must trigger overflow compaction before asking user to pay."""
    from pam.model.llm import LLMError
    from pam.turn.overflow_retry import call_with_overflow_retry, is_context_overflow

    inner = LLMError("input about 15600 tokens / window 16384 / reserve 2048: too long", kind="too_long")
    wrapped = LLMError("主力不可用，是否改用付费来源", kind="paid_fallback_needs_ok")
    wrapped.inner = inner
    assert is_context_overflow(wrapped) is True

    calls = {"step": 0, "compact": 0}

    async def step_call():
        calls["step"] += 1
        if calls["step"] == 1:
            raise wrapped
        return "free-local-recovered"

    async def compact():
        calls["compact"] += 1
        return True

    res = await call_with_overflow_retry(step_call, compact, state={})
    assert res == "free-local-recovered"
    assert calls == {"step": 2, "compact": 1}


@pytest.mark.asyncio
async def test_db_maint_checkpoint_busy_does_not_raise(app, monkeypatch):
    """PRAGMA wal_checkpoint(PASSIVE) returning busy=1 is normal concurrent WAL behavior, not a loop crash."""
    from pam.store import db_maint

    monkeypatch.setattr(db_maint.retention, "checkpoint", lambda path, idle: [1, 10, 5])
    await db_maint.checkpoint(app)


def test_choose_cut_force_overflow_compacts_all_settled_rows(app):
    """Emergency force=True overflow with multi-turn settled history must compact all settled rows (symmetric with idx)."""
    from pam.model.context_budget import ContextBudget

    comp = app.agent.compaction
    rows = [
        {"message_id": "m_u1", "role": "user", "content": "第一轮" * 200, "meta": "{}"},
        {"message_id": "m_a1", "role": "assistant", "content": "答复一", "meta": "{}"},
        {"message_id": "m_u2", "role": "user", "content": "第二轮" * 200, "meta": "{}"},
        {"message_id": "m_a2", "role": "assistant", "content": "答复二", "meta": "{}"},
    ]
    budget = ContextBudget(window=16384, reserve=2048, trigger=13107, hard=14336, input_max=14336, keep_recent=2293)
    assert comp._choose_cut(rows, force=True, turn_input_id="m_in_flight", budget=budget) == len(rows)
