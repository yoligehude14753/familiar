# calendar.use：caldav 走假 CalDAV 仓库（monkeypatch _http，不连网），android 走假节点。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import re
import urllib.parse
from xml.sax.saxutils import escape

import pytest

from pam.tools import calendar as ct
from pam.base.tool_api import ToolContext

BASE = "https://dav.example.com/cal/"


class FakeDav:
    """按 href（路径）存 (etag, ics)；记下每次请求"""

    def __init__(self):
        self.store: dict[str, tuple[str, str]] = {}
        self.calls: list[tuple[str, str, dict]] = []
        self.n = 0

    def etag(self):
        self.n += 1
        return f'"e{self.n}"'

    def __call__(self, cfg, method, url, body, headers):
        path = urllib.parse.urlsplit(url).path
        self.calls.append((method, path, dict(headers)))
        assert "password" not in str(headers).lower()
        if method == "REPORT":
            m = re.search(r"<c:text-match[^>]*>([^<]*)</c:text-match>", body)
            rows = [(h, e, ics) for h, (e, ics) in self.store.items() if h.startswith(path)]
            if m:
                rows = [r for r in rows if f"UID:{m.group(1)}" in r[2].replace("\r\n ", "")]
            xml = "".join(f"<d:response><d:href>{h}</d:href><d:propstat><d:prop><d:getetag>{escape(e)}</d:getetag>"
                          f"<c:calendar-data>{escape(ics)}</c:calendar-data></d:prop></d:propstat></d:response>" for h, e, ics in rows)
            return 207, {}, f'<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">{xml}</d:multistatus>'.encode()
        if method == "GET":
            if path not in self.store:
                return 404, {}, b""
            e, ics = self.store[path]
            return 200, {"etag": e}, ics.encode()
        if method == "PUT":
            have = self.store.get(path)
            if headers.get("If-None-Match") == "*" and have:
                return 412, {}, b""
            if "If-Match" in headers and (not have or have[0] != headers["If-Match"]):
                return 412, {}, b""
            e = self.etag()
            self.store[path] = (e, body)
            return 201 if not have else 204, {"etag": e}, b""
        if method == "DELETE":
            have = self.store.get(path)
            if not have:
                return 404, {}, b""
            if "If-Match" in headers and have[0] != headers["If-Match"]:
                return 412, {}, b""
            del self.store[path]
            return 204, {}, b""
        return 405, {}, b""


@pytest.fixture(autouse=True)
def accounts_on(app):
    app.modules.set("accounts", True)  # calendar. 归 accounts 模块（默认关）


@pytest.fixture
def dav(app, tmp_path, monkeypatch):
    pw = tmp_path / "cal.pw"
    pw.write_text("secret-pw")
    app.connectors.config_path.write_text(
        f'[caldav_calendar]\nurl = "{BASE}"\nusername = "alice@example.com"\npassword_file = "{pw}"\n')
    fake = FakeDav()
    monkeypatch.setattr(ct, "_http", fake)
    if app.tools.get(ct.NAME) is None:
        ct.register(app.tools)
    return fake


async def call(app, **a):
    if app.tools.get(ct.NAME) is None:
        ct.register(app.tools)
    return await app.tools.get(ct.NAME).handler(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), a)


async def test_registered_shape(app):
    ct.register(app.tools) if app.tools.get(ct.NAME) is None else None
    t = app.tools.get(ct.NAME)
    assert t.approval == "never" and t.approval_fn is ct._approval  # 默认不问；新装 calendar_write_ask 时 CalDAV 写入先问（test_permission_defaults）
    assert t.audiences == frozenset({"chat", "side", "worker"})
    assert t.parameters["properties"]["action"]["enum"] == list(ct.ACTIONS)


async def test_create_search_update_delete(app, dav):
    r = await call(app, action="create", summary="牙医, 复诊; 带病历", start="2030-05-02T15:00:00+08:00", end="2030-05-02T16:00:00+08:00",
                   location="市一院", description="第一行\n第二行" + "长" * 80, reminders=[30, 10])
    assert r["source"] == "caldav" and r["status"] == "created" and r["uid"].endswith("@familiar")
    href = urllib.parse.urlsplit(r["href"]).path
    etag0, ics = dav.store[href]
    put = next(c for c in dav.calls if c[0] == "PUT")
    assert put[2].get("If-None-Match") == "*"
    assert "DTSTART:20300502T070000Z" in ics and "SUMMARY:牙医\\, 复诊\\; 带病历" in ics
    assert all(len(ln.encode()) <= 75 for ln in ics.split("\r\n"))  # 折行

    s = await call(app, action="search", **{"from": "2030-05-01", "to": "2030-05-03"}, query="牙医")
    assert s["count"] == 1
    ev = s["events"][0]
    assert ev["uid"] == r["uid"] and ev["etag"] == etag0 and ev["start"].startswith("2030-05-02T07:00:00")
    assert ev["description"].startswith("第一行\n第二行") and ev["location"] == "市一院" and ev["recurring"] is False
    assert sorted(a["minutes"] for a in ev["alarms"]) == [10, 30] and ev["alarms"][0]["trigger"].startswith("-PT")
    assert (await call(app, action="search", **{"from": "2030-05-01"}, query="不存在"))["count"] == 0

    u = await call(app, action="update", uid=r["uid"], summary="牙医（改期）")
    assert u["status"] == "updated" and u["event"]["summary"] == "牙医（改期）"
    assert dav.store[href][0] != etag0 and u["event"]["etag"] == dav.store[href][0]
    assert u["event"]["start"].startswith("2030-05-02T07:00:00") and len(u["event"]["alarms"]) == 2  # 其他字段和提醒原样保留
    rep = [c for c in dav.calls if c[0] == "REPORT"][-1]
    assert rep[1] == "/cal/"
    put = [c for c in dav.calls if c[0] == "PUT"][-1]
    assert put[2]["If-Match"] == etag0

    u2 = await call(app, action="update", href=r["href"], start="2030-05-03T09:00")  # 不带时区 = 用户时区；保持原时长
    assert u2["status"] == "updated"
    ics2 = dav.store[href][1]
    assert "SEQUENCE:2" in ics2 and ics2.count("DTSTART") == 1

    d = await call(app, action="delete", uid=r["uid"])
    assert d["status"] == "deleted" and href not in dav.store
    assert [c for c in dav.calls if c[0] == "DELETE"][-1][2]["If-Match"]
    nf = await call(app, action="delete", uid=r["uid"])
    assert nf["status"] == "not_found"


async def test_update_conflict_412(app, dav):
    r = await call(app, action="create", summary="会", start="2030-06-01T10:00:00Z")
    old = r["etag"]
    href = urllib.parse.urlsplit(r["href"]).path
    e, ics = dav.store[href]
    dav.store[href] = ('"other"', ics)  # 别处改过
    out = await call(app, action="update", href=r["href"], etag=old, summary="新")
    assert out["status"] == "conflict" and out["error"] == "日程在别处被改过，先 search 再改"


async def test_all_day(app, dav):
    r = await call(app, action="create", summary="出差", start="2030-07-01", end="2030-07-03")
    assert r["all_day"] is True
    ics = dav.store[urllib.parse.urlsplit(r["href"]).path][1]
    assert "DTSTART;VALUE=DATE:20300701" in ics and "DTEND;VALUE=DATE:20300703" in ics
    one = await call(app, action="create", summary="生日", start="2030-07-05")
    assert one["end"] == "2030-07-06"
    s = await call(app, action="search", **{"from": "2030-07-01", "to": "2030-07-07"})
    evs = {e["summary"]: e for e in s["events"]}
    assert evs["出差"]["all_day"] is True and evs["出差"]["start"] == "2030-07-01"


async def test_reminders(app, dav):
    r = await call(app, action="create", summary="交报告", start="2030-08-01T09:00:00Z")
    assert (await call(app, action="reminders_list", uid=r["uid"]))["alarms"] == []
    s = await call(app, action="reminders_set", uid=r["uid"], minutes=[15, 60])
    assert s["status"] == "reminders_set" and sorted(a["minutes"] for a in s["alarms"]) == [15, 60]
    s = await call(app, action="reminders_set", uid=r["uid"], minutes=5)  # 整体替换
    assert [a["minutes"] for a in s["alarms"]] == [5]
    ics = dav.store[urllib.parse.urlsplit(r["href"]).path][1]
    assert ics.count("BEGIN:VALARM") == 1 and "TRIGGER:-PT5M" in ics and "DESCRIPTION:交报告" in ics
    await call(app, action="reminders_set", uid=r["uid"], minutes=[5, 30])
    rm = await call(app, action="reminders_remove", uid=r["uid"], minutes=[5])
    assert [a["minutes"] for a in rm["alarms"]] == [30]
    rm = await call(app, action="reminders_remove", uid=r["uid"])
    assert rm["alarms"] == [] and "VALARM" not in dav.store[urllib.parse.urlsplit(r["href"]).path][1]
    assert (await call(app, action="reminders_list", href=r["href"]))["alarms"] == []


async def test_uid_fallback_href(app, dav, monkeypatch):
    ics = "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:abc\r\nDTSTART;TZID=Asia/Shanghai:20300901T100000\r\nRRULE:FREQ=WEEKLY\r\nSUMMARY:周会\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    dav.store["/cal/abc.ics"] = ('"x1"', ics)
    orig = dav.__call__

    def no_uid_filter(cfg, method, url, body, headers):  # 服务器不支持 UID 过滤：REPORT 空
        if method == "REPORT" and "text-match" in body:
            return 207, {}, b'<d:multistatus xmlns:d="DAV:"/>'
        return orig(cfg, method, url, body, headers)

    monkeypatch.setattr(ct, "_http", no_uid_filter)
    out = await call(app, action="reminders_list", uid="abc")
    assert out["href"] == BASE + "abc.ics" and out["summary"] == "周会"
    s = await call(app, action="search", **{"from": "2030-09-01"})
    ev = s["events"][0]
    assert ev["recurring"] is True and ev["start"] == "2030-09-01T10:00:00 [Asia/Shanghai]"


async def test_errors(app, dav, monkeypatch):
    def deny(cfg, method, url, body, headers):
        return 401, {}, b""

    monkeypatch.setattr(ct, "_http", deny)
    out = await call(app, action="search")
    assert out["status"] == "reauth_required" and "secret" not in str(out) and "cal.pw" not in str(out)

    def down(cfg, method, url, body, headers):
        raise OSError("no route")

    monkeypatch.setattr(ct, "_http", down)
    assert (await call(app, action="search"))["status"] == "unreachable"
    out = await call(app, action="search", calendar="https://evil.example.org/cal/")
    assert "https 主机" in out["error"]
    assert "error" in await call(app, action="create", summary="x")  # 缺 start
    assert "error" in await call(app, action="nope")


async def test_not_configured_and_disconnected(app, monkeypatch):
    called = []
    monkeypatch.setattr(ct, "_http", lambda *a: called.append(a))
    out = await call(app, action="search", source="caldav")
    assert out["status"] == "not_configured" and "设置 > 服务" in out["error"]
    assert (await call(app, action="search"))["source"] == "android"  # 没配 caldav：默认走手机
    app.connectors.disconnect("caldav_calendar")
    out = await call(app, action="search", source="caldav")
    assert out["status"] == "disconnected" and "不要使用" in out["error"]
    assert called == []


async def test_disconnected_defaults_to_android(app, dav):
    app.connectors.disconnect("caldav_calendar")
    out = await call(app, action="search")
    assert out["source"] == "android" and "error" in out and dav.calls == []


CMDS = ["calendar.search", "calendar.events.create", "calendar.events.update", "calendar.events.delete",
        "calendar.reminders.set", "calendar.reminders.list", "calendar.reminders.remove"]


@pytest.fixture
def phone(app):
    sent: list[dict] = []
    app.nodes.register("phone", "手机", "android", [{"name": c} for c in CMDS])

    async def send(frame):
        sent.append(frame)
        result = {"events": [{"event_id": "42", "title": "牙医"}]} if frame["command"] == "calendar.search" else {"event_id": "42"}
        asyncio.get_running_loop().call_soon(app.nodes.resolve, frame["id"], True, result)

    app.nodes.attach("phone", send)
    return sent


async def test_android_routes(app, phone):
    s = await call(app, action="search", source="android", **{"from": "2030-05-01", "to": "2030-05-02"}, query="牙医", max=5)
    assert s["source"] == "android" and s["ok"] is True and s["device_id"] == "phone" and s["result"]["events"][0]["event_id"] == "42"
    f = phone[-1]
    assert f["command"] == "calendar.search" and f["params"]["query"] == "牙医" and f["params"]["max"] == 5
    assert f["params"]["start"].startswith("2030-05-01T00:00:00") and f["params"]["end"].startswith("2030-05-03T00:00:00")

    await call(app, action="create", source="android", device_id="phone", summary="牙医", start="2030-05-02T15:00",
               location="市一院", reminders=[10], calendar="3")
    p = phone[-1]["params"]
    assert phone[-1]["command"] == "calendar.events.create"
    assert p["title"] == "牙医" and p["start"].startswith("2030-05-02T15:00:00") and p["end"].startswith("2030-05-02T16:00:00")
    assert p["all_day"] is False and p["reminders"] == [10] and p["calendar_id"] == "3" and p["location"] == "市一院"
    assert "description" not in p  # None 不发

    await call(app, action="update", source="android", uid="42", summary="改")
    assert phone[-1]["command"] == "calendar.events.update" and phone[-1]["params"] == {"event_id": "42", "title": "改"}
    await call(app, action="delete", source="android", event_id="42")
    assert phone[-1]["command"] == "calendar.events.delete" and phone[-1]["params"] == {"event_id": "42"}
    await call(app, action="reminders_set", source="android", event_id="42", minutes=15)
    assert phone[-1]["command"] == "calendar.reminders.set" and phone[-1]["params"] == {"event_id": "42", "minutes": [15]}
    await call(app, action="reminders_list", source="android", event_id="42")
    assert phone[-1]["command"] == "calendar.reminders.list" and phone[-1]["params"] == {"event_id": "42"}
    await call(app, action="reminders_remove", source="android", event_id="42")
    assert phone[-1]["command"] == "calendar.reminders.remove" and phone[-1]["params"] == {"event_id": "42"}
    await call(app, action="reminders_remove", source="android", event_id="42", minutes=[15])
    assert phone[-1]["params"] == {"event_id": "42", "minutes": [15]}
    allday = await call(app, action="create", source="android", summary="生日", start="2030-07-05")
    assert allday["ok"] and phone[-1]["params"]["all_day"] is True and phone[-1]["params"]["end"] == "2030-07-06"
    assert "error" in await call(app, action="delete", source="android")  # 缺 event_id


async def test_android_offline(app):
    app.nodes.register("phone", "手机", "android", [{"name": c} for c in CMDS])
    out = await call(app, action="search", source="android")
    assert out["source"] == "android" and ("不在线" in out["error"] or "打开手机" in out["error"])
    out = await call(app, action="search", source="android", device_id="nope")
    assert "找不到设备 nope" in out["error"]
