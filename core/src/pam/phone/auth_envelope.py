# 手机子任务的授权信封（设计依据 R1-授权参数 §五）：用户点名的那一趟车 / 那一天 / 那个时段成为结构化对象，
# 挂在手机任务的 params["auth"] 上——随 phone_runs.params 落库（phone_tasks.record）、随 _revive 接回、
# 随 _continue_goal 的 {**run.params, goal: …} 带走；任务结束就跟着失效。和 task_grants 的 scope_id=run_id 同构。
#
# 判定放在工具层（approve 入口 / 出卡前 / reply 进手机前 / recheck_outbound 静默放行前），不放提示词里劝。
# 为什么不能只活在 goal 文本里：goal 会被续做改写（phone_use._continue_goal），reply 的「以最新的这句为准」
# 又会覆盖它；也不拿 goal 的模糊匹配当硬闸——「不要 G1974」这种句子会被当成授权。
#
# 依赖只有 pay_facts（日期的唯一归一 dates_in）和 base.textnorm；不 import phone_pay（phone_pay / phone_use / phone_risk
# 都 import 本模块，读屏观测 observe() 里延迟 import 回来，没有循环）。
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, replace
from typing import Any

from ..base import textnorm
from . import pay_facts

log = logging.getLogger("pam.phone.auth")

# 车次 / 航班号：G1974 / D312 / K5 / C2071 / T109 / Z21；航班 CA1234 / MU5101 / 3U8888
_CODE = re.compile(r"(?<![A-Za-z0-9])("
                  r"[GDCKTZ]\s?\d{1,4}"
                  r"|(?:CA|MU|CZ|HU|MF|3U|SC|ZH|GS|KN|EU|FM|PN|BK|AQ|9C|HO|KY|TV|NS|GJ|QW|DR|GT|RY|UQ|JD|8L|A6)\s?\d{3,4}"
                  r")(?![A-Za-z0-9])", re.I)
_HHMM = re.compile(r"(?<!\d)(\d{1,2})\s*[:：]\s*(\d{2})(?!\d)")
_CN_HM = re.compile(r"(?<!\d)(\d{1,2})\s*[点时]\s*(?:(\d{1,2})\s*分?)?")
# 这句话是在催「提交 / 确认 / 付款」：这类话在授权对不上时不许进手机（提示词里的「先回一句叫他去批」正是这条缝）
_PUSH = re.compile(r"提交|确认|下单|付款|支付|付钱|买下|点下去|submit|confirm|pay", re.I)
# 这一屏是不是出行票的页（有 trip 当然算；读页没给 trip 时看整页文字里的出行词）：
# 只有出行票的页才拿车次 / 日期 / 时段去比——购物车、收银台、别的 App 的页面上本来就没有车次，
# 把它们一律当成「读不到」会把不相干的付款也拦死（读不到 ≠ 对得上，但「这一页根本不是票」也不是「对不上」）。
_TRAVEL = re.compile(r"车次|航班|班次|席别|舱位|乘车人|乘机人|改签|退票|车票|机票|余票|二等|一等|商务座|硬座|硬卧|软卧|出发|到达|始发|开车|检票|抢票")
# 这一下是不是「提交 / 确认 / 付款」那一步（授权信封只管这一步；选车次、翻页、选座这类导航点按不归它拦）
_SUBMIT = re.compile(r"提交|确认|付款|支付|下单|结算|结账|立即购买|去支付|submit|confirm|pay|checkout", re.I)


def is_submit(label: Any, risk: Any = "") -> bool:
    """这一下要不要过授权信封：付款类（risk=money）或按钮上就是「提交 / 确认 / 付款」。
    选日期 / 选车次 / 翻页 / 返回这类导航点按不过闸（它们由 recheck_outbound 记 touched，真正提交时一并拦）。"""
    return str(risk or "") in ("money", "payment") or bool(_SUBMIT.search(str(label or "")))


# ---------- 小工具：归一 ----------
def _code(v: Any) -> str | None:
    """车次 / 航班号归一：去空白、大写（G 1974 → G1974）。"""
    s = re.sub(r"\s+", "", str(v or "")).upper()
    return s or None


def _hm(h: Any, m: Any = None) -> str | None:
    try:
        hh, mm = int(h), int(m if m not in (None, "") else 0)
    except (TypeError, ValueError):
        return None
    return f"{hh:02d}:{mm:02d}" if 0 <= hh <= 23 and 0 <= mm <= 59 else None


def _times_in(text: str | None) -> list[str]:
    """文字里写着的时刻（09:12 / 9：12 / 9点12分）→ ["09:12", …]；只认分了分钟的（「9点」这种整点不算时刻）。"""
    t = str(text or "")
    out = [x for x in (_hm(h, m) for h, m in _HHMM.findall(t)) if x]
    if not out:
        out = [x for x in (_hm(h, m) for h, m in _CN_HM.findall(t) if str(m).strip()) if x]
    return list(dict.fromkeys(out))


def _first_date(text: str | None) -> str | None:
    """文字里第一个日期 → "MM-DD"（和 pay_facts.dates_in 同一套归一：11月21日 / 2026-11-21 / 11/21 都认）。"""
    m = pay_facts._MD.search(str(text or ""))  # 同一个包里的唯一日期正则，不另写一份
    if not m:
        return None
    ds = sorted(pay_facts.dates_in(m.group(0)))
    return f"{ds[0][0]:02d}-{ds[0][1]:02d}" if ds else None


def _date_of(v: Any) -> str | None:
    ds = pay_facts.dates_in(str(v or ""))
    if len(ds) != 1:  # 一个字段里写了两个日期（往返）：不猜
        return None
    m, d = next(iter(ds))
    return f"{m:02d}-{d:02d}"


def _window_of(after: Any, before: Any) -> tuple[str, str] | None:
    """时段 → ("09:12", "09:12")：两头相等就是精确班次。只给一头时两头都记它。"""
    a = next(iter(_times_in(str(after or ""))), None)
    b = next(iter(_times_in(str(before or ""))), None)
    a, b = a or b, b or a
    if not a:
        return None
    return (a, b) if a <= b else (b, a)


def _minor(v: Any) -> int | None:
    """金额上限：只认明确的整数分（¥500 这种原话由主模型自己换算）。"""
    return int(v) if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None


def _pax(v: Any) -> tuple[str, ...]:
    return tuple(x.strip()[:20] for x in (v or []) if isinstance(x, str) and x.strip())[:9]


def _jsafe(v: Any) -> Any:
    """把 set / tuple 变成能直接放进工具返回的 list（信封的 diff / observed 要原样交给模型）。"""
    if isinstance(v, dict):
        return {k: _jsafe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_jsafe(x) for x in v]
    return v


# ---------- 一项差异 ----------
_FIELD = {"trip_code": "车次", "depart_date": "日期", "window": "时段", "seat": "席别", "passengers": "乘车人", "max_amount_minor": "金额上限"}


def _diff(field: str, want: Any, seen: Any, *, unread: bool = False) -> dict:
    name = _FIELD.get(field, field)
    wish = want if isinstance(want, str) else (
        (want[0] if want[0] == want[1] else f"{want[0]}–{want[1]}") if isinstance(want, (tuple, list)) and len(want) == 2 else str(want))
    if unread:
        text = f"与授权对不上：任务要{name}「{wish}」，这一屏没读到{name}（读不到不等于对得上）"
    elif field == "max_amount_minor":
        text = f"与授权不符：任务最多 ¥{int(want) / 100:g}，屏上是 ¥{int(seen) / 100:g}"
    elif field == "window" and isinstance(want, (tuple, list)) and len(want) == 2 and want[0] == want[1]:
        text = f"与授权不符：任务要 {wish} 那一班，屏上是 {seen}"
    else:
        text = f"与授权不符：任务要{name}「{wish}」，屏上是「{seen}」"
    return {"field": field, "want": _jsafe(want), "seen": _jsafe(seen), "unread": unread, "text": text}


def _in_window(t: str, window: tuple[str, str]) -> bool:
    return window[0] <= t <= window[1]


def _seen_text(diffs: list[dict]) -> str:
    seen = [str(d.get("seen") or "") for d in diffs if d.get("seen") not in (None, "", [])]
    return "、".join(dict.fromkeys(x for x in seen if x)) or "没读到这一项"


@dataclass(frozen=True)
class AuthEnvelope:
    """用户点名的那一趟 / 那一天 / 那个时段（+ 席别、乘车人、金额上限）：屏幕与它对不上就不提交。"""

    app_hint: str | None = None
    trip_code: str | None = None          # "G1974"
    depart_date: str | None = None        # 归一成 "12-06"（原话「12月6日」也走 pay_facts.dates_in）
    window: tuple[str, str] | None = None  # ("09:12", "09:12")：两头相等就是精确班次
    seat: str | None = None
    passengers: tuple[str, ...] = ()
    max_amount_minor: int | None = None
    strict: bool = True                   # 任一项不符 / 读不到 → 不提交、停下交回
    said: str = ""                        # 用户原话片段，只做审计
    touched: tuple[dict, ...] = ()        # 静默放行的选择落点（选了哪个日期 / 车次）：出卡时看得到改发生在授权之外

    # ---------- 构造 ----------
    @property
    def has_ticket(self) -> bool:
        """用户点名了那一趟没有：有车次 / 日期 / 时段 / 席别才算「这一趟」。
        只填了 passengers（乘车人）不算：乘车人对不上有自己的路子（付款卡上标红、不自动放行，看 phone_pay.passenger_issue），
        不能被升级成「不提交」——那就是把存量行为改了。"""
        return bool(self.trip_code or self.depart_date or self.window or self.seat)

    @property
    def comparable(self) -> bool:
        """这个信封要不要参与工具层判定：只有点名了那一趟（has_ticket）才算；只有 App 名 / 只有乘车人都不算。"""
        return self.has_ticket

    @classmethod
    def from_text(cls, user_says: str, *, app_hint: str | None = None, strict: bool = True,
                  passengers: Any = (), max_amount_minor: Any = None) -> "AuthEnvelope | None":
        """用户原话 → 信封（主模型没填 ticket 时的兜底：从他的原话里认车次 / 日期 / 时段）。认不出返回 None。"""
        said = str(user_says or "")
        delta = cls.delta_of(said)
        if not delta:
            return None
        return cls(app_hint=(str(app_hint).strip()[:40] or None) if app_hint else None, strict=bool(strict),
                   passengers=_pax(passengers), max_amount_minor=_minor(max_amount_minor), said=said[:200], **delta)

    @classmethod
    def from_args(cls, a: dict, ctx: "Any | None" = None) -> "AuthEnvelope | None":
        """phone.use run 的参数 → 信封：只认结构化 ticket（车次 / 日期 / 时段 / 席别），不拿 goal 文字当授权。
        没有 ticket、或 ticket 里一个可比字段都没有 → None（存量行为不变）。ctx 只留作将来读用户原话用。"""
        if not isinstance(a, dict):
            return None
        t = a.get("ticket") if isinstance(a.get("ticket"), dict) else {}
        env = cls(
            app_hint=(str(a.get("app_hint")).strip()[:40] or None) if a.get("app_hint") else None,
            trip_code=_code(t.get("code")),
            depart_date=_date_of(t.get("date")),
            window=_window_of(t.get("after"), t.get("before")),
            seat=(str(t.get("seat")).strip()[:20] or None) if t.get("seat") else None,
            passengers=_pax(a.get("passengers")),
            max_amount_minor=_minor(a.get("max_amount_minor")),
            strict=t.get("strict") is not False,
            said=(str(a.get("goal") or "") or str(t.get("said") or ""))[:200],
        )
        return env if env.has_ticket else None

    @classmethod
    def from_params(cls, params: Any) -> "AuthEnvelope | None":
        """run.params / wanted_of(run) → 信封：params["auth"] 就是 to_params()；没有、或只剩审计字段 → None。"""
        raw = params.get("auth") if isinstance(params, dict) else None
        if not isinstance(raw, dict):
            return None
        w = raw.get("window")
        touched = raw.get("touched")
        env = cls(
            app_hint=(str(raw["app_hint"])[:40] or None) if raw.get("app_hint") else None,
            trip_code=_code(raw.get("trip_code")),
            depart_date=_date_of(raw.get("depart_date")),
            window=(str(w[0]), str(w[1])) if isinstance(w, (list, tuple)) and len(w) == 2 else None,
            seat=(str(raw["seat"]).strip()[:20] or None) if raw.get("seat") else None,
            passengers=_pax(raw.get("passengers")),
            max_amount_minor=_minor(raw.get("max_amount_minor")),
            strict=raw.get("strict") is not False,
            said=str(raw.get("said") or "")[:200],
            touched=tuple(x for x in touched if isinstance(x, dict))[-10:] if isinstance(touched, list) else (),
        )
        return env if env.has_ticket else None

    def to_params(self) -> dict:
        out: dict[str, Any] = {"trip_code": self.trip_code, "depart_date": self.depart_date,
                               "window": list(self.window) if self.window else None, "seat": self.seat,
                               "passengers": list(self.passengers), "max_amount_minor": self.max_amount_minor,
                               "strict": self.strict, "app_hint": self.app_hint, "said": self.said[:200]}
        out = {k: v for k, v in out.items() if v not in (None, [], "", ())}
        if self.touched:
            out["touched"] = [dict(x) for x in self.touched][-10:]
        return out

    def want_text(self) -> str:
        """一句话说清用户点名的是什么（写进卡面 / blocked 的 message）。"""
        bits = [self.trip_code or "", f"{self.depart_date} 出发" if self.depart_date else "",
                (f"{self.window[0]} 那一班" if self.window and self.window[0] == self.window[1]
                 else f"{self.window[0]}–{self.window[1]} 之间" if self.window else ""),
                f"{self.seat}" if self.seat else "", "、".join(self.passengers)]
        s = "，".join(x for x in bits if x)
        return s or "（没有点名车次 / 日期 / 时段）"

    # ---------- 改 ----------
    @classmethod
    def delta_of(cls, text: str) -> dict:
        """这句话里写着的授权参数（车次 / 日期 / 时段）：用来判「这句话是要改授权」还是例行补话。"""
        t = str(text or "")
        out: dict[str, Any] = {}
        if c := next((_code(m.group(1)) for m in _CODE.finditer(t)), None):
            out["trip_code"] = c
        if d := _first_date(t):
            out["depart_date"] = d
        if w := _window_of(*_window_pair(_times_in(t))):
            out["window"] = w
        return out

    def revise(self, delta: dict, *, by_user: bool) -> "AuthEnvelope":
        """改信封：只有用户本人（by_user）能改，别人说的参数一律不改（返回原信封）。改过之后要 save() 落库。"""
        if not by_user:
            return self
        ch = {k: v for k, v in (delta or {}).items() if k in ("trip_code", "depart_date", "window", "seat") and v}
        return replace(self, **ch) if ch else self

    # ---------- 观测与比对 ----------
    @staticmethod
    def observed(page: dict | None, text: str = "") -> dict:
        """读页结果 + 这一屏的整页文字 → 可比对的观测（车次大写、日期走 dates_in、时刻归一成 HH:MM）。"""
        page = page if isinstance(page, dict) else {}
        trip = page.get("trip") if isinstance(page.get("trip"), dict) else {}
        dates = sorted(pay_facts.dates_in(trip.get("date")))
        if not dates:  # 出行票那一屏常常只有日期写在别处；整页文字里恰好只有一个日期才认（两个日期分不清）
            loose = sorted(pay_facts.dates_in(text))
            dates = loose if len(loose) == 1 else []
        times = _times_in(trip.get("from")) or _times_in(f"{trip.get('from') or ''} {text}")
        return {"trip": trip or None, "code": _code(trip.get("code")), "date": [list(x) for x in dates], "times": times,
                "seat": (str(trip.get("seat") or "").strip() or None), "people": _pax(trip.get("people")),
                "amount_minor": page.get("total_minor"), "text": str(text or "")[:1200],
                "ticket_page": bool(trip) or bool(_TRAVEL.search(f"{text or ''} {' '.join(str(v) for v in trip.values())}"))}

    def mismatch(self, observed: dict) -> list[dict]:
        """任务点名的授权参数和这一屏对不上的地方（逐项，一条一个 dict）；读不到的项也列（unread=True）。"""
        obs = observed if isinstance(observed, dict) else {}
        out: list[dict] = []
        trip_page = obs.get("ticket_page", True) is not False  # 老调用方没带这个键：按「是票页」判（不削弱比对）
        if not trip_page:  # 这一页根本不是票（购物车、收银台、别的 App）：车次 / 日期 / 时段无从比起，只比金额上限
            amount = obs.get("amount_minor")
            return [_diff("max_amount_minor", self.max_amount_minor, amount)] if (
                self.max_amount_minor and isinstance(amount, int) and amount > self.max_amount_minor) else []
        if self.trip_code:
            seen = _code(obs.get("code"))
            if not seen:
                out.append(_diff("trip_code", self.trip_code, None, unread=True))
            elif seen != self.trip_code:
                out.append(_diff("trip_code", self.trip_code, seen))
        if self.depart_date:
            want = pay_facts.dates_in(self.depart_date)
            seen = {(int(m), int(d)) for m, d in obs.get("date") or []}
            if not seen:
                out.append(_diff("depart_date", self.depart_date, None, unread=True))
            elif not want & seen:
                out.append(_diff("depart_date", self.depart_date, "、".join(f"{m:02d}-{d:02d}" for m, d in sorted(seen))))
        if self.window:
            times = [t for t in obs.get("times") or [] if t]
            if not times:
                out.append(_diff("window", self.window, None, unread=True))
            elif not any(_in_window(t, self.window) for t in times):
                out.append(_diff("window", self.window, "、".join(times[:3])))
        if self.seat:
            seen = str(obs.get("seat") or "").strip()
            kws, kss = textnorm.key(self.seat), textnorm.key(seen)
            if kss and kws and kws != kss and kws not in kss and kss not in kws:
                out.append(_diff("seat", self.seat, seen))
        if self.passengers:
            kn = {textnorm.key(x) for x in obs.get("people") or [] if textnorm.key(x)}
            kw = {textnorm.key(x) for x in self.passengers if textnorm.key(x)}
            if kn and kw and not kn & kw:
                out.append(_diff("passengers", "、".join(self.passengers), "、".join(obs.get("people") or [])))
        amount = obs.get("amount_minor")
        if self.max_amount_minor and isinstance(amount, int) and amount > self.max_amount_minor:
            out.append(_diff("max_amount_minor", self.max_amount_minor, amount))
        return out

    def cross_check(self, observed: dict) -> tuple[str, list[dict]]:
        """("ok" | "mismatch" | "unread", 差异表)：对不上优先（真差异），否则只有读不到。"""
        diffs = self.mismatch(observed)
        if any(not d.get("unread") for d in diffs):
            return "mismatch", diffs
        return ("unread", diffs) if diffs else ("ok", [])

    def blocks(self, observed: dict, *, label: str = "") -> dict | None:
        """工具层的硬闸：strict 且屏幕与授权对不上（或读不到）→ 结构化 blocked（不提交、不出卡）；否则 None。"""
        state, diffs = self.cross_check(observed)
        if state == "ok" or not self.strict:
            return None
        return blocked(self, state, diffs, observed=observed, label=label)

    # ---------- reply 路径 ----------
    def conflict(self, text: str, *, by_user: bool = False, observed: dict | None = None) -> str | None:
        """这句话能不能进手机：要改授权而说的不是用户本人 → 拦；催「提交 / 确认」而屏幕与授权对不上 → 拦。
        用户本人说的参数由 revise() 写回信封，不在这里拦。"""
        delta = self.delta_of(text)
        if by_user and delta:
            return None
        differs = [k for k, v in delta.items() if v and getattr(self, k) != v]
        if differs:
            want = "，".join(f"{_FIELD.get(k, k)} {_jsafe(delta[k])}" for k in differs)
            return f"这句话要改的授权参数（{want}）和原授权（{self.want_text()}）不一致"
        if observed is not None and _PUSH.search(str(text or "")):
            state, diffs = self.cross_check(observed)
            if state != "ok":
                return _message(self, state, diffs) + f"这句话是在让它推进这一步（「{str(text)[:40]}」）"
        return None


def _window_pair(times: list[str]) -> tuple[Any, Any]:
    if len(times) >= 2:
        return times[0], times[1]
    return (times[0] if times else None), (times[0] if times else None)


def _message(env: AuthEnvelope, state: str, diffs: list[dict], label: str = "") -> str:
    what = f"「{label}」" if label else "这一步"
    if state == "unread":
        head = f"这一屏没读到 {_seen_text(diffs) or '授权参数'}"
    else:
        head = f"屏上是 {_seen_text(diffs)}"
    return (f"与授权不符：任务要 {env.want_text()}，{head}。没有点{what}，也没有出审批卡。"
            "先解决差异：要换这一班就请用户重新说一遍车次 / 日期 / 时段，另开一件；"
            "不要叫用户去批准，也不要照现在这一页接着提交。")


def blocked(env: AuthEnvelope, state: str, diffs: list[dict], *, observed: dict | None = None, label: str = "") -> dict:
    """工具层回来的结构化拦截（approve / 出卡前 / reply 共用一套字段）：diff 逐项说差在哪，stop 让手机整件收尾。"""
    msg = _message(env, state, diffs, label)
    obs = observed or {}
    return {"allowed": False, "decision": "auth_mismatch", "stop": True, "approval_id": None,
            "reason": state, "diff": [_jsafe(d) for d in diffs], "auth": env.to_params(),
            "observed": {"trip": _jsafe(obs.get("trip")), "amount_minor": obs.get("amount_minor")},
            "message": msg, "feedback": msg}


# ---------- 落库 / 记账 / 观测（要 app 与 run 的那几件） ----------
def save(app: Any, run: Any) -> None:
    """信封改过之后落库：phone_tasks.update 的列白名单不含 params（phone_tasks.py 只认 status / step 那几列），
    这里单独写 params 里这次真改了的键，不然「重启前拦、重启后放」。

    为什么不整列覆写 run.params：那是**下发给手机的那一份**参数，不是账上的全貌——phone_use._revive 已经把
    _tier / _context / _runtime 从账上的 params 里取走（_saved_tier / _ctx_of / _revive），而步数账
    （steps_used / segments / continued / partial）由 phone_tasks.update_runtime 在事务里另外增量合并。
    拿内存这份整列写回，就把这几个只给 Core 读的键一起擦掉：重启后接不回来、档位按来源重猜、
    手机端跑到一半的动作显示成「没进度」。

    改法与 update_runtime 同一套：事务内**读回账上最新 params**，只覆盖这次真改了的键再写回；
    db.write 的锁罩住整个读改写，两个人同时改不同键不会互相擦（没有 TOCTOU）。"""
    params = getattr(run, "params", None)
    db = getattr(app, "db", None)
    if db is None or not isinstance(params, dict) or not getattr(run, "run_id", ""):
        return
    try:
        with db.write() as c:
            row = c.execute("SELECT params FROM phone_runs WHERE run_id=?", (run.run_id,)).fetchone()
            if row is None:  # 行已删：这件已经收尾，没人再来接回它
                return
            try:
                saved = json.loads(row["params"] or "{}")
            except ValueError:
                return
            if not isinstance(saved, dict):
                return
            changed = {k: v for k, v in params.items() if k not in saved or saved[k] != v}  # 本次真正要改的键
            if not changed:
                return
            saved.update(changed)
            c.execute("UPDATE phone_runs SET params=?, updated_at=? WHERE run_id=?",
                      (json.dumps(saved, ensure_ascii=False), time.time(), run.run_id))
    except Exception:  # best-effort: 测试替身没有库 / 行已删，内存里的信封照旧有效
        log.exception("phone %s 授权信封没写进账，重启后可能回退", run.run_id)


def note_touch(app: Any, run: Any, env: AuthEnvelope | None, label: str, at: float | None = None) -> AuthEnvelope | None:
    """静默放行的选择落点记进信封：选日期 / 选车次这一步原来判成「纯选择」不留账，现在出卡时看得到它发生在授权之外。"""
    if env is None or not str(label or "").strip():
        return env
    env = replace(env, touched=(*env.touched, {"label": str(label)[:40], "at": round(float(at or time.time()), 3)})[-10:])
    params = getattr(run, "params", None)
    if isinstance(params, dict):
        params["auth"] = env.to_params()
    save(app, run)
    return env


async def observe(app: Any, run: Any, detail: str | None = None, p: dict | None = None) -> dict:
    """这一屏的观测：读页事实（同一屏只读一次，read_page 自己有缓存）+ 这一屏的整页文字。读失败按「没读到」算。"""
    from . import phone_pay  # 延迟 import：phone_pay / phone_use / phone_risk 都 import 本模块

    try:
        page = await phone_pay.read_page(app, run, detail)
    except Exception:  # 读页失败不能当成「对得上」
        log.exception("phone %s 授权信封读页失败，按没读到算", getattr(run, "run_id", ""))
        page = {}
    try:
        text = phone_pay._seen_text(run, p)  # 同一屏的整页文字，和 approval 用的是同一份
    except Exception:  # noqa: BLE001  拿不到整页文字就只按读页结果比
        text = ""
    return AuthEnvelope.observed(page, text)


def is_pushy(text: str) -> bool:
    """这句话是不是在催「提交 / 确认 / 付款」。"""
    return bool(_PUSH.search(str(text or "")))
