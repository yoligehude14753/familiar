# iPhone 操控版接成 Core 认得的「一台手机」（ios-ctl-node；契约「手机操作器」iPhone 段，status/batch-release/IPHONE-NODE.md）：
#   - 上报了 phone.task 的 iPhone（操控版）和安卓一样能被 phone.use 选中；标准版不报 phone.task，不算操作器。
#   - iPhone 现在操控不了（锁屏、没挂镜像、没开 UI 自动化…）时如实报差哪一步，不派任务；venue 拿到同一句事实。
#   - 截图引擎的系统提示按平台给事实（iPhone 没有返回键、顶上有横幅），App 知识（安卓上核实的）不给 iPhone。
#   - 端到端（假 iPhone 节点）：读屏 → 点 → 打字 → 发送前出审批卡 → 批了再发；没批不发。
# 跑：uv run pytest tests/test_phone_ios.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import pytest

from pam.phone import llm_proxy, phone_use, phone_vision
from pam.turn import venue
from pam.model import vision_route
from pam.entry.rpc import Rpc
from pam.base.tool_api import ToolContext

IMG = "aGVsbG8=" * 40
CMDS = ("phone.task", "phone.task.status", "phone.task.cancel", "phone.task.attach")


class Conn:
    def __init__(self, node_ids):
        self.node_ids = set(node_ids)
        self.who = {}


def iphone(node_id="ios-1", control="ready", cmds=CMDS, online=True):
    return {"node_id": node_id, "platform": "ios", "display_name": "测试 iPhone", "online": online,
            "commands": [{"name": c} for c in cmds], "permissions": {"phone_control": control}}


STANDARD = ("calendar.list", "contacts.search", "ios.photos")  # 标准版只有这类原生能力，没有 phone.task


class FakeIPhone:
    """假的 iPhone 操控版：phone.task 照它自己的循环跑——每步截一屏经 phone.vision.step 要动作，带风险的先 phone.task.approve，批了才做。"""

    def __init__(self, app, nodes, max_steps=6):
        self.app, self.nodes, self.max_steps = app, nodes, max_steps
        self.events: list[str] = []
        self.calls: list[str] = []

    def list(self):
        return self.nodes

    def online(self, node_id):
        return any(n["node_id"] == node_id and n.get("online") for n in self.nodes)

    async def invoke(self, node_id, command, params, **kw):
        self.calls.append(command)
        if command == "phone.task.status":
            return {"ok": True, "result": {"running": False, "runs": [], "control": {"state": "ready"},
                                           "parallel": {"sdk": 0, "low_ram": False, "second_display_failed": False, "user_max": 1,
                                                        "exclusive": True, "pausable": False}}}
        if command != "phone.task":
            return {"ok": True, "result": {"cancelled": True}}
        rpc, conn, tok = Rpc(self.app, background=lambda c: None), Conn({node_id}), params["run_token"]
        feedback = None
        for step in range(1, self.max_steps + 1):
            got = await rpc.call("phone.vision.step", {"run_token": tok, "step": step, "max_steps": self.max_steps, "image_b64": IMG,
                                                       "image_w": 590, "image_h": 1280, "screen_w": 1179, "screen_h": 2556,
                                                       "package": "com.example.chat", "nodes": 'TextField "说点什么" (500,930)\nButton "发送" (900,930)',
                                                       "history": [], "goal": params["goal"], "feedback": feedback}, conn)
            a = got["action"]
            if a["action"] == "done":
                return {"ok": True, "result": {"ok": True, "outcome": "done", "engine": "s1", "steps": step, "answer": a["answer"]}}
            if got.get("risk"):
                ap = await rpc.call("phone.task.approve", {"run_token": tok, "risk": got["risk"], "label": a.get("label", ""),
                                                           "app": "com.example.chat", "app_name": "某聊天 App", "detail": "明天见",
                                                           "approve_key": f"{params['run_id']}:{step}"}, conn)
                self.events.append(f"card:{a.get('label')}")
                if not ap["allowed"]:
                    return {"ok": True, "result": {"ok": False, "outcome": "infeasible", "engine": "s1", "steps": step,
                                                   "message": f"用户没批准「{a.get('label')}」，没有点"}}
            self.events.append(f"{a['action']}:{a.get('label') or a.get('text') or ''}")
            feedback = "界面变了"
        return {"ok": True, "result": {"ok": False, "outcome": "failed", "engine": "s1", "steps": self.max_steps, "message": "步数用完"}}


@pytest.fixture(autouse=True)
def _read_not_pay(read_says_not_pay):
    """这些用例不测付款：读屏说不是付款页（见 conftest.read_says_not_pay）。"""


@pytest.fixture
def on(app, monkeypatch):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    phone_use.CAPS.clear()
    vision_route._CAPS.clear()
    monkeypatch.setattr(phone_use, "detached", lambda app_, sid: False)  # 测操作器本身：派出去等到有结果

    async def avail(app_):
        return {"available": True, "reason": "", "models": ["m-vl"], "model": "m-vl"}

    monkeypatch.setattr(phone_vision, "status", avail)
    return app


def _gate(monkeypatch, app, allowed, seen):
    class G:
        approval_id = "ap1"

    G.allowed, G.decision = allowed, "allow_once" if allowed else "deny"

    async def fake_gate(tool, args, ctx, *, message_id=None, card_extra=None):
        seen.append((tool.name, args))
        return G()

    monkeypatch.setattr(app.sentinel, "gate", fake_gate)


async def run(app, goal="在某聊天 App 里给测试用户发「明天见」"):
    return await app.tools.get("phone.use").handler(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": goal})


# ---------- 选得到、选不到 ----------
def test_operator_iphone_counts_as_a_phone_standard_does_not(on, monkeypatch):
    monkeypatch.setattr(on, "nodes", FakeIPhone(on, [iphone(cmds=STANDARD)]))
    assert phone_use.phone_state(on) == ("offline", None) and not phone_use.phone_paired(on)
    ctl = iphone()
    monkeypatch.setattr(on, "nodes", FakeIPhone(on, [iphone("ios-std", cmds=STANDARD), ctl]))
    assert phone_use.phone_state(on) == ("ready", ctl) and phone_use.phone_paired(on)
    assert phone_use.platform_of(on, "ios-1") == "ios" and phone_use.platform_of(on, "nope") == "android"


async def test_standard_iphone_named_by_id_says_it_cannot_operate(on, monkeypatch):
    fake = FakeIPhone(on, [iphone("ios-std", cmds=STANDARD)])
    monkeypatch.setattr(on, "nodes", fake)
    out = await on.tools.get("phone.use").handler(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "看看订单", "device_id": "ios-std"})
    assert out["code"] == "no_control" and "标准版" in out["error"] and "phone.task" not in fake.calls


# ---------- 锁着屏等：如实报，不派 ----------
async def test_locked_iphone_is_reported_not_dispatched(on, monkeypatch):
    node = iphone(control="locked")
    fake = FakeIPhone(on, [node])
    monkeypatch.setattr(on, "nodes", fake)
    assert phone_use.phone_state(on) == ("control_off", node)
    out = await run(on)
    assert out["code"] == "control_off" and out["control"] == "locked" and out["platform"] == "ios"
    assert "锁着屏" in out["error"] and "无障碍" not in out["error"]
    assert "phone.task" not in fake.calls and not phone_use.RUNS


@pytest.mark.parametrize("state", sorted(phone_use.IOS_CONTROL))
def test_every_blocked_state_has_a_fact(state):
    assert phone_use.ios_blocked(iphone(control=state)) == phone_use.IOS_CONTROL[state]
    assert phone_use.a11y_off(iphone(control=state))


def test_ready_or_unreported_state_is_usable():
    for p in ({"phone_control": "ready"}, {}, {"phone_control": "something_new"}):
        n = {**iphone(), "permissions": p}
        assert phone_use.ios_blocked(n) is None and not phone_use.a11y_off(n)


def test_venue_passes_the_fact_on(on, monkeypatch):
    node = iphone(control="no_image")
    monkeypatch.setattr(on, "nodes", FakeIPhone(on, [node]))
    env = venue._envs(on, "control_off", node, None)[0]
    assert env["status"] == "control_off" and phone_use.IOS_CONTROL["no_image"] in env["note"]
    r = venue.Facts(phone_state="control_off", phone_id=node["node_id"], phone_label="（测试 iPhone）", envs=[env],
                    why=phone_use.IOS_CONTROL["no_image"])
    text = venue.render(r)
    assert phone_use.IOS_CONTROL["no_image"] in text and "不要调 phone.use" in text and "无障碍" not in text
    assert not r.phone_usable


async def test_no_vision_model_means_no_iphone_task(on, monkeypatch):
    async def none(app_):
        return {"available": False, "reason": "当前的模型来源里没有能看图的免费模型"}

    monkeypatch.setattr(phone_vision, "status", none)
    fake = FakeIPhone(on, [iphone()])
    monkeypatch.setattr(on, "nodes", fake)
    out = await run(on)
    assert out["code"] == "no_vision" and "能看图" in out["error"] and "phone.task" not in fake.calls


# ---------- 给操作器的事实按平台 ----------
def test_vision_prompt_states_iphone_facts():
    ios = phone_vision.system_prompt("发一句话", None, [], None, platform="ios")
    android = phone_vision.system_prompt("发一句话", None, [], None)
    assert "iPhone" in ios and "没有系统返回键" in ios and "横幅" in ios and "安卓" not in ios and "无障碍" not in ios
    assert "安卓手机" in android and "iPhone" not in android
    assert ios.split("## 任务", 1)[1] == android.split("## 任务", 1)[1]  # 规则和回复格式两边一样，只换开头的事实


# ---------- 端到端：读屏 → 点 → 打字 → 发送前出审批卡 → 批了再发 ----------
STEPS = ['{"countdown":null,"thought":"进到聊天页了，先点输入框","action":"tap","x":500,"y":930,"label":"说点什么"}',
         '{"countdown":null,"thought":"输入要发的话","action":"type","text":"明天见","x":500,"y":930}',
         '{"countdown":null,"thought":"点发送","action":"tap","x":900,"y":930,"label":"发送","risk":"outbound"}',
         '{"countdown":null,"thought":"聊天里看得到这一条了","action":"done","answer":"已发出「明天见」，聊天里看得到这一条"}']


async def test_iphone_send_waits_for_the_card_then_sends(on, fake_llm, monkeypatch):
    seen = []
    _gate(monkeypatch, on, True, seen)
    fake = FakeIPhone(on, [iphone()])
    monkeypatch.setattr(on, "nodes", fake)
    fake_llm.push(*STEPS)
    out = await run(on)
    assert out["outcome"] == "done" and out["kind"] == "done"
    assert fake.events == ["tap:说点什么", "type:明天见", "card:发送", "tap:发送"]  # 卡在发送之前，批了才点
    (tool, args), = seen
    assert tool == phone_use.TAP_TOOL and args["label"] == "发送" and args["risk"] == "outbound" and args["node_id"] == "ios-1"
    system = fake_llm.calls[0]["messages"][0]["content"]
    assert "iPhone" in system and "没有系统返回键" in system and "安卓" not in system
    assert all("## 「" not in c["messages"][0]["content"] for c in fake_llm.calls)  # 没接安卓上核实的 App 知识


async def test_iphone_send_not_approved_is_not_sent(on, fake_llm, monkeypatch):
    seen = []
    _gate(monkeypatch, on, False, seen)
    fake = FakeIPhone(on, [iphone()])
    monkeypatch.setattr(on, "nodes", fake)
    fake_llm.push(*STEPS)
    out = await run(on)
    assert fake.events == ["tap:说点什么", "type:明天见", "card:发送"] and len(seen) == 1
    assert out["kind"] == "not_done" and "没批准" in out["message"]


async def test_android_still_picked_alongside_a_locked_iphone(on, monkeypatch):
    android = {"node_id": "phone-1", "platform": "android", "online": True, "commands": [{"name": c} for c in CMDS]}
    monkeypatch.setattr(on, "nodes", FakeIPhone(on, [iphone(control="locked"), android]))
    assert phone_use.phone_state(on) == ("ready", android)
