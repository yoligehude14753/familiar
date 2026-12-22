# 工具超时的「结果不确定」（task-system.md F-2，request-lifecycle.md R-04）：工具跑到时限被掐断，对外动作（发邮件 / 消息、付款、写外部系统、跑命令）
# 可能已经做完了，只是没等到结果；再发一遍会做两遍。这里不经模型、按登记里的结构化属性办：
#   outward(tool, approval)   这个工具这次调用算不算对外：审批类型是 ask / payment（含 policy 追加的），或登记了 Tool.side_effect；不看工具名
#   timeout(cname, limit, out) 超时的工具结果：status=unknown + tool / timeout_s / outward；对外的再带 outcome=unknown（同设备命令结果未知，outcome.py：
#                              本轮同一条命令不再发，vet 核对回复有没有说「没做成」）和不要重发的说明；只读的照旧可重试
#   replay(rec, cname)         定时任务重试时遇到上次登记成 unknown 的对外动作：不执行、不出重复的卡，把结果不确定交回（照说明告诉用户、等他确认）
from __future__ import annotations

from typing import Any

from ..mesh.nodes import UNKNOWN

STATE = "unknown"  # run_ledger 记录里的 state；工具结果里的 status
ATTEMPTED = "attempted"  # 发送类动作已经尝试过、结果是失败：如实记失败，但重试时同样的发送不再自动重发（与工具说明「发送失败不要自动重发」一致）

NOTE = {
    "outward": "这一步超时了，动作可能已经做完（对方可能已经收到），结果还没确认。不要说没做成，也不要自动重发同样的动作（可能做两遍）；"
               "如实告诉用户结果不确定，请他确认（先用只读的方式核实，比如看已发送、看记录），他确认没做成再重新做。",
    "read": "这一步超时了，只是读取，没有改动任何东西；可以直接再试一次，或换个办法。",
    "attempted": "这一步上次运行已经尝试发送、结果是失败，这次没有自动重发（对方可能已经收到，或同样的原因还会失败）。把「{label}发送失败」如实写进这次的结果，"
                 "告诉用户原因，他要重发再重发。",
    "replay": "这一步上次运行超时了，结果不确定（可能已经做完），这次没有重发：重发可能做两遍。把「{label}结果不确定」写进这次的结果，请用户确认是否已经做成，"
              "他说没做成再重新做。",
}


def outward(tool: Any, approval: str | None = None) -> bool:
    """按登记里的结构化属性判：要审批的对外动作（ask / payment），或登记了 side_effect 的工具。"""
    if tool is None:
        return False
    from ..tasking.sentinel import effective_approval

    appr = effective_approval(tool.name, approval if approval is not None else tool.approval)
    return appr in ("ask", "payment") or bool(getattr(tool, "side_effect", False))


def timeout(cname: str, limit: float, is_outward: bool) -> dict:
    """工具超时的结果。error 开头仍是「工具超时（Ns）」（stop_report 按它判在途）。"""
    out: dict = {"error": f"工具超时（{limit}s）", "status": STATE, "tool": cname, "timeout_s": limit, "outward": is_outward}
    if is_outward:
        out["outcome"] = UNKNOWN
        out["note"] = NOTE["outward"]
    else:
        out["note"] = NOTE["read"]
    return out


def is_outward_unknown(result: Any) -> bool:
    return isinstance(result, dict) and result.get("status") == STATE and bool(result.get("outward"))


def replay(rec: dict, cname: str) -> tuple[str, dict]:
    """重试链里更早的记录 → (status, 工具结果)。unknown 的不执行，交回用户确认；其余是「已经做完了」。"""
    label = rec.get("label") or cname
    if rec.get("state") == ATTEMPTED:
        return "error", {"error": f"{label}上次运行已尝试发送但失败，这次没有自动重发", "status": ATTEMPTED, "tool": cname, "outward": True, "note": NOTE["attempted"].format(label=label)}
    if rec.get("state") == STATE:
        return "error", {"error": f"{label}上次运行超时，结果不确定，这次没有重发", "status": STATE, "tool": cname, "outward": True,
                         "outcome": UNKNOWN, "note": NOTE["replay"].format(label=label)}
    return "ok", {"already_done": True, "note": f"这一步上次运行已经做完了（{label}），这次没有重复执行；当作已完成，接着做剩下的。"}
