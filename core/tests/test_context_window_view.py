# 上下文窗口暴露给端上（docs/design/context-budget.md §10.3）：
#   models.list 每个来源行带只读的 context_tier / context_window / engine_ctx / learned_ctx；
#   会话状态（/status）的上下文三项 context_tokens / context_window / context_source 由 context_budget.session_context 算。
from __future__ import annotations

import json

import pytest

from pam.app import App
from pam.base import locale
from pam.conf import familiar_env
from pam.conf.config import SRC_PREFIX, load_config
from pam.model import context_budget, model_profile
from pam.model.llm import LLMClient

WINDOW_KEYS = ("context_tier", "context_window", "engine_ctx", "learned_ctx")


@pytest.fixture(autouse=True)
def _rpc(monkeypatch):
    async def rpc_call(self, method, params):
        from pam.entry.rpc import Rpc

        if not hasattr(self, "_test_rpc"):
            self._test_rpc = Rpc(self, background=lambda coroutine: None)
        return await self._test_rpc.call(method, params)

    monkeypatch.setattr(App, "rpc_call", rpc_call, raising=False)


@pytest.fixture
async def window_app(tmp_path):
    cfg = load_config(tmp_path / "pam")
    cfg.probe_ttl_s = 0
    cfg.max_retries = 0
    application = App(cfg, llm_factory=LLMClient)
    yield application
    await application.llm.aclose()
    await application.close()


def _seed_user_source(application: App, source_id: str) -> None:
    """直接写一条用户来源进 kv（不走 models.set 的真实测试请求），只为看列表上的窗口字段。"""
    stored = {"items": [{"id": source_id, "type": "user", "name": "窗口测试", "preset": "custom", "base_url": "http://127.0.0.1:9/v1",
                         "model": "m-window", "key": application.model_sources._seal(source_id, "sk-test-WINDOW00000000"), "key_hint": "0000"}],
              "order": [source_id], "disabled": []}
    application.db.kv_set("models.sources", json.dumps(stored, ensure_ascii=False))
    application.model_sources.sync(force=True)


async def test_models_list_rows_carry_window_fields(window_app, monkeypatch):
    source_id = "srcwin"
    familiar_env.path(window_app.cfg.data_dir).write_text("PAM_CONTEXT_TIER=1m\n", encoding="utf-8")
    _seed_user_source(window_app, source_id)
    alias = SRC_PREFIX + source_id
    for provider in window_app.cfg.providers_for(alias):
        provider.engine_ctx = 131072
    monkeypatch.setattr(window_app.llm, "learned_ctx", lambda model: 100000 if model == alias else None, raising=False)

    view = await window_app.rpc_call("models.list", {})

    for row in view["sources"]:
        assert all(key in row for key in WINDOW_KEYS), row
        assert row["context_tier"] == "1m"
    user_row = next(row for row in view["sources"] if row["id"] == source_id)
    assert user_row["engine_ctx"] == 131072 and user_row["learned_ctx"] == 100000
    assert user_row["context_window"] == 100000  # min(1m 档, 引擎 128k, 学到的 100000)


async def test_models_list_without_learned_ctx_method(window_app, monkeypatch):
    """另一条线还没给 LLMClient 加 learned_ctx 时：learned_ctx 为 None，窗口 = min(档位, 引擎自报)。
    产品里这条回退还在（model_sources._catalog：getattr(llm, "learned_ctx", None) 不可调用时传 None），
    所以这里把方法摘掉照实跑；不能因为「现在有这个方法」就跳过——那等于这条回退永远没测过。"""
    source_id = "srcnolearn"
    _seed_user_source(window_app, source_id)
    monkeypatch.delattr(LLMClient, "learned_ctx", raising=False)  # 模拟「另一条线还没加这个方法」
    assert not hasattr(window_app.llm, "learned_ctx")
    view = await window_app.rpc_call("models.list", {})
    user_row = next(row for row in view["sources"] if row["id"] == source_id)
    assert user_row["learned_ctx"] is None and user_row["context_tier"] == model_profile.DEFAULT_TIER
    assert user_row["context_window"] == model_profile.context_window(window_app.cfg, SRC_PREFIX + source_id)


class FakeHistoryDb:
    """只回固定历史行的库替身：记下查询，确认只取未压缩的、按时间排序。"""

    def __init__(self, rows: list[dict]):
        self.rows = rows
        self.queries: list[tuple[str, tuple]] = []

    def all(self, sql: str, params: tuple) -> list[dict]:
        self.queries.append((sql, params))
        return self.rows


def test_session_context_uses_reported_usage(tmp_path):
    cfg = load_config(tmp_path / "pam")
    chat_model = cfg.model_for("chat")
    history = [
        {"role": "user", "content": "第一句", "meta": "{}"},
        {"role": "assistant", "content": "回答", "meta": json.dumps({"usage": {"prompt_tokens": 1200, "completion_tokens": 300, "model": chat_model}})},
        {"role": "user", "content": "后面又说了一句", "meta": "{}"},
    ]
    fake_db = FakeHistoryDb(history)

    class LearnedLlm:
        def learned_ctx(self, model: str) -> int | None:
            return 50000 if model == chat_model else None

    status = context_budget.session_context(cfg, fake_db, "sess-1", LearnedLlm())

    assert status["context_source"] == "usage"
    assert status["context_tokens"] > 1500  # 回报的 1500 + 之后那句的估算
    assert status["context_window"] == min(50000, model_profile.context_window(cfg, chat_model))
    sql, params = fake_db.queries[0]
    assert "compacted=0" in sql and params == ("sess-1",)


def test_session_context_estimates_without_usage(tmp_path):
    cfg = load_config(tmp_path / "pam")
    fake_db = FakeHistoryDb([{"role": "user", "content": "你好" * 50, "meta": "{}"}])

    status = context_budget.session_context(cfg, fake_db, "sess-2")

    assert status["context_source"] == "estimate" and status["context_tokens"] > 0
    assert status["context_window"] == model_profile.context_window(cfg, cfg.model_for("chat"))


def test_status_context_line_in_both_languages():
    assert locale.t("slash.status.context", "zh", used=12000, window=262144) == "上下文约 12000 / 262144。"
    assert locale.t("slash.status.context", "en", used=12000, window=262144) == "Context: about 12000 / 262144."
