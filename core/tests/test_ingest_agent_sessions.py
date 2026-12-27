# 别的 AI 编程工具的会话怎么摘要：会话全文只标已读、不调模型；他打的话 / 项目 / 代码改动三类按周合起来摘（同项目排在一起），不再一条一次调用。
# 起因（11-12 线上）：一次回读进来十几万条，全文和长条目一条一次调用，排了几万次把模型占满。样例全是编的。
# 跑：uv run pytest tests/test_ingest_agent_sessions.py
from __future__ import annotations

from datetime import timezone

from conftest import finish, mk
from pam.agent_ingest import obs as producer
from pam.ingest import rollup
from pam.ingest import summarize as sm
from pam.ingest.summarize import Summarizer, plan

T0 = 1762700000.0  # 2025-11-09
ONLY_IN_TRANSCRIPT = "ASSISTANT-ONLY-MARK"
ONLY_IN_CODE = "CODE-BODY-MARK"


def session(agent: str, cwd: str, sid: str, ask: str, files: tuple[str, ...] = ("src/app.py", "src/util.py"), at: float = T0) -> list[dict]:
    """照采集端的写法出一次会话的全部观察：全文、他打的话、代码改动、项目信息。全文、他打的话、代码改动都超过 1500 字（旧逻辑会一条一次调用）。"""
    msgs = [{"role": "user", "text": f"{ask}。" + "把这块做完整一点 " * 200, "ts": at},
            {"role": "assistant", "text": f"{ONLY_IN_TRANSCRIPT} " + "我先看一下现有实现 " * 300},
            {"role": "tool", "tool": "edit", "files": list(files), "code": f"{ONLY_IN_CODE}\n" + "x = 1\n" * 500}]
    st = {"sid": sid, "cwd": cwd, "turns": 1, "tools": {"edit": 1}, "files": list(files), "last_ts": at}
    rows = producer.segment_rows(agent, st, {"index": 0, "part": 0, "msgs": msgs}, f"/tmp/{sid}.jsonl", at)
    return rows + [producer.project_row(agent, st, f"/tmp/{sid}.jsonl", at)]


def with_ids(rows: list[dict]) -> list[dict]:
    return [{**r, "id": f"obs_{i:012x}"} for i, r in enumerate(rows, 1)]


def test_kind_names_match_what_the_producer_writes():
    """摘要器认的类别名就是采集端写进来的类别名：全文一类、合并摘的三类，各有自己的类别说明。"""
    assert sm.AGENT_RAW in producer.KINDS
    assert sm.AGENT_DIGEST == set(producer.KINDS) - {sm.AGENT_RAW, "agent.toolchain"}
    kinds = {r["kind"] for r in session("codex", "/work/demo-shop", "s1", "给结账页加优惠码")}
    assert kinds == sm.AGENT_DIGEST | {sm.AGENT_RAW}
    for k in sm.AGENT_DIGEST:
        assert k in sm.KIND_HINT and sm.KIND_HINT[k] != sm.KIND_HINT["*"], k


def test_plan_skips_transcript_and_digests_the_rest():
    rows = with_ids(session("codex", "/work/demo-shop", "s1", "给结账页加优惠码") + session("codex", "/work/demo-blog", "s2", "给博客加订阅")
                    + session("codex", "/work/demo-shop", "s3", "优惠码过期要提示"))
    assert all(len(r["text"]) >= 1500 for r in rows if r["kind"] in (sm.AGENT_RAW, "agent.intent", "agent.code_change"))
    groups = plan(rows, timezone.utc)
    assert {g["mode"] for g in groups} == {rollup.SKIP, "digest"}  # 没有一条一次调用的组
    skip = next(g for g in groups if g["mode"] == rollup.SKIP)
    assert {o["kind"] for o in skip["obs"]} == {sm.AGENT_RAW} and len(skip["obs"]) == 3
    digests = [g for g in groups if g["mode"] == "digest"]
    assert sorted(g["kind"] for g in digests) == sorted(sm.AGENT_DIGEST)  # 三类各一组：三次会话合成三次调用
    for g in digests:
        assert len(g["obs"]) == 3 and {o["id"] for o in g["obs"]} <= {r["id"] for r in rows}
        projects = [sm.agent_project(o) for o in g["obs"]]
        assert projects == sorted(projects) and set(projects) == {"/work/demo-shop", "/work/demo-blog"}  # 同一个项目的挨着
    code = next(g for g in digests if g["kind"] == "agent.code_change")
    for o in code["obs"]:  # 代码改动只给文件名
        assert "src/app.py" in o["text"] and "src/util.py" in o["text"] and ONLY_IN_CODE not in o["text"] and len(o["text"]) < 300


def test_digest_task_uses_the_kind_hint(app):
    rows = with_ids(session("codex", "/work/demo-shop", "s1", "给结账页加优惠码"))
    s = mk(app, Summarizer)
    for g in plan(rows, timezone.utc):
        if g["mode"] != "digest":
            continue
        task = s.task(g, timezone.utc)
        assert sm.KIND_HINT[g["kind"]] in task and sm.KIND_HINT["*"] not in task and "共 1 条" in task
        assert ONLY_IN_TRANSCRIPT not in task and ONLY_IN_CODE not in task


async def test_transcripts_marked_read_without_model_call(app, fake_llm):
    """只有会话全文的一批（线上已经排着的那些就是这样被读到的）：不调模型、不出记忆条目，观察标成已摘要。"""
    rows = [r for r in session("codex", "/work/demo-shop", "s1", "给结账页加优惠码") + session("codex", "/work/demo-blog", "s2", "给博客加订阅")
            if r["kind"] == sm.AGENT_RAW]
    assert app.agent_ingest.sink(rows) == 2 and app.ingest.pending() == 2
    fake_llm.responder = lambda messages, role, tools: (_ for _ in ()).throw(AssertionError("会话全文不该调模型"))
    app.ingest_summarizer.kicked = True
    out = await app.ingest.observations_to_items()
    assert out["observations"] == 2 and out["items"] == 0 and out["pending"] == 0 and fake_llm.calls == []
    assert app.agent_db.one("SELECT COUNT(*) AS n FROM agent_observations WHERE kind=? AND summarized_at IS NULL", (sm.AGENT_RAW,))["n"] == 0
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_items")["n"] == 0
    assert app.agent_db.one("SELECT text FROM agent_observations o JOIN agent_observation_bodies b ON b.obs_id=o.id WHERE kind=? LIMIT 1", (sm.AGENT_RAW,))["text"]  # 原文还在，照样能查


async def test_whole_session_three_calls_and_no_transcript_in_prompts(app, fake_llm):
    rows = session("claude", "/work/demo-shop", "s1", "给结账页加优惠码") + session("claude", "/work/demo-shop", "s2", "优惠码过期要提示")
    assert app.agent_ingest.sink(rows) == len(rows)
    tasks = []

    def reply(messages, role, tools):
        tasks.append(messages[0]["content"])
        return finish(rows=[{"text": f"2025-11 他在 demo-shop 项目里做结账页的优惠码（第 {len(tasks)} 条）", "refs": ["o1", "o2"]}])

    fake_llm.responder = reply
    app.ingest_summarizer.kicked = True
    out = await app.ingest.observations_to_items()
    assert len(tasks) == 3 and out["items"] == 3 and out["pending"] == 0  # 两次会话八条观察：三类各合成一次调用
    assert all(ONLY_IN_TRANSCRIPT not in t and ONLY_IN_CODE not in t for t in tasks)
    assert {r["kind"] for r in app.db.all("SELECT kind FROM memory_items")} == sm.AGENT_DIGEST
    steps = [r["step"] for r in app.db.all("SELECT step FROM workflow_steps WHERE kind!='code'")]
    assert sorted(s.split("_", 1)[0] for s in steps) == ["digest"] * 3 and not any(sm.AGENT_RAW in s for s in steps)


def test_migrate_legacy_db_missing_later_columns_matches_digest(tmp_path):
    """旧版 pam.db（如 pre-release-040）缺少后增列（ingest_sources.deleted_at / observations.event_class）时迁移摘要必须逐列一致。"""
    import sqlite3
    from pam.store import agent_sessions

    pam = tmp_path / "pam.db"
    con = sqlite3.connect(str(pam))
    con.execute("PRAGMA user_version=1")
    con.execute("CREATE TABLE sessions (session_id TEXT PRIMARY KEY, kind TEXT, title TEXT)")
    con.execute("INSERT INTO sessions VALUES ('main', 'main', 'Main')")
    # Legacy ingest_sources WITHOUT deleted_at, items_count, and permission (NOT NULL DEFAULT columns!)
    con.execute("""CREATE TABLE ingest_sources (
        source TEXT PRIMARY KEY, platform TEXT NOT NULL, origin TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'idle',
        read_enabled INTEGER NOT NULL DEFAULT 1, sync_enabled INTEGER NOT NULL DEFAULT 1,
        cursor TEXT, last_synced_at REAL, error TEXT,
        created_at REAL NOT NULL, updated_at REAL NOT NULL)""")
    con.execute("INSERT INTO ingest_sources(source, platform, origin, created_at, updated_at) VALUES ('agent.claude', 'macos', 'local', 1.0, 2.0)")
    # Legacy observations WITHOUT event_class / event / ttl_until, with inline text
    con.execute("""CREATE TABLE observations (
        id TEXT PRIMARY KEY, source TEXT NOT NULL, kind TEXT NOT NULL, observed_at REAL NOT NULL,
        text TEXT, entities TEXT NOT NULL DEFAULT '[]', raw_ref TEXT, device_id TEXT,
        content_hash TEXT NOT NULL UNIQUE, created_at REAL NOT NULL, summarized_at REAL)""")
    con.execute("INSERT INTO observations(id, source, kind, observed_at, text, content_hash, created_at) VALUES ('o1', 'agent.claude', 'agent.turn', 1.0, 'hello', 'h1', 1.0)")
    con.commit()
    con.close()

    res = agent_sessions.migrate(tmp_path)
    assert not res.get("skipped")
    assert (tmp_path / "agent_sessions.db").is_file()
    adb = sqlite3.connect(str(tmp_path / "agent_sessions.db"))
    try:
        row = adb.execute("SELECT source, deleted_at FROM agent_ingest_sources WHERE source='agent.claude'").fetchone()
        assert row == ("agent.claude", None)
        obs = adb.execute("SELECT id, event_class FROM agent_observations WHERE id='o1'").fetchone()
        assert obs == ("o1", None)
    finally:
        adb.close()
