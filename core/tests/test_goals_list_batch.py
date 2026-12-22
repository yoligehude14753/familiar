# goals.list 批量查询：结果与逐条 _goal(ensure=False) 一致，查询次数不随目标数增长（goals-list N+1）。
# 跑法：uv run pytest tests/test_goals_list_batch.py
from pam.entry.goals_rpc import _goal
from pam.entry.rpc import Rpc


async def test_list_reads_one_worker_snapshot_without_live_scheduler_access(app, monkeypatch):
    import threading
    from pam.entry.goals_rpc import routes

    gid = app.goals.create("运行中的目标")["goal_id"]
    app.loops.start(gid, done_when="完成")
    owner = threading.get_ident()

    class OwnerRounds(dict):
        def __contains__(self, key):
            assert threading.get_ident() == owner, "worker accessed live scheduler state"
            return super().__contains__(key)

    monkeypatch.setattr(app.loops, "rounds", OwnerRounds({gid: object()}))
    connections = set()
    read = app.db._read

    def read_in_snapshot(sql, args, one):
        assert threading.get_ident() != owner, "goals.list read on event loop"
        connection = getattr(app.db._tl, "snap", None)
        assert connection is not None, "goals.list read outside snapshot"
        connections.add(id(connection))
        return read(sql, args, one)

    monkeypatch.setattr(app.db, "_read", read_in_snapshot)
    handler = next(r.fn for r in routes(app, None) if r.name == "goals.list")
    result = await handler({}, None)
    assert len(connections) == 1
    assert result["goals"][0]["loop"]["running"] is True
    assert result["goals"][0]["loop"]["waiting_for"] is None


def _seed(app, n: int, start: int = 0) -> list[str]:
    ids = []
    for k in range(start, start + n):
        g = app.goals.create(f"目标{k}", "s", "d")
        ids.append(g["goal_id"])
        app.goals.create(f"子{k}", parent_id=g["goal_id"])
        app.tasks.create(f"任务{k}", "p", "daily@09:00", goal_id=g["goal_id"])
        app.goals.add_update(g["goal_id"], f"进展{k}", "x")
        with app.db.write() as c:
            c.execute("INSERT INTO ideas(idea_id,title,summary,rationale,action,composite,dedup_key,expires_at,status,created_at)"
                      " VALUES(?,?,'s','r','a',0.5,?,9e12,'active',1)", (f"idea_{k}", f"点子{k}", f"idea_{k}"))
        app.goals.add_suggestion(g["goal_id"], f"idea_{k}")
        app.goals.add_suggestion(g["goal_id"], f"idea_gone_{k}")  # 点子不在：idea 为 null
    with app.db.write() as c:  # 一个线程被删：session_id 为 null
        c.execute("DELETE FROM sessions WHERE session_id=(SELECT thread_session_id FROM goals WHERE goal_id=?)", (ids[0],))
    return ids


def _count(app, monkeypatch) -> list[int]:
    """计数当前请求上下文（含派生工作线程），排除其他后台任务的查询。"""
    from contextvars import ContextVar

    active = ContextVar("count_goal_queries", default=False)
    active.set(True)
    n = [0]
    for name in ("all", "one"):
        orig = getattr(app.db, name)

        def wrap(*a, _o=orig, **k):
            if active.get():
                n[0] += 1
            return _o(*a, **k)
        monkeypatch.setattr(app.db, name, wrap)
    return n


async def test_goals_list_batch_matches_single_and_no_n_plus_one(app, monkeypatch):
    rpc = Rpc(app, background=lambda c: None)
    _seed(app, 2)
    got = (await rpc.call("goals.list", {"status": "all"}))["goals"]
    single = [_goal(app, g["goal_id"], ensure=False) for g in app.goals.list(None)]
    assert got == [{k: v for k, v in g.items() if k != "updates"} for g in single]  # 列表不带 updates，其余与 goals.get 相同
    first = next(g for g in got if g["title"] == "目标0")
    assert first["session_id"] is None and {s["idea"] is None for s in first["suggestions"]} == {True, False}
    assert first["task_ids"] and first["sub_goals"] and "updates" not in first
    detail = (await rpc.call("goals.get", {"goal_id": first["goal_id"]}))["goals"][0]
    assert detail["updates"]  # 活动点进详情再取

    n = _count(app, monkeypatch)
    await rpc.call("goals.list", {"status": "all"})
    small = n[0]
    monkeypatch.undo()
    _seed(app, 6, start=10)
    n = _count(app, monkeypatch)
    await rpc.call("goals.list", {"status": "all"})
    assert n[0] == small, (small, n[0])


def _loop_runs(app, gid: str, k: int) -> None:
    """开 loop，写两圈记录：一圈在今天之前（只算总用量），一圈今天（今天也算）。"""
    app.loops.start(gid, done_when="做完", origin="history")
    app.loops.save_state(gid, {"progress": f"做到 {k}", "next": "下一步", "tried": ["路 a"]})
    day = app.loops._day_start()
    with app.db.write() as c:
        c.executemany("INSERT INTO goal_loop_runs(run_id,goal_id,trigger,status,started_at,finished_at,note,tokens) VALUES(?,?,?,?,?,?,?,?)",
                      [(f"r{k}a", gid, "schedule", "done", day - 3600, day - 3500, "昨天那圈", 100 + k),
                       (f"r{k}b", gid, "manual", "quiet", day + 60, day + 70, "今天这圈", 7)])


async def test_goals_list_loop_fields_batched(app, monkeypatch):
    """带 loop 的目标：最近一圈、圈数、今天 / 总用量和逐条 view 一致，查询次数不随目标数增长（线上 900 个目标时逐条查占了 goals.list 大半耗时）。"""
    rpc = Rpc(app, background=lambda c: None)
    for k, gid in enumerate(_seed(app, 2)):
        _loop_runs(app, gid, k)
    got = (await rpc.call("goals.list", {"status": "all"}))["goals"]
    want = [{k: v for k, v in _goal(app, g["goal_id"], ensure=False).items() if k != "updates"} for g in app.goals.list(None)]
    assert got == want
    looped = [g for g in got if g["loop"]]
    assert len(looped) == 2
    one = next(g for g in looped if g["title"] == "目标1")["loop"]
    assert one["rounds"] == 2 and one["tokens_total"] == 108 and one["tokens_today"] == 7
    assert one["last_run"]["run_id"] == "r1b" and one["progress"] == "做到 1" and one["tried"] == ["路 a"]

    n = _count(app, monkeypatch)
    await rpc.call("goals.list", {"status": "all"})
    small = n[0]
    monkeypatch.undo()
    for k, gid in enumerate(_seed(app, 6, start=10), start=10):
        _loop_runs(app, gid, k)
    n = _count(app, monkeypatch)
    await rpc.call("goals.list", {"status": "all"})
    assert n[0] == small, (small, n[0])
