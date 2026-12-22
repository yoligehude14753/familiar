# 在设备或工作区上跑命令前的危险命令闸（T-041）：exec.run 和 device.invoke（system.run / system.applescript）是同一件事，走同一道闸。
# 这里是工具包对 tasking.danger 的唯一入口：出卡、等批准、批准时设备已掉线就不发、跑完把真实结果写回卡上。
from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from ..tasking import danger

if TYPE_CHECKING:
    from ..base.tool_api import ToolContext


async def guard(app, ctx: "ToolContext", command: str, lang: str, cwd: str, nid: str | None, where: str,
                still_there: Callable[[], bool], gone: Callable[[], dict]) -> tuple[dict | None, str | None]:
    """返回 (挡下时给模型的结果, 卡 id)。批准了但 still_there() 为假（等批准的工夫设备掉线）：卡上写「设备离线，没有执行」，
    结果用 gone()。命令没命中危险清单 / 放行过 → (None, None 或卡 id)。"""
    block, aid = await danger.gate(app, ctx, command, lang, cwd, nid, where)
    if block is None and aid and not still_there():
        danger.offline(app, aid)
        return gone(), aid
    return block, aid


def finish(app, aid: str | None, out) -> None:
    """命令跑完（或没发出去）：把真实结果写回卡上；没出过卡（aid 为空）什么也不做。"""
    danger.ran(app, aid, out)
