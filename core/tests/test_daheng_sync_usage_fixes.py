# 4 个 daheng 真实同步与用量根因修复的端到端回归测试：
#   Fix #2: Claude/WorkBuddy subagents/*.jsonl 远端与本地采集按仅用量入账（不生成对话观察）；
#   Fix #3: 同设备同 sid 多文件（Codex 分叉/恢复、Claude 主会话 + subagents）合并 usage_rounds 不丢数；
#   Fix #4: remote.diff() 自动回补旧 usage_ver 水位；rpc._census_of() 监听远端水位自动失效旧 state.json。
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from pam.agent_ingest import parse as ingest_parse, remote as ingest_remote, sources as ingest_sources
from pam.annual_report import census, rpc
from pam.annual_report.parsers import familiar as familiar_parser


def _claude_subagent_line(ts: str, req_id: str, msg_id: str, inp: int, cached: int, out: int) -> str:
    return json.dumps({
        "type": "assistant",
        "isSidechain": True,
        "sessionId": "parent-sess-001",
        "cwd": "/Users/dev/work/proj",
        "timestamp": ts,
        "requestId": req_id,
        "message": {
            "id": msg_id,
            "model": "claude-sonnet-4-5",
            "content": [{"type": "text", "text": "subagent work"}],
            "usage": {
                "input_tokens": inp,
                "cache_read_input_tokens": cached,
                "cache_creation_input_tokens": 0,
                "output_tokens": out,
            },
        },
    })


def test_fix2_claude_subagent_usage_only_parse_and_remote_owns() -> None:
    """Fix #2: subagents/*.jsonl 既被 sources/remote 纳入发现，又只产 usage_rounds 不发聊天消息。"""
    src = ingest_sources.BY_ID["claude"]
    assert src.include_subagents is True
    assert "subagents" not in src.match()["skip_dirs"]

    rem = object.__new__(ingest_remote.Remote)
    dev = {"platform": "macos", "home": "/Users/dev", "env": {}}
    sub_path = "/Users/dev/.claude/projects/demo/parent-sess-001/subagents/agent-abc.jsonl"
    assert rem.owns(src, dev, sub_path) is True

    state: dict = {}
    lines = [
        _claude_subagent_line("2026-06-15T10:00:00Z", "req-1", "msg-1", 1000, 9000, 500),
        _claude_subagent_line("2026-06-15T10:01:00Z", "req-2", "msg-2", 2000, 18000, 800),
    ]
    msgs = [m for line in lines for m in ingest_parse.parse_line("claude", json.loads(line), state)]
    assert msgs == [], "isSidechain subagent lines must NOT emit chat transcript observations"
    assert state["sid"] == "parent-sess-001"
    assert state["cwd"] == "/Users/dev/work/proj"
    assert state["model"] == "claude-sonnet-4-5"
    assert state["first_ts"] and state["last_ts"]
    assert len(state["usage_rounds"]) == 2
    assert sum(sum(r[3][:4]) for r in state["usage_rounds"]) == (1000 + 9000 + 500) + (2000 + 18000 + 800)


def test_fix3_remote_same_sid_multi_file_merges_usage_without_overwrite(tmp_path: Path) -> None:
    """Fix #3: 同设备同 sid 多文件（Claude 主会话 + subagent、Codex 双 rollout）不互相覆盖丢数。"""
    db = tmp_path / "pam.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE agent_ingest_files (
            path TEXT PRIMARY KEY,
            source_id TEXT,
            agent TEXT,
            state TEXT,
            observations INTEGER DEFAULT 0,
            updated_at REAL DEFAULT 0
        );
        CREATE TABLE observations (
            id TEXT PRIMARY KEY,
            source TEXT,
            device_id TEXT,
            kind TEXT,
            observed_at REAL,
            entities TEXT
        );
        CREATE TABLE observation_bodies (
            obs_id TEXT PRIMARY KEY,
            text TEXT
        );
    """)
    ts1 = datetime(2026, 6, 15, 10, 0, tzinfo=timezone.utc).timestamp()
    ts2 = datetime(2026, 6, 15, 10, 5, tzinfo=timezone.utc).timestamp()
    dims = ["input", "cached_input", "cache_write", "output"]

    # Real parse.py usage_rounds shape: [ts, key, model, [in, cached, write, out, reasoning, reported, derived, raw_in]]
    parent_state = {
        "sid": "claude-shared-1",
        "cwd": "/Users/dev/app",
        "model": "claude-sonnet-4-5",
        "first_ts": ts1,
        "last_ts": ts1 + 60,
        "usage_rounds": [[ts1, "msg_parent:req_parent", "claude-sonnet-4-5", [100, 900, 0, 50, 0, dims, [], None]]],
    }
    sub_state = {
        "sid": "claude-shared-1",
        "cwd": "/Users/dev/app",
        "model": "claude-sonnet-4-5",
        "first_ts": ts2,
        "last_ts": ts2 + 60,
        "subagent_file": True,
        "usage_rounds": [
            [ts1, "msg_parent:req_parent", "claude-sonnet-4-5", [100, 900, 0, 50, 0, dims, [], None]],
            [ts2, "msg_sub:req_sub", "claude-sonnet-4-5", [500, 4500, 0, 200, 0, dims, [], None]],
        ],
    }
    codex_a = {
        "sid": "codex-fork-1",
        "cwd": "/Users/dev/app",
        "model": "gpt-5",
        "first_ts": ts1,
        "last_ts": ts1 + 30,
        "usage_rounds": [[ts1, "0", "gpt-5", [1000, 0, 0, 200, 0, dims, [], None]]],
    }
    codex_b = {
        "sid": "codex-fork-1",
        "cwd": "/Users/dev/app",
        "model": "gpt-5",
        "first_ts": ts2,
        "last_ts": ts2 + 30,
        "usage_rounds": [[ts2, "0", "gpt-5", [3000, 0, 0, 400, 0, dims, [], None]]],
    }

    conn.executemany(
        "INSERT INTO agent_ingest_files (path, source_id, agent, state, observations, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("node:mac-1:/Users/dev/.claude/projects/p/claude-shared-1.jsonl", "claude", "claude",
             json.dumps(parent_state), 2, 200.0),
            ("node:mac-1:/Users/dev/.claude/projects/p/claude-shared-1/subagents/agent-1.jsonl", "claude", "claude",
             json.dumps(sub_state), 0, 190.0),
            ("node:mac-1:/Users/dev/.codex/sessions/2026/06/15/rollout-a.jsonl", "codex", "codex",
             json.dumps(codex_a), 1, 200.0),
            ("node:mac-1:/Users/dev/.codex/sessions/2026/06/15/rollout-b.jsonl", "codex", "codex",
             json.dumps(codex_b), 1, 195.0),
        ],
    )
    conn.commit()
    conn.close()

    sessions = familiar_parser.load_remote_sessions(
        db, year=2026, tz=timezone.utc, disabled=frozenset(), device_off=frozenset(), local=set(),
    )
    by_sid = {s.session_id: s for s in sessions}
    assert set(by_sid) == {"claude-shared-1", "codex-fork-1"}
    # Claude: parent (1050) + distinct subagent (5200) = 6250 (duplicate receipt NOT double-counted!)
    assert by_sid["claude-shared-1"].usage.total == 6250
    # Codex: rollout-a (1200) + rollout-b (3400) = 4600 (both kept despite same "0" key!)
    assert by_sid["codex-fork-1"].usage.total == 4600

    wm = familiar_parser.remote_watermark(db)
    assert wm.startswith("n=4,") and ",r=4" in wm


def test_fix4_remote_diff_backfills_old_usage_ver_and_rpc_invalidates_stale_cache(tmp_path: Path, monkeypatch) -> None:
    """Fix #4: 旧 usage_ver 水位被 remote.diff 自动要求重拉；远端水位变化时 rpc._census_of 自动失效旧 state。"""
    # Part A: Remote.diff() requests offset=0 backfill when usage_ver < USAGE_VER and usage_rounds missing
    kv_store = {
        ingest_remote.DEVICES_KEY: json.dumps({
            "mac-1": {"platform": "macos", "home": "/Users/dev", "env": {}, "at": 1.0}
        })
    }
    rows_by_path = {
        "node:mac-1:/Users/dev/.claude/projects/p/s1.jsonl": {
            "path": "node:mac-1:/Users/dev/.claude/projects/p/s1.jsonl",
            "size": 1000, "mtime": 1700000000.0, "offset": 1000, "error": "",
            "state": {"sid": "s1", "usage_ver": 0},
        },
        "node:mac-1:/Users/dev/.claude/projects/p/s2.jsonl": {
            "path": "node:mac-1:/Users/dev/.claude/projects/p/s2.jsonl",
            "size": 1000, "mtime": 1700000000.0, "offset": 1000, "error": "",
            "state": {"sid": "s2", "usage_ver": ingest_parse.USAGE_VER},
        },
    }

    class _FakeScanner:
        prefix = "node:mac-1:"
        plat = "mac"

        def _get(self, key: str):
            return rows_by_path.get(key)

    rem = object.__new__(ingest_remote.Remote)
    rem.db = SimpleNamespace(kv_get=lambda k: kv_store.get(k), kv_set=lambda k, v: kv_store.__setitem__(k, v))
    rem.app = SimpleNamespace(
        ingest=SimpleNamespace(device_on=lambda *_a: True),
        background=None,
    )
    rem.ai = SimpleNamespace(switched_on=lambda: True, agent_on=lambda _a: True)
    rem._scanners = {"mac-1": _FakeScanner()}

    res = rem.diff({
        "files": [
            {"path": "/Users/dev/.claude/projects/p/s1.jsonl", "size": 1000, "mtime": 1700000000.0, "source": "claude"},
            {"path": "/Users/dev/.claude/projects/p/s2.jsonl", "size": 1000, "mtime": 1700000000.0, "source": "claude"},
        ]
    }, "mac-1")
    assert len(res["want"]) == 1
    assert res["want"][0]["path"] == "/Users/dev/.claude/projects/p/s1.jsonl"
    assert res["want"][0]["offset"] == 0, "Legacy usage_ver row must backfill from offset 0"
    assert len(res["done"]) == 1 and res["done"][0]["path"] == "/Users/dev/.claude/projects/p/s2.jsonl"

    # Part B: rpc._census_of invalidates cached state when remote_watermark changes
    db_file = tmp_path / "pam.db"
    conn = sqlite3.connect(db_file)
    conn.executescript("""
        CREATE TABLE agent_ingest_files (
            path TEXT PRIMARY KEY, source_id TEXT, agent TEXT,
            state TEXT, observations INTEGER DEFAULT 0, updated_at REAL DEFAULT 0
        );
        CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT);
    """)
    conn.execute(
        "INSERT INTO agent_ingest_files VALUES (?, 'claude', 'claude', ?, 1, 100.0)",
        ("node:mac-1:/Users/dev/.claude/projects/p/s1.jsonl",
         json.dumps({"sid": "s1", "usage_rounds": [[1780000000.0, "k1", "claude-sonnet-4-5", [10, 0, 0, 5, 0, [], [], None]]]})),
    )
    conn.commit()
    conn.close()

    class _FakeAppDB:
        def __init__(self, p: Path):
            self.path = p

        def kv_scan(self, prefix: str):
            c = sqlite3.connect(self.path)
            try:
                return c.execute("SELECT key, value FROM kv WHERE key >= ? AND key < ?",
                                 (prefix, prefix + "\U0010ffff")).fetchall()
            finally:
                c.close()

    fake_app = SimpleNamespace(
        cfg=SimpleNamespace(data_dir=tmp_path, language="zh"),
        db=_FakeAppDB(db_file),
    )
    wm1 = rpc._remote_data_watermark(fake_app, 2026)
    assert "rem:n=1," in wm1

    scan_calls: list[dict] = []

    def fake_scan(**kwargs):
        scan_calls.append(kwargs)
        return {
            "schema": census.SCHEMA, "year": 2026, "language": "zh",
            "censused_with": census.CENSUS_VERSION,
            "scan": {"source_policy": {"complete": True, "disabled": []}},
            "projects": {"identity_schema": census.PROJECT_IDENTITY_SCHEMA, "top": [], "count": 0},
        }

    monkeypatch.setattr(rpc, "_module", lambda name: SimpleNamespace(
        scan=fake_scan, CENSUS_VERSION=census.CENSUS_VERSION,
        census_is_current=lambda _c: True,
    ) if name == "census" else None)

    state = {
        "year": 2026,
        "remote_watermark": wm1,
        "census": {
            "schema": census.SCHEMA, "year": 2026, "language": "zh",
            "censused_with": census.CENSUS_VERSION,
            "scan": {"source_policy": {"complete": True, "disabled": []}},
            "projects": {"identity_schema": census.PROJECT_IDENTITY_SCHEMA, "top": [], "count": 0},
        },
    }
    _got, meta1 = rpc._census_of(fake_app, state, force=False, year=2026, lang="zh", ctx=None)
    assert meta1["reused"] is True and len(scan_calls) == 0

    conn = sqlite3.connect(db_file)
    conn.execute(
        "INSERT INTO agent_ingest_files VALUES (?, 'codex', 'codex', ?, 1, 200.0)",
        ("node:mac-1:/Users/dev/.codex/sessions/2026/06/r2.jsonl",
         json.dumps({"sid": "s2", "usage_rounds": [[1780000100.0, "k2", "gpt-5", [20, 0, 0, 10, 0, [], [], None]]]})),
    )
    conn.commit()
    conn.close()

    _got2, meta2 = rpc._census_of(fake_app, state, force=False, year=2026, lang="zh", ctx=None)
    assert meta2["rescanned"] is True and meta2["reason"] == "remote_sync"
    assert len(scan_calls) == 1
