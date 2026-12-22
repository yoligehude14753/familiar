# 系统发起的接续不进第 1、2 档（用户 11-13「系统的或者说 app 主动发起的任务优先级都低，都低于用户的，在 3 以下」）：
# 重启 / 交接后替被打断的那一轮接着做（agent.recovery.run_restart_resume、hybrid._recover_interrupted / _resume_cloud、子任务重启续跑）
# 照那一轮的档排——用户的仍是 1、2 档，主动链路的仍是第 3 档；重启后接回 / 照旧排的手机任务恢复派它那一轮的档。
# 跑：uv run pytest tests/test_system_tier_cap.py
# ruff: noqa: F811  on 是从 test_phone_center 借来的 fixture
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import json

from test_phone_center import NEW, Phone, done, drain, on, rpc, use  # noqa: F401  on 是 fixture
from test_phone_waits_restart import LatePhone

from pam.model import model_gate as mg
from pam.phone import phone_tasks, phone_use
from pam.base.tool_api import ToolContext


def _sid(app):
    return app.session_store.new_session("side", title="t")


# ---------- a：接续回合的档位 ----------
def test_resume_tier_follows_the_interrupted_turn(app):
    ag = app.agent
    user = _sid(app)
    ag.app.session_store.add_message(user, "user", "帮我查下明天的会", meta={"origin": "chat", "tier": mg.USER})
    assert ag.recovery.resume_tier(user) == mg.USER  # 用户当面的仍是第 1 档

    pro = _sid(app)
    ag.app.session_store.add_message(pro, "user", "快递到了", meta={"origin": "proactive", "tier": mg.PROACTIVE, "hidden": True})
    assert ag.recovery.resume_tier(pro) == mg.PROACTIVE  # 主动链路的仍是第 3 档，不被接续回合的默认来源 chat 抬成当面

    remind = _sid(app)
    ag.app.session_store.add_message(remind, "user", "提醒他交房租", meta={"origin": "proactive", "tier": mg.DELEGATED, "hidden": True})
    assert ag.recovery.resume_tier(remind) == mg.DELEGATED  # 答应过的提醒（交办）照旧，不降档


def test_resume_tier_legacy_rows_without_tier(app):
    ag = app.agent
    old_user = _sid(app)
    ag.app.session_store.add_message(old_user, "user", "你好", meta={"origin": "chat"})
    ag.app.session_store.add_message(old_user, "user", "工作流做完了", meta={"origin": "workflow_done", "hidden": True})  # 插进来的交回通知不顶替他那一轮
    assert ag.recovery.resume_tier(old_user) == mg.USER
    old_sched = _sid(app)
    ag.app.session_store.add_message(old_sched, "user", "每天八点汇总", meta={"origin": "schedule", "hidden": True})
    assert ag.recovery.resume_tier(old_sched) == mg.SCHEDULED
    old_hook = _sid(app)
    ag.app.session_store.add_message(old_hook, "user", "事件", meta={"origin": "proactive_work", "hidden": True})
    assert ag.recovery.resume_tier(old_hook) not in (mg.USER, mg.DELEGATED)
    assert ag.recovery.resume_tier(_sid(app)) == mg.DELEGATED  # 一条输入都没有：按交办（不往 1 档抬）


def test_resume_tier_prefers_newer_tagged_turn_and_chains(app):
    ag = app.agent
    sid = _sid(app)
    ag.app.session_store.add_message(sid, "user", "早先他问的", meta={"origin": "chat", "tier": mg.USER})
    ag.app.session_store.add_message(sid, "user", "主动核实", meta={"origin": "proactive_work", "tier": mg.PROACTIVE, "hidden": True})
    assert ag.recovery.resume_tier(sid) == mg.PROACTIVE
    ag.app.session_store.add_message(sid, "user", "接着做", meta={"origin": "chat", "tier": mg.PROACTIVE, "hidden": True, "restart_resume": True})
    assert ag.recovery.resume_tier(sid) == mg.PROACTIVE  # 接续回合被再次打断：一直沿用
    ag.app.session_store.add_message(sid, "user", "先别做了", meta={"origin": "chat"})  # 他又开口（排着、还没开轮）：按他的
    assert ag.recovery.resume_tier(sid) == mg.USER


async def test_turn_records_its_tier_on_the_input(app):
    sid = _sid(app)
    await app.agent.run_turn("你好", session_id=sid)
    await app.agent.run_turn("快递到了", session_id=sid, origin="proactive", hidden_input=True, buffered=True, tier=mg.PROACTIVE)
    metas = [r["meta"] for r in app.db.all("SELECT json(meta) AS meta FROM messages WHERE session_id=? AND role='user' ORDER BY created_at", (sid,))]
    tiers = [(json.loads(m).get("origin"), json.loads(m).get("tier")) for m in metas]
    assert ("chat", mg.USER) in tiers and ("proactive", mg.PROACTIVE) in tiers
    assert app.agent.recovery.resume_tier(sid) == mg.PROACTIVE


async def test_restart_resume_passes_the_tier_not_user(app, monkeypatch):
    ag = app.agent
    sid = _sid(app)
    ag.app.session_store.add_message(sid, "user", "主动核实", meta={"origin": "proactive_work", "tier": mg.PROACTIVE, "hidden": True})
    seen = {}

    async def spy(text, **kw):
        seen.update(kw)
        return {"status": "done", "text": "", "message_ids": []}

    monkeypatch.setattr(ag, "run_turn", spy)
    await ag.recovery.run_restart_resume(sid)
    assert seen["origin"] == "chat" and seen["tier"] == mg.PROACTIVE  # 来源不动（审批照旧），档位照原回合
    assert mg.turn_priority(seen["origin"], tier=seen["tier"]) == mg.PROACTIVE


# ---------- b：重启后接回 / 照旧排的手机任务 ----------
def _ledger(app, rid, origin, tier, token):
    params = {"goal": "美团买水", "run_id": rid, **({phone_use.TIER_KEY: tier} if tier is not None else {})}
    phone_tasks.record(app, rid, "phone-1", "main", origin, "美团买水", "美团", params=params)
    phone_tasks.update(app, rid, token=token, step=2, last="打开美团")
    assert phone_tasks.interrupt_stale(app) == 1


async def test_dispatch_records_tier_but_phone_never_sees_it(on, monkeypatch):
    seen = []

    async def task(ph, params):
        seen.append(dict(params))
        return done()

    monkeypatch.setattr(on, "nodes", Phone(rpc(on), {"美团": task}))
    with mg.level(mg.PROACTIVE):  # 派它那一轮在第 3 档（phone_use 里 run.tier = PRIORITY.get()）
        await use(on)(on, ToolContext(session_id="main", origin="proactive_work", turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团买水"})
    await drain()
    row = on.db.one("SELECT params FROM phone_runs ORDER BY started_at DESC LIMIT 1")
    assert json.loads(row["params"])[phone_use.TIER_KEY] == mg.PROACTIVE
    assert seen and phone_use.TIER_KEY not in seen[0]


async def test_reclaimed_phone_run_gets_its_tier_back(on, monkeypatch):
    ph = LatePhone(rpc(on), {})
    monkeypatch.setattr(on, "nodes", ph)
    _ledger(on, "prun_p1", "proactive_work", mg.PROACTIVE, "tok-p1")
    ph.running["prun_p1"] = 3
    await phone_use.recover(on, "phone-1", set(NEW))
    run = phone_use._by_id("prun_p1")
    assert run is not None and run.adopted
    assert run.tier == mg.PROACTIVE and run.gate_tier == mg.PROACTIVE and run.background  # 主动链路派的回第 3 档，手机上仍让路


async def test_reclaimed_user_phone_run_stays_delegated(on, monkeypatch):
    ph = LatePhone(rpc(on), {})
    monkeypatch.setattr(on, "nodes", ph)
    _ledger(on, "prun_u1", "chat", mg.USER, "tok-u1")
    ph.running["prun_u1"] = 3
    await phone_use.recover(on, "phone-1", set(NEW))
    run = phone_use._by_id("prun_u1")
    assert run is not None and run.gate_tier == mg.DELEGATED and not run.background  # 他交办的回第 2 档


def test_saved_tier_is_popped_and_legacy_falls_back():
    p = {"goal": "g", phone_use.TIER_KEY: mg.PROACTIVE}
    assert phone_use._saved_tier(p) == mg.PROACTIVE and phone_use.TIER_KEY not in p
    assert phone_use._saved_tier({"goal": "g"}) is None
    assert phone_use._saved_tier({phone_use.TIER_KEY: True}) is None
    legacy = phone_use.Run(token="t", run_id="r", node_id="n", goal="g", ctx=ToolContext(session_id="s", origin="proactive_work", turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    assert legacy.gate_tier == mg.IDLE  # 旧账没记档位：照旧按来源兜底（不升不降）

# ---------- 交回回合：谁派的跟谁（用户 11-13 拍板） ----------
def _proc(app, sid, tier, pid):
    item = {"session_id": sid, "command": "echo hi", "cwd": "", "pid": None, "started_at": 1.0, "finished_at": 2.0, "status": "finished",
            "result": {"exit_code": 0, "output": "hi"}, "delivered": False, "buf": bytearray(), "total": 0, "polled": 0, "exit_code": 0,
            "stdin_open": False, "proc_id": pid, "tier": tier}
    app.procs.items[pid] = item
    return item


async def _handoff_tier_of(app, monkeypatch, sid):
    seen = {}

    async def spy(text, **kw):
        seen.update(kw)
        return {"status": "nothing_to_do", "text": "", "message_ids": []}

    monkeypatch.setattr(app.agent, "run_turn", spy)
    await app.agent.recovery.run_handoff(sid)
    assert seen["origin"] == "handoff"  # 来源不动（审批、在不在场照旧），只给档位
    return seen["tier"]


async def test_handoff_of_system_dispatched_work_is_tier3(app, monkeypatch):
    sid = _sid(app)
    _proc(app, sid, mg.PROACTIVE, "proc_sys")  # 主动链路那一轮派的后台命令
    assert await _handoff_tier_of(app, monkeypatch, sid) == mg.PROACTIVE
    sid2 = _sid(app)
    _proc(app, sid2, mg.IDLE, "proc_idle")  # 闲时档派的：交回也只到第 3 档（不掉回闲时，也不进 1、2 档）
    assert await _handoff_tier_of(app, monkeypatch, sid2) == mg.PROACTIVE


async def test_handoff_of_user_dispatched_work_stays_delegated(app, monkeypatch):
    sid = _sid(app)
    _proc(app, sid, mg.USER, "proc_user")  # 他当面那一轮派的
    assert await _handoff_tier_of(app, monkeypatch, sid) == mg.DELEGATED  # 交回上限交办，不算当面
    sid2 = _sid(app)
    _proc(app, sid2, None, "proc_old")  # 重启前派的、没记档位：按交办，不降档
    assert await _handoff_tier_of(app, monkeypatch, sid2) == mg.DELEGATED


async def test_handoff_mixed_batch_takes_the_higher(app, monkeypatch):
    sid = _sid(app)
    _proc(app, sid, mg.PROACTIVE, "proc_a")
    _proc(app, sid, mg.DELEGATED, "proc_b")
    assert await _handoff_tier_of(app, monkeypatch, sid) == mg.DELEGATED
    # 子任务（看它会话里输入记的档）+ 手机任务（Run.tier）混合
    ag = app.agent
    sub = _sid(app)
    ag.app.session_store.add_message(sub, "user", "[子任务] 查一下", meta={"origin": "subagent", "tier": mg.PROACTIVE})
    run = phone_use.Run(token="t", run_id="r", node_id="n", goal="g", ctx=ToolContext(session_id="s", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, tier=mg.USER, params={})
    from pam.base import handoff

    subs, phones = handoff.source(app, "subagent"), handoff.source(app, "phone")
    assert ag.recovery.handoff_tier([handoff.Entry(subs, {"session_id": sub})]) == mg.PROACTIVE
    assert ag.recovery.handoff_tier([handoff.Entry(subs, {"session_id": sub}), handoff.Entry(phones, {"id": "r#1", "run": run})]) == mg.DELEGATED
    from pam.jobs import origins

    assert origins.handoff_tier([]) == mg.DELEGATED and origins.handoff_tier([mg.GOAL, mg.EVENT]) == mg.PROACTIVE


def test_workflow_handoff_follows_dispatcher(app):
    def row(rid, tier):
        meta = {"name": "w", **({"dispatch_tier": tier} if tier is not None else {})}
        with app.db.write() as c:
            c.execute("INSERT INTO wf_runs(run_id,session_id,name,script_sha,script_path,created_at,meta) VALUES(?,?,?,?,?,?,?)",
                      (rid, "main", "w", "sha", "p", 1.0, json.dumps(meta)))

    row("wfr_sys", mg.PROACTIVE)
    row("wfr_user", mg.USER)
    row("wfr_old", None)
    wf = app.workflows
    assert (wf.dispatch_tier("wfr_sys"), wf.dispatch_tier("wfr_user"), wf.dispatch_tier("wfr_old")) == (mg.PROACTIVE, mg.DELEGATED, mg.DELEGATED)
