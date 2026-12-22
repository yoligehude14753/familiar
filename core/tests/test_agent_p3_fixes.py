# 04 块独立小项的最小回归：TA-F5 搜索去重键、SH-F4 工作流会话随父会话处理、ST-F6 max_children<=0 当没配、G04-F3 domain_in 先认邮箱。
# 运行：cd core && uv run pytest tests/test_agent_p3_fixes.py -q
from __future__ import annotations

from pam.chat.sessions import sub_sessions
from pam.tasking.sentinel import check_rule
from pam.tools.subagent.subagents import Subagents
from pam.turn.turn_tools import canon_args


def test_search_key_keeps_symbols_in_words():
    """TA-F5：C++ 和 C 不再是同一个去重键；两端标点和词序仍然不算。"""
    assert canon_args("web_search", {"query": "C++ 教程"}) != canon_args("web_search", {"query": "C 教程"})
    assert canon_args("web_search", {"query": "node.js, 入门"}) == canon_args("web_search", {"query": "入门 node.js"})


def test_sub_sessions_include_workflow(app):
    """SH-F4：工作流会话（kind=workflow，parent_id 指向发起的会话）也算这个会话派出的。"""
    sid = app.session_store.new_session("side", title="上层")
    wf = app.session_store.new_session("workflow", parent_id=sid)
    sub = app.session_store.new_session("subagent", parent_id=wf)
    assert sub_sessions(app, sid) == [wf, sub]


def test_max_children_zero_falls_back(monkeypatch):
    """ST-F6：subagent.toml 写 max_children = 0 / 负数不是「不限」，回落到 runs.subagents_per_session。"""
    from pam.jobs import run_center

    monkeypatch.setattr(run_center, "limit", lambda key, default: 4)
    assert Subagents._per_session({"max_children": 0}) == 4
    assert Subagents._per_session({"max_children": -1}) == 4
    assert Subagents._per_session({"max_children": 2}) == 2
    assert Subagents._per_session({}) == 4


def test_blank_lines_kept_inside_code_fence():
    """OG-F7：正文里的连串空行压成一行，代码块里的原样保留。"""
    from pam.turn.reply import split_breaks

    text = "前言\n\n\n\n后文\n```py\na = 1\n\n\n\nb = 2\n```"
    out = split_breaks(text, limit=1)[0]
    assert "前言\n\n后文" in out and "a = 1\n\n\n\nb = 2" in out


def test_segments_join_only_within_same_step():
    """SH-F5：segment>0 的助手消息只和同一步（step、reply_to 相同）的上一段拼回；上一轮的最后一段不吃下一轮的第二段。"""
    import json

    from pam.turn.turn_prompt import PromptBuilder

    def row(content, **meta):
        reply_to = meta.pop("reply_to", "u1")
        return {"message_id": content, "role": "assistant", "content": content, "tool_calls": None, "tool_call_id": None,
                "meta": json.dumps(meta), "reply_to": reply_to, "created_at": 1.0}

    same = PromptBuilder.to_openai([row("A", step=1), row("B", step=1, segment=1)])
    assert len(same) == 1 and "A" in same[0]["content"] and "B" in same[0]["content"]
    other = PromptBuilder.to_openai([row("A", step=1), row("B", step=1, segment=1, reply_to="u2")])
    assert [m["content"] for m in other] == ["A", "B"]


async def test_rpc_type_error_is_bad_request_not_internal(app):
    """块 6（C6-02）改了 G08-F5 的口径：TypeError 一律 bad_request（带参数名），不再冒成 internal + 8 位编号。
    理由：端把参数写成 {} / [] 时 int()/绑定 SQL 都会 TypeError，报成「Core 内部错误」等于把客户端错误混进服务端故障通道。"""
    import pytest

    from pam.base.rpc_base import Route, RpcError
    from pam.entry.rpc import Rpc

    rpc = Rpc(app, background=lambda c: None)

    async def buggy(p, conn):
        return None + 1

    async def told(p, conn):
        return int(p["limit"])  # 端把 limit 写成对象：TypeError，原文里没有中文

    rpc.register([Route("test.buggy", buggy, owner="test", kind="read"), Route("test.told", told, owner="test", kind="read")])
    with pytest.raises(RpcError) as buggy_error:  # 旧口径是「原样抛 TypeError」；现在统一 bad_request
        await rpc.call("test.buggy", {})
    assert buggy_error.value.code == "bad_request"
    with pytest.raises(RpcError) as told_error:
        await rpc.call("test.told", {"limit": {}})
    assert told_error.value.code == "bad_request" and told_error.value.extra.get("param") == "limit"


def test_domain_in_email_vs_url():
    """G04-F3：先判是不是邮箱；带用户名的网址按主机名比，不按 @ 后半截。"""
    rule = {"field": "to", "op": "domain_in", "value": ["corp.com"]}
    assert check_rule(rule, {"to": "a@corp.com"}, {})
    assert not check_rule(rule, {"to": "https://x@evil.com/corp.com"}, {})
    assert check_rule(rule, {"to": "https://user@corp.com/path"}, {})
