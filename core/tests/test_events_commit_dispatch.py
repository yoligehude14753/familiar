# 写事务里发的持久事件：最外层提交后才按 seq 派发；回滚则行和派发都没有（工单 B）。
# 运行：cd core && uv run pytest tests/test_events_commit_dispatch.py -q
from __future__ import annotations

import pytest

from pam.store.events import TASKS_UPDATED


def _observed(app) -> list[dict]:
    seen: list[dict] = []
    app.bus.observe(lambda ev: ev["event"] == TASKS_UPDATED and str(ev["payload"].get("job_id", "")).startswith("tx-") and seen.append(ev))
    return seen


def _rows(app) -> list[int]:
    return [r["seq"] for r in app.db.all("SELECT seq FROM events WHERE type=? AND json_extract(payload,'$.job_id') LIKE 'tx-%' ORDER BY seq",
                                         (TASKS_UPDATED,))]


def test_rollback_drops_row_and_dispatch(app):
    seen = _observed(app)
    with pytest.raises(RuntimeError):
        with app.db.write():
            app.bus.emit(TASKS_UPDATED, {"job_id": "tx-1"})
            raise RuntimeError("abort")
    assert _rows(app) == [] and seen == []


def test_commit_dispatches_once_in_seq_order(app):
    seen = _observed(app)
    with app.db.write() as connection:
        first = app.bus.emit(TASKS_UPDATED, {"job_id": "tx-1"})
        second = app.bus.append_persistent_tx(connection, TASKS_UPDATED, {"job_id": "tx-2"})
        app.db.after_commit(lambda: app.bus.dispatch_committed([second]))
        assert seen == []
    assert [ev["seq"] for ev in seen] == _rows(app) == [first["seq"], second["seq"]]


def test_nested_write_dispatches_after_outermost_exit(app):
    seen = _observed(app)
    with app.db.write():
        with app.db.write():
            app.bus.emit(TASKS_UPDATED, {"job_id": "tx-1"})
        assert seen == []
    assert len(seen) == 1 and seen[0]["seq"] == _rows(app)[0]
