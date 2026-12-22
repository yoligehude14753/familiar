# 往还没开始做的手机任务（排队中 / 让路中）里插话：话只是记下，操作器要等这件开始才看得到。
# 交给模型的工具结果必须写明「这件没开始」，不能让它凭「已送进任务」推出「正在办」（11-19 18:01：话插给了排队的任务，模型却回「去程已经在你手机主屏上办了」）。
# 这是工具结果里的事实，不是提示词劝告：note / steered_note / progress 三处都从这里取字。测试：core/tests/test_card_state.py
from __future__ import annotations

from typing import TYPE_CHECKING

from .phone_center import PAUSED, QUEUED

if TYPE_CHECKING:
    from .phone_use import Run


def not_started(run: "Run") -> bool:
    return run.phase in (QUEUED, PAUSED)


NOTE_REPLIED = ("这件手机任务还没开始做（{where}），手机上什么都还没动：这句话只是记下，等它开始后才交给操作器。"
                "不要对用户说「已经在办 / 正在手机上办」，照实说还在排队、没开始；结果自动交回，不要 status 轮询")
NOTE_STEERED = ("用户在聊天里说的这几句只是记在这件任务名下，但这件还没开始做（{where}），手机上什么都没动、也没有哪句已经照做。"
                "不要对用户说已经在办或已经办了；照实说还在排队，开始后才会照这几句做。不要为它们另开 run 或重复 reply")
PROGRESS = "还没开始，排队中"


def where(run: "Run") -> str:
    return "排队中" if run.phase == QUEUED else "让路给别的事，暂停中"
