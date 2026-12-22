# 日历工具 calendar.use（dev-contract S5 / D3）：一个工具按 action 分派 search / create / update / delete / reminders_set / reminders_list / reminders_remove。
# source=caldav：进程内移植 seeds/connectors/caldav_calendar 的逻辑（[caldav_calendar] url/username/password_file，可选 calendar），只走 https、只访问配置主机、不跟跳转，加上写（PUT / DELETE，带 If-Match / If-None-Match）。
# source=android：经 outward.android 调手机节点命令 calendar.*（S3 实现），结果原样透传。
# 不审批：改的是用户自己的日历，不代表用户对外发送；带参会人的日程这里不会发邀请。
# 网络入口只有 _http（测试 monkeypatch 它，绝不连真服务器）；密码只在 _http 里读，不进结果、不进模型上下文。
from __future__ import annotations

import asyncio
import base64
import math
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import TYPE_CHECKING, Any
from xml.sax.saxutils import escape as xml_escape

import icalendar

from .. import outward
from ..outward import INT, STR, action_enum
from ...base import locale as i18n, safe_xml, toolfail
from ...base.tool_api import Tool
from .. import S, ToolRegistry

if TYPE_CHECKING:
    from ...app import App
    from ...base.tool_api import ToolContext

NAME = "calendar.use"
CID = "caldav_calendar"
KEYS = ["url", "username", "password_file"]
ACTIONS = ("search", "create", "update", "delete", "reminders_set", "reminders_list", "reminders_remove")
SOURCES = ("caldav", "android")
AUDIENCES = frozenset({"chat", "side", "worker"})
NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav"}
CAL_NS = "{urn:ietf:params:xml:ns:caldav}"
DESC_MAX = 500
MAX_DEFAULT = 50
TIMEOUT_S = 30
CONFLICT = "日程在别处被改过，先 search 再改"
INTS = {"type": "array", "items": INT}

DESCRIPTION = (
    "用户的日历：查日程、建 / 改 / 删日程、设提醒。action 选一个：search（from/to/query/max）、create（summary/start/end/location/description/reminders）、"
    "update（uid 或 href 或 event_id + 要改的字段）、delete、reminders_set（minutes：提前几分钟，可多个，整体替换）、reminders_list、reminders_remove。"
    "source：caldav（用户在「设置 > 服务」连的 CalDAV 日历，连了就默认用它）或 android（手机系统日历，经已配对的手机，Android 或 iPhone 都用这个值；device_id 可选）。"
    "时间写 ISO（2026-10-28T15:00 或 2026-10-28）；不带时区的按用户本地时间；只写日期 = 全天，全天的 end 是结束后一天（不含），省略即一天；"
    "定时日程省略 end 默认一小时。改 / 删 / 提醒前先 search 拿 uid（caldav）或 event_id（android）。"
    "这里建的日程不会给参会人发邀请；要通知别人用 message / mail。"
)


class _Fail(Exception):
    def __init__(self, out: dict):
        super().__init__(out.get("error", ""))
        self.out = out


# ---------- ICS 行操作：写入与改单个属性仍按行拼（改日程要原样保留服务器给的其余属性和 VTIMEZONE，
# 整份交给库重新序列化会改写别人的写法）；读取一律走下面的 parse_events（icalendar）。 ----------
def unfold(ics: str) -> list[str]:
    out: list[str] = []
    for ln in ics.replace("\r\n", "\n").split("\n"):
        if ln[:1] in (" ", "\t") and out:
            out[-1] += ln[1:]
        else:
            out.append(ln)
    return out


def ics_escape(v: str) -> str:
    return str(v).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")


def _split(ln: str) -> tuple[str, dict, str]:
    head, _, val = ln.partition(":")
    name, *ps = head.split(";")
    return name.upper(), dict(p.split("=", 1) for p in ps if "=" in p), val


# ---------- 读：一律交给 icalendar（反转义、折行、TRIGGER 时长由库按 RFC 5545 解析，读写对称） ----------
def _one(prop: Any) -> Any:
    """同名属性写了多次时库给 list：取第一个（和旧的逐行解析看到的第一个一致）。"""
    return prop[0] if isinstance(prop, list) else prop


def _raw(prop: Any) -> str:
    return prop.to_ical().decode("utf-8", "replace") if hasattr(prop, "to_ical") else str(prop)


def _time_of(prop: Any) -> tuple[str, bool]:
    """DTSTART / DTEND -> (iso, all_day)。带 Z 的按 UTC；带 TZID 的保留本地时间并附 [tzid]；纯日期为全天。"""
    prop = _one(prop)
    value = getattr(prop, "dt", None)
    if isinstance(value, datetime):
        tzid = prop.params.get("TZID")
        if tzid:
            return value.replace(tzinfo=None).isoformat() + f" [{tzid}]", False
        return value.isoformat(), False
    if isinstance(value, date):
        return value.isoformat(), True
    return _raw(prop), False


def _alarm_of(component: Any) -> dict | None:
    trigger = _one(component.get("TRIGGER"))
    if trigger is None:
        return None
    alarm: dict = {"trigger": _raw(trigger)}
    offset = getattr(trigger, "dt", None)
    related_end = str(trigger.params.get("RELATED", "START")).upper() == "END"
    if isinstance(offset, timedelta) and offset <= timedelta(0) and not related_end:
        # 向上取整到分钟：-PT30S 是「提前 30 秒」，截断成 0 就变成了准点提醒
        alarm["minutes"] = math.ceil(-offset.total_seconds() / 60)
    return alarm


def parse_events(ics: str) -> list[dict]:
    try:
        calendar = icalendar.Calendar.from_ical(ics)
    except ValueError:
        return []
    events: list[dict] = []
    for component in calendar.walk("VEVENT"):
        event: dict = {"alarms": [a for a in map(_alarm_of, component.walk("VALARM")) if a], "recurring": "RRULE" in component}
        for name in ("SUMMARY", "LOCATION", "DESCRIPTION", "UID", "STATUS"):
            if name in component:
                event[name.lower()] = str(_one(component[name]))
        if "DTSTART" in component:
            event["start"], event["all_day"] = _time_of(component["DTSTART"])
        if "DTEND" in component:
            event["end"], _ = _time_of(component["DTEND"])
        if "RECURRENCE-ID" in component:
            event["recurrence_id"] = _raw(_one(component["RECURRENCE-ID"]))
        if "description" in event:
            event["description"] = event["description"][:DESC_MAX]
        events.append(event)
    return events


def fold(line: str) -> str:
    """按 75 字节折行（RFC 5545 §3.1），不切断多字节字符。"""
    out, cur, size = [], "", 0
    for ch in line:
        n = len(ch.encode())
        if size + n > (75 if not out else 74):
            out.append(cur)
            cur, size = "", 0
        cur += ch
        size += n
    out.append(cur)
    return "\r\n ".join(out)


def serialize(lines: list[str]) -> str:
    return "".join(fold(ln) + "\r\n" for ln in lines if ln != "")


# ---------- 时间 ----------
def _parse_when(s: Any, tz: tzinfo) -> date | datetime:
    """ISO 日期 -> date（全天）；ISO 日期时间 -> 带时区 datetime（不带时区的按用户时区）。"""
    v = str(s or "").strip()
    if not v:
        raise _Fail({"error": "缺时间"})
    if len(v) == 10:
        try:
            return date.fromisoformat(v)
        except ValueError:
            pass
    try:
        dt = datetime.fromisoformat(v.replace(" ", "T", 1) if "T" not in v and " " in v else v)
    except ValueError:
        raise _Fail({"error": f"看不懂的时间：{v}（用 2026-10-28 或 2026-10-28T15:00）"}) from None
    return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt


def _is_date(x: date | datetime) -> bool:
    return isinstance(x, date) and not isinstance(x, datetime)


def _utc(x: date | datetime, tz: tzinfo) -> datetime:
    if _is_date(x):
        return datetime(x.year, x.month, x.day, tzinfo=tz).astimezone(timezone.utc)
    return x.astimezone(timezone.utc)


def _stamp(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _prop_time(name: str, x: date | datetime) -> str:
    return f"{name};VALUE=DATE:{x.strftime('%Y%m%d')}" if _is_date(x) else f"{name}:{_stamp(x)}"


def _ics_to_py(value: str, params: dict, tz: tzinfo) -> date | datetime | None:
    v = value.strip()
    if len(v) == 8 and v.isdigit():
        return date(int(v[:4]), int(v[4:6]), int(v[6:]))
    try:
        dt = datetime.strptime(v.rstrip("Z"), "%Y%m%dT%H%M%S")
    except ValueError:
        return None
    if v.endswith("Z"):
        return dt.replace(tzinfo=timezone.utc)
    zone = tz
    if params.get("TZID"):
        try:
            from zoneinfo import ZoneInfo

            zone = ZoneInfo(params["TZID"])
        except Exception:  # noqa: BLE001 — 自定义 TZID 认不出时按用户时区
            zone = tz
    return dt.replace(tzinfo=zone)


def _range(a: dict, tz: tzinfo) -> tuple[datetime, datetime, Any, Any]:
    """search 的时间窗：from 默认今天（用户时区）0 点，to 默认 from+7 天；to 只写日期时含当天。"""
    start = _parse_when(a.get("from"), tz) if a.get("from") else datetime.now(tz).date()
    s_utc = _utc(start, tz)
    if a.get("to"):
        end = _parse_when(a["to"], tz)
        e_utc = _utc(end + timedelta(days=1), tz) if _is_date(end) else _utc(end, tz)
    else:
        end = (start if _is_date(start) else start.astimezone(tz).date()) + timedelta(days=7)
        e_utc = _utc(end + timedelta(days=1), tz)
    if e_utc <= s_utc:
        raise _Fail({"error": "to 要晚于 from"})
    return s_utc, e_utc, start, end


def _iso(x: date | datetime) -> str:
    return x.isoformat()


def _minutes(v: Any) -> list[int]:
    items = v if isinstance(v, (list, tuple)) else ([] if v in (None, "") else [v])
    out: list[int] = []
    for x in items:
        try:
            m = int(x)
        except (TypeError, ValueError):
            raise _Fail({"error": f"提醒分钟数要是整数：{x}"}) from None
        if m < 0 or m > 40320:
            raise _Fail({"error": "提醒要在日程前 0 到 40320 分钟（4 周）内"})
        if m not in out:
            out.append(m)
    return out


# ---------- 配置与 HTTP ----------
def _caldav_ready(app: "App") -> bool:
    return CID not in app.connectors.disconnected_ids() and app.connectors.configured(CID, KEYS)


def _conn_fail(app: "App | None", kind: toolfail.Kind, detail: str, status: str = "", subject: str = "") -> _Fail:
    """连接配置这一类失败的结构（R4）：这里每次都真的查过 connectors（disconnected_ids / configured / 配置项 / 密码文件），
    所以只有这里能说「还没设置好」；kind 也照实给（连不上是 unavailable、账号被拒是 not_configured），不再各写一句散文。
    status 是这一层原有的词（not_configured / disconnected / reauth_required / unreachable / error）：留着给老调用点与设置页读，
    和 fail.kind 并存，两处不许各判一次成败。app 为 None 的是网络那一层（_http 跑在线程里、拿不到 app）。"""
    name = subject or (app.connectors.display_name(CID) if app is not None else "日历服务")
    out = toolfail.result(toolfail.make(kind, tool=NAME, subject=name, detail=detail))
    return _Fail({**out, "status": status} if status else out)


def _cfg(app: "App") -> dict:
    if CID in app.connectors.disconnected_ids():
        raise _conn_fail(app, toolfail.Kind.NOT_CONFIGURED,
                         f"用户在设置里断开了「{app.connectors.display_name(CID)}」，不要使用，也不要换别的办法绕过", status="disconnected")
    if not app.connectors.configured(CID, KEYS):
        raise _conn_fail(app, toolfail.Kind.NOT_CONFIGURED, "还没设置好；告诉用户在「设置 > 服务」里连接", status="not_configured")
    cfg = app.connectors.config().get(CID) or {}
    if urllib.parse.urlsplit(str(cfg.get("url"))).scheme != "https":
        raise _conn_fail(app, toolfail.Kind.NOT_CONFIGURED, "日历地址要是 https；告诉用户在「设置 > 服务」里改", status="error")
    return cfg


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kw):  # 返回 None：3xx 以 HTTPError 交回，由调用方报错
        return None


def _http(cfg: dict, method: str, url: str, body: str, headers: dict) -> tuple[int, dict, bytes]:
    """唯一的网络入口（同步，跑在线程里）。返回 (状态码, 小写键的响应头, 响应体)；HTTP 错误码也照常返回，连不上抛 OSError。"""
    pw = Path(str(cfg["password_file"])).expanduser()
    try:
        password = pw.read_text(encoding="utf-8").strip()
    except OSError:
        raise _conn_fail(None, toolfail.Kind.NOT_CONFIGURED, "还没设置好；告诉用户在「设置 > 服务」里连接", status="not_configured") from None
    token = base64.b64encode(f"{cfg['username']}:{password}".encode()).decode()
    req = urllib.request.Request(url, data=body.encode() if body else None, method=method,
                                 headers={"Authorization": f"Basic {token}", **headers})
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=TIMEOUT_S) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read(safe_xml.MAX_XML_BYTES + 1)
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, e.read() if e.fp else b""


async def _req(cfg: dict, method: str, url: str, body: str = "", headers: dict | None = None) -> tuple[int, dict, bytes]:
    base = urllib.parse.urlsplit(str(cfg["url"]))
    target = urllib.parse.urlsplit(url)
    if target.scheme != "https" or target.hostname != base.hostname:
        raise _conn_fail(None, toolfail.Kind.DENIED, "只允许访问配置里的 https 主机", status="error")
    try:
        code, hdrs, data = await asyncio.to_thread(_http, cfg, method, url, body, dict(headers or {}))
    except _Fail:
        raise
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise _conn_fail(None, toolfail.Kind.UNAVAILABLE, f"日历服务器连不上：{type(e).__name__}: {getattr(e, 'reason', e)}", status="unreachable") from None
    if code in (401, 403):
        raise _conn_fail(None, toolfail.Kind.NOT_CONFIGURED, f"HTTP {code}：日历账号或密码被拒绝；告诉用户在「设置 > 服务」里重新连接", status="reauth_required")
    if 300 <= code < 400:
        raise _conn_fail(None, toolfail.Kind.FAILED, "日历服务器要求跳转，已拒绝；告诉用户核对服务里的地址", status="error")
    return code, hdrs, data


def _fail_http(code: int) -> _Fail:
    return _conn_fail(None, toolfail.Kind.FAILED, f"日历服务器返回 HTTP {code}", status="error")


def _cal_url(cfg: dict, cal: Any) -> str:
    u = urllib.parse.urljoin(str(cfg["url"]), str(cal or cfg.get("calendar") or cfg["url"]))
    return u if u.endswith("/") else u + "/"


def _abs(cfg: dict, href: str) -> str:
    return urllib.parse.urljoin(str(cfg["url"]), href)


QUERY = """<?xml version="1.0" encoding="utf-8"?><c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
<d:prop><d:getetag/><c:calendar-data/></d:prop><c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">
{inner}</c:comp-filter></c:comp-filter></c:filter></c:calendar-query>"""


async def _report(cfg: dict, cal: str, inner: str) -> list[tuple[str, str, str]]:
    """calendar-query -> [(绝对 href, etag, ics)]"""
    code, _, data = await _req(cfg, "REPORT", cal, QUERY.format(inner=inner),
                               {"Depth": "1", "Content-Type": "application/xml; charset=utf-8"})
    if code == 404:
        raise _Fail({"status": "not_found", "error": "没有这个日历（calendar 写错了？）"})
    if code >= 400:
        raise _fail_http(code)
    try:
        tree = safe_xml.fromstring(data)
    except ET.ParseError:
        raise _Fail({"status": "error", "error": "日历服务器的回应看不懂"}) from None
    out = []
    for resp in tree.findall("d:response", NS):
        node = resp.find(f".//{CAL_NS}calendar-data")
        if node is None or not (node.text or "").strip():
            continue
        out.append((_abs(cfg, resp.findtext("d:href", default="", namespaces=NS)),
                    (resp.findtext(".//d:getetag", default="", namespaces=NS) or "").strip(), node.text or ""))
    return out


def _public(e: dict, href: str, etag: str) -> dict:
    return {"uid": e.get("uid", ""), "href": href, "etag": etag or None, "summary": e.get("summary", ""), "start": e.get("start"),
            "end": e.get("end"), "all_day": bool(e.get("all_day")), "location": e.get("location", ""),
            "description": e.get("description", ""), "recurring": bool(e.get("recurring")),
            "alarms": [{k: al[k] for k in ("trigger", "minutes") if k in al} for al in e.get("alarms", [])]}


async def _locate(cfg: dict, a: dict) -> tuple[str, str, str]:
    """uid / href -> (href, etag, ics)。只给 uid 时先按 UID 查，查不到再试 <calendar>/<uid>.ics。"""
    href, uid = str(a.get("href") or "").strip(), str(a.get("uid") or a.get("event_id") or "").strip()
    if not href and not uid:
        raise _Fail({"error": "要给 uid 或 href（先 search）"})
    cal = _cal_url(cfg, a.get("calendar"))
    if not href:
        inner = (f'<c:prop-filter name="UID"><c:text-match collation="i;octet">{xml_escape(uid)}</c:text-match></c:prop-filter>')
        try:
            hits = await _report(cfg, cal, inner)
        except _Fail as e:
            if e.out.get("status") in ("reauth_required", "unreachable"):
                raise
            hits = []
        hit = next((h for h in hits if any(ev.get("uid") == uid for ev in parse_events(h[2]))), None)
        if hit:
            return hit
        href = cal + urllib.parse.quote(uid, safe="@.-_") + ".ics"
    else:
        href = _abs(cfg, href)
    code, hdrs, data = await _req(cfg, "GET", href)
    if code == 404 or code == 410:
        raise _Fail({"status": "not_found", "error": "没有这个日程（先 search）"})
    if code >= 400:
        raise _fail_http(code)
    return href, (hdrs.get("etag") or "").strip(), data.decode("utf-8", "replace")


def _master(lines: list[str]) -> tuple[int, int]:
    """主 VEVENT（无 RECURRENCE-ID）的 BEGIN / END 下标"""
    spans, b = [], None
    for i, ln in enumerate(lines):
        if ln == "BEGIN:VEVENT":
            b = i
        elif ln == "END:VEVENT" and b is not None:
            spans.append((b, i))
            b = None
    if not spans:
        raise _Fail({"status": "error", "error": "这个日历对象里没有日程"})
    for s, e in spans:
        if not any(_split(ln)[0] == "RECURRENCE-ID" for ln in _own(lines, s, e)):
            return s, e
    return spans[0]


def _own(lines: list[str], b: int, e: int) -> list[str]:
    """VEVENT 自己的属性行（跳过 VALARM 等子组件）"""
    out, depth = [], 0
    for ln in lines[b + 1:e]:
        if ln.startswith("BEGIN:"):
            depth += 1
        elif ln.startswith("END:"):
            depth -= 1
        elif depth == 0:
            out.append(ln)
    return out


def _patch(lines: list[str], props: dict[str, str | None], alarms: list[str] | None = None) -> list[str]:
    """改主 VEVENT：props 名 -> 新整行（None = 删掉）；alarms 不为 None 时整体替换 VALARM。"""
    b, e = _master(lines)
    body, depth, sub, skip = [], 0, [], False
    for ln in lines[b + 1:e]:
        if ln.startswith("BEGIN:"):
            depth += 1
            if depth == 1:
                skip = alarms is not None and ln == "BEGIN:VALARM"
                sub = [ln]
                continue
        if depth >= 1:
            sub.append(ln)
            if ln.startswith("END:"):
                depth -= 1
                if depth == 0:
                    if not skip:
                        body.append(sub)
                    sub = []
            continue
        if ":" in ln and _split(ln)[0] in props:
            continue
        body.append(ln)
    flat = [x for x in body if isinstance(x, str)]
    subs = [ln for x in body if isinstance(x, list) for ln in x]
    flat += [v for v in props.values() if v]
    return lines[:b + 1] + flat + subs + (alarms or []) + lines[e:]


def _alarm_lines(minutes: list[int], summary: str) -> list[str]:
    out = []
    for m in minutes:
        out += ["BEGIN:VALARM", "ACTION:DISPLAY", f"TRIGGER:-PT{m}M", f"DESCRIPTION:{ics_escape(summary or '日程提醒')}", "END:VALARM"]
    return out


async def _put(cfg: dict, href: str, lines: list[str], etag: str) -> tuple[int, dict]:
    hdrs = {"Content-Type": "text/calendar; charset=utf-8"}
    if etag:
        hdrs["If-Match"] = etag
    code, h, _ = await _req(cfg, "PUT", href, serialize(lines), hdrs)
    if code == 412:
        raise _Fail({"status": "conflict", "error": CONFLICT})
    if code == 404:
        raise _Fail({"status": "not_found", "error": "没有这个日程（先 search）"})
    if code >= 400:
        raise _fail_http(code)
    return code, h


def _now_stamp() -> str:
    return _stamp(datetime.now(timezone.utc))


def _bump(lines: list[str]) -> dict[str, str | None]:
    b, e = _master(lines)
    seq = 0
    for ln in _own(lines, b, e):
        name, _, val = _split(ln)
        if name == "SEQUENCE":
            try:
                seq = int(val.strip())
            except ValueError:
                seq = 0
    t = _now_stamp()
    return {"DTSTAMP": f"DTSTAMP:{t}", "LAST-MODIFIED": f"LAST-MODIFIED:{t}", "SEQUENCE": f"SEQUENCE:{seq + 1}"}


def _event_of(lines: list[str], href: str, etag: str) -> dict:
    evs = parse_events("\n".join(lines))
    b, _ = _master(lines)
    idx = sum(1 for ln in lines[:b] if ln == "BEGIN:VEVENT")
    return _public(evs[idx] if idx < len(evs) else (evs[0] if evs else {}), href, etag)


# ---------- caldav 各 action ----------
async def _c_search(app: "App", cfg: dict, a: dict) -> dict:
    tz = _tz(app)
    s_utc, e_utc, start, end = _range(a, tz)
    cal = _cal_url(cfg, a.get("calendar"))
    hits = await _report(cfg, cal, f'<c:time-range start="{_stamp(s_utc)}" end="{_stamp(e_utc)}"/>')
    q = str(a.get("query") or "").strip().lower()
    rows = []
    for href, etag, ics in hits:
        for ev in parse_events(ics):
            if q and not any(q in str(ev.get(k, "")).lower() for k in ("summary", "location", "description")):
                continue
            rows.append(_public(ev, href, etag))
    rows.sort(key=lambda r: str(r.get("start") or ""))
    try:
        mx = max(1, min(int(a.get("max") or MAX_DEFAULT), 500))
    except (TypeError, ValueError):
        mx = MAX_DEFAULT
    return {"status": "ok", "from": _iso(start), "to": _iso(end), "count": min(len(rows), mx), "total": len(rows), "events": rows[:mx]}


def _times(a: dict, tz: tzinfo, need: bool = True) -> tuple[date | datetime | None, date | datetime | None]:
    start = _parse_when(a.get("start"), tz) if a.get("start") else None
    if need and start is None:
        raise _Fail({"error": "要给 start"})
    end = _parse_when(a.get("end"), tz) if a.get("end") else None
    if start is not None and end is not None:  # 全天配定时：end 跟着 start 的类型走
        if _is_date(start) and not _is_date(end):
            end = end.astimezone(tz).date()
        elif not _is_date(start) and _is_date(end):
            end = datetime(end.year, end.month, end.day, tzinfo=tz)
    return start, end


def _default_end(start: date | datetime, end: date | datetime | None) -> date | datetime:
    if end is not None and end > start:
        return end
    return start + (timedelta(days=1) if _is_date(start) else timedelta(hours=1))


async def _c_create(app: "App", cfg: dict, a: dict) -> dict:
    summary = str(a.get("summary") or a.get("title") or "").strip()
    if not summary:
        raise _Fail({"error": "要给 summary（日程标题）"})
    tz = _tz(app)
    start, end = _times(a, tz)
    end = _default_end(start, end)
    uid = f"{uuid.uuid4()}@familiar"
    t = _now_stamp()
    ev = ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{t}", f"CREATED:{t}", f"LAST-MODIFIED:{t}", "SEQUENCE:0",
          _prop_time("DTSTART", start), _prop_time("DTEND", end), f"SUMMARY:{ics_escape(summary)}"]
    if a.get("location"):
        ev.append(f"LOCATION:{ics_escape(a['location'])}")
    if a.get("description"):
        ev.append(f"DESCRIPTION:{ics_escape(a['description'])}")
    ev += _alarm_lines(_minutes(a.get("reminders")), summary)
    ev.append("END:VEVENT")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Familiar//calendar.use//ZH", "CALSCALE:GREGORIAN", *ev, "END:VCALENDAR"]
    href = _cal_url(cfg, a.get("calendar")) + urllib.parse.quote(uid, safe="@.-_") + ".ics"
    code, h, _ = await _req(cfg, "PUT", href, serialize(lines), {"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"})
    if code == 412:
        raise _Fail({"status": "conflict", "error": "同名日程已存在，再试一次"})
    if code == 404 or code == 409:
        raise _Fail({"status": "not_found", "error": "没有这个日历（calendar 写错了？）"})
    if code >= 400:
        raise _fail_http(code)
    return {"status": "created", "uid": uid, "href": href, "etag": (h.get("etag") or "").strip() or None,
            "summary": summary, "start": _iso(start), "end": _iso(end), "all_day": _is_date(start)}


def _refuse_recurring(app: "App", ics: str, key: str) -> None:
    """循环日程（有 RRULE / RDATE，或带改过某一次的 RECURRENCE-ID）的改和删，对服务器来说都是整个系列：不替他动，请他去日历里自己选「只改这一次 / 整个系列」。"""
    lines, b = unfold(ics), None
    spans = []
    for i, ln in enumerate(lines):  # 只看 VEVENT 自己的属性：VTIMEZONE 里的夏令时规则也有 RRULE，不算
        if ln == "BEGIN:VEVENT":
            b = i
        elif ln == "END:VEVENT" and b is not None:
            spans.append((b, i))
            b = None
    if any(_split(ln)[0] in ("RRULE", "RDATE", "RECURRENCE-ID") for s, e in spans for ln in _own(lines, s, e)):
        raise _Fail({"status": "recurring", "error": i18n.t(key, i18n.effective(app))})


async def _c_update(app: "App", cfg: dict, a: dict) -> dict:
    href, etag, ics = await _locate(cfg, a)
    _refuse_recurring(app, ics, "calendar.recurring_update")
    if a.get("etag"):
        etag = str(a["etag"])
    lines = unfold(ics)
    tz = _tz(app)
    props: dict[str, str | None] = {}
    title = a.get("summary") if a.get("summary") not in (None, "") else a.get("title")
    if title not in (None, ""):
        props["SUMMARY"] = f"SUMMARY:{ics_escape(title)}"
    for k in ("location", "description"):
        if a.get(k) is not None:
            props[k.upper()] = f"{k.upper()}:{ics_escape(a[k])}" if a[k] != "" else None
    start, end = _times(a, tz, need=False)
    if start is not None or end is not None:
        b, e = _master(lines)
        old: dict[str, date | datetime | None] = {}
        for ln in _own(lines, b, e):
            name, params, val = _split(ln)
            if name in ("DTSTART", "DTEND"):
                old[name] = _ics_to_py(val, params, tz)
        os_, oe = old.get("DTSTART"), old.get("DTEND")
        if start is None:
            start = os_
            if start is None:
                raise _Fail({"error": "原日程没有开始时间，要同时给 start"})
            if end is not None and _is_date(start) != _is_date(end):
                raise _Fail({"error": "全天和定时不能混用：同时给 start 和 end"})
        if end is None:
            if os_ is not None and oe is not None and _is_date(os_) == _is_date(start) and oe > os_:
                end = start + (oe - os_)  # 只改开始：保持原时长
            else:
                end = _default_end(start, None)
        if end <= start:
            raise _Fail({"error": "end 要晚于 start"})
        props["DTSTART"] = _prop_time("DTSTART", start)
        props["DTEND"] = _prop_time("DTEND", end)
        props["DURATION"] = None
    if not props:
        raise _Fail({"error": "没有要改的字段（summary / start / end / location / description）"})
    props.update(_bump(lines))
    lines = _patch(lines, props)
    _, h = await _put(cfg, href, lines, etag)
    new_etag = (h.get("etag") or "").strip()
    return {"status": "updated", "event": _event_of(lines, href, new_etag)}


async def _c_delete(app: "App", cfg: dict, a: dict) -> dict:
    href, etag, ics = await _locate(cfg, a)
    _refuse_recurring(app, ics, "calendar.recurring_delete")
    if a.get("etag"):
        etag = str(a["etag"])
    code, _, _ = await _req(cfg, "DELETE", href, "", {"If-Match": etag} if etag else {})
    if code in (404, 410):
        raise _Fail({"status": "not_found", "error": "没有这个日程（可能已经删了）"})
    if code == 412:
        raise _Fail({"status": "conflict", "error": CONFLICT})
    if code >= 400:
        raise _fail_http(code)
    return {"status": "deleted", "href": href}


async def _c_reminders(app: "App", cfg: dict, a: dict, mode: str) -> dict:
    href, etag, ics = await _locate(cfg, a)
    lines = unfold(ics)
    cur = _event_of(lines, href, etag)
    if mode == "list":
        return {"status": "ok", "uid": cur["uid"], "href": href, "summary": cur["summary"], "alarms": cur["alarms"]}
    if a.get("etag"):
        etag = str(a["etag"])
    if mode == "set":
        mins = _minutes(a.get("minutes") if a.get("minutes") not in (None, "", []) else a.get("reminders"))
        if not mins:
            raise _Fail({"error": "要给 minutes（提前几分钟，可多个）"})
        keep = mins
    else:
        drop = _minutes(a.get("minutes"))
        keep = [al["minutes"] for al in cur["alarms"] if "minutes" in al and al["minutes"] not in drop] if drop else []
        if drop and any("minutes" not in al for al in cur["alarms"]):
            raise _Fail({"error": "这个日程有看不懂的提醒，只能全部删掉（不给 minutes）"})
    lines = _patch(lines, _bump(lines), alarms=_alarm_lines(keep, cur["summary"]))
    _, h = await _put(cfg, href, lines, etag)
    ev = _event_of(lines, href, (h.get("etag") or "").strip())
    return {"status": "reminders_set" if mode == "set" else "reminders_removed", "uid": ev["uid"], "href": href, "etag": ev["etag"], "alarms": ev["alarms"]}


async def _caldav(app: "App", a: dict, action: str) -> dict:
    cfg = _cfg(app)
    if action == "search":
        return await _c_search(app, cfg, a)
    if action == "create":
        return await _c_create(app, cfg, a)
    if action == "update":
        return await _c_update(app, cfg, a)
    if action == "delete":
        return await _c_delete(app, cfg, a)
    return await _c_reminders(app, cfg, a, {"reminders_set": "set", "reminders_list": "list", "reminders_remove": "remove"}[action])


# ---------- android ----------
def _wire_time(x: date | datetime | None, tz: tzinfo) -> str | None:
    """发给手机的时间：全天写日期，定时写带用户时区偏移的 ISO"""
    if x is None:
        return None
    return x.isoformat() if _is_date(x) else x.astimezone(tz).isoformat(timespec="seconds")


def _android_params(app: "App", a: dict, action: str) -> tuple[str, dict]:
    tz = _tz(app)
    eid = str(a.get("event_id") or a.get("uid") or "").strip()
    if action != "search" and action != "create" and not eid:
        raise _Fail({"error": "要给 event_id（先 search）"})
    title = a.get("summary") if a.get("summary") not in (None, "") else a.get("title")
    if action == "search":
        s_utc, e_utc, _, _ = _range(a, tz)
        try:
            mx = max(1, min(int(a.get("max") or MAX_DEFAULT), 500))
        except (TypeError, ValueError):
            mx = MAX_DEFAULT
        return "calendar.search", {"start": s_utc.astimezone(tz).isoformat(timespec="seconds"),
                                   "end": e_utc.astimezone(tz).isoformat(timespec="seconds"), "query": a.get("query") or None, "max": mx}
    if action == "create":
        if not str(title or "").strip():
            raise _Fail({"error": "要给 summary（日程标题）"})
        start, end = _times(a, tz)
        end = _default_end(start, end)
        return "calendar.events.create", {"title": str(title).strip(), "start": _wire_time(start, tz), "end": _wire_time(end, tz),
                                          "all_day": _is_date(start), "location": a.get("location"), "description": a.get("description"),
                                          "calendar_id": a.get("calendar"), "reminders": _minutes(a.get("reminders")) or None}
    if action == "update":
        start, end = _times(a, tz, need=False)
        p = {"event_id": eid, "title": title or None, "start": _wire_time(start, tz), "end": _wire_time(end, tz),
             "location": a.get("location"), "description": a.get("description")}
        if start is not None:
            p["all_day"] = _is_date(start)
        if all(v is None for k, v in p.items() if k != "event_id"):
            raise _Fail({"error": "没有要改的字段（summary / start / end / location / description）"})
        return "calendar.events.update", p
    if action == "delete":
        return "calendar.events.delete", {"event_id": eid}
    if action == "reminders_set":
        mins = _minutes(a.get("minutes") if a.get("minutes") not in (None, "", []) else a.get("reminders"))
        if not mins:
            raise _Fail({"error": "要给 minutes（提前几分钟，可多个）"})
        return "calendar.reminders.set", {"event_id": eid, "minutes": mins}
    if action == "reminders_list":
        return "calendar.reminders.list", {"event_id": eid}
    return "calendar.reminders.remove", {"event_id": eid, "minutes": _minutes(a.get("minutes")) or None}


# ---------- 入口 ----------
def _tz(app: "App") -> tzinfo:
    from ...guard.safety import user_tz

    return user_tz(app)


async def _handle(app: "App", ctx: "ToolContext", a: dict) -> dict:
    action = str(a.get("action") or "")
    if action not in ACTIONS:
        return {"error": f"action 要是 {' / '.join(ACTIONS)} 之一"}
    source = str(a.get("source") or "") or ("caldav" if _caldav_ready(app) else "android")
    if source not in SOURCES:
        return {"error": "source 要是 caldav 或 android"}
    try:
        if source == "caldav":
            return {"source": source, **await _caldav(app, a, action)}
        command, params = _android_params(app, a, action)
    except _Fail as e:
        return {"source": source, **e.out}
    res = await outward.android(app, a.get("device_id") or None, command, params)
    return {"source": source, **res}


PARAMS = S({
    "action": action_enum(ACTIONS),
    "source": {"type": "string", "enum": list(SOURCES), "description": "caldav（设置里连的 CalDAV 日历，连了就默认）或 android（手机系统日历，Android 和 iPhone 都是这个值）"},
    "device_id": {**STR, "description": "android：哪台手机（device.list 里的 node_id），不给用最近活跃的在线那台"},
    "from": {**STR, "description": "search：开始，日期或 ISO 时间，默认今天"},
    "to": {**STR, "description": "search：结束，只写日期含当天，默认 from 后 7 天"},
    "query": {**STR, "description": "search：标题 / 地点 / 备注里包含的文字"},
    "max": {**INT, "description": "search：最多几条，默认 50"},
    "calendar": {**STR, "description": "caldav：日历 href，默认连接器里的日历；android：create 用的 calendar_id"},
    "uid": {**STR, "description": "caldav：日程 uid（search 结果里的）；android 当 event_id 用"},
    "href": {**STR, "description": "caldav：日程 href（search 结果里的），和 uid 二选一"},
    "event_id": {**STR, "description": "android：日程 id（search 结果里的）"},
    "summary": {**STR, "description": "create / update：标题"},
    "start": {**STR, "description": "create / update：开始，ISO；只写日期 = 全天；不带时区按用户本地时间"},
    "end": {**STR, "description": "create / update：结束；全天的写结束后一天；省略时定时一小时、全天一天"},
    "location": STR,
    "description": {**STR, "description": "create / update：备注"},
    "reminders": {**INTS, "description": "create：提前几分钟提醒，可多个"},
    "minutes": {**INTS, "description": "reminders_set：提前几分钟（整体替换）；reminders_remove：只删这些，不给全删"},
}, ["action"])


WRITES = frozenset({"create", "update", "delete", "reminders_set", "reminders_remove"})


def _approval(app: "App", a: dict) -> str:
    """B10 C22：新装默认模型改 CalDAV 日历（写入外部账号）先出卡；读（search / reminders_list）不问。
    手机系统日历（source=android）的写在手机上走「日历」三档，这里不重复问；旧配置 calendar_write_ask=false 不变。"""
    if not getattr(app.cfg, "calendar_write_ask", False) or str(a.get("action") or "") not in WRITES:
        return "never"
    source = str(a.get("source") or "") or ("caldav" if _caldav_ready(app) else "android")
    return "ask" if source == "caldav" else "never"


def register(reg: ToolRegistry) -> None:
    reg.register(Tool(NAME, DESCRIPTION, PARAMS, _handle, approval="never", approval_fn=_approval, scope_fields=("action",), audiences=AUDIENCES))


__all__ = ["NAME", "register", "parse_events", "unfold", "fold", "serialize"]
