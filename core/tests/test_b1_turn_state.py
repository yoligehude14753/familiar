# 块1（B1）：回合生命周期单一状态机。跑：cd core && .venv/bin/python -m pytest tests/test_b1_turn_state.py -q
# 覆盖方案的 4 条验收：
#   ① claim 后立刻 cancel → stopped=True，且这一轮一步都不跑（老代码：busy=True 而 task=None → 返回 False、停止被 kv 清空抹掉）；
#   ② 取消后模拟强杀重启 → 零续跑（stop_how 在按下的那一刻就落库，恢复只读 turns 表）；
#   ③ inspiration 不点亮 working，也不让 user_busy() 为真（ORIGIN_SPECS 声明 visible=False）；
#   ④ 上一轮的死卡不把下一轮钉成 needs_approval（卡绑 turn_id，收尾统一收口）。
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass

import pytest

from pam.app import App
from pam.store.db import DB, now
from pam.store.events import DELTA_MESSAGE_START, DELTA_TURN_DONE
from pam.turn.turn_prompt import ORIGIN_SPECS, UnknownOrigin, origin_spec

from conftest import close_app


# ---------------------------------------------------------------- 夹具 / 小工具

@dataclass
class Barrier:
    """让这一轮停在「已经 claim、任务还没绑上」的窗口里（_card_and_venue 之前有一个 await）。"""

    entered: asyncio.Event
    release: asyncio.Event

    @classmethod
    def make(cls) -> "Barrier":
        return cls(asyncio.Event(), asyncio.Event())


@pytest.fixture
def block_venue(app, monkeypatch):
    """把 _card_and_venue（开轮里 claim→bind 之间唯一的 await）换成先等放行：这样 cancel 必定落在窗口里。"""

    def install() -> Barrier:
        b = Barrier.make()

        async def blocked(*a, **k):
            b.entered.set()
            await b.release.wait()
            return None

        monkeypatch.setattr(type(app.agent), "_card_and_venue", blocked)
        return b

    return install


@pytest.fixture
def restart(app, fake_llm):
    """重启：同一个数据目录再开一个 App（同 test_shutdown_restart 的做法）。"""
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
    rows = a.db.all("SELECT payload FROM events WHERE type=? ORDER BY seq", (DELTA_TURN_DONE,))
    return [p for p in (json.loads(r["payload"]) for r in rows) if p.get("session_id") == sid]


def add_card(app: App, sid: str, turn_id: str | None, *, detached: int = 0, approval_id: str | None = None) -> str:
    """造一张待批卡（只造库里那一行：这一轮要的是「卡属于哪一轮」这条生命周期，不是卡长什么样）。"""
    aid = approval_id or f"apr_{turn_id or 'x'}_{detached}"
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,reason,created_at,turn_id,detached)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  (aid, "message.send", json.dumps({"to": "a@example.com", "text": "报价单"}), "{}", "chat", sid, "pending", "发邮件给他", now(), turn_id, detached))
    return aid


def card_status(app: App, aid: str) -> dict:
    return app.db.one("SELECT status, decision, decided_by FROM approvals WHERE approval_id=?", (aid,))


async def until(predicate, timeout: float = 5.0) -> None:
    import time

    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "等不到条件成立"
        await asyncio.sleep(0.01)


# ---------------------------------------------------------------- ① 账本本身：claim / bind / finish / cancel

async def test_turns_ledger_follows_claim_bind_finish(app, fake_llm):
    """turns 是唯一权威账本：claim 写 claimed、bind 写 running（补输入与来源）、finish 写终态与收尾时刻。"""
    fake_llm.push("好的")
    await app.agent.run_turn("你好", session_id="main", input_message_id=None)
    rows = turn_rows(app, "main")
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "done" and row["settled_at"] and row["stop_how"] is None
    assert row["origin"] == "chat" and row["run_id"].startswith("run_")


async def test_turns_table_is_created_idempotently_on_an_old_db(app):
    """幂等迁移：老库里没有 turns，开一次库就建好（SCHEMA 里的 CREATE TABLE IF NOT EXISTS + 索引）；再开一次不动数据。"""
    path = app.cfg.db_path
    with app.db.write() as c:
        c.execute("DROP TABLE turns")
    assert app.db.one("SELECT 1 AS x FROM sqlite_master WHERE type='table' AND name='turns'") is None
    again = DB(path)
    try:
        assert again.one("SELECT 1 AS x FROM sqlite_master WHERE type='table' AND name='turns'")
        idx = {r["name"] for r in again.all("PRAGMA index_list(turns)")}
        assert {"ix_turns_session", "ix_turns_active"} <= idx
        with again.write() as c:
            c.execute("INSERT INTO turns(turn_id,session_id,run_id,origin,status,created_at) VALUES('turn_keep','main','run_1','chat','done',?)", (now(),))
    finally:
        again.close()
    third = DB(path)  # 再开一次：表还在，行还在（没被重建 / 清空）
    try:
        assert third.one("SELECT status FROM turns WHERE turn_id='turn_keep'")["status"] == "done"
    finally:
        third.close()


# ---------------------------------------------------------------- ② claim 后立刻 cancel

async def test_cancel_between_claim_and_bind_stops_the_turn(app, fake_llm, block_venue):
    """反例 INV-C1-04：claim 之后、bind 之前点停止。
    老代码看 turns.task()（此刻 None）→ 落空 → 返回 False → 写的 kv stop:<sid> 又被 _open_turn 清掉 → 本轮照常跑完。
    现在：cancel_event 置位 + turns.stop_how 当场落库 → stopped=True，模型一步都不跑。"""
    b = block_venue()
    t = asyncio.create_task(app.agent.run_turn("慢慢说", session_id="main"))
    await b.entered.wait()
    assert app.agent.busy("main") is True
    assert app.agent.turns.task("main") is None  # 正是那段窗口
    assert app.agent.cancel("main", how="user") is True  # 老代码这里是 False
    assert app.agent.turns.cancelled("main") is True
    row = turn_rows(app, "main")[0]
    assert row["status"] in ("claimed", "running") and row["stop_how"] == "user"  # 按下那一刻就记账
    b.release.set()
    res = await asyncio.wait_for(t, 5)
    assert res["status"] == "cancelled"
    assert fake_llm.calls == []  # 这一轮一步都没跑
    done = turn_dones(app, "main")
    assert done and done[-1]["status"] == "cancelled" and done[-1]["how"] == "user"
    hist = turn_rows(app, "main")
    assert hist[-1]["status"] == "cancelled" and hist[-1]["stop_how"] == "user" and hist[-1]["settled_at"]
    assert app.db.kv_get("stop:main") is None  # 不再写 kv stop:<sid>（这条通道整条删了）


async def test_cancel_while_running_writes_stop_how_and_cancels_task(app, fake_llm):
    """已经绑上任务的那一路照旧立刻取消，只是停止来源现在同时落在账本上（不再只有内存 + kv）。"""
    started = asyncio.Event()

    async def hook(msgs):
        started.set()
        await asyncio.sleep(10)

    fake_llm.hook = hook
    t = asyncio.create_task(app.agent.run_turn("慢慢说", session_id="main"))
    await started.wait()
    assert app.agent.turns.task("main") is not None
    assert app.agent.cancel("main", how="user") is True
    res = await asyncio.wait_for(t, 5)
    assert res["status"] == "cancelled"
    row = turn_rows(app, "main")[-1]
    assert row["stop_how"] == "user" and row["status"] == "cancelled"


# ---------------------------------------------------------------- ③ 取消后强杀重启：零续跑

async def test_restart_does_not_resume_a_turn_the_user_stopped(app, fake_llm, restart):
    """反例 INV-C1-11：他按了停止，进程在收尾之前被杀（库里没有 turn_done、也没有停止汇报）。
    账本上 stop_how 已经落库 → 重启后既不自动续跑，也不写续跑说明、不问「接着做吗」。"""
    sid = app.session_store.new_session("side", title="写邮件")
    app.session_store.add_message(sid, "user", "把这封邮件发给老王")
    # 这一轮跑到一半被他停掉，收尾没走完进程就没了：turns 行还是 running，但 stop_how 已经在按下那一刻写进去了
    with app.db.write() as c:
        c.execute("INSERT INTO turns(turn_id,session_id,run_id,input_message_id,origin,status,stop_how,created_at)"
                  " VALUES('turn_stopped',?,?,?,'chat','running','user',?)", (sid, "run_stopped", "msg_u", now()))
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_a", "role": "assistant", "origin": "chat"})
    assert app.db.one("SELECT 1 AS x FROM events WHERE type=? AND json_extract(payload,'$.session_id')=?", (DELTA_MESSAGE_START, sid))

    a2 = restart()
    assert a2.agent.recovery._restart == {}  # 零续跑
    assert a2.agent.recovery.resume_after_restart()["resumed"] == []
    assert [d["status"] for d in turn_dones(a2, sid)][0] == "interrupted"  # 端上照常解挂
    assert a2.db.kv_get(f"resume:{sid}") is None  # 不写「接着做」的续跑说明
    assert fake_llm.calls == []  # 模型一次都没被叫


async def test_restart_still_resumes_a_turn_interrupted_by_shutdown(app, fake_llm, restart):
    """对照：关停打断的回合 stop_how 为空（不是他停的）→ 照 R3-17 接着做。
    证明 ② 里拦住续跑的是「他停过」，不是「账本里有行」。"""
    sid = app.session_store.new_session("side", title="查天气")
    app.session_store.add_message(sid, "user", "帮我查一下明天的天气")
    with app.db.write() as c:
        c.execute("INSERT INTO turns(turn_id,session_id,run_id,input_message_id,origin,status,created_at)"
                  " VALUES('turn_cut',?,?,?,'chat','cancelled',?)", (sid, "run_cut", "msg_u", now()))
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_a", "role": "assistant", "origin": "chat"})
    a2 = restart()
    assert a2.agent.recovery._restart.get(sid) in ("auto", "ask")


async def test_restart_does_not_redo_a_turn_that_already_concluded(app, fake_llm, restart):
    """账本说这一轮已经跑到自己的结论（done）：事件表缺 turn_done 也不重做一遍（重复动作比不续跑更糟）。"""
    sid = app.session_store.new_session("side", title="发报价")
    app.session_store.add_message(sid, "user", "把报价发出去")
    # 这一轮真的开了、也真的收了尾，只是 turn_done 那条事件没写进去：message_start 在收尾之前
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_a", "role": "assistant", "origin": "chat"})
    at = app.db.one("SELECT MAX(ts) AS t FROM events WHERE type=?", (DELTA_MESSAGE_START,))["t"]
    with app.db.write() as c:
        c.execute("INSERT INTO turns(turn_id,session_id,run_id,origin,status,created_at,settled_at)"
                  " VALUES('turn_done_x',?,?,'chat','done',?,?)", (sid, "run_x", at - 5, at + 5))
    a2 = restart()
    assert a2.agent.recovery._restart == {}
    assert fake_llm.calls == []


# ---------------------------------------------------------------- ④ origin 注册表：inspiration 不亮工作状态

async def test_inspiration_turn_never_lights_working(app, fake_llm):
    """反例 INV-C1-10：灵感库自己跑的公开示例。origin 声明了 visible=False → 端上没有「正在回复」，user_busy() 也不为真。"""
    sid = app.session_store.new_session("side", title="灵感示例")
    entered, release = asyncio.Event(), asyncio.Event()

    async def hook(msgs):
        entered.set()
        await release.wait()

    fake_llm.hook = hook
    t = asyncio.create_task(app.agent.run_turn("执行这个公开示例", session_id=sid, origin="inspiration", hidden_input=True,
                                               input_meta={"inspiration_run_id": "ins_1"}))
    await entered.wait()
    assert app.agent.busy(sid) is True
    assert app.agent.turns.visible(sid) is False  # 老代码 True（inspiration 不在 QUIET_ORIGINS 里）
    assert app.agent.user_turn_active() is False  # 后台工作不为它让路
    assert app.background.user_busy() is False  # 面板 / 后台让路读的就是这个
    assert app.agent.status_of(sid)["activity"] == "idle"
    assert "turn" not in app.agent.status_of(sid)  # 端上也拿不到「这一轮正在做什么」
    release.set()
    assert (await asyncio.wait_for(t, 5))["status"] == "done"


async def test_chat_turn_does_light_working(app, fake_llm):
    """对照：他当面开口的回合照常亮（注册表不是把所有人都调暗）。"""
    entered, release = asyncio.Event(), asyncio.Event()

    async def hook(msgs):
        entered.set()
        await release.wait()

    fake_llm.hook = hook
    t = asyncio.create_task(app.agent.run_turn("你好", session_id="main"))
    await entered.wait()
    assert app.agent.turns.visible("main") is True
    assert app.agent.user_turn_active() is True
    assert app.agent.status_of("main")["activity"] == "working"
    release.set()
    await asyncio.wait_for(t, 5)


async def test_unregistered_origin_is_refused_at_submit(app, fake_llm):
    """未注册的来源在提交入口直接报错（白名单，不是漏填就默默放行的黑名单）。"""
    assert set(ORIGIN_SPECS) >= {"chat", "inspiration", "handoff", "proactive", "todo", "schedule", "subagent", "workflow_done"}
    assert origin_spec("inspiration").visible is False and origin_spec("chat").visible is True
    with pytest.raises(UnknownOrigin):
        await app.agent.run_turn("你好", session_id="main", origin="inspiraton")  # 打错一个字母也不放过
    assert turn_rows(app, "main") == []  # 报错发生在占会话之前：不留账、不占会话
    assert app.agent.busy("main") is False
    assert fake_llm.calls == []


# ---------------------------------------------------------------- ⑤ 审批卡绑 turn_id：死卡不钉下一轮

async def test_dead_card_from_an_older_turn_does_not_pin_the_next_turn(app, fake_llm):
    """反例 INV-C1-08：一张早就没人等的旧卡让此后每一轮都显示「等你确认」。
    status_of 只认当前活跃 turn_id 的卡（或显式 detached=1 留着以后批的）。"""
    add_card(app, "main", "turn_long_gone")  # 上一轮留下的死卡
    started, release = asyncio.Event(), asyncio.Event()

    async def hook(msgs):
        started.set()
        await release.wait()

    fake_llm.hook = hook
    t = asyncio.create_task(app.agent.run_turn("新的一轮", session_id="main"))
    await started.wait()
    assert app.agent.status_of("main")["activity"] == "working"  # 不是 needs_approval
    release.set()
    await asyncio.wait_for(t, 5)

    # 这一轮自己的卡照常算「等你确认」
    started2, release2 = asyncio.Event(), asyncio.Event()
    fake_llm.hook = None

    async def hook2(msgs):
        started2.set()
        await release2.wait()

    fake_llm.hook = hook2
    t2 = asyncio.create_task(app.agent.run_turn("再一轮", session_id="main"))
    await started2.wait()
    add_card(app, "main", app.agent.turns.turn_id("main"), approval_id="apr_live")
    assert app.agent.status_of("main")["activity"] == "needs_approval"
    release2.set()
    await asyncio.wait_for(t2, 5)


async def test_turn_end_voids_its_own_pending_cards_but_keeps_detached_and_handoff(app, fake_llm):
    """回合收尾统一收口本 turn 的非 detached 待批卡（不论 done / cancelled / error）；detached=1 的留着，
    休眠交接（写权转走）的整批留给接手的那边。"""
    started, release = asyncio.Event(), asyncio.Event()

    async def hook(msgs):
        started.set()
        await release.wait()

    fake_llm.hook = hook
    t = asyncio.create_task(app.agent.run_turn("发邮件", session_id="main"))
    await started.wait()
    turn_id = app.agent.turns.turn_id("main")
    own = add_card(app, "main", turn_id, approval_id="apr_own")
    kept = add_card(app, "main", turn_id, detached=1, approval_id="apr_detached")
    release.set()
    await asyncio.wait_for(t, 5)
    assert card_status(app, own)["status"] == "timed_out"  # 等它的那次调用随回合结束没了：批了也不会执行
    assert json.loads(card_status(app, own)["decided_by"])["via"] == "ended"
    assert card_status(app, kept)["status"] == "pending"  # 他说话叫醒过、显式留着的卡不动
    # 死卡不再点亮「等你确认」
    assert app.agent.status_of("main")["activity"] == "idle"

    sentinel = app.sentinel
    handoff_card = add_card(app, "main", "turn_handed", approval_id="apr_handoff")
    with app.db.write() as c:  # 账本说这一轮是休眠交接（写权转走）
        c.execute("INSERT INTO turns(turn_id,session_id,run_id,origin,status,stop_how,created_at)"
                  " VALUES('turn_handed','main','run_h','chat','cancelled','handoff',?)", (now(),))
    sentinel.end_turn("turn_handed")
    assert card_status(app, handoff_card)["status"] == "pending"  # handoff：卡留给接手的那边
    with app.db.write() as c:
        c.execute("UPDATE turns SET stop_how=NULL WHERE turn_id='turn_handed'")
    sentinel.end_turn("turn_handed")
    assert card_status(app, handoff_card)["status"] == "timed_out"


async def test_end_turn_is_idempotent_and_leaves_other_turns_alone(app):
    """收口只认自己那一轮：别人的卡、已决定过的卡都不动；重复调用不改结论。"""
    a = add_card(app, "main", "turn_a", approval_id="apr_a")
    b = add_card(app, "main", "turn_b", approval_id="apr_b")
    app.sentinel.end_turn("turn_a")
    app.sentinel.end_turn("turn_a")
    assert card_status(app, a)["status"] == "timed_out"
    assert card_status(app, b)["status"] == "pending"
    assert app.db.one("SELECT COUNT(*) AS n FROM approvals WHERE approval_id='apr_a'")["n"] == 1


def test_origin_specs_declares_three_facts_for_every_origin():
    """注册表本身：每条都必须写全 (visible, buffered, recoverable)；投递类必 buffered，系统自跑的不 can 亮。"""
    for origin, spec in ORIGIN_SPECS.items():
        assert isinstance(spec.visible, bool) and isinstance(spec.buffered, bool) and isinstance(spec.recoverable, bool), origin
    assert ORIGIN_SPECS["inspiration"].visible is False
    assert ORIGIN_SPECS["inspiration"].recoverable is False
    for origin in ("proactive", "handoff", "todo", "workflow_done"):
        assert ORIGIN_SPECS[origin].buffered is True, origin
    assert origin_spec.__doc__  # 入口只有这一个


def test_every_source_in_the_origin_tables_is_declared_in_origin_specs():
    """白名单必须覆盖「按来源落类别」的那两张表（jobs/origins.TIER 的全部来源 + llm_kinds.ORIGIN_KIND 的键）：
    在表里登记一个来源、却没在 ORIGIN_SPECS 里写三件事 —— 那个入口一提交就抛 UnknownOrigin（G1 回归：upload / artifact /
    card_confirm / user 四个来源只在 ORIGIN_KIND 里有、注册表漏了，四个入口全挂）。这两张表加词，注册表必须同时加。"""
    from pam.jobs.origins import TIER
    from pam.model.llm_kinds import ORIGIN_KIND

    missing = sorted((set(TIER) | set(ORIGIN_KIND)) - set(ORIGIN_SPECS))
    assert missing == [], f"这些来源登记了按来源落类别，却没在 turn_prompt.ORIGIN_SPECS 里声明 (visible, buffered, recoverable)：{missing}"
    for origin in ("user", "upload", "artifact", "card_confirm"):  # 这四个是他当面发起的一轮：亮工作状态、整轮不缓冲
        assert origin_spec(origin).visible is True and origin_spec(origin).buffered is False, origin
