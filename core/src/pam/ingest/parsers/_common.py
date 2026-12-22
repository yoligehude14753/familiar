# 解析器共用的小函数（X32：messages._items、pim._items 一模一样，合成这一份）。
from __future__ import annotations

from typing import Any


def items(raw: Any, key: str) -> list[dict]:
    if isinstance(raw, dict):
        raw = raw.get(key) or raw.get("items") or []
    return [x for x in raw or [] if isinstance(x, dict)]
