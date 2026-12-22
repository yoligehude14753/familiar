# 日记的输入：某天 [start, end) 内的对话消息。宿主应用实现 MessageSource 即可接入。
# 自带：ListSource（内存/测试）、PamSource（读 personal-ai-muse 的 pam.db messages 表，只读）。
# 消息统一成 {"role": "user"|"assistant", "content": str, "ts": float(epoch 秒)}。
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Protocol


class MessageSource(Protocol):
    def messages_between(self, start: float, end: float) -> list[dict]: ...


class ListSource:
    def __init__(self, messages: list[dict]):
        self.messages = messages

    def messages_between(self, start: float, end: float) -> list[dict]:
        return [m for m in self.messages if start <= m["ts"] < end]


class PamSource:
    """只取用户本人说话的会话（kinds，默认主聊天和旁聊）里 user/assistant 的文本消息；工具消息、空内容、隐藏消息不进日记（用户让 Familiar 忘掉的行在遗忘时已从消息正文里删掉）。
    定时任务、目标推进、子 agent 这些会话里 role=user 的是程序给的任务说明，主聊天里也有程序插的隐藏消息（meta.hidden：
    后台结果交回、压缩摘要），都不是他说的话。kinds=None 不按会话类型筛；库里没有 sessions 表时也不筛。"""

    def __init__(self, db_path: str | Path, kinds: tuple[str, ...] | None = ("main", "side")):
        self.db_path = str(db_path)
        self.kinds = kinds

    def messages_between(self, start: float, end: float) -> list[dict]:
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(messages)")}
            where, args = "", [start, end]
            if "meta" in cols:
                where += " AND NOT COALESCE(json_extract(m.meta, '$.hidden'), 0)"
            if self.kinds and conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone():
                where += f" AND m.session_id IN (SELECT session_id FROM sessions WHERE kind IN ({','.join('?' * len(self.kinds))}))"
                args += list(self.kinds)
            rows = conn.execute(
                "SELECT m.role, m.content, m.created_at FROM messages m WHERE m.role IN ('user','assistant') "
                f"AND m.content != '' AND m.created_at >= ? AND m.created_at < ?{where} ORDER BY m.created_at", args,
            ).fetchall()
        finally:
            conn.close()
        return [{"role": r, "content": c, "ts": t} for r, c, t in rows]
