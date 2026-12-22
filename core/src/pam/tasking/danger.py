# 危险命令执行前确认（T-041，DEC-51 / R3-13）：exec.run 的命令命中危险清单（shell_warn，10 类）时，执行前在发起它的对话里出一张危险命令卡，
# 各端都能批；卡上「这一类以后不用问」按类记下，**只在这个对话里、有寿命（approvals.toml danger_grant_ttl_s）和次数
# （danger_grant_max_uses）**——以前它是全局永久、跨设备生效，点一次就把一整类命令永久静音了。设置 › 权限「危险命令的类」能看能撤。
# 新装默认 `[permissions] exec_ask_all = true`，但这句「每条命令都先问」现在由 execution_mode 接管（P16 双层权限）：
# workspace / full 只问危险命令；只有把沙箱显式关掉（PAM_EXEC_BWRAP=0）时才回到「每条都问」。工作区（服务器、本机核）和 Mac 上的命令一样。
# 不进「全部允许」、系统通知上不能批（只提醒，点开看完整命令再批）。删文件就是彻底删、覆盖不另做备份，不单设「删除文件」档。
# 用法：block, aid = await gate(app, ctx, command, lang, cwd, node_id, device_display)；block 不为 None 时直接作为工具结果返回、命令不执行；
# 执行完 ran(app, aid, out) 把真实结果写回卡上（已执行 / 已执行但报错 / 设备离线没有执行）。
from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from ..base import design, locale as i18n
from ..guard import shell_warn
from ..jobs.approval_card import DANGER_TOOL

if TYPE_CHECKING:
    from ..app import App
    from ..base.tool_api import ToolContext

HINT = {
    "deny": "用户没有同意执行这条危险命令，命令没有跑。照实告诉他没有执行，不要换个写法再试。",
    "timed_out": "这条危险命令等确认等过期了，命令没有跑。告诉他没有执行，需要的话他会让你再试一次。",
    "deny_repeat": "这一轮里这条命令已经被拒绝或过期过，没有再问也没有执行。",
}


def enabled() -> bool:
    return bool(design.policy("approvals").get("danger.confirm", True))


def ask_all(app: "App") -> bool:
    """「每条命令都先问」（`[permissions] exec_ask_all`）现在还该不该生效。

    P16 的双层权限里，Agent 对本机命令的自主范围由 `[permissions] execution_mode` 管：workspace / full 只问命中危险清单的命令
    （工作区内、沙箱里的非危险命令免逐条弹卡），read_only 档根本不给跑写命令（exec 工具先拒）。
    只有**沙箱被显式关掉**（`PAM_EXEC_BWRAP=0`，POSIX）时才回到「每条都问」：沙箱不在，就别静默执行——暗门因此不再有
    「关掉沙箱 = 少一堆弹窗」的收益。Windows 本机核没有系统沙箱，按 P16 走「cwd 锁工作区 + 路径参数边界校验 + 危险命令弹卡」，
    条条弹窗会直接毁掉体验，所以这里不追加。"""
    if os.name == "nt":
        return False
    if os.environ.get("PAM_EXEC_BWRAP", "1") != "0":
        return False
    return bool(getattr(getattr(app, "cfg", None), "exec_ask_all", False))


def _tool():
    from ..base.tool_api import Tool

    async def _never(app, ctx, a):  # 送审用的占位：真正执行的是 exec.run
        return {}

    return Tool(DANGER_TOOL, "危险命令执行前确认", {"type": "object"}, _never, approval="ask")


async def gate(app: "App", ctx: "ToolContext", command: str, lang: str, cwd: str, node_id: str | None,
               device_display: str) -> tuple[dict | None, str | None]:
    """命中危险清单就送审。返回 (挡下时给模型的结果, 审批卡 id)；没命中 / 放行过这几类 → (None, None 或卡 id)。"""
    keys = shell_warn.hits(command, lang)
    if not keys and ask_all(app):
        keys = [shell_warn.EXEC_ANY]  # 沙箱被关掉时：没命中危险清单的命令也先问（D-ASK-08）
    if not keys or not enabled():
        return None, None
    ul = i18n.effective(app)
    args = {"command": command, "lang": lang, "cwd": cwd, "device_id": node_id or "", "device_display": device_display,
            "classes": [{"key": k, "label": shell_warn.label(k, ul), "reason": shell_warn.reason(k, ul)} for k in keys]}
    turn = getattr(ctx, "turn", None) or {}
    g = await app.sentinel.gate_for_turn(_tool(), args, ctx, message_id=turn.get("message_id"))
    if g.allowed:
        return None, g.approval_id
    from .sentinel import blocked_result

    labels = "、".join(shell_warn.label(k, ul) for k in keys)
    return blocked_result(g, command=f"危险命令（{labels}）",
                          hint=HINT.get(g.decision, HINT["deny"])), g.approval_id


def _tail(out: dict) -> str:
    for k in ("stderr", "output", "stdout", "error"):
        lines = [x.strip() for x in str(out.get(k) or "").splitlines() if x.strip()]
        if lines:
            return lines[-1]
    return ""


def ran(app: "App", approval_id: str | None, out: Any) -> None:
    """批准后的真实结果写回卡上（结果行只写真实结果）：退出码 0 / 转后台 = 已执行；非 0 = 已执行，但命令报错：最后一行；
    别的错误 = 没做成：原因。批准时设备已掉线的由 offline() 写。"""
    if not approval_id:
        return
    o = out if isinstance(out, dict) else {}
    sn = app.sentinel
    if o.get("error"):
        sn.set_outcome(approval_id, "failed", str(o["error"]))
    elif o.get("status") == "running_in_background" or o.get("exit_code") in (0, None):
        sn.set_outcome(approval_id, "ran")
    else:
        sn.set_outcome(approval_id, "ran_failed", _tail(o) or f"exit {o.get('exit_code')}")


def offline(app: "App", approval_id: str | None) -> None:
    """批准了、但那台设备这时已经不在线：命令没发出去，卡上写「设备离线，没有执行」。"""
    if approval_id:
        app.sentinel.set_outcome(approval_id, "offline")
