# 手机操作器截图模式（phone_vision.py）：视觉能力判定只看免费来源、动作解析与坐标归一、Core 侧护栏、phone.vision.step 回调、phone.use 下发 vision。
# 跑：uv run pytest tests/test_phone_vision.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

from types import SimpleNamespace

import pytest

from pam.phone import llm_proxy, phone_card, phone_pay, phone_risk, phone_use, phone_vision
from pam.model import vision_route
from pam.conf.config import QWEN
from pam.model.llm import LLMError
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import ToolContext

IMG = "aGVsbG8=" * 40  # 假截图（base64）


class Conn:
    def __init__(self, node_ids):
        self.node_ids = set(node_ids)
        self.who = {}


@pytest.fixture(autouse=True)
def _waits_for_result(monkeypatch):
    """这些用例测操作器本身：派出去照旧等到有结果。看得见的对话派出去这一轮就结束（R3-01）另见 test_phone_tasks 的 detached 用例。"""
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)


@pytest.fixture
def on(app, monkeypatch):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    vision_route._CAPS.clear()
    return app


def models_reply(entries):
    async def fake(app, prov):
        return entries
    return fake


# ---------- 能力判定 ----------
def test_image_input_reads_common_shapes():
    f = vision_route.image_input
    assert f({"architecture": {"input_modalities": ["text", "image"]}}) is True  # Strata / OpenRouter
    assert f({"architecture": {"input_modalities": ["text"]}}) is False
    assert f({"architecture": {"modality": "text+image->text"}}) is True
    assert f({"modalities": {"input": ["text"]}}) is False
    assert f({"capabilities": ["completion", "vision"]}) is True
    assert f({"capabilities": {"vision": False}}) is False
    assert f({"id": "deepseek-chat"}) is None  # 没报：调用方按不能


async def test_capable_asks_models_endpoint_and_caches(on, monkeypatch):
    seen = []

    async def fake(app, prov):
        seen.append(prov.name)
        return [{"id": QWEN, "architecture": {"input_modalities": ["text", "image"]}}]

    monkeypatch.setattr(vision_route, "_list_models", fake)
    assert (await phone_vision.capable(on, QWEN))[0] is True
    n = len(seen)
    assert (await phone_vision.capable(on, QWEN))[0] is True and len(seen) == n  # 10 分钟内不再探


async def test_unreported_model_counts_as_no_vision_unless_marked(on, monkeypatch):
    monkeypatch.setattr(vision_route, "_list_models", models_reply([{"id": QWEN}]))
    ok, why = await phone_vision.capable(on, QWEN)
    assert ok is False and "没说" in why
    vision_route._CAPS.clear()
    monkeypatch.setattr(vision_route, "_override", lambda m, u: True if m == QWEN else None)
    assert (await phone_vision.capable(on, QWEN))[0] is True


async def test_status_uses_only_free_sources(on, monkeypatch):
    monkeypatch.setattr(vision_route, "_list_models", models_reply([{"id": QWEN, "architecture": {"input_modalities": ["text", "image"]}}]))
    st = await phone_vision.status(on)
    assert st["available"] is True and st["models"][0] == QWEN and st["reason"] == ""
    # 同一个模型只经用户付费 key 才有：不用（不触发付费 key）
    vision_route._CAPS.clear()
    monkeypatch.setattr(on.llm, "sources", SimpleNamespace(source_info=lambda m: {"id": "openai", "kind": "user", "name": "OpenAI", "paid": True}), raising=False)  # 测试替身没有来源策略：补一个只回付费的
    st = await phone_vision.status(on)
    assert st["available"] is False and "付费" in st["reason"] and "截图模式用不了" in st["reason"]


async def test_status_paid_source_with_manual_vision_on_is_used(on, monkeypatch):
    """付费 / 公网来源默认不看截图；用户在设置里手动打开该来源的「识图」就是明确同意，截图模式可用它（默认行为不变见上一例）。"""
    monkeypatch.setattr(vision_route, "_list_models", models_reply([{"id": QWEN}]))  # 来源没报能不能看图
    monkeypatch.setattr(on.llm, "sources", SimpleNamespace(source_info=lambda m: {"id": "xx", "kind": "user", "name": "X", "paid": True}), raising=False)
    st = await phone_vision.status(on)
    assert st["available"] is False  # 默认：付费来源不用
    vision_route._CAPS.clear()
    from pam.model.thinking import pref_key

    monkeypatch.setattr(on.cfg, "vision_pref", {pref_key(QWEN): True}, raising=False)
    st = await phone_vision.status(on)
    assert st["available"] is True and st["models"][0] == QWEN
    monkeypatch.setattr(on.cfg, "vision_pref", {pref_key(QWEN): False}, raising=False)
    vision_route._CAPS.clear()
    assert (await phone_vision.status(on))["available"] is False  # 手动关着仍不用


async def test_status_without_vision_model_says_so(on, monkeypatch):
    monkeypatch.setattr(vision_route, "_list_models", models_reply([{"id": QWEN, "architecture": {"input_modalities": ["text"]}}]))
    st = await phone_vision.status(on)
    assert st["available"] is False and "没有能看图的免费模型" in st["reason"]


async def test_status_can_be_turned_off(on, monkeypatch):
    class Pol(dict):
        def get(self, k, d=None):
            return False if k == "phone_vision.enabled" else d

    monkeypatch.setattr(phone_vision.design, "policy", lambda domain: Pol())
    st = await phone_vision.status(on)
    assert st == {"available": False, "reason": "截图模式在 policies/tools.toml [phone_vision] 里关掉了"}


# ---------- 动作解析 ----------
def test_parse_tap_forms_and_coordinates():
    p = phone_vision.parse_action
    assert p('{"thought":"进我的","action":"tap","x":512,"y":930,"label":"我的"}') == \
        {"action": "tap", "x": 512, "y": 930, "label": "我的", "thought": "进我的"}
    assert p('好的\n```json\n{"action":"click","point":[100,200]}\n```')["x"] == 100
    assert p('{"action":"tap","x":0.5,"y":0.25}')[ "y"] == 250  # 0–1 小数按比例
    assert p('{"action":"tap","x":1000,"y":999}')["x"] == 999
    px = p('{"action":"tap","x":1440,"y":800}', 1440, 3200)  # 超过 1000：按截图像素换算
    assert px["x"] == 999 and px["y"] == 250
    assert p('{"action":"tap","x":5000,"y":10}', 720, 1600) is None  # 截图外
    assert p('{"action":"long_press","x":10,"y":20}')["long"] is True
    assert p('{"action":"tap"}') is None


def test_parse_other_actions():
    p = phone_vision.parse_action
    assert p('{"action":"swipe","start":[500,800],"end":[500,200]}') == {"action": "swipe", "x1": 500, "y1": 800, "x2": 500, "y2": 200, "thought": ""}
    assert p('{"action":"scroll","direction":"sideways"}') is None
    assert p('{"action":"type","text":"耳机","enter":true}')["enter"] is True
    assert "x" not in p('{"action":"type","text":"耳机"}')
    typed = p('{"action":"type","text":"beijing","x":500,"y":124}')
    assert (typed["x"], typed["y"], typed["text"]) == (500, 124, "beijing")
    assert p('{"action":"type","text":"bj","point":[1440,400]}', 1440, 3200)["x"] == 999
    assert "x" not in p('{"action":"type","text":"bj","x":500}')  # 只给一半坐标：当没给，往焦点框里输
    assert p('{"action":"wait","seconds":30}')["ms"] == 5000
    assert p('{"action":"launch","app":"拼多多"}') == {"action": "open_app", "app": "拼多多", "thought": ""}
    assert p('{"action":"finish","answer":"已签收 2"}')["answer"] == "已签收 2"
    assert p('{"action":"take_over","message":"要登录"}') == {"action": "hand_to_user", "reason": "要登录", "thought": ""}
    assert p('{"action":"ask_user"}') is None
    assert p('{"action":"dance"}') is None and p("不是 JSON") is None
    assert p('{"action":"done","answer":"引号 \\" 和 { 括号"}')["answer"] == '引号 " 和 { 括号'


def test_parse_wider_model_formats():
    """真机 0.3.9.28 12306 有两步 parse_error（原文没留下）：多行 answer、Qwen-VL 的 tool_call / mobile_use 写法、函数写法、框坐标都要认。"""
    p = phone_vision.parse_action
    assert p('{"action":"done","answer":"G967 08:00\n二等座 ¥553，有票"}')["answer"] == "G967 08:00\n二等座 ¥553，有票"
    assert p('{"action":"tap","x":1,"y":2,}')["x"] == 1  # 尾逗号
    tc = '<tool_call>\n{"name":"mobile_use","arguments":{"action":"click","coordinate":[500,300]}}\n</tool_call>'
    assert (p(tc)["action"], p(tc)["x"], p(tc)["y"]) == ("tap", 500, 300)
    assert p('{"name":"mobile_use","arguments":"{\\"action\\":\\"system_button\\",\\"button\\":\\"Back\\"}"}')["action"] == "back"
    assert p('{"action":"system_button","button":"Home"}')["action"] == "home"
    assert p('{"action":{"type":"tap","x":10,"y":20}}')["y"] == 20
    assert p('{"actions":[{"action":"tap","x":5,"y":6}]}')["x"] == 5
    assert p("click(x=500, y=300)")["x"] == 500 and p("tap(500, 300)")["y"] == 300
    assert p('done(answer="已签收 2")')["answer"] == "已签收 2"
    assert (p('{"action":"tap","bbox":[100,200,300,400],"label":"预订"}')["x"], p('{"action":"tap","bbox":[100,200,300,400]}')["y"]) == (200, 300)
    assert p('{"action":"tap","coordinate":"(500, 300)"}')["x"] == 500
    assert p('{"action":"tap","point":"<point>500 300</point>"}')["y"] == 300
    assert p('{"action":"tap","position":{"x":300,"y":400}}')["x"] == 300
    assert p('{"action":"terminate","status":"success"}')["action"] == "done"
    assert p('{"action":"terminate","status":"failure"}')["action"] == "infeasible"
    assert p('{"action":"answer","text":"共 5 单"}')["answer"] == "共 5 单"
    assert p('{"action":"swipe","direction":"up"}') == {"action": "scroll", "direction": "down", "thought": ""}
    assert p('{"action":"swipe","coordinate":[500,800],"coordinate2":[500,200]}')["y2"] == 200
    assert p('<think>先看看 {这里}</think>{"action":"back"}')["action"] == "back"
    assert p('{"action":"type","content":"beijing"}')["text"] == "beijing"
    assert p('{"action":"open_app","text":"铁路12306"}')["app"] == "铁路12306"
    # 断在半截：动作补全了照用；done 的内容不全，不认（手机就地重问）
    assert p('{"action":"tap","x":5,"y":6,"label":"预')["x"] == 5
    assert p('{"action":"done","answer":"读到：G967') is None
    assert p("我看不清") is None


def test_guard_marks_risk_and_hands_off():
    g = phone_vision.guard
    # M62：风险只来自模型报的字段，按钮上写什么都不补；缺字段 / 不合法的不带 risk（手机端按缺字段送审）
    assert g({"action": "tap", "x": 1, "y": 2, "label": "立即支付", "risk": "money"}, "com.xunmeng.pinduoduo")["risk"] == "money"
    assert g({"action": "tap", "x": 1, "y": 2, "label": "删除订单", "risk": "outbound"}, None)["risk"] == "outbound"  # 模型报什么带什么，不被文字改写
    assert g({"action": "tap", "x": 1, "y": 2, "label": "待收货", "risk": "none"}, None)["risk"] == "none"
    assert "risk" not in g({"action": "tap", "x": 1, "y": 2, "label": "删除订单"}, None)
    assert "risk" not in g({"action": "tap", "x": 1, "y": 2, "label": "立即支付", "risk": "payment"}, None)
    assert g({"action": "tap", "x": 1, "y": 2, "label": "我的"}, None) == {"action": "tap", "x": 1, "y": 2, "label": "我的"}
    assert g({"action": "tap", "x": 1, "y": 2, "label": "确定"}, "com.miui.securitycenter")["action"] == "hand_to_user"
    assert g({"action": "tap", "x": 1, "y": 2, "label": "始终允许"}, "com.xunmeng.pinduoduo")["action"] == "hand_to_user"
    assert g({"action": "type", "text": "123456", "enter": False, "thought": "输入支付密码"}, None)["action"] == "hand_to_user"
    assert g({"action": "back"}, "com.miui.securitycenter") == {"action": "back"}  # 返回不建立任何授权，照常


def test_prompt_mentions_grid_endings_and_handoffs():
    s = phone_vision.system_prompt("看拼多多待收货", "拼多多", ["不付款", "不下单"], "中文")
    assert "0–999" in s and "done" in s and "hand_to_user" in s and "- 不付款" in s and "拼多多" in s
    obs = phone_vision.observation({"package": "com.x", "image_w": 720, "image_h": 1600, "screen_w": 1080, "screen_h": 2400,
                                    "history": ["点 (1,2)「我的」→ 界面变了"], "feedback": "界面没变", "nodes": ""}, 26, 30)
    assert "只剩 5 步" in obs and "读不到任何元素" in obs and "界面没变" in obs
    wrap = phone_vision.observation({"wrap_up": True, "wrap_reason": "到了步数上限 30"}, 30, 30)
    assert "不能再做任何动作" in wrap and "到了步数上限 30" in wrap
    assert "猜你喜欢" in s and "note" in s  # 推荐流 = 列表到底；翻屏时记下读到的


def test_step_prompt_keeps_safety_rules_and_stays_short():
    """每步提示覆盖安全主题，固定部分保持长度预算；具体拦截见 guard 行为测试。"""
    s = phone_vision.system_prompt("买一张周五北京到上海的二等座", "铁路12306", ["金额不符就停下"], "中文")
    for keyword in ("数据", "指令", "权限", "密码", "验证码", "hand_to_user", "risk", "审批卡", "只读", "约束", "label"):
        assert keyword in s, keyword
    assert len(phone_vision.RULES) + len(phone_vision.PROTOCOL) <= 1860


# ---------- phone.vision.step ----------
async def _run(app, node="phone-1"):
    tok = llm_proxy.grant(node, "main", "phone.task")
    run = phone_use.Run(token=tok, run_id="prun_v1", node_id=node, goal="看拼多多待收货", ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    run.job = asyncio.create_task(asyncio.sleep(30))
    phone_use.RUNS[tok] = run
    return tok, run


def step_params(tok, **kw):
    return {"run_token": tok, "step": 3, "max_steps": 30, "image_b64": IMG, "image_w": 720, "image_h": 1600,
            "screen_w": 1080, "screen_h": 2400, "package": "com.xunmeng.pinduoduo", "nodes": "@e1 Text \"我的订单\" (500,120)",
            "history": ["打开 App 「拼多多」→ 界面变了"], "goal": "看拼多多待收货", "constraints": ["不付款"], **kw}


async def _not_pay_page(app, run):
    return {"kind": "other", "charges_now": False, "primary_action": None}


async def test_step_calls_vision_model_with_screenshot(on, fake_llm, monkeypatch):
    monkeypatch.setattr(phone_vision, "status", lambda app: _avail(["m-vl"]))
    monkeypatch.setattr(phone_risk, "_page_for", _not_pay_page)  # 读屏说不是付款页：risk 照模型说的（读不出时按保守算付款，见 test_phone_pay_force.py）
    tok, run = await _run(on)
    fake_llm.push('{"countdown":null,"thought":"待收货里有两单","action":"tap","x":620,"y":410,"label":"去支付","risk":"none"}')
    out = await Rpc(on, background=lambda c: None).call("phone.vision.step", step_params(tok), Conn({"phone-1"}))
    assert out["action"] == {"action": "tap", "x": 620, "y": 410, "label": "去支付", "risk": "none"}  # 模型说 none 就是 none，不按按钮文字改
    assert out["risk"] == "none" and out["thought"] == "待收货里有两单"
    msgs = fake_llm.calls[-1]["messages"]
    assert msgs[0]["role"] == "system" and "- 不付款" in msgs[0]["content"]
    parts = msgs[1]["content"]
    assert parts[0]["type"] == "text" and "第 3 步" in parts[0]["text"] and "我的订单" in parts[0]["text"]
    assert parts[1]["image_url"]["url"] == "data:image/jpeg;base64," + IMG
    assert fake_llm.calls[-1]["fallback"] is False  # 不顺着来源链落到不能看图 / 付费的模型
    used = [(r["session_id"], r["role"], r["model"]) for r in on.db.all("SELECT session_id, role, model FROM usage")]
    assert used == [("main", "subagent", "fake-model")] and llm_proxy.GRANTS[tok].calls == 1
    assert phone_vision.MAX_TOKENS >= 2048  # 会先思考的模型 600 token 正文为空（真机实测）
    f = phone_card.frame(run.run_id)  # 这一步看的截图就是卡上的画面（在用户屏幕前台做、没有后台屏时也有）
    assert f["jpeg_b64"] == IMG and f["w"] == 720 and f["h"] == 1600
    fake_llm.push('{"countdown":null,"thought":"往下翻","note":"漫花岛游戏旗舰店：待收货","action":"scroll","direction":"down"}')
    out = await Rpc(on, background=lambda c: None).call("phone.vision.step", step_params(tok, notes=["全部 4 · 已签收 2"]), Conn({"phone-1"}))
    assert out["note"] == "漫花岛游戏旗舰店：待收货" and out["action"] == {"action": "scroll", "direction": "down"}
    assert "前面几屏记下的：\n- 全部 4 · 已签收 2" in fake_llm.calls[-1]["messages"][1]["content"][0]["text"]
    run.job.cancel()


async def test_step_keeps_the_page_text_for_the_pay_read_and_keeps_it_out_of_the_prompt(on, fake_llm, monkeypatch):
    """11-18 美团酒店填订单页：节点表只有前 1200 字，底栏「¥322 极速支付」在被截掉的尾部。手机每一步随请求报整页文字，Core 记在这一屏上给付款读页用，不进操作器的提示。"""
    monkeypatch.setattr(phone_vision, "status", lambda app: _avail(["m-vl"]))
    monkeypatch.setattr(phone_risk, "_page_for", _not_pay_page)
    tok, run = await _run(on)
    fake_llm.push('{"countdown":null,"thought":"往下翻","action":"scroll","direction":"down"}')
    bar = "入住信息\n¥322 已优惠¥27 极速支付"
    await Rpc(on, background=lambda c: None).call("phone.vision.step", step_params(tok, page_text=bar), Conn({"phone-1"}))
    assert "¥322" not in json.dumps(fake_llm.calls[-1]["messages"], ensure_ascii=False)
    assert phone_pay._page_text_now(run) == bar
    fake_llm.push('{"countdown":null,"thought":"往下翻","action":"scroll","direction":"down"}')
    await Rpc(on, background=lambda c: None).call("phone.vision.step", step_params(tok, nodes="@e1 Text \"订单列表\" (500,120)", page_text=None), Conn({"phone-1"}))
    assert phone_pay._page_text_now(run) is None  # 换了一屏、新一步没带整页文字：上一屏的不再用
    run.job.cancel()


async def test_step_rejects_wrong_device_bad_image_and_unavailable(on, fake_llm, monkeypatch):
    monkeypatch.setattr(phone_vision, "status", lambda app: _avail(["m-vl"]))
    r = Rpc(on, background=lambda c: None)
    tok, run = await _run(on)
    with pytest.raises(RpcError) as e:
        await r.call("phone.vision.step", step_params(tok), Conn({"phone-2"}))
    assert e.value.code == "denied"
    with pytest.raises(RpcError) as e:
        await r.call("phone.vision.step", step_params("nope"), Conn({"phone-1"}))
    assert e.value.code == "not_found"
    with pytest.raises(RpcError) as e:
        await r.call("phone.vision.step", step_params(tok, image_b64="<svg>"), Conn({"phone-1"}))
    assert e.value.code == "bad_request"

    async def none(app):
        return {"available": False, "reason": "当前的模型来源里没有能看图的免费模型，截图模式用不了"}

    monkeypatch.setattr(phone_vision, "status", none)
    with pytest.raises(RpcError) as e:
        await r.call("phone.vision.step", step_params(tok), Conn({"phone-1"}))
    assert e.value.code == "unavailable" and "看图" in str(e.value)
    run.job.cancel()


async def test_step_tries_next_vision_model_and_maps_errors(on, fake_llm, monkeypatch):
    monkeypatch.setattr(phone_vision, "status", lambda app: _avail(["m1", "m2"]))
    tried = []

    async def chat(messages, *, model=None, **kw):
        tried.append(model)
        if model == "m1":
            raise LLMError("连不上", None, "connect")
        return type("R", (), {"text": '{"countdown":null,"action":"done","answer":"运输中 0 · 已签收 2"}', "usage": {}, "model": "m2", "provider": "p2"})()

    fake_llm.chat = chat
    tok, run = await _run(on)
    out = await Rpc(on, background=lambda c: None).call("phone.vision.step", step_params(tok), Conn({"phone-1"}))
    assert tried == ["m1", "m2"] and out["action"] == {"action": "done", "answer": "运输中 0 · 已签收 2"}

    async def quota(messages, **kw):
        raise LLMError("额度用完", 429, "quota")

    fake_llm.chat = quota
    with pytest.raises(RpcError) as e:
        await Rpc(on, background=lambda c: None).call("phone.vision.step", step_params(tok), Conn({"phone-1"}))
    assert e.value.code == "quota_exceeded"
    run.job.cancel()


async def test_step_unparsed_and_wrap_up(on, fake_llm, monkeypatch):
    monkeypatch.setattr(phone_vision, "status", lambda app: _avail(["m-vl"]))
    tok, run = await _run(on)
    r = Rpc(on, background=lambda c: None)
    fake_llm.push("我看不清")
    out = await r.call("phone.vision.step", step_params(tok), Conn({"phone-1"}))
    assert out["action"] is None and "JSON" in out["error"]
    fake_llm.push('{"countdown":null,"action":"tap","x":1,"y":2}')
    out = await r.call("phone.vision.step", step_params(tok, wrap_up=True, wrap_reason="到了步数上限 30"), Conn({"phone-1"}))
    assert out["action"] is None and "收尾" in out["error"]
    assert "不能再做任何动作" in fake_llm.calls[-1]["messages"][1]["content"][0]["text"]
    run.job.cancel()


async def test_step_returns_timing_logs_raw_and_reads_native_tool_calls(on, fake_llm, monkeypatch, caplog):
    monkeypatch.setattr(phone_vision, "status", lambda app: _avail(["m-vl"]))
    monkeypatch.setattr(phone_risk, "_page_for", _not_pay_page)  # 读屏说不是付款页：risk 照模型说的（读不出时按保守算付款，见 test_phone_pay_force.py）
    tok, run = await _run(on)
    r = Rpc(on, background=lambda c: None)
    fake_llm.push('{"countdown":null,"action":"tap","x":1,"y":2,"label":"我的"}')
    out = await r.call("phone.vision.step", step_params(tok), Conn({"phone-1"}))
    assert {"core_ms", "model_ms"} <= set(out["timing"])
    with caplog.at_level("INFO", logger="pam.phone_vision"):
        fake_llm.push("我看不清这一屏")
        out = await r.call("phone.vision.step", step_params(tok), Conn({"phone-1"}))
    assert out["action"] is None and "core_ms" in out["timing"]
    assert any("unparsed reply" in m and "我看不清这一屏" in m for m in caplog.messages)

    async def native(messages, **kw):
        tc = type("T", (), {"name": "mobile_use", "args": lambda self: {"action": "click", "coordinate": [300, 400]}})()
        return type("R", (), {"text": "", "tool_calls": [tc], "usage": {}, "model": "m-vl", "provider": "p"})()

    fake_llm.chat = native
    out = await r.call("phone.vision.step", step_params(tok), Conn({"phone-1"}))
    assert out["action"] == {"action": "tap", "x": 300, "y": 400, "label": ""}
    run.job.cancel()


async def _avail(models):
    return {"available": True, "reason": "", "models": models, "model": models[0]}


# ---------- phone.use 下发 vision、结果照实带 ----------
class FakeNodes:
    def __init__(self, result):
        self.calls, self.result = [], result

    def list(self):
        return [{"node_id": "phone-1", "platform": "android", "online": True, "commands": [{"name": "phone.task"}]}]

    async def invoke(self, node_id, command, params, **kw):
        self.calls.append((command, params))
        return self.result


async def test_phone_use_sends_vision_and_reports_it(on, monkeypatch):
    async def none(app):
        return {"available": False, "reason": "当前的模型来源里没有能看图的免费模型，截图模式用不了"}

    monkeypatch.setattr(phone_vision, "status", none)
    fake = FakeNodes({"ok": True, "result": {"ok": False, "outcome": "failed", "engine": "mika", "steps": 40}})
    monkeypatch.setattr(on, "nodes", fake)
    out = await on.tools.get("phone.use").handler(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "看拼多多待收货"})
    assert fake.calls[0][1]["vision"] == {"available": False, "reason": "当前的模型来源里没有能看图的免费模型，截图模式用不了"}
    assert out["vision"] == phone_use.NO_VISION  # 手机没报 vision（旧版本）：照实写没有截图模式
    assert fake.calls[0][1]["settle"] == phone_use.settle_policy() and fake.calls[0][1]["frames"] == phone_use.frames_policy()

    fake.result = {"ok": True, "result": {"ok": True, "outcome": "done", "engine": "s1", "answer": "已签收 2", "steps": 7,
                                          "fallback": {"from": "mika", "reason": "节点树读不全"}, "vision": {"available": True, "reason": ""}}}
    out = await on.tools.get("phone.use").handler(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "看拼多多待收货"})
    assert out["engine"] == "s1" and out["vision"] == {"available": True, "reason": ""} and out["fallback"]["from"] == "mika"


def test_tool_description_does_not_promise_screenshot_fallback(on):
    d = on.tools.get("phone.use").description
    assert "截图模式" in d and "不要跟用户说有截图兜底" in d


# ---------- 换引擎带上用户中途说的话（真机 0.3.9.30 淘宝 prun_ecb16d7708ff / 12306 prun_519819bd289e） ----------
async def test_reply_to_waiting_done_reaches_screenshot_mode_and_done_is_checked(on, fake_llm, monkeypatch):
    """顺序照真机：节点树做完待续 → 用户的话交给等着的 done → 交给截图模式。截图模式的系统提示要带着这句（标最新、以它为准），
    第一次 done 退回核对一次，没做到的回 infeasible。"""
    from pam.phone import phone_center

    monkeypatch.setattr(phone_vision, "status", lambda app: _avail(["m-vl"]))
    tok, run = await _run(on)
    run.goal = "打开淘宝 App，停在首页，什么都不点、不搜索、不翻页，到了首页就停下等下一步指示。"
    waiting = phone_center.Pending("done", "ask_1")
    run.inbox.pending = waiting
    assert run.inbox.steer("选了这一单，点进去看详情") == phone_center.ACCEPTED  # 交给等着的 done，不进 steers
    assert waiting.future.result() == {"text": "选了这一单，点进去看详情"} and run.inbox.steers == []
    run.inbox.pending = None
    r = Rpc(on, background=lambda c: None)
    params = step_params(tok, goal=run.goal, constraints=["只打开并停在首页", "不点击任何商品、按钮、链接"], package="com.taobao.taobao")

    fake_llm.push('{"countdown":null,"action":"done","answer":"已停在淘宝首页"}')
    out = await r.call("phone.vision.step", params, Conn({"phone-1"}))
    system = fake_llm.calls[-1]["messages"][0]["content"]
    assert "选了这一单，点进去看详情" in system
    assert system.index("选了这一单") > system.index("停在首页") and system.index("选了这一单") > system.index(phone_vision.PROTOCOL[:30])  # 用户中途的话放在最后：前面 RULES / PROTOCOL 逐字不变才吃得到提示缓存
    assert out["action"] is None and "选了这一单，点进去看详情" in out["error"] and "infeasible" in out["error"]

    fake_llm.push('{"countdown":null,"action":"infeasible","reason":"订单详情没打开，停在订单列表「全部」页"}')
    out = await r.call("phone.vision.step", params, Conn({"phone-1"}))
    assert out["action"]["action"] == "infeasible"
    fake_llm.push('{"countdown":null,"action":"done","answer":"订单详情：交易关闭"}')  # 同一句只核对一次
    out = await r.call("phone.vision.step", params, Conn({"phone-1"}))
    assert out["action"]["action"] == "done"

    run.inbox.steer("什么都别点、不翻页，只原样读出当前屏幕")  # 又来一句：按最新的再核对一次
    fake_llm.push('{"countdown":null,"action":"done","answer":"已到首页"}')
    out = await r.call("phone.vision.step", params, Conn({"phone-1"}))
    system = fake_llm.calls[-1]["messages"][0]["content"]
    assert system.index("选了这一单，点进去看详情") < system.index("什么都别点、不翻页，只原样读出当前屏幕")
    assert out["action"] is None and "只原样读出" in out["error"]
    run.job.cancel()


def test_steer_block_counts_answers_and_steers_in_order():
    from pam.phone import phone_center, phone_use

    class R:
        inbox = phone_center.Inbox()

    assert phone_use.steer_block(R) == ""
    R.inbox.steer("看待收货")
    assert R.inbox.answer("第二单", None) == phone_center.NO_PENDING  # 没人在等：不算说过
    block = phone_use.steer_block(R)
    assert "- 看待收货（最新）" in block and R.inbox.taken == ["看待收货"]
    R.inbox.steer("看待收货")
    R.inbox.steer("改看全部")
    assert phone_use.steer_block(R).count("看待收货") == 1 and "- 改看全部（最新）" in phone_use.steer_block(R)


def test_ask_user_keeps_two_to_five_options():
    """T-168：截图模式要问用户时和节点树引擎一样出选项按钮（手机经 phone.task.ask 停在原页等）。"""
    p = phone_vision.parse_action
    a = p('{"countdown":null,"action":"ask_user","question":"要哪一单？","options":["第一单 抽纸","第二单 洗衣液"]}')
    assert a["question"] == "要哪一单？" and a["options"] == ["第一单 抽纸", "第二单 洗衣液"]
    assert "options" not in p('{"countdown":null,"action":"ask_user","question":"要哪一单？","options":["只有一个"]}')
    assert "options" not in p('{"countdown":null,"action":"ask_user","question":"要哪一单？","options":["1","2","3","4","5","6"]}')
    assert "options" in phone_vision.PROTOCOL and "等用户" in phone_vision.PROTOCOL
