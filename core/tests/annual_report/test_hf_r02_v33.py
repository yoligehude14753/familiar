# HF R02 回归单测：codex 解析「轨迹形态 rollout（源里没有 usage）」时的兜底口径。
#
# 真实盘面：`israellaguan/codex-tool-use-trajectories` 的 `traces/test/*.jsonl`（hydrate 成
# `<home>/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` 后 33 个文件）**一行 token_count 都没有**，
# 也没有任何 usage / tokens / total_tokens 字段，于是 33 个 Session 全是 tokens=0 / usd=0。
# 判据：source 里确实没有 usage → 按正文估 token 并标 estimated=True（第 7 条口径，见 codex.py 顶部注释）。
#
# 纪律：夹具只抄**字段骨架**（键名 / 嵌套形状 / 数字），文案全部换成占位串，不抄真实语料、不读真实 $HOME、不联网。
from __future__ import annotations

import json
from datetime import timezone
from pathlib import Path
from typing import Any

import pytest

from pam.agent_ingest.sources import BY_ID
from pam.annual_report import census, usage_parsers
from pam.annual_report.parsers import codex

UTC = timezone.utc
TZ = "Asia/Shanghai"
YEAR = 2026
SID = "019e445f-f39a-75f2-aed0-312f850df5cc"
TURN = "019e445f-f408-7472-a7bd-62a8c01d5ba3"
STAMP = "2026-05-20T07:53:24.665Z"
CWD = "C:\\work\\proj-hf"  # 真实盘面是 Windows 路径；这里只留形状


def _write(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------- 夹具：R02 的字段骨架

def _meta(**trajectory: Any) -> dict:
    """session_meta 行：抄真实文件的键名与嵌套形状（`trajectory` 子对象原样保留），文案全占位。"""
    traj: dict[str, Any] = {
        "id": f"{TURN}#1", "turn_id": TURN, "segment": 1, "segments_total": 1,
        "compaction_summary_available": True, "thread_source": "subagent", "agent_role": "explorer",
        "task_source": "user", "n_tool_calls": 15, "n_failed_calls": 0, "flags": [],
    }
    traj.update(trajectory)
    return {"timestamp": STAMP, "type": "session_meta",
            "payload": {"id": SID, "timestamp": STAMP, "cwd": CWD, "originator": "Codex Desktop",
                        "model_provider": "openai", "base_instructions": {"text": "占位系统提示"},
                        "trajectory": traj}}


def _started(ts: str = "2026-05-20T07:53:24.000Z") -> dict:
    return {"timestamp": ts, "type": "event_msg",
            "payload": {"type": "task_started", "turn_id": TURN, "started_at": 1779263604}}


def _context(model: str = "gpt-5.5", ts: str = "2026-05-20T07:53:25.000Z") -> dict:
    """turn_context 行：模型名与 effort 只在这里出现（session_meta 不带 model）。"""
    return {"timestamp": ts, "type": "turn_context",
            "payload": {"turn_id": TURN, "cwd": CWD, "model": model, "effort": "medium"}}


def _msg(role: str, text: str, ts: str = "2026-05-20T07:53:30.000Z") -> dict:
    kind = "input_text" if role == "user" else "output_text"
    return {"timestamp": ts, "type": "response_item",
            "payload": {"type": "message", "role": role, "content": [{"type": kind, "text": text}]}}


def _call(arguments: str, ts: str = "2026-05-20T07:53:31.000Z") -> dict:
    return {"timestamp": ts, "type": "response_item",
            "payload": {"type": "function_call", "name": "shell_command", "arguments": arguments,
                        "call_id": "call_placeholder"}}


def _output(output: str, ts: str = "2026-05-20T07:53:32.000Z") -> dict:
    return {"timestamp": ts, "type": "response_item",
            "payload": {"type": "function_call_output", "call_id": "call_placeholder", "output": output}}


def _complete(ts: str = "2026-05-20T07:53:40.000Z") -> dict:
    return {"timestamp": ts, "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": TURN, "last_agent_message": "占位收尾"}}


def _hf_rollout(tmp_path: Path, name: str = "rollout-20260520T075324-" + SID, extra: list[dict] | None = None,
                output: str = "占位工具回显", user: str = "占位用户指令：看一眼前面的脚本") -> Path:
    """一条完整的 HF 轨迹形态 rollout：meta → task_started → turn_context → 对话 → task_complete。

    结构与真实文件逐行对齐（真实文件 40 行，这里只留每种记录各一条）；`extra` 用来插入 token_count 等额外行。
    """
    rows = [_meta(), _started(), _context(), _msg("user", user), _call('{"cmd": "dir"}'),
            _output(output), _msg("assistant", "占位助手回答"), _complete()]
    if extra:
        rows.extend(extra)
    return _write(tmp_path / f"{name}.jsonl", rows)


def _parse(path: Path):
    return codex.parse(BY_ID["codex"], path, year=YEAR, tz=UTC)


# ---------------------------------------------------------------- 1. 源里没有 usage → 估算

def test_hf轨迹_没有usage时按正文估算并标estimated(tmp_path: Path) -> None:
    """R02 的主症状：一行 usage 都没有 → 不许记成 tokens=0，要估算 + 标 estimated。"""
    out = _parse(_hf_rollout(tmp_path))
    assert len(out) == 1  # §1.2：一份 rollout 签到一条 Session
    session = out[0]
    assert session.estimated is True
    assert session.usage.total > 0
    assert session.slices == ()  # §1.3.4：估算轮不造假切片（不许出现无模型的幽灵切片）
    # 8:1 的估算口径：output 一定有数，且远小于 input
    assert session.usage.output > 0
    assert 0 < session.usage.output < session.usage.input
    # 元数据不受估算影响：模型来自 turn_context、轮次与用户原话照旧、人开判定照旧
    assert session.model == "gpt-5.5"
    assert session.turns == 1
    assert session.user_texts == ["占位用户指令：看一眼前面的脚本"]
    assert session.human is True
    assert session.project == ""
    assert getattr(session, "project_identity", None) is None
    assert getattr(session, "project_identity_provenance", None) is None
    assert session.session_id == SID
    assert session.long_context is False


def test_hf轨迹_工具回显计入估算正文(tmp_path: Path) -> None:
    """工具回显是 Codex 上下文的大头：被字节级预筛跳过的 `function_call_output` 必须补进估算正文。"""
    body = "z" * 4_000
    with_out = _parse(_hf_rollout(tmp_path, name="rollout-with-out", output=body))[0]
    without = _parse(_hf_rollout(tmp_path, name="rollout-no-out", output=""))[0]
    # 4000 字 / 4 字每 token = 1000 token，正好是两条会话的差额（都远没撞到 2.4 万字的估算上限）
    assert with_out.usage.input - without.usage.input == 4_000 // usage_parsers.CHAR_PER_TOKEN
    assert with_out.estimated is True and without.estimated is True
    assert with_out.slices == () and without.slices == ()  # 估算会话允许 0 片


def test_hf轨迹_补扫不吃年外工具回显(tmp_path: Path) -> None:
    """补扫工具回显时仍按行内时间判年：2025 的回显不许算进 2026 的估算。"""
    old = _output("y" * 4_000, ts="2025-12-31T23:59:00.000Z")
    session = _parse(_hf_rollout(tmp_path, extra=[old]))[0]
    assert session.estimated is True
    # 只数年内正文（几十字），绝不可能被 4000 字的旧回显顶到 1000 token
    assert session.usage.input < 4_000 // usage_parsers.CHAR_PER_TOKEN


def test_hf轨迹_超过采样上限按全文外推(tmp_path: Path) -> None:
    """正文超过 2.4 万字的采样上限后按全文外推：否则大小轨迹会全估成同一个数。"""
    body = "w" * 80_000  # 8 万字正文 ≈ 2 万 token，采样只吃 2.4 万字
    big = _parse(_hf_rollout(tmp_path, name="rollout-big", output=body))[0]
    small = _parse(_hf_rollout(tmp_path, name="rollout-small", output="w" * 4_000))[0]
    # 采样的 2.4 万字只值 6000 token；外推后必须显著大于它，且约为 8 万字 / 4
    assert big.usage.input > 24_000 // usage_parsers.CHAR_PER_TOKEN
    assert big.usage.input >= 80_000 // usage_parsers.CHAR_PER_TOKEN * 0.95
    # 两条会话的大小关系不许被估算抹平
    assert big.usage.total > small.usage.total


# ---------------------------------------------------------------- 2. 源里有 usage → 绝不估算

def test_hf轨迹_有usage时不估算(tmp_path: Path) -> None:
    """同样的骨架里只要有真 usage，就必须用真值：estimated=False，一个 token 都不许估算出来。"""
    total = {"input_tokens": 120_000, "cached_input_tokens": 90_000, "cache_write_input_tokens": 0,
             "output_tokens": 8_000, "reasoning_output_tokens": 2_000, "total_tokens": 128_000}
    token_row = {"timestamp": "2026-05-20T07:53:33.000Z", "type": "event_msg",
                 "payload": {"type": "token_count", "info": {"model_context_window": 272_000,
                                                             "total_token_usage": total}}}
    session = _parse(_hf_rollout(tmp_path, extra=[token_row]))[0]
    assert session.estimated is False
    # 只有一条 total：首末差为 0（口径 2），不是 0 也算 —— 反正不许退回估算
    assert session.usage.total == 0
    assert session.slices == ()  # 一条增量都没有 → 0 片


def test_hf轨迹_全零usage行仍按没有usage处理(tmp_path: Path) -> None:
    """`token_count` 行每维都写 0 不算「给过 usage」（有些客户端就是这么写的）→ 仍走估算。"""
    zero = {"input_tokens": 0, "cached_input_tokens": 0, "cache_write_input_tokens": 0,
            "output_tokens": 0, "reasoning_output_tokens": 0, "total_tokens": 0}
    row = {"timestamp": "2026-05-20T07:53:33.000Z", "type": "event_msg",
           "payload": {"type": "token_count", "info": {"last_token_usage": zero}}}
    session = _parse(_hf_rollout(tmp_path, extra=[row]))[0]
    assert session.estimated is True and session.usage.total > 0
    assert session.slices == ()


def test_hf轨迹_年外usage行也阻止估算(tmp_path: Path) -> None:
    """跨年：2025 的 token 行证明源里有真值，年内的正文不许被当成本年用量估算出来。"""
    old = {"timestamp": "2025-12-31T23:00:00.000Z", "type": "event_msg",
           "payload": {"type": "token_count",
                       "info": {"last_token_usage": {"input_tokens": 9_000, "cached_input_tokens": 0,
                                                     "output_tokens": 900, "reasoning_output_tokens": 0}}}}
    session = _parse(_hf_rollout(tmp_path, extra=[old]))[0]
    assert session.estimated is False
    assert session.usage.total == 0
    assert session.slices == ()


# ---------------------------------------------------------------- 3. census 端到端

def test_hf轨迹_census里tokens与usd不再是0(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """端到端：census 扫这一片盘面，tokens / usd 都是正数，且 estimated_sessions 如实标 1。"""
    home = tmp_path / "home"
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    # Familiar 自己的 pam.db 不在发现表里、也不看 --home（走 PAM_HOME / ~/.pam）：指到空目录才算真隔离，
    # 否则这台机器上真实的 pam.db 会被算进这一次 census（本仓此时会多出两千多条 Session）。
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    # 回显给足 8000 字：census 的 usd 只保留两位小数，量太小会被四舍五入回 0.0
    rollout = _hf_rollout(home / ".codex" / "sessions" / "2026" / "05" / "20", output="z" * 8_000)
    assert rollout.exists()

    out = tmp_path / "census.json"
    code = census.main(["--home", str(home), "--year", str(YEAR), "--tz", TZ,
                        "--out", str(out), "--workers", "1"])
    assert code == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["sessions"] == {"human": 1, "spawned": 0, "total": 1, "with_usage": 1, "estimated": 1}
    assert data["tokens"]["total"] > 0
    assert data["cost"]["usd"] > 0  # gpt-5.5 在价目表里，估算 token 一样要能算出钱
    assert data["scan"]["estimated_sessions"] == 1
    assert data["scan"]["estimated_share"] == 1.0
