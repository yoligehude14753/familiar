"""边界数据解析：CSV 金额列转 Decimal 并聚合。v0.2"""

from decimal import Decimal, InvalidOperation


def parse_amount(raw):
    return Decimal(raw.replace(",", ""))


def parse_row(line):
    parts = [p.strip() for p in line.split(",")]
    return {"name": parts[0], "amount": parse_amount(parts[1])}


def iter_rows(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for i, line in enumerate(f):
            if i == 0 or not line.strip():
                continue
            rows.append(parse_row(line))
    return rows


def total(rows):
    return sum((r["amount"] for r in rows), Decimal(0))
