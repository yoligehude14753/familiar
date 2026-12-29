# 定时任务确认卡的文字：读过外来内容后建 / 改定时任务要先问（sentinel.outside_card），这里把工具参数写成用户读得懂的卡。
# 干什么：把 cron.add / cron.update 的原始参数（schedule_key=interval@4h、goal_id、reminder=check、对象键……）
#         写成「标题一句话 + 这是什么 / 为什么 / 什么时候 / 要做什么 / 怎么取消或改」几行；不出现内部词、cron 写法、job_id。
# 用法：card = schedule_card.build("cron.add", args, lang, tz, goal_title=None, job=None) → 并进 outside_card 的结果；
#       when_text("interval@4h", "zh") → 「每隔 4 小时一次」。
# 依赖：只用标准库和 base.schedule；不读库（目标名、被改的任务由调用方查好传进来）。
from __future__ import annotations

import json
import re
from datetime import datetime, tzinfo
from pathlib import Path

from ..base import schedule as sch

TOOLS = ("cron.add", "cron.update")

_ZH_WD = "一二三四五六日"
_EN_WD = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_UNIT_ZH = {"s": "秒", "m": "分钟", "h": "小时", "d": "天"}
_UNIT_EN = {"s": "second", "m": "minute", "h": "hour", "d": "day"}
_PRIOR_BRAND_NAMES = tuple(json.loads((Path(__file__).resolve().parents[1] / "data" / "pre_rename_identity.json").read_text(encoding="utf-8"))["product_names"])
_PRIOR_BRAND_ALT = "|".join(re.escape(n) for n in _PRIOR_BRAND_NAMES)
_PRIOR_BRAND_RE = re.compile(r"(?<![A-Za-z0-9_./@+\\-])(?:" + _PRIOR_BRAND_ALT + r")(?=(?:\.(?:\s|$)|[^A-Za-z0-9_./@+\\-]|$))")
_CHECK_ONLY_PREFIX = re.compile(
    r"^\s*这是\s+(?:" + _PRIOR_BRAND_ALT + r"|Familiar)\s+自己建的跟进：.*?不写提醒、问候、汇总。[ \t]*(?:\r?\n[ \t]*)*",
    re.I | re.S,
)
_NOTHING_TO_DO = re.compile(r"\bnothing_to_do\b", re.I)
_DEVICE_HINT = re.compile(r"(?:\bon\s+|在\s*)?\bdevice_id\s*=\s*[^\s,，;；。!?]+(?:\s*上)?", re.I)
_TAIL_COMMAND = re.compile(
    r"(?:^|(?:执行|运行|run|execute)\s+)tail\s+(?:(?:-[^\s]+\s+|\d+\s+)*(?:[~/\.][^\s。！？!?;；]*|[A-Za-z]:[\\/][^\s。！？!?;；]*))",
    re.I,
)


def _clip(s: object, n: int) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _display_text(s: object, n: int) -> str:
    return _clip(_PRIOR_BRAND_RE.sub("Familiar", str(s or "")), n)


def _prompt_summary(s: object, n: int) -> str:
    text = _PRIOR_BRAND_RE.sub("Familiar", str(s or ""))
    text = _CHECK_ONLY_PREFIX.sub("", text, count=1)
    shown = []
    for part in re.split(r"(?<=[。！？!?;；])|(?<=\.)\s+|\r?\n+", text):
        if not part.strip() or _NOTHING_TO_DO.search(part):
            continue
        part = _TAIL_COMMAND.sub("", _DEVICE_HINT.sub("", part)).strip()
        bare = part.strip(" \t。！？!?;.；").lower()
        if bare and bare not in {"执行", "运行", "run", "execute", "check", "inspect"}:
            shown.append(part)
    return _clip(" ".join(shown), n)


def _at(dt: datetime, en: bool, ref: datetime | None = None) -> str:
    """一个具体时刻：今天 / 明天 20:00，其余「11月30日 周一 20:00」。"""
    hm = dt.strftime("%H:%M")
    if ref is not None:
        days = (dt.date() - ref.date()).days
        if days in (0, 1):
            return (("today", "tomorrow")[days] if en else ("今天", "明天")[days]) + f" {hm}"
    yr = "" if ref is not None and dt.year == ref.year else (f" {dt.year}" if en else f"{dt.year}年")
    if en:
        return f"{_EN_WD[dt.weekday()]}, {dt.strftime('%b')} {dt.day}{yr} {hm}"
    return f"{yr}{dt.month}月{dt.day}日 周{_ZH_WD[dt.weekday()]} {hm}"


def _days_text(days: list[str], en: bool) -> str:
    idx = sorted({sch.WEEKDAYS[d.strip().lower()[:3]] for d in days})
    return ", ".join(_EN_WD[i] for i in idx) if en else "、".join("周" + _ZH_WD[i] for i in idx)


def when_text(key: str, lang: str, tz: tzinfo | None = None, now: datetime | None = None) -> str:
    """schedule_key 的人话：只提醒一次的写具体时刻，重复的写「每隔 / 每天 / 每周」；写法认不出来就原样返回空串，由调用方换说法。"""
    en = lang == "en"
    try:
        kind, spec = sch.parse(sch.normalize(key))
        if kind == "runonce":
            dt = datetime.fromisoformat(spec)
            if tz is not None:
                dt = dt.astimezone(tz) if dt.tzinfo else dt.replace(tzinfo=tz)
            ref = (now or datetime.now(tz)).astimezone(tz) if tz is not None else None
            return ("Once, at " if en else "只一次，") + _at(dt, en, ref)
        if kind == "interval":
            n, unit = sch.interval_parts(spec)
            if en:
                return f"Every {n} {_UNIT_EN[unit]}{'s' if n > 1 else ''}" if n > 1 else f"Every {_UNIT_EN[unit]}"
            return f"每隔 {n} {_UNIT_ZH[unit]}一次"
        if kind == "hourly":
            m = int(spec) if spec else 0
            return f"Every hour at :{m:02d}" if en else f"每小时的第 {m} 分钟"
        if kind == "daily":
            h, m = sch._hm(spec)
            return f"Every day at {h:02d}:{m:02d}" if en else f"每天 {h:02d}:{m:02d}"
        if kind == "weekly":
            days_s, _, t = spec.rpartition("-")
            h, m = sch._hm(t)
            d = _days_text(days_s.split(","), en)
            return f"Every {d} at {h:02d}:{m:02d}" if en else f"每{d} {h:02d}:{m:02d}"
        if kind == "monthly":
            days_s, _, t = spec.rpartition("-")
            h, m = sch._hm(t)
            ds = [int(x) for x in days_s.split(",") if x.strip()]
            return (f"Monthly on day {', '.join(map(str, ds))} at {h:02d}:{m:02d}" if en
                    else f"每月 {'、'.join(f'{d} 号' for d in ds)} {h:02d}:{m:02d}")
        if kind == "yearly":
            md, _, t = spec.rpartition("-")
            h, m = sch._hm(t)
            mon, day = (int(x) for x in md.split(":"))
            return f"Every year on {mon}/{day} at {h:02d}:{m:02d}" if en else f"每年 {mon} 月 {day} 日 {h:02d}:{m:02d}"
    except (sch.ScheduleError, ValueError, KeyError, TypeError):
        return ""
    return ""


def _first_run(key: str, lang: str, tz: tzinfo | None, now: datetime | None) -> str:
    """重复任务的「第一次什么时候」：按调度规则往后算一次；只提醒一次的 when_text 里已经写了时刻。"""
    try:
        if sch.parse(sch.normalize(key))[0] == "runonce":
            return ""
        base = now or datetime.now(tz)
        nxt = sch.next_run(sch.normalize(key), base, tz)
        return _at(nxt.astimezone(tz) if tz else nxt, lang == "en", base.astimezone(tz) if tz else base) if nxt else ""
    except (sch.ScheduleError, ValueError, KeyError, TypeError):
        return ""


def _stop_text(a: dict, repeating: bool, en: bool, tz: tzinfo | None) -> str:
    parts = []
    if a.get("done_when"):
        done = _display_text(a["done_when"], 80)
        parts.append((f"it stops by itself once: {done}" if en else f"达成「{done}」就自动停止"))
    if a.get("until"):
        s = str(a["until"]).strip()
        try:
            d = datetime.fromisoformat(s)
            parts.append((f"it stops after {_at(d, True)}" if en else f"{_at(d, False)} 之后不再运行") if len(s) > 10 else
                         (f"it stops after {d.month}/{d.day}" if en else f"{d.month} 月 {d.day} 日之后不再运行"))
        except ValueError:
            pass
    if parts:
        j = "; ".join(parts)
        return j[0].upper() + j[1:] + "." if en else "；".join(parts) + "。"
    if not repeating:
        return "It only runs once, then it's done." if en else "只运行这一次，做完就结束。"
    return "It keeps repeating until you cancel it." if en else "没有设结束时间，会一直重复，直到你取消。"


def build(name: str, a: dict, lang: str, tz: tzinfo | None = None, *, goal_title: str = "", job: dict | None = None, now: datetime | None = None) -> dict:
    """cron.add / cron.update 的确认卡文字：{headline, category, intent, fields[{label, value}]}；不认识的工具返回 {}。
    job：cron.update 要改的那个任务（title / schedule_key / prompt，调用方从库里取）；取不到就按参数写。"""
    if name not in TOOLS:
        return {}
    en = lang == "en"
    upd = name == "cron.update"
    job = job or {}
    title = _display_text(a.get("title") or job.get("title") or "", 60)
    key = a.get("schedule_key") or job.get("schedule_key") or ""
    prompt = _prompt_summary(a.get("prompt") or job.get("prompt") or "", 220)
    when = when_text(key, lang, tz, now) if key else ""
    kind = sch.parse(sch.normalize(key))[0] if when else ""
    repeating = bool(kind) and kind != "runonce"
    quoted = f"“{title}”" if en else f"「{title}」"
    if upd and a.get("enabled") is False and not any(k in a for k in ("title", "prompt", "schedule_key")):
        headline = (f"Pause the scheduled task {quoted}" if title else "Pause a scheduled task") if en else (f"暂停定时任务{quoted}" if title else "暂停一个定时任务")
    elif upd:
        headline = (f"Change the scheduled task {quoted}" if title else "Change a scheduled task") if en else (f"调整定时任务{quoted}" if title else "调整一个定时任务")
    else:
        headline = (f"Set up a scheduled task {quoted}" if title else "Set up a scheduled task") if en else (f"设一个定时任务{quoted}" if title else "设一个定时任务")
    if when and not upd:
        headline += f": {when[0].lower() + when[1:]}" if en else f"：{when}"
    fields: list[dict] = []

    def add(label_zh: str, label_en: str, value: str) -> None:
        if value:
            fields.append({"label": label_en if en else label_zh, "value": value})

    if prompt:
        add("要做什么", "What it does", prompt)
    if upd and a.get("enabled") is False:
        add("这次改动", "The change", "Pause it. It stays in your list, and you can turn it back on any time." if en else "先暂停，任务还在列表里，你随时能再打开。")
    elif upd and a.get("enabled") is True:
        add("这次改动", "The change", "Turn it back on." if en else "重新打开。")
    if goal_title:
        goal = _PRIOR_BRAND_RE.sub("Familiar", str(goal_title)) if en else _display_text(goal_title, 40)
        add("为什么设", "Why", f"To keep an eye on your goal “{goal}”." if en else f"为了帮你盯着目标「{goal}」。")
    elif not upd:
        add("为什么设", "Why", "You brought this up in this chat, so I'd like to follow it up for you." if en else "你在这段对话里提到了这件事，我想替你跟进。")
    if when:
        add("什么时候运行", "When", when)
    elif key:
        add("什么时候运行", "When", "At the time set for it." if en else "按设好的时间运行。")
    if repeating and (first := _first_run(key, lang, tz, now)):
        add("下一次", "Next run", first)
    if not upd or any(k in a for k in ("done_when", "until", "schedule_key")):
        add("什么时候停", "When it stops", _stop_text(a, repeating, en, tz))
    if (a.get("reminder") or "").lower() in ("check", "push", "notify", "always"):
        add("到点后", "Then", "The result lands in your chat and is pushed to your phone." if en else "结果会发到聊天里，并推送到手机。")
    return {"headline": headline, "category": "Scheduled task" if en else "定时任务", "fields": fields}
