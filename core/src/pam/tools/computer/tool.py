# 电脑操作工具（dev-contract T13）：一个工具，动作放进 action，在 Mac / Windows / Linux 节点上执行（macos/Sources/PamMac/ComputerCommands.swift、
# windows/src/node/computer-use.ts）。不点名时按 Mac → Windows → Linux 的顺序选在线的、登记了对应命令的节点。
# 契约目标名是 computer（S1 已放开无点名）；旧名 computer.use 经 alias 照常执行。
# 截图不进模型上下文：节点回的 base64 存到工作区 computer/shots/，结果里换成路径（要看内容再 file.read 这个路径，由能看图的模型看）。用法：register_computer(reg)（tool_assembly.install 调用）
from __future__ import annotations

import base64
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from ...mesh import nodes
from ...mesh.nodes import NodeError, rouse
from ...base.tool_api import Tool, ToolContext
from .. import ToolRegistry

if TYPE_CHECKING:
    from ...app import App

NAME = "computer"
LEGACY_NAME = "computer.use"  # 旧名保留一个版本，调用照常执行
COMPUTER_PLATFORMS = ("macos", "windows", "linux")
ACTIONS = ["screenshot", "click", "double_click", "move", "drag", "scroll", "type", "key", "read_screen", "find_element", "windows", "focus"]
NUM = {"type": "number"}
STR = {"type": "string"}
INT = {"type": "integer"}
PARAMS = {"type": "object", "properties": {
    "action": {"type": "string", "enum": ACTIONS},
    "device_id": {"type": "string", "description": "哪台电脑（device.list 的 node_id，支持 Mac / Windows / Linux）；不给就用第一台在线的电脑（Mac → Windows → Linux）"},
    "x": NUM, "y": NUM, "to_x": NUM, "to_y": NUM, "width": NUM, "height": NUM,
    "button": {"type": "string", "enum": ["left", "right", "middle"]},
    "text": STR, "keys": STR,
    "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
    "app": STR, "role": STR,
    "amount": INT, "limit": INT, "max_depth": INT,
    "screenshot": {"type": "boolean", "description": "read_screen 是否附一张截图，默认 true"},
}, "required": ["action"], "additionalProperties": False}
DESC = ("操作用户的电脑（Mac / Windows / Linux；鼠标、键盘、窗口、读屏）。坐标是屏幕逻辑点（points），主屏左上角为 (0,0)。"
        "先用 read_screen（前台窗口的无障碍树：每个控件的角色、文字、坐标，可附截图）或 find_element（按文字找控件，返回中心坐标）拿到坐标再点，"
        "比看截图猜坐标可靠（read_screen / find_element 只在支持无障碍的平台/节点上报时才可用；没上报时用 screenshot 看）。"
        "action：screenshot（可选 x,y,width,height 截区域）；click（x,y，可选 button）；double_click（x,y）；move（x,y）；"
        "drag（x,y → to_x,to_y）；scroll（x,y,direction，可选 amount）；type（text，支持中文）；key（keys，如 return、cmd+c、cmd+shift+4，Windows/Linux 上 cmd 等同 ctrl）；"
        "read_screen（可选 app 指定应用、x,y 读某点的控件、max_depth、screenshot；给了 app 时结果里还有它的菜单栏状态项 menu_extras：标题、展开的菜单、是否被刘海挡住 hidden_by_notch）；find_element（text，可选 role、app、limit）；"
        "windows（列可见窗口）；focus（app，切到该应用）。截图存进工作区，结果里给 path：要知道截图里是什么用 file.read 读这个 path，要给用户看用 widget.result 交，shape=images。"
        "在电脑上改了他看得见的东西（App 界面、菜单栏小工具、窗口），回复前用 read_screen 或 screenshot 核实实际显示；进程在跑不等于界面对了。"
        "登录框、密码框（read_screen 里标 password_field，内容不返回）和系统授权框不往里输入：Mac 会回 handoff，"
        "请用户自己输完、告诉你后再接着做（输完可以替他按 return 提交）；系统设置、钥匙串、密码类 App 每次都会在 Mac 上先问用户。")

# action → (节点命令, [(工具参数, 命令参数)], 必需的工具参数)
ROUTES: dict[str, tuple[str, list[tuple[str, str]], list[str]]] = {
    "screenshot": ("computer.screenshot", [("x", "x"), ("y", "y"), ("width", "width"), ("height", "height")], []),
    "click": ("computer.click", [("x", "x"), ("y", "y"), ("button", "button")], ["x", "y"]),
    "double_click": ("computer.click", [("x", "x"), ("y", "y"), ("button", "button")], ["x", "y"]),
    "move": ("computer.move", [("x", "x"), ("y", "y")], ["x", "y"]),
    "drag": ("computer.drag", [("x", "x1"), ("y", "y1"), ("to_x", "x2"), ("to_y", "y2"), ("button", "button")], ["x", "y", "to_x", "to_y"]),
    "scroll": ("computer.scroll", [("x", "x"), ("y", "y"), ("direction", "direction"), ("amount", "amount")], ["x", "y", "direction"]),
    "type": ("computer.type", [("text", "text")], ["text"]),
    "key": ("computer.key", [("keys", "keys")], ["keys"]),
    "read_screen": ("computer.read_screen", [("x", "x"), ("y", "y"), ("max_depth", "max_depth"), ("app", "app"), ("screenshot", "screenshot")], []),
    "find_element": ("computer.find_element", [("text", "text"), ("role", "role"), ("app", "app"), ("limit", "limit")], ["text"]),
    "windows": ("computer.window.list", [], []),
    "focus": ("computer.window.focus", [("app", "app")], ["app"]),
}


def _save_b64(app, data: str, ext: str) -> dict:
    raw = base64.b64decode(data)
    out: dict = {"bytes": len(raw)}
    ws = getattr(app, "ws", None)
    root = getattr(ws, "root", None)
    if root is None:
        return out
    rel = f"computer/shots/{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}.{ext}"
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(raw)
    out["path"] = rel
    return out


def strip_images(app, res: dict) -> dict:
    """result 里的 png_base64 / jpeg_base64 / screenshot 换成工作区路径，base64 不进模型上下文。"""
    saved: list[str] = []
    r = dict(res)
    for k, ext in (("png_base64", "png"), ("jpeg_base64", "jpg")):
        if isinstance(r.get(k), str) and r[k]:
            info = _save_b64(app, r.pop(k), ext)
            r.setdefault("bytes", info["bytes"])
            if "path" in info:
                r["path"] = info["path"]
                saved.append(info["path"])
        else:
            r.pop(k, None)
    s = r.get("screenshot")
    if isinstance(s, str):
        if s:
            info = _save_b64(app, s, "png")
            r["screenshot"] = info
            saved += [info["path"]] if "path" in info else []
        else:
            r.pop("screenshot")
    elif isinstance(s, dict):
        b64, ext = (s.get("jpeg_base64"), "jpg") if s.get("jpeg_base64") else (s.get("png_base64"), "png")
        shot = {k: v for k, v in s.items() if k not in ("jpeg_base64", "png_base64")}
        if b64:
            info = _save_b64(app, b64, ext)
            shot.update(info)
            saved += [info["path"]] if "path" in info else []
        r["screenshot"] = shot
    if saved:
        r["note"] = f"截图已存到 {', '.join(saved)}；要知道截图里是什么用 file.read 读这个路径（会交给能看图的模型），要给用户看用 widget.result 交，shape=images。"
    return r


async def _computer(app: "App", ctx: ToolContext, a: dict):
    action = a.get("action")
    if action not in ROUTES:
        return {"error": f"不认识的 action：{action}"}
    cmd, mapping, need = ROUTES[action]
    missing = [k for k in need if a.get(k) is None]
    if missing:
        return {"error": f"{action} 需要 {', '.join(missing)}"}
    params = {dst: a[src] for src, dst in mapping if a.get(src) is not None}
    if action == "double_click":
        params["double"] = True
    if ctx.session_id:
        params["session"] = {"id": ctx.session_id}  # Mac 提示条（T-133）：同一个窗口同一时间只给一段对话，按「停止」/ Esc 停这段对话
    if not a.get("device_id"):
        await rouse(app, COMPUTER_PLATFORMS, cmd)
    p = nodes.pick(app, platforms=COMPUTER_PLATFORMS, need_cmds={p: (cmd,) for p in COMPUTER_PLATFORMS},
                   device_id=a.get("device_id"), what="电脑操作只支持 Mac、Windows 或 Linux", ordered=True)
    if p.error:
        return {"error": p.error}
    try:
        out = await app.nodes.invoke(p.node_id, cmd, params)
    except NodeError as e:
        return e.as_result(app)
    except KeyError as e:
        return {"error": str(e)}
    if isinstance(out, dict) and isinstance(out.get("result"), dict):
        out = {**out, "result": strip_images(app, out["result"])}
    return out


def register_computer(reg: ToolRegistry) -> None:
    reg.register(Tool(NAME, DESC, PARAMS, _computer, location="node", audiences=frozenset({"chat", "side"}), approval="never"))
    reg.alias(LEGACY_NAME, NAME)
