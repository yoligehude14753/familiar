# G6 补扫（cron / hooks / calendar / mail / web / mcp 目录 / grok）：每组一个触发用例、一个不误伤用例。
import asyncio
from types import SimpleNamespace

import httpx
import pytest

from pam.base.tool_api import ToolContext
from pam.tools import mail as mail_tool
from pam.tools.calendar import ics_escape
from pam.tools.cron import cron_runs
from pam.tools.hooks import _logs
from pam.tools.mcp import mcp_catalog
from pam.tools.web import backend as web
from pam.tools.web.search_providers.grok import GrokProvider


# ---------- limit 取下限：负数 limit 在 SQLite 里等于不设上限 ----------
def _fake_tasks():
    seen = {}
    t = SimpleNamespace(get=lambda jid: {"job_id": jid}, runs=lambda jid, limit=10: seen.setdefault("limit", limit) and [])
    return t, seen


async def test_cron_runs_negative_limit_clamped():
    t, seen = _fake_tasks()
    await cron_runs(SimpleNamespace(tasks=t), None, {"job_id": "j", "limit": -5})
    assert seen["limit"] == 1


async def test_cron_runs_normal_limit_kept():
    t, seen = _fake_tasks()
    await cron_runs(SimpleNamespace(tasks=t), None, {"job_id": "j", "limit": 7})
    assert seen["limit"] == 7


def _fake_hooks(seen):
    return SimpleNamespace(hooks=SimpleNamespace(runs=lambda hid, limit: seen.update(limit=limit) or []), tasks=None)


async def test_hooks_logs_negative_limit_clamped():
    seen = {}
    _logs(_fake_hooks(seen), None, {"limit": -1})
    assert seen["limit"] == 1


async def test_hooks_logs_default_limit_kept():
    seen = {}
    _logs(_fake_hooks(seen), None, {})
    assert seen["limit"] == 20


# ---------- 日历：单独的 CR 也会被当成换行，能在 ICS 里夹带新属性 ----------
def test_ics_escape_bare_cr_cannot_inject_lines():
    out = ics_escape("开会\rBEGIN:VALARM\rTRIGGER:-PT0M")
    assert "\r" not in out and "\n" not in out


def test_ics_escape_plain_text_unchanged():
    assert ics_escape("a,b;c\nd") == "a\\,b\\;c\\nd"
    assert ics_escape("a\r\nb") == "a\\nb"


# ---------- 邮件 ----------
class _Conn:
    def __init__(self, caps):
        self.capabilities, self.calls = tuple(caps), []

    def select(self, *a, **k):
        return "OK", [b"1"]

    def uid(self, *a):
        self.calls.append(a)
        return "OK", [b""]

    def expunge(self):
        self.calls.append(("EXPUNGE_ALL",))
        return "OK", [b""]


def test_move_without_uidplus_does_not_expunge_whole_folder():
    c = _Conn(("IMAP4REV1",))
    mail_tool._move(c, "INBOX", ["5"], "Archive")
    assert ("EXPUNGE_ALL",) not in c.calls
    assert any(x[0] == "STORE" for x in c.calls)


def test_move_with_uidplus_expunges_only_these_uids():
    c = _Conn(("IMAP4REV1", "UIDPLUS"))
    mail_tool._move(c, "INBOX", ["5"], "Archive")
    assert ("EXPUNGE", "5") in c.calls and ("EXPUNGE_ALL",) not in c.calls


class _Smtp:
    def __init__(self, refused):
        self.refused, self.msg = refused, None

    def starttls(self, **k):
        pass

    def login(self, *a):
        pass

    def send_message(self, msg, from_addr=None, to_addrs=None):
        self.msg = msg
        return self.refused

    def quit(self):
        pass


CFG = {"host": "imap.example.com", "username": "me@example.com", "password_file": "x", "smtp_port": 587}


def test_smtp_partial_refusal_is_reported(monkeypatch):
    monkeypatch.setattr(mail_tool, "_password", lambda p: "pw")
    monkeypatch.setattr(mail_tool, "_smtp", lambda conf: _Smtp({"bad@x.com": (550, b"no")}))
    msg = mail_tool._build(CFG, to=["a@x.com", "bad@x.com"], subject="s", body="b")
    assert mail_tool._smtp_send(CFG, msg, ["a@x.com", "bad@x.com"]) == ["bad@x.com"]


def test_smtp_all_accepted_reports_nothing(monkeypatch):
    monkeypatch.setattr(mail_tool, "_password", lambda p: "pw")
    monkeypatch.setattr(mail_tool, "_smtp", lambda conf: _Smtp({}))
    msg = mail_tool._build(CFG, to=["a@x.com"], subject="s", body="b")
    assert mail_tool._smtp_send(CFG, msg, ["a@x.com"]) == []


async def _deliver(monkeypatch, subject, rejected=()):
    sent = {}

    def fake_send(cfg, msg, rcpts):
        sent["msg"] = msg
        return list(rejected)

    monkeypatch.setattr(mail_tool, "_smtp_send", fake_send)
    monkeypatch.setattr(mail_tool, "_save_sent", lambda cfg, msg: True)
    monkeypatch.setattr(mail_tool.outward, "record", lambda *a, **k: "o1")
    out = await mail_tool._deliver(None, None, CFG, to=["a@x.com"], subject=subject, body="b", cc=None, bcc=None, files=[])
    return out, sent


async def test_multiline_subject_is_flattened_not_crash(monkeypatch):
    out, sent = await _deliver(monkeypatch, "周报\n第二行\r\n第三行")
    assert out["status"] == "sent" and sent["msg"]["Subject"] == "周报 第二行 第三行"


async def test_single_line_subject_unchanged_and_rejected_listed(monkeypatch):
    out, sent = await _deliver(monkeypatch, "你好 world", rejected=["bad@x.com"])
    assert sent["msg"]["Subject"] == "你好 world" and out["rejected"] == ["bad@x.com"] and "bad@x.com" in out["note"]


# ---------- web_fetch：响应体读取有上限 ----------
def _patch_client(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    async def public(url, resolve_fail_ok=False):  # 签名跟 check_public 一致（b28 加了 resolve_fail_ok，faithful 会按真函数签名校验替身）
        return None

    monkeypatch.setattr(web, "check_public", public)


async def test_fetch_body_capped(monkeypatch):
    monkeypatch.setattr(web, "MAX_BODY_BYTES", 1000)
    _patch_client(monkeypatch, lambda req: httpx.Response(200, headers={"content-type": "text/plain"}, content=b"x" * 5000))
    r = await web._get("https://pub.example.org/big", httpx.Timeout(5), None)
    assert len(r.content) == 1000


async def test_fetch_small_body_and_redirect_still_work(monkeypatch):
    def handler(req):
        if req.url.path == "/a":
            return httpx.Response(302, headers={"location": "https://pub.example.org/b"})
        return httpx.Response(200, headers={"content-type": "text/plain; charset=utf-8"}, content="你好".encode())

    _patch_client(monkeypatch, handler)
    r = await web._get("https://pub.example.org/a", httpx.Timeout(5), None)
    assert r.text == "你好" and str(r.url).endswith("/b")


# ---------- grok：以 - 开头的搜索词不能被脚本当成选项 ----------
async def test_grok_query_starting_with_dash_is_bound_to_option(monkeypatch, tmp_path):
    script = tmp_path / "s.py"
    script.write_text("")
    seen = {}

    async def fake_start(argv, **kw):
        seen["argv"] = argv
        raise RuntimeError("stop")

    monkeypatch.setattr("pam.tools.web.search_providers.grok.subproc.start", fake_start)
    with pytest.raises(RuntimeError):
        await GrokProvider(script).search("-x rust", 3)
    assert "--query=-x rust" in seen["argv"] and "--query" not in seen["argv"]


async def test_grok_normal_query_still_passed(monkeypatch, tmp_path):
    script = tmp_path / "s.py"
    script.write_text("")
    seen = {}

    async def fake_start(argv, **kw):
        seen["argv"] = argv
        raise RuntimeError("stop")

    monkeypatch.setattr("pam.tools.web.search_providers.grok.subproc.start", fake_start)
    with pytest.raises(RuntimeError):
        await GrokProvider(script).search("rust async", 3)
    assert "--query=rust async" in seen["argv"]


# ---------- MCP 目录：DEL 控制字符写进 TOML 会让配置文件解析不了 ----------
def _entry(name):
    return {"id": "demo", "name": {"zh": name}, "summary": {"zh": "s"}, "transport": "http", "url": "https://x.example.com/mcp"}


def test_catalog_rejects_del_char():
    assert mcp_catalog.clean(_entry("de\x7fmo")) is None


def test_catalog_accepts_normal_name():
    assert mcp_catalog.clean(_entry("演示 demo"))["id"] == "demo"
