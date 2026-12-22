"""测试夹具的灌库函数（FIX-02 §2.2：从 `pam.chat.session_store` 搬出来）。

Golden Case / 回归用例要把归档里的会话原文灌回 `sessions` / `messages` 才能跑采集管线。这两张表的**产品**写入口是
`pam.chat.session_store`，但「把夹具原文塞进库」只服务于测试，不该住在生产模块里——所以 SQL 原样搬到这里。

签名与 SQL 一字未改（迁移前后同一条语句、同一组参数顺序），调用方一律 `with db.write() as c: seed_*(c, ...)`
（灌库本身不开事务，跟随调用方的事务）。`eval/team` 的夹具复用同一份。
"""
from __future__ import annotations

import json


def seed_session_row(c, sid: str, *, kind: str = "main", title: str = "", parent_id=None,
                     context: dict | None = None, summary: str = "",
                     created_at: float = 0, updated_at: float = 0) -> None:
    c.execute(
        "INSERT INTO sessions(session_id, kind, title, parent_id, context, summary, created_at, updated_at)"
        " VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET"
        " title=excluded.title, context=excluded.context, summary=excluded.summary,"
        " updated_at=excluded.updated_at",
        (sid, kind, title, parent_id, json.dumps(context or {}, ensure_ascii=False), summary,
         created_at, updated_at))


def seed_message_row(c, message_id: str, sid: str, *, role: str, content: str,
                     tool_calls=None, name: str | None = None, created_at: float = 0) -> None:
    c.execute(
        "INSERT INTO messages(message_id, session_id, role, content, tool_calls, name, created_at)"
        " VALUES(?,?,?,?,?,?,?) ON CONFLICT(message_id) DO UPDATE SET"
        " content=excluded.content, tool_calls=excluded.tool_calls",
        (message_id, sid, role, content,
         json.dumps(tool_calls, ensure_ascii=False) if tool_calls is not None else None, name, created_at))


# 注入给 `group_core.fixture_io.seed_db(seeder=…)` 的两个入口（WP-02：生产模块不再有这两个函数，
# 夹具协议也从 `seed_*` 改名为 `session_row` / `message_row`，旧名保留给老测试继续用）。
session_row = seed_session_row
message_row = seed_message_row
