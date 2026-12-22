# 漏填 action 的兜底：参数认得出动作就直接执行（线上近 14 天 file / exec / memory 约 250 次「缺少 action」，几乎都是 exec{command}、file{path}、
# file{read:{…}} 这几种形状）；认不出（歧义、没有依据）仍报「缺少 action，可选：…」。另：调了按需加载却没加载的组，先替他加载。
# 跑：cd core && uv run pytest tests/test_action_infer.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import json

from pam.store.db import new_id
from pam.base.tool_api import ToolContext, infer_action


def _tool(app, name):
    return app.tools._tools[name]


# ---- 推断规则（纯函数）----

def test_infer_from_params_that_only_one_action_takes(app):
    f, e, m, w = (_tool(app, n) for n in ("file", "exec", "memory", "web_fetch"))
    assert infer_action(e, {"command": "ls"}) == "run"
    assert infer_action(e, {"command": "ls", "device_id": "mac-1", "step": "看目录", "yield_ms": 100}) == "run"
    assert infer_action(f, {"path": "a.md"}) == "read"  # 只有 path：读（写和改还要 content / old_string）
    assert infer_action(f, {"path": "a.md", "offset": 3, "limit": 5}) == "read"
    assert infer_action(f, {"path": "a.md", "content": "x"}) == "write"
    assert infer_action(f, {"path": "a.md", "old_string": "a", "new_string": "b"}) == "edit"
    assert infer_action(m, {"queries": ["a"], "top_k": 3}) == "search"
    assert infer_action(w, {"url": "https://example.com"}) == "open"


def test_infer_from_action_name_used_as_param_name(app):
    f, e, m = _tool(app, "file"), _tool(app, "exec"), _tool(app, "memory")
    assert infer_action(f, {"read": {"path": "a.md"}}) == "read"
    assert infer_action(m, {"search": "咖啡", "top_k": 3}) == "search"
    assert infer_action(e, {"run": "ls", "device_id": "x"}) == "run"


def test_infer_refuses_when_ambiguous_or_no_evidence(app):
    f, e = _tool(app, "file"), _tool(app, "exec")
    assert infer_action(f, {}) == ""  # 什么参数都没有：不替他挑
    assert infer_action(f, {"device_id": "mac-1", "step": "读"}) == ""  # 只有各动作通用的参数
    assert infer_action(f, {"mode": "append"}) == ""  # mode 只有 write 认，但必填的 path / content 都没给：不当成 write
    assert infer_action(e, {"proc_id": "p1"}) == ""  # poll / log / kill 都认 proc_id
    assert infer_action(f, {"read": {}, "write": {}}) == ""  # 两个动作名同时出现
    assert infer_action(f, {"path": "a.md", "bogus": 1}) == ""  # 有认不得的参数：不猜


def test_action_name_that_is_also_a_param_name_is_never_taken_as_the_action(app):
    """artifact 有动作 version，version 又是 version / revert 动作的参数：键 version 是参数不是动作名，不能因它认成 version 动作；两个动作都收的参数组合是歧义，不猜。"""
    art = _tool(app, "artifact")
    assert "version" in art.actions and any("version" in (a.params or {}) for a in art.actions.values())
    assert infer_action(art, {"version": 2}) == ""
    assert infer_action(art, {"artifact_id": "a1", "version": 2}) == ""  # version（看某一版）和 revert（换回某一版）都收这两个参数：有歧义不猜，尤其不替他挑有后果的 revert


def test_explicit_action_is_never_overridden(app):
    f = _tool(app, "file")
    assert app.tools.fill_action("file", {"action": "write", "path": "a", "content": "b"}) == {"action": "write", "path": "a", "content": "b"}
    assert app.tools.fill_action("file.read", {"path": "a"}) == {"path": "a"}  # 名字里已经有动作
    assert app.tools.fill_action("file", {"path": "a"}) == {"path": "a", "action": "read"}
    assert app.tools.fill_action("file", {"read": {"path": "a", "limit": 2}}) == {"path": "a", "limit": 2, "action": "read"}
    assert app.tools.fill_action("memory", {"search": "咖啡"}) == {"queries": ["咖啡"], "action": "search"}  # queries 是数组：字符串包成一项
    assert app.tools.fill_action("exec", {"run": "ls"}) == {"command": "ls", "action": "run"}
    assert app.tools.fill_action("file", {"mode": "append"}) == {"mode": "append"}
    assert f.actions  # 保持引用，避免被误当成未使用


# ---- 走 exec_tool 的完整路径 ----

async def test_file_with_only_path_reads_through_exec_tool(app):
    (app.cfg.workspace / "note.txt").write_text("你好\n", encoding="utf-8")
    out = await app.tool_executor.exec_tool(new_id("call"), "file", {"path": "note.txt"}, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "msg")
    assert out["status"] == "ok", out
    assert out["name"] == "file.read" and "你好" in out["content"]


async def test_exec_with_only_command_runs_through_exec_tool(app):
    out = await app.tool_executor.exec_tool(new_id("call"), "exec", {"command": "echo pam-infer"}, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "msg")
    assert out["status"] == "ok", out
    assert out["name"] == "exec.run" and "pam-infer" in out["content"]


async def test_file_read_nested_under_action_name_through_exec_tool(app):
    (app.cfg.workspace / "n2.txt").write_text("嵌套写法\n", encoding="utf-8")
    out = await app.tool_executor.exec_tool(new_id("call"), "file", {"read": {"path": "n2.txt"}}, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "msg")
    assert out["status"] == "ok", out
    assert "嵌套写法" in out["content"]


async def test_inferred_write_still_goes_through_the_same_gates(app):
    """推断出 write 以后和写明 action 一样：过同一道审批闸，不因为没写 action 就绕开。"""
    ctx = ToolContext("main", origin="proactive", turn_id=NO_TURN, allow=ALLOW_ALL)  # 主动消息那一轮 file.write 不下发、不执行
    out = await app.tool_executor.exec_tool(new_id("call"), "file", {"path": "x.md", "content": "hi"}, ctx, "msg")
    assert out["status"] == "error" and "主动消息" in out["content"]
    assert not (app.cfg.workspace / "x.md").exists()


async def test_still_missing_action_lists_options_when_it_cannot_be_inferred(app):
    out = await app.tool_executor.exec_tool(new_id("call"), "file", {}, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "msg")
    assert out["status"] == "error"
    err = json.loads(out["content"])["error"]
    assert "file 缺少 action，可选：" in err and "read" in err and "write" in err


# ---- 调了按需加载却没加载的组 ----

async def test_calling_unloaded_deferred_tool_loads_group_and_returns_usage(app):
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    assert "skill_install" not in app.tools.loaded(app, "main")
    out = await app.tool_executor.exec_tool(new_id("call"), "skill_install", {}, ctx, "msg")  # 没带参数、也没看到 schema
    assert out["status"] == "error"
    assert "skill_install" in app.tools.loaded(app, "main")  # 下一步起带完整 schema
    assert "缺参数" in json.loads(out["content"])["error"]


async def test_calling_unloaded_deferred_tool_with_full_args_still_runs(app):
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    out = await app.tool_executor.exec_tool(new_id("call"), "connector_search", {"query": "邮件"}, ctx, "msg")
    assert out["status"] == "ok", out
    assert "connector_search" in app.tools.loaded(app, "main")


async def test_resident_tools_and_non_lazy_audiences_are_not_touched(app):
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    await app.tool_executor.exec_tool(new_id("call"), "skill_search", {"query": "邮件"}, ctx, "msg")
    assert app.tools.loaded(app, "main") == set()
    wf = ToolContext("wf:r1", origin="workflow", audience="worker", turn_id=NO_TURN, allow=ALLOW_ALL)
    await app.tool_executor.exec_tool(new_id("call"), "skill_install", {}, wf, "msg")
    assert app.tools.loaded(app, "wf:r1") == set()


def test_single_action_tools_do_not_require_action_but_multi_action_tools_still_do(app):
    for n in ("tool_search", "todo", "brief", "feedback"):
        p = app.tools._tools[n].parameters
        assert "required" not in p and len(p["properties"]["action"]["enum"]) == 1, n
        assert app.tools.get(n, {}).action == p["properties"]["action"]["enum"][0]  # 没写 action 也绑得上
    for n in ("file", "exec", "memory", "web_fetch"):
        assert app.tools._tools[n].parameters["required"] == ["action"]
