# 手机操作每步提速与实时进展（phone-speed，2026-11-11）：
#   - phone.use 有自己的工具超时，一直等到手机任务有结果才回（不再 165 s 回一次 running 让主模型轮询）；
#   - phone.task.progress 把「第几步 · 哪个 App · 刚做了什么」推到发起这次调用的工具卡（delta.tool_progress，只发在线的端）；
#   - llm.proxy 回分段计时（core_ms / model_ms / ttft_ms / 输入输出 token），手机据此把每步的往返拆成线路和模型。
# 跑：uv run pytest tests/test_phone_speed.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio

import pytest

from pam.phone import llm_proxy, phone_tasks, phone_use
from pam.store.events import DELTA_TOOL_PROGRESS
from pam.entry.rpc import Rpc
from pam.base.tool_api import ToolContext


class Conn:
    def __init__(self, node_ids):
        self.node_ids = set(node_ids)
        self.who = {}


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def phone(node_id="phone-1"):
    return {"node_id": node_id, "platform": "android", "online": True, "commands": [{"name": c} for c in ("phone.task", "phone.task.status", "phone.task.cancel")]}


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


@pytest.mark.parametrize("text,app_name,want", [
    ("点 @e11 「外卖」", "美团", "第 3 步 · 美团 · 点了「外卖」"),
    ("点 (625,975) 「订单」", "美团", "第 3 步 · 美团 · 点了「订单」"),
    ("点 @e4", None, "第 3 步 · 点了一下"),
    ("滚动 down @e11", "拼多多", "第 3 步 · 拼多多 · 往下翻"),
    ("等 2000 ms", "美团", "第 3 步 · 美团 · 等页面加载"),
    ("打开 App 「美团」", None, "第 3 步 · 打开「美团」"),
    ("输入 @e2 「景田 18.9L」 回车", "美团", "第 3 步 · 美团 · 输入「景田 18.9L」"),
    ("截图模式：返回", "淘宝", "第 3 步 · 淘宝 · 返回上一页"),
    ("滑动 (500,800)→(500,200)", None, "第 3 步 · 滑动屏幕"),
])
def test_doing_text_is_readable(text, app_name, want):
    assert phone_use.doing_text(3, text, app_name) == want


def test_doing_text_with_page():
    assert phone_use.doing_text(3, "点 @e9 「再来一单」", "美团", page="订单页") == "第 3 步 · 美团 · 订单页 · 点了「再来一单」"
    assert phone_use.doing_text(4, "点「待收货」", "拼多多", page="个人中心") == "第 4 步 · 拼多多 · 个人中心 · 点了「待收货」"
    assert phone_use.doing_text(1, "返回", "美团", page="美团") == "第 1 步 · 美团 · 返回上一页"  # 页面名和 App 名一样不重复
    assert phone_use.doing_text(1, "返回", "美团", page="") == "第 1 步 · 美团 · 返回上一页"


def test_doing_text_english():
    assert phone_use.doing_text(2, "点 @e1 「Orders」", "Meituan", "en") == "Step 2 · Meituan · tapped “Orders”"


def test_phone_use_waits_for_the_task_not_the_global_tool_timeout(on):
    t = on.tools.get("phone.use")
    assert t.timeout_s == phone_use.TASK_WAIT_S and t.timeout_s > on.cfg.tool_timeout_s
    assert phone_use._wait_s(on) > 30 * 60
    assert "不用轮询" in t.description


async def test_progress_is_pushed_to_the_waiting_tool_card_and_run_returns_on_result(on, monkeypatch):
    gate = asyncio.Event()
    calls = []

    class Nodes:
        def list(self):
            return [phone()]

        def online(self, node_id):
            return True

        async def invoke(self, node_id, command, params, **kw):
            calls.append((command, params))
            if command == "phone.task":
                await gate.wait()
                return {"ok": True, "result": {"ok": True, "outcome": "done", "answer": "待收货 2 单", "engine": "mika", "steps": 3}}
            return {"ok": True, "result": {}}

    monkeypatch.setattr(on, "nodes", Nodes())
    seen = []
    monkeypatch.setattr(on.bus, "emit_ephemeral", lambda t, p: seen.append((t, p)))
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    ctx.turn.update({"message_id": "msg_1", "tool_call_id": "call_1"})
    turn = asyncio.create_task(on.tools.get("phone.use").handler(on, ctx, {"action": "run", "goal": "看美团待收货"}))
    for _ in range(200):
        if calls:
            break
        await asyncio.sleep(0.01)
    tok = calls[0][1]["run_token"]
    await rpc(on).call("phone.task.progress", {"run_token": tok, "step": 1, "text": "打开 App 「美团」", "app": "美团"}, Conn({"phone-1"}))
    await rpc(on).call("phone.task.progress", {"run_token": tok, "step": 2, "text": "点 @e9 「我的」", "app": "美团", "page": "首页"}, Conn({"phone-1"}))
    steps = [p for t, p in seen if t == DELTA_TOOL_PROGRESS and p.get("doing")]  # 没有 doing 的是开工时推的任务卡（phone-card）
    assert [p["doing"] for p in steps] == ["第 1 步 · 美团 · 打开「美团」", "第 2 步 · 美团 · 首页 · 点了「我的」"]
    last = {k: v for k, v in seen[-1][1].items() if k != "phone"}
    assert last == {"session_id": "main", "message_id": "msg_1", "tool_call_id": "call_1", "name": "phone.use", "doing": "第 2 步 · 美团 · 首页 · 点了「我的」", "step": 2}
    await asyncio.sleep(0.05)
    assert not turn.done()  # 没有结果就一直等，不回 running
    gate.set()
    out = await asyncio.wait_for(turn, 2)
    assert out["status"] == "finished" and out["answer"] == "待收货 2 单"


async def test_old_phone_progress_without_app_still_shows(on, monkeypatch):
    run = phone_use.Run(token="t1", run_id="prun_x", node_id="phone-1", goal="g", ctx=ToolContext(session_id="side_1", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, card=("m", "c"), params={})
    llm_proxy.GRANTS["t1"] = llm_proxy.Grant("phone-1", "side_1", "phone.task", expires=9e12)

    class Job:
        def done(self):
            return False

    run.job = Job()
    phone_use.RUNS["t1"] = run
    phone_tasks.record(on, "prun_x", "phone-1", "side_1", "chat", "g", None)
    seen = []
    monkeypatch.setattr(on.bus, "emit_ephemeral", lambda t, p: seen.append(p))
    await rpc(on).call("phone.task.progress", {"run_token": "t1", "step": 4, "text": "返回"}, Conn({"phone-1"}))
    assert seen[0]["doing"] == "第 4 步 · 返回上一页" and seen[0]["session_id"] == "side_1"
    assert run.progress[-1]["doing"] == "第 4 步 · 返回上一页"


async def test_proxy_returns_timing(on, fake_llm):
    fake_llm.push('{"action":"tap","ref":"@e3"}')
    tok = llm_proxy.grant("phone-1", "main", "phone.task")
    out = await rpc(on).call("llm.proxy", {"run_token": tok, "system": "s", "messages": [{"role": "user", "content": "屏幕"}]}, Conn({"phone-1"}))
    t = out["timing"]
    assert {"core_ms", "model_ms", "ttft_ms"} <= set(t) and t["in_tok"] == 10 and t["out_tok"] == 5
    assert t["core_ms"] >= t["model_ms"] >= t["ttft_ms"] >= 0


def test_timing_of_reads_cached_tokens():
    t = llm_proxy.timing_of(0.0, 0.0, 0.5, 0.1, {"prompt_tokens": 6000, "completion_tokens": 40, "prompt_tokens_details": {"cached_tokens": 5800}})
    assert t["model_ms"] == 500 and t["ttft_ms"] == 100 and t["cached_tok"] == 5800
    assert "queue_ms" not in t


def test_timing_of_reports_gate_queue():
    t = llm_proxy.timing_of(0.0, 1.0, 31.5, 31.0, None, admitted=30.0)
    assert t["queue_ms"] == 29000 and t["ttft_ms"] == 30000


async def test_proxy_queue_ms_is_first_gate_admission():
    """llm.proxy 用 ON_START 记第一次排到名额的时刻：排队时不叫，轮到才叫。"""
    from test_model_gate import Fake, prov, settle

    from pam.model import model_gate as mg

    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    hold = asyncio.create_task(g.run(p, f.call("hold"), prio=mg.DELEGATED))
    await settle()
    admitted: list[float] = []

    async def phone_step():
        with mg.start_hook(lambda: admitted or admitted.append(asyncio.get_running_loop().time())):
            return await g.run(p, f.call("phone"), prio=mg.DELEGATED)

    step = asyncio.create_task(phone_step())
    await settle()
    assert admitted == []
    f.release("hold")
    await settle()
    assert len(admitted) == 1
    f.release("phone")
    await asyncio.gather(hold, step)
