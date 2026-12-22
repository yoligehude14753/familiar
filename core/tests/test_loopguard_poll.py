# T-164 防打转不把正常轮询和翻页当成原地重复；叫停只封住重复的那个调用、不封整个工具。
# 用法：cd core && uv run pytest tests/test_loopguard_poll.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import json

from pam.turn import loopguard
from pam.base.tool_api import ToolContext

RUNNING = {"status": "ok", "content": json.dumps({"status": "running", "output": "error: retrying download (attempt 3)\n"})}


def test_polling_same_result_is_not_a_loop():
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    for _ in range(10):  # 等后台命令：结果一样、输出里还带 error 字样
        assert loopguard.after(ctx, "exec.poll", {"proc_id": "p1"}, RUNNING, "zh") is None
    assert not (ctx.turn.get("loop") or {}).get("hist")


def test_polling_that_itself_fails_still_counts():
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    gone = {"status": "error", "content": json.dumps({"error": "没有这个后台进程 p1"})}
    got = [loopguard.after(ctx, "exec.poll", {"proc_id": "p1"}, gone, "zh") for _ in range(5)]
    assert [g and g[0] for g in got] == [None, None, "warn", None, "stop"]


def test_paging_is_not_a_repeat():
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    page = {"status": "ok", "content": json.dumps({"stdout": "Error: 订单 #12 退款失败\n"})}  # 每页内容里都有失败字样
    for i in range(1, 9):
        assert loopguard.after(ctx, "device.invoke", {"command": "message.search", "params": {"query": "退款", "page": i}}, page, "zh") is None
    for i in range(8):
        assert loopguard.after(ctx, "browser.read", {"tab": "t1", "offset": i * 4000}, page, "zh") is None


def test_stop_only_blocks_the_repeated_call():
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    err = {"status": "ok", "content": json.dumps({"stdout": "fatal: repository not found", "exit_code": 128})}
    got = [loopguard.after(ctx, "exec.run", {"command": "git clone https://example.com/a.git"}, err, "zh") for _ in range(5)]
    assert got[-1][0] == "stop"
    assert loopguard.blocked(ctx, "exec.run", {"command": "git clone https://example.com/a.git"}, "zh")
    assert loopguard.blocked(ctx, "exec.run", {"command": "ls ~/projects"}, "zh") is None
    assert loopguard.blocked(ctx, "file.read", {"path": "notes.md"}, "zh") is None
    assert not ctx.turn.get("force_last")
    loopguard.blocked(ctx, "exec.run", {"command": "git clone https://example.com/a.git"}, "zh")
    assert ctx.turn.get("force_last")  # 被封的那条又来了两次：下一步只能写回复
