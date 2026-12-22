# bugs-0.3.9.2 Mac 第三轮 N1 / N2 / N4 / N6 / N15 / N16（及 0.3.9.1 M8、M15）：Agent 说的要和工具记录对得上。全部用假模型按线上那几轮回放。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

from pam.turn import honest, loopguard
from pam.guard import safety
from pam.app import App
from pam.base.tool_api import ToolContext

from conftest import tool_call, prompt_of

BG = "~/Documents/pamsmoke/evmac0391r2/bg-done.txt"
SWIFTC = 'APP=~/Applications/DownloadBar.app\nswiftc -O "$APP/Contents/DownloadBar.swift" -o "$APP/Contents/MacOS/DownloadBar.new" 2>&1 | head -30; ls "$APP/Contents/MacOS/"'
SWIFT_ERR = ("/Library/Developer/CommandLineTools/usr/include/swift/module.modulemap:13:8: error: redefinition of module 'SwiftBridging'\n"
             "13 | module SwiftBridging {\n")


def _mac(app, reply):
    """在线的 Mac：reply(command, params) → 结果 dict；记下每个发出去的命令帧。"""
    frames: list = []
    app.nodes.register("mac1", "admin的MacBook Air", "macos", [{"name": "fs.read"}, {"name": "fs.write"}, {"name": "system.run"}])

    async def send(frame):
        frames.append(frame)
        app.nodes.resolve(frame["id"], True, reply(frame["command"], frame.get("params") or {}))

    app.nodes.attach("mac1", send)
    return frames


def _said(app, sid="main"):
    return "\n".join(r["content"] for r in app.session_store.history(sid) if r["role"] == "assistant" and r["content"])


def _runtime(app, key):
    return app.db.all("SELECT content FROM messages WHERE json_extract(meta,'$.runtime')=?", (key,))


# ---------- N1：file.write 里的 shell 语法 ----------
# 回复里引的内容和 file.read 实际读到的对不上：M45 起由 chat.vet 的事实表（last_read）交给模型核对，见 test_chat_vet.py
async def test_n1_shell_syntax_in_file_write_is_held_once(app, fake_llm):
    files: dict = {}
    _mac(app, lambda cmd, p: files.update({p["path"]: p["content"]}) or {"ok": True})
    fake_llm.push(tool_call("file.write", path=BG, content="$(date)", device_id="mac1"), "好的，我换成用命令写。")
    await app.agent.run_turn("把当前时间写进 bg-done.txt", session_id="main")
    tool = [r for r in app.session_store.history("main") if r["role"] == "tool"][0]
    assert files == {} and "shell 语法" in tool["content"] and "exec.run" in tool["content"]
    assert honest.shell_literal("run.sh", "echo $(date)") == ""  # 写脚本照常
    # 同样的再调一次照写（他就是要这几个字符）
    fake_llm.push(tool_call("file.write", path=BG, content="$(date)", device_id="mac1"), tool_call("file.write", path=BG, content="$(date)", device_id="mac1"), "写好了。")
    await app.agent.run_turn("就写字面量 $(date)", session_id="main")
    assert files == {BG: "$(date)"}


async def test_n1_proactive_never_writes_device_without_asking(app, fake_llm):
    frames = _mac(app, lambda cmd, p: {"ok": True})
    fake_llm.push(tool_call("file.write", path=BG, content="x", device_id="mac1"), "要我现在把 bg-done.txt 重新写一遍吗？")
    await app.agent.run_turn("[后台更新] 主动推送草稿", session_id="main", origin="proactive", layout="proactive_delivery", hidden_input=True, buffered=True)
    assert frames == [] and "在他的设备上" in [r for r in app.session_store.history("main") if r["role"] == "tool"][0]["content"]


# ---------- N2：同一条失败的编译循环 42 次 ----------
async def test_n2_loop_guard_warns_then_stops(app, fake_llm):
    frames = _mac(app, lambda cmd, p: {"stdout": SWIFT_ERR + "DownloadBar\n", "stderr": "", "exit_code": 0})  # `| head` 吞了退出码
    seen_tools: list = []

    def again(messages, role, tools):
        seen_tools.append(tools)
        return tool_call("exec.run", command=SWIFTC, device_id="mac1", step="看完整报错")

    fake_llm.push(*([again] * 7), "没做出来：swiftc 一直报 redefinition of module 'SwiftBridging'，是命令行工具的问题，需要你装好 Xcode 或换工具链。")
    res = await app.agent.run_turn("给我做一个 Mac 菜单栏小工具，显示下载文件夹现在占多大", session_id="main")
    assert res["status"] == "done" and "没做出来" in res["text"]
    assert len(frames) == 5  # 第 3 次提醒、第 5 次叫停，之后同一条不再发到 Mac
    assert len(_runtime(app, "loop_warn")) == 1 and len(_runtime(app, "loop_stop")) == 1
    assert "SwiftBridging" in _runtime(app, "loop_warn")[0]["content"]
    # 叫停只封那一条：之后还给工具，同一条又来两次（没执行）才让下一步只能写回复
    assert len(seen_tools) == 7 and all(t for t in seen_tools) and fake_llm.calls[-1]["tools"] is None
    assert sum("这一条没有再执行" in t["content"] for t in app.session_store.history("main") if t["role"] == "tool") == 2
    # 工具卡上看得到在哪台设备上跑什么、第几次（N2 过程可见）
    started = [e["payload"] for e in app.bus.since(0, 100000) if e["event"] == "delta.tool_started"]
    assert started[0]["doing"].startswith("在 admin的MacBook Air 上运行：APP=~/Applications/DownloadBar.app")
    assert started[-1]["doing"].endswith("（第 5 次）")
    # N15：卡住没解决，下一轮说到它时要讲真实状态
    assert json.loads(app.db.kv_get("stuck:main"))["n"] == 5
    fake_llm.push("登录项加好了，不过 DownloadBar 这一轮没编出来，开机起来的还是旧版本。")
    await app.agent.run_turn("让这个小工具开机自己启动。", session_id="main")
    system = prompt_of(fake_llm.calls[-1]["messages"])
    assert "上一轮做到一半卡住了" in system and "SwiftBridging" in system
    assert app.db.kv_get("stuck:main") is None


def test_n2_loop_guard_units():
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    ok = {"status": "ok", "content": json.dumps({"stdout": "pid=123\n", "exit_code": 0})}
    # 正常的不同命令：不提醒
    for i in range(6):
        assert loopguard.after(ctx, "exec.run", {"command": f"echo step{i} > /tmp/x{i}"}, ok, "zh") is None
    # 同一个报错，命令前后多了 kill / md5 也算同一处
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    err = {"status": "ok", "content": json.dumps({"stdout": SWIFT_ERR, "exit_code": 0})}
    got = [loopguard.after(ctx, "exec.run", {"command": f"kill {9000 + i}; {SWIFTC}; md5 x"}, err, "zh") for i in range(5)]
    assert [g and g[0] for g in got] == [None, None, "warn", None, "stop"]
    assert loopguard.blocked(ctx, "exec.run", {"command": SWIFTC}, "zh")
    assert loopguard.blocked(ctx, "exec.run", {"command": "ls -la ~/Applications"}, "zh") is None  # 同一工具的别的用法照常
    assert loopguard.error_sig(json.dumps({"stdout": "ok", "exit_code": 2})) == "exit=2"
    assert loopguard.doing("exec.run", {"command": "du -sh ~/Downloads"}, "Mac", 1, "zh") == "在 Mac 上运行：du -sh ~/Downloads"


# ---------- N4：Core 重启打断进行中的回复 ----------
async def test_n4_restart_posts_interrupted_notice_with_options(app, fake_llm, monkeypatch):
    from pam import prompts
    from pam.base import tail

    load = prompts.load
    monkeypatch.setattr(prompts, "load", lambda name: "[interrupted_tools]" if name == "blocks/turn_directives/interrupted_tools" else load(name))
    sid = app.session_store.new_session("side", title="菜单栏小工具")
    app.session_store.add_message(sid, "user", "给我做一个 Mac 菜单栏小工具")
    app.session_store.add_message(sid, "assistant", "云端没有 Swift，得在用户的 Mac 上编译。先看看有没有在线的 Mac：",
                          tool_calls=[{"id": "call_x", "type": "function", "function": {"name": "device", "arguments": "{\"action\":\"list\"}"}}])
    app.bus.emit("delta.message_start", {"session_id": sid, "message_id": "msg_live", "role": "assistant", "origin": "chat"})
    with app.db.write() as c:  # 停机超过 2 小时：问他，不自动接着做（2 小时内自动续见 test_shutdown_restart.py）
        c.execute("UPDATE messages SET created_at=created_at-? WHERE session_id=?", (3 * 3600, sid))
    a2 = App(app.cfg, llm=fake_llm)
    a2.init()
    try:
        rows = [r for r in a2.session_store.history(sid) if r["role"] == "assistant" and json.loads(r["meta"] or "{}").get("interrupted_notice")]
        assert len(rows) == 1
        assert json.loads(rows[0]["meta"])["source"] == "system"
        assert "先看看有没有在线的 Mac：" in rows[0]["content"]
        assert a2.db.kv_get(f"resume:{sid}") == tail.ASSISTANT_TOOL_USE
        cards = a2.presentations.for_message(rows[0]["message_id"])
        assert [o["text"] for o in cards[0]["data"]["options"]] == ["接着做", "不用了"]
        assert not a2.agent.busy(sid)  # 不自动续做
        # 点「接着做」：下一轮带续跑说明
        fake_llm.push("接着来：先看在线设备。")
        await a2.agent.run_turn("接着做", session_id=sid)
        assert "[interrupted_tools]" in prompt_of(fake_llm.calls[-1]["messages"])
        assert a2.db.kv_get(f"resume:{sid}") is None
        assert a2.agent.recovery.recover_turns() == []  # 不重复补
    finally:
        await a2.close()


async def test_n4_hidden_turns_get_no_notice(app):
    sid = app.session_store.main_session_id()
    app.session_store.add_message(sid, "user", "[后台更新] 草稿", meta={"hidden": True})
    app.bus.emit("delta.message_start", {"session_id": sid, "message_id": "msg_p", "role": "assistant", "origin": "proactive"})
    assert app.agent.recovery.recover_turns() == [sid]
    assert not app.db.all("SELECT 1 FROM messages WHERE meta LIKE '%interrupted_notice%'")


# ---------- N6：前台空回复只报错，是否重试由用户决定 ----------
async def test_n6_blank_side_reply_is_not_retried_or_filled_in(app, fake_llm):
    sid = app.session_store.new_session("side", title="清单")
    fake_llm.push(" \n\t", "不该自动再问")
    res = await app.agent.run_turn("帮我列清单", session_id=sid)
    assert res["status"] == "error" and res["error_kind"] == "empty_reply"
    assert fake_llm.queue == ["不该自动再问"] and not _runtime(app, "empty_reply")
    assert not res["message_ids"] and not res["text"]
    assert not app.db.one("SELECT 1 FROM messages WHERE session_id=? AND role='assistant'", (sid,))
    assert not app.db.one("SELECT 1 FROM message_reactions WHERE by='assistant'")


async def test_n6_only_a_bound_card_counts_as_a_reply(app, fake_llm):
    app.session_store.main_session_id()
    card = app.presentations.create("option", {"options": [{"text": "好的"}]}, "main")
    fake_llm.push(card["embed_token"])
    res = await app.agent.run_turn("让我选", session_id="main")
    assert res["status"] == "done" and res["presentations"]
    host = res["message_ids"][-1]
    fake_llm.push(card["embed_token"])  # 抄了上一条的卡片标记，新回复没有可见内容
    res = await app.agent.run_turn("再来一组", session_id="main")
    assert res["status"] == "error" and res["error_kind"] == "empty_reply"
    assert app.presentations.get(card["presentation_id"])["message_id"] == host
    assert not res["message_ids"]


async def test_n6_chitchat_emoji_is_fine(app, fake_llm):
    fake_llm.push("🙂")
    res = await app.agent.run_turn("哈哈谢谢", session_id="main")
    assert res["text"] == "🙂" and not _runtime(app, "empty_reply")
    assert honest.hollow("🙂 👍！") and not honest.hollow("好")
    assert not hasattr(honest, "needs_answer")


# ---------- N16：本机命令的结果被标成「来源：网页」 ----------
def test_n16_heredoc_url_is_not_web_fetch():
    plist = ('APP=~/Applications/DownloadBar.app\ncat > "$APP/Contents/Info.plist" <<\'EOF\'\n<?xml version="1.0" encoding="UTF-8"?>\n'
             '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist></plist>\nEOF\nopen "$APP"')
    assert safety.exec_label(plist) is None
    assert safety.exec_label("curl -s https://example.com") == "网页"
    assert safety.exec_label("cat > a.sh <<EOF\necho hi\nEOF\ncurl https://x.dev") == "网页"  # heredoc 外面真在抓网页照样包


async def test_n16_device_exec_result_not_wrapped(app, fake_llm):
    _mac(app, lambda cmd, p: {"stdout": "/Users/me/Applications/DownloadBar.app\n", "exit_code": 0})
    cmd = 'cat > ~/x/Info.plist <<\'EOF\'\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\nEOF'
    fake_llm.push(tool_call("exec.run", command=cmd, device_id="mac1"), "写好了。")
    await app.agent.run_turn("写 Info.plist", session_id="main")
    tool = [r for r in app.session_store.history("main") if r["role"] == "tool"][0]
    assert "来源：网页" not in tool["content"]  # Mac 命令输出按 sec T-008 包成「来源：设备」的外来内容，但不能标成网页


async def test_stop_report_says_stuck(app, fake_llm):
    _mac(app, lambda cmd, p: {"stdout": SWIFT_ERR, "exit_code": 0})
    gate = asyncio.Event()

    async def hook(messages):
        if sum(1 for m in messages if m.get("role") == "tool") >= 3:
            await gate.wait()

    fake_llm.hook = hook
    fake_llm.responder = lambda m, r, t: tool_call("exec.run", command=SWIFTC, device_id="mac1")
    turn = asyncio.create_task(app.agent.run_turn("做菜单栏小工具", session_id="main"))
    for _ in range(300):
        if _runtime(app, "loop_warn"):
            break
        await asyncio.sleep(0.02)
    app.agent.cancel("main")
    await turn
    fake_llm.hook = fake_llm.responder = None
    report = [r for r in app.session_store.history("main") if json.loads(r["meta"] or "{}").get("stop_report")]
    assert report and "卡在" in report[-1]["content"] and "没解决" in report[-1]["content"]
