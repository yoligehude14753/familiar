# 工具失败回包与能力清单同源（CORE-ARCH-6，v2 第六轮 V2-A06 / V2-PE11 的根治点）。
# 病灶（6C r6b-ds-1211-1705 的实跑证据）：connector_search 失败回包写着
#   「这些服务归的功能这版还没开放…照实说现在做不了，不给配置步骤，也不要换别的办法替代」
# 模型逐字照着回，用户听到「邮件这版没开放」——而同一轮 phone.use 是挂着的、邮件本该走手机通道。
# 修法不在提示词里加狠话：失败回包自己带 channels / fallback_hint，和 manifest 用同一个 Facts、同一个三态。
# 跑：core/.venv/bin/python -m pytest core/tests/test_capability_failure_contract.py -q
from __future__ import annotations

import inspect

from pam.base import toolfail
from pam.runtime import capabilities as cap
from pam.turn import turn_tools

ACCOUNTS_HIDDEN = {
    "error": "「邮件、日历和联系人」功能已关闭",
    "note": ("这些服务归的功能这版还没开放（不是用户少配了什么，他在设置里也打不开）：照实说现在做不了，"
             "不给配置步骤，也不要换别的办法替代。"),
    "fail": {"kind": "module_hidden", "user_action": "tell_user", "retryable": False,
             "subject": "邮件、日历和联系人", "module": "accounts", "tool": "connector_search"},
}
FEISHU_OFF = {"error": "飞书还没连接：让用户在 设置 › 服务 › 飞书 点一次「登录」，登录完再让我重试。"}


def _pair_phone(app) -> None:
    """配对过一台安卓手机（通道存在性不看在线状态，和 capability manifest 的判据一致）。"""
    app.nodes.register("phone1", "他的安卓手机", "android", [])


def _phone_channel_on(app) -> None:
    app.modules.set("phone", True)
    app.modules.set("phone_control", True)  # phone.use 归它（modules/sensitive.toml）
    _pair_phone(app)


def _failed(tool: str, raw: dict) -> dict:
    """走真实出口的两步：normalize 判失败 + attach 挂 fail / user_wording（和 ToolExecutor 出口同一对函数）。"""
    return toolfail.attach(raw, toolfail.normalize(tool, raw))


# ---------- 有设备通道：失败回包自己说清「还能走哪条」 ----------
def test_connector_hidden_with_phone_channel_carries_channels_and_hint(app):
    _phone_channel_on(app)
    assert "phone.use" in app.tools.display_names("chat", 0)  # 前提：这一轮真挂上了

    before = _failed("connector_search", ACCOUNTS_HIDDEN)
    assert "这版还没开放" in before["user_wording"]  # 前提：旧契约就是在说「做不了」

    out = cap.annotate_failure(app, "connector_search", before, audience="chat")
    assert out["channels"]["mail"] == cap.DEVICE_UI_FALLBACK
    assert out["channels"]["calendar"] == cap.DEVICE_UI_FALLBACK
    assert "本域原生未连，可走设备通道：phone.use 打开" in out["fallback_hint"]
    assert "邮箱 App" in out["fallback_hint"]
    assert "做不了" not in out["user_wording"]  # 有通道就不许说做不了
    assert "不要换别的办法替代" not in out["note"]
    assert out["fail"]["kind"] == "module_hidden"  # 事实不变：这次确实没走原生通道


def test_feishu_not_connected_with_phone_channel_says_use_phone(app):
    _phone_channel_on(app)
    before = _failed("feishu.search", FEISHU_OFF)
    out = cap.annotate_failure(app, "feishu.search", before, audience="chat")
    assert out["channels"]["feishu"] == cap.DEVICE_UI_FALLBACK
    assert "飞书" in out["fallback_hint"] and "phone.use" in out["fallback_hint"]
    assert "还没连接" in out["error"]  # 原话留着：连没连是事实，怎么绕过去才是契约该说的


# ---------- 没有设备通道：一个字都不许放宽 ----------
def test_without_phone_channel_nothing_is_added(app):
    app.modules.set("phone", False)
    before = _failed("connector_search", ACCOUNTS_HIDDEN)
    out = cap.annotate_failure(app, "connector_search", before, audience="chat")
    assert out == before
    assert "channels" not in out and "fallback_hint" not in out


def test_unmapped_tool_is_left_alone(app):
    _phone_channel_on(app)
    before = _failed("exec.run", {"error": "命令退出码 1"})
    assert cap.annotate_failure(app, "exec.run", before, audience="chat") == before


def test_domains_for_tool_by_prefix_and_by_name(app):
    assert cap.domains_for_tool("mail.search") == ("mail",)
    assert cap.domains_for_tool("feishu.search") == ("feishu",)
    assert cap.domains_for_tool("connector_search") == ("mail", "calendar")
    assert cap.domains_for_tool("exec.run") == ()


# ---------- 接线：出口那一行不许被后来的改动丢掉 ----------
def test_tool_executor_exit_injects_the_contract(app):
    body = inspect.getsource(turn_tools.ToolExecutor.exec_tool_body)
    assert "capabilities.annotate_failure(self.app, cname, result" in body
    assert body.index("toolfail.attach(result, fail_)") < body.index("capabilities.annotate_failure")
