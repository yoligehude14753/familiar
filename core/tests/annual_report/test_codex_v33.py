# WP-A2 / v3.3 增补单测：codex.py 的「真人判定」（CONTRACT-v3.3 §8.1）与「字节级预筛」（§9）。
# 纪律：只用 tmp_path 造盘，不读真实 $HOME、不联网、不加依赖。
# 夹具按本机真实 rollout 的形状写：`originator` 是 `Codex Desktop`、`source` 是 `{"subagent": {...}}` 对象、
# `thread_source` 是 `subagent`/`user`——真实盘面里 human=0 的那批就是这几种组合。
from __future__ import annotations

import json
from datetime import timezone
from pathlib import Path
from typing import Any

import pytest

from pam.agent_ingest.sources import BY_ID
from pam.annual_report.parsers import codex, common

UTC = timezone.utc
YEAR = 2026


def _write(path: Path, rows: list[Any]) -> Path:
    """写 JSONL：dict 走 json、str 原样落（造坏行用）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [row if isinstance(row, str) else json.dumps(row, ensure_ascii=False) for row in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _meta(**extra: Any) -> dict:
    """session_meta 行：默认是「本机 Codex CLI 人开」的形状，用例按需覆盖。"""
    payload: dict[str, Any] = {
        "id": "11111111-1111-1111-1111-111111111111",
        "session_id": "11111111-1111-1111-1111-111111111111",
        "cwd": "/Users/dev/proj",
        "originator": "codex_cli_rs",
        "source": "cli",
        "thread_source": "user",
    }
    payload.update(extra)
    return {"timestamp": "2026-03-01T10:00:00.000Z", "type": "session_meta", "payload": payload}


def _token(total: dict | None, last: dict | None, ts: str = "2026-03-01T10:00:01.000Z") -> dict:
    info: dict[str, Any] = {"model_context_window": 272000}
    if total is not None:
        info["total_token_usage"] = total
    if last is not None:
        info["last_token_usage"] = last
    return {"timestamp": ts, "type": "event_msg", "payload": {"type": "token_count", "info": info}}


def _counts(inp: int, cached: int, out: int, reasoning: int, cw: int = 0) -> dict:
    return {"input_tokens": inp, "cached_input_tokens": cached, "cache_write_input_tokens": cw,
            "output_tokens": out, "reasoning_output_tokens": reasoning, "total_tokens": inp + out}


def _user(text: str, ts: str = "2026-03-01T10:00:20.000Z") -> dict:
    return {"timestamp": ts, "type": "response_item",
            "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}}


class _LoadsCounter:
    """替身 json 模块：只数 `loads` 被调了几次，真解析仍交给真 json。

    打在 `common` 模块的 `json` 名上（不是全局 json 模块），这样只影响被测代码，不污染 pytest 自己。
    """

    def __init__(self) -> None:
        self.calls = 0

    def loads(self, data: Any) -> Any:
        self.calls += 1
        return json.loads(data)


# ---------------------------------------------------------------- A. 真人判定

@pytest.mark.parametrize(("tag", "originator", "extra", "expect_human"), [
    # 本机抽样：31 个 Codex Desktop 的 thread_source=user，全是人开的会话
    ("codex_cli_rs", "codex_cli_rs", {"source": "cli", "thread_source": "user"}, True),
    ("codex_desktop", "Codex Desktop", {"source": "vscode", "thread_source": "user"}, True),
    # 非人开：codex_exec 自家签名（source 可能是 exec，也可能只靠 originator 认）
    ("codex_exec", "codex_exec", {"source": "exec", "thread_source": "user"}, False),
    # 非人开：Codex Desktop 派生的 subagent 线程（真实盘面 source 是 {"subagent": {...}} 对象）
    ("desktop_subagent", "Codex Desktop",
     {"source": {"subagent": {"thread_spawn": {"parent_thread_id": "p", "depth": 1}}},
      "thread_source": "subagent"}, False),
])
def test_v33_originator_判真人(tmp_path: Path, tag: str, originator: str, extra: dict, expect_human: bool) -> None:
    """4 类真实 originator：只有 human 集合里、且没有分身标记的才算人开。"""
    rows = [_meta(originator=originator, **extra), _token(None, _counts(1000, 400, 100, 20)),
            _user("这条算不算人开的会话")]
    session = codex.parse(BY_ID["codex"], _write(tmp_path / f"rollout-{tag}.jsonl", rows), year=YEAR, tz=UTC)[0]
    assert session.human is expect_human
    # 两种判定都不许把用量吃掉
    assert (session.usage.input, session.usage.cached_input, session.usage.output) == (600, 400, 100)
    assert session.turns == 1


@pytest.mark.parametrize(("tag", "extra"), [
    ("subagent", {"thread_source": "subagent"}),
    ("source_subagent", {"source": {"subagent": {"thread_spawn": {"depth": 1}}}}),
    ("sdk_cli", {"source": "sdk-cli"}),
    ("exec_source", {"source": "exec"}),
    ("subagent_field", {"subagent": "reviewer"}),
    ("fork_child", {"thread_source": "fork_child"}),
    # Agent 在 Desktop 里自己起的线程（本机真实盘面 106 个，cli 0.162 那一批）：不是用户亲手开的会话
    ("agent_created", {"source": "vscode", "thread_source": "agent_created_thread"}),
])
def test_v33_分身签名一律非人开(tmp_path: Path, tag: str, extra: dict) -> None:
    """§8.1 的「只有这些才算非人开」：signature 命中即 False，originator 是 human 一族也没用。"""
    rows = [_meta(**extra), _token(None, _counts(100, 0, 10, 0))]
    out = codex.parse(BY_ID["codex"], _write(tmp_path / f"rollout-{tag}.jsonl", rows), year=YEAR, tz=UTC)
    assert len(out) == 1 and out[0].human is False


@pytest.mark.parametrize(("tag", "originator"), [
    ("remote_ai", "remote-ai"),  # 真实盘面 36 个：Codex 的远端任务，仍由用户自己发起
    ("t3_code", "T3 Code"),  # 真实盘面 1 个：第三方客户端写出来的 rollout
])
def test_v33_契约外originator按真人(tmp_path: Path, tag: str, originator: str) -> None:
    """契约两个列表都没列的 originator 不许手滑判成分身（lead 已拍板：按真人处理）。

    真实盘面这两个取值的形状是 `{"originator": "remote-ai", "source": "vscode"}`，**没有 thread_source**。
    以后想翻成 spawn，先改这条用例并写理由，别偷改 `_human_of`。
    """
    payload = _meta(originator=originator, source="vscode")["payload"]
    payload.pop("thread_source", None)
    rows = [{"timestamp": "2026-03-01T10:00:00.000Z", "type": "session_meta", "payload": payload},
            _token(None, _counts(1000, 400, 100, 20))]
    session = codex.parse(BY_ID["codex"], _write(tmp_path / f"rollout-{tag}.jsonl", rows), year=YEAR, tz=UTC)[0]
    assert session.human is True
    assert (session.usage.input, session.usage.cached_input, session.usage.output) == (600, 400, 100)


def test_v33_老rollout没有originator仍算人开(tmp_path: Path) -> None:
    """兼容 v3.0 老行为：`originator` 字段缺失（很老的 rollout）不因此判成分身。"""
    payload = _meta()["payload"]
    payload.pop("originator")
    rows = [{"timestamp": "2026-03-01T10:00:00.000Z", "type": "session_meta", "payload": payload},
            _token(None, _counts(100, 0, 10, 0))]
    out = codex.parse(BY_ID["codex"], _write(tmp_path / "rollout-old.jsonl", rows), year=YEAR, tz=UTC)
    assert len(out) == 1 and out[0].human is True


# ---------------------------------------------------------------- B/C. 字节级预筛

def test_v33_无need关键词的行不解析(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """行内一个 carry 标记都没有 → 连 decode/json.loads 都不做，且用量统计一个数都不少。

    「不解析」用替身 json 模块数 `loads` 调用次数来证明：噪音行 30 条，`loads` 只该被调在真有内容的行上。
    """
    noise = [{"ordinal": index, "blob": "x" * 200, "note": "这行只有无关键，跳过"} for index in range(30)]
    rows = [_meta(),
            *noise,  # 30 条不带 usage/token/timestamp/session_meta/response_item/model 的行
            _token(_counts(100000, 80000, 5000, 1000), _counts(20000, 16000, 1000, 200)),
            _user("预筛不能把这句话弄丢"),
            _token(_counts(120000, 90000, 8000, 2000), _counts(24000, 18000, 1600, 400))]
    path = _write(tmp_path / "rollout-need.jsonl", rows)

    shim = _LoadsCounter()
    monkeypatch.setattr(common, "json", shim)  # common 里只用得到 json.loads
    session = codex.parse(BY_ID["codex"], path, year=YEAR, tz=UTC)[0]

    # 用量与「一行不筛」时完全一致：total 首末差 = input 20000 / cached 10000 / output 3000
    assert (session.usage.input, session.usage.cached_input, session.usage.cache_write,
            session.usage.output, session.usage.reasoning) == (10000, 10000, 0, 3000, 1000)
    assert session.turns == 1 and session.user_texts == ["预筛不能把这句话弄丢"]
    # 34 行里只有 4 行带 carry 标记（meta + 2 条 token + 1 条用户消息），噪音行一次都没 loads
    assert shim.calls == 4


def test_v33_大块工具回显行整行跳过(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`function_call_output` / `tool_result` / `snapshot` / `reasoning` 行不解析也不影响口径。"""
    huge = "y" * 300_000
    rows = [_meta(),
            {"timestamp": "2026-03-01T10:00:02.000Z", "type": "response_item",
             "payload": {"type": "function_call_output", "call_id": "c1", "output": huge}},
            {"timestamp": "2026-03-01T10:00:03.000Z", "type": "response_item",
             "payload": {"type": "reasoning", "encrypted_content": huge}},
            {"timestamp": "2026-03-01T10:00:04.000Z", "type": "world_state", "payload": {"snapshot": huge}},
            _token(_counts(10000, 6000, 500, 100), _counts(10000, 6000, 500, 100), ),
            _user("工具回显再大也不该影响这句话"),
            _token(_counts(20400, 12600, 1000, 200), _counts(10400, 6600, 500, 100),
                   ts="2026-03-01T10:00:30.000Z")]
    path = _write(tmp_path / "rollout-heavy.jsonl", rows)

    shim = _LoadsCounter()
    monkeypatch.setattr(common, "json", shim)
    session = codex.parse(BY_ID["codex"], path, year=YEAR, tz=UTC)[0]

    # total 首末差：input 10400 / cached 6600 / output 500；Usage.input 再扣掉缓存
    assert (session.usage.input, session.usage.cached_input, session.usage.output) == (3800, 6600, 500)
    assert session.turns == 1 and session.user_texts == ["工具回显再大也不该影响这句话"]
    # 7 行里只有 meta + 2 条 token + 用户消息共 4 行进了解析，三个巨型回显/快照行一次都没 loads
    assert shim.calls == 4


def test_v33_iter_jsonl_默认行为一字不差(tmp_path: Path) -> None:
    """老签名 `iter_jsonl(path)` / `iter_jsonl(path, max_line=…)` 仍是「逐行全给」，预筛开关默认关。"""
    rows = [{"type": "session_meta", "payload": {}},
            {"type": "response_item", "payload": {"type": "reasoning", "encrypted_content": "zz"}},
            {"ordinal": 1, "blob": "无关键"}]
    path = _write(tmp_path / "plain.jsonl", rows)
    got = list(common.iter_jsonl(path))
    assert [row.get("ordinal", row.get("type")) for row in got] == ["session_meta", "response_item", 1]
    # 显式传空元组 = 默认：也不筛
    assert len(list(common.iter_jsonl(path, need=(), skip=()))) == 3


def test_v33_iter_jsonl_need与skip开关(tmp_path: Path) -> None:
    """`need` 是白名单（命中其一才解析），`skip` 是黑名单（命中即整行丢）；命中判定只看原始字节。"""
    rows = [{"type": "session_meta", "payload": {"originator": "Codex Desktop"}},
            {"type": "response_item", "payload": {"type": "reasoning", "encrypted_content": "zz"}},
            {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {}}}}]
    path = _write(tmp_path / "switch.jsonl", rows)

    assert [row["type"] for row in common.iter_jsonl(path, need=("session_meta",))] == ["session_meta"]
    assert [row["type"] for row in common.iter_jsonl(path, skip=(b'"reasoning"',))] == ["session_meta", "event_msg"]
    # str / bytes 混杂也能用；空片段被丢掉（否则空串匹配所有行，等于把文件筛没）
    assert len(list(common.iter_jsonl(path, need=("", b'"token_count"')))) == 1


def test_v33_need片段顺序不许动() -> None:
    """`any()` 短路：`timestamp` 必须排第一。

    真实 rollout 每行第一个键就是 `timestamp`，排第一等于「第一条就命中」；把 usage/token 排前面会让每行
    多扫两遍全文，200 个真实文件实测反而慢 1.9 倍（§9 的预筛就成了负优化）。
    """
    assert codex._NEED_MARKERS[0] == b"timestamp"
    # 片段必须是裸词：真实键名是 last_token_usage / total_token_usage，带引号的 b'"token"' 一个都命中不了
    assert b'"token"' not in codex._NEED_MARKERS and b"token" in codex._NEED_MARKERS
