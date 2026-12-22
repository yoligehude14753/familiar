# 库里存着的 JSON 被截断时（2026-12-10 ds 线跑批：world 种子把 messages.meta 砍在 150 / 80 字，6232 行成了半个 JSON），
# 读路径按「这一行没有这个键」降级，不把 sqlite3.OperationalError: malformed JSON 冒成 turn error
# （V2-C03 / V2-C04 / V2-E07 三条被记成环境错误的那一条）。
# 合法 JSON 的行为一点不变：json_valid 为真时 CASE 走的就是原来那句 json_extract。
# 跑：uv run pytest tests/test_json_robustness.py
import json
import logging
import time

from pam import session_tools
from pam.base import jsonx
from pam.chat import sessions
from pam.phone import phone_card

# 真片段：world_base.db 里 messages.meta 被 seed 的 caps 截断后的样子（80 / 150 字，正好半个对象）
TRUNC_META_80 = '{"model": "qwen3.8-flash-next-gyro-gyro-s", "model_source": {"id": "platform", "'
TRUNC_META_150 = ('{"model": "qwen3.8-flash-next-gyro-gyro-s", "model_source": {"id": "platform", "kind": "platform",'
                  ' "name": "平台模型", "paid": false}, "step": 1, "origin"')
# 同一个种子的 tool_calls 也砍过（400 字 cap）：arguments 是半个 JSON 字符串
TRUNC_TOOL_CALLS = '[{"id": "call_1", "type": "function", "function": {"name": "phone.use", "arguments": "{\\"goal\\": \\"打开美团'
GOOD_META = json.dumps({"model": "qwen3.8-flash-next-gyro-gyro-s", "step": 2, "origin": "proactive"}, ensure_ascii=False)


def put_msg(app, mid, role, content, meta="{}", tool_calls=None, created_at=None):
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,tool_calls,tool_call_id,name,meta,created_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?)", (mid, "main", role, content, tool_calls, None, None, meta, created_at or time.time()))
    return mid


# ---------- ① 截断 / 坏 JSON：降级，不抛 ----------

def test_sql_meta_degrades_truncated_json(app):
    """jsonx.sql_meta 对截断的行给 NULL（等于这一行没有这个键）；合法 JSON 与 json_extract 逐字相同。"""
    put_msg(app, "msg_bad80", "assistant", "显卡 降价 盯着", TRUNC_META_80)
    put_msg(app, "msg_bad150", "user", "太原 出发提醒", TRUNC_META_150)
    put_msg(app, "msg_good", "assistant", "好的", GOOD_META)
    def one(mid, path):
        return app.db.one(f"SELECT {jsonx.sql_meta('meta', path)} AS v FROM messages WHERE message_id=?", (mid,))["v"]

    assert one("msg_bad80", "$.hidden") is None
    assert one("msg_bad150", "$.origin") is None
    assert one("msg_good", "$.origin") == "proactive"
    assert json.loads(GOOD_META)["step"] == 2


def test_chat_read_survives_truncated_meta(app):
    """chat.read 带上搜索词时 SQL 会对候选行求 json_extract(meta,'$.hidden')：以前撞上截断行就抛 malformed JSON（冒成 turn error）。
    现在读坏的行照「没有 meta」算——可见、内容照常读回来。"""
    put_msg(app, "msg_bad", "assistant", "那个卡的价格我盯着", TRUNC_META_80, created_at=1000.0)
    put_msg(app, "msg_good", "user", "那个卡的价格你帮我盯着点", created_at=2000.0)
    out = session_tools_asyncio_run(session_tools._read_messages_enhanced(app, None, {"session_id": "main", "query": "卡"}))
    assert [m["message_id"] for m in out["messages"]] == ["msg_bad", "msg_good"]  # 按时间正序


def test_chat_list_survives_truncated_meta(app):
    """chat.list 的未读数子查询（_UNREAD_SQL）同样对整会话的 meta 求 json_extract：读坏的行按未读算。"""
    put_msg(app, "msg_bad", "assistant", "还没看", TRUNC_META_150)
    rows = sessions.list_rows(app)
    main = [r for r in rows if r["session_id"] == "main"][0]
    assert main["unread"] >= 1


def test_phone_card_reconcile_skips_truncated_meta(app, caplog):
    """手机任务卡对账（证据里的栈：phone_card.py reconcile 的 json_extract(meta,'$.phone.state')）撞上截断行时跳过那张卡，
    记一行 warning，不抛；也不动别的行。"""
    put_msg(app, "msg_bad", "tool", "手机任务卡", TRUNC_META_80)
    with caplog.at_level(logging.WARNING, logger="pam.phone_card"):
        assert phone_card.reconcile(app, force=True) == 0
    assert app.db.one("SELECT meta FROM messages WHERE message_id='msg_bad'")["meta"] == TRUNC_META_80  # 读不了的行原样留着


def test_phone_card_reconcile_still_fixes_open_card(app):
    """合法 JSON 的老行为不变：卡上还画着进行中、账上早已结束 → 照账收成终态（返回收了几张）。"""
    from pam.phone import phone_tasks

    phone_tasks.record(app, "prun_round_json", "phone-1", "main", "chat", "打开美团", "美团")
    phone_tasks.update(app, "prun_round_json", status="failed", outcome="failed", message="没做成")
    app.session_store.add_message("main", "tool", "", meta={"phone": {"run_id": "prun_round_json", "state": "working", "ended": False,
                                                                    "title": "打开美团", "started_ms": 1, "steps": []}})
    assert phone_card.reconcile(app, force=True) == 1
    card = json.loads(app.db.one("SELECT meta FROM messages WHERE role='tool'")["meta"])["phone"]
    assert card["state"] == "not_done" and card["ended"] is True


def test_truncated_tool_calls_keeps_message_readable(app):
    """tool_calls 列也被同一个 cap 砍过：读回这条消息不能因为 tool_calls 是半个 JSON 就整条读不出来。"""
    put_msg(app, "msg_tc", "assistant", "我看看手机上怎么走", TRUNC_META_150, tool_calls=TRUNC_TOOL_CALLS)
    out = session_tools_asyncio_run(session_tools._read_messages_enhanced(app, None, {"session_id": "main"}))
    assert [m["message_id"] for m in out["messages"]] == ["msg_tc"]


def test_valid_meta_unchanged_hidden_still_filtered(app):
    """合法 JSON 的读取行为零变化：meta.hidden=true 的消息照旧不进 chat.read。"""
    put_msg(app, "msg_hidden", "assistant", "内部说明", json.dumps({"hidden": True}, ensure_ascii=False))
    put_msg(app, "msg_visible", "user", "看得见的话")
    out = session_tools_asyncio_run(session_tools._read_messages_enhanced(app, None, {"session_id": "main"}))
    assert [m["message_id"] for m in out["messages"]] == ["msg_visible"]


def test_last_user_text_survives_truncated_meta(app):
    """手机任务选 App 时读「他最近一句可见的话」（session_store.last_user_text）：截断的 meta 在 json.loads 处抛 JSONDecodeError
    （跑批日志里 char 150 那条），按「没写 hidden」算，把那句话读出来。"""
    from pam.chat import session_store

    put_msg(app, "msg_said", "user", "打开美团，复购上次的桶装水", TRUNC_META_150, created_at=2000.0)
    assert session_store.last_user_text(app.db, "main") == "打开美团，复购上次的桶装水"


def test_loads_obj_tolerates_truncated():
    """Python 侧读自己存的 JSON 字段的老入口：截断的行给默认值，不抛（char 150 的 JSONDecodeError 也走这条）。"""
    assert jsonx.loads_obj(TRUNC_META_150, {}) == {}
    assert jsonx.loads_obj(GOOD_META, {})["step"] == 2


def session_tools_asyncio_run(coro):
    """chat.read 是 async handler；测试里同步地跑完它（不用 asyncio.run，夹具里已经有事件循环）。"""
    import asyncio

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()
