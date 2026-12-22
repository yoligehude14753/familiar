# 工具参数的公共件：S（参数外壳）、STR / INT / STRS / RULES（常用字段类型）、USER_FACING / WRITERS（常用受众集合）。各工具包只从这里取，不各写一份。
from __future__ import annotations

USER_FACING = frozenset({"chat", "side", "delivery"})
WRITERS = frozenset({"chat", "side", "subagent", "worker", "delivery"})

STR = {"type": "string"}
INT = {"type": "integer"}
STRS = {"type": "array", "items": STR}
RULES = {"type": "array", "description": "L4 验收规则，只用来判断做完没有，不会让审批自动通过（要免批由用户在卡上点「只对这个任务允许」）。每条 {tool?, field, op(in/not_in/eq/regex/domain_in/max_len/contains_none), value, desc}",
         "items": {"type": "object"}}


def S(props: dict, required: list[str] | None = None) -> dict:
    """工具参数外壳（X32、X35：各工具文件各写一份的 S 合成这一份）。"""
    return {"type": "object", "properties": props, "required": required or []}
