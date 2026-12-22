# 接入渠道分类的用例（CONTRACT §1 / v3.3 口径）：类别固定、占比和为 1、输出里没有域名与 Key。
# 判据现在只来自两处：会话自己的模型名、各 Agent 的本地配置文件；进程环境变量**不作数**。
# 所以每个用例都在空 HOME 里跑，另外显式给 env 的用例表示「元数据由数据源挂上来」。
from __future__ import annotations

import json
import re

import pytest

from pam.annual_report import channels
from pam.annual_report.types import Session, Usage


def session(model: str, *, source: str = "claude", agent: str = "claude", tokens: int = 0, env=None) -> Session:
    """造一个会话：env 挂在 Session 上（数据源也可以这么挂）；显式 {} 表示「这台机器没有可用的配置元数据」。"""
    row = Session(source=source, agent=agent, session_id=f"{source}-{model or 'none'}", path="/tmp/x.jsonl",
                  started_at=0.0, ended_at=0.0, model=model, usage=Usage(input=tokens))
    row.env = {} if env is None else env
    return row


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """真机上装了什么配置（~/.claude、~/.codex …）都不许影响这里的结论。"""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    channels.clear_config_cache()
    yield home
    channels.clear_config_cache()


# ---------------------------------------------------------------- 形状与占比


def test_channel_ids_are_fixed_and_ordered():
    assert channels.CHANNEL_IDS == ("official_subscription", "official_api", "relay", "local")
    assert set(channels.CHANNEL_NAMES) == set(channels.CHANNEL_IDS)


def test_empty_corpus_hides_block():
    """一条会话都没有 → `[]`（v3.3：拿不准的宁愿不写，不再兜底成「100% 官方订阅」）。"""
    assert channels.summarize([]) == []


def test_share_is_weighted_by_tokens_and_sums_to_one():
    rows = channels.summarize([
        session("claude-sonnet-4-6", tokens=100,
                env={"ANTHROPIC_BASE_URL": "https://api.anthropic.com", "ANTHROPIC_API_KEY": "sk-ant-x"}),
        session("gpt-5.6", source="codex", agent="codex", tokens=300,
                env={"OPENAI_BASE_URL": "https://relay.example.com/v1"}),
    ])
    by_id = {row["id"]: row for row in rows}
    assert by_id["official_api"]["share"] == pytest.approx(0.25, abs=1e-6)
    assert by_id["relay"]["share"] == pytest.approx(0.75, abs=1e-6)
    assert sum(row["share"] for row in rows) == pytest.approx(1.0, abs=1e-9)


def test_share_falls_back_to_session_count_without_usage():
    rows = channels.summarize([
        session("claude-sonnet-4-6", env={"ANTHROPIC_BASE_URL": "https://api.anthropic.com", "ANTHROPIC_API_KEY": "sk-ant-x"}),
        session("openrouter/claude-sonnet-4-6", env={}),
    ])
    by_id = {row["id"]: row for row in rows}
    assert by_id["official_api"]["share"] == pytest.approx(0.5, abs=1e-6)
    assert by_id["relay"]["share"] == pytest.approx(0.5, abs=1e-6)
    assert sum(row["share"] for row in rows) == pytest.approx(1.0, abs=1e-9)


def test_rows_are_census_shaped():
    rows = channels.summarize([
        session("claude-sonnet-4-6", tokens=10,
                env={"ANTHROPIC_BASE_URL": "https://api.anthropic.com", "ANTHROPIC_API_KEY": "sk-ant-x"}),
        session("gpt-5.6", source="codex", agent="codex", tokens=20,
                env={"OPENAI_BASE_URL": "https://relay.example.com/v1"}),
        session("ollama/llama3:8b", tokens=30, env={}),
    ])
    assert isinstance(rows, list) and 2 <= len(rows) <= 4
    assert all(set(row) == {"id", "share", "usd"} for row in rows)
    assert all(0.0 < row["share"] <= 1.0 for row in rows)
    assert all(isinstance(row["usd"], float) for row in rows)


def test_output_has_no_domain_key_or_account():
    """硬要求：渠道输出里只有类别与占比，绝不放域名、Key、账号。"""
    rows = channels.summarize([
        session("claude-sonnet-4-6", env={"ANTHROPIC_BASE_URL": "https://relay.example.com/v1"}),
        session("gpt-5.6", source="codex", agent="codex", env={"OPENAI_API_KEY": "sk-proj-TestSecret99887766"}),
        session("ollama/llama3:8b", env={"OLLAMA_HOST": "http://127.0.0.1:11434"}),
    ])
    blob = json.dumps(rows, ensure_ascii=False)
    assert not re.search(r"https?://|\.com|\.cn|\.io\b|\.example|sk-|ghp_|@", blob)
    assert "TestSecret99887766" not in blob
    assert {row["id"] for row in rows} == {"relay", "official_api", "local"}
    assert [row["id"] for row in rows] == [cid for cid in channels.CHANNEL_IDS
                                           if cid in {"relay", "official_api", "local"}]


# ---------------------------------------------------------------- 判类


@pytest.mark.parametrize("model", ["ollama/qwen2.5-coder:7b", "lmstudio/qwen3-30b", "llama3:8b",
                                   "deepseek-r1:14b-q4_k_m", "vllm/llama-3.1-8b"])
def test_local_model_names(model):
    assert channels.classify(session(model), {}) == "local"


def test_local_base_url_is_local():
    assert channels.classify(session("claude-sonnet-4-6"), {"ANTHROPIC_BASE_URL": "http://127.0.0.1:11434"}) == "local"
    assert channels.classify(session("claude-sonnet-4-6"), {"ANTHROPIC_BASE_URL": "http://box:8000/v1"}) == "local"
    # v3.3 起不再「本机就等于本地模型」：8080 这种通用端口上的本机服务，可能是网关也可能是中转，
    # 配置里分不出来 → 拿不准（不再猜 local）。
    assert channels.classify(session("claude-sonnet-4-6"),
                             {"ANTHROPIC_BASE_URL": "http://10.1.2.3:8080"}) == channels.UNDETERMINED


def test_relay_base_url_is_relay():
    assert channels.classify(session("claude-sonnet-4-6"),
                             {"ANTHROPIC_BASE_URL": "https://relay.example.com/v1"}) == "relay"
    assert channels.classify(session("gpt-5.6", source="codex", agent="codex"),
                             {"OPENAI_BASE_URL": "https://api.oneapi.cn/v1"}) == "relay"


def test_official_base_url_keeps_official_kind():
    assert channels.classify(session("claude-sonnet-4-6"),
                             {"ANTHROPIC_BASE_URL": "https://api.anthropic.com"}) == "official_subscription"
    assert channels.classify(session("claude-sonnet-4-6"),
                             {"ANTHROPIC_BASE_URL": "https://api.anthropic.com",
                              "ANTHROPIC_API_KEY": "sk-ant-x"}) == "official_api"


def test_api_key_without_subscription_is_official_api():
    assert channels.classify(session("gpt-5.6", source="codex", agent="codex"),
                             {"OPENAI_API_KEY": "sk-proj-x"}) == "official_api"
    assert channels.classify(session("gemini-3.5-pro", source="gemini", agent="gemini"),
                             {"GEMINI_API_KEY": "x"}) == "official_api"


def test_subscription_token_beats_api_key():
    env = {"ANTHROPIC_API_KEY": "sk-ant-x", "CLAUDE_CODE_OAUTH_TOKEN": "oauth-y"}
    assert channels.classify(session("claude-sonnet-4-6"), env) == "official_subscription"
    assert channels.classify(session("gpt-5.6", source="codex", agent="codex"),
                             {"OPENAI_API_KEY": "sk-proj-x", "OPENAI_AUTH_MODE": "chatgpt"}) == "official_subscription"


def test_other_family_keys_do_not_leak_across():
    """这台机器上装着别家的 Key，不代表这个会话走的是官方 API —— v3.3 起这种「没有本家族证据」
    的情况直接算拿不准，不再兜底成订阅。"""
    assert channels.classify(session("claude-sonnet-4-6"),
                             {"OPENAI_API_KEY": "sk-proj-x"}) == channels.UNDETERMINED


def test_relay_model_prefix():
    assert channels.classify(session("openrouter/claude-sonnet-4-6"), {}) == "relay"
    assert channels.classify(session("cpa/gpt-5.6", source="codex", agent="codex"), {}) == "relay"


def test_unknown_evidence_is_undetermined():
    """模型名认不出、配置也没有 base_url / Key / 登录态 → 拿不准（宁可整块不显示）。"""
    assert channels.classify(session(""), {}) == channels.UNDETERMINED
    assert channels.classify(session("mystery-model-9"), {"LLM_BASE_URL": ""}) == channels.UNDETERMINED


def test_classify_accepts_dict_shaped_sessions():
    assert channels.classify({"source": "codex", "agent": "codex", "model": "ollama/llama3:8b"}, {}) == "local"
    rows = channels.summarize([
        {"source": "codex", "agent": "codex", "model": "ollama/llama3:8b", "usage": {"total": 40}, "env": {}},
        {"source": "codex", "agent": "codex", "model": "gpt-5.6", "usage": {"total": 40},
         "env": {"OPENAI_BASE_URL": "https://relay.example.com/v1"}},
    ])
    assert {row["id"]: row["share"] for row in rows} == {"local": 0.5, "relay": 0.5}


def test_env_values_are_normalized_and_blank_ignored():
    assert channels.classify(session("claude-sonnet-4-6"), {"anthropic_base_url": " https://relay.example.com "}) == "relay"
    assert channels.classify(session("claude-sonnet-4-6"),
                             {"ANTHROPIC_BASE_URL": "  "}) == channels.UNDETERMINED
