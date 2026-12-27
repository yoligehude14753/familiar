"""活跃历史查询走部分索引（ix_messages_active_session）：不扫描全史，且顺序 / 数量不变。

合成临时库：目标会话 10000 条已压缩 + 40 条活跃消息，另有跨会话消息；覆盖重复时间戳与清空边界。
覆盖：
- SessionStore.history(limit=-1) 只返回清空分界点之后的活跃消息，数量 / 顺序（含重复时间戳的 rowid 次序）正确；
- include_compacted=True 忽略清空分界点，返回全部目标会话消息，数量 / 顺序正确，跨会话消息不混入；
- 用 sqlite3.Connection.set_progress_handler 统计实际执行的 VM 指令，证明活跃查询不再扫描 10000 条压缩历史，
  不是只断言索引名字。
"""
from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

from pam.chat.session_store import SessionStore
from pam.store.db import DB

SESSION = "ses-active"
OTHER_SESSION = "ses-other"
CLEAR_AT = 500.0
N_COMPACTED = 10_000
N_ACTIVE = 40


def _seed(db: DB) -> tuple[list[str], list[str]]:
    """写入目标会话 10000 压缩 + 40 活跃、另一会话 4 活跃；返回默认 / 全量历史的期望 message_id 顺序。"""
    compacted = []
    for i in range(N_COMPACTED):
        # 时间戳大量重复，且横跨清空分界点
        compacted.append((f"m-c-{i:05d}", SESSION, "user", "", 1, float(i % 1000), float(i % 1000)))

    # 40 条活跃：3 条在清空分界点之前 / 正好在分界点上（499, 499, 500），
    # 3 条共享 501，其余 34 条按 17 组重复时间戳排在后面。
    active_times = [499.0, 499.0, CLEAR_AT, 501.0, 501.0, 501.0]
    for g in range(17):
        active_times.extend([1000.0 + g * 10.0, 1000.0 + g * 10.0])
    assert len(active_times) == N_ACTIVE
    active = [(f"m-a-{j:02d}", SESSION, "user", "", 0, ts, ts) for j, ts in enumerate(active_times)]

    # 跨会话：时间戳与目标会话重叠，必须被会话条件排除。
    other = [
        (f"m-o-{j:02d}", OTHER_SESSION, "user", "", 0, ts, ts)
        for j, ts in enumerate((499.0, 500.0, 501.0, 1000.0))
    ]

    clear_ctx = json.dumps({"clear": {"id": "clr-active-index", "at": CLEAR_AT, "t": CLEAR_AT}})
    with db.write() as c:
        c.execute(
            "INSERT INTO sessions(session_id,kind,title,context,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            (SESSION, "main", "active-index", clear_ctx, 1.0, 1.0),
        )
        c.execute(
            "INSERT INTO sessions(session_id,kind,title,created_at,updated_at) VALUES(?,?,?,?,?)",
            (OTHER_SESSION, "side", "other", 1.0, 1.0),
        )
        insert = (
            "INSERT INTO messages(message_id,session_id,role,content,compacted,created_at,updated_at,session_seq) "
            "VALUES(?,?,?,?,?,?,?,?)"
        )
        # Wave3 起 history 按 session_seq 排序；按期望的 (created_at, 插入顺序) 给会话分配序号。
        all_rows = compacted + active
        ranked = sorted(range(len(all_rows)), key=lambda i: (all_rows[i][5], i))
        seq_of = {all_rows[i][0]: rank for rank, i in enumerate(ranked, 1)}
        c.executemany(insert, [(*r, seq_of[r[0]]) for r in compacted])
        c.executemany(insert, [(*r, seq_of[r[0]]) for r in active])
        c.executemany(insert, [(*r, j + 1) for j, r in enumerate(other)])

    # SQLite 最终按 created_at ASC, rowid ASC 复原顺序；目标会话先插压缩行再插活跃行，
    # 相同时间戳下先插入的行 rowid 更小。
    def ordered(rows):
        return [r[0] for _, r in sorted(enumerate(rows), key=lambda pair: (pair[1][5], pair[0]))]

    expected_active = ordered([r for r in active if r[5] > CLEAR_AT])
    expected_all = ordered(compacted + active)
    assert len(expected_active) == 37
    assert len(expected_all) == N_COMPACTED + N_ACTIVE
    return expected_active, expected_all


def _history_steps(db: DB, call):
    """在写连接上设置 sqlite set_progress_handler（每条 VM 指令回调一次），统计一次 history 的指令步数。"""
    steps = 0

    def tick():
        nonlocal steps
        steps += 1
        return 0

    # DB 在写事务里用写连接执行 all()，这里才能把 progress handler 挂在真正执行查询的连接上。
    with db.write() as c:
        c.set_progress_handler(tick, 1)
        try:
            result = call()
        finally:
            c.set_progress_handler(None, 0)
    return result, steps


@pytest.mark.parametrize("use_before", [False, True], ids=["first-page", "before"])
def test_history_cut_and_rows_use_same_snapshot(tmp_path, monkeypatch, use_before):
    """清空分界点与消息行必须读同一份快照：读完旧 cut 后外部事务写入新 clear.at=2.5 并插入 m3 时间 3，
    本次 history 仍只返回旧分界点下的 m1、m2，下一次同样参数才返回 m3，不能同次混收。"""
    sid = "ses-snapshot"
    db = DB(tmp_path / f"history-snapshot-{use_before}.db")
    try:
        with db.write() as c:
            c.execute(
                "INSERT INTO sessions(session_id,kind,title,context,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                (sid, "main", "history-snapshot", "{}", 1.0, 1.0),
            )
            insert = (
                "INSERT INTO messages(message_id,session_id,role,content,compacted,created_at,updated_at,session_seq) "
                "VALUES(?,?,?,?,?,?,?,?)"
            )
            rows = [
                ("m1", sid, "user", "m1", 0, 1.0, 1.0, 1),
                ("m2", sid, "user", "m2", 0, 2.0, 2.0, 2),
            ]
            if use_before:
                rows.append(("m-anchor", sid, "user", "anchor", 0, 5.0, 5.0, 4))
            c.executemany(insert, rows)
        store = SessionStore(SimpleNamespace(db=db), db, SimpleNamespace(emit=lambda *a, **k: None))
        original_one = db.one
        fired = 0

        def one_with_concurrent_clear(sql, args=()):
            nonlocal fired
            row = original_one(sql, args)
            if "SELECT context FROM sessions" in sql and not fired:
                fired += 1
                con = sqlite3.connect(db.path)
                try:
                    con.isolation_level = None
                    con.execute("BEGIN IMMEDIATE")
                    con.execute(
                        "UPDATE sessions SET context=? WHERE session_id=?",
                        (json.dumps({"clear": {"id": "clr-snapshot", "at": 2.5, "t": 2.5}}), sid),
                    )
                    con.execute(
                        "INSERT INTO messages(message_id,session_id,role,content,compacted,created_at,updated_at,session_seq) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        ("m3", sid, "user", "m3", 0, 3.0, 3.0, 3),
                    )
                    con.execute("COMMIT")
                except BaseException:
                    if con.in_transaction:
                        con.execute("ROLLBACK")
                    raise
                finally:
                    con.close()
            return row

        monkeypatch.setattr(db, "one", one_with_concurrent_clear)
        kwargs = {"limit": 50}
        if use_before:
            kwargs["before"] = "m-anchor"

        first = [r["message_id"] for r in store.history(sid, **kwargs)]
        second = [r["message_id"] for r in store.history(sid, **kwargs)]

        assert fired == 1
        assert first == ["m1", "m2"]
        assert second == ["m3"]
        assert "m3" not in first
        assert "m1" not in second and "m2" not in second
    finally:
        db.close()


def test_active_history_uses_partial_index_and_keeps_results(tmp_path):
    db = DB(tmp_path / "active-index.db")
    try:
        expected_active, expected_all = _seed(db)
        store = SessionStore(SimpleNamespace(db=db), db, SimpleNamespace(emit=lambda *a, **k: None))

        active_rows, active_steps = _history_steps(db, lambda: store.history(SESSION, limit=-1))
        all_rows, all_steps = _history_steps(
            db, lambda: store.history(SESSION, limit=-1, include_compacted=True)
        )

        active_ids = [r["message_id"] for r in active_rows]
        all_ids = [r["message_id"] for r in all_rows]

        assert len(active_rows) == len(expected_active) == 37
        assert active_ids == expected_active
        assert all(r["session_id"] == SESSION and r["compacted"] == 0 for r in active_rows)
        # 重复时间戳按插入顺序（rowid 升序）出现，清空分界点上的消息被排除（created_at > cut）。
        assert "m-a-00" not in active_ids and "m-a-01" not in active_ids and "m-a-02" not in active_ids
        assert active_ids[:6] == ["m-a-03", "m-a-04", "m-a-05", "m-a-06", "m-a-07", "m-a-08"]

        assert len(all_rows) == len(expected_all) == N_COMPACTED + N_ACTIVE
        assert all_ids == expected_all
        assert all(r["session_id"] == SESSION for r in all_rows)
        assert not any(mid.startswith("m-o-") for mid in all_ids)

        # 实际执行指令数：活跃查询只碰 37 条活跃行，远少于 include_compacted=True 扫过 10040 条。
        assert all_steps > 0 and active_steps > 0
        assert active_steps * 10 < all_steps, (active_steps, all_steps)
    finally:
        db.close()


@pytest.mark.parametrize("timestamp_mode", ["same", "pairs"])
def test_history_before_seek_scales_with_active_rows(tmp_path, timestamp_mode):
    """before 反向翻页按索引范围取每页，4 倍活跃行数的 VM callback 次数不能按平方增长。

    same：所有活跃消息同一 timestamp；pairs：每 2 条同一 timestamp。两种并列时间戳都必须完整翻到空，
    顺序与无 before 的全量升序一致且无重不漏；2048 条相对 512 条的 callback 次数须 < 6 倍（线性约 4 倍）。
    """
    counts = {}
    for total in (512, 2048):
        if timestamp_mode == "same":
            times = [1000.0] * total
        else:
            times = [1000.0 + i // 2 for i in range(total)]
        ids = [f"m-{timestamp_mode}-{i:05d}" for i in range(total)]
        db = DB(tmp_path / f"history-seek-{timestamp_mode}-{total}.db")
        try:
            with db.write() as c:
                c.execute(
                    "INSERT INTO sessions(session_id,kind,title,created_at,updated_at) VALUES(?,?,?,?,?)",
                    (SESSION, "main", "seek", 1.0, 1.0),
                )
                c.executemany(
                    "INSERT INTO messages(message_id,session_id,role,content,compacted,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    [
                        (mid, SESSION, "user", f"message {i}", 0, ts, ts)
                        for i, (mid, ts) in enumerate(zip(ids, times))
                    ],
                )
            store = SessionStore(SimpleNamespace(db=db), db, SimpleNamespace(emit=lambda *a, **k: None))
            steps = 0
            pages = []

            def tick():
                nonlocal steps
                steps += 1
                return 0

            with db.write() as c:
                c.set_progress_handler(tick, 100)
                try:
                    before = None
                    while True:
                        page = (
                            store.history(SESSION, limit=32, before=before)
                            if before is not None
                            else store.history(SESSION, limit=32)
                        )
                        if not page:
                            break
                        pages.append([r["message_id"] for r in page])
                        before = page[0]["message_id"]
                finally:
                    c.set_progress_handler(None, 0)

            # 时间戳非递减、同时间戳按 rowid 升序，因此期望全序就是写入顺序。
            expected_pages = []
            end = len(ids)
            while end > 0:
                start = max(0, end - 32)
                expected_pages.append(ids[start:end])
                end = start
            assert pages == expected_pages
            flattened = [mid for page in reversed(pages) for mid in page]
            assert flattened == ids
            assert len(flattened) == len(set(flattened)) == total
            counts[total] = steps
        finally:
            db.close()

    assert counts[512] > 0
    assert counts[2048] < counts[512] * 6, counts
