# mobile_tools.py 单元测试：TOOL_NAMES 常量、UI_SCREENS、nodes.pick（手机）、nodes.cmd_names、
# register 注册覆盖。
# 跑：uv run pytest tests/test_phone_core.py
from __future__ import annotations

import pytest

from pam.mesh import nodes
from pam.tools.phone import AUDIENCES, TOOL_NAMES, UI_SCREENS, register
from pam.mesh.nodes import cmd_names


def pick_phone(app, device_id):
    return nodes.pick(app, platforms=("android",), device_id=device_id, what="手机工具只能发给安卓手机")


# ---------- 常量 ----------

def test_tool_names_keys_present():
    assert "sms" in TOOL_NAMES
    assert "call_log" in TOOL_NAMES
    assert "photos" in TOOL_NAMES
    assert "location" in TOOL_NAMES
    assert "alarm" in TOOL_NAMES
    assert "notifications" in TOOL_NAMES
    assert "health" in TOOL_NAMES
    assert "ui" in TOOL_NAMES


def test_tool_names_values_have_namespace():
    for k, v in TOOL_NAMES.items():
        assert "." in v, f"{k} → {v!r} 缺 namespace"


def test_ui_screens_contains_chat():
    assert "chat" in UI_SCREENS


def test_ui_screens_contains_navigate_targets():
    for s in ("chat.session", "thread.create", "library", "artifacts", "ideas", "feed", "settings", "memory", "back"):
        assert s in UI_SCREENS, f"{s!r} 缺失"


def test_audiences_contains_chat():
    assert "chat" in AUDIENCES and "side" in AUDIENCES


# ---------- nodes.cmd_names ----------

def test_cmd_names_dict_list():
    node = {"commands": [{"name": "sms", "description": "发短信"}, {"name": "call_log"}]}
    assert cmd_names(node) == {"sms", "call_log"}


def test_cmd_names_string_list():
    node = {"commands": ["alarm", "location"]}
    assert cmd_names(node) == {"alarm", "location"}


def test_cmd_names_empty():
    assert cmd_names({}) == set()


def test_cmd_names_none():
    assert cmd_names({"commands": None}) == set()


# ---------- nodes.pick（手机） ----------

def test_pick_phone_no_nodes(app):
    node, err = pick_phone(app, None)
    assert node is None and err is not None


def test_pick_phone_explicit_id_not_found(app):
    node, err = pick_phone(app, "nonexistent-node-id")
    assert node is None and err is not None


def test_pick_phone_finds_android_node(app):
    # 注入在线 android 节点
    fake_android = {"node_id": "test-phone", "platform": "android", "online": True,
                    "display_name": "测试手机", "commands": []}
    original_list = app.nodes.list
    app.nodes.list = lambda: [fake_android]
    try:
        node, err = pick_phone(app, None)
        assert node is not None and err is None
        assert node["node_id"] == "test-phone"
    finally:
        app.nodes.list = original_list


def test_pick_phone_explicit_id_wrong_platform(app):
    fake_ios = {"node_id": "my-iphone", "platform": "ios", "online": True,
                "display_name": "我的 iPhone", "commands": []}
    original_list = app.nodes.list
    app.nodes.list = lambda: [fake_ios]
    try:
        node, err = pick_phone(app, "my-iphone")
        assert node is None and err is not None
    finally:
        app.nodes.list = original_list


# ---------- register ----------

def test_register_mobile_tools_registers_all(app):
    register(app.tools)
    # 工具以 "phone.sms"、"phone.call_log" 等名称单独注册
    for k, v in TOOL_NAMES.items():
        t, _ = app.tools.resolve(v)
        assert t is not None, f"工具 {v!r}（原 {k!r}）未注册"
        assert t.name == v, f"工具名期望 {v!r}，got {t.name!r}"


def test_register_mobile_tools_idempotent(app):
    register(app.tools)
    register(app.tools)  # 不应崩溃
    t, _ = app.tools.resolve(TOOL_NAMES["sms"])
    assert t is not None
