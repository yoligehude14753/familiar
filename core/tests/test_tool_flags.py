# M56 快照：工具三个属性（只读 / 结果易变 / 主动场景先问）原来是回合代码里的三张手写名字表，现在各工具注册时自己声明。
# 下面三张表是改前的内容（turn_tools.READ_ONLY / VOLATILE_READS / PROACTIVE_ASK_FIRST、honest._SAFE_PREFIX 原样），
# 每个注册的工具和动作读出来的属性必须与它们逐一相等。
# 用法：cd core && uv run pytest tests/test_tool_flags.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

OLD_READ_ONLY = {
    "annual_report.usage", "annual_report.latest",
    "artifact.actions", "artifact.inspect", "artifact.list", "artifact.status", "browser.open", "browser.search", "chat.list", "chat.list_sessions",
    "chat.read", "chat.read_messages", "comm.list", "comm.read", "connector_search", "context.explain_run", "context.fetch", "context.notifications",
    "cron.list", "cron.runs", "cron.status", "cron.view", "device.describe", "device.list", "device.state", "exec.list", "exec.log", "feed.get",
    "feed.get_brief", "feed.list", "feed.prompt_get", "feed.search", "feed.status", "feed.unit_list", "file.read", "goal.get", "goal.list",
    "goal.search", "idea.get", "idea.list", "idea.list_starters", "idea.search", "memory.explain", "memory.get", "memory.search",
    "pam.connector_search", "pam.context_fetch", "pam.memory_explain", "pam.memory_get", "pam.memory_search", "pam.read", "pam.run_explain",
    "pam.skill_search", "permissions.history", "permissions.list_active", "permissions.list_pending", "proactivity.read", "skill_search",
    "subagent.list", "tracking.get", "tracking.list", "tracking.search", "trash.list", "user_goal.get", "user_goal.list", "web_fetch.cite",
    "web_fetch.find", "web_fetch.open", "web_search", "workflow.list", "workflow.runs", "workflow.view",
    # 2026-12-15 材料面新增的两个只读动作（列出已收进来的录音 / 视频 / 附件、读其中一条的正文；见 review/consult/fix-media-reachable.md）
    "context.media_list", "context.media_read",
}
OLD_VOLATILE = {
    "artifact.status", "context.notifications", "cron.runs", "cron.status", "device.list", "device.state", "exec.list", "exec.log", "feed.status",
    "permissions.list_pending", "subagent.list", "workflow.runs",
    "context.media_list",  # 材料列表跟着后台识别进度变（还排着 / 转完了），轮询要看新结果
}
OLD_ASK_FIRST = (
    "artifact.create_file", "artifact.create_web", "artifact.create_app", "artifact.edit", "artifact.revert", "artifact.invoke", "artifact.export",
    "widget.html", "file.write", "file.edit",
)
OLD_SAFE_PREFIX = ("chat.react", "avatar.", "nothing_to_do", "pam.nothing_to_do", "memory.", "tool_search", "todo.")


# 改前表里写着、但现在不是注册的工具或动作的名字：原 tool_aliases.LEGACY 的旧名（对照表已删，认不得了）。新增名字落进这里要有理由
LEGACY_GONE = {
    "pam.read", "pam.memory_search", "pam.memory_get", "pam.memory_explain", "pam.skill_search", "pam.connector_search", "pam.context_fetch", "pam.run_explain",
    "user_goal.list", "user_goal.get", "feed.unit_list", "feed.prompt_get", "chat.read_messages", "chat.list_sessions",
}


def _displays(reg):
    out = []
    for t in reg.all():
        out += [f"{t.name}.{n}" for n in t.actions] if t.actions else [t.name]
    return out


def test_every_registered_tool_matches_the_old_tables(app):
    """每个注册的工具和动作：只读 / 结果易变 / 主动先问 / 有后果，读出来的和改前三张表、前缀逐一相等。"""
    from pam.turn import honest

    reg = app.tools
    shown = _displays(reg)
    assert len(shown) > 100  # 确实把全部工具展开了
    for d in shown:
        assert reg.trait(d, "read_only") == (d in OLD_READ_ONLY), d
        assert reg.trait(d, "volatile_read") == (d in OLD_VOLATILE), d
        assert reg.trait(d, "proactive_ask_first") == (d in OLD_ASK_FIRST), d
        assert honest.acting(reg, d) == (d not in OLD_READ_ONLY and not d.startswith(OLD_SAFE_PREFIX)), d


def test_old_table_names_resolve_or_are_known_gone(app):
    reg = app.tools
    named = OLD_READ_ONLY | OLD_VOLATILE | set(OLD_ASK_FIRST)
    assert {n for n in named if reg.resolve(n)[0] is None} == LEGACY_GONE
    for n in named - LEGACY_GONE:  # 仍认得的名字（含 browser.search / browser.open 这两个注册着的别名）：属性也一样
        assert reg.trait(n, "read_only") == (n in OLD_READ_ONLY), n
        assert reg.trait(n, "volatile_read") == (n in OLD_VOLATILE), n
        assert reg.trait(n, "proactive_ask_first") == (n in OLD_ASK_FIRST), n


def test_volatile_reads_are_read_only(app):
    volatile = [d for d in _displays(app.tools) if app.tools.trait(d, "volatile_read")]
    assert volatile
    for d in volatile:
        assert app.tools.trait(d, "read_only"), d


def test_undeclared_tools_default_to_no():
    from pam.base.tool_api import Action, Tool, action_tool
    from pam.tools import ToolRegistry

    async def h(app, ctx, a):
        return {}

    reg = ToolRegistry()
    reg.register(Tool("fake_plain", "", {}, h, approval="never"))
    reg.register(action_tool("fake_acts", "", {"a": Action(h), "b": Action(h)}, approval="never"))
    for d in ("fake_plain", "fake_acts.a", "fake_acts.b", "fake_acts", "no_such_tool"):
        for which in ("read_only", "volatile_read", "proactive_ask_first", "no_consequence"):
            assert reg.trait(d, which) is False, (d, which)


def test_declarations_are_per_action_and_typos_fail():
    import pytest
    from pam.base.tool_api import Action, action_tool
    from pam.tools import ToolRegistry

    async def h(app, ctx, a):
        return {}

    reg = ToolRegistry()
    reg.register(action_tool("fake", "", {"look": Action(h), "poll": Action(h), "make": Action(h)}, read_only=("look", "poll"), volatile=("poll",), ask_first=("make",), approval="never"))
    assert [reg.trait(f"fake.{n}", "read_only") for n in ("look", "poll", "make")] == [True, True, False]
    assert [reg.trait(f"fake.{n}", "volatile_read") for n in ("look", "poll", "make")] == [False, True, False]
    assert [reg.trait(f"fake.{n}", "proactive_ask_first") for n in ("look", "poll", "make")] == [False, False, True]
    with pytest.raises(AssertionError):
        action_tool("fake2", "", {"look": Action(h)}, read_only=("loook",), approval="never")
    with pytest.raises(AssertionError):
        action_tool("fake3", "", {"look": Action(h)}, volatile=("look",), approval="never")  # 易变必须同时只读
    assert reg.trait("fake", "read_only") is False  # 没点名动作的整个工具：保守为否


def test_whole_tool_declaration_is_inherited_by_actions():
    from pam.base.tool_api import Action, action_tool
    from pam.tools import ToolRegistry

    async def h(app, ctx, a):
        return {}

    reg = ToolRegistry()
    reg.register(action_tool("fake", "", {"x": Action(h), "y": Action(h, no_consequence=False)}, read_only=True, no_consequence=True, approval="never"))
    assert reg.trait("fake.x", "read_only") and reg.trait("fake.y", "read_only")
    assert reg.trait("fake.x", "no_consequence") and not reg.trait("fake.y", "no_consequence")


def test_policy_default_leaves_ask_first_to_the_tools():
    """策略 outputs.proactive_ask_first 默认空（用工具自己声明的）；写了名单就只按名单（pre_block）。"""
    from pam.base import design

    assert not design.policy("tools").get("outputs.proactive_ask_first")


async def test_history_with_retired_tool_names_still_loads(app, fake_llm):
    """历史会话里带旧工具名的调用和结果：原样留在库里，读得出来、进得了上下文、不报错；模型再照旧名调一次按「没有这个工具」处理。"""
    import json

    from conftest import tool_call
    from pam.base.tool_api import ToolContext

    sid = "main"
    app.session_store.add_message(sid, "user", "看看 SOUL.md")
    app.session_store.add_message(sid, "assistant", "", tool_calls=[{"id": "old1", "type": "function", "function": {"name": "pam__read", "arguments": json.dumps({"path": "SOUL.md"})}}])
    app.session_store.add_message(sid, "tool", json.dumps({"content": "旧结果"}), tool_call_id="old1", name="pam.read")
    rows = app.session_store.history(sid)
    assert any(r.get("tool_calls") or r.get("name") == "pam.read" for r in rows)
    out = await app.tool_executor.exec_tool("c1", "pam.read", {"path": "SOUL.md"}, ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "m1")
    assert out["status"] == "error" and "未知工具" in json.loads(out["content"])["error"]
    fake_llm.push(tool_call("pam.read", path="SOUL.md"), "好")
    r = await app.agent.run_turn("再看一次", session_id=sid)
    assert r["tool_calls"][0]["status"] == "error"
    rows = app.session_store.history(sid)  # 历史里的旧名原样留在库里，没有被改写
    assert any("pam__read" in json.dumps(r.get("tool_calls") or [], ensure_ascii=False) for r in rows) and any(r.get("name") == "pam.read" for r in rows)
