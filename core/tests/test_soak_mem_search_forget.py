# SOAK 回归：BUG-S3（大 agent_sessions.db 触发 Forget 的 json NameError）、BUG-S6（2 字 CJK 记忆搜索走 memory_fts，不再整表扫 claims）、
# memory_source._find_user 容忍 wire 上的 [u……] [时间] 头。
from __future__ import annotations

import time

from pam.mem import forget_run, memory_source
from pam.mem.memory_files import SECTIONS, page_items
from pam.store.db import now

SECRET = "soakkx7prv9"


async def test_forget_topic_with_large_agent_db_completes_clean(app):
    """agent_sessions.db 两张表都有 4,100+ 行时，ForgetScope.hit_rows / Forget.topic 不能再因缺 json 抛 NameError；
    执行完两侧库、comm_deliveries、messages 都不留 secret，verified_clean=True 且报告无 error。"""
    main = app.session_store.main_session_id()
    app.session_store.add_message(main, "user", f"请帮我忘掉 {SECRET} 这件事", message_id="msg_secret_u")
    t = now()
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,meta,created_at) VALUES(?,?,?,?,?,?)",
                  ("msg_secret_tool", main, "tool", f'{{"quote":"{SECRET}"}}', "{}", t))
        c.execute("INSERT INTO comm_deliveries(delivery_id,from_session,to_session,hop,status,created_at,text,meta) VALUES(?,?,?,?,?,?,?,?)",
                  ("dlv_secret", main, "side_secret", 1, "queued", t, f"转发 {SECRET}", "{}"))
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                  ("clm_secret", "fact", f"关于 {SECRET} 的记录", "x", "", "kept", "r", t))

    adb = app.agent_db
    assert adb is not None
    with adb.write() as c:
        c.executemany("INSERT INTO agent_observations(id,source,kind,observed_at,entities,raw_ref,content_hash,created_at) VALUES(?,?,?,?,?,?,?,?)",
                      [(f"a_noise_{i}", "agent.codex", "agent.transcript", t, "[]", "", f"h-a_noise_{i}", t) for i in range(4100)])
        c.executemany("INSERT INTO agent_observation_bodies(obs_id,text) VALUES(?,?)",
                      [(f"a_noise_{i}", f"第 {i} 条无关会话记录") for i in range(4100)])
        c.execute("INSERT INTO agent_observations(id,source,kind,observed_at,entities,raw_ref,content_hash,created_at) VALUES(?,?,?,?,?,?,?,?)",
                  ("a_secret", "agent.codex", "agent.transcript", t, "[]", "", "h-a_secret", t))
        c.execute("INSERT INTO agent_observation_bodies(obs_id,text) VALUES(?,?)", ("a_secret", f"关于 {SECRET} 的会话正文"))

    # 直接走大表命中路径（原先在这里 json.dumps 抛 NameError）
    scope = forget_run.make_scope(app, [SECRET])
    d = forget_run.Conn(app)
    assert scope.hit_rows(d, "agent_observations", ("raw_ref", "entities"), extra=("id",)) == []
    assert len(scope.hit_rows(d, "agent_observation_bodies", ("text",), extra=("obs_id",))) == 1

    res = app.forget.topic([SECRET])
    assert res["verified_clean"] is True, res
    assert res["errors"] == [] and res["residue"] == []
    assert app.forget._last_errors == []
    assert "NameError" not in str(res)

    # 主库：messages / comm_deliveries / memory_claims 都不留原文；无关数据还在
    for table, cols in (("messages", ("content", "tool_calls", "meta")),
                        ("comm_deliveries", ("text", "error", "meta")),
                        ("memory_claims", ("text", "quote", "topic"))):
        where = " OR ".join(f"CAST({c} AS TEXT) LIKE ?" for c in cols)
        n = app.db.one(f"SELECT COUNT(*) AS n FROM {table} WHERE {where}", [f"%{SECRET}%"] * len(cols))["n"]
        assert n == 0, f"{table} 还留着 secret"
    # agent_sessions.db：命中的观察和正文删掉，4,100 条无关行保留
    for table, cols in (("agent_observations", ("entities", "raw_ref", "event")),
                        ("agent_observation_bodies", ("text",))):
        where = " OR ".join(f"CAST({c} AS TEXT) LIKE ?" for c in cols)
        n = adb.one(f"SELECT COUNT(*) AS n FROM {table} WHERE {where}", [f"%{SECRET}%"] * len(cols))["n"]
        assert n == 0, f"{table} 还留着 secret"
    assert adb.one("SELECT COUNT(*) AS n FROM agent_observations")["n"] == 4100
    assert adb.one("SELECT COUNT(*) AS n FROM agent_observation_bodies")["n"] == 4100


def _seed_claims(app, rows):
    with app.db.write() as c:
        c.executemany("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                      [(cid, kind, text, "x", quote, status, "r", created) for cid, kind, text, quote, status, created in rows])


def test_memory_search_uses_fts_and_only_renders_candidates(app, monkeypatch):
    """2 字 CJK 查询走 memory_fts 的 bigrams 预筛，只渲染候选 claim，匹配准确且不整表扫 memory_claims。"""
    rows = [("clm_sushi_kept", "preference", "用户最爱吃寿司", "", "kept", time.time()),
            ("clm_sushi_pending", "fact", "用户周末想订寿司店", "", "pending", time.time() - 5)]
    rows += [(f"clm_noise_{i}", "fact", f"无关记录第{i}条：今天天气不错", "", "kept", time.time() - i * 0.001)
             for i in range(300)]
    _seed_claims(app, rows)
    app.memory.reindex()

    sqls: list[str] = []
    sv_calls: list[str] = []
    fts_match: list[tuple] = []
    real_all = app.db.all
    real_fts = app.memory._fts_query
    real_sv = memory_source.source_view

    def spy_all(sql, args=()):
        sqls.append(sql + " || " + repr(args))
        return real_all(sql, args)

    def spy_fts(long_match, short_terms, kind_sql, v3, long_terms=None):
        fts_match.append((long_match, list(short_terms), kind_sql, v3, list(long_terms or [])))
        return real_fts(long_match, short_terms, kind_sql, v3, long_terms)

    def spy_sv(app_, r):
        sv_calls.append(r["claim_id"])
        return real_sv(app_, r)

    monkeypatch.setattr(app.db, "all", spy_all)
    monkeypatch.setattr(app.memory, "_fts_query", spy_fts)
    monkeypatch.setattr(memory_source, "source_view", spy_sv)

    res = app.search.query("寿司", types=["memory"], limit=10)
    items = [it for g in res["groups"] if g["type"] == "memory" for it in g["items"]]
    by_id = {it["id"]: it for it in items}
    assert set(by_id) == {"clm_sushi_kept", "clm_sushi_pending"}
    assert by_id["clm_sushi_kept"]["source"] == "long_term"
    assert by_id["clm_sushi_pending"]["source"] == "pending"
    assert "寿司" in by_id["clm_sushi_kept"]["snippet"]

    # 命中了 memory_fts 的 claim 投影（2 字词走 bigrams），且只渲染候选
    assert any(kind_sql == " AND kind='claim'" and short == ["寿司"] for _, short, kind_sql, _, _ in fts_match)
    assert any("memory_fts" in s.lower() and " match " in s.lower() and "~寿司~" in s for s in sqls)
    assert set(sv_calls) <= {"clm_sushi_kept", "clm_sushi_pending"}
    assert not any(cid.startswith("clm_noise_") for cid in sv_calls)

    # 任何 memory_claims 查询都限定在候选 / 存在性上，不再全表拉取后再在 Python 过滤
    for s in sqls:
        low = s.lower()
        if "from memory_claims" in low and "memory_claims" in low:
            assert "claim_id in" in low or "limit 1" in low, s

    # 空候选直接返回空五节且不查库
    seen: list[str] = []
    sqls.clear()
    monkeypatch.setattr(app.db, "all", lambda sql, args=(): seen.append(sql) or real_all(sql, args))
    assert page_items(app, short=False, claim_ids=set()) == {k: [] for k in SECTIONS}
    assert seen == []

    # 无命中：不扫全表、走 FTS 空候选，耗时远低于 20ms
    monkeypatch.setattr(app.db, "all", spy_all)
    app.search.query("龘靐", types=["memory"])  # 预热
    best = min(_timed_memory_search(app, "龘靐") for _ in range(3))
    assert best < 20.0, f"no-hit memory search took {best:.2f}ms"


def _timed_memory_search(app, query: str) -> float:
    t0 = time.perf_counter()
    res = app.search.query(query, types=["memory"], limit=10)
    dt = (time.perf_counter() - t0) * 1000.0
    assert res["groups"] == []
    return dt


def test_memory_search_like_fallback_when_fts_not_populated_for_claims(app, monkeypatch):
    """索引里还没有 claim 行（例如测试 / 老库直接灌了 claims）时退回 SQL LIKE 粗筛，仍能搜到。"""
    _seed_claims(app, [("clm_like", "preference", "用户爱喝拿铁咖啡", "", "kept", time.time())])
    sqls: list[str] = []
    real_all = app.db.all

    def spy_all(sql, args=()):
        sqls.append(sql + " || " + repr(args))
        return real_all(sql, args)

    monkeypatch.setattr(app.db, "all", spy_all)
    res = app.search.query("拿铁", types=["memory"], limit=10)
    ids = [it["id"] for g in res["groups"] if g["type"] == "memory" for it in g["items"]]
    assert ids == ["clm_like"]
    assert any("memory_claims" in s and " like " in s.lower() and "拿铁" in s for s in sqls)


def test_find_user_accepts_wire_header_prefixed_quote_and_rejects_fabricated():
    rows = [{"message_id": "msg_1", "role": "user", "content": "[NOFAULT] SOAK_A_NOTE 记住：我最爱寿司 [M:A_NOTE_1]",
             "meta": "{}", "created_at": 1.0}]
    raw = "记住：我最爱寿司"
    wire = "[uabcdef] [2026-12-27 周日 03:31 Asia/Shanghai]\n记住：我最爱寿司"
    wire_no_time = "[u123456]\n我最爱寿司"
    assert memory_source._find_user(rows, raw, "用户提到寿司") is rows[0]
    assert memory_source._find_user(rows, wire, "用户提到寿司") is rows[0]
    assert memory_source._find_user(rows, wire_no_time, "用户提到寿司") is rows[0]
    # 编造的 quote 仍拒；只有 wire 头没有正文也拒
    assert memory_source._find_user(rows, "[uabcdef] [2026-12-27 周日 03:31 Asia/Shanghai]\n他最爱吃拉面", "用户提到拉面") is None
    assert memory_source._find_user(rows, "他最爱吃拉面", "用户提到拉面") is None
    assert memory_source._find_user(rows, "[uabcdef] [2026-12-27 周日 03:31 Asia/Shanghai]\n", "用户提到寿司") is None
