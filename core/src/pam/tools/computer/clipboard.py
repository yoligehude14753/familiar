# 剪贴板工具（dev-contract §3 clipboard）：read / write，路由到 Mac 或 Android 节点的 clipboard.get / clipboard.set。
# 契约目标名是 clipboard（S1 已放开无点名）；旧名 clipboard.use 经 alias 照常执行。
# 不给 device_id 时先用在线的 Mac，再用在线的 Android。用法：register_clipboard(reg)（tool_assembly.install 调用）
from __future__ import annotations

from typing import TYPE_CHECKING

from ...guard import credentials
from ...mesh import nodes
from ...mesh.nodes import NodeError, rouse
from ...base.tool_api import Tool, ToolContext
from .. import ToolRegistry

if TYPE_CHECKING:
    from ...app import App

NAME = "clipboard"
LEGACY_NAME = "clipboard.use"  # 旧名保留一个版本，调用照常执行
PLATFORMS = ("macos", "android", "ios")  # 不点名时按这个顺序取；iPhone 只在 Familiar 在前台时能读写
PARAMS = {"type": "object", "properties": {
    "action": {"type": "string", "enum": ["read", "write"]},
    "device_id": {"type": "string", "description": "哪台设备（device.list 的 node_id，Mac、Android 或 iPhone）；不给先用在线的 Mac，再用手机"},
    "text": {"type": "string", "description": "write：要放进剪贴板的文字"},
}, "required": ["action"], "additionalProperties": False}
DESC = ("读或写用户设备的剪贴板文字。action=read 读当前复制的文字；action=write 把 text 放进剪贴板（用户可以直接粘贴）。"
        "Android 只有 App 在前台时能读，iPhone 读写都要 Familiar 在前台，不在前台会回 foreground_required。")


def _mask(text: str) -> str:
    """剪贴板常是刚复制的密码 / 密钥：机器密钥和「密码是 xxx」这类值先打码再给模型（前台后台同一条路）。"""
    return credentials.redact(credentials.redact_secrets(text))[0]


async def _clipboard(app: "App", ctx: ToolContext, a: dict):
    action = a.get("action")
    if action not in ("read", "write"):
        return {"error": f"不认识的 action：{action}"}
    if action == "write" and a.get("text") is None:
        return {"error": "write 需要 text"}
    if not a.get("device_id"):
        await rouse(app, ("macos", "android"))
    p = nodes.pick(app, platforms=PLATFORMS, device_id=a.get("device_id"), what="剪贴板只支持 Mac、Android 和 iPhone", ordered=True)
    if p.error:
        return {"error": p.error}
    node = p.node_id
    cmd, params = ("clipboard.get", {}) if action == "read" else ("clipboard.set", {"text": a["text"]})
    try:
        r = await app.nodes.invoke(node, cmd, params)
        if action == "read" and isinstance(r, dict) and isinstance(r.get("text"), str):
            r = {**r, "text": _mask(r["text"])}
        return r
    except NodeError as e:
        return e.as_result(app)
    except KeyError as e:
        return {"error": str(e)}


def register_clipboard(reg: ToolRegistry) -> None:
    reg.register(Tool(NAME, DESC, PARAMS, _clipboard, location="node", audiences=frozenset({"chat", "side", "worker"}), approval="never"))
    reg.alias(LEGACY_NAME, NAME)
