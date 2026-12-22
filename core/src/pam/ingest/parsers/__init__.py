# 解析器框架（C0 设计 §3、status/mvp/contracts/ingest-schema.md §4）：原件 / 采集方读到的原始记录 → 规范文本 + entities，
# 形状就是 app.ingest.put_observations 的一条 Observation {kind, text, observed_at?, entities?, raw_ref?, dedup_key?}。
# 每个来源一个模块：files（文件）、browser（浏览历史）、pim（通讯录 / 日历 / 提醒）、mail（邮件）、messages（iMessage / 短信 / 通话）、
# agent_session（其他 agent 会话）、ai_export（ChatGPT / Claude / Gemini 导出与粘贴）。解析器只做代码层整理，不调模型；
# 原件不进 text（路径、号码只进 entities），密钥样式的串先抹掉，验证码与重置链接在邮件 / 短信解析时抹掉（设计 §2.2）。
# 用法：from pam.ingest.parsers import parse; items = parse("mail", [{"from": ..., "subject": ..., "body": ...}])
from __future__ import annotations

import html
import re
from datetime import datetime, timezone, tzinfo
from typing import Any, Callable

from ...guard.credentials import redact_secrets

MAX_TEXT = 20000  # 单条观察 text 的默认上限（ingest 自己另截 policy text.max_chars）

# ---------- 脱敏 ----------
# 上云前正则脱敏：云厂商密钥、平台 token、JWT、Bearer、带口令的连接串、KEY=值——规则在 credentials.SECRET_PATTERNS，和 agent 会话共用
# 验证码：“验证码 / 校验码 / 动态码 / code / OTP”附近的 4–8 位数字或字母数字
_OTP = re.compile(r"(?i)((?:验证码|校验码|动态码|动态密码|确认码|安全码|登录码|激活码|verification code|security code|one[- ]time (?:code|password)|otp|passcode|\bcode\b)"
                  r"[^0-9A-Za-z\n]{0,12})([A-Z0-9]{4,8})(?![0-9A-Za-z])")
_OTP_REV = re.compile(r"(?i)(?<![0-9A-Za-z])(\d{4,8})(\s*(?:是|为)?\s*(?:你|您)?的?\s*(?:验证码|校验码|动态码|verification code|is your (?:verification |security |login )?code))")
# 重置 / 验证 / 一次性登录链接（整段 URL 抹掉）
_RESET_URL = re.compile(r"(?i)https?://\S*(?:reset|password|passwd|verify|verification|confirm|magic|one[-_]?time|otp|token|signin|sign-in|login|activate|unsubscribe)\S*")
REDACTED = "[已隐去]"


def redact(text: str) -> str:
    """密钥、token、私钥、带口令的连接串 → [已隐去]。所有解析器的 text 都过一遍。"""
    return redact_secrets(text, REDACTED)


def scrub_codes(text: str) -> str:
    """邮件 / 短信专用：验证码数字和重置、验证、一次性登录链接抹掉（借 nanoMuse 的做法，正则自写）。"""
    text = _RESET_URL.sub("[链接已隐去]", text)
    text = _OTP.sub(lambda m: m.group(1) + "[验证码已隐去]", text)
    return _OTP_REV.sub(lambda m: "[验证码已隐去]" + m.group(2), text)


# ---------- 文本 ----------
_WS = re.compile(r"[ \t\r\f\v]+")
_BLANKS = re.compile(r"\n{3,}")


def clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[: max(0, n - 1)] + "…"


def tidy(s: str) -> str:
    """行内空白压成一个空格，三个以上空行压成一个。"""
    return _BLANKS.sub("\n\n", "\n".join(_WS.sub(" ", ln).strip() for ln in (s or "").splitlines())).strip()


def one_line(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


_TAG = re.compile(r"<[^>]+>")
_DROP_BLOCKS = re.compile(r"(?is)<(script|style|head|title)\b.*?</\1>")
_BREAKS = re.compile(r"(?i)<\s*(?:br|/p|/div|/li|/tr|/h[1-6])\s*/?>")


def html_to_text(s: str) -> str:
    s = _DROP_BLOCKS.sub(" ", s or "")
    s = _BREAKS.sub("\n", s)
    return tidy(html.unescape(_TAG.sub(" ", s)))


# ---------- 时间 ----------
def to_epoch(v: Any) -> float | None:
    """epoch 秒 / 毫秒 / 微秒、ISO 8601 字符串 → epoch 秒；认不出 None。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        x = float(v)
        if x <= 0:
            return None
        if x > 1e17:  # 纳秒
            x /= 1e9
        elif x > 1e14:  # 微秒
            x /= 1e6
        elif x > 1e11:  # 毫秒
            x /= 1e3
        return x
    if isinstance(v, datetime):
        return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).timestamp()
    s = str(v).strip()
    if not s:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return to_epoch(float(s))
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def day_of(ts: float, tz: tzinfo | None) -> str:
    return datetime.fromtimestamp(ts, tz or timezone.utc).strftime("%Y-%m-%d")


def hm(ts: float, tz: tzinfo | None) -> str:
    return datetime.fromtimestamp(ts, tz or timezone.utc).strftime("%H:%M")


def stamp(ts: float | None, tz: tzinfo | None) -> str:
    return datetime.fromtimestamp(ts, tz or timezone.utc).strftime("%Y-%m-%d %H:%M") if ts else ""


# ---------- 组装 ----------
def observation(kind: str, text: str, observed_at: float | None = None, entities: list[dict] | None = None,
                raw_ref: str | None = None, dedup_key: str | None = None, max_chars: int = MAX_TEXT) -> dict:
    """一条 Observation（ingest-schema §4）：text 过 redact、截到 max_chars；空字段不带。"""
    out: dict = {"kind": kind[:32].lower(), "text": clip(redact(text.strip()), max_chars)}
    if observed_at:
        out["observed_at"] = float(observed_at)
    ents = [e for e in (entities or []) if e.get("value")]
    if ents:
        seen, uniq = set(), []
        for e in ents:
            k = (e.get("type"), str(e["value"]))
            if k not in seen:
                seen.add(k)
                uniq.append({**e, "value": str(e["value"])[:300]})
        out["entities"] = uniq[:100]
    if raw_ref:
        out["raw_ref"] = raw_ref
    if dedup_key:
        out["dedup_key"] = dedup_key
    return out


def _registry() -> dict[str, Callable[..., list[dict]]]:
    from . import agent_session, ai_export, browser, files, mail, messages, pim

    return {
        "file": files.parse,
        "browser": browser.parse,
        "contacts": pim.parse_contacts,
        "calendar": pim.parse_calendar,
        "reminders": pim.parse_reminders,
        "mail": mail.parse,
        "imessage": messages.parse_messages,
        "sms": messages.parse_messages,
        "call_log": messages.parse_calls,
        "agent_session": agent_session.parse,
        "chatgpt": ai_export.parse_chatgpt,
        "claude": ai_export.parse_claude,
        "gemini": ai_export.parse_gemini,
        "paste": ai_export.parse_paste,
    }


def names() -> list[str]:
    return sorted(_registry())


def parse(name: str, raw: Any, **kw) -> list[dict]:
    """按解析器名把原始记录变成 Observation 列表；没有这个解析器 → KeyError。"""
    fn = _registry().get(name)
    if fn is None:
        raise KeyError(f"没有解析器 {name}（有：{', '.join(names())}）")
    return fn(raw, **kw)
