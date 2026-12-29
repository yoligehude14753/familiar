# 干什么：soak_stability 纯校验逻辑单测（不启动 Core/模型、不跑 soak）：全通过、漏样/时间不够、sha/pid/started_at 漂移、旧轮回执与空回复。
# 怎么跑：cd core && PYTHONDONTWRITEBYTECODE=1 HOME=<证据目录> PYTHONPATH=$PWD/src:$PWD/../diary/src <venv>/python -m pytest -n0 -p no:cacheprovider -q tests/test_soak_stability.py
# 需要什么：标准库 + pytest；导入 scripts/soak_stability.py 与 scripts/load_test.py，仅内存校验，不联网、不写数据目录。
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import soak_stability as ss  # noqa: E402

SHA = "a" * 40


def _sample(round_no: int, tick: float, elapsed: float, *, pid: int = 4242, started_at: int = 1700000000000, sha: str = SHA[:8]) -> dict:
    return {
        "kind": "round", "round": round_no, "tick_s": tick, "elapsed_s": elapsed,
        "progress": min(1.0, elapsed / 12.0), "latency_ms": 42.0,
        "pid": pid, "proc_poll": None, "rss_kib": 2048, "db_bytes": 8192, "db_wal_bytes": 4096,
        "mock_calls": round_no,
        "health": {"ok": True, "sha": sha, "started_at": started_at, "seq": round_no},
        "turn_ok": True, "history_ok": True, "assistant_nonempty": True, "model_called": True,
    }


def _run(seconds: float = 12.0, interval: float = 2.0, *, end_elapsed: float | None = None, **overrides) -> list[dict]:
    rounds = ss.expected_round_count(seconds, interval)
    out = [_sample(i + 1, i * interval, i * interval + 0.2, **overrides) for i in range(rounds)]
    d = _sample(rounds, rounds * interval, seconds if end_elapsed is None else end_elapsed, **overrides)
    d.update({"kind": "end", "round": None, "tick_s": None, "latency_ms": None,
              "progress": 1.0 if end_elapsed is None else min(1.0, end_elapsed / seconds),
              "elapsed_s": seconds if end_elapsed is None else end_elapsed,
              "health": {**d["health"], "seq": rounds + 1}})
    out.append(d)
    return out


def test_all_pass_pinned_and_unpinned():
    samples = _run()
    pinned = ss.validate_samples(samples, seconds=12, interval=2, expect_sha=SHA)
    assert pinned["pin_mode"] == "sha" and pinned["pinned"] is True and pinned["frozen"] is True
    assert pinned["rounds"] == 6 and pinned["samples"] == 7
    unpinned = ss.validate_samples(samples, seconds=12, interval=2)
    assert unpinned["pin_mode"] == "unpinned" and unpinned["pinned"] is False and unpinned["frozen"] is False
    ss.validate_history([{"role": "user", "text": "SOAK-1 正文"}, {"role": "assistant", "text": "合成答复"}], "SOAK-1")


def test_missing_sample_fails():
    samples = _run()
    del samples[2]
    with pytest.raises(ss.SoakError, match="sample count"):
        ss.validate_samples(samples, seconds=12, interval=2)


def test_incomplete_duration_fails():
    with pytest.raises(ss.SoakError, match="duration"):
        ss.validate_samples(_run(end_elapsed=11.5), seconds=12, interval=2)


def test_interval_too_long_fails():
    samples = _run()
    samples[3]["tick_s"] = 9.0
    with pytest.raises(ss.SoakError, match="interval"):
        ss.validate_samples(samples, seconds=12, interval=2)


def test_sha_drift_fails():
    samples = _run()
    samples[-1]["health"]["sha"] = "b" * 8
    with pytest.raises(ss.SoakError, match="sha"):
        ss.validate_samples(samples, seconds=12, interval=2, expect_sha=SHA)


def test_pid_drift_fails():
    samples = _run()
    samples[-1]["pid"] = 9999
    with pytest.raises(ss.SoakError, match="pid"):
        ss.validate_samples(samples, seconds=12, interval=2)


def test_started_at_drift_fails():
    samples = _run()
    samples[-1]["health"]["started_at"] += 1
    with pytest.raises(ss.SoakError, match="started_at"):
        ss.validate_samples(samples, seconds=12, interval=2)


def test_old_round_history_fails():
    msgs = [{"role": "assistant", "text": "旧答复"}, {"role": "user", "text": "SOAK-old 正文"}, {"role": "assistant", "text": "旧轮答复"}]
    with pytest.raises(ss.SoakError, match="marker"):
        ss.validate_history(msgs, "SOAK-current")


def test_empty_assistant_history_fails():
    msgs = [{"role": "user", "text": "SOAK-current 正文"}, {"role": "assistant", "text": "   "}]
    with pytest.raises(ss.SoakError, match="assistant"):
        ss.validate_history(msgs, "SOAK-current")


@pytest.mark.parametrize("field,value", [("turn_ok", False), ("history_ok", False), ("assistant_nonempty", False), ("model_called", False)])
def test_business_or_receipt_failure_exits_nonzero_in_validation(field, value):
    samples = _run()
    samples[0][field] = value
    with pytest.raises(ss.SoakError):
        ss.validate_samples(samples, seconds=12, interval=2)


def test_uneven_health_sample_intervals_fail_even_with_regular_ticks():
    samples = _run()
    samples[3]["elapsed_s"] += 1.2
    with pytest.raises(ss.SoakError, match="health sample interval"):
        ss.validate_samples(samples, seconds=12, interval=2)


def test_child_env_only_keeps_test_home_and_necessary_runtime(tmp_path, monkeypatch):
    for key in ("OPENAI_API_KEY", "HTTP_PROXY", "XDG_CONFIG_HOME", "PAM_RELAY_URL", "GIT_DIR"):
        monkeypatch.setenv(key, "synthetic-private")
    env = ss.make_child_env(tmp_path)
    assert env["HOME"] == env["PAM_HOME"] == str(tmp_path)
    assert "synthetic-private" not in env.values()


def test_pin_rejects_git_disappearing_after_head(tmp_path, monkeypatch):
    git = tmp_path / ".git"
    git.mkdir()
    monkeypatch.setattr(ss, "ROOT", tmp_path / "core")

    def read_head(argv, **kwargs):
        assert argv[-2:] == ["rev-parse", "HEAD"]
        git.rmdir()
        return SHA + "\n"

    monkeypatch.setattr(ss.subprocess, "check_output", read_head)
    with pytest.raises(ss.SoakError, match="metadata unavailable"):
        ss.verify_git_pin(SHA)


def test_pin_rejects_dirty_source_and_different_head(monkeypatch):
    monkeypatch.setattr(ss, "_git", lambda args: SHA if args[0] == "rev-parse" else "?? core/src/pam/untracked.py")
    with pytest.raises(ss.SoakError, match="clean"):
        ss.verify_git_pin(SHA)
    with pytest.raises(ss.SoakError, match="HEAD"):
        ss.verify_git_pin("b" * 40)


@pytest.mark.parametrize("fail_arg,failure", [
    ("status", "exit128"),
    ("rev-parse", "exit128"),
    ("status", "oserror"),
    ("rev-parse", "oserror"),
])
def test_pin_git_failure_is_never_treated_as_clean_tree(tmp_path, monkeypatch, fail_arg, failure):
    repo = tmp_path / "repo"
    core = repo / "core"
    core.mkdir(parents=True)
    (repo / ".git").mkdir()
    monkeypatch.setattr(ss, "ROOT", core)

    def fake_check_output(argv, **kwargs):
        if fail_arg in argv:
            if failure == "oserror":
                raise OSError("git unavailable")
            raise subprocess.CalledProcessError(128, argv)
        return SHA + "\n"

    monkeypatch.setattr(ss.subprocess, "check_output", fake_check_output)
    with pytest.raises(ss.SoakError, match=r"git .* failed"):
        ss.verify_git_pin(SHA)


# ---------------- 结束态只读核对（合成 sqlite 库，不启动 Core/模型） ----------------
RUN_ID = "deadbeef01"
SID = "sess-1"


def _markers(rounds: int, run_id: str = RUN_ID) -> list[str]:
    return [f"SOAK-{run_id}-{i:04d}" for i in range(1, rounds + 1)]


def _make_end_state_db(path: Path, *, run_id: str = RUN_ID, sid: str = SID, rounds: int = 40,
                       markers: list[str] | None = None, compacted_markers: int = 0,
                       compactions=(), failure_payloads=()) -> None:
    """最小合成库：messages / compactions / events 只建核对用到的列。"""
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript("""
            CREATE TABLE messages (
                message_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL,
                content TEXT NOT NULL DEFAULT '', meta TEXT NOT NULL DEFAULT '{}',
                compacted INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);
            CREATE TABLE compactions (
                compaction_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, replaced INTEGER NOT NULL,
                summary_text TEXT NOT NULL, created_at REAL NOT NULL);
            CREATE TABLE events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, type TEXT NOT NULL, payload TEXT NOT NULL, ts REAL NOT NULL);
        """)
        seq = _markers(rounds, run_id) if markers is None else list(markers)
        for i, marker in enumerate(seq):
            conn.execute(
                "INSERT INTO messages(message_id,session_id,role,content,meta,compacted,created_at) VALUES(?,?,?,?,?,?,?)",
                (f"msg-{i}", sid, "user", f"{marker}\n合成压测文本", "{}", 1 if i < compacted_markers else 0, 100.0 + i))
        conn.execute(
            "INSERT INTO messages(message_id,session_id,role,content,meta,compacted,created_at) VALUES(?,?,?,?,?,?,?)",
            ("assistant-0", sid, "assistant", "合成答复", "{}", 0, 100.5))
        conn.execute(
            "INSERT INTO messages(message_id,session_id,role,content,meta,compacted,created_at) VALUES(?,?,?,?,?,?,?)",
            ("summary-0", sid, "user", "[早前对话摘要]\n合成摘要", '{"hidden":true,"compaction":true}', 0, 50.0))
        for cid, csid, replaced, text in compactions:
            conn.execute(
                "INSERT INTO compactions(compaction_id,session_id,replaced,summary_text,created_at) VALUES(?,?,?,?,?)",
                (cid, csid, replaced, text, 200.0))
        for idx, payload in enumerate(failure_payloads):
            conn.execute("INSERT INTO events(type,payload,ts) VALUES(?,?,?)",
                         ("delta.compaction_done", json.dumps(payload, ensure_ascii=False), 300.0 + idx))
        conn.commit()
    finally:
        conn.close()


def test_end_state_valid_synthetic_db_counts_only_this_session_numbers(tmp_path):
    db = tmp_path / "pam.db"
    _make_end_state_db(
        db, rounds=40, compacted_markers=20,
        compactions=[("cmp-1", SID, 7, "合成摘要"), ("cmp-empty", SID, 7, "   "), ("cmp-other", "other", 7, "别的会话")],
        failure_payloads=[{"session_id": SID, "failed": False, "compacted": 4},
                          {"session_id": "other", "failed": True, "compacted": 0}])
    before = db.read_bytes()
    out = ss.validate_end_state(db, sid=SID, run_id=RUN_ID, planned_rounds=40)
    assert out == {"marker_messages": 40, "compactions": 1, "compaction_failures": 0}
    assert all(isinstance(v, int) and not isinstance(v, bool) for v in out.values())
    assert db.read_bytes() == before


def test_end_state_missing_marker_fails(tmp_path):
    db = tmp_path / "pam.db"
    markers = _markers(40)
    _make_end_state_db(db, markers=markers[:17] + markers[18:], compactions=[("cmp-1", SID, 7, "合成摘要")])
    with pytest.raises(ss.SoakError, match="marker"):
        ss.validate_end_state(db, sid=SID, run_id=RUN_ID, planned_rounds=40)


def test_end_state_duplicate_marker_fails(tmp_path):
    db = tmp_path / "pam.db"
    markers = _markers(40)
    _make_end_state_db(db, markers=[*markers[:19], markers[18], markers[19:]], compacted_markers=20,
                       compactions=[("cmp-1", SID, 7, "合成摘要")])
    with pytest.raises(ss.SoakError, match="marker"):
        ss.validate_end_state(db, sid=SID, run_id=RUN_ID, planned_rounds=40)


def test_end_state_marker_order_mismatch_fails(tmp_path):
    db = tmp_path / "pam.db"
    markers = _markers(40)
    swapped = markers[:5] + [markers[6], markers[5]] + markers[7:]
    _make_end_state_db(db, markers=swapped, compactions=[("cmp-1", SID, 7, "合成摘要")])
    with pytest.raises(ss.SoakError, match="order"):
        ss.validate_end_state(db, sid=SID, run_id=RUN_ID, planned_rounds=40)


@pytest.mark.parametrize("payload", [
    {"session_id": SID, "failed": True, "compacted": 0},
    {"session_id": SID, "error": True, "compacted": 0},
])
def test_end_state_compaction_failure_event_fails(tmp_path, payload):
    db = tmp_path / "pam.db"
    _make_end_state_db(db, compactions=[("cmp-1", SID, 7, "合成摘要")], failure_payloads=[payload])
    with pytest.raises(ss.SoakError, match="compaction"):
        ss.validate_end_state(db, sid=SID, run_id=RUN_ID, planned_rounds=40)


def test_end_state_requires_real_compaction_from_36_rounds(tmp_path):
    for idx, (rounds, compactions, ok) in enumerate([
        (36, (), False),
        (36, (("cmp-empty", SID, 7, "   "),), False),
        (35, (), True),
        (36, (("cmp-1", SID, 7, "合成摘要"),), True),
    ]):
        db = tmp_path / f"case-{idx}.db"
        _make_end_state_db(db, rounds=rounds, compactions=compactions)
        if ok:
            out = ss.validate_end_state(db, sid=SID, run_id=RUN_ID, planned_rounds=rounds)
            assert out["marker_messages"] == rounds
            assert out["compaction_failures"] == 0
        else:
            with pytest.raises(ss.SoakError, match="compaction"):
                ss.validate_end_state(db, sid=SID, run_id=RUN_ID, planned_rounds=rounds)


def test_end_state_missing_db_fails_without_creating_file(tmp_path):
    missing = tmp_path / "missing.db"
    with pytest.raises(ss.SoakError, match="open"):
        ss.validate_end_state(missing, sid=SID, run_id=RUN_ID, planned_rounds=1)
    assert not missing.exists()
