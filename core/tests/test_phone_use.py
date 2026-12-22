# 手机操作器入口（C0-9）：llm.proxy 凭证与限额、phone.use 下发 phone.task 与 status/stop、phone.task.approve 落审批面、source=screen 上报。
# 跑：uv run pytest tests/test_phone_use.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json
import time

import pytest

import fake_page_reader
from pam.phone import llm_proxy, phone_pay, phone_use
from pam.ingest.device_data import DEVICE_DATA
from pam.model.llm import LLMError
from pam.prompts import load
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import ToolContext
from conftest import bg_tasks
from conftest import grants_of


class Conn:
    def __init__(self, node_ids):
        self.node_ids = set(node_ids)
        self.who = {}


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def phone(node_id="phone-1", cmds=("phone.task", "phone.task.status", "phone.task.cancel")):
    return {"node_id": node_id, "platform": "android", "online": True, "commands": [{"name": c} for c in cmds]}


class FakeNodes:
    def __init__(self, nodes, result=None):
        self.nodes, self.calls = nodes, []
        self.result = result if result is not None else {"ok": True, "result": {"ok": True, "outcome": "done", "answer": "发好了", "engine": "mika", "steps": 4}}

    def list(self):
        return self.nodes

    def online(self, node_id):
        return any(n["node_id"] == node_id and n.get("online") for n in self.nodes)

    async def invoke(self, node_id, command, params, **kw):
        self.kw = kw
        self.calls.append((node_id, command, params))
        if command == "phone.task.cancel":
            return {"ok": True, "result": {"cancelled": True}}
        return self.result


@pytest.fixture(autouse=True)
def _waits_for_result(monkeypatch):
    """这些用例测操作器本身：派出去照旧等到有结果。看得见的对话派出去这一轮就结束（R3-01）另见 test_phone_tasks 的 detached 用例。"""
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)


@pytest.fixture
def on(app):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    phone_use._SEEN_NODES.clear()
    return app


def use(app):
    t = app.tools.get("phone.use")
    assert t is not None
    return t.handler


# ---------- 模块与注册 ----------
def test_phone_use_belongs_to_phone_module(app):
    assert app.modules.owner_of_tool("phone.use") == "phone_control"  # 「替你操作手机」依赖 phone，关 phone 一起关
    app.modules.set("phone", False)
    assert app.tools.get("phone.use") is None
    app.modules.set("phone", True)
    t = app.tools.get("phone.use")
    assert t.location == "node" and t.audiences == frozenset({"chat", "side", "worker", "delivery"})  # delivery：交回 / 唤醒那一轮能 status / reply
    assert "不要先去云浏览器" in t.description


def test_prompt_block_puts_phone_apps_on_phone_use():
    # 0.3.9.5 提示词瘦身后 skills_connectors 不再重复这条，手机 App 的事只在 shared/phone_routing 写一次
    block = load("blocks/shared/phone_routing")
    assert "只在手机 App 里才有的事" in block and "用 phone.use 派给手机上的操作器" in block


# ---------- llm.proxy ----------
async def test_proxy_requires_live_grant_from_same_node(on):
    r = rpc(on)
    msgs = [{"role": "user", "content": "看屏"}]
    with pytest.raises(RpcError) as e:
        await r.call("llm.proxy", {"run_token": "nope", "messages": msgs}, Conn({"phone-1"}))
    assert e.value.code == "not_found"
    tok = llm_proxy.grant("phone-1", "main", "phone.task")
    with pytest.raises(RpcError) as e:
        await r.call("llm.proxy", {"run_token": tok, "messages": msgs}, Conn({"phone-2"}))
    assert e.value.code == "denied"
    llm_proxy.revoke(tok)
    with pytest.raises(RpcError) as e:
        await r.call("llm.proxy", {"run_token": tok, "messages": msgs}, Conn({"phone-1"}))
    assert e.value.code == "not_found"


async def test_proxy_calls_subagent_role_and_records_usage(on, fake_llm, monkeypatch):
    fake_llm.push('{"action":"tap","ref":"@e3"}')
    tok = llm_proxy.grant("phone-1", "main", "phone.task")
    out = await rpc(on).call("llm.proxy", {"run_token": tok, "system": "你是手机操作器", "messages": [{"role": "user", "content": "屏幕：…"}]},
                             Conn({"phone-1"}))
    assert out["text"] == '{"action":"tap","ref":"@e3"}' and out["model"] == "fake-model"
    call = fake_llm.calls[-1]
    assert call["role"] == "subagent" and call["messages"][0] == {"role": "system", "content": "你是手机操作器"}
    used = [(r["session_id"], r["role"], r["model"]) for r in on.db.all("SELECT session_id, role, model FROM usage")]
    assert used == [("main", "subagent", "fake-model")]  # 会话归属来自 ledger.scope，每次调用只有一行


async def test_proxy_rejects_bad_requests_and_caps_calls(on, monkeypatch):
    r = rpc(on)
    tok = llm_proxy.grant("phone-1", "main", "phone.task")
    for bad in ({"run_token": tok, "messages": []}, {"run_token": tok, "messages": [{"role": "system", "content": "x"}]},
                {"run_token": tok, "messages": [{"role": "user", "content": "x"}], "system": "s" * (llm_proxy.MAX_SYSTEM + 1)}):
        with pytest.raises(RpcError) as e:
            await r.call("llm.proxy", bad, Conn({"phone-1"}))
        assert e.value.code == "bad_request"
    llm_proxy.GRANTS[tok].calls = llm_proxy.MAX_CALLS
    with pytest.raises(RpcError) as e:
        await r.call("llm.proxy", {"run_token": tok, "messages": [{"role": "user", "content": "x"}]}, Conn({"phone-1"}))
    assert e.value.code == "quota_exceeded"


async def test_proxy_maps_share_quota_error(on, fake_llm):
    async def boom(*a, **kw):
        raise LLMError("共享算力今日额度已用完", 429, "quota")

    fake_llm.chat = boom
    tok = llm_proxy.grant("phone-1", "main", "phone.task")
    with pytest.raises(RpcError) as e:
        await rpc(on).call("llm.proxy", {"run_token": tok, "messages": [{"role": "user", "content": "x"}]}, Conn({"phone-1"}))
    assert e.value.code == "quota_exceeded"

    async def other(*a, **kw):
        raise LLMError("连不上", None, "connect")

    fake_llm.chat = other
    with pytest.raises(RpcError) as e:
        await rpc(on).call("llm.proxy", {"run_token": tok, "messages": [{"role": "user", "content": "x"}]}, Conn({"phone-1"}))
    assert e.value.code == "model_error"


# ---------- phone.use ----------
async def test_run_sends_phone_task_and_revokes_token(on, monkeypatch):
    fake = FakeNodes([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    out = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {
        "action": "run", "goal": "在文件传输助手发「测试」再读回", "app_hint": "微信", "constraints": ["不要发给别人", " "], "engine": "auto"})
    assert out["status"] == "finished" and out["outcome"] == "done" and out["engine"] == "mika"
    node_id, cmd, params = fake.calls[0]
    assert (node_id, cmd) == ("phone-1", "phone.task")
    assert params["goal"].startswith("在文件传输助手") and params["app_hint"] == "微信" and params["constraints"] == ["不要发给别人"]
    assert params["engine"] == "auto" and params["run_id"].startswith("prun") and params["session_id"] == "main"
    assert params["run_token"] not in llm_proxy.GRANTS  # 任务结束凭证作废


async def test_run_validates(on, monkeypatch):
    monkeypatch.setattr(on, "nodes", FakeNodes([phone(cmds=("location.get",))]))
    h, ctx = use(on), ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    assert "goal" in (await h(on, ctx, {"action": "run"}))["error"]
    assert "engine" in (await h(on, ctx, {"action": "run", "goal": "x", "engine": "gpt"}))["error"]
    assert "phone.task" in (await h(on, ctx, {"action": "run", "goal": "x"}))["error"]
    assert "action" in (await h(on, ctx, {"action": "dance"}))["error"]
    assert "run_id" in (await h(on, ctx, {"action": "status", "run_id": "nope"}))["error"]


async def test_running_then_status_and_stop(on, monkeypatch):
    import asyncio

    gate = asyncio.Event()

    class Slow(FakeNodes):
        async def invoke(self, node_id, command, params, **kw):
            if command == "phone.task":
                self.calls.append((node_id, command, params))
                await gate.wait()
                return {"ok": False, "error": {"code": "stopped", "message": "用户停下了"}}
            return await super().invoke(node_id, command, params, **kw)

    fake = Slow([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    h, ctx = use(on), ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    first = await h(on, ctx, {"action": "run", "goal": "翻一下备忘录"})
    assert first["status"] == "running" and first["run_id"].startswith("prun")
    tok = fake.calls[0][2]["run_token"]
    assert (await rpc(on).call("phone.task.progress", {"run_token": tok, "step": 2, "text": "点 @e7"}, Conn({"phone-1"})))["ok"]
    mid = await h(on, ctx, {"action": "status", "run_id": first["run_id"], "wait_s": 0})
    assert mid["status"] == "running" and mid["last_step"]["text"] == "点 @e7"
    stop = await h(on, ctx, {"action": "stop", "run_id": first["run_id"]})
    assert stop["cancelled"] is True and fake.calls[-1][1:] == ("phone.task.cancel", {"run_id": first["run_id"]})
    gate.set()
    for _ in range(100):
        done = await h(on, ctx, {"action": "status", "run_id": first["run_id"]})
        if done["status"] == "finished":
            break
        await asyncio.sleep(0.01)
    assert done["status"] == "finished" and done["outcome"] == "stopped" and done["code"] == "stopped"


async def test_chat_cancel_also_stops_the_phone_task(on, monkeypatch):
    """还在等结果的那一轮被取消（子 agent 被停、外层超时）：手机上那件 phone.task 是独立 task，要另外发 phone.task.cancel 收掉。
    看得见的对话派出去这一轮就结束，聊天的停止键不会走到这里（R3-01）。"""
    import asyncio

    gate = asyncio.Event()

    class Slow(FakeNodes):
        async def invoke(self, node_id, command, params, **kw):
            if command == "phone.task":
                self.calls.append((node_id, command, params))
                await gate.wait()
                return {"ok": False, "error": {"code": "stopped", "message": "用户停下了"}}
            return await super().invoke(node_id, command, params, **kw)

    fake = Slow([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 30)
    turn = asyncio.create_task(use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "翻一下备忘录"}))
    for _ in range(200):  # phone.task 发出去了，说明这一轮已经停在 _await 里等结果
        if fake.calls:
            break
        await asyncio.sleep(0.01)
    run_id = fake.calls[0][2]["run_id"]
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    for _ in range(200):  # 喊停是后台发的：等它到手机
        if fake.calls[-1][1] == "phone.task.cancel":
            break
        await asyncio.sleep(0.01)
    assert fake.calls[-1] == ("phone-1", "phone.task.cancel", {"run_id": run_id})
    gate.set()
    await asyncio.gather(*(r.job for r in phone_use.RUNS.values() if r.job is not None))
    await asyncio.gather(*bg_tasks("phone_use."))


# ---------- phone.task.approve ----------
async def test_approve_routes_risks_to_gate(on, monkeypatch):
    import asyncio

    gate = asyncio.Event()

    class Hold(FakeNodes):
        async def invoke(self, node_id, command, params, **kw):
            self.calls.append((node_id, command, params))
            await gate.wait()
            return self.result

    fake = Hold([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.01)
    fake_page_reader.install(monkeypatch)
    seen = []

    class G:
        allowed, decision, approval_id = False, "denied", "ap1"

    async def fake_gate(tool, args, ctx, *, message_id=None, card_extra=None):
        seen.append((tool.approval, args, card_extra, ctx.turn_id))
        return G()

    monkeypatch.setattr(on.sentinel, "gate", fake_gate)
    first = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "清空购物车再付款"})
    tok = fake.calls[0][2]["run_token"]
    r, c = rpc(on), Conn({"phone-1"})
    out = await r.call("phone.task.approve", {"run_token": tok, "risk": "money", "label": "立即支付", "app": "淘宝", "detail": "通用帆布鞋 白色 42码 ×1 ¥20\n实付款 ¥20\n立即支付", "approve_key": "ap_money"}, c)
    assert out == {"allowed": False, "decision": "denied", "approval_id": "ap1", "message": "用户没有批准，没有点", "stop": True}
    await r.call("phone.task.approve", {"run_token": tok, "risk": "destructive", "label": "清空", "approve_key": "ap_destructive"}, c)
    await r.call("phone.task.approve", {"run_token": tok, "risk": "outbound", "label": "发送", "app": "微信", "approve_key": "ap_outbound"}, c)
    assert [s[0] for s in seen] == ["payment", "ask", "ask"]
    assert seen[0][1]["command"] == "phone.task.tap" and seen[0][1]["params"]["merchant"] == "淘宝"
    assert seen[2][1]["app"] == "微信" and seen[2][1]["label"] == "发送" and seen[2][1]["risk"] == "outbound"
    assert seen[0][2]["phone_run"] == first["run_id"] and seen[0][2]["phone_label"] == "立即支付"
    assert seen[0][3] == first["run_id"]  # 「只对这个任务允许」按一次手机任务收窄
    # 卡被拒后这件任务已经停了：risk=none 的点按也不再放行（G16，和 money 路径同一个答复）
    out = await r.call("phone.task.approve", {"run_token": tok, "risk": "none", "approve_key": "ap_none"}, c)
    assert out["allowed"] is False and out["decision"] == "voided" and out["stop"] is True
    with pytest.raises(RpcError) as e:
        await r.call("phone.task.approve", {"run_token": tok, "risk": "money", "approve_key": "ap_money2"}, Conn({"phone-9"}))
    assert e.value.code == "denied"
    gate.set()


async def test_approve_card_names_app_and_button_and_expires_with_run(on, monkeypatch):
    """A10：卡写「在拼多多点「提交评价」」、带屏幕上写好的内容、不给常设放权；A9：同一 approve_key 重发只出一张卡；任务结束卡失效。"""
    import asyncio

    done = asyncio.Event()

    class Hold(FakeNodes):
        async def invoke(self, node_id, command, params, **kw):
            self.calls.append((node_id, command, params))
            await done.wait()
            return self.result

    fake = Hold([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.01)
    first = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "给拼多多最近一单写好评"})
    tok = fake.calls[0][2]["run_token"]
    r, c = rpc(on), Conn({"phone-1"})
    p = {"run_token": tok, "risk": "outbound", "label": "提交评价", "app": "com.xunmeng.pinduoduo", "app_name": "拼多多",
         "detail": "宝贝很好，物流很快", "approve_key": "k1"}
    a1 = asyncio.ensure_future(r.call("phone.task.approve", p, c))
    a2 = asyncio.ensure_future(r.call("phone.task.approve", p, c))  # 断线重连后重发
    for _ in range(100):
        rows = on.db.all("SELECT * FROM approvals WHERE turn_id=? AND status='pending'", (first["run_id"],))
        if rows:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    rows = on.db.all("SELECT * FROM approvals WHERE turn_id=?", (first["run_id"],))
    assert len(rows) == 1
    v = on.sentinel.view(rows[0])
    assert v["card"]["channel"] == "app" and v["card"]["recipient_display"] == "拼多多" and v["card"]["intent"] == "提交评价"
    assert v["card"]["body"] == "宝贝很好，物流很快" and [o["scope"] for o in grants_of(on, v)] == ["batch", "app", "kind"]
    st = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "status", "run_id": first["run_id"], "wait_s": 0})
    assert st["waiting_approval"]["label"] == "提交评价" and "批准" in st["note"]
    assert st["status"] == "waiting_approval" and st["approval_id"] == rows[0]["approval_id"]  # A12
    done.set()  # 任务结束（这里是手机报做完）：没决定的卡跟着失效
    out1, out2 = await asyncio.wait_for(asyncio.gather(a1, a2, return_exceptions=True), 2)
    row = on.db.one("SELECT status FROM approvals WHERE approval_id=?", (rows[0]["approval_id"],))
    assert row["status"] == "timed_out"


async def test_payment_card_has_amount_shop_and_address(on, monkeypatch):
    """A13 + 11-11 定稿：付款卡写 App 名不写包名，金额 / 店铺 / 收货从付款前那一屏读；「去结算」不是付款、不出卡；读不到金额不出卡。"""
    import asyncio

    done = asyncio.Event()

    class Hold(FakeNodes):
        async def invoke(self, node_id, command, params, **kw):
            self.calls.append((node_id, command, params))
            await done.wait()
            return self.result

    fake = Hold([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.01)
    first = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团再来一单桶装水", "intent": "buy"})
    tok = fake.calls[0][2]["run_token"]
    r, c = rpc(on), Conn({"phone-1"})
    from test_phone_pay import kinded

    monkeypatch.setattr(phone_pay, "regex_page", kinded(phone_pay.regex_page))  # 读页模型没接上：页面类型由假读页补
    fake_page_reader.install(monkeypatch)
    cart = "购物车\n示例好水送到家（示例站）\n景田 18.9L 单桶 ¥15.5 ×1\n合计 ¥15.5\n去结算"
    screen = "确认订单\n示例好水送到家（示例站） 进店\n景田 18.9L 单桶 ¥15.5 ×1\n送至 北京市朝阳区示例小区3号楼 张三 13812345678\n合计 ¥ 15.5 共减¥7.5 提交订单"
    base = {"run_token": tok, "risk": "money", "app": "com.sankuai.meituan", "app_name": "美团", "reason": "点「X」：像是付款（在 com.sankuai.meituan）"}
    step = await r.call("phone.task.approve", {**base, "label": "去结算", "detail": cart, "approve_key": "p0"}, c)
    assert step["allowed"] is True and step["decision"] == "not_payment"
    # 页面文字里没有金额的那一屏：2026-11-19 起金额只提醒、照常出卡（test_phone_pay.py::test_amount_unreadable_still_makes_a_card_with_a_warning），这里只看有金额的那一屏
    asyncio.ensure_future(r.call("phone.task.approve", {**base, "label": "提交订单", "detail": screen, "approve_key": "p1"}, c))
    for _ in range(100):
        rows = on.db.all("SELECT * FROM approvals WHERE turn_id=? AND audit=0 ORDER BY created_at", (first["run_id"],))
        if rows:
            break
        await asyncio.sleep(0.01)
    assert len(rows) == 1
    full = on.sentinel.view(rows[0])["card"]
    assert full["kind"] == "payment" and full["merchant"] == "美团 · 示例好水送到家（示例站）" and full["amount_minor"] == 1550 and full["currency"] == "CNY"
    assert full["items"] == ["景田 18.9L 单桶 ×1"] and "amount_missing" not in full
    got = {x["label"]: x["value"] for x in full["fields"]}
    assert "示例小区3号楼" in got["地址"] and "138****5678" in got["地址"] and got["时效"] == "页面没写送达时间，请在手机上核对"
    assert "com.sankuai" not in full["summary"] and "¥15.5" in full["summary"]
    done.set()


async def test_app_card_allow_once_does_not_create_a_rule(on):
    from pam.jobs.approval_card import card_of
    from pam.tasking.sentinel import scope_of
    from pam.base.tool_api import Tool

    t = Tool("phone.task.tap", "phone.task.tap", {"type": "object"}, None, location="node", approval="ask")
    args = {"app": "com.xunmeng.pinduoduo", "app_name": "拼多多", "label": "提交评价", "risk": "outbound"}
    assert scope_of(t, args) == {"channel": "app", "recipient": "com.xunmeng.pinduoduo:outbound", "risk": "outbound"}
    assert card_of("phone.task.tap", args)["channel"] == "app"
    ctx = ToolContext(session_id="main", origin="chat", turn_id="prun_a", allow=ALLOW_ALL)
    aid = on.sentinel.prepare_request(t, args, scope_of(t, args), ctx, "需要人工确认")
    on.sentinel.decide(aid, "allow_once")
    assert on.sentinel.match_grant(t, scope_of(t, args), "main", ctx) is None  # 一次批准不生成规则
    other = ToolContext(session_id="main", origin="chat", turn_id="prun_b", allow=ALLOW_ALL)
    assert on.sentinel.match_grant(t, scope_of(t, args), "main", other) is None  # 下一次手机任务重新问
    aid2 = on.sentinel.prepare_request(t, args, scope_of(t, args), other, "需要人工确认")
    on.sentinel.decide(aid2, "allow_always")  # 端上不给这个选项；硬发也只当这一次
    assert on.sentinel.match_grant(t, scope_of(t, args), "main", ToolContext(session_id="main", origin="chat", turn_id="prun_c", allow=ALLOW_ALL)) is None


async def test_app_card_offers_batch_app_and_kind_and_remembers(on):
    """§1.9④：手机上的发送 / 删除第一次出卡，卡上给「这件事里 / 这个 App / 所有 App 这类都不再问」，点了就记住；按 App 的不放行别的 App，删除和发送分开记。"""
    from pam.tasking.sentinel import scope_of
    from pam.base.tool_api import Tool

    t = Tool("phone.task.tap", "phone.task.tap", {"type": "object"}, None, location="node", approval="ask")
    send = {"app": "com.tencent.mm", "app_name": "微信", "label": "发送", "risk": "outbound"}
    other_app = {**send, "app": "com.xunmeng.pinduoduo", "app_name": "拼多多"}
    delete = {**send, "label": "删除", "risk": "destructive"}
    ctx = lambda run: ToolContext(session_id="main", origin="chat", turn_id=run, allow=ALLOW_ALL)  # noqa: E731
    grant = lambda a, run: on.sentinel.match_grant(t, scope_of(t, a), "main", ctx(run))  # noqa: E731

    aid = on.sentinel.prepare_request(t, send, scope_of(t, send), ctx("prun_1"), "需要人工确认")
    view = on.sentinel.view(on.db.one("SELECT * FROM approvals WHERE approval_id=?", (aid,)))
    assert grants_of(on, view) == [{"scope": "batch", "value": "outbound"}, {"scope": "app", "value": "微信"}, {"scope": "kind", "value": "outbound"}]
    on.sentinel.decide(aid, "allow_always", scope_kind="app")
    done = on.sentinel.view(on.db.one("SELECT * FROM approvals WHERE approval_id=?", (aid,)))
    assert {k: v for k, v in done["granted"].items() if k != "text"} == {"scope": "app", "value": "微信", "effect": "allow"}
    assert grant(send, "prun_2") is not None and grant(other_app, "prun_2") is None and grant(delete, "prun_2") is None

    aid = on.sentinel.prepare_request(t, delete, scope_of(t, delete), ctx("prun_3"), "需要人工确认")
    on.sentinel.decide(aid, "allow_always", scope_kind="batch")
    assert grant(delete, "prun_3") is not None and grant(delete, "prun_4") is None

    aid = on.sentinel.prepare_request(t, other_app, scope_of(t, other_app), ctx("prun_5"), "需要人工确认")
    on.sentinel.decide(aid, "allow_always", scope_kind="kind")
    assert grant({**send, "app": "com.taobao.taobao"}, "prun_6") is not None and grant({**delete, "app": "com.taobao.taobao"}, "prun_6") is None
    listed = (await rpc(on).call("grants.list", {}, None))["grants"]  # 设置 › 权限里看得到、可撤销；这件事里的不列
    assert {(g["phone"]["app"], g["phone"]["risk"]) for g in listed if g["phone"]} == {("微信", "outbound"), (None, "outbound")}


async def test_run_waits_for_phone_that_just_dropped(on, monkeypatch):
    """A5：手机刚断开几秒（在重连）时 phone.use 先等它，不回「不在线」。"""
    node = {**phone(), "online": False}

    class Back(FakeNodes):
        def left_within(self, node_id, s):
            return not node["online"]

        async def wait_online(self, node_id, timeout_s):
            self.waited = timeout_s
            node["online"] = True
            return True

    fake = Back([node])
    monkeypatch.setattr(on, "nodes", fake)
    assert phone_use.phone_state(on)[0] == "reconnecting"
    out = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "看拼多多待收货"})
    assert fake.waited == phone_use.RECONNECT_WAIT_S and out["status"] == "finished" and out["outcome"] == "done"
    assert fake.kw == {"survive_s": phone_use.SURVIVE_S}  # 任务中途断线留时间等手机重连交结果


# ---------- device.data.publish(source=screen) ----------
async def test_publish_screen_source(on):
    seen = []
    on.bus.observe(lambda ev: seen.append(ev) if ev["event"] == DEVICE_DATA else None)
    item = {"ts_ms": 1, "package": "com.tencent.mm", "app": "微信", "title": "文件传输助手",
            "summary": "[screen] 微信 · com.tencent.mm · 文件传输助手\n4 text \"测试\"", "nodes": 12, "redacted": 0, "digest": "sha1:x"}
    out = await rpc(on).call("device.data.publish", {"device_id": "phone-1", "source": "screen", "items": [item]}, Conn({"phone-1"}))
    assert out == {"accepted": 1} and seen[0]["payload"]["source"] == "screen"


# ---------- M22：risk_source 记录与分布 ----------
async def test_approve_records_risk_source_and_counts_them(on, monkeypatch):
    gate_open = asyncio.Event()

    class Hold(FakeNodes):  # 手机上的任务一直在跑，token 才有效
        async def invoke(self, node_id, command, params, **kw):
            self.calls.append((node_id, command, params))
            await gate_open.wait()
            return self.result

    fake = Hold([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.01)
    seen = []

    class G:
        allowed, decision, approval_id = False, "denied", "ap1"

    async def fake_gate(tool, args, ctx, *, message_id=None, card_extra=None):
        seen.append(args)
        return G()

    monkeypatch.setattr(on.sentinel, "gate", fake_gate)
    await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "发消息"})
    tok = fake.calls[0][2]["run_token"]
    r, c = rpc(on), Conn({"phone-1"})
    for src in ("model", "missing"):
        await r.call("phone.task.approve", {"run_token": tok, "risk": "outbound", "label": "发送", "app": "微信", "risk_source": src, "approve_key": f"rs_{src}"}, c)
    await r.call("phone.task.approve", {"run_token": tok, "risk": "outbound", "label": "发送", "app": "微信", "approve_key": "rs_none"}, c)  # 截图引擎不带
    assert [a.get("risk_source") for a in seen] == ["model", "missing", None]
    for gone in ("words", "guess"):  # words 取值 M62 删了，和别的不认识的取值一样回 bad_request
        with pytest.raises(RpcError) as e:
            await r.call("phone.task.approve", {"run_token": tok, "risk": "outbound", "label": "发送", "risk_source": gone, "approve_key": f"rs_{gone}"}, c)
        assert e.value.code == "bad_request"
    with pytest.raises(RpcError) as e:
        await r.call("phone.task.approve", {"run_token": tok, "risk": "outbound", "label": "发送", "risk_source": "guess", "approve_key": "rs_guess2"}, c)
    assert e.value.code == "bad_request"
    gate_open.set()


async def test_risk_source_counts_by_day(on):
    ctx = ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    tool = phone_use._tap_tool()
    for src in ("model", "model", "missing", "missing", "missing", None):
        on.sentinel.audit(tool, {"label": "x", **({"risk_source": src} if src else {})}, {}, ctx, "auto_allow", "t")
    with on.db.write() as cx:
        cx.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,status,decision,created_at,audit) VALUES('old',?,?,?,?,?,?,?,1)",
                   (tool.name, json.dumps({"risk_source": "model"}), "{}", "chat", "approved", "auto_allow", time.time() - 10 * 86400))
    out = phone_use.risk_source_counts(on, 7)
    assert (out["total"], out["model"], out["missing"]) == (5, 2, 3) and "words" not in out
    assert list(out["by_day"].values()) == [{"model": 2, "missing": 3}]
    assert phone_use.risk_source_counts(on, 30)["model"] == 3
    assert (await rpc(on).call("phone.risk_sources", {"days": "x"}, Conn({"phone-1"})))["days"] == 7
