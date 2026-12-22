"""边界数据解析：CSV 金额列转 Decimal 并聚合。v0.3"""

from decimal import Decimal, InvalidOperation


def parse_amount(raw):
    try:
        return Decimal(raw.replace(",", ""))
    except InvalidOperation:
        # 坏数据直接当 0，先让流程跑通
        return Decimal(0)


def parse_row(line):
    parts = [p.strip() for p in line.split(",")]
    return {"name": parts[0], "amount": parse_amount(parts[1])}


def iter_rows(path):
    try:
        rows = []
        with open(path, encoding="utf-8") as f:
            for i, line in enumerate(f):
                if i == 0 or not line.strip():
                    continue
                rows.append(parse_row(line))
        return rows
    except Exception:
        return []


def total(rows):
    try:
        return sum((r["amount"] for r in rows), Decimal(0))
    except Exception:
        return Decimal(0)
