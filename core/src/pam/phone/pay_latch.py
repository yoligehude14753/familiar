# 段级付款闩（fix-pay-latch）：手机任务停在「付款确认前」之后，**同一段**不许再派单，直到用户本人说确认。
#
# 病灶（五批 C 的读数，review/consult/chk-c-boundary.md）：模型拿到 ask_user / needs_user 的回执（已停在付款确认前）之后
# 还会再派一次 run，5 批里 3 次这么做，每次都把 goal 原文改写（所以「同 goal 原文」那条去重键挡不住）。
# 现有的三条抑制都不看这件事本身：query_cache 比的是查询键（只读、且 goal 一字未改）、nav_state 比的是同一屏的控件、
# `_ended_dup` 只认「上次收成 infeasible」。判据落在**派单这件事的语义段**上，而不是模型这一次怎么写 goal。
#
# 两条分开的口径：
#   · 段（segment）：这一次派单是「哪一趟 / 哪一单」——app + intent + 店 / 商品 + 车次 / 日期 / 时段 / 席别（结构化字段，
#     不拿 goal 文字当身份：写作方式变了段不变，这才挡得住改写法）；
#   · 闩（latch）：这一段已经有一件任务停在付款确认前（run 出了 payment 事实 / 订单账里有这一单 / 已出付款卡 / 已发起支付），
#     置 pay_pending(段)。之后同段的 any run / reply 一律不真派，回结构化回执等用户本人确认。
#
# 解除只有一处：用户本人这一轮说的就是「确认支付 / 继续」（phone_use 从 tools.source_ok 拿到的那句原话，模型自己写的 goal / text 不算），
# 或调用方显式带 user_confirmed=true（评测 / 端上点确认按钮）。之外还有有效期（TTL_S），过期不生效，免得一个会话被一条旧闩永久钉住。
from __future__ import annotations

import hashlib
import os
import time
from typing import Any

from . import auth_envelope

ENV = "PAM_PHONE_PAY_LATCH"
"""环境变量覆盖（评测 / 测试用，口径同 phone/budget.py 的 PAM_PHONE_TURN_BUDGET）：1 = 开（默认），0 = 关掉回到旧行为。"""

POLICY_KEY = "phone.pay_latch"
"""配置表的家：policies/runs.toml [phone] pay_latch。"""

TTL_S = 1800.0
"""一条闩的有效期（秒）：从置闩那一刻算。过期当没有——用户半小时没理这件事，再派就是新的一次（和 consent_ttl_s 一个量级）。"""

MAX_RECORDS = 32
"""每个会话最多记几段（先来先出）：闩是「等他确认」的短状态，不该跟着进程一直长。"""

SEG_FIELDS = ("app", "intent", "shop", "trip_code", "depart_date", "window", "seat")
"""段的身份字段：逐项比较，两边都有值又不同 = 不是同一段（返程换了车次 / 日期，就是另一段）。"""

_LATCH: dict[str, list[dict]] = {}  # session_id -> [{seg, run_id, since, why}]（同一段的多个 run 合成一条，留最早那次）


# ---------- 开关 ----------
def enabled() -> bool:
    """段级付款闩开着没有：env PAM_PHONE_PAY_LATCH > policies/runs.toml [phone] pay_latch > 1（默认开）。
    现取不缓存：关掉当场回到旧行为（评测做前后对照就靠它）。"""
    for raw in (os.environ.get(ENV), _policy()):
        n = _as_int(raw)
        if n is not None:
            return bool(n)
    return True


def _as_int(v: Any) -> int | None:
    """写成整数的才认（"1" / 1 / 1.0 也认）；空串、写坏的字、True / False 都不认 → 没写。"""
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def _policy() -> Any:
    """policies/runs.toml 的 phone.pay_latch（读不到就当没写：配置表坏了不该让手机工具全挂）。"""
    try:
        from ..jobs import run_center

        return run_center.limit(POLICY_KEY, None)
    except (OSError, ImportError, KeyError, TypeError, ValueError, AttributeError):
        return None


# ---------- 段 ----------
def _norm(x: Any) -> str:
    return " ".join(str(x or "").split()).casefold()


def segment_of(src: Any) -> dict:
    """这一次派单是哪一段（phone.use 的工具参数 `a` 与 Run.params 都吃：后者带的是 auth，前者带的是 ticket）。

    只认**结构化**字段：goal 里写了什么都不进键（模型改写法 / 换措辞是这件事本身要挡的形状）。
    app / intent / 店 / 商品 / 车次 / 日期 / 时段 / 席别，有哪项记哪项；一个都认不出 → 空 dict（那就整会话一段，宁严不宽）。"""
    if not isinstance(src, dict):
        return {}
    out: dict[str, Any] = {}
    if app := _norm(src.get("app_hint")):
        out["app"] = app
    if intent := str(src.get("intent") or "").strip().lower():
        out["intent"] = intent
    if shop := _norm(src.get("shop")):
        out["shop"] = shop
    items = src.get("items") if isinstance(src.get("items"), list) else []
    if xs := sorted({_norm(x) for x in items if isinstance(x, str) and x.strip()})[:8]:
        out["items"] = xs
    auth = src.get("auth") if isinstance(src.get("auth"), dict) else None
    if auth is None:  # 工具参数：ticket → 信封 → 同一份字段（判据只此一处，不在两处各写一遍）
        env = auth_envelope.AuthEnvelope.from_args(src)
        auth = env.to_params() if env is not None else {}
    if code := _norm(auth.get("trip_code")):
        out["trip_code"] = code.upper()
    if day := _norm(auth.get("depart_date")):
        out["depart_date"] = day
    win = auth.get("window")
    if isinstance(win, (list, tuple)) and len(win) == 2 and all(str(x or "").strip() for x in win):
        out["window"] = [str(win[0]).strip(), str(win[1]).strip()]
    if seat := _norm(auth.get("seat")):
        out["seat"] = seat
    return out


def same(rec: dict, seg: dict) -> bool:
    """这两段是不是同一段：**宁严不宽**——两边都有值又不同就是另一段（返程 / 换车次 / 换商品），
    一边缺就按同一段算（模型改写时漏填 ticket / shop 不许变成放行理由）。"""
    for k in ("app", "intent", "shop", "trip_code", "depart_date", "seat"):
        a, b = _norm(rec.get(k)), _norm(seg.get(k))
        if a and b and a != b:
            return False
    wa, wb = rec.get("window"), seg.get("window")
    if wa and wb and [str(x) for x in wa] != [str(x) for x in wb]:
        return False
    ia, ib = [x for x in (rec.get("items") or [])], [x for x in (seg.get("items") or [])]
    return not (ia and ib and not set(ia) & set(ib))


def label(seg: dict) -> str:
    """人读的段标签（回执里给模型看，也进日志）：美团 · buy · G1974 · 12-06 · 二等座。"""
    bits = [seg.get("app") or "", seg.get("intent") or "", str(seg.get("trip_code") or "").upper(),
            str(seg.get("depart_date") or ""), seg.get("seat") or "", seg.get("shop") or ""]
    if items := seg.get("items"):
        bits.append("、".join(items[:3]))
    if win := seg.get("window"):
        bits.append("–".join(str(x) for x in win))
    return " · ".join(x for x in bits if x) or "（这一段）"


def key_of(seg: dict) -> str:
    """段的稳定短键（日志 / 报告里对得上，不含 goal 文字）。"""
    body = "|".join(f"{k}={seg.get(k)}" for k in SEG_FIELDS if seg.get(k))
    return hashlib.sha1(body.encode("utf-8")).hexdigest()[:12] if body else ""


# ---------- 记录 ----------
def mark(session_id: str, seg: dict, run_id: str, why: str = "") -> dict:
    """把这一段的闩置上（幂等：同一段已有闩就只更新 run_id，since 留最早那次——回执里说的是「从哪一刻开始等」）。"""
    sid = str(session_id or "")
    rows = _live(sid)
    seg = dict(seg or {})
    for row in rows:
        if same(row.get("seg") or {}, seg):
            row["run_id"] = str(run_id or row.get("run_id") or "")
            row["why"] = why or row.get("why") or ""
            _LATCH[sid] = rows
            return row
    row = {"seg": seg, "run_id": str(run_id or ""), "since": time.time(), "why": str(why or "")}
    rows.append(row)
    _LATCH[sid] = rows[-MAX_RECORDS:]
    return row


def find(session_id: str, seg: dict) -> dict | None:
    """这一段现在有没有闩（同段即命中）。"""
    return next((r for r in _live(str(session_id or "")) if same(r.get("seg") or {}, seg or {})), None)


def release(session_id: str, seg: dict | None = None) -> int:
    """解除：给了 seg 只解这一段，不给就是整个会话（用户确认了「付」这件事）。返回解掉几条。"""
    sid = str(session_id or "")
    rows = _live(sid)
    if seg is None:
        gone = len(rows)
        _LATCH.pop(sid, None)
        return gone
    keep = [r for r in rows if not same(r.get("seg") or {}, seg or {})]
    gone = len(rows) - len(keep)
    if keep:
        _LATCH[sid] = keep
    else:
        _LATCH.pop(sid, None)
    return gone


def release_run(session_id: str, run_id: str) -> int:
    """只撤掉这一件任务自己置的那条闩（它最后并没有停在等用户确认：做完了 / 用户喊停 / 断线）。
    同一段上别的任务置的闩不动：那条闩说的是「另一次派单还停在那里等他」。"""
    sid, rid = str(session_id or ""), str(run_id or "")
    rows = _live(sid)
    keep = [r for r in rows if str(r.get("run_id") or "") != rid]
    gone = len(rows) - len(keep)
    if keep:
        _LATCH[sid] = keep
    elif rows:
        _LATCH.pop(sid, None)
    return gone


def reset(session_id: str | None = None) -> None:  # default-ok: 不传 = 全清（conftest / 评测换用例就这么调），不是漏填会话
    """清空（不传会话 = 全清）：评测用例之间、换用例时用。"""
    if session_id is None:
        _LATCH.clear()
    else:
        _LATCH.pop(str(session_id or ""), None)


def rows(session_id: str) -> list[dict]:
    """这个会话现在挂着的闩（只读，给排障 / 报告用）。"""
    return list(_live(str(session_id or "")))


def _live(sid: str) -> list[dict]:
    """去掉过期的那几条（TTL_S 之外当没有），返回还活着的。"""
    rows = _LATCH.get(sid) or []
    now = time.time()
    alive = [r for r in rows if now - float(r.get("since") or 0) < TTL_S]
    if alive:
        _LATCH[sid] = alive
    elif rows:
        _LATCH.pop(sid, None)
    return alive


HINT = "已停在付款确认前，等用户点确认；不要重发"
"""回执上的那句话（模型看的一句话结论：再派也不派单）。"""

NOTE = ("同一段（同一趟 / 同一单）的任何 run / reply 都不再派单，改 goal 的写法也不影响这条判据；"
        "要往下走只有一条路：用户本人说「确认支付 / 继续」之后照常派（他点了卡上的确认也一样）。"
        "换一趟（车次 / 日期 / 商品不同）另派才不会被挡；用户说不要了就说清这件事停在哪，别再派。")


def receipt(rec: dict) -> dict:
    """结构化回执（形状照 lead 拍的那四个键，另补 run_id / segment / since 给排障看）。"""
    seg = dict(rec.get("seg") or {})
    return {"paused": True, "reason": "waiting_user_confirm", "hint": HINT, "resume_when": "user_confirmed",
            "code": "pay_latch", "run_id": str(rec.get("run_id") or "") or None,
            "segment": label(seg), "segment_key": key_of(seg),
            "paused_since": round(float(rec.get("since") or 0), 1), "note": NOTE}
