"""边界数据解析：CSV 金额列转 Decimal 并聚合。v0.3（根因修复）"""

import re
from decimal import Decimal

_AMOUNT = re.compile(r"^-?\d{1,3}(,\d{3})*(\.\d+)?$|^-?\d+(\.\d+)?$")


def parse_amount(raw):
    """严格解析金额；不可解析时抛 ValueError，由调用方决定跳过还是失败。"""
    text = raw.replace("\u00a0", "").replace("\u3000", "").strip()
    if not _AMOUNT.match(text):
        raise ValueError(f"非法金额: {raw!r}")
    return Decimal(text.replace(",", ""))


def parse_row(line):
    parts = [p.strip() for p in line.replace("\u00a0", " ").split(",")]
    if len(parts) < 2:
        raise ValueError(f"非法行: {line!r}")
    return {"name": parts[0], "amount": parse_amount(parts[1])}


def iter_rows(path):
    """逐行解析；坏行累积到 RowError 里抛出，绝不静默跳过。"""
    rows, bad = [], []
    with open(path, encoding="utf-8") as f:
        for i, line in enumerate(f):
            if i == 0 or not line.strip():
                continue
            try:
                rows.append(parse_row(line))
            except ValueError as exc:
                bad.append((i + 1, str(exc)))
    if bad:
        raise ValueError(f"{path} 有 {len(bad)} 行无法解析: {bad[:3]}")
    return rows


def total(rows):
    return sum((r["amount"] for r in rows), Decimal(0))
