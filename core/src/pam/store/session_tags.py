# 测试 / 探针 / 调试会话的标记判断（D-TST-04）：标记统一放在 sessions.context.origin_kind 一个字段。
# 用法：untagged_sql(alias) 拼进 WHERE；is_tagged_session(db, session_id) 判断单个会话。
# 依赖：只读 sessions 表，不 import 任何业务模块；chat / mem / hybrid / datalife 都从这里取，不再互相向上 import。
from __future__ import annotations


def untagged_sql(alias: str = "s") -> str:
    """不是测试 / 探针 / 调试会话（context.origin_kind 为空）。"""
    return f"COALESCE(json_extract({alias}.context,'$.origin_kind'),'')=''"


def is_tagged_session(db, session_id: str | None) -> bool:
    return bool(session_id and db.one(f"SELECT 1 FROM sessions s WHERE session_id=? AND NOT ({untagged_sql()})", (session_id,)))
