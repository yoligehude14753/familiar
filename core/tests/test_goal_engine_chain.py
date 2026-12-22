# 目标引擎链路（goal 链路 A 组）：
# 1. 「用户自己的目标」只有一个入口（goals.own / is_user_goal）：夜间学习、点子、信息流、工作图归一不被接来的目标挤占；
# 2. 接来的目标 loop 停了很久没人碰要收起来，不能永远「在办」；停在「等你定」的、他刚提过的、还有人在跑的不动；
# 3. 连着「没有新东西」的圈间隔递增（没定下次时间、没有固定节奏的）；有固定节奏的照旧；
# 4. 工作段部分出错不再悄悄消失。
import asyncio
import json

import pytest

from conftest import tool_call
from pam.mem import last_step
from pam.store.db import dumps, now

ORIGIN = "agent_history"


@pytest.fixture(autouse=True)
def no_presets(app):
    app.loops.segments.clear()
    with app.db.write() as c:
        c.execute("DELETE FROM goals WHERE source='system'")
    return app


@pytest.fixture
def idle(app, monkeypatch):
    import pam.initiative.proactive_settings as ps
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: False)
    return app


async def spin(app, at=None) -> int:
    n = await app.loops.tick(at)
    while ts := [t for t in app.loops.running if not t.done()]:
        await asyncio.gather(*ts, return_exceptions=True)
    return n


def row(app, gid):
    return app.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,))


def imported(app, title="接来的事"):
    gid = app.goals.create(title)["goal_id"]
    app.loops.start(gid, origin=ORIGIN, first="7d", meta={"project": "/p/x", "tool": "Cursor"})
    return gid


def end_loop(app, gid, loop="stalled", reason="no_progress", days=30):
    """让这个目标的 loop 停下，最后一圈是 days 天前。"""
    t = now() - days * 86400
    with app.db.write() as c:
        c.execute("UPDATE goals SET loop=?, loop_reason=?, loop_next_at=NULL WHERE goal_id=?", (loop, reason, gid))
        c.execute("INSERT INTO goal_loop_runs(run_id,goal_id,trigger,status,started_at,finished_at) VALUES(?,?,?,?,?,?)",
                  (f"lrun_{gid}", gid, "schedule", "succeeded", t, t))


# ---------- 1. 用户目标的唯一入口 ----------
def test_own_excludes_imported_goals_but_keeps_users_and_children(app):
    mine = app.goals.create("天津往返")["goal_id"]
    app.goals.create("天津订房", parent_id=mine)
    pulled = imported(app)
    track = app.goals.create("等快递", source="assistant_tracking")["goal_id"]
    own = {g["goal_id"] for g in app.goals.own("active")}
    assert mine in own and pulled not in own and track not in own
    assert pulled in {g["goal_id"] for g in app.goals.list("active", source="user_goal")}  # 老入口仍带着接来的：这正是不该再用它的原因


def test_pipelines_use_own_not_source_filter(app):
    """去掉统一入口（回到 source 过滤）这条会红：学习 / 点子 / 信息流 / 工作图 / 主动触发读到的用户目标里不能有接来的。"""
    from pam.mem import work_graph
    from pam.mem.work_graph import Snap

    mine = app.goals.create("天津往返")["goal_id"]
    pulled = imported(app)
    # 工作图归一的小批：接来的目标不单问
    sn = Snap({"n1": {"node_id": "n1", "created_at": 1.0, "name": "大事"}}, [])  # 已经有一件大事，目标才会被问
    ids = {x["id"] for x in work_graph.pending(app, sn) if x["kind"] == "goal"}
    assert mine in ids and pulled not in ids
    # 简要列表：用户自己的排在接来的前面，不被「刚更新过」挤出名额
    with app.db.write() as c:
        c.execute("UPDATE goals SET updated_at=? WHERE goal_id=?", (now() + 100, pulled))
    lines = app.goals.brief_lines(limit=1)
    assert mine in lines and pulled not in lines


# ---------- 2. 收起长期停着的接来目标 ----------
async def test_stale_imported_goal_is_retired_and_its_attachments_end(idle):
    app = idle
    gid = imported(app)
    end_loop(app, gid)
    assert app.loops.retire_idle_imports(now()) == 1
    assert row(app, gid)["status"] == "retired"
    assert any("自动收起" in u["title"] for u in app.goals.recent_updates(gid, 3))


async def test_sweep_throttles_retire_scan_off_the_event_loop_hot_path(idle, monkeypatch):
    """_sweep 每分钟跑一次，但收起长期停着的接来目标要扫消息表（线上库上 0.5 s 起、最长 12 s，卡死事件循环）：一个节流窗口内只能扫一次。"""
    app = idle
    scans: list[float] = []
    original = app.loops.retire_idle_imports
    monkeypatch.setattr(app.loops, "retire_idle_imports", lambda at: scans.append(at) or original(at))
    start = now() + 1000
    sweep_interval_s = 61
    for tick_index in range(5):
        app.loops._sweep(start + tick_index * sweep_interval_s)
    assert len(scans) == 1
    app.loops._sweep(start + 6 * 3600 + 1)
    assert len(scans) == 2


async def test_retire_skips_message_scan_when_last_run_is_recent(idle, monkeypatch):
    """跑过的时间已经够新的目标，不用再去扫消息表找「他有没有提过」。"""
    app = idle
    recent = imported(app, "刚停")
    end_loop(app, recent, days=3)
    scanned: list[str] = []
    monkeypatch.setattr(app.loops, "_mentioned_at", lambda goal: scanned.append(goal["goal_id"]) or None)
    assert app.loops.retire_idle_imports(now()) == 0
    assert scanned == []


async def test_retire_leaves_waiting_recent_mentioned_running_and_user_goals(idle):
    app = idle
    waiting = imported(app, "等你定")
    end_loop(app, waiting, loop="finished", reason=last_step.REASON)  # 最后一步卡：等他拍板
    recent = imported(app, "刚停")
    end_loop(app, recent, days=3)
    spoken = imported(app, "他提过的独特标题甲乙丙")
    end_loop(app, spoken)
    with app.db.write() as c:
        c.execute("INSERT INTO messages(session_id,role,content,created_at,meta) VALUES(?,?,?,?,?)",
                  ("main", "user", "他提过的独特标题甲乙丙 进展怎么样", now() - 86400, json.dumps({"origin": "chat"})))
    mine = app.goals.create("自己的目标")["goal_id"]
    app.loops.start(mine, first="7d")
    end_loop(app, mine)  # 用户自己的目标即使停了也不自动收
    assert app.loops.retire_idle_imports(now()) == 0
    for gid in (waiting, recent, spoken, mine):
        assert row(app, gid)["status"] == "active"


# ---------- 3. 连续 quiet 的间隔递增 ----------
async def test_consecutive_quiet_rounds_back_off_and_reset(idle, fake_llm):
    app = idle
    gid = app.goals.create("盯一件事")["goal_id"]
    app.loops.start(gid, done_when="x")
    t, gaps = now(), []
    for i in range(4):
        fake_llm.push(tool_call("nothing_to_do", reason="没变"))
        at = t + 10 * 86400 * (i + 1)
        assert await spin(app, at) == 1
        gaps.append(row(app, gid)["loop_next_at"] - now())
    assert gaps[1] > gaps[0] * 1.5 and gaps[2] > gaps[1] * 1.5  # 递增
    assert json.loads(row(app, gid)["loop_state"]).get("quiet_n") == 4
    fake_llm.push(tool_call("goal.save", progress="有进展了"), "好")
    await spin(app, t + 90 * 86400)
    assert not json.loads(row(app, gid)["loop_state"]).get("quiet_n")  # 有动静就清零


async def test_quiet_backoff_does_not_touch_fixed_every(idle, fake_llm):
    app = idle
    gid = app.goals.create("每两小时看一眼")["goal_id"]
    app.loops.start(gid, done_when="x", every="interval@2h")
    t = now()
    for i in range(3):
        fake_llm.push(tool_call("nothing_to_do", reason="没变"))
        assert await spin(app, t + 7300 * (i + 1)) == 1
    assert row(app, gid)["loop_next_at"] - now() <= 2 * 3600 + 5  # 用户定的节奏不被拉长


def due_system_goal(app):
    """工作段登记完之后建出系统预设目标（portrait），让它马上到期。"""
    app.loops.ensure_presets()
    gid = app.db.one("SELECT goal_id FROM goals WHERE preset='portrait'")["goal_id"]
    with app.db.write() as c:
        c.execute("UPDATE goals SET loop='active', loop_next_at=? WHERE goal_id=?", (now() - 1, gid))
    return gid


# ---------- 4. 工作段部分出错可见 ----------
async def test_segment_partial_error_is_written_into_the_run(idle):
    app = idle

    async def ok(app, rnd):
        return "读了 2 段"

    async def bad(app, rnd):
        raise RuntimeError("boom")

    app.loops.register_segment("portrait", "a", ok)
    app.loops.register_segment("portrait", "b", bad)
    gid = due_system_goal(app)
    await spin(app)
    run = app.loops.runs(gid)[0]
    assert run["status"] == "succeeded" and "读了 2 段" in run["note"] and "boom" in run["note"]


async def test_segments_all_fine_leave_no_error_note(idle):
    app = idle

    async def ok(app, rnd):
        return "读了 2 段"

    app.loops.register_segment("portrait", "a", ok)
    gid = due_system_goal(app)
    await spin(app)
    assert "出错" not in app.loops.runs(gid)[0]["note"]
