# 压缩测试用的替身：compaction_summary 模块（另一条线写，本分支还没有）与小窗口的上下文预算。
from __future__ import annotations

import json
import sys
import types

from pam.model import context_budget
from pam.model.context_budget import ContextBudget


def _meta(row: dict) -> dict:
    raw = row.get("meta")
    return raw if isinstance(raw, dict) else json.loads(raw or "{}") or {}


def make_fake_summary_module(calls: list | None = None) -> types.ModuleType:
    """按约定接口的假 compaction_summary：摘要照旧走 fake_llm 的 compaction 角色（便于按角色断言 / 注入失败），calls 记下每次 summarize 的入参。"""
    module = types.ModuleType("pam.turn.compaction_summary")
    recorded = calls if calls is not None else []

    async def summarize(app, items, previous_summary, *, lang):
        from pam.model import kind_call
        from pam.model.llm import LLMError
        from pam.model.llm_kinds import kind_cfg

        recorded.append({"items": list(items), "previous_summary": previous_summary, "lang": lang})
        result = await kind_call.chat(app.llm, kind_cfg(app, "chat.compaction"),
                                      [{"role": "system", "content": "压缩摘要\n" + "\n".join(items)}, {"role": "user", "content": "输出摘要。"}], role="compaction")
        text = (result.text or "").strip()
        if not text:
            raise LLMError("压缩摘要是空的")
        return text

    def serialize_rows(rows, lang, describe):
        return [f"{row['role']}: {row['content'] or ''}" for row in rows]

    def previous_summary_of(rows):
        previous, rest = None, []
        for row in rows:
            if _meta(row).get("compaction"):
                previous = (row["content"] or "").split("\n", 1)[-1]
            else:
                rest.append(row)
        return previous, rest

    module.summarize, module.serialize_rows, module.previous_summary_of, module.calls = summarize, serialize_rows, previous_summary_of, recorded
    return module


def install_fake_summary(monkeypatch, module: types.ModuleType | None = None) -> types.ModuleType:
    import pam.turn

    module = module or make_fake_summary_module()
    monkeypatch.setitem(sys.modules, "pam.turn.compaction_summary", module)
    monkeypatch.setattr(pam.turn, "compaction_summary", module, raising=False)
    return module


def small_budget(trigger: int, hard: int | None = None, keep_recent: int = 200) -> ContextBudget:
    hard = hard if hard is not None else trigger * 2
    return ContextBudget(window=hard + 100, reserve=100, trigger=trigger, hard=hard, input_max=hard, keep_recent=keep_recent)


def set_budget(monkeypatch, trigger: int, hard: int | None = None, keep_recent: int = 200) -> ContextBudget:
    budget = small_budget(trigger, hard, keep_recent)
    monkeypatch.setattr(context_budget, "budget_for", lambda cfg, model, learned_tokens=None: budget)
    return budget
