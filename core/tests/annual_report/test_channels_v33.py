# v3.3 渠道口径（CONTRACT §1）的用例：
#   1. 判据只读**各 Agent 的本地配置文件**，进程环境变量（DEEPSEEK_BASE_URL 之类）一律不作数；
#   2. 零值隐藏：只输出非零项；
#   3. 拿不准的宁愿不写：一类都判不出 / 高置信只判出一类 → `[]`（渲染隐藏整块）；
#   4. 输出只有 {id, share, usd}：零域名、零 Key、零账号；
#   5. share 之和为 1。
# 每个用例都在自己的空 HOME 里跑：真机上装了什么配置、挂着什么 base_url，都不许影响结论。
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from pam.annual_report import channels
from pam.annual_report.types import Session, Usage


def session(model: str, *, source: str = "claude", agent: str = "claude", tokens: int = 0, env=None) -> Session:
    """造一个会话。env 不传 = 没挂显式元数据 → classify 去读本地配置文件；传 {} = 明确「没有可用元数据」。"""
    row = Session(source=source, agent=agent, session_id=f"{source}-{model or 'none'}", path="/tmp/x.jsonl",
                  started_at=0.0, ended_at=0.0, model=model, usage=Usage(input=tokens))
    if env is not None:
        row.env = env
    return row


def write(home: Path, rel: str, text: str) -> Path:
    """在隔离 HOME 里写一个配置文件（父目录自动建）。"""
    path = home / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def write_json(home: Path, rel: str, data: object) -> Path:
    return write(home, rel, json.dumps(data, ensure_ascii=False))


def write_toml(home: Path, rel: str, text: str) -> Path:
    return write(home, rel, text)


OFFICIAL_API_CLAUDE = {"env": {"ANTHROPIC_BASE_URL": "https://api.anthropic.com", "ANTHROPIC_API_KEY": "sk-ant-TESTSECRET"}}
SUBSCRIPTION_GEMINI = {"security": {"auth": {"selectedType": "oauth-personal"}}}
RELAY_CODEX = (
    'model = "gpt-6.3-astra"\n'
    'model_provider = "relay"\n'
    "\n"
    "[model_providers.relay]\n"
    'name = "relay"\n'
    'base_url = "https://relay.example.com/v1"\n'
)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch) -> Path:
    """每个用例一个空 HOME：真机上的 ~/.claude / ~/.codex / ~/.dsh / ~/.gemini 都读不到。"""
    isolated = tmp_path / "home"
    isolated.mkdir()
    monkeypatch.setenv("HOME", str(isolated))
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)
    channels.clear_config_cache()
    yield isolated
    channels.clear_config_cache()


@pytest.fixture
def three_kinds(home):
    """三类都有证据的机器：claude 走官方 API、gemini 是登录态、codex 配的是中转。"""
    write_json(home, ".claude/settings.json", OFFICIAL_API_CLAUDE)
    write_json(home, ".gemini/settings.json", SUBSCRIPTION_GEMINI)
    write_toml(home, ".codex/config.toml", RELAY_CODEX)
    channels.clear_config_cache()
    return home


def three_sessions(tokens: tuple[int, int, int] = (100, 200, 300)) -> list[Session]:
    a, b, c = tokens
    return [session("claude-sonnet-4-6", tokens=a),
            session("gemini-3.5-pro", source="gemini", agent="gemini", tokens=b),
            session("gpt-6.3-astra", source="codex", agent="codex", tokens=c)]


# ---------------------------------------------------------------- A. 判据只来自配置文件


def test_config_files_are_the_only_source(home):
    """配置文件写了什么，就判成什么；配置读不到时一律拿不准。"""
    assert channels.classify(session("claude-sonnet-4-6")) == channels.UNDETERMINED  # 空 HOME
    write_json(home, ".claude/settings.json", OFFICIAL_API_CLAUDE)
    channels.clear_config_cache()
    assert channels.classify(session("claude-sonnet-4-6")) == "official_api"


def test_agent_configs_are_loaded_by_family(home):
    write_json(home, ".claude/settings.json", OFFICIAL_API_CLAUDE)
    write_json(home, ".gemini/settings.json", SUBSCRIPTION_GEMINI)
    write_toml(home, ".codex/config.toml", RELAY_CODEX)
    table = channels.load_agent_configs()
    assert set(table) == {"anthropic", "google", "openai"}
    assert table["anthropic"][0]["base_url"] == "https://api.anthropic.com"
    assert table["google"][0]["subscription"] is True
    assert table["openai"][0]["base_url"] == "https://relay.example.com/v1"


def test_loopback_gateway_is_undetermined(home):
    """真实盘面那条教训：配置里的 base_url 指向本机网关（cockpit / grouter）时，
    既不是本地模型也不是官方直连 —— 说不清就不说。"""
    write_json(home, ".claude/settings.json",
               {"env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:8995", "ANTHROPIC_AUTH_TOKEN": "sk-kiro-TESTSECRET"}})
    write_toml(home, ".codex/config.toml",
               'model = "gpt-6.3-astra"\n'
               'model_provider = "codex_local_access"\n'
               "\n"
               "[model_providers.codex_local_access]\n"
               'base_url = "http://localhost:59795/v1"\n')
    channels.clear_config_cache()
    assert channels.classify(session("claude-sonnet-4-6")) == channels.UNDETERMINED
    assert channels.classify(session("gpt-6.3-astra", source="codex", agent="codex")) == channels.UNDETERMINED


def test_loopback_on_local_inference_port_is_local(home):
    """落在已知本地推理端口上的本机地址才是 local（11434 = ollama）。"""
    write_json(home, ".claude/settings.json", {"env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:11434"}})
    channels.clear_config_cache()
    assert channels.classify(session("claude-sonnet-4-6")) == "local"


def test_codex_only_uses_the_active_provider(home):
    """`[model_providers.*]` 是目录：不生效的那些中转不算证据，否则整盘都会被判成 relay。"""
    write_toml(home, ".codex/config.toml",
               'model = "gpt-6.3-astra"\n'
               'model_provider = "codex_local_access"\n'
               "\n"
               "[model_providers.codex_local_access]\n"
               'base_url = "http://localhost:59795/v1"\n'
               "\n"
               "[model_providers.relay_probe_a]\n"
               'base_url = "https://relay-a.example.com/v1"\n'
               "\n"
               "[model_providers.relay_probe_b]\n"
               'base_url = "https://relay-b.example.com/v1"\n')
    channels.clear_config_cache()
    assert channels.classify(session("gpt-6.3-astra", source="codex", agent="codex")) == channels.UNDETERMINED
    assert channels.classify(session("gpt-6.3-astra", source="codex", agent="codex", env={})) == channels.UNDETERMINED


def test_dsh_config_glob_is_read(home):
    """`~/.dsh/config*`：json 走结构化遍历。"""
    write_json(home, ".dsh/config.json", {"providers": {"main": {"base_url": "https://relay.example.com/v1"}}})
    channels.clear_config_cache()
    assert channels.classify(session("deepseek-v4", source="dsh", agent="dsh")) == "relay"


def test_dsh_yaml_config_is_scanned(home):
    """yaml 不加依赖：只认 base_url / api_key / model 这几行。"""
    write(home, ".dsh/config.yaml", "provider:\n  model: deepseek-v4\n  base_url: https://relay.example.com/v1\n")
    channels.clear_config_cache()
    assert channels.classify(session("deepseek-v4", source="dsh", agent="dsh")) == "relay"


def test_relative_env_values_are_normalized(home):
    """配置里的值带空格 / 大小写键名也要认（老盘面里就有这种写法）。"""
    write_json(home, ".claude/settings.json",
               {"env": {"anthropic_base_url": " https://relay.example.com ", "Anthropic_Api_Key": "sk-ant-x"}})
    channels.clear_config_cache()
    assert channels.classify(session("claude-sonnet-4-6")) == "relay"


def test_toml_fallback_without_tomllib(home, monkeypatch):
    """没有 tomllib（3.10 及以下）时用行级兜底，结论必须一致。"""
    write_toml(home, ".codex/config.toml", RELAY_CODEX)
    monkeypatch.setattr(channels, "tomllib", None)
    channels.clear_config_cache()
    assert channels.classify(session("gpt-6.3-astra", source="codex", agent="codex")) == "relay"


def test_config_cache_is_per_home(home, tmp_path, monkeypatch):
    """缓存按 HOME 分：换盘面必须重读，不能拿上一份结论。"""
    assert channels.load_agent_configs() == {}
    write_json(home, ".claude/settings.json", OFFICIAL_API_CLAUDE)
    assert channels.load_agent_configs() == {}  # 还在旧缓存里
    channels.clear_config_cache()
    assert "anthropic" in channels.load_agent_configs()


# ---------------------------------------------------------------- B/C. 只输出非零项、share 和为 1


def test_three_channels_shares_sum_to_one(three_kinds):
    rows = channels.summarize(three_sessions())
    by_id = {row["id"]: row for row in rows}
    assert set(by_id) == {"official_api", "official_subscription", "relay"}
    # share 是百万分之一定点，误差上限 1e-6（余数补给最大的那一类，保证和为 1）
    assert by_id["official_api"]["share"] == pytest.approx(100 / 600, abs=1e-6)
    assert by_id["official_subscription"]["share"] == pytest.approx(200 / 600, abs=1e-6)
    assert by_id["relay"]["share"] == pytest.approx(300 / 600, abs=1e-6)
    assert sum(row["share"] for row in rows) == pytest.approx(1.0, abs=1e-9)


def test_zero_share_is_hidden(three_kinds):
    """零值隐藏：local 这一类一个会话都没有 → 不出现（不给空条）。"""
    rows = channels.summarize(three_sessions())
    assert all(row["share"] > 0 for row in rows)
    assert "local" not in {row["id"] for row in rows}
    assert [row["id"] for row in rows] == [cid for cid in channels.CHANNEL_IDS if cid != "local"]


def test_shares_fall_back_to_session_count_without_usage(three_kinds):
    """全是 0 token 时按会话条数归一，和照样是 1。"""
    rows = channels.summarize(three_sessions(tokens=(0, 0, 0)))
    by_id = {row["id"]: row for row in rows}
    assert len(rows) == 3
    assert all(row["share"] == pytest.approx(1 / 3, abs=1e-6) for row in by_id.values())
    assert sum(row["share"] for row in rows) == pytest.approx(1.0, abs=1e-9)


def test_rows_are_census_shaped(three_kinds):
    rows = channels.summarize(three_sessions())
    assert isinstance(rows, list) and 2 <= len(rows) <= 4
    assert all(set(row) == {"id", "share", "usd"} for row in rows)
    assert all(0.0 < row["share"] <= 1.0 for row in rows)
    assert all(isinstance(row["usd"], float) for row in rows)


def test_undetermined_sessions_do_not_move_the_shares(home):
    """拿不准的会话既不进分子也不进分母：多一条本机网关会话，不改变已有两类占比。"""
    write_json(home, ".claude/settings.json", OFFICIAL_API_CLAUDE)
    write_json(home, ".gemini/settings.json", SUBSCRIPTION_GEMINI)
    write_toml(home, ".codex/config.toml",
               'model_provider = "codex_local_access"\n'
               "\n"
               "[model_providers.codex_local_access]\n"
               'base_url = "http://localhost:59795/v1"\n')
    channels.clear_config_cache()
    plain = channels.summarize([session("claude-sonnet-4-6", tokens=100),
                               session("gemini-3.5-pro", source="gemini", agent="gemini", tokens=100)])
    with_unknown = channels.summarize([session("claude-sonnet-4-6", tokens=100),
                                      session("gemini-3.5-pro", source="gemini", agent="gemini", tokens=100),
                                      session("gpt-6.3-astra", source="codex", agent="codex", tokens=99999)])
    assert plain == with_unknown
    assert {row["id"]: row["share"] for row in plain} == {"official_subscription": 0.5, "official_api": 0.5}


# ---------------------------------------------------------------- B. 拿不准的宁愿不写


def test_empty_corpus_returns_empty(home):
    assert channels.summarize([]) == []


def test_single_channel_returns_empty(home):
    """高置信只判出一类 → `[]`：这台的配置只覆盖了一种接入方式，写「100% 官方 API」是编的。"""
    write_json(home, ".claude/settings.json", OFFICIAL_API_CLAUDE)
    channels.clear_config_cache()
    rows = channels.summarize([session("claude-sonnet-4-6", tokens=10), session("claude-opus-4-5", tokens=20)])
    assert rows == []


def test_no_evidence_returns_empty(home):
    """一类都判不出 → `[]`。"""
    assert channels.summarize([session("mystery-model-9", tokens=10)]) == []
    assert channels.summarize([session("mystery-model-9"), session("another-mystery")]) == []


def test_explicit_empty_metadata_is_undetermined(home):
    """显式 `{}` = 这台机器没有可用配置元数据；哪怕磁盘上有配置也不许偷偷借用。"""
    write_json(home, ".claude/settings.json", OFFICIAL_API_CLAUDE)
    channels.clear_config_cache()
    assert channels.classify(session("claude-sonnet-4-6", env={})) == channels.UNDETERMINED


def test_conflicting_configs_are_undetermined(home):
    """两份配置结论打架（settings 说官方、local 说中转）→ 拿不准。"""
    write_json(home, ".claude/settings.json", OFFICIAL_API_CLAUDE)
    write_json(home, ".claude/settings.local.json",
               {"env": {"ANTHROPIC_BASE_URL": "https://relay.example.com/v1"}})
    channels.clear_config_cache()
    assert channels.classify(session("claude-sonnet-4-6")) == channels.UNDETERMINED


# ---------------------------------------------------------------- D. 进程环境变量不作数


def test_process_env_base_url_does_not_change_the_result(three_kinds, monkeypatch):
    """进程里挂着 DEEPSEEK_BASE_URL / ANTHROPIC_BASE_URL（中转），结论必须一模一样。"""
    before = channels.summarize(three_sessions())
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://relay.example.com/v1")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://relay.example.com/v1")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://relay.example.com/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-proj-ENVONLYSECRET")
    after = channels.summarize(three_sessions())
    assert after == before
    assert "relay" in {row["id"] for row in after}  # 这条 relay 来自配置文件，不是来自环境变量
    assert channels.classify(session("claude-sonnet-4-6")) == "official_api"


def test_process_env_alone_is_not_evidence(home, monkeypatch):
    """空盘面 + 满环境变量：一类都判不出来，照旧 `[]`。"""
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ENVONLYSECRET")
    assert channels.classify(session("deepseek-v4", source="dsh", agent="dsh")) == channels.UNDETERMINED
    assert channels.summarize([session("deepseek-v4", source="dsh", agent="dsh", tokens=10)]) == []


# ---------------------------------------------------------------- 零域名 / 零 Key / 零账号


def test_output_has_no_domain_key_or_account(three_kinds):
    rows = channels.summarize(three_sessions())
    blob = json.dumps(rows, ensure_ascii=False) + str(rows)
    assert not re.search(r"https?://|\.com|\.cn|\.io\b|\.pro|\.example|sk-|ghp_|@", blob)
    assert "TESTSECRET" not in blob
    assert "relay.example.com" not in blob
    assert {row["id"] for row in rows} <= set(channels.CHANNEL_IDS)


def test_source_never_reads_process_env_and_has_no_silent_except():
    """工程纪律的静态自检：模块里不出现 os.environ，也没有 `except Exception: pass`。"""
    source = Path(channels.__file__).read_text(encoding="utf-8")
    code = "\n".join(line for line in source.splitlines() if not line.strip().startswith("#"))
    assert "os.environ" not in code
    assert not re.search(r"except\s+Exception\s*:\s*pass", code)
