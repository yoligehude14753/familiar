# 浏览器接管与档案（T-032 / T-033）：接管时已发出的那一步不执行、接管中再派活卡片仍是「已暂停」、交还后状态和接管按钮正常；
# 命名档案开窗读自己的登录态；同一档案多个窗口写回时合并、不整份覆盖。假模型 + 假运行时，不起 Chromium。
# 用法：pytest tests/test_browser_takeover_profile.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

from conftest import tool_call
from test_browser import FakeRuntime, mk, Clock, tool_msgs, worker_of
from pam.browser import get_manager, profile_state
from pam.browser.runtime import BrowserRuntime
from pam.base.tool_api import ToolContext


async def _manager(app):
    m = get_manager(app)
    m.runtime_factory = FakeRuntime.start
    m.interactive = True
    return m


# ---------- T-032 ----------
def test_requeue_while_user_controls_stays_paused():
    t = mk(Clock())
    t.set_status("completed")
    t.takeover()
    for st in ("queued", "starting", "running"):
        t.set_status(st)
        assert t.status == "user_controlled" and t.display_status == "paused", st
    t.release(t.takeover_id)
    assert t.status == "running" and t.display_status == "working"


async def test_step_sent_before_takeover_is_not_executed(app, fake_llm):
    mgr = await _manager(app)
    seen = {}

    def responder(messages, role, tools):
        if not worker_of(tools):
            return "好"
        tm = tool_msgs(messages)
        if not tm:
            return tool_call("browser__act", tab="t1", intent="点下单", actions=[{"kind": "click", "ref": "e9"}])
        seen["result"] = tm[-1]["content"]
        return tool_call("browser__report", status="completed", summary="完成")

    async def hook(messages):
        # 模型这一步还在路上时用户点了接管
        if worker_of(fake_llm.calls[-1]["tools"]) and not tool_msgs(messages) and "snap" not in seen:
            tid = next(iter(mgr.entries))
            seen["snap"] = await mgr.takeover(tid)

    fake_llm.responder, fake_llm.hook = responder, hook
    out = await mgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "下单"})
    tid = out["task_id"]
    e = mgr.entries[tid]
    for _ in range(50):
        if "snap" in seen:
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.3)
    assert e.runtime.acts == [] and e.task.display_status == "paused"  # 那一步没执行，卡片是已暂停
    await mgr.release(tid, seen["snap"]["lease"]["takeover_id"])
    await asyncio.wait_for(e.run, 10)
    assert e.runtime.acts == [] and "user_took_over" in seen["result"]
    await mgr.shutdown()


async def test_runtime_act_stops_remaining_steps_on_takeover(tmp_path):
    rt = BrowserRuntime("browser-task:x", tmp_path)
    rt.user_controls = lambda: True
    rt.page = lambda tab: object()
    rt.active = "t1"

    class Ctx:
        pages: list = []

    rt.context = Ctx()

    async def step(p, s):  # pragma: no cover  不该走到
        raise AssertionError("接管中不该执行动作")

    async def view(tab=None, *a, **k):
        return {"tab": tab}

    rt._step, rt.view = step, view
    out = await rt.act({"tab": "t1", "actions": [{"kind": "click", "ref": "e1"}, {"kind": "click", "ref": "e2"}]})
    assert out["results"] == [{"index": 0, "kind": "click", "status": "refused", "reason": "user_took_over",
                               "detail": out["results"][0]["detail"]}]


async def test_dispatch_during_takeover_card_paused_then_normal(app, fake_llm):
    mgr = await _manager(app)
    fake_llm.responder = lambda m, r, tools: tool_call("browser__report", status="completed", summary="看过了") if worker_of(tools) else "好"
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    tid = (await mgr.browse(ctx, {"task_id": "new", "task": "看一下"}))["task_id"]
    e = mgr.entries[tid]
    await asyncio.wait_for(e.run, 10)
    snap = await mgr.takeover(tid)
    out = await mgr.browse(ctx, {"task_id": tid, "task": "再看一下"})  # 接管中模型又派活
    assert out.get("accepted")
    await asyncio.sleep(0.3)
    rec = mgr.record(e)
    assert rec["display_status"] == "paused" and rec["control_owner"] == "user" and rec["takeover_allowed"] is True
    back = await mgr.release(tid, snap["lease"]["takeover_id"])
    assert back["task"]["display_status"] in ("working", "completed") and back["task"]["takeover_allowed"] is True
    await asyncio.wait_for(e.run, 10)
    rec = mgr.record(e)
    assert rec["display_status"] == "completed" and rec["takeover_allowed"] is True
    await mgr.shutdown()


# ---------- T-033 ----------
async def test_named_profile_window_reads_its_own_state(app, fake_llm):
    mgr = await _manager(app)
    seen = []

    class Rt(FakeRuntime):
        @classmethod
        async def start(cls, task_id, root, state):
            seen.append(state)
            return cls(task_id, root, state)

    mgr.runtime_factory = Rt.start
    fake_llm.responder = lambda m, r, tools: tool_call("browser__report", status="completed", summary="看过了") if worker_of(tools) else "好"
    assert mgr.profile_create("work")["created"] == "work"
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    tid = (await mgr.browse(ctx, {"task_id": "new", "task": "用工作号看", "profile": "work"}))["task_id"]
    await asyncio.wait_for(mgr.entries[tid].run, 10)
    assert seen == [mgr.profile_path("work")]
    await mgr.shutdown()


def _ck(name, value, domain):
    return {"name": name, "value": value, "domain": domain, "path": "/", "expires": -1, "httpOnly": True, "secure": True, "sameSite": "Lax"}


def test_merge_keeps_other_windows_login(tmp_path):
    p = tmp_path / "default.json"
    p.write_text(json.dumps({"cookies": [], "origins": []}))
    base_a = base_b = profile_state.load(p)
    # B 后开先关：在 b.example 登了号
    profile_state.save(p, base_b, {"cookies": [_ck("sid", "B", "b.example")],
                                   "origins": [{"origin": "https://b.example", "localStorage": [{"name": "tok", "value": "B"}]}]})
    # A 先开后关：只在 a.example 登了号，拿的是开窗时的旧状态
    out = profile_state.save(p, base_a, {"cookies": [_ck("sid", "A", "a.example")], "origins": []})
    got = {(c["domain"], c["value"]) for c in out["cookies"]}
    assert got == {("a.example", "A"), ("b.example", "B")}
    assert out["origins"] == [{"origin": "https://b.example", "localStorage": [{"name": "tok", "value": "B"}]}]
    assert json.loads(p.read_text()) == out


def test_merge_logout_only_removes_unchanged(tmp_path):
    p = tmp_path / "default.json"
    old = _ck("sid", "old", "shop.example")
    p.write_text(json.dumps({"cookies": [old], "origins": []}))
    base = profile_state.load(p)
    profile_state.save(p, base, {"cookies": [], "origins": []})  # 这个窗口退出了登录：档案里也删
    assert profile_state.load(p)["cookies"] == []
    # 另一个窗口已经重新登过（值变了）：旧窗口的「删掉」不冲掉新登录
    new = _ck("sid", "new", "shop.example")
    p.write_text(json.dumps({"cookies": [new], "origins": []}))
    profile_state.save(p, base, {"cookies": [], "origins": []})
    assert profile_state.load(p)["cookies"] == [new]


async def test_runtime_save_state_merges_and_moves_base(tmp_path):
    p = tmp_path / "work.json"
    p.write_text(json.dumps({"cookies": [_ck("sid", "other", "b.example")], "origins": []}))
    rt = BrowserRuntime("browser-task:x", tmp_path)
    rt.profile_base = {"cookies": [], "origins": []}
    cur = {"cookies": [_ck("sid", "mine", "a.example")], "origins": []}

    class Ctx:
        async def storage_state(self):
            return cur

    rt.context = Ctx()
    await rt.save_state(p)
    assert {c["value"] for c in profile_state.load(p)["cookies"]} == {"other", "mine"}
    assert rt.profile_base == cur
