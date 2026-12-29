# 复现旧摘要截断和裁剪后用量掩盖自动压缩的问题。
# 在 core 运行 .venv/bin/pytest -q tests/test_v0642_r9b_compaction_arch.py
# 用临时 SQLite 库、实际的请求裁剪器和可控的模型返回值。
from __future__ import annotations

import asyncio
import json
import threading
from unittest.mock import AsyncMock

import pytest

from conftest import wait_background
from pam.conf.config import Provider
from pam.model import context_budget, context_fit, kind_call
from pam.model.llm import LLMError, LLMResult
from pam.model.tokens import estimate_budget, estimate_text_budget
from pam.store.events import DELTA_COMPACTION_DONE, DELTA_COMPACTION_STARTED
from pam.turn import compaction_summary as cs
from pam.turn.context_assembler import AssembledContext


DS = "deepseek-v4.1-flash-1214"
FIRST = "蓝鲸-731，负责人顾清和，预算 47 万元"
LAST = "决定分期验收，截止日 2027 年 4 月 12 日"


def _result(text):
    return json.dumps({
        "goal": [FIRST] if FIRST in text else [],
        "constraints_preferences": [],
        "progress": {"done": [], "in_progress": [], "blocked": []},
        "key_decisions": [{"decision": LAST, "rationale": "供应商延期"}] if LAST in text else [],
        "next_steps": [], "critical_context": ["合同归档"],
    }, ensure_ascii=False)


@pytest.mark.parametrize("size,first_cut", [(13155, False), (20000, True)])
async def test_legacy_summary_bounds_calls_and_keeps_both_ends(app, monkeypatch, size, first_cut):
    app.cfg.models["compaction"] = DS
    app.cfg.providers = [Provider("ds", "http://127.0.0.1:9009/v1", None, [DS])]
    old = FIRST + "\n" + "x" * (4 * (size - estimate_text_budget(FIRST + "\n" + LAST))) + LAST
    assert estimate_text_budget(old) == size
    calls = []

    async def chat(messages, **kw):
        system, user = (m["content"] for m in messages)
        part = user.split("<conversation>\n", 1)[1].split("\n</conversation>", 1)[0]
        calls.append((part, kw["max_tokens"]))
        assert kw["think_off"] and "负责人" in system and "预算" in system
        assert "保留上一份摘要里的全部信息" not in system
        # 代理仍然计入推理用量，截断的正文即使恰好是合法 JSON 也不能接受。
        cut = (first_cut and len(calls) == 1) or kw["max_tokens"] < 6000
        return LLMResult(text=_result("") if cut else _result(part), model=DS,
                         reasoning="内部推理", usage={"completion_tokens": 6000},
                         finish_reason="length" if cut else "stop")

    monkeypatch.setattr(app.llm, "chat", chat)
    out = await cs.recompact_summary(app, old, lang="zh")
    assert 1 <= len(calls) <= 3
    assert "".join(part for part, _ in calls[int(first_cut):]) == old
    assert FIRST in out and LAST in out and "内部推理" not in out
    assert out.count("## 目标") == out.count("合同归档") == 1
    assert estimate_text_budget(out) <= cs.MAX_SUMMARY_TOKENS


@pytest.mark.parametrize("cut_at", [0, 1, 2])
async def test_old_summary_plus_new_turn_share_three_calls(app, monkeypatch, cut_at):
    old = FIRST + "\n" + '{"a":1}\n' * 9970 + LAST
    assert 19900 <= estimate_text_budget(old) <= 20000
    assert estimate_text_budget(json.dumps(old, ensure_ascii=False)) > cs.RECOMPACT_SEGMENT_TOKENS * 2
    fresh = "[用户]: 已签合同"
    calls = []

    async def chat(llm, cfg, messages, *, role, **kw):
        user = messages[-1]["content"]
        calls.append(user)
        output = json.loads(_result(user))
        if fresh in user:
            output["progress"]["done"].append("已签合同")
        return LLMResult(text=json.dumps(output, ensure_ascii=False),
                         finish_reason="length" if len(calls) == cut_at else "stop")

    monkeypatch.setattr(kind_call, "chat", chat)
    out = await cs.summarize(app, [fresh], old, lang="zh")
    assert 1 <= len(calls) <= 3 and fresh in calls[-1]
    assert FIRST in out and LAST in out and "已签合同" in out


def test_split_and_merge_preserve_facts_inside_long_lines():
    fact = "顾清和负责蓝鲸项目预算47万元"
    text = "A\n" + "x" * 39980 + fact + "y" * 39973
    parts = cs._recompact_parts(text, cs.RECOMPACT_SEGMENT_TOKENS)
    assert len(parts) == 2 and "".join(parts) == text and any(fact in part for part in parts)
    # 已通过 JSON 校验的完整回复也可能含冗长的重复文字，不能因此裁掉目标末尾的金额和负责人。
    segments = [{**json.loads(_result("")), "goal": [filler * 16400 + anchor]}
                for filler, anchor in (("x", "预算 47 万元"), ("y", "负责人顾清和"))]
    merged = cs._merge_summary_parts(segments, "zh", cs.MAX_SUMMARY_TOKENS)
    assert estimate_text_budget(merged) <= cs.MAX_SUMMARY_TOKENS
    assert "预算 47 万元" in merged and "负责人顾清和" in merged


async def test_persistent_truncation_never_bisects_or_accepts_a_partial_summary(app, monkeypatch):
    calls = []

    async def truncated(*args, **kw):
        calls.append(kw["max_tokens"])
        return LLMResult(text=_result(FIRST), finish_reason="length")

    monkeypatch.setattr(kind_call, "chat", truncated)
    with pytest.raises(LLMError, match="截断"):
        await cs.recompact_summary(app, FIRST + "x" * 52620 + LAST, lang="zh")
    assert 1 <= len(calls) <= 3


def test_trigger_counts_only_the_matching_turn_context_and_keeps_usage_separate(app):
    comp = app.agent.compaction
    rows = [{"role": "user", "content": "x" * 360000, "meta": "{}"},
            {"role": "assistant", "content": "好", "meta": json.dumps({"usage": {"prompt_tokens": 102553}})}]
    comp.note_fixed("main", "system", [])
    app.agent.prompt.set_last_assembly("main", "current", AssembledContext((), (), (), [], {}, turn_text="t" * 100000))
    threshold = comp.budget(DS).trigger
    assert comp.measure("main", rows, trigger="turn_end", turn_input_id="current") > threshold
    assert comp.measure("main", rows, trigger="turn_end", turn_input_id="other") < threshold
    assert comp.measure("main", rows) < threshold


@pytest.mark.parametrize("pause,new_model", [("check", DS), ("lock", DS), ("lock", "small"), ("late", "small")])
async def test_background_compaction_cannot_restore_previous_turn(app, monkeypatch, pause, new_model):
    store, comp = app.session_store, app.agent.compaction
    sid = store.new_session()
    app.cfg.providers = [Provider("local", "http://127.0.0.1:9", models=["small"], engine_ctx=8192)]
    assert (comp.budget("small").window, comp.budget(DS).window) == (8192, 131072)
    mid = store.add_message(sid, "user", FIRST)
    store.add_message(sid, "assistant", "好", meta={"usage": {"prompt_tokens": 6600, "completion_tokens": 80}})
    with app.db.write() as c:
        c.execute("UPDATE sessions SET settled_turn_seq=next_message_seq-1 WHERE session_id=?", (sid,))
    comp.note_fixed(sid, "旧提示", [], model="small")
    reached, release = asyncio.Event(), asyncio.Event()
    original = comp._previous_summary_over_cap

    async def pause_check(rows):
        if asyncio.current_task() is comp._compacting.get(sid):
            reached.set()
            if pause == "check":
                await release.wait()
        return await original(rows)

    monkeypatch.setattr(comp, "_previous_summary_over_cap", pause_check)
    lock = comp._locks.setdefault(sid, asyncio.Lock())
    async with lock:
        if pause != "late":
            comp.after_turn(sid, system="旧提示", tools=[], turn_input_id=mid, model="small")
            await asyncio.wait_for(reached.wait(), 5)
        await comp.before_turn(sid, model=new_model, system="新提示", tools=[])
        comp.note_fixed(sid, "新提示" * 30, [{"name": "new"}], model=new_model)
        current = comp._fixed[sid]
        fixed_tokens = context_budget.cached_fixed_tokens(app.db, sid)
        if pause == "late":
            comp.after_turn(sid, system="旧提示", tools=[], turn_input_id=mid, model="small")
        task = comp._compacting[sid]
        release.set()
    await task
    assert comp._models[sid] == comp._fixed_model[sid] == new_model
    assert comp._fixed[sid] is current
    assert context_budget.cached_fixed_tokens(app.db, sid) == fixed_tokens
    if new_model == DS:
        assert await comp.before_step(sid, "next") is None
    assert not app.db.one("SELECT 1 FROM compactions WHERE session_id=?", (sid,))


async def test_background_preview_cannot_replace_new_prompt(app, monkeypatch):
    comp, sid = app.agent.compaction, app.session_store.new_session()
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def preview(sid, *, model):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        return "旧预览", []

    monkeypatch.setattr(app.agent, "preview_fixed_overhead", preview)
    comp.after_turn(sid, model="old")
    task = comp._compacting[sid]
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await comp.before_turn(sid, model=DS)
        comp.note_fixed(sid, "新提示" * 30, [], model=DS)
        fixed_tokens = context_budget.cached_fixed_tokens(app.db, sid)
    finally:
        release.set()
    await task
    assert comp._fixed_model[sid] == DS and comp._fixed[sid] == ("新提示" * 30, [])
    assert context_budget.cached_fixed_tokens(app.db, sid) == fixed_tokens


async def test_run_tags_explicit_prompt_with_selected_model(app):
    comp, sid = app.agent.compaction, app.session_store.new_session()
    comp.note_fixed(sid, "旧", [], model="old")
    await comp.run(sid, False, False, system="新", tools=[], model=DS)
    assert comp._fixed_model[sid] == DS and comp._fixed[sid] == ("新", [])


@pytest.mark.parametrize("phase", ["before_write", "insert", "recompact_insert", "recompact_update"])
async def test_cancel_reports_actual_compaction_commit(app, monkeypatch, phase):
    store, comp = app.session_store, app.agent.compaction
    sid = store.new_session()
    recompact = phase.startswith("recompact")
    if recompact:
        old = "旧摘要" * 7000
        mid = store.add_message(sid, "user", "[早前对话摘要]\n" + old, meta={"compaction": True, "hidden": True})
        if phase == "recompact_update":
            store.compaction_add(dict(compaction_id="cmp_old", session_id=sid, first_message_id=mid,
                                      last_message_id=mid, replaced=2, summary_message_id=mid,
                                      summary_text=old, model="old", flushed=0, created_at=1.0))
    else:
        store.add_message(sid, "user", FIRST)
        store.add_message(sid, "assistant", "已记下预算")
        store.add_message(sid, "user", LAST)
    with app.db.write() as c:
        c.execute("UPDATE sessions SET settled_turn_seq=next_message_seq-1 WHERE session_id=?", (sid,))
    comp.note_fixed(sid, "system", [])
    monkeypatch.setattr(app.hybrid, "flush_memory", AsyncMock(return_value=0))
    monkeypatch.setattr(cs, "summarize", AsyncMock(return_value="新摘要"))
    monkeypatch.setattr(cs, "recompact_summary", AsyncMock(return_value="新摘要"))

    # 普通插入停在事务内，更新既有摘要停在 COMMIT 后，另验写入前取消。
    target, method = store, "compaction_add"
    if phase == "recompact_update":
        target, method = comp, "_commit_recompact_summary"
    elif phase == "before_write":
        target, method = comp, "_summary_model"
    original = getattr(target, method)
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def pause(*args, **kwargs):
        result = original(*args, **kwargs)
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        return result

    monkeypatch.setattr(target, method, pause)
    task = asyncio.create_task(comp.run(sid, True, False))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    done, = [e["payload"] for e in app.bus.since(0) if e["event"] == DELTA_COMPACTION_DONE
             and e["payload"]["session_id"] == sid]
    marked = app.db.kv_get(f"compacted:{sid}")
    record = app.db.one("SELECT compaction_id,summary_text FROM compactions WHERE session_id=?", (sid,))
    count = app.db.one("SELECT count(*) AS n FROM messages WHERE session_id=? AND compacted=1", (sid,))["n"]
    if phase == "before_write":
        assert not count and record is None and marked is None
        assert done["compacted"] == 0 and done["cancelled"]
        return
    assert count == (0 if recompact else 2) and record["summary_text"] == "新摘要"
    assert (marked, done["compacted"], done.get("cancelled")) == ("1", 1 if recompact else 2, None)
    assert not done.get("failed") and done["compaction_id"] == record["compaction_id"]
    assert done["tokens_after"] == comp.measure(sid, comp._compact_rows(sid))
    if phase == "recompact_update":
        assert done["compaction_id"] == "cmp_old"


@pytest.mark.parametrize("cold", [False, True])
async def test_status_after_manual_compaction_ignores_only_old_usage(app, fake_llm, monkeypatch, cold):
    store = app.session_store
    sid = store.new_session("side")
    store.add_message(sid, "user", FIRST)
    store.add_message(sid, "assistant", "已记下预算")
    store.add_message(sid, "user", LAST)
    old_usage = {"prompt_tokens": 102553, "completion_tokens": 50, "model": app.cfg.model_for("chat")}
    retained = store.add_message(sid, "assistant", "收到", meta={"usage": old_usage})
    with app.db.write() as c:
        c.execute("UPDATE sessions SET settled_turn_seq=next_message_seq-1 WHERE session_id=?", (sid,))
    if not cold:
        app.agent.compaction.note_fixed(sid, "system", [])
    monkeypatch.setattr(app.hybrid, "flush_memory", AsyncMock(return_value=0))
    fake_llm.push(_result(FIRST))

    await app.agent.run_turn("/compact", session_id=sid)
    done, = [e["payload"] for e in app.bus.since(0) if e["event"] == DELTA_COMPACTION_DONE
             and e["payload"]["session_id"] == sid]
    assert done["compacted"] == 2 and 0 < done["tokens_after"] < done["tokens_before"]
    status = await app.agent.run_turn("/status", session_id=sid)
    assert f'上下文约 {done["tokens_after"]} /' in status["text"]
    assert context_budget.session_context(app.cfg, app.db, sid)["context_source"] == "estimate"
    row = app.db.one("SELECT compacted, meta FROM messages WHERE message_id=?", (retained,))
    assert not row["compacted"] and json.loads(row["meta"])["usage"] == old_usage

    store.add_message(sid, "assistant", "最新回复", meta={"usage": {"prompt_tokens": 370, "completion_tokens": 12}})
    current = context_budget.session_context(app.cfg, app.db, sid)
    assert current["context_source"] == "usage" and current["context_tokens"] == 382 + estimate_budget([])


@pytest.mark.parametrize("trigger", ["turn_end", "step", "turn_start"])
async def test_prefit_history_triggers_once_despite_trimmed_usage(app, fake_llm, monkeypatch, trigger):
    sid = app.session_store.new_session("side")
    store, comp = app.session_store, app.agent.compaction
    budget = comp.budget(DS)
    assert (budget.window, budget.trigger, budget.hard) == (131072, 104857, 114688)
    system = "s" * 100000
    rows = [{"role": "user", "content": FIRST}]
    for i in range(7):
        rows.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": f"c{i}", "type": "function", "function": {"name": "read", "arguments": "{}"}}]})
        rows.append({"role": "tool", "content": "t" * 7800, "tool_call_id": f"c{i}"})
    rows += [{"role": "user", "content": "x" * 7200} for _ in range(46)]
    rows.append({"role": "user", "content": LAST})
    messages = [{"role": "system", "content": system}, *rows]
    rows[-2]["content"] += "x" * (4 * (127559 - estimate_budget(messages)))
    assert len(messages) == 63 and estimate_budget(messages) == 127559
    kept, dropped, over = context_fit.fit(messages, budget.hard, tools_only=True,
                                          measure=lambda msgs, _: estimate_budget(msgs))
    assert not over and len(dropped) == 14 and estimate_budget(kept) <= budget.hard
    mids = [store.add_message(sid, **r) for r in rows]
    usage = {"prompt_tokens": 102553, "completion_tokens": 50, "model": DS}
    store.add_message(sid, "assistant", "收到", meta={"usage": usage})
    with app.db.write() as c:
        c.execute("UPDATE sessions SET settled_turn_seq=next_message_seq-1 WHERE session_id=?", (sid,))
    comp.note_fixed(sid, system, [], model=DS)
    assert context_budget.measure(comp._compact_rows(sid), system=system, model=DS).tokens < budget.trigger
    sent = []

    async def flush(text, session_id):
        sent.append(text)
        return 0

    monkeypatch.setattr(app.hybrid, "flush_memory", flush)
    fake_llm.responder = lambda messages, role, tools: _result(messages[-1]["content"]) if role == "compaction" else "好"
    if trigger == "turn_end":
        comp.after_turn(sid, turn_input_id=mids[-1], model=DS)
        await wait_background(app)
    elif trigger == "step":
        await comp.before_step(sid, "unsettled", model=DS)
    else:
        await comp.before_turn(sid, model=DS)
    assert len(sent) == 1 and FIRST in sent[0]
    assert FIRST in store.session(sid)["summary"]
    assert not app.db.one("SELECT compacted FROM messages WHERE message_id=?", (mids[-1],))["compacted"]
    for text in ("明白了", "谢谢"):
        assert (await app.agent.run_turn(text, session_id=sid, model=DS))["status"] == "done"
        await wait_background(app)
    events = [e for e in app.bus.since(0, limit=10000) if e["payload"].get("session_id") == sid
              and e["event"] in (DELTA_COMPACTION_STARTED, DELTA_COMPACTION_DONE)]
    assert [e["event"] for e in events] == [DELTA_COMPACTION_STARTED, DELTA_COMPACTION_DONE]
    done = events[-1]["payload"]
    assert done["trigger"] == trigger and done["tokens_before"] >= 127559
    assert 0 < done["tokens_after"] < budget.trigger
    assert app.db.one("SELECT COUNT(*) AS n FROM compactions WHERE session_id=?", (sid,))["n"] == 1
