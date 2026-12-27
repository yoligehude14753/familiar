# 「暂停后台」真的停下 Familiar 自己发起的活（T-063，R3-15）：内置作业 / Familiar 自建跟进的运行、Familiar 自己的持续推进那一圈、主动产出工单、
# 它们派出去的手机任务立即停下、记「已暂停后台」、恢复后接着做；用户建的定时任务和他自己的目标照常。
# 调度循环出错不死、健康页有心跳（T-070）；用户当面等着、只剩一条模型路时首字也限时（T-071）。全部假后端，不连真模型、真手机。
# 跑：cd core && uv run pytest tests/test_bg_pause.py -q
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

import httpx
import pytest

from conftest import tool_call, mk
from test_phone_center import Phone, done, drain, rpc, until, use  # noqa: F401
from test_phone_center import on  # noqa: F401  （夹具）
from pam.model import model_gate
from pam.phone import phone_use
from pam.tasking import tasks as tasks_mod
from pam.tasking.background import OWNER_KEY, PAUSED
from pam.conf.config import QWEN, Provider, load_config
from pam.store.db import now
from pam.model.llm import LLMClient, LLMError
from pam.tasking.tasks import Scheduler
from pam.base.tool_api import ToolContext


async def settle(pred, n=300):
    for _ in range(n):
        if pred():
            return True
        await asyncio.sleep(0.01)
    return False


def due_now(app, *job_ids):
    with app.db.write() as c:
        c.execute(f"UPDATE tasks SET next_run_at=?, enabled=1 WHERE job_id IN ({','.join('?' * len(job_ids))})", (now() - 5, *job_ids))


# ---------- 定时任务：Familiar 自建的跟进立即停、恢复后接着跑；用户建的照常 ----------
async def test_pause_halts_familiar_followup_now_and_user_task_keeps_running(app, monkeypatch):
    mine = app.tasks.create("跟进报销", "看看报销到没到", "daily@09:00", created_by="assistant")
    user = app.tasks.create("每天搜集", "搜集新闻", "daily@09:00")
    with app.db.write() as c:
        c.execute("UPDATE tasks SET enabled=0 WHERE job_id NOT IN (?,?)", (mine["job_id"], user["job_id"]))
    due_now(app, mine["job_id"], user["job_id"])
    sch = mk(app, Scheduler)
    release = asyncio.Event()

    async def slow(task, trigger, rid, *_):
        await release.wait()
        return "做完了", None

    monkeypatch.setattr(app.tasks, "_execute", slow)
    got = sch.claim()
    assert {app.db.one("SELECT job_id FROM task_runs WHERE run_id=?", (rid,))["job_id"] for rid in got} == {mine["job_id"], user["job_id"]}
    runs = {app.db.one("SELECT job_id FROM task_runs WHERE run_id=?", (rid,))["job_id"]: asyncio.create_task(sch._run(rid)) for rid in got}
    assert await settle(lambda: mine["job_id"] in sch.jobs)
    assert user["job_id"] not in sch.jobs  # 用户的任务不归总暂停管

    app.background.set_paused(True)
    await asyncio.wait_for(runs[mine["job_id"]], 5)  # 立即收工，不等它做完
    r = next(r for r in app.tasks.runs(mine["job_id"]) if r["status"] == "cancelled")
    assert r["status"] == "cancelled" and r["error"] == PAUSED
    nxt = app.db.one("SELECT ready_at FROM task_runs WHERE job_id=? AND status='queued'", (mine["job_id"],))["ready_at"]
    assert nxt is not None and nxt <= now()  # 排到现在：恢复后的下一拍接着跑
    assert {"kind": "job", "name": "跟进报销"} in app.background.overview()["halted"]
    assert not runs[user["job_id"]].done()
    assert [app.db.one("SELECT job_id FROM task_runs WHERE run_id=?", (rid,))["job_id"] for rid in sch.claim()] == []  # 暂停期间不认领

    app.background.set_paused(False)
    assert app.background.overview()["halted"] == []
    assert [app.db.one("SELECT job_id FROM task_runs WHERE run_id=?", (rid,))["job_id"] for rid in sch.claim()] == [mine["job_id"]]
    release.set()
    await asyncio.wait_for(runs[user["job_id"]], 5)
    assert app.tasks.runs(user["job_id"])[0]["status"] == "succeeded"


async def test_repeated_background_pause_beyond_retry_limit_keeps_one_queued_after_reload(app, fake_llm, monkeypatch):
    """连续总暂停多于失败重试上限：每次都只接一条 interrupted 排队，重启加载后仍恰好一条。"""
    from pam.app import App
    from pam.runtime import shutdown

    max_retries = int(tasks_mod.design.policy("goals").get("tasks.max_retries", tasks_mod.MAX_RETRIES))
    mine = app.tasks.create("跟进报销", "看看报销到没到", "daily@09:00", created_by="assistant")
    with app.db.write() as c:
        c.execute("UPDATE tasks SET enabled=0 WHERE job_id<>?", (mine["job_id"],))
    due_now(app, mine["job_id"])
    sch = mk(app, Scheduler)

    async def slow(task, trigger, rid, *_):
        await asyncio.Event().wait()

    monkeypatch.setattr(app.tasks, "_execute", slow)
    last_rid = None
    for i in range(max_retries + 2):
        got = sch.claim()
        assert len(got) == 1
        last_rid = got[0]
        tk = asyncio.create_task(sch._run(last_rid))
        assert await settle(lambda: mine["job_id"] in sch.jobs)
        app.background.set_paused(True)
        await asyncio.wait_for(tk, 5)
        run = app.db.one("SELECT * FROM task_runs WHERE run_id=?", (last_rid,))
        assert (run["status"], run["error"]) == ("cancelled", PAUSED)
        assert run["trigger"] == ("scheduled" if i == 0 else "interrupted")
        queued = app.db.all("SELECT * FROM task_runs WHERE job_id=? AND status='queued'", (mine["job_id"],))
        assert len(queued) == 1 and queued[0]["continues_run_id"] == last_rid
        assert sch.claim() == []
        app.background.set_paused(False)

    shutdown.reset()
    a2 = App(app.cfg, llm=fake_llm)
    a2.init()
    try:
        a2.tasks.recover()
        queued = a2.db.all("SELECT * FROM task_runs WHERE job_id=? AND status='queued'", (mine["job_id"],))
        assert len(queued) == 1 and queued[0]["continues_run_id"] == last_rid
        assert queued[0]["trigger"] == "interrupted"
        assert a2.tasks.add_continuation(last_rid, "interrupted", ready_at=now()) == queued[0]["run_id"]
        assert len(a2.db.all("SELECT * FROM task_runs WHERE job_id=? AND status='queued'", (mine["job_id"],))) == 1
    finally:
        await a2.close()


async def test_pause_continuation_does_not_count_but_true_failure_still_does(app, monkeypatch):
    """总暂停接续不增 attempt / retry_count；紧接着真失败仍按原语义递增。"""
    mine = app.tasks.create("跟进对账", "对一下账", "interval@1h", created_by="assistant")
    with app.db.write() as c:
        c.execute("UPDATE tasks SET enabled=0 WHERE job_id<>?", (mine["job_id"],))
    due_now(app, mine["job_id"])
    sch = mk(app, Scheduler)

    async def slow(task, trigger, rid, *_):
        await asyncio.Event().wait()

    monkeypatch.setattr(app.tasks, "_execute", slow)
    first = sch.claim()[0]
    tk = asyncio.create_task(sch._run(first))
    assert await settle(lambda: mine["job_id"] in sch.jobs)
    app.background.set_paused(True)
    await asyncio.wait_for(tk, 5)
    child = app.db.one("SELECT * FROM task_runs WHERE continues_run_id=? AND status='queued'", (first,))
    assert child is not None and child["trigger"] == "interrupted" and child["attempt"] == 1
    assert app.tasks.get(mine["job_id"])["retry_count"] == 0
    app.background.set_paused(False)

    async def boom(*_):
        raise RuntimeError("模型挂了")

    monkeypatch.setattr(app.tasks, "_execute", boom)
    got = sch.claim()
    assert got == [child["run_id"]]
    await sch._run(got[0])
    failed = app.db.one("SELECT * FROM task_runs WHERE run_id=?", (got[0],))
    assert (failed["status"], failed["trigger"], failed["attempt"]) == ("failed", "interrupted", 1)
    retry = app.db.one("SELECT * FROM task_runs WHERE continues_run_id=? AND status='queued'", (got[0],))
    assert retry is not None and retry["trigger"] == "failed" and retry["attempt"] == 2
    assert app.tasks.get(mine["job_id"])["retry_count"] == 1


async def test_background_status_lists_scope_halted_and_paused_rows(app):
    from pam.entry.rpc import Rpc

    class Conn:
        node_ids, who = set(), {}

    r = Rpc(app, background=lambda c: None)
    app.tasks.ensure_builtin()
    st = await r.call("background.status", {}, Conn())
    assert st["halted"] == [] and st["scope"]["stopped"] and st["scope"]["kept"]
    assert any("定时任务" in x for x in st["scope"]["kept"])
    assert not any(j["bg_paused"] for j in st["jobs"])
    await r.call("background.pause", {"paused": True}, Conn())
    st = await r.call("background.status", {}, Conn())
    assert st["paused"] and all(j["bg_paused"] for j in st["jobs"] if not (j["kind"] == "proactive" and "promised" in j["job_id"]))


# ---------- 持续推进：Familiar 自己的目标那一圈立即停、记「已暂停后台」，恢复后接着做；用户自己的目标照常 ----------
async def test_pause_halts_familiar_loop_round_and_resumes(app, fake_llm, monkeypatch):
    import pam.initiative.proactive_settings as ps

    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: False)
    app.loops.segments.clear()
    with app.db.write() as c:
        c.execute("DELETE FROM goals WHERE source='system'")
    gid = app.goals.create("跟进报销进度", "Familiar 自己建的跟进", source="assistant_tracking")["goal_id"]
    app.loops.start(gid, done_when="报销到账")
    hold = asyncio.Event()
    entered = asyncio.Event()

    async def hook(messages):
        if "[目标推进]" in json.dumps(messages, ensure_ascii=False):
            entered.set()
            await hold.wait()

    fake_llm.hook = hook
    assert await app.loops.tick() == 1
    await asyncio.wait_for(entered.wait(), 5)
    sid = app.db.one("SELECT session_id FROM goal_loop_runs WHERE goal_id=? ORDER BY started_at DESC LIMIT 1", (gid,))["session_id"]
    assert app.background.owns(sid)

    app.background.set_paused(True)
    await asyncio.wait_for(asyncio.gather(*list(app.loops.running), return_exceptions=True), 10)
    run = app.loops.runs(gid)[0]
    assert (run["status"], run["reason_code"]) == ("succeeded", "partial") and run["error"] == PAUSED
    g = app.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,))
    assert g["loop"] == "active" and g["loop_next_at"] <= now() and g["loop_wake_why"] == "unpause"
    assert any(h["kind"] == "loop" for h in app.background.overview()["halted"])
    assert await app.loops.tick(now() + 3600) == 0  # 暂停期间不开

    fake_llm.hook = None
    hold.set()
    app.background.set_paused(False)
    fake_llm.push(tool_call("goal.loop_save", progress="查了", next="再查"), "查了。")
    assert await app.loops.tick() == 1
    await asyncio.wait_for(asyncio.gather(*list(app.loops.running), return_exceptions=True), 10)
    assert app.loops.runs(gid)[0]["trigger"] == "unpause" and app.loops.runs(gid)[0]["status"] != "failed"


# ---------- 主动产出：在做的工单退回排队，恢复后重新开工 ----------
async def test_pause_requeues_running_proactive_work(app, fake_llm, monkeypatch):
    from pam.initiative import proactive_work as pw

    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: False)
    monkeypatch.setattr(pw.ProactiveWork, "enabled", lambda self: True)
    entered = asyncio.Event()

    async def research(self, wf, w):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(pw.ProactiveWork, "_research", research)
    trigger = {"kind": "ingest.updated", "ref": "file:Downloads/路书.pdf", "summary": "下载了一份路书", "material": []}
    r = app.proactive_work.enqueue(trigger, [], {"ask": "整理一份沿途资料包", "reason": "他保存了路书", "title": "沿途资料"})
    await asyncio.wait_for(entered.wait(), 5)
    assert app.proactive_work.get(r["work_id"])["status"] == "running"
    app.background.set_paused(True)
    await asyncio.wait_for(asyncio.gather(*list(app.proactive_work.running.values()), return_exceptions=True), 5)
    assert app.proactive_work.get(r["work_id"])["status"] == "queued"  # 不记失败：退回排队
    assert {"kind": "proactive", "name": "沿途资料"} in app.background.overview()["halted"]
    assert app.proactive_work.pump() == 0
    entered.clear()
    app.background.set_paused(False)  # 恢复：重新开工
    await asyncio.wait_for(entered.wait(), 5)
    assert app.proactive_work.get(r["work_id"])["status"] == "running"
    for t in list(app.proactive_work.running.values()):
        t.cancel()
    await asyncio.gather(*list(app.proactive_work.running.values()), return_exceptions=True)


# ---------- 手机任务：Familiar 自己的活派的，在跑的让路、排着的不开，恢复后接着做；用户的照常 ----------
async def test_pause_holds_familiar_phone_tasks_and_releases_them(on, monkeypatch):
    app = on
    gate = asyncio.Event()

    async def slow(ph, params):
        await gate.wait()
        return done("看完了")

    ph = Phone(rpc(app), {"订单": slow, "物流": slow, "天气": slow})
    monkeypatch.setattr(app, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    bg_sid = app.session_store.new_session("task", title="跟进", context={OWNER_KEY: "job:agent"})
    a = await use(app)(app, ToolContext(session_id=bg_sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "看订单", "app_hint": "外卖"})
    assert a["kind"] == "working"
    app.background.set_paused(True)
    assert await until(lambda: a["run_id"] in [p.get("run_id") for p in ph.sent("phone.task.pause")])
    run_a = phone_use._by_id(a["run_id"])
    assert run_a.held and run_a.state == "running"  # 让路，不是停止
    assert any(h["kind"] == "phone" for h in app.background.overview()["halted"])

    b = await use(app)(app, ToolContext(session_id=bg_sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "查物流", "app_hint": "快递"})
    assert b["status"] == "queued" and "已暂停后台" in b["note"]
    c = await use(app)(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "查天气", "app_hint": "天气"})
    assert c["kind"] == "working"  # 用户自己的照常开始
    assert await until(lambda: [p["goal"] for p in ph.sent("phone.task")] == ["看订单", "查天气"])  # 派给手机是另起的任务

    app.background.set_paused(False)
    gate.set()
    assert await until(lambda: "查物流" in [p["goal"] for p in ph.sent("phone.task")])
    await drain()
    assert phone_use._by_id(b["run_id"]).result["answer"] == "看完了"
    assert not run_a.held


# ---------- T-070：调度循环出错不死，健康页看得到心跳 ----------
async def test_tick_survives_claim_error_and_heartbeat_reports(app, monkeypatch):
    sch = mk(app, Scheduler)

    def boom(at=None):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(sch, "claim", boom)
    assert await sch.tick() == 0  # 一拍出错只丢这一拍
    assert tasks_mod.heartbeat(app) == {"on": False}
    app.sched_state = {"restarts": 0, "error": None}
    sch.beat()
    hb = tasks_mod.heartbeat(app)
    assert hb["on"] and hb["ok"] and hb["heartbeat_at"] and hb["restarts"] == 0
    app.db.kv_set("daemon.heartbeat_at", str(now() - 3600))
    assert tasks_mod.heartbeat(app)["ok"] is False


async def test_scheduler_beat_survives_an_unexpected_error_and_counts_it(app, monkeypatch):
    """调度循环是拍式的（登记名 sched）：一拍里意外出错 → restarts 加一、error 记原因、心跳照写，下一拍照跑；不再有「整个循环退出再重起」。"""
    calls = {"n": 0}
    stop = asyncio.Event()
    sch = mk(app, Scheduler)

    async def tick(at=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        stop.set()
        return 0

    monkeypatch.setattr(sch, "tick", tick)
    monkeypatch.setattr(app.cfg, "tick_s", 0.01)
    await asyncio.wait_for(sch.start(stop), 5)
    assert calls["n"] == 2 and app.sched_state["restarts"] == 1 and "boom" in app.sched_state["error"]
    hb = tasks_mod.heartbeat(app)
    assert hb["restarts"] == 1 and hb["ok"]
    assert any(f["name"] == "sched" and "boom" in f["error"] for f in app.job_manager.bg.failures)


# ---------- T-071：用户当面等着、只剩一条路：首字也限时，按时报不可用；后台调用不受这个时限 ----------
def _one_route(tmp_path, solo_s):
    c = load_config(tmp_path)
    c.providers = [Provider("only", "http://only/v1", None, [QWEN])]
    c.fallback = [QWEN]
    c.max_retries = 2
    c.probe_ttl_s = 0
    c.solo_first_token_timeout_s = solo_s
    return c


class _Stall(httpx.AsyncByteStream):
    def __init__(self, s):
        self.s = s

    async def __aiter__(self):
        await asyncio.sleep(self.s)
        yield b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'


async def test_solo_route_first_token_timeout_for_user(tmp_path):
    calls = []

    def h(req):
        calls.append(1)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_Stall(10))

    llm = LLMClient(_one_route(tmp_path, 0.3), transport=httpx.MockTransport(h))
    with model_gate.level(model_gate.USER):
        t0 = asyncio.get_running_loop().time()
        with pytest.raises(LLMError) as e:
            await asyncio.wait_for(llm.chat([{"role": "user", "content": "hi"}], role="chat"), 5)
        assert asyncio.get_running_loop().time() - t0 < 2 and calls == [1]  # 不在这条路上重试
        assert e.value.kind == "timeout"


async def test_solo_route_background_call_not_limited(tmp_path):
    def h(req):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_Stall(0.6))

    llm = LLMClient(_one_route(tmp_path, 0.3), transport=httpx.MockTransport(h))
    with model_gate.level(model_gate.IDLE):
        r = await asyncio.wait_for(llm.chat([{"role": "user", "content": "hi"}], role="tasks"), 5)
        assert r.text == "ok"


def test_solo_first_token_default(tmp_path):
    assert load_config(tmp_path).solo_first_token_timeout_s == 30


@pytest.mark.parametrize("mode", ["pause", "external", "pause_then_user"])
async def test_admission_write_pause_and_external_cancel(app, monkeypatch, mode):
    """准入落盘等待期间总暂停 / 外部取消：仍 queued 时不得开跑；暂停记 cancelled/paused 并接续，取消保持取消语义。"""
    from pam.jobs import registry as jobs_registry

    mine = app.tasks.create("跟进对账", "对一下账", "daily@09:00", created_by="assistant")
    with app.db.write() as c:
        c.execute("UPDATE tasks SET enabled=0 WHERE job_id<>?", (mine["job_id"],))
    due_now(app, mine["job_id"])
    sch = mk(app, Scheduler)
    got = sch.claim()
    assert len(got) == 1
    rid = got[0]
    gkey = f"sched:{mine['job_id']}"
    release = asyncio.Event()
    entered = asyncio.Event()
    calls = []

    async def fake_execute(task, trigger, run_id, *_args, **_kwargs):
        calls.append((task.get("job_id"), trigger, run_id))
        return "做完了", None

    monkeypatch.setattr(app.tasks, "_execute", fake_execute)
    orig_await_writes = jobs_registry._await_writes
    hit = {"fired": False}

    async def wrapped_await_writes(writes):
        if not hit["fired"] and rid in app.tasks._gate_users.get(gkey, ()):
            hit["fired"] = True
            writes.append(asyncio.create_task(release.wait()))
            entered.set()
        await orig_await_writes(writes)

    monkeypatch.setattr(jobs_registry, "_await_writes", wrapped_await_writes)
    tk = asyncio.create_task(sch._run(rid))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert app.db.one("SELECT status FROM task_runs WHERE run_id=?", (rid,))["status"] == "queued"
        if mode == "pause":
            app.background.set_paused(True)
        elif mode == "external":
            tk.cancel()
        else:
            app.background.set_paused(True)
            app.tasks.stop_run(rid)
    finally:
        release.set()

    if mode == "pause":
        await asyncio.wait_for(tk, 5)
        run = app.db.one("SELECT * FROM task_runs WHERE run_id=?", (rid,))
        assert (run["status"], run["error"]) == ("cancelled", PAUSED)
        children = app.db.all("SELECT * FROM task_runs WHERE continues_run_id=?", (rid,))
        assert len(children) == 1
        child = children[0]
        assert (child["status"], child["trigger"]) == ("queued", "interrupted")
        assert run["attempt"] == 1 and child["attempt"] == run["attempt"]
    else:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(tk, 5)
        run = app.db.one("SELECT * FROM task_runs WHERE run_id=?", (rid,))
        if mode == "external":
            assert run["status"] == "queued"
        else:
            assert (run["status"], run["error"]) == ("cancelled", "stopped")
        assert app.db.all("SELECT * FROM task_runs WHERE continues_run_id=?", (rid,)) == []

    assert calls == []
    assert app.tasks.run_tasks == {}
    assert app.tasks._gate_users == {}
    assert sch.jobs == {} and sch.halting == set()


@pytest.mark.parametrize("mode", ["pause", "pause_then_user", "pause_then_external"])
async def test_running_pause_does_not_swallow_stop(app, monkeypatch, mode):
    """运行中收到总暂停 / 紧接着用户停止 / 外部取消：暂停按原行为收工并接续，后两种保持取消语义不接续；重复暂停不重复 cancel。"""
    mine = app.tasks.create("跟进对账", "对一下账", "daily@09:00", created_by="assistant")
    with app.db.write() as c:
        c.execute("UPDATE tasks SET enabled=0 WHERE job_id<>?", (mine["job_id"],))
    due_now(app, mine["job_id"])
    sch = mk(app, Scheduler)
    got = sch.claim()
    assert len(got) == 1
    rid = got[0]
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def fake_execute(task, trigger, run_id, *_args, **_kwargs):
        calls.append((task.get("job_id"), trigger, run_id))
        entered.set()
        await asyncio.wait_for(release.wait(), 5)
        return "做完了", None

    monkeypatch.setattr(app.tasks, "_execute", fake_execute)
    tk = asyncio.create_task(sch._run(rid))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert app.db.one("SELECT status FROM task_runs WHERE run_id=?", (rid,))["status"] == "running"
        app.background.set_paused(True)
        if mode == "pause":
            assert sch.halt() == []
            assert tk.cancelling() == 1
        elif mode == "pause_then_user":
            app.tasks.stop_run(rid)
        else:
            tk.cancel()
    finally:
        release.set()

    assert calls == [(mine["job_id"], "scheduled", rid)]
    if mode == "pause":
        await asyncio.wait_for(tk, 5)
        assert tk.cancelling() == 0
        run = app.db.one("SELECT * FROM task_runs WHERE run_id=?", (rid,))
        assert (run["status"], run["error"]) == ("cancelled", PAUSED)
        children = app.db.all("SELECT * FROM task_runs WHERE continues_run_id=?", (rid,))
        assert len(children) == 1
        assert (children[0]["status"], children[0]["trigger"]) == ("queued", "interrupted")
    else:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(tk, 5)
        run = app.db.one("SELECT * FROM task_runs WHERE run_id=?", (rid,))
        assert run["status"] == "cancelled"
        assert run["error"] == ("stopped" if mode == "pause_then_user" else "cancelled")
        assert app.db.all("SELECT * FROM task_runs WHERE continues_run_id=?", (rid,)) == []
    assert app.tasks.run_tasks == {}
    assert app.tasks._gate_users == {}
    assert sch.jobs == {} and sch.halting == set()


async def test_pause_during_committed_registry_writes_preserves_success(app, monkeypatch):
    """已提交 succeeded 后在等登记表快照落盘期间收到总暂停：不推翻成功、不接续、不重跑。"""
    from pam.jobs import registry as jobs_registry

    mine = app.tasks.create("跟进对账", "对一下账", "daily@09:00", created_by="assistant")
    with app.db.write() as c:
        c.execute("UPDATE tasks SET enabled=0 WHERE job_id<>?", (mine["job_id"],))
    due_now(app, mine["job_id"])
    sch = mk(app, Scheduler)
    got = sch.claim()
    assert len(got) == 1
    rid = got[0]
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def fake_execute(task, trigger, run_id, *_args, **_kwargs):
        calls.append((task.get("job_id"), trigger, run_id))
        return "做完了", None

    monkeypatch.setattr(app.tasks, "_execute", fake_execute)
    orig_await_writes = jobs_registry._await_writes
    hit = {"fired": False}

    async def wrapped_await_writes(writes):
        row = app.db.one("SELECT status FROM task_runs WHERE run_id=?", (rid,))
        if not hit["fired"] and row is not None and row["status"] == "succeeded":
            hit["fired"] = True
            writes.append(asyncio.create_task(release.wait()))
            entered.set()
        await orig_await_writes(writes)

    monkeypatch.setattr(jobs_registry, "_await_writes", wrapped_await_writes)
    tk = asyncio.create_task(sch._run(rid))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert hit["fired"]
        app.background.set_paused(True)
    finally:
        release.set()
        await asyncio.wait_for(tk, 5)

    assert calls == [(mine["job_id"], "scheduled", rid)]
    run = app.db.one("SELECT * FROM task_runs WHERE run_id=?", (rid,))
    assert (run["status"], run["error"]) == ("succeeded", None)
    assert app.db.all("SELECT * FROM task_runs WHERE continues_run_id=?", (rid,)) == []
    assert tk.cancelling() == 0
    assert app.tasks.run_tasks == {}
    assert app.tasks._gate_users == {}
    assert sch.jobs == {} and sch.halting == set()
