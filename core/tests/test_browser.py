# 云端浏览器：lease / takeover / heartbeat / release 状态机（假时钟）、工具 schema 与受众、浏览器 agent 回流（假模型 + 假运行时）、
# 接管时 agent 暂停、结账走付款审批、RPC（网关 WS）、真实 Playwright headless（本地页面 + example.com）。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json
import re
import socket

import pytest
from aiohttp import web

from conftest import agent_tasks, prompt_of, tool_call
from test_gateway import client  # noqa: F401  复用网关 fixture
from pam.browser import get_manager
from pam.browser.agent import ACT, BOT_CHALLENGE_TOOLS, CHECKOUT_TOOLS, FILES, LOGIN_TOOLS, OBSERVE, PLANNER_TOOLS, CheckoutSpecialist
from pam.browser.lease import BrowserTask, LeaseError
from pam.browser.manager import Entry
from pam.browser.runtime import ActionRefused, BrowserRuntime
from pam.base.tool_api import ToolContext, wire_name
from browser_env import skip_unless_live_display


@pytest.fixture(autouse=True)
def _own_display_slots(monkeypatch):
    """云浏览器的虚拟显示槽位（显示号 / VNC 端口 / websockify 端口）只在本进程里记账，「查到空闲 → 真起进程」之间别的进程也能挑中同一个槽位：
    整批并发（xdist 每个 worker 一个进程）时两个 worker 抢到同一槽位，一方的 x11vnc / websockify 起不来，或连到了对方的画面（这几条浏览器用例偶发的根因）。
    每个 worker 用自己的号段，互不相交；产品里一台机器只有一个 Core 进程，不受影响。"""
    import os

    from pam.browser import runtime

    n = int("".join(c for c in os.environ.get("PYTEST_XDIST_WORKER", "") if c.isdigit()) or 0)
    monkeypatch.setattr(runtime, "DISPLAY_BASE", 400 + n * 64)
    monkeypatch.setattr(runtime, "VNC_BASE", 20000 + n * 64)
    monkeypatch.setattr(runtime, "WS_BASE", 22500 + n * 64)


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def mk(clock, **kw):
    return BrowserTask(task_id="browser-task:00000000-0000-0000-0000-000000000001", session_id="main", title="测试", clock=clock,
                       control_ttl_s=120, lease_ttl_s=7200, **kw)


# ---------- 状态机 ----------
def test_takeover_heartbeat_release():
    c = Clock()
    t = mk(c)
    t.set_status("running")
    assert t.display_status == "working" and t.control_owner == "agent"
    s = t.takeover({"width": 800})
    assert s["lease"]["control_owner"] == "user" and s["lease"]["takeover_id"].startswith("to_")
    assert s["lease"]["control_expires_at_ms"] == 1120_000 and t.status == "user_controlled" and t.display_status == "paused"
    tid = t.takeover_id
    assert t.takeover()["lease"]["takeover_id"] == tid  # 重复接管：同一 takeover_id，续租
    c.t += 60
    assert t.heartbeat()["lease"]["control_expires_at_ms"] == 1180_000
    t.set_status("completed")  # 用户控制期间 agent 侧状态变化：暂存，release 后生效
    assert t.status == "user_controlled"
    with pytest.raises(LeaseError) as e:
        t.release("to_wrong")
    assert e.value.code == "browser_control_conflict"
    for missing in (None, ""):  # 用户控制中不带 takeover_id 也不能交回（G09-F7）
        with pytest.raises(LeaseError) as e:
            t.release(missing)
        assert e.value.code == "browser_control_conflict" and t.user_controls
    s = t.release(tid)
    assert s["lease"]["control_owner"] == "agent" and s["lease"]["takeover_id"] is None and t.status == "completed"
    assert t.release()["lease"]["control_owner"] == "agent"  # 幂等


def test_control_lease_expiry_and_idle():
    c = Clock()
    t = mk(c)
    t.set_status("running")
    t.takeover()
    c.t += 119
    assert not t.expire_if_due()
    c.t += 2
    assert t.heartbeat()["lease"]["control_owner"] == "agent"  # 心跳晚了：租约丢失，交回 agent
    assert t.status == "running"
    t.takeover()
    c.t += 121
    assert t.expire_if_due() and t.control_owner == "agent"
    t.set_status("completed")
    assert not t.idle_expired()
    c.t += 7201
    assert t.idle_expired()
    rec = t.window_lease()
    assert set(rec) == {"task_id", "created_at_ms", "expires_at_ms", "last_heartbeat_at_ms"}  # 没有 VM / 租约代次这类竞品字段


def test_stop_and_terminal():
    c = Clock()
    t = mk(c)
    t.set_status("running")
    t.takeover()
    t.stop()
    assert t.status == "stopped" and t.control_owner == "agent" and not t.alive
    with pytest.raises(LeaseError) as e:
        t.takeover()
    assert e.value.code == "invalid_state"
    with pytest.raises(LeaseError):
        t.set_status("running")
    t2 = mk(c)
    t2.set_status("failed")
    assert t2.alive and t2.display_status == "failed"  # failed 仍可看、可接管
    for st, disp in [("queued", "queued"), ("starting", "starting"), ("awaiting_user_input", "waiting"), ("needs_user", "needs_you")]:
        t3 = mk(c)
        t3.set_status(st)
        assert t3.display_status == disp
    rec = t2.record(preview_available=True, screenshot_url="/s?task={task}&action={action}")
    assert {"browser_task_id", "session_id", "title", "status", "display_status", "preview_available", "steps", "control_owner", "owner_kind"} <= set(rec)


def test_record_tabs():
    """tabs 字段包含在 record() 输出里，默认为空列表；manager 更新后随快照刷新。"""
    c = Clock()
    t = mk(c)
    t.set_status("running")
    rec = t.record(preview_available=True, screenshot_url="/s?task={task}&action={action}")
    assert "tabs" in rec, "tabs 字段必须在 record() 里"
    assert rec["tabs"] == [], "tabs 默认应为空列表"
    # 模拟 manager.record() 刷新：直接设置 task.tabs（manager 里由 runtime.tab_snapshot() 写入）
    t.tabs = [{"tab": "t1", "title": "Google", "url": "https://google.com", "active": True},
              {"tab": "t2", "title": "YouTube", "url": "https://youtube.com", "active": False}]
    rec2 = t.record(preview_available=True, screenshot_url="/s?task={task}&action={action}")
    assert len(rec2["tabs"]) == 2
    assert rec2["tabs"][0]["tab"] == "t1" and rec2["tabs"][0]["active"] is True
    assert rec2["tabs"][1]["tab"] == "t2" and rec2["tabs"][1]["active"] is False


def test_close_after_done_keeps_display_status():
    # 主 agent 拿到结果后常调 browser.close：卡片要留「已完成 / 失败」，不能变成「已停止」
    c = Clock()
    for st in ("completed", "failed"):
        t = mk(c)
        t.set_status(st)
        t.close()
        assert t.status == "closed" and not t.alive and t.display_status == st
    t = mk(c)
    t.set_status("running")
    t.close()
    assert t.display_status == "stopped"  # 做到一半关窗仍是已停止


# ---------- schema / 受众 ----------
def test_tool_schemas_and_audiences(app):

    br = app.tools.get("browser")
    assert br and br.audiences == frozenset({"chat", "side", "worker", "delivery"})  # delivery 只拿到 windows / close
    assert set(br.parameters["required"]) == {"action"}
    assert set(br.parameters["properties"]["action"]["enum"]) == {"browse", "windows", "close", "profiles", "stop", "give_files"}
    assert {"task", "task_id", "url", "files", "account_hint", "answer_to", "tab", "target", "profile", "device_id"} <= set(br.parameters["properties"])
    assert app.tools.get("browser.browse") and app.tools.get("browser.windows")
    for n in ("browser.observe", "browser.act", "browser.files"):  # 主 agent / 子 agent 拿不到 live browser 工具
        assert app.tools.get(n) is None
    sub = [s["function"]["name"] for s in app.tools.openai_schemas(audience="subagent", depth=1)]
    assert "browser__browse" not in sub and wire_name("web_fetch") in sub  # 子 agent 拿 web_fetch（S1 下新名，退回模式下 browser.open）
    assert set(OBSERVE["properties"]) == {"tab", "view", "query", "fields", "listen", "ref", "image"} and OBSERVE["required"] == ["tab"]
    assert set(ACT["required"]) == {"tab", "intent", "actions"}
    kinds = ACT["properties"]["actions"]["items"]["properties"]["kind"]["enum"]
    assert {"navigate", "click", "fill", "press", "scroll", "select", "set_checked", "hover", "drag", "wait"} <= set(kinds)
    assert set(FILES["properties"]["kind"]["enum"]) == {"upload", "download", "pdf"}
    assert "browser.report" in PLANNER_TOOLS and "browser.pay" in PLANNER_TOOLS and "browser.login" in PLANNER_TOOLS
    assert "checkout.submit" in CHECKOUT_TOOLS and "checkout.submit" not in PLANNER_TOOLS and "browser.pay" not in LOGIN_TOOLS
    assert "browser.bot_challenge" in PLANNER_TOOLS  # planner 现在包含 bot_challenge
    assert "bot_challenge.assess" in BOT_CHALLENGE_TOOLS and "bot_challenge.guide" in BOT_CHALLENGE_TOOLS


# ---------- 假运行时 ----------
class FakePage:
    url = "https://shop.example/cart"


class FakeRuntime:
    def __init__(self, task_id, root, state):
        self.task_id, self.root = task_id, root
        self.tabs, self.active, self.display, self.vnc_ws_port, self.downloads, self.n = {"t1": FakePage()}, "t1", None, None, [], 0
        self.acts = []
        self.closed = False

    @classmethod
    async def start(cls, task_id, root, state):
        return cls(task_id, root, state)

    def page(self, tab):
        return self.tabs["t1"]

    all_acts: list = []  # 所有实例做过的动作（任务结束后 runtime 会被收掉）
    texts = ["T 恤 x1\n合计 ¥99.00\n下单"]  # view(mode="text") 依次读到的页面正文，读完停在最后一个（结账前后重读比对）

    async def view(self, tab=None, mode="auto", query=None, ref=None, fields=None):
        self.n += 1
        shot = {"action_id": f"act_{self.n:04d}", "path": "/dev/null", "width": 1280, "height": 800}
        if mode == "text":
            self.reads = getattr(self, "reads", 0) + 1
            return {"tab": "t1", "url": FakePage.url, "title": "购物车", "text": self.texts[min(self.reads, len(self.texts)) - 1], "screenshot": shot}
        return {"tab": "t1", "url": FakePage.url, "title": "购物车", "content": '- button "下单" [ref=e9]', "screenshot": shot}

    async def act(self, a):
        self.acts.append(a)
        FakeRuntime.all_acts.append(a)
        return {"results": [{"index": 0, "kind": "click", "status": "done"}], "view": await self.view()}

    async def tabs_op(self, a):
        return {"tabs": [{"tab": "t1"}]}

    async def files(self, a, granted):
        return {"outcome": "downloaded", "downloads": []}

    async def save_state(self, p):
        pass

    async def close(self):
        self.closed = True


def worker_of(tools):
    return any(t["function"]["name"] == "browser__observe" for t in tools or [])


def tool_msgs(messages):
    return [m for m in messages if m.get("role") == "tool"]


@pytest.fixture
async def mgr(app):
    m = get_manager(app)
    m.runtime_factory = FakeRuntime.start
    yield m
    await m.shutdown()


async def test_idle_parent_handoff_uses_agent_dispatcher(app, mgr, monkeypatch):
    called = []
    monkeypatch.setattr(app.agent.recovery, "handoff_ready", called.append, raising=False)
    before = app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id='main'")["n"]
    entry = Entry(task=mk(Clock()), parent_session_id="main")

    mgr._finish(entry, "browser-subagent", {"status": "completed", "summary": "完成"}, "succeeded")

    assert called == ["main"]
    after = app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id='main'")["n"]
    assert after == before


async def test_browse_handoff_and_card(app, fake_llm, mgr):
    events = []
    q = app.bus.subscribe()

    def responder(messages, role, tools):
        if worker_of(tools):
            if not tool_msgs(messages):
                return tool_call("browser__observe", tab="t1")
            return tool_call("browser__report", status="completed", summary="购物车里有 1 件，总价 ¥99。来源 https://shop.example/cart")
        if any("browser_task_id" in (m.get("content") or "") for m in messages if m["role"] == "user"):
            return "看过了：购物车里 1 件，¥99。"
        if tool_msgs(messages):
            return "在看了。"
        return tool_call("browser__browse", task_id="new", task="打开 https://shop.example/cart，告诉我购物车里有什么", title="看购物车")

    original_browse = mgr.browse

    async def browse_until_reported(ctx, a):
        # 可见会话不等子任务；这里固定「浏览器先交回、主回合下一步再读」的时序，不依赖事件循环调度顺序。
        out = await original_browse(ctx, a)
        await mgr.entries[out["task_id"]].run
        return out

    mgr.browse = browse_until_reported
    fake_llm.responder = responder
    r = await app.agent.run_turn("看看我的购物车", session_id="main")
    assert r["status"] == "done" and "¥99" in r["text"]
    browse = json.loads(r["tool_calls"][0]["content"])
    assert browse["accepted"] and browse["task_id"].startswith("browser-task:") and browse["embed_token"].startswith("[[widget:wgt_")
    e = mgr.entries[browse["task_id"]]
    assert e.task.status == "completed" and e.runtime is None and e.runtime is None  # CLI（非 interactive）：结束即关窗
    row = app.db.one("SELECT * FROM subagents WHERE agent_id=?", (e.agent_id,))
    assert row["status"] == "succeeded" and row["delivered"] == 1 and "¥99" in row["result"]
    while not q.empty():
        events.append(q.get_nowait())
    cards = [ev["payload"] for ev in events if ev["event"] == "delta.presentation" and ev["payload"]["kind"] == "browser_task"]
    states = [c["data"]["browserTask"]["display_status"] for c in cards]
    assert states[0] == "queued" and "working" in states and states[-1] == "completed"
    assert any(c["data"]["browserTask"]["latest_screenshot"] for c in cards)
    assert any(ev["event"] == "computer.updated" for ev in events)
    # 工人会话里有完整转写（隐藏）
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id=?", (e.task.worker_session_id,))["n"] >= 4


async def test_takeover_pauses_agent_and_release_resumes(app, fake_llm, mgr):
    mgr.interactive = True
    gate = asyncio.Event()
    seen = {}

    def responder(messages, role, tools):
        if worker_of(tools):
            if any("用户刚才操作过浏览器" in (m.get("content") or "") for m in messages):
                seen["note"] = True
                return tool_call("browser__report", status="completed", summary="完成")
            return tool_call("browser__observe", tab="t1")
        return "好"

    async def hook(messages):
        if worker_of(fake_llm.calls[-1]["tools"]) and len(tool_msgs(messages)) == 1 and not seen.get("paused"):
            seen["paused"] = True
            gate.set()
            await asyncio.sleep(0.2)

    fake_llm.responder = responder
    fake_llm.hook = hook
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    out = await mgr.browse(ctx, {"task_id": "new", "task": "做点事"})
    tid = out["task_id"]
    await asyncio.wait_for(gate.wait(), 5)
    snap = await mgr.takeover(tid)
    assert snap["lease"]["control_owner"] == "user"
    n_calls = len(fake_llm.calls)
    await asyncio.sleep(1.5)
    assert mgr.entries[tid].task.status == "user_controlled"
    assert len(fake_llm.calls) <= n_calls + 1  # 接管期间 agent 不再调模型（至多已在进行的那一步）
    hb = await mgr.heartbeat(tid)
    assert hb["lease"]["control_owner"] == "user"
    rel = await mgr.release(tid, snap["lease"]["takeover_id"])
    assert rel["lease"]["control_owner"] == "agent"
    await asyncio.wait_for(mgr.entries[tid].run, 10)
    assert seen.get("note") and mgr.entries[tid].task.status == "completed"
    assert mgr.entries[tid].runtime is not None  # interactive：窗口保留供查看
    # 已完成但窗口还开着：给接管（bugs-0.3.9 A2，用户打开做完的窗口想接着自己操作时找不到入口）；交还后回到 completed
    assert mgr.record(mgr.entries[tid])["takeover_allowed"] is True
    again = await mgr.takeover(tid)
    assert again["lease"]["control_owner"] == "user" and again["task"]["display_status"] == "paused"
    back = await mgr.release(tid, again["lease"]["takeover_id"])
    assert back["lease"]["control_owner"] == "agent" and back["task"]["display_status"] == "completed" and back["task"]["takeover_allowed"] is True
    r = await mgr.end_and_release(tid)
    assert r == {"stopped_task_ids": [tid], "lease_released": True}
    assert tid not in [x["browser_task_id"] for x in mgr.context()["tasks"]] and "vnc_available" in mgr.context()
    await mgr.shutdown()


async def test_checkout_requires_payment_approval(app, fake_llm, mgr):
    def responder(messages, role, tools):
        names = {t["function"]["name"] for t in tools or []}
        if "checkout__submit" in names:
            done = [json.loads(m["content"]) for m in tool_msgs(messages)]
            if not done:
                return tool_call("checkout__prepare", tab="t1", status="ready", summary="T 恤 x1", merchant_name="Shop", final_amount_minor=9900, currency="CNY")
            if len(done) == 1:
                return tool_call("checkout__submit", tab="t1", checkout=done[0]["checkout"], submit_ref="e9")
            return tool_call("browser__report", status="needs_input", reason="payment", summary=f"未提交：{done[-1]['outcome']}")
        if worker_of(tools):
            if not tool_msgs(messages):
                return tool_call("browser__pay", tab="t1", instruction="买 1 件 T 恤并下单")
            # 异步结果是 user 消息；旧的 running 工具结果会一直留在上下文中。
            reports = [m["content"] for m in messages if m.get("role") == "user"
                       and isinstance(m.get("content"), str) and m["content"].startswith("[专家结果]")]
            if reports:
                parsed = json.loads(reports[-1].split("：", 1)[1])
                return tool_call("browser__report", status="needs_input", reason="payment", summary=parsed["summary"])
            return "结账专家已启动，等待结果。"
        return "好"

    fake_llm.responder = responder

    async def deny():
        for _ in range(100):
            rows = app.sentinel.list("pending")
            if rows:
                assert rows[0]["tool"] == "checkout.submit"
                app.sentinel.decide(rows[0]["approval_id"], "deny")
                return rows[0]
            await asyncio.sleep(0.05)

    d = asyncio.ensure_future(deny())
    out = await mgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "买 T 恤"})
    e = mgr.entries[out["task_id"]]
    await asyncio.wait_for(e.run, 10)
    apr = await d
    assert json.loads(apr["payload"])["amount_minor"] == 9900
    assert "not_submitted" in e.last_report["summary"] and e.last_report["status"] == "needs_input"
    assert not e.runtime or not [a for a in e.runtime.acts if a.get("intent") == "提交订单"]
    assert e.task.status == "awaiting_user_input"


def _checkout_flow(fake_llm, results):
    def responder(messages, role, tools):
        names = {t["function"]["name"] for t in tools or []}
        if "checkout__submit" in names:
            done = [json.loads(m["content"]) for m in tool_msgs(messages)]
            if not done:
                return tool_call("checkout__prepare", tab="t1", status="ready", summary="T 恤 x1", merchant_name="Shop", final_amount_minor=9900,
                                 currency="CNY", line_item_names=["T 恤"])
            if len(done) == 1:
                return tool_call("checkout__submit", tab="t1", checkout=done[0]["checkout"], submit_ref="e9")
            results.append(done[-1])
            return tool_call("browser__report", status="needs_input", reason="payment", summary=f"{done[-1]['outcome']} {done[-1].get('error', '')}")
        if worker_of(tools):
            if not tool_msgs(messages):
                return tool_call("browser__pay", tab="t1", instruction="买 1 件 T 恤并下单")
            reports = [m["content"] for m in messages if m.get("role") == "user"
                       and isinstance(m.get("content"), str) and m["content"].startswith("[专家结果]")]
            if reports:
                return tool_call("browser__report", status="needs_input", reason="payment", summary=json.loads(reports[-1].split("：", 1)[1])["summary"])
            return "结账专家已启动，等待结果。"
        return "好"

    fake_llm.responder = responder


async def _run_checkout(app, mgr, texts, decide="allow_once"):
    FakeRuntime.texts = texts
    FakeRuntime.all_acts = []
    asked = []

    async def answer():
        for _ in range(60):
            rows = app.sentinel.list("pending")
            if rows:
                asked.append(rows[0])
                app.sentinel.decide(rows[0]["approval_id"], decide)
                return
            await asyncio.sleep(0.05)

    d = asyncio.ensure_future(answer())
    try:
        out = await mgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "买 T 恤"})
        e = mgr.entries[out["task_id"]]
        await asyncio.wait_for(e.run, 10)
        d.cancel()
        return e, asked
    finally:
        FakeRuntime.texts = ["T 恤 x1\n合计 ¥99.00\n下单"]


async def test_checkout_amount_unreadable_no_card(app, fake_llm, mgr):
    """网页结账：页面上读不到金额 → 不出付款卡、不提交（读不到金额不让批）"""
    res = []
    _checkout_flow(fake_llm, res)
    e, asked = await _run_checkout(app, mgr, ["T 恤 x1\n下单"])
    assert asked == [] and res and res[-1]["error"] == "amount_unreadable"
    assert not [a for a in FakeRuntime.all_acts if a.get("intent") == "提交订单"]


async def test_checkout_amount_not_on_page_no_card(app, fake_llm, mgr):
    res = []
    _checkout_flow(fake_llm, res)
    e, asked = await _run_checkout(app, mgr, ["T 恤 x1\n合计 ¥129.00\n下单"])
    assert asked == [] and res[-1]["error"] == "amount_mismatch" and "¥129.00" in res[-1]["note"]


async def test_checkout_rereads_after_approval_and_stops_when_changed(app, fake_llm, mgr):
    """批准之后、点提交之前重读页面：金额变了不点，回去重新出卡"""
    res = []
    _checkout_flow(fake_llm, res)
    e, asked = await _run_checkout(app, mgr, ["T 恤 x1\n合计 ¥99.00\n下单", "T 恤 x1\n合计 ¥129.00\n下单"])
    assert len(asked) == 1 and res[-1]["error"] == "changed_after_approval"
    assert not [a for a in FakeRuntime.all_acts if a.get("intent") == "提交订单"]


async def test_checkout_item_gone_after_approval_stops(app, fake_llm, mgr):
    res = []
    _checkout_flow(fake_llm, res)
    e, asked = await _run_checkout(app, mgr, ["T 恤 x1\n合计 ¥99.00\n下单", "卫衣 x1\n合计 ¥99.00\n下单"])
    assert len(asked) == 1 and res[-1]["error"] == "changed_after_approval" and "T 恤" in res[-1]["note"]


async def test_checkout_same_page_after_approval_submits(app, fake_llm, mgr):
    res = []
    _checkout_flow(fake_llm, res)
    e, asked = await _run_checkout(app, mgr, ["T 恤 x1\n合计 ¥99.00\n下单"])
    assert len(asked) == 1 and res[-1]["outcome"] == "submitted"
    assert [a for a in FakeRuntime.all_acts if a.get("intent") == "提交订单"]


@pytest.mark.parametrize(("change", "expected_error", "expected_status"), [
    ("wrong_tab", "invalid_state", "ready"),
    ("record_only", "invalid_state", "ready"),
    ("missing_target", "needs_reference", "ready"),
    ("new_url", "changed_after_approval", "changed"),
    ("closed_tab", "changed_after_approval", "changed"),
    ("refused_click", None, "submission_unknown"),
])
async def test_checkout_consent_is_bound_to_the_order_page(mgr, monkeypatch, change, expected_error, expected_status):
    entry = Entry(task=mk(Clock()), parent_session_id="main")
    runtime = FakeRuntime(entry.task.task_id, mgr.root, None)
    entry.runtime = runtime
    checkout = CheckoutSpecialist(mgr, entry, {"instruction": "Test checkout"})
    prepared = await checkout.t_checkout_prepare({"tab": "t1", "status": "ready", "summary": "T-shirt", "final_amount_minor": 9900,
                                                   "currency": "CNY", "record_only": change == "record_only"})
    calls = []

    async def approve(*args):
        calls.append(args)
        if change == "new_url":
            runtime.page("t1").url = "https://other.example/cart"
        elif change == "closed_tab":
            def closed_page(tab):
                raise ActionRefused("unknown_tab", "Tab closed while waiting for approval")

            monkeypatch.setattr(runtime, "page", closed_page)
        return True

    async def refuse(action):
        assert change == "refused_click"
        return {"results": [{"status": "refused", "reason": "page_unresponsive"}], "view": await runtime.view()}

    monkeypatch.setattr(mgr, "approve", approve)
    monkeypatch.setattr(runtime, "act", refuse)
    args = {"tab": "t2" if change == "wrong_tab" else "t1", "checkout": prepared["checkout"]}
    if change != "missing_target":
        args["submit_ref"] = "e9"
    result = await checkout.t_checkout_submit(args)
    assert result.get("error") == expected_error
    assert result["outcome"] == ("unknown" if change == "refused_click" else "not_submitted")
    assert len(calls) == (1 if change in ("new_url", "closed_tab", "refused_click") else 0)
    assert entry.checkouts[prepared["checkout"]]["status"] == expected_status
    if change == "refused_click":
        assert not await checkout._paid_for(runtime, "t1")
        assert (await checkout.t_checkout_submit(args))["error"] == "invalid_state"


async def test_login_specialist_without_interactive_user(app, fake_llm, mgr):
    def responder(messages, role, tools):
        names = {t["function"]["name"] for t in tools or []}
        if "login__advance" in names and worker_of(tools):  # 登录专家
            if not tool_msgs(messages):
                return tool_call("login__advance", tab="t1", status="form", evidence="看到登录表单")
            last = json.loads(tool_msgs(messages)[-1]["content"])
            if last.get("state") == "needs_input":
                return tool_call("browser__report", status="needs_input", reason="sign_in",
                                 summary=f"需要登录 {last.get('site', 'shop.example')}", site=last.get("site", ""))
            return tool_call("browser__report", status="needs_input", reason="sign_in", summary="需要登录 shop.example")
        if worker_of(tools) and "browser__login" in names:
            if not tool_msgs(messages):
                return tool_call("browser__login", tab="t1", instruction="登录 shop.example")
            reports = [m["content"] for m in messages if m.get("role") == "user"
                       and isinstance(m.get("content"), str) and m["content"].startswith("[专家结果]")]
            if reports:
                parsed = json.loads(reports[-1].split("：", 1)[1])
                return tool_call("browser__report", status="needs_input", reason="sign_in", summary=parsed["summary"])
            return "登录专家已启动。"
        return "好"

    fake_llm.responder = responder
    out = await mgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "登录"})
    e = mgr.entries[out["task_id"]]
    await asyncio.wait_for(e.run, 10)
    assert e.last_report["status"] == "needs_input" and e.task.status == "needs_user"


async def test_login_takeover_tells_user_in_chat_and_resumes(app, fake_llm, mgr):
    """登录要他接管：发起的会话里说一句、弹通知（只标卡片他看不到）；接管、交还后登录专家接着走（T3 12306 登录，B6）。"""
    from pam.store.events import BOT_MESSAGE

    mgr.interactive = True
    bots: list = []
    app.bus.observe(lambda ev: bots.append(ev["payload"]) if ev["event"] == BOT_MESSAGE else None)

    def responder(messages, role, tools):
        names = {t["function"]["name"] for t in tools or []}
        if "login__advance" in names and worker_of(tools):
            done = tool_msgs(messages)
            if not done:
                return tool_call("login__advance", tab="t1", status="form", evidence="看到 12306 登录表单")
            if len(done) == 1:
                return tool_call("login__advance", tab="t1", status="authenticated", evidence="右上角显示已登录")
            return tool_call("browser__report", status="completed", summary="已登录")
        if worker_of(tools) and "browser__login" in names:
            if not tool_msgs(messages):
                return tool_call("browser__login", tab="t1", instruction="登录 12306")
            if any(isinstance(m.get("content"), str) and m["content"].startswith("[专家结果]") for m in messages if m.get("role") == "user"):
                return tool_call("browser__report", status="completed", summary="登录好了，接着订票")
            return "登录专家已启动。"
        return "好"

    fake_llm.responder = responder
    out = await mgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "订票"})
    e = mgr.entries[out["task_id"]]
    for _ in range(100):
        if e.task.status == "needs_user":
            break
        await asyncio.sleep(0.05)
    ask = app.db.one("SELECT content FROM messages WHERE session_id='main' AND json_extract(meta,'$.takeover_ask')=1")
    assert ask and "我来操作" in ask["content"] and "交还" in ask["content"], ask
    assert any(b.get("session_id") == "main" and "我来操作" in (b.get("notify_body") or "") for b in bots), bots
    snap = await mgr.takeover(out["task_id"])
    await mgr.release(out["task_id"], snap["lease"]["takeover_id"])
    await asyncio.wait_for(e.run, 10)
    assert e.last_report["status"] == "completed"
    await mgr.shutdown()


# ---------- RPC（网关） ----------
async def test_browser_rpc(client, app, fake_llm, mgr):
    from test_gateway import connect, login

    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    hold = asyncio.Event()
    mgr.interactive = True

    async def hook(messages):
        if worker_of(fake_llm.calls[-1]["tools"]):
            await hold.wait()

    fake_llm.hook = hook
    fake_llm.responder = lambda m, r, t: tool_call("browser__report", status="completed", summary="ok") if worker_of(t) else "好"
    out = await mgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "看看", "title": "RPC 测试"})
    tid = out["task_id"]
    await asyncio.sleep(0.2)

    async def call(m, p=None):
        r = await w.req(m, p, timeout=10)
        assert r["ok"], (m, r.get("error"))
        return r["result"]

    s = (await call("browser.sessions"))["sessions"]
    assert s[0]["browser_task_id"] == tid and s[0]["title"] == "RPC 测试" and s[0]["vnc_url"] == f"/v1/browser/vnc?task={tid}"
    ctxr = await call("computer.context")
    assert ctxr["available"] and ctxr["tasks"][0]["browser_task_id"] == tid
    a = await call("browser_stream.attach", {"browser_task_id": tid})
    assert a["available"] is False and a["reconnect_delays_ms"] == [500, 1000, 2000, 5000, 10000] and a["vnc_page"].endswith(tid)
    li = await call("browser_task.lease_info", {"task_id": tid})
    assert li["lease_route"].startswith("local:") and li["lease"]["task_id"] == tid and "vm_uuid" not in li["lease"] and "vnc_ws_port" in li["lease"]
    t = await call("browser_task.takeover", {"browser_task_id": tid})
    assert t["lease"]["control_owner"] == "user" and t["presented_task_id"] == tid
    hb = await call("browser_task.heartbeat", {"browser_task_id": tid})
    assert hb["lease"]["control_expires_at_ms"] >= t["lease"]["control_expires_at_ms"]
    r = await w.req("browser_task.release", {"browser_task_id": tid, "takeover_id": "to_bad"})
    assert r["error"]["code"] == "browser_control_conflict"
    rel = await call("browser_task.release", {"browser_task_id": tid, "takeover_id": t["lease"]["takeover_id"]})
    assert rel["lease"]["control_owner"] == "agent"
    assert (await call("browser_task.get", {"browser_task_id": tid}))["task"]["browser_task_id"] == tid
    hold.set()
    await asyncio.wait_for(mgr.entries[tid].run, 10)
    st = await call("browser_task.stop", {"browser_task_id": tid})
    assert st["stopped"] and st["task"]["status"] == "stopped"
    assert tid in [x["browser_task_id"] for x in (await call("computer.context"))["tasks"]]
    await call("browser_task.end_and_release", {"browser_task_id": tid})  # 已停止的任务也能从列表移除
    assert tid not in [x["browser_task_id"] for x in (await call("computer.context"))["tasks"]]
    r = await w.req("browser_task.takeover", {"browser_task_id": tid})
    assert r["error"]["code"] == "invalid_state"
    r = await w.req("browser_task.stop", {"browser_task_id": "browser-task:nope"})
    assert r["error"]["code"] == "not_found"
    r = await w.req("browser_task.takeover", {})
    assert r["error"]["code"] == "bad_request"
    ev = await w.until(lambda f: f.get("event") == "delta.presentation" and f["payload"]["kind"] == "browser_task")
    assert ev["payload"]["data"]["browserTask"]["browser_task_id"] == tid
    # 截图 / websockify 鉴权
    assert (await client.get(f"/v1/browser/screenshot?task={tid}&action=latest")).status == 401
    r = await client.get(f"/v1/browser/websockify?task={tid}&access_token={tok['access_token']}")
    assert r.status == 409
    await mgr.shutdown()


async def test_takeover_allowed_only_foreground(app, fake_llm, mgr):
    """BU-13：定时 / 主动任务 takeover_allowed=false，takeover 回 invalid_state；手动窗口可接管，标题按语言。"""
    mgr.interactive = True
    hold = asyncio.Event()

    async def hook(messages):
        if worker_of(fake_llm.calls[-1]["tools"]):
            await hold.wait()

    fake_llm.hook = hook
    fake_llm.responder = lambda m, r, t: tool_call("browser__report", status="completed", summary="ok") if worker_of(t) else "好"
    fg = (await mgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "看看"}))["task_id"]
    bg = (await mgr.browse(ToolContext(session_id="main", origin="schedule", turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "定时看看"}))["task_id"]
    await asyncio.sleep(0.2)
    assert mgr.record(mgr.entries[fg])["takeover_allowed"] is True
    assert mgr.record(mgr.entries[bg])["takeover_allowed"] is False
    with pytest.raises(LeaseError) as ei:
        await mgr.takeover(bg)
    assert ei.value.code == "invalid_state"
    hold.set()
    mine = await mgr.lease_new()
    assert mine["takeover_allowed"] is True and mine["owner_kind"] == "user"
    assert mine["title"] == ("My browser" if app.cfg.language == "en" else "我的浏览器")
    await mgr.shutdown()


# ---------- 真实 Playwright（headless） ----------
PAGE = """<!doctype html><html><head><title>PAM 测试页</title></head><body>
<h1>浏览器测试</h1><label>名字 <input id="n" name="n"></label>
<button onclick="document.getElementById('out').textContent='你好，'+document.getElementById('n').value">点我</button>
<p id="out">等待</p><select id="s" aria-label="颜色"><option value="r">红</option><option value="b">蓝</option></select>
<a href="/two">第二页</a></body></html>"""


@pytest.fixture
async def site(monkeypatch):
    monkeypatch.setattr("pam.browser.runtime.LAN_GUARD", False)  # 测试页在宿主 127.0.0.1：Mac 上云浏览器默认拦本机 / 内网地址（T-045）
    monkeypatch.setattr("pam.browser.runtime.BWRAP", False)  # Linux 上 Chromium 默认在 bwrap 独立网络命名空间里，到不了宿主回环（页面打不开、标题是空或 127.0.0.1）：本组用例不测沙箱，直接在宿主网络里跑

    async def one(req):
        return web.Response(text=PAGE, content_type="text/html")

    async def two(req):
        return web.Response(text="<html><head><title>第二页</title></head><body><p>到了</p></body></html>", content_type="text/html")

    wa = web.Application()
    wa.router.add_get("/", one)
    wa.router.add_get("/two", two)
    runner = web.AppRunner(wa)
    await runner.setup()
    s = web.TCPSite(runner, "127.0.0.1", 0)
    await s.start()
    port = s._server.sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    await runner.cleanup()


def ref_of(content: str, pat: str) -> str:
    m = re.search(pat + r".*?\[ref=(e\d+)\]", content)
    assert m, content
    return m.group(1)


async def test_tab_rpcs_with_real_runtime(app, mgr, tmp_path):
    skip_unless_live_display()  # 真起浏览器（xvfb 模式下要 Xvfb + x11vnc + websockify）
    from pam.entry.rpc import Rpc
    from pam.base.rpc_base import RpcError

    task = mk(Clock())
    task.set_status("running")
    rt = await BrowserRuntime.start(task.task_id, tmp_path / "tabs")
    mgr.entries[task.task_id] = Entry(task=task, parent_session_id="main", runtime=rt)
    rpc = Rpc(app, asyncio.ensure_future)
    params = {"browser_task_id": task.task_id}
    try:
        # 不开宿主 127.0.0.1 的测试页：Linux 上 Chromium 在 bwrap 独立网络命名空间里，到不了宿主回环
        # 开标签页只认 http(s)（web_url：data:/file: 一律拒），所以开一个空白页就够：这里测的是标签页 RPC，不是页面内容
        await rt.tabs_op({"kind": "open"})
        listed = await rpc.call("browser_task.tab_list", params)
        assert len(listed["tabs"]) == 2
        selected = await rpc.call("browser_task.tab_select", {**params, "tab": "t1"})
        assert selected["task"]["tabs"][0]["active"] is True
        for method in ("browser_task.tab_select", "browser_task.tab_close"):
            with pytest.raises(RpcError) as exc:
                await rpc.call(method, params)
            assert exc.value.code == "bad_request"
            with pytest.raises(RpcError) as exc:
                await rpc.call(method, {**params, "tab": "missing"})
            assert exc.value.code == "unknown_tab"
        await rpc.call("browser_task.tab_close", {**params, "tab": "t2"})
        closed = await rpc.call("browser_task.tab_close", {**params, "tab": "t1"})
        assert len(closed["tabs"]) == 1
        assert closed["tabs"][0]["url"] == "about:blank" and closed["tabs"][0]["active"]
        assert closed["task"]["tabs"] == closed["tabs"]
    finally:
        await rt.close()
        mgr.entries.pop(task.task_id)


async def test_runtime_playwright_local(tmp_path, site):
    skip_unless_live_display()  # 真起浏览器（同上）
    rt = await BrowserRuntime.start("browser-task:t", tmp_path / "bt", tmp_path / "state.json")
    try:
        v = (await rt.act({"tab": "t1", "actions": [{"kind": "navigate", "url": site}]}))["view"]
        assert v["title"] == "PAM 测试页" and (tmp_path / "bt" / "screens" / f"{v['screenshot']['action_id']}.jpg").is_file()
        box, btn, sel = ref_of(v["content"], "textbox"), ref_of(v["content"], 'button "点我"'), ref_of(v["content"], "combobox")
        out = await rt.act({"tab": "t1", "intent": "填名字并点按钮", "actions": [
            {"kind": "fill", "ref": box, "text": "小明"}, {"kind": "click", "ref": btn}, {"kind": "select", "ref": sel, "value": "b"},
            {"kind": "press", "key": "Tab"}, {"kind": "scroll", "direction": "down"}]})
        assert [r["status"] for r in out["results"]] == ["done"] * 5, out["results"]
        assert "你好，小明" in out["view"]["content"]
        el = await rt.view("t1", "element", ref=sel, fields=["value", "role"])
        assert el["element"]["value"] == "b"
        txt = await rt.view("t1", "text", query="你好")
        assert txt["text"].strip() == "你好，小明"
        bad = await rt.act({"tab": "t1", "actions": [{"kind": "click", "ref": "e999"}, {"kind": "click", "ref": btn}]})
        assert bad["results"] == [{"index": 0, "kind": "click", "status": "refused", "reason": "not_visible", "detail": bad["results"][0]["detail"]}]
        look = await rt.act({"tab": "t1", "actions": [{"kind": "click", "look": "页面底部的 “第二页” 链接"}]})
        assert look["results"][0]["status"] == "done" and look["view"]["title"] == "第二页"
        tabs = await rt.tabs_op({"kind": "open", "url": site})
        assert tabs["opened"] == "t2" and len(tabs["tabs"]) == 2
        await rt.tabs_op({"kind": "close", "tab": "t2"})
        assert [t["tab"] for t in await rt.tab_list()] == ["t1"]
        pdf = await rt.files({"tab": "t1", "kind": "pdf"}, {})
        assert pdf["outcome"] == "saved"
        await rt.save_state(tmp_path / "state.json")
        assert (tmp_path / "state.json").is_file()
    finally:
        await rt.close()


async def test_runtime_lan_guard_blocks_local(tmp_path, site, monkeypatch):
    """没有 bwrap 独立网络的平台（Mac / Windows）：云浏览器打不开本机 / 内网地址（T-045）。"""
    skip_unless_live_display()  # 真起浏览器（同上）
    monkeypatch.setattr("pam.browser.runtime.LAN_GUARD", True)
    monkeypatch.setattr("pam.browser.runtime.BWRAP", False)
    rt = await BrowserRuntime.start("browser-task:g", tmp_path / "bg")
    try:
        out = await rt.act({"tab": "t1", "actions": [{"kind": "navigate", "url": site}]})
        assert out["results"][0]["status"] != "done" or "PAM 测试页" not in (out["view"].get("title") or ""), out["results"]
        assert rt._host_ok.get("127.0.0.1") is False
    finally:
        await rt.close()


@pytest.mark.live  # 真连 example.com：PAM_LIVE=1 才跑
async def test_runtime_playwright_example_com(tmp_path):
    rt = await BrowserRuntime.start("browser-task:x", tmp_path / "bt")
    try:
        v = (await rt.act({"tab": "t1", "actions": [{"kind": "navigate", "url": "https://example.com"}]}))["view"]
        assert v["title"] == "Example Domain" and "Learn more" in v["content"]
    finally:
        await rt.close()


async def test_browse_end_to_end_real_browser(app, fake_llm, site):
    """主 agent → browser.browse → 浏览器 agent 在真实 headless Chromium 里 observe/act → report → handoff 回主聊天。"""
    skip_unless_live_display()  # 真起浏览器（同上）
    m = get_manager(app)

    def responder(messages, role, tools):
        if worker_of(tools):
            tm = tool_msgs(messages)
            if not tm:
                return tool_call("browser__observe", tab="t1")
            last = json.loads(tm[-1]["content"])
            if len(tm) == 1:
                content = last["content"]
                return tool_call("browser__act", tab="t1", intent="填名字", actions=[{"kind": "fill", "ref": ref_of(content, "textbox"), "text": "pam"},
                                                                                {"kind": "click", "ref": ref_of(content, 'button "点我"'), "effect": "none"}])
            assert "你好，pam" in last["view"]["content"]
            return tool_call("browser__report", status="completed", summary=f"页面标题是 {last['view']['title']}，按钮点后显示 你好，pam")
        if any("browser_task_id" in (x.get("content") or "") for x in messages if x["role"] == "user"):
            return "页面标题是「PAM 测试页」。"
        if tool_msgs(messages):  # 派完任务：先简短回复，结果回来再答
            return "我在浏览器里打开看看，稍等。"
        return tool_call("browser__browse", task_id="new", task="打开页面，填名字 pam 并点按钮，告诉我标题", url=site)

    fake_llm.responder = responder
    try:
        dispatched = await app.agent.run_turn("用浏览器打开测试页", session_id="main")
        assert dispatched["status"] == "done"
        assert len(m.entries) == 1
        task_id, entry = next(iter(m.entries.items()))
        await asyncio.wait_for(entry.run, 60)
        if agent_tasks():
            await asyncio.wait_for(asyncio.gather(*list(agent_tasks())), 30)
        row = app.db.one("SELECT * FROM subagents WHERE agent_id=?", (entry.agent_id,))
        assert row["status"] == "succeeded" and row["delivered"] == 1 and "你好，pam" in row["result"]
        replies = [x["content"] for x in app.session_store.history("main") if x["role"] == "assistant"]
        assert any("PAM 测试页" in text for text in replies)
    finally:
        for task_id in list(m.entries):
            await m.end_and_release(task_id)
        await m.shutdown()


async def test_screenshot_after_restart_reads_disk(client, app, mgr):
    """Core 重启后内存 entries 为空：旧卡片截图按约定路径从盘上取；task_id 不合格式（路径穿越）一律 404"""
    from test_gateway import login

    tok = (await login(client, app))["access_token"]
    tid = "browser-task:12345678-1234-1234-1234-1234567890ab"
    d = mgr.root / "tasks" / re.sub(r"[^\w-]", "_", tid) / "screens"
    d.mkdir(parents=True)
    (d / "act_0001.jpg").write_bytes(b"\xff\xd8one")
    (d / "act_0002.jpg").write_bytes(b"\xff\xd8two")
    assert tid not in mgr.entries
    h = {"Authorization": f"Bearer {tok}"}
    r = await client.get(f"/v1/browser/screenshot?task={tid}&action=act_0001", headers=h)
    assert r.status == 200 and await r.read() == b"\xff\xd8one"
    r = await client.get(f"/v1/browser/screenshot?task={tid}&action=latest", headers=h)
    assert r.status == 200 and await r.read() == b"\xff\xd8two"
    assert (await client.get(f"/v1/browser/screenshot?task={tid}&action=act_0009", headers=h)).status == 404
    assert (await client.get(f"/v1/browser/screenshot?task={tid}&action=act_{'1' * 300}", headers=h)).status == 404  # 超长不能 500
    assert (await client.get(f"/v1/browser/screenshot?task={tid}&action=../../x", headers=h)).status == 404
    for bad in ("../../etc", "browser-task:..%2F..%2Fx", "browser-task:nope"):
        assert (await client.get(f"/v1/browser/screenshot?task={bad}&action=act_0001", headers=h)).status == 404
    assert mgr.screenshot_path("../" + tid, "act_0001") is None
    assert mgr.screenshot_path(tid + "\n", "act_0001") is None and mgr.screenshot_path(tid, "act_0001\n") is None
    (d / "act_10000.jpg").write_bytes(b"\xff\xd8big")  # 过万张后按数字取最新，不按字符串
    assert mgr.latest_screenshot_on_disk(tid) == "act_10000"


async def test_screenshot_live_is_current_frame_with_fallback(client, app, mgr, monkeypatch):
    """bugs-0.3.9 A2：查看器垫底的截图以前取的是 agent 最后一步存的那张（40 分钟里 7 次都是同一张 44140 B），窗口里后来变成什么样都看不到。
    action=live 现截窗口此刻的画面；窗口没在运行 / 截不出来时退回最近一步的；live / latest 都不让客户端缓存。"""
    from test_gateway import login

    from pam.browser import manager as M

    tok = (await login(client, app))["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    mgr.interactive = True
    rec = await mgr.lease_new()
    tid = rec["browser_task_id"]
    e = mgr.entries[tid]
    d = mgr.screens_dir(tid)
    d.mkdir(parents=True, exist_ok=True)
    (d / "act_0001.jpg").write_bytes(b"\xff\xd8step")
    assert (await client.get(f"/v1/browser/screenshot?task={tid}&action=live")).status == 401
    # 假运行时没有 live_jpeg（等同截不出来）：退回最近一步的截图，同样不缓存
    r = await client.get(f"/v1/browser/screenshot?task={tid}&action=live", headers=h)
    assert r.status == 200 and await r.read() == b"\xff\xd8step" and r.headers["Cache-Control"] == "no-store"
    r = await client.get(f"/v1/browser/screenshot?task={tid}&action=latest", headers=h)
    assert r.status == 200 and r.headers["Cache-Control"] == "no-store"
    r = await client.get(f"/v1/browser/screenshot?task={tid}&action=act_0001", headers=h)
    assert r.status == 200 and "max-age=3600" in r.headers["Cache-Control"]  # 一张图一个地址的照旧长缓存
    # 运行时能截：每次是当时的画面
    frames = iter([b"\xff\xd8now-1", b"\xff\xd8now-2", b"\xff\xd8now-3"])
    calls = []

    async def live_jpeg(tab=None):
        calls.append(1)
        return next(frames)

    e.runtime.live_jpeg = live_jpeg
    monkeypatch.setattr(M, "LIVE_SHOT_MIN_S", 0.0)
    before = e.task.expires_at
    r = await client.get(f"/v1/browser/screenshot?task={tid}&action=live&access_token={tok}")  # vnc 页用查询参数带令牌
    assert r.status == 200 and await r.read() == b"\xff\xd8now-1" and r.headers["Cache-Control"] == "no-store" and r.content_type == "image/jpeg"
    r = await client.get(f"/v1/browser/screenshot?task={tid}&action=live", headers=h)
    assert await r.read() == b"\xff\xd8now-2"
    assert e.task.expires_at == before, "看截图不续窗口租约"
    # 间隔内重复要图：给上一张，不再截
    monkeypatch.setattr(M, "LIVE_SHOT_MIN_S", 60.0)
    r = await client.get(f"/v1/browser/screenshot?task={tid}&action=live", headers=h)
    assert await r.read() == b"\xff\xd8now-2" and len(calls) == 2
    # 截图抛错（页面正在跳转 / 超时）：退回最近一步的
    monkeypatch.setattr(M, "LIVE_SHOT_MIN_S", 0.0)

    async def boom(tab=None):
        raise RuntimeError("Page.captureScreenshot timeout")

    e.runtime.live_jpeg = boom
    r = await client.get(f"/v1/browser/screenshot?task={tid}&action=live", headers=h)
    assert r.status == 200 and await r.read() == b"\xff\xd8step"
    # 窗口关了：不再现截；任务不存在 404
    await mgr.end_and_release(tid)
    assert await mgr.live_screenshot(tid) is None
    r = await client.get(f"/v1/browser/screenshot?task={tid}&action=live", headers=h)
    assert r.status == 200 and await r.read() == b"\xff\xd8step"
    assert (await client.get("/v1/browser/screenshot?task=browser-task:nope&action=live", headers=h)).status == 404


# ---------- 点名云电脑 / 浏览器：模型自己选 browser.browse（R4：不再按关键词预载、改写） ----------
# 点名云电脑 / 浏览器的无预载、无改写用例在 test_browser_explicit_routing.py；这里只留「模型自己派了浏览器任务，聊天里出任务卡」。
CLOUD_PC_SAY = [("[冒烟] 用云电脑打开 https://example.com，告诉我页面标题", False), ("用云电脑打开 example.com", True)]


@pytest.mark.parametrize("text,side", CLOUD_PC_SAY)
async def test_model_dispatches_browse_and_gets_task_card(app, fake_llm, mgr, text, side):
    """模型自己选 browser.browse（浏览器组没预载也行，调到没加载的组 Agent 替它加载）：本轮有浏览器任务卡；系统提示里没有关键词触发的点名指令。"""
    first = {}

    def responder(messages, role, tools):
        if worker_of(tools):
            if not tool_msgs(messages):
                return tool_call("browser__observe", tab="t1")
            return tool_call("browser__report", status="completed", summary="页面标题 Example Domain")
        if any("browser_task_id" in (m.get("content") or "") for m in messages if m["role"] == "user"):
            return "标题是 Example Domain。"
        if tool_msgs(messages):
            return "在云电脑里打开了。"
        first.setdefault("system", prompt_of(messages))
        return tool_call("browser__browse", task_id="new", task="打开 https://example.com，读出页面标题", url="https://example.com", title="看标题")

    fake_llm.responder = responder
    q = app.bus.subscribe()
    sid = app.session_store.new_session("side", title="旁聊") if side else "main"
    r = await app.agent.run_turn(text, session_id=sid)
    assert r["status"] == "done"
    assert "他这句点名要用云电脑" not in first["system"]
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    assert any(ev["event"] == "delta.presentation" and ev["payload"]["kind"] == "browser_task" for ev in events)


# ---------- http 入口下的查看器：画面能看也能操作（C1：Tailscale http 不是 secure context） ----------
def _lan_ip() -> str | None:
    """本机一个非回环 IPv4：http://<它> 不是 secure context（localhost 是），用来复现 Tailscale / 局域网 http 入口。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
        return None if ip.startswith("127.") else ip
    except OSError:
        return None


@pytest.mark.skipif(not __import__("pam.browser.runtime", fromlist=["vnc_capable"]).vnc_capable()[0], reason="没有 Xvfb + x11vnc + websockify（只在 Linux 部署跑）")
@pytest.mark.skipif(_lan_ip() is None, reason="没有非回环地址，造不出非 secure context")
async def test_vnc_viewer_http_insecure_context_can_type(app, site, tmp_path, monkeypatch):
    """http://<局域网 IP> 打开 /v1/browser/vnc：不是 secure context，也不报 noVNC 的 secure context 错；接管后在画面里点地址栏、
    真实键入网址回车，画面变了，浏览器真的跳到了那一页（键盘、鼠标都经 noVNC 进了 x11vnc）。"""
    from aiohttp.test_utils import TestServer
    from playwright.async_api import async_playwright

    from pam.entry.gateway import Gateway

    monkeypatch.setattr("pam.browser.runtime.BWRAP", False)  # 要键入的测试页在宿主 127.0.0.1，bwrap 的独立网络命名空间里到不了
    monkeypatch.setattr("pam.browser.runtime.LAN_GUARD", False)
    m = get_manager(app)
    web_dir = tmp_path / "webdist"
    web_dir.mkdir()
    (web_dir / "index.html").write_text("<html>pam web</html>")
    ip = _lan_ip()
    srv = TestServer(Gateway(app, web_dir).make_app(), host="0.0.0.0")
    await srv.start_server()
    base = f"http://{ip}:{srv.port}"
    try:
        lease = await m.lease_new("C1")
        tid = lease["browser_task_id"]

        import aiohttp

        async with aiohttp.ClientSession() as s:
            # 在测试网关登记设备，再从局域网用设备凭据登录。浏览器和令牌都来自非回环路径。
            device = app.auth.login("web-c1", "web", "C1")
            r = await s.post(f"{base}/v1/auth/device", json={"node_id": "web-c1", "platform": "web",
                                                           "secret": device["device_secret"]})
            assert r.status == 200
            tok = (await r.json())["access_token"]
        target = site + "/two"
        async with async_playwright() as pw:
            # 完整 Chromium 的新 headless：和运行时用同一份二进制，不另装 headless shell；
            # --no-proxy-server：conftest 把 HTTP_PROXY 设成死代理，局域网 IP 不是回环，不关会走它
            b = await pw.chromium.launch(channel="chromium", args=["--no-proxy-server"])
            p = await b.new_page(viewport={"width": 1280, "height": 900})
            logs: list[str] = []
            p.on("console", lambda msg: logs.append(f"{msg.type}: {msg.text}"))
            await p.goto(f"{base}/v1/browser/vnc?task={tid}&access_token={tok}&takeover=1")
            assert await p.evaluate("window.isSecureContext") is False
            canvas = p.locator("#screen canvas")
            await canvas.wait_for(timeout=20000)
            for _ in range(100):  # 等接管生效（控制按钮变成交还）
                if m.entries[tid].task.control_owner == "user":
                    break
                await asyncio.sleep(0.2)
            assert m.entries[tid].task.control_owner == "user"
            await asyncio.sleep(1.5)
            before = await canvas.screenshot()
            box = await canvas.bounding_box()
            # 地址栏：Chromium 顶部 tab 栏约 38px + 地址栏中线约 22px（远端 1280 宽，按画面缩放换算）
            scale = box["width"] / 1280
            await p.mouse.click(box["x"] + 400 * scale, box["y"] + 60 * scale)
            await asyncio.sleep(0.5)
            await p.keyboard.type(target, delay=30)
            await p.keyboard.press("Enter")
            page = m.entries[tid].runtime.page(None)
            for _ in range(60):
                if page.url.rstrip("/").endswith("/two"):
                    break
                await asyncio.sleep(0.25)
            await asyncio.sleep(1.5)
            after = await canvas.screenshot()
            await b.close()
        assert page.url.rstrip("/").endswith("/two"), page.url  # 键入经 noVNC → x11vnc → Chromium 真生效
        assert before != after  # 画面跟着变了
        assert not [x for x in logs if "secure context" in x], logs
    finally:
        await m.shutdown()
        await srv.close()


# ---------- 手机嵌入的查看器：实时流通时出画面，不通时截图垫底是当前画面并会刷新，画面区 0 高时按宿主尺寸铺开（bugs-0.3.9 A2） ----------
PHONE_HOST = """window.__host = []; window.PamBrowserHost = {
  post: (s) => { const o = JSON.parse(s); window.__host.push({conn: o.conn, reason: o.reason || '', view: o.view}); },
  viewport: () => '387x700' };"""
SHOT_STATE = """() => { const s = document.getElementById('shot'), m = document.getElementById('main'), c = document.querySelector('#screen canvas');
  return {shot: getComputedStyle(s).display, natural: s.naturalWidth, box: [Math.round(s.getBoundingClientRect().width), Math.round(s.getBoundingClientRect().height)],
          main: [m.clientWidth, m.clientHeight], canvas: c ? [Math.round(c.getBoundingClientRect().width), Math.round(c.getBoundingClientRect().height)] : null,
          conns: window.__host.map((x) => x.conn + (x.reason ? '/' + x.reason : '')), view: (window.__host[window.__host.length - 1] || {}).view} }"""


@pytest.mark.skipif(not __import__("pam.browser.runtime", fromlist=["vnc_capable"]).vnc_capable()[0], reason="没有 Xvfb + x11vnc + websockify（只在 Linux 部署跑）")
async def test_vnc_viewer_phone_embed_live_and_screenshot_fallback(app, tmp_path):
    """按手机视口（387×700、embed=1、PamBrowserHost）打开查看器：
    1. 实时流通：连上后画布有尺寸、截图撤掉；连上之前截图已经垫在画面位置。
    2. websockify 连不上（公网入口不转发 WebSocket 时就是这样）：状态 failed，但画面位置是窗口此刻的截图，远端页面变了它跟着变。
    3. 页面高度被算成 0（Android WebView wrap_content）：按 PamBrowserHost.viewport() 给的尺寸铺开，画面区不再是 0 高。"""
    from aiohttp.test_utils import TestServer
    from playwright.async_api import async_playwright

    from pam.entry.gateway import Gateway

    m = get_manager(app)
    web_dir = tmp_path / "webdist"
    web_dir.mkdir()
    (web_dir / "index.html").write_text("<html>pam web</html>")
    srv = TestServer(Gateway(app, web_dir).make_app(), host="127.0.0.1")
    await srv.start_server()
    base = f"http://127.0.0.1:{srv.port}"
    try:
        tid = (await m.lease_new("A2"))["browser_task_id"]
        remote = m.entries[tid].runtime.page(None)
        # set_content 不走网络：沙箱里的 Chromium 连不到宿主 127.0.0.1（--disable-host-loopback），不能用本机测试站点
        await remote.set_content("<body style='margin:0;background:#fff'><h1 style='font-size:120px'>第一页</h1></body>")

        import aiohttp

        async with aiohttp.ClientSession() as s:
            r = await s.post(base + "/v1/auth/login", json={"node_id": "android-a2", "platform": "android", "display_name": "A2"},
                             headers={"X-Pam-Local": app.local_token})
            tok = (await r.json())["access_token"]
        url = f"{base}/v1/browser/vnc?task={tid}&embed=1&lang=zh#access_token={tok}"

        logs: list[str] = []

        async def phone(b):
            ctx = await b.new_context(viewport={"width": 387, "height": 700}, device_scale_factor=2, has_touch=True, is_mobile=True)
            p = await ctx.new_page()
            await p.add_init_script(PHONE_HOST)
            logs.clear()
            p.on("console", lambda msg: logs.append(f"{msg.type}: {msg.text}"[:300]))
            p.on("pageerror", lambda err: logs.append(f"pageerror: {err}"[:300]))
            return p

        async def until(p, conn):  # 等查看器报出某个连接状态；等不到时把页面状态和控制台带进失败信息
            try:
                await p.wait_for_function(f"window.__host.some((x) => x.conn === '{conn}')", timeout=30000)
            except Exception:
                raise AssertionError(f"没等到 conn={conn}：{await p.evaluate(SHOT_STATE)} 控制台 {logs[-12:]}") from None

        async with async_playwright() as pw:
            b = await pw.chromium.launch(channel="chromium")
            # 1. 实时流通
            p = await phone(b)
            early = []
            await p.expose_function("__early", lambda v: early.append(v))
            # load 不冒泡，在 document 上用捕获收；不能等 DOMContentLoaded 再挂（它排在模块脚本之后，那时第一张截图早到了）
            await p.add_init_script("""document.addEventListener('load', (e) => { if (e.target && e.target.id === 'shot' &&
              !window.__host.some((x) => x.conn === 'connected')) window.__early(e.target.naturalWidth); }, true);""")

            async def slow_module(route):  # noVNC 模块晚 1.5 s 才到（公网入口上整套脚本要十几秒）：这段时间里只有截图
                await asyncio.sleep(1.5)
                await route.continue_()

            await p.route("**/v1/browser/novnc/**/rfb.js", slow_module)
            await p.goto(url)
            await until(p, "connected")
            st = await p.evaluate(SHOT_STATE)
            assert st["shot"] == "none" and st["main"] == [387, 700] and st["view"] == "387x700", st
            assert st["canvas"] and st["canvas"][0] > 300 and st["canvas"][1] > 100, st  # 1280×880 的远端画面按宽度缩进 387 宽
            assert early and early[0] > 0, "第一帧之前画面位置应该已经有截图"
            await p.context.close()

            # 2. 画面流连不上
            p = await phone(b)
            shots = []
            p.on("response", lambda r: shots.append(r.status) if "/v1/browser/screenshot" in r.url and "action=live" in r.url else None)

            async def refuse(ws):
                await ws.close(code=1011, reason="blocked")

            await p.route_web_socket("**/v1/browser/websockify*", refuse)
            await p.goto(url)
            await until(p, "failed")
            await p.wait_for_function("document.getElementById('shot').naturalWidth > 0", timeout=10000)
            st = await p.evaluate(SHOT_STATE)
            assert st["shot"] == "block" and st["natural"] > 0 and st["box"] == [387, 700], st
            before = await p.locator("#shot").screenshot()
            await remote.set_content("<body style='margin:0;background:#136'><h1 style='font-size:120px;color:#fff'>第二页</h1></body>")
            for _ in range(40):  # 每 2 s 换一张：10 s 内应当换成新页面
                await asyncio.sleep(0.25)
                after = await p.locator("#shot").screenshot()
                if after != before:
                    break
            assert after != before, "远端页面变了，垫底的截图要跟着变"
            assert len(shots) >= 2 and set(shots) == {200}, shots
            await p.context.close()

            # 3. 页面被算成 0 高
            p = await phone(b)

            # 在页面里改样式表，不用 route.fulfill 换文档：换过的文档会被 Chromium 当成公网来源，连本机的 websocket 全被拦
            await p.add_init_script("""new MutationObserver(() => { for (const s of document.querySelectorAll('style')) {
              if (s.textContent.includes('position: fixed; inset: 0')) { s.textContent = s.textContent.replace('position: fixed; inset: 0', 'height: 0'); window.__zeroed = true; } }
            }).observe(document, { childList: true, subtree: true });""")
            await p.goto(url)
            await until(p, "connected")
            st = await p.evaluate(SHOT_STATE)
            assert await p.evaluate("window.__zeroed === true && getComputedStyle(document.body).position") == "absolute"
            assert st["main"] == [387, 700] and st["canvas"] and st["canvas"][1] > 100, st
            await b.close()
    finally:
        await m.shutdown()
        await srv.close()


# ---------- 断网：查看器几秒内切到「连接已断开 · 重新连接」，点一下能重连（B2-1） ----------
async def test_vnc_viewer_half_open_shows_disconnected_and_reconnects(app, mgr, tmp_path):
    """断网时连接是半开的：WebSocket 不报关闭。用 Playwright 拦下 /v1/ws 两个方向的帧模拟，接管中的查看器要在 15 s 内
    显示「连接已断开」和「重新连接」，不再写「你在控制」；恢复后点「重新连接」回到正常。"""
    from aiohttp.test_utils import TestServer
    from playwright.async_api import async_playwright

    from pam.entry.gateway import Gateway

    web_dir = tmp_path / "webdist"
    web_dir.mkdir()
    (web_dir / "index.html").write_text("<html>pam web</html>")
    srv = TestServer(Gateway(app, web_dir).make_app(), host="127.0.0.1")
    await srv.start_server()
    base = f"http://127.0.0.1:{srv.port}"
    try:
        tid = (await mgr.lease_new("B2-1"))["browser_task_id"]
        mgr.entries[tid].task.takeover()

        import aiohttp

        async with aiohttp.ClientSession() as s:
            r = await s.post(base + "/v1/auth/login", json={"node_id": "web-b21", "platform": "web", "display_name": "B2-1"},
                             headers={"X-Pam-Local": app.local_token})
            tok = (await r.json())["access_token"]
        cut = {"on": False}

        async def route(ws):
            server = ws.connect_to_server()
            ws.on_message(lambda m: None if cut["on"] else server.send(m))
            server.on_message(lambda m: None if cut["on"] else ws.send(m))

        async with async_playwright() as pw:
            b = await pw.chromium.launch(channel="chromium")
            p = await b.new_page()
            await p.route_web_socket("**/v1/ws", route)
            await p.goto(f"{base}/v1/browser/vnc?task={tid}&access_token={tok}")
            st = p.locator("#status")
            await p.wait_for_function("document.getElementById('status').textContent === '你在控制，助理已暂停'", timeout=15000)
            import time as _t
            t0 = _t.monotonic()
            cut["on"] = True
            await p.wait_for_function("document.getElementById('status').textContent === '连接已断开'", timeout=15000)
            assert _t.monotonic() - t0 < 15
            assert await p.locator("#reconnect").is_visible() and await p.locator("#reconnect").text_content() == "重新连接"
            cut["on"] = False
            await p.locator("#reconnect").click()
            await p.wait_for_function("document.getElementById('status').textContent === '你在控制，助理已暂停'", timeout=15000)
            assert not await p.locator("#reconnect").is_visible()
            assert await st.text_content() != "连接已断开"
            await b.close()
    finally:
        await srv.close()

async def test_screen_follows_viewer_aspect(app, fake_llm, mgr):
    """B2-2：present / viewer / takeover 带的查看器尺寸会让云端画面改成同比例，noVNC 等比缩放后黑边 < 1%。"""
    from pam.browser.runtime import FIT_MAX, FIT_MIN, fit_size

    def bars(vw, vh, fw, fh):  # noVNC scaleViewport：等比缩放居中，剩下的是黑边，返回黑边占查看器面积的比例
        s = min(vw / fw, vh / fh)
        return 1 - (fw * s) * (fh * s) / (vw * vh)

    for vw, vh in [(1008, 808), (390, 700), (1920, 1080), (3840, 2160), (200, 120), (1280, 300)]:
        fw, fh = fit_size(vw, vh)
        assert FIT_MIN[0] <= fw <= FIT_MAX[0] and fh <= FIT_MAX[1] and fw % 2 == 0 == fh % 2
        assert bars(vw, vh, fw, fh) < 0.01, (vw, vh, fw, fh)
    assert bars(1008, 808, 1280, 880) > 0.1  # 修复前固定 1280×880：b10-typed 那种上下大黑边

    sizes = []

    async def resize(self, w, h):
        sizes.append(fit_size(w, h))
        return sizes[-1]

    FakeRuntime.resize = resize
    try:
        mgr.interactive = True
        tid = (await mgr.lease_new())["browser_task_id"]
        await mgr.present(tid, {"width": 1008, "height": 808})
        await mgr.set_viewer(tid, {"width": 390, "height": 700})
        await mgr.takeover(tid, {"width": 1920, "height": 1080})
        await mgr.set_viewer(tid, {"width": "x"})  # 坏尺寸不报错、不调整
        assert sizes == [fit_size(1008, 808), fit_size(390, 700), fit_size(1920, 1080)]
    finally:
        del FakeRuntime.resize



# ---------- Core 重启后窗口元数据恢复（docs/cloudpc-usability-1107.md 问题 2：heyi 一天重启十几次，窗口随进程消失、卡片停在「进行中」） ----------
async def test_restart_restores_window_metadata_as_stopped(app, fake_llm, mgr):
    from pam.browser.manager import BrowserManager

    fake_llm.responder = lambda m, r, t: tool_call("browser__report", status="needs_input", reason="sign_in", summary="要登录") if r != "chat" else "好的"
    out = await mgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "登录淘宝", "title": "登录淘宝"})
    tid = out["task_id"]
    await asyncio.wait_for(mgr.entries[tid].run, 10)
    assert mgr.entries[tid].task.status == "needs_user"
    row = app.db.one("SELECT * FROM browser_windows WHERE task_id=?", (tid,))
    assert row and row["status"] == "needs_user" and row["closed_at"] is None and row["presentation_id"] == out["presentation_id"]
    # 第二个窗口在重启前正常关掉：不该被列回来
    fake_llm.responder = lambda m, r, t: tool_call("browser__report", status="completed", summary="看完了") if r != "chat" else "好的"
    out2 = await mgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "看看", "title": "已关的"})
    await asyncio.wait_for(mgr.entries[out2["task_id"]].run, 10)
    await mgr.end_and_release(out2["task_id"])
    assert app.db.one("SELECT closed_at FROM browser_windows WHERE task_id=?", (out2["task_id"],))["closed_at"] is not None

    # 模拟重启：新进程里 entries 是空的
    fresh = app._mk(BrowserManager)
    fresh.interactive = True
    assert fresh.sessions() == []
    events = []
    q = app.bus.subscribe()
    assert fresh.restore_after_restart() == 1
    while not q.empty():
        events.append(q.get_nowait())
    e = fresh.entries[tid]
    assert e.lost and e.task.status == "stopped" and e.runtime is None
    rec = fresh.record(e)
    assert rec["display_status"] == "stopped" and rec["preview_available"] is False and rec["vnc_available"] is False
    assert "重启" in rec["activity_title"] and rec["title"] == "登录淘宝"
    assert [s["browser_task_id"] for s in fresh.sessions()] == [tid]
    assert [t["browser_task_id"] for t in fresh.context()["tasks"]] == [tid]
    assert fresh.get(tid)["task"]["display_status"] == "stopped"  # 端上 browser_task.get 不再 not_found
    card = json.loads(app.db.one("SELECT data FROM presentations WHERE presentation_id=?", (out["presentation_id"],))["data"])["browserTask"]
    assert card["status"] == "stopped" and card["preview_available"] is False and "重启" in card["activity_title"]
    kinds = {ev.get("event") or ev.get("name") or ev.get("type") for ev in events if isinstance(ev, dict)}
    assert any("presentation" in str(k) or "computer" in str(k) for k in kinds) or events
    # 已关掉的那个只在表里（closed_at 有值），查它给的是「已关闭」而不是「没有这个任务」
    with pytest.raises(LeaseError) as ei:
        fresh.entry(out2["task_id"])
    assert ei.value.code == "not_found" and "关闭" in str(ei.value)
    # 用户「从列表移除」：end_and_release 正常工作并落 closed_at；再模拟一次重启就不再列回来
    await fresh.end_and_release(tid)
    assert app.db.one("SELECT closed_at, lost_at FROM browser_windows WHERE task_id=?", (tid,))["closed_at"] is not None
    again = app._mk(BrowserManager)
    assert again.restore_after_restart() == 0 and again.sessions() == []


async def test_restart_old_window_only_fixes_card(app, mgr, monkeypatch):
    """超过 RESTORE_WINDOW_S 没活动的窗口：卡片改成 stopped、preview 关掉，但不进列表（免得列表里堆满上周的窗口）。"""
    from pam.browser import manager as M

    t = mk(Clock(), status="running")
    t.task_id = "browser-task:00000000-0000-0000-0000-00000000aaaa"
    e = Entry(task=t, parent_session_id="main")
    mgr._create_card(e)
    mgr._persist(e)
    with app.db.write() as c:
        c.execute("UPDATE browser_windows SET updated_at=? WHERE task_id=?", (0.0, t.task_id))
    fresh = app._mk(M.BrowserManager)
    assert fresh.restore_after_restart() == 0
    assert fresh.sessions() == []
    card = json.loads(app.db.one("SELECT data FROM presentations WHERE presentation_id=?", (e.presentation_id,))["data"])["browserTask"]
    assert card["status"] == "stopped" and card["preview_available"] is False
    assert app.db.one("SELECT lost_at FROM browser_windows WHERE task_id=?", (t.task_id,))["lost_at"] is not None


# ---------- 云电脑没起来（缺 websockify / Xvfb）：报告写明是环境问题、不要重派，不说「可以接管」（10-29 heyi 连派三次一样失败） ----------
async def test_runtime_start_failure_reports_browser_unavailable(app, fake_llm, mgr):
    async def boom(task_id, root, state):
        raise RuntimeError("缺少 websockify")

    mgr.runtime_factory = boom
    out = await mgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "打开淘宝", "title": "打开淘宝"})
    e = mgr.entries[out["task_id"]]
    await asyncio.wait_for(e.run, 10)
    assert e.task.status == "failed" and e.last_report["reason"] == "browser_unavailable"
    assert "websockify" not in e.last_report["summary"] and "websockify" in e.last_report["detail"]
    row = app.db.one("SELECT result FROM subagents WHERE agent_id=?", (e.agent_id,))
    assert "不要再派 browser.browse" in row["result"] and "可以在浏览器卡片上接管" not in row["result"]
    assert "detail（不要原样转述给用户）" in row["result"]
    # 起来之后才出错的仍是 browser_failure（照旧）
    from pam.browser.agent import failure_report
    r = failure_report(RuntimeError("page crashed"), "zh", started=True)
    assert r["reason"] == "browser_failure" and "page crashed" in r["summary"]
    r = failure_report(RuntimeError("缺少 websockify"), "en", started=False)
    assert r["reason"] == "browser_unavailable" and "environment" in r["summary"]


async def test_closed_window_can_be_removed_and_expires(app, mgr, monkeypatch):
    """0.3.9 C9：关掉的窗口留在 browser.sessions 里没法删。browser_task.remove 立刻删；不删的关掉 24 小时后自动移除。"""
    from pam.browser import manager as M
    from pam.entry.rpc import Rpc
    from pam.base.rpc_base import RpcError

    rpc = Rpc(app, background=lambda c: None)
    a = (await mgr.lease_new("probe039 窗口"))["browser_task_id"]
    b = (await mgr.lease_new("打开 example.com"))["browser_task_id"]
    c = (await mgr.lease_new("还开着"))["browser_task_id"]
    with pytest.raises(RpcError) as ei:  # 还开着的不能删
        await rpc.call("browser_task.remove", {"browser_task_id": a})
    assert ei.value.code == "invalid_state"
    await mgr.end_and_release(a)
    await mgr.end_and_release(b)
    ids = lambda: {x["browser_task_id"] for x in mgr.sessions()}  # noqa: E731
    assert ids() == {a, b, c} and {t["browser_task_id"] for t in mgr.context()["tasks"]} == {c}
    assert (await rpc.call("browser_task.get", {"browser_task_id": a}))["task"]["status"] == "closed"  # 留着的这段时间还能看
    assert await rpc.call("browser_task.remove", {"browser_task_id": a}) == {"removed": True, "browser_task_id": a}
    assert ids() == {b, c}
    for method in ("browser_task.get", "browser_task.remove"):  # 删掉以后：已经关闭（表里那行还在），不是「没有这个任务」
        with pytest.raises(RpcError) as ei:
            await rpc.call(method, {"browser_task_id": a})
        assert ei.value.code == "not_found" and "已经关闭" in str(ei.value)
    assert app.db.one("SELECT closed_at FROM browser_windows WHERE task_id=?", (a,))["closed_at"] is not None
    # 关掉超过 CLOSED_KEEP_S：下次列的时候自动移除；开着的窗口多久都不动
    mgr.entries[b].task.updated_at -= M.CLOSED_KEEP_S + 60
    mgr.entries[c].task.updated_at -= M.CLOSED_KEEP_S + 60
    assert ids() == {c} and b not in mgr.entries
    with pytest.raises(RpcError) as ei:
        await rpc.call("browser_task.remove", {"browser_task_id": "browser-task:nope"})
    assert ei.value.code == "not_found"


def test_official_tool_audiences(monkeypatch):
    from pam.browser import agent, edition

    monkeypatch.setattr(edition, "human_verification_only", lambda: True)
    assert "browser.human_verification" in agent.planner_tools() and "browser.bot_challenge" not in agent.planner_tools()
    assert "browser.human_verification" in agent.login_tools() and "browser.human_verification" in agent.checkout_tools()
