# W03a / CONTRACT-v4.2 §1 的 Codex 专项单测：`parse -> list[Session]` + 逐轮 `UsageSlice`。
# 纪律：只用 tmp_path 造盘，不读真实 $HOME、不联网、不加依赖；夹具按真实 rollout 的形状手写
# （`session_meta` → `turn_context` → `event_msg:token_count` 双快照 → `response_item` 对话）。
#
# 本文件钉住的五条口径：
#   I1  `session.usage == usage_of(session.slices)`（两条记账路径各断言一次）；
#   I3  单轮 input+cached 超阈值 → **只有那一片** `long_context=True`，`Session.long_context` 恒 False；
#   I4  整场累计大、但每一轮都小 → 0 条长上下文切片（2,144 场被整体乘 2× 的根因）；
#   快照去重 / fork 前缀：同一 `total` 多行只记一次，fork 重放的前缀不双算，`total` 与 `last` 两条路径不并行记账；
#   脏数据：`[]`，永不抛（I6）。
from __future__ import annotations

import json
import shutil
import subprocess
from datetime import timezone
from pathlib import Path
from typing import Any

import pytest

from pam.agent_ingest.sources import BY_ID
from pam.annual_report.parsers import codex
from pam.annual_report.pricing import is_long_context
from pam.annual_report.types import Session, Usage, usage_of

UTC = timezone.utc
YEAR = 2026
SID = "11111111-1111-1111-1111-111111111111"
TS = "2026-03-01T10:00:00.000Z"
GPT = "gpt-5.6-codex"  # 本机 rollout 的真实模型名形状
ZSTD = shutil.which("zstd") or ("/opt/homebrew/bin/zstd" if Path("/opt/homebrew/bin/zstd").exists() else None)


# ---------------------------------------------------------------- 夹具（真实 rollout 形状）


def _write(path: Path, rows: list[Any]) -> Path:
    """写 JSONL：dict 走 json、str 原样落（造坏行用）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [row if isinstance(row, str) else json.dumps(row, ensure_ascii=False) for row in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _meta(ts: str = TS, **extra: Any) -> dict:
    """`session_meta`：默认「本机 Codex CLI 人开」的形状，用例按需覆盖。

    `session_meta` 自己的时间戳也算一行年内行（census 的 started_at 就用它），造「整份文件都在年外」
    的用例时要把 ts 一起挪到旧年份。
    """
    payload: dict[str, Any] = {"id": SID, "session_id": SID, "cwd": "/Users/dev/proj",
                               "originator": "codex_cli_rs", "source": "cli", "thread_source": "user"}
    payload.update(extra)
    return {"timestamp": ts, "type": "session_meta", "payload": payload}


def _counts(inp: int, cached: int = 0, out: int = 0, reasoning: int = 0, cw: int = 0) -> dict:
    """一份 token 快照（`total_token_usage` / `last_token_usage` 同形）。"""
    return {"input_tokens": inp, "cached_input_tokens": cached, "cache_write_input_tokens": cw,
            "output_tokens": out, "reasoning_output_tokens": reasoning, "total_tokens": inp + out}


def _token(total: dict | None, last: dict | None, ts: str = TS, window: int = 272000) -> dict:
    """`event_msg:token_count`：真实 rollout 两快照都给，用例可只给一个。"""
    info: dict[str, Any] = {}
    if window:
        info["model_context_window"] = window
    if total is not None:
        info["total_token_usage"] = total
    if last is not None:
        info["last_token_usage"] = last
    return {"timestamp": ts, "type": "event_msg", "payload": {"type": "token_count", "info": info}}


def _context(model: str, ts: str = TS) -> dict:
    """`turn_context`：Codex 把「这一轮用的模型」写在这里。"""
    return {"timestamp": ts, "type": "turn_context",
            "payload": {"turn_id": "t1", "cwd": "/Users/dev/proj", "model": model, "effort": "medium"}}


def _user(text: str, ts: str = "2026-03-01T10:00:20.000Z") -> dict:
    return {"timestamp": ts, "type": "response_item",
            "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}}


def _assistant(text: str, ts: str = "2026-03-01T10:00:30.000Z") -> dict:
    return {"timestamp": ts, "type": "response_item",
            "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}}


def _parse(path: Path, year: int = YEAR) -> list[Session]:
    return codex.parse(BY_ID["codex"], path, year=year, tz=UTC)


def _one(path: Path, year: int = YEAR) -> Session:
    """绝大多数 rollout 只产出一条 Session：顺手把契约 §1.2 的返回形状断言掉。"""
    out = _parse(path, year)
    assert isinstance(out, list) and len(out) == 1
    session = out[0]
    assert isinstance(session, Session)
    return session


# ---------------------------------------------------------------- §1.2 返回形状


def test_parse_返回_list_且一份_rollout_一场会话(tmp_path: Path) -> None:
    """`parse` 的签名从 `Session | None` 变成 `list[Session]`：一份 rollout 就是一场会话，签到给 1 条。"""
    path = _write(tmp_path / "rollout-a.jsonl", [
        _meta(), _context(GPT),
        _token(_counts(10000, 8000, 1000, 200), _counts(10000, 8000, 1000, 200)),
        _token(_counts(30000, 20000, 3000, 600), _counts(20000, 12000, 2000, 400)),
        _user("把测试补上"),
    ])
    out = _parse(path)
    assert isinstance(out, list) and len(out) == 1 and isinstance(out[0], Session)
    assert out[0].session_id == SID and out[0].model == GPT


# ---------------------------------------------------------------- I1 / 逐轮切片


def test_I1_total_逐行差路径的切片之和等于会话用量(tmp_path: Path) -> None:
    """口径 2：total 逐行做差 → 一轮一片；`usage ≡ usage_of(slices)`（I1）。"""
    path = _write(tmp_path / "rollout-i1-total.jsonl", [
        _meta(), _context(GPT),
        _token(_counts(10000, 8000, 1000, 200), None),
        _token(_counts(30000, 20000, 3000, 600), _counts(20000, 12000, 2000, 400)),
        _user("第二轮才是我真正问的那句"),
    ])
    session = _one(path)
    # 逐行差 = (20000, 12000, 0, 2000, 400)；Usage.input 再扣掉缓存
    assert session.usage == Usage(input=8000, cached_input=12000, cache_write=0, output=2000, reasoning=400)
    assert len(session.slices) == 1
    assert session.slices[0].usage == session.usage
    assert session.slices[0].model == GPT
    assert session.usage == usage_of(session.slices)  # I1
    assert session.long_context is False  # §1.3.2：会话级开关恒 False


def test_I1_last_去重求和路径的切片之和等于会话用量(tmp_path: Path) -> None:
    """口径 3：整份文件没有 total 时才回退 last；last 本身就是单轮增量，去重后一轮一片（I1）。"""
    path = _write(tmp_path / "rollout-i1-last.jsonl", [
        _meta(), _context(GPT),
        _token(None, _counts(20000, 16000, 1000, 200)),
        _token(None, _counts(24000, 18000, 1600, 400)),
        _token(None, _counts(24000, 18000, 1600, 400)),  # 同一条快照写了第二遍：只算一次
    ])
    session = _one(path)
    assert session.usage == Usage(input=10000, cached_input=34000, cache_write=0, output=2600, reasoning=600)
    assert len(session.slices) == 2  # 重复快照没有变成第三个切片
    assert session.usage == usage_of(session.slices)  # I1
    assert all(not s.long_context for s in session.slices)
    assert session.estimated is False


@pytest.mark.parametrize(("turn_ids", "same_time", "expect_slices", "expect_total"), [
    pytest.param(("t1", "t2", "t3"), True, 3, 419, id="distinct-ids-same-time"),
    pytest.param(("t1", "t2", "t1"), False, 2, 314, id="replayed-id"),
    pytest.param((None, None, None), False, 3, 419, id="anonymous-new-context"),
    pytest.param((None, None, None), True, 2, 314, id="anonymous-replayed-context"),
    pytest.param(None, False, 2, 314, id="no-context"),
])
def test_last_only_turn_scope(tmp_path: Path, turn_ids: tuple[str | None, ...] | None,
                              same_time: bool, expect_slices: int, expect_total: int) -> None:
    """首尾两次用量相同。不同轮要分别计入，同一轮重放或缺少轮次证据时只记一次。"""
    a, b = _counts(100, 50, 5), _counts(200, 40, 9)
    rows = [_meta()]
    for i, count in enumerate((a, b, a)):
        stamp = f"2026-03-01T10:00:{i}0.000Z"
        if turn_ids is not None:
            ctx = _context(GPT, ts=TS if same_time else stamp)
            if turn_ids[i] is None:
                ctx["payload"].pop("turn_id")
            else:
                ctx["payload"]["turn_id"] = turn_ids[i]
            rows.append(ctx)
        rows.append(_token(None, count, ts=stamp))
        rows.append(_token(None, count, ts=f"2026-03-01T10:00:{i}1.000Z"))  # 同轮再次上报
    session = _one(_write(tmp_path / "rollout-last-scope.jsonl", rows))
    assert len(session.slices) == expect_slices
    assert session.usage.total == expect_total
    assert usage_of(session.slices) == session.usage


def test_一轮一片_模型随轮绑定(tmp_path: Path) -> None:
    """切片把「这一轮的 token」与「这一轮跑的模型」绑死：中途换模型，两片各记各的模型。"""
    path = _write(tmp_path / "rollout-model-switch.jsonl", [
        _meta(), _context("gpt-5.5"),
        _token(_counts(1000, 0, 100), None),
        _token(_counts(4000, 0, 500), _counts(3000, 0, 400)),
        _context("gpt-6.1-terra"),
        _token(_counts(9000, 4000, 1200), _counts(5000, 4000, 700)),
    ])
    session = _one(path)
    assert [s.model for s in session.slices] == ["gpt-5.5", "gpt-6.1-terra"]
    assert [s.usage.input for s in session.slices] == [3000, 1000]
    assert session.usage == usage_of(session.slices)


# ---------------------------------------------------------------- I3 单轮长上下文


def test_I3_单轮超阈值只落在那一片上(tmp_path: Path) -> None:
    """§1.3.2 / I3：一轮 input+cached 超 272K → 那一片 `long_context=True`，别的片与会话级都不受影响。"""
    path = _write(tmp_path / "rollout-i3.jsonl", [
        _meta(), _context("gpt-5.6"),
        _token(_counts(50_000, 40_000, 1_000), None),
        _token(_counts(350_000, 40_000, 9_000), _counts(300_000, 0, 8_000)),  # 这一轮喂了 30 万 token
        _token(_counts(353_000, 40_000, 9_400), _counts(3_000, 0, 400)),  # 紧接着的小轮
    ])
    session = _one(path)
    assert len(session.slices) == 2
    big, small = session.slices
    assert (big.usage.input, big.usage.cached_input) == (300_000, 0)
    assert big.long_context is True
    assert is_long_context("gpt-5.6", big.usage) is True  # 与 pricing 的口径一致（阈值 272K）
    assert small.long_context is False
    assert sum(1 for s in session.slices if s.long_context) == 1
    assert session.long_context is False  # 会话级恒 False，别再拿整场累计猜


def test_I4_整场大但逐轮小则零长上下文(tmp_path: Path) -> None:
    """I4：40 轮 × 8K 的长会话（整场 31 万 > 272K），每一轮都小 → **0 条** `long_context=True`。"""
    rows: list[dict] = [_meta(), _context("gpt-5.6")]
    for i in range(1, 41):
        rows.append(_token(_counts(8_000 * i, 0, 200 * i, 20 * i), _counts(8_000, 0, 200, 20)))
    session = _one(_write(tmp_path / "rollout-i4.jsonl", rows))
    assert session.usage.total == 40 * 8200
    assert len(session.slices) == 40
    assert sum(1 for s in session.slices if s.long_context) == 0
    assert all(s.usage.input + s.usage.cached_input <= 272_000 for s in session.slices)
    assert session.usage == usage_of(session.slices)


# ---------------------------------------------------------------- 快照去重 / fork 前缀


def test_同一_total_多行只记一次(tmp_path: Path) -> None:
    """同一份 total 快照被写了多行（真实 rollout 的流式重复形态）→ 差值全零，只记一次。"""
    t1, t2 = _counts(10_000, 5_000, 800), _counts(40_000, 20_000, 3_800)
    path = _write(tmp_path / "rollout-dup-total.jsonl", [
        _meta(), _context(GPT),
        _token(t1, _counts(10_000, 5_000, 800)),
        _token(t1, _counts(10_000, 5_000, 800)),  # 重复
        _token(t1, _counts(10_000, 5_000, 800)),  # 再重复
        _token(t2, _counts(30_000, 15_000, 3_000)),
        _token(t2, _counts(30_000, 15_000, 3_000)),  # 重复
    ])
    session = _one(path)
    assert len(session.slices) == 2
    assert session.usage == Usage(input=20_000, cached_input=20_000, cache_write=0, output=3_800, reasoning=0)
    assert session.usage == usage_of(session.slices)


def test_fork_重放前缀不双算(tmp_path: Path) -> None:
    """fork：基线 total 里已经含父会话的历史，`total` 与 `last` 两条路径绝不并行记账。

    夹具按真实 fork 形状写：`forked_from` + 首行 total 是 50 万（重放的前缀）+ 第二行只多了 6 万。
    首次回包 11,000，后续增量 64,000，其余为历史。
    """
    path = _write(tmp_path / "rollout-fork.jsonl", [
        _meta(forked_from="22222222-2222-2222-2222-222222222222", thread_source="user"),
        _context(GPT),
        _token(_counts(500_000, 400_000, 8_000, 2_000), _counts(10_000, 8_000, 1_000, 500)),
        _token(_counts(560_000, 450_000, 12_000, 3_000), _counts(60_000, 50_000, 4_000, 1_000)),
    ])
    session = _one(path)
    assert session.usage == Usage(input=12_000, cached_input=58_000, cache_write=0, output=5_000, reasoning=1_500)
    assert session.usage.total == 75_000
    assert len(session.slices) == 2
    assert usage_of(session.slices) == session.usage
    assert session.human is True  # 人 fork 出来的会话仍算人开


def test_total_优先于_last_不并行记账(tmp_path: Path) -> None:
    """有 total 时，只有首轮取 last。"""
    path = _write(tmp_path / "rollout-both.jsonl", [
        _meta(), _context(GPT),
        _token(_counts(1_000, 0, 100), _counts(1_000, 0, 100)),
        _token(_counts(5_000, 0, 900), _counts(4_000, 0, 800)),
    ])
    session = _one(path)
    assert session.usage == Usage(input=5_000, cache_write=0, output=900)
    assert len(session.slices) == 2


# ---------------------------------------------------------------- 占位模型 / 估算


def test_占位模型轮次不进切片也不进_usage(tmp_path: Path) -> None:
    """§1.3.3：这一轮报 `unknown` → 整轮不记账（账单里不许出现无模型的幽灵切片）。"""
    path = _write(tmp_path / "rollout-placeholder.jsonl", [
        _meta(), _context(GPT),
        _token(_counts(1_000, 0, 100), None),
        _context("unknown"),  # 这一轮模型名是占位
        _token(_counts(21_000, 0, 1_100), _counts(20_000, 0, 1_000)),
        _context("gpt-5.6"),
        _token(_counts(26_000, 0, 1_600), _counts(5_000, 0, 500)),
    ])
    session = _one(path)
    assert len(session.slices) == 1
    assert session.slices[0].model == "gpt-5.6"
    assert session.usage == Usage(input=5_000, output=500)
    assert session.usage == usage_of(session.slices)


def test_没有模型名时保留用量不猜模型(tmp_path: Path) -> None:
    path = _write(tmp_path / "rollout-nomodel.jsonl", [
        _meta(),
        _token(_counts(1_000, 0, 100), None),
        _token(_counts(3_000, 0, 300), _counts(2_000, 0, 200)),
    ])
    session = _one(path)
    assert session.model == ""
    assert [s.model for s in session.slices] == [""]
    assert session.usage == Usage(input=2_000, output=200)


def test_源里没有_usage_时估算且不造假切片(tmp_path: Path) -> None:
    """§1.3.4：HF 轨迹形态（一行 token_count 都没有）→ estimated=True，`slices` 必须是空的。"""
    path = _write(tmp_path / "rollout-no-usage.jsonl", [
        _meta(), _context("gpt-5.5"),
        _user("帮我看看这段脚本为什么 OOM"),
        {"timestamp": "2026-03-01T10:00:31.000Z", "type": "response_item",
         "payload": {"type": "function_call", "name": "shell_command", "arguments": '{"cmd":"dmesg | tail"}',
                     "call_id": "c1"}},
        _assistant("内存打满了，4090 上也一样"),
    ])
    session = _one(path)
    assert session.estimated is True
    assert session.usage.total > 0
    assert session.slices == ()  # 估算轮不许生成幽灵切片（估算额度只落在 Session.usage 上）
    assert usage_of(session.slices) == Usage()  # I1 只约束 slices 非空时；空切片累加必须是零
    assert session.long_context is False


# ---------------------------------------------------------------- 真人 / 分身


@pytest.mark.parametrize(("tag", "extra", "expect_human"), [
    ("codex_cli", {"originator": "codex_cli_rs", "source": "cli", "thread_source": "user"}, True),
    ("codex_desktop", {"originator": "Codex Desktop", "source": "vscode", "thread_source": "user"}, True),
    ("codex_exec", {"originator": "codex_exec", "source": "exec"}, False),
    ("subagent_thread", {"originator": "Codex Desktop", "thread_source": "subagent"}, False),
    ("subagent_source", {"originator": "Codex Desktop",
                         "source": {"subagent": {"thread_spawn": {"depth": 1}}}}, False),
    ("sdk_cli", {"source": "sdk-cli"}, False),
    ("fork_child", {"thread_source": "fork_child"}, False),
    ("agent_created", {"thread_source": "agent_created_thread"}, False),
])
def test_真人_分身判定不变(tmp_path: Path, tag: str, extra: dict, expect_human: bool) -> None:
    """v3.3 §8.1 的判定表逐条保住（本任务只改记账，不改人开/分身口径）。"""
    path = _write(tmp_path / f"rollout-{tag}.jsonl", [
        _meta(**extra),
        _token(_counts(1_000, 0, 100), _counts(1_000, 0, 100)),
        _user("这条算不算人开的会话"),
    ])
    session = _one(path)
    assert session.human is expect_human
    assert session.turns == 1  # 两种判定都不许把轮次吃掉


# ---------------------------------------------------------------- 跨年 / 脏数据


def test_跨年只记目标年的轮次(tmp_path: Path) -> None:
    """2025 的 token 行既不进基线也不进增量；2025 的用户原话也不进 turns（按行判年）。"""
    path = _write(tmp_path / "rollout-year.jsonl", [
        _meta(),
        _token(_counts(900_000, 800_000, 50_000), _counts(900_000, 800_000, 50_000),
               ts="2025-11-03T10:00:00.000Z"),
        _user("去年的问题", ts="2025-11-03T10:00:05.000Z"),
        _token(_counts(1_000, 0, 100), _counts(1_000, 0, 100), ts="2026-11-03T10:00:00.000Z"),
        _token(_counts(4_000, 0, 400), _counts(3_000, 0, 300), ts="2026-11-03T10:00:01.000Z"),
        _user("今年的问题", ts="2026-11-03T10:00:05.000Z"),
    ])
    session = _one(path)
    assert session.usage == Usage(input=4_000, output=400)
    assert session.usage == usage_of(session.slices)
    assert session.turns == 1 and session.user_texts == ["今年的问题"]


def test_只有年外行时返回空列表(tmp_path: Path) -> None:
    """整份文件没有目标年的行 → `[]`（老口径的 None 换成空列表）。"""
    path = _write(tmp_path / "rollout-old.jsonl", [
        _meta(ts="2025-03-01T09:59:00.000Z"),  # meta 自己也必须挪到旧年份
        _token(_counts(1_000, 0, 100), _counts(1_000, 0, 100), ts="2025-03-01T10:00:00.000Z"),
        _user("去年的问题", ts="2025-03-01T10:00:05.000Z"),
    ])
    assert _parse(path) == []


def test_脏行与坏文件返回空列表不抛(tmp_path: Path) -> None:
    """I6：全是坏行 / 非对象行 / 截断行 / 无时间戳 → 没有年内行 → `[]`；不存在与目录也不抛。"""
    dirty = _write(tmp_path / "rollout-dirty.jsonl", [
        "{ this is not json",
        "[1, 2, 3]",
        "null",
        json.dumps({"type": "session_meta", "payload": {"id": SID}}),  # 没有时间戳 → 不算年内行
        '{"timestamp": "2026-03-01T10:00:00.000Z", "type": "event_msg"',  # 截断行
    ])
    assert _parse(dirty) == []
    assert _parse(tmp_path / "not-there.jsonl") == []  # OSError → []
    assert _parse(tmp_path) == []  # 目录也能被吞住


def test_年内脏_payload_退化成零账会话不抛(tmp_path: Path) -> None:
    """年内有行、但 payload 全是垃圾：可以给出退化会话，但必须零用量零切片、不抛（I6 的另一半）。"""
    dirty = _write(tmp_path / "rollout-bad-payload.jsonl", [
        _meta(),
        {"timestamp": TS, "type": "event_msg", "payload": {"type": "token_count", "info": "不是对象"}},
        {"timestamp": TS, "type": "response_item", "payload": "也不是对象"},
        {"timestamp": TS, "type": "session_meta", "payload": None},
    ])
    out = _parse(dirty)
    assert isinstance(out, list) and len(out) == 1
    session = out[0]
    assert session.usage == Usage() and session.slices == () and session.turns == 0
    assert session.estimated is False and session.long_context is False


# ---------------------------------------------------------------- 压缩归档


def test_zst_归档仍可解析(tmp_path: Path) -> None:
    """`.jsonl.zst` 走同一条逐行读路径，口径与明文一致（机器上没有 zstd 命令行就 skip）。"""
    if not ZSTD:
        pytest.skip("本机没有 zstd 命令行")
    rows = [
        _meta(), _context(GPT),
        _token(_counts(10_000, 5_000, 800), _counts(10_000, 5_000, 800)),
        _token(_counts(40_000, 20_000, 3_800), _counts(30_000, 15_000, 3_000)),
        _user("压缩文件里也要读出来"),
    ]
    plain = _write(tmp_path / "rollout-z.jsonl", rows)
    packed = tmp_path / "rollout-z.jsonl.zst"
    subprocess.run([ZSTD, "-q", "-f", str(plain), "-o", str(packed)], check=True)
    packed_session = _one(packed)
    plain_session = _one(plain)
    assert packed_session.usage == plain_session.usage == Usage(input=20_000, cached_input=20_000, output=3_800)
    assert packed_session.usage == usage_of(packed_session.slices)
    assert packed_session.turns == 1 and packed_session.user_texts == ["压缩文件里也要读出来"]
