# mail.use：假 IMAP / SMTP（不联网、不真发）；读不标已读、非 ASCII 本地过滤、mark / move、草稿进草稿箱、
# send 经审批（改写正文生效）、deny 不发、reply 的 Re: / In-Reply-To / References、断开 / 没配置、结果里不出现密码和路径
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import email
import email.header
import imaplib
import json
import re
from email.message import EmailMessage

import pytest

from conftest import tool_call
from pam.tools import mail as mail_tool
from pam.base.tool_api import ToolContext
from conftest import grants_of

PASSWORD = "s3cret-pass-xyz"


def _raw(uid, frm, subject, body, *, to="me@example.com", cc=None, reply_to=None, attach=None):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = frm, to, subject
    if cc:
        m["Cc"] = cc
    if reply_to:
        m["Reply-To"] = reply_to
    m["Date"] = "Mon, 12 Jan 2026 10:00:00 +0800"
    m["Message-ID"] = f"<m{uid}@example.com>"
    if uid == "3":
        m["References"] = "<m0@example.com>"
    m.set_content(body)
    if attach:
        m.add_attachment(attach, maintype="application", subtype="pdf", filename="报价.pdf")
    return m.as_bytes()


def _hdr(v):
    return "".join(t.decode(e or "utf-8") if isinstance(t, bytes) else t for t, e in email.header.decode_header(v or ""))


class FakeIMAP:
    def __init__(self, caps=("IMAP4REV1", "MOVE", "UIDPLUS")):
        self.capabilities = tuple(caps)
        self.boxes = {
            "INBOX": [
                {"uid": "1", "flags": {"\\Seen"}, "raw": _raw("1", "carol@example.com", "Meeting", "Agenda")},
                {"uid": "2", "flags": set(), "raw": _raw("2", "Bob <bob@example.com>", "Hello", "Test body")},
                {"uid": "3", "flags": set(), "raw": _raw("3", "张三 <zhang@example.com>", "本周周报", "请看附件里的周报。\n第二行",
                                                         cc="me@example.com, li@example.com", attach=b"%PDF-1.4 fake")},
            ],
            "Archive": [], "Sent": [], "Drafts": [],
        }
        self.selected, self.readonly = None, True
        self.searches, self.fetches, self.appended, self.calls = [], [], [], []
        self.login_args = None

    @staticmethod
    def _name(q):
        return q[1:-1] if q.startswith('"') else q

    def login(self, user, pw):
        self.login_args = (user, pw)
        if pw != PASSWORD:
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")
        return "OK", [b"ok"]

    def logout(self):
        return "BYE", [b""]

    def capability(self):
        return "OK", [" ".join(self.capabilities).encode()]

    def list(self, *a):
        special = {"Sent": "\\Sent", "Drafts": "\\Drafts"}
        return "OK", [f'(\\HasNoChildren {special.get(n, "")}) "/" "{n}"'.replace(" )", ")").encode() for n in self.boxes]

    def select(self, mailbox, readonly=False):
        n = self._name(mailbox)
        if n not in self.boxes:
            return "NO", [b"no such mailbox"]
        self.selected, self.readonly = n, readonly
        return "OK", [str(len(self.boxes[n])).encode()]

    def _msgs(self, uset):
        want = set(str(uset).split(","))
        return [m for m in self.boxes[self.selected] if m["uid"] in want]

    def _write(self):
        if self.readonly:
            raise imaplib.IMAP4.error("read-only")

    def uid(self, cmd, *args):
        self.calls.append((cmd, args))
        box = self.boxes[self.selected]
        if cmd == "SEARCH":
            self.searches.append(args)
            rows, it = list(box), iter(args)
            for k in it:
                if k == "UNSEEN":
                    rows = [m for m in rows if "\\Seen" not in m["flags"]]
                elif k in ("FROM", "SUBJECT", "TO"):
                    v = next(it).strip('"').lower()
                    rows = [m for m in rows if v in _hdr(email.message_from_bytes(m["raw"])[k]).lower()]
                elif k in ("SINCE", "BEFORE", "TEXT"):
                    next(it)
            return "OK", [" ".join(m["uid"] for m in rows).encode()]
        if cmd == "FETCH":
            self.fetches.append(args[1])
            assert "BODY[" not in args[1].replace("BODY.PEEK[", ""), "读邮件必须用 BODY.PEEK"
            out = []
            for m in self._msgs(args[0]):
                meta = f'{m["uid"]} (UID {m["uid"]} FLAGS ({" ".join(sorted(m["flags"]))}) BODY[] {{{len(m["raw"])}}}'.encode()
                data = m["raw"].split(b"\n\n", 1)[0] + b"\n\n" if "HEADER.FIELDS" in args[1] else m["raw"]
                out += [(meta, data), b")"]
            return "OK", out
        if cmd == "STORE":
            self._write()
            flag = args[2].strip("()")
            for m in self._msgs(args[0]):
                (m["flags"].add if args[1] == "+FLAGS" else m["flags"].discard)(flag)
            return "OK", [b""]
        if cmd in ("MOVE", "COPY"):
            self._write()
            dest = self._name(args[1])
            if dest not in self.boxes:
                return "NO", [b"[TRYCREATE]"]
            ms = self._msgs(args[0])
            self.boxes[dest] += [dict(m, flags=set(m["flags"])) for m in ms]
            if cmd == "MOVE":
                self.boxes[self.selected] = [m for m in box if m not in ms]
            return "OK", [b""]
        if cmd == "EXPUNGE":
            self._write()
            want = set(args[0].split(","))
            self.boxes[self.selected] = [m for m in box if not (m["uid"] in want and "\\Deleted" in m["flags"])]
            return "OK", [b""]
        return "BAD", [b""]

    def expunge(self):
        self._write()
        self.boxes[self.selected] = [m for m in self.boxes[self.selected] if "\\Deleted" not in m["flags"]]
        return "OK", [b""]

    def append(self, mailbox, flags, date_time, message):
        n = self._name(mailbox)
        if n not in self.boxes:
            return "NO", [b"no such mailbox"]
        self.appended.append((n, flags, message))
        self.boxes[n].append({"uid": str(100 + len(self.appended)), "flags": set(flags.strip("()").split()), "raw": message})
        return "OK", [b""]


class FakeSMTP:
    instances = []

    def __init__(self, conf):
        self.conf, self.sent, self.tls, self.login_args = conf, [], False, None
        FakeSMTP.instances.append(self)

    def starttls(self, **kw):
        self.tls = True

    def login(self, user, pw):
        self.login_args = (user, pw)

    def send_message(self, msg, from_addr=None, to_addrs=None):
        self.sent.append({"msg": msg, "from": from_addr, "to": list(to_addrs)})
        return {}

    def quit(self):
        pass


@pytest.fixture
def mail(app, tmp_path, monkeypatch):
    pw = tmp_path / "secrets" / "imap.pass"
    pw.parent.mkdir()
    pw.write_text(PASSWORD + "\n")
    (app.cfg.data_dir / "connectors.toml").write_text(
        f'[imap_mail]\nhost = "imap.example.com"\nport = 993\nusername = "me@example.com"\npassword_file = "{pw}"\nfrom_name = "我"\n')
    imap = FakeIMAP()
    FakeSMTP.instances = []
    monkeypatch.setattr(mail_tool, "_imap", lambda cfg: imap)
    monkeypatch.setattr(mail_tool, "_smtp", lambda conf: FakeSMTP(conf))
    app.modules.set("accounts", True)  # mail. 归 accounts 模块（默认关）
    app.modules.set("mail_send", True)  # 起草、发送、回复、转发归「发邮件」（默认关）
    if app.tools.get(mail_tool.NAME) is None:
        mail_tool.register(app.tools)
    imap.pw_path = str(pw)
    return imap


async def call(app, **args):
    return await app.tools.get(mail_tool.NAME).handler(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), args)


def clean(app, r, imap):
    s = json.dumps(r, ensure_ascii=False)
    assert PASSWORD not in s and imap.pw_path not in s and "connectors.toml" not in s and "password_file" not in s


async def wait_pending(app, n=1, timeout=5):
    for _ in range(int(timeout / 0.05)):
        rows = app.sentinel.list("pending")
        if len(rows) >= n:
            return rows
        await asyncio.sleep(0.05)
    raise AssertionError("no pending approval")


async def test_list_search_get_readonly(app, mail):
    r = await call(app, action="list")
    clean(app, r, mail)
    assert [m["uid"] for m in r["messages"]] == ["3", "2", "1"]  # 新到旧
    assert r["messages"][0]["subject"] == "本周周报" and r["messages"][0]["unseen"] is True
    assert r["messages"][2]["unseen"] is False and r["account"] == "m***@example.com"
    assert (await call(app, action="list", unseen=True))["count"] == 2
    f = await call(app, action="list", folder="*")
    assert {"name": "Drafts", "special": "drafts", "selectable": True} in f["folders"]

    # 非 ASCII 主题：不发给服务器，本地过滤
    r = await call(app, action="search", subject="周报")
    assert [m["uid"] for m in r["messages"]] == ["3"]
    assert all("周报" not in str(a) for a in mail.searches)
    r = await call(app, action="search", **{"from": "bob"})
    assert [m["uid"] for m in r["messages"]] == ["2"] and ("FROM", '"bob"') == mail.searches[-1][:2]
    assert "error" in await call(app, action="search", since="2026/01/01")

    g = await call(app, action="get", uid="3", max_chars=5)
    clean(app, g, mail)
    assert g["subject"] == "本周周报" and g["from"].startswith("张三") and g["body"] == "请看附件里" and g["body_truncated"] is True
    assert g["message_id"] == "<m3@example.com>" and g["references"] == "<m0@example.com>"
    assert g["attachments"] == [{"filename": "报价.pdf", "type": "application/pdf", "size": 13}]
    assert "第三方" in g["note"]
    # 读全程只读 SELECT、BODY.PEEK，没有动标记
    assert mail.readonly is True and all("PEEK" in f for f in mail.fetches)
    assert all(c[0] in ("SEARCH", "FETCH") for c in mail.calls)
    assert (await call(app, action="get", uid="99"))["status"] == "not_found"


async def test_mark_and_move(app, mail):
    r = await call(app, action="mark", uid="2", flag="read")
    assert r["status"] == "marked" and "\\Seen" in mail.boxes["INBOX"][1]["flags"]
    await call(app, action="mark", uid="2,3", flag="flagged")
    assert all("\\Flagged" in m["flags"] for m in mail.boxes["INBOX"][1:])
    await call(app, action="mark", uid="2", flag="unread")
    assert "\\Seen" not in mail.boxes["INBOX"][1]["flags"]
    assert "error" in await call(app, action="mark", uid="2", flag="spam")

    r = await call(app, action="move", uid="1", to_folder="Archive")
    assert r["status"] == "moved" and [m["uid"] for m in mail.boxes["Archive"]] == ["1"]
    assert ("MOVE", ("1", '"Archive"')) in mail.calls
    assert "error" in await call(app, action="move", uid="2", to_folder="Nope")
    # 服务器没有 MOVE：COPY + \Deleted + UID EXPUNGE（只清这几封）
    mail.capabilities = ("IMAP4REV1", "UIDPLUS")
    await call(app, action="move", uid="2", to_folder="Archive")
    assert [m["uid"] for m in mail.boxes["INBOX"]] == ["3"] and ("EXPUNGE", ("2",)) in mail.calls


async def test_draft_appends_to_drafts(app, mail):
    r = await call(app, action="draft", to="bob@example.com", subject="草稿主题", body="草稿正文")
    clean(app, r, mail)
    assert r["status"] == "draft" and r["folder"] == "Drafts" and r["to"] == ["bob@example.com"]
    box, flags, raw = mail.appended[0]
    assert box == "Drafts" and "\\Draft" in flags
    m = email.message_from_bytes(raw)
    assert _hdr(m["Subject"]) == "草稿主题" and "草稿正文" in m.get_payload(decode=True).decode()
    ob = app.db.one("SELECT * FROM outbox WHERE outbox_id=?", (r["outbox_id"],))
    assert ob["status"] == "draft" and ob["via"] == "imap" and ob["channel"] == "email"
    assert FakeSMTP.instances == []  # 起草不发信


async def test_send_through_agent_with_edit(app, mail, fake_llm):
    fake_llm.push(tool_call("mail.use", action="send", to="bob@example.com", subject="hi", body="原文"), "发了")
    t = asyncio.create_task(app.agent.run_turn("给 bob 发邮件", session_id="main"))
    rows = await wait_pending(app)
    assert not t.done() and FakeSMTP.instances == []
    card = json.loads(rows[0]["card"]) if rows[0].get("card") else None
    if card:
        assert card["channel"] == "email" and card["recipient"] == "bob@example.com" and card["subject"] == "hi"
    payload = json.loads(rows[0]["payload"])
    app.sentinel.decide(rows[0]["approval_id"], "allow_once", edited_payload={**payload, "body": "改写"})
    r = await asyncio.wait_for(t, 10)
    tc = r["tool_calls"][0]
    assert tc["status"] == "ok", tc
    s = FakeSMTP.instances[0]
    assert s.conf["host"] == "smtp.example.com" and s.conf["port"] == 465 and not s.tls
    assert s.login_args == ("me@example.com", PASSWORD)
    sent = s.sent[0]
    assert sent["to"] == ["bob@example.com"] and sent["msg"].get_content().strip() == "改写"
    ob = app.db.one("SELECT * FROM outbox")
    assert ob["status"] == "sent" and ob["via"] == "smtp" and ob["body"] == "改写" and ob["external_id"] == sent["msg"]["Message-ID"]
    assert mail.appended and mail.appended[0][0] == "Sent" and "\\Seen" in mail.appended[0][1]  # 已发送副本
    assert PASSWORD not in tc["content"] and mail.pw_path not in tc["content"]


async def test_deny_sends_nothing(app, mail, fake_llm):
    fake_llm.push(tool_call("mail.use", action="send", to="eve@example.com", subject="x", body="y"), "没发")
    t = asyncio.create_task(app.agent.run_turn("发", session_id="main"))
    rows = await wait_pending(app)
    app.sentinel.decide(rows[0]["approval_id"], "deny")
    r = await asyncio.wait_for(t, 10)
    assert r["tool_calls"][0]["status"] == "denied"
    assert FakeSMTP.instances == [] and app.db.one("SELECT COUNT(*) AS n FROM outbox")["n"] == 0


async def test_reply_and_forward(app, mail):
    r = await call(app, action="reply", uid="3", body="收到，谢谢", reply_all=True)
    clean(app, r, mail)
    assert r["status"] == "sent" and r["to"] == ["zhang@example.com"] and r["cc"] == ["li@example.com"]  # 去掉自己
    assert r["subject"] == "Re: 本周周报"
    m = FakeSMTP.instances[0].sent[0]["msg"]
    assert m["In-Reply-To"] == "<m3@example.com>" and m["References"] == "<m0@example.com> <m3@example.com>"
    body = m.get_content()
    assert body.startswith("收到，谢谢") and "> 请看附件里的周报。" in body and "> 第二行" in body
    # 已经是 Re: 的不再叠
    mail.boxes["INBOX"].append({"uid": "4", "flags": set(), "raw": _raw("4", "x@example.com", "Re: 旧事", "hi")})
    assert (await call(app, action="reply", uid="4", to="x@example.com", body="ok"))["subject"] == "Re: 旧事"

    f = await call(app, action="forward", uid="3", to="wang@example.com", body="转给你看看")
    assert f["status"] == "sent" and f["subject"] == "Fwd: 本周周报"
    fm = FakeSMTP.instances[-1].sent[0]["msg"]
    text = fm.get_body(("plain",)).get_content()
    assert text.startswith("转给你看看") and "发件人：张三" in text and "请看附件里的周报" in text
    assert [p.get_filename() for p in fm.iter_attachments()] == ["报价.pdf"]
    assert "error" in await call(app, action="forward", uid="3", body="no to")


async def test_reply_all_card_lists_everyone_who_gets_it(app, mail, fake_llm):
    """回复全部、没填 to：卡上写全实际收件人（原发件人 + 原抄送），放行范围按整组算；发出去的和卡上一致（G-D04-24/25、G-D20-01）。"""
    fake_llm.push(tool_call("mail.use", action="reply", uid="3", body="收到", reply_all=True, bcc="boss@example.com"), "回了")
    t = asyncio.create_task(app.agent.run_turn("回复全部", session_id="main"))
    rows = await wait_pending(app)
    v = app.sentinel.view(rows[0])
    card, scope = v["card"], json.loads(rows[0]["scope"])
    assert card["recipient"] == "zhang@example.com"
    assert {"label": "抄送", "value": "li@example.com"} in card["parties"] and {"label": "密送", "value": "boss@example.com"} in card["parties"]
    assert scope["recipient"] == "boss@example.com, li@example.com, zhang@example.com"
    assert [g for g in grants_of(app, v) if g["scope"] == "recipient"]  # 「以后发给」按整组
    app.sentinel.decide(rows[0]["approval_id"], "allow_once")
    r = await asyncio.wait_for(t, 10)
    assert r["tool_calls"][0]["status"] == "ok", r["tool_calls"][0]
    sent = FakeSMTP.instances[0].sent[0]
    assert sorted(sent["to"]) == ["boss@example.com", "li@example.com", "zhang@example.com"]  # 信封里就是卡上那几位


async def test_forward_card_lists_original_attachments(app, mail, fake_llm):
    """转发默认带出的原邮件附件也上卡，和模型给的附件一起列；发出去的就是卡上那几样（G-D04-26、G-D20-02）。"""
    fake_llm.push(tool_call("mail.use", action="forward", uid="3", to="wang@example.com", body="转给你"), "转了")
    t = asyncio.create_task(app.agent.run_turn("转发", session_id="main"))
    rows = await wait_pending(app)
    assert app.sentinel.view(rows[0])["card"]["attachments"] == [{"name": "报价.pdf", "kind": "document"}]
    app.sentinel.decide(rows[0]["approval_id"], "allow_once")
    r = await asyncio.wait_for(t, 10)
    assert r["tool_calls"][0]["status"] == "ok", r["tool_calls"][0]
    assert [p.get_filename() for p in FakeSMTP.instances[0].sent[0]["msg"].iter_attachments()] == ["报价.pdf"]


async def test_forward_sends_only_listed_original_attachments(app, mail):
    """卡上没列的原附件不发（送审后原信多出来的不会跟着出去）；include_attachments=false 卡上不列、也不带。"""
    f = await call(app, action="forward", uid="3", to="wang@example.com", body="x", forward_attachments=[])
    clean(app, f, mail)
    assert list(FakeSMTP.instances[-1].sent[0]["msg"].iter_attachments()) == []
    prepared = await mail_tool._prepare(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "forward", "uid": "3", "to": "w@example.com", "include_attachments": False})
    assert prepared["forward_attachments"] == []


async def test_grant_for_one_person_does_not_cover_cc(app, mail, fake_llm):
    """「以后发给 A 直接发」不放行带了抄送的信。"""
    with app.db.write() as c:
        c.execute("INSERT INTO grants(grant_id,tool,effect,scope_kind,scope_value,lifetime,created_at) VALUES('g1','channel:email','allow','recipient','bob@example.com','durable',1)")
    fake_llm.push(tool_call("mail.use", action="send", to="bob@example.com", cc="eve@example.com", subject="x", body="y"), "等你批")
    t = asyncio.create_task(app.agent.run_turn("发", session_id="main"))
    rows = await wait_pending(app)
    assert {"label": "抄送", "value": "eve@example.com"} in app.sentinel.view(rows[0])["card"]["parties"]
    app.sentinel.decide(rows[0]["approval_id"], "deny")
    await asyncio.wait_for(t, 10)


async def test_reply_without_to_and_missing_original_makes_no_card(app, mail, fake_llm):
    fake_llm.push(tool_call("mail.use", action="reply", uid="99", body="收到"), "没找到")
    r = await asyncio.wait_for(app.agent.run_turn("回复", session_id="main"), 10)
    assert r["tool_calls"][0]["status"] == "error" and app.sentinel.list("pending") == []


async def test_smtp_failure_and_attachment_guard(app, mail, monkeypatch):
    class Boom(FakeSMTP):
        def login(self, user, pw):
            import smtplib
            raise smtplib.SMTPAuthenticationError(535, b"bad")
    monkeypatch.setattr(mail_tool, "_smtp", lambda conf: Boom(conf))
    r = await mail_tool.send_mail(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), to=["bob@example.com"], subject="s", body="b")
    assert r["status"] == "reauth_required" and r["outbox_id"]
    assert app.db.one("SELECT status FROM outbox WHERE outbox_id=?", (r["outbox_id"],))["status"] == "failed"
    clean(app, r, mail)
    assert "error" in await call(app, action="send", to="bob@example.com", body="b", attachments=["../../etc/passwd"])
    assert "error" in await call(app, action="send", to="not-an-address", body="b")


async def test_send_mail_helper_and_sent_copy_failure(app, mail):
    mail.boxes.pop("Sent")  # 已发送存不上也算发出去了
    r = await mail_tool.send_mail(app, None, to=["a@example.com"], cc=["b@example.com"], bcc=["c@example.com"], subject="s", body="正文")
    assert r["status"] == "sent" and r["sent_copy"] is False and r["message_id"]
    sent = FakeSMTP.instances[0].sent[0]
    assert sent["to"] == ["a@example.com", "b@example.com", "c@example.com"] and sent["msg"]["Bcc"] is None


async def test_login_rejected(app, mail):
    from pathlib import Path
    Path(mail.pw_path).write_text("wrong")
    r = await call(app, action="list")
    assert r["status"] == "reauth_required"
    clean(app, r, mail)


async def test_disconnected_and_not_configured(app, mail):
    app.connectors.disconnect("imap_mail")
    r = await call(app, action="list")
    assert r["status"] == "disconnected" and "断开" in r["error"]
    app.connectors.connect("imap_mail")
    (app.cfg.data_dir / "connectors.toml").write_text('[imap_mail]\nhost = "imap.example.com"\n')
    r = await call(app, action="list")
    assert r["status"] == "not_configured" and "设置 > 服务" in r["error"]
    r = await mail_tool.send_mail(app, None, to=["a@example.com"], subject="s", body="b")
    assert r["status"] == "not_configured" and FakeSMTP.instances == []
