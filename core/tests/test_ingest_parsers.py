# C0-5 解析器：每个解析器一个样本（文件六类、浏览历史、通讯录/日历/提醒、邮件、iMessage/短信/通话、agent 会话三类、ChatGPT/Claude/Gemini 导出、粘贴）。
from __future__ import annotations

import json
import zipfile
from datetime import timezone
from pathlib import Path

import pytest

from pam.ingest import parsers
from pam.ingest.parsers import agent_session, ai_export, files

DATA = Path(__file__).parent / "data" / "ingest"
UTC = timezone.utc
T0 = 1762700000.0  # 2025-11-09 14:53 UTC


def minimal_pdf(text: str) -> bytes:
    """手写一页只含 Helvetica 文字的 PDF（pypdf 能抽出文字）。"""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % x for x in offs)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def one(items):
    assert len(items) == 1, items
    return items[0]


# ---------- 文件 ----------
def test_file_pdf(tmp_path):
    p = tmp_path / "tibet.pdf"
    p.write_bytes(minimal_pdf("Tibet road trip itinerary day 1 Lhasa"))
    o = one(files.parse(p, tz=UTC))
    assert o["kind"] == "file" and "PDF" in o["text"] and "Lhasa" in o["text"]
    assert o["raw_ref"].startswith("file://") and o["dedup_key"].startswith("file:")
    assert {"type": "file", "value": p.as_posix()} in o["entities"]


def test_file_docx_pptx_xlsx(tmp_path):
    import docx
    from openpyxl import Workbook
    from pptx import Presentation
    from pptx.util import Inches

    d = docx.Document()
    d.add_paragraph("季度复盘：用户增长 30%")
    t = d.add_table(rows=1, cols=2)
    t.rows[0].cells[0].text, t.rows[0].cells[1].text = "渠道", "小红书"
    d.save(tmp_path / "复盘.docx")
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[5])
    s.shapes.title.text = "融资路演"
    s.shapes.add_textbox(Inches(1), Inches(2), Inches(4), Inches(1)).text_frame.text = "市场规模 500 亿"
    s.notes_slide.notes_text_frame.text = "强调留存"
    prs.save(tmp_path / "路演.pptx")
    wb = Workbook()
    wb.active.title = "预算"
    wb.active.append(["项目", "金额"])
    wb.active.append(["机票", 3200])
    wb.save(tmp_path / "预算.xlsx")

    doc = one(files.parse(tmp_path / "复盘.docx"))["text"]
    assert "Word 文档" in doc and "用户增长 30%" in doc and "渠道 | 小红书" in doc
    ppt = one(files.parse(tmp_path / "路演.pptx"))["text"]
    assert "[第 1 页]" in ppt and "市场规模 500 亿" in ppt and "强调留存" in ppt
    xls = one(files.parse(tmp_path / "预算.xlsx"))["text"]
    assert "[工作表 预算]" in xls and "机票 | 3200" in xls


def test_file_md_txt_code_and_root(tmp_path):
    (tmp_path / "notes.md").write_text("# 读书笔记\n\n《穷查理宝典》")
    (tmp_path / "todo.txt").write_text("买猫粮")
    (tmp_path / "main.py").write_text("def hello():\n    return 'hi'\n")
    assert "《穷查理宝典》" in one(files.parse(tmp_path / "notes.md"))["text"]
    assert "买猫粮" in one(files.parse({"path": str(tmp_path / "todo.txt")}))["text"]
    code = one(files.parse(tmp_path / "main.py", root=str(tmp_path)))["text"]
    assert "Python 代码" in code and "def hello" in code and "路径：main.py" in code


def test_file_denied_missing_binary_and_secret(tmp_path):
    ssh = tmp_path / ".ssh"
    ssh.mkdir()
    (ssh / "config").write_text("Host x")
    (tmp_path / "Cookies").write_text("x")
    (tmp_path / "blob.bin").write_bytes(b"\0\1\2" * 100)
    (tmp_path / "cfg.toml").write_text("OPENAI_API_KEY = sk-proj-abcdefghijklmnopqrstuvwxyz12\n")
    assert files.parse(ssh / "config") == [] and files.parse(tmp_path / "Cookies") == [] and files.parse(tmp_path / "nope.md") == []
    assert "正文" not in one(files.parse(tmp_path / "blob.bin"))["text"].split("\n", 2)[-1]
    assert "sk-proj" not in one(files.parse(tmp_path / "cfg.toml"))["text"]


def test_file_corrupt_keeps_metadata(tmp_path):
    (tmp_path / "bad.docx").write_bytes(b"not a zip")
    o = one(files.parse(tmp_path / "bad.docx"))
    assert "正文读不出" in o["text"]


# ---------- 浏览器 ----------
def test_browser_groups_by_day_and_domain():
    visits = [
        {"url": "https://www.google.com/search?q=西藏+自驾+路线&sxsrf=TOKEN", "title": "西藏 自驾 路线 - Google", "visit_time": T0},
        {"url": "https://www.mafengwo.cn/i/123.html?token=abc#c", "title": "川藏线 15 天", "visit_time": T0 + 60},
        {"url": "https://www.mafengwo.cn/i/456.html", "title": "拉萨攻略", "visit_time": T0 + 120},
        {"url": "chrome://settings", "title": "设置", "visit_time": T0 + 130},
        {"url": "http://localhost:3000/", "title": "dev", "visit_time": T0 + 140},
        {"url": "https://github.com/a/b", "title": "a/b", "visit_time": (T0 + 86400) * 1_000_000},  # 微秒（Chrome 换算后）
    ]
    out = parsers.parse("browser", visits, tz=UTC, browser="Chrome")
    assert [o["kind"] for o in out] == ["visit", "visit"]
    day1 = out[0]["text"]
    assert "访问了 3 个页面" in day1 and "搜索过：西藏 自驾 路线" in day1 and "mafengwo.cn（2 次）" in day1 and "拉萨攻略" in day1
    assert "token=abc" not in day1 and "localhost" not in day1 and "settings" not in day1
    assert {"type": "url", "value": "mafengwo.cn"} in out[0]["entities"]
    assert "github.com" in out[1]["text"]


# ---------- PIM ----------
def test_contacts_calendar_reminders():
    c = one(parsers.parse("contacts", [{"id": "7", "name": "王小明", "org": "某某科技", "title": "产品经理", "phones": ["13800001234"],
                                        "emails": ["xm@corp.cn"], "birthday": "1990-05-01", "note": "大学室友"}]))
    assert c["kind"] == "contact" and "王小明" in c["text"] and "产品经理" in c["text"] and "大学室友" in c["text"]
    assert "13800001234" not in c["text"] and {"type": "phone", "value": "13800001234"} in c["entities"]
    e = one(parsers.parse("calendar", [{"id": "e1", "title": "和投资人见面", "start": T0, "end": T0 + 3600, "location": "国贸三期",
                                        "attendees": [{"name": "李总"}], "calendar": "工作"}], tz=UTC))
    assert e["kind"] == "event" and e["observed_at"] == T0 and "国贸三期" in e["text"] and "李总" in e["text"] and "2025-11-09 14:53–15:53" in e["text"]
    r = one(parsers.parse("reminders", [{"id": "r1", "title": "交房租", "due": T0, "completed": False, "list": "生活"}], tz=UTC))
    assert r["kind"] == "reminder" and "未完成" in r["text"] and "生活" in r["text"]
    assert parsers.parse("calendar", [{"title": "没时间"}]) == []


# ---------- 邮件 ----------
def test_mail_header_body_and_scrub():
    m = one(parsers.parse("mail", [{
        "from": "GitHub <noreply@github.com>", "to": ["me@x.com"], "subject": "Your verification code", "date": T0, "message_id": "<a@b>",
        "body": "Hi,\nYour verification code: 482913\nReset here: https://github.com/password_reset/abc123\nThanks\n\nOn Mon, someone wrote:\n> old text"}], tz=UTC))
    t = m["text"]
    assert m["kind"] == "mail" and "发件人：GitHub <noreply@github.com>" in t and "收件人：me@x.com" in t
    assert "482913" not in t and "password_reset" not in t and "old text" not in t and "[验证码已隐去]" in t
    assert m["dedup_key"] == "mail:<a@b>" and {"type": "email", "value": "noreply@github.com", "role": "from"} in m["entities"]


def test_mail_rfc822_html():
    raw = ("From: Alice <alice@x.com>\r\nTo: me@x.com\r\nSubject: 周五聚餐\r\nDate: Sun, 09 Nov 2025 10:00:00 +0000\r\nMessage-ID: <m1@x>\r\n"
           "Content-Type: text/html; charset=utf-8\r\n\r\n<html><body><p>周五晚上七点</p><p>海底捞</p></body></html>").encode()
    m = one(parsers.parse("mail", raw))
    assert "周五聚餐" in m["text"] and "海底捞" in m["text"] and "<p>" not in m["text"] and m["observed_at"] == 1762682400.0


# ---------- 消息 / 通话 ----------
def test_messages_group_by_contact_and_day():
    msgs = [
        {"handle": "+8613800001234", "name": "妈妈", "text": "周末回家吃饭吗", "date": T0, "is_from_me": 0},
        {"handle": "+8613800001234", "name": "妈妈", "text": "回，周六中午", "date": T0 + 60, "is_from_me": 1},
        {"handle": "106900", "text": "【某银行】您的验证码是 739201，5 分钟内有效", "date": T0 + 120},
        {"handle": "+8613800001234", "name": "妈妈", "text": "好", "date": T0 + 86400},
    ]
    out = parsers.parse("imessage", msgs, tz=UTC, service="iMessage")
    assert len(out) == 3 and all(o["kind"] == "message" for o in out)
    mom = out[0]["text"] if "妈妈" in out[0]["text"] and "2 条" in out[0]["text"] else out[1]["text"]
    assert "和 妈妈 的iMessage往来：共 2 条（我发 1 条" in mom and "我：回，周六中午" in mom
    code = next(o["text"] for o in out if "尾号" in o["text"])
    assert "739201" not in code and "[验证码短信]" in code
    sms = one(parsers.parse("sms", [{"address": "10086", "body": "您本月流量已用 80%", "date": T0 * 1000, "type": "1"}], tz=UTC))
    assert "短信" in sms["text"] or "消息" in sms["text"]


def test_calls_group():
    calls = [{"number": "13900001111", "name": "张三", "date": T0, "duration": 125, "type": "outgoing"},
             {"number": "13900001111", "name": "张三", "date": T0 + 600, "duration": 0, "type": "missed"}]
    c = one(parsers.parse("call_log", calls, tz=UTC))
    assert c["kind"] == "call" and "通话 2 次" in c["text"] and "打出去 1 次" in c["text"] and "未接 1 次" in c["text"] and "2 分 5 秒" in c["text"]
    assert {"type": "phone", "value": "13900001111"} in c["entities"]


# ---------- agent 会话 ----------
def test_agent_claude_code_three_kinds():
    out = agent_session.parse(DATA / "claude_code_session.jsonl", agent="claude_code", tz=UTC)
    by = {o["kind"]: o for o in out}
    assert set(by) == {"session_intent", "session_project", "session_code"}
    intent = by["session_intent"]["text"]
    assert "把登录接口改成用 JWT" in intent and "再补一个过期时间" in intent and "IDE 注入" not in intent and "3 passed" not in intent
    proj = by["session_project"]["text"]
    assert "项目目录：/Users/me/code/shop-api" in proj and "feat/login" in proj and "Bash×1" in proj and "uv×1" in proj
    code = by["session_code"]["text"]
    assert "## app/auth.py" in code and "jwt.encode" in code and "## app/jwt_util.py" in code and "sk-proj" not in code
    assert {"type": "project", "value": "shop-api"} in by["session_code"]["entities"]


def test_agent_codex_and_strip():
    out = agent_session.parse({"path": str(DATA / "codex_session.jsonl"), "agent": "codex"}, tz=UTC)
    by = {o["kind"]: o for o in out}
    assert "给博客加一个 RSS 输出" in by["session_intent"]["text"] and "environment_context" not in by["session_intent"]["text"]
    assert "npm×1" in by["session_project"]["text"] and "git×1" in by["session_project"]["text"]
    assert "## src/rss.ts" in by["session_code"]["text"]
    assert agent_session.strip_injected("<user_info>x</user_info><user_query>\n帮我查一下\n</user_query>") == "帮我查一下"


def test_agent_cursor_transcript_records():
    recs = [{"role": "user", "message": {"content": [{"type": "text", "text": "<attached_files>…</attached_files><user_query>修一下首页白屏</user_query>"}]}},
            {"role": "assistant", "message": {"content": [{"type": "tool_use", "name": "StrReplace", "input": {"path": "/w/web/src/App.tsx", "old_string": "a", "new_string": "b"}}]}}]
    by = {o["kind"]: o for o in agent_session.parse({"records": recs, "agent": "cursor", "session_id": "x", "cwd": "/w"})}
    assert "修一下首页白屏" in by["session_intent"]["text"] and "## web/src/App.tsx" in by["session_code"]["text"]


# ---------- 别家 AI 导出 ----------
def test_chatgpt_json_and_zip(tmp_path):
    out = ai_export.parse_chatgpt(DATA / "chatgpt_conversations.json", tz=UTC)
    assert len(out) == 2 and all(o["kind"] == "conversation" for o in out)
    kyoto = next(o["text"] for o in out if "京都" in o["text"])
    assert "我不吃生鱼片" in kyoto and "预算一万块" in kyoto and "被编辑掉的旧分支" not in kyoto and "三天行程" not in kyoto
    z = tmp_path / "export.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.write(DATA / "chatgpt_conversations.json", "conversations.json")
    assert ai_export.detect(z) == "chatgpt" and len(ai_export.parse_chatgpt(z)) == 2
    with pytest.raises(ai_export.BadExport):
        ai_export.parse_chatgpt([{"title": "no mapping"}])


def test_claude_export_with_memories(tmp_path):
    z = tmp_path / "claude.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.write(DATA / "claude_conversations.json", "conversations.json")
        f.writestr("memories.json", json.dumps([{"conversations_memory": "用户住在上海\n用户养了一只猫"}], ensure_ascii=False))
    assert ai_export.detect(z) == "claude"
    out = parsers.parse("claude", z, tz=UTC)
    conv = [o for o in out if o["kind"] == "conversation"]
    notes = [o["text"] for o in out if o["kind"] == "note"]
    assert len(conv) == 1 and "搬到杭州" in conv[0]["text"] and "我养了一只猫" in conv[0]["text"] and "清单如下" not in conv[0]["text"]
    assert notes == ["用户住在上海", "用户养了一只猫"]


def test_gemini_activity_json_and_html(tmp_path):
    assert ai_export.detect(DATA / "gemini_activity.json") == "gemini"
    out = parsers.parse("gemini", DATA / "gemini_activity.json", tz=UTC)
    assert len(out) == 2 and "共 2 句" in out[0]["text"] and "适合带猫的公寓" in out[0]["text"] and "Used Gemini" not in out[0]["text"]
    html = tmp_path / "MyActivity.html"
    html.write_text('<html><body>Gemini Apps<div class="outer-cell"><div>Gemini Apps</div><div>Prompted 明天杭州下雨吗<br>2026-10-07T08:00:00Z</div></div></body></html>')
    assert ai_export.detect(html) == "gemini"
    assert "明天杭州下雨吗" in one(ai_export.parse_gemini(html, tz=UTC))["text"]


def test_paste_lines():
    text = "## 工作\n- **职业**：产品经理\n- 在杭州\n```\nignored\n```\n生活：\n1. 养猫\n- 在杭州"
    out = parsers.parse("paste", text, provider="ChatGPT")
    assert [o["text"] for o in out] == ["工作：职业：产品经理", "工作：在杭州", "生活：养猫", "生活：在杭州"]
    assert len(parsers.parse("paste", "- 在杭州\n- 在杭州")) == 1
    assert all(o["kind"] == "note" for o in out)


def test_registry_and_unknown():
    assert {"file", "browser", "contacts", "calendar", "reminders", "mail", "imessage", "sms", "call_log", "agent_session",
            "chatgpt", "claude", "gemini", "paste"} <= set(parsers.names())
    with pytest.raises(KeyError):
        parsers.parse("nope", [])


def test_redact_and_scrub():
    assert "ghp_" not in parsers.redact("token ghp_abcdefghijklmnopqrstuvwxyz0123")
    assert "postgres://u:pw@h/db" not in parsers.redact("dsn=postgres://u:pw@h/db")
    assert "123456" not in parsers.scrub_codes("您的验证码：123456")
    assert "654321" not in parsers.scrub_codes("654321 is your verification code")
    assert "hunter2pw" not in parsers.redact('DB_PASSWORD="hunter2pw"') and "abcdef123456" not in parsers.redact("API_KEY=abcdef123456")
    assert parsers.redact("token = jwt.encode(payload)") == "token = jwt.encode(payload)"
