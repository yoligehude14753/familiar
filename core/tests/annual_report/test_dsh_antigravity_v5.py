# W03b · DSH / Antigravity 两家解析器的 v5.0 单测（CONTRACT-v4.2 §1.2 / §1.3 / §1.4）。
# 纪律：夹具全部在 tmp_path 里现造（结构对着本机真实盘面抄，但不读真实 $HOME）；期望值都是精确整数。
# 覆盖：
#   返回形状 §1.2（一律 list[Session]，脏输入 []）· 逐轮切片与 I1 · I3 单轮超阈值 / I4 整场大但每轮都小 ·
#   I5 流式重复只收一份 · 占位模型整轮跳过 §1.3.3 · 估算轮不造假 §1.3.4 ·
#   **DSH 专项**：四维不重复累加（inputTokens 已扣缓存 / 老口径含缓存 / 无 totalTokens 三种写法）· .jsonl.zstd 归档可读 ·
#   **Antigravity 专项**：目录输入与单文件输入等价、多个位点不重复累加、chunks 轮转版与未知多文件布局都能解析、
#   scratch/ 下的杂散 jsonl 不读、SYSTEM 的 CHECKPOINT 汇总行不计入（这 17 行是本机真实存在的一处虚高源）。
from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from pam.agent_ingest import sources
from pam.annual_report.parsers import antigravity, dsh
from pam.annual_report.types import Session, Usage, usage_of

TZ = ZoneInfo("Asia/Shanghai")
YEAR = 2026
DSH_SOURCE = sources.BY_ID["dsh"]
AG_SOURCE = sources.BY_ID["antigravity"]
CLAUDE = "claude-opus-4-5"  # pricing.long_threshold(CLAUDE) = 200_000
GEMINI = "gemini-3-flash"  # google 族没有长上下文档（阈值 None）→ 永远不是长上下文


def epoch(text: str) -> float:
    """ISO 串 → epoch 秒（造毫秒时间戳、算期望值都用它）。"""
    return datetime.fromisoformat(text).timestamp()


def millis(text: str) -> int:
    """ISO 串 → 毫秒（DSH 的 time / createdAt 都是毫秒）。"""
    return int(epoch(text) * 1000)


def _assert_sessions(out, expected: int = 1) -> list[Session]:
    """§1.2 的返回形状：一定是 list，元素一定是 Session，且条数对得上。"""
    assert isinstance(out, list), f"处理器必须返回 list[Session]，实际是 {type(out).__name__}"
    assert len(out) == expected
    assert all(isinstance(item, Session) for item in out)
    return out


def _assert_slices_invariant(session: Session) -> None:
    """I1：slices 非空时 usage 必须逐维等于切片之和；Session.long_context 恒 False（§1.3.2）。"""
    assert session.slices, "这份夹具源里有 usage，切片不该为空"
    assert session.usage == usage_of(session.slices)
    assert session.long_context is False


# ================================================================ DSH


def _dsh_session(root: Path, rows: list[dict], *, session_id: str = "sess-1", name: str = "session.v5.jsonl",
                 cwd: str = "/Users/dev/proj", depth: int = 0, created: str = "2026-06-15T10:00:00Z") -> Path:
    """造一份 DSH 会话：首行 type=session，其余行原样写入（先写 session 行再接 rows）。"""
    head = {"type": "session", "version": 5, "id": session_id, "createdAt": millis(created), "cwd": cwd,
            "isSeeded": False, "delegationDepth": depth}
    line = [json.dumps(head, ensure_ascii=False), *(json.dumps(row, ensure_ascii=False) for row in rows)]
    path = root / "--Users-dev-proj--" / session_id / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(line) + "\n", encoding="utf-8")
    return path


def _dsh_user(when: str, text: str, *, turn: int = 1, kind: str = "user") -> dict:
    """人打的一行；kind 换成 runtime-context 就是客户端注入的上下文（不算 turns）。"""
    return {"type": "user/message", "seq": 1, "time": millis(when),
            "data": {"content": [{"type": "text", "text": text}], "role": "user", "id": f"u-{text[:4]}",
                     "source": {"kind": kind}, "turn": turn}}


def _dsh_round(when: str, *, model: str = CLAUDE, inp: int = 1000, cached: int = 7000, out: int = 200,
               mid: str = "m-1", step: int = 1, turn: int = 1, total: int | None = None,
               text: str = "这是模型的回答") -> dict:
    """一轮 API 回包（assistant/message）。total 缺省按「input 已扣缓存」写实：inp + cached + out。"""
    usage = {"inputTokens": inp, "outputTokens": out}
    if cached:
        usage["cacheReadTokens"] = cached
    usage["totalTokens"] = inp + cached + out if total is None else total
    return {"type": "assistant/message", "seq": 2, "time": millis(when),
            "data": {"turn": turn, "step": step,
                     "message": {"role": "assistant", "id": mid, "content": [{"type": "text", "text": text}],
                                 "source": {"kind": "model", "provider": "xingyun", "model": model}},
                     "usage": usage}}


def test_dsh_returns_list_and_slices_invariant(tmp_path: Path):
    """正常会话：list[Session] + 逐轮切片（I1）+ 主模型 / 轮次 / 项目 / 首末时间。"""
    path = _dsh_session(tmp_path, [
        _dsh_user("2026-06-15T10:00:00Z", "帮我看下这个仓库"),
        _dsh_round("2026-06-15T10:00:05Z", step=1, mid="m-1"),
        _dsh_round("2026-06-15T10:01:00Z", step=2, mid="m-2", inp=500, cached=7500),
        _dsh_user("2026-06-15T10:02:00Z", "再改一下 README", turn=2),
        _dsh_round("2026-06-15T10:02:30Z", step=3, mid="m-3", out=1200),
    ])
    sessions = _assert_sessions(dsh.parse(DSH_SOURCE, path, year=YEAR, tz=TZ))
    session = sessions[0]
    assert session.source == "dsh" and session.agent == "dsh"
    assert session.session_id == "sess-1"
    assert session.project == ""
    assert getattr(session, "project_identity", None) is None
    assert getattr(session, "project_identity_provenance", None) is None
    assert session.turns == 2
    assert session.model == CLAUDE
    assert session.human is True
    assert session.estimated is False
    assert len(session.slices) == 3
    assert session.usage == Usage(input=1000 + 500 + 1000, cached_input=7000 + 7500 + 7000,
                                  output=200 + 200 + 1200)
    _assert_slices_invariant(session)
    assert session.user_texts[0] == "帮我看下这个仓库"


def test_dsh_four_dims_are_not_accumulated_twice(tmp_path: Path):
    """DSH 专项：三种写法各一行，四维都必须**照搬一次**，不许把缓存既算进 input 又算进 cached。

    本机真实盘面（4519 份会话 / 311,749 条回包）里 `inputTokens + cacheReadTokens + outputTokens ==
    totalTokens` 逐行成立，即 inputTokens 已经扣过缓存。下面三行分别是：
      ① 缓存只有 1（旧实现会误扣 1 个 token）；
      ② 缓存远大于 input（本机最常见的形态）；
      ③ 老口径（totalTokens 里没有缓存那一份 → 证明 input 含缓存，必须扣掉）。
    """
    path = _dsh_session(tmp_path, [
        _dsh_user("2026-06-15T10:00:00Z", "第一问"),
        _dsh_round("2026-06-15T10:00:01Z", step=1, mid="m-a", inp=14765, cached=1, out=3, total=14769),
        _dsh_round("2026-06-15T10:00:02Z", step=2, mid="m-b", inp=274, cached=16670, out=45, total=16989),
        _dsh_round("2026-06-15T10:00:03Z", step=3, mid="m-c", inp=1000, cached=400, out=100, total=1100),
    ])
    session = _assert_sessions(dsh.parse(DSH_SOURCE, path, year=YEAR, tz=TZ))[0]
    assert [item.usage for item in session.slices] == [
        Usage(input=14765, cached_input=1, output=3),  # ① 不许变成 14764
        Usage(input=274, cached_input=16670, output=45),  # ② input 不许被再扣一次
        Usage(input=600, cached_input=400, output=100),  # ③ 老口径照扣一次
    ]
    assert session.usage == Usage(input=14765 + 274 + 600, cached_input=1 + 16670 + 400, output=3 + 45 + 100)
    _assert_slices_invariant(session)


@pytest.mark.parametrize(("reported_input", "read", "write", "total", "uncached"), [
    (1000, 400, 70, 1170, 600),  # input 含读缓存，写缓存单列
    (600, 400, 70, 1170, 600),   # input 只含未命中部分
    (1000, 400, 400, 1500, 600),  # 读写相等，写缓存仍需计入总量
    (400, 400, 70, 570, 0),      # 输入全部命中缓存
    (60, 400, 70, 630, 60),      # 读缓存大于未命中输入
])
def test_dsh_cache_writes_are_counted_once(tmp_path: Path, reported_input, read, write, total, uncached):
    row = _dsh_round("2026-06-15T10:00:01Z", inp=reported_input, cached=read, out=100, total=total)
    row["data"]["usage"]["cacheWriteTokens"] = write
    path = _dsh_session(tmp_path, [row])
    session = _assert_sessions(dsh.parse(DSH_SOURCE, path, year=YEAR, tz=TZ))[0]
    assert session.usage == Usage(input=uncached, cached_input=read, cache_write=write, output=100)
    assert session.usage.total == total
    _assert_slices_invariant(session)


def test_dsh_usage_without_total_falls_back_conservatively(tmp_path: Path):
    """源里没给 totalTokens：退回 split_input 的老判据（缓存比 input 大 → 已扣过缓存；否则扣一次）。"""
    rows = [_dsh_user("2026-06-15T10:00:00Z", "没有总账的一轮"),
            _dsh_round("2026-06-15T10:00:01Z", step=1, mid="m-x", inp=300, cached=900, out=10)]
    rows[1]["data"]["usage"].pop("totalTokens")
    session = _assert_sessions(dsh.parse(DSH_SOURCE, _dsh_session(tmp_path, rows), year=YEAR, tz=TZ))[0]
    assert session.slices[0].usage == Usage(input=300, cached_input=900, output=10)
    _assert_slices_invariant(session)


def test_dsh_streaming_duplicate_round_written_once(tmp_path: Path):
    """I5：同一 message.id 写两行（流式重复）→ 只留 total 最大的那份；turns 不虚增。"""
    path = _dsh_session(tmp_path, [
        _dsh_user("2026-06-15T10:00:00Z", "只问一次"),
        _dsh_round("2026-06-15T10:00:01Z", step=1, mid="m-dup", inp=1000, cached=0, out=50),
        _dsh_round("2026-06-15T10:00:02Z", step=1, mid="m-dup", inp=1000, cached=0, out=250),
        _dsh_round("2026-06-15T10:00:03Z", step=2, mid="m-2", inp=800, cached=0, out=80),
    ])
    session = _assert_sessions(dsh.parse(DSH_SOURCE, path, year=YEAR, tz=TZ))[0]
    assert len(session.slices) == 2
    assert session.slices[0].usage == Usage(input=1000, output=250)  # 并列取大：后一行的 250
    assert session.turns == 1
    assert session.usage == Usage(input=1800, output=330)
    _assert_slices_invariant(session)


def test_dsh_long_context_judged_per_round(tmp_path: Path):
    """I3：单轮输入 270K > Claude 的 200K 阈值 → 那一片 long_context=True，会话级恒 False。"""
    path = _dsh_session(tmp_path, [
        _dsh_user("2026-06-15T10:00:00Z", "喂一个超大上下文"),
        _dsh_round("2026-06-15T10:00:01Z", step=1, mid="m-big", inp=30000, cached=240000, out=500),
        _dsh_round("2026-06-15T10:05:00Z", step=2, mid="m-small", inp=800, cached=800, out=100),
    ])
    session = _assert_sessions(dsh.parse(DSH_SOURCE, path, year=YEAR, tz=TZ))[0]
    assert [item.long_context for item in session.slices] == [True, False]
    assert session.slices[0].usage.input + session.slices[0].usage.cached_input == 270000
    _assert_slices_invariant(session)


def test_dsh_many_small_rounds_are_not_long_context(tmp_path: Path):
    """I4：整场 30 轮 × 8K = 240K > 200K，但每一轮都只有 8K → 0 条 long_context 切片。"""
    rows = [_dsh_user("2026-06-15T10:00:00Z", "三十轮小对话")]
    for step in range(1, 31):
        rows.append(_dsh_round("2026-06-15T10:00:00Z", step=step, mid=f"m-{step}", inp=1000, cached=7000, out=200))
    session = _assert_sessions(dsh.parse(DSH_SOURCE, _dsh_session(tmp_path, rows), year=YEAR, tz=TZ))[0]
    assert len(session.slices) == 30
    assert sum(1 for item in session.slices if item.long_context) == 0
    assert session.usage.total == 30 * 8200
    assert session.long_context is False


def test_dsh_placeholder_model_round_is_dropped(tmp_path: Path):
    """§1.3.3：`<synthetic>` 的轮次不进切片也不进 usage（账单里不许出现无模型的幽灵切片）。"""
    path = _dsh_session(tmp_path, [
        _dsh_user("2026-06-15T10:00:00Z", "有占位轮的会话"),
        _dsh_round("2026-06-15T10:00:01Z", step=1, mid="m-1"),
        _dsh_round("2026-06-15T10:00:02Z", step=2, mid="m-2", model="<synthetic>", inp=999, cached=999, out=999),
    ])
    session = _assert_sessions(dsh.parse(DSH_SOURCE, path, year=YEAR, tz=TZ))[0]
    assert len(session.slices) == 1
    assert session.model == CLAUDE
    assert session.usage == Usage(input=1000, cached_input=7000, output=200)
    assert session.estimated is False


def test_dsh_injected_context_is_not_a_turn(tmp_path: Path):
    """runtime-context / agent-instructions 这类注入行不是人打的字：不算 turns、不进估算正文。"""
    path = _dsh_session(tmp_path, [
        _dsh_user("2026-06-15T09:00:00Z", "<runtime-context>一大段注入</runtime-context>", kind="runtime-context"),
        _dsh_user("2026-06-15T10:00:00Z", "真人说的话"),
        _dsh_round("2026-06-15T10:00:01Z", step=1),
    ])
    session = _assert_sessions(dsh.parse(DSH_SOURCE, path, year=YEAR, tz=TZ))[0]
    assert session.turns == 1
    assert session.user_texts == ["真人说的话"]


def test_dsh_subagent_session_is_not_human(tmp_path: Path):
    """delegationDepth>0 = 父会话派出来的分身会话：human=False（用量照样记）。"""
    path = _dsh_session(tmp_path, [_dsh_user("2026-06-15T10:00:00Z", "分身的提示"),
                                   _dsh_round("2026-06-15T10:00:01Z")], depth=1)
    session = _assert_sessions(dsh.parse(DSH_SOURCE, path, year=YEAR, tz=TZ))[0]
    assert session.human is False
    assert session.usage.total == 8200


def test_dsh_other_year_rows_do_not_leak(tmp_path: Path):
    """跨年文件按**行内时间**过滤：2025 的行不进四维、不进 turns；整份都在 2025 → []。"""
    mixed = _dsh_session(tmp_path, [
        # 时间都挑在本地（Asia/Shanghai）一年中间段：UTC 跨年那几个小时换算后会跳年，不适合当"去年的行"夹具
        _dsh_user("2025-06-01T10:00:00Z", "去年的问"),
        _dsh_round("2025-06-01T10:00:01Z", step=1, mid="m-old", inp=9000, cached=9000, out=900),
        _dsh_user("2026-06-15T10:00:00Z", "今年的问"),
        _dsh_round("2026-06-15T10:00:01Z", step=1, mid="m-new"),
    ], session_id="sess-mixed")
    session = _assert_sessions(dsh.parse(DSH_SOURCE, mixed, year=YEAR, tz=TZ))[0]
    assert session.turns == 1
    assert session.usage == Usage(input=1000, cached_input=7000, output=200)
    assert _assert_sessions(dsh.parse(DSH_SOURCE, mixed, year=2025, tz=TZ))[0].usage == \
        Usage(input=9000, cached_input=9000, output=900)
    # 整份都在 2025（连会话头那行也是 2025，否则「认出这场会话」本身就会让它冒出来）
    old_only = _dsh_session(tmp_path, [_dsh_user("2025-06-01T10:00:00Z", "只有去年"),
                                       _dsh_round("2025-06-01T10:00:01Z")], session_id="sess-old",
                            created="2025-06-01T09:00:00Z")
    assert dsh.parse(DSH_SOURCE, old_only, year=YEAR, tz=TZ) == []


def _zstd(data: bytes) -> bytes | None:
    """压一份 zstd 归档：有 zstandard 模块就用它，否则走 zstd 命令行；都没有返回 None（用例 skip）。"""
    try:
        import zstandard  # noqa: PLC0415 —— 可选依赖，只在造夹具时探一次
    except ImportError:
        zstandard = None
    if zstandard is not None:
        return zstandard.ZstdCompressor().compress(data)
    exe = shutil.which("zstd")
    if not exe:
        return None
    from pam.guard import subproc  # noqa: PLC0415 —— 统一子进程入口（带超时），不在测试里裸起进程

    got = subproc.run_sync([exe, "-q", "-c"], timeout=20, input=data)
    return got.stdout or None


def test_dsh_zstd_archive_reads_like_plain_jsonl(tmp_path: Path):
    """`.jsonl.zstd` 解压路径保持可用：同一批行，压缩与不压缩必须解析出同一份结果。"""
    rows = [_dsh_user("2026-06-15T10:00:00Z", "压缩包也要能读"),
            _dsh_round("2026-06-15T10:00:01Z", step=1),
            _dsh_round("2026-06-15T10:01:00Z", step=2, mid="m-2", inp=500, cached=7500)]
    plain = _dsh_session(tmp_path, rows, session_id="sess-plain")
    packed = _dsh_session(tmp_path, rows, session_id="sess-packed", name="session.v7.jsonl.zstd")
    blob = _zstd(packed.read_bytes())
    if blob is None:
        pytest.skip("本机没有 zstandard 模块也没有 zstd 命令行，造不出 zstd 夹具")
    packed.write_bytes(blob)
    want = _assert_sessions(dsh.parse(DSH_SOURCE, plain, year=YEAR, tz=TZ))[0]
    got = _assert_sessions(dsh.parse(DSH_SOURCE, packed, year=YEAR, tz=TZ))[0]
    assert got.usage == want.usage == Usage(input=1500, cached_input=14500, output=400)
    assert len(got.slices) == 2
    _assert_slices_invariant(got)


def test_dsh_dirty_inputs_return_empty(tmp_path: Path):
    """I6：不存在 / 空文件 / 全是坏行 / 传进来是目录 / 只有未知事件 → 一律 []，永不抛。"""
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    garbage = tmp_path / "garbage.jsonl"
    garbage.write_text('{{{坏\n[]\n"字符串"\n{"type":"unknown/event"}\n', encoding="utf-8")
    assert dsh.parse(DSH_SOURCE, tmp_path / "nope.jsonl", year=YEAR, tz=TZ) == []
    assert dsh.parse(DSH_SOURCE, empty, year=YEAR, tz=TZ) == []
    assert dsh.parse(DSH_SOURCE, garbage, year=YEAR, tz=TZ) == []
    assert dsh.parse(DSH_SOURCE, tmp_path, year=YEAR, tz=TZ) == []
    assert dsh.parse(DSH_SOURCE, tmp_path / "truncated.jsonl.zstd", year=YEAR, tz=TZ) == []


# ================================================================ Antigravity


def _ag_rows(*, rounds: list[dict] | None = None, users: int = 2, model: str = GEMINI) -> list[dict]:
    """造一场 brain 会话的行：N 个人话 + N 段模型回包（每段带 usage）。默认两轮 8K 的小对话。"""
    rows: list[dict] = []
    for idx in range(users):
        rows.append({"step_index": idx, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                     "created_at": f"2026-06-15T10:{idx:02d}:00Z", "content": f"第{idx + 1}问"})
    fixed = rounds if rounds is not None else [
        {"input_tokens": 1000, "cache_read_tokens": 7000, "output_tokens": 200},
        {"input_tokens": 500, "cache_read_tokens": 7500, "output_tokens": 300},
    ]
    for idx, usage in enumerate(fixed):
        rows.append({"step_index": 10 + idx, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                     "created_at": f"2026-06-15T10:{10 + idx:02d}:00Z", "model": model,
                     "content": [{"type": "text", "text": f"第{idx + 1}答"}],
                     "tool_calls": [], **usage})
        rows.append({"step_index": 20 + idx, "source": "MODEL", "type": "GENERIC", "status": "DONE",
                     "created_at": f"2026-06-15T10:{10 + idx:02d}:30Z", "content": "工具回显"})
    return rows


def _ag_dir(root: Path, rows: list[dict] | None = None, *, uuid: str = "aaaaaaaa-1111-2222-3333-444444444444",
            sites: tuple[str, ...] = ("transcript.jsonl",), chunked: bool = False,
            extra: dict[str, list[dict]] | None = None) -> Path:
    """造一个真实形态的 brain/<uuid>/ 目录：.system_generated/logs/ 下按 sites 落文件。"""
    logs = root / "brain" / uuid / ".system_generated" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    body = rows if rows is not None else _ag_rows()
    text = "\n".join(json.dumps(row, ensure_ascii=False) for row in body) + "\n"
    for site in sites:
        (logs / site).write_text(text, encoding="utf-8")
    if chunked:
        for owner in ("transcript", "transcript_full"):
            chunk_dir = logs / "chunks" / owner
            chunk_dir.mkdir(parents=True, exist_ok=True)
            lines = text.splitlines(True)
            half = max(1, len(lines) // 2)
            (chunk_dir / "00000000.jsonl").write_text("".join(lines[:half]), encoding="utf-8")
            (chunk_dir / "00000001.jsonl").write_text("".join(lines[half:]), encoding="utf-8")
    for rel, extra_rows in (extra or {}).items():
        target = root / "brain" / uuid / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in extra_rows) + "\n",
                          encoding="utf-8")
    return root / "brain" / uuid


def test_antigravity_directory_input_yields_session(tmp_path: Path):
    """Antigravity 专项：`parse_file` 递进来的是**目录**（brain/<uuid>/）时也必须出 Session。

    旧实现把目录直接当文件读 → `iter_jsonl` 开目录必然 OSError → 静默 []，这正是「antigravity 漏扫」。
    """
    uuid = "bbbbbbbb-1111-2222-3333-444444444444"
    brain = _ag_dir(tmp_path, uuid=uuid, sites=("transcript.jsonl", "transcript_full.jsonl"), chunked=True)
    as_dir = _assert_sessions(antigravity.parse(AG_SOURCE, brain, year=YEAR, tz=TZ))
    session = as_dir[0]
    assert session.source == "antigravity" and session.agent == "antigravity"
    assert session.session_id == uuid
    assert session.turns == 2
    assert session.model == GEMINI
    assert session.usage == Usage(input=1500, cached_input=14500, output=500)
    _assert_slices_invariant(session)
    # 目录里同时存在 transcript / transcript_full / 两套 chunks：同一份数据只许算一遍
    assert len(session.slices) == 2
    assert str(brain) in session.path


def test_antigravity_file_and_directory_inputs_are_equivalent(tmp_path: Path):
    """单文件（transcript / transcript_full / 某个 chunk）与目录输入必须解析出同一份账。"""
    uuid = "cccccccc-1111-2222-3333-444444444444"
    brain = _ag_dir(tmp_path, uuid=uuid, sites=("transcript.jsonl", "transcript_full.jsonl"), chunked=True)
    logs = brain / ".system_generated" / "logs"
    as_dir = _assert_sessions(antigravity.parse(AG_SOURCE, brain, year=YEAR, tz=TZ))[0]
    variants = [logs / "transcript.jsonl", logs / "transcript_full.jsonl",
                logs / "chunks" / "transcript" / "00000001.jsonl"]
    for path in variants:
        got = _assert_sessions(antigravity.parse(AG_SOURCE, path, year=YEAR, tz=TZ))[0]
        assert got.usage == as_dir.usage, f"{path.name} 与目录输入不一致"
        assert got.turns == as_dir.turns
        assert got.session_id == uuid  # 位点不同也要认出同一场会话
        _assert_slices_invariant(got)
    # 传 str 也要认（parse_file 有时给的是 str）
    assert len(_assert_sessions(antigravity.parse(AG_SOURCE, str(brain), year=YEAR, tz=TZ))) == 1


def test_antigravity_chunks_only_layout_is_read(tmp_path: Path):
    """只剩轮转切片（合并版被裁掉）时也要读全：chunks/transcript/*.jsonl 按序拼起来就是同一份。"""
    uuid = "dddddddd-1111-2222-3333-444444444444"
    brain = _ag_dir(tmp_path, uuid=uuid, sites=(), chunked=True)
    session = _assert_sessions(antigravity.parse(AG_SOURCE, brain, year=YEAR, tz=TZ))[0]
    assert session.usage == Usage(input=1500, cached_input=14500, output=500)
    assert len(session.slices) == 2
    _assert_slices_invariant(session)


def test_antigravity_unknown_multi_file_layout_is_read(tmp_path: Path):
    """布局再变也不许整场漏掉：不只认 transcript.jsonl，聊天被拆成多个子文件时逐个读、别丢别重复。"""
    uuid = "eeeeeeee-1111-2222-3333-444444444444"
    rows = _ag_rows()
    half = len(rows) // 2
    brain = _ag_dir(tmp_path, uuid=uuid, sites=(), extra={
        ".system_generated/chat_part1.jsonl": rows[:half],
        ".system_generated/chat_part2.jsonl": rows[half:],
    })
    session = _assert_sessions(antigravity.parse(AG_SOURCE, brain, year=YEAR, tz=TZ))[0]
    assert session.usage == Usage(input=1500, cached_input=14500, output=500)
    assert session.turns == 2
    assert len(session.slices) == 2
    _assert_slices_invariant(session)


def test_antigravity_scratch_files_are_ignored(tmp_path: Path):
    """`scratch/` 是用户/agent 自己落文件的地方：里面的 jsonl 绝不能被当会话正文读进来。"""
    uuid = "ffffffff-1111-2222-3333-444444444444"
    noisy = [{"step_index": 99, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-06-15T11:00:00Z",
              "model": GEMINI, "input_tokens": 900000, "cache_read_tokens": 900000, "output_tokens": 900000}]
    brain = _ag_dir(tmp_path, uuid=uuid, extra={"scratch/session.jsonl": noisy,
                                                ".user_uploaded/uploaded.jsonl": noisy})
    session = _assert_sessions(antigravity.parse(AG_SOURCE, brain, year=YEAR, tz=TZ))[0]
    assert session.usage == Usage(input=1500, cached_input=14500, output=500)


def test_antigravity_system_checkpoint_rows_are_not_counted(tmp_path: Path):
    """SYSTEM 的 CHECKPOINT 行带一份汇总 usage（本机真实数据里 17 行）：整行忽略，否则就是虚高。"""
    rows = _ag_rows()
    rows.append({"step_index": 93, "source": "SYSTEM", "type": "CHECKPOINT", "created_at": "2026-06-15T12:00:00Z",
                 "input_tokens": 136998, "cache_read_tokens": 821980, "output_tokens": 28474})
    rows.append({"step_index": 94, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "created_at": "2026-06-15T12:00:01Z",
                 "content": "系统提示不算人打的字"})
    brain = _ag_dir(tmp_path, rows=rows)
    session = _assert_sessions(antigravity.parse(AG_SOURCE, brain, year=YEAR, tz=TZ))[0]
    assert session.usage == Usage(input=1500, cached_input=14500, output=500)
    assert session.turns == 2
    _assert_slices_invariant(session)


def test_antigravity_long_context_judged_per_round(tmp_path: Path):
    """I3：单轮 50K + 250K 缓存 = 300K > Claude 的 200K → 那一片 long_context=True。"""
    rows = _ag_rows(model="claude-opus-5-5-high", rounds=[
        {"input_tokens": 50000, "cache_read_tokens": 250000, "output_tokens": 800},
        {"input_tokens": 800, "cache_read_tokens": 900, "output_tokens": 90},
    ])
    session = _assert_sessions(antigravity.parse(AG_SOURCE, _ag_dir(tmp_path, rows=rows), year=YEAR, tz=TZ))[0]
    assert [item.long_context for item in session.slices] == [True, False]
    assert session.slices[0].model == "claude-opus-5-5-high"
    _assert_slices_invariant(session)


def test_antigravity_many_small_rounds_are_not_long_context(tmp_path: Path):
    """I4：30 轮 × 8K（累计 240K）都小于阈值 → 0 条 long_context 切片。"""
    rounds = [{"input_tokens": 1000, "cache_read_tokens": 7000, "output_tokens": 200} for _ in range(30)]
    rows = _ag_rows(model="claude-opus-4-5", rounds=rounds)
    session = _assert_sessions(antigravity.parse(AG_SOURCE, _ag_dir(tmp_path, rows=rows), year=YEAR, tz=TZ))[0]
    assert len(session.slices) == 30
    assert sum(1 for item in session.slices if item.long_context) == 0
    assert session.usage.total == 30 * 8200
    assert session.long_context is False


def test_antigravity_step_index_restart_keeps_both_rounds(tmp_path: Path):
    """续跑会把 step_index 从头再数一遍（本机 3 场真实会话如此）：两次真实调用都要留下。"""
    rows = [
        {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-06-15T10:00:00Z",
         "content": "第一段"},
        {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-06-15T10:00:01Z",
         "model": GEMINI, "input_tokens": 100, "cache_read_tokens": 900, "output_tokens": 10},
        {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-06-15T11:00:00Z",
         "content": "续跑后的第二段"},
        {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-06-15T11:00:01Z",
         "model": GEMINI, "input_tokens": 200, "cache_read_tokens": 1800, "output_tokens": 20},
    ]
    session = _assert_sessions(antigravity.parse(AG_SOURCE, _ag_dir(tmp_path, rows=rows), year=YEAR, tz=TZ))[0]
    assert len(session.slices) == 2
    assert session.turns == 2
    assert session.usage == Usage(input=300, cached_input=2700, output=30)
    _assert_slices_invariant(session)


def test_antigravity_other_year_rows_do_not_leak(tmp_path: Path):
    """行内时间按 tz 的本地年过滤：2025 的行不进四维；整场都在 2025 → []。"""
    rows = [
        {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2025-06-01T10:00:00Z",
         "content": "去年的问"},
        {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2025-06-01T10:00:01Z",
         "model": GEMINI, "input_tokens": 9000, "cache_read_tokens": 15000, "output_tokens": 900},
        {"step_index": 2, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-03-01T00:10:00Z",
         "content": "今年的问"},
        {"step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-03-01T00:10:01Z",
         "model": GEMINI, "input_tokens": 100, "cache_read_tokens": 900, "output_tokens": 10},
    ]
    brain = _ag_dir(tmp_path, rows=rows)
    session = _assert_sessions(antigravity.parse(AG_SOURCE, brain, year=YEAR, tz=TZ))[0]
    assert session.turns == 1
    assert session.usage == Usage(input=100, cached_input=900, output=10)
    previous = _assert_sessions(antigravity.parse(AG_SOURCE, brain, year=2025, tz=TZ))[0]
    assert previous.usage == Usage(input=9000, cached_input=15000, output=900)
    old_only = _ag_dir(tmp_path / "old", rows=rows[:2], uuid="99999999-1111-2222-3333-444444444444")
    assert antigravity.parse(AG_SOURCE, old_only, year=YEAR, tz=TZ) == []


def test_antigravity_dirty_and_empty_inputs_return_empty(tmp_path: Path):
    """I6：空目录 / 空文件 / 坏行 / 不存在的路径 → []，永不抛。"""
    uuid = "12345678-1111-2222-3333-444444444444"
    logs = tmp_path / "brain" / uuid / ".system_generated" / "logs"
    logs.mkdir(parents=True)
    assert antigravity.parse(AG_SOURCE, tmp_path / "brain" / uuid, year=YEAR, tz=TZ) == []  # 空壳目录
    (logs / "transcript.jsonl").write_text("", encoding="utf-8")
    assert antigravity.parse(AG_SOURCE, tmp_path / "brain" / uuid, year=YEAR, tz=TZ) == []  # 空文件
    (logs / "transcript.jsonl").write_text('{{{坏\n[]\n"字符串"\n{"type":"GENERIC"}\n', encoding="utf-8")
    assert antigravity.parse(AG_SOURCE, logs / "transcript.jsonl", year=YEAR, tz=TZ) == []  # 全是认不出的行
    assert antigravity.parse(AG_SOURCE, tmp_path / "nope" / "brain" / uuid, year=YEAR, tz=TZ) == []
    lonely = tmp_path / "lonely"
    lonely.mkdir()
    assert antigravity.parse(AG_SOURCE, lonely / "nope.jsonl", year=YEAR, tz=TZ) == []
