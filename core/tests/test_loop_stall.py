# 事件循环不被同步重活卡住（线上 11-16：memory.forget 一条卡事件循环 24–250 s、撤回 2–4 s，ws 心跳超时断开）：
# - 遗忘清扫的比对（forget_run.Near）结果与原来逐句比完全一样；
# - 线程里发的事件交回事件循环线程通知（EventBus）；
# - 记忆页的删 / 撤回、聊天里的遗忘工具在记忆操作线程里做：做的时候事件循环照常转，事件照常送到；
# - 整理一轮里的多次 reindex 只做一次、在重活子进程里做（memory_reindex）；别的任务调 reindex 照旧当场做；
# - goals.list 分页、轻量列表。
# 跑法：uv run pytest tests/test_loop_stall.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio
import random
import threading
import time

import pytest

from pam.base.textsim import overlap
from pam.mem.forget_run import Near
from pam.entry.rpc import Rpc

SAMPLES = ["我下周三要去杭州出差，住在西湖边", "他喜欢喝美式咖啡，不加糖", "Alice prefers tea over coffee in the morning",
           "提醒我给妈妈买生日礼物", "……！！", "AB：C。", "去杭州", "west lake trip next Wednesday", "喝咖啡",
           '{"type":"delta.reasoning","text":"用户下周三去杭州出差"}', "我下周三要去杭州", "完全无关的一句话关于天气", ""]


def _naive(texts, thr, s):
    texts = [t for t in (x.strip() for x in texts) if len(t) >= 4]
    return any(t in s or overlap(s, t) >= thr for t in texts)


def test_near_matches_naive_overlap():
    rnd = random.Random(7)
    pool = SAMPLES + ["".join(rnd.choice("我你他去杭州西湖咖啡茶的了是 ab,.!") for _ in range(rnd.randint(0, 40))) for _ in range(300)]
    for thr in (0.5, 0.8, 1.0):
        for _ in range(40):
            texts = [t for t in rnd.sample(pool, 6) if len(t.strip()) >= 4]
            near = Near(texts, thr)
            for s in pool:
                assert near(s) == _naive(texts, thr, s), (thr, texts, s)

async def test_emit_from_thread_dispatches_on_loop(app):
    loop_tid = threading.get_ident()
    seen: list[tuple[str, int]] = []
    app.bus.observe(lambda ev: seen.append((ev["event"], threading.get_ident())) if ev["event"] == "x.test" else None)
    q = app.bus.subscribe(lambda ev: ev["event"] == "x.test")
    await asyncio.to_thread(app.bus.emit, "x.test", {"a": 1})
    ev = await asyncio.wait_for(q.get(), 2)
    assert ev["payload"] == {"a": 1} and ev["seq"]
    assert seen == [("x.test", loop_tid)]


SESSION_QUERY = "SELECT s.*, (SELECT COUNT(*) AS n FROM messages"


@pytest.mark.parametrize("method, params, query", [
    ("sessions.list", {}, SESSION_QUERY),
    ("sessions.get", {"session_id": "main"}, SESSION_QUERY),
    ("chat.unread_count", {}, SESSION_QUERY),
    ("chat.mark_seen", {"session_id": "main"}, SESSION_QUERY),
    ("session.mark_unread", {"session_id": "main"}, SESSION_QUERY),
    ("proactive.discover.list", {}, "SELECT * FROM proactive_exits WHERE exit!="),
    ("sources.list", {}, "SELECT * FROM ingest_sources ORDER BY"),
    ("sources.list", {"control_only": True}, "SELECT * FROM ingest_sources ORDER BY"),
])
async def test_rpc_slow_reads_off_loop(app, monkeypatch, method, params, query):
    from pam.initiative import card_state

    app.session_store.main_session_id()
    loop_thread = threading.current_thread()
    reads, reconciles = [], []
    read, reconcile = app.db.all, card_state.reconcile

    def track(sql, *args, **kwargs):
        if sql.startswith(query):
            reads.append(threading.current_thread())
        return read(sql, *args, **kwargs)

    def track_reconcile(*args, **kwargs):
        reconciles.append(threading.current_thread())
        return reconcile(*args, **kwargs)

    monkeypatch.setattr(app.db, "all", track)
    monkeypatch.setattr(card_state, "reconcile", track_reconcile)
    await Rpc(app, background=asyncio.ensure_future).call(method, params)
    assert reads and all(thread is not loop_thread for thread in reads), (method, reads)
    if method == "proactive.discover.list":
        assert reconciles == [loop_thread]


async def test_mark_seen_does_not_consume_reply_arriving_while_queued(app, monkeypatch):
    from pam.chat import sessions
    from pam.jobs import bg

    store = app.session_store
    sid = store.new_session("side")
    at = time.time() + 1
    clock = [at]
    monkeypatch.setattr(sessions, "now", lambda: clock[0])
    dispatch = bg.current().thread

    async def deliver_before_start(fn, *args, **kwargs):
        clock[0] = at + 2
        store.add_message(sid, "assistant", "刚送达", created_at=at + 1)
        return await dispatch(fn, *args, **kwargs)

    monkeypatch.setattr(bg.current(), "thread", deliver_before_start)
    result = await Rpc(app, background=asyncio.ensure_future).call("chat.mark_seen", {"session_id": sid})
    assert result == {"unread_count": 1}
    assert store.session(sid)["seen_at"] == at


async def test_manual_unread_after_queued_mark_seen_wins(app, monkeypatch):
    from pam.jobs import bg

    store = app.session_store
    sid = store.new_session("side")
    rpc = Rpc(app, background=asyncio.ensure_future)
    queued, resume = asyncio.Event(), asyncio.Event()
    dispatch = bg.current().thread

    async def pause_seen(fn, *args, **kwargs):
        if kwargs.get("name") == "chat.mark_seen":
            queued.set()
            await resume.wait()
        return await dispatch(fn, *args, **kwargs)

    monkeypatch.setattr(bg.current(), "thread", pause_seen)
    seen = asyncio.create_task(rpc.call("chat.mark_seen", {"session_id": sid}))
    await asyncio.wait_for(queued.wait(), 5)
    unread = asyncio.create_task(rpc.call("session.mark_unread", {"session_id": sid}))
    await asyncio.sleep(0)
    resume.set()
    assert await seen == {"unread_count": 0}
    assert await unread == {"unread_count": 1}
    assert store.session(sid)["manual_unread"] == 1


async def _ticks_during(coro, every: float = 0.02) -> tuple[object, int, float]:
    """跑 coro 的同时每 every 秒醒一次：返回 (结果, 醒了几次, 最长一次晚醒秒数)。"""
    stop, n, worst = asyncio.Event(), [0], [0.0]

    async def tick():
        while not stop.is_set():
            t = time.monotonic()
            await asyncio.sleep(every)
            worst[0] = max(worst[0], time.monotonic() - t - every)
            n[0] += 1
    tk = asyncio.ensure_future(tick())
    try:
        out = await coro
    finally:
        stop.set()
        await tk
    return out, n[0], worst[0]


def _claim(app, cid: str, text: str) -> None:
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id, kind, text, status, run_id, created_at) VALUES(?,?,?,?,?,?)",
                  (cid, "fact", text, "kept", "r", time.time()))


async def test_memory_retract_and_forget_do_not_block_loop(app, monkeypatch):
    from pam.mem import memory_source
    from pam.store.events import MEMORY_UPDATED

    _claim(app, "c_slow1", "他每周二晚上去游泳")
    _claim(app, "c_slow2", "他住在杭州西湖区")
    rpc = Rpc(app, background=lambda c: None)
    real_done, real_cascade = memory_source._done, app.forget.cascade
    workers: set[int] = set()

    def slow_done(*a, **k):  # 大库上提交 + 重建索引要几秒：这里用 sleep 顶替
        workers.add(threading.get_ident())
        time.sleep(0.6)
        return real_done(*a, **k)

    def slow_cascade(*a, **k):
        workers.add(threading.get_ident())
        time.sleep(0.6)
        return real_cascade(*a, **k)
    monkeypatch.setattr(memory_source, "_done", slow_done)
    monkeypatch.setattr(app.forget, "cascade", slow_cascade)
    q = app.bus.subscribe(lambda ev: ev["event"] == MEMORY_UPDATED)

    r, n, worst = await _ticks_during(rpc.call("memory.retract", {"claim_id": "c_slow1"}, None))
    assert r == {"retracted": 1}
    assert n >= 10 and worst < 0.3, (n, worst)
    assert (await asyncio.wait_for(q.get(), 2))["payload"]["retracted"] == 1

    r, n, worst = await _ticks_during(rpc.call("memory.forget", {"claim_id": "c_slow2"}, None))
    assert r["forgotten"] >= 1
    assert n >= 10 and worst < 0.3, (n, worst)
    assert threading.get_ident() not in workers and len(workers) == 1  # 都在同一条记忆操作线程里
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='c_slow2'")["status"] == "forgotten"


async def test_memory_ops_keep_arrival_order(app, monkeypatch):
    from pam.mem import memory_source

    for i in range(4):
        _claim(app, f"c_ord{i}", f"第{i}件互不相干的事情编号{i}")
    order: list[str] = []
    real = memory_source.retract

    def rec(app_, ids, *a, **k):
        order.append(ids[0])
        time.sleep(0.05)
        return real(app_, ids, *a, **k)
    monkeypatch.setattr(memory_source, "retract", rec)
    rpc = Rpc(app, background=lambda c: None)
    await asyncio.gather(*(rpc.call("memory.retract", {"claim_id": f"c_ord{i}"}, None) for i in range(4)))
    assert order == [f"c_ord{i}" for i in range(4)]


async def test_goals_list_pages_and_lite(app):
    for k in range(7):
        app.goals.create(f"目标{k}", "s", "很长的说明" * 100)
    rpc = Rpc(app, background=lambda c: None)
    full = (await rpc.call("goals.list", {}, None))["goals"]
    got, cur = [], None
    while True:
        r = await rpc.call("goals.list", {"limit": 3, **({"cursor": cur} if cur else {})}, None)
        assert r["total"] == len(full)
        got += r["goals"]
        cur = r["next_cursor"]
        if cur is None:
            break
    assert [g["goal_id"] for g in got] == [g["goal_id"] for g in full]
    lite = (await rpc.call("goals.list", {"view": "lite"}, None))["goals"]
    assert [g["goal_id"] for g in lite] == [g["goal_id"] for g in full]
    assert all(len(g["description"]) <= 200 for g in lite) and lite[0]["title"] == full[0]["title"]
    for bad in ({"limit": 0}, {"limit": "3"}, {"cursor": "x", "limit": 2}, {"view": "tiny"}):
        try:
            await rpc.call("goals.list", bad, None)
        except Exception as e:  # noqa: BLE001
            assert getattr(e, "code", "") == "bad_request", bad
        else:
            raise AssertionError(bad)


async def test_forget_tool_runs_off_loop(app, monkeypatch):
    from pam.mem import forget
    from pam.base.tool_api import ToolContext

    workers: list[int] = []

    def slow_plan(queries, sid, *, request_id):
        assert request_id == ctx.turn["input_id"]
        workers.append(threading.get_ident())
        time.sleep(0.6)
        return {"plan_id": "p1", "matches": {}}

    def slow_confirm(plan_id, sid):
        workers.append(threading.get_ident())
        time.sleep(0.6)
        return {"cleared": [], "deleted": 0, "plan_id": plan_id}
    monkeypatch.setattr(app.forget, "plan", slow_plan)
    monkeypatch.setattr(app.forget, "confirm", slow_confirm)
    monkeypatch.setattr("pam.tasking.forget_card.attach", lambda app_, sid, plan, queries, topic="": {**plan, "card": True})
    ctx = ToolContext(session_id="main", origin="chat", audience="chat", turn={"input_id": app.session_store.add_message("main", "user", "忘掉吧")}, turn_id=NO_TURN, allow=ALLOW_ALL)  # 确认遗忘要有他本人这一轮的消息（R1 来源校验）

    r, n, worst = await _ticks_during(forget._plan(app, ctx, {"queries": ["阿杰"]}))
    assert r == {"plan_id": "p1", "matches": {}, "card": True}
    assert n >= 10 and worst < 0.3, (n, worst)
    r, n, worst = await _ticks_during(forget._confirm(app, ctx, {"plan_id": "p1"}))
    assert r["plan_id"] == "p1" and n >= 10 and worst < 0.3, (n, worst)
    assert threading.get_ident() not in workers and len(set(workers)) == 1
    hidden = ToolContext(session_id="main", origin="proactive", audience="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    assert "error" in await forget._confirm(app, hidden, {"plan_id": "p1"}) and len(workers) == 2  # 不是用户本人：不进线程、不执行


async def test_consolidate_reindexes_once_per_round(app, monkeypatch):
    mem = app.memory
    real_files = mem.diary_files
    runs: list[int] = []
    ev: list[tuple] = []
    app.job_manager.registry.listeners.append(lambda j, old, new: ev.append((j.kind, new)))

    def counted(*a, **k):  # 真正重建一次就读一次日记清单
        runs.append(threading.get_ident())
        return real_files(*a, **k)
    monkeypatch.setattr(mem, "diary_files", counted)
    other: list[int] = []
    go, done = asyncio.Event(), asyncio.Event()

    async def elsewhere():  # 整理进行中，别的任务（聊天里记一条）调 reindex：当场做
        await go.wait()
        mem.reindex()
        other.append(len(runs))
        done.set()
    chat = asyncio.ensure_future(elsewhere())  # 整理开始前就有的任务，不在这一轮里

    async def fake_round(trigger="manual"):
        mem.append_diary(["- 最近开始学游泳"], "记一笔")  # 写日记顺带 reindex
        mem.reindex()
        go.set()
        await done.wait()
        mem.reindex()
        assert len(runs) == 1  # 只有别的任务那一次
        return {"outcome": "applied", "applied": 1}
    monkeypatch.setattr(mem, "_consolidate", fake_round)
    monkeypatch.setattr(mem, "_backlog", lambda: (0, 0, False))
    r = await mem.consolidate("manual")
    await chat
    assert r["rounds"] == 1 and other == [1]
    assert len(runs) == 2  # 一轮做一次：段尾那次是子进程里做的，登记表里有一条 memory_reindex 成功
    assert [n for k, n in ev if k == "memory_reindex"][-1] == "succeeded"
    assert any("游泳" in h["text"] for h in mem.search("游泳"))
    mem.reindex()
    assert len(runs) == 3  # 段外照旧当场做


def test_observation_prefilter_keeps_every_term_hit(app, monkeypatch):
    from pam.mem import forget
    from pam.mem.forget import maybe_hit_sql, obs_hits, term_hit

    monkeypatch.setattr(forget, "OBS_BATCH", 70)  # 分很多段读

    rnd = random.Random(3)
    alpha = list("阿杰李明华杭州咖啡 abcANNannual's-") + ["İ", "K", "É", "é", "Ann", "ANN"]
    rows = [(f"o{i}", "".join(rnd.choice(alpha) for _ in range(rnd.randint(0, 20))),
             rnd.choice([None, "", "raw:" + "".join(rnd.choice(alpha) for _ in range(5))]), rnd.choice(["[]", '["阿杰"]', '["Ann"]']), f"h{i}")
            for i in range(3000)]
    with app.db.write() as c:
        c.executemany("INSERT INTO observations(id, source, kind, observed_at, raw_ref, entities, content_hash, created_at)"
                      " VALUES(?,'s','k',0,?,?,?,0)", [(i, ref, ents, h) for i, _, ref, ents, h in rows])
        c.executemany("INSERT INTO observation_bodies(obs_id, text) VALUES(?,?)", [(i, text) for i, text, *_ in rows])

    def ids(sql, args, terms, ex):
        return {r["id"] for r in app.db.all(f"SELECT o.id, b.text, o.raw_ref, o.entities FROM observations o JOIN observation_bodies b ON b.obs_id=o.id{sql}", args)
                if term_hit(f"{r['text']} {r['raw_ref'] or ''} {r['entities'] or ''}", terms, ex)}
    for terms in (["阿杰"], ["ann"], ["k"], ["i"], ["杭州", "ann"], ["josé"], ["李明"]):
        where, args = maybe_hit_sql(terms)
        assert bool(where) == (terms != ["josé"])  # 有非 ASCII 大小写字母的说法不筛
        for ex in ((), ("李明华",)):
            want = ids("", [], terms, ex)
            assert ids(where, args, terms, ex) == want, (terms, ex)
            assert {r["id"] for r in obs_hits(app.db, "id, text, raw_ref, entities", terms)
                    if term_hit(f"{r['text']} {r['raw_ref'] or ''} {r['entities'] or ''}", terms, ex)} == want, (terms, ex)
    where, args = maybe_hit_sql(["ann"])
    ascii_lower = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")  # SQLite 的 lower()
    blobs = [f"{t} {ref or ''} {ent}" for _, t, ref, ent, _ in rows]
    kept = sum(1 for b in blobs if "ann" in b.translate(ascii_lower) or "\u0130" in b or "\u212a" in b)
    assert app.db.one(f"SELECT COUNT(*) AS n FROM observations o JOIN observation_bodies b ON b.obs_id=o.id{where}", args)["n"] == kept < len(rows)  # 真筛掉了，只留可能命中的
