"""手机 App 里的数据先用手机操作器（产品 11-10 定；0.3.9.1 MVP 实测 T1 T6 问快递、好评返现直接去云浏览器拼多多网页版，卡在登录页）。
R4 起去哪做由模型定：pam.venue 只把手机在不在线、无障碍、装了哪些 App 作为事实写进本轮指令（用例在 test_venue.py），不按关键词判、不退回也不改写模型选的工具；
手机能用 → 指令给 phone.use 的用法（phone.use 常驻；读手机数据的那一组不预加载，要用时 tool_search 加载）；手机不在线 → 指令照实说并给替代。
审批边界（phone.task.approve 走真 sentinel）：付款 / 下单每笔出卡；对外发送每个动作各自出卡（一次批准只属于一个请求，用户 11-29 定）。"""

from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json
import re

import fake_page_reader
import pytest

from conftest import schema_names, prompt_of
from pam.phone import llm_proxy, phone_use
from pam import prompts
from pam.turn import venue
from pam.phone.phone_use import phone_ready, phone_state
from pam.entry.rpc import Rpc
from pam.base.tool_api import ToolContext
from test_phone_use import Conn, FakeNodes, phone
from test_sentinel import wait_pending

MARK = "他的设备和云端环境此刻的实时状态"
def _head(name: str) -> str:
    return re.split(r"。|\{\{", prompts.load(f"blocks/venue/{name}").strip())[0]


async def _system(app, text, layout="user_chat", origin="chat"):
    facts = await venue.decide(app)
    return app.agent.prompt.build_system("main", text, None, layout=layout, origin=origin, venue_facts=facts)


def _phones(app, monkeypatch, nodes):
    monkeypatch.setattr(app.nodes, "list", lambda: nodes)


@pytest.fixture(autouse=True)
def _read_not_pay(read_says_not_pay):
    """这些用例不测付款：读屏说不是付款页（见 conftest.read_says_not_pay）。"""


@pytest.fixture(autouse=True)
def _waits_for_result(monkeypatch):
    """这些用例测操作器本身：派出去照旧等到有结果。看得见的对话派出去这一轮就结束（R3-01）另见 test_phone_tasks 的 detached 用例。"""
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)


@pytest.fixture
def on(app):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    return app


# ---------- 手机状态 ----------
def test_phone_ready_needs_online_android_with_phone_task(on, monkeypatch):
    _phones(on, monkeypatch, [])
    assert phone_ready(on) is None
    _phones(on, monkeypatch, [{**phone(), "online": False}])
    assert phone_ready(on) is None
    _phones(on, monkeypatch, [phone(cmds=("location.get",))])  # 旧版 App / 没有手机操作器
    assert phone_ready(on) is None
    _phones(on, monkeypatch, [{"node_id": "mac", "platform": "macos", "online": True, "commands": [{"name": "phone.task"}]}, phone()])
    assert phone_ready(on)["node_id"] == "phone-1"


def _a11y(node, state):
    return {**node, "permissions": {"notifications": "granted", "accessibility": state}}


def test_phone_state_reads_reported_accessibility(on, monkeypatch):
    _phones(on, monkeypatch, [_a11y(phone(), "denied")])
    state, node = phone_state(on)
    assert state == "a11y_off" and node["node_id"] == "phone-1" and phone_ready(on) is None
    for off in ("not_determined", "restricted"):
        _phones(on, monkeypatch, [_a11y(phone(), off)])
        assert phone_state(on)[0] == "a11y_off"
    _phones(on, monkeypatch, [_a11y(phone(), "granted")])
    assert phone_state(on)[0] == "ready"
    _phones(on, monkeypatch, [phone()])  # 旧版本没报 accessibility：照旧按能用
    assert phone_state(on)[0] == "ready"
    _phones(on, monkeypatch, [{**_a11y(phone(), "denied"), "online": False}])
    assert phone_state(on) == ("offline", None)


def test_phone_state_prefers_the_phone_that_can_operate(on, monkeypatch):
    _phones(on, monkeypatch, [_a11y(phone("phone-a"), "denied"), _a11y(phone("phone-b"), "granted")])
    assert phone_state(on)[1]["node_id"] == "phone-b"


# ---------- 提示词：块、工具说明、本轮指令 ----------
def test_blocks_put_phone_before_cloud_browser():
    for layout in ("user_chat", "side_chat"):
        blocks = prompts.blocks_of(layout)
        assert blocks.index("shared/phone_routing") < blocks.index("shared/browser_routing")
    assert "shared/phone_routing_detached" in prompts.blocks_of("scheduler_worker")


def test_order_list_ends_at_recommendations(on):
    # 拼多多订单列表下面直接接「为你推荐」商品流：到推荐就是到底，推荐商品不当订单带回。翻列表的是手机上的操作器，
    # 这条规矩在它每步的规则里（phone_vision.RULES）；主聊天自己不翻屏，系统提示里不再带（提示词治理 pg-chat 第 2 块）
    from pam.phone import phone_vision

    assert "为你推荐" in phone_vision.RULES and "不要再往下翻" in phone_vision.RULES
    assert "为你推荐" not in on.agent.prompt.build_system("main", "我有什么快递在路上", None)


def test_blocks_owned_by_phone_module(on):
    on.modules.set("phone", False)
    skip = on.modules.skip_blocks()
    assert {"shared/phone_routing", "shared/phone_routing_detached"} <= skip
    on.modules.set("phone", True)
    assert "shared/phone_routing" not in on.modules.skip_blocks()


async def test_directive_when_phone_online(on, monkeypatch):
    _phones(on, monkeypatch, [phone()])
    system = await _system(on, "我有什么快递在路上")
    assert MARK in system and _head("phone_ready") in system and _head("phone_offline") not in system
    assert "phone" not in on.tools.loaded(on, "main")  # T-01 第一步：不再把读手机数据的那一组预加载进会话


async def test_phone_turn_does_not_preload_phone_data_tools(on, monkeypatch, fake_llm):
    """命中手机的那一轮：phone.use 常驻、第一步就在；短信 / 照片 / 通知这组读手机数据的工具不随路由进会话，
    tool_search 的说明里照样列着这一组，模型要用时加载，加载后本会话一直带着。"""
    _phones(on, monkeypatch, [phone()])
    seen: list = []

    def responder(messages, role, tools):
        if role == "chat":
            seen.append(tools or [])
        return "好的"

    fake_llm.responder = responder
    await on.agent.run_turn("我有什么快递在路上", session_id="main")
    names = schema_names(seen[0])
    assert "phone.use.run" in names and not [n for n in names if n.startswith("phone.") and not n.startswith("phone.use")], sorted(names)
    assert "phone" not in on.tools.loaded(on, "main")
    index = next(t["function"]["description"] for t in seen[0] if t["function"]["name"] == "tool_search")
    assert "- phone：" in index
    got = await on.tools.get("tool_search", {"action": "load"}).handler(on, ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"groups": ["phone"]})
    assert "phone" in on.tools.loaded(on, "main") and "phone" in str(got)
    await on.agent.run_turn("我有什么快递在路上", session_id="main")
    after = schema_names(seen[-1])
    assert [n for n in after if n.startswith("phone.") and not n.startswith("phone.use")], sorted(after)


async def test_directive_when_phone_offline(on, monkeypatch):
    _phones(on, monkeypatch, [{**phone(), "online": False}])
    system = await _system(on, "我有什么快递在路上")
    assert _head("phone_offline") in system and _head("phone_ready") not in system


async def test_directive_when_accessibility_off(on, monkeypatch):
    _phones(on, monkeypatch, [_a11y(phone(), "denied")])
    system = await _system(on, "我有什么快递在路上")
    assert _head("phone_a11y_off") in system
    assert _head("phone_ready") not in system and _head("phone_offline") not in system
    assert "phone" not in on.tools.loaded(on, "main")
    block = prompts.load("blocks/venue/phone_a11y_off")
    assert "无障碍（Familiar）" in block and "只说这一次" in block and "不要调 phone.use" in block
    # 事实不随这句话变：写诗也带上（用不用由模型按他的话定；块里写明「他要在手机 App 里办事时」才说一次）
    system = await _system(on, "写一首关于秋天的诗")
    assert _head("phone_a11y_off") in system and "他要在手机 App 里办事时" in system


async def test_directive_says_live_status_overrides_history(on, monkeypatch):
    """A8：本轮指令写明设备状态是实时的，历史里的「不在线」已过期。"""
    _phones(on, monkeypatch, [phone()])
    system = await _system(on, "淘宝待收货有几单")
    assert "实时状态" in system and "已经过期" in system


async def test_directive_when_phone_reconnecting(on, monkeypatch):
    """A5：手机刚断开几秒（在重连）按能用走，不给「不在线」指令。"""
    _phones(on, monkeypatch, [{**phone(), "online": False}])
    monkeypatch.setattr(on.nodes, "left_within", lambda nid, s: True)
    assert phone_state(on)[0] == "reconnecting"
    system = await _system(on, "我有什么快递在路上")
    assert _head("phone_ready") in system and _head("phone_offline") not in system


async def test_act_guidance_lists_first(on, monkeypatch):
    """A9：要在 App 里动手（好评返现）时先列清单确认——这条用法写在手机能用时给模型的 phone_ready 里，由模型按他的话选；不再按句子挑块。"""
    _phones(on, monkeypatch, [phone()])
    for text in ("把我拼多多上能领的好评返现都领了", "淘宝待收货有几单"):
        system = await _system(on, text)
        assert "按这个做吗" in system and "写明只读不改" in system, text


async def test_stale_offline_claim_is_left_to_chat_vet(on, fake_llm, monkeypatch, vet_on):
    """A8 / M45：手机在线、这一轮没去手机上操作：事实表带「手机此刻在线」并触发 chat.vet，回复里「手机不在线」的说法由模型改（代码不再扫词、不再删句补一步）。"""
    fake = FakeNodes([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    seen = vet_on(consistent=False, reply="我这就去手机上看拼多多。", issues=["说手机不在线，事实表里它在线"])
    r = await on.agent.run_turn("查一下拼多多待收货", session_id="main")
    assert r["status"] == "done" and len(seen) == 1 and "手机此刻在线、可以用" in seen[0]
    assert r["text"] == "我这就去手机上看拼多多。"
    assert not hasattr(on.agent.guards, "phone_guard")


async def test_cloud_browser_request_gets_same_facts_not_a_reroute(on, monkeypatch):
    """点名云电脑 / 网页版也不再有「不路由」的特例：事实一样，模型自己看他点名的地方去做。"""
    _phones(on, monkeypatch, [phone()])
    a = await _system(on, "用云电脑打开拼多多看看我的订单")
    b = await _system(on, "帮我查一下杭州天气")
    assert MARK in a and MARK in b and "他点名的地方" in a


async def test_scheduled_task_gets_directive(on, monkeypatch):
    _phones(on, monkeypatch, [phone()])
    system = await _system(on, "查拼多多猫抓板那单的最新物流，到件后结束", layout="scheduler_worker", origin="schedule")
    assert _head("phone_ready") in system and "没人在看" in system


async def test_no_directive_when_phone_module_off(on, monkeypatch):
    _phones(on, monkeypatch, [phone()])
    on.modules.set("phone", False)
    f = await venue.decide(on)
    assert f.phone_state == "disabled" and not f.phone_usable and "phone.use" not in venue.render(f)


# ---------- 工具层：模型选了什么就用什么 ----------
def test_phone_guard_reads_facts(on):
    """phone_use 记账只看模型调没调过 phone.use；不再有退回 browser.browse 的逻辑。"""
    for gone in ("_phone_first", "_browser_fallback"):
        assert not hasattr(on.agent, gone), gone
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    on.tool_executor.note_phone_use("browser", {"action": "browse", "task": "x"}, ctx)
    assert not ctx.turn.get("phone_used")
    on.tool_executor.note_phone_use("phone.use", {"action": "run", "goal": "读拼多多订单"}, ctx)
    assert ctx.turn["phone_used"] is True


async def test_turn_browser_first_is_not_bounced(on, fake_llm, monkeypatch):
    """整轮：手机在线，模型第一步却选了 browser.browse：照它选的执行（出浏览器任务卡），不退回、不要求先 phone.use，也不发 phone.task。"""
    from test_browser import FakeRuntime
    from pam.browser import get_manager

    fake = FakeNodes([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    mgr = get_manager(on)
    mgr.runtime_factory = FakeRuntime.start
    seen: dict = {"n": 0, "results": []}

    def responder(messages, role, tools):
        if role != "chat":  # 浏览器 agent 自己的循环：直接完成
            return {"text": '{"status": "completed", "summary": "打开了。"}'}
        seen["n"] += 1
        if seen["n"] == 1:
            seen["system"] = prompt_of(messages)
            return {"text": "", "tool_calls": [("browser", {"action": "browse", "task_id": "new", "task": "打开拼多多网页版看订单", "url": "https://mobile.yangkeduo.com"})]}
        seen["results"].append(messages[-1].get("content"))
        return "已经派到云浏览器去看了。"

    fake_llm.responder = responder
    try:
        r = await on.agent.run_turn("我有什么快递在路上", session_id="main")
    finally:
        await mgr.shutdown()
    assert r["status"] == "done"
    assert MARK in seen["system"] and _head("phone_ready") in seen["system"]
    assert "没有执行" not in str(seen["results"]) and "先用 phone.use" not in str(seen["results"])
    assert on.db.all("SELECT data FROM presentations WHERE kind='browser_task' AND session_id='main'"), "没有浏览器任务卡"
    assert fake.calls == []


async def test_turn_model_picks_phone_use_itself(on, fake_llm, monkeypatch):
    """整轮：模型自己选 phone.use 并写 app_hint，手机发出 phone.task。"""
    fake = FakeNodes([phone()], result={"ok": True, "result": {"ok": True, "outcome": "done", "engine": "mika", "steps": 5,
                                                              "answer": "待发货 1 单：猫抓板，商家未发货"}})
    monkeypatch.setattr(on, "nodes", fake)
    seen: dict = {"n": 0}

    def responder(messages, role, tools):
        if role != "chat":
            return "好的"
        seen["n"] += 1
        if seen["n"] == 1:
            seen["tools"] = schema_names(tools or [])
            return {"text": "", "tool_calls": [("phone.use", {"action": "run", "goal": "打开拼多多 → 我的订单，读待发货、待收货", "app_hint": "拼多多"})]}
        return "有一单猫抓板，商家还没发货。"

    fake_llm.responder = responder
    r = await on.agent.run_turn("我有什么快递在路上", session_id="main")
    assert r["status"] == "done"
    assert "phone.use.run" in seen["tools"], sorted(seen["tools"])  # phone.use 常驻
    cmds = [c[1] for c in fake.calls]
    assert cmds == ["phone.task"] and fake.calls[0][2]["app_hint"] == "拼多多"


# ---------- 审批边界：走真 sentinel ----------
async def _start_run(on, monkeypatch, goal="领好评返现"):
    gate = asyncio.Event()

    class Hold(FakeNodes):
        async def invoke(self, node_id, command, params, **kw):
            self.calls.append((node_id, command, params))
            await gate.wait()
            return self.result

    fake = Hold([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.01)
    await on.tools.get("phone.use").handler(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": goal})
    return fake.calls[-1][2]["run_token"], gate


async def _approve(on, tok, risk, label, app="拼多多"):
    from pam.store.db import new_id

    # 每个动作带自己的 approve_key（一次批准只属于一个请求）；Android 从 0.3.9.2 起都带
    return asyncio.create_task(Rpc(on, background=lambda c: None).call(
        "phone.task.approve", {"run_token": tok, "risk": risk, "label": label, "app": app, "approve_key": new_id("ak")}, Conn({"phone-1"})))


async def test_outbound_asks_for_each_action_in_a_phone_task(on, monkeypatch):
    tok, gate = await _start_run(on, monkeypatch)
    t = await _approve(on, tok, "outbound", "提交评价")
    rows = await wait_pending(on)
    assert json.loads(rows[0]["card"])["kind"] != "payment"
    on.sentinel.decide(rows[0]["approval_id"], "allow_once")
    assert (await asyncio.wait_for(t, 5))["allowed"] is True
    # 同一次任务第二单（用户 11-29 定：一次批准只属于一个请求）：这次允许不带到下一个动作，照样出新卡
    t2 = await _approve(on, tok, "outbound", "提交评价")
    rows2 = await wait_pending(on)
    assert rows2[0]["approval_id"] != rows[0]["approval_id"]
    on.sentinel.decide(rows2[0]["approval_id"], "allow_once")
    assert (await asyncio.wait_for(t2, 5))["allowed"] is True
    gate.set()
    # 下一次手机任务：重新问
    await asyncio.sleep(0.05)
    tok2, gate2 = await _start_run(on, monkeypatch)
    t3 = await _approve(on, tok2, "outbound", "提交评价")
    rows = await wait_pending(on)
    on.sentinel.decide(rows[0]["approval_id"], "deny")
    assert (await asyncio.wait_for(t3, 5))["allowed"] is False
    gate2.set()


async def test_payment_card_once_per_order_never_a_standing_grant(on, monkeypatch):
    """付款卡批准只管这一单（11-11「一件事只确认一次」）：「始终允许」不生成常设授权。"""
    fake_page_reader.install(monkeypatch)  # 商品 / 店名只来自读页模型（M28），这里的屏幕是固定文本
    tok, gate = await _start_run(on, monkeypatch, goal="美团下单桶装水到支付前")
    for total in ("16.5",):
        t = asyncio.create_task(Rpc(on, background=lambda c: None).call("phone.task.approve", {
            "run_token": tok, "risk": "money", "label": "提交订单", "app": "美团", "detail": f"确认订单\n通用帆布鞋 白色 42码 ×1\n合计 ¥{total}\n提交订单",
            "approve_key": total}, Conn({"phone-1"})))
        rows = await wait_pending(on)
        assert json.loads(rows[0]["card"])["kind"] == "payment"
        on.sentinel.decide(rows[0]["approval_id"], "allow_always")
        assert (await asyncio.wait_for(t, 5))["allowed"] is True
    assert on.db.all("SELECT * FROM grants") == []
    gate.set()


async def test_plain_taps_and_reads_need_no_approval(on, monkeypatch):
    tok, gate = await _start_run(on, monkeypatch)
    out = await asyncio.wait_for(await _approve(on, tok, "none", "我的订单"), 5)
    assert out["decision"] == "not_required" and on.sentinel.list("pending") == []
    gate.set()


async def test_phone_use_does_not_dispatch_when_accessibility_off(on, monkeypatch):
    fake = FakeNodes([_a11y(phone(), "denied")])
    monkeypatch.setattr(on, "nodes", fake)
    r = await on.tools.get("phone.use").handler(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "读拼多多待收货"})
    assert r["code"] == "accessibility_off" and "无障碍（Familiar）" in r["error"] and "去开启" in r["error"]
    assert fake.calls == [] and llm_proxy.GRANTS == {} and phone_use.RUNS == {}  # 不发 phone.task、不发 run_token


async def test_phone_use_picks_the_phone_with_accessibility_on(on, monkeypatch):
    fake = FakeNodes([_a11y(phone("phone-a"), "denied"), _a11y(phone("phone-b"), "granted")])
    monkeypatch.setattr(on, "nodes", fake)
    r = await on.tools.get("phone.use").handler(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "读拼多多待收货"})
    assert r["outcome"] == "done" and fake.calls[0][0] == "phone-b"


# ---------- 没点名 App 时默认用美团（用户 2026-11-20 定）：机票 / 酒店 / 火车票下单 / 外卖 ----------
async def _hint_of(on, monkeypatch, goal, app_hint=None, said=""):
    gate = asyncio.Event()

    class Hold(FakeNodes):
        async def invoke(self, node_id, command, params, **kw):
            self.calls.append((node_id, command, params))
            await gate.wait()
            return self.result

    fake = Hold([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.01)
    a = {"action": "run", "goal": goal, **({"app_hint": app_hint} if app_hint else {})}
    await on.tools.get("phone.use").handler(on, ToolContext(session_id="main", turn={"user_text": said}, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), a)
    gate.set()
    await asyncio.sleep(0.05)
    return fake.calls[-1][2].get("app_hint")


@pytest.mark.parametrize("goal", ["订一张明天北京到上海的机票", "订北京三里屯的酒店住两晚", "买后天北京南到上海虹桥的火车票", "点一份黄焖鸡外卖"])
async def test_no_named_app_defaults_to_meituan(on, monkeypatch, goal):
    assert await _hint_of(on, monkeypatch, goal) == "美团"


@pytest.mark.parametrize("goal,hint", [("用携程订一张明天北京到上海的机票", None), ("订酒店", "携程旅行"), ("在携程买火车票", None), ("用12306买火车票", None)])
async def test_named_app_is_respected(on, monkeypatch, goal, hint):
    assert await _hint_of(on, monkeypatch, goal, hint, said=f"{goal} {hint or ''}") != "美团"  # 点名只认用户原话


async def test_unrelated_goal_has_no_default(on, monkeypatch):
    assert await _hint_of(on, monkeypatch, "看看今天的快递到哪了") in (None, "")
