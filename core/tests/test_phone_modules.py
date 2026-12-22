# 高敏手机能力拆成 8 个默认关的模块（用户 2026-11-30「正式版最小权限」，modules/REGISTRY.toml sensitive）：
# 不进实验组、modules.list 带 sensitive；没选过时跟着无限制模式走（正式版关、无限制模式开），打开无限制模式一次开全、关掉时用户自己打开过的不动；
# 归属（整工具 / 按用途的动作与设备命令，和 Android PhoneModules.commandModules 逐条一致）；关着时模型拿到「到 设置 › 关于 › 开发者选项 打开」的提示、命令不发到手机；
# 「手机使用情况」关着时不去手机拉已装 App 列表。
# 跑：uv run pytest tests/test_phone_modules.py
from __future__ import annotations

import json

import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.conf import edition
from pam.modules import EXPERIMENT, PHONE_COMMAND_MODULE, RETIRED_MODULES, load_registry
from pam.store.db import new_id
from pam.turn import venue

SENSITIVE = ("phone_sms", "phone_calls", "phone_calendar_write", "phone_geofence", "phone_notifications", "phone_usage", "phone_health", "phone_control")
# Android 端 node/PhoneModules.kt commandModules 的抄本（claude/perm-gating 分支）：两边任何一边改了，这里要一起改
ANDROID_COMMAND_MODULES = {
    "message.search": "phone_sms", "message.attachment.get": "phone_sms", "message.draft": "phone_sms", "message.send": "phone_sms",
    "call_log.search": "phone_calls", "phone.dial": "phone_calls",
    "calendar.events.create": "phone_calendar_write", "calendar.events.update": "phone_calendar_write", "calendar.events.delete": "phone_calendar_write",
    "calendar.reminders.set": "phone_calendar_write", "calendar.reminders.remove": "phone_calendar_write",
    "geofence.set": "phone_geofence", "geofence.remove": "phone_geofence", "geofence.list": "phone_geofence",
    "notifications.get": "phone_notifications", "notifications.action": "phone_notifications",
    "usage.summary": "phone_usage", "apps.list": "phone_usage",
    "health.read": "phone_health",
    "phone.task": "phone_control", "phone.observe": "phone_control",
}
WHOLE_TOOLS = {"phone.sms": "phone_sms", "phone.call_log": "phone_calls", "phone.notifications": "phone_notifications",
               "phone.health": "phone_health", "phone.use": "phone_control",
               "phone.photos": "phone", "phone.location": "phone", "phone.alarm": "phone", "phone.ui": "phone",
               "phone.audio": "phone"}


def ctx() -> ToolContext:
    return ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)


# ---------- 注册表 ----------
def test_registry_marks_eight_sensitive_modules():
    specs = {s.id: s for s in load_registry()}
    assert sorted(m for m, s in specs.items() if s.sensitive) == sorted(SENSITIVE)
    for mid in SENSITIVE:
        s = specs[mid]
        assert s.default is False and s.requires == ("phone",) and s.group != EXPERIMENT, mid
        assert s.platforms == specs["phone"].platforms, mid  # 和 phone 一样不限端：功能开关页各端都列


def test_sensitive_must_be_default_off(tmp_path):
    bad = tmp_path / "REGISTRY.toml"
    bad.write_text('[[module]]\nid = "x"\nname_zh = "x"\nname_en = "x"\ndefault = true\nsensitive = true\n', encoding="utf-8")
    with pytest.raises(ValueError, match="sensitive"):
        load_registry(bad)


async def test_modules_list_carries_sensitive_and_normal_group(app):
    from pam.entry.rpc import Rpc

    lst = (await Rpc(app, background=lambda c: None).call("modules.list", {}))["modules"]
    for mid in SENSITIVE:
        assert lst[mid]["sensitive"] is True and lst[mid]["experimental"] is False and lst[mid]["group"] in ("assistant", "sources"), mid
    assert lst["phone"]["sensitive"] is False
    # D7 日记已退役（RETIRED_MODULES）：public() 照样下发它（旧端「表里没有的 id 当开着」），但只给 {enabled, hidden, core, name}
    # 这一条最小条目，不带 sensitive / experimental；管理页按 hidden 过滤、用户也打不开。想重新开放得同时改 RETIRED_MODULES 与 REGISTRY.toml。
    assert "diaries" in RETIRED_MODULES
    assert set(lst["diaries"]) == {"enabled", "hidden", "core", "name"}  # 只剩最小条目这四个键
    assert lst["diaries"]["hidden"] is True and lst["diaries"]["enabled"] is False and lst["diaries"]["core"] is False


# ---------- 归属 ----------
def test_device_command_table_matches_android():
    core = {c: m for c, m in PHONE_COMMAND_MODULE.items() if c not in ("sms.send", "call.place")}  # 两个契约旧名 Android 不报
    assert core == ANDROID_COMMAND_MODULES
    assert set(PHONE_COMMAND_MODULE.values()) == set(SENSITIVE)


def test_tool_and_usage_ownership(app):
    mods = app.modules
    for tool, mid in WHOLE_TOOLS.items():
        assert mods.owner_of_tool(tool) == mid, tool
    own = mods.call_owner
    for command, mid in PHONE_COMMAND_MODULE.items():
        assert own("device.invoke", {"command": command}) == mid, command
    for keep in ("phone.task.status", "phone.task.cancel", "phone.task.pause", "phone.task.attach", "calendar.list", "photos.search"):
        assert own("device.invoke", {"command": keep}) not in SENSITIVE, keep  # 停下、查状态、读日程不归高敏模块
    assert own("phone.location", {"action": "get"}) == "phone"
    assert own("phone.location", {"action": "geofence_set"}) == own("phone.location", {"action": "geofence_list"}) == "phone_geofence"
    assert own("message.use", {"action": "send", "channel": "sms"}) == "phone_sms"
    for m in ("phone.task.progress", "phone.tasks.list", "phone.vision.step"):
        assert mods.owner_of_rpc(m) == "phone_control", m
    assert mods.owner_of_rpc("device.data.publish") == "phone"


def test_owned_prompts_follow_phone_control(app):
    app.modules.set("phone_control", True)
    assert "shared/phone_routing" not in app.modules.skip_blocks()
    app.modules.set("phone_control", False)
    assert {"shared/phone_routing", "shared/phone_routing_detached"} <= app.modules.skip_blocks()


# ---------- 有效值：跟着无限制模式走 ----------
@pytest.mark.real_edition
def test_restricted_instance_has_all_off_after_upgrade(app):
    assert edition.unrestricted() is False
    flags = app.modules.flags()
    assert {m: flags[m] for m in SENSITIVE} == dict.fromkeys(SENSITIVE, False)
    assert flags["phone"] is True
    for tool in ("phone.sms", "phone.call_log", "phone.notifications", "phone.health", "phone.use"):
        assert app.tools.get(tool) is None, tool
    assert app.tools.get("phone.photos") is not None


@pytest.mark.real_edition
def test_unrestricted_instance_has_all_on_after_upgrade(app):
    edition.set_unrestricted(True)  # 升级前已经开着无限制模式（覆盖文件里就是 true），不经 edition.set
    flags = app.modules.flags()
    assert {m: flags[m] for m in SENSITIVE} == dict.fromkeys(SENSITIVE, True)
    assert app.tools.get("phone.sms") is not None and app.tools.get("phone.use") is not None


@pytest.mark.real_edition
async def test_turning_unrestricted_on_opens_all_and_off_keeps_user_choices(app, monkeypatch):
    from pam.identity import trust

    monkeypatch.setattr(trust, "require", lambda *args, **kwargs: None)
    routes = {r.name: r.fn for r in edition.routes(app)}
    updates: list[dict] = []
    app.bus.observe(lambda ev: updates.append(ev["payload"]) if ev["event"] == "modules.updated" else None)
    app.modules.set("phone_health", True)  # 正式版下用户自己打开的
    edition.set_unrestricted(True)
    app.modules.set("phone_sms", False)  # 无限制模式下用户关过的
    edition.set_unrestricted(False)
    updates.clear()

    await routes["edition.set"]({"unrestricted": True}, None)
    assert all(app.modules.enabled(m) for m in SENSITIVE)  # 一次开全：选过「关」的也开
    assert updates and set(updates[-1]["changed"]) == set(SENSITIVE) - {"phone_health"}
    assert updates[-1]["modules"]["phone_sms"]["enabled"] is True

    app.modules.set("phone_calls", True)
    app.modules.set("phone_usage", False)
    await routes["edition.set"]({"unrestricted": False}, None)
    on = {m for m in SENSITIVE if app.modules.enabled(m)}
    assert on == {"phone_health", "phone_calls"}  # 用户自己打开过的不跟着关；没选过的回到关
    assert "phone_sms" not in on  # 无限制模式打开时清掉了「关」的选择，关掉无限制模式后它没选过、回到关


@pytest.mark.real_edition
async def test_unrestricted_on_also_turns_phone_on(app, monkeypatch):
    from pam.identity import trust

    monkeypatch.setattr(trust, "require", lambda *args, **kwargs: None)
    app.modules.set("phone", False)
    await {r.name: r.fn for r in edition.routes(app)}["edition.set"]({"unrestricted": True}, None)
    assert app.modules.enabled("phone") and all(app.modules.enabled(m) for m in SENSITIVE)


# ---------- 关着时：给模型的提示、命令不发到手机 ----------
class Nodes:
    def __init__(self, commands):
        self.calls: list[tuple[str, str]] = []
        self.commands = commands

    def list(self):
        return [{"node_id": "phone-1", "platform": "android", "online": True, "display_name": "我的手机", "commands": sorted(self.commands)}]

    def command(self, node_id, command):
        return {} if command in self.commands else None

    def candidates(self, platform=None, command=None):
        return [n for n in self.list() if command is None or command in n["commands"]]

    def approval_for(self, command):
        return "never"

    def online(self, node_id):
        return True

    async def invoke(self, node_id, command, params, **kw):
        self.calls.append((node_id, command))
        return {"ok": True, "result": {"apps": [], "usage_access": True}}


@pytest.fixture
def nodes(app, monkeypatch):
    fake = Nodes({"message.search", "message.send", "calendar.events.create", "calendar.list", "apps.list", "geofence.set", "location.get"})
    monkeypatch.setattr(app, "nodes", fake)
    return fake


async def test_blocked_tool_names_module_and_settings_path(app, nodes):
    app.modules.set("phone_sms", False)
    out = await app.tool_executor.exec_tool(new_id("call"), "phone.sms", {"action": "search", "query": "验证码"}, ctx(), "m1")
    body = json.loads(out["content"])
    assert out["status"] == "error" and body["error"] == "「短信」功能已关闭"
    assert "设置 › 关于 › 开发者选项" in body["hint"] and "「短信」" in body["hint"] and "未知工具" not in out["content"]
    assert nodes.calls == []


async def test_blocked_device_invoke_and_partial_actions(app, nodes):
    for mid in ("phone_sms", "phone_geofence"):
        app.modules.set(mid, False)
    out = await app.tool_executor.exec_tool(new_id("call"), "device.invoke", {"command": "message.send", "params": {"to": "1", "body": "x"}}, ctx(), "m1")
    assert "「短信」功能已关闭" in json.loads(out["content"])["error"]
    out = await app.tool_executor.exec_tool(new_id("call"), "phone.location", {"action": "geofence_set", "label": "家", "address": "x"}, ctx(), "m2")
    assert "「到某地提醒」功能已关闭" in json.loads(out["content"])["error"]
    out = await app.tool_executor.exec_tool(new_id("call"), "message.use", {"action": "send", "channel": "sms", "to": ["10086"], "body": "hi"}, ctx(), "m3")
    assert "「短信」功能已关闭" in json.loads(out["content"])["error"]
    assert nodes.calls == []
    wire = json.dumps(app.tools.openai_schemas(only=["phone.location"], audience="chat"), ensure_ascii=False)
    assert "location" in wire and "geofence" not in wire  # 下发给模型的说明和参数里没有围栏动作（Tool.view）
    app.modules.set("phone_geofence", True)
    assert "geofence_set" in json.dumps(app.tools.openai_schemas(only=["phone.location"], audience="chat"), ensure_ascii=False)


async def test_calendar_use_write_to_phone_blocked_at_send(app, nodes):
    from pam.tools import outward

    app.modules.set("phone_calendar_write", False)
    r = await outward.android(app, None, "calendar.events.create", {"title": "开会"})
    assert r["error"] == "「改手机日程」功能已关闭" and nodes.calls == []
    app.modules.set("phone_calendar_write", True)
    await outward.android(app, None, "calendar.events.create", {"title": "开会"})
    assert nodes.calls == [("phone-1", "calendar.events.create")]


async def test_apps_list_not_pulled_when_usage_off(app, nodes):
    venue.APPS.clear()
    node = nodes.list()[0]
    app.modules.set("phone_usage", False)
    await venue.ensure_apps(app, node, 0.5)
    assert nodes.calls == [] and "phone-1" not in venue.APPS
    app.modules.set("phone_usage", True)
    await venue.ensure_apps(app, node, 0.5)
    assert ("phone-1", "apps.list") in nodes.calls
    venue.APPS.clear()


# ---------- 单一事实来源（modules/sensitive.toml）与数据层闸门 ----------
ORIGINAL_COMMAND_MODULE = {  # 改成从 sensitive.toml 生成之前 modules/__init__.py 里手写的表（c7ba0b5），逐条核对没走样
    "message.search": "phone_sms", "message.attachment.get": "phone_sms", "message.draft": "phone_sms", "message.send": "phone_sms", "sms.send": "phone_sms",
    "call_log.search": "phone_calls", "phone.dial": "phone_calls", "call.place": "phone_calls",
    "calendar.events.create": "phone_calendar_write", "calendar.events.update": "phone_calendar_write", "calendar.events.delete": "phone_calendar_write",
    "calendar.reminders.set": "phone_calendar_write", "calendar.reminders.remove": "phone_calendar_write",
    "geofence.set": "phone_geofence", "geofence.remove": "phone_geofence", "geofence.list": "phone_geofence",
    "notifications.get": "phone_notifications", "notifications.action": "phone_notifications",
    "usage.summary": "phone_usage", "apps.list": "phone_usage",
    "health.read": "phone_health",
    "phone.task": "phone_control", "phone.observe": "phone_control",
}


def test_generated_command_table_equals_original():
    assert PHONE_COMMAND_MODULE == ORIGINAL_COMMAND_MODULE


def test_sensitive_table_covers_registry_and_known_sources():
    from pam.ingest.device_data import SOURCES
    from pam.modules import SENSITIVE, sensitive_owner

    assert set(SENSITIVE) == {s.id for s in load_registry() if s.sensitive}
    for entry in SENSITIVE.values():
        assert set(entry["sources"]) <= set(SOURCES)
    assert sensitive_owner("source", "sms") == "phone_sms" and sensitive_owner("source", "battery") is None
    assert sensitive_owner("tool", "context.notifications") == "phone_notifications"
    assert sensitive_owner("tool", "phone.task.tap") == "phone_control"
    assert sensitive_owner("tool", "context.fetch") is None


def test_duplicate_entry_in_sensitive_table_rejected(tmp_path):
    from pam.modules import load_sensitive

    bad = tmp_path / "sensitive.toml"
    bad.write_text('[a]\ncommands = ["x"]\n[b]\ncommands = ["x"]\n', encoding="utf-8")
    with pytest.raises(ValueError, match="同时登记"):
        load_sensitive(bad)


def unwrap(content: str) -> dict:
    """context.notifications 是外部内容：结果包在 <<<外部内容 …>>> 信封里，取中间那段 JSON。"""
    return json.loads(content[content.index("{"):content.rindex("}") + 1])


async def test_context_notifications_blocked_when_module_off(app):
    app.modules.set("phone_notifications", False)
    out = await app.tool_executor.exec_tool(new_id("call"), "context", {"action": "notifications", "queries": ["明天"]}, ctx(), "m1")
    body = unwrap(out["content"])
    assert body["error"] == "「读其他 App 的通知」功能已关闭" and "设置 › 关于 › 开发者选项" in body["hint"]
    assert "messages" not in body
    app.modules.set("phone_notifications", True)
    out = await app.tool_executor.exec_tool(new_id("call"), "context", {"action": "notifications"}, ctx(), "m2")
    assert "error" not in unwrap(out["content"])


class _Conn:
    node_ids = {"phone-1"}


SAMPLES = {
    "sms": ("phone_sms", {"message_id": "sms:1", "address": "10690000", "direction": "in", "body": "hi", "timestamp_local": "2026-11-09T20:01:00+08:00"}),
    "notifications": ("phone_notifications", {"key": "0|com.tencent.mm|1", "package": "com.tencent.mm", "app_name": "微信", "title": "李四", "text": "在吗",
                                              "posted_at": "2026-11-09T21:00:00+08:00"}),
    "health": ("phone_health", {"metric": "steps", "value": 8200, "start": "2026-11-09T00:00:00+08:00", "end": "2026-11-09T23:59:59+08:00"}),
}


@pytest.mark.parametrize("source", sorted(SAMPLES))
async def test_device_data_publish_source_off_when_sensitive_module_off(app, source):
    from pam.base.rpc_base import RpcError
    from pam.entry.rpc import Rpc

    mid, item = SAMPLES[source]
    app.modules.set("phone", True)
    app.modules.set(mid, False)
    rpc = Rpc(app, background=lambda c: None)
    with pytest.raises(RpcError) as e:
        await rpc.call("device.data.publish", {"device_id": "phone-1", "source": source, "items": [item]}, _Conn())
    assert e.value.code == "source_off" and app.modules.specs[mid].name_zh in str(e.value)
    assert app.db.all("SELECT 1 FROM observations WHERE source=?", (f"android.{source}",)) == []
    app.modules.set(mid, True)
    assert (await rpc.call("device.data.publish", {"device_id": "phone-1", "source": source, "items": [item]}, _Conn()))["accepted"] == 1


async def test_off_messages_use_english_name_on_english_instance(app, nodes, monkeypatch):
    monkeypatch.setattr(app.cfg, "language", "en")
    app.modules.set("phone_sms", False)
    app.modules.set("phone_notifications", False)
    assert app.modules.call_off("device.invoke", {"command": "message.send"}) == "Text messages"
    assert app.modules.sensitive_off("phone.sms", {"action": "search"}) == "Text messages"
    assert "Text messages" in app.modules.device_off("message.search")["error"]
    out = await app.tool_executor.exec_tool(new_id("call"), "context", {"action": "notifications"}, ctx(), "m1")
    assert "Read other apps' notifications" in unwrap(out["content"])["error"]
