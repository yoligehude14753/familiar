# 两个进程争抢同一外发动作，验证正常结算与发出后崩溃两种重启结果。
# 在 core/ 下运行 python -m pytest -n0 -q tests/test_distributed_recovery_064.py。
# 需要 Core 测试环境。只操作临时 SQLite 和本地计数文件，不实际发信。
import json
import multiprocessing as mp
import os
from contextlib import closing
from pathlib import Path

import pytest

from pam.jobs import run_ledger
from pam.store.db import DB, now
from pam.tools import unknown

TOOL = "mail.send"
ROOT = "root_shared_064"
ARGS = {"to": "synthetic@example.test", "subject": "演练", "body": "独立合成数据"}
CRASH_EXIT = 73


def _act(counter: Path, run: str) -> None:
    # 动作回执与幂等账分开落盘，模拟已发出、尚未回写执行结果的窗口。
    with counter.open("a", encoding="utf-8") as f:
        f.write(run + "\n")
        f.flush()
        os.fsync(f.fileno())


def _race_worker(path: Path, counter: Path, run: str, peer: str, args: dict, crash: bool, barrier) -> None:
    with closing(DB(path)) as db:
        # 两方均已通过早期查重，再同时竞争批准后的最终参数。
        assert run_ledger.seen(db, ROOT, TOOL, args, run) is None
        barrier.wait(timeout=20)
        old = run_ledger.claim(db, ROOT, run, TOOL, args, state=unknown.STATE)
        if old is None:
            _act(counter, run)
            if crash:
                os._exit(CRASH_EXIT)  # 仅终止赢得占位的测试子进程，不关库、不记回执
            run_ledger.record(db, ROOT, run, TOOL, args)
            return
        assert old["run"] == peer
        # 正常路径中输家也可能在赢家写回执前看到 pending。
        if crash or old.get("pending"):
            assert old.get("pending") is True and old["state"] == unknown.STATE
            status, result = unknown.replay(old, TOOL)
            assert status == "error" and unknown.is_outward_unknown(result)


@pytest.mark.parametrize("crash", [False, True], ids=["settle", "crash-after-action"])
def test_distributed_claim_recovery_064(tmp_path, crash):
    path, counter = tmp_path / "ledger.db", tmp_path / "actions.log"
    DB(path).close()  # 建库与占位竞争分开测
    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(2)
    reversed_args = dict(reversed(ARGS.items()))
    procs = {}
    try:
        for run, peer, args in (("run_a", "run_b", ARGS), ("run_b", "run_a", reversed_args)):
            p = ctx.Process(target=_race_worker, args=(path, counter, run, peer, args, crash, barrier))
            p.start()
            procs[run] = p
        for p in procs.values():
            p.join(30)
            assert not p.is_alive(), f"子进程 {p.pid} 未按时退出"
    finally:
        for p in procs.values():
            if p.is_alive():
                p.terminate()
                p.join(5)
            if p.is_alive():
                p.kill()
                p.join(5)

    exits = {run: p.exitcode for run, p in procs.items()}
    assert sorted(exits.values()) == [0, CRASH_EXIT if crash else 0], exits
    [winner] = counter.read_text(encoding="utf-8").splitlines()
    assert exits[winner] == (CRASH_EXIT if crash else 0)

    with closing(DB(path)) as db:
        key = run_ledger.key_of(ROOT, TOOL, ARGS)
        stored = json.loads(db.kv_get(key))
        assert stored["run"] == winner
        assert bool(stored.get("pending")) is crash
        status, result = unknown.replay(stored, TOOL)
        if crash:
            assert status == "error" and unknown.is_outward_unknown(result)
            assert run_ledger.claim(db, ROOT, winner, TOOL, ARGS, state=unknown.STATE) == stored
        else:
            assert status == "ok" and result["already_done"] is True
        assert run_ledger.claim(db, ROOT, "run_retry", TOOL, reversed_args, state=unknown.STATE) == stored

        # 独立的下一次计划仍能执行相同参数，原链的结果保持不变。
        other_root, other_run = "root_other_064", "run_other"
        assert run_ledger.claim(db, other_root, other_run, TOOL, ARGS, state=unknown.STATE) is None
        _act(counter, other_run)
        run_ledger.record(db, other_root, other_run, TOOL, ARGS)
        assert counter.read_text(encoding="utf-8").splitlines() == [winner, other_run]
        other = json.loads(db.kv_get(run_ledger.key_of(other_root, TOOL, ARGS)))
        assert other["run"] == other_run and not other.get("pending")
        assert json.loads(db.kv_get(key)) == stored
        assert run_ledger._chain(db, ROOT) == [stored]


@pytest.mark.parametrize("value", [
    None, "", '{"label":"SENSITIVE_064",', "null", "[]", '"text"', "123",
    {"tool": TOOL}, {"run": "", "tool": TOOL}, {"run": " ", "tool": TOOL},
    {"run": 123, "tool": TOOL}, {"run": "old"}, {"run": "old", "tool": "other.tool"},
    {"run": "old", "tool": TOOL, "digest": "0" * 32}, {"run": "old", "tool": TOOL, "pending": 0},
])
def test_corrupt_ledger_record_blocks_seen_and_claim_without_rewriting(tmp_path, value):
    with closing(DB(tmp_path / "corrupt.db")) as db:
        key = run_ledger.key_of(ROOT, TOOL, ARGS)
        raw = json.dumps({**value, "label": "SENSITIVE_064"}) if isinstance(value, dict) else value
        with db.write() as c:  # kv_set(None) 会删除键，这里必须实际插入 SQL NULL
            c.execute("INSERT INTO kv(key, value) VALUES(?, ?)", (key, raw))
        for run in ("old", "retry"):
            for previous in (run_ledger.seen(db, ROOT, TOOL, ARGS, run), run_ledger.claim(db, ROOT, run, TOOL, ARGS)):
                assert previous and previous.get("pending") is True
                status, result = unknown.replay(previous, TOOL)
                assert status == "error" and unknown.is_outward_unknown(result)
                assert "SENSITIVE_064" not in str((previous, result))
        assert db.one("SELECT value FROM kv WHERE key=?", (key,)) == {"value": raw}
        assert not run_ledger._chain(db, ROOT)


def test_legacy_matching_record_and_settled_same_run_keep_semantics(tmp_path):
    with closing(DB(tmp_path / "legacy.db")) as db:
        key = run_ledger.key_of(ROOT, TOOL, ARGS)
        legacy = {"run": "old", "tool": TOOL, "label": "旧记录", "at": now()}
        db.kv_set(key, json.dumps(legacy))
        assert run_ledger.seen(db, ROOT, TOOL, ARGS, "retry") == legacy
        assert run_ledger.claim(db, ROOT, "retry", TOOL, ARGS) == legacy
        assert run_ledger.seen(db, ROOT, TOOL, ARGS, "old") is None
        assert run_ledger.claim(db, ROOT, "old", TOOL, ARGS) is None
        stored = json.loads(db.kv_get(key))
        assert stored["pending"] and stored["digest"] == run_ledger.digest_of(ROOT, TOOL, ARGS)


@pytest.mark.parametrize("flags", [{"pending": True}, {"state": unknown.STATE}])
def test_unresolved_action_survives_retention_and_same_run_retry(tmp_path, monkeypatch, flags):
    with closing(DB(tmp_path / "pending.db")) as db:
        run_ledger.record(db, ROOT, "old", TOOL, ARGS, **flags)
        key = run_ledger.key_of(ROOT, TOOL, ARGS)
        saved = db.kv_get(key)
        chain = db.kv_get(run_ledger.RUN + ROOT)
        later = now() + run_ledger.PRUNE_S + 1
        monkeypatch.setattr(run_ledger, "now", lambda: later)
        run_ledger.record(db, "other", "new", TOOL, ARGS)
        assert db.kv_get(key) == saved and db.kv_get(run_ledger.RUN + ROOT) == chain
        for run in ("old", "retry"):
            for previous in (run_ledger.seen(db, ROOT, TOOL, ARGS, run), run_ledger.claim(db, ROOT, run, TOOL, ARGS)):
                assert previous and previous["run"] == "old"
                assert unknown.is_outward_unknown(unknown.replay(previous, TOOL)[1])
        assert db.kv_get(key) == saved


def test_prune_rotates_both_prefixes_and_keeps_bad_evidence(tmp_path):
    with closing(DB(tmp_path / "rotate.db")) as db:
        old = now() - run_ledger.PRUNE_S - 60
        expired = {run_ledger.KEY: [], run_ledger.RUN: []}
        with db.write():
            for i in range(run_ledger.PRUNE_BATCH + 5):
                root = f"root_{i}"
                digest = run_ledger.digest_of(root, TOOL, ARGS)
                rec = {"run": f"run_{i}", "tool": TOOL, "at": old, "digest": digest}
                for prefix, suffix, data in ((run_ledger.KEY, digest, rec), (run_ledger.RUN, root, [rec])):
                    db.kv_set(prefix + suffix, json.dumps(data))
                    expired[prefix].append(prefix + suffix)
        run_ledger._prune(db)
        for keys in expired.values():
            assert sorted(k for k in keys if db.kv_get(k)) == sorted(keys)[run_ledger.PRUNE_BATCH:]
        run_ledger._prune(db)
        assert all(db.kv_get(k) is None for keys in expired.values() for k in keys)

        keep = {run_ledger.RUN + "bad": "[null]", run_ledger.RUN + "truncated": "["}
        for i, patch in enumerate(({"run": ""}, {"digest": "wrong"}, {"at": "bad"}, {"at": 10**400}, {"at": now()})):
            digest = run_ledger.digest_of(ROOT, TOOL, {"n": i})
            keep[run_ledger.KEY + digest] = json.dumps({"run": "old", "tool": TOOL, "at": old, "digest": digest, **patch})
        for key, raw in keep.items():
            db.kv_set(key, raw)
        run_ledger._prune(db)
        assert all(db.kv_get(key) == raw for key, raw in keep.items())


def test_prune_does_not_delete_entry_updated_after_selection(tmp_path, monkeypatch):
    with closing(DB(tmp_path / "updated.db")) as db:
        key = run_ledger.key_of(ROOT, TOOL, ARGS)
        rec = {"run": "old", "tool": TOOL, "at": now() - run_ledger.PRUNE_S - 60}
        db.kv_set(key, json.dumps(rec))
        fresh = json.dumps({**rec, "pending": True, "at": now()})
        delete = db.kv_del_if

        def changed_before_delete(k, raw):
            db.kv_set(k, fresh)
            return delete(k, raw)

        monkeypatch.setattr(db, "kv_del_if", changed_before_delete)
        run_ledger._prune(db)
        assert db.kv_get(key) == fresh
