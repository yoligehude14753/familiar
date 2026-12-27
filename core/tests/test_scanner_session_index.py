# 验证扫描写事务内的会话隐私回写与查询范围。
# 在 core 下运行 pytest -n0 -q tests/test_scanner_session_index.py。
# 使用 Core 的测试环境和临时 SQLite 库。
import json
import sqlite3
import time

import pytest

from pam.agent_ingest.scanner import IDLE_S, Scanner
from pam.agent_ingest.sources import BY_ID
from pam.ingest import Accept, insert_observation
from pam.store.agent_sessions import AgentSessionsDB


@pytest.fixture
def scanner(tmp_path):
    db = AgentSessionsDB(tmp_path / "scanner.db")
    try:
        yield Scanner(db, lambda rows, **kwargs: Accept("committed"), device_id="mac")
    finally:
        db.close()


def _seed(c, key, ref, *, source="agent.claude_code", device="mac", sid="s"):
    entities = json.dumps([{"type": "privacy_session", "sid": sid, "files": []}, {"type": "tool", "value": "read"}])
    c.execute("INSERT INTO agent_observations(id,source,kind,observed_at,entities,raw_ref,device_id,content_hash,created_at) "
              "VALUES(?,?,'agent.intent',0,?,?,?,?,0)", (key, source, entities, ref, device, key))


@pytest.mark.parametrize("path", ["/会话/Ä%_A.jsonl", r"C:\会话\Ä%_A.jsonl"])
def test_session_ref_range_preserves_path_device_and_sid(scanner, path):
    uri = "file://" + path.replace("\\", "/")
    statements = []
    with scanner.db.write() as c:
        _seed(c, "legacy", path, source="agent:claude")
        _seed(c, "segment", path + "#seg0.0", source="agent.claude")
        _seed(c, "uri", uri)
        _seed(c, "ascii_segment", uri.replace("_A", "_a") + "#seg1.0")
        _seed(c, "different_case", uri.replace("_A", "_a"))
        _seed(c, "unicode", uri.replace("Ä", "ä") + "#seg0.0")
        _seed(c, "wildcards", uri.replace("%_", "01") + "#seg0.0")
        _seed(c, "nearby", uri + "!#seg0.0")
        _seed(c, "sid", uri, sid="another")
        _seed(c, "device", uri, device="other")
        _seed(c, "source", uri, source="agent.codex")
        c.set_trace_callback(statements.append)
        try:
            scanner._sync_session_meta(c, BY_ID["claude"], path, {"sid": "s", "privacy_files": ["/private"]})
        finally:
            c.set_trace_callback(None)
        queries = [sql for sql in statements if sql.startswith("SELECT") and "FROM agent_observations" in sql]
        assert len(queries) == 2
        for sql in queries:
            plan = " ".join(r["detail"] for r in c.execute("EXPLAIN QUERY PLAN " + sql))
            assert "ix_agent_observations_session_ref" in plan and "raw_ref>?" in plan and "raw_ref<?" in plan, plan
        for key, entities in c.execute("SELECT id,entities FROM agent_observations"):
            meta, tool = json.loads(entities)
            assert meta["files"] == (["/private"] if key in {"legacy", "segment", "uri", "ascii_segment"} else [])
            assert tool == {"type": "tool", "value": "read"}


def test_session_lookup_failure_rolls_back_checkpoint(scanner):
    def fail_lookup(*args):
        raise sqlite3.OperationalError("simulated lookup failure")

    path = "/work/session.jsonl"
    before = scanner.checkpoint(path)
    after = {**before, "offset": 1, "state": {"sid": "s", "privacy_files": ["/private"]}}
    with scanner.db.write() as c:
        _seed(c, "old", path + "#seg0.0")
        c.create_function("like", 3, fail_lookup)
    with pytest.raises(sqlite3.OperationalError):
        scanner.commit_chunk(BY_ID["claude"], path, before, [], after)
    assert scanner.checkpoint(path) == before


def test_sqlite_late_session_privacy_is_scoped_to_one_sid(app):
    """同一个外部库的两个会话共享 raw_ref，后续页的文件只应回写给对应 sid。"""
    scan = app.agent_ingest.scanner
    path = "/opencode.db"
    first = [{"sid": sid, "msg": {"role": "user", "text": f"{sid}-{i}"}} for sid in ("a", "b") for i in (1, 2)]
    second = [{"sid": "a", "msg": {"role": "tool", "text": "late", "tool": "read", "privacy_files": ["/private"]}}]
    for page, rows in enumerate((first, second), 1):
        result, _ = scan.consume_rows(BY_ID["opencode"], path, {"rows": rows, "cursor": {"page": page}, "more": True},
                                      1, 1, {"page": page - 1})
        assert result.committed
    assert scan.checkpoint(path + "#a")["state"]["privacy_files"] == ["/private"]
    stored = app.agent_db.all("SELECT entities FROM agent_observations WHERE raw_ref=? AND kind='agent.intent'", ("file://" + path + "#seg0.0",))
    meta = [json.loads(r["entities"])[0] for r in stored]
    files = {m["sid"]: m["files"] for m in meta}
    assert len(meta) == 2 and files["b"] == []
    assert files["a"] == ["/private"]


def test_sqlite_lookup_uses_sid_index_and_checks_path_and_device(scanner):
    path = "/data/opencode.db"
    ref = "file://" + path + "#seg0.0"
    statements = []
    with scanner.db.write() as c:
        for key, raw, device in (("right", ref, "mac"), ("device", ref, "other"),
                                 ("other_db", "file:///elsewhere/opencode.db#seg0.0", "mac"), ("bad", ref, "mac")):
            _seed(c, key, raw, source="agent.opencode", device=device)
        c.execute("UPDATE agent_observations SET entities='[' WHERE id='bad'")
        c.set_trace_callback(statements.append)
        try:
            scanner._sync_session_meta(c, BY_ID["opencode"], path, {"sid": "s", "privacy_files": ["/late"]})
        finally:
            c.set_trace_callback(None)
        query, = [sql for sql in statements if sql.startswith("SELECT") and "FROM agent_observations" in sql]
        plan = " ".join(r["detail"] for r in c.execute("EXPLAIN QUERY PLAN " + query))
        assert "ix_agent_observations_agent_sid" in plan and "<expr>=?" in plan, plan
        for key, entities in c.execute("SELECT id,entities FROM agent_observations"):
            if key == "bad":
                assert entities == "["
            else:
                assert json.loads(entities)[0]["files"] == (["/late"] if key == "right" else [])


# ---------- 独立验收：跨批次、设备/路径隔离、历史实体结构与写锁原子性 ----------
def _claude_user_line(sid, cwd, text):
    return {"type": "user", "sessionId": sid, "cwd": cwd, "gitBranch": "main",
            "timestamp": "2026-11-01T08:00:00Z", "message": {"role": "user", "content": text}}


def _claude_tool_line(sid, cwd, file_path):
    return {"type": "assistant", "sessionId": sid, "cwd": cwd, "gitBranch": "main",
            "timestamp": "2026-11-01T08:00:00Z",
            "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Read", "input": {"file_path": file_path}}]}}


def _push_lines(scan, src, path, lines, mtime):
    cp = scan.checkpoint(path)
    buf = "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines).encode()
    end = cp["offset"] + len(buf)
    return scan.consume_lines(src, path, buf, end, end, mtime, cp, expected=cp)


@pytest.mark.parametrize("path", ["/work/proj/s1.jsonl", r"C:\work\proj\s1.jsonl"])
def test_multibatch_late_privacy_updates_project_and_intent_after_restart(app, path):
    """首批闲置收尾出 project/intent/transcript；重启后下一批 Read 命中隐私路径，旧派生观察全部回写。"""
    src = BY_ID["claude"]
    now = time.time()
    scan = app.agent_ingest.scanner
    first = _push_lines(scan, src, path, [_claude_user_line("s1", "/work/proj", "第一批原话")], now - IDLE_S - 60)
    assert first.committed
    uri = "file://" + path.replace("\\", "/")
    old = app.agent_db.all("SELECT kind, raw_ref, entities FROM agent_observations WHERE source='agent.claude_code' ORDER BY kind")
    assert {r["kind"] for r in old} == {"agent.intent", "agent.project", "agent.transcript"}
    assert {r["raw_ref"] for r in old} == {uri, uri + "#seg0.0"}
    assert all(json.loads(r["entities"])[0]["files"] == [] for r in old)

    restarted = Scanner(app.agent_db, app.agent_ingest.accept)  # 进程重启后的新 Scanner，设备/前缀不变
    late = _push_lines(restarted, src, path, [_claude_tool_line("s1", "/work/proj", "/secret/private.txt")], now)
    assert late.committed and late.added == 0
    after = app.agent_db.all("SELECT kind, raw_ref, entities FROM agent_observations WHERE source='agent.claude_code' ORDER BY kind")
    assert len(after) == len(old)
    for r in after:
        meta = json.loads(r["entities"])[0]
        assert meta["type"] == "privacy_session" and meta["sid"] == "s1"
        assert meta["files"] == ["/secret/private.txt"]
        assert meta["session_file"] == path
    assert restarted.checkpoint(path)["state"]["privacy_files"] == ["/secret/private.txt"]


def test_same_sid_isolated_by_device_and_path_for_late_privacy(app):
    """同 sid + 同路径的本机/远端设备，以及同设备相邻路径：后到隐私只回写本设备本路径。"""
    src = BY_ID["claude"]
    now = time.time()
    local = app.agent_ingest.scanner
    remote = Scanner(app.agent_db, app.agent_ingest.accept, device_id="mac", prefix="node:mac:")
    shared = "/work/shared.jsonl"
    other = "/work/other.jsonl"
    for scan, path, text in ((local, shared, "本机共享路径"), (remote, shared, "远端共享路径"),
                             (local, other, "本机相邻路径")):
        assert _push_lines(scan, src, path, [_claude_user_line("same", "/work", text)], now - IDLE_S - 60).committed

    def files_for(device, path):
        uri = "file://" + path.replace("\\", "/")
        rows = app.agent_db.all("SELECT entities FROM agent_observations WHERE source='agent.claude_code' AND device_id IS ? "
                                "AND (raw_ref=? OR raw_ref LIKE ?)", (device, uri, uri + "#%"))
        assert rows
        return [json.loads(r["entities"])[0]["files"] for r in rows]

    assert all(f == [] for f in files_for(None, shared))
    assert all(f == [] for f in files_for("mac", shared))
    assert all(f == [] for f in files_for(None, other))

    assert _push_lines(remote, src, shared, [_claude_tool_line("same", "/work", "/secret/remote.txt")], now).committed
    assert all(f == ["/secret/remote.txt"] for f in files_for("mac", shared))
    assert all(f == [] for f in files_for(None, shared))
    assert all(f == [] for f in files_for(None, other))

    assert _push_lines(local, src, shared, [_claude_tool_line("same", "/work", "/secret/local.txt")], now).committed
    assert all(f == ["/secret/local.txt"] for f in files_for(None, shared))
    assert all(f == [] for f in files_for(None, other))
    assert all(f == ["/secret/remote.txt"] for f in files_for("mac", shared))


@pytest.mark.parametrize("src_id,path", [("claude", "/work/hist.jsonl"), ("opencode", "/work/hist.db")])
def test_historical_entity_shapes_are_preserved_and_not_cross_updated(scanner, src_id, path):
    """历史实体结构（字符串/旧对象/畸形 JSON/非数组/旧元数据）：不报错、不误改，只更新匹配 sid 的隐私会话实体。"""
    src = BY_ID[src_id]
    source = "agent.opencode" if src_id == "opencode" else "agent.claude_code"
    uri = "file://" + path
    shapes = {
        "legacy_strings": json.dumps(["/ws", "/file"]),
        "legacy_dicts": json.dumps([{"type": "path", "value": "/ws"}, {"type": "tool", "value": "read"}]),
        "malformed": "[",
        "object": json.dumps({"type": "privacy_session", "sid": "s", "files": []}),
        "other_sid": json.dumps([{"type": "privacy_session", "sid": "other", "files": []}]),
        "current": json.dumps([{"type": "privacy_session", "sid": "s", "files": []}, {"type": "tool", "value": "read"}]),
    }
    with scanner.db.write() as c:
        for i, (key, entities) in enumerate(shapes.items()):
            ref = uri if key == "legacy_dicts" else f"{uri}#seg{i}.0"
            c.execute("INSERT INTO agent_observations(id,source,kind,observed_at,entities,raw_ref,device_id,content_hash,created_at) "
                      "VALUES(?,?,'agent.intent',0,?,?,?,?,0)", (key, source, entities, ref, "mac", key))
        scanner._sync_session_meta(c, src, path, {"sid": "s", "privacy_files": ["/late"]})
        rows = {r["id"]: r["entities"] for r in c.execute("SELECT id, entities FROM agent_observations")}
        for key in ("legacy_strings", "legacy_dicts", "malformed", "object", "other_sid"):
            assert rows[key] == shapes[key]
        meta, tool = json.loads(rows["current"])
        assert meta["sid"] == "s" and meta["files"] == ["/late"] and tool == {"type": "tool", "value": "read"}


def test_deferred_and_stale_batches_do_not_rewrite_privacy(scanner):
    path = "/work/order.jsonl"
    before = scanner.checkpoint(path)
    after = {**before, "offset": 4, "state": {"sid": "s", "privacy_files": ["/late"]}}
    with scanner.db.write() as c:
        _seed(c, "old", "file://" + path + "#seg0.0")

    def old_files():
        return json.loads(scanner.db.one("SELECT entities FROM agent_observations WHERE id='old'")["entities"])[0]["files"]

    scanner.sink = lambda rows, *, source=None, device_id=None, conn=None: Accept("deferred", 0, "read_disabled")
    deferred = scanner.commit_chunk(BY_ID["claude"], path, before, [], after)
    assert deferred.status == "deferred" and scanner.checkpoint(path) == before and old_files() == []

    scanner.sink = lambda rows, *, source=None, device_id=None, conn=None: Accept("committed", 0)
    committed = scanner.commit_chunk(BY_ID["claude"], path, before, [], after)
    assert committed.committed and old_files() == ["/late"]
    stale = scanner.commit_chunk(BY_ID["claude"], path, before, [],
                                 {**after, "offset": 8, "state": {"sid": "s", "privacy_files": ["/stale"]}})
    assert stale.status == "stale" and old_files() == ["/late"]


def test_sync_failure_rolls_back_observations_and_after_commit(scanner):
    path = "/work/rollback-all.jsonl"
    before = scanner.checkpoint(path)
    after = {**before, "offset": 4, "state": {"sid": "s", "privacy_files": ["/private"]}}
    fired = []

    def sink(rows, *, source=None, device_id=None, conn=None):
        insert_observation(conn, {
            "id": "new", "source": "agent.claude_code", "kind": "agent.intent", "observed_at": 0,
            "entities": json.dumps([{"type": "privacy_session", "sid": "s", "files": []}]),
            "raw_ref": "file://" + path + "#seg1.0", "device_id": None, "content_hash": "new-hash",
            "created_at": 0, "ttl_until": None, "event_class": None, "event": None, "text": "new",
        }, agent=True)
        scanner.db.after_commit(lambda: fired.append(True))
        return Accept("committed", 1)

    scanner.sink = sink
    with scanner.db.write() as c:
        _seed(c, "old", "file://" + path + "#seg0.0")
        c.create_function("like", 3, lambda *a: (_ for _ in ()).throw(sqlite3.OperationalError("boom")))
    with pytest.raises(sqlite3.OperationalError):
        scanner.commit_chunk(BY_ID["claude"], path, before, [], after)
    assert scanner.checkpoint(path) == before
    assert scanner.db.one("SELECT COUNT(*) AS n FROM agent_observations WHERE id='new'")["n"] == 0
    assert scanner.db.one("SELECT COUNT(*) AS n FROM agent_observations WHERE id='old'")["n"] == 1
    assert fired == []


def test_sqlite_close_syncs_prior_observations_from_db_path(scanner):
    """SQLite 会话由 close_idle 收尾时，同步必须按库路径关联先前带 #sid 的观察。"""
    src = BY_ID["opencode"]
    path = "/work/close.db"
    now = time.time()
    state = {"sid": "s", "turns": 1, "cwd": "/work", "files": [], "privacy_files": ["/late"], "pending": []}
    with scanner.db.write() as c:
        c.execute("INSERT INTO agent_ingest_files(path, source_id, agent, size, mtime, offset, state, closed, seen_at, updated_at) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (path + "#s", "opencode", "opencode", 10, now - IDLE_S - 60, 10, json.dumps(state), 0, now, now))
        _seed(c, "old", "file://" + path + "#seg0.0", source="agent.opencode")
    scanner.sink = lambda rows, *, source=None, device_id=None, conn=None: Accept("committed", len(rows))
    scanner.now = lambda: now
    assert scanner.close_idle() == 1  # 收尾产生 project 观察；关键还在旧观察的隐私回写
    meta = json.loads(scanner.db.one("SELECT entities FROM agent_observations WHERE id='old'")["entities"])[0]
    assert meta["files"] == ["/late"]


def test_commit_page_deferred_rolls_back_prior_parts(scanner):
    """同页后一个会话拒收时，先前会话已写入的观察与水位不能跟着提交。"""
    src = BY_ID["opencode"]
    head = "/work/page.db"
    expected = scanner.checkpoint(head)
    before_state = {"sid": "a", "privacy_files": []}
    parts = [(head + "#a", expected, [], {"size": 0, "mtime": 1, "offset": 0, "state": before_state, "closed": False}),
             (head + "#b", expected, [], {"size": 0, "mtime": 1, "offset": 0, "state": {"sid": "b"}, "closed": False})]
    nxt_head = {"size": 1, "mtime": 1, "offset": 0, "state": {"cursor": {}, "more": True}, "closed": True}
    calls = []

    def sink(rows, *, source=None, device_id=None, conn=None):
        calls.append(len(rows))
        if len(calls) == 1:
            return Accept("committed", 0)
        if len(calls) == 2:
            insert_observation(conn, {
                "id": "part1", "source": "agent.opencode", "kind": "agent.intent", "observed_at": 0,
                "entities": json.dumps([{"type": "privacy_session", "sid": "a", "files": []}]),
                "raw_ref": "file://" + head + "#seg0.0", "device_id": None, "content_hash": "part1",
                "created_at": 0, "ttl_until": None, "event_class": None, "event": None, "text": "a",
            }, agent=True)
            return Accept("committed", 1)
        return Accept("deferred", 0, "read_disabled")

    scanner.sink = sink
    receipt = scanner.commit_page(src, head, expected, parts, nxt_head)
    assert receipt.status == "deferred"
    assert scanner.db.one("SELECT COUNT(*) AS n FROM agent_observations WHERE id='part1'")["n"] == 0
    assert scanner.db.one("SELECT COUNT(*) AS n FROM agent_ingest_files WHERE path LIKE ?", (head + "#%",))["n"] == 0
    assert scanner.checkpoint(head) == expected
