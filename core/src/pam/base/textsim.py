# 两段文字的相似度小函数（X32：alignment._sim、forget.overlap、studying._overlap 三份一模一样，合成这一份）。
from __future__ import annotations


def overlap(a: str, b: str) -> float:
    from ..feeds.ideas import trigrams

    x, y = trigrams(a), trigrams(b)
    return len(x & y) / max(1, min(len(x), len(y))) if x and y else 0.0
