# A3 解析器（Antigravity / DSH / Gemini / Hermes / Cline / OpenCode / Cursor 库 / Devin / 十家 jsonl）单测。
# 规矩：夹具全部在 tmp_path 里现造（最小但结构真实），不读真实 $HOME、不写死本机路径；
# 每个源都断言四维用量 / 轮次 / 人开判定 / 估算标注，并对「脏行、缺表、空文件」断言返回 `[]` 且不抛
# （v4.2 §1.2：处理器一律 `-> list[Session]`，签到 `[session]`、没有贡献给 `[]`）。
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from pam.agent_ingest import sources
from pam.annual_report.parsers import antigravity, dsh, gemini, jsonl_generic, parse_file, sqlite
from pam.annual_report.types import usage_of

TZ = ZoneInfo("Asia/Shanghai")
YEAR = 2026
ZSTD = shutil.which("zstd") or ("/opt/homebrew/bin/zstd" if Path("/opt/homebrew/bin/zstd").exists() else None)


# ---------------------------------------------------------------- 夹具小工具


def epoch(text: str) -> float:
    """ISO 串 → epoch 秒（算期望值 / 造毫秒时间戳都用它）。"""
    return datetime.fromisoformat(text).timestamp()


def millis(text: str) -> int:
    """ISO 串 / datetime / 数字 → 毫秒时间戳（DSH、OpenCode、Cursor 库里都是毫秒）。"""
    if isinstance(text, (int, float)):
        return int(text)
    return int(epoch(text) * 1000)


def write_jsonl(path: Path, rows: list) -> Path:
    """按行写 JSONL（字典原样、字符串原样写，用来造脏行）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write((row if isinstance(row, str) else json.dumps(row, ensure_ascii=False)) + "\n")
    return path


def write_json(path: Path, obj) -> Path:
    """写一份整份 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return path


def write_zstd(path: Path, rows: list) -> Path:
    """写一个 .jsonl.zstd：先落明文再用系统 zstd 压（venv 里没有 zstandard）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = path.with_name(path.name.replace(".zstd", ""))
    write_jsonl(raw, rows)
    subprocess.run([ZSTD, "-q", "-f", str(raw), "-o", str(path)], check=True)
    raw.unlink()
    return path


def sqlite_db(path: Path, script: list[str], rows: list[tuple] = ()) -> Path:
    """建一个 SQLite 库：先跑建表语句，再批量插行（(表名, 行) 或 (表名, 列名, 行)）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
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


# ---------------------------------------------------------------- Antigravity


def antigravity_fixture(tmp_path: Path) -> Path:
    """一个 brain 会话的 transcript.jsonl：人话 + 模型回话（含两种 input 口径）+ SYSTEM + 去年的行。"""
    log = tmp_path / ".gemini/antigravity-cli/brain/aaaaaaaa-1111/.system_generated/logs/transcript.jsonl"
    return write_jsonl(log, [
        {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "done",
         "created_at": "2026-12-10T19:42:11+08:00", "content": "帮我看看这个 4090 OOM 报错"},
        {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "done",
         "created_at": "2026-12-10T19:42:20+08:00", "model": "gemini-3.5-pro",
         "input_tokens": 12000, "cache_read_tokens": 8000, "output_tokens": 900,
         "thinking": "先看显存", "tool_calls": [{"name": "read_file"}]},
        {"step_index": 2, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "done",
         "created_at": "2026-12-10T19:42:21+08:00", "content": "系统提示：权限说明"},
        {"step_index": 3, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "done",
         "created_at": "2025-12-31T23:59:00+08:00", "content": "去年问的问题"},
        {"step_index": 4, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "done",
         "created_at": "2026-12-11T09:00:00+08:00", "model": "gemini-3.5-pro",
         "input_tokens": 2301, "cache_read_tokens": 17101, "output_tokens": 284},
    ])


def test_antigravity_usage_turns_and_cross_year(tmp_path: Path):
    path = antigravity_fixture(tmp_path)
    out = antigravity.parse(sources.BY_ID["antigravity"], path, year=YEAR, tz=TZ)
    assert len(out) == 1  # §1.2：一场 brain 会话 → 一条 Session
    sess = out[0]
    # 第一条 input 含缓存（12000 - 8000），第二条 input 已扣过缓存（2301 < 17101 原样留）
    assert (sess.usage.input, sess.usage.cached_input, sess.usage.output) == (4000 + 2301, 8000 + 17101, 1184)
    assert sess.turns == 1  # 去年那条不算；SYSTEM 行不算
    assert "4090" in sess.user_texts[0]
    assert sess.model == "gemini-3.5-pro"
    assert sess.session_id == "aaaaaaaa-1111"
    assert sess.human is True and sess.estimated is False
    assert sess.started_at == epoch("2026-12-10T19:42:11+08:00")
    assert sess.ended_at == epoch("2026-12-11T09:00:00+08:00")
    # 两条 MODEL 行各一片；input + cached 分别 12000 / 19402，都低于 gemini 的阈值 → 都不吃长上下文
    assert [(sl.model, sl.long_context) for sl in sess.slices] == [("gemini-3.5-pro", False),
                                                                 ("gemini-3.5-pro", False)]
    assert usage_of(sess.slices) == sess.usage  # I1


def test_antigravity_empty_and_dirty_return_empty(tmp_path: Path):
    empty = write_jsonl(tmp_path / "a/transcript.jsonl", [])
    dirty = write_jsonl(tmp_path / "b/transcript.jsonl", ["{不是 JSON", "null", "[1,2,3]"])
    assert antigravity.parse(sources.BY_ID["antigravity"], empty, year=YEAR, tz=TZ) == []
    assert antigravity.parse(sources.BY_ID["antigravity"], dirty, year=YEAR, tz=TZ) == []
    assert antigravity.parse(sources.BY_ID["antigravity"], tmp_path / "nope.jsonl", year=YEAR, tz=TZ) == []


# ---------------------------------------------------------------- DSH


def dsh_fixture(tmp_path: Path, *, depth: int = 0) -> Path:
    """一个 DSH 会话：会话行 + 人话 + 注入上下文 + 两段助手回复（两种 input 口径）。"""
    path = tmp_path / ".dsh/sessions/--Users-dev-proj--/bbbbbbbb-2222/session.v4.jsonl.zstd"
    return write_zstd(path, [
        {"type": "session", "version": 4, "id": "dsh-1", "createdAt": millis("2026-12-10T19:00:00+08:00"),
         "cwd": "/Users/dev/proj", "isSeeded": False, "delegationDepth": depth},
        {"type": "user/message", "seq": 3, "time": millis("2026-12-10T19:42:11+08:00"),
         "data": {"role": "user", "content": [{"type": "text", "text": "把 DSH 的 usage 字段对齐"}],
                  "source": {"kind": "user"}}},
        {"type": "user/message", "seq": 4, "time": millis("2026-12-10T19:42:12+08:00"),
         "data": {"role": "user", "content": [{"type": "text", "text": "AGENTS.md 内容"}],
                  "source": {"kind": "agent-instructions"}}},
        {"type": "assistant/message", "seq": 5, "time": millis("2026-12-10T19:42:20+08:00"),
         "data": {"turn": 1, "step": 1,
                  "message": {"role": "assistant", "source": {"kind": "model", "provider": "deepseek",
                                                              "model": "deepseek-v4-pro"},
                              "content": [{"type": "text", "text": "好"}]},
                  "usage": {"inputTokens": 12000, "outputTokens": 800, "totalTokens": 20800,
                            "cacheReadTokens": 8000}}},
        {"type": "assistant/message", "seq": 6, "time": millis("2026-12-10T19:43:00+08:00"),
         "data": {"turn": 1, "step": 2,
                  "message": {"role": "assistant", "source": {"kind": "model", "model": "deepseek-v4-pro"},
                              "content": [{"type": "text", "text": "改完了"}]},
                  "usage": {"inputTokens": 19, "outputTokens": 18, "totalTokens": 14956,
                            "cacheReadTokens": 14919}}},
    ])


@pytest.mark.skipif(ZSTD is None, reason="机器上没有 zstd 命令行，造不出 .jsonl.zstd 夹具")
def test_dsh_zstd_usage_human_and_injected_context(tmp_path: Path):
    path = dsh_fixture(tmp_path)
    out = dsh.parse(sources.BY_ID["dsh"], path, year=YEAR, tz=TZ)
    assert len(out) == 1
    sess = out[0]
    # 解析器口径（dsh._usage）：totalTokens 能对上 inputTokens + cacheReadTokens + outputTokens
    #   轮 1：12000 + 8000 + 800  = 20800 == totalTokens 20800 → inputTokens 已扣过缓存，四维照搬（12000 / 8000 / 800）
    #   轮 2：   19 + 14919 + 18  = 14956 == totalTokens 14956 → 同样照搬（19 / 14919 / 18）
    # 合计 input = 12000 + 19 = 12019、cached = 8000 + 14919 = 22919、output = 800 + 18 = 818
    # （交叉校验：四维之和 12019 + 22919 + 818 = 35756 == 源里两条 totalTokens 之和 20800 + 14956）
    assert (sess.usage.input, sess.usage.cached_input, sess.usage.output) == (12019, 22919, 818)
    assert sess.usage.total == 20800 + 14956
    assert [sl.usage.input for sl in sess.slices] == [12000, 19]
    assert usage_of(sess.slices) == sess.usage  # I1
    assert sess.turns == 1  # agent-instructions 那条是注入的上下文，不是人打的字
    assert sess.session_id == "dsh-1"
    assert sess.model == "deepseek-v4-pro"
    assert sess.project == ""
    assert getattr(sess, "project_identity", None) is None
    assert getattr(sess, "project_identity_provenance", None) is None
    assert sess.human is True and sess.estimated is False
    assert sess.started_at == epoch("2026-12-10T19:00:00+08:00")


@pytest.mark.skipif(ZSTD is None, reason="机器上没有 zstd 命令行，造不出 .jsonl.zstd 夹具")
def test_dsh_delegated_session_is_not_human(tmp_path: Path):
    path = dsh_fixture(tmp_path, depth=2)
    sess = dsh.parse(sources.BY_ID["dsh"], path, year=YEAR, tz=TZ)[0]
    assert sess.human is False  # delegationDepth>0 = 分身会话
    assert sess.turns == 0
    assert sess.usage.total == 12019 + 22919 + 818  # 分身的用量照样要算（= 20800 + 14956，同上一条手算）


@pytest.mark.skipif(ZSTD is None, reason="机器上没有 zstd 命令行")
def test_dsh_corrupt_and_missing_file_return_empty(tmp_path: Path):
    broken = tmp_path / "broken/session.v4.jsonl.zstd"
    broken.parent.mkdir(parents=True)
    broken.write_bytes(b"not a zstd stream at all")
    assert dsh.parse(sources.BY_ID["dsh"], broken, year=YEAR, tz=TZ) == []
    assert dsh.parse(sources.BY_ID["dsh"], tmp_path / "none.jsonl.zstd", year=YEAR, tz=TZ) == []


@pytest.mark.skipif(ZSTD is None, reason="机器上没有 zstd 命令行，造不出 .jsonl.zstd 夹具")
def test_dsh_file_without_any_year_hit_returns_empty(tmp_path: Path):
    """整份文件都在 2025：本年零贡献 → `[]`（不是零用量 Session，避免把会话数算多）。"""
    path = write_zstd(tmp_path / "sessions/x/session.v5.jsonl.zstd", [
        {"type": "session", "id": "old", "createdAt": millis("2025-06-01T10:00:00+08:00"), "cwd": "/Users/dev/p"},
        {"type": "user/message", "time": millis("2025-06-01T10:00:05+08:00"),
         "data": {"role": "user", "content": "去年的话", "source": {"kind": "user"}}},
    ])
    assert dsh.parse(sources.BY_ID["dsh"], path, year=YEAR, tz=TZ) == []


def test_antigravity_year_filter_follows_timezone(tmp_path: Path):
    """同一个 UTC 00:30 的行：UTC 本地是 2026，洛杉矶本地还是 2025-12-31 → 只有给 UTC 时才算进本年。"""
    path = write_jsonl(tmp_path / "tz/transcript.jsonl", [
        {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-01-01T00:30:00+00:00",
         "content": "跨年那条"},
    ])
    assert len(antigravity.parse(sources.BY_ID["antigravity"], path, year=YEAR, tz=ZoneInfo("UTC"))) == 1
    assert antigravity.parse(sources.BY_ID["antigravity"], path, year=YEAR,
                             tz=ZoneInfo("America/Los_Angeles")) == []


# ---------------------------------------------------------------- Gemini CLI / Hermes / Cline


def test_gemini_chats_tokens_and_thoughts(tmp_path: Path):
    path = write_json(tmp_path / ".gemini/tmp/hash/chats/session-2026-01-27T08-31.json", {
        "sessionId": "gem-1", "projectHash": "hash", "startTime": "2026-01-27T08:31:25.952Z",
        "lastUpdated": "2026-01-27T08:40:00.000Z",
        "messages": [
            {"id": "1", "type": "user", "timestamp": "2026-01-27T08:31:26.000Z", "content": "构建为啥挂了"},
            {"id": "2", "type": "gemini", "timestamp": "2026-01-27T08:32:39.609Z", "model": "gemini-2.5-flash",
             "content": "看下日志", "tokens": {"input": 7908, "output": 11, "cached": 6177, "thoughts": 102,
                                            "tool": 0, "total": 8021}},
            {"id": "3", "type": "info", "timestamp": "2026-01-27T08:33:00.000Z", "content": "模型已切换"},
        ]})
    sess = gemini.parse_gemini(sources.BY_ID["gemini"], path, year=YEAR, tz=TZ)[0]
    assert (sess.usage.input, sess.usage.cached_input) == (7908 - 6177, 6177)
    assert (sess.usage.output, sess.usage.reasoning) == (11 + 102, 102)  # thoughts 并进 output
    assert sess.turns == 1  # info 行不是轮次
    assert sess.model == "gemini-2.5-flash"
    assert sess.session_id == "gem-1"
    assert sess.estimated is False
    assert len(sess.slices) == 1 and sess.slices[0].model == "gemini-2.5-flash"
    assert usage_of(sess.slices) == sess.usage  # I1


def test_gemini_without_tokens_is_estimated(tmp_path: Path):
    path = write_json(tmp_path / ".gemini/tmp/hash/chats/session-2026-02-02T09-00.json", {
        "sessionId": "gem-2", "startTime": "2026-02-02T09:00:00.000Z",
        "messages": [
            {"id": "1", "type": "user", "timestamp": "2026-02-02T09:00:01.000Z", "content": "写个正则把日期提出来"},
            {"id": "2", "type": "gemini", "timestamp": "2026-02-02T09:00:05.000Z",
             "content": "可以用 re.findall(r'\\d{4}-\\d{2}-\\d{2}', text)"},
        ]})
    sess = gemini.parse_gemini(sources.BY_ID["gemini"], path, year=YEAR, tz=TZ)[0]
    assert sess.estimated is True and sess.usage.total > 0
    assert sess.slices == ()  # §1.3.4：估算会话允许 0 片，不许编幽灵切片
    assert sess.turns == 1


def test_hermes_session_json_tokens(tmp_path: Path):
    path = write_json(tmp_path / ".hermes/sessions/session_abc.json", {
        "id": "hermes-1", "created_at": "2026-05-06T10:00:00+08:00", "model": "kimi-k2.7-code",
        "messages": [
            {"role": "user", "content": "把这段 SQL 优化一下",
             "tokens": {"input": 1200, "output": 60, "cache_read": 900}},
            {"role": "assistant", "content": "加了索引", "tokens": {"input": 300, "output": 20}},
        ]})
    sess = gemini.parse_hermes(sources.BY_ID["hermes"], path, year=YEAR, tz=TZ)[0]
    assert (sess.usage.input, sess.usage.cached_input, sess.usage.output) == (300 + 300, 900, 80)
    assert sess.turns == 1 and sess.session_id == "hermes-1"
    assert sess.estimated is False
    assert [sl.usage.input for sl in sess.slices] == [300, 300]  # 两条消息各一轮
    assert usage_of(sess.slices) == sess.usage  # I1


def test_cline_messages_json_is_estimated(tmp_path: Path):
    path = write_json(tmp_path / ".cline/data/sessions/cc-9.messages.json", [
        {"role": "user", "content": "帮我把这个组件拆开", "ts": millis("2026-07-08T11:00:00+08:00")},
        {"role": "assistant", "content": "先抽一个 hook", "ts": millis("2026-07-08T11:00:30+08:00")},
    ])
    sess = gemini.parse_cline(sources.BY_ID["cline"], path, year=YEAR, tz=TZ)[0]
    assert sess.session_id == "cc-9"
    assert sess.turns == 1 and sess.estimated is True
    assert sess.slices == ()  # Cline 源里从来没有 usage → 只估算，不造切片
    assert sess.started_at == epoch("2026-07-08T11:00:00+08:00")


def test_gemini_and_cline_broken_json_return_empty(tmp_path: Path):
    bad = tmp_path / "bad.json"
    bad.write_text("{不是 JSON", encoding="utf-8")
    assert gemini.parse_gemini(sources.BY_ID["gemini"], bad, year=YEAR, tz=TZ) == []
    assert gemini.parse_hermes(sources.BY_ID["hermes"], bad, year=YEAR, tz=TZ) == []
    assert gemini.parse_cline(sources.BY_ID["cline"], bad, year=YEAR, tz=TZ) == []


# ---------------------------------------------------------------- OpenCode


def opencode_fixture(tmp_path: Path) -> Path:
    """opencode.db：session + message 两张表，message.data 里带四维 tokens / modelID / time.created。"""
    return sqlite_db(
        tmp_path / ".local/share/opencode/opencode.db",
        ['create table session (id text primary key, project_id text, directory text, '
         'time_created integer, time_updated integer)',
         'create table message (id text primary key, session_id text, time_created integer, data text)'],
        [
            ("session", [("oc-1", "p1", "/Users/dev/proj", millis("2026-08-09T10:00:00+08:00"),
                          millis("2026-08-09T11:00:00+08:00"))]),
            ("message", [
                ("m1", "oc-1", millis("2026-08-09T10:00:00+08:00"),
                 json.dumps({"role": "user", "time": {"created": millis("2026-08-09T10:00:00+08:00")}})),
                ("m2", "oc-1", millis("2026-08-09T10:00:09+08:00"), json.dumps({
                    "role": "assistant", "modelID": "deepseek-v4-pro",
                    "path": {"cwd": "/Users/dev/proj"},
                    "time": {"created": millis("2026-08-09T10:00:09+08:00")},
                    "tokens": {"total": 10854, "input": 8951, "output": 69, "reasoning": 42,
                               "cache": {"write": 0, "read": 1792}}})),
                ("m3", "oc-1", millis("2025-12-31T23:00:00+08:00"), json.dumps({
                    "role": "assistant",
                    "time": {"created": millis("2025-12-31T23:00:00+08:00")},
                    "tokens": {"input": 999999, "output": 0, "cache": {"read": 0, "write": 0}}})),
            ]),
        ])


def test_opencode_db_usage_and_year_filter(tmp_path: Path):
    db = opencode_fixture(tmp_path)
    out = sqlite.parse_opencode(sources.BY_ID["opencode"], db, year=YEAR, tz=TZ)
    assert len(out) == 1  # 一个 session_id = 一条 Session（§1.2：不许把整库压成一条）
    sess = out[0]
    # input 已是未命中缓存的量（实测 total = input + cache.read + cache.write + output + reasoning），不再扣减
    assert (sess.usage.input, sess.usage.cached_input, sess.usage.output, sess.usage.reasoning) == (8951, 1792, 111, 42)
    assert sess.usage.total == 8951 + 1792 + 0 + 111
    assert sess.turns == 1
    assert sess.model == "deepseek-v4-pro" and sess.project == ""
    assert getattr(sess, "project_identity", None) is None
    assert getattr(sess, "project_identity_provenance", None) is None
    assert sess.session_id == "oc-1"
    assert sess.estimated is False
    assert len(sess.slices) == 1 and sess.slices[0].model == "deepseek-v4-pro"
    assert usage_of(sess.slices) == sess.usage  # I1


def test_opencode_inclusive_input_is_normalized_by_total(tmp_path: Path):
    """契约夹具那种写法（total = input + output，input 含缓存读）：用源自己的 total 反推出该扣缓存。"""
    def build(path: Path, tokens: dict) -> Path:
        return sqlite_db(path, ['create table message (id text primary key, session_id text, '
                                'time_created integer, data text)'],
                         [("message", [("m1", "s1", millis("2026-08-10T10:00:00+08:00"), json.dumps({
                             "role": "assistant", "modelID": "deepseek-v4-pro",
                             "time": {"created": millis("2026-08-10T10:00:00+08:00")},
                             "tokens": tokens}))])])

    with_total = build(tmp_path / "incl.db", {"total": 12500, "input": 12000, "output": 500,
                                              "cache": {"read": 8000, "write": 0}})
    sess = sqlite.parse_opencode(sources.BY_ID["opencode"], with_total, year=YEAR, tz=TZ)[0]
    assert (sess.usage.input, sess.usage.cached_input, sess.usage.output) == (4000, 8000, 500)

    no_total = build(tmp_path / "nototal.db", {"input": 12000, "output": 500, "cache": {"read": 8000}})
    sess = sqlite.parse_opencode(sources.BY_ID["opencode"], no_total, year=YEAR, tz=TZ)[0]
    assert (sess.usage.input, sess.usage.cached_input) == (4000, 8000)


def test_opencode_time_created_in_seconds_still_scoped(tmp_path: Path):
    """时间列写成秒的库也要按年剪枝（老版本 opencode 用秒，新版用毫秒）。"""
    db = sqlite_db(tmp_path / "secs.db",
                   ['create table message (id text primary key, session_id text, time_created integer, data text)'],
                   [("message", [
                       ("m1", "s1", int(epoch("2026-08-10T10:00:00+08:00")), json.dumps({
                           "role": "user", "time": {"created": int(epoch("2026-08-10T10:00:00+08:00"))}})),
                       ("m2", "s1", int(epoch("2026-08-10T10:00:09+08:00")), json.dumps({
                           "role": "assistant", "modelID": "deepseek-v4-pro",
                           "tokens": {"input": 100, "output": 20}})),
                   ])])
    sess = sqlite.parse_opencode(sources.BY_ID["opencode"], db, year=YEAR, tz=TZ)[0]
    assert sess.turns == 1 and sess.usage.total == 120
    assert [sl.model for sl in sess.slices] == ["deepseek-v4-pro"]  # 模型名逐轮下沉（§1.3.3：无名轮次整轮不记账）
    assert usage_of(sess.slices) == sess.usage  # I1


def test_opencode_missing_tables_and_old_year_return_empty(tmp_path: Path):
    other = sqlite_db(tmp_path / "other.db", ["create table foo (a text, b integer)"],
                      [("foo", [("x", 1)])])
    assert sqlite.parse_opencode(sources.BY_ID["opencode"], other, year=YEAR, tz=TZ) == []
    assert sqlite.parse_opencode(sources.BY_ID["opencode"], tmp_path / "nope.db", year=YEAR, tz=TZ) == []
    # 只有 2025 的消息 → 本年没有贡献
    old = sqlite_db(tmp_path / "old.db",
                    ['create table session (id text primary key, directory text, time_created integer)',
                     'create table message (id text primary key, session_id text, time_created integer, data text)'],
                    [("message", [("m1", "s1", millis("2025-05-05T10:00:00+08:00"),
                                   json.dumps({"role": "assistant", "tokens": {"input": 10, "output": 5}}))])])
    assert sqlite.parse_opencode(sources.BY_ID["opencode"], old, year=YEAR, tz=TZ) == []


# ---------------------------------------------------------------- Cursor IDE 聊天库


def cursor_db_fixture(tmp_path: Path) -> Path:
    """state.vscdb：cursorDiskKV 里的 composerData:* 与 bubbleId:* 两类键（type 1 = 人，2 = 模型）。"""
    return sqlite_db(
        tmp_path / "Library/Application Support/Cursor/User/globalStorage/state.vscdb",
        ['create table cursorDiskKV (key text primary key, value text)',
         'create table ItemTable (key text primary key, value text)'],
        [("cursorDiskKV", [
            ("composerData:c1", json.dumps({"createdAt": millis("2026-03-02T10:00:00Z"), "name": "改按钮"})),
            ("bubbleId:c1:b1", json.dumps({"type": 1, "text": "把登录按钮换成紫色",
                                          "timingInfo": {"clientStartTime": "2026-03-02T10:00:05Z"}})),
            ("bubbleId:c1:b2", json.dumps({"type": 2, "text": "已改成 var(--accent)",
                                          "timingInfo": {"clientStartTime": "2026-03-02T10:00:09Z"}})),
            ("bubbleId:c2:b1", json.dumps({"type": 1, "text": "去年的对话",
                                          "timingInfo": {"clientStartTime": "2025-03-02T10:00:05Z"}})),
        ])])


def test_cursor_db_bubbles_estimated(tmp_path: Path):
    db = cursor_db_fixture(tmp_path)
    out = sqlite.parse_cursor_db(sources.BY_ID["cursor_db"], db, year=YEAR, tz=TZ)
    assert len(out) == 1  # 一个 composer = 一条 Session（2025 的 c2 被年份过滤掉）
    sess = out[0]
    assert sess.session_id == "c1"
    assert sess.turns == 1  # 2025 的那个 composer 不算
    assert sess.estimated is True and sess.usage.total > 0
    assert sess.slices == ()  # §1.3.4：库里根本没有 usage → 只估算，不编切片
    assert sess.started_at == epoch("2026-03-02T10:00:05Z")


def test_cursor_db_unknown_schema_returns_empty(tmp_path: Path):
    other = sqlite_db(tmp_path / "other.vscdb", ["create table nope (a text)"], [("nope", [("x",)])])
    assert sqlite.parse_cursor_db(sources.BY_ID["cursor_db"], other, year=YEAR, tz=TZ) == []


# ---------------------------------------------------------------- Devin CLI


def devin_fixture(tmp_path: Path, *, spawned: bool = False) -> Path:
    """sessions.db：sessions + message_nodes（chat_message 里带 metadata.metrics）+ subagent_heads。"""
    rows = [
        ("sessions", ["id", "working_directory", "backend_type", "model", "agent_mode", "created_at"],
         [("dev-1", "/Users/dev/proj", "anthropic", "claude-opus-4-8", "normal", millis("2026-09-22T13:00:00Z"))]),
        ("message_nodes", ["session_id", "node_id", "chat_message", "created_at"], [
            ("dev-1", 1, json.dumps({"role": "user", "content": "把 CI 的红灯修掉",
                                     "metadata": {"created_at": "2026-09-22T13:40:00Z"}}),
             millis("2026-09-22T13:40:00Z")),
            ("dev-1", 2, json.dumps({
                "role": "assistant", "content": "改了 workflow",
                "metadata": {"created_at": "2026-09-22T13:43:41Z",
                             "num_tokens": 837,
                             "metrics": {"input_tokens": 13137, "output_tokens": 837,
                                         "cache_read_tokens": 9620, "cache_creation_tokens": None}}}),
             millis("2026-09-22T13:43:41Z")),
        ]),
    ]
    if spawned:
        rows.append(("subagent_heads", ["session_id", "agent_id", "chain_node_id", "kind"],
                     [("dev-1", "agent-7", 3, "worker")]))
    return sqlite_db(
        tmp_path / "sessions.db",
        ['create table sessions (id text primary key, working_directory text not null, backend_type text not null, '
         'model text not null, agent_mode text not null, created_at integer not null, last_activity_at integer, '
         'title text, main_chain_id integer)',
         'create table message_nodes (row_id integer primary key autoincrement, session_id text not null, '
         'node_id integer not null, parent_node_id integer, chat_message text not null, created_at integer not null, '
         'metadata text)',
         'create table subagent_heads (session_id text not null, agent_id text not null, chain_node_id integer not null, '
         'kind text)'],
        rows)


def test_devin_db_metrics_usage(tmp_path: Path):
    db = devin_fixture(tmp_path)
    out = sqlite.parse_devin(sources.BY_ID["devin"], db, year=YEAR, tz=TZ)
    assert len(out) == 1
    sess = out[0]
    # metrics.input_tokens 含缓存读（13137 > 9620），扣掉之后才是四维口径的 input
    assert (sess.usage.input, sess.usage.cached_input, sess.usage.output) == (13137 - 9620, 9620, 837)
    assert sess.turns == 1
    assert sess.session_id == "dev-1"
    assert sess.model == "claude-opus-4-8" and sess.project == ""
    assert getattr(sess, "project_identity", None) is None
    assert getattr(sess, "project_identity_provenance", None) is None
    assert sess.human is True
    assert len(sess.slices) == 1 and sess.slices[0].model == "claude-opus-4-8"
    assert usage_of(sess.slices) == sess.usage  # I1


def test_devin_subagent_session_not_human(tmp_path: Path):
    db = devin_fixture(tmp_path, spawned=True)
    sess = sqlite.parse_devin(sources.BY_ID["devin"], db, year=YEAR, tz=TZ)[0]
    assert sess.human is False


def test_devin_unknown_schema_returns_empty(tmp_path: Path):
    other = sqlite_db(tmp_path / "sessions.db", ["create table nope (a text, b text)"], [("nope", [("x", "y")])])
    assert sqlite.parse_devin(sources.BY_ID["devin"], other, year=YEAR, tz=TZ) == []


# ---------------------------------------------------------------- 十家 jsonl 通用源


def test_kimi_wire_event_stream(tmp_path: Path):
    """Kimi 的 wire.jsonl 是事件流：人话在 context.append_message，助手正文分片到 step.end 才成型。"""
    path = write_jsonl(tmp_path / ".kimi-code/sessions/k1/wire.jsonl", [
        {"type": "context.append_message", "timestamp": "2026-04-05T09:00:00+08:00",
         "message": {"role": "user", "origin": {"kind": "user"}, "content": "把 hook 抽出来"}},
        {"type": "content.part", "timestamp": "2026-04-05T09:00:05+08:00",
         "part": {"type": "text", "text": "可以抽成 useToggle"}},
        {"type": "content.part", "timestamp": "2026-04-05T09:00:06+08:00",
         "part": {"type": "text", "text": "，再补一个测试。"}},
        {"type": "step.end", "timestamp": "2026-04-05T09:00:07+08:00",
         "model": "kimi-k2.7-code",
         "usage": {"input_tokens": 900, "output_tokens": 120, "cache_read_tokens": 600}},
        {"type": "context.append_message", "timestamp": "2026-04-05T09:00:08+08:00",
         "message": {"role": "user", "origin": {"kind": "tool"}, "content": "工具结果回灌"}},
    ])
    sess = jsonl_generic.parse_kimi(sources.BY_ID["kimi"], path, year=YEAR, tz=TZ)
    # §1.2：处理器一律返回 list；这份 wire.jsonl 是一条会话
    assert len(sess) == 1
    one = sess[0]
    assert one.turns == 1  # origin.kind=tool 的不是人打的字
    assert (one.usage.input, one.usage.cached_input, one.usage.output) == (900 - 600, 600, 120)
    assert one.session_id == "k1"  # 固定文件名 wire.jsonl → 会话 id 取上级目录
    assert one.model == "kimi-k2.7-code"
    # step.end 那一轮落一片（input 900 含 600 缓存 → 扣成 300）：模型名随切片下沉（§1.3.2）
    assert [(sl.model, sl.usage.input) for sl in one.slices] == [("kimi-k2.7-code", 300)]
    assert usage_of(one.slices) == one.usage  # I1


# 各家会话文件的真实文件名（发现表里也是按这些名字认的）
FILE_NAMES = {"grok": "chat_history.jsonl", "muse": "session.jsonl", "qoder": "s1.jsonl",
              "codebuddy": "s1.jsonl", "droid": "s1.jsonl", "pi": "s1.jsonl", "openclaw": "s1.jsonl",
              "copilot": "s1.jsonl", "kimi": "wire.jsonl"}

# 十家 jsonl 源的最小真实文件：逐家断言轮次 / 用量 / 模型 / 估算标注（注册表派发测试也复用它）
JSONL_CASES = [
    # Grok CLI：type=user|assistant + content + model_id，用量按 prompt/output/cache_read 别名给
    ("grok", [
        {"type": "user", "content": "跑一下回归", "timestamp": "2026-06-01T10:00:00+08:00"},
        {"type": "assistant", "content": "跑完了", "model_id": "grok-4-7",
         "timestamp": "2026-06-01T10:00:30+08:00",
         "usage": {"prompt_tokens": 1000, "completion_tokens": 200, "cache_read_tokens": 400}},
        {"type": "system", "content": "系统提示"},
    ], {"turns": 1, "input": 600, "cached": 400, "output": 200, "model": "grok-4-7", "estimated": False}),
    # Muse CLI：role/content/message 通用形态 + tokens
    ("muse", [
        {"role": "user", "content": "这段 CSS 为啥不居中", "timestamp": "2026-06-02T10:00:00+08:00"},
        {"role": "assistant", "content": "少写 display:flex", "timestamp": "2026-06-02T10:00:09+08:00",
         "model": "claude-sonnet-4-6", "tokens": {"input": 500, "output": 50, "cached": 100}},
    ], {"turns": 1, "input": 400, "cached": 100, "output": 50, "model": "claude-sonnet-4-6", "estimated": False}),
    # Qoder：Claude Code 同族（type + message.{role,content,usage}）
    ("qoder", [
        {"type": "user", "timestamp": "2026-06-03T10:00:00+08:00",
         "message": {"role": "user", "content": "帮我加个 e2e"}},
        {"type": "assistant", "timestamp": "2026-06-03T10:00:20+08:00", "isSidechain": False,
         "message": {"role": "assistant", "model": "claude-opus-4-8", "content": [{"type": "text", "text": "加了"}],
                     "usage": {"input_tokens": 12, "cache_creation_input_tokens": 300,
                               "cache_read_input_tokens": 90000, "output_tokens": 800}}},
    ], {"turns": 1, "input": 12, "cached": 90000, "cache_write": 300, "output": 800,
        "model": "claude-opus-4-8", "estimated": False}),
    # CodeBuddy：同族字段
    ("codebuddy", [
        {"type": "user", "timestamp": "2026-06-04T10:00:00+08:00", "message": {"role": "user", "content": "起个服务"}},
        {"type": "assistant", "timestamp": "2026-06-04T10:00:10+08:00",
         "message": {"role": "assistant", "model": "claude-sonnet-4-6", "content": "好了",
                     "usage": {"input_tokens": 100, "output_tokens": 20}}},
    ], {"turns": 1, "input": 100, "cached": 0, "output": 20, "model": "claude-sonnet-4-6", "estimated": False}),
    # Droid：同族字段，靠 isSidechain/entrypoint 判分身
    ("droid", [
        {"type": "user", "timestamp": "2026-06-05T10:00:00+08:00", "entrypoint": "sdk-cli",
         "message": {"role": "user", "content": "自动跑的"}},
    ], {"turns": 1, "human": False}),
    # Pi：事件流（session / model_change / message）
    ("pi", [
        {"type": "session", "id": "pi-1", "cwd": "/Users/dev/proj", "timestamp": "2026-06-06T10:00:00+08:00"},
        {"type": "model_change", "modelId": "gpt-5.6", "timestamp": "2026-06-06T10:00:01+08:00"},
        {"type": "message", "timestamp": "2026-06-06T10:00:02+08:00",
         "message": {"role": "user", "content": "看下这个 panic"}},
        {"type": "message", "timestamp": "2026-06-06T10:00:09+08:00",
         "message": {"role": "assistant", "content": "是索引越界"}},
    ], {"turns": 1, "session_id": "pi-1", "model": "gpt-5.6", "estimated": True}),
    # OpenClaw：Pi 同族
    ("openclaw", [
        {"type": "session", "id": "oc-9", "cwd": "/Users/dev/proj", "timestamp": "2026-06-07T10:00:00+08:00"},
        {"type": "message", "timestamp": "2026-06-07T10:00:02+08:00",
         "message": {"role": "user", "content": "换个端口"}},
        {"type": "message", "timestamp": "2026-06-07T10:00:09+08:00",
         "message": {"role": "assistant", "content": "改成 4310"}},
    ], {"turns": 1, "session_id": "oc-9", "estimated": True}),
    # Copilot CLI：type=user.message|assistant.message，正文在 data 里
    ("copilot", [
        {"type": "session.start", "timestamp": "2026-06-08T10:00:00+08:00", "data": {"sessionId": "cop-1"}},
        {"type": "session.model_change", "timestamp": "2026-06-08T10:00:01+08:00", "data": {"newModel": "gpt-6.1"}},
        {"type": "user.message", "timestamp": "2026-06-08T10:00:02+08:00", "data": {"content": "解释下这段汇编"}},
        {"type": "assistant.message", "timestamp": "2026-06-08T10:00:09+08:00", "data": {"content": "是在比对长度"}},
    ], {"turns": 1, "session_id": "cop-1", "model": "gpt-6.1", "estimated": True})
]



@pytest.mark.parametrize(("source_id", "rows", "expect"), JSONL_CASES)
def test_jsonl_generic_profiles(tmp_path: Path, source_id: str, rows: list, expect: dict):
    """十家源各来一份最小真实文件：字段名照各家真实写法，断言轮次 / 用量 / 模型 / 估算标注。"""
    src = sources.BY_ID[source_id]
    name = FILE_NAMES[source_id]
    path = write_jsonl(tmp_path / source_id / name, rows)
    handler = getattr(jsonl_generic, f"parse_{source_id}")
    out = handler(src, path, year=YEAR, tz=TZ)
    assert len(out) == 1, source_id  # 一份文件 = 一条 Session
    sess = out[0]
    assert sess.turns == expect["turns"]
    if "human" in expect:
        assert sess.human is expect["human"]
    if "session_id" in expect:
        assert sess.session_id == expect["session_id"]
    if "model" in expect:
        assert sess.model == expect["model"]
    if "estimated" in expect:
        assert sess.estimated is expect["estimated"]
    for key in ("input", "cached", "cache_write", "output"):
        if key in expect:
            assert getattr(sess.usage, "cached_input" if key == "cached" else key) == expect[key]
    # I1 / §1.3.4：有真 usage 的源切片之和必须等于会话用量；估算出来的会话允许 0 片
    if expect.get("estimated") is False:
        assert usage_of(sess.slices) == sess.usage
    elif expect.get("estimated") is True:
        assert sess.slices == ()


def test_zero_usage_is_explicit_reported_zero_not_estimated(tmp_path: Path):
    """qoder 的四维 usage 明确写成 0 也是可核对证据（第三轮 R2-15）：保留已上报的 0，不再凭正文估算。"""
    path = write_jsonl(tmp_path / "zero/s1.jsonl", [
        {"type": "user", "timestamp": "2026-06-09T10:00:00+08:00",
         "message": {"role": "user", "content": "把这段日志按级别分组统计一下"}},
        {"type": "assistant", "timestamp": "2026-06-09T10:00:20+08:00",
         "message": {"role": "assistant", "model": "qfmodel", "content": [{"type": "text", "text": "用 awk 就行"}],
                     "usage": {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0,
                               "cache_creation_input_tokens": 0}}},
    ])
    sess = jsonl_generic.parse_qoder(sources.BY_ID["qoder"], path, year=YEAR, tz=TZ)[0]
    assert sess.estimated is False and sess.usage.total == 0 and sess.model == "qfmodel"
    assert sess.slices == () and len(sess.zero_usage_evidence) == 1
    assert set(sess.zero_usage_evidence[0].reported) == {"input", "cached_input", "cache_write", "output"}


def test_cursor_transcripts_jsonl(tmp_path: Path):
    """Cursor 的 agent-transcripts 只有 {role, message.content}，没有时间戳 → 估算 + 退回文件 mtime 判年。"""
    path = write_jsonl(tmp_path / ".cursor/projects/slug/agent-transcripts/t1.jsonl", [
        {"role": "user", "message": {"content": [{"type": "text", "text": "把这个函数改成 async"}]}},
        {"role": "assistant", "message": {"content": [{"type": "text", "text": "改成 async 了"}]}},
    ])
    stamp = epoch("2026-08-01T12:00:00+08:00")
    os.utime(path, (stamp, stamp))
    sess = jsonl_generic.parse_cursor(sources.BY_ID["cursor"], path, year=YEAR, tz=TZ)[0]
    assert sess.turns == 1 and sess.estimated is True
    assert sess.slices == ()
    assert sess.started_at == pytest.approx(stamp, abs=1)


def test_jsonl_generic_unknown_format_and_dirty_lines(tmp_path: Path):
    unknown = write_jsonl(tmp_path / "grok/chat_history.jsonl", [{"foo": "bar"}, {"baz": 1}])
    assert jsonl_generic.parse_grok(sources.BY_ID["grok"], unknown, year=YEAR, tz=TZ) == []
    dirty = write_jsonl(tmp_path / "grok2/chat_history.jsonl", [
        "{坏行", "[]", json.dumps({"type": "user", "content": "去年问的", "timestamp": "2025-02-02T10:00:00+08:00"})])
    assert jsonl_generic.parse_grok(sources.BY_ID["grok"], dirty, year=YEAR, tz=TZ) == []


# ---------------------------------------------------------------- 注册表 / 契约面


def test_registry_dispatch_reaches_every_a3_handler(tmp_path: Path):
    """parse_file 经注册表要能调到 A3 的每个处理器（key 与 handlers 表一一对上）。"""
    fixtures = {
        "antigravity": antigravity_fixture(tmp_path),
        "gemini": write_json(tmp_path / "g/chats/session-2026-01-01T00-00.json",
                             {"sessionId": "g", "startTime": "2026-01-01T08:00:00Z",
                              "messages": [{"type": "user", "timestamp": "2026-01-01T08:00:01Z",
                                            "content": "你好"}]}),
        "opencode": opencode_fixture(tmp_path),
        "cursor_db": cursor_db_fixture(tmp_path),
        "devin": devin_fixture(tmp_path),
        "grok": write_jsonl(tmp_path / "gr/chat_history.jsonl",
                            [{"type": "user", "content": "在吗", "timestamp": "2026-06-01T10:00:00+08:00"}]),
    }
    if ZSTD is not None:
        fixtures["dsh"] = dsh_fixture(tmp_path)
    fixtures["hermes"] = write_json(tmp_path / "h/sessions/session_h.json",
                                    {"id": "h1", "created_at": "2026-01-02T09:00:00Z",
                                     "messages": [{"role": "user", "content": "你好"}]})
    fixtures["cline"] = write_json(tmp_path / "c/sessions/cl.messages.json",
                                   [{"role": "user", "content": "拆组件", "ts": millis("2026-01-03T09:00:00Z")}])
    fixtures["kimi"] = write_jsonl(tmp_path / "jsonl/kimi/k9/wire.jsonl", [
        {"type": "context.append_message", "timestamp": "2026-01-04T09:00:00+08:00",
         "message": {"role": "user", "origin": {"kind": "user"}, "content": "抽个 hook"}},
    ])
    fixtures["cursor"] = write_jsonl(tmp_path / "jsonl/cursor/agent-transcripts/t9.jsonl", [
        {"role": "user", "message": {"content": [{"type": "text", "text": "改成 async"}]}},
    ])
    # 十家 jsonl 源也走一遍注册表（文件名照各家的真实命名）
    for case in JSONL_CASES:
        fixtures[case[0]] = write_jsonl(tmp_path / "jsonl" / case[0] / FILE_NAMES[case[0]], case[1])
    covered = 0
    for source_id, path in fixtures.items():
        out = parse_file(sources.BY_ID[source_id], path, year=YEAR, tz=TZ)
        assert out, source_id  # §1.2：parse_file 也返回 list，空列表 = 这条路没产出
        sess = out[0]
        assert sess.source == source_id
        assert sess.agent == sources.BY_ID[source_id].agent
        covered += 1
    # A3 名下 18 条源（antigravity + dsh + 3 条 json + 3 条 sqlite + 10 条 jsonl）全部要能被注册表调到
    assert covered == 18, sorted(fixtures)


def test_every_handler_survives_garbage(tmp_path: Path):
    """脏输入不许抛：文本文件、空文件、目录、不存在的路径，全部降级成 `[]`（I6）。"""
    junk = tmp_path / "junk.bin"
    junk.write_bytes(b"\x00\x01\x02 not json at all")
    empty = tmp_path / "empty"
    empty.mkdir()
    handlers = [antigravity.parse, dsh.parse, gemini.parse_gemini, gemini.parse_hermes, gemini.parse_cline,
                sqlite.parse_opencode, sqlite.parse_cursor_db, sqlite.parse_devin, jsonl_generic.parse_kimi,
                jsonl_generic.parse_grok, jsonl_generic.parse_muse, jsonl_generic.parse_qoder,
                jsonl_generic.parse_codebuddy, jsonl_generic.parse_cursor, jsonl_generic.parse_openclaw,
                jsonl_generic.parse_pi, jsonl_generic.parse_droid, jsonl_generic.parse_copilot]
    for handler in handlers:
        for path in (junk, empty, tmp_path / "missing.bin"):
            assert handler(sources.BY_ID["grok"], path, year=YEAR, tz=TZ) == []


def test_handler_signature_matches_contract():
    """契约 §4.1：parse(source, path, *, year, tz=None) → 关键字参数 year/tz，位置参数只有前两个。"""
    import inspect

    for handler in (antigravity.parse, dsh.parse, gemini.parse_gemini, sqlite.parse_opencode,
                    jsonl_generic.parse_copilot):
        params = list(inspect.signature(handler).parameters.values())
        assert [p.name for p in params[:2]] == ["source", "path"]
        kw = {p.name: p for p in params[2:]}
        assert set(kw) == {"year", "tz"}
        assert kw["year"].default is inspect.Parameter.empty
        assert kw["tz"].default is None
