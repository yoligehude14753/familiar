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
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest

from pam.annual_report import census, channels, hardware_v3, persona_v3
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


@pytest.mark.parametrize("path", ["substrate", "strata-proxy", "sglang-proxy", "strata/v1", "sglang/v1"])
def test_loopback_path_is_not_engine_evidence(monkeypatch, path):
    from pam.model import compute_kind

    monkeypatch.setattr(compute_kind, "_managed_local_marker", lambda _: False)
    env = {"ANTHROPIC_BASE_URL": f"http://127.0.0.1:8080/{path}"}
    assert channels.classify(session("", env=env)) == channels.UNDETERMINED


def test_managed_local_marker_only_confirms_loopback(monkeypatch):
    from pam.model import compute_kind

    def classify(url):
        return channels.classify(session("", env={"ANTHROPIC_BASE_URL": url}))

    url = "http://localhost/v1"
    monkeypatch.setattr(compute_kind, "_managed_local_marker", lambda _: False)
    assert classify(url) == channels.UNDETERMINED
    monkeypatch.setattr(compute_kind, "_managed_local_marker", lambda _: True)
    assert classify(url) == "local"
    assert classify("http://remote-lan.local/v1") == channels.UNDETERMINED
    assert classify("https://relay.example.com/v1") == "relay"


def _five_codex_sessions(home, models, *, remote):
    rows = []
    for day in range(1, 6):
        start = datetime(2026, 3, day, 2, tzinfo=timezone.utc).timestamp()
        path = f"/sessions/{day}.jsonl"
        row = Session(source="codex", agent="codex", session_id=str(day), model=models[-1],
                      path=f"node:otherpc:{path}" if remote else path, started_at=start, ended_at=start + 60)
        for model in models:
            row.push_slice(Usage(input=500, output=50), model=model)
        rows.append(row)
    return _aggregate_codex(home, rows)


def _aggregate_codex(home, rows):
    return census._aggregate(
        rows, year=2026, zone=timezone.utc, tz_name="UTC", language="zh", home=home,
        generated_at="2026-12-31T00:00:00+00:00", files=len(rows), bytes_=0, elapsed_ms=0, empty_note="",
    )


def test_remote_sessions_never_use_host_config_or_managed_marker(home, monkeypatch):
    from pam.model import compute_kind

    url = "http://127.0.0.1:18099/v1"
    write_toml(home, ".codex/config.toml",
               f'model_provider = "engine"\n[model_providers.engine]\nbase_url = "{url}"\n')
    load = Mock(wraps=channels.load_agent_configs)
    marker = Mock(return_value=True)
    monkeypatch.setattr(channels, "load_agent_configs", load)
    monkeypatch.setattr(compute_kind, "_managed_local_marker", marker)

    data = _five_codex_sessions(home, ["gpt-5.4"], remote=True)
    assert data["persona_signals"]["local_model_sessions_all"] == 0
    assert data["persona_signals"]["local_model_sessions"] == 0
    assert hardware_v3.build_hardware(data)["facts"][0] == ["显存", "32 GB"]
    remote = {"model": "gpt-5.4", "source_path": "node:otherpc:/sessions/1.jsonl"}
    assert channels.classify(remote, env={"OPENAI_BASE_URL": url}) == channels.UNDETERMINED
    assert channels.classify({"is_remote": True, "base_url": url}) == channels.UNDETERMINED
    assert channels.classify({**remote, "base_url": "http://localhost:11434/v1"}) == "local"
    assert channels.classify({**remote, "base_url": "https://relay.example.com/v1"}) == "relay"
    load.assert_not_called()
    marker.assert_not_called()
    assert channels.classify(session("gpt-5.4", source="codex", agent="codex")) == "local"
    marker.assert_called_once_with(url)


def test_aggregate_device_survives_reconstruction_without_host_inference(home, monkeypatch):
    from pam.agent_ingest import aggregate
    from pam.model import compute_kind

    from .test_usage_ingest_aggregate import _agg_payload, _agg_session, _agg_slice, _aggregate_db, _session_key

    url = "http://127.0.0.1:18099/v1"
    write_toml(home, ".codex/config.toml",
               f'model_provider = "engine"\n[model_providers.engine]\nbase_url = "{url}"\n')
    load, marker = Mock(wraps=channels.load_agent_configs), Mock(return_value=True)
    monkeypatch.setattr(channels, "load_agent_configs", load)
    monkeypatch.setattr(compute_kind, "_managed_local_marker", marker)
    model = "gpt-5.4"
    rows = []
    for day in range(1, 6):
        key = _session_key(str(day))
        start = datetime(2026, 3, day, 2, tzinfo=timezone.utc).timestamp()
        row = _agg_session(key, source="codex", model=model, slices=[_agg_slice(key, model=model)])
        rows.append(row | {"started_at": start, "ended_at": start + 60})
    with closing(_aggregate_db(home)) as db:
        # apply 通过 aggregate._session 校验，active_sessions 从设备作用域补回 device_id。
        payload = _agg_payload("otherpc", generation="otherpc-1", sessions=rows, sources=("codex",))
        payload["coverage"]["sessions"] = len(rows)
        aggregate.apply(db, payload, expected_device="otherpc")
        records, complete, _, failed = census._usage_aggregate_snapshot_full(db, 2026)
    assert complete and not failed and len(records) == 5
    assert all(r["device_id"] == "otherpc" for r in records)
    sessions = census._usage_sessions_from_records(records)
    assert len(sessions) == 5 and all(census._remote_device(s) == "otherpc" for s in sessions)
    assert all(channels.classify(s) == channels.UNDETERMINED for s in sessions)
    data = _aggregate_codex(home, sessions)
    assert data["persona_signals"]["local_model_sessions_all"] == data["persona_signals"]["local_model_sessions"] == 0
    assert hardware_v3.build_hardware(data)["facts"][0] == ["显存", "32 GB"]
    load.assert_not_called()
    marker.assert_not_called()


def _codex_night_rows(home, model, days, tail_year=None):
    from pam.agent_ingest.sources import BY_ID
    from pam.annual_report.parsers import codex

    from .test_token_qa import snapshot

    rows = []
    for day in range(1, days + 1):
        start = f"2026-03-{day:02d}T02:00:00Z"
        events = [
            {"timestamp": start, "type": "session_meta", "payload": {"id": f"{model}-{day}", "source": "cli"}},
            {"timestamp": start, "type": "turn_context", "payload": {"model": model}},
            snapshot(500, 500, timestamp=start),
        ]
        if tail_year:
            events.append({"timestamp": f"{tail_year}-03-{day:02d}T02:01:00Z", "type": "turn_context",
                           "payload": {"model": "ollama/example:8b"}})
        path = write(home, f"sessions/{day}.jsonl", "".join(json.dumps(e) + "\n" for e in events))
        row, = codex.parse(BY_ID["codex"], path, year=2026, tz=timezone.utc)
        assert [piece.model for piece in row.slices] == [model]
        rows.append(row)
    return rows


@pytest.mark.parametrize("tail_year", [2026, 2027])
def test_codex_usage_less_local_context_does_not_override_real_gpt_slices(home, tail_year):
    rows = _codex_night_rows(home, "gpt-5.4", 5, tail_year)
    data = _aggregate_codex(home, rows)
    assert data["sessions"]["total"] == 5
    assert data["persona_signals"]["local_model_sessions_all"] == data["persona_signals"]["local_model_sessions"] == 0
    assert hardware_v3.build_hardware(data)["facts"][0] == ["显存", "32 GB"]


@pytest.mark.parametrize("endpoint", ["config", "session", "env", None])
def test_real_night_slices_use_their_endpoint_and_ignore_unmetered_model_changes(home, endpoint):
    url = "http://127.0.0.1:11434/v1"
    if endpoint == "config":
        write_toml(home, ".codex/config.toml",
                   f'model_provider = "engine"\n[model_providers.engine]\nbase_url = "{url}"\n')
    rows = _codex_night_rows(home, "qwen3" if endpoint else "gpt-5.4", 9, None if endpoint else 2026)
    for row in rows:
        if endpoint == "session":
            row.base_url = url
        elif endpoint == "env":
            row.env = {"OPENAI_BASE_URL": url}
    data = _aggregate_codex(home, rows)
    signals = data["persona_signals"]
    assert data["sessions"]["total"] == 9
    counts = (signals["local_model_sessions_all"], signals["local_model_sessions"], signals["local_model_nights"])
    assert counts == ((9, 9, 9) if endpoint else (0, 0, 0))
    assert (persona_v3.build_persona(data)["id"] == "NIGHT_DEPLOY") is bool(endpoint)
    assert hardware_v3.build_hardware(data)["facts"][0] == ["显存", "96 GB" if endpoint else "32 GB"]


@pytest.mark.parametrize("remote", [False, True])
@pytest.mark.parametrize(("models", "night_count"), [
    (["ollama/example:8b", "gpt-5.4"], 0),
    (["gpt-5.4", "ollama/example:8b"], 5),
    (["ollama/example:8b", "ollama/second:7b", "gpt-5.4"], 0),
])
def test_any_local_slice_counts_once_without_changing_night_persona(home, remote, models, night_count):
    data = _five_codex_sessions(home, models, remote=remote)
    signals = data["persona_signals"]
    assert signals["local_model_sessions_all"] == 5
    assert signals["local_model_sessions"] == signals["local_model_nights"] == night_count
    assert hardware_v3.build_hardware(data)["facts"][0] == ["显存", "96 GB"]


def test_relay_model_size_is_not_evidence_of_a_local_slice(home):
    relay = "openrouter/meta-llama/llama-3.1-70b-instruct"
    assert channels.classify(session(relay)) == "relay"
    for models in ([relay, "gpt-5.4"], ["gpt-5.4", relay]):
        data = _five_codex_sessions(home, models, remote=True)
        assert data["persona_signals"]["local_model_sessions_all"] == 0
        assert hardware_v3.build_hardware(data)["facts"][0] == ["显存", "32 GB"]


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
