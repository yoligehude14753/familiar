# 派出去的事（手机 / 浏览器任务）收尾 → 主动卡上的「状态 + 一句原因」：全站只有这一张表（底座层，只依赖标准库）。
# 以前四处各写一份（phone_use.card_outcome、card_state.phone_result、browser.manager.card_outcome、proactive_exits 的「被停下了」），
# 已经出现分支不一致，而且「被停下」靠比较一句中文文案认。现在：收尾原因是枚举 Why，卡上的文字只由 TEXT 这一张表出，
# 「是不是被停下」看记下来的 why 码（旧行没记 why 才回头按文案认，见 was_stopped）。
from __future__ import annotations

import json
from enum import Enum
from typing import Callable


class Why(str, Enum):
    DONE = "done"
    NEEDS_USER = "needs_user"  # 停在要他在手机上接手的地方
    STOPPED = "stopped"  # 他自己停的
    DENIED = "denied"  # 他没批准
    TIMED_OUT = "timed_out"  # 等批准超时
    INTERRUPTED = "interrupted"
    UNCONFIRMED = "unconfirmed"  # 结果不明
    NO_CONFIRM = "no_confirm"  # 停在付款前、还没让他确认
    SIGN_IN = "sign_in"
    CODE = "code"
    NEEDS_INPUT = "needs_input"
    FAILED = "failed"  # 没做成：原因用调用方给的 fallback


# 状态词（卡上 run_state 的取值）：done / waiting（要他接一下）/ failed
STATE = {Why.DONE: "done", Why.NEEDS_USER: "waiting", Why.SIGN_IN: "waiting", Why.CODE: "waiting", Why.NEEDS_INPUT: "waiting"}
TEXT: dict[Why, tuple[str, str]] = {
    Why.NEEDS_USER: ("等你在手机上接手", "Waiting for you on the phone"),
    Why.STOPPED: ("被停下了", "Stopped"),
    Why.DENIED: ("你没批准", "You didn't approve it"),
    Why.TIMED_OUT: ("等批准超时了", "The approval timed out"),
    Why.INTERRUPTED: ("中途中断了，没做完", "Interrupted before it finished"),
    Why.UNCONFIRMED: ("结果不明，去手机上看一眼", "Unclear whether it went through; check your phone"),
    Why.NO_CONFIRM: ("停在付款前，还没让你确认，没有付款", "Stopped before paying and hasn't asked you to confirm yet; nothing was paid"),
    Why.SIGN_IN: ("等你登录", "Waiting for you to sign in"),
    Why.CODE: ("等你输验证码", "Waiting for your verification code"),
    Why.NEEDS_INPUT: ("等你回话", "Waiting for your reply"),
}
_DENY = ("deny", "deny_session", "deny_always", "deny_repeat")


def card(why: Why, t: Callable[[str, str], str], fallback: tuple[str, str] | str | None = None) -> tuple[str, str | None, str]:
    """(卡状态, 一句原因, why 码)。t：中英文取一。FAILED 的原因用 fallback：字符串原样（截到 60 字）、二元组按语言取一。"""
    if why is Why.DONE:
        return "done", None, why.value
    if why in TEXT:
        return STATE.get(why, "failed"), t(*TEXT[why]), why.value
    note = fallback if isinstance(fallback, str) else t(*fallback) if fallback else ""
    return "failed", note[:60] or None, Why.FAILED.value


def phone_why(outcome: str | None, *, status: str | None = None, decision: str | None = None, payment_state: str | None = None) -> Why:
    """手机任务收尾结局 → Why。decision / payment_state 只有跑着的那一刻知道（最后一张审批卡的决定、付款状态），账上没有，对账路径不给。
    status 是账上的 status 词：没记结局词时靠它认做成（succeeded）/ 被停（cancelled）。"""
    oc = str(outcome or "").strip()
    if oc == "done" or (not oc and status == "succeeded"):
        return Why.DONE
    if decision in _DENY:
        return Why.DENIED
    if decision == "timed_out":
        return Why.TIMED_OUT
    if oc == "needs_user":
        return Why.NEEDS_USER
    if oc == "stopped" or status == "cancelled":
        return Why.STOPPED
    if oc == "interrupted":
        return Why.INTERRUPTED
    if oc == "unconfirmed":
        return Why.NO_CONFIRM if payment_state == "approval_missing" else Why.UNCONFIRMED
    return Why.FAILED


def was_stopped(run_refs, run_note: str | None = None) -> bool:
    """这张卡上的事是不是他自己停的：看收尾时记下的 why 码；旧行没记 why，才回头按当时卡上那一句认（只给旧数据用，新写入都带 why）。"""
    try:
        refs = json.loads(run_refs) if isinstance(run_refs, str) else (run_refs or {})
    except ValueError:
        refs = {}
    whys = [v.get("why") for v in (refs.values() if isinstance(refs, dict) else ()) if isinstance(v, dict) and v.get("why")]
    if whys:
        return Why.STOPPED.value in whys
    return (run_note or "") in TEXT[Why.STOPPED]
