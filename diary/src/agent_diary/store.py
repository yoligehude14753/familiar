# 日记存储：SQLite，一个 owner 每天一篇（主键 owner+date），按日期倒序 + 游标分页。
# 用法：store = DiaryStore("diary.db"); store.upsert(owner, Diary(...)); store.list(owner, limit=30, cursor=None)
# 游标 = 上一页最后一篇的 date，下一页取 date < cursor（与 Today 的 nextCursor/hasMore 语义一致）。
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from .models import Diary

SCHEMA = """
CREATE TABLE IF NOT EXISTS diaries (
  owner TEXT NOT NULL, date TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
  diary TEXT NOT NULL, generated_at TEXT NOT NULL,
  PRIMARY KEY (owner, date));
"""

MAX_LIMIT = 90  # Today: limit 1..90


class DiaryStore:
    def __init__(self, path: str | Path):
        self._lock = threading.Lock()
        self._closed = False
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(diaries)")}
        if "auto" not in cols:  # 旧库补列：旧行按「不是到点自动写的」算（宁可不重写，也不覆盖他手动生成的那篇）
            with self._conn:
                self._conn.execute("ALTER TABLE diaries ADD COLUMN auto INTEGER NOT NULL DEFAULT 0")

    def upsert(self, owner: str, d: Diary, *, auto: bool = False) -> None:
        """auto：这篇是到点自动写的（不是手动生成）。只有自动写的、之后又有新对话，宿主才会在次日重写它。"""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO diaries(owner,date,title,diary,generated_at,auto) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(owner,date) DO UPDATE SET title=excluded.title, diary=excluded.diary, generated_at=excluded.generated_at, auto=excluded.auto",
                (owner, d.date, d.title, d.diary, d.generated_at, int(auto)),
            )

    def is_auto(self, owner: str, date: str) -> bool:
        r = self._conn.execute("SELECT auto FROM diaries WHERE owner=? AND date=?", (owner, date)).fetchone()
        return bool(r and r[0])

    def scrub(self, fn) -> int:
        """fn(text) -> 改过的 text：每篇的标题和正文过一遍，有变化的写回（宿主「忘掉」时清掉日记里的对应内容）。返回改了几篇。"""
        n = 0
        with self._lock, self._conn:
            for owner, date, title, diary in self._conn.execute("SELECT owner,date,title,diary FROM diaries").fetchall():
                t2, d2 = fn(title), fn(diary)
                if (t2, d2) != (title, diary):
                    self._conn.execute("UPDATE diaries SET title=?, diary=? WHERE owner=? AND date=?", (t2, d2, owner, date))
                    n += 1
        return n

    def get(self, owner: str, date: str) -> Diary | None:
        r = self._conn.execute(
            "SELECT date,diary,generated_at,title FROM diaries WHERE owner=? AND date=?", (owner, date)
        ).fetchone()
        return Diary(*r) if r else None

    def list(self, owner: str, limit: int = 30, cursor: str | None = None) -> tuple[list[Diary], str, bool, int]:
        """返回 (本页, nextCursor, hasMore, total)。"""
        limit = max(1, min(limit, MAX_LIMIT))
        q, args = "SELECT date,diary,generated_at,title FROM diaries WHERE owner=?", [owner]
        if cursor:
            q += " AND date < ?"
            args.append(cursor)
        rows = self._conn.execute(q + " ORDER BY date DESC LIMIT ?", (*args, limit + 1)).fetchall()
        items = [Diary(*r) for r in rows[:limit]]
        has_more = len(rows) > limit
        total = self._conn.execute("SELECT COUNT(*) FROM diaries WHERE owner=?", (owner,)).fetchone()[0]
        return items, (items[-1].date if has_more else ""), has_more, total

    def delete(self, owner: str, date: str) -> bool:
        with self._lock, self._conn:
            return self._conn.execute("DELETE FROM diaries WHERE owner=? AND date=?", (owner, date)).rowcount > 0

    def close(self) -> None:
        """关库（可重复调用）：把 WAL 并回主库再关连接。"""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                self._conn.close()
