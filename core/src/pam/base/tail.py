# 会话尾形与工具调用配对：上一轮中途断掉（停止、重启、主备接管、Mac 休眠）后，历史停在什么形状、发给模型前怎么补齐。
# classify 只回答"尾巴是什么形状"，不管会话是不是还在跑——调用方先确认没有回合在跑再用它。
# pair_tool_calls 只改发给模型的请求副本，不落库（停止后库里不存 tool 行，见 test_history_stop_toolcards）。
from __future__ import annotations

import json
import logging

from ..chat.sessions import meta_of

log = logging.getLogger("pam.tail")

TOOL_RESULT_TAIL = "tool_result_tail"  # 工具都有结果，但下一步模型调用没发出
ASSISTANT_TOOL_USE = "assistant_tool_use"  # 模型要了工具，有的没有结果
UNANSWERED_USER = "unanswered_user"  # 用户（或后台交回）的消息之后什么都没有
NONE = "none"  # 正常结束（最后一条是助手正文），或没有可续的东西

INTERRUPTED = {
    "zh": "（没有结果：这一步还没执行完，这一轮就被中断了——停止、重启或主备切换。动作可能已部分生效，先核对状态，不要自动重复对外发送或付款。）",
    "en": "(No result: this turn was interrupted before the call finished — stopped, restarted or failed over. It may have partly taken effect; "
          "check the state first and do not automatically repeat any outbound send or payment.)",
}


def turn_steered(meta: dict) -> bool:
    """这条用户消息的 meta.steer 是不是「并进了某一轮」（M39）。转给在途手机 / 浏览器任务的记号（target.kind 为 phone / browser，M46）不算：
    那句话自己就是一轮的开头，这一轮照常回它。"""
    s = meta.get("steer")
    return bool(s) and not (isinstance(s, dict) and (s.get("target") or {}).get("kind") in ("phone", "browser"))


def _calls(row: dict) -> list:
    tc = row.get("tool_calls")
    if isinstance(tc, str):
        try:
            tc = json.loads(tc or "[]")
        except ValueError:
            tc = []
    if not tc:
        return []
    return tc if isinstance(tc, list) else [tc]


def _valid_call(call) -> bool:
    """调用项结构是否完整（对象且 function 是对象）；null / function 非对象按未决调用处理。"""
    return isinstance(call, dict) and isinstance(call.get("function"), dict)


# 出处：nanoMuse android/src/android/app/src/main/java/com/openminis/app/agent/InterruptedTailDetector.kt（GPL-3.0-or-later，commit f86708a）
def classify(rows: list[dict]) -> str:
    """rows：库里的消息行（未压缩的，按时间正序）。看最后一条：
    tool → 最近一条带 tool_calls 的助手消息还有没结果的调用（含畸形项）算 ASSISTANT_TOOL_USE，否则 TOOL_RESULT_TAIL；
    助手带 tool_calls → ASSISTANT_TOOL_USE；助手正文 → NONE（写到一半被停的也算，端上已看到）；
    user：压缩摘要、空消息 → NONE，其余（用户的话、交回、本轮的运行时提醒）→ UNANSWERED_USER。
    并进正在跑的那一轮的话、转给在途任务的话（meta.steer）和随它补的运行时说明已经有人接走，不算没回答的输入，跳过（M39、M46）。"""
    rows = [r for r in rows if not meta_of(r).get("compaction")
            and not (r.get("role") == "user" and (meta_of(r).get("steer") or meta_of(r).get("runtime") == "steer"))]
    if not rows:
        return NONE
    last = rows[-1]
    role = last.get("role")
    if role == "tool":
        answered: set[str] = set()
        for r in reversed(rows):
            if r.get("role") == "tool":
                answered.add(r.get("tool_call_id") or "")
            elif calls := _calls(r):
                return ASSISTANT_TOOL_USE if any(not _valid_call(c) or c.get("id") not in answered for c in calls) else TOOL_RESULT_TAIL
        return TOOL_RESULT_TAIL
    if role == "assistant":
        return ASSISTANT_TOOL_USE if _calls(last) else NONE
    if role == "user":
        if not (last.get("content") or "").strip() and not meta_of(last).get("attachments"):
            return NONE
        return UNANSWERED_USER
    return NONE


def interrupted(shape: str) -> bool:
    return shape != NONE


def directive(shape: str) -> str | None:
    """恢复后下一轮给模型的一次性本轮指令（blocks/turn_directives/<名>）；不用续跑的返回 None。"""
    if shape in (TOOL_RESULT_TAIL, ASSISTANT_TOOL_USE):
        return "interrupted_tools"
    if shape == UNANSWERED_USER:
        return "interrupted_reply"
    return None


def resume_text(shape: str, base: str) -> str:
    """混合执行恢复时自动起的隐藏回合用的说明：base 是调用方原来的文案，按尾形补一句。"""
    if shape == UNANSWERED_USER:
        return base + "上一轮还没回复用户最后那条消息，先回答它。"
    if shape == ASSISTANT_TOOL_USE:
        return base + "有工具调用没有结果，按“结果未知”处理。"
    return base


# 出处：nanoMuse nanomuse/agent/core.py _repair_dangling_tool_calls（GPL-3.0-or-later，commit f86708a）
def pair_tool_calls(msgs: list[dict], lang: str = "zh") -> list[dict]:
    """OpenAI 格式的请求副本：每条带 tool_calls 的助手消息后面紧跟它的全部 tool 结果（供应商要求）。
    - 结果在后面但中间夹了别的消息（执行中插话、隐藏提醒）：结果挪到助手消息后面，夹着的消息顺延；
    - 没有结果（停止、重启、接管时正在跑）：补一条 interrupted 结果；
    - 没有对应助手调用的 tool 消息（compaction 边界）和重复结果：丢掉。"""
    out: list[dict] = []
    i, n, fixed = 0, len(msgs), 0
    while i < n:
        m = msgs[i]
        i += 1
        if m.get("role") == "tool":
            fixed += 1
            continue
        out.append(m)
        if m.get("role") != "assistant" or not _calls(m):
            continue
        ids = [tc.get("id") if isinstance(tc, dict) else None for tc in _calls(m)]
        got: dict[str, dict] = {}
        rest: list[dict] = []
        while i < n and msgs[i].get("role") != "assistant":
            x = msgs[i]
            i += 1
            if x.get("role") == "tool":
                if x.get("tool_call_id") in ids and x["tool_call_id"] not in got:
                    got[x["tool_call_id"]] = x
                    fixed += bool(rest)
                else:
                    fixed += 1
            else:
                rest.append(x)
        for cid in ids:
            if cid in got:
                out.append(got[cid])
            else:
                out.append({"role": "tool", "tool_call_id": cid, "content": json.dumps({"error": "interrupted", "note": INTERRUPTED.get(lang, INTERRUPTED["zh"])}, ensure_ascii=False)})
                fixed += 1
        out.extend(rest)
    if fixed:
        log.info("paired tool calls for request: %d fix(es)", fixed)
    return out
