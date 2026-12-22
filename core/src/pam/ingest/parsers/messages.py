# 消息与通话解析器（C0 设计 §2.1 E，用户 §10 #3：短信、通话全进画像）：iMessage（Mac chat.db）/ Android 短信 / 通话记录
# → 按「联系人 + 本地日期」聚合成一条：kind=message（当天和这个人的来往，按时间列出，「我」/对方）、kind=call（当天和这个人的通话次数、时长、未接）。
# 验证码短信整条换成「[验证码短信]」，其余抹掉验证码和重置链接（设计 §2.2）。号码只进 entities，text 用名字（没名字时用号码末四位）。
# 用法：parse_messages([{"handle": "+86138...", "name": "王小明", "text": "...", "date": 1762700000, "is_from_me": 0}], tz=tz)
#       parse_calls([{"number": "...", "name": "...", "date": ..., "duration": 63, "type": "incoming|outgoing|missed"}], tz=tz)
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from . import _OTP, _OTP_REV, clip, day_of, hm, observation, one_line, scrub_codes, to_epoch
from ._common import items

PER_DAY = 200  # 每人每天最多列几条
MSG_CHARS = 300
_CODE_SMS = re.compile(r"(?i)(验证码|校验码|动态码|verification code|security code|one[- ]time|otp)")


def _who(m: dict) -> tuple[str, str]:
    """(显示名, 号码 / handle)：名字优先；没有名字用号码末四位。"""
    handle = one_line(str(m.get("handle") or m.get("address") or m.get("number") or m.get("phone") or m.get("chat_identifier") or ""))
    name = one_line(str(m.get("name") or m.get("contact_name") or m.get("display_name") or ""))
    if not name:
        digits = re.sub(r"\D", "", handle)
        name = f"尾号 {digits[-4:]}" if len(digits) >= 4 else (handle or "未知联系人")
    return name, handle


def _clean_msg(text: str) -> str:
    text = one_line(text)
    if _CODE_SMS.search(text) and (_OTP.search(text) or _OTP_REV.search(text)):
        return "[验证码短信]"
    return clip(scrub_codes(text), MSG_CHARS)


def parse_messages(raw: Any, *, tz=None, service: str = "") -> list[dict]:
    groups: dict[tuple[str, str], list] = defaultdict(list)
    handles: dict[tuple[str, str], str] = {}
    svc = service or (raw.get("service") if isinstance(raw, dict) else "") or ""
    for m in items(raw, "messages"):
        ts = to_epoch(m.get("date") or m.get("time") or m.get("timestamp"))
        text = str(m.get("text") or m.get("body") or "")
        if not ts or not text.strip():
            continue
        name, handle = _who(m)
        me = bool(m.get("is_from_me") or m.get("from_me") or str(m.get("type") or "").lower() in ("sent", "outbox", "2"))
        key = (name, day_of(ts, tz))
        groups[key].append((ts, me, _clean_msg(text)))
        handles[key] = handle
        svc = svc or str(m.get("service") or "")
    label = {"imessage": "iMessage", "sms": "短信"}.get(svc.lower(), svc or "消息")
    out = []
    for (name, day), rows in sorted(groups.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        rows.sort()
        sent = sum(1 for _, me, _ in rows if me)
        lines = [f"{day} 和 {name} 的{label}往来：共 {len(rows)} 条（我发 {sent} 条，对方 {len(rows) - sent} 条）"]
        lines += [f"{hm(ts, tz)} {'我' if me else name}：{t}" for ts, me, t in rows[:PER_DAY]]
        if len(rows) > PER_DAY:
            lines.append(f"…另有 {len(rows) - PER_DAY} 条")
        h = handles[(name, day)]
        ents = [{"type": "person", "value": name}] + ([{"type": "phone", "value": h}] if h else [])
        out.append(observation("message", "\n".join(lines), rows[-1][0], ents, dedup_key=f"msg:{label}:{h or name}:{day}:{len(rows)}:{rows[-1][0]}"))
    return out


def _dur(sec: float) -> str:
    sec = int(sec or 0)
    return f"{sec // 60} 分 {sec % 60} 秒" if sec >= 60 else f"{sec} 秒"


CALL_TYPES = {"1": "incoming", "2": "outgoing", "3": "missed", "5": "rejected", "incoming": "incoming", "outgoing": "outgoing",
              "missed": "missed", "rejected": "rejected", "in": "incoming", "out": "outgoing"}


def parse_calls(raw: Any, *, tz=None) -> list[dict]:
    groups: dict[tuple[str, str], list] = defaultdict(list)
    handles: dict[tuple[str, str], str] = {}
    for c in items(raw, "calls"):
        ts = to_epoch(c.get("date") or c.get("time") or c.get("timestamp"))
        if not ts:
            continue
        name, handle = _who(c)
        kind = CALL_TYPES.get(str(c.get("type") or c.get("direction") or "").lower(), "incoming")
        groups[(name, day_of(ts, tz))].append((ts, kind, float(c.get("duration") or 0)))
        handles[(name, day_of(ts, tz))] = handle
    label = {"incoming": "打进来", "outgoing": "打出去", "missed": "未接", "rejected": "拒接"}
    out = []
    for (name, day), rows in sorted(groups.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        rows.sort()
        total = sum(d for _, k, d in rows if k in ("incoming", "outgoing"))
        counts = {k: sum(1 for _, x, _ in rows if x == k) for k in label}
        summary = "，".join(f"{label[k]} {n} 次" for k, n in counts.items() if n)
        lines = [f"{day} 和 {name} 通话 {len(rows)} 次（{summary}），通话共 {_dur(total)}"]
        lines += [f"{hm(ts, tz)} {label[k]}" + (f"，{_dur(d)}" if d else "") for ts, k, d in rows]
        h = handles[(name, day)]
        ents = [{"type": "person", "value": name}] + ([{"type": "phone", "value": h}] if h else [])
        out.append(observation("call", "\n".join(lines), rows[-1][0], ents, dedup_key=f"call:{h or name}:{day}:{len(rows)}:{rows[-1][0]}"))
    return out
