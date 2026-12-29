# 通用入口按用途归功能模块（DEC-20，modules.call_owner）：给设备发命令、发消息、带设备的 file / exec、mcp. 工具、听写接口、命令行生成、提示里提到的工具（T-108）；
# 「邮件、日历和联系人」关着时真关：设备上写改删日历通讯录、发邮件、代调内置邮箱日历、连接器页 / 提示 / 晨报技能都不列，开着时详情页写在哪配置（T-107）；
# 关掉 AI 工具读取或目标后「跟上你在做的事」不读不拉、拉进来的目标停下（T-110）。假设备、假模型，不依赖钟点。
# 跑：uv run pytest tests/test_module_routing.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import json

import pytest

from pam import cli, prompts
from pam.store.db import new_id, now
from pam.mem.history_loop import ORIGIN, has_sessions, install, sessions
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import ToolContext


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


class Nodes:
    """一台 Mac、一台安卓；invoke 只记下发了什么。"""

    COMMANDS = {"mac-1": ("macos", {"computer.click", "screen.snap", "clipboard.get", "system.run", "notify"}),
                "phone-1": ("android", {"calendar.list", "calendar.events.create", "contacts.create", "sms.send", "screen.snap", "photos.search"})}

    def __init__(self):
        self.calls = []

    def list(self):
        return [{"node_id": nid, "platform": p, "online": True, "display_name": nid, "commands": sorted(c)} for nid, (p, c) in self.COMMANDS.items()]

    def command(self, node_id, command):
        return {} if command in self.COMMANDS.get(node_id, ("", set()))[1] else None

    def candidates(self, platform=None, command=None):
        return [n for n in self.list() if command is None or command in n["commands"]]

    def approval_for(self, command):
        return "never"

    def online(self, node_id):
        return True

    async def invoke(self, node_id, command, params, **kw):
        self.calls.append((node_id, command))
        return {"ok": True}


@pytest.fixture
def nodes(app, monkeypatch):
    fake = Nodes()
    monkeypatch.setattr(app, "nodes", fake)
    return fake


# ---------- T-108：按用途归模块 ----------
def test_device_commands_route_by_purpose_and_device(app, nodes):
    own = app.modules.call_owner
    assert own("device.invoke", {"command": "calendar.events.create"}) == "phone_calendar_write"  # 改手机日程是高敏手机能力（用户 11-30）
    assert own("device.invoke", {"command": "contacts.delete", "node_id": "phone-1"}) == "accounts"
    assert own("device.invoke", {"command": "calendar.list"}) == "phone"  # 读归数据来源 / 手机能力，不归 accounts
    assert own("device.invoke", {"command": "computer.click"}) == "computer_use"
    assert own("device.invoke", {"command": "clipboard.get"}) == "computer_use"
    assert own("device.invoke", {"command": "sms.send"}) == "phone_sms"
    assert own("device.invoke", {"command": "screen.snap", "node_id": "mac-1"}) == "computer_use"
    assert own("device.invoke", {"command": "screen.snap", "node_id": "phone-1"}) == "phone"
    assert own("device.invoke", {"command": "notify"}) is None


def test_message_file_exec_and_mcp_route(app):
    own = app.modules.call_owner
    assert own("message.use", {"action": "send", "channel": "email"}) == "mail_send"
    assert own("message.use", {"action": "send"}) == "mail_send"  # 不写渠道 = 邮件
    assert own("message.use", {"action": "send", "channel": "sms"}) == "phone_sms"
    assert own("message.use", {"action": "send", "channel": "channel"}) is None  # 消息频道已移除，这个取值没有归属
    assert own("message.use", {"action": "draft", "channel": "email"}) == "mail_send"  # 邮件草稿也归发邮件
    assert own("message.use", {"action": "draft", "channel": "sms"}) == "phone_sms"  # 短信关着时连稿也不拟（和 Android 的 message.draft 同归）
    assert own("mail.use", {"action": "draft"}) == own("mail.use", {"action": "forward"}) == "mail_send"
    assert own("mail.use", {"action": "search"}) == "accounts"
    assert own("file.read", {"path": "/Users/x/a.txt", "device_id": "mac-1"}) == "computer_use"
    assert own("exec.run", {"command": "ls", "device_id": "mac-1"}) == "computer_use"
    assert own("file.read", {"path": "a.txt", "device_id": "workspace"}) is None
    assert own("exec.run", {"command": "ls"}) is None
    assert own("mcp.notion.search") == "connectors"


def test_dictation_rpc_belongs_to_voice_input(app):
    app.modules.set("voice_input", False)
    assert app.modules.rpc_ok("voice.dictation.start") == "voice_input"
    assert app.modules.rpc_ok("voice.dictation.cancel") is None  # 停止类放行


async def test_device_invoke_refused_when_owner_off(app, nodes):
    app.modules.set("computer_use", False)
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    out = await app.tool_executor.exec_tool(new_id("call"), "device.invoke", {"command": "computer.click", "params": {"x": 1, "y": 2}}, ctx, "m1")
    assert "「操作电脑」功能已关闭" in json.loads(out["content"])["error"] and nodes.calls == []
    out = await app.tool_executor.exec_tool(new_id("call"), "device.invoke", {"command": "photos.search", "params": {}}, ctx, "m2")
    assert "功能已关闭" not in out["content"] and nodes.calls == [("phone-1", "photos.search")]


def test_prompts_mentioning_off_modules_are_dropped(app, monkeypatch):
    app.modules.set("computer_use", False)
    assert "shared/local_device" in app.modules.skip_blocks()
    loaded = []
    load = prompts.load

    def record(name):
        loaded.append(name)
        return load(name)

    monkeypatch.setattr(prompts, "load", record)
    block = "blocks/shared/skills_connectors"
    prompts.assemble("user_chat", {"skills_connectors_off": "1"})
    assert block not in loaded
    loaded.clear()
    prompts.assemble("user_chat", {})
    assert block in loaded


def test_cli_generate_respects_module(app, capsys):
    app.modules.set("feed", False)
    assert cli._module_off(app, "feed") is True
    assert "「动态」功能已关闭" in capsys.readouterr().out
    app.modules.set("feed", True)
    assert cli._module_off(app, "feed") is False


# ---------- T-107：邮件、日历和联系人关着时真关 ----------
async def test_accounts_off_hides_builtin_mail_and_calendar(app):
    app.modules.set("connectors", True)
    app.modules.set("accounts", False)
    cn = app.connectors
    cn.init()
    ids = {c["id"] for c in cn.list()}
    assert {"imap_mail", "caldav_calendar"} <= ids
    assert not {"imap_mail", "caldav_calendar"} & {c["id"] for c in cn.visible()}
    assert "imap_mail" not in cn.prompt_list() and not any(h["id"] == "imap_mail" for h in cn.search("邮件"))
    page = await rpc(app).call("connectors.list", {})
    assert not {"imap_mail", "caldav_calendar"} & {c["id"] for c in page["connectors"]}
    with pytest.raises(RpcError) as e:
        await rpc(app).call("connectors.get", {"id": "imap_mail"})
    assert e.value.code == "module_disabled"
    assert cn.blocked("connectors/imap_mail/bin/imap_mail search --q x") == "imap_mail"  # exec 直接跑内置邮箱的命令
    assert "mail_calendar_digest" not in {s["name"] for s in app.skills.list()}


async def test_accounts_on_lists_them_and_says_where_to_configure(app):
    app.modules.set("accounts", True)
    cn = app.connectors
    cn.init()
    assert {"imap_mail", "caldav_calendar"} <= {c["id"] for c in cn.visible()}
    got = (await rpc(app).call("connectors.get", {"id": "imap_mail"}))["connector"]
    assert got["status"] == "not_configured" and str(cn.config_path) in got["setup"] and "[imap_mail]" in got["setup"]
    assert cn.blocked("connectors/imap_mail/bin/imap_mail search --q x") is None
    assert "mail_calendar_digest" in {s["name"] for s in app.skills.list()}


async def test_proxy_refuses_builtin_when_accounts_off(app):
    app.modules.set("accounts", False)
    app.connectors.init()
    px = app.procs.proxy
    tok = px.mint(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL))
    r = await px.handle({"token": tok, "connector": "imap_mail", "argv": ["search", "x"]})
    assert "「邮件、日历和联系人」功能已关闭" in r["error"]


async def test_send_email_and_write_phone_calendar_refused(app, nodes):
    app.modules.set("accounts", False)
    app.modules.set("phone_calendar_write", False)
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    out = await app.tool_executor.exec_tool(new_id("call"), "device.invoke", {"command": "calendar.events.create", "params": {"title": "开会"}}, ctx, "m1")
    assert "「改手机日程」功能已关闭" in json.loads(out["content"])["error"] and nodes.calls == []
    out = await app.tool_executor.exec_tool(new_id("call"), "device.invoke", {"command": "contacts.create", "params": {"name": "张三"}}, ctx, "m1b")
    assert "「邮件、日历和联系人」功能已关闭" in json.loads(out["content"])["error"] and nodes.calls == []
    out = await app.tool_executor.exec_tool(new_id("call"), "message.use", {"action": "send", "channel": "email", "to": ["a@example.com"],
                                                                     "subject": "hi", "body": "hi"}, ctx, "m2")
    assert "「发邮件」功能已关闭" in json.loads(out["content"])["error"]
    out = await app.tool_executor.exec_tool(new_id("call"), "device.invoke", {"command": "calendar.list", "params": {}}, ctx, "m3")
    assert out["status"] == "ok" and nodes.calls == [("phone-1", "calendar.list")]  # 读不拦


# ---------- T-110：「跟上你在做的事」看开关 ----------
@pytest.fixture
def hist(app, monkeypatch):
    app.loops.segments.clear()
    app.modules.set("agent_ingest", True)
    app.modules.set("goals", True)
    install(app)
    t = now() - 3 * 86400  # 已停下超过 history.idle_hours（默认 24 小时）的会话才读
    st = {"sid": "s1", "cwd": "/p/app", "title": "改登录页", "turns": 2, "last_ts": t, "files": []}
    with app.agent_db.write() as c:
        c.execute("INSERT INTO agent_ingest_files(path, source_id, agent, size, mtime, offset, state, closed, seen_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  ("/h/.claude/projects/app/s1.jsonl", "claude", "claude", 10, t, 10, json.dumps(st), 1, t, t))
    return app


def _pulled(app, agent="claude") -> str:
    g = app.goals.create("补上登录页的测试", "测试", "从会话里拉来的")
    app.loops.start(g["goal_id"], done_when="测试通过", origin=ORIGIN, origin_from=agent)
    return g["goal_id"]


def test_history_reads_only_when_switches_on(hist):
    app = hist
    assert has_sessions(app) and len(sessions(app)) == 1
    app.agent_ingest._save({"agents": {"claude": False}})  # 关掉这个 AI 工具的读取：已入库的也不读
    assert not has_sessions(app) and sessions(app) == []
    app.agent_ingest._save({"agents": {}})
    app.modules.set("goals", False)
    assert not has_sessions(app) and sessions(app) == []


def test_pulled_goals_stop_when_reading_or_goals_turned_off(hist):
    app = hist
    gid, keep = _pulled(app), _pulled(app, agent="codex")
    app.agent_ingest._save({"agents": {"claude": False}})
    assert app.loops.drop_unreadable() == 1
    assert app.db.one("SELECT loop, loop_reason FROM goals WHERE goal_id=?", (gid,)) == {"loop": "finished", "loop_reason": "stopped"}
    assert app.db.one("SELECT loop FROM goals WHERE goal_id=?", (keep,))["loop"] == "active"
    app.modules.set("agent_ingest", False)  # 关模块那一刻（modules/halt.py）就停
    assert app.db.one("SELECT loop FROM goals WHERE goal_id=?", (keep,))["loop"] == "finished"
