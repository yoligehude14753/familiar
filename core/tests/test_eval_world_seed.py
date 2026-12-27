# test.world_seed（W2 之二）：评测沙箱把「真实世界历史」从只读快照库灌回来的 RPC。
# ① 非 PAM_TEST_MODE=1：一律 forbidden，主库一行不动；
# ② 快照缺表（精简快照）：进 skipped，不算失败，别的表照灌；
# ③ 正常灌入：sessions / messages / memory_claims 的行数与快照窗口一致（窗口外的消息不进来），
#    messages 按 created_at 升序落地（FTS 触发器跟着按时间线写段），memory_fts 按产品口径重建（记忆检索拿得到灌回来的主张）；
# ④ 幂等：连续调两次，第二次每张表都是 0 行，主键不重复；
# ⑤ 只读快照没有被写：mtime / 大小 / 另开连接的 PRAGMA data_version 都不变；
# ⑥ 孤儿消息（会话不在主库）跳过并计数，limit.messages 生效。
# 跑：core/.venv/bin/python -m pytest core/tests/test_eval_world_seed.py -q
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc
from pam.entry.runtime_rpc import WORLD_TABLES
from pam.store.db import now
from pam.store.session_tags import is_tagged_session

pytestmark = pytest.mark.asyncio

# 造快照用的一整套世界历史表；不给哪几张 = 快照缺表（精简快照是合法的）
ALL = (
    "sessions", "messages", "memory_items", "memory_claims", "memory_evidence", "memory_changes",
    "people_seen", "people_same", "pay_orders", "goals", "tasks",
    "observations", "observation_bodies",
)


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def _ddl(app, table: str) -> str:
    """主库这张表的建表语句：快照与主库同源同版本，所以直接抄主库的 DDL（不手写 schema，免得两份漂开）。"""
    row = app.db.one("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,))
    assert row and row["sql"], f"主库没有 {table}？"
    return row["sql"]


def _snapshot(app, path: Path, tables: tuple[str, ...], rows: dict[str, list[tuple]], cols: dict[str, tuple]) -> Path:
    """造一份快照库：要哪几张表就建哪几张（其余算缺表），再按给定的行灌进去。
    用普通连接写完就关（干净收尾，不留 -wal / -shm）：真正灌的时候它只该被读。"""
    con = sqlite3.connect(path)
    try:
        for t in tables:
            con.execute(_ddl(app, t))
        for t, tuples in rows.items():
            if not tuples or t not in tables:  # 没建的表就是「快照缺这张」，它的行当然也不写进去
                continue
            marks = ",".join("?" * len(cols[t]))
            con.executemany(f'INSERT INTO "{t}" ({",".join(cols[t])}) VALUES ({marks})', tuples)
        con.commit()
    finally:
        con.close()
    return path


# 各表的插入列（只写必填 + 判据要看的；其余列走默认值）
COLS = {
    "sessions": ("session_id", "kind", "title", "created_at", "updated_at"),
    "messages": ("message_id", "session_id", "role", "content", "created_at"),
    "memory_items": ("item_id", "text", "created_at", "consolidated", "consolidation_state"),
    "memory_claims": ("claim_id", "kind", "text", "created_at"),
    "memory_evidence": ("claim_id", "source_ref", "origin", "observed_at", "created_at"),
    "memory_changes": ("change_id", "claim_id", "action", "created_at"),
    "people_seen": ("name", "kind", "place", "n", "last_at"),
    "people_same": ("pair_id", "kind", "a", "b", "state", "created_at", "updated_at"),
    "pay_orders": ("order_id", "run_id", "app", "amount_minor", "facts", "seen_at", "last_at"),
    "goals": ("goal_id", "title", "created_at", "updated_at"),
    "tasks": ("job_id", "title", "schedule_key", "created_at", "updated_at"),
    "observations": ("id", "source", "kind", "observed_at", "content_hash", "created_at"),
    "observation_bodies": ("obs_id", "text"),
}

DAY = 86400.0


def _world_rows(t: float) -> dict[str, list[tuple]]:
    """快照里那份「真实世界」：3 个真实历史会话、窗口内 2 条 + 窗口外 1 条消息、2 条真实记忆主张，
    外加人 / 订单 / 目标 / 任务 / 观察各一点（观测窗口同 messages）。t 是「现在」。"""
    return {
        "sessions": [
            ("s_real_1", "side", "上周的采购清单", t - 9 * DAY, t - 8 * DAY),
            ("s_real_2", "side", "和物业的来回", t - 3 * DAY, t - 2 * DAY),
            ("s_real_3", "main", "主聊", t - 30 * DAY, t - 1 * DAY),
        ],
        "messages": [
            # 顺序故意打乱：灌回去的时候要按 created_at 升序（FTS 段的时间线靠这个）
            ("m_in_2", "s_real_2", "user", "物业说周五来修", t - 3 * DAY),
            ("m_in_1", "s_real_1", "user", "牛奶要买两箱", t - 9 * DAY),
            ("m_old", "s_real_1", "user", "很久以前的一句话", t - 40 * DAY),  # 窗口外：不进主库
        ],
        "memory_claims": [
            ("cl_real_1", "fact", "他每周三买菜", t - 9 * DAY),
            ("cl_real_2", "preference", "他喝无糖豆浆", t - 2 * DAY),
        ],
        "memory_items": [("item_old", "已经整理的记录", t - 40 * DAY, 1, "extracted")],
        "memory_evidence": [("cl_real_1", "chat:s_real_1", "chat", t - 9 * DAY, t - 9 * DAY)],
        "memory_changes": [("chg_real_1", "cl_real_1", "reinforced", t - 9 * DAY)],
        "people_seen": [("物业", "chat", "和物业的来回", 3, t - 2 * DAY)],
        "people_same": [("pair_1", "person", "物业", "物业王", "ask", t - 2 * DAY, t - 2 * DAY)],
        "pay_orders": [("po_1", "run_1", "美团", 3200, "{}", t - 3 * DAY, t - 3 * DAY)],
        "goals": [("g_1", "把采购理清楚", t - 9 * DAY, t - 2 * DAY)],
        "tasks": [("job_1", "每周三提醒买菜", "weekly:3", t - 9 * DAY, t - 2 * DAY)],
        "observations": [
            ("obs_in", "chat", "message", t - 8 * DAY, "h_in", t - 8 * DAY),
            ("obs_old", "chat", "message", t - 40 * DAY, "h_old", t - 40 * DAY),  # 窗口外
        ],
        "observation_bodies": [("obs_in", "牛奶要买两箱"), ("obs_old", "很久以前的一件事")],
    }


def _count(app, table: str) -> int:
    return int(app.db.one(f'SELECT COUNT(*) AS n FROM "{table}"')["n"])


def _main_state(app) -> dict[str, int]:
    """主库里世界历史表的行数（只数这台库真有的表）。"""
    have = {r["name"] for r in app.db.all("SELECT name FROM sqlite_master WHERE type='table'")}
    return {t: _count(app, t) for t in WORLD_TABLES if t in have}


async def test_forbidden_outside_the_eval_sandbox(app, monkeypatch, tmp_path):
    """没有 PAM_TEST_MODE=1：forbidden，主库一行不动（生产上这个方法等于不存在）。"""
    snap = _snapshot(app, tmp_path / "world.db", ALL, _world_rows(now()), COLS)
    monkeypatch.delenv("PAM_TEST_MODE", raising=False)
    before = _main_state(app)
    with pytest.raises(RpcError) as e:
        await rpc(app).call("test.world_seed", {"path": str(snap)}, None)
    assert e.value.code == "forbidden"
    assert _main_state(app) == before, "被闸挡住的时候一行都不许灌"


async def test_missing_tables_are_skipped_not_failed(app, monkeypatch, tmp_path):
    """精简快照（只有 sessions / messages）是合法的：缺的表进 skipped，不算失败，有的表照灌。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    rows = _world_rows(now())
    snap = _snapshot(app, tmp_path / "lite.db", ("sessions", "messages"), rows, COLS)

    r = await rpc(app).call("test.world_seed", {"path": str(snap)}, None)

    assert r["ok"] is True
    # memory_fts 例外：它没有触发器，是按主库的 memory_claims / memory_items 重建的，跟快照里有没有记忆表无关
    assert set(r["counts"]) == {"sessions", "messages", "memory_fts"}, "counts 只报真有的表（外加重建的 memory_fts）"
    assert r["counts"]["sessions"] == 3 and r["counts"]["messages"] == 2
    missing = set(WORLD_TABLES) - {"sessions", "messages"}
    assert set(r["skipped"]) == missing, f"缺的表要全进 skipped（少了 {missing - set(r['skipped'])}）"
    assert r["days"] == 21 and r["path"] == str(snap)


async def test_seeds_world_history_window_and_order(app, monkeypatch, tmp_path):
    """正常灌入：行数与快照窗口一致（窗口外的消息 / 观察不进来）、messages 按 created_at 升序落地、FTS 跟上了。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    snap = _snapshot(app, tmp_path / "world.db", ALL, _world_rows(now()), COLS)

    r = await rpc(app).call("test.world_seed", {"path": str(snap)}, None)

    assert r["ok"] is True and r["skipped"] == [], f"整套表都在的快照不该有 skipped：{r['skipped']}"
    assert set(r["counts"]) == set(ALL) | {"memory_fts"}, "全部世界历史表和重建的 memory_fts"
    # 窗口内的与快照一致，窗口外的一条都不进来
    assert r["counts"]["sessions"] == 3
    assert r["counts"]["messages"] == 2, "窗口默认 21 天：40 天前那条不许进来"
    assert r["counts"]["memory_claims"] == 2
    assert r["counts"]["memory_items"] == 1
    assert r["counts"]["observations"] == 1 and r["counts"]["observation_bodies"] == 1
    assert _count(app, "messages") == 2
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE message_id='m_old'")["n"] == 0, "窗口外的消息不许灌进来"
    assert _count(app, "memory_claims") == 2
    seeded_sessions = {r["session_id"] for r in app.db.all("SELECT session_id FROM sessions WHERE session_id LIKE 's_real_%'")}
    assert seeded_sessions == {"s_real_1", "s_real_2", "s_real_3"}, "三个真实历史会话都要在（主会话是 Core 自己建的，不算）"
    assert _count(app, "observation_bodies") == 1, "正文只跟着这次灌进来的观察走"

    # 升序落地：rowid 顺序 = created_at 顺序（FTS 触发器写段的顺序就是时间线顺序）
    order = [r_["message_id"] for r_ in app.db.all("SELECT message_id FROM messages ORDER BY rowid")]
    assert order == ["m_in_1", "m_in_2"], f"要按 created_at 升序插入，实际 {order}"
    # 触发器确实跟着写了索引：灌进来的话能被 FTS 检索到（messages_fts 是 trigram，查 3 字以上）
    hits = app.db.all("SELECT rowid FROM messages_fts WHERE messages_fts MATCH '牛奶要买'")
    assert hits, "messages 的 FTS 触发器没跟上：灌进来的消息搜不到"

    # memory_fts 是独立内容的 fts5（没有触发器）：只灌 memory_claims 不会让它可检索，seed 自己按产品口径重建；
    # 单一投影覆盖所有可检索 claim（含旧说法）+ 保留的 memory_items（整理过的也进）：2 条主张 + 1 条历史 item。
    assert r["counts"]["memory_fts"] == 3, f"两条主张和保留的观察条目都要进同一索引：{r['counts']}"
    assert _count(app, "memory_fts") == 3
    mem_hits = app.db.all("SELECT ref FROM memory_fts WHERE memory_fts MATCH '无糖豆浆'")
    assert [h["ref"] for h in mem_hits] == ["cl_real_2"], f"灌回来的主张要能被记忆检索查到：{mem_hits}"


async def test_frozen_seed_filters_future_knowledge_but_keeps_plans(app, monkeypatch, tmp_path):
    """过滤冻结基准后才得知的内容，已知的未来日程可以保留。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    stamp = "2026-12-09T09:00:00+08:00"
    monkeypatch.setenv("PAM_TEST_NOW", stamp)
    t = datetime.fromisoformat(stamp).timestamp()
    rows = _world_rows(t)
    rows["sessions"] = [(*row, "{}") for row in rows["sessions"]]
    rows["sessions"].extend([
        ("s_later", "side", "后来出现的标题", t - DAY, t + DAY, '{"extra":"后来添加"}'),
        ("s_probe", "side", "探针", t - DAY, t + DAY, '{"origin_kind":"probe","extra":"后来添加"}'),
    ])
    rows["messages"].extend([
        ("m_edge", "s_later", "user", "基准时刻", t),
        ("m_probe", "s_probe", "user", "隔离的历史探针", t - 1),
        ("m_before", "s_later", "user", "窗口起点", t - 21 * DAY),
        ("m_after", "s_later", "user", "未来消息", t + 1),
        ("m_gone", "s_missing", "user", "未来孤儿", t + 1),
    ])
    rows["memory_claims"].append(("cl_after", "fact", "未来记忆", t + 1))
    rows["memory_evidence"].append(("cl_after", "chat:s_later", "chat", t - 1, t - 1))
    rows["memory_changes"].append(("chg_after", "cl_after", "reinforced", t + 1))
    rows["memory_items"].extend([
        ("item_after", "未来摘要", t + 1, 0, "pending"),
        ("item_edge", "基准时刻摘要", t, 0, "pending"),
    ])
    rows["observations"].extend([
        ("known", "android.calendar", "event", t + DAY, "known", t - 1),
        ("unknown", "android.calendar", "event", t + DAY, "unknown", t + 1),
        ("late", "android.sms", "sms", t - 1, "late", t + 1),
        ("future", "android.sms", "sms", t + DAY, "future", t - 1),
    ])
    rows["observation_bodies"].extend((key, key) for key in ("known", "unknown", "late", "future"))
    cols = {**COLS, "sessions": COLS["sessions"] + ("context",), "tasks": COLS["tasks"] + ("next_run_at",)}
    rows["tasks"] = [(*rows["tasks"][0], t + DAY)]
    snap = _snapshot(app, tmp_path / "frozen.db", ALL, rows, cols)

    reply = await rpc(app).call("test.world_seed", {"path": str(snap)}, None)

    assert reply["skipped"] == []
    assert {r["message_id"] for r in app.db.all("SELECT message_id FROM messages")} == {"m_in_1", "m_in_2", "m_edge", "m_probe"}
    assert app.db.one("SELECT title FROM sessions WHERE session_id='s_later'")["title"] is None
    assert not is_tagged_session(app.db, "s_later")
    assert is_tagged_session(app.db, "s_probe")
    assert app.db.one("SELECT context FROM sessions WHERE session_id='s_probe'")["context"] == '{"origin_kind":"probe"}'
    assert {r["obs_id"] for r in app.db.all("SELECT obs_id FROM observation_bodies")} == {"obs_in", "known"}
    assert app.db.one("SELECT next_run_at FROM tasks WHERE job_id='job_1'")["next_run_at"] == t + DAY
    assert _count(app, "memory_evidence") == _count(app, "memory_changes") == 1
    assert _count(app, "memory_items") == 2
    assert {r["ref"] for r in app.db.all("SELECT ref FROM memory_fts")} == {"cl_real_1", "cl_real_2", "item_old", "item_edge"}

    await rpc(app).call("test.reset_case", {"clear_world": True}, None)
    assert _count(app, "memory_items") == _count(app, "memory_fts") == 0
    reloaded = await rpc(app).call("test.world_seed", {"path": str(snap)}, None)
    assert reloaded["counts"]["memory_items"] == 2 and reloaded["counts"]["memory_fts"] == 4


async def test_second_call_inserts_nothing(app, monkeypatch, tmp_path):
    """幂等：连续调两次，第二次每张表 0 行，主键不重复（评测每例都要「复位 → 灌历史」，不能越灌越多）。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    snap = _snapshot(app, tmp_path / "world.db", ALL, _world_rows(now()), COLS)

    first = await rpc(app).call("test.world_seed", {"path": str(snap)}, None)
    after_first = _main_state(app)
    fts_after_first = _count(app, "memory_fts")
    assert fts_after_first > 0
    second = await rpc(app).call("test.world_seed", {"path": str(snap)}, None)

    assert first["counts"]["messages"] == 2
    # memory_fts 例外：它是「先清空再按主库重建」，所以第二次仍报同样的条数——但索引里的行数不翻倍
    assert all(n == 0 for t, n in second["counts"].items() if t != "memory_fts"), f"第二次不该插任何行：{second['counts']}"
    assert second["counts"]["memory_fts"] == first["counts"]["memory_fts"], "重建不是追加：条数要一样"
    assert _count(app, "memory_fts") == fts_after_first, "memory_fts 行数不许翻倍"
    assert _main_state(app) == after_first, "行数不许变"
    for table, key in (("sessions", "session_id"), ("messages", "message_id"), ("memory_claims", "claim_id")):
        total = _count(app, table)
        distinct = int(app.db.one(f'SELECT COUNT(DISTINCT "{key}") AS n FROM "{table}"')["n"])
        assert total == distinct, f"{table} 插出了重复主键（{total} 行 / {distinct} 个主键）"


async def test_snapshot_is_never_written(app, monkeypatch, tmp_path):
    """只读快照：灌完 mtime / 大小不变，另开连接的 data_version 也不变（别的连接写过它才会涨），
    且不留 -wal / -shm（对 world 只发 SELECT，写全在 main 上）。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    snap = _snapshot(app, tmp_path / "world.db", ALL, _world_rows(now()), COLS)
    before_stat = snap.stat()
    ro = sqlite3.connect(f"file:{snap}?mode=ro", uri=True)
    try:
        before_version = ro.execute("PRAGMA data_version").fetchone()[0]
    finally:
        ro.close()

    r = await rpc(app).call("test.world_seed", {"path": str(snap)}, None)
    assert r["counts"]["messages"] == 2, "先确认真灌进去了（不是空跑一场）"

    after_stat = snap.stat()
    assert (after_stat.st_mtime_ns, after_stat.st_size) == (before_stat.st_mtime_ns, before_stat.st_size), \
        "快照被写了：mtime / 大小变了"
    ro = sqlite3.connect(f"file:{snap}?mode=ro", uri=True)
    try:
        assert ro.execute("PRAGMA data_version").fetchone()[0] == before_version, "快照被别的连接写过（data_version 涨了）"
        assert ro.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 3, "快照里的行一条都没少"
    finally:
        ro.close()
    assert not list(snap.parent.glob("world.db-wal")) and not list(snap.parent.glob("world.db-shm")), \
        "不该在快照旁边留下 -wal / -shm"


async def test_orphan_messages_and_limit(app, monkeypatch, tmp_path):
    """会话不在主库的消息：跳过并计数到 skipped；limit.messages 限住窗口内的行数（升序取最早的）。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    t = now()
    rows = _world_rows(t)
    rows["sessions"] = rows["sessions"][:1]  # 快照里只留 s_real_1
    rows["messages"] = [
        ("m_in_1", "s_real_1", "user", "牛奶要买两箱", t - 9 * DAY),
        ("m_orphan", "s_gone", "user", "会话早就不在了", t - 8 * DAY),  # 孤儿
    ]
    snap = _snapshot(app, tmp_path / "world.db", ALL, rows, COLS)

    r = await rpc(app).call("test.world_seed", {"path": str(snap), "limit": {"messages": 1}}, None)

    assert r["counts"]["sessions"] == 1
    assert r["counts"]["messages"] == 1, "limit.messages=1：只灌窗口内最早的一条"
    assert "messages:orphan=1" in r["skipped"], f"孤儿消息要报出来：{r['skipped']}"
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE message_id='m_orphan'")["n"] == 0
    assert app.db.one("SELECT COUNT(*) AS n FROM messages")["n"] == 1
