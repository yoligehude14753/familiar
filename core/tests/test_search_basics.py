# 基础搜索能力守卫：网页搜索 / 技能搜索 / 工具搜索默认开、按需组的加载路径写进提示词、漏填 action 的报错带可选动作。
# 跑：cd core && uv run pytest tests/test_search_basics.py
# FakeLLM + 临时 App，无网络。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import json
from pathlib import Path

import pam
from pam.base import design
from pam.store.db import new_id
from pam.base.tool_api import ToolContext

PROMPTS = Path(pam.__file__).parent / "prompts"
# 按需组在提示词里的叫法（组名 → 模型实际会调的名字）；不在表里的就用组名本身
CALL_NAME = {"subagent": "subagent.spawn", "todo": "todo.write", "brief": "brief.write", "avatar": "avatar.set_state"}


def _chat_schemas(app, ctx=None):
    ctx = ctx or ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    return {s["function"]["name"]: s["function"] for s in app.tools.openai_schemas(
        audience=ctx.audience, depth=ctx.depth, app=app, ctx=ctx, lazy=True)}


# ---- 默认开、常驻、能加载 ----

def test_web_skill_tool_search_registered_default_on_and_resident_in_chat(app):
    for n in ("web_search", "web_fetch.open", "skill_search", "tool_search.load"):
        assert app.tools.get(n) is not None, n
    assert {"web_search", "web_fetch", "skill_search", "tool_search"} <= _chat_schemas(app).keys()
    # 按需的两个：聊天里不常驻，但在 tool_search 的说明里能看到组名
    chat = _chat_schemas(app)
    assert not {"skill_install", "connector_search"} & chat.keys()
    desc = chat["tool_search"]["description"]
    assert "skill_install：" in desc and "connector_search：" in desc


async def test_tool_search_load_makes_deferred_group_callable_next_step(app):
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    assert "skill_install" not in _chat_schemas(app, ctx)
    out = await app.tool_executor.exec_tool(new_id("call"), "tool_search", {"action": "load", "groups": ["skill_install", "connector_search"]}, ctx, "msg")
    assert out["status"] == "ok"
    body = json.loads(out["content"])
    assert set(body["loaded"]) >= {"skill_install", "connector_search"} and not body.get("failed")
    after = _chat_schemas(app, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL))
    assert {"skill_install", "connector_search"} <= after.keys()


# ---- 提示词：被延迟的工具都写了怎么加载 ----

def _prompt_lines():
    for p in sorted((PROMPTS / "blocks").rglob("*.md")):
        for ln in p.read_text(encoding="utf-8").splitlines():
            yield p.name, ln


AUTO_LOADED = {"skill_install", "connector_search"}


def test_every_deferred_chat_tool_is_told_how_to_load_in_prompts(app):
    deferred = design.policy("tools").get("loading.deferred_chat", [])
    assert {"skill_install", "connector_search"} <= set(deferred)
    for g in deferred:
        name = CALL_NAME.get(g, g)
        lines = [ln for _, ln in _prompt_lines() if name in ln]
        assert lines, f"{name} 没有出现在任何提示块里"
        if name in AUTO_LOADED:  # 直接调就自动加载，提示里不用写
            continue
        assert any("加载" in ln for ln in lines), f"{name} 的提示里没说怎么加载（先 tool_search 加载）：{lines}"


def test_skills_connectors_block_has_no_load_hint_for_auto_loaded_tools():
    """connector_search / skill_install 直接调会自动加载（_unseen_call），提示里不再写“先 tool_search 加载”。"""
    text = (PROMPTS / "blocks/shared/skills_connectors.md").read_text(encoding="utf-8")
    assert "tool_search" not in text


def test_time_sensitive_facts_rule_in_browser_routing():
    text = (PROMPTS / "blocks/shared/browser_routing.md").read_text(encoding="utf-8")
    rule = next(ln for ln in text.splitlines() if "先 web_search 再答" in ln)
    for w in ("时间", "价格", "新闻", "天气", "版本"):
        assert w in rule
    assert "不凭记忆" in rule


# ---- 漏填 action：报错带可选动作 ----

async def test_missing_action_error_lists_options_for_every_action_tool(app):
    action_tools = {n: t for n, t in app.tools._tools.items() if t.actions}
    assert {"file", "exec", "memory", "web_fetch"} <= action_tools.keys()
    for n, t in action_tools.items():
        if len(t.actions) == 1:  # 只有一个动作的工具没给 action 也会自动绑它（tool_search.load），不报缺少
            assert app.tools.get(n, {}).action == next(iter(t.actions))
            continue
        opts = [a for a, x in t.actions.items() if not x.hidden]
        got = app.tools.get(n, {})  # 模块关着的工具 get 返回 None，这时直接用注册的工具本身
        r = await (got or t).handler(app, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {})
        assert r["error"].startswith(f"{n} 缺少 action"), r
        # 可选项来自该工具自己的动作表，一个不少
        assert all(o in r["error"] for o in opts), (n, r["error"])


async def test_missing_action_through_exec_tool_for_the_noisy_four(app):
    for n, must in {"file": ("read", "write", "edit"), "exec": ("run", "poll"), "memory": ("search", "note"), "web_fetch": ("open", "find")}.items():
        out = await app.tool_executor.exec_tool(new_id("call"), n, {}, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "msg")  # 参数认不出动作（认得出的见 test_action_infer.py）
        assert out["status"] == "error"
        err = json.loads(out["content"])["error"]
        assert f"{n} 缺少 action，可选：" in err and all(m in err for m in must), err


def test_schema_marks_action_required_and_explains_it(app):
    for n in ("file", "exec", "memory", "web_fetch"):
        p = _chat_schemas(app)[n]["parameters"]
        assert p["required"] == ["action"]
        assert p["properties"]["action"]["enum"] and "必填" in p["properties"]["action"]["description"]
