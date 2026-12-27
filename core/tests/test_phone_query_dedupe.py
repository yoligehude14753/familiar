# 会话级重复派单抑制（CORE-EVIDENCE-A2-QUERY）与 query_cache 的其它只读工具。
# 口径（lead 拍定）：**只抑制在途**——
#   · 同一会话、同一个只读派单，上一次那次 phone.use run 还在跑 → 这一次不派新单，回那件**现在的**样子 + cached / repeat / hint；
#   · 上一次已经结束 → 再派就是新动作，**必须真跑**（同一个只读目标看第二眼，不是「这条查过了」）；
#   · status 不进抑制（R3）：同一轮里每一次 poll 都过 phone_use._poll_cap 计数；
#   · 写操作（非只读）永远不进抑制；「只读」只认结构化 readonly is True，goal 文字里出现不算（R2）。
# 跑：uv run pytest tests/test_phone_query_dedupe.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio

import pytest

from pam.base.tool_api import ToolContext
from pam.entry.rpc import Rpc
from pam.phone import phone_use, query_cache
from pam.phone import session_state as nav_state
from test_phone_center import Phone, drain  # 会挂着不回包的假手机（在途用例用）；同一族用例互相借用是本仓的写法
from test_phone_use import FakeNodes, on, phone, use  # noqa: F401
from test_phone_use import _waits_for_result  # noqa: F401

GOAL = "看昨天的通话记录，带回号码、时间和类型"
HELD = {"ok": True, "result": {"ok": True, "outcome": "done", "answer": "看过了", "engine": "mika", "steps": 1}}


def ctx(sid: str = "main") -> ToolContext:
    return ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def call_log(app):
    t = app.tools.get("phone.call_log")
    assert t is not None
    return t.handler


@pytest.fixture(autouse=True)
def _clean():
    query_cache.reset()
    nav_state.reset()
    yield
    query_cache.reset()
    nav_state.reset()


def held_phone(on, key: str = "美团", gate: asyncio.Event | None = None) -> Phone:
    """假手机：目标里含 key 的那件一直挂着，直到 gate 放行——用它把「上一次那次 run 还在跑」这个状态摆出来。"""
    g = gate if gate is not None else asyncio.Event()

    async def script(ph, params):
        await g.wait()
        return HELD

    return Phone(rpc(on), {key: script})


# ---------- ① 在途：不派新单，回现状 + hint ----------
async def test_same_readonly_run_in_flight_is_not_dispatched_again(on, monkeypatch):
    """在途：同一会话、同一个只读派单，上一次那次 run 还没结束 → 不派新单，回那件**现在的**样子 + cached / repeat / hint。"""
    gate = asyncio.Event()
    ph = held_phone(on, gate=gate)
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.02)  # 派出去这一轮不等它做完（那件照样在手机上跑）
    h = use(on)
    a = {"action": "run", "goal": "看美团这单到哪了", "app_hint": "美团", "readonly": True}
    first = await h(on, ctx(), a)
    assert first["run_id"] and "cached" not in first
    assert first["status"] == "running"  # 还在做：这就是「在途」
    second = await h(on, ctx(), a)
    assert second["cached"] is True and second["repeat"] == 2
    assert second["run_id"] == first["run_id"]  # 老调用方读 run_id 不出问题，而且拿到的是**同一件**
    assert "还在手机上做" in second["hint"] and "不要重复派" in second["hint"]
    assert len(ph.sent("phone.task")) == 1  # 第 2 次没有派到手机
    third = await h(on, ctx(), a)
    assert third["repeat"] == 3 and len(ph.sent("phone.task")) == 1
    fresh = await h(on, ctx(), {**a, "refresh": True})  # 在途时 refresh 也不另派一份：那件还没结束
    assert fresh["cached"] is True and len(ph.sent("phone.task")) == 1
    gate.set()
    await drain()


async def test_in_flight_dup_is_capped_within_one_turn(on, monkeypatch):
    """同一轮里围着同一件在途只读任务转了太多次：STATUS_MAX 之后回 poll_limit + 收尾提示（和 status 的 _poll_cap 一个口径）。
    不派单是对的，但不该让模型一轮里围着同一件空转十几次。"""
    gate = asyncio.Event()
    ph = held_phone(on, gate=gate)
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.01)
    h = use(on)
    turn: dict = {}
    c = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL, turn=turn)
    a = {"action": "run", "goal": "看美团这单到哪了", "app_hint": "美团", "readonly": True}
    await h(on, c, a)
    outs = [await h(on, c, a) for _ in range(3)]
    assert [o.get("code") for o in outs] == [None, None, "poll_limit"]  # STATUS_MAX = 2
    assert "结束这一轮" in outs[-1]["hint"]
    assert len(ph.sent("phone.task")) == 1
    gate.set()
    await drain()


async def test_in_flight_dup_returns_the_live_state_not_the_old_summary(on, monkeypatch):
    """在途重复回的是那件**现在**的样子（status / last_step），不是上一次那一刻的摘要。"""
    gate = asyncio.Event()
    ph = held_phone(on, gate=gate)
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.02)
    h = use(on)
    a = {"action": "run", "goal": "看美团这单到哪了", "app_hint": "美团", "readonly": True}
    first = await h(on, ctx(), a)
    run = phone_use._by_id(first["run_id"])
    run.progress.append({"step": 3, "text": "点了「我的」", "line": "点了「我的」", "ts_ms": 0})  # 手机上又走了一步
    dup = await h(on, ctx(), a)
    assert dup["status"] == "running" and dup["last_step"]["step"] == 3 and "点了「我的」" in dup["last_step"]["text"]
    assert dup["cached"] is True
    gate.set()
    await drain()


# ---------- ② 已结束：再派就是新动作，必须真跑 ----------
async def test_same_readonly_run_after_it_finished_runs_again(on, monkeypatch):
    """已结束（做完 / 停了 / 中断）：同一个只读目标第二次派**要真跑**——「再看一眼现在怎么样了」不是重复查询。
    这是 test_phone_knowledge「学完再用一次并核对」依赖的那条路：上一次的摘要交回等于「没做却说做了」。"""
    fake = FakeNodes([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    h = use(on)
    a = {"action": "run", "goal": GOAL, "readonly": True}
    first = await h(on, ctx(), a)
    assert first["status"] == "finished" and "cached" not in first
    second = await h(on, ctx(), a)
    assert "cached" not in second
    assert len(fake.calls) == 2  # 真派了两次
    assert second["run_id"] and second["run_id"] != first["run_id"]  # 不是上一件
    assert query_cache.stats("main")["keys"] == 0  # phone.use 不再往 query_cache 里记摘要


# ---------- ③ 不同键照常执行 ----------
async def test_different_query_still_runs(on, monkeypatch):
    fake = FakeNodes([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    h = use(on)
    await h(on, ctx(), {"action": "run", "goal": GOAL, "readonly": True})
    out = await h(on, ctx(), {"action": "run", "goal": "看今天有没有漏接的电话", "readonly": True})
    assert "cached" not in out
    assert len(fake.calls) == 2  # 换了目标就是另一次，照常真跑


async def test_different_engine_or_budget_is_a_new_attempt(on, monkeypatch):
    fake = FakeNodes([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    h = use(on)
    await h(on, ctx(), {"action": "run", "goal": GOAL, "readonly": True})
    first = await h(on, ctx(), {"action": "run", "goal": GOAL, "readonly": True})
    out = await h(on, ctx(), {"action": "run", "goal": GOAL, "readonly": True, "max_steps": 20})  # 换预算 = 一次新尝试
    assert "cached" not in out and "cached" not in first and len(fake.calls) == 3


# ---------- ④ query_cache 的其它只读工具：行为不变 ----------
async def test_same_query_twice_on_call_log_is_cached(on, monkeypatch):
    fake = FakeNodes([phone(cmds=("phone.task", "call_log.search"))],
                     result={"ok": True, "result": {"calls": [{"number": "13800001111", "type": "incoming"}], "count": 1}})
    monkeypatch.setattr(on, "nodes", fake)
    h = call_log(on)
    a = {"action": "search", "start_date": "2026-12-08", "end_date": "2026-12-08", "limit": 50}
    first = await h(on, ctx(), a)
    assert first.get("ok") is True and "cached" not in first
    second = await h(on, ctx(), a)
    assert second["cached"] is True and second["repeat"] == 2
    assert len(fake.calls) == 1
    # 摘要留的是关键事实，不是整条回包：键在、值在，cached / repeat / hint 只在第二次的可见字段里
    assert second["result"]["count"] == 1 and "hint" in second


async def test_screen_change_makes_the_read_query_new(on, monkeypatch):
    """只读查询自己不挪页面；中间跑过一件任务、页面换了，同样的查询要重新真跑（页面可能变了）。"""
    fake = FakeNodes([phone(cmds=("phone.task", "call_log.search"))],
                     result={"ok": True, "result": {"calls": [], "count": 0}})
    monkeypatch.setattr(on, "nodes", fake)
    h = call_log(on)
    a = {"action": "search", "query": "挂号"}
    await h(on, ctx(), a)
    assert (await h(on, ctx(), a))["cached"] is True and len(fake.calls) == 1
    nav_state.observe("main", "com.android.dialer|通话记录|list")
    out = await h(on, ctx(), a)
    assert "cached" not in out and len(fake.calls) == 2


async def test_refresh_runs_for_real_and_replaces_the_cache(on, monkeypatch):
    fake = FakeNodes([phone(cmds=("phone.task", "call_log.search"))], result={"ok": True, "result": {"calls": [], "count": 0}})
    monkeypatch.setattr(on, "nodes", fake)
    h = call_log(on)
    a = {"action": "search", "query": "门诊"}
    await h(on, ctx(), a)
    assert (await h(on, ctx(), a))["cached"] is True
    fresh = await h(on, ctx(), {**a, "refresh": True})
    assert "cached" not in fresh and len(fake.calls) == 2  # 真跑了一次
    again = await h(on, ctx(), a)
    assert again["cached"] is True and again["repeat"] == 2 and len(fake.calls) == 2  # 缓存换成了刷新后的那次


async def test_refresh_accepts_the_string_true(on, monkeypatch):
    fake = FakeNodes([phone(cmds=("phone.task", "call_log.search"))], result={"ok": True, "result": {"calls": [], "count": 0}})
    monkeypatch.setattr(on, "nodes", fake)
    h = call_log(on)
    a = {"action": "search", "query": "门诊"}
    await h(on, ctx(), a)
    out = await h(on, ctx(), {**a, "refresh": "true"})
    assert "cached" not in out and len(fake.calls) == 2


# ---------- ⑤ 换会话不继承、reset 清干净 ----------
async def test_other_session_does_not_inherit(on, monkeypatch):
    fake = FakeNodes([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    h = use(on)
    await h(on, ctx("main"), {"action": "run", "goal": GOAL, "readonly": True})
    out = await h(on, ctx("other"), {"action": "run", "goal": GOAL, "readonly": True})
    assert "cached" not in out and len(fake.calls) == 2


async def test_reset_and_session_delete_clear_the_cache(on, monkeypatch):
    fake = FakeNodes([phone(cmds=("phone.task", "call_log.search"))], result={"ok": True, "result": {"calls": [], "count": 0}})
    monkeypatch.setattr(on, "nodes", fake)
    h = call_log(on)
    a = {"action": "search", "query": "快递"}
    await h(on, ctx(), a)
    query_cache.reset()  # clear_world / 换评测用例
    assert "cached" not in await h(on, ctx(), a) and len(fake.calls) == 2
    phone_use.user_stopped(on, "main")  # 删会话 / 按停止
    assert "cached" not in await h(on, ctx(), a) and len(fake.calls) == 3


# ---------- ⑥ A04 那类「同目标反复查」：在途 21 次只真派 1 次 ----------
async def test_twenty_one_identical_calls_while_in_flight_dispatch_once(on, monkeypatch):
    """V2-A04：一轮里同一个只读目标被派了 21 次（那件一直在手机上跑）。
    在途去重必须仍然生效：只真派 1 次，后 20 次回现状 + repeat 2..21，run_id 始终是同一件。"""
    gate = asyncio.Event()
    ph = held_phone(on, gate=gate)
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.01)
    h = use(on)
    a = {"action": "run", "goal": "看美团这单到哪了", "app_hint": "美团", "readonly": True}
    outs = [await h(on, ctx(), a) for _ in range(21)]
    assert len(ph.sent("phone.task")) == 1  # 21 次调用只真派了 1 次
    assert "cached" not in outs[0]
    assert [o["cached"] for o in outs[1:]] == [True] * 20
    assert [o["repeat"] for o in outs[1:]] == list(range(2, 22))
    assert all("还在手机上做" in o["hint"] for o in outs[1:])
    assert {o["run_id"] for o in outs} == {outs[0]["run_id"]}
    gate.set()
    await drain()


# ---------- ⑦ 边界：失败不缓存、写操作不进抑制 ----------
async def test_failed_result_is_not_cached(on, monkeypatch):
    """断线这类失败可能是瞬断：不钉成永久错误，下一次照常真跑。"""
    fake = FakeNodes([phone(cmds=("phone.task", "call_log.search"))],
                     result={"ok": False, "error": {"code": "offline", "message": "手机断线了"}})
    monkeypatch.setattr(on, "nodes", fake)
    h = call_log(on)
    a = {"action": "search", "query": "快递"}
    first = await h(on, ctx(), a)
    assert "error" in first
    second = await h(on, ctx(), a)
    assert "cached" not in second and len(fake.calls) == 2


async def test_write_actions_are_never_suppressed(on, monkeypatch):
    fake = FakeNodes([phone(cmds=("phone.task", "message.search", "message.send", "alarm.set"))], result={"ok": True, "result": {"sent": True}})
    monkeypatch.setattr(on, "nodes", fake)
    sms = on.tools.get("phone.sms").handler
    a = {"action": "search", "query": "复诊"}
    await sms(on, ctx(), a)
    assert (await sms(on, ctx(), a))["cached"] is True
    assert query_cache.is_query("phone.sms", {"action": "send"}) is False
    assert query_cache.is_query("phone.alarm", {"action": "set"}) is False
    assert query_cache.is_query("phone.ui", {"action": "navigate"}) is False


async def test_write_run_is_never_suppressed(on, monkeypatch):
    """「把这条笔记存草稿」「下单付款」这类写操作：同一个会话里第二次派同一条指令要真去手机做。
    缓存里存的是上一次那件任务的摘要 + **run_id**，当这一次交回等于「没做却说做了」——
    调用方拿到的 run_id / 卡 / 屏幕核对结论全是上一件的，付款卡还会顺着上一件已批过的那张卡放行。"""
    fake = FakeNodes([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    h = use(on)
    goal = "在小红书把这条笔记存草稿，不要发布"
    first = await h(on, ctx(), {"action": "run", "goal": goal})
    second = await h(on, ctx(), {"action": "run", "goal": goal})
    assert "cached" not in second and len(fake.calls) == 2  # 两次都真派到手机
    assert first["run_id"] != second["run_id"]  # 不是上一件的 run_id
    assert query_cache.stats("main")["keys"] == 0  # 写操作一键都没进缓存


# ---------- ⑧ R3：status 不进抑制，同一轮里每次都过 _poll_cap ----------
async def test_status_polls_are_counted_every_time(on, monkeypatch):
    """R3：query_cache.QUERY_ACTIONS["phone.use"] 里只有 run（status 拿掉了）→ 每一次 status 都真走
    phone_use._poll_cap 计数，第 3 次起回 poll_limit；缓存命中会少记（旧口径就漏在这一步）。"""
    assert query_cache.QUERY_ACTIONS["phone.use"] == frozenset({"run"})
    assert query_cache.is_query("phone.use", {"action": "status"}) is False
    assert query_cache.is_query("phone.use", {"action": "run"}) is True
    fake = FakeNodes([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    h = use(on)
    out = await h(on, ctx(), {"action": "run", "goal": "在小红书把这条笔记存草稿"})
    rid = out["run_id"]
    turn: dict = {}
    c = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL, turn=turn)
    outs = [await h(on, c, {"action": "status", "run_id": rid, "wait_s": 0}) for _ in range(4)]
    assert [o.get("code") for o in outs] == [None, None, "poll_limit", "poll_limit"]  # STATUS_MAX = 2
    assert turn["phone_polls"][rid] == 4  # 四次都计了数（缓存命中会少记一次）
    assert "不再查" in outs[-1]["note"]  # 已经结束的那件：照上次的结果告诉用户
    fresh = await h(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL, turn={}),
                    {"action": "status", "run_id": rid, "wait_s": 0})
    assert fresh.get("code") is None  # 下一轮重新算


# ---------- ⑨ R2：「只读」是结构化判据 ----------
def test_readonly_only_counts_with_structured_flag():
    """R2：只读判据只此一份 phone_use._readonly_run——只认 readonly is True。
    goal 文字里写「只读」（哪怕在开头）不算：否则模型改个开头就能绕过授权闸 / 进抑制缓存。"""
    ro = phone_use._readonly_run
    assert ro({"goal": "看订单", "readonly": True}) is True
    for g in ("只读：看订单", "（只读）看订单", "【只读】看订单", "别只读，直接去下单付款", "不要只读，直接下单",
              "打开 QQ 只读看会话列表", "查订单状态，只读"):
        assert ro({"goal": g}) is False, g
        assert phone_use._repeat_key({"action": "run", "goal": g}) is None, g  # 不进抑制
    assert phone_use._repeat_key({"action": "run", "goal": "看订单", "readonly": True}) is not None
    assert phone_use._repeat_key({"action": "status", "run_id": "prun_x"}) is None  # status 不进抑制（R3）


async def test_goal_that_negates_readonly_neither_caches_nor_passes_the_gate(on, monkeypatch):
    """R2：「别只读，直接去下单付款」——写操作。① 同一句第二次派要真跑（不进抑制）；
    ② 授权闸不放行（不在用户授权态的那一轮：不建 Run、not_run）；「只读：…」文字开头同样不放行，
    只有结构化 readonly=True 才是只读派单、不需要「替用户办事」的授权。"""
    from pam.turn import consent as consent_mod

    fake = FakeNodes([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    goal = "别只读，直接去下单付款"
    h = use(on)
    await h(on, ctx(), {"action": "run", "goal": goal, "app_hint": "美团"})
    second = await h(on, ctx(), {"action": "run", "goal": goal, "app_hint": "美团"})
    assert "cached" not in second and len(fake.calls) == 2  # ① 不进抑制

    monkeypatch.setattr(consent_mod, "check", lambda *a, **k: consent_mod.ConsentVerdict(
        consent_mod.PROPOSE, "这一轮没有你的话作依据", level=consent_mod.PLAN))
    unattended = ToolContext(session_id="main", origin="proactive", turn_id=NO_TURN, allow=ALLOW_ALL, turn={})
    deny = await h(on, unattended, {"action": "run", "goal": goal, "app_hint": "美团"})
    assert deny["code"] == "phone_authorization_required" and deny["not_run"] is True and deny["run_id"] is None
    assert len(fake.calls) == 2  # ② 没有真派
    # goal 以「只读」开头只是文字，不再当只读放行
    prefix = await h(on, unattended, {"action": "run", "goal": "只读：看美团这单到哪了", "app_hint": "美团"})
    assert prefix["code"] == "phone_authorization_required" and prefix["not_run"] is True
    assert len(fake.calls) == 2
    # 结构化 readonly=True：同一份判据认它只读，不需要「替用户办事」的授权
    assert phone_use._authorization(on, unattended, {"action": "run", "goal": "看美团这单到哪了", "readonly": True}) is None


# ---------- ⑩ 其它只读工具的抑制表不变（phone.use 只有 run） ----------
def test_other_query_tools_keep_their_actions():
    assert query_cache.QUERY_ACTIONS["phone.sms"] == frozenset({"search", "get_attachment"})
    assert query_cache.QUERY_ACTIONS["phone.call_log"] == frozenset({"search"})
    # CORE-076：upload_status / save_status（还有 phone.audio 的 list）是动态进度，已从抑制表里摘出去，
    # 判据与用例在 test_phone_query_cache.py；这里只剩静态内容查询。
    assert query_cache.QUERY_ACTIONS["phone.photos"] == frozenset({"search", "meta_summary"})
    assert "phone.audio" not in query_cache.QUERY_ACTIONS
    assert query_cache.QUERY_ACTIONS["phone.location"] == frozenset({"get", "geofence_list"})
    assert query_cache.QUERY_ACTIONS["phone.alarm"] == frozenset({"list"})
    assert query_cache.QUERY_ACTIONS["phone.notifications"] == frozenset({"list"})
    assert query_cache.QUERY_ACTIONS["phone.health"] == frozenset({"read"})
