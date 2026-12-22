# schedule_key 解析与 next_run 计算，语法照搬 Muse parseScheduleKey：
#   runonce@ISO | interval@{n}{s|m|h|d} | hourly@[MM] | daily@HH:MM | weekly@mon,wed-HH:MM
#   monthly@1,15-HH:MM | yearly@M:D-HH:MM
# 用法：next_run("daily@09:00", after=datetime.now(tz)) -> datetime | None
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

KINDS = ("runonce", "interval", "hourly", "daily", "weekly", "monthly", "yearly")
WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


class ScheduleError(ValueError):
    pass


def get_tz(name: str | None) -> tzinfo:
    if name:
        return ZoneInfo(name)
    return _local_zone() or datetime.now().astimezone().tzinfo  # 本机时区；找不到 IANA 名才退回当前固定偏移


def _local_zone() -> tzinfo | None:
    """本机 IANA 时区（TZ 环境变量或 /etc/localtime 链接）。固定偏移在夏令时切换后会差一小时，所以优先用带规则的 ZoneInfo。"""
    import os

    cands = [os.environ.get("TZ", "").lstrip(":")]
    try:
        link = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in link:
            cands.append(link.split("zoneinfo/", 1)[1])
    except OSError:
        pass
    for c in cands:
        if c and not c.startswith("/"):
            try:
                return ZoneInfo(c)
            except (ValueError, KeyError, OSError):
                continue
    return None


def _hm(s: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", s.strip())
    if not m:
        raise ScheduleError(f"时间应为 HH:MM：{s}")
    h, mi = int(m.group(1)), int(m.group(2))
    if not (0 <= h < 24 and 0 <= mi < 60):
        raise ScheduleError(f"时间越界：{s}")
    return h, mi


ALIASES = {"once": "runonce", "at": "runonce", "every": "interval"}


def normalize(key: str) -> str:
    """模型常写 once:ISO / at@ISO 这类近似写法；能无歧义认出类型的改成规范 key，认不出原样返回交给 parse 报错。"""
    key = key.strip()
    m = re.fullmatch(r"([A-Za-z]+)\s*[@:]\s*(.+)", key, re.S)
    if not m:
        return key
    kind = ALIASES.get(m.group(1).lower(), m.group(1).lower())
    return f"{kind}@{m.group(2).strip()}" if kind in KINDS else key


def parse(key: str) -> tuple[str, str]:
    if "@" not in key:
        raise ScheduleError(f"schedule_key 缺少 @：{key}")
    kind, spec = key.split("@", 1)
    kind = kind.strip().lower()
    if kind not in KINDS:
        raise ScheduleError(f"未知 schedule 类型 {kind}，可选 {KINDS}")
    return kind, spec.strip()


def validate(key: str) -> None:
    next_run(key, datetime(2026, 1, 1, tzinfo=timezone.utc), tz=timezone.utc, _validate=True)  # 只查写法，不依赖时区库


WALL_KINDS = ("hourly", "daily", "weekly", "monthly", "yearly")  # 按钟点的写法：换了时区要按当地重排（R3-29）


def pin(key: str, tz: tzinfo) -> str:
    """一次性任务不带偏移的时间按 tz 钉成带偏移的时刻（runonce@2026-11-13T09:00:00+08:00）：建好后换了时区仍在那一刻响（R3-29）。其余原样。"""
    try:
        kind, spec = parse(key)
    except ScheduleError:
        return key
    if kind != "runonce":
        return key
    try:
        dt = datetime.fromisoformat(spec)
    except ValueError:
        return key
    return key if dt.tzinfo else f"runonce@{dt.replace(tzinfo=tz).isoformat()}"


UNIT_S = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def interval_parts(spec: str) -> tuple[int, str]:
    m = re.fullmatch(r"(\d+)\s*([smhd])", spec)
    if not m:
        raise ScheduleError(f"interval 应为 30m / 2h 等：{spec}")
    if int(m.group(1)) < 1:
        raise ScheduleError("interval 必须 > 0")
    return int(m.group(1)), m.group(2)


def interval_seconds(spec: str) -> int:
    n, unit = interval_parts(spec)
    return n * UNIT_S[unit]


def step(at: float, n: float, unit: str, tz: tzinfo) -> float:
    """「每隔 N / N 以后」从 at 往后加，定时任务（interval@）和目标 loop（1d、2h）共用这一个（W-B5-39）：
    秒、分、小时按真实时长加（秋季回拨那天「每隔 1 小时」仍是 60 分钟）；天按 tz 的墙上日期加、钟点不变（跨夏令时那天真实 23 / 25 小时）。
    天数带小数时整天按墙上、零头按真实时长。落在春季拨快跳过的那段钟点上时取拨快后的同一真实时刻（02:30 → 03:30）。"""
    if unit != "d":
        return at + n * UNIT_S[unit]
    days = int(n)
    local = datetime.fromtimestamp(at, tz).replace(fold=0)
    return (local + timedelta(days=days)).timestamp() + (n - days) * 86400


def next_run(key: str, after: datetime, tz: tzinfo | None = None, _validate: bool = False) -> datetime | None:
    """返回严格晚于 after 的下一次触发时间（aware datetime）；runonce 已过期返回 None。"""
    kind, spec = parse(key)
    tz = tz or get_tz(None)
    local = after.astimezone(tz)
    if kind == "runonce":
        try:
            dt = datetime.fromisoformat(spec)
        except ValueError as e:
            raise ScheduleError(f"runonce 需要 ISO 时间：{spec}") from e
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt if (dt > after or _validate) else None
    if kind == "interval":
        n, unit = interval_parts(spec)
        return datetime.fromtimestamp(step(after.timestamp(), n, unit, tz), tz)
    if kind == "hourly":
        minute = int(spec) if spec else 0
        if not 0 <= minute < 60:
            raise ScheduleError("hourly 分钟 0–59")
        cand = local.replace(minute=minute, second=0, microsecond=0)
        while cand.timestamp() <= after.timestamp():  # 按绝对时间比较与步进：夏令时结束那天重复的一小时不跳过
            cand = datetime.fromtimestamp(cand.timestamp() + 3600, tz)
        return cand
    if kind == "daily":
        h, m = _hm(spec)
        cand = local.replace(hour=h, minute=m, second=0, microsecond=0)
        if cand <= local:
            cand = (cand + timedelta(days=1)).replace(hour=h, minute=m)
        return cand
    if kind == "weekly":
        days_s, _, t = spec.rpartition("-")
        if not days_s:
            raise ScheduleError("weekly 应为 mon,wed-HH:MM")
        try:
            days = sorted({WEEKDAYS[d.strip().lower()[:3]] for d in days_s.split(",")})
        except KeyError as e:
            raise ScheduleError(f"未知星期：{e}") from e
        h, m = _hm(t)
        for i in range(0, 8):
            d = local + timedelta(days=i)
            if d.weekday() in days:
                cand = d.replace(hour=h, minute=m, second=0, microsecond=0)
                if cand > local:
                    return cand
        raise ScheduleError("weekly 计算失败")
    if kind == "monthly":
        days_s, _, t = spec.rpartition("-")
        days = sorted({int(x) for x in days_s.split(",") if x.strip()})
        if not days or any(not 1 <= d <= 31 for d in days):
            raise ScheduleError("monthly 应为 1,15-HH:MM")
        h, m = _hm(t)
        y, mo = local.year, local.month
        for _ in range(0, 25):
            for d in days:
                try:
                    cand = local.replace(year=y, month=mo, day=d, hour=h, minute=m, second=0, microsecond=0)
                except ValueError:
                    continue  # 该月没有这一天
                if cand > local:
                    return cand
            mo += 1
            if mo > 12:
                y, mo = y + 1, 1
        raise ScheduleError("monthly 计算失败")
    if kind == "yearly":
        md, _, t = spec.rpartition("-")
        mm = re.fullmatch(r"(\d{1,2}):(\d{1,2})", md.strip())
        if not mm:
            raise ScheduleError("yearly 应为 M:D-HH:MM")
        mon, day = int(mm.group(1)), int(mm.group(2))
        h, m = _hm(t)
        for y in range(local.year, local.year + 9):
            try:
                cand = local.replace(year=y, month=mon, day=day, hour=h, minute=m, second=0, microsecond=0)
            except ValueError:
                continue  # 2/29
            if cand > local:
                return cand
        raise ScheduleError("yearly 计算失败")
    raise ScheduleError(kind)
