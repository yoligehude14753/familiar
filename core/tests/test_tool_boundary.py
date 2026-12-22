# 工具参数的边界契约：schema 写的类型（布尔 / 整数 / 数组）和必填，在进 handler 之前统一整理和校验，不靠每个 handler 各自碰巧容错。
#   - 布尔、整数、数字传成字符串（replace_all:"false"）照 schema 换成真类型；
#   - 数组传成单个字符串（queries:"北京天气"）不能被拆成一个个字；
#   - 普通工具（不是动作工具）和 MCP 工具的必填也在执行前验，缺了回「缺少参数」，不回 KeyError 的类名。
# 跑：uv run pytest tests/test_tool_boundary.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import json

import pytest

from pam.base.tool_api import ToolContext
from pam.store.db import new_id



async def call(app, name, args, ctx=None):
    return await app.tool_executor.exec_tool(new_id("call"), name, args, ctx or ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "msg")


# ---------- 标量类型 ----------
def test_scalar_strings_are_coerced_to_schema_types(app):
    reg = app.tools
    out = reg.coerce_scalars("file", {"action": "edit", "path": "a.md", "old_string": "x", "new_string": "y", "replace_all": "false"})
    assert out["replace_all"] is False
    assert reg.coerce_scalars("file", {"action": "edit", "replace_all": "TRUE"})["replace_all"] is True
    assert reg.coerce_scalars("file", {"action": "read", "path": "a", "offset": "20", "limit": " 5 "}) == {"action": "read", "path": "a", "offset": 20, "limit": 5}
    assert reg.coerce_scalars("avatar", {"action": "set_state", "mood": "happy", "intensity": "0.5"})["intensity"] == 0.5


def test_scalar_coercion_leaves_real_values_and_unknowns_alone(app):
    reg = app.tools
    same = {"action": "edit", "replace_all": True, "path": "p", "old_string": "true", "new_string": "12"}  # 字符串参数的值像布尔 / 数字也不动
    assert reg.coerce_scalars("file", same) == same
    odd = {"action": "read", "path": "a", "limit": "很多", "offset": 3}
    assert reg.coerce_scalars("file", odd) == odd  # 认不出的原样交给 handler
    assert reg.coerce_scalars("nope.tool", {"x": "1"}) == {"x": "1"}


@pytest.mark.asyncio
async def test_replace_all_false_string_does_not_replace_every_occurrence(app):
    app.ws.write("t.md", "a a a\n")
    app.tool_executor.mark_read("main", "t.md", "")
    out = await call(app, "file", {"action": "edit", "path": "t.md", "old_string": "a", "new_string": "b", "replace_all": "false"})
    assert out["status"] == "error", out["content"]  # 三处都有「a」又没要全换：要报「出现 3 次」，不能悄悄全换掉
    assert app.ws.read("t.md") == "a a a\n"
    out = await call(app, "file", {"action": "edit", "path": "t.md", "old_string": "a", "new_string": "b", "replace_all": True})
    assert out["status"] == "ok" and app.ws.read("t.md") == "b b b\n"


# ---------- 数组传成字符串 ----------
@pytest.mark.asyncio
async def test_string_for_queries_is_one_query_not_characters(app):
    seen = []
    app.memory.search_many = lambda qs, top_k=5: seen.append((list(qs), top_k)) or []
    out = await call(app, "memory", {"action": "search", "queries": "北京天气"})
    assert out["status"] == "ok" and seen[0][0] == ["北京天气"]


@pytest.mark.asyncio
async def test_list_queries_and_legacy_query_still_work(app):
    seen = []
    app.memory.search_many = lambda qs, top_k=5: seen.append(list(qs)) or []
    await call(app, "memory", {"action": "search", "queries": ["a", "b"]})
    from pam.tools.memory import memory_search

    await memory_search(app, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"query": "旧写法"})
    assert seen == [["a", "b"], ["旧写法"]]


@pytest.mark.asyncio
async def test_context_fetch_string_query_filters_by_the_whole_word(app):
    import time

    with app.db.write() as c:
        for mid, text in (("m1", "明天去北京"), ("m2", "明天去上海")):
            c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at,meta) VALUES(?,?,?,?,?,?)", (mid, "main", "user", text, time.time(), "{}"))
    from pam.tools.context import context_fetch

    got = await context_fetch(app, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"queries": "北京", "since_hours": 1e9})
    assert [m["text"] for m in got["messages"]] == ["明天去北京"]  # 拆成「北」「京」就会连上海那条一起返回


# ---------- 必填 ----------
@pytest.mark.asyncio
async def test_plain_tool_missing_required_says_which_param(app):
    for name in ("web_search", "skill_search", "connector_search"):
        out = await call(app, name, {})
        assert out["status"] == "error" and "缺" in out["content"] and "query" in out["content"], (name, out["content"])
        assert "KeyError" not in out["content"]


def test_required_check_covers_display_names_but_not_old_aliases(app):
    reg = app.tools
    assert reg.missing_required("cron.remove", {}) == ["job_id"]  # 显示名 工具.动作 也验
    assert reg.missing_required("cron", {"action": "remove"}) == ["job_id"]
    assert reg.missing_required("web_search", {"query": "x"}) == []
    assert reg.missing_required("message.use", {"action": "draft", "to": ["a@b.com"], "body": "hi"}) == []  # channel 不写按 email，不是必填
    assert reg.missing_required("nothing_to_do", {}) == []  # 没写原因也照样收尾
    assert reg.missing_required("message.send", {"recipient": "a@b.com", "body": "hi"}) == []


@pytest.mark.asyncio
async def test_message_draft_without_channel_still_defaults_to_email(app):
    app.modules.set("mail_send", True)  # 邮件渠道的草稿归「发邮件」（默认关）
    out = await call(app, "message.use", {"action": "draft", "to": ["a@example.com"], "subject": "s", "body": "hi"})
    assert out["status"] == "ok", out["content"]
    assert json.loads(out["content"])["channel"] == "email"


# ---------- 布尔参数是「删除确认」这类开关时 ----------
def _said(app):
    return ToolContext("main", turn_id="b-turn", turn={"input_id": app.session_store.add_message("main", "user", "把它删了")}, origin=Origin.CHAT, allow=ALLOW_ALL)


@pytest.mark.asyncio
async def test_confirmed_string_false_does_not_delete_and_string_true_does(app):
    art = app.artifacts.create("待删", "内容", session_id="main")
    aid = art["artifact_id"]
    app.session_store.main_session_id()
    out = await call(app, "artifact", {"action": "delete", "artifact_id": aid, "confirmed": "false"}, _said(app))
    assert json.loads(out["content"]).get("needs_confirmation") and app.artifacts.trashed() == []
    out = await call(app, "artifact", {"action": "delete", "artifact_id": aid, "confirmed": "true"}, _said(app))  # 严格比 is True：字符串 "true" 以前永远删不掉
    assert json.loads(out["content"]).get("deleted") and [x["artifact_id"] for x in app.artifacts.trashed()] == [aid]
