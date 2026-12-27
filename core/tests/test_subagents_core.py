# subagents.py 单元测试：预设类型表、工具白名单 allow_of、类型提示 type_note、
# spawn 深度限制、list/结果回写、send/resume/close 路由。
# 跑：uv run pytest tests/test_subagents_core.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio

from conftest import mk
import pytest

from pam.tools.subagent.subagents import DEFAULT_TYPES, Subagents, agent_types, allow_of, type_note


# ---------- agent_types ----------

def test_agent_types_has_general():
    assert "general" in agent_types()


def test_agent_types_has_researcher():
    assert "researcher" in agent_types()


def test_agent_types_has_explorer():
    assert "explorer" in agent_types()


def test_agent_types_general_has_no_allow():
    assert "allow" not in agent_types()["general"]


def test_agent_types_researcher_has_allow():
    t = agent_types()["researcher"]
    assert "allow" in t and isinstance(t["allow"], list) and len(t["allow"]) > 0


def test_agent_types_explorer_has_allow():
    t = agent_types()["explorer"]
    assert "allow" in t and isinstance(t["allow"], list) and len(t["allow"]) > 0


def test_agent_types_default_constants_match():
    # 内置三种是基线（外部按名字依赖，不许改名/移除）；reviewer 是 Familiar Group 加的检视类型（T-141），
    # 只在 group 模块开着时才可能被派出，所以这里用「包含」而不是「相等」，新增类型不必改这条。
    assert {"general", "researcher", "explorer"} <= set(DEFAULT_TYPES)
    assert "reviewer" in DEFAULT_TYPES


# ---------- allow_of ----------

def test_allow_of_general_returns_allow_all():
    assert allow_of("general") is ALLOW_ALL


def test_allow_of_researcher_returns_frozenset():
    a = allow_of("researcher")
    assert a is not None and isinstance(a, frozenset)
    assert "web_search" in a


def test_allow_of_explorer_returns_frozenset():
    a = allow_of("explorer")
    assert a is not None and isinstance(a, frozenset)
    assert "file.read" in a


def test_allow_of_unknown_returns_allow_all():
    assert allow_of("unknown_type") is ALLOW_ALL


def test_allow_of_none_returns_allow_all():
    assert allow_of(None) is ALLOW_ALL


def test_researcher_allow_is_readonly():
    a = allow_of("researcher")
    assert a is not None
    # researcher 有只读工具（file.read），但没有 exec.run（不能跑命令）
    assert "file.read" in a and "exec.run" not in a


def test_explorer_allow_has_exec_readonly():
    a = allow_of("explorer")
    assert a is not None and "exec.run" in a  # explorer 能跑只读命令


# ---------- type_note ----------

def test_type_note_general_empty():
    assert type_note("general") == ""


def test_type_note_unknown_type_empty():
    assert type_note("nonexistent") == ""


def test_type_note_researcher_mentions_tools():
    note = type_note("researcher")
    assert "researcher" in note and "web_search" in note


def test_type_note_explorer_mentions_exec():
    note = type_note("explorer")
    assert "explorer" in note and "exec.run" in note


def test_type_note_english():
    note = type_note("researcher", lang="en")
    assert "researcher" in note and "web_search" in note


def test_type_note_none_returns_empty():
    assert type_note(None) == ""


# ---------- Subagents 初始化 ----------

def test_subagents_init(app):
    s = mk(app, Subagents)
    assert s.app is app and s.tasks == {} and s.inbox == {}


def test_subagents_list_empty(app):
    s = mk(app, Subagents)
    assert s.list("main") == []


def test_subagents_has_db(app):
    s = mk(app, Subagents)
    assert s.db is app.db


# ---------- spawn 深度限制 ----------

async def test_spawn_depth_limit_at_max(app, fake_llm):
    # 直接测 depth 检查逻辑：root=0 -> coordinator=1 -> worker=2, worker 不能再派
    pol = {"max_depth": 2}
    s = mk(app, Subagents)
    from pam.base import design
    from pam.base.tool_api import ToolContext
    design._state["subagent"] = pol
    ctx = ToolContext(session_id="main", depth=2, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    r = await s.spawn(ctx, "测试任务", agent_type="general", target_node_id=None)
    assert r.get("error") and "嵌套" in r["error"]


async def test_spawn_depth_zero_allowed(app, fake_llm):
    # depth=0 应该能派（depth+1=1 <= max_depth=2）
    s = mk(app, Subagents)
    from pam.base import design
    from pam.base.tool_api import ToolContext
    design._state["subagent"] = {"max_depth": 2}
    ctx = ToolContext(session_id="main", depth=0, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    r = await s.spawn(ctx, "测试任务", agent_type="general", target_node_id=None)
    # 应返回 agent_id（不是 error）
    assert "error" not in r
    assert "agent_id" in r or "session_id" in r


# ---------- spawn + list ----------

async def test_spawn_creates_session(app, fake_llm):
    from pam.base import design
    from pam.base.tool_api import ToolContext
    design._state["subagent"] = {"max_depth": 2}
    s = mk(app, Subagents)
    ctx = ToolContext(session_id="main", depth=0, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    r = await s.spawn(ctx, "研究量子计算最新进展", agent_type="researcher", target_node_id=None)
    assert "error" not in r
    sid = r.get("session_id") or r.get("agent_id")
    assert sid is not None


# ---------- send / close ----------

def test_close_unknown_returns_error(app):
    from pam.base.tool_api import ToolContext
    s = mk(app, Subagents)
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    r = s.close(ctx, "nonexistent_agent")
    assert r.get("error") or "error" in r


def test_send_unknown_returns_error(app):
    from pam.base.tool_api import ToolContext
    s = mk(app, Subagents)
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    r = s.send(ctx, "nonexistent_agent", "补充指示")
    assert r.get("error") or "error" in r


def test_resume_unknown_returns_error(app):
    from pam.base.tool_api import ToolContext
    s = mk(app, Subagents)
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    r = s.resume(ctx, "nonexistent_agent")
    assert r.get("error") or "error" in r


def test_subagents_empty_state(app):
    s = mk(app, Subagents)
    assert s.tasks == {} and s.inbox == {} and s.list("main") == []
