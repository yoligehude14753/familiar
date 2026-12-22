# 块1 收尾（B1b）：R5 指出的 4 条实质缺口，一条一个用例组（每条先复现缺陷、再锁住修好之后的行为）。
#   ① claim..bind 窗口里的 cancel：freeze.wait 不是 cancel_event 的等待点 → 回执 True、stop_how 已落库，回合却挂在 freeze 上，
#      放开后才按已停止收尾；冻结期间端上既没有 turn_done 也看不出停了（数据导入 / 重置可以冻结几分钟）。
#   ② turn_recovery._concluded 的 settled 为空时跳过时间比较：库里任意一条历史「按了停止但没走完收尾」的行，
#      都会把「没有账本行」的那一轮判成已结论 → 零续跑。
#   ③ finish 在 _settle_turn 之前落库：正常关停时账本记 cancelled、对外（重启后补的 turn_done）报 interrupted；
#      收尾里存储故障把 state 改成 error 时账本仍是 done。
#   ④ 忙的时候 status_of 只认本轮卡 / detached：parked 卡（later.parked_at）与手机任务卡（turn_id = run_id）
#      都不再点亮 needs_approval，并发场景下「有卡等你点」的提示消失。
# 跑：cd core && .venv/bin/python -m pytest tests/test_b1b_turn_fix.py -q
from __future__ import annotations

import asyncio
import json
import sqlite3
import time

import pytest

from pam.app import App
from pam.store.db import now
from pam.store.events import DELTA_MESSAGE_START
from pam.turn.turn_prompt import ORIGIN_SPECS

from conftest import close_app


# ---------------------------------------------------------------- 夹具 / 小工具

@pytest.fixture
def restart(app, fake_llm):
    """重启：同一个数据目录再开一个 App（同 test_b1_turn_state 的做法）。"""
    opened = []

    def go() -> App:
        from pam.runtime import shutdown

        shutdown.reset()
        a = App(app.cfg, llm=fake_llm)
        a.init()
        opened.append(a)
        return a

    yield go
    for a in opened:
        close_app(a)


def turn_rows(app: App, sid: str) -> list[dict]:
    return app.db.all("SELECT * FROM turns WHERE session_id=? ORDER BY created_at, rowid", (sid,))


def turn_dones(a: App, sid: str) -> list[dict]:
    rows = a.db.all("SELECT payload FROM events WHERE type=? ORDER BY seq", ("delta.turn_done",))
    return [p for p in (json.loads(r["payload"]) for r in rows) if p.get("session_id") == sid]


def add_card(app: App, sid: str, turn_id: str | None, *, detached: int = 0, later: dict | None = None, approval_id: str | None = None) -> str:
    """造一张待批卡（只造库里那一行：这里要的是「哪张卡算在等你」，不是卡长什么样）。"""
    aid = approval_id or f"apr_{turn_id or 'x'}_{detached}"
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,reason,created_at,turn_id,detached,later)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (aid, "message.send", json.dumps({"to": "a@example.com", "text": "报价单"}), "{}", "chat", sid, "pending", "发邮件给他",
                   now(), turn_id, detached, json.dumps(later) if later else None))
    return aid


def add_subagent_card(app: App, sid: str, *, worker: str, turn_id: str, approval_id: str) -> str:
    """造一张子任务送审的卡：origin='subagent'，卡记在他看得见的父对话（sid）上，source_session_id 是那个看不见的执行会话。"""
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,reason,created_at,turn_id,detached,source_session_id)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,0,?)",
                  (approval_id, "message.send", json.dumps({"to": "a@example.com", "text": "报价单"}), "{}", "subagent", sid, "pending",
                   "子任务要发邮件", now(), turn_id, worker))
    return approval_id


def add_subagent_row(app: App, agent_id: str, worker: str, *, parent: str, status: str = "running") -> str:
    """造一件子任务的账（subagents 行：真派子任务时 app.subagents.spawn 写的就是这一行）。"""
    app.subagents.put({"agent_id": agent_id, "parent_session_id": parent, "session_id": worker, "depth": 1,
                       "title": "查资料", "task": "查资料", "status": status})
    return agent_id


def add_phone_run(app: App, run_id: str, sid: str, status: str = "running") -> str:
    """造一件手机任务的账（approvals.turn_id 就是它的 run_id：卡出在他看得见的会话上）。"""
    with app.db.write() as c:
        c.execute("INSERT INTO phone_runs(run_id,node_id,session_id,origin,goal,status,started_at,updated_at)"
                  " VALUES(?,?,?,?,?,?,?,?)", (run_id, "node_1", sid, "chat", "订明天的机票", status, now(), now()))
    return run_id


async def until(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "等不到条件成立"
        await asyncio.sleep(0.01)


def blocking_llm(fake_llm):
    """让这一轮停在模型调用上（回到事件循环里，cancel / status_of 都能插进去）。"""
    started, release = asyncio.Event(), asyncio.Event()

    async def hook(msgs):
        started.set()
        await release.wait()

    fake_llm.hook = hook
    return started, release


# ---------------------------------------------------------------- ① freeze 窗口里的 cancel

async def test_cancel_while_frozen_settles_at_once_and_emits_turn_done(app, fake_llm):
    """反例（R5-①）：冻结中点停止。回执 True、stop_how 当场落库，但回合一直挂在 freeze.wait 上——
    放开之后才收尾，端上在冻结的这几分钟里既没有 turn_done 也看不出停了。
    现在：freeze 与 cancel_event 一起等，停止先到就立刻走「已停止」收尾，一步都不跑。"""
    fake_llm.push("冻结放开之后也不该跑")
    async with app.freeze.hold("import"):
        t = asyncio.create_task(app.agent.run_turn("你好", session_id="main"))
        await until(lambda: app.agent.busy("main"))
        assert app.agent.turns.task("main") is None  # 正是 claim..bind 之间那一段窗口
        assert app.agent.cancel("main", how="user") is True
        await until(lambda: not app.agent.busy("main"), 2.0)  # 不再挂在 freeze 上
        done = turn_dones(app, "main")
        assert done and done[-1]["status"] == "cancelled" and done[-1]["how"] == "user"
        res = await asyncio.wait_for(t, 5)
        assert res["status"] == "cancelled"
    assert fake_llm.calls == []  # 模型一步都没跑
    row = turn_rows(app, "main")[-1]
    assert row["status"] == "cancelled" and row["stop_how"] == "user" and row["settled_at"]


async def test_a_turn_still_waits_for_the_freeze_when_nobody_stops_it(app, fake_llm):
    """对照：没人按停止时照旧等放开（修 ① 不是把冻结绕过去），放开之后正常跑。"""
    fake_llm.push("放开之后照常跑")
    async with app.freeze.hold("import"):
        t = asyncio.create_task(app.agent.run_turn("你好", session_id="main"))
        await until(lambda: app.agent.busy("main"))
        for _ in range(20):
            await asyncio.sleep(0.01)
        assert app.agent.busy("main") is True and fake_llm.calls == []
    res = await asyncio.wait_for(t, 10)
    assert res["status"] == "done" and fake_llm.calls


# ---------------------------------------------------------------- ② _concluded：settled 为空的停止行

async def test_a_stale_unsettled_stop_row_does_not_conclude_a_later_turn(app):
    """反例（R5-②）：库里留着一条 600 秒前「按了停止、收尾没走完」的行（进程在 finish 之前被杀）。
    这一轮自己在 turns 里没有行，旧代码照样判「已结论」→ 零续跑。现在要拿这一轮的话去认这张行是不是它的。"""
    rec = app.agent.recovery
    at = now()
    with app.db.write() as c:
        c.execute("INSERT INTO turns(turn_id,session_id,run_id,origin,status,stop_how,created_at,settled_at)"
                  " VALUES('turn_old','main','run_old','chat','running','user',?,NULL)", (at - 600,))
    assert rec.last_turn("main", before=at + 1.0)["turn_id"] == "turn_old"
    assert rec._concluded("main", at) is False  # 老代码 True
    assert rec._concluded("main", at - 700) is False  # 对照：before 早于旧行的 created_at，本来也查不到


async def test_the_stopped_turns_own_unsettled_row_still_concludes_it(app, fake_llm):
    """对照（C1-11 本身不能丢）：他按了停止、进程在收尾之前被杀，这一轮的行还在活态、他的话也不比它新 → 仍是已结论。
    认这张行的规则变了（要为「是这一轮的行」举证），但被否掉的活照样不许自己又跑一遍。"""
    sid = app.session_store.new_session("side", title="写邮件")
    app.session_store.add_message(sid, "user", "把这封邮件发给老王")
    at = now()
    with app.db.write() as c:
        c.execute("INSERT INTO turns(turn_id,session_id,run_id,input_message_id,origin,status,stop_how,created_at)"
                  " VALUES('turn_stopped',?,?,'msg_u','chat','running','user',?)", (sid, "run_stopped", at))
    assert app.agent.recovery._concluded(sid, at + 1.0) is True


async def test_a_half_settled_row_is_not_taken_as_a_conclusion(app):
    """只有终态、没有 settled_at 的行是半截遗留（finish 一次写这两个）：它不证明这一轮有结论，不拿来拦续跑。"""
    at = now()
    with app.db.write() as c:
        c.execute("INSERT INTO turns(turn_id,session_id,run_id,origin,status,stop_how,created_at,settled_at)"
                  " VALUES('turn_half','main','run_half','chat','cancelled','user',?,NULL)", (at,))
    assert app.agent.recovery._concluded("main", at + 1.0) is False


async def test_restart_still_resumes_a_turn_that_only_has_an_old_stop_row_behind_it(app, fake_llm, restart):
    """端到端（R5-② 的后果）：历史遗留的停止行 + 这一轮真的被打断 → 重启照 R3-17 接着做，不被那行吞掉。"""
    sid = app.session_store.new_session("side", title="查机票")
    with app.db.write() as c:  # 上一轮留下的半截行（按了停止、收尾没走完）
        c.execute("INSERT INTO turns(turn_id,session_id,run_id,origin,status,stop_how,created_at,settled_at)"
                  " VALUES('turn_old',?,?,'chat','running','user',?,NULL)", (sid, "run_old", now() - 600))
    app.session_store.add_message(sid, "user", "查一下明天的机票")  # 这一轮的话：比那行新
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_a", "role": "assistant", "origin": "chat"})

    a2 = restart()
    assert a2.agent.recovery._restart.get(sid) in ("auto", "ask")  # 老代码：{}（判成已结论，零续跑）
    assert fake_llm.calls == []


# ---------------------------------------------------------------- ③ finish 与 turn_done 的终态分叉

async def test_storage_failure_at_settle_lands_in_the_ledger_as_error(app, fake_llm, monkeypatch):
    """反例（R5-③ 的后半）：收尾里存储写不进去 → state 改成 error、端上收到 turn_done{error}，
    账本却停在收尾开始那一刻的 done。现在账本补成 turn_done 报的同一个结论。"""
    fake_llm.push("好")
    monkeypatch.setattr(type(app.agent), "_close_out", lambda self, *a, **k: sqlite3.OperationalError("disk I/O error"))
    res = await app.agent.run_turn("你好", session_id="main")
    assert res["status"] == "error" and res.get("error_kind") == "storage"
    done = turn_dones(app, "main")
    assert done and done[-1]["status"] == "error" and done[-1]["error_kind"] == "storage"
    row = turn_rows(app, "main")[-1]
    assert row["status"] == "error"  # 老代码停在 done
    assert row["settled_at"]  # 收尾时刻仍是 finish 写的那个：补的只是终态


async def test_a_crash_at_settle_lands_in_the_ledger_as_error(app, fake_llm, monkeypatch):
    """同一条：收尾里非存储错误（照样把这一轮记成 error 报给端上）也不该让账本留着 done。"""
    fake_llm.push("好")

    def boom(self, *a, **k):
        raise RuntimeError("收尾崩了")

    monkeypatch.setattr(type(app.agent), "_close_out", boom)
    with pytest.raises(RuntimeError):
        await app.agent.run_turn("你好", session_id="main")
    assert turn_dones(app, "main")[-1]["status"] == "error"
    assert turn_rows(app, "main")[-1]["status"] == "error"


async def test_a_turn_cut_by_shutdown_is_recorded_as_interrupted(app, fake_llm):
    """反例（R5-③ 的前半）：正常关停取消的回合，收尾把它记成 interrupted（不发 turn_done、下次启动接着做），
    账本却写着 cancelled —— 重启后补的 turn_done{interrupted} 与账本各说一套。"""
    from pam.runtime import shutdown

    started, release = blocking_llm(fake_llm)
    t = asyncio.create_task(app.agent.run_turn("慢慢说", session_id="main"))
    await started.wait()
    shutdown.begin()  # 正常关停：shutdown.quiesce 立标记后取消在途回合
    app.agent.turns.task("main").cancel()
    release.set()
    res = await asyncio.wait_for(t, 5)
    assert res["status"] == "interrupted"
    row = turn_rows(app, "main")[-1]
    assert row["status"] == "interrupted"  # 老代码 cancelled
    assert turn_dones(app, "main") == []  # 关停打断不发 turn_done（R3-17）


# ---------------------------------------------------------------- ④ 忙时也要认 parked 卡 / 手机任务卡

async def test_a_parked_card_lights_needs_approval_while_the_session_is_busy(app, fake_llm):
    """反例（R5-④）：定时任务的卡等满留成「待你批准」（later.parked_at，end_turn 特意留着）。
    会话正忙时它不再点亮 needs_approval —— 提示消失，他以为没有要批的东西。"""
    started, release = blocking_llm(fake_llm)
    t = asyncio.create_task(app.agent.run_turn("新的一轮", session_id="main"))
    await started.wait()
    assert app.agent.status_of("main")["activity"] == "working"
    add_card(app, "main", "apr_parked_turn", later={"parked_at": now()}, approval_id="apr_parked")
    assert app.agent.status_of("main")["activity"] == "needs_approval"
    release.set()
    await asyncio.wait_for(t, 10)


async def test_a_phone_task_card_lights_needs_approval_while_the_session_is_busy(app, fake_llm):
    """同一条：手机任务在等一张卡（approvals.turn_id = 那件手机任务的 run_id，卡记在他看得见的会话上）。"""
    started, release = blocking_llm(fake_llm)
    t = asyncio.create_task(app.agent.run_turn("新的一轮", session_id="main"))
    await started.wait()
    add_phone_run(app, "prun_1", "main")
    add_card(app, "main", "prun_1", approval_id="apr_phone")
    assert app.agent.status_of("main")["activity"] == "needs_approval"
    release.set()
    await asyncio.wait_for(t, 10)


async def test_dead_cards_and_other_sessions_stay_out_while_busy(app, fake_llm):
    """收窄（别把 C1-08 又打开）：忙的时候只算这个会话的有主卡 ——
    上一轮留下的死卡、已结束的手机任务那张、别的会话的 parked 卡都不点亮。"""
    started, release = blocking_llm(fake_llm)
    add_card(app, app.session_store.new_session("side", title="别处"), "turn_elsewhere",
             later={"parked_at": now()}, approval_id="apr_elsewhere")  # 别的会话的 parked 卡
    t = asyncio.create_task(app.agent.run_turn("新的一轮", session_id="main"))
    await started.wait()
    add_card(app, "main", "turn_long_gone", approval_id="apr_dead")  # 上一轮的死卡
    add_phone_run(app, "prun_done", "main", status="succeeded")
    add_card(app, "main", "prun_done", approval_id="apr_phone_done")  # 已经做完的手机任务
    assert app.agent.status_of("main")["activity"] == "working"
    release.set()
    await asyncio.wait_for(t, 10)


# ---------------------------------------------------------------- ④ 续：子任务来源的卡（B1b 追补，lead 定的口径）

async def test_a_live_subtask_card_lights_needs_approval_when_the_parent_is_idle(app):
    """子任务 / 工作流步骤送审的卡记在父对话上：父对话没在回复时，只要那件子任务还在做（subagents 账没到头）就亮「等你确认」。
    子任务一结束，同一张卡立刻不再点亮——死卡不钉下一个回合（C1-08 没被打开）。"""
    side = app.session_store.new_session("side", title="旁聊")
    worker = app.session_store.new_session("subagent", parent_id=side, depth=1)
    add_subagent_row(app, "sub_live", worker, parent=side, status="running")
    add_subagent_card(app, side, worker=worker, turn_id="turn_sub", approval_id="apr_sub_live")
    assert app.agent.status_of(side)["activity"] == "needs_approval"
    app.subagents.patch("sub_live", status="succeeded")
    assert app.agent.status_of(side)["activity"] == "idle"


async def test_a_live_subtask_turn_card_lights_needs_approval(app):
    """另一本账同样算：那件子任务的回合账（turns）还在 claimed / running → 卡是活的（口径里的「按 turns.run_id」）。"""
    side = app.session_store.new_session("side", title="旁聊")
    worker = app.session_store.new_session("subagent", parent_id=side, depth=1)
    with app.db.write() as c:
        c.execute("INSERT INTO turns(turn_id,session_id,run_id,origin,status,created_at) VALUES('turn_sub',?,?,'subagent','running',?)",
                  (worker, "run_sub", now()))
    add_subagent_card(app, side, worker=worker, turn_id="turn_sub", approval_id="apr_sub_turn")
    assert app.agent.status_of(side)["activity"] == "needs_approval"
    with app.db.write() as c:  # 那件子任务收尾了（回合账到终态）
        c.execute("UPDATE turns SET status='done', settled_at=? WHERE turn_id='turn_sub'", (now(),))
    assert app.agent.status_of(side)["activity"] == "idle"


async def test_a_finished_subtask_card_lights_nothing_busy_or_idle(app, fake_llm):
    """死子任务卡（子任务账与回合账都到终态）两处都不点亮：空闲是 idle，这个会话正忙时也只是 working。"""
    side = app.session_store.new_session("side", title="旁聊")
    worker = app.session_store.new_session("subagent", parent_id=side, depth=1)
    add_subagent_row(app, "sub_done", worker, parent=side, status="succeeded")
    add_subagent_card(app, side, worker=worker, turn_id="turn_gone", approval_id="apr_sub_dead")
    assert app.agent.status_of(side)["activity"] == "idle"

    started, release = blocking_llm(fake_llm)
    t = asyncio.create_task(app.agent.run_turn("新的一轮", session_id=side))
    await started.wait()
    assert app.agent.status_of(side)["activity"] == "working"
    release.set()
    await asyncio.wait_for(t, 10)


# ---------------------------------------------------------------- 注册表照旧（这 4 条没动来源声明）

def test_origin_specs_unchanged_by_this_block():
    for origin, spec in ORIGIN_SPECS.items():
        assert isinstance(spec.visible, bool) and isinstance(spec.buffered, bool) and isinstance(spec.recoverable, bool), origin
