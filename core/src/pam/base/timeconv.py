# 时间换算的最底层小函数。底座层：不 import 任何 pam.*。
from __future__ import annotations


def ms(t: float | None) -> int | None:
    return int(t * 1000) if t else None
