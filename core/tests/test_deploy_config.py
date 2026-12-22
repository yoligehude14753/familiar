# 部署配置渲染：按节点生成 providers、替换旧段、保留其余配置、幂等；不连接远端。
# 用法：uv run pytest -q tests/test_deploy_config.py
# 依赖：pam.conf.deploy_config、pam.config
import json
import tomllib
from pathlib import Path

import pytest

from pam.conf import profile_seed
from pam.conf.config import DEFAULT_TOML, QWEN, load_config
from pam.conf.deploy_config import host_providers, main, parse_peer, render_config, set_locale


def _providers(text):
    return tomllib.loads(text).get("providers")


def test_heyi_uses_local_strata_then_daheng_backup():
    text, warns = render_config("heyi")
    assert _providers(text) == [
        {"name": "heyi-qwen-local", "base_url": "http://127.0.0.1:18099/v1", "token_file": "", "models": [QWEN]},
        {"name": "daheng-qwen-backup", "base_url": "http://127.0.0.1:18098/v1", "token_file": "", "models": [QWEN]},
    ]
    assert "18792" not in text and "18790" not in text
    assert any("model-relay" in w for w in warns)
    assert tomllib.loads(text)["model_options"][QWEN] == {"chat_template_kwargs": {"enable_thinking": False}}


def test_daheng_uses_own_strata_then_heyi_tunnel():
    text, _ = render_config("daheng", tunnel_ok=True)
    assert _providers(text) == [
        {"name": "daheng-qwen-local", "base_url": "http://127.0.0.1:18099/v1", "token_file": "", "models": [QWEN]},
        {"name": "heyi-qwen-tunnel", "base_url": "http://127.0.0.1:18792/v1", "token_file": "", "models": [QWEN]},
    ]
    assert "18790" not in text


def test_daheng_without_tunnel_still_has_own_model():
    text, _ = render_config("daheng", tunnel_ok=False)
    assert [p["name"] for p in _providers(text)] == ["daheng-qwen-local"]


def test_replaces_old_providers_keeps_other_edits_and_idempotent(tmp_path):
    old = DEFAULT_TOML.replace("max_steps = 64", "max_steps = 7")
    once, _ = render_config("heyi", existing=old)
    twice, _ = render_config("heyi", existing=once)
    assert once == twice
    assert len(_providers(once)) == 2 and tomllib.loads(once)["agent"]["max_steps"] == 7
    swapped, _ = render_config("daheng", tunnel_ok=False, existing=once)
    assert [p["name"] for p in _providers(swapped)] == ["daheng-qwen-local"] and render_config("heyi", existing=swapped)[0] == once


def test_peer_models_from_group_config_go_before_ssh_fallback():
    peers = [parse_peer("heyi=https://model-heyi.example.com/v1/"), parse_peer("daheng=https://model-daheng.example.com/v1")]
    text, _ = render_config("heyi", peers=peers, peer_token_file="~/t/peer.token", probe_timeout_s=6)
    assert _providers(text) == [
        {"name": "heyi-qwen-local", "base_url": "http://127.0.0.1:18099/v1", "token_file": "", "models": [QWEN]},
        {"name": "daheng-qwen-peer", "base_url": "https://model-daheng.example.com/v1", "token_file": "~/t/peer.token", "models": [QWEN]},
        {"name": "daheng-qwen-backup", "base_url": "http://127.0.0.1:18098/v1", "token_file": "", "models": [QWEN]},
    ]  # 本机那条 heyi=… 被跳过
    assert tomllib.loads(text)["net"]["probe_timeout_s"] == 6
    text2, _ = render_config("daheng", tunnel_ok=False, peers=peers, existing=text)
    assert [p["name"] for p in _providers(text2)] == ["daheng-qwen-local", "heyi-qwen-peer"]
    assert render_config("daheng", tunnel_ok=False, peers=peers, existing=text2)[0] == text2


@pytest.mark.parametrize("spec", ["daheng", "=https://x/v1", "daheng=ftp://x"])
def test_bad_peer_spec_rejected(spec):
    with pytest.raises(ValueError):
        parse_peer(spec)


def test_cli_peer_model_and_token(tmp_path):
    cfg = tmp_path / "config.toml"
    assert main(["heyi", "--config", str(cfg), "--peer-model", "daheng=https://m.example.com/v1",
                 "--peer-token-file", str(tmp_path / "peer.token"), "--probe-timeout", "6"]) == 0
    c = load_config(tmp_path)
    assert [p.name for p in c.providers] == ["heyi-qwen-local", "daheng-qwen-peer", "daheng-qwen-backup"]
    assert c.providers[1].token_file == tmp_path / "peer.token" and c.probe_timeout_s == 6


def test_cli_writes_loadable_config(tmp_path):
    cfg = tmp_path / "config.toml"
    assert main(["daheng", "--tunnel", "yes", "--config", str(cfg)]) == 0
    c = load_config(tmp_path)
    assert [p.base_url for p in c.providers] == ["http://127.0.0.1:18099/v1", "http://127.0.0.1:18792/v1"] and c.providers[0].token_file is None
    before = cfg.read_text()
    main(["daheng", "--tunnel", "yes", "--config", str(cfg)])
    assert cfg.read_text() == before
    main(["daheng", "--tunnel", "no", "--config", str(cfg)])
    assert [p.base_url for p in load_config(tmp_path).providers] == ["http://127.0.0.1:18099/v1"]


@pytest.mark.parametrize("node", ["mac-solo", "win-solo", "srv-a"])
@pytest.mark.parametrize("existing, expected", [
    pytest.param(None, False, id="absent"),
    pytest.param("", True, id="empty"),
    pytest.param("  \n\t\n", True, id="whitespace"),
    pytest.param("[feed]\nmax_units = 4\n", True, id="missing-key"),
    pytest.param("[feed]\ninclude_machine_status = true\n", True, id="explicit-true"),
    pytest.param("[feed]\ninclude_machine_status = false\n", False, id="explicit-false"),
])
def test_cli_preserves_feed_machine_status(node, existing, expected, tmp_path, monkeypatch):
    monkeypatch.setenv(profile_seed.SEED_ENV, str(tmp_path / "missing-build-info.json"))
    config_path = tmp_path / "config.toml"
    if existing is not None:
        config_path.write_text(existing, encoding="utf-8")
        assert load_config(tmp_path, write_default=False).include_machine_status is expected

    arguments = [node, "--config", str(config_path)]
    assert main(arguments) == 0
    rendered = config_path.read_text(encoding="utf-8")
    assert tomllib.loads(rendered)["feed"]["include_machine_status"] is expected
    assert load_config(tmp_path, write_default=False).include_machine_status is expected
    assert main(arguments) == 0
    assert config_path.read_text(encoding="utf-8") == rendered


def test_cli_rejects_malformed_config_before_replacing_providers(tmp_path):
    config_path = tmp_path / "config.toml"
    malformed = '[[providers]]\nname = "unterminated\n'
    config_path.write_text(malformed, encoding="utf-8")

    with pytest.raises(tomllib.TOMLDecodeError):
        main(["srv-a", "--config", str(config_path)])
    assert config_path.read_text(encoding="utf-8") == malformed


def test_cli_missing_config_uses_packaged_feed_seed(tmp_path, monkeypatch):
    seed_path = tmp_path / "BUILD_INFO.json"
    seed_path.write_text(json.dumps({"seed": {"config": {"feed": {"include_machine_status": True}}}}), encoding="utf-8")
    monkeypatch.setenv(profile_seed.SEED_ENV, str(seed_path))
    config_path = tmp_path / "config.toml"

    assert main(["srv-a", "--config", str(config_path)]) == 0
    assert tomllib.loads(config_path.read_text(encoding="utf-8"))["feed"]["include_machine_status"] is True


def test_cli_default_is_no_tunnel(monkeypatch, capsys):
    """O07：命令行不说有隧道就没有（自己的服务器没有 18792 那条转发）；内部部署由 deploy_core.sh 显式传 --tunnel。"""
    monkeypatch.delenv("PAM_NO_TUNNEL", raising=False)
    assert main(["srv-x"]) == 0
    out = capsys.readouterr().out
    assert "local-qwen" in out and "18792" not in out
    assert main(["srv-x", "--tunnel", "yes"]) == 0
    assert "upstream-qwen-tunnel" in capsys.readouterr().out
    sh = (Path(__file__).resolve().parents[1] / "scripts" / "deploy_core.sh").read_text(encoding="utf-8")
    assert sh.count("deploy_config") >= 2 and all("--tunnel" in ln for ln in sh.splitlines() if "-m pam.conf.deploy_config" in ln)


def test_other_node_gets_local_strata_and_optional_tunnel():
    providers, _ = host_providers("srv-a", tunnel_ok=True)
    assert [p["base_url"] for p in providers] == ["http://127.0.0.1:18099/v1", "http://127.0.0.1:18792/v1"]
    assert [p["base_url"] for p in host_providers("srv-a", tunnel_ok=False)[0]] == ["http://127.0.0.1:18099/v1"]
    with pytest.raises(ValueError):
        render_config("--bad")


@pytest.mark.parametrize("argv,env", [(["generic", "--no-tunnel"], None), (["generic"], "1")])
def test_cli_no_tunnel_flag_and_env(argv, env, monkeypatch, capsys):
    """install_core.sh 用 --no-tunnel / PAM_NO_TUNNEL=1：用户自己的机器没有 18792 隧道。"""
    if env:
        monkeypatch.setenv("PAM_NO_TUNNEL", env)
    else:
        monkeypatch.delenv("PAM_NO_TUNNEL", raising=False)
    assert main(argv) == 0
    out = capsys.readouterr().out
    assert "local-qwen" in out and "upstream-qwen-tunnel" not in out


def test_set_locale_replace_insert_append_idempotent(tmp_path):
    assert tomllib.loads(set_locale(DEFAULT_TOML, "en"))["locale"]["language"] == "en"  # 替换默认 zh
    once = set_locale(DEFAULT_TOML, "en")
    assert set_locale(once, "en") == once
    assert tomllib.loads(set_locale("[locale]\n# 注释\n", "en"))["locale"]["language"] == "en"  # 有段无行
    assert tomllib.loads(set_locale('[agent]\nmax_steps = 3\n', "zh")) == {"agent": {"max_steps": 3}, "locale": {"language": "zh"}}  # 追加
    with pytest.raises(ValueError):
        set_locale(DEFAULT_TOML, "auto")
    cfg = tmp_path / "config.toml"
    assert main(["heyi", "--locale", "en", "--config", str(cfg)]) == 0
    assert load_config(tmp_path).language == "en"
    main(["heyi", "--config", str(cfg)])  # 不带 --locale 不改
    assert load_config(tmp_path).language == "en"


def test_share_relay_from_group_config(tmp_path):
    """HA_SHARE_RELAY_URL → familiar.env 的 PAM_SHARE_RELAY_URL（取第一个、去尾斜杠）；不给就不改；config.toml 里不再有地址；模块开关不动；重复跑无变化。"""
    import tomllib

    from pam.conf import familiar_env

    cfg, env = tmp_path / "config.toml", tmp_path / "familiar.env"
    assert main(["heyi", "--config", str(cfg)]) == 0
    assert not env.exists()  # 没给通道：不碰 familiar.env
    assert main(["heyi", "--config", str(cfg), "--share-relay", "https://share.example.com/ https://share2.example.com"]) == 0
    assert familiar_env.explicit("PAM_SHARE_RELAY_URL", tmp_path) == "https://share.example.com"
    d = tomllib.loads(cfg.read_text())
    assert "relay_url" not in d.get("compute_share", {}) and "compute_share" not in d.get("modules", {})  # 开关仍由用户在设置里开
    once = env.read_text()
    assert main(["heyi", "--config", str(cfg), "--share-relay", "https://share.example.com"]) == 0
    assert env.read_text() == once
    assert main(["heyi", "--config", str(cfg)]) == 0  # 组配置没填：保留已有值
    assert familiar_env.explicit("PAM_SHARE_RELAY_URL", tmp_path) == "https://share.example.com"
    assert oct(env.stat().st_mode & 0o777) == "0o600"


def test_familiar_env_flags_write_relay_and_token_and_validate(tmp_path):
    from pam.conf import familiar_env
    from pam.conf.deploy_config import render_familiar_env

    cfg = tmp_path / "config.toml"
    assert main(["mac-solo", "--config", str(cfg), "--relay-url", "https://relay.example.com/", "--relay-join-token", " k-1 "]) == 0
    assert familiar_env.explicit("PAM_RELAY_URL", tmp_path) == "https://relay.example.com"
    assert familiar_env.explicit("PAM_RELAY_JOIN_TOKEN", tmp_path) == "k-1"
    assert "relay_suggest" not in cfg.read_text() and "relay_join_token" not in cfg.read_text()  # 旧的 config.toml 写法没了
    for kw in ({"relay_url": "ftp://x"}, {"relay_join_token": "has space"}, {"share_relay": "share.example.com"}):
        with pytest.raises(ValueError):
            render_familiar_env("", **kw)


def test_engine_override_upstream_roundtrip(tmp_path, capsys):
    """install_core.sh 把探测到的引擎写成 provider：模型名不同走 upstream，load_config 能读回；--no-engine 写空列表。"""
    cfg = tmp_path / "config.toml"
    assert main(["own-box", "--engine-url", "http://127.0.0.1:11434/v1/", "--engine-model", "qwen2.5:7b",
                 "--engine-kind", "ollama", "--config", str(cfg)]) == 0
    c = load_config(tmp_path)
    assert [(p.name, p.base_url, p.models, p.upstream) for p in c.providers] == [
        ("local-ollama", "http://127.0.0.1:11434/v1", [QWEN], {QWEN: "qwen2.5:7b"})]
    assert c.upstream_of(QWEN) == "qwen2.5:7b"
    assert main(["own-box", "--engine-url", "http://127.0.0.1:18099/v1", "--engine-model", QWEN, "--config", str(cfg)]) == 0
    assert "upstream" not in cfg.read_text()
    assert main(["own-box", "--no-engine", "--config", str(cfg)]) == 0
    assert load_config(tmp_path).providers == []
    with pytest.raises(SystemExit):
        main(["daheng", "--no-engine"])


def test_other_users_node_gets_peer_models():
    peers = [parse_peer("srv-a=https://model-srv-a.example.com/v1"), parse_peer("srv-b=https://model-srv-b.example.com/v1")]
    provs, _ = host_providers("srv-b", tunnel_ok=False, peers=peers)
    assert [(p["name"], p["base_url"]) for p in provs] == [
        ("local-qwen", "http://127.0.0.1:18099/v1"), ("srv-a-qwen-peer", "https://model-srv-a.example.com/v1")]


def test_linux_solo_is_a_standalone_core_too(tmp_path):
    """D3/D4 + C06：Linux 桌面壳（windows/scripts/build_linux.mjs 打的包）的本机核叫 linux-solo，
    与 mac-solo / win-solo 同一个口径：providers 留空、只听回环、免登录恒开、不写公网 / 中继入口。"""
    from pam.conf.deploy_config import SOLO_NODES, SOLO_PORT

    assert SOLO_NODES == ("mac-solo", "win-solo", "linux-solo")
    provs, warns = host_providers("linux-solo")
    assert provs == [] and warns == []
    text, warns = render_config("linux-solo", port=SOLO_PORT)
    assert not warns
    raw = tomllib.loads(text)
    assert raw["gateway"]["core_id"] == "linux-solo" and raw["gateway"]["port"] == SOLO_PORT
    assert raw["gateway"]["hosts"] == ["127.0.0.1"] and raw["gateway"]["lan_auto"] is True
    assert raw["gateway"]["relay_url"] == "" and raw["auth"]["auto_login"] is True
    assert render_config("linux-solo", existing=text, port=SOLO_PORT)[0] == text  # 幂等
    cfg = tmp_path / "config.toml"
    assert main(["linux-solo", "--config", str(cfg), "--port", str(SOLO_PORT)]) == 0
    assert load_config(tmp_path).core_id == "linux-solo"


def test_mac_solo_standalone_no_ha_no_providers(tmp_path):
    """情况 D「在这台 Mac 上运行」：mac-solo 不要 ha.toml、providers 留空、只听回环、不开公网 / 中继；幂等且 load_config 能读。"""
    from pam.conf.deploy_config import SOLO_NODE, SOLO_PORT
    text, warns = render_config(SOLO_NODE, port=SOLO_PORT, web_dir="/Applications/Familiar.app/Contents/Resources/Core/web")
    raw = tomllib.loads(text)
    assert not warns and _providers(text) == []
    assert raw["gateway"]["hosts"] == ["127.0.0.1"] and raw["gateway"]["port"] == SOLO_PORT
    assert raw["gateway"]["core_id"] == SOLO_NODE and raw["gateway"]["public_url"] == f"http://127.0.0.1:{SOLO_PORT}"
    assert raw["gateway"]["internet_url"] == "" and raw["gateway"]["relay_url"] == ""
    assert raw["gateway"]["web_dir"].endswith("/Core/web")
    assert raw["modules"]["desk_hybrid"] is False
    assert "desktop" not in raw or "cloud_urls" not in raw.get("desktop", {})
    assert render_config(SOLO_NODE, existing=text, port=SOLO_PORT, web_dir=raw["gateway"]["web_dir"])[0] == text
    cfg = tmp_path / "config.toml"
    assert main([SOLO_NODE, "--config", str(cfg), "--port", str(SOLO_PORT), "--locale", "en"]) == 0
    c = load_config(tmp_path)
    assert c.providers == [] and c.auto_login is True


def test_win_solo_standalone_like_mac_solo(tmp_path):
    """Windows「在这台电脑上运行」：参数同 windows/src/local-core.ts prepareCommand；壳的健康检查要 core_id == win-solo、role 可服务。"""
    from pam.conf.deploy_config import SOLO_PORT
    cfg = tmp_path / "config.toml"
    web = str(tmp_path / "web")
    assert main(["win-solo", "--config", str(cfg), "--port", str(SOLO_PORT), "--web-dir", web, "--locale", "zh"]) == 0
    text = cfg.read_text()
    raw = tomllib.loads(text)
    assert _providers(text) == [] and "18099" not in text and "18792" not in text
    assert raw["gateway"]["hosts"] == ["127.0.0.1"] and raw["gateway"]["port"] == SOLO_PORT
    assert raw["gateway"]["internet_url"] == "" and raw["gateway"]["relay_url"] == ""
    assert raw["gateway"]["public_url"] == f"http://127.0.0.1:{SOLO_PORT}" and raw["gateway"]["web_dir"] == web
    assert raw["modules"]["desk_hybrid"] is False
    assert raw["modules"]["agent_ingest"] is True  # D5：新装默认开只读扫描（不改任何工具的配置；hooks 另算）
    c = load_config(tmp_path)
    assert c.core_id == "win-solo" and c.core_role in ("primary", "hybrid", "local")
    assert c.providers == [] and c.gw_hosts == ["127.0.0.1"] and c.relay_url == ""
    assert main(["win-solo", "--config", str(cfg), "--port", str(SOLO_PORT), "--web-dir", web, "--locale", "zh"]) == 0
    assert cfg.read_text() == text


@pytest.mark.parametrize("node", ["win-solo", "mac-solo"])
@pytest.mark.parametrize("enabled", [False, True], ids=["official", "internal"])
def test_win_solo_agent_ingest_default_only_for_fresh_install(tmp_path, monkeypatch, node, enabled):
    """新安装读版本种子；已有配置及用户选择不被新版本覆盖。"""
    from pam.conf.deploy_config import SOLO_PORT

    seed = tmp_path / "build-info.json"
    seed.write_text(json.dumps({"seed": {"config": {"modules": {"agent_ingest": enabled}}}}))
    monkeypatch.setenv(profile_seed.SEED_ENV, str(seed))
    old = tmp_path / "old.toml"
    old.write_text('[locale]\nlanguage = "zh"\n')
    assert main([node, "--config", str(old), "--port", str(SOLO_PORT)]) == 0
    assert "agent_ingest" not in tomllib.loads(old.read_text()).get("modules", {})
    fresh = tmp_path / "fresh.toml"
    assert main([node, "--config", str(fresh), "--port", str(SOLO_PORT)]) == 0
    assert tomllib.loads(fresh.read_text())["modules"]["agent_ingest"] is enabled
    from pam.conf.tomledit import set_table_value

    fresh.write_text(set_table_value(fresh.read_text(), "modules", "agent_ingest", not enabled))
    assert main([node, "--config", str(fresh), "--port", str(SOLO_PORT)]) == 0
    assert tomllib.loads(fresh.read_text())["modules"]["agent_ingest"] is (not enabled)


def test_switches_written_only_when_given(tmp_path):
    from pam.conf.deploy_config import SOLO_NODE, SOLO_PORT
    base, _ = render_config(SOLO_NODE, port=SOLO_PORT)
    assert tomllib.loads(base)["engines"]["autosetup"] is True and tomllib.loads(base)["gateway"]["relay_auto"] is True  # 没有随包种子 = open 档：个人档默认自动连中继
    text, _ = render_config(SOLO_NODE, port=SOLO_PORT, engine_autosetup=False, relay_auto=False)
    raw = tomllib.loads(text)
    assert raw["engines"]["autosetup"] is False and raw["gateway"]["relay_auto"] is False
    assert render_config(SOLO_NODE, existing=text, port=SOLO_PORT, engine_autosetup=False, relay_auto=False)[0] == text
    again, _ = render_config(SOLO_NODE, existing=text, port=SOLO_PORT)
    assert tomllib.loads(again)["engines"]["autosetup"] is False  # 没给 = 不动
    flipped, _ = render_config(SOLO_NODE, existing=text, port=SOLO_PORT, engine_autosetup=True, relay_auto=True)
    assert tomllib.loads(flipped)["engines"]["autosetup"] is True and tomllib.loads(flipped)["gateway"]["relay_auto"] is True
    cfg = tmp_path / "config.toml"
    assert main([SOLO_NODE, "--config", str(cfg), "--port", str(SOLO_PORT), "--engine-autosetup", "false", "--relay-auto", "false"]) == 0
    c = load_config(tmp_path)
    assert c.engine_autosetup is False and c.relay_auto is False
