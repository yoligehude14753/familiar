# 功能开关的用途组和「实验」组（T-524，docs/design/modules.md「分组」）：默认关的一律归实验组，用途组只放默认开的；
# modules.list 每个模块带 group / experimental；语音通话、朗读是默认关的实验项，关着时入口回 module_disabled。
from __future__ import annotations

import pytest

from pam.modules import EXPERIMENT, GROUPS, load_registry
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

SPECS = load_registry()


def test_default_off_modules_are_experiments_and_groups_only_hold_default_on():
    for s in SPECS:
        if s.core:
            continue
        if s.default or s.sensitive:  # 高敏手机能力默认关但不是实验项，照用途组显示
            assert s.group in GROUPS, f"{s.id}: group 只能是 {GROUPS}"
        else:
            assert s.group == EXPERIMENT, f"{s.id} 默认关，应在实验组"
    by = {s.id: s for s in SPECS}
    assert by["feed"].group == "main" and by["feed"].default  # 动态默认开，在「主功能」组（用户 11-12 定的 B 方案）
    assert by["proactive"].group == "background" and by["ingest"].group == "sources" and by["model_sources"].group == "models"
    assert by["permissions"].group == "security" and by["soul"].group == "appearance" and by["browser"].group == "assistant"
    assert by["feed_stream"].group == EXPERIMENT  # 动态无限流还在实验组
    for mid in ("ideas", "app_lock", "default_assistant", "workflows", "accounts"):
        assert by[mid].group == EXPERIMENT, mid


def test_default_on_modules_write_group_explicitly():
    import tomllib

    from pam.modules import REGISTRY
    raw = tomllib.loads(REGISTRY.read_text())["module"]
    missing = [m["id"] for m in raw if not m.get("core") and m.get("default", True) and "group" not in m]
    assert not missing, f"默认开的功能要在 REGISTRY 里显式写 group，不写会默认进「外观与人格」：{missing}"


def test_modules_list_carries_group(app):
    pub = app.modules.public()
    assert pub["goals"]["group"] == "main" and pub["goals"]["experimental"] is False
    assert pub["ingest"]["group"] == "sources"
    assert pub["ideas"]["group"] == EXPERIMENT and pub["ideas"]["experimental"] is True
    # 日记已下线（D7）：红线条目没有 group，只剩最小形态（永远 hidden、永远关）
    assert pub["diaries"] == {"enabled": False, "hidden": True, "core": False, "name": "日记"}


def test_voice_call_tts_esp32_modules_are_gone(app):
    ids = set(app.modules.public())
    assert not ({"voice_call", "tts", "esp32"} & ids)
