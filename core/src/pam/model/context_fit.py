# 发给模型前的上下文兜底（滚动 compaction 只在回合开头按 trigger_chars 触发；一轮里几十步工具输出、或单条极大的输出照样会超）。
# 只改请求副本，不动库里的历史：从最旧的原子组删起（带 tool_calls 的助手消息和它的结果是一组，不拆开）。
# 系统提示、本轮输入那条和最后一组不删；用户和助手的正文、工具参数不截。删了哪些交给调用方告诉模型；删光可删的还超就报给调用方，不硬发（T-163）。
# 单位：size / fit 的 limit、fixed 和返回的超出量都是 token（docs/design/context-budget.md）。按行用 tokens.estimate_budget 估算
# （宁高勿低：UTF-8 每 4 字节 1 token、中日韩字 1.5、图每张 4096）。工具正文一字不改；measure 可按最终请求体计量，tools_only 只移除工具往来。
from __future__ import annotations

import json
import logging
from typing import Callable

from .tokens import estimate_budget

log = logging.getLogger("pam.context_fit")


def _decoded(value):
    """库行里 content（多段内容）和 tool_calls 存成 JSON 字符串：解开再算，免得转义的引号被重复计数。"""
    if isinstance(value, str) and value.startswith(("[{", "[]")):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _row_tokens(row: dict) -> int:
    """一行（库行或 OpenAI 消息）的 token 估算：正文、多段内容里的图片、工具调用都算。"""
    message = {"role": row.get("role"), "content": _decoded(row.get("content"))}
    tool_calls = _decoded(row.get("tool_calls"))
    if tool_calls:
        message["tool_calls"] = tool_calls
    return estimate_budget([message])


def size(rows: list[dict]) -> int:
    """这些行合起来约多少 token。"""
    return sum(_row_tokens(row) for row in rows)


def _groups(rows: list[dict]) -> list[list[int]]:
    """原子组（行下标）：tool 行并进前面最近一条还在收结果的带 tool_calls 的助手消息那组；其余每行一组。"""
    groups: list[list[int]] = []
    owner: dict[str, int] = {}  # tool_call_id -> 组下标
    for i, r in enumerate(rows):
        if r.get("role") == "tool" and r.get("tool_call_id") in owner:
            groups[owner[r["tool_call_id"]]].append(i)
            continue
        groups.append([i])
        tc = r.get("tool_calls")
        if tc:
            try:
                calls = json.loads(tc) if isinstance(tc, str) else tc
            except ValueError:
                calls = []
            for c in calls or []:
                owner[c.get("id")] = len(groups) - 1
    return groups


# 出处：nanoMuse nanomuse/agent/context.py fit_context（GPL-3.0-or-later，commit f86708a）；改为返回删掉的行和仍超出的 token 数、按 token 计量
def fit(rows: list[dict], limit: int, *, fixed: int = 0, pinned: set[str] | None = None,
        measure: Callable[[list[dict], list[dict]], int] | None = None, tools_only: bool = False) -> tuple[list[dict], list[dict], int]:
    """rows：发给模型前的消息行（库行格式：role / content / tool_calls / tool_call_id / message_id）。
    limit：token 上限（0 也按零预算处理）；fixed：系统提示、工具定义等不在 rows 里、但一起发的 token 数；pinned：不删的 message_id（本轮输入）。
    返回 (新列表, 删掉的行, 仍超出的 token 数)；放得下时第三项是 0，超不了就原样返回 rows。"""
    count = measure or (lambda kept, dropped: size(kept) + fixed)
    total = count(rows, [])
    if total <= limit:
        return rows, [], 0
    before, n0 = total, len(rows)
    pinned = pinned or set()
    groups = _groups(rows)
    drop: set[int] = set()
    for g in groups[:-1]:
        if total <= limit:
            break
        if tools_only and not any(rows[i].get("tool_calls") for i in g):
            continue
        if any(rows[i].get("message_id") in pinned for i in g):
            continue
        drop.update(g)
        total = count([r for i, r in enumerate(rows) if i not in drop], [r for i, r in enumerate(rows) if i in drop])
    dropped = [r for i, r in enumerate(rows) if i in drop]
    rows = [r for i, r in enumerate(rows) if i not in drop]
    if total > limit:
        log.warning("context fit: still %d tokens over %d after dropping %d of %d messages", total - limit, limit, len(drop), n0)
    else:
        log.info("context fit: dropped %d oldest of %d messages (%d -> %d tokens)", len(drop), n0, before, total - fixed)
    return rows, dropped, max(total - limit, 0)


def fit_context(rows: list[dict], limit: int, *, fixed: int = 0, pinned: set[str] | None = None) -> list[dict]:
    """只要裁剪后的行（删光可删的还超也照样返回）。"""
    return fit(rows, limit, fixed=fixed, pinned=pinned)[0]


def dropped_note(dropped: list[dict], lang: str = "zh") -> str:
    """告诉模型这次没带上的较早消息：几条、各是什么，工具结果写出是哪些工具。"""
    users = sum(1 for r in dropped if r.get("role") == "user")
    replies = sum(1 for r in dropped if r.get("role") == "assistant")
    call_names = {call.get("id"): (call.get("function") or {}).get("name", "")
                  for row in dropped for call in (_decoded(row.get("tool_calls")) or [])}
    tools = [str(r.get("name") or call_names.get(r.get("tool_call_id")) or "") for r in dropped if r.get("role") == "tool"]
    names = "、".join(dict.fromkeys(x for x in tools if x))[:200]
    if lang == "en":
        return (f"[Context] This turn got too long to fit, so the {len(dropped)} earliest messages were left out of what you see now "
                f"({users} from the user, {replies} of your replies, {len(tools)} tool results{': ' + names if names else ''}). "
                "They are still in the chat history; call the tool again if you need a result you no longer see, and don't assume what it said.")
    return (f"[上下文] 这一轮内容太长，为放进模型的上下文，这次发给你的没带上更早的 {len(dropped)} 条消息"
            f"（用户消息 {users} 条、你的回复 {replies} 条、工具结果 {len(tools)} 条{'：' + names if names else ''}）。"
            "它们还在聊天记录里；需要看不到的工具结果就重新调用，不要凭印象说它的内容。")
