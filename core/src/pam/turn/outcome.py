# 结果未知的设备命令（bugs-0.3.9.1 M15）：命令已经发到 Mac / 手机，还没回结果连接就断了（用户关了 App）或超时。
# 设备上多半照样跑完了：线上那一轮 exec.run「sleep 50 再写 bg-done.txt」21:49:28 发出、21:49:34 断开，文件 21:50:19 照常写出；
# 模型却断言「没做成、文件没有写入」，同一轮把同一条命令又发了一遍（离线被拒才没做两遍），还说「等你连上我再跑一遍」，
# 这句结论随后被记忆整理当成事实记下。这里按记录办事，不经模型：
#   record(ctx, out, args)   工具返回 outcome=unknown 时登记进 ctx.turn["unknown_calls"]（显示名 + 归一化参数 + 设备）
#   verified(ctx, out, args) 之后有成功、且结果由同一台设备带回的调用 = 设备回来了、模型能核实：清掉那台设备的登记
#   blocked(ctx, name, key)  同一轮里同一条结果未知的命令再发：不执行，返回说明（重发可能做两遍）
#   pending(ctx)             本轮还没核实的登记（vet.py 把它写进事实表，由模型核对回复有没有说「没做成 / 要重跑」；不再用正则找这类句子，R5）
# meta 标记 MARK：这一轮的助手消息不给记忆整理看（它对结果的说法没有工具记录撑着）。
from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from ..base.toolresult import UNKNOWN, failed, is_unknown  # noqa: F401  成败判定在底座层 base/toolresult（全站只有那一处）；这里转出，回合内沿用 outcome.failed 的写法

if TYPE_CHECKING:
    from ..base.tool_api import ToolContext

MARK = "outcome_unknown"
_DEVICE_KEYS = ("device_id", "node_id")

BLOCKED = {
    "zh": "这条命令本轮已经发到设备上一次，结果没回来（可能已经做完了），这次没有再发：重发可能把同一件事做两遍。"
          "告诉用户结果还没确认；设备在线时先用只读方式核实（读文件、看输出、查列表），核实到没做才重新做。",
    "en": "This command already reached the device once this turn and no result came back (it may have finished), so it was not sent again: "
          "sending it twice could do the same thing twice. Tell the user the result is not confirmed; when the device is online, check read-only "
          "(read the file, look at the output or list) and only redo it if you confirm it did not happen.",
}


def device_of(result: Any) -> str:
    if isinstance(result, dict):
        for k in _DEVICE_KEYS:
            if result.get(k):
                return str(result[k])
    return ""


def _device(out: dict, args: dict) -> str:
    """exec_tool 返回的 _device（工具结果里的 device_id / node_id）优先，其次调用参数里的。"""
    return str(out.get("_device") or "") or device_of(args or {})


def key(name: str, args: dict) -> str:
    return name + "|" + json.dumps({k: v for k, v in (args or {}).items() if k not in ("step", "yield_ms")}, sort_keys=True, ensure_ascii=False, default=str)


def record(ctx: "ToolContext", out: dict, args: dict) -> None:
    if out.get("outcome") != UNKNOWN:
        return
    ctx.turn.setdefault("unknown_calls", []).append({"key": key(out["name"], args), "name": out["name"], "device": _device(out, args)})


def verified(ctx: "ToolContext", out: dict, args: dict) -> None:
    """同一台设备上有成功的调用：设备回来了，模型能核实了；那台设备上的登记清掉（重发、说没做成都交给它按核实结果办）。"""
    calls = ctx.turn.get("unknown_calls")
    if not calls or out.get("status") != "ok":
        return
    dev = str(out.get("_device") or "")  # 只认结果里带回的设备（device.state 离线时也是 ok，不算核实）
    if dev:
        ctx.turn["unknown_calls"] = [c for c in calls if c["device"] != dev]


def blocked(ctx: "ToolContext", name: str, args: dict, lang: str) -> str | None:
    k = key(name, args)
    if any(c["key"] == k for c in ctx.turn.get("unknown_calls") or ()):
        return BLOCKED.get(lang, BLOCKED["zh"])
    return None


def pending(ctx: "ToolContext") -> list[dict]:
    return list(ctx.turn.get("unknown_calls") or ())
