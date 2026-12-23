# 学到的上下文上限（llm.learned_ctx(model)）要对齐到切段 / 压缩层：
# 4 处 budget_for 调用都把 learned 作为第 3 个参数传进去，模型窗口变小时算出的预算随之缩小。
from __future__ import annotations

from conftest import finish, mk

SMALL_WINDOW = 16384


def _with_learned(app, monkeypatch, model, tokens=SMALL_WINDOW):
    monkeypatch.setattr(app.llm, "learned_ctx", lambda m: tokens if m == model else None, raising=False)


def test_summarize_digest_budget_follows_learned_ctx(app, monkeypatch):
    from pam.ingest import summarize as sm
    from pam.ingest.summarize import Summarizer

    s = mk(app, Summarizer)
    model = app.cfg.model_for(sm.ROLE)
    baseline = s.digest_budget()
    _with_learned(app, monkeypatch, model)
    assert s.digest_budget() < baseline


async def test_kind_call_plan_input_max_follows_learned_ctx(app, monkeypatch):
    from pam.model import kind_call

    kcfg = kind_call.KindCfg(role="chat")
    baseline = await kind_call.plan(app, kcfg, role="chat", with_input_max=True)
    model = baseline.model or app.cfg.model_for("chat")
    _with_learned(app, monkeypatch, model)
    smaller = await kind_call.plan(app, kcfg, role="chat", with_input_max=True)
    assert baseline.input_max and smaller.input_max and smaller.input_max < baseline.input_max


def test_compaction_budget_follows_learned_ctx(app, monkeypatch):
    compactor = app.agent.compaction
    model = app.cfg.model_for("chat")
    baseline = compactor.budget()
    _with_learned(app, monkeypatch, model)
    smaller = compactor.budget()
    assert smaller.window < baseline.window and smaller.trigger < baseline.trigger and smaller.input_max < baseline.input_max


def test_memory_transcript_budget_follows_learned_ctx(app, monkeypatch):
    model = app.cfg.model_for("memory_writer")
    baseline = app.memory._transcript_token_budget([])
    _with_learned(app, monkeypatch, model)
    assert app.memory._transcript_token_budget([]) < baseline


async def test_memory_flush_segments_follow_learned_ctx(app, fake_llm, monkeypatch):
    model = app.cfg.model_for("flush")
    transcript = "\n".join(f"user: 第{i}行，这是一段用来验证分段预算的对话内容。" * 4 for i in range(120))
    fake_llm.responder = lambda messages, role, tools: finish(entries=[])
    await app.memory.flush(transcript)
    baseline_calls = len(fake_llm.calls)
    assert baseline_calls == 1
    fake_llm.calls.clear()
    _with_learned(app, monkeypatch, model)
    await app.memory.flush(transcript)
    assert len(fake_llm.calls) > baseline_calls
