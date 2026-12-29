# 验证分段耗时、预算和原文完整性。
# 运行 uv run --project core pytest core/tests/test_segments.py
# 依赖 Core 测试环境。
from time import perf_counter

import pytest

from pam.model.segments import split_by_budget
from pam.model.tokens import estimate_text_budget


def test_large_mixed_text_split():
    text = "中文 abcdefghijkl\n" * 25600  # 500 KiB
    start = perf_counter()
    segments = split_by_budget([text], 8192)
    elapsed = perf_counter() - start
    assert elapsed < 0.5
    assert len(segments) == 16
    assert all(sum(map(estimate_text_budget, segment)) <= 8192 for segment in segments)
    assert "".join(piece for segment in segments for piece in segment) == text


def test_round_after_combining_and_keep_unseparated_text():
    assert split_by_budget(["中\n文\n字"], 2) == [["中\n"], ["文\n"], ["字"]]
    assert split_by_budget(["中\n文\n字"], 4) == [["中\n文\n字"]]
    text = "中文abc🙂" * 20
    parts = split_by_budget([text], 5)
    assert all(estimate_text_budget(part) <= 5 for part, in parts)
    assert "".join(part for part, in parts) == text
    assert split_by_budget(["中"], 1) == [["中"]]
