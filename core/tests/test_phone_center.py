# 手机任务的排队、并行、插话 / 回答、交给用户、重启接回（产品 11-11 §2.2–§2.3，docs/design/phone-tasks.md §2–§5；
# 调度照搬 Mika 任务中心，见 core/src/pam/phone/phone_center.py）。假手机节点：phone.task 按目标跑一段脚本，脚本里像真手机一样回调 Core。
# 跑：uv run pytest tests/test_phone_center.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio

import json

import pytest

from pam.phone import llm_proxy, phone_center, phone_tasks, phone_use
from pam.entry.rpc import Rpc
from pam.base.tool_api import ToolContext
from conftest import bg_tasks

NEW = ("phone.task", "phone.task.status", "phone.task.cancel", "phone.task.ask", "phone.task.pause", "phone.task.resume", "phone.task.attach")
OLD = ("phone.task", "phone.task.status", "phone.task.cancel")


class Conn:
    def __init__(self, node_ids):
        self.node_ids = set(node_ids)
        self.who = {}


class Phone:
    """假手机。scripts[关键字] = async (ph, params) -> phone.task 的回包；目标里含关键字的任务按它跑。
    parallel：phone.task.status 报的并行能力；running：在跑的 run_id -> 做到哪；paused：收到 pause 的；attach_results：Core 重启后接回时交的结果。"""

    def __init__(self, rpc, scripts, cmds=NEW, parallel=None):
        self.rpc, self.scripts = rpc, scripts
        self.nodes = [{"node_id": "phone-1", "platform": "android", "online": True, "commands": [{"name": c} for c in cmds]}]
        self.calls, self.running, self.paused = [], {}, set()
        self.parallel = parallel if parallel is not None else {"sdk": 35, "low_ram": False, "user_max": 2, "exclusive": False, "pausable": True}
        self.attach_results: dict[str, dict] = {}
        self.cancelled: dict[str, asyncio.Event] = {}

    def list(self):
        return self.nodes

    def online(self, node_id):
        return True

    async def call(self, method, params):
        return await self.rpc.call(method, params, Conn({"phone-1"}))

    async def invoke(self, node_id, command, params, **kw):
        self.calls.append((command, dict(params)))
        rid = params.get("run_id")
        if command == "phone.task.status":
            return {"ok": True, "result": {"running": bool(self.running), "parallel": self.parallel,
                                           "runs": [{"run_id": r, "step": s, "last": "点 @e4"} for r, s in self.running.items()]}}
        if command == "phone.task.cancel":
            was_running = rid in self.running
            self.running.pop(rid, None)
            self.cancelled.setdefault(rid, asyncio.Event()).set()
            return {"ok": True, "result": {"cancelled": was_running, "stopped": True}}
        if command == "phone.task.pause":
            self.paused.add(rid)
            return {"ok": True, "result": {"paused": True}}
        if command == "phone.task.resume":
            self.paused.discard(rid)
            return {"ok": True, "result": {"resumed": True}}
        if command == "phone.task.attach":
            while rid not in self.attach_results:
                await asyncio.sleep(0.01)
            return {"ok": True, "result": self.attach_results[rid]}
        if command == "phone.task":
            script = next(f for k, f in self.scripts.items() if k in params["goal"])
            self.running[rid] = 1
            try:
                return await script(self, params)
            finally:
                self.running.pop(rid, None)
        return {"ok": False, "error": {"code": "invalid", "message": command}}

    def sent(self, command):
        return [p for c, p in self.calls if c == command]


def done(answer="好了", steps=3):
    return {"ok": True, "result": {"ok": True, "outcome": "done", "answer": answer, "engine": "mika", "steps": steps}}


async def until_cancelled(ph, params):
    await ph.cancelled.setdefault(params["run_id"], asyncio.Event()).wait()
    return {"ok": True, "result": {"ok": False, "outcome": "stopped", "message": "已按要求停下", "engine": "mika", "steps": 1}}


@pytest.fixture(autouse=True)
def _waits_for_result(monkeypatch):
    """这些用例测操作器本身：派出去照旧等到有结果。看得见的对话派出去这一轮就结束（R3-01）另见 test_phone_tasks 的 detached 用例。"""
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)


@pytest.fixture
def on(app, monkeypatch):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    phone_use.CENTERS.clear()
    phone_use.CAPS.clear()
    phone_use._SEEN_NODES.clear()
    phone_use.CAP_WAIT.clear()  # 「命令表里还没有 phone.task」的宽限从第一次发现算起：用例之间不能互相带
    phone_use.CAP_ALARM.clear()
    monkeypatch.setattr(phone_use, "_APP", app)
    app.sentinel.poll_s = 0.02
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 2)
    app.told = []
    monkeypatch.setattr(app.agent.recovery, "handoff_ready", lambda sid: app.told.append(sid))
    return app


def use(app):
    return app.tools.get("phone.use").handler


def user_rows(app, sid="main"):
    return [{"content": r["content"], "meta": json.loads(r["meta"] or "{}")} for r in app.db.all(
        "SELECT content, meta FROM messages WHERE session_id=? AND role='user' ORDER BY created_at, rowid", (sid,))]


async def click(on, fake_llm, monkeypatch, pid, index, sid="main", tool_args=None, fail=False):
    """用户点手机任务卡上的一项：和打字同一条路——起一轮主模型（假模型脚本：第一步调 phone.use reply，之后回「好的」），由它把这一下转给任务。
    tool_args：模型自己另填的参数（工具以点击记录为准，不信它）。fail=True：主模型那一轮抛错。"""
    monkeypatch.setattr(phone_use, "phone_paired", lambda app: True)
    if not on.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,)):
        with on.db.write() as c:
            c.execute("INSERT INTO sessions(session_id,kind,title,created_at,updated_at,seen_at) VALUES(?,?,?,?,?,?)", (sid, "side", "旁聊", 1, 1, 1))
    steps = []

    def responder(messages, role, tools):
        if role != "chat":
            return "好的"
        steps.append(1)
        if fail:
            raise RuntimeError("模型挂了")
        return {"text": "", "tool_calls": [("phone.use", {"action": "reply", "text": "模型自己写的", **(tool_args or {})})]} if len(steps) == 1 else "好的"

    fake_llm.responder = responder
    r = Rpc(on, background=asyncio.ensure_future)
    out = await r.call("chat.option.select", {"presentation_id": pid, "index": index, "session_id": sid}, None)
    for _ in range(600):
        if not on.agent.busy(sid) and not on.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE session_id=? AND status IN ('queued','running')", (sid,)):
            break
        await asyncio.sleep(0.02)
    return out, steps


def rpc(app):
    return Rpc(app, background=lambda c: None)


async def until(pred, n=400):
    for _ in range(n):
        if pred():
            return True
        await asyncio.sleep(0.01)
    return False


async def drain():
    for _ in range(3):
        await asyncio.gather(*(r.job for r in phone_use.RUNS.values() if r.job is not None), return_exceptions=True)
        await asyncio.gather(*bg_tasks("phone_use."), return_exceptions=True)
        await asyncio.sleep(0.01)


# ---------- 排队 ----------
async def test_run_queues_instead_of_busy_and_starts_when_the_first_ends(on, monkeypatch):
    """手机一次一件（旧版手机）：另一个对话再发一件不回 busy，回「排队中：第几个、前面是什么」+ 三按钮卡；前一件做完自动开始、结果自动交回。"""
    gate = asyncio.Event()

    async def first(ph, params):
        await gate.wait()
        return done("待收货 2 单")

    async def second(ph, params):
        return done("票还有")

    ph = Phone(rpc(on), {"拼多多": first, "12306": second}, cmds=OLD)
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    a = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "看拼多多待收货", "app_hint": "拼多多"})
    assert a["kind"] == "working"
    b = await use(on)(on, ToolContext(session_id="ses_side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "12306 查明天的票", "app_hint": "12306"})
    assert b["status"] == "queued" and b["kind_label"] == "排队中" and b["position"] == 1
    assert b["busy_with"]["run_id"] == a["run_id"] and "主聊天" in b["note"] and "一次只做一件" in b["note"]
    card = on.presentations.get(phone_use._by_id(b["run_id"]).choice)
    assert [o["text"] for o in card["data"]["options"]] == ["排队等", "不做了"]  # 旧版手机不能让路：没有「先做这件」
    assert len(ph.sent("phone.task")) == 1
    gate.set()
    assert await until(lambda: len(ph.sent("phone.task")) == 2)
    await drain()
    assert phone_use._by_id(b["run_id"]).result["answer"] == "票还有"
    assert "ses_side" in on.told  # 没人等着的结果交回发起的对话
    item = phone_use.HANDOFF.undelivered("ses_side")[0]
    assert "票还有" in phone_use.HANDOFF.handoff_text(item) and "做完了" in phone_use.HANDOFF.handoff_text(item)


async def test_three_buttons_jump_pauses_the_other_and_it_resumes_after(on, fake_llm, monkeypatch):
    """「先做这件」：挡着的那件让路（phone.task.pause，页面留着），这件马上开始；这件做完那件 phone.task.resume 接着做。"""
    gate, jumped = asyncio.Event(), asyncio.Event()

    async def first(ph, params):
        await gate.wait()
        return done("买好了")

    async def second(ph, params):
        jumped.set()
        return done("物流到了")

    ph = Phone(rpc(on), {"美团": first, "淘宝": second}, parallel={"sdk": 30, "pausable": True})  # 安卓 14 以下：一次一件但能让路
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    a = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团买一桶水", "app_hint": "美团"})
    b = await use(on)(on, ToolContext(session_id="ses_side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "淘宝看物流", "app_hint": "淘宝"})
    run_b = phone_use._by_id(b["run_id"])
    card = on.presentations.get(run_b.choice)
    assert [o["text"] for o in card["data"]["options"]] == ["先做这件", "排队等", "不做了"]
    out, steps = await click(on, fake_llm, monkeypatch, card["presentation_id"], 1, "ses_side")
    assert steps and "phone" not in out  # 点卡也过主模型：起了一轮，没有直送任务的回执
    assert on.presentations.get(card["presentation_id"])["state"]["selectedText"] == "先做这件"  # 动作送进任务之后才标已选
    assert await until(jumped.is_set)
    assert await until(lambda: [p["run_id"] for p in ph.sent("phone.task.pause")] == [a["run_id"]])
    assert await until(lambda: ph.sent("phone.task.resume") == [{"run_id": a["run_id"]}])  # 这件做完，那件接着做
    assert ph.paused == set() and phone_use._by_id(a["run_id"]).phase == phone_center.RUNNING
    gate.set()
    await drain()
    assert phone_use._by_id(a["run_id"]).result["answer"] == "买好了"


async def test_wechat_task_takes_the_whole_phone_and_gets_no_jump_button(on, monkeypatch):
    """T-065：微信只能在主屏上做：能并行的手机上也排在别的后面、独占整台手机（它在做时别的也排队），不给「先做这件」，不暂停别的那件。"""
    gate, wx, wx_gate = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def slow(ph, params):
        await gate.wait()
        return done()

    async def chat(ph, params):
        wx.set()
        await wx_gate.wait()
        return done("发好了")

    ph = Phone(rpc(on), {"美团": slow, "微信": chat, "淘宝": slow})
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    a = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团买水", "app_hint": "美团"})
    b = await use(on)(on, ToolContext(session_id="ses_side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "微信给妈妈发一句到家了", "app_hint": "微信"})
    assert b["status"] == "queued" and phone_use._by_id(b["run_id"]).main_only
    card = on.presentations.get(phone_use._by_id(b["run_id"]).choice)
    assert [o["text"] for o in card["data"]["options"]] == ["排队等", "不做了"]  # 主屏上没法让那件暂停：没有「先做这件」
    assert ph.sent("phone.task.pause") == []
    pay = phone_use.main_only_app(phone_center.detect(ph.parallel), None)
    assert pay is False  # 没给 app_hint = 不知道要用哪个 App：不去目标文字里猜（「用微信支付付款」不算要用微信 App），不占主屏
    assert phone_use.main_only_app(phone_center.detect(ph.parallel), "微信") is True  # 给了 app_hint 才按它判断占不占主屏
    gate.set()
    assert await until(wx.is_set)
    c = await use(on)(on, ToolContext(session_id="ses_other", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "淘宝看物流", "app_hint": "淘宝"})
    assert c["status"] == "queued"  # 微信在主屏上做着：别的也等它做完
    wx_gate.set()
    await drain()
    await drain()


async def test_phone_busy_requeues_and_refreshes_parallel_instead_of_failing(on, monkeypatch):
    """T-065：Core 以为能并行、手机却回忙（第二块后台屏建不出来）：这件重新排队、当场重问并行能力、改按主屏独占，前一件做完自动开始，不记没做成。"""
    gate, tries = asyncio.Event(), []

    async def first(ph, params):
        await gate.wait()
        return done("买好了")

    async def second(ph, params):
        tries.append(params["run_id"])
        if len(tries) == 1:
            ph.parallel = {**ph.parallel, "second_display_failed": True}
            return {"ok": False, "error": {"code": "busy", "message": "手机上另一件任务在做，第二块后台屏没建出来，这件要等它做完"}}
        return done("物流到了")

    ph = Phone(rpc(on), {"美团": first, "淘宝": second})
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    monkeypatch.setattr(phone_use, "CAPS_TTL_S", 0.0)
    await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团买水", "app_hint": "美团"})
    b = await use(on)(on, ToolContext(session_id="ses_side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "淘宝看物流", "app_hint": "淘宝"})
    rb = phone_use._by_id(b["run_id"])
    assert await until(lambda: len(tries) == 1 and rb.phase == phone_center.QUEUED)
    assert rb.result is None and rb.main_only and phone_tasks.lookup(on, b["run_id"])["status"] == "queued"
    assert phone_use._limit(on, "phone-1").main_only  # 重问到了：第二块屏建不出来
    gate.set()
    assert await until(lambda: rb.result is not None, 500)
    assert rb.result["answer"] == "物流到了" and len(tries) == 2
    await drain()


async def test_drop_button_cancels_the_queued_one(on, fake_llm, monkeypatch):
    ph = Phone(rpc(on), {"美团": until_cancelled, "淘宝": until_cancelled}, cmds=OLD)
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    a = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团买水"})
    b = await use(on)(on, ToolContext(session_id="ses_side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "淘宝看物流"})
    pid = phone_use._by_id(b["run_id"]).choice
    await click(on, fake_llm, monkeypatch, pid, 2, "ses_side")
    rb = phone_use._by_id(b["run_id"])
    assert await until(lambda: rb.result is not None)
    assert rb.result["outcome"] == "stopped" and phone_tasks.lookup(on, b["run_id"])["status"] == "cancelled"
    assert phone_use.HANDOFF.undelivered("ses_side") == []  # 用户自己点的不做了：不再起一轮去说
    await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "stop", "run_id": a["run_id"]})
    await drain()
    assert len(ph.sent("phone.task")) == 1  # 前一件停了它也没开始


async def test_background_task_yields_to_the_user_without_asking(on, monkeypatch):
    """后台来源（定时任务、巡视、主动产出）在跑时用户交办一件：后台那件让路（暂停），用户这件马上开始，不弹三按钮。"""
    gate, mine = asyncio.Event(), asyncio.Event()

    async def patrol(ph, params):
        await gate.wait()
        return done("巡视完")

    async def user(ph, params):
        mine.set()
        return done("查到了")

    ph = Phone(rpc(on), {"巡视": patrol, "物流": user}, parallel={"sdk": 33, "pausable": True})
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    bg = await use(on)(on, ToolContext(session_id="ses_job", origin="schedule", turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "巡视拼多多订单"})
    me = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "看淘宝物流"})
    assert me["kind"] in ("working", "done") and phone_use._by_id(me["run_id"]).choice is None
    assert await until(mine.is_set)
    assert await until(lambda: [p["run_id"] for p in ph.sent("phone.task.pause")] == [bg["run_id"]])
    assert await until(lambda: {"run_id": bg["run_id"]} in ph.sent("phone.task.resume"))
    gate.set()
    await drain()

    # 反过来：用户的在跑，后台来的一件安静排队，不出卡
    gate2 = asyncio.Event()

    async def slow(ph, params):
        await gate2.wait()
        return done()

    ph.scripts = {"买水": slow, "巡视": patrol}
    a = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团买水"})
    q = await use(on)(on, ToolContext(session_id="ses_job", origin="schedule", turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "巡视订单"})
    assert q["status"] == "queued" and phone_use._by_id(q["run_id"]).choice is None
    assert a["run_id"] not in ph.paused
    gate2.set()
    await drain()


async def test_same_conversation_queues_behind_and_points_to_reply(on, monkeypatch):
    gate = asyncio.Event()

    async def slow(ph, params):
        await gate.wait()
        return done()

    ph = Phone(rpc(on), {"美团": slow, "京东": slow})
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    a = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团买水"})
    b = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "京东买纸"})
    assert b["status"] == "queued" and "phone.use reply" in b["note"] and a["run_id"] in b["note"]
    assert phone_use._by_id(b["run_id"]).choice is None  # 同对话的不出三按钮
    gate.set()
    await drain()
    assert len(ph.sent("phone.task")) == 2


# ---------- 并行 ----------
async def test_two_conversations_run_in_parallel_on_android_14_but_same_app_queues(on, monkeypatch):
    both = asyncio.Event()
    started = []

    async def task(ph, params):
        started.append(params["run_id"])
        if len(started) >= 2:
            both.set()
        await both.wait()
        return done(params["goal"][:4])

    ph = Phone(rpc(on), {"美团": task, "淘宝": task})
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    a = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团买水", "app_hint": "美团"})
    b = await use(on)(on, ToolContext(session_id="ses_side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "淘宝看物流", "app_hint": "淘宝"})
    assert b["status"] != "queued"
    assert await until(both.is_set) and len(started) == 2  # 两块后台屏同时在做
    await drain()

    gate = asyncio.Event()

    async def slow(ph, params):
        await gate.wait()
        return done()

    ph.scripts = {"美团": slow}
    await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团买水", "app_hint": "美团"})
    c = await use(on)(on, ToolContext(session_id="ses_side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团看订单", "app_hint": "美团"})
    assert c["status"] == "queued"  # 同一个 App 只能在一块屏上
    gate.set()
    await drain()


def test_app_key_compares_packages_and_reads_the_app_from_the_goal():
    """N-D05-03：「一个 App 一件」按包名比——美团 / 美团外卖 / 包名 / 带 App 尾巴的算同一个；没给 App 从 goal 认；认不得的按名字比。"""
    k = phone_use.app_key
    assert k("美团") == k("美团外卖") == k("com.sankuai.meituan") == k("美团 App") == "com.sankuai.meituan"
    assert k("淘宝") != k("美团")
    assert k(None, "去美团外卖买一桶景田") == "com.sankuai.meituan"
    assert k(None, "帮我看看今天天气") is None
    assert k("某个小众App") == k("某个小众 app") == "某个小众"
    c = phone_center.Center("phone-1", lambda: phone_center.Limit(max=2))

    class T:
        def __init__(self, app_key=None, app=None):
            self.app_key, self.app, self.phase, self.session_id, self.yielded = app_key, app, phone_center.RUNNING, "s", False

    a = T(app_key=k("美团"))
    c.tasks.append(a)
    assert c.app_holder(T(app_key=k("美团外卖"))) is a
    assert c.app_holder(T(app_key=k("淘宝"))) is None
    assert c.app_holder(T()) is None  # 认不出 App 的不按 App 排队


async def test_status_line_with_step_zero_keeps_the_step_number(on, monkeypatch):
    """T-030：手机推的状态句（「你在用手机，Familiar 先让开」）step=0，记在上一步的号上，不把做到第几步清零。"""
    seen = asyncio.Event()

    async def task(ph, params):
        await ph.call("phone.task.progress", {"run_token": params["run_token"], "step": 3, "text": "点了「外卖」", "app": "美团"})
        await ph.call("phone.task.progress", {"run_token": params["run_token"], "step": 0, "text": "你在用手机，Familiar 先让开，你停手后接着做"})
        seen.set()
        await ph.cancelled.setdefault(params["run_id"], asyncio.Event()).wait()
        return done()

    monkeypatch.setattr(on, "nodes", Phone(rpc(on), {"美团": task}))
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    r = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团买水", "app_hint": "美团"})
    assert await until(seen.is_set)
    run = phone_use._by_id(r["run_id"])
    assert run.progress[-1]["step"] == 3 and "让开" in run.progress[-1]["text"]
    assert phone_tasks.lookup(on, r["run_id"])["step"] == 3
    await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "stop", "run_id": r["run_id"]})
    await drain()


def test_main_screen_only_phone_waits_instead_of_pausing_the_background_task():
    """第二块后台屏建不出来 / 没有后台屏：用户交办的新任务等后台那件做完，不暂停它（主屏上让不出来，N-D05-02）；能建屏时照旧让后台让路。"""
    class T:
        def __init__(self, sid, bg=False, phase=phone_center.RUNNING):
            self.session_id, self.background, self.phase, self.app, self.app_key, self.yielded, self.queued_at = sid, bg, phase, None, None, False, 0.0

    for caps, verdict in (({"sdk": 35, "pausable": True, "user_max": 1}, "ok"),
                          ({"sdk": 35, "pausable": True, "user_max": 2, "second_display_failed": True}, "wait"),
                          ({"sdk": 35, "pausable": True, "exclusive": True}, "wait")):
        lim = phone_center.detect(caps)
        c = phone_center.Center("phone-1", lambda lim=lim: lim)
        patrol = T("ses_bg", bg=True)
        c.tasks.append(patrol)
        v, blocker, pause, _ = c._blocker(T("main", phase=phone_center.QUEUED))
        assert v == verdict and (pause == [patrol] if v == "ok" else (blocker is patrol and pause == [])), caps


async def test_same_app_by_another_name_queues(on, monkeypatch):
    gate = asyncio.Event()

    async def slow(ph, params):
        await gate.wait()
        return done()

    monkeypatch.setattr(on, "nodes", Phone(rpc(on), {"美团": slow, "淘宝": slow}))
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团买水", "app_hint": "美团"})
    c = await use(on)(on, ToolContext(session_id="ses_side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "在美团外卖看订单到哪了"})
    assert c["status"] == "queued"  # 没写 app_hint、写的是美团外卖：也认成美团那一个 App
    d = await use(on)(on, ToolContext(session_id="ses_other", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "淘宝看物流"})
    assert d["status"] != "queued"  # 别的 App 照样并行
    gate.set()
    await drain()


# ---------- 要你选 / reply / 交给用户 ----------
async def test_ask_with_options_goes_back_to_the_task_through_the_main_model(on, fake_llm, monkeypatch):
    """操作器问用户带 2–5 个选项：工具回「要你选」+ 选项，聊天里出成按钮；点一下过主模型（和打字同一条路），由它把答案送回手机那一页接着做。"""
    answers = []

    async def task(ph, params):
        r = await ph.call("phone.task.ask", {"run_token": params["run_token"], "kind": "ask", "question": "示例站没有，选哪家？",
                                             "options": ["苏州桥站", "蓟门桥站", "不买了"], "ask_key": "a1"})
        answers.append(r)
        return done(f"选了{r['text']}，已加购")

    ph = Phone(rpc(on), {"美团": task})
    monkeypatch.setattr(on, "nodes", ph)
    out = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团买水"})
    assert out["kind"] == "choose" and out["kind_label"] == "要你选" and out["options"] == ["苏州桥站", "蓟门桥站", "不买了"]
    run = phone_use._by_id(out["run_id"])
    pid, ask_id = run.inbox.pending.card, run.inbox.pending.ask_id
    sel, steps = await click(on, fake_llm, monkeypatch, pid, 2, "main")
    assert steps and sel["text"] == "蓟门桥站"
    await drain()
    assert answers == [{"text": "蓟门桥站"}]
    [msg] = [m for m in user_rows(on) if m["meta"].get("input", {}).get("via") == "click"]
    assert msg["content"] == "蓟门桥站" and msg["meta"]["input"]["ref"]["phone"] == {"run_id": out["run_id"], "kind": "ask", "ask_id": ask_id}
    assert msg["meta"]["input"]["ref"]["action"] == "answer" and msg["meta"]["input"]["ref"]["card"] == pid
    assert run.result["answer"] == "选了蓟门桥站，已加购"
    assert "main" in on.told  # 点完之后的结果自动交回


async def test_reply_continues_on_the_same_page_after_done(on, monkeypatch):
    """做完后页面留着：reply 把下一句交给同一件任务，手机在原来那一页接着做（同一个 phone.task，不重新开始）。"""
    got = []

    async def task(ph, params):
        tok = params["run_token"]
        first = await ph.call("phone.task.ask", {"run_token": tok, "kind": "done", "answer": "停在确认订单页，合计 ¥18", "ask_key": "d1"})
        got.append(first)
        second = await ph.call("phone.task.ask", {"run_token": tok, "kind": "done", "answer": "备注已填", "ask_key": "d2"})
        got.append(second)
        return done("备注已填")

    ph = Phone(rpc(on), {"美团": task})
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "PARK_S", 0.3)
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    out = await use(on)(on, ctx, {"action": "run", "goal": "在美团看一下确认订单页上这桶水的合计，看完就停下"})
    assert out["kind"] == "done" and out["status"] == "done_waiting" and "合计" in out["answer"] and "reply" in out["note"]
    nxt = await use(on)(on, ctx, {"action": "reply", "text": "备注写：放门口"})
    assert got[0] == {"text": "备注写：放门口", "source": "reply"}
    assert nxt["kind"] == "done" and nxt["answer"] == "备注已填" and nxt["receipt"] == "accepted"
    await drain()
    assert len(ph.sent("phone.task")) == 1 and got[1] == {"close": True}
    assert phone_use.HANDOFF.undelivered("main") == []  # 闲置收尾时不再交一遍「做完了」


async def test_reply_while_running_is_a_steer_in_the_next_model_call(on, monkeypatch, fake_llm):
    seen = []

    async def task(ph, params):
        await until(lambda: phone_use._by_id(params["run_id"]).inbox.steers)
        fake_llm.push('{"action":"done","answer":"改好了"}')
        await ph.call("llm.proxy", {"run_token": params["run_token"], "system": "你是手机操作器", "messages": [{"role": "user", "content": "屏幕"}]})
        seen.append(fake_llm.calls[-1]["messages"][0]["content"])
        return done("改好了")

    ph = Phone(rpc(on), {"美团": task})
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    out = await use(on)(on, ctx, {"action": "run", "goal": "美团买一桶水"})
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 2)
    r = await use(on)(on, ctx, {"action": "reply", "run_id": out["run_id"], "text": "改成两桶"})
    assert r["receipt"] == "accepted"
    await drain()
    assert "用户在这件任务中途说的话" in seen[0] and "改成两桶" in seen[0]


async def test_reply_from_another_conversation_is_refused(on, monkeypatch):
    ph = Phone(rpc(on), {"美团": until_cancelled})
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    a = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团买水"})
    r = await use(on)(on, ToolContext(session_id="ses_side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "reply", "run_id": a["run_id"], "text": "别买了"})
    assert r["code"] == "not_yours" and phone_use._by_id(a["run_id"]).inbox.steers == []
    await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "stop"})
    await drain()


async def test_hand_to_user_waits_for_ok_and_comes_back(on, monkeypatch):
    backs = []

    async def task(ph, params):
        r = await ph.call("phone.task.ask", {"run_token": params["run_token"], "kind": "handover", "question": "要输短信验证码",
                                             "foreground": True, "moved_checked": True, "locked": False, "ask_key": "h1"})
        backs.append(r)
        return done("登录好了，订单 3 单")

    ph = Phone(rpc(on), {"京东": task})
    monkeypatch.setattr(on, "nodes", ph)
    out = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "京东看订单"})
    assert out["kind"] == "hands_on" and out["foreground"] is True and "好了" in out["note"]
    run = phone_use._by_id(out["run_id"])
    tok = run.token
    assert (await ph.call("phone.task.handback", {"run_token": tok}))["receipt"] == "accepted"  # 用户在手机通知上点了「好了」
    await drain()
    assert backs[0]["handed_back"] is True and run.result["answer"].startswith("登录好了")


async def test_stop_while_the_operator_is_asking(on, monkeypatch):
    got = []

    async def task(ph, params):
        got.append(await ph.call("phone.task.ask", {"run_token": params["run_token"], "kind": "ask", "question": "选哪个？", "options": ["A", "B"]}))
        return {"ok": True, "result": {"ok": False, "outcome": "stopped", "message": "停了", "engine": "mika", "steps": 2}}

    ph = Phone(rpc(on), {"美团": task})
    monkeypatch.setattr(on, "nodes", ph)
    out = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团买水"})
    assert out["kind"] == "choose"
    assert phone_use.user_stopped(on, "main") == 1
    await drain()
    assert got == [{"stop": True}] and phone_use._by_id(out["run_id"]).result["outcome"] == "stopped"


async def test_old_phone_needs_user_then_reply_with_run_id_starts_the_next_one(on, monkeypatch):
    """旧版手机不能挂着等：needs_user 就结束。reply 不带 run_id：这个对话没有在做的那件，不自动开下一件、回错误让模型改调 run（05 已定）；
    带上那件的 run_id 回：作为下一件开始，目标带上一件是什么、从当前页面接着做。"""
    goals = []

    async def first(ph, params):
        goals.append(params["goal"])
        return {"ok": True, "result": {"ok": False, "outcome": "needs_user", "question": "要哪个规格？", "engine": "mika", "steps": 5}}

    ph = Phone(rpc(on), {"美团": first}, cmds=OLD)
    monkeypatch.setattr(on, "nodes", ph)
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    out = await use(on)(on, ctx, {"action": "run", "goal": "美团买水"})
    assert out["kind"] == "choose" and "reply" in out["note"]

    async def second(ph, params):
        goals.append(params["goal"])
        return done("加好了")

    ph.scripts = {"18.9L": second}
    unnamed = await use(on)(on, ctx, {"action": "reply", "text": "要 18.9L 的"})
    assert "receipt" not in unnamed and "phone.use run" in unnamed["error"] and len(goals) == 1
    r = await use(on)(on, ctx, {"action": "reply", "run_id": out["run_id"], "text": "要 18.9L 的"})
    assert r["receipt"] == "next_task" and r["kind"] == "done"
    assert "接着上一件" in goals[1] and "美团买水" in goals[1]


# ---------- 重启接回 ----------
async def test_restart_adopts_the_running_task_requeues_and_tells_the_rest(on, monkeypatch):
    """Core 重启：手机上还在跑的那件凭原凭证接回（phone.task.attach，手机不中断），排队的照旧排，找不回的记中断并告诉发起的对话。"""
    async def queued(ph, params):
        return done("排着的也做完了")

    ph = Phone(rpc(on), {"京东": queued})
    monkeypatch.setattr(on, "nodes", ph)
    phone_tasks.record(on, "prun_live", "phone-1", "main", "chat", "美团买水", "美团",
                       params={"goal": "美团买水", "readonly": True, "constraints": ["只看不买"], "_tier": 3})
    phone_tasks.update(on, "prun_live", token="tok-live", step=4, last="点「去结算」")
    phone_tasks.record(on, "prun_q", "phone-1", "ses_side", "chat", "京东看订单", "京东", status="queued",
                       params={"goal": "京东看订单", "engine": "auto", "run_id": "prun_q", "session_id": "ses_side", "app_hint": "京东"})
    phone_tasks.record(on, "prun_gone", "phone-1", "ses_x", "chat", "淘宝看物流", None)
    ph.running["prun_live"] = 6  # 手机上还在跑
    await phone_use.recover(on, "phone-1", set(NEW))
    live = phone_use._by_id("prun_live")
    assert live is not None and live.adopted and "tok-live" in llm_proxy.GRANTS
    assert live.params == {"goal": "美团买水", "readonly": True, "constraints": ["只看不买"]}
    assert live.tier == 3 and live.kn.readonly and live.kn.constraints == ["只看不买"]
    assert await until(lambda: ph.sent("phone.task.attach") == [{"run_id": "prun_live"}])
    assert (phone_tasks.lookup(on, "prun_gone")["status"], phone_tasks.lookup(on, "prun_gone")["reason_code"]) == ("failed", "interrupted") and "ses_x" in on.told
    item = phone_use.HANDOFF.undelivered("ses_x")[0]
    assert "Familiar 重启" in phone_use.HANDOFF.handoff_text(item)
    phone_use.HANDOFF.mark_delivered(item["id"])
    assert phone_use.HANDOFF.undelivered("ses_x") == []  # 只说一次
    ph.attach_results["prun_live"] = {"ok": True, "outcome": "done", "answer": "下单页停好了", "engine": "mika", "steps": 9}
    await drain()
    assert live.result["answer"] == "下单页停好了" and "main" in on.told
    assert phone_use._by_id("prun_q").result["answer"] == "排着的也做完了"


async def test_restart_with_an_old_phone_ends_the_orphan_and_tells(on, monkeypatch):
    ph = Phone(rpc(on), {}, cmds=OLD)
    monkeypatch.setattr(on, "nodes", ph)
    phone_tasks.record(on, "prun_live", "phone-1", "main", "chat", "美团买水", "美团")
    phone_tasks.update(on, "prun_live", token="tok-live")
    ph.running["prun_live"] = 6
    await phone_use.recover(on, "phone-1", set(OLD))
    assert {"run_id": "prun_live", "force": True} in ph.sent("phone.task.cancel")
    row = phone_tasks.lookup(on, "prun_live")
    assert (row["status"], row["reason_code"]) == ("failed", "interrupted") and row["step"] == 6 and row["token"] is None and "main" in on.told


async def test_unclaimed_runs_are_interrupted_after_the_grace(on):
    phone_tasks.record(on, "prun_a", "phone-9", "main", "chat", "看物流", None)
    await phone_use._expire_unclaimed(on, wait=0)
    assert phone_tasks.lookup(on, "prun_a")["status"] == "failed" and "main" in on.told


# ---------- 界面 ----------
async def test_tasks_list_and_user_stop_from_the_ui(on, monkeypatch):
    ph = Phone(rpc(on), {"美团": until_cancelled, "淘宝": until_cancelled}, cmds=OLD)
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    a = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团买水", "app_hint": "美团"})
    b = await use(on)(on, ToolContext(session_id="ses_side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "淘宝看物流"})
    lst = await rpc(on).call("phone.tasks.list", {}, None)
    assert [(t["run_id"], t["status"]) for t in lst["tasks"]] == [(a["run_id"], "running"), (b["run_id"], "queued")]
    assert lst["tasks"][0]["app"] == "美团" and lst["tasks"][0]["session"] == "主聊天" and lst["tasks"][1]["position"] == 1
    st = await use(on)(on, ToolContext(session_id="ses_side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "status"})  # 不带 run_id：列出手机上在途的（B11）
    assert [t["mine"] for t in st["tasks"]] == [False, True]
    out = await rpc(on).call("phone.tasks.stop", {"run_id": a["run_id"]}, None)  # 用户本人在界面上停：哪个对话的都能停
    assert out["cancelled"] is True
    await rpc(on).call("phone.tasks.stop", {"run_id": b["run_id"]}, None)
    await drain()
    assert phone_use._by_id(a["run_id"]).result["outcome"] == "stopped"
    assert phone_use._by_id(b["run_id"]).result["outcome"] == "stopped"


def test_parallel_capability_follows_mika():
    assert phone_center.detect(None).max == 1
    assert phone_center.detect({"sdk": 33}).max == 1
    assert phone_center.detect({"sdk": 35, "low_ram": True}).max == 1
    assert phone_center.detect({"sdk": 35, "second_display_failed": True}).max == 1
    assert phone_center.detect({"sdk": 35}).max == 2
    assert phone_center.detect({"sdk": 35, "user_max": 9}).max == 3
    assert phone_center.detect({"sdk": 35, "exclusive": True}).exclusive is True


# ---------- 第三轮真机（11-11 20:0x–20:4x）----------
@pytest.mark.parametrize("sent, says, never", [
    ({"foreground": False, "moved_checked": True, "locked": True}, ["没能挪到手机主屏", "锁着屏，解锁后"], "已经挪到手机主屏"),
    ({"foreground": True, "moved_checked": True, "locked": True}, ["已经挪到手机主屏", "锁着屏，解锁后"], "没能挪到"),
    ({"foreground": True}, ["确认不了挪成没有"], "已经挪到手机主屏"),  # 旧版手机：只报 foreground
])
async def test_hand_to_user_says_where_the_page_really_is(on, monkeypatch, sent, says, never):
    """交给用户：只在手机确认挪到主屏后才说挪好了；手机锁着时说解锁后才看得到（真机：回包说「已放到前台」，实际在虚拟屏上、主屏锁着）。"""
    async def task(ph, params):
        await ph.call("phone.task.ask", {"run_token": params["run_token"], "kind": "handover", "question": "要登录", "ask_key": "h1", **sent})
        return done("好了")

    ph = Phone(rpc(on), {"拼多多": task})
    monkeypatch.setattr(on, "nodes", ph)
    out = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "拼多多看待收货", "app_hint": "拼多多"})
    assert out["kind"] == "hands_on"
    assert out["foreground"] is bool(sent.get("foreground") and sent.get("moved_checked"))
    for x in says:
        assert x in out["note"]
    assert never not in out["note"] and "已把那一页放到手机前台" not in out["note"]
    card = on.presentations.get(phone_use._by_id(out["run_id"]).inbox.pending.card)
    assert says[0] in str(card["data"])
    await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "stop", "run_id": out["run_id"]})
    await drain()


async def test_wake_turn_can_use_phone_status_and_hears_the_approval(on, monkeypatch):
    """唤醒那一轮（投递回合）能用 phone.use status / reply；交回材料写清批了什么、怎么批的、手机点了（真机：模型说「那张卡不用你管，我没让它点」）。"""
    async def task(ph, params):
        g = await ph.call("phone.task.approve", {"run_token": params["run_token"], "risk": "outbound", "label": "发布", "app": "com.xingin.xhs",
                                                 "app_name": "小红书", "reason": "点发布", "approve_key": "k1"})
        assert g["allowed"] is True
        return done("点了「+」后取消，没有发布")

    ph = Phone(rpc(on), {"小红书": task})
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    out = await use(on)(on, ToolContext(session_id="ses_f", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "小红书点「+」看看有什么", "app_hint": "小红书"})
    assert await until(lambda: on.db.one("SELECT approval_id FROM approvals WHERE status='pending'") is not None)
    aid = on.db.one("SELECT approval_id FROM approvals WHERE status='pending'")["approval_id"]
    on.sentinel.decide(aid, "allow_once")
    await drain()
    run = phone_use._by_id(out["run_id"])
    assert run.approvals[-1]["decision"] == "allow_once" and run.approvals[-1]["allowed"] is True
    item = phone_use.HANDOFF.undelivered("ses_f")[-1]
    text = phone_use.HANDOFF.handoff_text(item)
    assert "在「小红书」点「发布」" in text and "允许一次" in text and "手机随后去点了" in text and "不是主动消息" in text
    assert "phone.use status" in text
    tool = on.tools.get("phone.use")
    assert "delivery" in tool.audiences
    wake = ToolContext(session_id="ses_f", origin="handoff", audience="delivery", turn_id=NO_TURN, allow=ALLOW_ALL)
    st = await use(on)(on, wake, {"action": "status", "run_id": out["run_id"]})
    assert st["kind"] == "done" and "允许一次" in st["approvals"][0]
    proactive = ToolContext(session_id="ses_f", origin="proactive", audience="delivery", turn_id=NO_TURN, allow=ALLOW_ALL)
    assert "error" in await use(on)(on, proactive, {"action": "run", "goal": "小红书再看一眼"})


async def test_queued_tells_the_model_to_end_the_turn_and_polling_is_capped(on, monkeypatch):
    """排队时：回包叫模型告诉用户后结束这一轮、轮到时自动唤醒；同一轮连着 status / 重发同一件 run 有上限（真机：2 秒一次空转 8 次）。"""
    gate = asyncio.Event()

    async def first(ph, params):
        await gate.wait()
        return done("1 单")

    ph = Phone(rpc(on), {"拼多多": first})
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "拼多多全部订单", "app_hint": "拼多多"})
    turn = {}
    ctx = ToolContext(session_id="ses_c", turn=turn, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    q = await use(on)(on, ctx, {"action": "run", "goal": "拼多多待付款", "app_hint": "拼多多"})
    assert q["kind"] == "queued" and "自动唤醒你" in q["note"] and "结束这一轮" in q["note"]
    again = await use(on)(on, ctx, {"action": "run", "goal": "拼多多待付款", "app_hint": "拼多多"})
    assert again["run_id"] == q["run_id"] and "没有再排一份" in again["note_dup"]
    assert len([r for r in phone_use.RUNS.values() if r.session_id == "ses_c"]) == 1
    outs = [await use(on)(on, ctx, {"action": "status", "run_id": q["run_id"]}) for _ in range(4)]
    assert [o.get("code") for o in outs] == [None, "poll_limit", "poll_limit", "poll_limit"]  # 重发的那次 run 也算一次
    assert "结束这一轮" in outs[-1]["note"]
    fresh = await use(on)(on, ToolContext(session_id="ses_c", turn={}, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "status", "run_id": q["run_id"]})
    assert fresh.get("code") is None  # 下一轮重新算
    gate.set()
    await drain()


# ---------- M49：点手机任务卡的按钮和打字同一条路（过主模型），动作是结构化的，不按按钮上的字分派 ----------
def _ask_task(answers):
    async def task(ph, params):
        r = await ph.call("phone.task.ask", {"run_token": params["run_token"], "kind": "ask", "question": "选哪家？", "options": ["甲店", "乙店"], "ask_key": "a1"})
        answers.append(r)
        return done(f"选了{r.get('text')}")
    return task


async def _asking(on, monkeypatch, answers):
    ph = Phone(rpc(on), {"美团": _ask_task(answers)})
    monkeypatch.setattr(on, "nodes", ph)
    out = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团买水"})
    run = phone_use._by_id(out["run_id"])
    return ph, run, run.inbox.pending.card


async def test_card_buttons_carry_structured_actions(on, monkeypatch):
    answers = []
    _, run, pid = await _asking(on, monkeypatch, answers)
    assert [o["action"] for o in on.presentations.get(pid)["data"]["options"]] == ["answer", "answer"]
    run.inbox.pending.future.cancel()


async def test_card_click_ignores_button_text_and_models_own_ids(on, fake_llm, monkeypatch):
    """把按钮文字改成别的字，结果不变；模型另填别的 run_id / card_action，工具以点击记录为准。"""
    answers = []
    _, run, pid = await _asking(on, monkeypatch, answers)
    with on.db.write() as c:
        row = on.db.one("SELECT data FROM presentations WHERE presentation_id=?", (pid,))
        d = json.loads(row["data"])
        d["options"][1]["text"] = "完全无关的字"
        c.execute("UPDATE presentations SET data=? WHERE presentation_id=?", (json.dumps(d, ensure_ascii=False), pid))
    _, steps = await click(on, fake_llm, monkeypatch, pid, 2, "main", tool_args={"run_id": "prun_not_this", "card_action": "stop"})
    assert steps
    await drain()
    assert answers == [{"text": "完全无关的字"}] and run.result["answer"] == "选了完全无关的字"


async def test_card_stays_clickable_when_main_model_turn_fails_then_retry_works(on, fake_llm, monkeypatch):
    answers = []
    _, run, pid = await _asking(on, monkeypatch, answers)
    await click(on, fake_llm, monkeypatch, pid, 1, "main", fail=True)
    assert not on.presentations.get(pid)["state"].get("selectedText") and answers == []  # 没送进任务，卡没标已选
    await click(on, fake_llm, monkeypatch, pid, 1, "main")
    await drain()
    assert answers == [{"text": "甲店"}] and on.presentations.get(pid)["state"]["selectedText"] == "甲店"


async def test_card_click_after_task_ended_tells_the_model_it_ended(on, fake_llm, monkeypatch):
    answers = []
    _, run, pid = await _asking(on, monkeypatch, answers)
    await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "stop", "run_id": run.run_id})
    await drain()
    ctx = ToolContext(session_id="main", audience="chat", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    ctx.turn.update({"input_source": {"origin": "user", "via": "click", "ref": {"card": pid, "kind": "option", "index": 1,
                                                                            "phone": {"run_id": run.run_id, "kind": "ask", "ask_id": ""}, "action": "answer"}},
                     "user_text": "甲店"})
    res = await use(on)(on, ctx, {"action": "reply", "text": "x"})
    assert res["ok"] is False and res["error"] == "这件手机任务已经结束了"


def _click_ctx(pid, run_id, ask_id, action="answer", text="甲店", kind="ask"):
    ctx = ToolContext(session_id="main", audience="chat", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    ctx.turn.update({"input_source": {"origin": "user", "via": "click", "ref": {"card": pid, "kind": "option", "index": 1,
                                                                            "phone": {"run_id": run_id, "kind": kind, "ask_id": ask_id}, "action": action}},
                     "user_text": text})
    return ctx


async def test_stale_card_click_is_not_delivered_to_the_question_now_asked(on, monkeypatch):
    """F3：旧卡上问的那个问题已经不在问了、手机任务现在问的是另一个问题：点旧卡的按钮不能被当成对新问题的回答送进去（原来答不上就退成「插话」，插话会落到在等的新问题上）。"""
    answers = []
    _, run, pid = await _asking(on, monkeypatch, answers)
    res = await use(on)(on, _click_ctx(pid, run.run_id, "ask_older_question"), {"action": "reply", "text": "x"})
    assert res["ok"] is False and res["code"] == "stale"
    assert answers == [] and run.inbox.pending is not None and not run.inbox.pending.future.done()  # 新问题还在等，没被旧卡的字答掉
    assert on.presentations.get(pid)["state"].get("expired") is True  # 旧卡标成已过时，不再能点
    run.inbox.pending.future.cancel()


async def test_stale_hand_back_click_does_not_hand_back_a_newer_handover(on, monkeypatch):
    answers = []
    _, run, pid = await _asking(on, monkeypatch, answers)
    pending = run.inbox.pending
    pending.kind = "handover"  # 现在等的是一次交还
    res = await use(on)(on, _click_ctx(pid, run.run_id, "ask_older_handover", action="handed_back", text="好了", kind="handover"), {"action": "reply", "text": "x"})
    assert res["ok"] is False and res["code"] == "stale" and not pending.future.done()
    pending.future.cancel()


async def test_card_of_ended_task_is_closed_so_repeat_clicks_do_not_start_more_turns(on, fake_llm, monkeypatch):
    """F4：任务已结束时点卡：模型回「已经结束」，卡标成已过时；再点一次在入口就被拒（already_selected），不再每点一下开一轮主模型。"""
    from pam.base.rpc_base import RpcError

    answers = []
    _, run, pid = await _asking(on, monkeypatch, answers)
    await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "stop", "run_id": run.run_id})
    await drain()
    res = await use(on)(on, _click_ctx(pid, run.run_id, ""), {"action": "reply", "text": "x"})
    assert res["code"] == "ended" and on.presentations.get(pid)["state"].get("selectedText")
    r = Rpc(on, background=asyncio.ensure_future)
    with pytest.raises(RpcError) as e:
        await r.call("chat.option.select", {"presentation_id": pid, "index": 1, "session_id": "main"}, None)
    assert e.value.code == "already_selected"
