# 安静时段与本地时钟（从 proactive_settings 拆出）：读 policies/proactive.toml、用户时区、按作息学到的时段、某时刻在不在安静时段。
# 只依赖底层（base.design、store.db；函数内用到 chat.session_store / conf.config_check），不导入主动管线里的别的模块，
# 所以「克制」（restraint）和 push_log 只依赖它，不再和 proactive_settings 互相导入。
# 测试替换时钟 / 安静时段要替换这里（pam.initiative.quiet_hours.now_local 等）；proactive_settings 里同名函数调用时转到这里。
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from ..base import clock, design
from ..store.db import now

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.proactive")
DOMAIN = "proactive"


_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def pol() -> design.Policy:
    return design.policy(DOMAIN)


def tz(app: "App"):
    """唯一时区（S-TM-9，safety.user_tz）：USER.md 的「时区：」行 → [schedule] timezone → 本机时区，和定时任务、时间标签同一个。"""
    return app.tasks.tz


def now_local(app: "App") -> datetime:
    """判断安静时段、自然日用的本地时间（USER.md 时区，没写用 [schedule] timezone）。测试可替换。
    冻结时钟优先：评测核开了 PAM_TEST_MODE=1 + PAM_TEST_NOW（见 pam.base.clock）就返回冻结那一刻；没开就是本模块的
    datetime.now(tz)——和改动前逐字相同（替换 pam.initiative.quiet_hours.datetime 的老做法照样生效）。
    主动链路里所有「今天 / 现在」都从这一个函数出去，所以冻的是「模型看到的今天」；入库时间（messages / memories 的
    created_at 走 store.db.now()）没动，记忆的时态实验照旧按真实钟走。"""
    frozen = clock.frozen_now(tz(app))
    return frozen if frozen is not None else datetime.now(tz(app))


def parse_hhmm(s: Any) -> int | None:
    m = _HHMM.match(str(s or "").strip())
    return int(m[1]) * 60 + int(m[2]) if m else None


# 从用户消息时间学到的安静时段（learn_quiet 算，结果存 kv、一天重算一次）。按 design 目录区分实例：(窗口, 算的时刻)。
_learned: dict[str, tuple[tuple[int, int] | None, float]] = {}
_apps: dict[str, "App"] = {}
LEARN_TTL_S = 86400


def bind(app: "App") -> None:
    """主动单元建好时登记：learned_window 没算过 / 过期时用它去算（读 kv 缓存，一天重算一次）。"""
    _apps[str(design.design_dir())] = app


def set_learned(window: tuple[int, int] | None, at: float | None = None) -> None:
    _learned[str(design.design_dir())] = (window, now() if at is None else at)


def learned_window() -> tuple[int, int] | None:
    """学到的作息时段。新进程里拦截（_blocked）、通知、巡检、安静时刻可能先于设置页问到：没算过就先按 kv 缓存补上，
    不能拿 start/end 兜底（bugs-0.3.9.3 A5：设置页显示学到的 05:00–10:00，拦截却按默认 23:00–08:00）。"""
    if not pol().get("quiet_hours.learn", True):
        return None
    key = str(design.design_dir())
    cur = _learned.get(key)
    if (cur is None or now() - cur[1] >= LEARN_TTL_S) and key in _apps:
        if getattr(_apps[key], "proactive", None) is not None:  # App 还在构造（主动单元没挂上）时先按 start/end，不缓存
            try:
                learn_quiet(_apps[key], persist=False)
            except Exception as e:  # noqa: BLE001 学不出来就用 start/end
                log.info("learn_quiet skipped: %r", e)
        cur = _learned.get(key)
    return cur[0] if cur else None


QUIET_LEARNED = "proactive.quiet_learned"  # kv：{at, window, n}：学到的作息缓存


def _msg_zone(meta: str | None):
    """一条用户消息发出时设备的时区（meta.client_tz）；没带或认不出返回 None。"""
    if not meta or "client_tz" not in meta:
        return None
    try:
        name = json.loads(meta).get("client_tz")
    except (ValueError, AttributeError):
        return None
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        return ZoneInfo(name) if isinstance(name, str) and name else None
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def learn_quiet(app: "App", persist: bool = True) -> tuple[int, int] | None:
    """最近 learn_days 天用户消息按本地小时统计，取最长的一段几乎没消息的连续小时（≥ learn_min_hours，最多 12 小时）当睡觉时段。
    一天最多重算一次（存 kv）；消息太少或学不出来返回 None，用 policy 的 start/end（默认 23:00–08:00）。
    消息还不够数时只缓存 learn_retry_minutes：新装头一天消息涨得快，不能让「还学不出」顶 24 小时（A5：23:23 按默认时段压住，00:20 才学出 05:00–10:00）。
    persist=False（learned_window 读的时候）只算、只记进程内，不写 kv；kv 缓存由每圈巡检（proactive_ledger）写。"""
    from ..chat.session_store import VISIBLE_KINDS
    p = pol()
    if not p.get("quiet_hours.learn", True):
        set_learned(None)
        return None
    try:
        cached = json.loads(app.db.kv_get(QUIET_LEARNED) or "{}")
    except ValueError:
        cached = {}
    need = int(p.get("quiet_hours.learn_min_messages", 30))
    short = not (cached or {}).get("window") and int((cached or {}).get("n") or 0) < need
    ttl = float(p.get("quiet_hours.learn_retry_minutes", 60)) * 60 if short else 86400
    if cached and now() - float(cached.get("at") or 0) < ttl:
        w = tuple(cached["window"]) if cached.get("window") else None
        set_learned(w, float(cached["at"]))
        return w
    q = ",".join("?" * len(VISIBLE_KINDS))
    rows = app.db.all(f"SELECT m.created_at, m.meta FROM messages m JOIN sessions s ON s.session_id=m.session_id WHERE m.role='user' AND m.created_at>?"
                       f" AND s.kind IN ({q}) AND (m.meta NOT LIKE '%\"hidden\": true%' AND m.meta NOT LIKE '%\"hidden\":true%')", (now() - int(p.get("quiet_hours.learn_days", 14)) * 86400, *VISIBLE_KINDS))
    w = None
    if len(rows) >= need:
        zone, hist = tz(app), [0] * 24
        for r in rows:  # 每条按发的时候设备所在的钟点算（client_tz）：换了时区作息不整段偏（R3-29）；没带的按现在的所在地
            hist[datetime.fromtimestamp(r["created_at"], _msg_zone(r["meta"]) or zone).hour] += 1
        floor = max(1, len(rows) // 100)  # 偶尔一条夜里的消息不打断睡觉时段
        quiet = [h < floor for h in hist]
        best = (0, 0)
        if not all(quiet):
            for s in range(24):
                if quiet[s] and not quiet[(s - 1) % 24]:
                    n = 0
                    while quiet[(s + n) % 24] and n < 24:
                        n += 1
                    best = max(best, (n, s))
        n, s = best
        if n >= int(p.get("quiet_hours.learn_min_hours", 5)):
            n = min(n, 12)
            end = (s + best[0]) % 24
            w = (((end - n) % 24) * 60, end * 60)
    if persist:
        app.db.kv_set(QUIET_LEARNED, json.dumps({"at": now(), "window": list(w) if w else None, "n": len(rows)}))
    set_learned(w)
    return w


def quiet_window() -> tuple[int, int] | None:
    """安静时段（分钟）；没有安静时段返回 None：关着、起止相等、格式错（格式错记一次警告，宁可多发也不永远静音）。
    learn 开着且学到了作息就用学到的（companion design §4.4），否则用 start/end。"""
    p = pol()
    if not p.get("quiet_hours.enabled", True):
        return None
    lw = learned_window()
    if lw:
        return lw
    s, e = p.get("quiet_hours.start", "23:00"), p.get("quiet_hours.end", "08:00")
    a, b = parse_hhmm(s), parse_hhmm(e)
    if a is None or b is None or a == b:  # 和设置页同一套校验（HH:MM、起止不能相同）；写错按没有安静时段（宁可多发也不永远静音），进配置警告
        from ..conf.config_check import warn

        warn(f"policies/proactive.toml quiet_hours.start / end = {s!r} / {e!r} 写错了（要 HH:MM，起止不能相同）；已按没有安静时段运行")
        return None
    return a, b


def in_quiet(at: datetime) -> bool:
    w = quiet_window()
    if not w:
        return False
    cur, (a, b) = at.hour * 60 + at.minute, w
    return a <= cur < b if a < b else (cur >= a or cur < b)


def quiet_end_after(at: datetime) -> datetime:
    """at 之后最近一次安静时段结束的时刻；没有安静时段返回 at。"""
    w = quiet_window()
    if not w:
        return at
    end = at.replace(hour=w[1] // 60, minute=w[1] % 60, second=0, microsecond=0)
    return end if end > at else end + timedelta(days=1)
