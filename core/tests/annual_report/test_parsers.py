# WP-A2 解析层单测：用手写的最小真实格式夹具（claude jsonl / codex rollout / zstd 归档 / sqlite 只读）断言精确整数。
# 纪律：只用 tmp_path 造盘，不读真实 $HOME、不联网；zstd 夹具用机器上的 zstd 命令行生成（没有就 skip）。
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from pam.agent_ingest.sources import BY_ID
from pam.annual_report import usage_parsers
from pam.annual_report.parsers import claude, codex
from pam.annual_report.parsers.common import (clean_text, connect_ro, event_year, iter_jsonl, project_of, read_json,
                                              span, text_of, to_epoch)
from pam.annual_report.types import usage_of

UTC = timezone.utc
YEAR = 2026


def _ts(iso: str) -> float:
    """ISO 串 → epoch 秒（测试里所有期望时间都从这里来，不写死数字）。"""
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def _write_jsonl(path: Path, rows: list) -> Path:
    """写 JSONL：dict 走 json，str 原样落（用来造坏行 / 截断行）；父目录按需建。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [row if isinstance(row, str) else json.dumps(row, ensure_ascii=False) for row in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------- claude 夹具

def _claude_rows() -> list[dict]:
    return [
        {"type": "assistant", "timestamp": "2026-12-10T03:42:11.000Z", "cwd": "/Users/dev/proj",
         "sessionId": "sess-claude-1", "entrypoint": "cli", "isSidechain": False,
         "message": {"role": "assistant", "model": "claude-sonnet-4-6",
                     "content": [{"type": "text", "text": "先看日志"}],
                     "usage": {"input_tokens": 12, "cache_creation_input_tokens": 300,
                               "cache_read_input_tokens": 90000, "output_tokens": 800,
                               "service_tier": "standard"}}},
        {"type": "user", "timestamp": "2026-12-10T03:42:20.000Z", "cwd": "/Users/dev/proj",
         "sessionId": "sess-claude-1", "entrypoint": "cli", "isSidechain": False,
         "message": {"role": "user", "content": "<system-reminder>当前目录 /Users/dev/proj，注意别乱跑</system-reminder>"
                                                "帮我看看这个报错，日志在 /Users/dev/proj/run.log\n"
                                                "```python\nraise ValueError(\"boom\")\n```\n"
                                                "参考 https://example.com/a/b\n"
                                                "库在 `/opt/homebrew/lib` 下面"}},
        {"type": "assistant", "timestamp": "2026-12-10T03:43:00.000Z", "cwd": "/Users/dev/proj",
         "sessionId": "sess-claude-1", "entrypoint": "cli", "isSidechain": False,
         "message": {"role": "assistant", "model": "claude-sonnet-4-6",
                     "content": [{"type": "text", "text": "修好了"}],
                     "usage": {"input_tokens": 8, "cache_read_input_tokens": 1000,
                               "cache_creation_input_tokens": 0, "output_tokens": 200,
                               "service_tier": "priority"}}},
    ]


def _claude_file(tmp_path: Path, rows: list[dict] | None = None) -> Path:
    return _write_jsonl(tmp_path / "projects" / "Users-dev-proj" / "uuid-1.jsonl", rows if rows is not None else _claude_rows())


def test_claude_四维与人开判定(tmp_path):
    out = claude.parse(BY_ID["claude"], _claude_file(tmp_path), year=YEAR, tz=UTC)
    assert len(out) == 1 and out[0].session_id == "sess-claude-1"  # §1.2：一个文件签到一条 Session
    session = out[0]
    assert (session.usage.input, session.usage.cached_input, session.usage.cache_write,
            session.usage.output) == (20, 91000, 300, 1000)
    assert session.usage.total == 92320
    assert session.human is True
    assert session.turns == 1
    assert session.model == "claude-sonnet-4-6"
    assert session.cwd == "/Users/dev/proj"
    # cwd basename 只是工作区名，不是项目身份；没有显式来源时不给项目归属。
    assert session.project == ""
    assert getattr(session, "project_identity", None) is None
    assert getattr(session, "project_identity_provenance", None) is None
    assert session.session_id == "sess-claude-1"
    assert session.source == "claude" and session.agent == "claude"
    assert session.service_tier == "priority"  # standard 归空串，priority 保留
    assert session.estimated is False and session.long_context is False
    assert (session.started_at, session.ended_at) == (_ts("2026-12-10T03:42:11Z"), _ts("2026-12-10T03:43:00Z"))
    assert session.user_texts == ["帮我看看这个报错，日志在 参考 库在 下面"]
    # §1.3：两条 assistant 回包各落一片；两轮的 input + cached（90012 / 1008）都远低于 200K → 都不吃长上下文
    assert [sl.usage.input for sl in session.slices] == [12, 8]
    assert [sl.model for sl in session.slices] == ["claude-sonnet-4-6", "claude-sonnet-4-6"]
    # 档位逐轮写死在切片上（standard 是「不放大」的显式档，不许留空串沿用会话档位，否则会被 priority ×2 带上）
    assert [sl.service_tier for sl in session.slices] == ["standard", "priority"]
    assert [sl.long_context for sl in session.slices] == [False, False]
    assert usage_of(session.slices) == session.usage  # I1


def test_claude_sdk_cli_不是人开(tmp_path):
    rows = _claude_rows()
    for row in rows:
        row["entrypoint"] = "sdk-cli"
    out = claude.parse(BY_ID["claude"], _claude_file(tmp_path, rows), year=YEAR, tz=UTC)
    assert len(out) == 1 and out[0].human is False


def test_claude_全是sidechain不算人开(tmp_path):
    rows = _claude_rows()
    for row in rows:
        row["isSidechain"] = True
    session = claude.parse(BY_ID["claude"], _claude_file(tmp_path, rows), year=YEAR, tz=UTC)[0]
    assert session.human is False
    assert session.turns == 0 and session.user_texts == []


def test_claude_sidechain_行不算用户原话也不拉长时间轴(tmp_path):
    rows = [
        {"type": "user", "timestamp": "2026-12-10T03:42:00.000Z", "cwd": "/Users/dev/proj",
         "sessionId": "s1", "entrypoint": "cli", "isSidechain": False,
         "message": {"role": "user", "content": "4090 OOM 显存泄漏"}},
        # U03 埋的干扰行：子 Agent 的 04:18 提示词
        {"type": "user", "timestamp": "2026-12-10T04:18:00.000Z", "cwd": "/Users/dev/proj",
         "sessionId": "s1", "entrypoint": "cli", "isSidechain": True,
         "message": {"role": "user", "content": "子 Agent 的提示词"}},
        {"type": "assistant", "timestamp": "2026-12-10T03:42:30.000Z", "cwd": "/Users/dev/proj",
         "sessionId": "s1", "entrypoint": "cli", "isSidechain": False,
         "message": {"role": "assistant", "model": "claude-opus-4-8", "content": [],
                     "usage": {"input_tokens": 5, "cache_read_input_tokens": 0,
                               "cache_creation_input_tokens": 0, "output_tokens": 7}}},
    ]
    session = claude.parse(BY_ID["claude"], _claude_file(tmp_path, rows), year=YEAR, tz=UTC)[0]
    assert session.turns == 1
    assert session.user_texts == ["4090 OOM 显存泄漏"]
    assert session.ended_at == _ts("2026-12-10T03:42:30Z")
    assert session.usage.output == 7


def test_claude_用户原话上限八条四百字(tmp_path):
    rows = []
    for i in range(10):
        rows.append({"type": "user", "timestamp": f"2026-05-{i + 1:02d}T10:00:00.000Z", "cwd": "/Users/dev/proj",
                     "sessionId": "s2", "entrypoint": "cli", "isSidechain": False,
                     "message": {"role": "user", "content": f"第{i}条：" + "长" * 500}})
    session = claude.parse(BY_ID["claude"], _claude_file(tmp_path, rows), year=YEAR, tz=UTC)[0]
    assert session.turns == 10
    assert len(session.user_texts) == 8
    assert all(len(t) == 400 for t in session.user_texts)


def test_claude_跨年行不进四维也不进原话(tmp_path):
    rows = [
        # 2025 的行：既不算 token，也不算轮次
        {"type": "assistant", "timestamp": "2025-06-01T10:00:00.000Z", "cwd": "/Users/dev/proj",
         "sessionId": "s3", "entrypoint": "cli", "isSidechain": False,
         "message": {"role": "assistant", "model": "claude-sonnet-4-6", "content": [],
                     "usage": {"input_tokens": 999, "cache_read_input_tokens": 9999,
                               "cache_creation_input_tokens": 0, "output_tokens": 999}}},
        {"type": "user", "timestamp": "2025-06-01T10:00:05.000Z", "cwd": "/Users/dev/proj",
         "sessionId": "s3", "entrypoint": "cli", "isSidechain": False,
         "message": {"role": "user", "content": "去年的问题"}},
        {"type": "assistant", "timestamp": "2026-06-01T10:00:00.000Z", "cwd": "/Users/dev/proj",
         "sessionId": "s3", "entrypoint": "cli", "isSidechain": False,
         "message": {"role": "assistant", "model": "claude-sonnet-4-6", "content": [],
                     "usage": {"input_tokens": 1, "cache_read_input_tokens": 2,
                               "cache_creation_input_tokens": 3, "output_tokens": 4}}},
        {"type": "user", "timestamp": "2026-06-01T10:00:05.000Z", "cwd": "/Users/dev/proj",
         "sessionId": "s3", "entrypoint": "cli", "isSidechain": False,
         "message": {"role": "user", "content": "今年的问题"}},
    ]
    session = claude.parse(BY_ID["claude"], _claude_file(tmp_path, rows), year=YEAR, tz=UTC)[0]
    assert (session.usage.input, session.usage.cached_input, session.usage.cache_write,
            session.usage.output) == (1, 2, 3, 4)
    assert session.turns == 1 and session.user_texts == ["今年的问题"]
    assert session.started_at == _ts("2026-06-01T10:00:00Z")
    assert len(session.slices) == 1  # 2025 那一轮既不进四维也不留切片
    assert usage_of(session.slices) == session.usage  # I1


def test_claude_按事件本地年判年(tmp_path):
    # 2025-12-31T20:00Z 在 +08:00 下已经是 2026-01-01 04:00（U08 同一套口径）
    rows = _claude_rows() + [
        {"type": "assistant", "timestamp": "2025-12-31T20:00:00.000Z", "cwd": "/Users/dev/proj",
         "sessionId": "s4", "entrypoint": "cli", "isSidechain": False,
         "message": {"role": "assistant", "model": "claude-sonnet-4-6", "content": [],
                     "usage": {"input_tokens": 100, "cache_read_input_tokens": 0,
                               "cache_creation_input_tokens": 0, "output_tokens": 10}}},
    ]
    from zoneinfo import ZoneInfo

    shanghai = ZoneInfo("Asia/Shanghai")
    kept = claude.parse(BY_ID["claude"], _claude_file(tmp_path, rows), year=YEAR, tz=shanghai)[0]
    dropped = claude.parse(BY_ID["claude"], _claude_file(tmp_path, rows), year=2025, tz=UTC)[0]
    assert kept.usage.input == 120  # 上海视角：20（12 月的行）+ 100（跨年那行算 2026）
    assert dropped.usage.input == 100  # UTC 视角：只有 2025-12-31T20:00Z 这行落在 2025，2026 的行全部不进
    assert dropped.turns == 0 and dropped.usage.output == 10
    assert event_year(_ts("2025-12-31T20:00:00Z"), shanghai) == 2026
    assert event_year(_ts("2025-12-31T20:00:00Z"), UTC) == 2025


def test_claude_空文件与坏行返回可用的空结果(tmp_path):
    empty = _write_jsonl(tmp_path / "empty.jsonl", [])
    assert claude.parse(BY_ID["claude"], empty, year=YEAR, tz=UTC) == []
    broken = tmp_path / "broken.jsonl"
    broken.write_text('{"type":"user","timest', encoding="utf-8")
    assert claude.parse(BY_ID["claude"], broken, year=YEAR, tz=UTC) == []


# ---------------------------------------------------------------- codex 夹具

def _codex_meta(**extra) -> dict:
    payload = {"id": "11111111-1111-1111-1111-111111111111", "session_id": "11111111-1111-1111-1111-111111111111",
               "cwd": "/Users/dev/proj", "originator": "codex_cli_rs", "source": "cli", "thread_source": "user"}
    payload.update(extra)
    return {"timestamp": "2026-03-01T10:00:00.000Z", "type": "session_meta", "payload": payload}


def _token_row(total: dict | None, last: dict | None, *, window: int | None = 272000, ts: str = "2026-03-01T10:00:01.000Z") -> dict:
    info: dict = {}
    if total is not None:
        info["total_token_usage"] = total
    if last is not None:
        info["last_token_usage"] = last
    if window is not None:
        info["model_context_window"] = window
    return {"timestamp": ts, "type": "event_msg", "payload": {"type": "token_count", "info": info}}


def _total(inp: int, cached: int, out: int, reasoning: int, cw: int = 0) -> dict:
    return {"input_tokens": inp, "cached_input_tokens": cached, "cache_write_input_tokens": cw,
            "output_tokens": out, "reasoning_output_tokens": reasoning, "total_tokens": inp + out}


def _last(inp: int, cached: int, out: int, reasoning: int, cw: int = 0) -> dict:
    return _total(inp, cached, out, reasoning, cw)


def _user_item(text: str, ts: str) -> dict:
    return {"timestamp": ts, "type": "response_item",
            "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}}


def test_codex_total首末差与last快照去重(tmp_path):
    last_same = _last(24000, 18000, 1600, 400)
    rows = [
        _codex_meta(),
        {"timestamp": "2026-03-01T10:00:00.500Z", "type": "turn_context",
         "payload": {"cwd": "/Users/dev/proj", "model": "gpt-5.6-codex"}},
        _token_row(_total(100000, 80000, 5000, 1000), _last(20000, 16000, 1000, 200)),
        _token_row(_total(100000, 80000, 5000, 1000), last_same),  # 重复的 last 快照：去重后只算一次
        _token_row(_total(120000, 90000, 8000, 2000), last_same),  # total 继续长，last 仍是同一快照
        _user_item("把测试补上，覆盖 /Users/dev/proj/core/tests", "2026-03-01T10:00:20.000Z"),
    ]
    path = _write_jsonl(tmp_path / "rollout-2026-03-01T10-00-00-11111111-1111-1111-1111-111111111111.jsonl", rows)
    session = codex.parse(BY_ID["codex"], path, year=YEAR, tz=UTC)[0]
    # total 差：input 20000、cached 10000、output 3000；Usage.input 再扣掉缓存
    assert (session.usage.input, session.usage.cached_input, session.usage.cache_write,
            session.usage.output, session.usage.reasoning) == (10000, 10000, 0, 3000, 1000)
    assert session.turns == 1
    assert session.user_texts == ["把测试补上，覆盖"]
    assert session.human is True
    assert session.model == "gpt-5.6-codex"
    assert session.project == ""
    assert getattr(session, "project_identity", None) is None
    assert getattr(session, "project_identity_provenance", None) is None
    assert session.session_id == "11111111-1111-1111-1111-111111111111"
    assert session.long_context is False
    assert (session.started_at, session.ended_at) == (_ts("2026-03-01T10:00:00Z"), _ts("2026-03-01T10:00:20Z"))
    # 口径 2：两条不同的 total 之间只有一轮增量 → 恰好一片；input + cached = 20000 远低于 OpenAI 族 272000
    assert [sl.model for sl in session.slices] == ["gpt-5.6-codex"]
    assert [sl.long_context for sl in session.slices] == [False]
    assert usage_of(session.slices) == session.usage  # I1


def test_codex_没有total时回退last求和(tmp_path):
    rows = [
        _codex_meta(),
        _token_row(None, _last(20000, 16000, 1000, 200)),
        _token_row(None, _last(24000, 18000, 1600, 400)),
        _token_row(None, _last(24000, 18000, 1600, 400)),  # 重复：不算第二遍
    ]
    path = _write_jsonl(tmp_path / "rollout-a.jsonl", rows)
    session = codex.parse(BY_ID["codex"], path, year=YEAR, tz=UTC)[0]
    # 去重后只加前两条：input 44000、cached 34000、output 2600 → Usage.input = 10000
    assert (session.usage.input, session.usage.cached_input, session.usage.output,
            session.usage.reasoning) == (10000, 34000, 2600, 600)
    # 口径 3：去重后两条 last 各一轮 → 两片（重复的快照不生成第二片）
    assert [sl.usage.input for sl in session.slices] == [4000, 6000]
    assert usage_of(session.slices) == session.usage  # I1


def test_codex_fork重放前缀不双算(tmp_path):
    # fork 出来的文件把父会话的历史抄了一遍（巨大的 total 与 last），total 首末差天然吃掉这段前缀
    rows = [
        _codex_meta(forked_from="22222222-2222-2222-2222-222222222222"),
        _token_row(_total(500000, 400000, 30000, 8000), _last(500000, 400000, 30000, 8000)),
        _token_row(_total(560000, 450000, 36000, 9000), _last(60000, 50000, 6000, 1000)),
    ]
    path = _write_jsonl(tmp_path / "rollout-fork.jsonl", rows)
    session = codex.parse(BY_ID["codex"], path, year=YEAR, tz=UTC)[0]
    assert (session.usage.input, session.usage.cached_input, session.usage.output,
            session.usage.reasoning) == (10000, 50000, 6000, 1000)
    assert session.human is True  # 人 fork 出来的会话仍算人开
    assert len(session.slices) == 1  # 父会话重放的前缀落在基线里，不生成切片
    assert usage_of(session.slices) == session.usage  # I1


@pytest.mark.parametrize(("tag", "extra"), [
    ("exec", {"originator": "codex_exec"}),
    ("sdkcli", {"source": "sdk-cli"}),
    ("subagent", {"thread_source": "subagent"}),
    ("subagent-field", {"subagent": "reviewer"}),
    ("forkchild", {"thread_source": "fork_child"}),
])
def test_codex_分身判定(tmp_path, tag, extra):
    rows = [_codex_meta(**extra), _token_row(None, _last(100, 0, 10, 0))]
    path = _write_jsonl(tmp_path / f"rollout-{tag}.jsonl", rows)
    session = codex.parse(BY_ID["codex"], path, year=YEAR, tz=UTC)[0]
    assert session.human is False


def test_codex_模型兜底与单轮长上下文(tmp_path):
    """§1.3.2：长上下文只按**单轮**判，结论随切片下沉；`Session.long_context` 恒 False，窗口字段不参与。

    手算（不是「跑一遍看看」）：total 逐行差 = 第 2 条 total − 第 1 条 total
      = (300011−10, 200000−0, 4001−1, 900−0, 900−0) = (300001, 200000, 4000, 900, 0)
      → Usage.input = 300001 − 200000（Codex 的 input 含缓存，考点 3）= 100001，cached_input = 200000
      → is_long_context 判据 input + cached_input = 100001 + 200000 = 300001 > 272000（OpenAI 族阈值）
        → 这一片 long_context=True。
    """
    rows = [
        _codex_meta(),
        _token_row(_total(10, 0, 1, 0), _last(300001, 200000, 4000, 900)),
        _token_row(_total(300011, 200000, 4001, 900), _last(300001, 200000, 4000, 900)),
    ]
    path = _write_jsonl(tmp_path / "rollout-b.jsonl", rows)
    session = codex.parse(BY_ID["codex"], path, year=YEAR, tz=UTC)[0]
    assert session.model == "gpt-5.6"  # 没有模型字段时按契约兜底
    assert session.long_context is False  # 会话级开关恒 False（§1.3.2，禁止拿整场猜）
    assert [sl.long_context for sl in session.slices] == [True]
    assert session.slices[0].usage.input + session.slices[0].usage.cached_input == 300_001
    assert usage_of(session.slices) == session.usage  # I1

    # 窗口字段（model_context_window）不再参与判定：同一个 300K 的轮次把窗口写成 128000，仍然是长上下文
    rows[1] = _token_row(_total(10, 0, 1, 0), _last(300001, 200000, 4000, 900), window=128000)
    rows[2] = _token_row(_total(300011, 200000, 4001, 900), _last(300001, 200000, 4000, 900), window=128000)
    narrow = codex.parse(BY_ID["codex"], _write_jsonl(tmp_path / "rollout-c.jsonl", rows), year=YEAR, tz=UTC)[0]
    assert [sl.long_context for sl in narrow.slices] == [True]

    # 每一轮自己都低于阈值 → 一片都不许标长上下文（I4：整场大 ≠ 长上下文）
    # 手算：第 2 条 − 第 1 条 = (101000−10, 500−0, 200−1, 40−0) → Usage.input = 100990 − 500 = 100490，
    #       input + cached_input = 100490 + 500 = 100990 < 272000 → False
    rows[1] = _token_row(_total(10, 0, 1, 0), _last(1000, 500, 100, 10), window=None)
    rows[2] = _token_row(_total(101000, 500, 200, 40), _last(100000, 0, 100, 30), window=None)
    small = codex.parse(BY_ID["codex"], _write_jsonl(tmp_path / "rollout-d.jsonl", rows), year=YEAR, tz=UTC)[0]
    assert small.long_context is False
    assert small.slices and not any(sl.long_context for sl in small.slices)
    assert usage_of(small.slices) == small.usage  # I1


def test_codex_跨年份过滤(tmp_path):
    rows = [
        _codex_meta(),
        _token_row(_total(900000, 800000, 50000, 9000), _last(900000, 800000, 50000, 9000),
                   ts="2025-11-03T10:00:00.000Z"),
        _user_item("去年的问题", "2025-11-03T10:00:05.000Z"),
        _token_row(_total(1000, 0, 100, 0), _last(1000, 0, 100, 0), ts="2026-11-03T10:00:00.000Z"),
        _user_item("今年的问题", "2026-11-03T10:00:05.000Z"),
    ]
    path = _write_jsonl(tmp_path / "rollout-year.jsonl", rows)
    session = codex.parse(BY_ID["codex"], path, year=YEAR, tz=UTC)[0]
    # 年内只有一条 total（首末相同 → 差为 0），2025 的 900k 一点没进来
    assert (session.usage.input, session.usage.cached_input, session.usage.output) == (0, 0, 0)
    assert session.slices == ()  # 年内一条增量都没有 → 0 片（源里有 usage 就不许退化成估算）
    assert session.turns == 1 and session.user_texts == ["今年的问题"]
    # session_meta 是 2026-03-01，年内最早的一条；11 月那行 2026 的是最晚
    assert (session.started_at, session.ended_at) == (_ts("2026-03-01T10:00:00Z"), _ts("2026-11-03T10:00:05Z"))


def test_codex_event_msg_与_response_item_只取一份(tmp_path):
    rows = [
        _codex_meta(),
        {"timestamp": "2026-03-01T10:00:10.000Z", "type": "event_msg",
         "payload": {"type": "user_message", "message": "同一个提示，事件流里也记一遍"}},
        _user_item("同一个提示，事件流里也记一遍", "2026-03-01T10:00:10.000Z"),
    ]
    path = _write_jsonl(tmp_path / "rollout-dup.jsonl", rows)
    session = codex.parse(BY_ID["codex"], path, year=YEAR, tz=UTC)[0]
    assert session.turns == 1 and session.user_texts == ["同一个提示，事件流里也记一遍"]


def test_codex_zstd_归档(tmp_path):
    zstd = shutil.which("zstd") or "/opt/homebrew/bin/zstd"
    if not Path(zstd).exists():
        pytest.skip("机器上没有 zstd 命令行，跳过压缩夹具")
    rows = [
        _codex_meta(),
        _token_row(_total(100000, 80000, 5000, 1000), _last(20000, 16000, 1000, 200)),
        _token_row(_total(120000, 90000, 8000, 2000), _last(24000, 18000, 1600, 400)),
        _user_item("压缩文件里也要读出来", "2026-03-01T10:00:20.000Z"),
    ]
    plain = _write_jsonl(tmp_path / "rollout-z.jsonl", rows)
    packed = tmp_path / "rollout-z.jsonl.zst"
    subprocess.run([zstd, "-q", "-f", str(plain), "-o", str(packed)], check=True)
    session = codex.parse(BY_ID["codex"], packed, year=YEAR, tz=UTC)[0]
    assert (session.usage.input, session.usage.cached_input, session.usage.output) == (10000, 10000, 3000)
    assert session.turns == 1 and session.user_texts == ["压缩文件里也要读出来"]
    assert len(session.slices) == 1
    assert usage_of(session.slices) == session.usage  # I1
    # common.iter_jsonl 对压缩归档同样逐行给 dict
    assert sum(1 for _ in iter_jsonl(packed)) == len(rows)


# ---------------------------------------------------------------- common

def test_iter_jsonl_跳坏行与超长行(tmp_path):
    path = tmp_path / "mixed.jsonl"
    big = json.dumps({"type": "user", "text": "x" * 400})
    path.write_text("\n".join([
        json.dumps({"type": "user", "n": 1}),
        '{"type":"user","trunc',  # 坏行
        big,  # 超过 max_line=200 的超长行
        "[1,2]",  # 非 dict
        "",  # 空行
        json.dumps({"type": "user", "n": 2}),
    ]) + "\n", encoding="utf-8")
    got = list(iter_jsonl(path, max_line=200))
    assert [row["n"] for row in got] == [1, 2]


def test_read_json(tmp_path):
    good = tmp_path / "session-1.json"
    good.write_text(json.dumps({"sessionId": "g1", "messages": []}), encoding="utf-8")
    assert read_json(good) == {"sessionId": "g1", "messages": []}
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert read_json(bad) is None
    assert read_json(tmp_path / "missing.json") is None


def test_to_epoch_认多种时间形态():
    assert to_epoch("2026-12-10T03:42:11.000Z") == _ts("2026-12-10T03:42:11Z")
    assert to_epoch("2026-12-10T11:42:11+08:00") == _ts("2026-12-10T03:42:11Z")
    assert to_epoch("2026-12-10T11:42:11+0800") == _ts("2026-12-10T03:42:11Z")
    assert to_epoch("2026-12-10T03:42:11") == _ts("2026-12-10T03:42:11Z")  # 无时区按 UTC
    assert to_epoch(1765338131) == 1765338131.0  # 秒
    assert to_epoch(1765338131000) == 1765338131.0  # 毫秒
    assert to_epoch("1765338131") == 1765338131.0  # 数字串
    assert to_epoch(1765338131000000) == 1765338131.0  # 微秒
    assert to_epoch(None) is None
    assert to_epoch(True) is None
    assert to_epoch("不是时间") is None
    assert to_epoch(0) is None


def test_connect_ro_只读(tmp_path):
    db = tmp_path / "opencode.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE message(id TEXT PRIMARY KEY, data TEXT)")
    conn.execute("INSERT INTO message VALUES ('m1', '{\"tokens\":1}')")
    conn.commit()
    conn.close()
    ro = connect_ro(db)
    assert ro is not None
    assert ro.execute("SELECT data FROM message").fetchone()[0] == '{"tokens":1}'
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("INSERT INTO message VALUES ('m2', 'x')")
    ro.close()
    assert connect_ro(tmp_path / "nope.db") is None


def test_clean_text_去标签代码块链接路径():
    raw = ("<system-reminder>当前目录 /Users/dev/proj，注意别乱跑</system-reminder>"
           "帮我看看这个报错，日志在 /Users/dev/proj/run.log\n"
           "```python\nraise ValueError(\"boom\")\n```\n"
           "参考 https://example.com/a/b\n"
           "库在 `/opt/homebrew/lib` 下面")
    cleaned = clean_text(raw)
    assert cleaned == "帮我看看这个报错，日志在 参考 库在 下面"
    assert "```" not in cleaned and "http" not in cleaned and "/Users" not in cleaned
    assert "<system-reminder" not in cleaned and "\n" not in cleaned
    assert clean_text("") == ""
    assert clean_text("C:\\Users\\dev\\proj\\a.py 编译失败") == "编译失败"


def test_text_of_几种形状():
    assert text_of("直接字符串") == "直接字符串"
    assert text_of([{"type": "text", "text": "第一段"}, {"type": "tool_use", "name": "x"},
                    {"type": "input_text", "text": "第二段"}]) == "第一段\n第二段"
    assert text_of({"text": "字典里的正文"}) == "字典里的正文"
    assert text_of({"content": [{"type": "text", "text": "嵌套"}]}) == "嵌套"
    assert text_of([{"type": "tool_result", "content": "结果"}]) == ""
    assert text_of(None) == ""


def test_span_与_project_of():
    assert span([]) == (0.0, 0.0)
    assert span([3.0, 1.0, 2.0]) == (1.0, 3.0)
    assert span([0.0, 0.0]) == (0.0, 0.0)
    assert project_of("/Users/dev/proj/") == "proj"
    assert project_of("C:\\Users\\dev\\proj") == "proj"
    assert project_of("") == "unknown"


# ---------------------------------------------------------------- usage_parsers

def test_estimate_四字符一token():
    usage = usage_parsers.estimate(["x" * 480])
    assert (usage.input, usage.output, usage.cached_input, usage.cache_write) == (120, 15, 0, 0)
    assert usage_parsers.estimate([]) == usage_parsers.Usage()
    assert usage_parsers.estimate(["", None]) == usage_parsers.Usage()  # type: ignore[list-item]


def test_normalize_openai_口径要扣缓存():
    usage = usage_parsers.normalize({"prompt_tokens": 1000, "completion_tokens": 100,
                                     "prompt_tokens_details": {"cached_tokens": 800},
                                     "reasoning_tokens": 40}, "codex")
    assert usage is not None
    assert (usage.input, usage.cached_input, usage.output, usage.reasoning) == (200, 800, 100, 40)


def test_normalize_claude_口径不扣缓存():
    usage = usage_parsers.normalize({"input_tokens": 500, "cache_read_input_tokens": 9000,
                                     "cache_creation_input_tokens": 300, "output_tokens": 80}, "claude")
    assert usage is not None
    assert (usage.input, usage.cached_input, usage.cache_write, usage.output) == (500, 9000, 300, 80)


def test_normalize_dsh_与_antigravity_要扣缓存():
    dsh = usage_parsers.normalize({"inputTokens": 12000, "outputTokens": 800, "cacheReadTokens": 8000}, "dsh")
    assert dsh is not None
    assert (dsh.input, dsh.cached_input, dsh.output) == (4000, 8000, 800)
    anti = usage_parsers.normalize({"input_tokens": 12000, "cache_read_tokens": 8000, "output_tokens": 900},
                                   "antigravity")
    assert anti is not None
    assert (anti.input, anti.cached_input, anti.output) == (4000, 8000, 900)


def test_normalize_opencode_嵌套缓存且不重复扣():
    # 实测样本：message.data.tokens 的 total = input + cache.read + cache.write + output + reasoning
    # （10854 = 8951 + 1792 + 0 + 69 + 42）→ input 已不含缓存读，不能再扣一次
    usage = usage_parsers.normalize({"input": 8951, "output": 69, "reasoning": 42,
                                     "cache": {"read": 1792, "write": 0}}, "opencode")
    assert usage is not None
    assert (usage.input, usage.cached_input, usage.cache_write, usage.output,
            usage.reasoning) == (8951, 1792, 0, 69, 42)


def test_normalize_缓存比输入还大时不再扣():
    # .dsh 实测 inputTokens=19 / cacheReadTokens=14919、antigravity 实测 input_tokens=2301 / cache_read_tokens=17101：
    # 含缓存口径下 cached 不可能大于 input，这种行只能是已经扣过缓存的
    dsh = usage_parsers.normalize({"inputTokens": 19, "cacheReadTokens": 14919, "outputTokens": 5}, "dsh")
    assert dsh is not None
    assert (dsh.input, dsh.cached_input, dsh.output) == (19, 14919, 5)
    anti = usage_parsers.normalize({"input_tokens": 2301, "cache_read_tokens": 17101, "output_tokens": 100},
                                   "antigravity")
    assert anti is not None
    assert (anti.input, anti.cached_input, anti.output) == (2301, 17101, 100)


def test_normalize_认不出返回None():
    assert usage_parsers.normalize({}, "claude") is None
    assert usage_parsers.normalize({"note": "no usage"}, "codex") is None


def test_is_estimated_source():
    assert usage_parsers.is_estimated_source("cursor") is True
    assert usage_parsers.is_estimated_source("muse") is True
    assert usage_parsers.is_estimated_source("cline") is True
    assert usage_parsers.is_estimated_source("claude") is False
    assert usage_parsers.is_estimated_source("") is False
