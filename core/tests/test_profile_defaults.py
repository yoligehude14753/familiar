# B10 / B36 + D5：新装默认值的唯一来源是 profiles/*.toml 的 [defaults]；对外档（open / official-*）除极不敏感项外一律「询问」，
# 数据源仍默认关，读其他 AI 工具会话改成默认开只读扫描（hooks 恒不装，独立于这个开关），internal 档放行。
# 同时核对 Kotlin / Swift 里的组与能力名没和档文件脱节。
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("profiles_compile", ROOT / "profiles" / "compile.py")
compile_mod = importlib.util.module_from_spec(_spec)
sys.modules["profiles_compile"] = compile_mod
_spec.loader.exec_module(compile_mod)

PUBLIC = ("open", "official-cn", "official-global")
EXCEPTIONS_ANDROID: set[str] = set()          # 极不敏感项（写剪贴板、电量、闹钟）手机三档里没有对应组，无例外
EXCEPTIONS_MAC = {"clipboard_write"}          # 写剪贴板（Q5：极不敏感，允许）


def defaults(pid: str) -> dict:
    doc = compile_mod.load_toml(ROOT / "profiles" / f"{pid}.toml")
    return compile_mod.resolve_defaults(doc["defaults"])


@pytest.mark.parametrize("pid", PUBLIC)
def test_public_profiles_never_default_allow(pid):
    d = defaults(pid)
    for k, v in d["permissions"]["android"].items():
        assert v == "ask" or k in EXCEPTIONS_ANDROID, f"{pid} android.{k}={v}"
    for k, v in d["permissions"]["mac"].items():
        assert v == "ask" or k in EXCEPTIONS_MAC, f"{pid} mac.{k}={v}"
    assert d["permissions"]["mac"]["clipboard_write"] == "allow"
    assert d["sources"]["read"] is False
    assert d["agent_ingest"]["enabled"] is True  # D5：公开档默认开只读扫描（读会话文件，不改任何工具的配置）


def test_open_profile_keeps_relay_auto_and_agent_ingest_on():
    """本轮拍板：开源档新装默认免费连官方中继（relay_auto 仍是 true），同时只读扫描默认开。
    这两件事各在各的表里，改一个不许顺手把另一个翻掉（relay_auto 被关过，是本轮明确要守住的）。"""
    raw = compile_mod.load_toml(ROOT / "profiles" / "open.toml")["defaults"]
    assert raw["gateway"] == {"relay_auto": True}
    assert raw["agent_ingest"] == {"enabled": True}
    seed = compile_mod.core_seed(raw)["config"]
    assert seed["gateway"]["relay_auto"] is True and seed["modules"]["agent_ingest"] is True


def test_internal_profile_keeps_allow():
    d = defaults("internal")
    assert set(d["permissions"]["android"].values()) == {"allow"}
    assert set(d["permissions"]["mac"].values()) == {"allow"}
    assert d["sources"]["read"] is True and d["agent_ingest"]["enabled"] is True


def test_group_names_match_clients():
    assert compile_mod.ANDROID_PERM_GROUPS and compile_mod.MAC_PERM_CAPS
    kt = list((ROOT / "android/app/src/main/java").rglob("NodePolicy.kt"))
    assert kt
    text = "\n".join(p.read_text(encoding="utf-8") for p in kt)
    for g in compile_mod.ANDROID_PERM_GROUPS:
        assert f'"{g}"' in text, f"NodePolicy.kt 里找不到组 {g}"
    swift = list((ROOT / "macos/Sources/PamMac").glob("*.swift"))
    assert swift
    sw = "\n".join(p.read_text(encoding="utf-8") for p in swift)
    for c in compile_mod.MAC_PERM_CAPS:
        assert re.search(rf'"{c}"', sw), f"macOS 源码里找不到能力 {c}"
