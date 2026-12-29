# 补扫·核心1b（tasking 里 loops / goals / task_done 的精读）的根治回归：
#   H1 一圈为前台停着的时间不计入时限也没有上限：前台那一轮卡住，这一圈攥着后台位子永远不放；
#   H2 存着的进展消息先从库里删、再发，发一个对话抛错整批丢；
#   H3 办成了的记录「同一来源只记一次」的检查在等模型之前，等完不再查；
#   H4 删目标不停它名下还在跑的自动推进计划。
# 运行：cd core && uv run pytest tests/test_scan1b_tasking_loops.py -q
import asyncio
import json

import pytest

from pam.store.db import now
from pam.tasking import task_done
from pam.tasking import loops as L
from pam.tasking.loops import HELD_KV
from test_goal_loop import goal_row, idle, no_presets, spin, start  # noqa: F401  （idle / no_presets 是夹具）


# ---------- H1 ----------
def _fast(monkeypatch, **kw):
    real = L.lpol
    over = {"budget_poll_s": 0.05, "stop_grace_s": 5, **kw}
    monkeypatch.setattr(L, "lpol", lambda k, d: over.get(k, real(k, d)))


async def test_round_gives_up_slot_when_foreground_never_ends(idle, monkeypatch):
    app = idle
    gid = start(app)
    _fast(monkeypatch, yield_cap_s=0.3)

    async def stuck(g, rnd):
        monkeypatch.setattr(app.background, "user_busy", lambda: True)  # 开跑之后前台来了一轮，一直不结束
        # 模型排队由模型门负责，step_yield 已不等待前台。模拟这一圈一直等到调度器通知让位。
        await rnd.stop.wait()
        assert rnd.gave_way
        return "", "quiet"

    monkeypatch.setattr(app.loops, "_execute", stuck)
    await asyncio.wait_for(spin(app), 5)
    assert app.background.active == {} and app.loops.rounds == {}
    g = goal_row(app, gid)
    assert g["loop"] == "active" and g["loop_wake_why"] == "continue" and g["loop_next_at"]  # 让位：不算没进展，接着做


async def test_normal_round_not_cut_by_yield_cap(idle, monkeypatch):
    app = idle
    gid = start(app)
    _fast(monkeypatch, yield_cap_s=0.3)

    async def fine(g, rnd):
        await asyncio.sleep(0.5)  # 比 cap 久，但没在让路，不该被叫停
        return "查完了", "succeeded"

    monkeypatch.setattr(app.loops, "_execute", fine)
    await asyncio.wait_for(spin(app), 5)
    run = app.db.one("SELECT status, error FROM goal_loop_runs WHERE goal_id=?", (gid,))
    assert run["status"] == "succeeded" and not run["error"]


# ---------- H2 ----------
def _held(app, gid, text="第一条进展"):
    app.db.kv_set(HELD_KV, json.dumps([{"goal_id": gid, "text": text, "run_id": None, "state": "progress", "due": 0}]))


def test_flush_tells_keeps_message_when_post_fails(idle, monkeypatch):
    app = idle
    gid = start(app)
    _held(app, gid)
    monkeypatch.setattr(app.loops, "_post", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("会话写不进去")))
    app.loops._flush_tells(now())  # 不抛错
    assert [m["text"] for m in json.loads(app.db.kv_get(HELD_KV))] == ["第一条进展"]


def test_flush_tells_clears_when_post_ok(idle, monkeypatch):
    app = idle
    gid = start(app)
    _held(app, gid)
    sent = []
    monkeypatch.setattr(app.loops, "_post", lambda sid, items, at: sent.append([m["text"] for m in items]))
    app.loops._flush_tells(now())
    assert sent == [["第一条进展"]] and not app.db.kv_get(HELD_KV)


# ---------- H3 ----------
def test_task_done_write_is_once_per_ref(app):
    a = task_done._write(app, "已办成：买票", [], "phone:run1")
    b = task_done._write(app, "已办成：买票（重复）", [], "phone:run1")
    assert a.get("claim_id") and b == {"skipped": "recorded"}
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_claims WHERE source_ref='phone:run1' AND origin=?", (task_done.ORIGIN,))["n"] == 1


def test_task_done_write_different_refs_both_recorded(app):
    task_done._write(app, "已办成：买票", [], "phone:run1")
    task_done._write(app, "已办成：订酒店", [], "phone:run2")
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_claims WHERE origin=?", (task_done.ORIGIN,))["n"] == 2


# ---------- H4 ----------
def _plan(app, gid):
    pid = f"plan_{gid}"
    t = now()
    with app.db.write() as c:
        c.execute("INSERT INTO proactive_plans(plan_id,goal_id,session_id,origin_work_id,steps,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                  (pid, gid, None, "pwk_x", "[]", "running", t, t))
    return pid


def test_delete_goal_stops_its_running_plans(app):
    g = app.goals.create("买猫砂", "")
    other = app.goals.create("别的目标", "")
    mine, theirs = _plan(app, g["goal_id"]), _plan(app, other["goal_id"])
    app.goals.delete(g["goal_id"])
    st = lambda p: app.db.one("SELECT status FROM proactive_plans WHERE plan_id=?", (p,))["status"]  # noqa: E731
    assert st(mine) != "running" and st(theirs) == "running"


def test_complete_goal_still_stops_plans(app):
    g = app.goals.create("买猫砂", "")
    pid = _plan(app, g["goal_id"])
    app.goals.update(g["goal_id"], status="completed", celebrate=False)
    assert app.db.one("SELECT status FROM proactive_plans WHERE plan_id=?", (pid,))["status"] != "running"
