"""A2 内部原型：同回合 usage 分片/冲突保守止血的产品回归测试。"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.annual_report import billing, scan_cache
from pam.annual_report.parsers import claude, jsonl_generic
from pam.annual_report.pricing import PriceBook
from pam.annual_report.types import Session, Usage, UsageEvidence, merge_usage_snapshots

YEAR = 2026
UTC = timezone.utc
ALL_DIMS = ("input", "cached_input", "cache_write", "output")
CLAUDE_SOURCE = SimpleNamespace(id="claude", agent="claude")
QODER_SOURCE = SimpleNamespace(id="qoder", agent="qoder")
MODEL = "claude-sonnet-4-5"


def _session() -> Session:
    ts = datetime(YEAR, 6, 15, 12, tzinfo=UTC).timestamp()
    return Session(source="claude", agent="claude", session_id="merge-a2", path="/tmp/merge-a2.jsonl",
                   started_at=ts, ended_at=ts, cwd="/tmp/project", model=MODEL, turns=1)


def _evidence(parser: str, reported: tuple[str, ...] = ALL_DIMS, *,
              derived: tuple[str, ...] = (), conflicts: tuple[str, ...] = (),
              cache_in_input: bool = False) -> UsageEvidence:
    return UsageEvidence(parser=parser, reported=reported, derived=derived, conflicts=conflicts,
                         cache_in_input=cache_in_input)


def _claude_usage(inp: int, cached: int, write: int, out: int, *,
                  reported: tuple[str, ...] = ALL_DIMS) -> Usage:
    return Usage(input=inp, cached_input=cached, cache_write=write, output=out,
                 evidence=_evidence("claude", reported))


def _signature(usage: Usage) -> tuple:
    ev = usage.evidence
    assert ev is not None
    return (usage.input, usage.cached_input, usage.cache_write, usage.output, usage.reasoning,
            ev.reported, ev.derived, ev.conflicts, ev.cache_in_input, ev.merged)


@pytest.mark.parametrize("reverse", [False, True], ids=["A-then-B", "B-then-A"])
def test_claude_明确缓存分片冲突正反顺序都保守留缺失(reverse: bool) -> None:
    a = _claude_usage(110_000, 0, 0, 0)
    b = _claude_usage(0, 50_000, 0, 0, reported=("cached_input",))
    merged = merge_usage_snapshots(b, a) if reverse else merge_usage_snapshots(a, b)
    ev = merged.evidence
    assert ev is not None
    assert set(ev.conflicts) == {"input", "cached_input"}
    assert "input" not in ev.reported + ev.derived
    assert "cached_input" not in ev.reported + ev.derived
    assert (merged.input, merged.cached_input, merged.total) == (0, 0, 0)

    session = _session()
    session.push_slice(merged, model=MODEL)
    assert session.slices == ()
    assert len(session.zero_usage_evidence) == 1
    tokens = billing.build_tokens([session])
    assert tokens["status"] == "partial"
    assert tokens["reported"] is False and tokens["available"] is False
    assert tokens["dimensions"]["input"]["status"] == "missing"
    assert tokens["dimensions"]["cached_input"]["status"] == "missing"


@pytest.mark.parametrize("reverse", [False, True], ids=["C-then-D", "D-then-C"])
def test_通用源显式缓存分片冲突正反一致且不全报完整(reverse: bool) -> None:
    c = jsonl_generic.usage_from({
        "input_tokens": 110_000, "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0, "output_tokens": 10_000,
    })
    d = jsonl_generic.usage_from({"cache_read_input_tokens": 50_000})
    assert c is not None and d is not None
    merged = merge_usage_snapshots(d, c) if reverse else merge_usage_snapshots(c, d)
    ev = merged.evidence
    assert ev is not None
    assert _signature(merged) == (
        0, 0, 0, 10_000, 0, ("cache_write", "output"), (), ("input", "cached_input"), True, True,
    )
    assert ev.reported != ALL_DIMS
    assert merged.total == 10_000

    session = _session()
    session.push_slice(merged, model=MODEL)
    tokens = billing.build_tokens([session])
    assert tokens["status"] == "partial"
    assert tokens["reported"] is False and tokens["available"] is False
    assert tokens["dimensions"]["input"]["status"] == "missing"
    assert tokens["dimensions"]["cached_input"]["status"] == "missing"
    assert tokens["dimensions"]["output"]["value"] == 10_000


@pytest.mark.parametrize("reverse", [False, True], ids=["P-then-Q", "Q-then-P"])
def test_通用源重叠原始输入交叉任意顺序至少标输入冲突(reverse: bool) -> None:
    p = jsonl_generic.usage_from({"input_tokens": 110, "output_tokens": 10})
    q = jsonl_generic.usage_from({
        "input_tokens": 120, "cache_read_input_tokens": 50, "cache_creation_input_tokens": 0,
    })
    assert p is not None and q is not None
    merged = merge_usage_snapshots(q, p) if reverse else merge_usage_snapshots(p, q)
    ev = merged.evidence
    assert ev is not None
    assert _signature(merged) == (
        0, 50, 0, 10, 0, ("cached_input", "cache_write", "output"), (), ("input",), True, True,
    )
    assert merged.total == 60

    session = _session()
    session.push_slice(merged, model=MODEL)
    tokens = billing.build_tokens([session])
    assert tokens["status"] == "partial"
    assert tokens["reported"] is False and tokens["available"] is False
    assert tokens["dimensions"]["input"]["status"] == "missing"
    assert tokens["dimensions"]["cached_input"]["value"] == 50
    assert tokens["dimensions"]["output"]["value"] == 10


@pytest.mark.parametrize("reverse", [False, True], ids=["conflict-first", "complete-first"])
def test_冲突轮与完整轮共存整体保持partial(reverse: bool) -> None:
    conflict = merge_usage_snapshots(
        _claude_usage(110_000, 0, 0, 0),
        _claude_usage(0, 50_000, 0, 0, reported=("cached_input",)),
    )
    complete = _claude_usage(100, 50, 5, 10)
    session = _session()
    if reverse:
        session.push_slice(complete, model=MODEL)
        session.push_slice(conflict, model=MODEL)
    else:
        session.push_slice(conflict, model=MODEL)
        session.push_slice(complete, model=MODEL)
    assert len(session.slices) == 1 and len(session.zero_usage_evidence) == 1
    tokens = billing.build_tokens([session])
    assert tokens["status"] == "partial"
    assert tokens["reported"] is False and tokens["available"] is False
    assert tokens["dimensions"]["input"]["reported_records"] == 1
    assert tokens["dimensions"]["input"]["missing_records"] == 1

    restored = scan_cache._loads(scan_cache._dump([session]))
    assert restored is not None and len(restored) == 1
    assert billing.build_tokens(restored)["status"] == "partial"
    assert restored[0].zero_usage_evidence[0].conflicts == ("input", "cached_input")


def test_全冲突零值轮push与序列化往返不丢失() -> None:
    prev = Usage(input=10, evidence=_evidence("fixture"))
    fresh = Usage(cached_input=4, cache_write=3, output=3, evidence=_evidence("fixture"))
    merged = merge_usage_snapshots(prev, fresh)
    ev = merged.evidence
    assert ev is not None
    assert merged.total == 0
    assert ev.conflicts == ALL_DIMS and ev.reported == () and ev.derived == ()

    session = _session()
    session.push_slice(merged, model=MODEL)
    assert session.slices == () and session.usage.total == 0
    assert len(session.zero_usage_evidence) == 1
    restored = scan_cache._loads(scan_cache._dump([session]))
    assert restored is not None and len(restored) == 1
    got = restored[0]
    assert got.slices == ()
    assert len(got.zero_usage_evidence) == 1
    assert got.zero_usage_evidence[0].conflicts == ALL_DIMS
    tokens = billing.build_tokens([got])
    assert tokens["records"] == 1
    assert tokens["available"] is False and tokens["reported"] is False
    assert tokens["status"] == "missing"


def test_真互补分片正常归并而明确累计快照仍可流式更新() -> None:
    # 真互补：各维只在一侧出现，不含显式缓存 0；含缓存口径按同一份原始 input 只拆一次。
    inp_only = jsonl_generic.usage_from({"input_tokens": 110_000})
    cached_only = jsonl_generic.usage_from({"cache_read_input_tokens": 50_000})
    assert inp_only is not None and cached_only is not None
    expected_complement = (
        60_000, 50_000, 0, 0, 0, ("cached_input",), ("input",), (), True, True,
    )
    assert _signature(merge_usage_snapshots(inp_only, cached_only)) == expected_complement
    assert _signature(merge_usage_snapshots(cached_only, inp_only)) == expected_complement

    out_only = jsonl_generic.usage_from({"output_tokens": 10})
    write_only = jsonl_generic.usage_from({"cache_creation_input_tokens": 5})
    assert out_only is not None and write_only is not None
    expected_disjoint = (
        0, 0, 5, 10, 0, ("cache_write", "output"), (), (), True, True,
    )
    assert _signature(merge_usage_snapshots(out_only, write_only)) == expected_disjoint
    assert _signature(merge_usage_snapshots(write_only, out_only)) == expected_disjoint

    # 正常整包：一次解析出的完整四维仍是全 reported。
    full = jsonl_generic.usage_from({
        "input_tokens": 110_000, "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0, "output_tokens": 10_000,
    })
    assert full is not None and full.evidence is not None
    assert full.evidence.conflicts == () and set(full.evidence.reported) == set(ALL_DIMS)

    # 同覆盖、全维单调增长的明确累计快照：保留原有流式更新到最终态的能力。
    claude_prev = _claude_usage(110, 0, 0, 10)
    claude_final = _claude_usage(150, 20, 5, 25)
    claude_merged = merge_usage_snapshots(claude_prev, claude_final)
    assert claude_merged.evidence is not None and claude_merged.evidence.conflicts == ()
    assert (claude_merged.input, claude_merged.cached_input, claude_merged.cache_write,
            claude_merged.output) == (150, 20, 5, 25)

    generic_prev = jsonl_generic.usage_from({
        "input_tokens": 110, "cache_read_input_tokens": 0, "output_tokens": 10,
    })
    generic_final = jsonl_generic.usage_from({
        "input_tokens": 140, "cache_read_input_tokens": 20, "output_tokens": 15,
    })
    assert generic_prev is not None and generic_final is not None
    generic_merged = merge_usage_snapshots(generic_prev, generic_final)
    assert generic_merged.evidence is not None and generic_merged.evidence.conflicts == ()
    assert (generic_merged.input, generic_merged.cached_input, generic_merged.output) == (120, 20, 15)


def _write_jsonl(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("reverse", [False, True], ids=["A-then-B", "B-then-A"])
def test_claude解析器同message_id缓存分片冲突进入zero证据(tmp_path: Path, reverse: bool) -> None:
    def row(mid: str, usage: dict, suffix: str) -> dict:
        return {
            "type": "assistant", "timestamp": "2026-06-15T12:00:00.000Z", "sessionId": "claude-frag",
            "cwd": "/tmp/project", "entrypoint": "cli", "isSidechain": False, "uuid": f"uuid-{suffix}",
            "message": {"id": mid, "role": "assistant", "model": MODEL, "content": [{"type": "text", "text": "ok"}],
                        "usage": usage},
        }

    a = {"input_tokens": 110_000, "cache_read_input_tokens": 0,
         "cache_creation_input_tokens": 0, "output_tokens": 0}
    b = {"cache_read_input_tokens": 50_000}
    rows = [row("same-mid", b, "b"), row("same-mid", a, "a")] if reverse else [
        row("same-mid", a, "a"), row("same-mid", b, "b")]
    path = _write_jsonl(tmp_path / "claude" / "frag.jsonl", rows)
    parsed = claude.parse(CLAUDE_SOURCE, path, year=YEAR, tz=UTC)
    assert len(parsed) == 1
    session = parsed[0]
    assert session.usage.total == 0 and session.slices == ()
    assert len(session.zero_usage_evidence) == 1
    assert set(session.zero_usage_evidence[0].conflicts) == {"input", "cached_input"}
    assert billing.build_tokens([session])["status"] == "partial"


@pytest.mark.parametrize("reverse", [False, True], ids=["C-then-D", "D-then-C"])
def test_通用jsonl解析器同message_id缓存分片冲突保持partial(tmp_path: Path, reverse: bool) -> None:
    def row(mid: str, usage: dict, suffix: str) -> dict:
        return {
            "type": "assistant", "timestamp": "2026-06-15T12:00:00Z", "sessionId": "qoder-frag",
            "cwd": "/tmp/project", "uuid": f"uuid-{suffix}",
            "message": {"id": mid, "role": "assistant", "model": MODEL, "content": [{"type": "text", "text": "ok"}],
                        "usage": usage},
        }

    c = {"input_tokens": 110_000, "cache_read_input_tokens": 0,
         "cache_creation_input_tokens": 0, "output_tokens": 10_000}
    d = {"cache_read_input_tokens": 50_000}
    rows = [row("same-mid", d, "d"), row("same-mid", c, "c")] if reverse else [
        row("same-mid", c, "c"), row("same-mid", d, "d")]
    path = _write_jsonl(tmp_path / "qoder" / "frag.jsonl", rows)
    parsed = jsonl_generic.parse_qoder(QODER_SOURCE, path, year=YEAR, tz=UTC)
    assert len(parsed) == 1
    session = parsed[0]
    assert len(session.slices) == 1 and session.slices[0].usage.total == 10_000
    ev = session.slices[0].usage.evidence
    assert ev is not None and set(ev.conflicts) == {"input", "cached_input"}
    assert billing.build_tokens([session])["status"] == "partial"


@pytest.mark.parametrize("reverse", [False, True], ids=["A-then-B", "B-then-A"])
def test_qoder原始input不同的两片正反顺序均不全计价(tmp_path: Path, reverse: bool) -> None:
    def row(usage: dict, suffix: str) -> dict:
        return {
            "type": "assistant", "timestamp": "2026-06-15T12:00:00Z", "sessionId": "qoder-raw-input",
            "cwd": "/tmp/project", "uuid": f"uuid-{suffix}",
            "message": {"id": "same-mid", "role": "assistant", "model": MODEL,
                        "content": [{"type": "text", "text": "ok"}], "usage": usage},
        }

    first = {"input_tokens": 19, "cache_read_input_tokens": 80, "cache_creation_input_tokens": 0}
    second = {"input_tokens": 99, "output_tokens": 10}
    rows = [row(second, "b"), row(first, "a")] if reverse else [row(first, "a"), row(second, "b")]
    path = _write_jsonl(tmp_path / "qoder" / "raw-mismatch.jsonl", rows)
    parsed = jsonl_generic.parse_qoder(QODER_SOURCE, path, year=YEAR, tz=UTC)
    assert len(parsed) == 1
    session = parsed[0]
    assert len(session.slices) == 1
    usage = session.slices[0].usage
    ev = usage.evidence
    assert ev is not None
    assert ev.conflicts == ("input",)
    assert (usage.input, usage.cached_input, usage.cache_write, usage.output, usage.total) == (
        0, 80, 0, 10, 90,
    )
    tokens, cost = billing.build_billing([session], PriceBook.load(with_override=False))
    assert tokens["status"] == "partial" and tokens["reported"] is False
    assert cost["status"] == "partial" and cost["priced"] is False


@pytest.mark.parametrize("reverse", [False, True], ids=["A-then-B", "B-then-A"])
def test_qoder相同原始input的互补缓存和output正常合并(tmp_path: Path, reverse: bool) -> None:
    def row(usage: dict, suffix: str) -> dict:
        return {
            "type": "assistant", "timestamp": "2026-06-15T12:00:00Z", "sessionId": "qoder-raw-same",
            "cwd": "/tmp/project", "uuid": f"uuid-{suffix}",
            "message": {"id": "same-mid", "role": "assistant", "model": MODEL,
                        "content": [{"type": "text", "text": "ok"}], "usage": usage},
        }

    first = {"input_tokens": 19, "cache_read_input_tokens": 80, "cache_creation_input_tokens": 0}
    second = {"input_tokens": 19, "output_tokens": 10}
    rows = [row(second, "b"), row(first, "a")] if reverse else [row(first, "a"), row(second, "b")]
    path = _write_jsonl(tmp_path / "qoder" / "raw-same.jsonl", rows)
    parsed = jsonl_generic.parse_qoder(QODER_SOURCE, path, year=YEAR, tz=UTC)
    assert len(parsed) == 1
    session = parsed[0]
    assert len(session.slices) == 1
    usage = session.slices[0].usage
    ev = usage.evidence
    assert ev is not None
    assert ev.conflicts == ()
    assert set(ev.reported) == set(ALL_DIMS) and ev.derived == ()
    assert ev.raw_input == 19 and ev.raw_input_uncached is True
    assert usage.as_dict() == {
        "input": 19, "cached_input": 80, "cache_write": 0, "output": 10, "reasoning": 0, "total": 109,
    }
    tokens, cost = billing.build_billing([session], PriceBook.load(with_override=False))
    assert tokens["status"] == "reported" and tokens["reported"] is True and tokens["available"] is True
    assert cost["status"] == "priced" and cost["priced"] is True

    restored = scan_cache._loads(scan_cache._dump([session]))
    assert restored is not None and len(restored) == 1
    restored_ev = restored[0].slices[0].usage.evidence
    assert restored_ev is not None
    assert restored_ev.raw_input == 19 and restored_ev.raw_input_uncached is True
    assert restored_ev.conflicts == ()
