# Review §4.2 / AR-07（老库升级 P1）：devices 的建行改成「按表实际列 + 默认值 upsert」之后，0.6.1 的车库能升上来。
#
# 为什么盯这一句：bind_devices_member 的建行路径原来是手写的
#   `INSERT INTO devices(node_id, member_id, created_at) VALUES(?,?,?)`
# 只给三列 —— 0.6.1 的 devices 上 NOT NULL 的列（真实 DDL 里是 created_at）漏一个就是 IntegrityError，
# 而这句话是 Core 启动迁移 M2（把 0.6.1 的旧设备绑给 mem_owner）和邀请兑换（T-112）的必经之路：
# 一句崩掉，整个 Core 起不来 / 邀请兑换不了。
#
# 这里用**真实的 0.6.1 DDL**建库（core/src/pam/store/db.py 在 v0.6.1-beta.5 的历史版本原样抄下来），
# 插几条带 NOT NULL 列的老设备，然后用当前代码打开（DB 构造 = 真升级路径）→ M1/M2 → 两种 bind_devices_member。
# 另有一条把 NOT NULL 列加严的变体（platform / device_family / state 都 NOT NULL 且无默认值）：
# 那不是 0.6.1 的样子，是用来证明「列清单不再手写、NOT NULL 列一定有值」的，升级过 / 改过的库也吃得下。
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pam.identity.auth import bind_devices_member
from pam.store.db import DB
from pam.team import store as team_store

# 0.6.1 的 devices（tag v0.6.1-beta.5 的 core/src/pam/store/db.py，第 265-269 行，原样抄；那时还没有 member_id）
DEVICES_DDL_061 = """
CREATE TABLE IF NOT EXISTS devices (
  node_id TEXT PRIMARY KEY, platform TEXT, device_family TEXT, display_name TEXT, custom_name TEXT,
  last_seen_at REAL, removed_at REAL, created_at REAL NOT NULL,
  build TEXT, route TEXT, seen_route TEXT, connected_at REAL, approved_by TEXT, approved_at REAL, approved_route TEXT);
"""


def legacy_db(path: Path, ddl: str = DEVICES_DDL_061, rows: tuple[tuple, ...] = ()) -> Path:
    """建一个 0.6.1 形状的老库：只有 devices（+ 几条老设备行），其余表都没有 —— 真正的老库就这样。
    用裸 sqlite3 写，不经过 DB（DB 一构造就会跑当前 SCHEMA，那就不是老库了）。"""
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(ddl)
        for sql, args in rows:
            conn.execute(sql, args)
        conn.commit()
    finally:
        conn.close()
    return path


def not_null_cols(db) -> list[tuple[str, str]]:
    """devices 上 NOT NULL 又没默认值的列（= 手写 INSERT 漏一个就炸的那些）。"""
    return [(c["name"], c["dflt_value"]) for c in db.all("PRAGMA table_info('devices')") if c["notnull"] and c["dflt_value"] is None]


def insert_legacy_device(db, node: str, platform: str, at: float) -> None:
    """按 0.6.1 的列写一条老设备：created_at NOT NULL 一定给，其余按当年登录 / 上报的样子填。"""
    with db.write() as c:
        c.execute("INSERT INTO devices(node_id, platform, device_family, display_name, last_seen_at, created_at)"
                  " VALUES(?,?,?,?,?,?)", (node, platform, "phone" if platform == "android" else "computer", "旧设备", at, at))


@pytest.fixture
def db(tmp_path):
    d = DB(tmp_path / "pam.db")
    yield d
    d.close()


# ---------------------------------------------------------------- 1. 真实 0.6.1 老库

def test_migrate_legacy_061_devices_table_with_not_null_cols(tmp_path):
    """0.6.1 真实 DDL + 多条设备 → 当前代码打开 → M1/M2 → bind_devices_member(node_id=None) + (node_id="new_dev")：0 异常。

    断言的是四件事：
      ① 老库的 devices 建表是 0.6.1 那份（升级路径是真的，不是拿新库冒充）；
      ② NOT NULL 列就是 created_at（真实的 0.6.1 DDL 只有这一列；node_id 作为 PK 也非空，但它是主键、由绑定方给）；
      ③ M2 之后老设备全绑 mem_owner，一台不漏；
      ④ 给 node_id 的那条（邀请兑换）在老库上把新设备写进去 —— NOT NULL 列有值、列数够。"""
    rows = tuple(
        ("INSERT INTO devices(node_id, platform, device_family, display_name, last_seen_at, created_at)"
         " VALUES(?,?,?,?,?,?)", (node, platform, fam, name, at, at))
        for node, platform, fam, name, at in (
            ("dev_android_old", "android", "phone", "旧安卓", 1.0),
            ("dev_mac_old", "macos", "computer", "旧 Mac", 2.0),
            ("dev_web_old", "web", "computer", "网页端", 3.0),
        )
    )
    path = legacy_db(tmp_path / "legacy.db", rows=rows)

    # ① 老库真的是 0.6.1 的形状：devices 在、没有 member_id、NOT NULL 只有 created_at
    raw = sqlite3.connect(str(path))
    try:
        tables = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        cols = {r[1]: (r[2], r[3], r[4]) for r in raw.execute("PRAGMA table_info(devices)").fetchall()}
        assert [r[0] for r in raw.execute("SELECT node_id FROM devices ORDER BY node_id").fetchall()] == [
            "dev_android_old", "dev_mac_old", "dev_web_old"]
    finally:
        raw.close()
    assert tables == {"devices"}  # 真老库：除了 devices 什么都没有
    assert "member_id" not in cols
    assert [name for name, (_t, notnull, dflt) in cols.items() if notnull and dflt is None] == ["created_at"]  # ② 见报告

    # 升级路径：当前代码打开老库（DB 构造 = 线上升级时那一步），再把团队表 / 补列 / M1 / M2 跑一遍
    legacy = DB(path)
    try:
        assert not_null_cols(legacy) == [("created_at", None)]
        team_store.ensure_schema(legacy)  # M1 + M2（M2 里调的就是 bind_devices_member(c, None)）
        assert "member_id" in {c["name"] for c in legacy.all("PRAGMA table_info('devices')")}

        # ③ 老设备全绑 mem_owner，一台不漏（含升级后才补列的那些行）
        for node in ("dev_android_old", "dev_mac_old", "dev_web_old"):
            row = legacy.one("SELECT member_id, created_at FROM devices WHERE node_id=?", (node,))
            assert row is not None and row["member_id"] == team_store.OWNER_MEMBER_ID, node
            assert row["created_at"] is not None  # NOT NULL 列的老值没被升级动过
        assert legacy.one("SELECT COUNT(*) AS n FROM devices WHERE member_id IS NULL")["n"] == 0

        # M2 再跑一次：幂等，0 异常，不会把已经绑好的拉回来
        assert team_store.bind_devices_member_in(legacy) == 0
        assert legacy.one("SELECT COUNT(*) AS n FROM devices")["n"] == 3

        # ④ 邀请兑换那条路：设备行还不存在就顺手建（手写三列 INSERT 在这里最容易漏 NOT NULL 列）
        with legacy.write() as c:
            assert bind_devices_member(c, "mem_owner", "new_dev") == 1
        row = legacy.one("SELECT * FROM devices WHERE node_id=?", ("new_dev",))
        assert row is not None
        assert row["member_id"] == "mem_owner"
        assert row["created_at"] is not None and row["created_at"] > 0  # NOT NULL 的列有值
        # 老库上的 NOT NULL 列（真实 0.6.1 就是 created_at 这一个）一个都没缺值：不是靠「刚好填了三列」蒙过去的
        for col, _dflt in not_null_cols(legacy):
            assert row[col] is not None, col
        # 认识的列给默认空串（还没登录过），可空列留 NULL —— 0.6.1 的语义不变
        assert row["platform"] == "" and row["display_name"] == "" and row["device_family"] == ""
        assert row["removed_at"] is None and row["last_seen_at"] is None

        # 同一台再来一次（设备后续登录 / 重复兑换）：只改 member_id，不重复建行、不炸
        with legacy.write() as c:
            assert bind_devices_member(c, "mem_owner", "new_dev") == 1
        assert legacy.one("SELECT COUNT(*) AS n FROM devices WHERE node_id=?", ("new_dev",))["n"] == 1
        # 老设备上再绑一次：走 UPDATE 那条路，不给 member_id 之外的东西添乱
        with legacy.write() as c:
            assert bind_devices_member(c, "mem_other", "dev_mac_old") == 1
        assert legacy.one("SELECT member_id, platform FROM devices WHERE node_id=?", ("dev_mac_old",))["member_id"] == "mem_other"
        assert legacy.one("SELECT platform FROM devices WHERE node_id=?", ("dev_mac_old",))["platform"] == "macos"
    finally:
        legacy.close()


# ---------------------------------------------------------------- 2. NOT NULL 列加严的变体

def test_bind_devices_member_fills_extra_not_null_columns(tmp_path):
    """升级过 / 被人改过的 devices：platform、device_family、state 都是 NOT NULL 且没默认值。
    手写的三列 INSERT 在这里必炸（NOT NULL constraint failed: devices.platform），新的建行路径按实际列 + 类型默认值写，0 异常。
    （这一步只证明「列清单不再手写、NOT NULL 列一定有值」，不是在说 0.6.1 长这样。）"""
    ddl = """
    CREATE TABLE IF NOT EXISTS devices (
      node_id TEXT PRIMARY KEY, platform TEXT NOT NULL, device_family TEXT NOT NULL,
      display_name TEXT, custom_name TEXT, last_seen_at REAL, removed_at REAL, created_at REAL NOT NULL,
      state TEXT NOT NULL, seen_count INTEGER NOT NULL, score REAL NOT NULL, blob BLOB NOT NULL,
      build TEXT, route TEXT, seen_route TEXT, connected_at REAL, approved_by TEXT, approved_at REAL, approved_route TEXT);
    """
    rows = (("INSERT INTO devices(node_id, platform, device_family, display_name, created_at, state, seen_count, score, blob)"
             " VALUES(?,?,?,?,?,?,?,?,?)", ("dev_strict", "android", "phone", "老设备", 1.0, "ok", 3, 0.5, b"x")),)
    path = legacy_db(tmp_path / "strict.db", ddl=ddl, rows=rows)
    legacy = DB(path)
    try:
        team_store.ensure_schema(legacy)  # M1/M2 要先把 member_id 补上，再绑老设备
        assert legacy.one("SELECT member_id FROM devices WHERE node_id='dev_strict'")["member_id"] == team_store.OWNER_MEMBER_ID

        with legacy.write() as c:
            assert bind_devices_member(c, "mem_owner", "dev_new_strict") == 1
        row = legacy.one("SELECT * FROM devices WHERE node_id='dev_new_strict'")
        assert row["member_id"] == "mem_owner"
        assert row["created_at"] is not None  # NOT NULL + 无默认值
        assert row["platform"] == "" and row["state"] == ""  # TEXT NOT NULL
        assert row["seen_count"] == 0 and row["score"] == 0.0 and row["blob"] == b""  # INTEGER / REAL / BLOB NOT NULL
        strict = [c["name"] for c in legacy.all("PRAGMA table_info('devices')") if c["notnull"]]
        assert strict and all(row[name] is not None for name in strict), strict  # 一个 NOT NULL 列都没缺值
    finally:
        legacy.close()
