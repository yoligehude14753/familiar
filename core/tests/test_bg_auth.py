# 后台没授权不出卡（T-043 / T-044，docs/design/background-auth.md）：发起方表、没人在场的回合不出卡停在差一步、
# 长期授权照常放行、用户建的定时任务照常出卡、子任务继承、手机后台任务停在付款 / 发送按钮前、等批的后台任务也给用户让路。
# 跑：uv run pytest tests/test_bg_auth.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio

from _switches import mail_send_on  # noqa: F401  message.use 发邮件归「发邮件」模块（默认关）
import time

import pytest

from conftest import bg_tasks, tool_call
from pam.model import model_gate
from pam.jobs import origins
from pam.phone import phone_center, phone_pay
from pam.tasking import sentinel
from pam.base.tool_api import ToolContext
from _switches import mail_ok  # noqa: F401  失败的发送现在是工具失败，这里要一次成功的发送


def send(recipient="bob@example.com", body="你好"):
    return tool_call("message.use", action="send", to=recipient, subject="hi", body=body)


async def wait_pending(app, n=1, timeout=5):
    for _ in range(int(timeout / 0.05)):
        rows = app.sentinel.list("pending")
        if len(rows) >= n:
            return rows
        await asyncio.sleep(0.05)
    raise AssertionError("no pending approval")


def job(app, job_id, created_by):
    now = time.time()
    with app.db.write() as c:
        c.execute("INSERT INTO tasks(job_id, title, schedule_key, created_by, created_at, updated_at) VALUES(?,?,?,?,?,?)",
                  (job_id, "早报", "cron:0 8 * * *", created_by, now, now))


# ---------- 发起方表 ----------
def test_one_table_feeds_tiers_and_phone_background():
    assert model_gate.turn_priority("chat") == model_gate.USER
    assert model_gate.turn_priority("todo") == model_gate.DELEGATED
    assert model_gate.turn_priority("schedule") == model_gate.SCHEDULED
    assert model_gate.turn_priority("proactive_work") == model_gate.IDLE
    assert model_gate.turn_priority("没见过的来源") == model_gate.SCHEDULED
    from pam.phone import phone_tasks

    assert phone_tasks.background("schedule") and phone_tasks.background("proactive_work")
    assert not phone_tasks.background("chat") and not phone_tasks.background("feed") and not phone_tasks.background("handoff")


def test_unattended_rule(app):
    job(app, "j-user", "user")
    job(app, "j-familiar", "assistant")
    U = lambda **kw: origins.unattended(ToolContext(session_id="main", **{'origin': Origin.CHAT, 'turn_id': NO_TURN, 'allow': ALLOW_ALL, **kw}), app.db)  # noqa: E731
    assert not U(origin="chat") and not U(origin="handoff") and not U(origin="idea")
    assert U(origin="proactive") and U(origin="proactive_work") and U(origin="hook")
    assert U(origin="schedule") and U(origin="schedule", job_id="j-familiar")  # 目标推进没有 job_id、Familiar 自建的跟进
    assert not U(origin="schedule", job_id="j-user")  # 用户自己建的定时任务照常出卡（DEC-10）
    assert not U(origin="subagent")
    tok = origins.UNATTENDED.set(True)
    try:
        assert U(origin="subagent") and U(origin="workflow")  # 子任务、管线步骤跟着发起它的那一轮
    finally:
        origins.UNATTENDED.reset(tok)


# ---------- 审批闸：没人在场不出卡 ----------
async def test_unattended_turn_holds_without_card(app, fake_llm):
    fake_llm.push(send(), "备好了，等你点头。")
    r = await asyncio.wait_for(app.agent.run_turn("给 bob 发早报", session_id="main", origin="proactive"), 10)
    call = r["tool_calls"][0]
    assert call["status"] != "ok" and call["approval"]["decision"] == sentinel.HELD
    assert app.sentinel.list("pending") == [] and app.db.one("SELECT COUNT(*) AS n FROM approvals WHERE audit=0")["n"] == 0
    assert app.db.one("SELECT COUNT(*) AS n FROM outbox")["n"] == 0
    assert app.db.one("SELECT status FROM approvals WHERE audit=1 AND decision=?", (sentinel.HELD,))["status"] == "denied"  # 留了审批历史


async def test_long_term_grant_still_allows_unattended(app, fake_llm, mail_ok):
    fake_llm.push(send(), "已发送。")
    t = asyncio.create_task(app.agent.run_turn("给 bob 发消息", session_id="main"))
    rows = await wait_pending(app)
    app.sentinel.decide(rows[0]["approval_id"], "allow_always", scope_kind="recipient")
    await asyncio.wait_for(t, 5)
    fake_llm.push(send(body="早报"), "发了。")
    r = await asyncio.wait_for(app.agent.run_turn("给 bob 发早报", session_id="main", origin="proactive"), 10)
    assert r["tool_calls"][0]["approval"]["decision"] == "grant_allow" and r["tool_calls"][0]["status"] == "ok"


async def test_user_built_schedule_still_asks(app, fake_llm):
    job(app, "j-user", "user")
    fake_llm.push(send(), "等你批。")
    t = asyncio.create_task(app.agent.run_turn("早报", session_id="main", origin="schedule", job_id="j-user"))
    rows = await wait_pending(app)
    assert rows[0]["status"] == "pending"
    app.sentinel.decide(rows[0]["approval_id"], "deny")
    await asyncio.wait_for(t, 5)


# ---------- 手机：后台任务停在按钮前，等批的也让路 ----------
class T:
    def __init__(self, run_id, session_id, background, app=None, phase=phone_center.QUEUED):
        self.run_id, self._sid, self._bg, self.app, self.phase = run_id, session_id, background, app, phase
        self.queued_at, self.yielded, self.waiting = 0.0, False, None
        self.inbox = phone_center.Inbox()

    @property
    def session_id(self):
        return self._sid

    @property
    def background(self):
        return self._bg


@pytest.mark.parametrize("same_app", [True, False])
def test_waiting_background_task_yields_to_user_task(same_app):
    c = phone_center.Center("phone-1", lambda: phone_center.Limit(1, None, False, True))
    bg = T("bg", "s-bg", True, app="淘宝")
    assert c.try_start(bg).kind == "started"
    bg.phase, bg.waiting = phone_center.WAITING_USER, {"label": "立即支付"}  # 停在等批
    mine = T("me", "s-me", False, app="淘宝" if same_app else "微信")
    st = c.try_start(mine)
    assert st.kind == "started" and st.pause == [bg]
    bg.phase, bg.yielded = phone_center.PAUSED, True
    mine.phase = phone_center.ENDED
    c.ended(mine)
    out = c.next_ready()
    assert out and out[0][0] is bg and out[0][1].kind == "resumed"
    assert bg.phase == phone_center.WAITING_USER  # 续上后照旧等批，不当成在跑


async def test_while_yielded_holds_answer_until_resumed():
    from pam.phone import phone_use

    class R:
        yielded, stopping = True, False
        inbox = phone_center.Inbox()

    r = R()
    w = asyncio.create_task(phone_use._while_yielded(r, poll_s=0.01))
    await asyncio.sleep(0.05)
    assert not w.done()
    r.yielded = False
    await asyncio.wait_for(w, 1)


async def test_background_phone_task_stops_before_pay_button(app, monkeypatch):
    from pam.phone import llm_proxy, phone_use
    from pam.entry.rpc import Rpc

    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    gate = asyncio.Event()

    class Conn:
        def __init__(self):
            self.node_ids, self.who = {"phone-1"}, {"node_id": "phone-1", "platform": "android"}  # 手机自己的连接：认证主体就是 phone-1

    class Nodes:
        calls: list = []

        def list(self):
            return [{"node_id": "phone-1", "platform": "android", "online": True,
                     "commands": [{"name": c} for c in ("phone.task", "phone.task.status", "phone.task.cancel")]}]

        def online(self, node_id):
            return True

        async def invoke(self, node_id, command, params, **kw):
            self.calls.append((command, params))
            if command == "phone.task":
                await gate.wait()
                return {"ok": False, "error": {"code": "stopped", "message": "停了"}}
            return {"ok": True, "result": {"cancelled": True}}

    nodes = Nodes()
    monkeypatch.setattr(app, "nodes", nodes)
    monkeypatch.setattr(phone_use, "_wait_s", lambda a: 0.01)
    async def read(app_, run_, detail=None):  # 金额只来自读页模型（规矩《付款确认》§11：正则只作校验）；这里替它读到一页 ¥20 的收银台
        return {"kind": "pay", "shop": None, "items": [], "total_minor": 2000, "quantity": None, "address": None, "recipient": None,
                "pay_button": "立即支付", "charges_now": True, "read_by": "model", "unsure": []}
    monkeypatch.setattr(phone_pay, "read_page", read)
    monkeypatch.setattr(phone_pay, "ITEMS_RETRY_MAX", 0)  # 本用例测的是后台任务到付款键就停；商品区空白先等 2 秒的新逻辑另有用例
    h = app.tools.get("phone.use").handler
    await h(app, ToolContext(session_id="main", origin="proactive_work", turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "买一双鞋"})
    for _ in range(200):  # run 先回「已派出」，phone.task 在后台 job 里发
        if nodes.calls:
            break
        await asyncio.sleep(0.01)
    tok = nodes.calls[0][1]["run_token"]
    out = await Rpc(app, background=lambda c: None).call(
        "phone.task.approve", {"run_token": tok, "risk": "money", "label": "立即支付", "app": "淘宝", "detail": "实付款 ¥20"}, Conn())
    assert out["allowed"] is False and out["decision"] == "hold" and out["stop"] is True and out["approval_id"] is None
    assert app.sentinel.list("pending") == []
    for _ in range(100):
        if nodes.calls[-1][0] == "phone.task.cancel":
            break
        await asyncio.sleep(0.01)
    assert nodes.calls[-1][0] == "phone.task.cancel"  # 手机让出来
    gate.set()
    await asyncio.gather(*(r.job for r in phone_use.RUNS.values() if r.job is not None))
    await asyncio.gather(*bg_tasks("phone_use."))
