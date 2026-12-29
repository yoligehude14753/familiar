# v0.6.4.2 W3：压缩 / 上下文 / 本地窗口 / LLM 协议根治回归。
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from pam.conf.config import Provider, load_config
from pam.model import context_budget, context_fit, model_profile
from pam.model.llm import LLMClient, LLMError, LLMResult, StreamAccumulator, NullSources
from pam.model.tokens import BUDGET_CJK_TOKENS_PER_CHAR, estimate_budget, estimate_rows_budget, estimate_text_budget
from pam.store.events import DELTA_COMPACTION_DONE, DELTA_TURN_DONE
from pam.turn import turn_compaction
from pam.turn.compaction_summary import MAX_SUMMARY_TOKENS
from pam.turn.context_assembler import ContextAssembler, TurnContext, window_budget_plan
from pam.turn.turn_prompt import tag_turn_context


def _sse(payload: dict) -> bytes:
    return ("data: " + json.dumps(payload, ensure_ascii=False) + "\n\ndata: [DONE]\n\n").encode()


def _cfg(tmp_path, model: str = "m-local", base_url: str = "http://127.0.0.1:9009/v1", **provider_kw):
    cfg = load_config(tmp_path / "pam")
    cfg.max_retries = 0
    cfg.probe_ttl_s = 0
    cfg.fallback = []
    cfg.providers = [Provider("local-proxy", base_url, None, [model], user=True, **provider_kw)]
    return cfg


# ---------- 1. 32K 假上限 / 只降不升 / finish_reason=length ----------

def test_unknown_local_proxy_no_longer_clamped_to_32k_and_family_windows_work(tmp_path):
    cfg = _cfg(tmp_path, "deepseek-v4.1-flash")
    assert model_profile.context_window(cfg, "deepseek-v4.1-flash") == 131072
    unknown = Provider("local-unknown", "http://127.0.0.1:9009/v1", None, ["unknown-local-model"], user=True)
    cfg.providers = [unknown]
    assert model_profile.context_window(cfg, "unknown-local-model") == model_profile.tier_window(cfg) != model_profile.LOCAL_UNKNOWN_WINDOW
    unknown.engine_ctx = 32768
    assert model_profile.context_window(cfg, "unknown-local-model") == 32768
    # 别名上游真实模型名也按家族窗口
    alias = "src:abc"
    prov = Provider("user:abc", "http://127.0.0.1:9009/v1", None, [alias], upstream={alias: "deepseek-chat"}, user=True)
    cfg.providers = [prov]
    assert model_profile.context_window(cfg, alias) == 131072


async def test_success_prompt_tokens_learns_window_upward(tmp_path):
    cfg = _cfg(tmp_path, "m-local", engine_ctx=32768)
    llm = LLMClient(cfg, transport=httpx.MockTransport(
        lambda req: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse(
            {"model": "m-local", "choices": [{"index": 0, "delta": {"content": "好"}, "finish_reason": "stop"}],
             "usage": {"prompt_tokens": 67715, "completion_tokens": 5}}))))
    try:
        r = await llm.chat([{"role": "user", "content": "hi"}], role="chat", model="m-local")
        assert r.text == "好"
        assert llm.learned_ctx("m-local") >= 67715
        assert model_profile.context_window(cfg, "m-local", llm.learned_ctx("m-local")) >= 67715
    finally:
        await llm.aclose()


async def test_normal_length_truncation_is_not_context_and_never_learns_down(tmp_path):
    cfg = _cfg(tmp_path, "m-local", engine_ctx=131072)
    llm = LLMClient(cfg, transport=httpx.MockTransport(
        lambda req: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse(
            {"model": "m-local", "choices": [{"index": 0, "delta": {"content": "一半"}, "finish_reason": "length"}],
             "usage": {"prompt_tokens": 60000, "completion_tokens": 1200}}))))
    try:
        assert llm.remember_ctx("local-proxy", "m-local", 90000) == 90000
        r = await llm.chat([{"role": "user", "content": "hi"}], role="chat", model="m-local")
        assert r.finish_reason == "length" and r.text == "一半"
        assert llm.learned_ctx("m-local") == 90000  # 不能被 max_tokens 截断压小
    finally:
        await llm.aclose()


# ---------- 2. 系统块保护 / runtime 去重 / supervisor 标题 / 预算 / participant ----------

def test_system_small_core_blocks_are_protected_and_budget_constants_consistent(tmp_path, app, monkeypatch):
    assert BUDGET_CJK_TOKENS_PER_CHAR < 1.0
    assert context_fit.TRIGGER_HEADROOM_RATIO == context_budget.DEFAULT_TRIGGER_HEADROOM_RATIO
    assert context_fit.SUMMARY_RESERVE_RATIO == context_budget.DEFAULT_SUMMARY_RESERVE_RATIO
    plan = window_budget_plan(32768)
    p = context_fit.small_window_profile(32768)
    for key in ("window", "reserve", "hard", "trigger", "keep_recent", "summary_reserve", "fixed_cap", "system_budget", "tools_budget"):
        assert plan[key] == p[key]
    cfg = _cfg(tmp_path, "m-local")
    b = context_budget.budget_for(cfg, "m-local")
    assert b.reserve == 16384 and b.keep_recent == 20000  # context.toml 绝对值生效
    small = window_budget_plan(4096)
    assert small["tools_budget"] >= 0 and small["system_budget"] + small["tools_budget"] <= small["fixed_cap"]

    monkeypatch.setattr(model_profile, "context_window", lambda cfg_, model, learned=None: 32768)
    app.ws.write("SOUL.md", "# SOUL\n" + "很长的人设内容 " * 5000)
    system, turn = app.agent.prompt.build_prompt("main", "你好", None)
    asm = app.agent.prompt.last_assembly
    blocks = {b.name: b for b in asm.system_blocks}
    assert "你是谁" in blocks["core-identity"].content and blocks["core-identity"].truncated is False
    assert blocks["capability-manifest"].truncated is False and blocks["capability-manifest"].content.strip()
    assert "# 底线" in blocks["core-rules"].content and "# 格式" in blocks["core-rules"].content
    assert blocks["standing-context"].truncated is True
    assert estimate_text_budget(system) <= window_budget_plan(32768)["system_budget"]


def test_runtime_context_not_duplicated_and_supervisor_header_preserved(app, monkeypatch):
    from pam.model import model_profile as mp

    monkeypatch.setattr(mp, "context_window", lambda cfg, model, learned=None: 32768)
    monkeypatch.setattr(app.agent.prompt, "_runtime_live_text", lambda app_: "- UNIQUE_RUNTIME_LIVE_9f3")
    monkeypatch.setattr("pam.runtime.capabilities.render_supervisor",
                        lambda *a, **k: json.dumps({"schema": "capability-manifest/v2", "pad": "x" * 30000}))
    system, turn = app.agent.prompt.build_prompt("main", "你好", None)
    asm = app.agent.prompt.last_assembly
    assert turn.count("UNIQUE_RUNTIME_LIVE_9f3") == 1
    assert "# 当前运行态快照" in turn and "先复用同一目标的在途任务" in turn
    by_name = {b.name: b for b in asm.turn_blocks}
    assert "UNIQUE_RUNTIME_LIVE_9f3" in by_name["runtime-context"].content
    assert by_name["supervisor-snapshot"].content.startswith("# 当前运行态快照")
    assert "UNIQUE_RUNTIME_LIVE_9f3" not in by_name["work-context"].content
    # manifest 的块内容 / tokens / sha / truncated 与最终文本同源
    assert asm.manifest["system_prefix_sha256"] == hashlib.sha256(system.encode()).hexdigest()
    assert asm.manifest["turn_context_sha256"] == hashlib.sha256(turn.encode()).hexdigest()
    manifest_turn = {b["name"]: b for b in asm.manifest["blocks"] if b["scope"] in ("turn", "session")}
    for rb in asm.turn_blocks:
        mb = manifest_turn[rb.name]
        assert mb["chars"] == len(rb.content) and mb["tokens"] == estimate_text_budget(rb.content)
        assert mb["sha256"] == hashlib.sha256(rb.content.encode()).hexdigest()
        assert mb["truncated"] == rb.truncated
        if rb.included:
            assert rb.content in turn
    assert by_name["supervisor-snapshot"].content.split("\n\n")[-1] in turn


@pytest.mark.parametrize("usage", [
    {"completion_tokens": 12},
    {"prompt_tokens": 0, "completion_tokens": 12},
    {"context_completion_tokens": 12, "prompt_tokens": 9000, "completion_tokens": 500},
    {"context": {"prompt_tokens": 0, "completion_tokens": 12}},
    {"last_completion_tokens": 12},
    {"single_prompt_tokens": 0, "single_completion_tokens": 12},
    {"request_completion_tokens": 12},
])
def test_output_only_usage_estimates_entire_context(usage):
    rows = [
        {"role": "user", "content": "x" * 80_000},
        {"role": "assistant", "content": "收到", "meta": json.dumps({"usage": usage})},
    ]
    measured = context_budget.measure(rows, fixed_tokens=1200)
    assert measured.tokens == 1200 + estimate_rows_budget(rows)
    assert measured.source == "estimate" and measured.usage_tokens == 0


def test_measure_usage_anchor_adds_fixed_overhead_growth():
    rows = [
        {"role": "user", "content": "问题", "meta": "{}"},
        {"role": "assistant", "content": "回答", "meta": json.dumps(
            {"usage": {"prompt_tokens": 1000, "completion_tokens": 100, "model": "m", "fixed_tokens": 200}})},
        {"role": "user", "content": "后面", "meta": "{}"},
    ]
    usage = context_budget.measure(rows, model="m", fixed_tokens=350)
    assert usage.source == "usage" and usage.usage_tokens == 1100
    assert usage.tokens == 1100 + usage.trailing_tokens
    assert usage.trailing_tokens >= 150 + estimate_budget([{"role": "user", "content": "后面"}])


async def test_participant_prompt_passes_full_template_vars_and_no_duplicate_render(app, monkeypatch):
    from pam.guard import safety
    from pam.turn import turn_prompt
    from pam import prompts

    monkeypatch.setattr(safety, "crisis_line", lambda lang="zh": "CRISIS_TEST_LINE")
    system, turn = app.agent.prompt.build_prompt("main", "你好", None, origin="participant")
    assert "{{" not in system and "{{" not in turn
    assert "CRISIS_TEST_LINE" in system
    assert "最多 4 个" in system or "最多" in system
    assert "先用一句话说清你接下了什么" in system

    calls = []
    real_rendered = prompts.rendered

    def rendered(layout, kw, skip=None, *, context=False):
        calls.append((layout, context))
        return real_rendered(layout, kw, skip, context=context)

    def forbidden(*a, **k):
        raise AssertionError("build_prompt 不应再重复调用 prompts.context")

    monkeypatch.setattr(turn_prompt.prompts, "rendered", rendered)
    monkeypatch.setattr(turn_prompt.prompts, "context", forbidden)
    app.agent.prompt.build_prompt("main", "你好", None)
    assert len(calls) == 2 and {c[1] for c in calls} == {False, True}


# ---------- 3. 压缩摘要收口 / 失败熔断 / DONE 必发 / 卡顿 / agent 兜底 ----------

async def test_compaction_summary_recomputes_segment_budget_and_caps_snowball(app, monkeypatch):
    from pam.model import kind_call
    from pam.turn import compaction_summary as cs
    from pam.turn.turn_compaction import Compactor

    full = {"goal": ["目标"], "constraints_preferences": [], "progress": {"done": [], "in_progress": [], "blocked": []},
            "key_decisions": [], "next_steps": [], "critical_context": []}
    calls = []

    class Fake:
        plan_result = kind_call.Plan(None, None, False, 100000)

        async def plan(self, app_, kcfg, *, role, model=None, schema=None, with_input_max=False, auto_expanded=False):
            return self.plan_result

        async def chat(self, llm, cfg, messages, *, role, **kw):
            calls.append(messages)
            return LLMResult(text=json.dumps(full, ensure_ascii=False), model="fake", finish_reason="stop")

    monkeypatch.setattr(cs.kind_call, "plan", Fake().plan)
    monkeypatch.setattr(cs.kind_call, "chat", Fake().chat)
    old_big = "旧摘要" * 6000  # 约 18K token，超过硬上限
    assert estimate_text_budget(old_big) > MAX_SUMMARY_TOKENS
    summary = await cs.summarize(app, ["[用户]: 新消息"], old_big, lang="zh")
    assert estimate_text_budget(summary) <= MAX_SUMMARY_TOKENS
    assert len(calls) >= 3  # 旧摘要先分块再压缩收口，再合并新消息
    assert "旧摘要" not in calls[-1][0]["content"]  # 合并新消息那次的系统提示里是收口后的短摘要

    # 动态预算：previous_summary 越长，可用条目预算越小，且按更新后的摘要重算
    seen_prev = []
    b1 = await cs._segment_budget(app, None)
    b2 = await cs._segment_budget(app, "很长" * 2000)
    assert b2 < b1

    async def tiny_budget(app_, previous_summary):
        seen_prev.append(previous_summary)
        return 30

    monkeypatch.setattr(cs, "_segment_budget", tiny_budget)
    items = [f"[用户]: 第{i}条 " + "内容" * 15 for i in range(3)]
    await cs.summarize(app, items, None, lang="zh")
    assert len(seen_prev) == 3 and seen_prev[0] is None and seen_prev[1] is not None and seen_prev[2] is not None


async def test_compaction_done_always_emitted_when_commit_raises(app, fake_llm, monkeypatch):
    st = app.session_store
    for i in range(6):
        st.add_message("main", "user", f"问题{i} " + "q" * 120, created_at=1000.0 + 2 * i)
        st.add_message("main", "assistant", "答" * 120, created_at=1001.0 + 2 * i)
    with app.db.write() as c:
        c.execute("UPDATE sessions SET settled_turn_seq=MAX(COALESCE(settled_turn_seq,0), 12) WHERE session_id='main'")

    class Summary:
        def respond(self, m, role, t):
            if role == "compaction":
                return json.dumps({"goal": ["x"], "constraints_preferences": [],
                                   "progress": {"done": [], "in_progress": [], "blocked": []},
                                   "key_decisions": [], "next_steps": [], "critical_context": []}, ensure_ascii=False)
            return "ok"
    fake_llm.responder = Summary().respond
    comp = app.agent.compaction
    comp._fixed.clear()
    budget = context_budget.ContextBudget(window=32768, reserve=4096, trigger=100, hard=200, input_max=1000, keep_recent=200)
    import pam.model.context_budget as cb
    real_budget = cb.budget_for
    cb.budget_for = lambda cfg, model, learned_tokens=None: budget
    try:
        def fail_commit(sid, old, old_ids, old_digest, summary, summary_model, compaction_id, summary_at,
                        first_seq, last_seq, flushed, not_done):
            raise RuntimeError("commit failed")
        monkeypatch.setattr(comp, "_commit_summary", fail_commit)
        events = []
        app.bus.observe(lambda ev: events.append(ev) if ev.get("event") in (DELTA_COMPACTION_DONE, "delta.compaction_started") else None)
        result = await comp.run("main", True, False, trigger="manual")
        assert result and result.get("failed")
        kinds = [e["event"] for e in events]
        assert "delta.compaction_started" in kinds and kinds.count(DELTA_COMPACTION_DONE) == 1
    finally:
        cb.budget_for = real_budget


async def test_compaction_range_digest_does_not_block_event_loop(app, fake_llm, monkeypatch):
    st = app.session_store
    for i in range(4):
        st.add_message("main", "user", f"q{i} " + "q" * 80, created_at=1000.0 + 2 * i)
        st.add_message("main", "assistant", "a" * 80, created_at=1001.0 + 2 * i)
    with app.db.write() as c:
        c.execute("UPDATE sessions SET settled_turn_seq=MAX(COALESCE(settled_turn_seq,0), 8) WHERE session_id='main'")
    fake_llm.responder = lambda m, r, t: json.dumps(
        {"goal": ["x"], "constraints_preferences": [], "progress": {"done": [], "in_progress": [], "blocked": []},
         "key_decisions": [], "next_steps": [], "critical_context": []}, ensure_ascii=False) if r == "compaction" else "ok"
    import pam.model.context_budget as cb
    budget = context_budget.ContextBudget(window=32768, reserve=4096, trigger=1, hard=32768, input_max=1000, keep_recent=50)
    real_budget = cb.budget_for
    cb.budget_for = lambda cfg, model, learned_tokens=None: budget
    real_digest = turn_compaction._range_digest

    def slow_digest(rows):
        time.sleep(0.15)
        return real_digest(rows)

    monkeypatch.setattr(turn_compaction, "_range_digest", slow_digest)
    gaps = []
    stop = False

    async def ticker():
        last = time.monotonic()
        while not stop:
            await asyncio.sleep(0.01)
            now = time.monotonic()
            gaps.append(now - last)
            last = now
    t = asyncio.create_task(ticker())
    try:
        result = await app.agent.compaction.run("main", True, False, trigger="manual")
        stop = True
        await asyncio.sleep(0.02)
    finally:
        cb.budget_for = real_budget
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
    assert result and result.get("compacted")
    # _range_digest 同步 sleep 0.15 * 几次；若在事件循环里会看到 >=0.15 的卡顿
    assert max(gaps) < 0.12


async def test_compaction_failure_backoff_and_circuit_breaker(app, fake_llm, monkeypatch):
    st = app.session_store
    for i in range(6):
        st.add_message("main", "user", f"q{i} " + "q" * 100, created_at=1000.0 + 2 * i)
        st.add_message("main", "assistant", "a" * 100, created_at=1001.0 + 2 * i)
    with app.db.write() as c:
        c.execute("UPDATE sessions SET settled_turn_seq=MAX(COALESCE(settled_turn_seq,0), 12) WHERE session_id='main'")
    comp = app.agent.compaction
    comp._fixed.clear()
    budget = context_budget.ContextBudget(window=32768, reserve=4096, trigger=1, hard=32768, input_max=1000, keep_recent=50)
    import pam.model.context_budget as cb
    real_budget = cb.budget_for
    cb.budget_for = lambda cfg, model, learned_tokens=None: budget
    monkeypatch.setattr(turn_compaction, "FAILURE_BACKOFF_BASE_S", 30.0)
    monkeypatch.setattr(turn_compaction, "FAILURE_CIRCUIT_OPEN_S", 300.0)

    fake_llm.responder = lambda m, r, t: (_ for _ in ()).throw(LLMError("boom"))
    try:
        for _ in range(3):
            r = await comp.run("main", True, False, trigger="manual")
            assert r and r.get("failed")
            comp._failures["main"]["until"] = 0.0  # 让下一次能进来累加连败
        assert comp._failures["main"]["count"] == 3
        comp._failures["main"]["until"] = time.monotonic() + 300
        assert await comp.run("main", False, False, trigger="manual") is None  # 熔断窗口内不再调用模型
        assert comp._backoff_active("main")
    finally:
        cb.budget_for = real_budget


async def test_preview_fixed_overhead_reuses_cache(app, monkeypatch):
    calls = []
    real = app.agent.prompt.build_prompt

    def spy(sid, query, goal_id, extra="", layout=None, origin="chat", venue_facts=None, pending=None,
            turn_ref=None, preview=False, fold_turn_context=None, model=None):
        calls.append(1)
        return real(sid, query, goal_id, extra=extra, layout=layout, origin=origin, venue_facts=venue_facts,
                    pending=pending, turn_ref=turn_ref, preview=preview, fold_turn_context=fold_turn_context, model=model)

    monkeypatch.setattr(app.agent.prompt, "build_prompt", spy)
    app.agent.preview_fixed_overhead("main")
    app.agent.preview_fixed_overhead("main")
    assert len(calls) == 1


async def test_agent_emits_turn_done_and_releases_slot_on_uncaught_start_error(app, monkeypatch):
    import sqlite3
    real_start = app.agent._start_turn

    async def boom(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(app.agent, "_start_turn", boom)
    q = app.bus.subscribe()
    with pytest.raises(sqlite3.OperationalError):
        await app.agent.run_turn("你好", session_id="main")
    dones = []
    while not q.empty():
        ev = q.get_nowait()
        if ev["event"] == DELTA_TURN_DONE and ev["payload"].get("session_id") == "main":
            dones.append(ev["payload"])
    assert dones and dones[-1]["status"] == "error"
    assert not app.agent.busy("main")


async def test_agent_settle_exception_still_emits_turn_done(app, fake_llm, monkeypatch):
    import sqlite3
    fake_llm.push("好的")
    real_settle = app.agent._settle_turn

    def boom(turn):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(app.agent, "_settle_turn", boom)
    q = app.bus.subscribe()
    with pytest.raises(sqlite3.OperationalError):
        await app.agent.run_turn("你好", session_id="main")
    dones = []
    while not q.empty():
        ev = q.get_nowait()
        if ev["event"] == DELTA_TURN_DONE and ev["payload"].get("session_id") == "main":
            dones.append(ev["payload"])
    assert len(dones) == 1 and dones[0]["status"] == "error"
    assert not app.agent.busy("main")


async def test_turn_stream_keeps_failed_writer_until_drain():
    from pam.turn.turn_stream import StreamEvents

    calls = []
    failed = asyncio.Event()

    async def write(kind, payload):
        calls.append((kind, payload))
        if kind == "a":
            failed.set()
            raise RuntimeError("broken")

    events = StreamEvents(SimpleNamespace(emit=write))
    events.emit("a", {"n": 1})
    await failed.wait()
    events.emit("b", {"n": 2})
    with pytest.raises(RuntimeError, match="broken"):
        await events.drain()
    assert calls == [("a", {"n": 1})]
    assert list(events.pending) == [("a", {"n": 1}), ("b", {"n": 2})]


# ---------- 4. LLM 协议与热路径 ----------

async def test_supports_system_source_cap_folds_and_caps_cache_invalidates(tmp_path):
    cfg = _cfg(tmp_path, "m-local")

    class Sources(NullSources):
        def __init__(self):
            super().__init__()
            self.calls = 0
            self.gen = "g1"

        def generation(self):
            return self.gen

        def chat_provider_caps(self, model):
            self.calls += 1
            return {"supports_system": False, "supports_consecutive_user": True}

    src = Sources()
    bodies = []
    llm = LLMClient(cfg, sources=src, transport=httpx.MockTransport(
        lambda req: bodies.append(json.loads(req.content)) or httpx.Response(
            200, headers={"content-type": "text/event-stream"},
            content=_sse({"model": "m-local", "choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": "stop"}]}))))
    try:
        await llm.chat([{"role": "system", "content": "规则"}, {"role": "user", "content": "hi"}], role="chat", model="m-local")
        sent = bodies[-1]["messages"]
        assert [m["role"] for m in sent] == ["user"] and "规则" in sent[0]["content"]
        assert src.calls == 1
        await llm.chat([{"role": "system", "content": "规则"}, {"role": "user", "content": "hi"}], role="chat", model="m-local")
        assert src.calls == 1  # 同一代次内复用缓存
        src.gen = "g2"
        await llm.chat([{"role": "system", "content": "规则"}, {"role": "user", "content": "hi"}], role="chat", model="m-local")
        assert src.calls == 2  # 配置代次变化后失效
    finally:
        await llm.aclose()


def test_accumulator_same_index_interleaved_routes_by_call_id():
    def ch(tc):
        return {"choices": [{"index": 0, "delta": {"tool_calls": [tc]}, "finish_reason": None}]}

    acc = StreamAccumulator()
    acc.feed(ch({"index": 0, "id": "a", "function": {"name": "f", "arguments": '{"x":'}}))
    acc.feed(ch({"index": 0, "id": "b", "function": {"name": "g", "arguments": '{"y": "z"}'}}))
    acc.feed(ch({"index": 0, "id": "a", "function": {"arguments": " 1}"}}))
    acc.feed(ch({"index": 0, "id": "b", "function": {"arguments": ""}}))
    calls = [(c.id, c.name, c.args()) for c in acc.result().tool_calls]
    assert calls == [("a", "f", {"x": 1}), ("b", "g", {"y": "z"})]
