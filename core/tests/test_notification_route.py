"""读消息先查通知这件事要和「通知读取」的实际能力对齐（执行组 F）。

矛盾：「读其他 App 的通知」是独立的高敏模块 `phone_notifications`，默认关（modules/REGISTRY.toml 的 default = false），
`context.notifications` 在 modules/sensitive.toml 里归它；而「替你操作手机」是另一个模块 `phone_control`。
所以手机操作开着，不等于通知能读。原来三处模板无条件要求「先用 context.notifications 查已收到的通知」：
blocks/shared/phone_routing.md、blocks/venue/phone_ready.md、blocks/shared/phone_routing_detached.md。
同一句还留在手机用不了时渲染的三块（blocks/venue/phone_a11y_off.md、blocks/venue/phone_control_off.md、blocks/venue/phone_offline.md）：
那三块是评测常见的 a11y 关 / 操控关 / 不在线三个状态，所以一起按实际能力做条件。

这里只测「渲染出来的话」和「下发的工具清单」，不调模型、不连 Core（进程内 App）：
- 三处模板都要按实际能力做条件（不能从 phone_control 推断通知可读）、要尊重他指定的渠道；
- 手机用不了的三块同一个条件句，推断禁令按状态写方向（不能从操作用不了、也不能从不在线推出通知读不了）；
- 已经拿到 denied / module_off / read_off 时停止读取，不换入口绕过；
- 模块关着时手机操作也不自动改走网页版（phone_no_control）／不自行把环境状态当成执行路线（phone_routing_detached）；
- 主聊与旁聊都注入同一份事实与用法，phone.use 常驻、读手机数据的那一组仍按需加载。

取证（改前 / 改后各存一份 diff）：设 PAM_TEST_NOTIFY_SNAPSHOT_DIR=<目录> 跑本文件，test_dump_prompt_snapshot 会把两类会话
实际渲染出的全部指令、工具清单和本轮设备指令写成文件；不设时整条跳过。它只调现有渲染入口，不启动 Core、不发模型请求。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from conftest import schema_names
from pam import prompts
from pam.base import respath
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.phone import llm_proxy, phone_use
from pam.turn import venue

MARK = "他的设备和云端环境此刻的实时状态"

# 三处要求「先查通知」的模板
NOTIFY_BLOCKS = ("blocks/shared/phone_routing", "blocks/venue/phone_ready", "blocks/shared/phone_routing_detached")
# 手机用不了时渲染的三块（无障碍没开 / iPhone 操控不了 / 手机不在线）：同一处矛盾的另三处。
# 推断禁令按各自的状态写方向：操作用不了 → 不能从「操作能不能用」推断；不在线 → 不能从「在不在线」推断。
OFF_VENUE_BLOCKS = {
    "blocks/venue/phone_a11y_off": "不能从手机操作能不能用推断通知能不能读",
    "blocks/venue/phone_control_off": "不能从手机操作能不能用推断通知能不能读",
    "blocks/venue/phone_offline": "不能从手机不在线推断通知读不了",
}
# 补丁前的无条件句子（在任何一处再出现就是退回去了）
OLD_UNCONDITIONAL = "先用 context.notifications 查已收到的通知"
# 补丁后必须有的四件事
CONDITIONAL = "只有本轮实际能力允许读取通知"
NO_INFERENCE = "不能从 phone_control 已开启推断通知可读"
STOP_ON_CLOSED = ("denied、module_off、read_off", "绕过")


def phone(node_id="phone-1", online=True, a11y="granted", cmds=None):
    """和 test_venue.py 的假手机同形：上报 phone.task 的在线安卓机。"""
    names = cmds or ("phone.task", "phone.task.cancel", "apps.list")
    return {"node_id": node_id, "display_name": "Redmi", "platform": "android", "online": online, "last_seen_at": time.time(),
            "permissions": {"accessibility": a11y}, "commands": [{"name": c} for c in names]}


def iphone(node_id="ios-1", control="locked", cmds=None, online=True):
    """和 test_phone_ios.py 的假 iPhone 同形：报 phone.task，permissions.phone_control 说明差哪一步（control_off 那句 why）。"""
    names = cmds or ("phone.task", "phone.task.cancel", "apps.list")
    return {"node_id": node_id, "platform": "ios", "display_name": "测试 iPhone", "online": online,
            "last_seen_at": time.time(), "permissions": {"phone_control": control},
            "commands": [{"name": c} for c in names]}


class Devices:
    """假设备：只回 apps.list（本轮指令里那行已装 App），不发 phone.task。"""

    def __init__(self, nodes):
        self.nodes, self.calls = nodes, []

    def list(self):
        return self.nodes

    def online(self, node_id):
        return any(n["node_id"] == node_id and n.get("online") for n in self.nodes)

    def left_within(self, node_id, s):
        return False

    async def invoke(self, node_id, command, params, **kw):
        self.calls.append((node_id, command, params))
        if command == "apps.list":
            return {"ok": True, "result": {"count": 2, "usage_access": True,
                                           "apps": [{"package": "com.sankuai.meituan", "app_name": "美团", "last_used": None, "minutes": None},
                                                    {"package": "com.xunmeng.pinduoduo", "app_name": "拼多多", "last_used": None, "minutes": None}]}}
        return {"ok": True, "result": {"ok": True, "outcome": "done"}}


@pytest.fixture(autouse=True)
def _waits_for_result(monkeypatch):
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)


@pytest.fixture
def on(app, monkeypatch):
    """手机模块开着、「读其他 App 的通知」保持默认关——这正是补丁针对的状态。"""
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    venue.APPS.clear()
    monkeypatch.setattr(app.nodes, "list", lambda: [phone()])
    return app


def _ctx(sid="main", audience="chat") -> ToolContext:
    return ToolContext(sid, audience=audience, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)


async def _system(app, text="有人找我吗", layout="user_chat", origin="chat") -> str:
    facts = await venue.decide(app)
    return app.agent.prompt.build_system("main", text, None, layout=layout, origin=origin, venue_facts=facts)


def _schemas(app, audience):
    return app.tools.openai_schemas(audience=audience, app=app, ctx=_ctx(audience=audience), lazy=True)


# ---------- 三处模板：按实际能力做条件，不无条件先查通知 ----------
@pytest.mark.parametrize("block", NOTIFY_BLOCKS)
def test_blocks_make_notification_read_conditional(block):
    text = prompts.load(block)
    assert OLD_UNCONDITIONAL not in text, block
    for need in (CONDITIONAL, NO_INFERENCE, *STOP_ON_CLOSED):
        assert need in text, (block, need)
    # 三处都保留了通知这条捷径本身，只是加了条件（不是把能力删掉）
    assert ('context{action: "notifications"}' in text) or ("context.notifications" in text), block


# ---------- 手机用不了的三块：同样的条件句，推断禁令按状态写方向 ----------
@pytest.mark.parametrize("block,no_inference", OFF_VENUE_BLOCKS.items())
def test_off_venue_blocks_make_notification_read_conditional(block, no_inference):
    """无障碍没开 / iPhone 操控不了 / 手机不在线这三块也在评测常见状态里渲染：旧的无条件句子必须消失，条件句和不绕过要在。"""
    text = prompts.load(block)
    assert OLD_UNCONDITIONAL not in text, block
    for need in (CONDITIONAL, no_inference, *STOP_ON_CLOSED):
        assert need in text, (block, need)
    assert ('context{action: "notifications"}' in text) or ("context.notifications" in text), block  # 通知这条捷径还在，只是加了闸
    assert "他要改用云浏览器开网页版" in text or "直接用 browser.browse 开官网去做" in text, block  # 网页版那几句照旧


@pytest.mark.parametrize("state", ("a11y_off", "control_off", "offline"))
async def test_off_states_render_the_conditional_rule(on, monkeypatch, state):
    """这三个状态真的渲染出来时（不是只看模板原文）：没有无条件「先查通知」，有「denied / module_off / read_off 就不绕过」。"""
    on.modules.set("phone_control", True)  # 手机模块开着；通知模块保持默认关
    node = {"a11y_off": phone(a11y="denied"), "control_off": iphone(), "offline": phone(online=False)}[state]
    monkeypatch.setattr(on.nodes, "list", lambda: [node])
    facts = await venue.decide(on)
    assert facts.phone_state == state, facts.to_dict()
    text = venue.render(facts)
    assert OLD_UNCONDITIONAL not in text  # 不再无条件「先用 context.notifications 查已收到的通知」
    for need in (CONDITIONAL, OFF_VENUE_BLOCKS[f"blocks/venue/phone_{state}"], *STOP_ON_CLOSED):  # 条件句 + 不换渠道绕过
        assert need in text, (state, need)


def test_phone_ready_keeps_orders_messages_and_readonly_rules():
    """补丁只换通知那一句：下单、评价、回消息、只读这些用法照旧在（同 test_venue 的检查口径）。"""
    b = prompts.load("blocks/venue/phone_ready")
    for need in ("提交订单 / 去支付", "按这个做吗", "只读打开那段对话", "写明只读不改", "不要先用 browser.browse 开网页版"):
        assert need in b, need


def test_notification_gate_is_a_different_module_from_phone_control(on):
    """补丁的前提是代码里的归属：context.notifications 与 notifications.get 归 phone_notifications，phone.use 归 phone_control，
    两个模块都是默认关的高敏能力——开关不是一个，所以「手机能操作」推不出「通知能读」。"""
    from pam.modules import sensitive_owner

    mods = on.modules
    assert sensitive_owner("tool", "context.notifications") == "phone_notifications"
    assert sensitive_owner("command", "notifications.get") == "phone_notifications"
    assert mods.owner_of_tool("phone.use") == "phone_control"
    for mid in ("phone_notifications", "phone_control"):
        assert mods.specs[mid].sensitive and not mods.specs[mid].default, mid


def test_phone_notifications_tool_follows_its_own_switch(on):
    """通知读取是独立模块：它关着时 phone.notifications 不下发；只打开它（手机操作仍关着）就下发。"""
    def full() -> set[str]:
        return schema_names(on.tools.openai_schemas(audience="chat", app=on, ctx=_ctx()))

    on.modules.set("phone_control", False)
    on.modules.set("phone_notifications", False)
    assert "phone.notifications.list" not in full() and "phone.use.run" not in full()
    on.modules.set("phone_notifications", True)  # 只开通知，手机操作仍关着
    assert "phone.notifications.list" in full()
    assert not on.modules.enabled("phone_control") and "phone.use.run" not in full()


# ---------- 渲染出来的整段指令：主聊、旁聊都一致 ----------
@pytest.mark.parametrize("layout", ["user_chat", "side_chat"])
async def test_rendered_prompt_carries_the_conditional_rule(on, layout):
    on.modules.set("phone_control", True)  # 手机操作开着，通知模块仍关着
    system = await _system(on, layout=layout)
    assert MARK in system
    assert prompts.load("blocks/venue/phone_ready").strip().split("\n")[0][:12] in system
    assert OLD_UNCONDITIONAL not in system
    for need in (CONDITIONAL, NO_INFERENCE, *STOP_ON_CLOSED):
        assert need in system, (layout, need)


async def test_scheduled_prompt_carries_the_conditional_rule(on):
    on.modules.set("phone_control", True)
    system = await _system(on, layout="scheduler_worker", origin="schedule")
    for need in (CONDITIONAL, NO_INFERENCE, *STOP_ON_CLOSED):
        assert need in system, need


# ---------- 不换渠道绕过：模块关着、数据源关着、被拒 ----------
async def test_context_notifications_reports_module_off_instead_of_reading(on):
    """「读其他 App 的通知」关着：工具照样子在清单里，调用结果却是 module_off——所以提示不能无条件让它先查通知。"""
    on.modules.set("phone_notifications", False)
    assert "context.notifications" in schema_names(_schemas(on, "chat"))
    out = await on.tools.get("context.notifications").handler(on, _ctx(), {"queries": ["快递"]})
    assert out["fail"]["kind"] == "module_off", out
    assert on.modules.display_name("phone_notifications") in out["fail"]["subject"]
    assert "messages" not in out and "设置 › 关于 › 开发者选项" in out["hint"]


async def test_read_off_is_reported_when_data_source_is_closed(on):
    """设置 › 数据源 关掉「手机通知」时读不到：read_off 是明确的关闭结果（不是「没有通知」），提示里写了这时停止读取。"""
    on.modules.set("phone_notifications", True)
    on.ingest.register_source("android.notifications", platform="android", origin_kind="device")
    on.ingest.set_switches("android.notifications", read_enabled=False)
    out = await on.tools.get("context.notifications").handler(on, _ctx(), {"queries": ["快递"]})
    assert out["read_off"] is True and out["messages"] == [] and "关掉" in out["note"]


def test_module_off_hint_and_no_control_never_offer_a_detour():
    """模块关着时的说明与「替你操作手机」关着时的说明都不提供换入口绕过的做法。"""
    off = prompts.load("blocks/runtime/module_off_hint")
    assert "不要换别的办法做" in off and "不要换别的办法替代" in off
    no_control = prompts.load("blocks/venue/phone_no_control")
    assert "直接用 browser.browse 开官网去做" not in no_control
    assert "不自行改用网页版" in no_control and "不能换工具绕过已拒绝的权限" in no_control


async def test_venue_no_control_does_not_route_to_web(on):
    """手机连着、「替你操作手机」关着：本轮指令只说这项没打开，不叫人自动去网页版。"""
    on.modules.set("phone_control", False)
    system = await _system(on)
    assert "这项功能没打开" in system and "不自行改用网页版" in system
    assert "直接用 browser.browse 开官网去做" not in system


@pytest.mark.parametrize("layout", ["user_chat", "side_chat"])
def test_phone_use_stays_resident_and_data_tools_stay_lazy(on, layout):
    """不改工具优先级框架：phone.use 仍常驻在工具表里；读手机数据（含 phone.notifications）那一组仍未下发，要用时 tool_search 加载。"""
    names = schema_names(_schemas(on, "chat" if layout == "user_chat" else "side"))
    assert "phone.use.run" in names
    assert not [n for n in names if n.startswith("phone.") and not n.startswith("phone.use")], sorted(names)


def test_detached_directive_is_facts_not_a_route():
    """定时任务那块写的是事实，不是「Familiar 已经定好的去处」。"""
    text = prompts.load("blocks/shared/phone_routing_detached")
    assert "那是 Familiar 定好的去处" not in text
    assert "按任务指定的地方和实际可用能力选择工具" in text
    assert "不把环境状态当成已经选好的执行路线" in text


def test_registry_notes_match_the_templates():
    """REGISTRY.toml 的注册说明跟着模板一起改（否则下一个人按说明又会把自动转网页写回去）。"""
    reg = respath.pkg_file("prompts", "REGISTRY.toml").read_text(encoding="utf-8")
    assert "直接去云浏览器，其余一句话请他到 设置 › 关于 › 开发者选项 打开" not in reg
    assert "不自行改用网页版；用户另行选定其他做法后仍受能力、权限和审批规则约束" in reg


# ---------- 取证：把两类会话实际渲染出的指令与工具清单写出去（不设环境变量就跳过） ----------
@pytest.mark.skipif(not os.environ.get("PAM_TEST_NOTIFY_SNAPSHOT_DIR"), reason="只做取证：设 PAM_TEST_NOTIFY_SNAPSHOT_DIR 才写快照")
async def test_dump_prompt_snapshot(on, monkeypatch):
    """chat / side / scheduler 三种渲染出的全部指令 + 工具清单 + 本轮设备指令 + 相关模板原文，写进 PAM_TEST_NOTIFY_SNAPSHOT_DIR。

    另存手机操作用不了的两个状态（a11y_off / control_off）单独一份 off_states.json 与对应渲染文本，
    免得动到前三种会话的 snapshot.json（那三种状态的对比要逐字干净）。
    """
    out = Path(os.environ["PAM_TEST_NOTIFY_SNAPSHOT_DIR"])
    (out / "templates").mkdir(parents=True, exist_ok=True)

    on.modules.set("phone_control", True)  # 手机操作开着（通知模块保持默认关）
    facts = await venue.decide(on)
    snap = {"modules": {"phone": True, "phone_control": True, "phone_notifications": False},
            "facts": facts.to_dict(), "venue_render": venue.render(facts),
            "tools": {}, "tool_names": {}, "prompt": {}}
    for audience, layout in (("chat", "user_chat"), ("side", "side_chat"), ("delivery", "scheduler_worker")):
        origin = "schedule" if layout == "scheduler_worker" else "chat"
        snap["prompt"][layout] = app_system(on, layout, origin, facts)
        snap["tools"][audience] = _schemas(on, audience)
        snap["tool_names"][audience] = sorted(schema_names(snap["tools"][audience]))
    on.modules.set("phone_control", False)  # 关着时那一种
    facts_off = await venue.decide(on)
    snap["no_control"] = {"facts": facts_off.to_dict(), "venue_render": venue.render(facts_off),
                          "prompt_user_chat": app_system(on, "user_chat", "chat", facts_off)}
    (out / "snapshot.json").write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
    # 手机操作用不了的两个状态（手机开着、无障碍没开 / iPhone 操控不了）
    on.modules.set("phone_control", True)
    offs: dict[str, dict] = {}
    nodes = {"a11y_off": phone(a11y="denied"), "control_off": iphone(), "offline": phone(online=False)}
    for state, node in nodes.items():
        monkeypatch.setattr(on.nodes, "list", lambda node=node: [node])
        f = await venue.decide(on)
        offs[state] = {"phone_state": f.phone_state, "facts": f.to_dict(), "venue_render": venue.render(f),
                       "prompt_user_chat": app_system(on, "user_chat", "chat", f)}
        (out / f"venue_{state}.txt").write_text(venue.render(f) + "\n", encoding="utf-8")
        (out / f"rendered_user_chat_{state}.txt").write_text(offs[state]["prompt_user_chat"], encoding="utf-8")
    (out / "off_states.json").write_text(json.dumps(offs, ensure_ascii=False, indent=2), encoding="utf-8")
    for block in (*NOTIFY_BLOCKS, *OFF_VENUE_BLOCKS, "blocks/venue/phone_no_control", "blocks/runtime/module_off_hint", "blocks/shared/tools"):
        (out / "templates" / (block.split("/", 1)[1].replace("/", "_") + ".md")).write_text(prompts.load(block), encoding="utf-8")
    (out / "templates" / "policy_tools.toml").write_text(respath.pkg_file("prompts", "policies", "tools.toml").read_text(encoding="utf-8"),
                                                         encoding="utf-8")


def app_system(app, layout, origin, facts) -> str:
    return app.agent.prompt.build_system("main", "有人找我吗", None, layout=layout, origin=origin, venue_facts=facts)
