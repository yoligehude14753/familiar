# goals / goal_updates 两张表只由 goals.py 写（X33）：新写入口的取值 + 扫源码不许别处出现对这两张表的写语句。
import re
from pathlib import Path

from pam.tasking.goals import SYSTEM

SRC = Path(__file__).resolve().parent.parent / "src" / "pam"
WRITE = re.compile(r"\b(INSERT\s+(?:OR\s+\w+\s+)?INTO|UPDATE|DELETE\s+FROM|REPLACE\s+INTO)\s+(goals|goal_updates)\b", re.I)


def row(app, gid):
    return app.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,))


def test_no_writes_outside_goals_py():
    """扫代码（不是理解文字）：goals.py 以外的源文件里没有对 goals / goal_updates 的写语句。"""
    bad = []
    for p in sorted(SRC.rglob("*.py")):
        if p.relative_to(SRC).as_posix() == "tasking/goals.py":
            continue
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if WRITE.search(line):
                bad.append(f"{p.relative_to(SRC)}:{i}: {line.strip()}")
    assert bad == []


def test_detach_thread(app):
    gid = app.goals.create("目标 A", "")["goal_id"]
    sid = app.goals.get(gid)["thread_session_id"]
    assert sid
    app.goals.detach_thread([sid, "不存在"])
    new = row(app, gid)["thread_session_id"]
    assert new and new != sid  # 会话没了就接一个新的，读目标时不再补
    app.goals.detach_thread([])  # 空列表不报错


def test_set_loop_and_claim(app):
    gid = app.goals.create("目标 B", "")["goal_id"]
    app.goals.set_loop(gid, loop="active", loop_next_at=123.0, loop_wake_why="manual")
    r = row(app, gid)
    assert (r["loop"], r["loop_next_at"], r["loop_wake_why"]) == ("active", 123.0, "manual")
    assert app.goals.claim_loop(gid, 77.0) is True
    r = row(app, gid)
    assert (r["loop_next_at"], r["loop_wake_why"], r["loop_seen_at"]) == (None, None, 77.0)
    app.goals.set_loop(gid, loop="paused")
    assert app.goals.claim_loop(gid, 88.0) is False  # 只认 active
    assert row(app, gid)["loop_seen_at"] == 77.0


def test_create_preset(app):
    a = app.goals.create_preset("预设甲", "摘要", "unit_test_a", {"continuous": True})
    b = app.goals.create_preset("预设乙", "摘要", "unit_test_b", {"continuous": True})
    ra, rb = row(app, a), row(app, b)
    assert (ra["source"], ra["status"], ra["loop"], ra["preset"]) == (SYSTEM, "active", "active", "unit_test_a")
    assert rb["position"] == ra["position"] + 1
    assert ra["loop_seen_at"] == ra["created_at"]


def test_history_loop_writes(app):
    gid = app.goals.create("目标 C", "")["goal_id"]
    app.goals.set_loop_cfg(gid, {"k": 1})
    assert '"k"' in row(app, gid)["loop_cfg"]
    app.goals.recall(gid, {"recalled": True}, 500.0)
    r = row(app, gid)
    assert (r["status"], r["loop"], r["loop_reason"], r["updated_at"]) == ("retired", "finished", "recalled", 500.0)
    with app.db.write() as c:
        c.execute("UPDATE goals SET completed_at=9 WHERE goal_id=?", (gid,))
    app.goals.reopen(gid, {"origin": "x"})
    r = row(app, gid)
    assert (r["status"], r["completed_at"]) == ("active", None)


def test_delete_updates(app):
    gid = app.goals.create("目标 D", "")["goal_id"]
    u1 = app.goals.add_update(gid, "一", "", source="proactive")["update_id"]
    u2 = app.goals.add_update(gid, "二", "")["update_id"]
    ids = lambda: {r["update_id"] for r in app.db.all("SELECT update_id FROM goal_updates WHERE goal_id=?", (gid,))}  # noqa: E731
    before = ids()
    assert {u1, u2} <= before
    app.goals.delete_updates([u1])
    assert ids() == before - {u1}
    app.goals.delete_updates([])
