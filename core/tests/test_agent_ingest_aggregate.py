# agent_ingest 聚合接收与本地解析 worker：匿名会话计量、generation 快照替换、设备归属、严格字段校验、重放幂等与双设备去重。
# 全部使用临时 DB / 临时合成 home，不访问真实用户目录、不访问网络。
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import mk

from pam.agent_ingest import AgentIngest, aggregate, local_worker
from pam.agent_ingest.sources import BY_ID
from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc

DEV = "mac-aggregate-1"
DEV2 = "mac-aggregate-2"
YEAR = 2026
SECRET = "0123456789abcdef" * 4
MARKER_TEXT = "PRIVATE_TRANSCRIPT_BODY_MARKER_9f3a"
MARKER_SID = "raw-session-id-marker-7c1d"
MARKER_CWD = "/Users/synthetic-private-cwd"
MARKER_PATH = "/Users/synthetic-private-cwd/secret-file.tsx"
MARKER_TOOL = "SecretToolMarker"
MARKER_MODEL = "claude-synthetic-model"


class _Conn:
    """测试连接：who.node_id 是 trust.subject_nodes 唯一认证主体。"""

    def __init__(self, node_id: str, node_ids=None):
        self.who = {"node_id": node_id} if node_id is not None else {}
        self.node_ids = set(node_ids if node_ids is not None else ([node_id] if node_id else []))


@pytest.fixture
def remote_app(app, tmp_path):
    ai = mk(app, AgentIngest, h=tmp_path / "core-home", plat="mac")
    ai._save({**ai.settings(), "local": False})
    app.agent_ingest = ai
    return app


def _slice(key="r" * 64, *, model=MARKER_MODEL, tier="standard", long_context=False,
           usage=None, evidence=None):
    return {
        "replay_key": key,
        "model": model,
        "service_tier": tier,
        "long_context": long_context,
        "usage": usage if usage is not None else {
            "input": 100, "cached_input": 10, "cache_write": 5, "output": 20, "reasoning": 3,
        },
        "evidence": evidence if evidence is not None else {
            "reported": ["input", "cached_input", "cache_write", "output"],
            "derived": [],
            "conflicts": [],
        },
    }


def _session(key="a" * 64, *, source="claude", started_at=100.0, ended_at=200.0, human=True,
             turns=2, model=MARKER_MODEL, slices=None, estimated=False, usage_missing=0):
    return {
        "session_key": key,
        "source": source,
        "started_at": started_at,
        "ended_at": ended_at,
        "human": human,
        "turns": turns,
        "model": model,
        "slices": list(slices) if slices is not None else [_slice()],
        "estimated": estimated,
        "usage_missing": usage_missing,
    }


def _coverage(*sources, status="complete", **extra):
    doc = {"status": status, "sources": list(sources), "files": 1, "sessions": 1, "skipped": 0, "errors": 0}
    doc.update(extra)
    return doc


def _payload(dev=DEV, *, year=YEAR, timezone="UTC", parser_version="parser-test-1",
             generation="gen-1", complete=False, coverage=None, sessions=None):
    return {
        "device_id": dev,
        "year": year,
        "timezone": timezone,
        "parser_version": parser_version,
        "generation": generation,
        "complete": complete,
        "coverage": coverage if coverage is not None else _coverage("claude", status="complete" if complete else "partial"),
        "sessions": sessions if sessions is not None else [],
    }


def _write_claude_fixture(home: Path, *, sid=MARKER_SID, event_ts=1780300800.0):
    p = home / ".claude" / "projects" / "-Users-synthetic-private-cwd" / f"{sid}.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    base = {"sessionId": sid, "cwd": MARKER_CWD, "gitBranch": "main"}
    rows = [
        {**base, "type": "user", "timestamp": event_ts,
         "message": {"role": "user", "content": MARKER_TEXT}},
        {**base, "type": "assistant", "timestamp": event_ts + 1,
         "message": {"id": "msg_one", "role": "assistant", "model": MARKER_MODEL,
                     "content": [{"type": "text", "text": "assistant reply marker"},
                                 {"type": "tool_use", "name": MARKER_TOOL,
                                  "input": {"file_path": MARKER_PATH, "old_string": "a", "new_string": "b"}}],
                     "usage": {"input_tokens": 100, "cache_read_input_tokens": 10,
                               "cache_creation_input_tokens": 5, "output_tokens": 20}}},
        {**base, "type": "assistant", "timestamp": event_ts + 2,
         "message": {"id": "msg_two", "role": "assistant", "model": MARKER_MODEL,
                     "content": [{"type": "text", "text": "second reply"}],
                     "usage": {"input_tokens": 300, "cache_read_input_tokens": 30,
                               "cache_creation_input_tokens": 7, "output_tokens": 40}}},
    ]
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    os.utime(p, (event_ts, event_ts))
    return p


def _write_cursor_db_fixture(home: Path) -> Path:
    path = home / "Library" / "Application Support" / "Cursor" / "User" / "globalStorage" / "state.vscdb"
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute(
            "INSERT INTO cursorDiskKV VALUES (?, ?)",
            ("composerData:c1", json.dumps({"createdAt": "2026-06-01T10:00:00Z", "name": "synthetic"})),
        )
        conn.execute(
            "INSERT INTO cursorDiskKV VALUES (?, ?)",
            ("bubbleId:c1:b1", json.dumps({
                "type": 1, "text": "synthetic user message",
                "timingInfo": {"clientStartTime": "2026-06-01T10:00:05Z"},
            })),
        )
        conn.execute(
            "INSERT INTO cursorDiskKV VALUES (?, ?)",
            ("bubbleId:c1:b2", json.dumps({
                "type": 2, "text": "synthetic assistant reply",
                "timingInfo": {"clientStartTime": "2026-06-01T10:00:09Z"},
            })),
        )
    return path


async def _plan_secret(rpc: Rpc, home: Path, dev=DEV, conn=None) -> str:
    plan = await rpc.call("agents.ingest.plan", {
        "device_id": dev, "platform": "macos", "home": str(home),
    }, conn or _Conn(dev))
    assert isinstance(plan.get("identity_secret"), str) and len(plan["identity_secret"]) >= 32
    return plan["identity_secret"]


# ---------------------------------------------------------------- 严格校验 / 拒绝正文路径 / 设备伪造

async def test_aggregate_rejects_raw_paths_text_and_bad_types(remote_app, tmp_path):
    rpc = Rpc(remote_app, background=lambda c: None)
    await _plan_secret(rpc, tmp_path / "remote-home")
    conn = _Conn(DEV)
    good = _payload(sessions=[_session()])

    async def rejected(payload):
        with pytest.raises(RpcError) as e:
            await rpc.call("agents.ingest.aggregate", payload, conn)
        assert e.value.code == "bad_request"
        return e.value

    # 顶层额外字段
    await rejected({**good, "text": MARKER_TEXT})
    await rejected({**good, "raw_transcript": MARKER_TEXT})
    await rejected({**good, "path": MARKER_PATH})
    # 必填字段缺失
    for field in ("device_id", "year", "timezone", "parser_version", "generation", "complete", "coverage", "sessions"):
        bad = dict(good)
        bad.pop(field)
        await rejected(bad)
    # session 额外字段：正文 / 路径 / cwd / title / tool / 原始 id 一律拒收
    for field, value in (("text", MARKER_TEXT), ("transcript", MARKER_TEXT), ("path", MARKER_PATH),
                         ("cwd", MARKER_CWD), ("title", "会话标题"), ("tool", MARKER_TOOL),
                         ("raw_session_id", MARKER_SID), ("session_id", MARKER_SID), ("project", "x")):
        bad = _payload(sessions=[{**_session(), field: value}])
        await rejected(bad)
    # slice / usage / evidence 额外字段也拒收
    await rejected(_payload(sessions=[_session(slices=[{**_slice(), "text": MARKER_TEXT}])]))
    await rejected(_payload(sessions=[_session(slices=[_slice(usage={
        "input": 1, "cached_input": 0, "cache_write": 0, "output": 0, "total": 1})])]))
    await rejected(_payload(sessions=[_session(slices=[_slice(evidence={
        "reported": ["input"], "derived": [], "conflicts": [], "parser": "x"})])]))
    # source 只能是发现表 SOURCES 的 id（不接受 agent 别名 / 未知来源）
    for source in ("unknown", "agent:claude", "claude_code", "familiar", ""):
        await rejected(_payload(sessions=[_session(source=source)]))
    # 类型 / 范围 / 大小
    await rejected(_payload(year=True))
    await rejected(_payload(year=0))
    await rejected(_payload(timezone="Not/A_Real_Zone"))
    await rejected(_payload(generation=""))
    await rejected(_payload(parser_version=""))
    await rejected(_payload(complete="true"))
    await rejected(_payload(sessions=[_session(turns=-1)]))
    await rejected(_payload(sessions=[_session(human=1)]))
    await rejected(_payload(sessions=[_session(started_at=float("nan"))]))
    await rejected(_payload(sessions=[_session(started_at=20.0, ended_at=10.0)]))
    await rejected(_payload(sessions=[_session(key="x" * 129)]))
    await rejected(_payload(generation="g/../bad"))
    await rejected(_payload(sessions=[_session(slices=[_slice(usage={
        "input": -1, "cached_input": 0, "cache_write": 0, "output": 0})])]))
    await rejected(_payload(sessions=[_session(slices=[_slice(usage={
        "input": True, "cached_input": 0, "cache_write": 0, "output": 0})])]))
    await rejected(_payload(sessions=[_session(slices=[_slice(evidence={
        "reported": ["unknown"], "derived": [], "conflicts": []})])]))
    await rejected(_payload(sessions=[_session(slices=[_slice()])] * (aggregate.MAX_SESSIONS + 1)))
    await rejected(_payload(coverage={**_coverage("claude"), "text": MARKER_TEXT}))
    await rejected(_payload(complete=True, coverage=_coverage("claude", status="partial")))
    await rejected(_payload(coverage=_coverage("not-a-source")))
    # 失败的校验不落任何 staged/active 状态
    assert aggregate.active_sessions(remote_app.db, source=None, device_id=None) == []
    assert aggregate.generations(remote_app.db, device_id=DEV) == []


async def test_aggregate_only_accepts_trust_subject_device(remote_app, tmp_path):
    rpc = Rpc(remote_app, background=lambda c: None)
    await _plan_secret(rpc, tmp_path / "remote-home")
    payload = _payload(sessions=[_session()])
    # 连接主体是别的设备
    with pytest.raises(RpcError) as e:
        await rpc.call("agents.ingest.aggregate", payload, _Conn("other-device"))
    assert e.value.code == "forbidden"
    # 运行态 node_ids 里有目标设备，但认证主体 who.node_id 不是它：不能冒充（trust.subject_nodes 只认主体）
    spoof = _Conn("other-device", node_ids=[DEV])
    with pytest.raises(RpcError) as e:
        await rpc.call("agents.ingest.aggregate", payload, spoof)
    assert e.value.code == "forbidden"
    # identity secret 只下发给通过 subject_nodes 验证的设备，且同一 Core 稳定复用
    s1 = await _plan_secret(rpc, tmp_path / "remote-home", dev=DEV)
    s2 = await _plan_secret(rpc, tmp_path / "remote-home", dev=DEV2)
    assert s1 == s2


# ---------------------------------------------------------------- 分批 / 未完成不激活 / 原子替换 / 旧代清理

async def test_aggregate_partial_generation_not_active_then_complete_replaces(remote_app, tmp_path):
    rpc = Rpc(remote_app, background=lambda c: None)
    await _plan_secret(rpc, tmp_path / "remote-home")
    conn = _Conn(DEV)
    s1 = _session("1" * 64, started_at=10.0, ended_at=20.0)
    s2 = _session("2" * 64, started_at=30.0, ended_at=40.0)
    s3 = _session("3" * 64, started_at=50.0, ended_at=60.0)
    s4 = _session("4" * 64, started_at=70.0, ended_at=80.0)

    # 两批同 generation partial：都不激活 active
    r1 = await rpc.call("agents.ingest.aggregate", _payload(generation="genA", complete=False,
        coverage=_coverage("claude", status="partial"), sessions=[s1]), conn)
    assert r1["complete"] is False and r1["accepted"] == 1 and r1["active"] == 0
    r2 = await rpc.call("agents.ingest.aggregate", _payload(generation="genA", complete=False,
        coverage=_coverage("claude", status="partial"), sessions=[s2]), conn)
    assert r2["staged"] == 2 and r2["active"] == 0
    assert aggregate.active_sessions(remote_app.db, year=YEAR, source="claude", device_id=None) == []

    # complete 切换 genA：先前分批的 s1 + 本批 s2 一起成为 active
    r3 = await rpc.call("agents.ingest.aggregate", _payload(generation="genA", complete=True,
        coverage=_coverage("claude", status="complete"), sessions=[s2]), conn)
    assert r3["complete"] is True and r3["staged"] == 0 and r3["active"] == 2
    active = aggregate.active_sessions(remote_app.db, year=YEAR, source="claude", device_id=None)
    assert {x["session_key"] for x in active} == {"1" * 64, "2" * 64}
    assert aggregate.generations(remote_app.db, device_id=DEV, year=YEAR)[0]["generation"] == "genA"

    # 新 generation partial（s3）不激活；随后一批带着非法 session 的 complete 整批拒绝，active 和 staged 都不变
    await rpc.call("agents.ingest.aggregate", _payload(generation="genB", complete=False,
        coverage=_coverage("claude", status="partial"), sessions=[s3]), conn)
    bad = _payload(generation="genB", complete=True, coverage=_coverage("claude", status="complete"),
                   sessions=[s4, {**_session("5" * 64), "path": MARKER_PATH}])
    with pytest.raises(RpcError) as e:
        await rpc.call("agents.ingest.aggregate", bad, conn)
    assert e.value.code == "bad_request"
    assert {x["session_key"] for x in aggregate.active_sessions(remote_app.db, year=YEAR, source="claude", device_id=None)} == {"1" * 64, "2" * 64}
    assert aggregate.staged_count(remote_app.db, DEV, YEAR, "genB") == 1

    # 另一个设备 / 来源 / 年度的快照先完成，验证替换只作用于 设备+来源+年度
    await rpc.call("agents.ingest.aggregate", _payload(DEV2, year=2025, generation="other", complete=True,
        coverage=_coverage("codex", status="complete"), sessions=[_session("9" * 64, source="codex")]),
        _Conn(DEV2))
    # genB 完整替换 claude/2026，且 genA 作为旧 generation 被清理
    r4 = await rpc.call("agents.ingest.aggregate", _payload(generation="genB", complete=True,
        coverage=_coverage("claude", status="complete"), sessions=[s4]), conn)
    assert r4["active"] == 2
    active = aggregate.active_sessions(remote_app.db, year=YEAR, source="claude", device_id=None)
    assert {x["session_key"] for x in active} == {"3" * 64, "4" * 64}
    gens = [g["generation"] for g in aggregate.generations(remote_app.db, device_id=DEV, year=YEAR)]
    assert gens == ["genB"]
    assert aggregate.staged_count(remote_app.db, DEV, YEAR, "genA") == 0
    # 其他设备/来源/年度不受影响
    other = aggregate.active_sessions(remote_app.db, year=2025, source="codex", device_id=DEV2)
    assert [x["session_key"] for x in other] == ["9" * 64]
    assert aggregate.active_sessions(remote_app.db, year=YEAR, source="claude", device_id=DEV2) == []

    # complete 用空 sessions 覆盖一个来源：清空该来源，但不碰其他来源
    await rpc.call("agents.ingest.aggregate", _payload(generation="genC", complete=True,
        coverage=_coverage("claude", status="complete"), sessions=[]), conn)
    assert aggregate.active_sessions(remote_app.db, year=YEAR, source="claude", device_id=DEV) == []
    assert aggregate.active_sessions(remote_app.db, year=2025, source="codex", device_id=DEV2)


# ---------------------------------------------------------------- 重放幂等 / 冲突

async def test_aggregate_replay_idempotent_and_conflicting_reuse_rejected(remote_app, tmp_path):
    rpc = Rpc(remote_app, background=lambda c: None)
    conn = _Conn(DEV)
    await _plan_secret(rpc, tmp_path / "remote-home")
    sess = _session("d" * 64)
    partial = _payload(generation="genR", complete=False, coverage=_coverage("claude", status="partial"),
                       sessions=[sess])
    a = await rpc.call("agents.ingest.aggregate", partial, conn)
    b = await rpc.call("agents.ingest.aggregate", partial, conn)
    assert a["staged"] == 1 and b["staged"] == 1 and b["added"] == 0
    done = _payload(generation="genR", complete=True, coverage=_coverage("claude", status="complete"),
                    sessions=[sess])
    c = await rpc.call("agents.ingest.aggregate", done, conn)
    d = await rpc.call("agents.ingest.aggregate", done, conn)
    assert c["complete"] is True and d["complete"] is True and d["idempotent"] is True
    active = aggregate.active_sessions(remote_app.db, year=YEAR, source="claude", device_id=None)
    assert len(active) == 1 and active[0]["session_key"] == "d" * 64
    summary = aggregate.active_summary(remote_app.db, year=YEAR, source="claude")
    assert summary["sessions"] == 1 and summary["tokens"]["total"] == 135  # 100+10+5+20，未重复计
    # 已完成 generation 再发不同内容：拒绝，不覆盖 active
    changed = _payload(generation="genR", complete=True, coverage=_coverage("claude", status="complete"),
                       sessions=[_session("e" * 64)])
    with pytest.raises(RpcError) as e:
        await rpc.call("agents.ingest.aggregate", changed, conn)
    assert e.value.code == "bad_request"
    assert [x["session_key"] for x in aggregate.active_sessions(remote_app.db, year=YEAR, source="claude", device_id=None)] == ["d" * 64]
    # 已完成 generation 的同一 partial 重放按幂等返回；换内容再写 partial 拒绝，不覆盖 active
    replay = await rpc.call("agents.ingest.aggregate", _payload(generation="genR", complete=False,
        coverage=_coverage("claude", status="partial"), sessions=[sess]), conn)
    assert replay["idempotent"] is True and replay["staged"] == 0 and replay["active"] == 1
    with pytest.raises(RpcError):
        await rpc.call("agents.ingest.aggregate", _payload(generation="genR", complete=False,
            coverage=_coverage("claude", status="partial"), sessions=[_session("f" * 64)]), conn)
    assert [x["session_key"] for x in aggregate.active_sessions(remote_app.db, year=YEAR, source="claude", device_id=None)] == ["d" * 64]


# ---------------------------------------------------------------- 本地 worker + HMAC + 双设备去重

def test_local_worker_exports_opaque_schema_without_raw_text_paths_or_ids(tmp_path):
    home = tmp_path / "device-home"
    _write_claude_fixture(home)
    result = local_worker.scan_local(home=home, year=YEAR, timezone="UTC", identity_secret=SECRET,
                                     sources=["claude"])
    sessions = result["sessions"]
    assert len(sessions) == 1
    sess = sessions[0]
    assert sess["source"] == "claude" and sess["human"] is True and sess["turns"] == 1
    assert sess["started_at"] and sess["ended_at"] >= sess["started_at"]
    assert len(sess["slices"]) == 2
    assert sess["estimated"] is False and sess["usage_missing"] == 0
    assert len(sess["session_key"]) == 64 and int(sess["session_key"], 16) >= 0
    for sl in sess["slices"]:
        assert set(sl["usage"]) >= {"input", "cached_input", "cache_write", "output"}
        assert set(sl["evidence"]) == {"reported", "derived", "conflicts"}
        assert len(sl["replay_key"]) == 64
    # 绝不能把正文 / 路径 / cwd / 标题 / 工具 / 原始会话 id 带出去
    blob = json.dumps(result, ensure_ascii=False)
    for marker in (MARKER_TEXT, MARKER_SID, MARKER_CWD, MARKER_PATH, MARKER_TOOL, "assistant reply marker", "secret-file"):
        assert marker not in blob
    # 确定 & 同一 secret 同 key；换 secret 后 key/replay_key 都变（HMAC）
    again = local_worker.scan_local(home=home, year=YEAR, timezone="UTC", identity_secret=SECRET,
                                    sources=["claude"])
    assert again == result
    different = local_worker.scan_local(home=home, year=YEAR, timezone="UTC", identity_secret="f" * 64,
                                        sources=["claude"])
    assert different["sessions"][0]["session_key"] != sess["session_key"]
    assert different["sessions"][0]["slices"][0]["replay_key"] != sess["slices"][0]["replay_key"]
    # 输出本身能被 aggregate 校验器接受
    payload = _payload(generation="worker-1", complete=True, coverage=result["coverage"],
                       sessions=result["sessions"])
    validated = aggregate.validate_request(payload)
    assert validated["sessions"][0]["session_key"] == sess["session_key"]
    # worker schema 与 CLI 骨架可执行（--schema）
    schema = local_worker.schema()
    assert schema["protocol_version"] == 1
    assert "claude" in schema["source_ids"] and "session_key" in schema["session_schema"]["fields"]
    proc = subprocess.run([sys.executable, "-m", "pam.agent_ingest.local_worker", "--schema"],
                          capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["protocol_version"] == 1
    # stdin/stdout JSON 协议可执行
    req = {"op": "scan", "home": str(home), "year": YEAR, "timezone": "UTC",
           "identity_secret": SECRET, "sources": ["claude"]}
    proc2 = subprocess.run([sys.executable, "-m", "pam.agent_ingest.local_worker"],
                           input=json.dumps(req), capture_output=True, text=True,
                           env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    assert proc2.returncode == 0, proc2.stderr
    out = json.loads(proc2.stdout)
    assert out["ok"] is True and out["result"]["sessions"] == result["sessions"]


async def test_local_worker_returns_all_sessions_beyond_aggregate_batch_limit(remote_app, tmp_path):
    home = tmp_path / "device-home"
    total = aggregate.MAX_SESSIONS + 1
    for i in range(total):
        _write_claude_fixture(home, sid=f"synthetic-session-{i:04d}", event_ts=1780300800.0 + i)
    result = local_worker.scan_local(home=home, year=YEAR, timezone="UTC", identity_secret=SECRET,
                                     sources=["claude"])
    sessions = result["sessions"]
    assert len(sessions) == total
    assert len({s["session_key"] for s in sessions}) == total
    assert result["coverage"]["status"] == "complete"
    assert result["coverage"]["sessions"] == total
    assert result["coverage"]["files"] == total
    # 全量匿名输出仍不得带出正文 / 路径 / cwd / 工具 / 原始会话 id
    blob = json.dumps(result, ensure_ascii=False)
    for marker in (MARKER_TEXT, MARKER_CWD, MARKER_PATH, MARKER_TOOL, "synthetic-session-"):
        assert marker not in blob
    # scan 不设 500 总量上限；500 是独立 aggregate 单次请求上限，客户端按此分批
    schema = local_worker.schema()
    assert "max_sessions" not in schema["limits"]
    assert schema["aggregate_request_schema"]["limits"]["max_sessions"] == aggregate.MAX_SESSIONS
    batches = [sessions[i:i + aggregate.MAX_SESSIONS] for i in range(0, len(sessions), aggregate.MAX_SESSIONS)]
    assert [len(batch) for batch in batches] == [aggregate.MAX_SESSIONS, 1]
    for i, batch in enumerate(batches):
        payload = _payload(generation=f"worker-{i}", complete=i == len(batches) - 1,
                           coverage={**result["coverage"],
                                     "status": "complete" if i == len(batches) - 1 else "partial"},
                           sessions=batch)
        assert len(aggregate.validate_request(payload)["sessions"]) == len(batch)
    # 正式 generation 只在最后一批原子切换，active 统计必须包含所有 501 个会话。
    payloads = []
    for i, batch in enumerate(batches):
        payloads.append(_payload(
            generation="worker-complete-501",
            complete=i == len(batches) - 1,
            coverage={**result["coverage"],
                      "status": "complete" if i == len(batches) - 1 else "partial"},
            sessions=batch,
        ))
    rpc = Rpc(remote_app, background=lambda c: None)
    for payload in payloads:
        await rpc.call("agents.ingest.aggregate", payload, _Conn(DEV))
    active = aggregate.active_sessions(remote_app.db, year=YEAR, source="claude", device_id=DEV, dedup=False)
    assert len(active) == total


def test_local_worker_marks_bad_jsonl_as_incomplete_but_keeps_valid_empty_scan_complete(tmp_path):
    home = tmp_path / "device-home"
    broken = home / ".claude" / "projects" / "synthetic" / "broken.jsonl"
    broken.parent.mkdir(parents=True)
    broken.write_text('{"type":"assistant","timestamp":1780300800,"message":\n', encoding="utf-8")
    failed = local_worker.scan_local(
        home=home, year=YEAR, timezone="UTC", identity_secret=SECRET, sources=["claude"],
    )
    assert failed["coverage"]["files"] == 1
    assert failed["coverage"]["errors"] == 1
    assert failed["coverage"]["skipped"] == 1
    assert failed["coverage"]["status"] == "partial"
    assert failed["sessions"] == []

    broken.unlink()
    old_year = _write_claude_fixture(home, sid="synthetic-old-year", event_ts=1735689600.0)
    os.utime(old_year, None)  # 文件在本年可见，但其中事件属于 2025。
    empty = local_worker.scan_local(
        home=home, year=YEAR, timezone="UTC", identity_secret=SECRET, sources=["claude"],
    )
    assert empty["coverage"]["files"] == 1
    assert empty["coverage"]["sessions"] == 0
    assert empty["coverage"]["errors"] == 0
    assert empty["coverage"]["skipped"] == 0
    assert empty["coverage"]["status"] == "complete"


def test_local_worker_marks_parser_exception_as_incomplete(tmp_path, monkeypatch):
    from pam.annual_report import parsers

    home = tmp_path / "device-home"
    _write_claude_fixture(home)
    parsers._load()

    def fail_file(source, path, *, year, tz=None):
        raise OSError("synthetic parser failure")

    monkeypatch.setitem(parsers.HANDLERS, "claude", fail_file)
    result = local_worker.scan_local(
        home=home, year=YEAR, timezone="UTC", identity_secret=SECRET, sources=["claude"],
    )
    assert result["coverage"]["files"] == 1
    assert result["coverage"]["errors"] == 1
    assert result["coverage"]["skipped"] == 1
    assert result["coverage"]["status"] == "partial"


def test_local_worker_marks_invalid_sqlite_and_zstd_as_incomplete(tmp_path):
    sqlite_home = tmp_path / "sqlite-home"
    sqlite_path = sqlite_home / "Library" / "Application Support" / "Cursor" / "User" / "globalStorage" / "state.vscdb"
    sqlite_path.parent.mkdir(parents=True)
    sqlite_path.write_bytes(b"not a sqlite database")
    sqlite_result = local_worker.scan_local(
        home=sqlite_home, year=YEAR, timezone="UTC", identity_secret=SECRET, sources=["cursor_db"],
    )
    assert sqlite_result["coverage"]["files"] == 1
    assert sqlite_result["coverage"]["errors"] == 1
    assert sqlite_result["coverage"]["skipped"] == 1
    assert sqlite_result["coverage"]["status"] == "partial"

    if not shutil.which("zstd"):
        pytest.skip("zstd CLI is required to verify the worker's compressed-file exit status")
    dsh_home = tmp_path / "dsh-home"
    zst = dsh_home / ".dsh" / "sessions" / "synthetic" / "session.bad.jsonl.zstd"
    zst.parent.mkdir(parents=True)
    zst.write_bytes(b"not a zstandard frame")
    zstd_result = local_worker.scan_local(
        home=dsh_home, year=YEAR, timezone="UTC", identity_secret=SECRET, sources=["dsh"],
    )
    assert zstd_result["coverage"]["files"] == 1
    assert zstd_result["coverage"]["errors"] == 1
    assert zstd_result["coverage"]["skipped"] == 1
    assert zstd_result["coverage"]["status"] == "partial"


def test_local_worker_filters_cursor_sources_by_physical_source_id(tmp_path):
    home = tmp_path / "device-home"
    _write_cursor_db_fixture(home)
    transcript = home / ".cursor" / "projects" / "synthetic" / "agent-transcripts" / "cursor.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text(
        json.dumps({"role": "user", "message": {"content": [{"type": "text", "text": "synthetic cursor"}]}}) + "\n",
        encoding="utf-8",
    )

    db_only = local_worker.scan_local(
        home=home, year=YEAR, timezone="UTC", identity_secret=SECRET, sources=["cursor_db"],
    )
    transcript_only = local_worker.scan_local(
        home=home, year=YEAR, timezone="UTC", identity_secret=SECRET, sources=["cursor"],
    )
    both = local_worker.scan_local(
        home=home, year=YEAR, timezone="UTC", identity_secret=SECRET, sources=["cursor", "cursor_db"],
    )
    assert db_only["coverage"]["files"] == 1
    assert {item["source"] for item in db_only["sessions"]} == {"cursor_db"}
    assert transcript_only["coverage"]["files"] == 1
    assert {item["source"] for item in transcript_only["sessions"]} == {"cursor"}
    assert both["coverage"]["files"] == 2
    assert {item["source"] for item in both["sessions"]} == {"cursor", "cursor_db"}


def test_local_worker_marks_discovery_permission_failure_as_incomplete(tmp_path, monkeypatch):
    from pam.annual_report import parsers

    home = tmp_path / "device-home"
    root = home / ".claude" / "projects"
    root.mkdir(parents=True)
    original = parsers.os.scandir

    def deny_selected_root(path):
        if str(path) == str(root):
            raise PermissionError("synthetic discovery denial")
        return original(path)

    monkeypatch.setattr(parsers.os, "scandir", deny_selected_root)
    result = local_worker.scan_local(
        home=home, year=YEAR, timezone="UTC", identity_secret=SECRET, sources=["claude"],
    )
    assert result["coverage"]["files"] == 0
    assert result["coverage"]["errors"] == 1
    assert result["coverage"]["skipped"] == 1
    assert result["coverage"]["status"] == "partial"


def test_local_worker_scans_gemini_with_annual_report_parser(tmp_path):
    home = tmp_path / "device-home"
    path = home / ".gemini" / "tmp" / "synthetic-hash" / "chats" / "session-2026-03-02T10-00.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "sessionId": "gemini-synthetic-session",
        "startTime": "2026-03-02T10:00:00Z",
        "messages": [
            {"id": "u1", "type": "user", "timestamp": "2026-03-02T10:00:01Z", "content": "synthetic user"},
            {"id": "a1", "type": "gemini", "timestamp": "2026-03-02T10:00:05Z",
             "model": "gemini-synthetic", "content": "synthetic reply",
             "tokens": {"input": 10, "output": 2, "total": 12}},
        ],
    }), encoding="utf-8")

    result = local_worker.scan_local(
        home=home, year=YEAR, timezone="UTC", identity_secret=SECRET, sources=["gemini"],
    )
    assert result["coverage"]["files"] == 1
    assert result["coverage"]["sessions"] == 1
    assert result["coverage"]["errors"] == 0
    assert result["coverage"]["skipped"] == 0
    assert result["coverage"]["status"] == "complete"
    assert [item["source"] for item in result["sessions"]] == ["gemini"]


async def test_aggregate_two_device_duplicate_sessions_count_once(remote_app, tmp_path):
    rpc = Rpc(remote_app, background=lambda c: None)
    secret = await _plan_secret(rpc, tmp_path / "remote-home")
    home1, home2 = tmp_path / "device-a", tmp_path / "device-b"
    _write_claude_fixture(home1)
    _write_claude_fixture(home2)
    out1 = local_worker.scan_local(home=home1, year=YEAR, timezone="UTC", identity_secret=secret, sources=["claude"])
    out2 = local_worker.scan_local(home=home2, year=YEAR, timezone="UTC", identity_secret=secret, sources=["claude"])
    assert out1["sessions"][0]["session_key"] == out2["sessions"][0]["session_key"]  # 同一工作区/会话在两台设备得到同一匿名键
    for dev, out in ((DEV, out1), (DEV2, out2)):
        await rpc.call("agents.ingest.aggregate", _payload(dev, generation="g-sync", complete=True,
            coverage=out["coverage"], sessions=out["sessions"]), _Conn(dev))
    # 两台设备各自的快照都存在
    assert len(aggregate.active_sessions(remote_app.db, year=YEAR, source="claude", dedup=False, device_id=None)) == 2
    # 跨设备汇总按匿名 session_key 去重，只算一次计量
    deduped = aggregate.active_sessions(remote_app.db, year=YEAR, source="claude", dedup=True, device_id=None)
    assert len(deduped) == 1
    summary = aggregate.active_summary(remote_app.db, year=YEAR, source="claude")
    assert summary["sessions"] == 1
    assert summary["tokens"] == {"input": 400, "cached_input": 40, "cache_write": 12, "output": 60,
                                 "reasoning": 0, "total": 512}
