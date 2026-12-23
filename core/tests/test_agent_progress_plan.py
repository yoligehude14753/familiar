# 进度读取（remote.progress_many）的语句计划与合成对账：
# 1) 只走覆盖索引 ix_agent_ingest_files_progress，不扫含大 state JSON 的 agent_ingest_files 表页；
# 2) 读取本身不写库（不建索引 / 不补列 / 不改 kv）；
# 3) 合计同 SID 去重、first_ts 回退 mtime、left、SQLite 头/子会话、设备 id 里 % _ 的字面前缀都对得上。
from __future__ import annotations

import json

import pytest

from pam.agent_ingest.remote import TOTALS_KEY, Remote
from pam.agent_ingest.scanner import Scanner
from pam.agent_ingest.sources import BY_ID, SOURCES
from pam.store.db import DB

LARGE = "待处理工具输出 " * 5000

ROWS = [
    # device id 带 _：macx1 不能被 node:mac_1:% 当成同一台
    {"path": "node:mac_1:/h/a.jsonl", "source_id": "claude", "agent": "claude", "mtime": 100.0,
     "state": {"sid": "shared", "first_ts": 50.0, "pending": [LARGE]}, "closed": 0, "observations": 2},
    {"path": "node:mac_1:/h/b.jsonl", "source_id": "claude", "agent": "claude", "mtime": 200.0,
     "state": {"sid": "b"}, "closed": 1, "observations": 0},
    {"path": "node:mac_1:/h/dup.jsonl", "source_id": "claude", "agent": "claude", "mtime": 300.0,
     "state": {"sid": "ignored"}, "closed": 0, "observations": 0},  # 还没读完的不算会话，但算 left 已入库文件数
    {"path": "node:mac_1:/h/c.jsonl", "source_id": "codex", "agent": "codex", "mtime": 150.0,
     "state": {"sid": "shared", "first_ts": 10.0}, "closed": 0, "observations": 1},
    # 同一外部库：头行不算会话，子会话（#sid）算；reading 只看头行的 more
    {"path": "node:mac_1:/h/opencode.db", "source_id": "opencode", "agent": "opencode", "mtime": 400.0,
     "state": {"sid": "head", "turns": 2, "more": True, "first_ts": 999.0}, "closed": 1, "observations": 5},
    {"path": "node:mac_1:/h/opencode.db#s1", "source_id": "opencode", "agent": "opencode", "mtime": 80.0,
     "state": {"sid": "s1", "first_ts": 70.0, "more": False}, "closed": 1, "observations": 1},
    {"path": "node:mac:/h/a2.jsonl", "source_id": "claude", "agent": "claude", "mtime": 500.0,
     "state": {"sid": "shared", "first_ts": 20.0}, "closed": 0, "observations": 1},
    {"path": "node:mac:/h/d.jsonl", "source_id": "codex", "agent": "codex", "mtime": 120.0,
     "state": {"sid": "shared", "first_ts": 5.0}, "closed": 0, "observations": 1},
    {"path": "node:mac:/h/opencode.db", "source_id": "opencode", "agent": "opencode", "mtime": 410.0,
     "state": {"sid": "head2", "more": False}, "closed": 0, "observations": 0},
    {"path": "node:mac:/h/opencode.db#s1", "source_id": "opencode", "agent": "opencode", "mtime": 90.0,
     "state": {"sid": "s1", "first_ts": 60.0}, "closed": 1, "observations": 1},
    {"path": "node:macx1:/h/x.jsonl", "source_id": "claude", "agent": "claude", "mtime": 30.0,
     "state": {"sid": "other", "first_ts": 25.0}, "closed": 1, "observations": 1},
    # device id 带 %：macq 不能被 node:mac%:% 匹配进来
    {"path": "node:mac%:/h/p.jsonl", "source_id": "claude", "agent": "claude", "mtime": 40.0,
     "state": {"sid": "pct", "first_ts": 35.0}, "closed": 1, "observations": 1},
    {"path": "node:macq:/h/q.jsonl", "source_id": "claude", "agent": "claude", "mtime": 45.0,
     "state": {"sid": "other", "first_ts": 36.0}, "closed": 1, "observations": 1},
    {"path": "/h/local.jsonl", "source_id": "claude", "agent": "claude", "mtime": 60.0,
     "state": {"sid": "shared", "first_ts": 15.0}, "closed": 0, "observations": 1},
]

TOTALS = {
    "mac_1": {"claude": {"files": 5}, "codex": {"files": 2}, "opencode": {"files": 99}},
    "mac": {"claude": {"files": 2}, "codex": {"files": 1}},
    "mac%": {"claude": {"files": 3}},
    "macq": {"claude": {"files": 1}},
    "macx1": {"claude": {"files": 1}},
}

KEYS = {
    ("claude", None), ("claude", "mac_1"), ("claude", "mac"), ("claude", "mac%"), ("claude", "macq"),
    ("codex", None), ("codex", "mac_1"), ("codex", "mac"),
    ("opencode", None), ("opencode", "mac_1"), ("opencode", "mac"),
    ("cursor", None),
}


@pytest.fixture
def seeded(tmp_path):
    db = DB(tmp_path / "progress.db")
    try:
        Scanner(db, lambda rows, **kwargs: None)  # 只借 Scanner.__init__ 建表建索引
        with db.write() as c:
            for r in ROWS:
                c.execute(
                    "INSERT INTO agent_ingest_files(path,source_id,agent,size,mtime,offset,state,closed,observations,error,seen_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (r["path"], r["source_id"], r["agent"], 1, r["mtime"], 1,
                     json.dumps(r["state"], ensure_ascii=False), r["closed"], r["observations"], None, r["mtime"], r["mtime"]),
                )
        db.kv_set(TOTALS_KEY, json.dumps(TOTALS))
        ai = type("AI", (), {"app": type("App", (), {"db": db})(), "db": db})()
        yield db, Remote(ai)
    finally:
        db.close()


def _reference(rows: list[dict], totals: dict, keys: set[tuple[str, str | None]]) -> dict:
    """不经过 SQL 的同口径结果：用来和 progress_many 对账。"""
    sqlite_ids = {src.id for src in SOURCES if src.fmt == "sqlite"}
    out = {k: {"sessions": 0, "oldest_at": None, "left": None, "reading": False} for k in keys}
    for agent, nid in keys:
        prefix = f"node:{nid}:" if nid else ""
        mine = [r for r in rows if r["agent"] == agent and (nid is None or r["path"].startswith(prefix))]
        counted = [r for r in mine if (r["observations"] > 0 or r["closed"] == 1)
                   and not (r["source_id"] in sqlite_ids and "#" not in r["path"])]
        if nid is None:
            out[agent, nid]["sessions"] = len({r["state"].get("sid") if r["state"].get("sid") is not None else r["path"] for r in counted})
        else:
            out[agent, nid]["sessions"] = len(counted)
        stamps = [r["state"].get("first_ts") if r["state"].get("first_ts") is not None else r["mtime"] for r in counted]
        oldest = min(stamps) if stamps else None
        out[agent, nid]["oldest_at"] = float(oldest) if oldest else None
        out[agent, nid]["reading"] = any(
            r["source_id"] in sqlite_ids and "#" not in r["path"] and bool(r["state"].get("more")) for r in mine)

    for nid, by_source in totals.items():
        agents: dict[str, int] = {}
        for sid, value in by_source.items():
            src = BY_ID.get(sid)
            if src and src.fmt != "sqlite" and isinstance(value, dict) and ((src.agent, nid) in keys or (src.agent, None) in keys):
                agents[src.agent] = agents.get(src.agent, 0) + int(value.get("files") or 0)
        if not any(agents.values()):
            continue
        files: dict[str, int] = {}
        for r in rows:
            if r["path"].startswith(f"node:{nid}:") and "#" not in r["path"] and r["source_id"] not in sqlite_ids:
                files[r["agent"]] = files.get(r["agent"], 0) + 1
        for agent, total in agents.items():
            left = total - files.get(agent, 0)
            for scope in (nid, None):
                item = out.get((agent, scope))
                if item and left > (item["left"] or 0):
                    item.update(left=left, reading=True)
    return out


def test_progress_many_uses_covering_index_and_never_writes(seeded, monkeypatch):
    db, remote = seeded
    captured: list[tuple[str, tuple]] = []
    fetch = DB._fetch

    def record(conn, sql, args, one):
        captured.append((sql, args))
        return fetch(conn, sql, args, one)

    def no_write(*args, **kwargs):
        raise AssertionError("进度读取触发了写库")

    monkeypatch.setattr(DB, "_fetch", staticmethod(record))
    monkeypatch.setattr(DB, "write", no_write)
    monkeypatch.setattr(DB, "ensure", no_write)
    schema_before = [tuple(r) for r in db.conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE tbl_name='agent_ingest_files' ORDER BY name")]
    changes_before = db.conn.total_changes
    out = remote.progress_many(KEYS)
    assert out == _reference(ROWS, TOTALS, KEYS)
    assert db.conn.total_changes == changes_before
    assert [tuple(r) for r in db.conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE tbl_name='agent_ingest_files' ORDER BY name")] == schema_before

    progress_queries = [(sql, args) for sql, args in captured if "FROM agent_ingest_files" in sql]
    assert progress_queries, "没有抓到进度查询"
    for sql, args in progress_queries:
        plan = [row[3] for row in db.conn.execute("EXPLAIN QUERY PLAN " + sql, args)]
        assert plan, sql
        table_lines = [line for line in plan if "agent_ingest_files" in line]
        assert table_lines and all("SEARCH agent_ingest_files" in line for line in table_lines), (sql, plan)
        assert not any(line.startswith("SCAN agent_ingest_files") for line in plan), (sql, plan)
        assert all("USING COVERING INDEX ix_agent_ingest_files_progress" in line for line in table_lines), (sql, plan)


def test_progress_many_semantics_reconcile(seeded):
    _, remote = seeded
    got = remote.progress_many(KEYS)

    # 合计同 SID 去重：shared 在 mac_1 / mac / 本机各一行，只算一个会话；oldest 取最小的 first_ts。
    # 其余不同 sid（b / pct / other）各算一个，共 4 个。
    assert got["claude", None] == {"sessions": 4, "oldest_at": 15.0, "left": 2, "reading": True}
    # 单台：mac_1 的两个已读 claude 会话（a / b），macx1 不算进来；first_ts 缺省回退 mtime。
    assert got["claude", "mac_1"] == {"sessions": 2, "oldest_at": 50.0, "left": 2, "reading": True}
    assert got["claude", "mac"] == {"sessions": 1, "oldest_at": 20.0, "left": 1, "reading": True}
    # 节点 id 的 % _ 按字面匹配：mac_1 / mac% 不吞掉 macx1 / macq。
    assert got["claude", "mac%"] == {"sessions": 1, "oldest_at": 35.0, "left": 2, "reading": True}
    assert got["claude", "macq"]["sessions"] == 1 and got["claude", "macq"]["left"] is None
    # 不同 agent 各自按自己的会话号去重。
    assert got["codex", None] == {"sessions": 1, "oldest_at": 5.0, "left": 1, "reading": True}
    assert got["codex", "mac_1"] == {"sessions": 1, "oldest_at": 10.0, "left": 1, "reading": True}

    # SQLite：头行不算会话但决定 reading（more）；#子会话算会话；跨设备同 sid 去重。
    assert got["opencode", None] == {"sessions": 1, "oldest_at": 60.0, "left": None, "reading": True}
    assert got["opencode", "mac_1"] == {"sessions": 1, "oldest_at": 70.0, "left": None, "reading": True}
    assert got["opencode", "mac"] == {"sessions": 1, "oldest_at": 60.0, "left": None, "reading": False}
    # 没数据 / 没登记的工具仍有完整默认结构。
    assert got["cursor", None] == {"sessions": 0, "oldest_at": None, "left": None, "reading": False}
