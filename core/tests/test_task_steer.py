# 给在途任务说话共用一套（task_steer.py，M46）：手机 / 浏览器任务在途时，用户的话照常交主模型，主模型看在途任务清单，
# 要转给任务就调现成工具（phone.use reply / stop、browser browse 带 task_id / browser stop），话不是给任务的就当普通聊天；不再有单独的小模型分拣。
#   - 转成功：触发这一轮的用户消息记 meta.steer = {target:{kind,id}, as, state}，任务取走时变 delivered，发 chat.steer.updated；
#   - 任务被停：没交出去的话作废（cancelled），之后不会被当成下一件开出来；
#   - 清单里最近发起的排最前、标默认对象。
# 跑：uv run pytest tests/test_task_steer.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

from pam.base.respath import pkg_file
import asyncio
import json
import time

import pytest

from pam.model import llm_kinds as lk
from pam.phone import phone_card, phone_use
from pam.jobs import task_steer
from pam.chat import user_input
from pam.browser import tools as btools
from pam.browser.lease import BrowserTask
from pam.browser.manager import BrowserManager, Entry, get_manager
from pam.entry.rpc import Rpc
from pam.base.tool_api import ToolContext


class Job:
    def done(self):
        return False


@pytest.fixture
def on(app, monkeypatch):
    app.modules.set("phone", True)
    phone_use.RUNS.clear()
    phone_card._STEERED.clear()
    task_steer._LEDGER.clear()

    async def no_phone(*a, **k):  # 假任务没有真手机：停任务时不发命令
        return None

    monkeypatch.setattr(phone_use, "phone_paired", lambda app: True)  # 手机已配对：phone.use 才对主模型可用
    monkeypatch.setattr(phone_use, "_cancel_on_phone", no_phone)
    monkeypatch.setattr(phone_use, "_reap", no_phone)
    monkeypatch.setattr(app.bus, "emit_ephemeral", lambda t, p: None)
    app.emitted = []
    real = app.bus.emit

    def emit(t, p=None, *a, **k):
        if t == "chat.steer.updated":
            app.emitted.append(p)
        return real(t, p, *a, **k)

    monkeypatch.setattr(app.bus, "emit", emit)
    return app


def states(app, mid: str) -> list[str]:
    return [p["steer"]["state"] for p in app.emitted if p["message_id"] == mid]


def mk(sid: str, started_ago: float = 0.0) -> phone_use.Run:
    run = phone_use.Run(token="t1", run_id="prun_steer", node_id="phone-1", goal="打开淘宝，查最近一单抽纸的订单详情", ctx=ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
                        message_id="msg_1", card=("msg_1", "call_1"), app="淘宝", params={})
    run.job = Job()
    run.started = time.time() - started_ago
    run.progress.append({"step": 3, "text": "点 @e4 「我的订单」", "line": "进了我的订单"})
    phone_use.RUNS["t1"] = run
    return run


def mk_browser(app, sid: str, tid: str = "browser-task:b1", running: bool = True) -> Entry:
    task = BrowserTask(task_id=tid, session_id=sid, title="查西湖边酒店", status="running")
    e = Entry(task=task, parent_session_id=sid)
    if running:
        e.run = asyncio.get_running_loop().create_future()
    get_manager(app).entries[tid] = e
    return e


def user_ctx(app, sid: str, text: str) -> tuple[ToolContext, str]:
    """用户本人这一轮：来源字段是 user，input_id 是他这条消息。"""
    mid = app.session_store.add_message(sid, "user", text, meta={"origin": "chat"})
    ctx = ToolContext(session_id=sid, audience="chat", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    ctx.turn["input_source"] = {"origin": "user", "via": "typed"}
    ctx.turn["input_id"] = mid
    return ctx, mid


def steer_of(app, mid: str) -> dict | None:
    return json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))["meta"] or "{}").get("steer")


def tool(name: str, **args) -> dict:
    return {"text": "", "tool_calls": [(name, args)]}


def script(fake_llm, first: dict | str):
    """主模型脚本：第一步 first（工具调用或直接回复），之后回「好的」。记下第一步看到的整段消息。"""
    seen: list = []

    def responder(messages, role, tools):
        if role != "chat":
            return "好的"
        seen.append(json.dumps(messages, ensure_ascii=False))
        return first if len(seen) == 1 else "好的"

    fake_llm.responder = responder
    return seen


async def talk(app, sid: str, text: str) -> dict:
    return await user_input.run(app, sid, text, via=user_input.TYPED)


async def test_phone_reply_by_main_model_marks_queued_then_delivered(on, fake_llm):
    sid = on.session_store.new_session("side", title="查订单")
    run = mk(sid)
    seen = script(fake_llm, tool("phone.use", action="reply", run_id="prun_steer", text="点商品名进详情，别点查看物流"))
    res = await talk(on, sid, "点商品名进详情，别点查看物流")
    assert "手机任务 prun_steer" in seen[0] and "没指明对象时的默认对象" in seen[0]  # 主模型这一轮的上下文里有在途任务清单
    assert all(c.get("kind") != "phone.steer" for c in fake_llm.calls) and "phone.steer" not in lk.BUILTIN  # 没有分拣模型的调用
    dump = json.dumps([(m["role"], m["content"][:200], m.get("tool_calls")) for m in on.session_store.history(sid)], ensure_ascii=False, default=str)
    assert run.inbox.steers == ["点商品名进详情，别点查看物流"], dump
    assert steer_of(on, res["message_id"]) == {"target": {"kind": "phone", "id": "prun_steer"}, "as": "steer", "state": "queued"}
    assert phone_card.steered(run)[-1]["state"] == "queued"
    assert "点商品名进详情，别点查看物流（最新）" in phone_use.steer_block(run)  # 操作器下一次调模型就带着，同时取走
    assert steer_of(on, res["message_id"])["state"] == "delivered" and states(on, res["message_id"]) == ["queued", "delivered"]
    assert phone_card.steered(run)[-1]["state"] == "delivered"
    step = phone_card._steps(run, on)[-1]
    assert step["kind"] == "steer" and step["state"] == "delivered" and step["text"] == "点商品名进详情，别点查看物流"  # 文字是用户说的，不是 Core 写死的「已送进任务」
    view = phone_use._view(run, on)
    assert view["steered_from_chat"] == ["点商品名进详情，别点查看物流（已送进任务）"]


async def test_answering_the_asked_question_is_delivered_at_once(on, fake_llm):
    from pam.phone.phone_center import Pending

    sid = on.session_store.new_session("side", title="查订单")
    run = mk(sid)
    run.inbox.pending = Pending("ask", "ask_1", question="要取消哪个订单？", options=["第一个", "第二个"], future=asyncio.get_running_loop().create_future())
    seen = script(fake_llm, tool("phone.use", action="reply", run_id="prun_steer", text="第二个"))
    res = await talk(on, sid, "取消第二个")
    assert "问题编号 ask_1" in seen[0] and "要取消哪个订单？" in seen[0] and "第一个 / 第二个" in seen[0]  # 清单带着问题编号和选项
    assert run.inbox.said == ["第二个"] and steer_of(on, res["message_id"])["state"] == "delivered"  # 有人在等：直接交给它


async def test_browser_browse_goes_into_steer_queue_then_delivered(on):
    sid = on.session_store.new_session("side", title="查酒店")
    e = mk_browser(on, sid)
    ctx, mid = user_ctx(on, sid, "再看一下含早餐的")
    out = await btools._browse(on, ctx, {"task_id": e.task.task_id, "task": "再看一下含早餐的"})
    assert out["queued"] == 1 and out["steer"]["state"] == "queued"
    assert steer_of(on, mid) == {"target": {"kind": "browser", "id": "browser-task:b1"}, "as": "steer", "state": "queued"}
    e.task.on_delivered(["再看一下含早餐的"])  # 浏览器 agent 取走这一句
    assert steer_of(on, mid)["state"] == "delivered" and states(on, mid) == ["queued", "delivered"]


async def test_two_tasks_latest_started_is_first_and_default(on):
    sid = on.session_store.new_session("side", title="并行")
    mk(sid, started_ago=100)
    e = mk_browser(on, sid)
    ts = task_steer.targets(on, sid)
    assert [(t.kind, t.id) for t in ts] == [("browser", e.task.task_id), ("phone", "prun_steer")]
    lines = task_steer.context_text(on, sid).splitlines()
    assert "浏览器任务" in lines[0] and "默认对象" in lines[0] and "默认对象" not in lines[1] and "手机任务" in lines[1]
    assert task_steer.context_text(on, on.session_store.new_session("side", title="别的")) == ""  # 没有在途任务：块不拼


async def test_model_not_calling_task_tools_leaves_task_alone(on, fake_llm):
    sid = on.session_store.new_session("side", title="查订单")
    run = mk(sid)
    seen = script(fake_llm, "明天杭州多云。")
    res = await talk(on, sid, "明天杭州天气怎么样")
    assert "手机任务 prun_steer" in seen[0]
    assert run.inbox.steers == [] and run.inbox.said == [] and not phone_card.steered(run)
    assert steer_of(on, res["message_id"]) is None and res["status"] == "done"
    assert all(c.get("kind") != "phone.steer" for c in fake_llm.calls)


async def test_phone_stop_by_model_cancels_unsent_steers(on, fake_llm):
    sid = on.session_store.new_session("side", title="查订单")
    run = mk(sid)
    ctx1, m1 = user_ctx(on, sid, "再加一句")
    out = await phone_use._use(on, ctx1, {"action": "reply", "run_id": "prun_steer", "text": "再加一句"})
    assert out["receipt"] == "accepted" and steer_of(on, m1)["state"] == "queued"
    ctx2, m2 = user_ctx(on, sid, "停下")
    out = await phone_use._use(on, ctx2, {"action": "stop", "run_id": "prun_steer"})
    assert out["cancelled"] is True and run.stopped_by == "model"
    assert steer_of(on, m1)["state"] == "cancelled" and phone_card.steered(run)[0]["state"] == "cancelled"
    assert steer_of(on, m2) == {"target": {"kind": "phone", "id": "prun_steer"}, "as": "stop", "state": "delivered"}
    assert run.inbox.steers == [] and not task_steer._LEDGER
    assert phone_use._view(run, on).get("steered_from_chat") is None  # 作废的话不再说成「已送进任务」


async def test_ended_phone_task_after_steer_leaves_text_for_next(on):
    sid = on.session_store.new_session("side", title="查订单")
    run = mk(sid)
    ctx, mid = user_ctx(on, sid, "顺便")
    await phone_use._use(on, ctx, {"action": "reply", "run_id": "prun_steer", "text": "顺便"})
    task_steer.cancel_pending(on, "phone", run.run_id, task_steer.NEXT_TURN)  # 收尾时没交出去的话留给下一件
    assert steer_of(on, mid)["state"] == "queued_for_next_turn"


async def test_browser_stop_by_model(on):
    sid = on.session_store.new_session("side", title="查酒店")
    e = mk_browser(on, sid)
    ctx1, m1 = user_ctx(on, sid, "再看一下含早餐的")
    await btools._browse(on, ctx1, {"task_id": e.task.task_id, "task": "再看一下含早餐的"})
    assert steer_of(on, m1)["state"] == "queued" and len(e.task.steer_queue) == 1
    ctx2, m2 = user_ctx(on, sid, "别查了")
    out = await btools._stop(on, ctx2, {"task_id": e.task.task_id})
    assert out["cancelled"] is True and out["stopped_by"] == "model" and out["stopped"] == [e.task.task_id]
    assert e.task.stopped_by == "model" and e.task.status == "stopped" and e.task.steer_queue == []
    assert steer_of(on, m1)["state"] == "cancelled" and steer_of(on, m2)["as"] == "stop"
    again = await btools._stop(on, ctx2, {"task_id": e.task.task_id})
    assert again["cancelled"] is False  # 已结束：不用再停
    other = on.session_store.new_session("side", title="别的会话")
    e2 = mk_browser(on, other, "browser-task:b2")
    ctx3, _ = user_ctx(on, sid, "停掉另一个")
    assert (await btools._stop(on, ctx3, {"task_id": "browser-task:b2"}))["code"] == "not_yours" and e2.task.status == "running"


async def test_not_user_driven_turn_does_not_mark(on):
    """交回 / 定时这类不是用户本人触发的回合：话照样能转，但没有「用户的那句话」可记。"""
    sid = on.session_store.new_session("side", title="查订单")
    mk(sid)
    mid = on.session_store.add_message(sid, "user", "隐藏", meta={"hidden": True})
    ctx = ToolContext(session_id=sid, audience="delivery", origin="handoff", turn_id=NO_TURN, allow=ALLOW_ALL)
    ctx.turn["input_id"] = mid
    await phone_use._use(on, ctx, {"action": "reply", "run_id": "prun_steer", "text": "接着做"})
    assert steer_of(on, mid) is None and not task_steer._LEDGER


async def test_input_text_makes_no_message_and_no_model_call(on, fake_llm, monkeypatch):
    sid = on.session_store.new_session("side", title="查酒店")
    e = mk_browser(on, sid)
    got = []

    async def fake_input(self, tid, text, takeover_id=None):
        got.append(text)
        return {"ok": True}

    monkeypatch.setattr(BrowserManager, "input_text", fake_input)
    n_msgs = len(on.session_store.history(sid, limit=100))
    r = Rpc(on, background=lambda c: None)
    await r.call("browser_task.input_text", {"browser_task_id": e.task.task_id, "text": "你好"})
    assert got == ["你好"] and len(on.session_store.history(sid, limit=100)) == n_msgs and fake_llm.calls == []
    assert e.task.steer_queue == []


def test_documented_kind_count_matches_registry():
    import pathlib
    import re

    root = pathlib.Path(pkg_file("llm_kinds")).parent
    doc = (root.parents[2] / "docs/design/llm-kinds.md").read_text()
    count = re.search(r"<!-- kinds: (\d+) -->", doc)
    assert count is not None
    assert int(count.group(1)) == len(lk.BUILTIN)


# ---------- 审查 M46-M49-M56：送达状态机不能卡在 queued ----------
async def test_browser_run_finishing_with_a_steer_still_queued_cancels_it(on):
    """F5：浏览器 agent 最后一步的模型调用期间到的插话没人取（收尾后 steer_refusal 也不再收）：原来记号永远停在 queued，队列里的指令也留着。"""
    sid = on.session_store.new_session("side", title="查酒店")
    e = mk_browser(on, sid)
    ctx, mid = user_ctx(on, sid, "再看一下含早餐的")
    await btools._browse(on, ctx, {"task_id": e.task.task_id, "task": "再看一下含早餐的"})
    assert steer_of(on, mid)["state"] == "queued" and len(e.task.steer_queue) == 1
    get_manager(on)._finish(e, None, {"status": "completed", "summary": "查好了"}, "succeeded")  # 这一次跑完，指令还没被取走
    assert steer_of(on, mid)["state"] == "cancelled" and states(on, mid) == ["queued", "cancelled"]
    assert e.task.steer_queue == [] and not task_steer._LEDGER


async def test_restart_settles_task_steers_that_nobody_can_take_any_more(on):
    """F6：Core 重启后账本和任务收件箱都没了：上个进程里 queued 的插话记 cancelled；回合插入（kind=turn）和已送达的不动。"""
    sid = on.session_store.new_session("side", title="查订单")

    def row(kind, state):
        return on.session_store.add_message(sid, "user", "话", meta={"origin": "chat", "steer": {"target": {"kind": kind, "id": "x1"}, "as": "steer", "state": state}})
    ph, br, tn, done = row("phone", "queued"), row("browser", "queued"), row("turn", "queued"), row("phone", "delivered")
    task_steer._LEDGER.clear()
    assert task_steer.settle_orphans(on) == 2
    assert [steer_of(on, m)["state"] for m in (ph, br, tn, done)] == ["cancelled", "cancelled", "queued", "delivered"]
    assert states(on, ph) == ["cancelled"]
