# 手机分段步数账（U12）：段上限与调用方预算对齐（min(调用方 max_steps, phone.segment_steps)）+ auto_continue 续跑继承已走步数。
# 依据：9M 实测 V2-A01 runs=4 / vision_steps=16（8L runs=3 / steps=8）——一件任务被切成 4–6 段、每段重新起截屏 / 重新进上下文，
# 而「接着做」的新段不继承已走步数，每次按满预算重来（9M 里 4 条 run 全部撞步数上限）。
# 反向守卫都在这里：调用方 3 步 → 单段不超过 3；调用方 20 + 段上限 12 → 单段 ≤12 且总量不超 20；续跑 remaining_steps 单调下降；
# 预算用尽 → 收尾且 outcome 明确（不再派）；两个开关关掉 → 回到旧口径（一段 3 步、不继承）；与截图去重叠加时的端到端算账。
# 跑：core/.venv/bin/python -m pytest tests/test_phone_segment_steps.py -n 4
from __future__ import annotations

import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.entry.rpc import Rpc
from pam.phone import llm_proxy, phone_risk, phone_use, phone_vision

TAP = '{"thought":"点开订单","action":"tap","x":500,"y":300,"label":"查看订单","risk":"none"}'
OPERATOR = "你是 Familiar 的手机操作器"
IMG = "aGVsbG8=" * 40
SCREEN_A = "rail-12306-orders"
SCREEN_B = "rail-12306-detail"
PAGE_A = "订单列表\n已支付 3\n未出行 1\n查看订单\n在线客服"
PAGE_B = "订单详情\n车次 G967\n二等座 ¥553\n改签\n退票"
NODES_A = '@e1 Text "查看订单" (500,300)'
NODES_B = '@e1 Text "改签" (500,300)'


def phone(node_id="phone-1", cmds=("phone.task", "phone.task.status", "phone.task.cancel")):
    return {"node_id": node_id, "platform": "android", "online": True, "commands": [{"name": c} for c in cmds]}


def limit(steps: int):
    """手机这一段走满 steps 步、报「到了步数上限」：Core 认这个信号才接着做（_continue_goal 的两种认法之一）。"""
    return {"ok": True, "result": {"ok": True, "outcome": "failed", "engine": "mika", "steps": steps,
                                   "message": f"到了步数上限 {steps} 步，还没做完"}}


def done(steps: int):
    return {"ok": True, "result": {"ok": True, "outcome": "done", "engine": "mika", "steps": steps, "answer": "办好了"}}


class FakeNodes:
    """按顺序回放每段的回包，并把每次 phone.task 的参数留下来（段数与每段的 max_steps 都在 segments 里看）。"""

    def __init__(self, nodes, results):
        self.nodes, self.results, self.calls = nodes, list(results), []

    def list(self):
        return self.nodes

    def online(self, node_id):
        return any(n["node_id"] == node_id and n.get("online") for n in self.nodes)

    async def invoke(self, node_id, command, params, **kw):
        self.calls.append((node_id, command, dict(params)))
        if command == "phone.task.cancel":
            return {"ok": True, "result": {"cancelled": True}}
        return self.results.pop(0) if self.results else done(1)

    @property
    def segments(self):
        return [c[2] for c in self.calls if c[1] == "phone.task"]


class Conn:
    def __init__(self, node_ids):
        self.node_ids = set(node_ids)
        self.who = {}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)  # 派出去照旧等到有结果（评测同步口径）
    monkeypatch.delenv(phone_use.SEGMENT_ENV, raising=False)
    monkeypatch.delenv(phone_use.INHERIT_ENV, raising=False)
    monkeypatch.delenv(phone_vision.DEDUPE_ENV, raising=False)


@pytest.fixture
def on(app, monkeypatch):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()

    async def avail(app):
        return {"available": True, "reason": "", "models": ["m-vl"], "model": "m-vl"}

    monkeypatch.setattr(phone_vision, "status", avail)

    async def not_pay_page(app, run):
        return {"kind": "other", "charges_now": False, "primary_action": None}

    monkeypatch.setattr(phone_risk, "_page_for", not_pay_page)  # 读屏说不是付款页：这一步不打付款读页的模型
    return app


def use(app):
    t = app.tools.get("phone.use")
    assert t is not None
    return t.handler


def ctx(sid="main"):
    return ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)


async def _run(on, monkeypatch, results, args, sid="main"):
    fake = FakeNodes([phone()], results)
    monkeypatch.setattr(on, "nodes", fake)
    out = await use(on)(on, ctx(sid), {"action": "run", "goal": "在 12306 买一张到杭州的票", **args})
    run = next(r for r in phone_use.RUNS.values() if r.session_id == sid)
    return fake, run, out


# ---------- ① 段上限与调用方预算对齐 ----------
async def test_caller_budget_three_is_kept_and_one_segment_is_the_end(on, monkeypatch):
    """调用方 max_steps=3（只读核实那种）→ 单段就 3 步：段上限 6 不许把它抬上去，预算用尽也不再开第二段。"""
    fake, run, out = await _run(on, monkeypatch, [limit(3)], {"max_steps": 3})
    assert [p["max_steps"] for p in fake.segments] == [3]
    assert run.segments == 1 and run.continued == 0
    assert out["steps_budget"] == {"total": 3, "used": 3, "remaining_steps": 0, "segments": 1,
                                  "segment_steps": 6, "inherited": True, "exhausted": True}
    assert out["remaining_steps"] == 0 and "步数预算用完了" in out["message"]


async def test_caller_twenty_with_hard_max_twelve_is_twelve_plus_eight(on, monkeypatch):
    """调用方 max_steps=20 + 段上限 12 → 单段 ≤12（12 + 8），总量不超 20。"""
    monkeypatch.setenv(phone_use.SEGMENT_ENV, "12")
    fake, run, out = await _run(on, monkeypatch, [limit(12), limit(8)], {"max_steps": 20})
    assert [p["max_steps"] for p in fake.segments] == [12, 8]
    assert run.steps_used == 20
    assert out["steps_budget"]["total"] == 20 and out["steps_budget"]["used"] == 20
    assert out["steps_budget"]["remaining_steps"] == 0 and out["steps_budget"]["segments"] == 2


async def test_no_caller_budget_leaves_the_phone_default_alone(on, monkeypatch):
    """调用方没给 max_steps：一个键都不加、不按总量记账（那是手机自己的默认 40 / 30，一段跑得完）。"""
    fake, run, out = await _run(on, monkeypatch, [done(4)], {})
    assert "max_steps" not in fake.segments[0]
    assert "steps_budget" not in out and "remaining_steps" not in out and run.segments == 0


async def test_proactive_check_budget_is_one_shot_and_not_split(on, monkeypatch):
    """主动核实会话（context.phone_budget：一次最多 8 步、只许派 1 件）例外——8 步原样派，不按段上限 6 切成 6 + 2：
    核实会话的 runs 只允许派 1 次，切出来的第二段永远走不到，白丢 2 步预算。"""
    sid = on.session_store.new_session("task", title="主动核实：看订单", context={"phone_budget": {"steps": 8, "runs": 1}})
    fake, run, out = await _run(on, monkeypatch, [done(8)], {"max_steps": 40}, sid=sid)
    assert [p["max_steps"] for p in fake.segments] == [8] and out["outcome"] == "done"
    assert "steps_budget" not in out and run.one_shot is True


# ---------- ② 续跑继承已走步数 ----------
async def test_continuation_inherits_steps_and_remaining_only_descends(on, monkeypatch):
    """预算 20 + 段上限 6 → 6 / 6 / 6 / 2 四段；每段的 remaining_steps 一路降（14 → 8 → 2），不是每段从 6 重新算。"""
    fake, run, out = await _run(on, monkeypatch, [limit(6), limit(6), limit(6), limit(2)], {"max_steps": 20})
    assert [p["max_steps"] for p in fake.segments] == [6, 6, 6, 2]
    rem = [r["remaining_steps"] for r in run.progress if "remaining_steps" in r]
    assert rem == [14, 8, 2] and rem == sorted(rem, reverse=True)
    assert run.steps_used == 20 and out["steps_budget"]["used"] == 20 and out["steps_budget"]["remaining_steps"] == 0
    assert [r["segment"] for r in run.progress if "remaining_steps" in r] == [1, 2, 3]


async def test_budget_exhausted_finishes_with_a_clear_outcome_and_does_not_dispatch_again(on, monkeypatch):
    """预算 12 用尽：第三段不再派（手机那边还愿意接着做也没用），结局照手机报的失败 + 一句「不再接着做」。"""
    fake, run, out = await _run(on, monkeypatch, [limit(6), limit(6), limit(6)], {"max_steps": 12})
    assert [p["max_steps"] for p in fake.segments] == [6, 6] and len(fake.segments) == 2
    assert out["outcome"] == "failed" and out["steps_budget"]["exhausted"] is True
    assert "不再接着做" in out["next"] and "步数预算用完了" in out["message"]
    assert run.steps_used == 12 and out["steps_budget"]["remaining_steps"] == 0


async def test_switches_off_restore_the_old_shape(on, monkeypatch):
    """两个开关关掉（段上限 3 + 不继承）→ 回到旧口径：一段 3 步、每段重新开账，段数由 auto_continue 说了算，且不记步数账。"""
    monkeypatch.setenv(phone_use.SEGMENT_ENV, "3")
    monkeypatch.setenv(phone_use.INHERIT_ENV, "0")
    fake, run, out = await _run(on, monkeypatch, [limit(3), limit(3), limit(3)], {"max_steps": 12})
    assert [p["max_steps"] for p in fake.segments] == [3, 3]  # 每段 3 步；auto_continue=1 → 两段
    assert run.continued == 1 and run.segments == 0
    assert "steps_budget" not in out and "remaining_steps" not in out


async def test_segment_cap_can_be_numbered_as_a_policy(monkeypatch):
    """键名与默认值：segment_steps=6 / segment_inherit=1 读的是 policies/runs.toml [phone]，env 优先。"""
    assert phone_use.SEGMENT_ENV == "PAM_PHONE_SEGMENT_STEPS" and phone_use.INHERIT_ENV == "PAM_PHONE_SEGMENT_INHERIT"
    monkeypatch.delenv(phone_use.SEGMENT_ENV, raising=False)
    assert phone_use.segment_steps() == 6 and phone_use.inherit_steps() is True
    monkeypatch.setenv(phone_use.SEGMENT_ENV, "3")
    monkeypatch.setenv(phone_use.INHERIT_ENV, "0")
    assert phone_use.segment_steps() == 3 and phone_use.inherit_steps() is False
    assert phone_use.REFERENCE_SEGMENT_STEPS == 3  # 「回到 9M 口径」就是 segment_steps = 3 + segment_inherit = 0


# ---------- ③ 与截图去重叠加的端到端算账 ----------
class VisionPhone(FakeNodes):
    """假手机：真的按 Core 派给它的 max_steps 走截图模式（phone.vision.step），并且自己另有一层每段上限（同评测假手机
    eval/pipeline/phone_signal_sim.py 的 policy.max_steps=3）：段数由 Core 决定，步数还要过手机自己这一关。"""

    def __init__(self, nodes, plan, on, cap=3):
        super().__init__(nodes, [])
        self.plan, self.on, self.cap, self.i = plan, on, cap, 0

    async def invoke(self, node_id, command, params, **kw):
        self.calls.append((node_id, command, dict(params)))
        if command == "phone.task.cancel":
            return {"ok": True, "result": {"cancelled": True}}
        budget = min(int(params.get("max_steps") or self.cap), self.cap)
        took = 0
        while took < budget and self.i < len(self.plan):
            screen, page_text, nodes = self.plan[self.i]
            self.i += 1
            took += 1
            await _step(self.on, params["run_token"], step=took, screen=screen, page_text=page_text, nodes=nodes)
        hit = self.i < len(self.plan)
        return {"ok": True, "result": {"ok": True, "outcome": "failed" if hit else "done", "engine": "s1", "steps": took,
                                       "answer": "" if hit else "看完了",
                                       "message": f"到了步数上限 {took} 步，还没做完" if hit else ""}}


def _plan():
    """V2-A01 的形状：16 步、2 屏（前 8 步在 orders 屏，后 8 步在 detail 屏）。"""
    return [(SCREEN_A, PAGE_A, NODES_A)] * 8 + [(SCREEN_B, PAGE_B, NODES_B)] * 8


async def _step(on, tok, *, step, screen, page_text, nodes):
    return await Rpc(on, background=lambda c: None).call("phone.vision.step", {
        "run_token": tok, "step": step, "max_steps": 6, "image_b64": IMG, "image_w": 720, "image_h": 1600,
        "screen_w": 1080, "screen_h": 2400, "package": "com.MobileTicket", "screen_id": screen,
        "nodes": nodes, "page_text": page_text, "history": [], "goal": "看 12306 订单", "constraints": []}, Conn({"phone-1"}))


def _count_images(fake_llm, start: int = 0) -> int:
    """真的把截图送进模型几步（只数操作器自己的调用；start = 只看这一遍的调用，两遍对照时各算各的）。"""
    n = 0
    for c in fake_llm.calls[start:]:
        if not str((c["messages"][0] or {}).get("content") or "").startswith(OPERATOR):
            continue
        msg = c["messages"][-1]
        if isinstance(msg.get("content"), list):
            n += sum(1 for part in msg["content"] if isinstance(part, dict) and part.get("type") == "image_url")
    return n


async def test_six_segment_shape_under_dedupe_drops_segments_and_steps_not_images(on, fake_llm, monkeypatch):
    """同一份 16 步 / 2 屏的假手机数据跑两遍（段上限与继承开 / 关）：
    · 旧口径（段上限 0 = 不设、不继承、auto_continue 抬到 5）→ 6 段、16 步；
    · 新口径（段上限 6、继承开）→ 3 段、9 步（手机自己每段还封 3 步）；
    · 端到端断言：段数与步数都降，vision_steps（送进模型的张数）**单调不增**——图已经被同屏去重压到「几屏几张」，
      段数再降不会让它涨；省下的是每段重开（重截屏 + 重进上下文）的次数。
    """
    fake_llm.responder = lambda messages, role, tools: TAP if str((messages[0] or {}).get("content") or "").startswith(OPERATOR) else "好的。"
    marks: dict[str, dict] = {}

    async def shape(name, policy, args):
        monkeypatch.setattr(phone_use, "_policy", lambda key, default: policy.get(key, default))
        plan = _plan()
        start = len(fake_llm.calls)
        fake = VisionPhone([phone()], plan, on)
        monkeypatch.setattr(on, "nodes", fake)
        out = await use(on)(on, ctx(name), {"action": "run", "goal": "看 12306 订单", **args})
        run = next(r for r in phone_use.RUNS.values() if r.session_id == name)
        marks[name] = {"segments": len(fake.segments), "steps": fake.i,
                       "images": run.vsent, "vision_calls": _count_images(fake_llm, start),
                       "max_steps": [p.get("max_steps") for p in fake.segments], "out": out.get("outcome"),
                       "budget": out.get("steps_budget"), "continued": run.continued, "seen": fake.i}
        return marks[name]

    old = await shape("old", {"auto_continue": 5, "segment_steps": 0, "segment_inherit": 0, "verify_steps": 12, "page_bounce_max": 5}, {"max_steps": 16})
    new = await shape("new", {"auto_continue": 1, "segment_steps": 6, "segment_inherit": 1, "verify_steps": 12, "page_bounce_max": 5}, {"max_steps": 16})

    assert old["segments"] == 6 and old["seen"] == 16          # 旧口径：6 段走完 16 步（每段手机自己封 3）
    assert new["segments"] == 3 and new["seen"] == 9           # 新口径：ceil(16/6)=3 段，每段 3 步
    assert new["segments"] < old["segments"] and new["seen"] < old["seen"]
    assert old["max_steps"] == [16] * 6                        # 旧口径：每段都拿调用方的满预算（不继承 = 每段重来一遍）
    assert new["max_steps"] == [6, 6, 6]                       # 新口径：每段 min(段上限 6, 剩余预算)，手机只走 3 → 剩余还够，段数由 ceil(16/6)=3 收住
    assert new["budget"]["used"] == 9 and new["budget"]["remaining_steps"] == 7 and new["continued"] == 2
    assert new["images"] <= old["images"] == 2                 # 去重后：几屏几张（2 屏），段数降了也不会涨
    assert new["images"] == new["vision_calls"] == 2 and old["images"] == old["vision_calls"] == 2


# ---------- ④ 步数账在构造这件任务时就按策略开出来（Run.steps_budget 没有 None 隐式默认） ----------
def mk_run(**kw) -> phone_use.Run:
    """一件刚建起来、一段都还没派的手机任务：步数账该在构造时就有，不靠回包时才现猜。"""
    base = {"token": "t_b", "run_id": "prun_b", "node_id": "phone-1", "goal": "查一下车次",
            "ctx": ctx(), "message_id": None, "params": {}}
    return phone_use.Run(**{**base, **kw})


def test_budget_is_opened_at_construction_from_the_policy(monkeypatch):
    """步数账在这件任务建起来的时候就按策略算出（steps_budget_for）：total = 调用方 max_steps，段上限 = phone.segment_steps，
    剩余 = total、已走 = 0、段数 = 0。构造期没有 Run 可问，就直接拿派段那一步的同一套口径算——不是另写一份估算。"""
    monkeypatch.setenv(phone_use.SEGMENT_ENV, "12")
    run = mk_run(params={"max_steps": 20})
    assert run.steps_budget == {"total": 20, "used": 0, "remaining_steps": 20, "segments": 0,
                                "segment_steps": 12, "inherited": True, "exhausted": False}
    assert run.steps_budget["segment_steps"] == phone_use.segment_steps()  # 段上限来自策略，不是写死的数
    assert phone_use.steps_plan(run)["total"] == run.steps_budget["total"] == 20  # 开账的值就是派段那一步算的那个 total
    assert phone_use.steps_budget_for({"max_steps": 20})["segment_steps"] == 12  # 同一个入口：构造期与这里算出的一样
    monkeypatch.setenv(phone_use.SEGMENT_ENV, "3")
    assert mk_run(params={"max_steps": 20}).steps_budget["segment_steps"] == 3


def test_budget_stays_unopened_exactly_where_the_policy_says_so(monkeypatch):
    """不记账的三种口径由策略判、构造时就说清：调用方没给 max_steps（那是手机自己的默认 40 / 30）、主动核实那一段
    （one_shot：一段即全部，不切段不记账）、关掉继承（每段重新开账的老口径）。未开账 = None 是算出来的结论。"""
    assert mk_run(params={}).steps_budget is None
    assert mk_run(params={"max_steps": 40}, one_shot=True).steps_budget is None
    monkeypatch.setenv(phone_use.INHERIT_ENV, "0")
    assert mk_run(params={"max_steps": 12}).steps_budget is None
