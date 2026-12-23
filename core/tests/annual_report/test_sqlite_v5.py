# SQLite 三源（OpenCode / Cursor state.vscdb / Devin CLI）v5.0 单测：契约 v4.2 §1「多 Session + 逐轮 UsageSlice」。
# 夹具全部在 tmp_path 里现造（最小但结构真实），不读真实 $HOME、不写死本机路径。
# 覆盖：多 Session 拆全（旧实现的「1 库 = 1 Session」正是本轮的整改点）、每库 N 条独立 Session、
# 日期 / 项目 / 首句正确、逐轮切片与 usage_of 一致（I1）、超阈值单轮落 long_context（I3）、
# 整场大但每轮都小 → 0 条长上下文切片（I4）、流式重复行只收一份（I5）、缺表 / 脏行返回 [] 不抛（I6）。
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from pam.agent_ingest import sources
from pam.annual_report.parsers import sqlite
from pam.annual_report.types import Session, usage_of

TZ = ZoneInfo("Asia/Shanghai")
YEAR = 2026
CLAUDE_THRESHOLD = 200_000  # pricing.long_threshold("claude-sonnet-4-5")：Claude 4/5 族 = 200K


def epoch(text: str) -> float:
    """ISO 串 → epoch 秒（算期望值 / 造毫秒时间戳都用它）。"""
    return datetime.fromisoformat(text).timestamp()


def millis(text: str | int | float) -> int:
    """ISO 串 / 数字 → 毫秒时间戳（OpenCode、Cursor 库里都是毫秒）。"""
    if isinstance(text, (int, float)):
        return int(text)
    return int(epoch(text) * 1000)


def make_db(path: Path, script: list[str], rows: list[tuple]) -> Path:
    """建一个 SQLite 库：先跑建表语句，再批量插行（(表名, 行列表) 或 (表名, 列名列表, 行列表)）。

    同一路径可重建：先删掉旧库文件。跨年用例会用同一份夹具库读两次（year=2026 / 2025），
    不删就会撞 `table session already exists`。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        for stmt in script:
            conn.execute(stmt)
        for item in rows:
            table, values = item[0], item[-1]
            cols = f' ({", ".join(item[1])})' if len(item) == 3 else ""
            marks = ",".join("?" * len(values[0]))
            conn.executemany(f'insert into "{table}"{cols} values ({marks})', values)
        conn.commit()
    finally:
        conn.close()
    return path


# ---------------------------------------------------------------- OpenCode 夹具

OPENCODE_SCHEMA = [
    "create table session (id text primary key, project_id text, parent_id text, directory text, model text,"
    " time_created integer, time_updated integer)",
    # message.id 不能是单列主键：流式重复行是**同一条消息被再发一次**（同 id、更晚的 time_created），
    # 单列主键会直接把夹具插死（UNIQUE constraint failed: message.id），而去重本身正是被测行为。
    "create table message (id text, session_id text, time_created integer, data text,"
    " primary key (id, time_created))",
    "create table part (id text primary key, message_id text, session_id text, time_created integer, data text)",
]

# Devin 的消息表有 7 列，夹具只写这 4 列（parent_node_id / metadata 留 NULL）：插行必须显式写列名，
# 否则 7 列 vs 4 值直接 OperationalError。prompt_history 同理（id 自增，夹具不写）。
DEVIN_MSG_COLS = ["session_id", "node_id", "chat_message", "created_at"]
DEVIN_PROMPT_COLS = ["content", "timestamp", "session_id", "is_shell"]


def opencode_db(tmp_path: Path) -> Path:
    """三个真实 Session + 一堆边界行：跨年、流式重复、占位模型、正文在 part 表、子 agent 派生。

    oc-a：两条回包（第二条同 id 出现两次，流式重复，第二次 usage 更大 → 只收大的那份）
    oc-b：一条 250K 缓存读的 claude 回包（超 200K 阈值 → 该轮 long_context=True）+ 一条小回包
    oc-c：只有一句人话 + 一条占位模型回包（`<synthetic>` 不进切片、不进 usage）
    oc-sub：parent_id 非空 → human=False
    oc-old：只有 2025 的行 → 本年没有贡献，必须不出现
    """
    m = millis
    return make_db(
        tmp_path / ".local/share/opencode/opencode.db",
        OPENCODE_SCHEMA,
        [
            ("session", [
                ("oc-a", "p1", None, "/Users/dev/alpha", None, m("2026-08-09T10:00:00+08:00"), m("2026-08-09T11:00:00+08:00")),
                ("oc-b", "p1", None, "/Users/dev/beta", None, m("2026-09-01T09:00:00+08:00"), m("2026-09-01T09:30:00+08:00")),
                ("oc-c", "p1", None, "/Users/dev/gamma/", None, m("2026-10-02T20:00:00+08:00"), m("2026-10-02T20:05:00+08:00")),
                ("oc-sub", "p1", "oc-a", "/Users/dev/alpha", None, m("2026-08-09T10:30:00+08:00"), m("2026-08-09T10:40:00+08:00")),
                ("oc-old", "p1", None, "/Users/dev/old", None, m("2025-05-05T10:00:00+08:00"), m("2025-05-05T10:00:00+08:00")),
            ]),
            ("message", [
                # oc-a：人话正文在 part 表里（真实 opencode 就是这样），两条 assistant 回包
                ("m-a1", "oc-a", m("2026-08-09T10:00:00+08:00"), json.dumps(
                    {"role": "user", "model": {"providerID": "relay", "modelID": "deepseek-v4-pro"},
                     "time": {"created": m("2026-08-09T10:00:00+08:00")}})),
                ("m-a2", "oc-a", m("2026-08-09T10:00:09+08:00"), json.dumps({
                    "role": "assistant", "modelID": "deepseek-v4-pro", "path": {"cwd": "/Users/dev/alpha"},
                    "time": {"created": m("2026-08-09T10:00:09+08:00")},
                    "tokens": {"total": 10854, "input": 8951, "output": 69, "reasoning": 42,
                               "cache": {"write": 0, "read": 1792}}})),
                # m-a3 的两行 = 流式重复（同 id、同 message；usage 大的那份胜出，轮次不许虚增）
                ("m-a3", "oc-a", m("2026-08-09T10:01:00+08:00"), json.dumps({
                    "role": "assistant", "modelID": "deepseek-v4-pro",
                    "time": {"created": m("2026-08-09T10:01:00+08:00")},
                    "tokens": {"input": 100, "output": 20}})),
                ("m-a3", "oc-a", m("2026-08-09T10:01:01+08:00"), json.dumps({
                    "role": "assistant", "modelID": "deepseek-v4-pro",
                    "time": {"created": m("2026-08-09T10:01:01+08:00")},
                    "tokens": {"input": 300, "output": 20, "cache": {"read": 0, "write": 0}}})),
                # oc-b：一条超阈值（input 1000 + 缓存读 250000 > 200000）、一条没超
                ("m-b1", "oc-b", m("2026-09-01T09:00:00+08:00"), json.dumps({
                    "role": "user", "time": {"created": m("2026-09-01T09:00:00+08:00")},
                    "text": "把这个 hook 抽出来"})),
                ("m-b2", "oc-b", m("2026-09-01T09:00:10+08:00"), json.dumps({
                    "role": "assistant", "modelID": "claude-sonnet-4-5",
                    "time": {"created": m("2026-09-01T09:00:10+08:00")},
                    "tokens": {"input": 1000, "output": 100, "cache": {"read": 250000, "write": 0}}})),
                ("m-b3", "oc-b", m("2026-09-01T09:20:00+08:00"), json.dumps({
                    "role": "assistant", "modelID": "claude-sonnet-4-5",
                    "time": {"created": m("2026-09-01T09:20:00+08:00")},
                    "tokens": {"input": 5000, "output": 50}})),
                # oc-c：只有人话 + 一条占位模型回包（不进切片、不进 usage）
                ("m-c1", "oc-c", m("2026-10-02T20:00:00+08:00"), json.dumps({
                    "role": "user", "time": {"created": m("2026-10-02T20:00:00+08:00")},
                    "text": "先帮我把 README 的第一行念出来"})),
                ("m-c2", "oc-c", m("2026-10-02T20:00:05+08:00"), json.dumps({
                    "role": "assistant", "modelID": "<synthetic>",
                    "time": {"created": m("2026-10-02T20:00:05+08:00")},
                    "tokens": {"input": 5000, "output": 500}})),
                # oc-sub：父会话派生出来的子 agent
                ("m-s1", "oc-sub", m("2026-08-09T10:30:00+08:00"), json.dumps({
                    "role": "assistant", "modelID": "deepseek-v4-flash",
                    "time": {"created": m("2026-08-09T10:30:00+08:00")},
                    "tokens": {"input": 700, "output": 30}})),
                # oc-old：去年的行
                ("m-o1", "oc-old", m("2025-05-05T10:00:00+08:00"), json.dumps({
                    "role": "assistant", "modelID": "deepseek-v4-pro",
                    "time": {"created": m("2025-05-05T10:00:00+08:00")},
                    "tokens": {"input": 999999, "output": 0}})),
                # 脏行：data 不是 JSON / data 是数组，都必须跳过而不是抛
                ("m-bad1", "oc-a", m("2026-08-09T10:02:00+08:00"), "不是 JSON"),
                ("m-bad2", "oc-a", m("2026-08-09T10:02:01+08:00"), "[1, 2, 3]"),
            ]),
            ("part", [
                ("pt-1", "m-a1", "oc-a", m("2026-08-09T10:00:00+08:00"),
                 json.dumps({"type": "text", "text": "把登录按钮换成紫色，顺便看下 4090 的 OOM"})),
                ("pt-2", "m-a2", "oc-a", m("2026-08-09T10:00:09+08:00"),
                 json.dumps({"type": "reasoning", "text": "先看显存"})),
                # 脏 part：坏 JSON 与缺字段，不许影响正文提取
                ("pt-3", "m-a1", "oc-a", m("2026-08-09T10:00:01+08:00"), "{坏"),
                ("pt-4", "m-b1", "oc-b", m("2026-09-01T09:00:01+08:00"), json.dumps({"type": "text"})),
            ]),
        ])


# ---------------------------------------------------------------- Devin 夹具

DEVIN_SCHEMA = [
    "create table sessions (id text primary key, working_directory text not null, backend_type text not null,"
    " model text not null, agent_mode text not null, created_at integer not null, last_activity_at integer,"
    " title text)",
    "create table message_nodes (row_id integer primary key autoincrement, session_id text not null,"
    " node_id integer not null, parent_node_id integer, chat_message text not null, created_at integer not null,"
    " metadata text)",
    "create table prompt_history (id integer primary key autoincrement, content text not null,"
    " timestamp integer not null, session_id text not null, is_shell integer not null default 0)",
    "create table subagent_heads (session_id text not null, agent_id text not null, chain_node_id integer not null)",
]


def devin_node(sid: str, node: int, role: str, content: str, created: str, **extra) -> tuple:
    """一条 message_nodes 行：正文是 chat_message JSON，时间写进 metadata.created_at（真实库就是这样）。"""
    metadata = {"created_at": created, **extra}
    payload = {"message_id": extra.pop("message_id", f"{sid}-{node}"), "role": role, "content": content,
               "metadata": metadata}
    return (sid, node, json.dumps(payload, ensure_ascii=False), int(epoch(created)))


def devin_db(tmp_path: Path) -> Path:
    """四个 Session：dev-1（pipeline + 重复行）、dev-2（两条回包）、dev-sub（分身）、dev-3（只有 prompt_history）。

    dev-1 的 user / assistant 行都写两遍（真实库实测 1.84×–2.13× 流式重复）：turns 与 usage 都不许虚增。
    """
    metrics = {"input_tokens": 13137, "output_tokens": 837, "cache_read_tokens": 9620,
               "cache_creation_tokens": None}
    return make_db(
        tmp_path / ".local/share/devin/cli/sessions.db",
        DEVIN_SCHEMA,
        [
            ("sessions", [
                ("dev-1", "/Users/dev/pipeline", "anthropic", "claude-opus-4-8", "normal",
                 millis("2026-09-22T13:00:00Z"), millis("2026-09-22T14:00:00Z"), "修 CI"),
                ("dev-2", "/Users/dev/dashboard", "openai", "swe-2-max", "normal",
                 millis("2026-09-23T09:00:00Z"), millis("2026-09-23T10:00:00Z"), "加个筛选"),
                ("dev-sub", "/Users/dev/pipeline", "anthropic", "swe-2-high", "normal",
                 millis("2026-09-22T13:10:00Z"), millis("2026-09-22T13:20:00Z"), "子任务"),
                ("dev-3", "/Users/dev/docs", "openai", "swe-2-high", "normal",
                 millis("2026-09-24T08:00:00Z"), millis("2026-09-24T08:05:00Z"), "只看 prompt 表"),
            ]),
            ("message_nodes", DEVIN_MSG_COLS, [
                devin_node("dev-1", 1, "user", "把 CI 的红灯修掉", "2026-09-22T13:40:00Z", message_id="u1"),
                devin_node("dev-1", 2, "assistant", "改了 workflow", "2026-09-22T13:43:41Z",
                           message_id="a1", metrics=metrics, num_tokens=837),
                # 同一条消息的两份重复行（row_id 不同、node_id 不同、message_id 相同）
                devin_node("dev-1", 3, "user", "把 CI 的红灯修掉", "2026-09-22T13:40:00Z", message_id="u1"),
                devin_node("dev-1", 4, "assistant", "改了 workflow", "2026-09-22T13:43:41Z",
                           message_id="a1", metrics=metrics, num_tokens=837),
                devin_node("dev-2", 1, "user", "给表格加个筛选", "2026-09-23T09:10:00Z", message_id="u2"),
                devin_node("dev-2", 2, "assistant", "加了 status 过滤", "2026-09-23T09:10:30Z", message_id="a2",
                           metrics={"input_tokens": 500, "output_tokens": 40, "cache_read_tokens": 0}),
                devin_node("dev-2", 3, "assistant", "再补一列", "2026-09-23T09:12:00Z", message_id="a3",
                           generation_model="compactor", model="swe-2-high",
                           metrics={"input_tokens": 100, "output_tokens": 10, "cache_read_tokens": 0}),
                devin_node("dev-sub", 1, "assistant", "已经改完了", "2026-09-22T13:15:00Z", message_id="s1",
                           metrics={"input_tokens": 900, "output_tokens": 90, "cache_read_tokens": 0}),
                # 脏行：chat_message 不是 JSON / role 不认识 / 去年的行
                ("dev-1", 5, "不是 JSON", int(epoch("2026-09-22T13:50:00Z"))),
                ("dev-1", 6, json.dumps({"role": "tool", "content": "命令输出"},
                                        ensure_ascii=False), int(epoch("2026-09-22T13:51:00Z"))),
                ("dev-2", 7, json.dumps({"message_id": "old", "role": "assistant", "content": "去年的",
                                         "metadata": {"created_at": "2025-09-23T09:10:00Z",
                                                      "metrics": {"input_tokens": 9, "output_tokens": 9}}},
                                        ensure_ascii=False), int(epoch("2025-09-23T09:10:00Z"))),
            ]),
            ("prompt_history", DEVIN_PROMPT_COLS, [
                ("只看 prompt 表这一句", int(epoch("2026-09-24T08:00:00Z")), "dev-3", 0),
                ("ls -la", int(epoch("2026-09-24T08:01:00Z")), "dev-3", 1),
            ]),
            ("subagent_heads", [("dev-sub", "agent-7", 1)]),
        ])


# ---------------------------------------------------------------- Cursor 夹具

CURSOR_SCHEMA = [
    "create table cursorDiskKV (key text primary key, value text)",
    "create table ItemTable (key text primary key, value text)",
]


def cursor_db(tmp_path: Path) -> Path:
    """两个 composer = 两条 Session：c1 一问一答、c2 只有人话；c3 是去年的，必须不出现。"""
    return make_db(
        tmp_path / "Library/Application Support/Cursor/User/globalStorage/state.vscdb",
        CURSOR_SCHEMA,
        [("cursorDiskKV", [
            ("composerData:c1", json.dumps({"createdAt": millis("2026-03-02T10:00:00Z"), "name": "改按钮"})),
            ("bubbleId:c1:b1", json.dumps({"type": 1, "text": "把登录按钮换成紫色",
                                           "timingInfo": {"clientStartTime": "2026-03-02T10:00:05Z"}})),
            ("bubbleId:c1:b2", json.dumps({"type": 2, "text": "已改成 var(--accent)",
                                           "timingInfo": {"clientStartTime": "2026-03-02T10:00:09Z"}})),
            ("composerData:c2", json.dumps({"createdAt": millis("2026-05-01T08:00:00Z"), "name": "查日志"})),
            ("bubbleId:c2:b1", json.dumps({"type": 1, "text": "帮我看看刚才那条 500",
                                           "timingInfo": {"clientStartTime": "2026-05-01T08:00:02Z"}})),
            ("bubbleId:c3:b1", json.dumps({"type": 1, "text": "去年的对话",
                                           "timingInfo": {"clientStartTime": "2025-03-02T10:00:05Z"}})),
            # 脏行：value 不是 JSON、key 少一段
            ("bubbleId:c1:bad", "{坏"),
            ("bubbleId:c1", json.dumps({"type": 1, "text": "缺一段的键"})),
        ])],
    )


def by_id(sessions: list[Session]) -> dict[str, Session]:
    """按 session_id 建索引（顺便断言 id 不重复）。"""
    out: dict[str, Session] = {}
    for item in sessions:
        assert item.session_id not in out, f"重复的 session_id：{item.session_id}"
        out[item.session_id] = item
    return out


# ---------------------------------------------------------------- OpenCode：多 Session 拆全


def test_opencode_returns_every_session(tmp_path: Path):
    """一个库里 5 个 session_id → 本年 4 条独立 Session（去年的不算），绝不压成 1 条。"""
    sessions = sqlite.parse_opencode(sources.BY_ID["opencode"], opencode_db(tmp_path), year=YEAR, tz=TZ)
    assert isinstance(sessions, list)
    assert len(sessions) == 4
    got = by_id(sessions)
    assert set(got) == {"oc-a", "oc-b", "oc-c", "oc-sub"}


def test_opencode_session_fields_dates_project_and_first_phrase(tmp_path: Path):
    """每条 Session 各自的 started_at / ended_at / cwd / project / 首句 / 轮次 / 主模型都要对。"""
    got = by_id(sqlite.parse_opencode(sources.BY_ID["opencode"], opencode_db(tmp_path), year=YEAR, tz=TZ))
    a = got["oc-a"]
    assert a.started_at == epoch("2026-08-09T10:00:00+08:00")
    assert a.ended_at == epoch("2026-08-09T10:01:01+08:00")  # 流式重复行的更晚时间也算事件时间
    assert a.cwd == "/Users/dev/alpha" and a.project == ""
    assert getattr(a, "project_identity", None) is None
    assert getattr(a, "project_identity_provenance", None) is None
    assert a.user_texts and "4090" in a.user_texts[0]  # 正文来自 part 表
    assert a.turns == 1
    assert a.model == "deepseek-v4-pro"
    assert a.human is True and a.estimated is False
    b = got["oc-b"]
    assert b.started_at == epoch("2026-09-01T09:00:00+08:00")
    assert b.project == "" and b.turns == 1
    assert b.user_texts[0] == "把这个 hook 抽出来"
    assert got["oc-c"].project == ""  # cwd 尾部分隔符 / basename 不构成项目身份
    assert got["oc-sub"].human is False  # parent_id 非空 = 父会话派生的子 agent
    assert got["oc-sub"].project == ""


def test_opencode_per_round_slices_match_session_usage(tmp_path: Path):
    """I1：slices 非空时 `session.usage == usage_of(session.slices)`；会话级 long_context 一律 False。"""
    got = by_id(sqlite.parse_opencode(sources.BY_ID["opencode"], opencode_db(tmp_path), year=YEAR, tz=TZ))
    a = got["oc-a"]
    assert len(a.slices) == 2  # 两条回包，重复的 m-a3 只算一条
    assert a.usage == usage_of(a.slices)
    # 第一轮：total 反推出 input 已不含缓存（10854 = 8951 + 1792 + 0 + 69 + 42），reasoning 并进 output
    assert (a.slices[0].usage.input, a.slices[0].usage.cached_input, a.slices[0].usage.output) == (8951, 1792, 111)
    assert (a.usage.input, a.usage.cached_input, a.usage.output) == (8951 + 300, 1792, 111 + 20)
    assert a.slices[0].model == "deepseek-v4-pro"
    for session in got.values():
        assert session.long_context is False
        if session.slices:
            assert session.usage == usage_of(session.slices)


def test_opencode_long_context_is_per_round_not_per_session(tmp_path: Path):
    """I3：250K 缓存读的那**一轮**落 long_context=True，同一会话里 5K 的那轮仍是 False。"""
    got = by_id(sqlite.parse_opencode(sources.BY_ID["opencode"], opencode_db(tmp_path), year=YEAR, tz=TZ))
    b = got["oc-b"]
    assert len(b.slices) == 2
    big, small = b.slices
    assert big.usage.input + big.usage.cached_input > CLAUDE_THRESHOLD
    assert big.long_context is True
    assert small.usage.input + small.usage.cached_input < CLAUDE_THRESHOLD
    assert small.long_context is False
    assert b.long_context is False  # 整场相加大于阈值，但会话级字段不许被置真
    assert b.usage == usage_of(b.slices)


def test_opencode_streaming_duplicate_keeps_one_usage(tmp_path: Path):
    """I5：同 message.id 出现两次 → 输出 1 份 usage（取大者），turns 不虚增。"""
    got = by_id(sqlite.parse_opencode(sources.BY_ID["opencode"], opencode_db(tmp_path), year=YEAR, tz=TZ))
    a = got["oc-a"]
    assert a.turns == 1
    assert len(a.slices) == 2
    assert a.slices[1].usage.input == 300  # 不是 100 + 300


def test_opencode_placeholder_model_round_is_skipped(tmp_path: Path):
    """占位模型（`<synthetic>`）的回包不进切片、不进 usage：只有人话的会话不凭空产生额度。"""
    got = by_id(sqlite.parse_opencode(sources.BY_ID["opencode"], opencode_db(tmp_path), year=YEAR, tz=TZ))
    c = got["oc-c"]
    assert c.slices == ()
    assert c.usage.total == 0
    assert c.estimated is False  # 源里给了 usage（只是模型是占位）→ 不许退回估算
    assert c.turns == 1 and "README" in c.user_texts[0]


def test_opencode_many_small_rounds_have_no_long_context_slice(tmp_path: Path):
    """I4：整场合计 240K、但每轮只 8K 的长会话 → 0 条 long_context=True 切片（2,144 场虚高的根因回归）。"""
    rows = []
    for index in range(30):
        ts = millis("2026-11-01T10:00:00+08:00") + index * 60_000
        rows.append((f"m{index}", "oc-many", ts, json.dumps({
            "role": "assistant", "modelID": "claude-sonnet-4-5", "time": {"created": ts},
            "tokens": {"input": 8000, "output": 200, "cache": {"read": 0, "write": 0}}})))
    db = make_db(tmp_path / "many.db", OPENCODE_SCHEMA, [
        ("session", [("oc-many", "p1", None, "/Users/dev/long", None, rows[0][2], rows[-1][2])]),
        ("message", rows),
    ])
    sessions = sqlite.parse_opencode(sources.BY_ID["opencode"], db, year=YEAR, tz=TZ)
    assert len(sessions) == 1
    only = sessions[0]
    assert len(only.slices) == 30
    assert only.usage.input == 30 * 8000 > CLAUDE_THRESHOLD  # 整场确实超了阈值
    assert sum(1 for item in only.slices if item.long_context) == 0  # 但没有任何一轮超
    assert only.long_context is False


def test_opencode_user_texts_are_capped(tmp_path: Path):
    """user_texts 最多 8 条、每条 ≤400 字（扫大盘时的内存纪律）。"""
    rows = []
    for index in range(10):
        ts = millis("2026-11-02T10:00:00+08:00") + index * 1000
        rows.append((f"u{index}", "oc-long", ts, json.dumps({
            "role": "user", "time": {"created": ts}, "text": "很长的提问" * 200})))
    db = make_db(tmp_path / "long.db", OPENCODE_SCHEMA, [
        ("session", [("oc-long", "p1", None, "/Users/dev/long", None, rows[0][2], rows[-1][2])]),
        ("message", rows),
    ])
    only = sqlite.parse_opencode(sources.BY_ID["opencode"], db, year=YEAR, tz=TZ)[0]
    assert only.turns == 10
    assert len(only.user_texts) == 8
    assert all(len(text) <= 400 for text in only.user_texts)


# ---------------------------------------------------------------- Devin：多 Session 拆全


def test_devin_returns_every_session(tmp_path: Path):
    """一个 sessions.db → 4 条独立 Session（含只靠 prompt_history 认出的那条）。"""
    sessions = sqlite.parse_devin(sources.BY_ID["devin"], devin_db(tmp_path), year=YEAR, tz=TZ)
    assert len(sessions) == 4
    got = by_id(sessions)
    assert set(got) == {"dev-1", "dev-2", "dev-sub", "dev-3"}


def test_devin_session_fields_and_per_round_slices(tmp_path: Path):
    """条条 Session 自己的日期 / 项目 / 首句 / 模型；逐轮切片与 usage_of 一致（I1）。"""
    got = by_id(sqlite.parse_devin(sources.BY_ID["devin"], devin_db(tmp_path), year=YEAR, tz=TZ))
    assert got["dev-2"].slices[-1].model == "compactor"
    one = got["dev-1"]
    assert one.started_at == epoch("2026-09-22T13:40:00Z")
    assert one.ended_at == epoch("2026-09-22T13:43:41Z")
    assert one.cwd == "/Users/dev/pipeline" and one.project == ""
    assert getattr(one, "project_identity", None) is None
    assert getattr(one, "project_identity_provenance", None) is None
    assert one.model == "claude-opus-4-8"
    assert one.user_texts[0] == "把 CI 的红灯修掉"
    assert one.turns == 1  # user 行写了两遍，轮次不许虚增
    assert len(one.slices) == 1  # assistant 行写了两遍，用量只算一份
    assert (one.usage.input, one.usage.cached_input, one.usage.output) == (13137, 9620, 837)
    assert one.usage == usage_of(one.slices)
    two = got["dev-2"]
    assert len(two.slices) == 2 and two.usage == usage_of(two.slices)
    assert two.project == ""
    assert (two.usage.input, two.usage.output) == (500 + 100, 40 + 10)


def test_devin_subagent_and_prompt_history(tmp_path: Path):
    """subagent_heads 里的会话 human=False；只有 prompt_history 的会话也成一条（shell 行不算人话）。"""
    got = by_id(sqlite.parse_devin(sources.BY_ID["devin"], devin_db(tmp_path), year=YEAR, tz=TZ))
    assert got["dev-sub"].human is False
    three = got["dev-3"]
    assert three.turns == 1
    assert three.user_texts == ["只看 prompt 表这一句"]
    assert three.slices == () and three.usage.total == 0


# ---------------------------------------------------------------- Cursor：按 composer 拆


def test_cursor_db_splits_by_composer(tmp_path: Path):
    """state.vscdb 里每个 composer 一条 Session：日期来自 bubble timingInfo，没有 usage → estimated。"""
    sessions = sqlite.parse_cursor_db(sources.BY_ID["cursor_db"], cursor_db(tmp_path), year=YEAR, tz=TZ)
    assert len(sessions) == 2
    got = by_id(sessions)
    assert set(got) == {"c1", "c2"}
    one = got["c1"]
    assert one.started_at == epoch("2026-03-02T10:00:05Z")
    assert one.turns == 1 and one.user_texts[0] == "把登录按钮换成紫色"
    assert one.estimated is True and one.usage.total > 0
    assert one.slices == ()  # 契约 §1.3.4：估算不许编造切片
    assert got["c2"].project == "" and got["c2"].turns == 1


def test_cursor_transcript_and_db_count_once_in_usage_and_report(tmp_path: Path, monkeypatch):
    """同一个 composer 同时在 transcript 和库里出现时，和常规采集一样优先 transcript。"""
    from pam.annual_report import census
    from pam.annual_report.familiar_context import FamiliarContext
    from pam.annual_report.parsers import parse_file

    monkeypatch.setenv("PAM_AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-17T10:00:00Z")
    monkeypatch.setattr(sources, "platform", lambda: "mac")
    db = cursor_db(tmp_path)
    transcript = tmp_path / ".cursor/projects/demo/agent-transcripts/c1/c1.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text(json.dumps({"role": "user", "timestamp": "2026-03-02T10:00:05Z",
                                     "message": {"content": [{"type": "text", "text": "改按钮"}]}}) + "\n")
    one, = parse_file(sources.BY_ID["cursor"], transcript, year=YEAR, tz=TZ)
    db_rows = by_id(parse_file(sources.BY_ID["cursor_db"], db, year=YEAR, tz=TZ))
    expected = one.usage.total + db_rows["c2"].usage.total
    usage = census.scan_usage(FamiliarContext())
    report = census.scan(home=tmp_path, year=YEAR, workers=1, cache=False)
    assert (usage["sessions"], report["sessions"]["total"]) == (2, 2)
    assert usage["estimated_tokens"] == report["tokens"]["estimated_tokens"] == expected
    assert report["tokens"]["total"] == 0


# ---------------------------------------------------------------- 容错：缺表 / 缺列 / 脏库 / 不存在


def test_all_parsers_return_empty_on_unknown_schema(tmp_path: Path):
    """缺表 / 结构不认识的库 → []，不抛（旧接口返回 None，新接口返回空列表）。"""
    plain = make_db(tmp_path / "plain.db", ["create table nope (a text, b text)"], [("nope", [("x", "y")])])
    assert sqlite.parse_opencode(sources.BY_ID["opencode"], plain, year=YEAR, tz=TZ) == []
    assert sqlite.parse_devin(sources.BY_ID["devin"], plain, year=YEAR, tz=TZ) == []
    assert sqlite.parse_cursor_db(sources.BY_ID["cursor_db"], plain, year=YEAR, tz=TZ) == []


def test_all_parsers_return_empty_on_missing_file(tmp_path: Path):
    """库不存在 / 是个目录 → []，不抛。"""
    missing = tmp_path / "nope.db"
    assert sqlite.parse_opencode(sources.BY_ID["opencode"], missing, year=YEAR, tz=TZ) == []
    assert sqlite.parse_devin(sources.BY_ID["devin"], missing, year=YEAR, tz=TZ) == []
    assert sqlite.parse_cursor_db(sources.BY_ID["cursor_db"], missing, year=YEAR, tz=TZ) == []
    assert sqlite.parse_opencode(sources.BY_ID["opencode"], tmp_path, year=YEAR, tz=TZ) == []


def test_opencode_tolerates_alternate_column_names(tmp_path: Path):
    """不同版本的列名（`sessionID` 而不是 `session_id`、时间列是秒）也要认出来。"""
    db = make_db(tmp_path / "alt.db", [
        "create table message (id text primary key, sessionID text, time_created integer, data text)",
    ], [("message", [
        ("m1", "s1", int(epoch("2026-08-10T10:00:00+08:00")), json.dumps({
            "role": "user", "time": {"created": int(epoch("2026-08-10T10:00:00+08:00"))}, "text": "秒级时间戳"})),
        ("m2", "s1", int(epoch("2026-08-10T10:00:09+08:00")), json.dumps({
            "role": "assistant", "modelID": "deepseek-v4-pro",
            "time": {"created": int(epoch("2026-08-10T10:00:09+08:00"))},
            "tokens": {"input": 100, "output": 20}})),
    ])])
    sessions = sqlite.parse_opencode(sources.BY_ID["opencode"], db, year=YEAR, tz=TZ)
    assert len(sessions) == 1
    assert sessions[0].session_id == "s1"
    assert sessions[0].turns == 1 and sessions[0].usage.total == 120
    assert sessions[0].usage == usage_of(sessions[0].slices)


def test_opencode_dirty_rows_do_not_raise(tmp_path: Path):
    """脏 JSON / 数组 data / 坏 part / 缺 session 表：全部跳过，好的那条照样返回。"""
    db = make_db(tmp_path / "dirty.db", [
        "create table message (id text primary key, session_id text, time_created integer, data text)",
        "create table part (id text primary key, message_id text, data text)",
    ], [
        ("message", [
            # 真实 opencode 的 user 消息在 message.data 里只有角色，正文在 part 表（所以这里刻意不放 text，
            # 让「正文只能从 part 补」这条路径真的被走到：m1 只靠 p2 拿到正文，p1 的坏 JSON 不许污染它）。
            ("m1", "s1", millis("2026-08-10T10:00:00+08:00"), json.dumps({
                "role": "user", "time": {"created": millis("2026-08-10T10:00:00+08:00")}})),
            ("m2", "s1", millis("2026-08-10T10:00:09+08:00"), json.dumps({
                "role": "assistant", "modelID": "gpt-6.1",
                "time": {"created": millis("2026-08-10T10:00:09+08:00")},
                "tokens": {"input": 100, "output": 20}})),
            ("m3", "s1", millis("2026-08-10T10:00:10+08:00"), "{{{坏"),
            ("m4", "s1", millis("2026-08-10T10:00:11+08:00"), "[]"),
            ("m5", "s1", millis("2026-08-10T10:00:12+08:00"), json.dumps({"role": 7, "time": "???"})),
        ]),
        ("part", [("p1", "m1", "{坏"), ("p2", "m1", json.dumps({"type": "text", "text": "补上的正文"}))]),
    ])
    sessions = sqlite.parse_opencode(sources.BY_ID["opencode"], db, year=YEAR, tz=TZ)
    assert len(sessions) == 1
    assert sessions[0].session_id == "s1"
    assert sessions[0].user_texts == ["补上的正文"]
    assert sessions[0].slices and sessions[0].usage == usage_of(sessions[0].slices)


def test_devin_dirty_payloads_do_not_raise(tmp_path: Path):
    """chat_message 不是 JSON / role 不认识 / metadata 不是 dict：跳过脏行，好行照收。"""
    db = make_db(tmp_path / "dirty.db", DEVIN_SCHEMA, [
        ("sessions", [("d1", "/Users/dev/x", "openai", "swe-2-max", "normal", 0, 0, "t")]),
        ("message_nodes", DEVIN_MSG_COLS, [
            ("d1", 1, "不是 JSON", int(epoch("2026-09-23T09:00:00Z"))),
            ("d1", 2, json.dumps({"role": "user", "content": "问一句",
                                  "metadata": {"created_at": "2026-09-23T09:00:01Z"}}),
             int(epoch("2026-09-23T09:00:01Z"))),
            ("d1", 3, json.dumps({"role": "assistant", "content": "答一句",
                                  "metadata": "不是 dict"}), int(epoch("2026-09-23T09:00:02Z"))),
        ]),
    ])
    sessions = sqlite.parse_devin(sources.BY_ID["devin"], db, year=YEAR, tz=TZ)
    assert len(sessions) == 1
    assert sessions[0].turns == 1
    assert sessions[0].slices == ()  # metadata 坏了 → 没有 usage，也不许估算（源本来给 usage）


def test_cursor_db_dirty_values_do_not_raise(tmp_path: Path):
    """cursorDiskKV 里 value 不是 JSON / key 少一段：跳过，好的 composer 照收。"""
    db = make_db(tmp_path / "dirty.vscdb", CURSOR_SCHEMA, [("cursorDiskKV", [
        ("composerData:c1", "{坏"),
        ("bubbleId:c1:b1", "{坏"),
        ("bubbleId:c1", json.dumps({"type": 1, "text": "键少一段"})),
        ("bubbleId:c2:b1", json.dumps({"type": 1, "text": "这条是好的",
                                       "timingInfo": {"clientStartTime": "2026-06-01T08:00:00Z"}})),
    ])])
    sessions = sqlite.parse_cursor_db(sources.BY_ID["cursor_db"], db, year=YEAR, tz=TZ)
    assert [item.session_id for item in sessions] == ["c2"]
    assert sessions[0].estimated is True


def test_handlers_use_year_window_per_session(tmp_path: Path):
    """跨年库：只留本年行；某条 Session 全年都在 2025 → 整条不出现（不是「带 0」出现）。"""
    sessions = sqlite.parse_opencode(sources.BY_ID["opencode"], opencode_db(tmp_path), year=YEAR, tz=TZ)
    assert "oc-old" not in {item.session_id for item in sessions}
    previous = sqlite.parse_opencode(sources.BY_ID["opencode"], opencode_db(tmp_path), year=2025, tz=TZ)
    assert [item.session_id for item in previous] == ["oc-old"]
