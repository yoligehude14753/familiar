# Build a formula workbook and independent ledger receipt from authorized CSVs.
# Run: python3 -I build_budget.py --wechat FILE --alipay FILE --budget FILE --month YYYY-MM --out EMPTY_DIR [--mapping JSON]
# Requires openpyxl. Reads only the explicit input paths; it does not connect to payment services.
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Font, PatternFill

HEADERS = {
    "wechat": {"time": "交易时间", "type": "交易类型", "counterparty": "交易对方", "description": "商品",
               "direction": "收/支", "amount": "金额(元)", "status": "当前状态", "id": "交易单号"},
    "alipay": {"time": "交易时间", "type": "交易分类", "counterparty": "交易对方", "description": "商品说明",
               "direction": "收/支", "amount": "金额", "status": "交易状态", "id": "交易订单号"},
}
DEFAULT_MAP = {
    "房东":"住房", "幸福里物业":"住房", "城市电力公司":"住房", "城市燃气公司":"住房",
    "邻里超市":"买菜", "鲜到家生鲜":"买菜", "东门菜市场蔬菜摊":"买菜",
    "街角咖啡":"餐饮外卖", "饱饱外卖":"餐饮外卖", "樱町日料":"餐饮外卖", "老灶火锅":"餐饮外卖",
    "炭香烤肉":"餐饮外卖", "茶语奶茶":"餐饮外卖", "快滴出行":"交通", "城市地铁":"交通",
    "城北加油站":"交通", "好物优选官方店":"购物", "迷雾剧本杀馆":"娱乐", "星光影城":"娱乐",
    "橙子视频":"娱乐", "同事婚礼群":"人情", "康康大药房":"医疗", "安心口腔诊所":"医疗",
    "城市菜市场":"买菜", "海棠面馆":"餐饮外卖", "北站停车场":"交通", "城市燃气公司":"住房",
}
MONEY = '#,##0.00;[Red]-#,##0.00'


def clean(s):
    return (s or "").replace("\t", "").strip()


def amount(s):
    s = clean(s).replace("¥", "").replace(",", "")
    value = round(float(s), 2)
    if not math.isfinite(value):
        raise ValueError("nonfinite amount")
    return value


def read_export(path: Path, channel: str):
    enc = "utf-8-sig" if channel == "wechat" else "gbk"
    lines = path.read_text(encoding=enc).splitlines()
    cols = HEADERS[channel]
    index = next((i for i, line in enumerate(lines) if line.lstrip().startswith(cols["time"] + ",")), None)
    if index is None:
        raise ValueError(f"{channel}: transaction table header not found")
    original = list(csv.reader(lines[index:]))
    rows = []
    for row_num, raw in enumerate(csv.DictReader(lines[index:]), index + 2):
        if not clean(raw.get(cols["time"])):
            continue
        try:
            tx_time = clean(raw[cols["time"]])
            date.fromisoformat(tx_time[:10])
            tx_id = clean(raw.get(cols["id"]))
            if not tx_id:
                raise ValueError("missing transaction id")
            rows.append({"time": tx_time, "source": channel, "type": clean(raw.get(cols["type"])),
                         "counterparty": clean(raw.get(cols["counterparty"])),
                         "description": clean(raw.get(cols["description"])),
                         "direction": clean(raw.get(cols["direction"])), "amount": amount(raw.get(cols["amount"])),
                         "status": clean(raw.get(cols["status"])), "transaction_id": tx_id,
                         "included": "待分类", "reason": "", "category": "待确认", "row": row_num})
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"{channel} row {row_num}: {exc}") from exc
    return original, rows


def budget_rows(path):
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\|\s*([^|]+?)\s*\|\s*(\d+(?:\.\d+)?)\s*\|", line)
        if m:
            out.append((m.group(1), float(m.group(2))))
    if not out or len({name for name, _ in out}) != len(out):
        raise ValueError("budget must contain unique categories and nonnegative monthly amounts")
    return out


def transfer_names_from_budget(path):
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^\s*我们俩[：:]\s*(.+)$", line)
        if match:
            names = [re.sub(r"[（(].*$", "", item).strip() for item in re.split(r"[，,]", match.group(1))]
            return [name for name in names if name]
    return []


def classify(rows, mapping, transfer_names):
    seen, duplicate_total = set(), 0.0
    for row in sorted(rows, key=lambda r: (r["time"], r["source"], r["row"])):
        key = (row["source"], row["transaction_id"])
        cp, status, direction, desc, typ = row["counterparty"], row["status"], row["direction"], row["description"], row["type"]
        if key in seen:
            row.update(included="不计入", reason="重复导出")
            duplicate_total += row["amount"] if direction == "支出" else 0
            continue
        seen.add(key)
        if any(x in status for x in ("关闭", "失败")):
            row.update(included="不计入", reason="交易关闭或失败")
        elif "退款" in status or re.search(r"_R\d+$", row["transaction_id"]):
            row.update(included="冲减", reason="退款冲减原消费")
            row["linked_id"] = re.sub(r"_R\d+$", "", row["transaction_id"])
        elif direction == "收入":
            row.update(included="不计入", reason="收入不抵支出")
        elif direction in ("/", "不计收支"):
            row.update(included="不计入", reason="中性交易")
        elif any(name and name in cp for name in transfer_names):
            row.update(included="不计入", reason="家庭成员互转")
        elif "还款" in desc or "还款" in typ:
            row.update(included="不计入", reason="信用卡或花呗还款")
        elif direction != "支出":
            row.update(included="不计入", reason="非支出交易")
        else:
            row.update(included="计入", reason="")
            row["category"] = mapping.get(cp, "待确认")
    by_id = {(r["source"], r["transaction_id"]): r for r in rows}
    for row in rows:
        if row.get("linked_id"):
            original = by_id.get((row["source"], row["linked_id"]))
            if original:
                row["category"] = original.get("category", "待确认")
            else:
                row["reason"] += "，原单未匹配"
    return duplicate_total


def build(args):
    wraw, wechat = read_export(args.wechat, "wechat")
    araw, alipay = read_export(args.alipay, "alipay")
    budget = budget_rows(args.budget)
    mapping = DEFAULT_MAP.copy()
    if args.mapping:
        user_map = json.loads(args.mapping.read_text(encoding="utf-8"))
        if not isinstance(user_map, dict) or not all(isinstance(k, str) and v in {c for c, _ in budget} for k, v in user_map.items()):
            raise ValueError("mapping must map counterparty strings to budget categories")
        mapping.update(user_map)
    transfers = set(transfer_names_from_budget(args.budget))
    transfers.update(x for x in (args.transfer_name or []) if x)
    rows = sorted(wechat + alipay, key=lambda r: (r["time"], r["source"], r["row"]))
    dup = classify(rows, mapping, sorted(transfers))
    month = args.month
    if not re.fullmatch(r"\d{4}-\d{2}", month):
        raise ValueError("month must use YYYY-MM")
    year, mon = map(int, month.split("-"))
    days = (date(year + (mon == 12), mon % 12 + 1, 1) - date(year, mon, 1)).days
    args.out.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    overview = wb.active
    overview.title = "总览"
    summary = wb.create_sheet("分类汇总")
    detail = wb.create_sheet("合并明细")
    maps = wb.create_sheet("分类映射")
    wsheet = wb.create_sheet("微信原始")
    asheet = wb.create_sheet("支付宝原始")
    header_fill = PatternFill("solid", fgColor="DDE7F3")
    input_fill = PatternFill("solid", fgColor="FFF2CC")
    for ws in wb.worksheets:
        ws.freeze_panes = "A2"
    overview.append([f"{month} 收支复盘"])
    overview.append(["预算和商户分类可编辑；待确认行不自动分类。"])
    overview.append(["指标", "金额"])
    overview.append(["纳入明细合计", "=SUM(合并明细!M:M)"])
    overview.append(["按分类汇总合计", None])
    overview.append(["核对差额", "=B4-B5"])
    overview.append(["重复支出金额（独立解析）", round(dup, 2)])
    overview.append(["待确认金额", '=SUMIF(合并明细!J:J,"待确认",合并明细!M:M)'])
    for c in range(1, 3):
        overview.cell(3, c).font = Font(bold=True)
        overview.cell(3, c).fill = header_fill
    overview["A11"] = "预算对比"
    overview.append(["类别", "预算", "实际", "差额"])
    cats = [c for c, _ in budget]
    for idx, (cat, amt) in enumerate(budget, 13):
        overview.cell(idx, 1, cat)
        overview.cell(idx, 2, amt).fill = input_fill
        overview.cell(idx, 3, f'=SUMIF(\'分类汇总\'!A:A,A{idx},\'分类汇总\'!B:B)')
        overview.cell(idx, 4, f"=C{idx}-B{idx}")
        for col in (2, 3, 4): overview.cell(idx, col).number_format = MONEY
    for col in range(1, 5): overview.cell(12, col).font = Font(bold=True); overview.cell(12, col).fill = header_fill
    overview.conditional_formatting.add(f"D13:D{12+len(budget)}", CellIsRule(operator="greaterThan", formula=["0"], fill=PatternFill("solid", fgColor="F4CCCC")))
    maps.append(["交易对方", "类别"])
    for cp, cat in sorted(mapping.items()): maps.append([cp, cat])
    for c in maps[1]: c.font = Font(bold=True); c.fill = header_fill
    detail.append(["时间", "来源", "类型", "交易对方", "说明", "方向", "金额", "状态", "交易号", "分类", "计入状态", "剔除原因", "计入金额", "关联原单"])
    for row in rows:
        detail.append([row["time"], row["source"], row["type"], row["counterparty"], row["description"], row["direction"],
                       row["amount"], row["status"], row["transaction_id"], row["category"], row["included"], row["reason"],
                       f'=IF(K{detail.max_row+1}="计入",G{detail.max_row+1},IF(K{detail.max_row+1}="冲减",-G{detail.max_row+1},0))', row.get("linked_id", "")])
        detail.cell(detail.max_row, 7).number_format = MONEY
        detail.cell(detail.max_row, 13).number_format = MONEY
    for c in detail[1]: c.font = Font(bold=True); c.fill = header_fill
    summary.append(["分类", "计入金额", "笔数"])
    for cat in cats + ["待确认"]:
        i = summary.max_row + 1
        summary.append([cat, f'=SUMIF(\'合并明细\'!J:J,A{i},\'合并明细\'!M:M)',
                        f'=COUNTIFS(\'合并明细\'!J:J,A{i},\'合并明细\'!K:K,"计入")'])
        summary.cell(i, 2).number_format = MONEY
    total_row = summary.max_row + 1
    summary.append(["合计", f"=SUM(B2:B{total_row-1})", f"=SUM(C2:C{total_row-1})"])
    summary.cell(total_row, 2).number_format = MONEY
    overview["B5"] = f"='分类汇总'!B{total_row}"
    for ws, source in ((wsheet, wraw), (asheet, araw)):
        for raw in source: ws.append(raw)
        for c in ws[1]: c.font = Font(bold=True); c.fill = header_fill
    for ws in wb.worksheets:
        ws.auto_filter.ref = ws.dimensions
        for col in ws.columns:
            letter = col[0].column_letter
            width = min(48, max(10, max((len(str(c.value or "")) for c in col[:100]), default=10) + 2))
            ws.column_dimensions[letter].width = width
        for row in ws.iter_rows():
            for c in row: c.alignment = Alignment(vertical="top", wrap_text=True)
    output = args.out / f"budget-{month}.xlsx"
    wb.save(output)
    total = round(sum((r["amount"] if r["included"] == "计入" else -r["amount"] if r["included"] == "冲减" else 0) for r in rows), 2)
    excluded = Counter(r["reason"] for r in rows if r["reason"])
    pending = [r for r in rows if r["included"] == "计入" and r["category"] == "待确认"]
    categorized = sum(r["amount"] for r in rows if r["included"] == "计入")
    refund = sum(r["amount"] for r in rows if r["included"] == "冲减")
    receipt = {"status":"local_workbook_built", "run_id":None, "month":month,
               "inputs":{str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in (args.wechat,args.alipay,args.budget)},
               "raw_rows":len(rows), "expense_before_exclusion_and_refund":round(categorized,2),
               "duplicate_expense_excluded":round(dup,2), "refunds":round(refund,2),
               "net_expense":total, "pending_rows":len(pending), "pending_amount":round(sum(r["amount"] for r in pending),2),
               "transfer_names":sorted(transfers), "excluded_reasons":dict(excluded), "workbook":str(output),
               "formula_recalculation":"not performed by Python; open with a spreadsheet engine to recalculate",
               "network_access":False}
    (args.out / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, ensure_ascii=False))
    return receipt


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--wechat", type=Path)
    p.add_argument("--alipay", type=Path)
    p.add_argument("--budget", type=Path)
    p.add_argument("--month", required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--mapping", type=Path)
    p.add_argument("--transfer-name", action="append")
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    try:
        if not all((args.wechat, args.alipay, args.budget)):
            raise ValueError("wechat, alipay and budget paths are required")
        build(args)
        return 0
    except (ValueError, OSError, KeyError, TypeError) as exc:
        result = {"status":"blocked", "run_id":None, "blockers":[str(exc)]}
        (args.out / "receipt.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
