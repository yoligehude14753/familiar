# A17-001 遗忘时间窗 + A17-003 记忆确认 + BUG-05 管线索引与异步心跳，一次守完：
#   ① 解除话题时给墓碑写上解禁时刻，撤销解除置回 NULL（Forget.unblock / undo_unblock → forget_run.release / unrelease）；
#   ② 读侧围栏（Memory.fenced → turn_prompt.memory_hits 的 4 路固定要点）三档口径：活跃屏蔽全时挡、解禁过的墓碑只挡解禁之前
#      记下的内容、墓碑点过名的 claim_id 始终排除；
#   ③ 记忆页点「对，是这样」把「他人 / 临时未证实」的那条升格成 user_explicit，并丢掉那条短到期日（event / commitment 的到期日照留）；
#   ④ workflow_runs / workflow_steps 的两条读路径建了索引，心跳不在事件循环线程上写库。
# 跑：uv run pytest tests/test_forget_release.py
from __future__ import annotations

import threading

from pam.entry.rpc import Rpc
from pam.store.db import now


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def add_claim(app, **cols) -> None:
    cols.setdefault("created_at", now())
    cols.setdefault("status", "pending")
    cols.setdefault("target", "memory")
    keys = list(cols)
    with app.db.write() as c:
        c.execute(f"INSERT INTO memory_claims({','.join(keys)}) VALUES({','.join('?' * len(keys))})", tuple(cols[k] for k in keys))


def tombstone(app, term: str = "", claim_id: str = "", *, created_at: float | None = None, released_at: float | None = None) -> None:
    kind = "term" if term else "claim"
    with app.db.write() as c:
        c.execute("INSERT INTO forget_tombstones(tombstone_id, kind, term, claim_id, created_at, released_at) VALUES(?,?,?,?,?,?)",
                  (f"tomb:{kind}:{term or claim_id}", kind, term, claim_id or None, now() if created_at is None else created_at, released_at))


# ---------- ① 解除 / 撤销写墓碑的解禁时刻 ----------
def test_unblock_writes_release_time_and_undo_puts_it_back(app):
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 长期事实\n- 阿杰住在新街口\n")
    app.forget.topic(["阿杰"])
    seeds = app.db.all("SELECT term, released_at FROM forget_tombstones WHERE kind='term'")
    assert [r["term"] for r in seeds] == ["阿杰"] and seeds[0]["released_at"] is None  # 还在屏蔽：没解禁过
    label = app.forget.blocked()["topics"][0]["label"]
    app.forget.unblock_topic(label)  # 他解除了这一行话题
    assert app.db.one("SELECT released_at FROM forget_tombstones WHERE term='阿杰'")["released_at"] is not None
    app.forget.undo_unblock(label)  # 撤销解除：回到「还在屏蔽」
    assert app.db.one("SELECT released_at FROM forget_tombstones WHERE term='阿杰'")["released_at"] is None


def test_forgetting_again_clears_the_release(app):
    """解禁之后又忘一次：墓碑回到「还在屏蔽」，新记下的内容也挡——拦下的是新的遗忘，不是那次解禁。"""
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 长期事实\n- 阿杰住在新街口\n")
    app.forget.topic(["阿杰"])
    app.forget.unblock(["阿杰"])
    assert app.db.one("SELECT released_at FROM forget_tombstones WHERE term='阿杰'")["released_at"] is not None
    app.forget.topic(["阿杰"])
    assert app.db.one("SELECT released_at FROM forget_tombstones WHERE term='阿杰'")["released_at"] is None


# ---------- ② 读侧围栏：时间窗 + 编号排除 ----------
def test_fenced_blocks_all_while_active_and_only_old_rows_after_release(app):
    app.forget.block(["阿杰"])
    assert app.memory.fenced({"claim_id": "c1", "text": "阿杰住在新街口", "created_at": now()}) is True
    tombstone(app, "阿杰")
    app.forget.unblock(["阿杰"])  # 解禁：墓碑写上解禁时刻
    assert app.memory.fenced({"claim_id": "c2", "text": "阿杰住在新街口", "created_at": now() + 5}) is False  # 解禁之后记下的放行
    assert app.memory.fenced({"claim_id": "c3", "text": "阿杰住在新街口", "created_at": now() - 60}) is True  # 解禁之前记下的仍挡


def test_fenced_keeps_excluding_claim_ids_forever(app):
    tombstone(app, claim_id="clm_gone", released_at=now() - 10)
    row = {"claim_id": "clm_gone", "text": "一句和禁用说法无关的话", "created_at": now() + 60}
    assert app.memory.fenced(row) is True  # 删掉的那一条不会因为解禁回来


# ---------- ② 接到每轮注入的 4 路固定要点 ----------
def test_memory_hits_drops_fenced_boundary_row(app):
    add_claim(app, claim_id="c_b", kind="boundary", text="别提阿杰的事", explicit=1)
    assert "别提阿杰的事" in app.agent.prompt.memory_hits()
    app.forget.block(["阿杰"])  # 活跃屏蔽（禁用表）：全时挡
    assert "别提阿杰的事" not in app.agent.prompt.memory_hits()
    app.forget.unblock(["阿杰"])
    assert "别提阿杰的事" in app.agent.prompt.memory_hits()


def test_memory_hits_follows_tombstone_release_window(app):
    t0 = now() - 100
    add_claim(app, claim_id="c_old", kind="boundary", text="别提阿杰的事", explicit=1, created_at=t0)
    tombstone(app, "阿杰", created_at=t0 - 10)
    assert "别提阿杰的事" not in app.agent.prompt.memory_hits()  # 还在屏蔽的墓碑：挡
    with app.db.write() as c:
        c.execute("UPDATE forget_tombstones SET released_at=? WHERE kind='term' AND term='阿杰'", (now(),))
    assert "别提阿杰的事" not in app.agent.prompt.memory_hits()  # 解禁之后：解禁之前记下的那条仍挡
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET created_at=? WHERE claim_id='c_old'", (now() + 5,))
    assert "别提阿杰的事" in app.agent.prompt.memory_hits()  # 解禁之后记下的放行


# ---------- ③ 记忆确认把「他人 / 临时未证实」升格 ----------
async def test_confirm_upgrades_transient_claim_and_drops_short_expiry(app):
    soon = now() + 2 * 86400
    add_claim(app, claim_id="clm_t", kind="fact", text="同事说他住在新街口", status="demoted", origin="user_said",
              provenance="transient_third_party", valid_until=soon)
    new = (await rpc(app).call("memory.claims.confirm", {"claim_id": "clm_t"}, None))["claim_id"]
    assert new != "clm_t"  # 早退不再吞掉这一下确认：确实新建了一条取代它
    row = app.db.one("SELECT * FROM memory_claims WHERE claim_id=?", (new,))
    assert row["provenance"] == "user_explicit" and row["valid_until"] is None and row["explicit"] == 1


async def test_confirm_keeps_the_due_date_of_plans(app):
    due = now() + 3 * 86400
    add_claim(app, claim_id="clm_e", kind="event", text="周五去新街口拿材料", status="demoted", origin="user_said",
              provenance="transient_third_party", valid_until=due)
    new = (await rpc(app).call("memory.claims.confirm", {"claim_id": "clm_e"}, None))["claim_id"]
    row = app.db.one("SELECT * FROM memory_claims WHERE claim_id=?", (new,))
    assert row["provenance"] == "user_explicit" and row["valid_until"] == due  # 排期的到期日是事实本身，留着


# ---------- ④ 管线索引与异步心跳 ----------
def test_workflow_query_indexes_are_created(app):
    names = {r["name"] for r in app.db.all("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"ix_workflow_runs_wf", "ix_workflow_steps_run"} <= names
    plan = " ".join(r["detail"] for r in app.db.all(
        "EXPLAIN QUERY PLAN SELECT run_id FROM workflow_runs WHERE workflow=? AND status=? ORDER BY started_at DESC LIMIT 5",
        ("summarize", "succeeded")))
    assert "ix_workflow_runs_wf" in plan and "TEMP B-TREE" not in plan  # 排序跟着索引走，不再整表扫 + 临时排序


async def test_beat_once_writes_heartbeat_off_the_event_loop(app, monkeypatch):
    from pam.tasking.tasks import Scheduler

    async def tick():
        return None

    sched = Scheduler(app, app.db, app.cfg)
    seen: dict = {}
    beat = sched.beat

    def spy():
        seen["thread"] = threading.current_thread()
        beat()

    monkeypatch.setattr(sched, "tick", tick, raising=False)
    monkeypatch.setattr(sched, "beat", spy, raising=False)
    await sched.beat_once()
    assert seen["thread"] is not threading.main_thread()  # 心跳的同步写在 work 线程，不占事件循环
    assert app.db.kv_get("daemon.heartbeat_at")  # 心跳照样写进去了
