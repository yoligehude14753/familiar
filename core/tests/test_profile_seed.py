# B3：新数据目录的默认值由配置档种子决定（profiles/*.toml [defaults] → core/BUILD_INFO.json 的 seed → config.toml 与 design/policies/*.toml）。
# 覆盖：open 档值 == DEFAULT_TOML；官方档 / internal 的种子落到新 config；老数据目录一个字都不动（升级用户保持原行为）；Windows / Mac 本机核恒免口令；
# install_core.sh 不再强写 auto_login；无关键、拼错键、改了类型的档被编译器拒绝。不连网。
from __future__ import annotations

import importlib.util
import json
import re
import sys
import tomllib
from pathlib import Path

import pytest

from pam.conf import config as cfgmod
from pam.conf import deploy_config, profile_seed
from pam.conf.config import DEFAULT_TOML, load_config

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("profiles_compile", ROOT / "profiles" / "compile.py")
compile_mod = importlib.util.module_from_spec(_spec)
sys.modules["profiles_compile"] = compile_mod
_spec.loader.exec_module(compile_mod)

# internal（治理版）与 parallel（并行版）两档由私有覆盖层注入，开源仓导出时不带这两个 toml：
# 关于它们的种子断言在导出仓里没有被测档，就地跳过；公开三档的种子断言照旧全跑。
NEEDS_INTERNAL_PROFILE = pytest.mark.skipif(not (ROOT / "profiles" / "internal.toml").is_file(),
                                           reason="治理版内部档不在开源仓（私有覆盖层注入）")
NEEDS_PARALLEL_PROFILE = pytest.mark.skipif(not (ROOT / "profiles" / "parallel.toml").is_file(),
                                           reason="并行版档不在开源仓（私有覆盖层注入）")


def seed_of(pid: str) -> dict:
    doc = compile_mod.load_toml(ROOT / "profiles" / f"{pid}.toml")
    compile_mod.validate_defaults(doc["defaults"])
    return compile_mod.core_seed(doc["defaults"])


@pytest.fixture(autouse=True)
def _real_engine_default(monkeypatch):
    monkeypatch.delenv("PAM__ENGINES__AUTOSETUP", raising=False)  # conftest 为不探真引擎设了 false；这里要看配置本身的值


def point_at(monkeypatch, tmp_path, pid: str) -> Path:
    f = tmp_path / "BUILD_INFO.json"
    f.write_text(json.dumps({"version": "0", "profile_id": pid, "seed": seed_of(pid)}), encoding="utf-8")
    monkeypatch.setenv(profile_seed.SEED_ENV, str(f))
    return f


def test_default_toml_is_the_open_profile():
    """没有随包 seed（开发树、测试）= DEFAULT_TOML 本身；它必须就是 open 档种子的值，不能悄悄漂开。"""
    raw = tomllib.loads(DEFAULT_TOML)
    for table, kv in seed_of("open")["config"].items():
        for k, v in kv.items():
            assert raw[table][k] == v, f"DEFAULT_TOML [{table}] {k} = {raw[table].get(k)!r}，open 档种子是 {v!r}"


def test_fresh_dir_without_seed_is_open(tmp_path, monkeypatch):
    monkeypatch.setenv(profile_seed.SEED_ENV, str(tmp_path / "nope.json"))
    c = load_config(tmp_path / "pam")
    assert c.auto_login is False and c.relay_auto is True and c.engine_autosetup is True
    assert c.include_machine_status is False and c.aha_radar_url == ""
    assert not (tmp_path / "pam" / "design").exists()


@pytest.mark.parametrize("pid,relay", [("open", True), ("official-cn", True), ("official-global", True)])  # 个人档一律自动连中继
def test_public_profiles_seed_new_dir(tmp_path, monkeypatch, pid, relay):
    point_at(monkeypatch, tmp_path, pid)
    root = tmp_path / "pam"
    c = load_config(root)
    assert (c.auto_login, c.relay_auto, c.engine_autosetup) == (False, relay, True)
    assert c.include_machine_status is False and c.aha_radar_url == ""
    assert (c.source_default_read, c.source_default_sync, c.media_text_default) == (False, False, False)
    assert c.exec_ask_all is True and c.images_cloud_default == "ask"
    assert c.modules["agent_ingest"] is True  # D5：只读扫描默认开；hooks 不在模块开关里，另由 agent_ingest.settings() 恒默认 false
    assert c.modules["diaries"] is False and c.modules["relationships"] is False
    pol = tomllib.loads((root / "design/policies/features.toml").read_text(encoding="utf-8"))
    assert pol == {"history": False}
    assert tomllib.loads((root / "design/policies/goals.toml").read_text(encoding="utf-8"))["history"]["pull"] is False
    assert tomllib.loads((root / "design/policies/self_improvement.toml").read_text(encoding="utf-8"))["studying"]["topics_enabled"] is False
    assert tomllib.loads((root / "design/policies/feed.toml").read_text(encoding="utf-8"))["first_screen"]["auto_start"] is False
    pro = tomllib.loads((root / "design/policies/proactive.toml").read_text(encoding="utf-8"))
    assert pro["enabled"] is True and pro["budget"]["tiers"] == {"few": 3, "normal": 6, "many": 12} and pro["categories"]["coldstart"] is True


@NEEDS_INTERNAL_PROFILE
def test_internal_profile_keeps_legacy_behaviour(tmp_path, monkeypatch):
    point_at(monkeypatch, tmp_path, "internal")
    root = tmp_path / "pam"
    c = load_config(root)
    assert c.auto_login is True and c.relay_auto is False and c.engine_autosetup is False
    assert c.include_machine_status is True
    assert (c.source_default_read, c.source_default_sync, c.media_text_default) == (True, True, True)
    assert c.exec_ask_all is False and c.images_cloud_default == "allow"
    assert c.share_link_ask is False and c.skill_install_ask is False
    assert c.modules["agent_ingest"] is True
    assert not (root / "design").exists(), "internal 不写任何策略覆盖：包内默认就是旧行为"


@NEEDS_PARALLEL_PROFILE
def test_parallel_profile_enables_agent_ingest_only_for_new_dir(tmp_path, monkeypatch):
    """日常版（parallel 档）新装默认开读其他 AI 工具会话，由档声明；已有 config.toml 的老安装不被改写。"""
    point_at(monkeypatch, tmp_path, "parallel")
    fresh_root = tmp_path / "fresh"
    assert load_config(fresh_root).modules["agent_ingest"] is True
    solo_text, _ = deploy_config.render_config("win-solo")
    assert tomllib.loads(solo_text)["modules"]["agent_ingest"] is True
    old_root = tmp_path / "old"
    old_root.mkdir()
    old_text = "[locale]\nlanguage = \"zh\"\n"
    (old_root / "config.toml").write_text(old_text, encoding="utf-8")
    assert load_config(old_root).modules.get("agent_ingest") is None
    assert (old_root / "config.toml").read_text(encoding="utf-8") == old_text


def test_existing_data_dir_is_never_rewritten(tmp_path, monkeypatch):
    """升级用户：config.toml 已存在（可能缺新键）→ 种子一个字都不写，缺键读成旧行为（exec_ask_all 例外：块 5 收口后缺键也读 true）。"""
    root = tmp_path / "pam"
    root.mkdir()
    old = "[locale]\nlanguage = \"zh\"\n"
    (root / "config.toml").write_text(old, encoding="utf-8")
    point_at(monkeypatch, tmp_path, "official-cn")
    c = load_config(root)
    assert (root / "config.toml").read_text(encoding="utf-8") == old
    assert not (root / "design").exists()
    assert c.auto_login is True and c.relay_auto is True and c.source_default_read is True  # 旧行为
    assert c.exec_ask_all is True  # 块 5 / 锁定决策 2A（B5b）：缺这个键也读 true，升级用户同样每条都问
    assert c.include_machine_status is True
    assert c.modules.get("agent_ingest") is None


@pytest.mark.parametrize("existing_setting, expected", [(None, True), ("true", True), ("false", False)])
def test_existing_feed_machine_status_preference_is_preserved(tmp_path, monkeypatch, existing_setting, expected):
    point_at(monkeypatch, tmp_path, "official-cn")
    config_path = tmp_path / "config.toml"
    existing_config = b"[feed]\nmax_units = 4\n"
    if existing_setting is not None:
        existing_config += f"include_machine_status = {existing_setting}\n".encode()
    config_path.write_bytes(existing_config)

    assert load_config(tmp_path).include_machine_status is expected
    assert config_path.read_bytes() == existing_config


def test_policy_seed_never_overwrites_existing_file(tmp_path, monkeypatch):
    point_at(monkeypatch, tmp_path, "open")
    p = tmp_path / "pam" / "design" / "policies"
    p.mkdir(parents=True)
    (p / "features.toml").write_text("history = true\n", encoding="utf-8")
    load_config(tmp_path / "pam")
    assert (p / "features.toml").read_text(encoding="utf-8") == "history = true\n"
    assert (p / "goals.toml").exists()


def test_seed_policy_keys_are_real_and_take_effect(tmp_path, monkeypatch):
    """写出的策略文件 Core 真读得到：design.policy 合并后拿到新装值。"""
    from pam.base import design

    point_at(monkeypatch, tmp_path, "open")
    root = tmp_path / "pam"
    load_config(root)
    design.configure(root / "design")
    try:
        assert design.policy("feed").get("first_screen.auto_start", True) is False
        assert design.policy("goals").get("history.pull", True) is False
        assert design.policy("self_improvement").get("studying.topics_enabled", True) is False
        assert design.policy("proactive").get("budget.tiers.normal", 0) == 6
    finally:
        design.configure(None)


@pytest.mark.parametrize("pid", ["open", "official-cn", "official-global"])
def test_weak_proactive_signals_and_phone_learn_off_for_new_dir(tmp_path, monkeypatch, pid):
    """M09 M21 M29–M32：新数据目录巡检不联网、notice / 新背景 / 外部信息不触发、开发会话不算新材料、手机自学习关；读的是 Core 合并后的策略。"""
    from pam.base import design

    point_at(monkeypatch, tmp_path, pid)
    root = tmp_path / "pam"
    load_config(root)
    design.configure(root / "design")
    try:
        pro = design.policy("proactive")
        assert pro.get("heartbeat.max_searches", 2) == 0
        assert pro.get("triggers.event_classes", None) == ["message", "order"]
        assert "session" not in pro.get("triggers.material_kinds", ["session"]) and "file" in pro.get("triggers.material_kinds", [])
        assert pro.get("triggers.kinds.background", True) is False and pro.get("triggers.kinds.feed", True) is False
        assert pro.get("triggers.kinds.event", False) is True and pro.get("triggers.kinds.material", False) is True  # 其余触发不动
        assert design.policy("tools").get("phone_knowledge.learn", True) is False
        assert design.policy("tools").get("phone_knowledge.enabled", False) is True
    finally:
        design.configure(None)


def test_old_dir_keeps_weak_signal_defaults(tmp_path, monkeypatch):
    """升级用户：已有 config.toml → 不写策略种子，上面几项仍是包内旧值（老用户不静默变）。"""
    from pam.base import design

    root = tmp_path / "pam"
    root.mkdir()
    (root / "config.toml").write_text("[locale]\nlanguage = \"zh\"\n", encoding="utf-8")
    point_at(monkeypatch, tmp_path, "official-cn")
    load_config(root)
    design.configure(root / "design")
    try:
        pro = design.policy("proactive")
        assert pro.get("heartbeat.max_searches", 0) == 2 and "notice" in pro.get("triggers.event_classes", [])
        assert pro.get("triggers.kinds.background", False) is True and design.policy("tools").get("phone_knowledge.learn", False) is True
    finally:
        design.configure(None)


@pytest.mark.parametrize("node", ["mac-solo", "win-solo"])
def test_solo_core_is_loopback_only_so_auto_login_stays_on(node):
    """本机壳连的独立核只听回环：新装 auto_login 默认关会让壳登不上，所以这类核恒写 true。"""
    new, _ = deploy_config.render_config(node)
    assert tomllib.loads(new)["auth"]["auto_login"] is True
    # 已有配置：缺键补 true（缺键本来读成 true），已经写了 false 的不动
    existing = DEFAULT_TOML.replace("auto_login = false", "auto_login = false")
    kept, _ = deploy_config.render_config(node, existing=existing)
    assert tomllib.loads(kept)["auth"]["auto_login"] is False
    stripped = re.sub(r"(?m)^auto_login = .*\n", "", existing)
    filled, _ = deploy_config.render_config(node, existing=stripped)
    assert tomllib.loads(filled)["auth"]["auto_login"] is True


def test_render_config_uses_seed_for_new_nodes(tmp_path, monkeypatch):
    point_at(monkeypatch, tmp_path, "official-cn")
    new, _ = deploy_config.render_config("own-box")
    assert tomllib.loads(new)["gateway"]["relay_auto"] is True


@pytest.mark.parametrize("node", ["mac-solo", "win-solo", "own-box"])
def test_deploy_initializes_both_config_and_policies(tmp_path, monkeypatch, node):
    point_at(monkeypatch, tmp_path, "official-cn")
    root = tmp_path / "pam"
    command = [node, "--config", str(root / "config.toml")]

    assert deploy_config.main(command) == 0
    assert load_config(root).include_machine_status is False
    override = root / "design/policies/feed.toml"
    assert tomllib.loads(override.read_text(encoding="utf-8"))["first_screen"]["auto_start"] is False

    override.write_text("[first_screen]\nauto_start = true\n", encoding="utf-8")
    assert deploy_config.main(command) == 0
    assert override.read_text(encoding="utf-8") == "[first_screen]\nauto_start = true\n"


def test_deploy_existing_config_does_not_backfill_new_policies(tmp_path, monkeypatch):
    point_at(monkeypatch, tmp_path, "official-cn")
    config_path = tmp_path / "config.toml"
    config_path.touch()

    assert deploy_config.main(["own-box", "--config", str(config_path)]) == 0
    assert not (tmp_path / "design").exists()


def test_failed_policy_seed_does_not_mark_install_initialized(tmp_path, monkeypatch):
    point_at(monkeypatch, tmp_path, "open")
    root = tmp_path / "pam"
    policy_directory = root / "design/policies"
    policy_directory.parent.mkdir(parents=True)
    policy_directory.touch()

    with pytest.raises(OSError):
        load_config(root)
    assert not (root / "config.toml").exists()

    policy_directory.unlink()
    load_config(root)
    assert (policy_directory / "proactive.toml").exists()


def test_read_only_fresh_config_uses_packaged_defaults_without_writing(tmp_path, monkeypatch):
    point_at(monkeypatch, tmp_path, "official-global")
    root = tmp_path / "pam"

    cfg = load_config(root, write_default=False)

    assert cfg.relay_auto is True
    assert cfg.include_machine_status is False
    assert not root.exists()


@pytest.mark.parametrize("script", ["core/scripts/install_core.sh", "cli/data/install_core.sh"])
@pytest.mark.parametrize("no_relay_requested, expected", [("0", True), ("1", False)])
def test_installer_respects_explicit_no_relay_without_enabling_auto_login(tmp_path, script, no_relay_requested, expected):
    import subprocess

    source = (ROOT / script).read_text(encoding="utf-8")
    configure = source.split("set_cfg_py='", 1)[1].split("'\nCFG_RELAY", 1)[0]
    config_path = tmp_path / "config.toml"
    config_path.write_text("[gateway]\nrelay_auto = true\n", encoding="utf-8")

    subprocess.run([sys.executable, "-c", configure, str(config_path), "", "unused", "18820", "own-box",
                    "127.0.0.1", no_relay_requested], check=True)

    assert load_config(tmp_path).relay_auto is expected
    configured = tomllib.loads(config_path.read_text(encoding="utf-8"))
    assert "auto_login" not in configured.get("auth", {})


def test_profile_id_reads_build_info(tmp_path, monkeypatch):
    point_at(monkeypatch, tmp_path, "official-global")
    assert cfgmod.profile_id() == "official-global"
    monkeypatch.setenv(profile_seed.SEED_ENV, str(tmp_path / "nope.json"))
    assert cfgmod.profile_id() == ""


def test_write_build_info_roundtrip(tmp_path):
    import subprocess

    out = compile_mod.HERE / "out"
    out.mkdir(exist_ok=True)
    assert compile_mod.main(["--profile", "open", "--quiet", "--out", str(tmp_path)]) == 0
    f = tmp_path / "BUILD_INFO.json"
    subprocess.run([sys.executable, str(ROOT / "scripts/lib/write_build_info.py"), str(f), "--version", "1.2.3", "--sha", "abc", "--url-scheme", "familiar",
                    "--profile-json", str(tmp_path / "open.json")], check=True)
    info = json.loads(f.read_text(encoding="utf-8"))
    assert info["version"] == "1.2.3" and info["profile_id"] == "open" and info["seed"] == seed_of("open")
    assert info["core_update_channel"] == "src"
    assert profile_seed.packaged_seed(f) == seed_of("open") and profile_seed.profile_id(f) == "open"


@pytest.mark.parametrize("core", [{}, {"ota_channel": 1}], ids=["缺 core", "ota_channel 不是字符串"])
def test_write_build_info_rejects_profile_without_core_channel(tmp_path, core):
    """本提交之前编译出来的配置档没有 core 键：要报中文错、返回 2，而不是 KeyError 崩掉（BUILD_INFO 不写半份）。"""
    import subprocess

    prof = {"id": "official-cn", "core_seed": {"config": {}}, **core}
    pj = tmp_path / "official-cn.json"
    pj.write_text(json.dumps(prof, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "BUILD_INFO.json"
    p = subprocess.run([sys.executable, str(ROOT / "scripts/lib/write_build_info.py"), str(out), "--version", "1.2.3", "--sha", "abc",
                        "--profile-json", str(pj)], capture_output=True, text=True)
    assert p.returncode == 2, p.stderr
    assert "不是编译好的配置档（缺 core.ota_channel）" in p.stderr
    assert "Traceback" not in p.stderr
    assert not out.exists()


def _doc(pid="open"):
    return compile_mod.load_toml(ROOT / "profiles" / f"{pid}.toml")


def test_compiler_rejects_bad_seed_keys():
    d = _doc()["defaults"]
    for patch, why in [
        (lambda x: x["policies"].setdefault("feed", {}).__setitem__("no_such_key", True), "不存在的策略键"),
        (lambda x: x["policies"].__setitem__("no_such_domain", {"a": 1}), "不存在的策略文件"),
        (lambda x: x["policies"]["proactive"].__setitem__("enabled", "yes"), "类型不一致"),
        (lambda x: x["modules"].__setitem__("no_such_module", True), "注册表里没有的模块"),
        (lambda x: x["modules"].__setitem__("chat", False), "基础模块不能关"),
        (lambda x: x["modules"].__setitem__("agent_ingest", False), "agent_ingest 只能由 [defaults.agent_ingest] 决定"),
        (lambda x: x["auth"].__setitem__("auto_login", "no"), "auto_login 要布尔"),
        (lambda x: x["feed"].__setitem__("include_machine_status", "no"), "include_machine_status 要布尔"),
        (lambda x: x.pop("gateway"), "缺 [defaults.gateway]"),
    ]:
        import copy

        bad = copy.deepcopy(d)
        patch(bad)
        with pytest.raises(compile_mod.ProfileError):
            compile_mod.validate_defaults(bad)
            pytest.fail(why)


@NEEDS_INTERNAL_PROFILE
def test_internal_gateway_defaults_match_variant_switches():
    """internal 的新装种子与 mac.gov / windows.gov 的每次启动强制开关不能各说各话。"""
    doc = _doc("internal")
    for plat in ("mac", "windows"):
        v = doc[plat]["gov"]
        assert v["relay_auto"] == doc["defaults"]["gateway"]["relay_auto"]
        assert v["engine_autosetup"] == doc["defaults"]["engines"]["autosetup"]


def test_non_open_profile_cannot_use_daily_core_channel():
    doc = compile_mod.load_toml(ROOT / "profiles" / "official-cn.toml")
    doc["core"]["ota_channel"] = "src"
    with pytest.raises(compile_mod.ProfileError, match="core-src"):
        compile_mod.validate(doc, "official-cn", complete=False)
