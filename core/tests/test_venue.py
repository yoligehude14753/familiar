"""设备 / 环境事实 pam.venue（R4：工具路由与「去哪做」由模型决定）。
Core 每轮只把事实写进上下文——手机在不在线、装了哪些 App、云浏览器能不能用、电脑在不在线；这件事去手机、云浏览器还是电脑，由模型自己定。
这里确定性地测事实对不对、写进上下文了没有、模块里没有任何按关键词 / 正则判去处的东西；不调真实模型。"""

from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import time
from datetime import datetime, timedelta, timezone

import pytest

from pam.base import design
from pam.phone import llm_proxy
from pam.mesh import nodes
from pam.phone import phone_use
from pam import prompts
from pam.turn import venue
from pam.base.tool_api import ToolContext
from conftest import prompt_of, tool_call

MARK = "他的设备和云端环境此刻的实时状态"


def _envs_line(text: str) -> str:
    """本轮指令里「可用环境：……。」那一段（只有事实，不含后面的用法提示）。"""
    return text.split("可用环境：")[1].split("。")[0]


def _iso(minutes_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()


def phone(node_id="phone-1", online=True, apps_list=True, a11y="granted"):
    cmds = ["phone.task", "phone.task.cancel"] + (["apps.list"] if apps_list else [])
    return {"node_id": node_id, "display_name": "Redmi", "platform": "android", "online": online, "last_seen_at": time.time(),
            "permissions": {"accessibility": a11y}, "commands": [{"name": c} for c in cmds]}


def mac(online=True, **extra):
    return {"node_id": "mac-1", "display_name": "MacBook", "platform": "macos", "online": online, "last_seen_at": time.time(),
            "commands": [{"name": "exec.run"}], **extra}


INSTALLED = [
    {"package": "me.ele", "app_name": "饿了么", "last_used": _iso(30), "minutes": 12},
    {"package": "com.sankuai.meituan", "app_name": "美团", "last_used": _iso(600), "minutes": 40},
    {"package": "com.tencent.mm", "app_name": "微信", "last_used": _iso(1), "minutes": 300},
    {"package": "com.xunmeng.pinduoduo", "app_name": "拼多多", "last_used": None, "minutes": None},
]


class Devices:
    """假设备：nodes.list 给定；apps.list 回 INSTALLED（计数）；phone.task 回一个做完的结果。"""

    def __init__(self, nodes, apps=None):
        self.nodes, self.apps, self.calls = nodes, INSTALLED if apps is None else apps, []

    def list(self):
        return self.nodes

    def online(self, node_id):
        return any(n["node_id"] == node_id and n.get("online") for n in self.nodes)

    def left_within(self, node_id, s):
        return False

    async def invoke(self, node_id, command, params, **kw):
        self.calls.append((node_id, command, params))
        if command == "apps.list":
            return {"ok": True, "result": {"count": len(self.apps), "usage_access": True, "apps": self.apps}}
        return {"ok": True, "result": {"ok": True, "outcome": "done", "engine": "mika", "steps": 3, "answer": "做完了。"}}


@pytest.fixture(autouse=True)
def _waits_for_result(monkeypatch):
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)


@pytest.fixture
def on(app, monkeypatch):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    venue.APPS.clear()
    return app


def _use(app, monkeypatch, nodes, **kw) -> Devices:
    d = Devices(nodes, **kw)
    monkeypatch.setattr(app, "nodes", d)
    return d


# ---------- 模块里没有「判去处」的规则 ----------
def test_no_keyword_routing_left():
    """没有按正则 / 关键词判这件事去手机、浏览器还是电脑的东西：不再有 classify / 类型表 / 品类词 / App 名录 / 点名网页版的负面词表。"""
    for gone in ("classify", "named_apps", "pick_app", "categories", "_hit", "Route", "retry_text", "bounce_text"):
        assert not hasattr(venue, gone), gone
    pol = design.policy("venue")
    for gone in ("kinds", "categories", "apps", "negative_patterns", "context_max_chars", "context_max_age_min"):
        assert pol.get(gone) is None, gone
    import inspect

    assert list(inspect.signature(venue.decide).parameters) == ["app", "wait_apps"], "decide 不看他说了什么"


def test_explicit_cloud_pc_machinery_is_gone():
    """点名「云电脑」就预载浏览器组、把 web_fetch / exec.run 改写成 browser.browse 的整套没有了；模型选了什么工具就用什么。"""
    from pam.turn import agent as agent_mod
    from pam.browser import tools as browser_tools

    for gone in ("explicit_request", "rewrite_to_browse", "REWRITE_FROM"):
        assert not hasattr(browser_tools, gone), gone
    for gone in ("_browser_fallback", "_phone_first", "_reply_context"):
        assert not hasattr(agent_mod.Agent, gone), gone
    tp = design.policy("tools")
    for gone in ("browser.explicit_patterns", "browser.explicit_negative_patterns", "phone.browser_tools"):
        assert tp.get(gone) is None, gone


# ---------- 事实：手机 ----------
async def test_phone_facts_list_installed_apps_recent_first(on, monkeypatch):
    d = _use(on, monkeypatch, [phone()])
    f = await venue.decide(on)
    assert f.phone_state == "ready" and f.phone_usable and f.phone_id == "phone-1" and f.apps_known
    assert f.apps == ["微信", "饿了么", "美团", "拼多多"]  # 手机报了用量：最近用过的在前，没用过的排后
    text = venue.render(f)
    assert MARK in text and "装了 4 个 App" in text and "最近用过的在前" in text and "微信、饿了么、美团、拼多多" in text
    assert "Redmi" in text and "云浏览器" in text
    await venue.decide(on)
    assert [c[1] for c in d.calls].count("apps.list") == 1  # 已装列表有缓存，不每轮问手机


async def test_facts_do_not_depend_on_what_he_said(on, monkeypatch):
    """同一套设备，不管他说的是买水、写诗还是跑编译，写进上下文的事实一样——没有「这件事该去哪」的分支。"""
    _use(on, monkeypatch, [phone(), mac()])
    a = venue.render(await venue.decide(on))
    b = venue.render(await venue.decide(on))
    assert a == b and "美团" in a and "device_id=mac-1" in a and "他点名的地方" in a


async def test_apps_list_is_capped(on, monkeypatch):
    cap = int(design.policy("venue").get("facts.apps_list_max", 40))
    n = cap + 20
    many = [{"package": f"p{i}", "app_name": f"应用{i}", "last_used": _iso(i + 1), "minutes": 1} for i in range(n)]
    _use(on, monkeypatch, [phone()], apps=many)
    text = venue.render(await venue.decide(on))
    assert f"装了 {n} 个 App" in text and f"只列前 {cap} 个，没列出的不代表没装" in text and "应用0、" in text and f"应用{cap}、" not in text


async def test_apps_list_covers_a_phone_with_many_launchers(on, monkeypatch):
    """11-18：手机有 178 个桌面 App，携程用得少排在 40 名外，被说成没装；列表要覆盖手机 apps.list 一次返回的全部。"""
    many = [{"package": f"p{i}", "app_name": f"应用{i}", "last_used": _iso(1000 - i), "minutes": 1} for i in range(177)]
    many.append({"package": "ctrip.android.view", "app_name": "携程旅行", "last_used": None, "minutes": 0})
    _use(on, monkeypatch, [phone()], apps=many)
    text = venue.render(await venue.decide(on))
    assert "装了 178 个 App" in text and "携程旅行" in text and "只列前" not in text


async def test_without_apps_list_no_app_claims(on, monkeypatch):
    d = _use(on, monkeypatch, [phone(apps_list=False)])
    f = await venue.decide(on)
    assert f.phone_usable and not f.apps_known and f.apps == [] and d.calls == []
    assert "装了" not in _envs_line(venue.render(f))  # 手机没报已装列表：不说装了什么


async def test_apps_list_failure_does_not_block(on, monkeypatch):
    d = _use(on, monkeypatch, [phone()])

    async def boom(node_id, command, params, **kw):
        d.calls.append(command)
        raise TimeoutError("手机没回")

    monkeypatch.setattr(d, "invoke", boom)
    f = await venue.decide(on)
    assert f.phone_usable and not f.apps_known
    await venue.decide(on)
    assert d.calls == ["apps.list"]  # 失败后 retry_min 内不再问


async def test_phone_offline_is_a_fact_not_a_detour(on, monkeypatch):
    _use(on, monkeypatch, [phone(online=False), mac()])
    f = await venue.decide(on)
    assert f.phone_state == "offline" and not f.phone_usable
    text = venue.render(f)
    assert "不在线" in _envs_line(text) and "此刻不在线" in text
    assert "他没选之前不要自己去开云浏览器" in text and "MacBook" in text  # 如实列出可用环境


async def test_phone_a11y_off_and_unpaired(on, monkeypatch):
    _use(on, monkeypatch, [phone(a11y="denied")])
    f = await venue.decide(on)
    assert f.phone_state == "a11y_off" and "无障碍" in venue.render(f)
    _use(on, monkeypatch, [])
    f = await venue.decide(on)
    assert f.phone_state == "unpaired" and "添加手机" in venue.render(f)  # 从没连过手机：说怎么连上


async def test_phone_module_off_has_no_phone_facts(on, monkeypatch):
    on.modules.set("phone", False)
    _use(on, monkeypatch, [phone(), mac()])
    f = await venue.decide(on)
    text = venue.render(f)
    assert f.phone_state == "disabled" and not f.phone_usable and "手机" not in _envs_line(text) and "phone.use" not in text
    on.modules.set("phone", True)


# ---------- 事实：浏览器 / 电脑 ----------
async def test_computer_states(on, monkeypatch):
    _use(on, monkeypatch, [phone(), mac()])
    f = await venue.decide(on)
    assert f.computers == [{"node_id": "mac-1", "label": "「MacBook」(mac-1)", "status": "ready"}] and "device_id=mac-1" in venue.render(f)
    _use(on, monkeypatch, [phone(), mac(online=False)])
    f = await venue.decide(on)
    assert f.computers[0]["status"] == "offline" and "此刻不在线" in venue.render(f)
    _use(on, monkeypatch, [phone(), mac(online=False, silent=True)])
    f = await venue.decide(on)
    assert f.computers[0]["status"] == "silent" and "没响应" in venue.render(f) and "试着叫醒" in venue.render(f)


async def test_no_computer_no_computer_facts(on, monkeypatch):
    _use(on, monkeypatch, [phone()])
    f = await venue.decide(on)
    assert f.computers == [] and "device_id" not in venue.render(f)


async def test_nothing_to_say_returns_none(on, monkeypatch):
    on.modules.set("phone", False)
    on.modules.set("browser", False)
    _use(on, monkeypatch, [])
    assert await venue.decide(on) is None
    on.modules.set("phone", True)
    on.modules.set("browser", True)


async def test_detached_adds_nobody_is_watching(on, monkeypatch):
    _use(on, monkeypatch, [phone()])
    f = await venue.decide(on)
    assert "这一轮没人在看" in venue.render(f, detached=True) and "这一轮没人在看" not in venue.render(f)


def _mac(nid, name, ago):
    return {"node_id": nid, "display_name": name, "platform": "macos", "online": True, "last_seen_at": time.time() - ago,
            "commands": [{"name": "exec.run"}]}


async def test_two_macs_are_all_listed_most_recent_first(on, monkeypatch):
    air, studio = _mac("mac-air", "admin的MacBook Air", 3600), _mac("mac-studio", "Mac Studio", 5)
    _use(on, monkeypatch, [phone(), air, studio])
    f = await venue.decide(on)
    assert [c["node_id"] for c in f.computers] == ["mac-studio", "mac-air"]
    text = venue.render(f)
    assert "device_id=mac-air" in text and "device_id=mac-studio" in text  # 要用哪台由模型按他的话选


def test_find_device_by_name():
    from pam.mesh.nodes import find

    air, studio = _mac("mac-air", "admin的MacBook Air", 3600), _mac("mac-studio", "Mac Studio", 5)
    assert find([air, studio], "macbook air")["node_id"] == "mac-air" and find([air, studio], "mac-studio")["node_id"] == "mac-studio"
    twin = _mac("mac-air2", "MacBook Air", 10)
    assert find([air, twin], "MacBook Air") is None  # 两台同名：不猜


async def test_tools_accept_device_name_as_device_id(on, monkeypatch):
    from pam.tools import _common as builtin_tools

    air, studio = _mac("mac-air", "admin的MacBook Air", 3600), _mac("mac-studio", "Mac Studio", 5)
    _use(on, monkeypatch, [studio, air])
    assert builtin_tools.mac_node(on, {"device_id": "MacBook Air"}) == ("mac-air", None)
    assert nodes.pick(on, platforms=("macos",), device_id="Mac Studio", what="x").node_id == "mac-studio"
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    ctx.turn = {}
    assert venue.aim(on, ctx, "exec.run", {"command": "ls", "device_id": "MacBook Air"})["device_id"] == "mac-air"


def test_prompt_blocks_exist_for_every_state():
    for g in ("phone_ready", "phone_a11y_off", "phone_control_off", "phone_offline", "phone_unpaired", "browser", "computer", "computer_offline"):
        assert prompts.load(f"blocks/venue/{g}").strip()
    for gone in ("phone_order", "phone_review", "phone_reply", "phone_query", "phone_app_missing"):
        with pytest.raises(Exception):
            prompts.load(f"blocks/venue/{gone}")


def test_phone_ready_block_keeps_the_phone_use_know_how():
    """原来按类型分的五块并成一块：几种事怎么用 phone.use（下单做到付款卡、评价先列清单、回消息先读原话、只查看写只读）都还在，由模型按他的话选。"""
    b = prompts.load("blocks/venue/phone_ready")
    for need in ("提交订单 / 去支付", "按这个做吗", "只读打开那段对话", "写明只读不改", "context.notifications", "没装", "不要先用 browser.browse 开网页版"):
        assert need in b, need


# ---------- 整轮（假模型、假设备） ----------
async def test_turn_context_carries_facts_for_any_sentence(on, fake_llm, monkeypatch):
    """写诗也带上设备事实（事实不随这句话变），模型自己决定用不用。"""
    _use(on, monkeypatch, [phone()])
    seen = {}

    def responder(messages, role, tools):
        if role == "chat":
            seen["system"] = prompt_of(messages)
        return "好的"

    fake_llm.responder = responder
    await on.agent.run_turn("写一首关于秋天的诗", session_id="main")
    assert MARK in seen["system"] and "微信、饿了么、美团、拼多多" in seen["system"]


@pytest.mark.parametrize("query", ["帮我在美团上买两箱水", "请用云浏览器查快递", "在我的 Mac 上跑编译", "写一首诗"])
async def test_model_choice_is_not_bounced_when_phone_is_online(on, fake_llm, monkeypatch, query):
    """手机在线、模型却选了 phone.use 以外的工具：照它选的执行，不退回、不改写。"""
    _use(on, monkeypatch, [phone()])
    on.ws.path("notes").mkdir(parents=True, exist_ok=True)
    on.ws.path("notes/a.txt").write_text("hello-from-file", encoding="utf-8")
    fake_llm.push(tool_call("file", action="read", path="notes/a.txt"), "读到了。")
    r = await on.agent.run_turn(query, session_id="main")
    assert r["status"] == "done"
    tool_msgs = [m["content"] for m in on.session_store.history("main", limit=50) if m["role"] == "tool"]
    assert tool_msgs and "hello-from-file" in tool_msgs[0] and "没有执行" not in tool_msgs[0]


async def test_phone_use_runs_with_models_own_app_hint_only(on, monkeypatch):
    """phone.use 没给 app_hint 时不再替它挑 App（没有路由挑的 App 了）；给了就用它的。"""
    d = _use(on, monkeypatch, [phone()])
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.5)
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    ctx.turn["venue"] = await venue.decide(on)
    await on.tools.get("phone.use").handler(on, ctx, {"action": "run", "goal": "买水到付款前"})
    await on.tools.get("phone.use").handler(on, ctx, {"action": "run", "goal": "看订单", "app_hint": "拼多多"})
    hints = [c[2].get("app_hint") for c in d.calls if c[1] == "phone.task"]
    assert hints == [None, "拼多多"]


async def test_phone_offline_whole_turn_no_dispatch(on, fake_llm, monkeypatch):
    d = _use(on, monkeypatch, [phone(online=False)])
    seen = {}

    def responder(messages, role, tools):
        if role == "chat":
            seen["system"] = prompt_of(messages)
        return "你的手机现在没连上，美团里备不了单。"

    fake_llm.responder = responder
    r = await on.agent.run_turn("帮我在美团上买两箱水", session_id="main")
    assert r["status"] == "done" and "他没选之前不要自己去开云浏览器" in seen["system"]
    assert d.calls == []
    shown = " ".join(m["content"] or "" for m in on.db.all("SELECT content FROM messages WHERE session_id='main' AND role='assistant'"))
    assert "没连上" in shown  # 手机确实不在线：stale 守卫不删这句
