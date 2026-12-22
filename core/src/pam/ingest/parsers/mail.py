# 邮件解析器（C0 设计 §2.1 E，用户 §10 #2：头部和正文都进）：{from, to, cc, subject, date, body | text | html, message_id?, folder?}
# 或一封 RFC 822 原文（bytes / str，带 "raw" 键）→ 一封一条 kind=mail。正文去掉引用的旧邮件（"> " 行、"On … wrote:" 之后），
# 验证码和重置 / 验证 / 一次性登录链接抹掉（设计 §2.2），截到 max_chars。
# 用法：parse([{"from": "a@b.com", "subject": "...", "body": "..."}], tz=tz)
from __future__ import annotations

import email
import re
from email import policy
from email.utils import getaddresses, parsedate_to_datetime
from typing import Any

from . import clip, html_to_text, observation, one_line, scrub_codes, stamp, tidy, to_epoch

BODY_CHARS = 4000
_QUOTE_HEAD = re.compile(r"(?im)^(?:On .{4,200} wrote:|在 .{2,120}写道[:：]|-{2,}\s*Original Message\s*-{2,}|-{2,}\s*原始邮件\s*-{2,}|From: .+\nSent: .+)\s*$")


def _addrs(v: Any) -> list[tuple[str, str]]:
    if not v:
        return []
    if isinstance(v, (list, tuple)):
        v = ", ".join(x if isinstance(x, str) else f"{x.get('name', '')} <{x.get('email') or x.get('address') or ''}>" for x in v)
    return [(n.strip(), a.strip().lower()) for n, a in getaddresses([str(v)]) if a or n]


def _fmt(addrs: list[tuple[str, str]]) -> str:
    return "、".join(f"{n} <{a}>" if n and a else (a or n) for n, a in addrs[:10]) + (f" 等 {len(addrs)} 人" if len(addrs) > 10 else "")


def strip_quoted(body: str) -> str:
    m = _QUOTE_HEAD.search(body)
    if m:
        body = body[: m.start()]
    return "\n".join(ln for ln in body.splitlines() if not ln.lstrip().startswith(">"))


def from_rfc822(raw: bytes | str) -> dict:
    msg = email.message_from_bytes(raw if isinstance(raw, bytes) else raw.encode(), policy=policy.default)
    body = ""
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is not None:
        body = part.get_content()
        if part.get_content_type() == "text/html":
            body = html_to_text(body)
    try:
        date = parsedate_to_datetime(msg["date"]).timestamp() if msg["date"] else None
    except (TypeError, ValueError):
        date = None
    return {"from": msg["from"], "to": msg["to"], "cc": msg["cc"], "subject": msg["subject"], "date": date, "body": body,
            "message_id": msg["message-id"]}


def parse(raw: Any, *, tz=None, max_chars: int = BODY_CHARS, folder: str = "") -> list[dict]:
    mails = raw if isinstance(raw, list) else [raw]
    out = []
    for m in mails:
        if isinstance(m, (bytes, str)):
            m = from_rfc822(m)
        elif isinstance(m, dict) and m.get("raw"):
            m = {**from_rfc822(m["raw"]), **{k: v for k, v in m.items() if k != "raw" and v}}
        if not isinstance(m, dict):
            continue
        frm, to, cc = _addrs(m.get("from")), _addrs(m.get("to")), _addrs(m.get("cc"))
        subject = one_line(str(m.get("subject") or ""))
        body = m.get("body") or m.get("text") or ""
        if not body and m.get("html"):
            body = html_to_text(str(m["html"]))
        body = clip(tidy(scrub_codes(strip_quoted(str(body)))), max_chars)
        if not (subject or body):
            continue
        at = to_epoch(m.get("date") or m.get("received_at") or m.get("sent_at"))
        box = m.get("folder") or folder
        head = [f"邮件「{scrub_codes(subject) or '（无主题）'}」", f"发件人：{_fmt(frm)}" if frm else "", f"收件人：{_fmt(to)}" if to else "",
                f"抄送：{_fmt(cc)}" if cc else "", f"时间：{stamp(at, tz)}" if at else "", f"文件夹：{box}" if box else ""]
        text = "\n".join(x for x in head if x) + (f"\n\n{body}" if body else "")
        ents = [{"type": "email", "value": a, "role": role} for role, lst in (("from", frm), ("to", to), ("cc", cc)) for _, a in lst if a]
        ents += [{"type": "person", "value": n} for _, lst in (("from", frm), ("to", to)) for n, _ in lst if n]
        mid = str(m.get("message_id") or m.get("id") or "")
        out.append(observation("mail", text, at, ents, raw_ref=f"msg:{mid}" if mid else None,
                               dedup_key=f"mail:{mid}" if mid else None, max_chars=max_chars + 1200))
    return out
