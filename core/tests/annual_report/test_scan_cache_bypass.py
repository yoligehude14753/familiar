# scan_cache：bypass_cache=True 跳过旧缓存读取，重新解析并把最新结果写回缓存。
from __future__ import annotations

from pathlib import Path

from pam.annual_report import scan_cache
from pam.annual_report.types import Session, Usage

YEAR = 2026


def _session(text: str) -> list[Session]:
    s = Session(source="claude", agent="claude", session_id="s1", path="/scan/a.jsonl",
                started_at=1_785_000_000.0, ended_at=1_785_000_060.0, cwd="/work/app",
                model="gpt-6", human=True, turns=1, user_texts=[text])
    s.push_slice(Usage(input=100, output=10), model="gpt-6")
    return [s]


def test_get_or_parse_bypass_cache_skips_hit_and_refreshes(tmp_path):
    db = scan_cache.cache_path(tmp_path / "data")
    src = tmp_path / "src.jsonl"
    src.write_text("{}\n", encoding="utf-8")
    scan_cache.reset_stats()
    calls: list[int] = []
    values = [_session("旧句子"), _session("新句子")]

    def parse():
        calls.append(1)
        return values[min(len(calls) - 1, len(values) - 1)]

    first = scan_cache.get_or_parse(db, source_id="claude", path=src, year=YEAR, parse=parse)
    assert calls == [1] and first == values[0]
    scan_cache.reset_stats()
    normal = scan_cache.get_or_parse(db, source_id="claude", path=src, year=YEAR, parse=parse)
    assert normal == values[0] and calls == [1], "普通扫描应命中旧缓存"
    assert scan_cache.stats()["hit"] == 1 and scan_cache.stats()["miss"] == 0

    scan_cache.reset_stats()
    forced = scan_cache.get_or_parse(db, source_id="claude", path=src, year=YEAR, parse=parse, bypass_cache=True)
    assert forced == values[1] and calls == [1, 1], "bypass_cache=True 必须跳过旧缓存重新解析"
    assert scan_cache.stats()["hit"] == 0 and scan_cache.stats()["miss"] == 1

    scan_cache.reset_stats()
    after = scan_cache.get_or_parse(db, source_id="claude", path=src, year=YEAR, parse=parse)
    assert after == values[1] and len(calls) == 2, "重解析结果必须写回缓存，后续正常扫描命中新内容"
    assert scan_cache.stats()["hit"] == 1 and scan_cache.stats()["miss"] == 0
