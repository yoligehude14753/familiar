# W04 · Familiar 自己的 pam.db 解析器单测（CONTRACT-v4.2 §6.3 + §1.2 / §1.3 / §1.4）。
# 纪律：全部用 tmp_path 造同构库，绝不读真实 $HOME / 真实 pam.db；期望值都是精确整数。
# 覆盖：多 session 拆全 · user_texts 只取用户主对话且 ≤8 条 · 逐轮切片与 I1 · 单轮超阈值 I3 / 多轮不超 I4 ·
#       显式占位模型整轮跳过 / 空模型名回落会话模型照记 · 列名差异容错 · 缺表 / 坏库 / 库不存在 → [] ·
#       year 过滤 · 只读打开不改库 · 数据目录规则。
from __future__ import annotations

import hashlib
import inspect
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.annual_report import pricing
from pam.annual_report.parsers import familiar
from pam.annual_report.types import USER_TEXT_CAP, USER_TEXT_MAX, usage_of

UTC = timezone.utc
SOURCE = SimpleNamespace(id="familiar", agent="familiar")


def _ts(year: int, month: int = 6, day: int = 15, hour: int = 12) -> float:
    """统一的时间口径：年年都不落在 1-1 / 12-31 边界上，系统时区怎么变都还是同一年。"""
    return datetime(year, month, day, hour, tzinfo=UTC).timestamp()


# ---------------------------------------------------------------- 同构库夹具

# 新版 Familiar 的表结构（store/db.py 的 SCHEMA）：usage 带 source / estimated / tier，artifacts 带 deleted。
SCHEMA = {
    "sessions": """
        CREATE TABLE sessions (session_id TEXT PRIMARY KEY, kind TEXT NOT NULL DEFAULT 'main', title TEXT,
            parent_id TEXT, context TEXT NOT NULL DEFAULT '{}', summary TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL, updated_at REAL NOT NULL, depth INTEGER NOT NULL DEFAULT 0)""",
    "messages": """
        CREATE TABLE messages (message_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL,
            content TEXT NOT NULL DEFAULT '', meta TEXT NOT NULL DEFAULT '{}', compacted INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL, updated_at REAL NOT NULL DEFAULT 0)""",
    "usage": """
        CREATE TABLE usage (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, model TEXT,
            prompt_tokens INTEGER, completion_tokens INTEGER, ts REAL, source TEXT, estimated INTEGER,
            tier INTEGER)""",
    "artifacts": """
        CREATE TABLE artifacts (artifact_id TEXT PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL,
            path TEXT NOT NULL, session_id TEXT, deleted INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL)""",
}

# 老库结构：usage 只有 7 列（没有 source / estimated / tier），artifacts 没有 deleted，messages 叫 body 不叫 content。
OLD_SCHEMA = {
    "sessions": SCHEMA["sessions"],
    "messages": """
        CREATE TABLE messages (message_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL,
            body TEXT NOT NULL DEFAULT '', meta TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL)""",
    "usage": """
        CREATE TABLE usage (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, model TEXT,
            prompt_tokens INTEGER, completion_tokens INTEGER, ts REAL)""",
    "artifacts": """
        CREATE TABLE artifacts (artifact_id TEXT PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL,
            path TEXT NOT NULL, session_id TEXT, created_at REAL NOT NULL)""",
}

# 列名整批换了写法的库：usage 用 input_tokens / output_tokens / created_at，且没有 role 列。
RENAMED_SCHEMA = {
    **SCHEMA,
    "messages": SCHEMA["messages"].replace("content TEXT", "text TEXT"),
    "usage": """
        CREATE TABLE usage (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, model TEXT,
            input_tokens INTEGER, output_tokens INTEGER, created_at REAL)""",
}


def _build(path: Path, *, sessions, messages, usage, artifacts=(), schema=None) -> Path:
    """造一个最小同构 pam.db：sessions / messages / usage 三表 + （可选）artifacts。

    sessions: [(session_id, created_at, updated_at)]
    messages: [(message_id, session_id, role, content, created_at, meta_json)]
    usage:    [(session_id, role, model, prompt, completion, ts)]
    artifacts:[(artifact_id, session_id, created_at, deleted)]
    """
    ddl = SCHEMA if schema is None else schema
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    try:
        for name, sql in ddl.items():
            con.execute(sql)
        for sid, created, updated in sessions:
            if "kind" in ddl["sessions"]:
                con.execute("insert into sessions (session_id, created_at, updated_at) values (?, ?, ?)",
                            (sid, created, updated))
            else:
                con.execute("insert into sessions (session_id, created_at, updated_at) values (?, ?, ?)",
                            (sid, created, updated))
        # 正文列名按**实际建出来的表**取（新库 content、换名库 text、老库 body），别只看 DDL 文本里的字面量
        mnames = [str(r[1]) for r in con.execute("pragma table_info(messages)")]
        body_col = next((c for c in ("content", "body", "text") if c in mnames), "content")
        for mid, sid, role, content, created, meta in messages:
            con.execute(f"insert into messages (message_id, session_id, role, {body_col}, meta, created_at)"
                        " values (?, ?, ?, ?, ?, ?)", (mid, sid, role, content, meta, created))
        ucols = "pragma table_info(usage)"
        names = [str(r[1]) for r in con.execute(ucols)]
        in_col = "prompt_tokens" if "prompt_tokens" in names else "input_tokens"
        out_col = "completion_tokens" if "completion_tokens" in names else "output_tokens"
        ts_col = "ts" if "ts" in names else "created_at"
        for sid, role, model, prompt, completion, ts in usage:
            cols, vals = ["session_id", "model", in_col, out_col, ts_col], [sid, model, prompt, completion, ts]
            if "role" in names:
                cols.insert(1, "role")
                vals.insert(1, role)
            con.execute(f"insert into usage ({', '.join(cols)}) values ({', '.join('?' * len(cols))})", vals)
        for aid, sid, created, deleted in artifacts:
            if "deleted" in [str(r[1]) for r in con.execute("pragma table_info(artifacts)")]:
                con.execute("insert into artifacts (artifact_id, title, kind, path, session_id, deleted, created_at)"
                            " values (?, ?, ?, ?, ?, ?, ?)", (aid, "产物", "file", "outputs/a.txt", sid, deleted, created))
            else:
                con.execute("insert into artifacts (artifact_id, title, kind, path, session_id, created_at)"
                            " values (?, ?, ?, ?, ?, ?)", (aid, "产物", "file", "outputs/a.txt", sid, created))
        con.commit()
    finally:
        con.close()
    return path


def _plain(path: Path) -> Path:
    """只有一个 session、一条用户原话、一轮 usage 的最小库（其余用例在这上面加料）。"""
    return _build(
        path,
        sessions=[("ses_a", _ts(2026, 3, 1), _ts(2026, 3, 2))],
        messages=[("msg_a1", "ses_a", "user", "帮我看看这个报错", _ts(2026, 3, 1, 10), "{}")],
        usage=[("ses_a", "chat", "claude-sonnet-4-5", 1200, 340, _ts(2026, 3, 1, 10))],
    )


# ---------------------------------------------------------------- 形状 / 签名


def test_parse_signature_matches_other_handlers(tmp_path):
    """契约 §1.2：与其它 handler 完全同签名 `parse(source, path, *, year, tz=None)`。"""
    params = inspect.signature(familiar.parse).parameters
    assert list(params) == ["source", "path", "year", "tz"]
    assert params["year"].kind is inspect.Parameter.KEYWORD_ONLY
    assert params["tz"].kind is inspect.Parameter.KEYWORD_ONLY
    assert params["tz"].default is None

    got = familiar.parse(SOURCE, _plain(tmp_path / "pam.db"), year=2026)
    assert isinstance(got, list) and len(got) == 1
    session = got[0]
    assert session.source == "familiar" and session.agent == "familiar"
    assert session.human is True
    assert session.long_context is False  # §1.3.2：整场不再有长上下文结论
    assert session.estimated is False


def test_parse_returns_list_not_single_session(tmp_path):
    """§1.2：SQLite 源必须逐 session 返回完整列表，不许把整库压成 1 条。"""
    db = _build(
        tmp_path / "pam.db",
        sessions=[("ses_a", _ts(2026, 2, 1), _ts(2026, 2, 2)),
                  ("ses_b", _ts(2026, 4, 1), _ts(2026, 4, 3)),
                  ("ses_c", _ts(2026, 5, 1), _ts(2026, 5, 3))],
        messages=[("m1", "ses_a", "user", "第一场", _ts(2026, 2, 1), "{}"),
                  ("m2", "ses_b", "user", "第二场", _ts(2026, 4, 1), "{}"),
                  ("m3", "ses_c", "user", "第三场", _ts(2026, 5, 1), "{}")],
        usage=[("ses_a", "chat", "claude-sonnet-4-5", 100, 10, _ts(2026, 2, 1)),
               ("ses_b", "chat", "claude-sonnet-4-5", 200, 20, _ts(2026, 4, 1)),
               ("ses_b", "chat", "claude-sonnet-4-5", 300, 30, _ts(2026, 4, 2)),
               ("ses_c", "chat", "gpt-5", 400, 40, _ts(2026, 5, 1))],
    )
    got = familiar.parse(SOURCE, db, year=2026)
    assert [s.session_id for s in got] == ["ses_a", "ses_b", "ses_c"]
    assert [s.usage.total for s in got] == [110, 550, 440]
    assert [len(s.slices) for s in got] == [1, 2, 1]
    assert got[1].started_at == _ts(2026, 4, 1) and got[1].ended_at == _ts(2026, 4, 2)


def test_session_path_has_no_absolute_machine_path(tmp_path):
    """一个库对应 N 条 session：path 用「库名#会话」当身份，绝不把本机绝对路径写进每条 Session。"""
    got = familiar.parse(SOURCE, _plain(tmp_path / "pam.db"), year=2026)
    assert got[0].path == "pam.db#ses_a"
    assert not os.path.isabs(got[0].path) and str(tmp_path) not in got[0].path


# ---------------------------------------------------------------- 用户原话（§6.3）


def test_user_texts_only_user_main_conversation(tmp_path):
    """只取 `role='user'` 的主对话原话：assistant / tool / system / hidden 合成提示都不算，且 ≤8 条 × ≤400 字。"""
    messages = [("m_user_%02d" % i, "ses_a", "user", "第 %d 句人话" % i, _ts(2026, 6, 1, 10 + i), "{}")
                for i in range(1, 13)]
    messages += [
        ("m_asst", "ses_a", "assistant", "助手的回答不算用户原话", _ts(2026, 6, 1, 9), "{}"),
        ("m_tool", "ses_a", "tool", '{"path": "skills/x/SKILL.md"}', _ts(2026, 6, 1, 9), "{}"),
        ("m_sys", "ses_a", "system", "系统提示词", _ts(2026, 6, 1, 9), "{}"),
        ("m_hidden", "ses_a", "user", "使用 skills/inspiration_x/SKILL.md 执行下面的公开示例。",
         _ts(2026, 6, 1, 8), '{"origin": "inspiration", "hidden": true}'),
        ("m_long", "ses_a", "user", "长" * (USER_TEXT_CAP * 3), _ts(2026, 6, 1, 13), "{}"),
        ("m_blank", "ses_a", "user", "   ", _ts(2026, 6, 1, 14), "{}"),
    ]
    usage = [("ses_a", "chat", "claude-sonnet-4-5", 100, 10, _ts(2026, 6, 1, 10))]
    db = _build(tmp_path / "pam.db",
                sessions=[("ses_a", _ts(2026, 6, 1), _ts(2026, 6, 2))],
                messages=messages, usage=usage)
    session = familiar.parse(SOURCE, db, year=2026)[0]

    assert len(session.user_texts) == USER_TEXT_MAX  # 12 条用户原话只留前 8 条
    assert session.user_texts[0] == "第 1 句人话"
    assert all(len(text) <= USER_TEXT_CAP for text in session.user_texts)
    assert "助手的回答不算用户原话" not in session.user_texts
    assert not any("SKILL.md" in text for text in session.user_texts)  # tool 行与 hidden 合成提示都进不来
    assert "系统提示词" not in session.user_texts
    # turns 只数真人消息（12 条用户原话 + 1 条超长 + hidden 不算 + 空白不算）
    assert session.turns == 13


def test_user_texts_clean_tags_and_cap_length(tmp_path):
    """原话走同一份清洗（去 <system-reminder> / 代码块 / 本机路径），超长截到 400 字。"""
    db = _build(
        tmp_path / "pam.db",
        sessions=[("ses_a", _ts(2026, 6, 1), _ts(2026, 6, 2))],
        messages=[("m1", "ses_a", "user", "<system-reminder>别忘了</system-reminder> 这行代码 ""\n```py\nx=1\n```\n帮我改",
                   _ts(2026, 6, 1, 10), "{}")],
        usage=[("ses_a", "chat", "claude-sonnet-4-5", 10, 1, _ts(2026, 6, 1, 10))],
    )
    text = familiar.parse(SOURCE, db, year=2026)[0].user_texts[0]
    assert "system-reminder" not in text and "```" not in text
    assert "帮我改" in text


# ---------------------------------------------------------------- 逐轮切片（§1.3 / I1）


def test_slices_per_round_and_i1(tmp_path):
    """每一轮 usage 一行 = 一片；`session.usage == usage_of(session.slices)`（I1）必须成立。"""
    usage = [("ses_a", "chat", "claude-sonnet-4-5", 1000, 100, _ts(2026, 6, 1, 9)),
             ("ses_a", "chat", "claude-sonnet-4-5", 2000, 200, _ts(2026, 6, 1, 10)),
             ("ses_a", "chat", "gpt-5.4", 3000, 300, _ts(2026, 6, 1, 11))]
    db = _build(tmp_path / "pam.db",
                sessions=[("ses_a", _ts(2026, 6, 1), _ts(2026, 6, 2))],
                messages=[("m1", "ses_a", "user", "三轮", _ts(2026, 6, 1, 9), "{}")],
                usage=usage)
    session = familiar.parse(SOURCE, db, year=2026)[0]

    assert len(session.slices) == 3
    assert session.usage == usage_of(session.slices)  # I1
    assert [s.model for s in session.slices] == ["claude-sonnet-4-5", "claude-sonnet-4-5", "gpt-5.4"]
    assert [s.usage.input for s in session.slices] == [1000, 2000, 3000]
    assert [s.usage.output for s in session.slices] == [100, 200, 300]
    assert session.usage.total == 6600
    assert session.model == "claude-sonnet-4-5"  # 出现次数最多的真实模型


def test_no_fabricated_cache_dimensions(tmp_path):
    """Familiar 的 usage 表没有缓存维度：cached_input / cache_write / reasoning 一律 0，绝不凭空编。"""
    db = _plain(tmp_path / "pam.db")
    session = familiar.parse(SOURCE, db, year=2026)[0]
    assert session.usage.cached_input == 0 and session.usage.cache_write == 0 and session.usage.reasoning == 0
    assert (session.usage.input, session.usage.output) == (1200, 340)


def test_single_round_over_threshold_is_long_context_i3(tmp_path):
    """I3：单轮 input + cached_input 超该模型阈值的那一片是真长上下文（Claude 阈值 200K，造 250K）。"""
    threshold = pricing.long_threshold("claude-sonnet-4-5")
    assert threshold == 200_000
    db = _build(
        tmp_path / "pam.db",
        sessions=[("ses_a", _ts(2026, 6, 1), _ts(2026, 6, 2))],
        messages=[("m1", "ses_a", "user", "读了 250K 上下文", _ts(2026, 6, 1, 9), "{}")],
        usage=[("ses_a", "chat", "claude-sonnet-4-5", 250_000, 800, _ts(2026, 6, 1, 9))],
    )
    session = familiar.parse(SOURCE, db, year=2026)[0]

    assert len(session.slices) == 1 and session.slices[0].long_context is True
    assert session.slices[0].usage.input + session.slices[0].usage.cached_input > threshold
    assert session.long_context is False  # 会话级永远是 False，判定只在切片上
    assert session.usage == usage_of(session.slices)


def test_many_small_rounds_never_long_context_i4(tmp_path):
    """I4：整场 240K、但每轮 8K 的长会话 → 0 条 long_context（2,144 场被乘 2 倍的根因）。"""
    usage = [("ses_a", "chat", "claude-sonnet-4-5", 8_000, 100, _ts(2026, 6, 1, 0) + i * 60)
             for i in range(30)]
    db = _build(tmp_path / "pam.db",
                sessions=[("ses_a", _ts(2026, 6, 1), _ts(2026, 6, 2))],
                messages=[("m1", "ses_a", "user", "三十轮小对话", _ts(2026, 6, 1, 0), "{}")],
                usage=usage)
    session = familiar.parse(SOURCE, db, year=2026)[0]

    assert len(session.slices) == 30
    assert session.usage.total == 30 * 8_100
    assert not any(s.long_context for s in session.slices)  # 每轮都 < 阈值
    assert session.usage == usage_of(session.slices)


def test_placeholder_model_rounds_are_skipped(tmp_path):
    """§1.3.3（2026-12 修订）：**只有显式占位** `<synthetic>` / `synthetic` / `unknown` 整轮不记账；
    空模型名不是占位 —— 回落会话主模型后照常记账（token 一分不丢）。"""
    usage = [("ses_a", "chat", "claude-sonnet-4-5", 1000, 100, _ts(2026, 6, 1, 9)),
             ("ses_a", "chat", "<synthetic>", 9000, 900, _ts(2026, 6, 1, 10)),
             ("ses_a", "chat", "synthetic", 9000, 900, _ts(2026, 6, 1, 11)),
             ("ses_a", "chat", "unknown", 9000, 900, _ts(2026, 6, 1, 12)),
             ("ses_a", "chat", "", 9000, 900, _ts(2026, 6, 1, 13))]
    db = _build(tmp_path / "pam.db",
                sessions=[("ses_a", _ts(2026, 6, 1), _ts(2026, 6, 2))],
                messages=[("m1", "ses_a", "user", "只有一轮是真模型", _ts(2026, 6, 1, 9), "{}")],
                usage=usage)
    session = familiar.parse(SOURCE, db, year=2026)[0]

    # 三行显式占位（各 9,900）整轮丢掉；空模型名那行回落会话主模型、照常进切片
    assert len(session.slices) == 2
    assert [s.model for s in session.slices] == ["claude-sonnet-4-5", "claude-sonnet-4-5"]
    assert [s.usage.total for s in session.slices] == [1100, 9900]
    assert session.usage.total == 1100 + 9900  # 占位轮次一分都不进
    assert session.usage == usage_of(session.slices)
    assert session.model == "claude-sonnet-4-5"


def test_empty_model_rounds_fall_back_to_session_model(tmp_path):
    """§1.3.3（修订）：空模型名回落会话主模型照常记账；会话级也没有就记 `model=""`（未知模型 0 价，token 不丢）。"""
    db = _build(tmp_path / "pam.db",
                sessions=[("ses_a", _ts(2026, 6, 1), _ts(2026, 6, 2))],
                messages=[("m1", "ses_a", "user", "空模型名也要记账", _ts(2026, 6, 1, 9), "{}")],
                usage=[("ses_a", "chat", "", 1000, 100, _ts(2026, 6, 1, 9)),
                       ("ses_a", "chat", "claude-sonnet-4-5", 2000, 200, _ts(2026, 6, 1, 10)),
                       ("ses_a", "chat", "", 3000, 300, _ts(2026, 6, 1, 11))])
    session = familiar.parse(SOURCE, db, year=2026)[0]
    assert len(session.slices) == 3  # 空名不构成丢账理由
    assert [s.model for s in session.slices] == ["claude-sonnet-4-5"] * 3  # 回落会话主模型
    assert session.usage.total == 6600 and session.usage == usage_of(session.slices)
    assert session.model == "claude-sonnet-4-5"

    # 整场都没有真模型名：照样记账，切片 model="" 交给下游按未知模型 0 价
    lonely = _build(tmp_path / "lonely.db",
                    sessions=[("ses_b", _ts(2026, 6, 1), _ts(2026, 6, 2))],
                    messages=[("m1", "ses_b", "user", "一句都没写模型", _ts(2026, 6, 1, 9), "{}")],
                    usage=[("ses_b", "chat", "", 500, 50, _ts(2026, 6, 1, 9))])
    got = familiar.parse(SOURCE, lonely, year=2026)[0]
    assert [s.model for s in got.slices] == [""]
    assert got.usage.total == 550 and got.usage == usage_of(got.slices)
    assert got.model == ""


def test_all_placeholder_rounds_leave_empty_slices(tmp_path):
    """全是占位模型：Session 照出（有真实消息），但 slices 为空、usage 为 0，I1 依然成立。"""
    db = _build(tmp_path / "pam.db",
                sessions=[("ses_a", _ts(2026, 6, 1), _ts(2026, 6, 2))],
                messages=[("m1", "ses_a", "user", "只有一轮合成消息", _ts(2026, 6, 1, 9), "{}")],
                usage=[("ses_a", "chat", "<synthetic>", 9000, 900, _ts(2026, 6, 1, 9))])
    session = familiar.parse(SOURCE, db, year=2026)[0]

    assert session.slices == ()
    assert session.usage.total == 0
    assert session.usage == usage_of(session.slices)  # I1：0 == 0
    assert session.model == ""


# ---------------------------------------------------------------- year / 过滤


def test_year_filter_keeps_only_target_year(tmp_path):
    """year 是事件时间口径：2025 的行在 2026 的扫描里既不进四维、也不进 turns。"""
    usage = [("ses_a", "chat", "claude-sonnet-4-5", 1000, 100, _ts(2025, 6, 1, 9)),
             ("ses_a", "chat", "claude-sonnet-4-5", 2000, 200, _ts(2026, 6, 1, 9))]
    messages = [("m_2025", "ses_a", "user", "去年的问题", _ts(2025, 6, 1, 9), "{}"),
                ("m_2026", "ses_a", "user", "今年的问题", _ts(2026, 6, 1, 9), "{}")]
    db = _build(tmp_path / "pam.db",
                sessions=[("ses_a", _ts(2025, 6, 1), _ts(2026, 6, 2))],
                messages=messages, usage=usage)

    y2026 = familiar.parse(SOURCE, db, year=2026)
    assert len(y2026) == 1
    assert y2026[0].usage.total == 2200 and y2026[0].turns == 1
    assert y2026[0].user_texts == ["今年的问题"]
    assert y2026[0].started_at == _ts(2026, 6, 1, 9)

    y2025 = familiar.parse(SOURCE, db, year=2025)
    assert len(y2025) == 1
    assert y2025[0].usage.total == 1100 and y2025[0].turns == 1
    assert y2025[0].user_texts == ["去年的问题"]


def test_session_without_rows_in_year_is_not_emitted(tmp_path):
    """本年一条 usage、一条消息都没有的 session 不算「当年有效 Session」（同 sqlite.py 既有口径）。"""
    db = _build(tmp_path / "pam.db",
                sessions=[("ses_old", _ts(2024, 6, 1), _ts(2024, 6, 2))],
                messages=[("m1", "ses_old", "user", "前年的事", _ts(2024, 6, 1), "{}")],
                usage=[("ses_old", "chat", "claude-sonnet-4-5", 100, 10, _ts(2024, 6, 1))])
    assert familiar.parse(SOURCE, db, year=2026) == []
    assert len(familiar.parse(SOURCE, db, year=2024)) == 1


def test_usage_without_ts_falls_back_to_session_time(tmp_path):
    """行内没有 ts：用会话 created_at 判年（补时间不伪造用量）；连会话时间都没有就丢这一轮。"""
    db = _build(tmp_path / "pam.db",
                sessions=[("ses_a", _ts(2026, 6, 1), _ts(2026, 6, 2))],
                messages=[("m1", "ses_a", "user", "没有行内时间", _ts(2026, 6, 1, 9), "{}")],
                usage=[("ses_a", "chat", "claude-sonnet-4-5", 500, 50, None)])
    session = familiar.parse(SOURCE, db, year=2026)[0]
    assert session.usage.total == 550
    assert session.usage == usage_of(session.slices)


# ---------------------------------------------------------------- 脏输入：永不抛（I6）


@pytest.mark.parametrize("drop", ["sessions", "messages", "usage"])
def test_missing_table_returns_empty(tmp_path, drop):
    """缺表 → []（契约 §6.3）；只缺 artifacts 仍照常出结果（产物仅计数）。"""
    plain = _plain(tmp_path / "src.db")
    db = tmp_path / "pam.db"
    con = sqlite3.connect(str(db))
    try:
        keep = {name: sql for name, sql in SCHEMA.items() if name != drop}
        for sql in keep.values():
            con.execute(sql)
        con.commit()
        con.execute(f"attach database '{plain}' as src")
        for name in keep:
            con.execute(f"insert into {name} select * from src.{name}")
        con.commit()
    finally:
        con.close()

    assert familiar.parse(SOURCE, db, year=2026) == []


def test_missing_artifacts_table_still_parses(tmp_path):
    db = tmp_path / "pam.db"
    con = sqlite3.connect(str(db))
    try:
        for name in ("sessions", "messages", "usage"):
            con.execute(SCHEMA[name])
        con.execute("insert into sessions (session_id, created_at, updated_at) values ('ses_a', ?, ?)",
                    (_ts(2026, 6, 1), _ts(2026, 6, 2)))
        con.execute("insert into messages (message_id, session_id, role, content, created_at)"
                    " values ('m1', 'ses_a', 'user', ?, ?)", ("没有产物表也能跑", _ts(2026, 6, 1, 9)))
        con.execute("insert into usage (session_id, role, model, prompt_tokens, completion_tokens, ts)"
                    " values ('ses_a', 'chat', 'claude-sonnet-4-5', 10, 1, ?)", (_ts(2026, 6, 1, 9),))
        con.commit()
    finally:
        con.close()

    got = familiar.parse(SOURCE, db, year=2026)
    assert len(got) == 1 and got[0].usage.total == 11
    assert familiar.artifact_counts(db, year=2026) == {}


def test_broken_db_returns_empty(tmp_path):
    """不是数据库的字节 → []，不抛（坏库 / 半截文件 / 加密库都走这条）。"""
    bad = tmp_path / "pam.db"
    bad.write_bytes(b"SQLite format 3\x00" + b"\x00garbage" * 64)
    assert familiar.parse(SOURCE, bad, year=2026) == []
    assert familiar.artifact_counts(bad, year=2026) == {}


def test_missing_db_returns_empty(tmp_path):
    assert familiar.parse(SOURCE, tmp_path / "nope" / "pam.db", year=2026) == []


def test_empty_db_returns_empty(tmp_path):
    """空库（一张表都没有）→ []。"""
    empty = tmp_path / "pam.db"
    sqlite3.connect(str(empty)).close()
    assert familiar.parse(SOURCE, empty, year=2026) == []


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root 不吃文件权限")
def test_unreadable_db_returns_empty(tmp_path):
    """权限不足 → []，不抛。"""
    db = _plain(tmp_path / "pam.db")
    os.chmod(db, 0o000)
    try:
        assert familiar.parse(SOURCE, db, year=2026) == []
    finally:
        os.chmod(db, 0o644)


def test_read_only_open_does_not_touch_the_db(tmp_path):
    """只读姿态：解析前后库文件字节与 mtime 都不变，也不在原地留下 -wal / -shm。"""
    db = _plain(tmp_path / "pam.db")
    before = (db.stat().st_mtime_ns, hashlib.sha256(db.read_bytes()).hexdigest())
    familiar.parse(SOURCE, db, year=2026)
    after = (db.stat().st_mtime_ns, hashlib.sha256(db.read_bytes()).hexdigest())
    assert before == after
    assert not (tmp_path / "pam.db-wal").exists() and not (tmp_path / "pam.db-shm").exists()


# ---------------------------------------------------------------- 列名差异容错


def test_old_schema_without_extra_columns(tmp_path):
    """老库：usage 只有 7 列、artifacts 没有 deleted、messages 正文列叫 body —— 全部照常出数。"""
    db = _build(
        tmp_path / "pam.db",
        sessions=[("ses_a", _ts(2026, 6, 1), _ts(2026, 6, 2))],
        messages=[("m1", "ses_a", "user", "老库的一句人话", _ts(2026, 6, 1, 9), "{}")],
        usage=[("ses_a", "chat", "claude-sonnet-4-5", 700, 70, _ts(2026, 6, 1, 9))],
        artifacts=[("art_1", "ses_a", _ts(2026, 6, 1, 10), 0)],
        schema=OLD_SCHEMA,
    )
    got = familiar.parse(SOURCE, db, year=2026)
    assert len(got) == 1 and got[0].usage.total == 770 and got[0].user_texts == ["老库的一句人话"]
    assert familiar.artifact_counts(db, year=2026) == {"ses_a": 1}


def test_renamed_columns_are_tolerated(tmp_path):
    """列名整批换写法（input_tokens / output_tokens / created_at、没有 role 列）也认。"""
    db = _build(
        tmp_path / "pam.db",
        sessions=[("ses_a", _ts(2026, 6, 1), _ts(2026, 6, 2))],
        messages=[("m1", "ses_a", "user", "换列名也要能读", _ts(2026, 6, 1, 9), "{}")],
        usage=[("ses_a", "chat", "claude-sonnet-4-5", 900, 90, _ts(2026, 6, 1, 9))],
        schema=RENAMED_SCHEMA,
    )
    got = familiar.parse(SOURCE, db, year=2026)
    assert len(got) == 1 and got[0].usage.total == 990
    assert got[0].user_texts == ["换列名也要能读"]


# ---------------------------------------------------------------- artifacts（仅计数）


def test_artifact_counts_by_session_and_year(tmp_path):
    """产物只计数：按 session 分组、按年过滤、已删的不算，且不进 Session 字段。"""
    db = _build(
        tmp_path / "pam.db",
        sessions=[("ses_a", _ts(2026, 6, 1), _ts(2026, 6, 2)), ("ses_b", _ts(2026, 7, 1), _ts(2026, 7, 2))],
        messages=[("m1", "ses_a", "user", "第一场", _ts(2026, 6, 1), "{}")],
        usage=[("ses_a", "chat", "claude-sonnet-4-5", 10, 1, _ts(2026, 6, 1))],
        artifacts=[
            ("art_1", "ses_a", _ts(2026, 6, 1, 12), 0),
            ("art_2", "ses_a", _ts(2026, 6, 1, 13), 0),
            ("art_3", "ses_a", _ts(2026, 6, 1, 14), 1),  # 已删：不算
            ("art_4", "ses_b", _ts(2026, 7, 1, 12), 0),
            ("art_5", "ses_a", _ts(2025, 6, 1, 12), 0),  # 去年：不算
        ],
    )
    assert familiar.artifact_counts(db, year=2026) == {"ses_a": 2, "ses_b": 1}
    assert familiar.artifact_counts(db, year=2025) == {"ses_a": 1}
    assert not hasattr(familiar.parse(SOURCE, db, year=2026)[0], "artifacts")


# ---------------------------------------------------------------- 默认路径（数据目录规则）


def test_default_db_path_follows_familiar_data_dir(tmp_path, monkeypatch):
    """默认路径走 Familiar 自己的数据目录规则（PAM_HOME / ~/.pam），不硬编码任何绝对路径。"""
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "home"))
    assert familiar.default_db_path() == tmp_path / "home" / "pam.db"

    db = _plain(tmp_path / "home" / "pam.db")
    assert db.is_file()
    got = familiar.parse(SOURCE, None, year=2026)  # path=None 时落回默认数据目录
    assert len(got) == 1 and got[0].usage.total == 1540


def test_explicit_path_wins_over_default(tmp_path, monkeypatch):
    """path 参数给定时优先用它（哪怕 PAM_HOME 指向别处）。"""
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "home"))
    db = _plain(tmp_path / "elsewhere" / "pam.db")
    assert len(familiar.parse(SOURCE, db, year=2026)) == 1
    # 传目录也认：在目录里找 pam.db
    assert len(familiar.parse(SOURCE, db.parent, year=2026)) == 1
