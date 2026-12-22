# 剩余入口并进统一收话口（user_input）：浏览器窗口插话（via=browser_steer）、一句话建目标的标题（模型起、回落截断）。
# 确定性单测，不调真模型。
# 跑：uv run pytest tests/test_input_rest.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

import pytest
from test_user_input_gate import idle, rpc, shown  # noqa: F401

from pam.tasking import goals
from pam.chat import user_input
from pam.base import input_source
from pam.browser import get_manager
from pam.model.llm import LLMError
from pam.base.tool_api import ToolContext, user_driven
from test_browser import FakeRuntime


# ---------- 1) 浏览器窗口插话 ----------
@pytest.fixture
async def mgr(app):
    m = get_manager(app)
    m.runtime_factory = FakeRuntime.start
    yield m
    await m.shutdown()


async def test_browser_steer_goes_through_user_input_to_main_model(app, mgr, fake_llm):
    tid = (await mgr.lease_new())["browser_task_id"]
    e = mgr.entries[tid]
    e.task.status = "running"
    fake_llm.push("好，我让那个窗口接着做。")
    ack = await rpc(app).call("browser_task.steer", {"browser_task_id": tid, "command": "先别点付款，回到购物车"})
    await idle(app, e.parent_session_id)
    assert ack["task_id"] == tid and ack["message_id"] and not e.task.steer_queue  # 不再直接塞进浏览器任务的指令队列
    [row] = shown(app, e.parent_session_id)
    assert row["content"] == "先别点付款，回到购物车"  # 气泡里是用户原话
    assert row["meta"]["input"] == {"origin": "user", "via": "browser_steer", "ref": {"browser_task": tid}}
    assert input_source.is_user(user_input.of(row["meta"])) and tid == row["meta"]["input"]["ref"]["browser_task"]  # 来源事实带窗口 id，主模型知道是哪个窗口
    assert fake_llm.calls and fake_llm.calls[0]["role"] == "chat"  # 主模型接的，不是独立小模型


async def test_browser_steer_masks_secret_and_refuses_finished_window(app, mgr, fake_llm):
    tid = (await mgr.lease_new())["browser_task_id"]
    e = mgr.entries[tid]
    e.task.status = "running"
    fake_llm.push("好")
    await rpc(app).call("browser_task.steer", {"browser_task_id": tid, "command": "我的密码是 159753", "args": {"url": "https://example.com"}})
    await idle(app, e.parent_session_id)
    [row] = shown(app, e.parent_session_id)
    assert "159753" not in row["content"] and "https://example.com" in row["content"] and row["meta"]["credential_masked"] == ["password"]
    e.task.status = "completed"
    out = await rpc(app).call("browser_task.steer", {"browser_task_id": tid, "command": "再来"})
    assert "已结束" in out["error"] and len(shown(app, e.parent_session_id)) == 1


async def test_browse_on_running_window_steers_only_for_user_said_input(app, mgr):
    tid = (await mgr.lease_new())["browser_task_id"]
    e = mgr.entries[tid]
    e.task.status = "running"
    e.run = asyncio.get_running_loop().create_future()  # 窗口还在干活
    try:
        mk = lambda via: ToolContext(session_id=e.parent_session_id, turn={"input_source": user_input.source(via)}, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)  # noqa: E731
        outside = ToolContext(session_id=e.parent_session_id, turn={"input_source": user_input.source("browser_steer", origin="outside")}, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
        assert "还在工作" in (await mgr.browse(outside, {"task_id": tid, "task": "外人的话"}))["error"] and not e.task.steer_queue  # 外人的话不算用户说的
        assert user_driven(mk("browser_steer"))
        typed = await mgr.browse(mk("typed"), {"task_id": tid, "task": "换个关键词"})  # M46：聊天框里用户说的话也转给在跑的窗口
        assert typed["queued"] == 1 and typed["steer"]["target"] == {"kind": "browser", "id": tid} and [c["command"] for c in e.task.steer_queue] == ["换个关键词"]
        got = await mgr.browse(mk("browser_steer"), {"task_id": tid, "task": "再换一个"})
        assert got["queued"] == 2  # 窗口上说话同一条路
    finally:
        e.run.cancel()


async def test_browser_input_text_stays_keyboard_like(app, mgr):
    """输入法上屏是用户握着控制权时的按键：仍直接插到页面焦点处，不进聊天（不是对 Familiar 说的话）。"""
    from test_browser_clipboard import ClipRuntime

    mgr.runtime_factory = ClipRuntime.start
    tid = (await mgr.lease_new())["browser_task_id"]
    to = (await mgr.takeover(tid))["lease"]["takeover_id"]
    out = await rpc(app).call("browser_task.input_text", {"browser_task_id": tid, "text": "中", "takeover_id": to})
    assert out == {"ok": True, "chars": 1} and mgr.entries[tid].runtime.inserted == ["中"]
    assert not shown(app, mgr.entries[tid].parent_session_id)


# ---------- 2) 一句话建目标的标题 ----------
async def test_goal_title_from_model_and_original_kept_as_description(app, fake_llm):
    fake_llm.push(json.dumps({"title": "学会日语五十音"}, ensure_ascii=False))
    out = await rpc(app).call("goal_prompt", {"prompt": " 我想这个月把日语五十音背熟，每天半小时 "})
    g = out["goals"][0]
    assert g["title"] == "学会日语五十音" and app.goals.get(g["goal_id"])["description"] == "我想这个月把日语五十音背熟，每天半小时"
    assert fake_llm.calls[0]["role"] == "tasks"


async def test_goal_title_falls_back_to_clipped_original(app, fake_llm):
    long = "把" + "很长的话" * 40
    for reply in ("好的。", "{}", '{"title": "  "}'):  # 没按格式答、空标题：都回落
        fake_llm.push(reply)
        g = (await rpc(app).call("goal_prompt", {"prompt": long}))["goals"][0]
        assert g["title"] == goals.clip_title(long) and len(g["title"]) == goals.TITLE_MAX and g["title"].endswith("…")
    fake_llm.responder = lambda *_: (_ for _ in ()).throw(LLMError("模型不可用"))  # 模型出错
    g = (await rpc(app).call("goal_prompt", {"prompt": "背五十音"}))["goals"][0]
    assert g["title"] == "背五十音" and app.goals.get(g["goal_id"])["description"] == ""  # 原话不长：标题就是原话
