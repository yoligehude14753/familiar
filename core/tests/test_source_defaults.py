# B36（Q8 / Q11）+ D5：数据源新装默认关；读其他 AI 工具会话（agent_ingest）改成默认开**只读扫描**，但往 .claude / .codex / .cursor
# 里装会话结束回调（hooks）恒默认不装。老配置不变，用户点的导入不受影响，逐工具 / 全部开启。
# 这里直接走 load_config（新数据目录写的 config.toml），不用 conftest 的 app 夹具里恢复旧默认的那几行。
from __future__ import annotations

import asyncio
import tomllib

import pytest

from pam.agent_ingest import AgentIngest
from pam.agent_ingest.sources import AGENTS
from pam.conf.config import DEFAULT_TOML, load_config

SRC = "android.sms"


def fresh_cfg(tmp_path):
    return load_config(tmp_path / "pam-new")


def legacy_cfg(tmp_path):
    """升级用户的 config.toml：旧版默认模板，没有 [sources]、[modules] 里没有 agent_ingest"""
    d = tmp_path / "pam-old"
    d.mkdir()
    old = DEFAULT_TOML
    # 摘掉新增的两处（[sources] 段、agent_ingest 一行），就是升级前写下的文件
    a, b = old.index("[sources]"), old.index("[modules]")
    old = old[:a] + old[b:]
    old = old.replace("agent_ingest = true\n", "")
    assert "[sources]" not in old and "agent_ingest" not in tomllib.loads(old).get("modules", {})
    (d / "config.toml").write_text(old, encoding="utf-8")
    return load_config(d, write_default=False)


def test_fresh_data_dir_writes_defaults_off_but_agent_ingest_on(tmp_path):
    """新装：数据源默认关；agent_ingest 默认开（D5 只读扫描），这两件事各写各的，谁改了都不许带着对方一起翻。"""
    cfg = fresh_cfg(tmp_path)
    assert cfg.source_default_read is False and cfg.source_default_sync is False
    assert cfg.modules.get("agent_ingest") is True
    doc = tomllib.loads((tmp_path / "pam-new" / "config.toml").read_text(encoding="utf-8"))
    assert doc["sources"] == {"default_read": False, "default_sync": False, "media_text_default": False}
    assert doc["modules"]["agent_ingest"] is True


def test_legacy_config_keeps_old_behaviour(tmp_path):
    """升级不静默改：旧 config.toml 没有这两处，读成旧行为（登记即读、agent_ingest 按注册表默认开）"""
    cfg = legacy_cfg(tmp_path)
    assert cfg.source_default_read is True and cfg.source_default_sync is True
    assert "agent_ingest" not in cfg.modules


@pytest.mark.parametrize("which,expect", [("fresh", False), ("legacy", True)])
def test_register_source_default_follows_config(app, tmp_path, which, expect):
    app.cfg.source_default_read = app.cfg.source_default_sync = (fresh_cfg if which == "fresh" else legacy_cfg)(tmp_path).source_default_read
    r = app.ingest.register_source(SRC, platform="android", origin_kind="device")
    assert r["read_enabled"] is expect and r["sync_enabled"] is expect


def test_new_install_every_source_registers_off_but_user_import_stays_on(app, tmp_path):
    app.cfg.source_default_read = app.cfg.source_default_sync = fresh_cfg(tmp_path).source_default_read
    for src, plat, kind in (("android.sms", "android", "device"), ("mac.safari_history", "macos", "browser"),
                            ("windows.files", "windows", "file"), ("mac.mail", "macos", "mail")):
        r = app.ingest.register_source(src, platform=plat, origin_kind=kind)
        assert (r["read_enabled"], r["sync_enabled"]) == (False, False), src
    assert all(not r["read_enabled"] for r in app.ingest.sources())
    imp = app.ingest.register_source("import.paste.x1", platform="core", origin_kind="import")  # 用户自己点的导入：明确动作，登记即开
    assert imp["read_enabled"] is True


def test_new_install_agent_runtime_registers_read_only_on(app, tmp_path):
    """D5：别的 AI 工具运行时的会话（agent_runtime）默认开只读扫描——登记即读、同步跟着读；
    这只影响「读不读」，不碰任何工具的配置（hooks 见 test_source_defaults 里的 agent_on / settings 用例）。"""
    app.cfg.source_default_read = app.cfg.source_default_sync = fresh_cfg(tmp_path).source_default_read
    r = app.ingest.register_source("agent.claude", platform="core", origin_kind="agent_runtime")
    assert (r["read_enabled"], r["sync_enabled"]) == (True, True)


def test_upgrade_existing_rows_and_user_choices_not_touched(app, tmp_path):
    """老库里已有的行（当时的开关）原样保留；新默认只对之后新登记的来源"""
    app.cfg.source_default_read = app.cfg.source_default_sync = True
    app.ingest.register_source("android.sms", platform="android", origin_kind="device")
    app.ingest.register_source("android.photos", platform="android", origin_kind="device")
    app.ingest.set_switches("android.photos", read_enabled=False)
    app.cfg.source_default_read = app.cfg.source_default_sync = fresh_cfg(tmp_path).source_default_read  # 升级到新版：默认变关
    app.ingest.register_source("android.sms", platform="android", origin_kind="device", permission="granted")  # 老来源再登记
    assert app.ingest.get_source("android.sms")["read_enabled"] is True
    assert app.ingest.get_source("android.photos")["read_enabled"] is False
    new = app.ingest.register_source("android.call_log", platform="android", origin_kind="device")  # 新来源按新默认
    assert new["read_enabled"] is False
    app.ingest.set_switches("android.call_log", read_enabled=True)  # 用户后来开了：再登记不会被改回
    app.ingest.register_source("android.call_log", platform="android", origin_kind="device")
    assert app.ingest.get_source("android.call_log")["read_enabled"] is True


def test_agent_ingest_module_default_on_for_new_install_and_legacy(app, tmp_path):
    """D5：新装默认开（只读扫描）；老配置没有这一行 = 注册表默认（开）。两条路都开，跟旧版「新装关」相反。"""
    fresh, old = fresh_cfg(tmp_path), legacy_cfg(tmp_path)
    app.cfg.modules = dict(fresh.modules)
    app.modules._cache = (0.0, {})
    assert app.modules.enabled("agent_ingest") is True
    app.cfg.modules = dict(old.modules)
    app.modules._cache = (0.0, {})
    assert app.modules.enabled("agent_ingest") is True


def test_agent_on_defaults_to_reading_and_hooks_never_follows_it(app, tmp_path):
    """D5 的两行解耦：① 还没登记过的工具默认读（不再跟 [sources] 的 default_read 走）；
    ② hooks 恒默认不装，跟 default_read / agent_ingest 开不开都无关——只读扫描绝不同时改写 .claude / .codex / .cursor。"""
    ai = app.agent_ingest
    for default_read in (False, True):
        app.cfg.source_default_read = default_read
        assert ai.agent_on("claude") is True  # 没登记过：默认读
        assert ai.settings()["hooks"] is False  # 往别人配置里装回调：不问就不装


def test_enable_selected_agents_only_and_hooks_stay_off(app, tmp_path):
    app.cfg.source_default_read = app.cfg.source_default_sync = False
    app.cfg.modules = {"agent_ingest": False}
    app.modules._cache = (0.0, {})
    ai = app.agent_ingest
    assert ai.on() is False
    out = ai.enable(["claude", "codex"])
    assert out == {"enabled": ["claude", "codex"], "hooks": False}
    app.modules._cache = (0.0, {})
    assert ai.on() is True
    assert ai.agent_on("claude") and ai.agent_on("codex")
    others = [a for a in AGENTS if a not in ("claude", "codex")]
    assert others and not any(ai.agent_on(a) for a in others)
    assert ai.settings()["hooks"] is False
    from pam.agent_ingest import source_id
    assert app.ingest.get_source(source_id("agent:claude"))["read_enabled"] is True
    assert app.ingest.get_source(source_id(f"agent:{others[0]}"))["read_enabled"] is False
    with pytest.raises(ValueError):
        ai.enable(["no_such_tool"])


def test_enable_all_and_rpc(app):
    app.cfg.source_default_read = app.cfg.source_default_sync = False
    app.cfg.modules = {"agent_ingest": False}
    app.modules._cache = (0.0, {})
    from pam.agent_ingest import routes
    handler = {r.name: r.fn for r in routes(app)}["agents.ingest.enable"]
    out = asyncio.run(handler({"agents": "all"}, None))
    assert out["enabled"] == list(AGENTS) and out["hooks"] is False
    assert all(a["enabled"] for a in out["agents"])
    from pam.base.rpc_base import RpcError
    with pytest.raises(RpcError):
        asyncio.run(handler({"agents": "claude"}, None))
    with pytest.raises(RpcError):
        asyncio.run(handler({"agents": ["nope"]}, None))
