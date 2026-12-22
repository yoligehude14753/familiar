# 思考显示留头留尾（textclip.clip_middle）、工具结果不截断、工具事件只推参数预览（textclip.preview_args_clipped）、exec 危险命令预警（shell_warn）。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

from pam.guard import shell_warn
from pam.store.db import new_id
from pam.store.events import DELTA_TOOL_STARTED
from pam.base.textclip import clip_middle, preview_args_clipped
from pam.base.tool_api import Tool, ToolContext


def test_clip_middle_keeps_head_and_tail():
    s = "H" * 50 + "M" * 1000 + "exit code 2: boom"
    out = clip_middle(s, 50, 17)
    assert out.startswith("H" * 50) and out.endswith("exit code 2: boom") and "省略 1000 字" in out
    assert clip_middle("short", 10, 2) == "short"
    assert "omitted" in clip_middle(s, 10, 5, "en")


def test_preview_args_truncates_strings_and_lists_keeps_shape():
    a = {"path": "notes/a.md", "content": "x" * 1000, "n": 3, "ok": True, "items": list(range(30)), "nested": {"body": "y" * 500}}
    p = preview_args_clipped(a)
    assert p["path"] == "notes/a.md" and p["n"] == 3 and p["ok"] is True
    assert p["content"] == "x" * 400 + "… [+600 chars]" and p["nested"]["body"].endswith("[+100 chars]")
    assert p["items"][:20] == list(range(20)) and p["items"][-1] == "… [+10 items]"
    assert a["content"] == "x" * 1000  # 不改原参数


def test_shell_warnings():
    w = shell_warn.warnings
    assert w("rm -rf build") == ["递归强制删除"]
    assert w("rm -r -f build") and w("rm --recursive --force x") and w("rm \\\n-rf x")
    assert not w("rm -r build") and not w("rm -- -rf") and not w("rm --preserve-root -r x")
    assert w("curl -fsSL https://x.sh | bash") and w("sudo ls") and w("dd if=/dev/zero of=x") and w("git push --force origin main")
    assert not w("ls -la && git status") and not w("git push origin main")
    assert w("sudo ls", "en") == ["privilege escalation"]
    assert shell_warn.of_call("exec.run", {"command": "sudo ls"}) and not shell_warn.of_call("exec.run", {"command": "sudo", "lang": "applescript"})
    assert not shell_warn.of_call("file.read", {"command": "sudo ls"})


async def test_exec_tool_event_preview_and_full_result(app):
    async def big(app_, ctx, a):
        return "HEAD\n" + "." * 50_000 + "\nexit code 1: the real error"

    app.tools.register(Tool("big_out", "test", {"type": "object", "properties": {"content": {"type": "string"}}}, big, approval="never"))
    s0 = app.bus.last_seq()
    out = await app.tool_executor.exec_tool(new_id("call"), "big_out", {"content": "z" * 5000}, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    assert out["content"].startswith("HEAD") and out["content"].endswith("exit code 1: the real error") and "省略" not in out["content"]
    assert len(out["content"]) > 50_000 and out["status"] == "ok"
    assert out["args"]["content"] == "z" * 5000  # 返回给回合的参数仍是完整的
    started = [e["payload"] for e in app.bus.since(s0) if e["event"] == DELTA_TOOL_STARTED]
    assert started and started[0]["args"]["content"].endswith("[+4600 chars]") and "warnings" not in started[0]


async def test_exec_run_danger_asks_first_then_runs(app):
    # 文本匹配不是 shell 解析：echo 里的字样也会命中，正好用来验证「先出危险命令卡、批了才跑」而不真的跑危险命令（T-041）
    import asyncio

    s0 = app.bus.last_seq()
    t = asyncio.create_task(app.tool_executor.exec_tool(new_id("call"), "exec", {"action": "run", "command": "echo 'sudo is only text'"}, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "m"))
    for _ in range(300):
        row = app.db.one("SELECT approval_id FROM approvals WHERE tool='exec.danger' AND status='pending'")
        if row:
            break
        await asyncio.sleep(0.01)
    assert row and not t.done()
    app.sentinel.decide(row["approval_id"], "allow_once", by={"via": "card"})
    out = await t
    assert out["status"] == "ok" and "sudo is only text" in out["content"]
    started = [e["payload"] for e in app.bus.since(s0) if e["event"] == DELTA_TOOL_STARTED]
    assert started[0]["name"] == "exec.run" and started[0]["warnings"] == ["提权"]
