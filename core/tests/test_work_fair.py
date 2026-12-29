# 后台位子给谁（pam.background 开头那段注释）：主动工单和目标 loop 的圈共用 runs.background 个位子，按「这件事是谁要的、有没有人在等」排——
# 他这边的事引出的主动工单最先，其次是他自己开的目标，Familiar 自己的常驻目标（系统预设）和接过来的目标没人在等、闲时才跑。
# 低的不让高的等（做完手上这一步让出来，之后接着做）；闲时的活最多占「总位数 − 1」个位子；不闲了在跑的闲时活做完这一步就停；位子一空就按顺序开工。
# 起因：两个常驻目标一圈接一圈占着位子，消息触发的工单入队后没人再替它看队列，一直排着（主动卡出不来）。
# 假模型、假工作段、假目标回合；时间用传给 tick 的 at 往后挪，不看钟点、不真等：每一拍由用例自己推，程序自己「一两秒后看一眼」的那一拍在这里关掉
# （机器忙、一条用例跑过两秒时它会抢在用例前面开圈，结果跟着机器快慢变）。等待都有上限，到了报失败，不挂着。
from __future__ import annotations

import asyncio
import time

import pytest
from conftest import step_of, tool_call
from test_goal_loop import goal_row, idle, no_presets, start  # noqa: F401  （夹具）
from test_proactive_work import BRIEF, TRIGGER, claim, daytime, quiet_front, responder  # noqa: F401  （夹具）

from pam.initiative import proactive_work as pw
from pam.store.db import ControlReadBusy, now


LIMIT = 30.0  # 每一处等待最多这么久（秒）：平时几毫秒就到，机器再忙也够；到了算失败


@pytest.fixture(autouse=True)
def own_ticks(app, monkeypatch):
    """只有用例自己推的那几拍：Loops.kick 约的「一两秒后看一眼」不约。"""
    monkeypatch.setattr(app.loops, "kick", lambda: None)


async def until(cond) -> None:
    """等到条件成立：按墙钟设上限（机器忙的时候轮询了多少次说明不了什么）。"""
    end = time.monotonic() + LIMIT
    while not cond():
        if time.monotonic() > end:
            raise AssertionError("等不到")
        await asyncio.sleep(0.01)


async def rounds_done(app) -> None:
    """等在跑的圈都收工。只等还没结束的：刚结束、还没从 loops.running 里拿掉的任务再去 gather 会当场返回、不让出事件循环，
    「running 不空就接着等」会原地空转到超时（并行跑、机器忙时出现过，整条用例卡死）。"""
    try:
        async with asyncio.timeout(LIMIT):
            while ts := [t for t in app.loops.running if not t.done()]:
                await asyncio.gather(*ts, return_exceptions=True)
            await asyncio.sleep(0)  # 让结束的任务把自己从 running 里拿掉
    except TimeoutError:
        raise AssertionError("有一圈一直没收工") from None


async def work_idle(app) -> None:
    try:
        await asyncio.wait_for(app.proactive_work.wait_idle(), LIMIT)
    except TimeoutError:
        raise AssertionError("工单一直没做完") from None


def resident(app, keys=("portrait",)):
    """系统预设目标，各登记一段工作：每圈停在自己的门上（每等一下过一次 pause_point，被请下来就收工），放行后做完这一批并说「马上接着做」。"""
    gates = {k: asyncio.Event() for k in keys}
    rounds = {k: 0 for k in keys}

    def seg(key):
        async def fn(app_, rnd):
            rounds[key] += 1
            while not gates[key].is_set():
                if not await rnd.pause_point():
                    return ""  # 该收工了：这一批没做，状态不动
                await asyncio.sleep(0.01)
            gates[key].clear()
            rnd.save(progress=f"第 {rounds[key]} 批", cursor={"n": rounds[key]})
            rnd.wake("now")
            return "做了一批"
        return fn

    for k in keys:
        app.loops.register_segment(k, "batch", seg(k))
    app.loops.ensure_presets()
    gid = {g["preset"]: g["goal_id"] for g in app.goals.list("active", source="system")}
    return gates, rounds, gid


def users_rounds(app, monkeypatch) -> asyncio.Event:
    """他自己开的目标那一圈的模型回合停在门上（工单的回合照常走假模型）。等的时候一步一步过：每一步开头问一次该不该收工（同 pam.agent 的步循环）。"""
    gate, real = asyncio.Event(), app.agent.run_turn

    async def turn(text, **kw):
        if "[目标推进]" not in str(text):
            return await real(text, **kw)
        while not gate.is_set():
            if app.loops.step_stop(kw["session_id"]):
                return {"status": "cancelled", "text": ""}
            await asyncio.sleep(0.01)
        return {"status": "nothing_to_do", "text": "", "reason": "没变"}

    monkeypatch.setattr(app.agent, "run_turn", turn)
    return gate


def slots(monkeypatch, n: int) -> None:
    monkeypatch.setattr("pam.jobs.run_center.limit", lambda k, d: n if k == "runs.background" else d)


def slow_work(app, fake_llm) -> asyncio.Event:
    """工单的模型调用停在门上：能看清它什么时候开的工。"""
    gate = asyncio.Event()

    async def hook(messages):
        if step_of(messages).startswith("proactive_work/"):
            await gate.wait()

    fake_llm.hook = hook
    fake_llm.responder = responder()
    return gate


def status(app, wid: str) -> str:
    return app.proactive_work.get(wid)["status"]


async def finish(app, *gates) -> None:
    for g in gates:
        g.set()
    await rounds_done(app)
    await work_idle(app)
    if app.proactive_work._retry:
        app.proactive_work._retry.cancel()


def test_three_slots_by_default(app):
    assert app.background.capacity() == 3


async def test_message_work_takes_the_slot_from_a_resident_round(idle, fake_llm, monkeypatch):
    app = idle
    slots(monkeypatch, 1)
    gates, rounds, gid = resident(app)
    work_gate = slow_work(app, fake_llm)
    assert await app.loops.tick(now() + 61) == 1 and app.background.free() == 0  # 常驻目标的一圈占着唯一的位子
    await until(lambda: rounds["portrait"] == 1)
    wid = app.proactive_work.enqueue(TRIGGER, [claim(app)], BRIEF)["work_id"]  # 中途进来一张工单：没位子
    # 没有调度器的下一拍、没有前台回合结束：常驻目标那一圈收工让出位子，位子一空工单就开工
    await until(lambda: status(app, wid) == "running")
    await until(lambda: not app.loops.rounds)  # 让出来那一圈记完收尾再断言
    assert set(app.background.active) == {wid} and not app.loops.rounds
    g = goal_row(app, gid["portrait"])
    assert g["loop"] == "active" and not g["loop_stall"] and g["loop_next_at"]  # 让位子不算没进展，闲下来接着做
    assert await app.loops.tick(now() + 3600) == 0 and rounds["portrait"] == 1  # 工单在跑：常驻目标不开新的一圈
    work_gate.set()
    await until(lambda: status(app, wid) == "succeeded")
    await work_idle(app)
    assert await app.loops.tick(now() + 3600) == 1  # 都闲下来了、也歇够了：接着做
    await until(lambda: rounds["portrait"] == 2)
    await finish(app, *gates.values())


async def test_users_goal_finishes_its_step_then_gives_the_only_slot_to_message_work(idle, fake_llm, monkeypatch):
    """他开的目标占着唯一的位子时来了一张消息工单：那一圈做完手上这一步（模型给的工具照常执行）就让出来，不再调模型；工单做完它接着做。
    走真的回合（pam.agent 步循环开头的口子），不是假回合。"""
    app = idle
    slots(monkeypatch, 1)
    step_gate, work_gate, asked = asyncio.Event(), asyncio.Event(), []
    work_reply = responder()

    def goal_turn(messages) -> bool:
        return any(m["role"] == "user" and "[目标推进]" in str(m["content"]) for m in messages)

    def reply(messages, role, tools):
        if not goal_turn(messages):
            return work_reply(messages, role, tools)  # 工单的研究和成稿
        asked.append(role)
        return tool_call("goal.loop_save", progress="查过物流：还在路上", next="明天再看") if len(asked) == 1 else "先到这里。"

    async def hook(messages):
        if step_of(messages).startswith("proactive_work/"):
            await work_gate.wait()
        elif goal_turn(messages) and not asked:
            await step_gate.wait()  # 这一圈的第一步：模型调用还没回来

    fake_llm.responder, fake_llm.hook = reply, hook
    gid = start(app, title="他自己开的事")
    assert await app.loops.tick() == 1
    await until(lambda: fake_llm.calls)
    await asyncio.sleep(0.05)
    assert not asked  # 第一步的模型调用还没回来
    wid = app.proactive_work.enqueue(TRIGGER, [claim(app)], BRIEF)["work_id"]
    assert status(app, wid) == "queued" and app.loops.rounds[gid].stop.is_set()  # 没位子：请他开的那一圈让，手上这一步先做完
    step_gate.set()
    await until(lambda: status(app, wid) == "running")  # 位子一空出来就开工，没有再 tick
    await until(lambda: not app.loops.rounds)  # 让出来那一圈记完收尾再断言
    assert app.loops.state(gid)["progress"] == "查过物流：还在路上" and len(asked) == 1, asked  # 这一步做完了（状态存了），没有再调下一步
    g = goal_row(app, gid)
    assert g["loop"] == "active" and not g["loop_stall"] and g["loop_wake_why"] == "continue" and (app.loops.runs(gid)[0]["status"], app.loops.runs(gid)[0]["reason_code"]) == ("succeeded", "partial")
    assert await app.loops.tick() == 0  # 工单在跑：等着
    work_gate.set()
    await until(lambda: status(app, wid) == "succeeded")
    await work_idle(app)
    assert await app.loops.tick() == 1  # 让完接着做
    await finish(app)
    assert len(app.loops.runs(gid)) == 2 and len(asked) >= 2


async def test_message_work_takes_one_slot_when_users_goals_fill_all(idle, fake_llm, monkeypatch):
    """三个位子都被他自己开的目标占着时来一张消息工单：只请一圈让（后开工的那个），另外两圈照常；工单做完，让的那一圈接着做。"""
    app = idle
    slots(monkeypatch, 3)
    goal_gate, work_gate = users_rounds(app, monkeypatch), slow_work(app, fake_llm)
    first = [start(app, title=f"他自己开的事 {i}") for i in range(2)]
    assert await app.loops.tick() == 2
    await asyncio.sleep(0.01)
    late = start(app, title="他自己开的事 2")
    assert await app.loops.tick() == 1 and app.background.free() == 0
    wid = app.proactive_work.enqueue(TRIGGER, [claim(app)], BRIEF)["work_id"]
    await until(lambda: status(app, wid) == "running")
    await until(lambda: set(app.loops.rounds) == set(first))  # 让的那一圈记完收尾再断言
    assert set(app.loops.rounds) == set(first) and not any(r.stop.is_set() for r in app.loops.rounds.values())
    assert goal_row(app, late)["loop_wake_why"] == "continue" and not goal_row(app, late)["loop_stall"]
    assert await app.loops.tick() == 0 and set(app.loops.rounds) == set(first)  # 没有空位：让的那一圈等着，不去挤别的
    work_gate.set()
    await until(lambda: status(app, wid) == "succeeded")
    await work_idle(app)
    assert await app.loops.tick() == 1 and late in app.loops.rounds
    await finish(app, goal_gate)


async def test_idle_work_uses_at_most_all_but_one_slot(idle, fake_llm, monkeypatch):
    """闲时的活最多占「总位数 − 1」个位子：留着的那一个，有人等的事来了直接用，不用等谁让路；闲时的活随后做完手上这一步停下，闲了接着做，没有丢活。"""
    app = idle
    gates, rounds, gid = resident(app, ("portrait", "projects"))
    work_gate = slow_work(app, fake_llm)
    slots(monkeypatch, 2)
    assert await app.loops.tick(now() + 61) == 1 and app.background.free() == 1 and app.background.idle_free() == 0
    assert await app.loops.tick(now() + 61) == 0 and len(app.loops.rounds) == 1  # 两个位子：闲时的活只用一个
    slots(monkeypatch, 3)
    assert await app.loops.tick(now() + 61) == 1 and len(app.loops.rounds) == 2 and app.background.free() == 1  # 三个位子：用两个，留一个
    await until(lambda: rounds == {"portrait": 1, "projects": 1})
    wid = app.proactive_work.enqueue(TRIGGER, [claim(app)], BRIEF)["work_id"]
    assert status(app, wid) == "running"  # 留着的位子：入队当下就开工
    await until(lambda: not app.loops.rounds)  # 不闲了：两圈都在下一步之前停下
    assert all(not goal_row(app, g)["loop_stall"] and goal_row(app, g)["loop_wake_why"] == "continue" for g in gid.values())
    assert await app.loops.tick(now() + 61) == 0
    work_gate.set()
    await until(lambda: status(app, wid) == "succeeded")
    await work_idle(app)
    assert await app.loops.tick(now() + 61) == 2  # 都闲下来了：自己接着做
    await until(lambda: rounds == {"portrait": 2, "projects": 2})
    for g in gates.values():
        g.set()
    await until(lambda: all(app.loops.state(g).get("segments", {}).get("batch", {}).get("progress") == "第 2 批" for g in gid.values()))  # 没有丢活
    await finish(app, *gates.values())
    slots(monkeypatch, 1)
    assert app.background.idle_free() == 1  # 只有一个位子：闲时可以用这一个，来了事照样让（见上面第一条）


async def test_running_idle_round_stops_at_its_next_step_once_not_idle(idle, monkeypatch):
    """闲时才开、不闲就停：常驻目标的一圈在跑，他开口了 / 他开的目标开工了，它做完手上这一步就停，位子让出来；闲下来接着做。"""
    app = idle
    gates, rounds, gid = resident(app)
    assert await app.loops.tick(now() + 61) == 1
    await until(lambda: rounds["portrait"] == 1)
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: True)  # 他刚发了话
    await until(lambda: not app.loops.rounds)
    assert not app.background.active and not goal_row(app, gid["portrait"])["loop_stall"]
    assert await app.loops.tick(now() + 61) == 0  # 他还在用：不开
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    assert await app.loops.tick(now() + 61) == 1  # 安静下来：接着做
    await until(lambda: rounds["portrait"] == 2)
    goal_gate = users_rounds(app, monkeypatch)
    mine = start(app, title="他自己开的事")
    assert await app.loops.tick(now() + 61) == 1  # 他开的目标：有空位直接开
    await until(lambda: set(app.loops.rounds) == {mine})  # 常驻目标那一圈随后停下
    goal_gate.set()
    await until(lambda: not app.loops.rounds)
    assert await app.loops.tick(now() + 61) == 1 and set(app.loops.rounds) == {gid["portrait"]}
    await finish(app, *gates.values())


async def test_users_goal_takes_the_only_slot_from_a_resident_round(idle, monkeypatch):
    app = idle
    slots(monkeypatch, 1)
    gates, rounds, gid = resident(app)
    assert await app.loops.tick(now() + 61) == 1
    await until(lambda: rounds["portrait"] == 1)
    goal_gate = users_rounds(app, monkeypatch)
    mine = start(app, title="他自己开的事")
    assert await app.loops.tick(now() + 61) == 0 and app.loops.rounds[gid["portrait"]].stop.is_set()  # 没位子：常驻目标那一圈让
    await until(lambda: not app.loops.rounds)
    assert await app.loops.tick(now() + 61) == 1 and set(app.loops.rounds) == {mine}
    goal_gate.set()
    await finish(app, *gates.values())


async def test_resident_goals_wait_while_work_is_queued_or_running(idle, fake_llm, monkeypatch):
    app = idle
    slots(monkeypatch, 3)
    gates, rounds, gid = resident(app, ("portrait", "projects"))
    work_gate = slow_work(app, fake_llm)
    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: True)  # 工单在等他把话说完（工单让前台比目标让得久）
    wid = app.proactive_work.enqueue(TRIGGER, [claim(app)], BRIEF)["work_id"]
    assert await app.loops.tick(now() + 61) == 0 and not app.loops.rounds and status(app, wid) == "queued"  # 有工单排着：三个位子空着也不开
    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: False)
    assert await app.loops.tick(now() + 61) == 0 and status(app, wid) == "running"  # 这一拍顺手叫了工单队列：工单开工，常驻目标接着等
    work_gate.set()
    await until(lambda: status(app, wid) == "succeeded")
    await work_idle(app)
    assert await app.loops.tick(now() + 61) == 2 and len(app.loops.rounds) == 2 and app.background.free() == 1  # 闲下来了：两个都开，留一个位子
    await finish(app, *gates.values())


async def test_resident_goal_sets_its_own_pace(idle):
    """常驻目标下次什么时候再看由这一圈自己说（rnd.wake），程序不设最短间隔，只保证闲时才跑。"""
    app = idle
    gates, rounds, gid = resident(app)
    g = gid["portrait"]

    async def spin(at) -> int:
        gates["portrait"].set()
        n = await app.loops.tick(at)
        await rounds_done(app)
        return n

    assert await spin(now() + 61) == 1 and goal_row(app, g)["loop_wake_why"] == "continue"  # 这一圈说了「马上接着做」
    assert await spin(now() + 10) == 1 and rounds["portrait"] == 2  # 闲着：照它说的接着做，不另等
    app.loops._set(g, emit=False, loop_next_at=now() + 7200, loop_wake_why=None)  # 这一圈说两小时后再看
    assert await spin(now() + 600) == 0
    app.loops._set(g, emit=False, loop_wake_at=now(), loop_wake_why="new_data:demo.pictures")
    assert await spin(now() + 600) == 1 and rounds["portrait"] == 3  # 等的新东西来了：闲着就看


async def test_removed_keys_in_an_old_override_file_are_ignored(idle, fake_llm):
    """线上覆盖文件里还留着已经删掉的键（preset_gap_s、tell_gap_s、dedup_days）：不报错、不起作用。"""
    from pam.base import design

    app = idle
    dd = design.design_dir() / "policies"
    dd.mkdir(parents=True, exist_ok=True)
    (dd / "goals.toml").write_text("[loop]\npreset_gap_s = 1800\ntell_gap_s = 1800\n")
    (dd / "proactive_work.toml").write_text("dedup_days = 7\n")
    gates, rounds, gid = resident(app)
    gates["portrait"].set()
    assert await app.loops.tick(now() + 61) == 1
    await finish(app)
    gates["portrait"].set()
    assert await app.loops.tick(now() + 70) == 1  # 没有间隔
    await finish(app)
    mine = start(app, title="他自己开的事")
    row = goal_row(app, mine)
    assert app.loops._deliver(row, "第一条", now()) and app.loops._deliver(row, "第二条", now() + 1)
    assert [r["content"] for r in app.db.all("SELECT content FROM messages WHERE meta LIKE '%goal_loop%' ORDER BY created_at, rowid")] == ["第一条", "第二条"]


async def test_users_goal_goes_before_resident_goal(idle, monkeypatch):
    app = idle
    slots(monkeypatch, 1)
    gates, rounds, gid = resident(app)  # 常驻目标先到期
    goal_gate = users_rounds(app, monkeypatch)
    await asyncio.sleep(0.01)
    mine = start(app, title="他自己开的事")
    assert await app.loops.tick(now() + 61) == 1 and set(app.loops.rounds) == {mine}  # 唯一的位子给他自己开的目标
    assert await app.loops.tick(now() + 61) == 0 and rounds["portrait"] == 0  # 它在跑：常驻目标不开
    goal_gate.set()
    await until(lambda: not app.loops.rounds)
    assert await app.loops.tick(now() + 61) == 1 and set(app.loops.rounds) == {gid["portrait"]}  # 闲下来才轮到
    await finish(app, *gates.values())


@pytest.fixture
def held_work(idle, fake_llm, monkeypatch):
    """一张排着、暂时开不了工的工单（工单这边还在等他把话说完），目标的圈不受这个影响。"""
    app = idle
    slow_work(app, fake_llm).set()
    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: True)
    users_rounds(app, monkeypatch).set()
    yield app
    if app.proactive_work._retry:
        app.proactive_work._retry.cancel()


async def spin(app) -> int:
    n = await app.loops.tick()
    await rounds_done(app)
    return n


async def test_one_waiting_work_holds_one_slot_not_all(held_work):
    app = held_work
    wid = app.proactive_work.enqueue(TRIGGER, [claim(app)], BRIEF)["work_id"]
    ids = [start(app, title=f"他自己开的事 {i}") for i in range(3)]
    assert status(app, wid) == "queued" and app.background.free() == 3
    assert await spin(app) == 2  # 三个空位：一个留给排着的工单，另外两个目标照常用
    assert sum(len(app.loops.runs(g)) for g in ids) == 2


# 他这边的事引出的工单（别人发来的消息）
EVENT = {"kind": "event", "ref": "wechat:家里群", "summary": "室友问要不要订水", "material": [{"ref": "wechat:家里群", "title": "家里群", "excerpt": "水快喝完了"}]}
ASKED = {"ask": "查一下上次订的桶装水今天还能不能送", "reason": "室友在问要不要订水", "title": "订水"}


async def test_event_work_starts_while_he_is_talking_and_material_work_waits(held_work, monkeypatch):
    """他在前台（有回合在跑，或刚说过话）：别人发来的消息引出的工单照常开工，研究和成稿之间也不等他说完（它的模型调用在模型门里排在他当面的话后面）；
    材料引出的等他说完。起因：他一直在说话时这类工单要等他最后一句之后两分钟才开工。"""
    app = held_work
    waits = []

    async def wait_clear(**kw):
        waits.append(kw)
        return True

    monkeypatch.setattr(app.background, "wait_clear", wait_clear)
    slow = app.proactive_work.enqueue(TRIGGER, [claim(app)], BRIEF)["work_id"]
    assert status(app, slow) == "queued"
    wid = app.proactive_work.enqueue(EVENT, [claim(app)], ASKED)["work_id"]
    assert status(app, wid) == "running" and status(app, slow) == "queued"  # 入队当下就开工，排在它前面的材料工单还等着
    await until(lambda: status(app, wid) == "succeeded")
    assert not waits and status(app, slow) == "queued"
    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: False)  # 他说完了
    app.proactive_work.pump()
    await until(lambda: status(app, slow) == "succeeded")
    assert len(waits) == 1  # 材料工单在研究和成稿之间照旧看一眼前台
    await work_idle(app)


async def test_round_he_started_by_hand_gives_way_only_to_event_work(idle, fake_llm, monkeypatch):
    """他亲手点了「立即跑一圈」的两个目标占满位子：材料引出的工单等着，不叫停它们；别人发来的消息引出的工单来了，后开工的那一圈做完手上这一步
    让出来（只请一圈），工单开工，做完后那一圈接着做。起因：三个他点的目标占着后台时，消息工单一直排着不开工。"""
    app = idle
    slots(monkeypatch, 2)
    goal_gate = users_rounds(app, monkeypatch)
    work_gate = slow_work(app, fake_llm)
    a = start(app, title="他点了立即跑的事")
    app.loops.run_now(a)
    assert await app.loops.tick() == 1
    b = start(app, title="他点了立即跑的另一件事")
    app.loops.run_now(b)
    assert await app.loops.tick() == 1
    assert app.background.free() == 0 and {r.trigger for r in app.loops.rounds.values()} == {"manual"}
    slow = app.proactive_work.enqueue(TRIGGER, [claim(app)], BRIEF)["work_id"]
    assert status(app, slow) == "queued" and not any(r.stop.is_set() for r in app.loops.rounds.values())  # 材料引出的：等着
    wid = app.proactive_work.enqueue(EVENT, [claim(app)], ASKED)["work_id"]
    assert [g for g, r in app.loops.rounds.items() if r.stop.is_set()] == [b]  # 只请一圈：后开工的那个
    await until(lambda: status(app, wid) == "running")  # 它做完手上这一步，位子一空工单就开工，没有再 tick
    await until(lambda: set(app.loops.rounds) == {a})  # 让出来那一圈记完收尾再断言
    assert set(app.loops.rounds) == {a} and not app.loops.rounds[a].stop.is_set() and status(app, slow) == "queued"
    g = goal_row(app, b)
    assert g["loop"] == "active" and not g["loop_stall"] and g["loop_wake_why"] == "continue"
    work_gate.set()
    await until(lambda: status(app, wid) == "succeeded")
    goal_gate.set()
    await until(lambda: status(app, slow) == "succeeded")  # 他点的那一圈做完，位子空了，材料工单才开工
    await work_idle(app)
    assert await app.loops.tick() == 1 and set(app.loops.rounds) == {b}  # 让出来的那一圈接着做
    await finish(app)


async def test_manual_round_and_blocked_work_do_not_wait(held_work, monkeypatch):
    app = held_work
    slots(monkeypatch, 1)
    wid = app.proactive_work.enqueue(TRIGGER, [claim(app)], BRIEF)["work_id"]
    gid = start(app, title="他自己开的事")
    assert await spin(app) == 0 and status(app, wid) == "queued"  # 唯一的位子留给工单
    app.loops.run_now(gid)  # 他亲手点的「立即跑一圈」不让
    assert await spin(app) == 1
    other = start(app, title="他自己开的另一件事")
    monkeypatch.setattr(pw.ProactiveWork, "blocked", lambda self: "主动消息已关闭")  # 工单自己开不了：不替它占着位子
    assert await spin(app) == 1 and app.loops.runs(other)


async def test_the_round_he_asked_for_goes_before_a_goal_that_is_due_earlier(idle, fake_llm, monkeypatch):
    """A20-001：他亲手点的「立即跑一圈」排在按时的目标前面——位子只剩一个时，不能先给到得更早的那个、把这一圈 break 掉。"""
    app = idle
    slots(monkeypatch, 1)
    early, mine = start(app, "早一点的"), start(app, "他亲手点的")
    app.loops._set(early, loop_next_at=now() - 60)  # 严格比手动那张票到得早
    hold = users_rounds(app, monkeypatch)  # 圈里的回合停在门上：看清先开的是哪一圈
    app.loops.run_now(mine)
    assert await app.loops.tick(now()) == 1
    assert set(app.loops.rounds) == {mine}  # 唯一的位子给了他点的那一圈，按时到的那个等下一拍
    hold.set()
    await rounds_done(app)


async def test_empty_queue_hand_over_skips_model_lookup_and_still_kicks_loops(idle, monkeypatch):
    """位子空出来、队列是空的：叫工单队列不该去算容量 / 模型来源，更不该因此漏掉目标 loop 的 kick。"""
    app = idle
    kicked = []
    monkeypatch.setattr(app.loops, "kick", lambda: kicked.append(1))
    monkeypatch.setattr(app.model_sources, "sync", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("空队列不应同步模型来源")))
    monkeypatch.setattr(app.background, "pick", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("空队列不应挑模型")))
    app.background.enter("proactive", "holder", "占着位子")
    app.background.leave("holder")
    await app.proactive_work._retry
    assert kicked == [1]


async def test_hand_over_resumes_queued_work_after_all_readers_were_busy(idle, fake_llm, monkeypatch):
    """让位那一刻普通读槽和预留槽全满，读槽恢复后自己接上，不等新事件或目标轮询。"""
    app, db = idle, idle.db
    slots(monkeypatch, 1)
    fake_llm.responder = responder()
    app.background.enter("proactive", "holder")
    wid = app.proactive_work.enqueue(TRIGGER, [claim(app)], BRIEF)["work_id"]
    assert status(app, wid) == "queued"
    kicked = []
    monkeypatch.setattr(app.loops, "kick", lambda: kicked.append(1))
    readers = [db._readers.get_nowait() for _ in range(db._readers_n)]
    reserve = db._loop_reader.get_nowait()
    try:
        app.background.leave("holder")
        assert kicked == [1] and not app.background.active
        await asyncio.sleep(0.03)
        assert not app.proactive_work._retry.done()
    finally:
        db._loop_reader.put_nowait(reserve)
        for reader in readers:
            db._readers.put_nowait(reader)
    await until(lambda: status(app, wid) in ("running", "succeeded"))
    await work_idle(app)
    assert status(app, wid) == "succeeded"
    assert app.proactive_work.get(wid)["attempts"] == 1


async def test_hand_over_retries_if_capacity_read_loses_the_reader(idle, fake_llm, monkeypatch):
    """确认有单后模型检查仍有可能读忙，不能丢掉这次接续。"""
    app, ex = idle, idle.proactive_work
    slots(monkeypatch, 1)
    fake_llm.responder = responder()
    app.background.enter("proactive", "holder")
    wid = ex.enqueue(TRIGGER, [claim(app)], BRIEF)["work_id"]
    original = ex.capacity
    policy = pw.pol
    monkeypatch.setattr(pw, "pol", lambda key, default: 0.02 if key == "resume_delay_seconds" else policy(key, default))

    def busy_once():
        monkeypatch.setattr(ex, "capacity", original)
        raise ControlReadBusy("event loop reader unavailable")

    monkeypatch.setattr(ex, "capacity", busy_once)
    app.background.leave("holder")
    await until(lambda: status(app, wid) in ("running", "succeeded"))
    await work_idle(app)
    assert status(app, wid) == "succeeded" and ex.get(wid)["attempts"] == 1


async def test_full_pool_pump_keeps_queued_work_and_asks_loops_to_make_room(idle, fake_llm, monkeypatch):
    """位子全满时工单仍留在队列里，并照旧请占着位子的目标让位；位子空出来就接上做完。"""
    app = idle
    slots(monkeypatch, 1)
    fake_llm.responder = responder()
    asked = []
    real_make_room = app.loops.make_room

    def make_room(n, hand=0):
        asked.append((n, hand))
        return real_make_room(n, hand=hand)

    monkeypatch.setattr(app.loops, "make_room", make_room)
    app.background.enter("proactive", "holder", "占着唯一的位子")
    wid = app.proactive_work.enqueue(TRIGGER, [claim(app)], BRIEF)["work_id"]
    assert status(app, wid) == "queued" and asked == [(1, 0)]
    app.background.leave("holder")
    await until(lambda: status(app, wid) in ("running", "succeeded"))
    await work_idle(app)
    assert status(app, wid) == "succeeded"
