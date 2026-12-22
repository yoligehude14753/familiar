"""写失败不许被吞掉（docs/design/errors.md）：必须成功档的写，失败时往上抛；只有「表还没建」算没事可做；棘轮能拦住新增的吞错。
运行：cd core && uv run pytest tests/test_error_discipline.py"""
from __future__ import annotations

import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from pam.mem import people_graph, work_graph
from pam.store.db import missing_table
from pam.store.events import DELTA_MESSAGE_DONE
from test_stream_v2 import new_owner

REPO = Path(__file__).resolve().parents[2]
RATCHET = REPO / "ops/ci/ratchet_write_swallow.py"


def fail_writes(app, monkeypatch, message: str) -> None:
    @contextmanager
    def failing_write():
        raise sqlite3.OperationalError(message)
        yield  # pragma: no cover

    monkeypatch.setattr(app.db, "write", failing_write)


def test_missing_table_only_matches_absent_tables():
    assert missing_table(sqlite3.OperationalError("no such table: work_nodes"))
    assert not missing_table(sqlite3.OperationalError("database is locked"))
    assert not missing_table(sqlite3.OperationalError("database or disk is full"))
    assert not missing_table(ValueError("no such table"))


async def test_final_message_storage_failure_is_raised_not_muted(app):
    """STR-01：连着消息一起提交的终态遇到存储错误，要往上抛，不能返回 muted 让上层当成已存好、接着执行工具。"""
    owner = new_owner(app)
    events_before = app.bus.last_seq()

    def save_then_lock(connection):
        app.session_store.add_message("s", "assistant", "没存下来", message_id="m", touch=False, c=connection)
        raise sqlite3.OperationalError("database is locked")

    with pytest.raises(sqlite3.OperationalError, match="locked"):
        await app.bus.emit_async(DELTA_MESSAGE_DONE, dict(session_id="s", message_id="m", status="complete"),
                                 stream=owner, generation=owner.identity["generation"], save_message=save_then_lock)
    assert app.bus.last_seq() == events_before
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", ("m",)) is None
    assert owner.subscribe("alice", "after")[1]["state"] == "interrupted"


def test_drop_pending_raises_when_cancel_not_written(app, monkeypatch):
    fail_writes(app, monkeypatch, "database is locked")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        app.agent.queue.drop_pending(["main"])


def test_drop_pending_without_queue_table_is_nothing_to_do(app, monkeypatch):
    fail_writes(app, monkeypatch, "no such table: hybrid_inputs")
    assert app.agent.queue.drop_pending(["main"]) == 0


def test_work_graph_sweep_raises_on_write_failure(app, monkeypatch):
    fail_writes(app, monkeypatch, "disk I/O error")
    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        work_graph.sweep(app)


def test_work_graph_sweep_without_tables_returns_zero(app, monkeypatch):
    fail_writes(app, monkeypatch, "no such table: work_links")
    assert work_graph.sweep(app) == 0


def test_people_recount_raises_on_write_failure(app, monkeypatch):
    fail_writes(app, monkeypatch, "attempt to write a readonly database")
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        people_graph.recount(app)


def test_people_recount_without_table_is_nothing_to_do(app, monkeypatch):
    fail_writes(app, monkeypatch, "no such table: people_seen")
    people_graph.recount(app)


SWALLOWING_SOURCE = '''
def save(db):
    try:
        with db.write() as c:
            c.execute("UPDATE t SET x=1")
    except Exception:
        return 0
'''

RERAISING_SOURCE = '''
def save(db):
    try:
        with db.write() as c:
            c.execute("UPDATE t SET x=1")
    except Exception as e:
        if keep(e):
            raise
        return 0
'''

MARKED_SOURCE = '''
def save(db):
    try:
        with db.write() as c:
            c.execute("UPDATE t SET x=1")
    except Exception:  # best-effort: 审计流水，丢一条不影响功能
        return 0
'''

READ_ONLY_SOURCE = '''
def load(db):
    try:
        return db.all("SELECT 1")
    except Exception:
        return []
'''


def run_ratchet(root: Path, baseline: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(RATCHET), "--root", str(root), "--baseline", str(baseline), *extra],
                          capture_output=True, text=True, timeout=60)


def write_source(root: Path, name: str, text: str) -> None:
    target = root / "core/src/pam" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def test_ratchet_counts_only_unmarked_swallowed_writes(tmp_path):
    for name, text in (("a.py", SWALLOWING_SOURCE), ("b.py", RERAISING_SOURCE), ("c.py", MARKED_SOURCE), ("d.py", READ_ONLY_SOURCE)):
        write_source(tmp_path, name, text)
    listed = run_ratchet(tmp_path, tmp_path / "baseline.json", "--list")
    assert listed.returncode == 0
    assert "core/src/pam/a.py:6" in listed.stdout and "共 1 处" in listed.stdout


def test_ratchet_rejects_growth_and_allows_shrinking(tmp_path):
    baseline = tmp_path / "baseline.json"
    write_source(tmp_path, "a.py", SWALLOWING_SOURCE)
    assert run_ratchet(tmp_path, baseline, "--init").returncode == 0
    assert run_ratchet(tmp_path, baseline).returncode == 0

    write_source(tmp_path, "new.py", SWALLOWING_SOURCE)
    grown = run_ratchet(tmp_path, baseline)
    assert grown.returncode == 1 and "core/src/pam/new.py" in grown.stderr
    assert run_ratchet(tmp_path, baseline, "--update").returncode == 1

    (tmp_path / "core/src/pam/new.py").unlink()
    write_source(tmp_path, "a.py", RERAISING_SOURCE)
    assert run_ratchet(tmp_path, baseline, "--update").returncode == 0
    assert '"total": 0' in baseline.read_text(encoding="utf-8")


def test_real_tree_within_baseline():
    result = subprocess.run([sys.executable, str(RATCHET)], capture_output=True, text=True, timeout=120, cwd=REPO)
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
