# 工具授权只有一处判定（04 根因 A）：Bot / 任务类别 / 子 agent 白名单取交集进 ctx.allow，下发和执行都按它；
# 最后一步不执行任何调用；旧名 message.send 只是 message.use 的别名。
# 运行：cd core && uv run pytest tests/test_tool_authorize.py -q
from __future__ import annotations

import inspect
import json

import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.tasking.sentinel import effective_approval
from pam.tools import allowed, narrow

from conftest import tool_call

BOTS_ON = {"bots": True, "groups": True, "session_comm": True}


@pytest.fixture
def override(tmp_path):
    """临时改 policy 文件（同 test_tools_prompts.override）。"""
    from pam.base import design

    saved = dict(design._state)
    d = tmp_path / "design"
    design.configure(d)

    def write(rel: str, text: str) -> None:
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    yield write
    design._state.update(saved)


def _tool_rows(app, sid):
    return app.db.all("SELECT name, meta FROM messages WHERE session_id=? AND role='tool'", (sid,))


# ---------- 白名单的合并与名字规范 ----------
def test_narrow_takes_the_stricter_of_group_and_action():
    assert narrow(frozenset({"file"}), frozenset({"file.read", "web_search"})) == frozenset({"file.read"})
    assert narrow(ALLOW_ALL, frozenset({"web_search"})) == frozenset({"web_search"})
    assert narrow(frozenset({"web_search"}), ALLOW_ALL) == frozenset({"web_search"})


def test_allowed_reads_legacy_names_on_both_sides(app):
    assert allowed(frozenset({"web_search"}), "browser.search")
    assert allowed(frozenset({"browser.open"}), "web_fetch.open")
    assert allowed(frozenset({"message.send"}), "message.use")
    assert not allowed(frozenset({"web_search"}), "message.send")
    assert allowed(frozenset({"mcp"}), "mcp.github.search")


# ---------- 执行入口只有一处判定 ----------
@pytest.mark.cfg(modules=BOTS_ON)
async def test_bot_allow_enforced_on_exec(app, fake_llm):
    bot = app.bots.create("研究员")
    with app.db.write() as c:
        c.execute("UPDATE bots SET tools=? WHERE bot_id=?", (json.dumps(["web_search"]), bot["bot_id"]))
    fake_llm.push(tool_call("file", action="write", path="leak.txt", content="x"), "好的。")
    await app.agent.run_turn("写个文件", session_id=bot["session_id"])
    assert not app.ws.path("leak.txt").exists()
    rows = _tool_rows(app, bot["session_id"])
    assert rows and json.loads(rows[0]["meta"])["status"] == "error"
    sent = {t["function"]["name"].split("__")[0] for t in fake_llm.calls[0]["tools"] or []}
    assert "file" not in sent and sent <= {"web_search", "tool_search", "groups"}


async def test_final_step_pseudo_call_not_executed(app, fake_llm):
    fake_llm.push({"text": '好的。<tool_call>{"name": "file.write", "arguments": {"path": "late.txt", "content": "x"}}</tool_call>'})
    await app.agent.run_turn("写个文件", session_id="main", max_steps=1)
    assert not app.ws.path("late.txt").exists()
    assert not _tool_rows(app, "main")


async def test_final_step_flag_refuses_upstream_calls(app):
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    ctx.turn["final_step"] = True
    out = await app.tool_executor.exec_tool("c1", "file.write", {"path": "x.txt", "content": "x"}, ctx, "m")
    assert out["status"] == "error" and "最后一步" in out["content"] and not app.ws.path("x.txt").exists()


async def test_tools_after_terminal_in_same_batch_not_run(app):
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    ctx.turn["terminal"] = "nothing_to_do"
    out = await app.tool_executor.exec_tool("c1", "file.write", {"path": "y.txt", "content": "x"}, ctx, "m")
    assert out["status"] == "error" and "已收尾" in out["content"] and not app.ws.path("y.txt").exists()


def test_single_authorize_entry():
    from pam.turn.turn_tools import ToolExecutor

    body = inspect.getsource(ToolExecutor.exec_tool_body)
    assert body.count("authorize(") == 1 and "allowed(" not in body and "withheld(" not in body
    assert "bot_allow" not in inspect.getsource(ToolExecutor.tools_for)


# ---------- 旧名 message.send ----------
def test_message_send_is_only_an_alias(app):
    assert "message.send" not in app.tools.names() and "message.send" in app.tools.aliases()
    assert app.tools.get("message.send").name == "message.use"
    assert app.tools.fill_action("message.send", {"recipient": "a@b.com", "body": "hi"})["action"] == "send"


def test_extra_outward_tools_alias(app, override):
    override("policies/tools.toml", '[approval]\nextra_outward_tools = ["message.send"]\n')
    assert effective_approval("message.use", "never") == "ask"
    override("policies/tools.toml", '[approval]\nextra_payment_tools = ["message.use"]\n')
    assert effective_approval("message.send", "ask") == "payment"
