# 后台动用户的机器（T-047 / T-049）与「跟上你在做的事」的三条规矩（T-053）在执行前由代码判（docs/design/background-auth.md §5）。
# 跑：uv run pytest tests/test_bg_guard.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio

from _switches import mail_send_on, send_tool  # noqa: F401  message.use 发邮件归「发邮件」模块（默认关）
import json

from conftest import tool_call
from pam.tasking import bg_guard, sentinel
from pam.base.tool_api import ToolContext

MAC = "mac-1"


class Nodes:
    def __init__(self):
        self.nodes = [{"node_id": MAC, "platform": "macos", "online": True, "commands": []},
                      {"node_id": "phone-1", "platform": "android", "online": True, "commands": []}]

    def list(self):
        return self.nodes

    def online(self, node_id):
        return True


def ctx(origin="proactive", **kw):
    return ToolContext(session_id="main", origin=origin, **{'turn_id': NO_TURN, 'allow': ALLOW_ALL, **kw})


def held(app, name, args, c):
    msg = bg_guard.check(app, name, args, c)
    return msg is not None and "没有执行" in msg


def test_read_only_command():
    ro = bg_guard.read_only_command
    assert ro("ls -la ~/Documents | head -20") and ro("git status && git log -3") and ro("mkdir -p ~/Desktop/新建")
    assert ro("find . -name '*.md' 2>/dev/null") and ro("defaults read com.apple.dock")
    assert not ro("rm -rf ~/tmp/x") and not ro("echo hi > ~/a.txt") and not ro("sed -i '' s/a/b/ f")
    assert not ro("find . -name x -delete") and not ro("git commit -am x") and not ro("brew install jq")
    assert not ro("defaults write com.apple.dock autohide -bool true") and not ro("osascript -e 'tell app \"Finder\" to delete'")
    assert not ro("cat a | tee b") and not ro("sudo ls") and not ro("mv a b") and not ro("")


def test_attended_turn_untouched(app, monkeypatch):
    monkeypatch.setattr(app, "nodes", Nodes())
    c = ctx("chat")
    assert bg_guard.check(app, "file.edit", {"device_id": MAC, "path": "~/a"}, c) is None
    assert bg_guard.check(app, "exec.run", {"device_id": MAC, "command": "rm -rf ~/x"}, c) is None
    assert bg_guard.check(app, "computer.click", {"action": "click", "x": 1, "y": 2}, c) is None


def test_background_on_mac_reads_and_adds_but_holds_changes(app, monkeypatch):
    monkeypatch.setattr(app, "nodes", Nodes())
    c = ctx("schedule")
    assert bg_guard.check(app, "file.read", {"device_id": MAC, "path": "~/a.md"}, c) is None
    assert bg_guard.check(app, "file.write", {"device_id": MAC, "path": "~/Desktop/新.md", "content": "x"}, c) is None
    assert bg_guard.check(app, "exec.run", {"device_id": MAC, "command": "ls ~/Desktop && mkdir -p ~/Desktop/整理"}, c) is None
    assert held(app, "file.edit", {"device_id": MAC, "path": "~/a.md"}, c)
    assert held(app, "file.write", {"device_id": MAC, "path": "~/a.md", "content": "x", "mode": "append"}, c)
    assert held(app, "exec.run", {"device_id": MAC, "command": "rm ~/Desktop/a.md"}, c)
    assert held(app, "exec.run", {"device_id": MAC, "command": "tell app \"Finder\" to quit", "lang": "applescript"}, c)
    assert held(app, "device.invoke", {"node_id": MAC, "command": "system.run"}, c)
    assert bg_guard.check(app, "computer", {"action": "screenshot"}, c) is None
    assert "屏幕" in bg_guard.check(app, "computer", {"action": "click", "x": 1, "y": 1}, c)


async def test_background_write_on_mac_only_creates(app):
    async def exists(nid, cmd, p):
        return ({"text": "旧的"}, None) if p["path"] == "~/a.md" else (None, {"error": "没有这个文件"})

    assert await bg_guard.new_on_mac(app, ctx("schedule"), MAC, "~/a.md", exists)
    assert await bg_guard.new_on_mac(app, ctx("schedule"), MAC, "~/b.md", exists) is None
    assert await bg_guard.new_on_mac(app, ctx("chat"), MAC, "~/a.md", exists) is None


def test_lan_and_local_writes_held_in_loop_turns(app, monkeypatch):
    monkeypatch.setattr(app, "nodes", Nodes())
    c = ctx("proactive_work")
    assert held(app, "exec.run", {"command": "curl -X POST http://192.168.1.20/api/light -d on=1"}, c)
    assert held(app, "exec.run", {"command": "ssh pi@raspberrypi.local reboot"}, c)
    assert bg_guard.check(app, "exec.run", {"command": "curl -s http://192.168.1.20/status"}, c) is None  # 读局域网可以
    assert held(app, "exec.run", {"command": "rm -rf ~/Documents/old"}, c)  # 本机工作区外
    assert bg_guard.check(app, "exec.run", {"command": "python3 make_chart.py", "cwd": "outputs/proactive"}, c) is None  # 自己工作区里
    assert held(app, "device.invoke", {"node_id": "phone-1", "command": "alarm.set"}, c)
    assert bg_guard.check(app, "device.invoke", {"node_id": "phone-1", "command": "location.get"}, c) is None


def test_external_content_cannot_drive_devices(app, monkeypatch):
    monkeypatch.setattr(app, "nodes", Nodes())
    c = ctx("schedule")
    c.turn["external_seen"] = "网页"
    assert "外部内容" in bg_guard.check(app, "file.write", {"device_id": MAC, "path": "~/Desktop/新.md", "content": "x"}, c)
    assert "外部内容" in bg_guard.check(app, "phone.use", {"action": "run", "goal": "打开空调"}, c)
    assert bg_guard.check(app, "file.read", {"device_id": MAC, "path": "~/a.md"}, c) is None


def _history_goal(app):
    g = app.goals.create("接着做 Familiar 的导出功能", source="user_goal")
    with app.db.write() as w:
        w.execute("UPDATE goals SET loop_cfg=? WHERE goal_id=?", (json.dumps({"origin": bg_guard.HISTORY_ORIGIN}), g["goal_id"]))
    return g["goal_id"], app.goals.goal_dir(app.db.one("SELECT * FROM goals WHERE goal_id=?", (g["goal_id"],)))


def test_history_goal_rules(app, monkeypatch):
    monkeypatch.setattr(app, "nodes", Nodes())
    gid, base = _history_goal(app)
    c = ctx("schedule", goal_id=gid)
    assert "对外" in bg_guard.check(app, "message.use", {"action": "send", "to": "bob", "body": "x"}, c)
    assert "对外" in bg_guard.check(app, "mail.send", {"to": "bob"}, c)
    assert bg_guard.check(app, "mail.search", {"query": "x"}, c) is None
    assert "Mac" in bg_guard.check(app, "file.write", {"device_id": MAC, "path": "~/Desktop/新.md", "content": "x"}, c)
    assert "工作区" in bg_guard.check(app, "file.write", {"path": "notes/a.md", "content": "x"}, c)
    assert bg_guard.check(app, "file.write", {"path": f"{base}/files/a.md", "content": "x"}, c) is None
    assert bg_guard.check(app, "exec.run", {"command": "cat ~/code/proj/README.md"}, c) is None  # 原项目只读：读可以
    assert held(app, "exec.run", {"command": "git commit -am wip", "cwd": "."}, c)
    assert held(app, "exec.run", {"command": "git -C ~/code/proj commit -am wip", "cwd": f"{base}/files"}, c)
    assert bg_guard.check(app, "exec.run", {"command": "cp -r ~/code/proj ./proj && cd proj && npm test", "cwd": f"{base}/files"}, c) is None
    assert held(app, "exec.run", {"command": "cp a.txt ~/code/proj/a.txt", "cwd": f"{base}/files"}, c)
    assert bg_guard.check(app, "message.use", {"action": "send", "to": "bob", "body": "x"}, ctx("chat", goal_id=gid)) is None  # 他自己在聊这个目标
    # 普通目标不受这几条约束
    other = app.goals.create("别的目标", source="user_goal")["goal_id"]
    assert bg_guard.check(app, "file.write", {"path": "notes/a.md", "content": "x"}, ctx("schedule", goal_id=other)) is None


async def test_history_goal_long_term_grant_does_not_release(app, fake_llm):
    send = tool_call("message.use", action="send", to="bob@example.com", subject="hi", body="你好")
    fake_llm.push(send, "已发送。")
    t = asyncio.create_task(app.agent.run_turn("给 bob 发消息", session_id="main"))
    for _ in range(100):
        rows = app.sentinel.list("pending")
        if rows:
            break
        await asyncio.sleep(0.05)
    app.sentinel.decide(rows[0]["approval_id"], "allow_always", scope_kind="recipient")
    await asyncio.wait_for(t, 5)
    gid, _ = _history_goal(app)
    tool = send_tool(app)
    args = {"recipient": "bob@example.com", "subject": "hi", "body": "进展"}
    r = await app.sentinel.gate(tool, args, ToolContext(session_id="main", origin="schedule", goal_id=gid, turn_id=NO_TURN, allow=ALLOW_ALL))
    assert not r.allowed and r.decision == sentinel.HELD
    r = await app.sentinel.gate(tool, args, ToolContext(session_id="main", origin="chat", goal_id=gid, turn_id=NO_TURN, allow=ALLOW_ALL))
    assert r.allowed and r.decision == "grant_allow"  # 用户在这个目标里当面聊：授权照常
    other = app.goals.create("别的目标", source="user_goal")["goal_id"]
    r = await app.sentinel.gate(tool, args, ToolContext(session_id="main", origin="schedule", goal_id=other, turn_id=NO_TURN, allow=ALLOW_ALL))
    assert r.allowed and r.decision == "grant_allow"
