# forget 工具：两段式遗忘。（X35 拆分，纯搬家）
from __future__ import annotations

from typing import TYPE_CHECKING

from ...mem import forget
from ...base.tool_api import Action, action_tool
from .. import ToolRegistry
from .._schema import STR, STRS

if TYPE_CHECKING:
    from .. import ToolRegistry


CS = frozenset({"chat", "side"})  # 写类 / 只在用户对话里


def register(reg: ToolRegistry) -> None:
    T = reg.register
    T(action_tool("forget", "让你忘掉某件事（两段式）。", {
        "plan": Action(forget._plan, {"queries": STRS, "topic": STR}, ["queries"],
                       "用户明确要你忘掉、别再记得、删掉你记的某件事时先调：只读地找出它在记忆各处的副本，返回要清的类别、条数和清不掉的部分。"
                       "queries 给能找到它的 2 到 3 个说法；topic 照他的原话写一个短语，说清要忘掉的是哪类事，给他看，不写成关键词。结果配一张预览卡（把 embed_token 写进回复），他在卡上点「忘掉」就清掉并以后不再记。"
                       "只是改一条事实、换个偏好时不用它，直接改记忆。"),
        "confirm": Action(forget._confirm, {"plan_id": STR}, ["plan_id"],
                          "他没点卡、在聊天里明确说同意时才调，效果和卡上点「忘掉」一样。没回、含糊、只同意一部分都不算。"),
    }, audiences=CS, summary="遗忘：找出某件事在记忆里的所有副本，用户同意后一起清掉", approval="never"))
