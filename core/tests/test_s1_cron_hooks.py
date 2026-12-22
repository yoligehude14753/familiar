# S1 定时任务 cron（T22）、事件触发 hooks（T23）、工具级开关（D4）：cron.view/run/status；hooks 发事件→跑一轮 worker→hook_runs、冷却、dry_run、模块关着不触发；
# 关掉 file.write 后 get 返回 None、file.read 还在；modules.set {"tool": ...} 与 modules.list 的 tools。
# 跑：cd core && uv run pytest tests/test_s1_cron_hooks.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

import pytest

from conftest import tool_call
from pam.tools.cron import register as register_cron_tools
from pam.tools.hooks import Hooks, register
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import ToolContext


def _wire(app):
    assert {"cron", "hooks"} <= set(app.tools.names())
    assert app.hooks._attached  # App 必须自己接上事件总线，测试不替它装配。
    return app


async def call(app, tool_name, sid="main", **a):
    t = app.tools.get(tool_name, a)
    assert t is not None, tool_name
    return await t.handler(app, ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), a)


async def _drain(app):
    for _ in range(50):
        if not app.hooks._bg:
            return
        await asyncio.gather(*list(app.hooks._bg), return_exceptions=True)


# ---------- cron ----------
async def test_cron_view_run_status(app, fake_llm):
    _wire(app)
    assert app.tools.get("cron.view").name == "cron.view" and app.tools.get("cron", {"action": "status"}).name == "cron.status"
    t = await call(app, "cron.add", title="每日简报", prompt="写三条要点", schedule_key="daily@09:00")
    jid = t["job_id"]
    v = await call(app, "cron.view", job_id=jid)
    assert v["prompt"] == "写三条要点" and v["state"] == "active" and v["next_run_at"] and v["recent_runs"] == []
    st = await call(app, "cron.status")
    assert st["enabled_tasks"] == 1 and st["next"]["job_id"] == jid and st["running"] == []
    assert "error" in await call(app, "cron.view", job_id="heartbeat-ideas")  # 内置作业不给看
    fake_llm.push("今日要点：一、二、三")
    r = await call(app, "cron.run", job_id=jid)
    rid = r["run_id"]
    assert rid and "主聊天" in r["note"]
    assert "error" in await call(app, "cron.run", job_id=jid)  # 正在跑：不能再起一份
    assert (await call(app, "cron.status"))["running"][0]["run_id"] == rid
    for _ in range(100):
        if not app.tasks.running_run(jid):
            break
        await asyncio.sleep(0.02)
    run = app.db.one("SELECT * FROM task_runs WHERE run_id=?", (rid,))
    assert run["status"] == "succeeded" and run["trigger"] == "manual"
    assert app.session_store.history("main")[-1]["content"] == "今日要点：一、二、三"
    v = await call(app, "cron.view", job_id=jid)
    assert v["recent_runs"][0]["run_id"] == rid and v["recent_runs"][0]["delivered"] is True


async def test_cron_module_owns_group_and_actions(app):
    _wire(app)
    assert app.modules.owner_of_tool("cron") == "cron" and app.modules.owner_of_tool("cron.view") == "cron"
    assert app.modules.owner_of_rpc("tasks.list") == "cron" and app.modules.owner_of_job("agent") == "cron"
    app.modules.set("cron", False)
    assert app.tools.get("cron.view") is None and app.modules.enabled("goals")
    app.modules.set("cron", True)
    assert app.tools.get("cron.view") is not None


# ---------- hooks ----------
async def test_hook_fires_agent_turn_and_cooldown(app, fake_llm):
    _wire(app)
    app.modules.set("hooks", True)
    app.modules.set("phone", True)  # device.data 归 phone 模块（默认关），关着时总线不发
    h = await call(app, "hooks.add", name="短信提醒", event="device.data", filter={"source": ["sms", "mms"], "meta.kind": "bank"},
                   prompt="看看是不是扣款通知，是就提醒我")
    hid = h["hook_id"]
    assert h["cooldown_s"] == 300
    fake_llm.push("刚收到一条扣款短信：50 元。")
    app.bus.emit("device.data", {"device_id": "phone", "source": "sms", "meta": {"kind": "bank"}, "items": [{"text": "扣款 50 元"}]})
    await _drain(app)
    runs = app.hooks.runs(hid)
    assert len(runs) == 1 and runs[0]["status"] == "succeeded"
    last = app.session_store.history("main")[-1]
    assert last["content"] == "刚收到一条扣款短信：50 元。" and json.loads(last["meta"])["source"] == "hook"
    sent = [str(c["messages"][-1]["content"]) for c in fake_llm.calls]
    assert any("device.data" in x and "扣款 50 元" in x and "看看是不是扣款通知" in x for x in sent)
    # 一轮跑完的痕迹只在 hook_runs：总线上一件 hooks.* 的事件都没有（原来的完成事件 hooks.fired 0.6.1 删了）
    assert not [e for e in app.bus.since(0, 10000) if e["event"].startswith("hooks.")]
    # 冷却期内再来一条不触发；filter 不符也不触发
    app.bus.emit("device.data", {"source": "sms", "meta": {"kind": "bank"}})
    app.bus.emit("device.data", {"source": "call"})
    await _drain(app)
    assert len(app.hooks.runs(hid)) == 1
    v = await call(app, "hooks.view", hook_id=hid)
    assert len(v["recent_runs"]) == 1 and v["last_fired_at"]
    assert (await call(app, "hooks.logs"))["runs"][0]["hook_id"] == hid


async def test_hook_nothing_to_do_and_module_off(app, fake_llm):
    _wire(app)
    assert app.tools.get("hooks") is None
    h = app.hooks.add("目标变化", "goal.updated", "目标有变化时总结一下", cooldown_s=30, session_id="main")
    app.bus.emit("goal.updated", {"goal_id": "g1"})
    await _drain(app)
    assert app.hooks.runs(h["hook_id"]) == []
    app.modules.set("hooks", True)
    fake_llm.push(tool_call("nothing_to_do", reason="变化不大"))  # 旧名经别名指到 nothing_to_do
    n_before = len(app.session_store.history("main"))
    app.bus.emit("goal.updated", {"goal_id": "g1"})
    await _drain(app)
    r = app.hooks.runs(h["hook_id"])
    assert len(r) == 1 and r[0]["status"] == "nothing_to_do" and len(app.session_store.history("main")) == n_before
    await call(app, "hooks.disable", hook_id=h["hook_id"])
    app.bus.emit("goal.updated", {"goal_id": "g1"})
    await _drain(app)
    assert len(app.hooks.runs(h["hook_id"])) == 1


async def test_hook_dry_run_and_validation(app):
    _wire(app)
    app.modules.set("hooks", True)
    h = await call(app, "hooks.add", name="动态", event="feed.updated", filter={"channel": "telegram"}, prompt="要紧的转告我")
    ok = await call(app, "hooks.dry_run", hook_id=h["hook_id"], payload={"channel": "telegram", "text": "x" * 6000})
    assert ok["would_fire"] is True and "feed.updated" in ok["prompt"] and "截断" in ok["prompt"]
    no = await call(app, "hooks.dry_run", hook_id=h["hook_id"], payload={"channel": "feishu"})
    assert no["would_fire"] is False and no["reasons"]
    adhoc = await call(app, "hooks.dry_run", event="feed.updated", prompt="看看", payload={})
    assert adhoc["would_fire"] is True
    assert "error" in await call(app, "hooks.add", name="x", event="delta.text_append", prompt="y")
    assert "error" in await call(app, "hooks.add", name="x", event="agent.status", prompt="y")
    u = await call(app, "hooks.update", hook_id=h["hook_id"], cooldown_s=60)
    assert u["cooldown_s"] == 60
    await call(app, "hooks.remove", hook_id=h["hook_id"])
    assert (await call(app, "hooks.list"))["hooks"] == []


# ---------- 工具级开关 ----------
def _file_names(app):
    """file 组（S1 新名）还没注册时退回旧名 pam.write / pam.read。"""
    return ("file.write", "file.read") if "file" in app.tools.names() else ("pam.write", "pam.read")


async def test_tool_switch_off_one_action(app):
    _wire(app)
    w, r = _file_names(app)
    assert app.tools.get(w) is not None
    out = app.modules.set_tool(w, False)
    assert out["enabled"] is False and out["changed"] is True
    assert app.tools.get(w) is None and app.tools.get(r) is not None
    assert w not in app.tools.display_names("chat")
    with pytest.raises(KeyError):
        app.modules.set_tool("nope.nothing", False)
    app.modules.set_tool(w, True)
    assert app.tools.get(w) is not None


async def test_tool_switch_rpc_and_list(app):
    _wire(app)
    w, r = _file_names(app)
    rpc = Rpc(app, background=lambda c: None)
    out = await rpc.call("modules.set", {"tool": w, "enabled": False})
    assert out["enabled"] is False
    tools = {t["name"]: t for t in (await rpc.call("modules.list", {}))["tools"]}
    assert tools[w]["enabled"] is False and tools[r]["enabled"] is True
    assert tools["cron.view"]["module"] == "cron" and tools["cron.view"]["group"] == "cron"
    with pytest.raises(RpcError) as e:
        await rpc.call("modules.set", {"tool": "nope.x", "enabled": False})
    assert e.value.code == "not_found"
    with pytest.raises(RpcError) as e:
        await rpc.call("modules.set", {"id": "feed", "tool": w, "enabled": False})
    assert e.value.code == "bad_request"
    assert "hooks" in [s for s in (await rpc.call("modules.list", {}))["modules"]]


def test_config_tool_switches(tmp_path):
    from pam.conf.config import load_config

    d = tmp_path / "c"
    d.mkdir()
    (d / "config.toml").write_text('[modules]\nfeed = false\n[modules.tools]\n"file.write" = false\nexec = false\n')
    cfg = load_config(d)
    assert cfg.modules == {"feed": False} and cfg.tool_switches == {"file.write": False, "exec": False}
