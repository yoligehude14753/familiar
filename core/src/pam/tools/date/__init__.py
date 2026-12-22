# 日期工具 date（确定性、只读）：把「下周末」「下个月5号」「3 天后」「next Friday」这类相对说法，或一个绝对日期，换成具体日期和星期。
# 模型自己算相对日期会错（V2 彩排：11-16 周一说「下周末」被算成 11-28/29 之外的日期、周几也对不上）——所有会写日期的阶段都用它，不凭印象。
# 两个动作：now（现在的日期、星期、钟点、时区）；resolve（text 里每一处日期说法 → 日期 + 星期；base 可指定「从哪天算」，默认现在）。
# 约定：一周从周一算起；时区取用户所在地（app.tasks.tz，和时间标签、定时任务同一个）；星期名按实例语言（中文 周五 / 英文 Fri），输入中英文都认。
# 认的说法：今天 明天 后天 大后天 昨天 前天、今晚 明早；本周X 这周X 下周X 下下周X 上周X、单说「周五」（往后最近的那个）；这周末 下周末 上周末 周末；
#   本周 下周（整周范围）；下个月5号 本月20日 下月初 月底 下个月（整月范围）；5号；N 天 / 周 / 个月 / 年 / 小时 / 分钟 后 / 前；2026-11-21、11月21日、11/21、Nov 21；
#   today / tomorrow / next Friday / this weekend / next weekend / in 3 days / 2 weeks ago / 3 days from now。后面跟「下午3点」「15:30」「8pm」会带上 time。
# 用法：register(reg)（tool_assembly.install 调用）；纯函数 resolve_text(text, now, lang) 给测试和别的模块直接用。
from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Any

from ...guard.safety import weekday
from ...base import clock as _clock
from ...base.tool_api import Action, ToolContext, action_tool
from .. import ToolRegistry

if TYPE_CHECKING:
    from ...app import App

STR = {"type": "string"}
WD_ZH = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
WD_EN = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
MONTHS_EN = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
EN_NUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12}
ZH_PREFIX = {"下下": 2, "下": 1, "上上": -2, "上": -1, "这": 0, "本": 0}  # 周 / 月 的前缀 → 偏移几周 / 几个月
EN_PREFIX = {"next": 1, "this": 0, "coming": 1, "last": -1, "previous": -1}
DAY_ZH = {"大后天": 3, "后天": 2, "明天": 1, "明日": 1, "今天": 0, "今日": 0, "昨天": -1, "昨日": -1, "前天": -2, "大前天": -3,
          "今晚": 0, "今早": 0, "今晨": 0, "今夜": 0, "明早": 1, "明晚": 1, "明晨": 1, "昨晚": -1}
DAY_EN = {"day after tomorrow": 2, "the day after tomorrow": 2, "tomorrow": 1, "today": 0, "tonight": 0, "yesterday": -1, "day before yesterday": -2}
MAX_RESULTS = 12

_WD_ZH = "[一二三四五六日天]"
_ZP = "(?:下下|下|上上|上|这|本)"
_NUM_ZH = "[0-9]+|[零〇一二两三四五六七八九十百]+"
_MON_EN = "(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_WD_EN_FULL = "(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
_WD_EN_ANY = "(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tues?|wed|thu(?:rs?)?|fri|sat|sun)"
_EN_PFX = "(?:next|this|coming|last|previous)"
_UNIT_EN = "(?:day|week|month|year|hour|minute|min)"
_NUM_EN = r"(?:\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|twelve)"


def cn_int(s: str) -> int | None:
    """「3」「十五」「二十三」「两」→ int；认不出返回 None。"""
    s = s.strip()
    if s.isdigit():
        return int(s)
    if not s or any(ch not in CN_DIGIT and ch not in "十百" for ch in s):
        return None
    total, cur = 0, 0
    for ch in s:
        if ch == "百":
            total, cur = total + max(cur, 1) * 100, 0
        elif ch == "十":
            total, cur = total + max(cur, 1) * 10, 0
        else:
            cur = CN_DIGIT[ch]
    return total + cur


def _add_months(d: date, n: int, day: int | None = None) -> tuple[date | None, bool]:
    """d 加 n 个月，日取 day（不给就取 d 的日）；这个月没有那一天（2 月 30 号）返回 (None, False)。day=None 时落在月底就取月底并返回 clamped=True。"""
    idx = d.year * 12 + (d.month - 1) + n
    y, m = divmod(idx, 12)
    m += 1
    last = calendar.monthrange(y, m)[1]
    want = day if day is not None else d.day
    if want > last:
        return (date(y, m, last), True) if day is None else (None, False)
    return date(y, m, want), False


def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _weekday_date(today: date, wd: int, weeks: int | None) -> date:
    """周 wd（0=周一）。weeks=None：单说「周五」，往后最近的那个（今天也算）；否则是「本周 + weeks 周」那一周里的周 wd。"""
    if weeks is None:
        return today + timedelta(days=(wd - today.weekday()) % 7)
    return _monday(today) + timedelta(weeks=weeks, days=wd)


def _weekend(today: date, weeks: int) -> list[date]:
    sat = _monday(today) + timedelta(weeks=weeks, days=5)
    return [sat, sat + timedelta(days=1)]


def _time_in(text: str, start: int, end: int) -> str | None:
    """日期说法紧跟着的钟点：「下午3点」「15:30」「晚上8点半」「8pm」→ HH:MM；「今晚 / 明晚」后面的钟点按晚上算。"""
    after, span = text[end:end + 14], text[start:end]
    m = re.match(r"\s*(?:的)?\s*(凌晨|清晨|早上|早晨|上午|中午|下午|傍晚|晚上|夜里|夜间)?\s*(\d{1,2})\s*(?:[:：]\s*(\d{2})|[点时]\s*(半|\d{1,2})?)", after)
    if m:
        part, h = m[1] or "", int(m[2])
        mi = int(m[3]) if m[3] else 30 if m[4] == "半" else int(m[4]) if m[4] else 0
        if (part in ("下午", "傍晚", "晚上", "夜里", "夜间") or (not part and re.search("[晚夜]", span))) and h < 12:
            h += 12
        elif part == "中午" and h < 11:
            h += 12
        elif part == "凌晨" and h == 12:
            h = 0
        return f"{h:02d}:{mi:02d}" if h < 24 and mi < 60 else None
    m = re.match(r"\s*(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b|\s*(?:at\s+)?(\d{1,2}):(\d{2})\b", after, re.I)
    if not m:
        return None
    if m[3]:
        h, mi = int(m[1]), int(m[2] or 0)
        h = h + 12 if m[3].lower() == "pm" and h < 12 else 0 if m[3].lower() == "am" and h == 12 else h
    else:
        h, mi = int(m[4]), int(m[5])
    return f"{h:02d}:{mi:02d}" if h < 24 and mi < 60 else None


class _Hit:
    __slots__ = ("start", "end", "dates", "kind", "note", "error", "when")

    def __init__(self, start: int, end: int, dates: list[date] | None = None, kind: str = "date", note: str = "", error: str = "", when: datetime | None = None):
        self.start, self.end, self.dates, self.kind, self.note, self.error, self.when = start, end, dates or [], kind, note, error, when


def _t(lang: str, zh: str, en: str) -> str:
    return en if lang == "en" else zh


def _hits(text: str, now: datetime, lang: str) -> list[_Hit]:
    today, out = now.date(), []
    low = text.lower()

    def add(m: re.Match, dates: list[date] | None = None, **kw) -> None:
        out.append(_Hit(m.start(), m.end(), dates, **kw))

    # ---- 绝对日期 ----
    def ymd(m: re.Match, y: int | None, mo: int, d: int, year_given: bool) -> None:
        yy = y if y is not None else today.year
        try:
            add(m, [date(yy, mo, d)], kind="absolute", note="" if year_given else _t(lang, f"没写年份，按 {yy} 年算", f"no year given, assumed {yy}"))
        except ValueError:
            add(m, kind="absolute", error=_t(lang, f"{yy} 年 {mo} 月没有 {d} 号", f"{yy}-{mo:02d}-{d:02d} is not a real date"))

    for m in re.finditer(r"(?<!\d)(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*[日号]?(?!\d)", text):
        ymd(m, int(m[1]), int(m[2]), int(m[3]), True)
    for m in re.finditer(r"(?<![\d/.-])(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?(?!\d)", text):
        ymd(m, None, int(m[1]), int(m[2]), False)
    for m in re.finditer(r"(?<![\d/.-])(\d{1,2})[/-](\d{1,2})(?![\d/-])", text):
        if 1 <= int(m[1]) <= 12 and 1 <= int(m[2]) <= 31:
            ymd(m, None, int(m[1]), int(m[2]), False)
    for m in re.finditer(rf"\b({_MON_EN})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?\b", low):
        ymd(m, int(m[3]) if m[3] else None, MONTHS_EN[m[1][:3]], int(m[2]), bool(m[3]))
    for m in re.finditer(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MON_EN})\b\.?(?:,?\s+(\d{{4}}))?", low):
        ymd(m, int(m[3]) if m[3] else None, MONTHS_EN[m[2][:3]], int(m[1]), bool(m[3]))

    # ---- 今天 / 明天 / 后天 … ----
    for m in re.finditer("|".join(sorted(DAY_ZH, key=len, reverse=True)), text):
        add(m, [today + timedelta(days=DAY_ZH[m[0]])], kind="day")
    for m in re.finditer(r"\b(" + "|".join(sorted(DAY_EN, key=len, reverse=True)) + r")\b", low):
        add(m, [today + timedelta(days=DAY_EN[m[1]])], kind="day")

    # ---- 周几 / 周末 / 整周 ----
    for m in re.finditer(rf"(?<!每)(?:({_ZP})个?)?(?:周|星期|礼拜)末", text):
        weeks = ZH_PREFIX.get(m[1], None) if m[1] else None
        add(m, _weekend(today, weeks or 0), kind="weekend", note=_t(lang, "单说「周末」按本周算（今天是周末就是眼前这个）", "bare \"weekend\" means this week's (the current one if today is a weekend day)") if not m[1] else "")
    for m in re.finditer(rf"(?<!每)(?:({_ZP})个?)?(?:周|星期|礼拜)({_WD_ZH})", text):
        weeks = ZH_PREFIX[m[1]] if m[1] else None
        d = _weekday_date(today, WD_ZH[m[2]], weeks)
        note = _t(lang, "单说「周X」按往后最近的那一天算（今天也算）；他指下周要写「下周X」", "bare weekday = the nearest one from today on (today counts)") if weeks is None else ""
        if weeks == 0 and d < today:
            note = _t(lang, "本周的这一天已经过去了", "that day of this week is already past")
        add(m, [d], kind="weekday", note=note)
    for m in re.finditer(rf"(?<!每)({_ZP})个?(?:周|星期|礼拜)(?![一二三四五六日天末])", text):
        mon = _monday(today) + timedelta(weeks=ZH_PREFIX[m[1]])
        add(m, [mon, mon + timedelta(days=6)], kind="range", note=_t(lang, "整周，周一到周日", "whole week, Monday to Sunday"))
    for m in re.finditer(rf"\b(?:({_EN_PFX})\s+)?weekend\b", low):
        add(m, _weekend(today, EN_PREFIX[m[1]] if m[1] else 0), kind="weekend")
    for m in re.finditer(rf"\b({_EN_PFX})\s+week\b", low):
        mon = _monday(today) + timedelta(weeks=EN_PREFIX[m[1]])
        add(m, [mon, mon + timedelta(days=6)], kind="range", note="whole week, Monday to Sunday")
    for m in re.finditer(rf"\b({_EN_PFX})\s+({_WD_EN_ANY})\b\.?", low):
        weeks = EN_PREFIX[m[1]]
        d = _weekday_date(today, WD_EN[m[2][:3]], weeks)
        add(m, [d], kind="weekday", note=_t(lang, "本周的这一天已经过去了", "that day of this week is already past") if weeks == 0 and d < today else "")
    for m in re.finditer(rf"\b({_WD_EN_FULL})\b", low):
        add(m, [_weekday_date(today, WD_EN[m[1][:3]], None)], kind="weekday",
            note=_t(lang, "单说星期几按往后最近的那一天算（今天也算）", "bare weekday = the nearest one from today on (today counts)"))

    # ---- 月 ----
    for m in re.finditer(rf"(?<!每)({_ZP})个?月\s*({_NUM_ZH})\s*[号日]", text):
        d, n = cn_int(m[2]), ZH_PREFIX[m[1]]
        got, _ = _add_months(today.replace(day=1), n, d) if d else (None, False)
        add(m, [got] if got else None, kind="month_day", error="" if got else _t(lang, f"那个月没有 {m[2]} 号", f"no day {m[2]} in that month"))
    for m in re.finditer(rf"(?<![0-9每])(?:({_ZP})个?)?月(初|底|末)", text):
        n = ZH_PREFIX[m[1]] if m[1] else 0
        first, _ = _add_months(today.replace(day=1), n, 1)
        add(m, [first if m[2] == "初" else first.replace(day=calendar.monthrange(first.year, first.month)[1])], kind="month_edge",
            note=_t(lang, "单说「月底」按本月算", "bare \"end of month\" means this month") if not m[1] else "")
    for m in re.finditer(rf"(?<!每)({_ZP})个?月(?![0-9零〇一二两三四五六七八九十初底末中份])", text):
        first, _ = _add_months(today.replace(day=1), ZH_PREFIX[m[1]], 1)
        add(m, [first, first.replace(day=calendar.monthrange(first.year, first.month)[1])], kind="range", note=_t(lang, "整月", "whole month"))
    for m in re.finditer(r"(?<![\d年月/.-])(\d{1,2})\s*[号](?!\d)", text):
        d = int(m[1])
        try:
            got = today.replace(day=d)
            add(m, [got], kind="month_day", note=_t(lang, "没说几月，按本月算", "no month given, assumed this month") + (_t(lang, "（已过；指下个月要写「下个月N号」）", " (already past; say \"next month\" for the next one)") if got < today else ""))
        except ValueError:
            add(m, kind="month_day", error=_t(lang, f"本月没有 {d} 号", f"this month has no day {d}"))
    for m in re.finditer(rf"\b({_EN_PFX})\s+month\b", low):
        first, _ = _add_months(today.replace(day=1), EN_PREFIX[m[1]], 1)
        add(m, [first, first.replace(day=calendar.monthrange(first.year, first.month)[1])], kind="range", note="whole month")

    # ---- N 天 / 周 / 月 / 年 / 小时 / 分钟 后 / 前 ----
    def shift(m: re.Match, n: int, unit: str, sign: int) -> None:
        k = n * sign
        if unit in ("天", "日", "day"):
            when = now + timedelta(days=k)
        elif unit in ("周", "星期", "礼拜", "week"):
            when = now + timedelta(weeks=k)
        elif unit in ("月", "month"):
            d, _ = _add_months(now.date(), k)
            when = now.replace(year=d.year, month=d.month, day=d.day)
        elif unit in ("年", "year"):
            try:
                when = now.replace(year=now.year + k)
            except ValueError:  # 2 月 29 日
                when = now.replace(year=now.year + k, day=28)
        elif unit in ("小时", "钟头", "hour"):
            when = now + timedelta(hours=k)
        else:
            when = now + timedelta(minutes=k)
        hourly = unit in ("小时", "钟头", "hour", "分钟", "minute", "min")
        add(m, [when.date()], kind="offset", when=when if hourly else None)

    for m in re.finditer(rf"({_NUM_ZH})\s*个?\s*(天|日|周|星期|礼拜|月|年|小时|钟头|分钟)\s*(以后|之后|后|以前|之前|前)", text):
        n = cn_int(m[1])
        if n is not None:
            shift(m, n, m[2], 1 if m[3] in ("以后", "之后", "后") else -1)
    for m in re.finditer(rf"\bin\s+({_NUM_EN})\s+({_UNIT_EN})s?\b", low):
        shift(m, int(m[1]) if m[1].isdigit() else EN_NUM[m[1]], m[2], 1)
    for m in re.finditer(rf"\b({_NUM_EN})\s+({_UNIT_EN})s?\s+(later|ago|from now|hence|before)\b", low):
        shift(m, int(m[1]) if m[1].isdigit() else EN_NUM[m[1]], m[2], -1 if m[3] in ("ago", "before") else 1)

    # 重叠：先出现的、同起点更长的留下（「大后天」不再被「后天」重复认，「2026年11月21日」不再被「11月21日」重复认）
    out.sort(key=lambda h: (h.start, -(h.end - h.start)))
    kept: list[_Hit] = []
    for h in out:
        if not kept or h.start >= kept[-1].end:
            kept.append(h)
    return kept


def _fmt(d: date, lang: str) -> dict:
    dt = datetime(d.year, d.month, d.day)
    return {"date": d.isoformat(), "weekday": weekday(dt, lang)}


def resolve_text(text: str, now: datetime, lang: str = "zh") -> dict:
    """text 里每一处日期说法 → 具体日期。now 是带时区的「从哪算」。不改 text、不查任何外部状态。
    返回 {"now": {...}, "results": [{"text", "date", "weekday", ["dates"|"range"], ["time"], ["days_from_now"], ["note"], ["error"]}]}；一处都没认出来 results 为空。"""
    today = now.date()
    results: list[dict] = []
    for h in _hits(text, now, lang)[:MAX_RESULTS]:
        r: dict[str, Any] = {"text": text[h.start:h.end].strip()}
        if h.error:
            r["error"] = h.error
        elif h.dates:
            first = _fmt(h.dates[0], lang)
            r.update(first)
            if h.kind in ("weekend", "range") and len(h.dates) > 1:
                r["range"] = {"from": first, "to": _fmt(h.dates[-1], lang)}
            if h.kind not in ("weekend", "range"):
                r["days_from_now"] = (h.dates[0] - today).days
            if h.when is not None:
                r["time"] = h.when.strftime("%H:%M")
            elif h.kind != "range" and (tm := _time_in(text, h.start, h.end)):
                r["time"] = tm
        if h.note:
            r["note"] = h.note
        results.append(r)
    return {"now": _now_dict(now, lang), "results": results}


def _now_dict(now: datetime, lang: str) -> dict:
    tz = now.tzinfo
    return {**_fmt(now.date(), lang), "time": now.strftime("%H:%M"), "tz": getattr(tz, "key", None) or now.strftime("UTC%z")}


def parse_base(raw: Any, tz: tzinfo) -> datetime | None:
    """base 参数：epoch 秒、YYYY-MM-DD、带不带钟点 / 偏移的 ISO 时间。naive 的按 tz 算，带偏移的转到 tz。认不出返回 None。"""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return datetime.fromtimestamp(float(raw), tz)
    s = str(raw or "").strip()
    if not s:
        return None
    if re.fullmatch(r"\d{9,11}(\.\d+)?", s):
        return datetime.fromtimestamp(float(s), tz)
    s = re.sub(r"^(\d{4})年(\d{1,2})月(\d{1,2})[日号]?", lambda m: f"{m[1]}-{int(m[2]):02d}-{int(m[3]):02d}", s).replace("Z", "+00:00").replace("/", "-")
    for cand in (s.replace(" ", "T", 1) if re.match(r"\d{4}-\d{2}-\d{2} ", s) else s,
                 # 「2026-11-16 17:17 周一」这种连星期一起抄来的：取前面的日期和钟点
                 (lambda m: f"{m[1]}T{m[2]}" if m and m[2] else m[1] if m else "")(re.match(r"(\d{4}-\d{1,2}-\d{1,2})(?:[ T](\d{1,2}:\d{2}))?", s))):
        try:
            dt = datetime.fromisoformat(cand)
        except ValueError:
            continue
        return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt.astimezone(tz)
    return None


def _lang(app: "App") -> str:
    return "en" if getattr(getattr(app, "cfg", None), "language", "zh") == "en" else "zh"


def now_local(app: "App") -> datetime:
    # 时钟唯一来源：pam.base.clock（PAM_TEST_MODE=1 + PAM_TEST_NOW 才冻结；生产就是 datetime.now(tz)）。
    return _clock.now_local(app.tasks.tz)


async def _now(app: "App", ctx: ToolContext, a: dict) -> dict:
    return _now_dict(now_local(app), _lang(app))


async def _resolve(app: "App", ctx: ToolContext, a: dict) -> dict:
    text = str(a.get("text") or "").strip()
    if not text:
        return {"error": "text 必填：要换算的日期说法（「下周末」「下个月5号」「3 天后」「2026-11-21」…）"}
    tz = app.tasks.tz
    if a.get("base") not in (None, ""):
        base = parse_base(a["base"], tz)
        if base is None:
            return {"error": f"base 认不出：{a['base']!r}。写 YYYY-MM-DD，或带钟点的 2026-11-16T17:17+08:00"}
    else:
        base = now_local(app)  # 不传 base = 从「现在」算：和 now 同一个钟（注入生效时是冻结时间）
    lang = _lang(app)
    out = resolve_text(text, base, lang)
    if a.get("base") not in (None, ""):
        out["base"] = _fmt(base.date(), lang) | {"time": base.strftime("%H:%M")}
    if not out["results"]:
        out["error"] = _t(lang, "没认出日期说法。原样告诉我他说的那几个字（「下周末」「下个月5号」），或给 YYYY-MM-DD", "no date phrase recognised; pass the exact words (\"next weekend\", \"in 3 days\") or YYYY-MM-DD")
    return out


DESC = ("日期换算（确定性、只读）。凡是要写出具体日期或星期几的地方都先用它，不凭印象、不心算：把「今天 / 明天 / 本周五 / 下周末 / 下个月5号 / 3 天后 / next Friday」"
        "这类相对说法或一个日期换成具体日期和星期。一周从周一算起，按他所在地的时区。")


def register(reg: ToolRegistry) -> None:
    reg.register(action_tool("date", DESC, {
        "now": Action(_now, {}, [], "现在的日期、星期、钟点和时区（不用再跑 exec 的 date 命令）"),
        "resolve": Action(_resolve, {"text": {"type": "string", "description": "要换算的日期说法，原话照抄，可以一句话里带几个（「下周末去杭州，周五回」）；也可以是 2026-11-21、11月21日 这类绝对日期（补星期）"},
                                     "base": {"type": "string", "description": "从哪天算起：YYYY-MM-DD 或带钟点的 ISO 时间。不给就是现在；一条旧消息里说的「下周末」，给那条消息的时间"}}, ["text"],
                          "把 text 里每一处日期说法换成 {date, weekday}（周末、整周、整月带 range；说了钟点带 time；days_from_now 是距 base 的天数）。"
                          "认得：今天 明天 后天 昨天、本周X 下周X 下下周X 上周X、这周末 下周末、下个月5号 月底、N 天 / 周 / 个月 / 年 / 小时 后 / 前、绝对日期，以及对应的英文说法。"
                          "note 里写着的歧义（单说「周五」、没说几月）照实告诉他或用更明确的说法再算一次"),
    }, resident=True, approval="never"))
