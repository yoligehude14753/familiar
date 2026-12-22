# 手机任务做快（pg-hands，2026-11-12；数据见 status/batch-release/PHONE-FAST.md）。
#   - 手机操作器的调用不跟「思考模式」开关：每一步出一个动作，想一遍要多等十几秒（policies/trace.toml thinking.phone_steps）。
#   - 办成了就停：做成的结果在屏幕上就 done，顺带要的信息这一屏没有就说一句没看到，不为它翻屏；收尾时做成了的照实回 done。
#   - 审批卡如实：节点树引擎点的元素没有文字、「发送」只是它认的，卡上多一行说明，照样等用户确认。
#   - 截图引擎每一步都把系统提示整份重发：会变的（认出的当前页那一行）放最后，前面的任务、规则和 App 知识逐步不变，
#     模型服务端才能复用上一步算过的前缀。
#   - 结果要准：用户批准的那一下（发送、提交）已经点过、后面没确认到，交回「不确定」并说清点过什么，不写没做成、不叫主助手直接重试。
# 跑：uv run pytest tests/test_phone_fast.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin
from pam.phone.phone_knowledge import NO_CONSTRAINTS

import asyncio
import json

import httpx
import pytest

from pam.phone import app_knowledge as ak
from pam.phone import llm_proxy, phone_knowledge, phone_use, phone_vision
from pam.model import thinking, vision_route
from pam.conf.config import Provider, load_config
from pam.model.llm import LLMClient
from pam.entry.rpc import Rpc
from pam.base.tool_api import ToolContext

IMG = "aGVsbG8=" * 40  # 假截图（base64）
LOCAL = "Qwen3-32B"  # 本机推理常见的一类：思考靠 chat_template_kwargs 开关


class Conn:
    def __init__(self, node_ids):
        self.node_ids = set(node_ids)
        self.who = {}


@pytest.fixture
def on(app):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    vision_route._CAPS.clear()
    return app


def sse(text: str) -> bytes:
    chunk = {"model": "m", "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": "stop"}]}
    return f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()


async def _run(app, node="phone-1"):
    tok = llm_proxy.grant(node, "main", "phone.task")
    run = phone_use.Run(token=tok, run_id="prun_f1", node_id=node, goal="把这段话发给小周", ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    run.job = asyncio.create_task(asyncio.sleep(30))
    phone_use.RUNS[tok] = run
    return tok, run


# ---------- 不跟「思考模式」开关 ----------
async def test_think_false_keeps_the_models_own_setting(tmp_path):
    """开关默认开着：对话和子 agent 的调用带上「打开思考」；写了 think=False 的调用照模型原来的设置发（这里是配置里关着）。"""
    cfg = load_config(tmp_path)
    cfg.providers = [Provider("relay", "http://relay/v1", None, ["*"])]
    cfg.max_retries, cfg.fallback, cfg.probe_ttl_s = 0, [], 0
    cfg.model_options = {LOCAL: {"chat_template_kwargs": {"enable_thinking": False}}}
    bodies = []

    def handler(req):
        bodies.append(json.loads(req.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse("ok"))

    llm = LLMClient(cfg, transport=httpx.MockTransport(handler))
    await llm.chat([{"role": "user", "content": "hi"}], role="subagent", model=LOCAL)
    await llm.chat([{"role": "user", "content": "hi"}], role="subagent", model=LOCAL, think=False)
    await llm.chat([{"role": "user", "content": "hi"}], role="subagent", model=LOCAL, think=None)
    assert [b["chat_template_kwargs"]["enable_thinking"] for b in bodies] == [True, False, True]


def test_phone_steps_policy(monkeypatch):
    assert thinking.phone_steps() is False  # 默认：手机操作器不跟开关
    monkeypatch.setattr(thinking, "_pol", lambda: {"thinking.phone_steps": True})
    assert thinking.phone_steps() is None  # 改成 true：跟开关走（llm.chat 的默认）


async def test_phone_step_logs_carry_run_id(on, fake_llm, monkeypatch, caplog):
    """phone.vision.step / llm.proxy 的耗时日志带 run_id（只加日志字段）；截图引擎的 timing 也记 queue_ms（过模型门的排队时长）。"""
    async def avail(app):
        return {"available": True, "models": ["m-vl"], "reason": ""}

    monkeypatch.setattr(phone_vision, "status", avail)
    tok, run = await _run(on)
    rpc = Rpc(on, background=lambda c: None)
    fake_llm.push('{"thought":"在聊天页","action":"scroll","direction":"down"}')
    with caplog.at_level("INFO"):
        await rpc.call("phone.vision.step", {"run_token": tok, "step": 1, "max_steps": 30, "image_b64": IMG, "image_w": 720, "image_h": 1600,
                                             "screen_w": 1080, "screen_h": 2400, "package": "com.example.chat", "nodes": "", "history": [],
                                                   "goal": "把这段话发给小周", "constraints": []}, Conn({"phone-1"}))
        fake_llm.push('{"action":"wait","ms":500}')
        await rpc.call("llm.proxy", {"run_token": tok, "system": "你是手机操作器。", "messages": [{"role": "user", "content": "第 1 步。前台：com.example.chat\n当前屏幕：\n（空）"}]},
                       Conn({"phone-1"}))
    msgs = [r.getMessage() for r in caplog.records]
    assert any(m.startswith("phone.vision.step 1 run=" + run.run_id) for m in msgs)
    assert any(m.startswith("llm.proxy ") and f"run={run.run_id}" in m for m in msgs)
    assert llm_proxy.timing_of(0.0, 1.0, 3.0, None, None, 2.5)["queue_ms"] == 1500  # admitted 传了就记排队时长


async def test_every_phone_operator_call_skips_thinking(on, fake_llm, monkeypatch):
    """截图模式的一步、节点树模式经 llm.proxy 的一步，都带 think=False；别的用途的 llm.proxy 不带。"""
    async def avail(app):
        return {"available": True, "models": ["m-vl"], "reason": ""}

    monkeypatch.setattr(phone_vision, "status", avail)
    tok, _run_ = await _run(on)
    rpc = Rpc(on, background=lambda c: None)
    fake_llm.push('{"thought":"在聊天页","action":"scroll","direction":"down"}')
    await rpc.call("phone.vision.step", {"run_token": tok, "step": 1, "max_steps": 30, "image_b64": IMG, "image_w": 720, "image_h": 1600,
                                         "screen_w": 1080, "screen_h": 2400, "package": "com.example.chat", "nodes": "", "history": [],
                                         "goal": "把这段话发给小周", "constraints": []}, Conn({"phone-1"}))
    assert fake_llm.calls[-1]["think"] is False
    fake_llm.push('{"action":"wait","ms":500}')
    await rpc.call("llm.proxy", {"run_token": tok, "system": "你是手机操作器。", "messages": [{"role": "user", "content": "第 1 步。前台：com.example.chat\n当前屏幕：\n（空）"}]},
                   Conn({"phone-1"}))
    assert fake_llm.calls[-1]["think"] is False
    other = llm_proxy.grant("phone-1", "main", "other.purpose")
    fake_llm.push("好")
    await rpc.call("llm.proxy", {"run_token": other, "system": "s", "messages": [{"role": "user", "content": "hi"}]}, Conn({"phone-1"}))
    assert fake_llm.calls[-1]["think"] is None


# ---------- 结果要准 ----------
class OnePhone:
    """假手机：phone.task 里先按 asks 逐个请审批（phone.task.approve），再回 result。"""

    def __init__(self, app, asks, result):
        self.app, self.asks, self.result, self.answers = app, asks, result, []

    def list(self):
        return [{"node_id": "phone-1", "platform": "android", "online": True, "commands": [{"name": c} for c in ("phone.task", "phone.task.status", "phone.task.cancel")]}]

    def online(self, node_id):
        return True

    async def invoke(self, node_id, command, params, **kw):
        if command != "phone.task":
            return {"ok": True, "result": {"cancelled": True, "running": False, "runs": []}}
        for i, a in enumerate(self.asks):  # 每个动作带自己的 approve_key（Core 不再替缺的补，一次批准只属于一个请求）
            p = {"run_token": params["run_token"], "approve_key": f"k{i}", **a}
            self.answers.append(await Rpc(self.app, background=lambda c: None).call("phone.task.approve", p, Conn({"phone-1"})))
        return {"ok": True, "result": self.result}


def _gate(monkeypatch, app, allowed):
    class G:
        approval_id = "ap1"

    G.allowed, G.decision = allowed, "allow_once" if allowed else "deny"

    async def fake_gate(tool, args, ctx, *, message_id=None, card_extra=None):
        return G()

    monkeypatch.setattr(app.sentinel, "gate", fake_gate)
    monkeypatch.setattr(phone_use, "detached", lambda app_, sid: False)


STUCK = {"ok": False, "outcome": "failed", "engine": "s1", "steps": 14, "message": "卡在第 14 步（某聊天 App）：重试了 2 次仍不行，在没变的屏幕上做同一件事（往上翻）"}
SEND = {"risk": "outbound", "label": "发送", "app": "com.example.chat", "app_name": "某聊天 App"}


async def test_failed_after_an_approved_send_is_uncertain_not_failed(on, monkeypatch):
    """发送批了也点了，后面核实时原地打转被停：交回 uncertain，说清「发送」已经点过，不带「直接重试」。"""
    _gate(monkeypatch, on, True)
    fake = OnePhone(on, [SEND], STUCK)
    monkeypatch.setattr(on, "nodes", fake)
    out = await on.tools.get("phone.use").handler(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "把这段话发给小周"})
    assert fake.answers[0]["allowed"] is True
    assert out["outcome"] == phone_use.UNSURE and out["kind"] == "not_done" and out["ok"] is False
    assert out["message"].startswith("「发送」已经点过") and "没能确认结果" in out["message"] and "重试了 2 次" in out["message"]
    assert "不要直接重做" in out["next"] and "不要说没做成" in out["next"] and out["note"] == phone_use.ACTED_NEXT
    assert out["acted"] == ["发送"]


async def test_failed_without_an_approved_action_stays_failed(on, monkeypatch):
    """没有批准过的动作（没出过卡，或用户没批）：照旧是没做成。"""
    _gate(monkeypatch, on, False)
    for asks in ([], [SEND]):
        phone_use.RUNS.clear()
        fake = OnePhone(on, asks, STUCK)
        monkeypatch.setattr(on, "nodes", fake)
        out = await on.tools.get("phone.use").handler(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "把这段话发给小周"})
        assert out.get("outcome") == "failed" and "acted" not in out and "已经点过" not in out["message"], out  # 带上整份结果：全量里偶发缺 outcome 时直接看得到是什么


async def test_done_after_an_approved_send_is_untouched(on, monkeypatch):
    _gate(monkeypatch, on, True)
    fake = OnePhone(on, [SEND], {"ok": True, "outcome": "done", "engine": "s1", "steps": 5, "answer": "已发出，聊天里看得到这一条；发送时间这一屏没看到"})
    monkeypatch.setattr(on, "nodes", fake)
    out = await on.tools.get("phone.use").handler(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "把这段话发给小周"})
    assert out.get("outcome") == "done" and "acted" not in out, out


# ---------- 每一步发给模型的内容：会变的放最后 ----------
async def test_vision_steps_share_everything_before_the_page_line(on, fake_llm, monkeypatch):
    """同一个 App 里走过认得的两页和一页认不出的：三步的系统提示从头到 App 知识结束逐字相同，只有最后那行跟着屏幕变。"""
    async def avail(app):
        return {"available": True, "reason": "", "models": ["m-vl"], "model": "m-vl"}

    monkeypatch.setattr(phone_vision, "status", avail)
    e = next(x for x in ak.store().apps if len(x.pages) >= 2 and len({p.name for p in x.pages if p.marks}) >= 2)
    one, two = list({p.name: p for p in e.pages if p.marks}.values())[:2]
    tok = llm_proxy.grant("phone-1", "main", "phone.task")
    r = phone_use.Run(token=tok, run_id="prun_fast", node_id="phone-1", goal=f"去{e.display}看一眼", ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    r.kn = phone_knowledge.Use.start(r.goal, None, constraints=NO_CONSTRAINTS)
    r.job = asyncio.create_task(asyncio.sleep(30))
    phone_use.RUNS[tok] = r
    p = {"run_token": tok, "max_steps": 30, "image_b64": IMG, "image_w": 720, "image_h": 1600, "screen_w": 1080, "screen_h": 2400,
         "package": e.packages[0], "history": [], "goal": r.goal, "constraints": []}
    screens = ["\n".join(f'Text "{m}" (500,{300 + 90 * i})' for i, m in enumerate(pg.marks)) for pg in (one, two)] + ['Text "别的页" (500,300)']
    systems = []
    for n, nodes in enumerate(screens, 1):
        fake_llm.push('{"thought":"看看","action":"wait","ms":300}')
        await Rpc(on, background=lambda c: None).call("phone.vision.step", {**p, "step": n, "nodes": nodes}, Conn({"phone-1"}))
        systems.append(fake_llm.calls[-1]["messages"][0]["content"])
    r.job.cancel()
    pages = [e.page_of(x) for x in screens]
    assert pages[0] is not None and pages[1] is not None and pages[0].name != pages[1].name and pages[2] is None
    stable = systems[2]  # 认不出是哪页的那一步：没有当前页那一行
    assert e.body[:200] in stable and "【当前这一页是" not in stable
    for s, pg in zip(systems[:2], pages[:2]):
        assert s.startswith(stable + "\n\n【当前这一页是「" + pg.name + "」")
        assert s.count("【当前这一页是") == 1 and s.rstrip().endswith("】")
    assert phone_vision.system_prompt(r.goal, None, [], None) == stable[:stable.index("\n\n## 「")]  # 任务、规则、回复格式在最前，后面才是 App 知识


def test_known_routes_are_worded_for_the_engine_that_reads_them():
    """已知路径那一段：节点树引擎可以一次回几步，截图引擎一次只回一个动作——不叫它回它的回复格式里没有的 steps。"""
    e = next(x for x in ak.store().apps if x.routes)
    tree, vision = ak.render(e, engine="tree"), ak.render(e, engine="vision")
    assert "回 steps" in tree and "steps" not in vision and "一步点一段" in vision
    assert "steps" not in phone_vision.PROTOCOL  # 截图引擎的回复格式里确实没有它
    for r in e.routes:
        assert "：" + " → ".join(f"「{t}」" for t in r.taps) in vision


# ---------- 审批卡如实：按钮没有文字时写明是 Familiar 认的 ----------
async def test_unlabeled_button_still_asks_and_the_card_says_so(on, monkeypatch):
    """手机说点的元素在元素表里没有文字：照样出卡等用户，卡的 fields 最前面多一行，卡面实情里记进「没读清」；不带这个标记的卡不变。"""
    from pam.jobs.approval_card import card_of
    from pam.tasking.sentinel import scope_of

    seen, facts = [], []

    class G:
        approval_id, allowed, decision = "ap1", True, "allow_once"

    async def fake_gate(tool, args, ctx, *, message_id=None, card_extra=None):
        run = next(r for r in phone_use.RUNS.values() if r.run_id == card_extra["phone_run"])
        seen.append((tool, args))
        facts.append(run.waiting["card"])  # 等批准时主助手查状态看到的卡面实情
        return G()

    monkeypatch.setattr(on.sentinel, "gate", fake_gate)
    monkeypatch.setattr(phone_use, "detached", lambda app_, sid: False)
    fake = OnePhone(on, [{**SEND, "unlabeled": True, "detail": "明天见"}, {**SEND, "detail": "明天见", "approve_key": "k2"}],
                    {"ok": True, "outcome": "done", "answer": "发出去了", "engine": "mika", "steps": 4})
    monkeypatch.setattr(on, "nodes", fake)
    await on.tools.get("phone.use").handler(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "把这段话发给小周"})
    assert [a["allowed"] for a in fake.answers] == [True, True] and len(seen) == 2  # 两张都出了卡、都等了用户
    line = "这个按钮在屏幕上没有文字，我认为它是「发送」"
    (tool, args), (_, plain) = seen
    card = card_of(tool.name, args, "ask")
    assert card["intent"] == "发送" and card["body"] == "明天见"
    assert card["fields"][0] == {"label": "按钮", "value": line} and card["fields"][1]["label"] == "这次任务"
    assert "unlabeled" not in plain and [f["label"] for f in card_of(tool.name, plain, "ask")["fields"]] == ["这次任务"]
    assert facts == [{"button": "发送", "content": "明天见", "unsure": [line]}, {"button": "发送", "content": "明天见"}]
    assert phone_use.facts_line(facts[0]) == f"屏上内容：明天见；没读清：{line}"
    assert scope_of(tool, args) == scope_of(tool, plain)  # 放权范围（同一 App 的同一类动作）不因这一行改变

