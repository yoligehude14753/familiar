# 目标的类别判断（底座层，只依赖标准库）：多个单元（夜间学习、账本、目标引擎）都要问「这是不是用户自己的目标」，
# 判断放在这里，谁都能用，不用为它去依赖 tasking 单元。
from __future__ import annotations

import json


def is_user_goal(g: dict) -> bool:
    """「用户自己的目标」的唯一判断：source 是 user_goal（空按 user_goal）、并且不是 Familiar 从别的 AI 工具会话里接来的（loop_cfg.origin 为空）。
    接来的目标 source 也是 user_goal，只靠 source 分不开；账本、pulse、夜间学习都用这一个，别各写一份特判。"""
    if (g.get("source") or "user_goal") != "user_goal":
        return False
    raw = g.get("loop_cfg")
    if not raw:
        return True
    try:
        cfg = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return True
    return not (isinstance(cfg, dict) and cfg.get("origin"))
