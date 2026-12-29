# 时间敏感目标与跟进任务的确定性生命周期判定（纯标准库，无数据库依赖）：
# 1) 区分「一次性 / 有明确日期窗口的出行、票务、住宿、预约、待支付单」与「长期项目 / 工程研发 / 习惯目标」；
# 2) 为未设截止时间的时间敏感跟进任务推导合理上限（建任务时防无限日更）；
# 3) 在清理 / 记账巡检时识别已过期或已作废的时间敏感目标与无截止的过期临时跟进任务，零误伤长期工程项目和用户自建周期提醒。
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
import json
from pathlib import Path
import re

from ..base.goal_kind import is_user_goal

# ---------- 长期工程 / 研发 / 常青目标护栏 ----------
# 命中任意工程或长期习惯信号时，绝不按「一次性行程/订票/待支付」自动归档或过期。
_LEGACY_BRAND_ALT = "|".join(
    re.escape(n.lower())
    for n in json.loads((Path(__file__).resolve().parents[1] / "data" / "pre_rename_identity.json").read_text(encoding="utf-8"))["product_names"]
)
_ENG_EN_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])("
    r"git|pr|mr|ci|cd|api|rpc|sdk|cli|mcp|sql|sqlite|db|ssh|adb|apk|dmg|ios|macos|android|windows|linux|"
    r"web|core|bug|fix|feat|refactor|pytest|unittest|test|tests|build|deploy|release|commit|branch|"
    r"worktree|merge|push|pull|rebase|sha|port|log|logs|daemon|gateway|worker|agent|skill|skills|"
    r"codex|claude|cursor|figma|playwright|electron|swift|kotlin|typescript|python|rust|docker|"
    r"crossdive|pam|" + _LEGACY_BRAND_ALT + r"|familiar|acos|runcenter|relay|ota|smoke|eval|benchmark|harness|lean|version\.json"
    r")(?![A-Za-z0-9_])"
)
_ENG_ZH_RE = re.compile(
    r"(修复|排查|根因|重构|开发|实现|编写|调试|测试|单测|回归|压测|冒烟|构建|编译|发版|发布|部署|上线|"
    r"合入|合并|提交|推送|代码|源码|脚本|模块|接口|契约|架构|端口|日志|审计|复核|审查|验收|知识文件|"
    r"提示词|录屏|剪辑|原型|工作区|仓库|分支|真机|虚拟屏|副屏|无障碍|门禁|管线|账本|招标|标书|"
    r"采购需求|教案|串联片|研究|调研|录音机|文件管理|文件名|补传|上线核对|截图|下单页|页面特征|"
    r"重复占座|状态确认与清理|核实.{0,8}订单状态|文档)"
)
_VER_RE = re.compile(r"(?i)(?:\bv?0\.\d+(?:\.\d+)*\b|\brc\d+\b)")
_EVERGREEN_ZH_RE = re.compile(
    r"(学习|背单词|学英语|学西班牙语|读书|读完|写书|存钱|理财|买房|健身|减脂|减肥|跑步|半马|全马|马拉松|"
    r"练琴|画画|习惯|每日|每周|每月|长期|年度)"
)

# ---------- 一次性 / 时间敏感目标正向特征 ----------
_GOAL_TRIP_RE = re.compile(
    r"(?i)(往返|出行|出差|旅游|旅行|行程|飞往|去程|回程|返程|单程|机票|车票|火车票|高铁|动车|航班|"
    r"住宿|酒店|民宿|入住|退房|订房|订票|购票|退票|改签|\btrip\b|\bflight\b|\bhotel\b|\btrain\b)"
)
_GOAL_BOOKING_RE = re.compile(
    r"(?i)(待支付|待付款|付款单|挂号|就诊|看病|体检|预约|订座|门票|演唱会|演出票|"
    r"\bbooking\b|\bappointment\b|\breservation\b)"
)
_GOAL_TRIP_SUFFIX_RE = re.compile(r"(?:[日号]|\d)\s*[\u4e00-\u9fff]{2,5}行$")
_ROUTE_ARROW_RE = re.compile(r"(?:→|->|➡)")
_GOAL_TRAVEL_BODY_RE = re.compile(
    r"(买.{0,8}[车机]票|订.{0,8}[车机]票|订.{0,8}酒店|查.{0,6}(?:班次|车次)|铁路12306|美团.{0,6}下单|携程.{0,6}订|入住|退房|往返)"
)

# 明确指向「本目标已作废 / 已退票 / 已改期替换」的肯定表述（排除「是否作废 / 大概率作废 / 若取消」等未定语境）
_VOIDED_RE = re.compile(
    r"(?:这[件条趟单]|本[次趟单]|该[行程单]|[\u4e00-\u9fff]{2,4}这[件条趟单])[^\n。；;]{0,6}"
    r"(?:已作废|已取消|已撤销|已退票|已退款|已改至|已转到|已替代|已取代)"
    r"|(?:^|[。；;：\n])\s*(?:已作废|已取消|去程机票已退款|回程机票已退款|车票已退票|机票已退票|行程已取消|订单已取消|不再订)"
)
_VOIDED_UNCERTAIN_RE = re.compile(
    r"(是否作废|大概率作废|要不要取消|是否取消|若取消|如果取消|未取消|没取消|还没取消|没退|未退)"
)

# ---------- 时间敏感跟进任务（tasks）正向特征 ----------
_TASK_RIDE_PLATFORM_RE = re.compile(
    r"(?i)(滴滴|打车|网约车|顺风车|快车|专车|出租车|高德打车|曹操出行|T3出行|嘀嗒|\buber\b|\btaxi\b|\blyft\b)"
)
_TASK_RIDE_CTX_RE = re.compile(
    r"(?i)(司机|到达|上车|接驾|位置|预计到达|行程|订单|\bdriver\b|\barrival\b|\bpickup\b)"
)
_TASK_RIDE_DIRECT_RE = re.compile(r"(司机到达|司机已到达|已上车|上车点|接驾|外卖送达|骑手送达|骑手位置)")

_TASK_PAYMENT_RE = re.compile(
    r"(?i)(待支付|待付款|未支付|未付款|待付单|待支付单|占座|付款单|支付超时|订单显示已取消或已过期|"
    r"pending payment|unpaid order)"
)
_TASK_TRAVEL_RE = re.compile(
    r"(?i)(携程|12306|去哪儿|飞猪|同程|高铁|动车|火车票|车票|机票|航班|值机|登机|航旅|"
    r"酒店|住宿|入住|退房|订房|订票|购票|往返|出差|行程|乘车|出发|"
    r"\bflight\b|\bhotel\b|\btrain ticket\b|\bcheck-in\b|\bboarding\b)"
)
_TASK_TRAIN_NO_RE = re.compile(r"(?<![A-Za-z0-9])[GDCZTK]\d{1,4}(?!\d)")
_TASK_APPT_RE = re.compile(
    r"(?i)(挂号|就诊|看病|复诊|体检|预约|面试|订座|订餐|演唱会|演出票|门票|\bappointment\b|\breservation\b|\bcheckup\b)"
)
_TASK_DELIVERY_RE = re.compile(r"(?i)(快递|物流|签收|配送|外卖|运单|包裹|\bdelivery\b|\bparcel\b|\bpackage\b|\bshipping\b)")

# ---------- 严格日期解析（避免把 0.4.0.1 / CARD-01 / 11:22 误判为日期） ----------
_RE_ISO = re.compile(r"(?<!\d)(20\d{2})[-/](0?[1-9]|1[0-2])[-/](0?[1-9]|[12]\d|3[01])(?!\d)")
_RE_ZH_CROSS = re.compile(
    r"(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?\s*[-–—~～至到]\s*(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?"
)
_RE_ZH_RANGE = re.compile(
    r"(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*[-–—~～至到]\s*(\d{1,2})\s*[日号]"
)
_RE_ZH_SINGLE = re.compile(r"(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]")
_RE_MD_RANGE = re.compile(
    r"(?<![A-Za-z0-9._/-])(0?[1-9]|1[0-2])-(0?[1-9]|[12]\d|3[01])\s*[~～–—-]\s*"
    r"(?:(0?[1-9]|1[0-2])-)?(0?[1-9]|[12]\d|3[01])(?![A-Za-z0-9._/-])"
)
_RE_MD = re.compile(r"(?<![A-Za-z0-9._/-])(0?[1-9]|1[0-2])-(0?[1-9]|[12]\d|3[01])(?![A-Za-z0-9._/-])")
_RE_COMPACT = re.compile(r"(20[23]\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])")
_MONTHS_EN = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_RE_EN_DATE = re.compile(
    r"(?i)\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+"
    r"(\d{1,2})(?:\s*[-–—~]\s*(\d{1,2}))?(?:,?\s*(20\d{2}))?\b"
)
_QUOTE_RE = re.compile(r"「[^」]*」")
_CHAT_TS_RE = re.compile(r"(?:20\d{2}-)?\d{1,2}-\d{1,2}\s+\d{1,2}:\d{2}")


def _resolve_md(month: int, day: int, anchor: date, year: int | None = None) -> date | None:
    try:
        if year is not None:
            return date(year, month, day)
        cand = date(anchor.year, month, day)
        if (anchor - cand).days > 45:
            cand = date(anchor.year + 1, month, day)
        elif (cand - anchor).days > 320:
            cand = date(anchor.year - 1, month, day)
        return cand
    except ValueError:
        return None


def _end_of_day(d: date, tz: tzinfo) -> float:
    return datetime.combine(d, time(23, 59), tzinfo=tz).timestamp()


def extract_dates(text: str, anchor: date, *, allow_compact: bool = False) -> list[date]:
    """从文本中提取明确日期（排除版本号与编号）。无年份的月日按 anchor 推断年份并处理跨年。"""
    if not text:
        return []
    out: list[date] = []
    work = text
    for m in _RE_ISO.finditer(work):
        d = _resolve_md(int(m.group(2)), int(m.group(3)), anchor, int(m.group(1)))
        if d:
            out.append(d)
    work = _RE_ISO.sub(" ", work)
    for m in _RE_ZH_CROSS.finditer(work):
        y = int(m.group(1)) if m.group(1) else None
        d1 = _resolve_md(int(m.group(2)), int(m.group(3)), anchor, y)
        d2 = _resolve_md(int(m.group(4)), int(m.group(5)), anchor, y)
        if d1:
            out.append(d1)
        if d2:
            if d1 and d2 < d1:
                d2 = _resolve_md(d2.month, d2.day, anchor, d1.year + 1) or d2
            out.append(d2)
    work = _RE_ZH_CROSS.sub(" ", work)
    for m in _RE_ZH_RANGE.finditer(work):
        y = int(m.group(1)) if m.group(1) else None
        d1 = _resolve_md(int(m.group(2)), int(m.group(3)), anchor, y)
        d2 = _resolve_md(int(m.group(2)), int(m.group(4)), anchor, y)
        if d1:
            out.append(d1)
        if d2:
            out.append(d2)
    work = _RE_ZH_RANGE.sub(" ", work)
    for m in _RE_ZH_SINGLE.finditer(work):
        y = int(m.group(1)) if m.group(1) else None
        d = _resolve_md(int(m.group(2)), int(m.group(3)), anchor, y)
        if d:
            out.append(d)
    work = _RE_ZH_SINGLE.sub(" ", work)
    for m in _RE_MD_RANGE.finditer(work):
        d1 = _resolve_md(int(m.group(1)), int(m.group(2)), anchor)
        m2 = int(m.group(3)) if m.group(3) else int(m.group(1))
        d2 = _resolve_md(m2, int(m.group(4)), anchor)
        if d1:
            out.append(d1)
        if d2:
            if d1 and d2 < d1:
                d2 = _resolve_md(d2.month, d2.day, anchor, d1.year + 1) or d2
            out.append(d2)
    work = _RE_MD_RANGE.sub(" ", work)
    for m in _RE_MD.finditer(work):
        d = _resolve_md(int(m.group(1)), int(m.group(2)), anchor)
        if d:
            out.append(d)
    work = _RE_MD.sub(" ", work)
    for m in _RE_EN_DATE.finditer(work):
        mon = _MONTHS_EN.get(m.group(1).lower())
        if not mon:
            continue
        y = int(m.group(4)) if m.group(4) else None
        d1 = _resolve_md(mon, int(m.group(2)), anchor, y)
        if d1:
            out.append(d1)
        if m.group(3):
            d2 = _resolve_md(mon, int(m.group(3)), anchor, y)
            if d2:
                out.append(d2)
    if allow_compact:
        for m in _RE_COMPACT.finditer(text):
            d = _resolve_md(int(m.group(2)), int(m.group(3)), anchor, int(m.group(1)))
            if d and abs((d - anchor).days) <= 365:
                out.append(d)
    return out


def is_engineering_or_evergreen_text(text: str) -> bool:
    """命中工程/研发/代码项目或长期常青个人目标特征时返回 True（绝不按临时行程/订单过期）。"""
    if not text:
        return False
    return bool(
        _ENG_EN_RE.search(text)
        or _ENG_ZH_RE.search(text)
        or _VER_RE.search(text)
        or _EVERGREEN_ZH_RE.search(text)
    )


def _strip_prose_noise(text: str) -> str:
    return _CHAT_TS_RE.sub(" ", _QUOTE_RE.sub(" ", text or ""))


# ---------- 目标（goals）时间敏感分类与过期判定 ----------
@dataclass(frozen=True)
class GoalExpiry:
    kind: str  # trip / booking
    reason: str  # date_passed / voided
    event_end: date | None

    def note(self, lang: str = "zh") -> str:
        if lang == "en":
            if self.reason == "voided":
                return "Voided or superseded; archived automatically"
            if self.event_end is not None:
                what = "Trip" if self.kind == "trip" else "Event"
                return f"{what} date passed ({self.event_end.isoformat()}); archived automatically"
            return "Event window passed; archived automatically"
        if self.reason == "voided":
            return "该行程/事项已作废或改期，已自动归档" if self.kind == "trip" else "该事项已作废或取消，已自动归档"
        what = "行程" if self.kind == "trip" else "事项"
        if self.event_end is not None:
            return f"{what}日期已过（{self.event_end.isoformat()}），已自动归档"
        return f"{what}日期已过，已自动归档"

    def update_title(self, lang: str = "zh") -> str:
        if lang == "en":
            return "Auto-archived (voided)" if self.reason == "voided" else "Auto-archived (date passed)"
        return "已作废，自动归档" if self.reason == "voided" else "日期已过，自动归档"


def _goal_ephemeral_kind(g: dict, anchor: date) -> tuple[str | None, list[date]]:
    """判断一个目标是否属于「有明确时间窗口的出行/票务/住宿/预约/待支付单」。
    严格排除：系统预设目标、从其他 AI 编码工具接手的工程目标（loop_cfg.origin）、以及标题命中工程/常青特征的用户目标。"""
    src = (g.get("source") or "user_goal")
    if src == "system":
        return None, []
    if src == "user_goal" and not is_user_goal(g):
        return None, []
    title = str(g.get("title") or "").strip()
    if not title or is_engineering_or_evergreen_text(title):
        return None, []
    title_dates = extract_dates(title, anchor)
    if _GOAL_TRIP_RE.search(title) or _GOAL_TRIP_SUFFIX_RE.search(title) or (_ROUTE_ARROW_RE.search(title) and title_dates):
        return "trip", title_dates
    if _GOAL_BOOKING_RE.search(title):
        return "booking", title_dates
    if title_dates:
        body = f"{g.get('summary') or ''}\n{g.get('description') or ''}"
        if not is_engineering_or_evergreen_text(body) and _GOAL_TRAVEL_BODY_RE.search(body):
            return "trip", title_dates
    return None, []


def is_ephemeral_dated_goal(g: dict, *, tz: tzinfo) -> bool:
    """该目标是否为时间敏感的一次性出行/订票/住宿/预约/订单类目标（用于区分常青工程/个人目标）。"""
    created = float(g.get("created_at") or 0)
    anchor = datetime.fromtimestamp(created, tz).date() if created else datetime.now(tz).date()
    kind, _ = _goal_ephemeral_kind(g, anchor)
    return kind is not None


def _is_affirmatively_voided(text: str) -> bool:
    if not text:
        return False
    for clause in re.split(r"[。；;\n]+", text):
        if not clause.strip():
            continue
        if _VOIDED_RE.search(clause) and not _VOIDED_UNCERTAIN_RE.search(clause):
            return True
    return False


def evaluate_ephemeral_goal(g: dict, *, now_ts: float, tz: tzinfo, grace_days: int = 3) -> GoalExpiry | None:
    """判定进行中的时间敏感目标是否已过期或已明确作废；常青目标、工程项目和未过期的行程返回 None。"""
    if g.get("status") != "active":
        return None
    created = float(g.get("created_at") or now_ts)
    anchor = datetime.fromtimestamp(created, tz).date()
    kind, title_dates = _goal_ephemeral_kind(g, anchor)
    if kind is None:
        return None
    summary = str(g.get("summary") or "").strip()
    momentum = str(g.get("momentum") or "").strip()
    dates = title_dates
    if not dates:
        body = _strip_prose_noise(f"{summary}\n{g.get('description') or ''}")
        dates = extract_dates(body, anchor)
    event_end = max(dates) if dates else None
    if _is_affirmatively_voided(summary) or _is_affirmatively_voided(momentum):
        return GoalExpiry(kind=kind, reason="voided", event_end=event_end)
    if event_end is not None:
        today = datetime.fromtimestamp(now_ts, tz).date()
        if (today - event_end).days > max(0, int(grace_days)):
            return GoalExpiry(kind=kind, reason="date_passed", event_end=event_end)
    return None


# ---------- 跟进任务（tasks）时间敏感分类、建任务上限与过期清扫 ----------
def _classify_ephemeral_task(title: str, prompt: str, done_when: str, object_key: str) -> str | None:
    """识别时间敏感的后台跟进任务类别；工程/设备巡检/常规监控一律返回 None。"""
    title_s = (title or "").strip()
    if is_engineering_or_evergreen_text(title_s):
        return None
    blob = "\n".join(x for x in (title_s, object_key or "", done_when or "", prompt or "") if x)
    # 即使标题较短，若正文/跟踪对象明确是工程代码/设备联调且无出行/打车/付款特征，仍不按临时任务处理
    head = "\n".join(x for x in (title_s, object_key or "", done_when or "") if x)
    if _TASK_RIDE_DIRECT_RE.search(blob) or (_TASK_RIDE_PLATFORM_RE.search(blob) and _TASK_RIDE_CTX_RE.search(blob)):
        return "ride_realtime"
    if _TASK_PAYMENT_RE.search(head) or (_TASK_PAYMENT_RE.search(blob) and not is_engineering_or_evergreen_text(head)):
        return "pending_payment"
    if _TASK_TRAVEL_RE.search(head) or (_TASK_TRAIN_NO_RE.search(blob) and _TASK_TRAVEL_RE.search(blob)):
        return "travel_booking"
    if _TASK_APPT_RE.search(head):
        return "appointment_event"
    if _TASK_DELIVERY_RE.search(head) or _TASK_DELIVERY_RE.search(blob):
        return "delivery"
    return None


def _extract_task_event_date(title: str, prompt: str, done_when: str, object_key: str, anchor: date) -> date | None:
    dates = extract_dates(title, anchor)
    if not dates and object_key:
        dates = extract_dates(object_key, anchor, allow_compact=True)
    if not dates:
        dates = extract_dates(f"{done_when}\n{prompt}", anchor)
    return max(dates) if dates else None


def infer_ephemeral_task_until(
    title: str,
    prompt: str,
    done_when: str,
    object_key: str,
    *,
    schedule_key: str,
    created_at: float,
    tz: tzinfo,
) -> tuple[float | None, str | None]:
    """为后台新建且未提供 until_at 的周期性时间敏感跟进任务推导合理的截止时间。
    - runonce@ 已是一次性任务，不额外加截止；
    - 无明确日期的普通快递/物流按 F-05 建时不设硬截止，由过期清扫兜底（超期未完自动结束）；
    - 待支付单 / 实时打车 / 车票机票酒店 / 预约 / 带日期快递 强制给出有界截止，防止无限日更。"""
    if str(schedule_key or "").strip().lower().startswith("runonce@"):
        return None, None
    kind = _classify_ephemeral_task(title, prompt, done_when, object_key)
    if kind is None:
        return None, None
    anchor = datetime.fromtimestamp(created_at, tz).date()
    event_d = _extract_task_event_date(title, prompt, done_when, object_key, anchor)
    if kind == "ride_realtime":
        bound = created_at + 24 * 3600
        if event_d is not None:
            ev_end = _end_of_day(event_d + timedelta(days=1), tz)
            bound = min(bound, ev_end)
        return bound, kind
    if kind == "pending_payment":
        if event_d is not None:
            ev_bound = _end_of_day(event_d + timedelta(days=2), tz)
            if ev_bound <= created_at:
                return ev_bound, kind  # 行程早已过去：交由 create 拒绝，避免新建僵尸任务
            return min(ev_bound, created_at + 3 * 86400), kind
        return created_at + 2 * 86400, kind
    if kind in ("travel_booking", "appointment_event"):
        if event_d is not None:
            return _end_of_day(event_d + timedelta(days=2), tz), kind
        return created_at + 14 * 86400, kind
    if kind == "delivery" and event_d is not None:
        return _end_of_day(event_d + timedelta(days=7), tz), kind
    return None, None


def evaluate_ephemeral_task_expiry(
    task: dict,
    *,
    now_ts: float,
    tz: tzinfo,
    past_event_days: int = 7,
    max_age_days: int = 14,
) -> str | None:
    """判定历史遗留的、未设 until_at 的助手自建周期跟进任务是否已过期。
    绝不碰用户自建任务（created_by!='assistant'）、内置系统任务或工程研发监控任务。"""
    if (task.get("created_by") or "user") != "assistant":
        return None
    if task.get("until_at") is not None:
        return None
    if str(task.get("schedule_key") or "").strip().lower().startswith("runonce@"):
        return None
    title = str(task.get("title") or "")
    prompt = str(task.get("prompt") or "")
    done_when = str(task.get("done_when") or "")
    object_key = str(task.get("object_key") or "")
    kind = _classify_ephemeral_task(title, prompt, done_when, object_key)
    if kind is None:
        return None
    created_at = float(task.get("created_at") or now_ts)
    age_s = now_ts - created_at
    anchor = datetime.fromtimestamp(created_at, tz).date()
    event_d = _extract_task_event_date(title, prompt, done_when, object_key, anchor)
    if kind == "ride_realtime":
        if event_d is not None and now_ts > _end_of_day(event_d + timedelta(days=1), tz):
            return f"{kind}:event_passed"
        if age_s >= 2 * 86400:
            return f"{kind}:stale"
        return None
    if kind == "pending_payment":
        if event_d is not None and now_ts > _end_of_day(event_d + timedelta(days=2), tz):
            return f"{kind}:event_passed"
        if age_s >= min(7, max(1, int(past_event_days))) * 86400:
            return f"{kind}:stale"
        return None
    if event_d is not None and now_ts > _end_of_day(event_d + timedelta(days=max(1, int(past_event_days))), tz):
        return f"{kind}:event_passed"
    if age_s >= max(1, int(max_age_days)) * 86400:
        return f"{kind}:stale"
    return None
