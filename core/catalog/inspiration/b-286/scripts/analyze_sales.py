# Recompute sales, refunds, period comparisons and dimension contributions.
# Run: python3 -I analyze_sales.py --materials DIR --out DIR [period flags]
# Needs Python standard library, authorized order CSV, product CSV and notes.
import argparse
import csv
import hashlib
import json
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

DEFAULT_CURRENT = ('2025-10-01', '2026-09-30')
DEFAULT_PRIOR = ('2024-10-01', '2025-09-30')
D = Decimal


def money(text):
    value = D((text or '').strip().replace('¥', '').replace(',', '') or '0')
    if not value.is_finite():
        raise ValueError('non-finite money')
    return value


def load(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def aggregate(rows):
    sales = sum((r['单价'] * r['数量'] for r in rows), D(0))
    refunds = sum((r['退款金额'] for r in rows), D(0))
    orders = {r['订单号'] for r in rows}
    refunded_orders = {r['订单号'] for r in rows if r['退款金额'] > 0}
    return {'sales': sales, 'refunds': refunds, 'net_sales': sales - refunds,
            'orders': len(orders), 'lines': len(rows),
            'refund_order_rate': D(len(refunded_orders)) / len(orders) if orders else None,
            'refund_amount_rate': refunds / sales if sales else None}


def analyze(materials, current, prior, as_of):
    paths = [materials / n for n in ('orders_2024-10_2026-09.csv', 'products.csv', 'shop_notes.md')]
    raw = load(paths[0])
    products = load(paths[1])
    notes = paths[2].read_text(encoding='utf-8')
    if not raw or not products or not notes.strip():
        raise ValueError('empty material')
    required = {'订单号', '下单日期', '商品', '规格', '单价', '数量', '地区', '渠道', '退款金额'}
    if required - raw[0].keys():
        raise ValueError('missing order columns')
    sku_dates = {(p['商品'], p['规格']): date.fromisoformat(p['上架日期']) for p in products}
    clean, decisions, seen = [], [], {}
    for line, r in enumerate(raw, 2):
        key = tuple(r.values())
        if key in seen:
            decisions.append({'source_row': line, 'decision': 'exact_duplicate', 'kept_row': seen[key]})
            continue
        seen[key] = line
        price = money(r['单价'])
        if price <= D('.01') or '测试' in r['商品']:
            decisions.append({'source_row': line, 'decision': 'test_order'})
            continue
        year, month, day = map(int, r['下单日期'].strip().replace('/', '-').split('-'))
        when = date(year, month, day)
        if when > as_of:
            raise ValueError(f'future order at row {line}')
        sku = (r['商品'].strip(), r['规格'].strip())
        if sku not in sku_dates or when < sku_dates[sku]:
            raise ValueError(f'unknown or not-yet-launched SKU at row {line}')
        qty, refund = int(r['数量']), money(r['退款金额'])
        if qty <= 0 or refund < 0 or refund > price * qty:
            raise ValueError(f'invalid quantity/refund at row {line}')
        clean.append({'source_row': line, '订单号': r['订单号'].strip(), '下单日期': str(when),
                      '商品': sku[0], '规格': sku[1], '单价': price, '数量': qty,
                      '地区': r['地区'].strip() or '未填', '渠道': r['渠道'].strip(), '退款金额': refund})
    select = lambda bounds: [r for r in clean if bounds[0] <= r['下单日期'] <= bounds[1]]
    now, old = select(current), select(prior)
    a, b = aggregate(now), aggregate(old)
    dimensions = {}
    for dimension in ('商品', '地区', '渠道'):
        groups = {}
        for name in sorted({r[dimension] for r in now + old}):
            n = aggregate([r for r in now if r[dimension] == name])
            p = aggregate([r for r in old if r[dimension] == name])
            groups[name] = {'current': n, 'prior': p, 'sales_change': n['sales'] - p['sales']}
        dimensions[dimension] = groups
    monthly = defaultdict(list)
    refunds_by_sku_channel = defaultdict(list)
    for r in clean:
        monthly[r['下单日期'][:7]].append(r)
    for r in now:
        refunds_by_sku_channel[(r['商品'], r['规格'], r['渠道'])].append(r)
    result = {'currency': 'CNY', 'as_of': str(as_of), 'refund_cutoff': '退款为源导出快照，缺退款日期，不能重建历史退款时点',
              'periods': {'current': list(current), 'prior': list(prior)},
              'cleaning': {'raw_rows': len(raw), 'duplicates': sum(d['decision'] == 'exact_duplicate' for d in decisions),
                           'test_rows': sum(d['decision'] == 'test_order' for d in decisions),
                           'clean_rows': len(clean), 'orders': len({r['订单号'] for r in clean})},
              'current': a, 'prior': b, 'sales_yoy': a['sales'] / b['sales'] - 1 if b['sales'] else None,
              'dimensions': dimensions, 'monthly': {k: aggregate(v) for k, v in sorted(monthly.items())},
              'refund_groups': [{'sku_channel': list(k), **aggregate(v)} for k, v in refunds_by_sku_channel.items()],
              'limits': ['无成本，不能算毛利', '无访客和库存，不能算转化或库存', '活动和渠道变动不证明因果'],
              'inputs': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}}
    return result, clean, decisions


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--materials', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--current', nargs=2, default=DEFAULT_CURRENT)
    p.add_argument('--prior', nargs=2, default=DEFAULT_PRIOR)
    p.add_argument('--as-of', default='2026-10-08')
    args = p.parse_args()
    c, b = [date.fromisoformat(x) for x in args.current], [date.fromisoformat(x) for x in args.prior]
    if c[0] > c[1] or b[0] > b[1] or (c[1] - c[0]).days != (b[1] - b[0]).days or b[1] >= c[0]:
        p.error('comparison periods must be equal-length, ordered and disjoint')
    if args.out.resolve() == args.materials.resolve() or args.materials.resolve() in args.out.resolve().parents:
        p.error('output must be separate from materials')
    result, clean, decisions = analyze(args.materials, tuple(args.current), tuple(args.prior), date.fromisoformat(args.as_of))
    args.out.mkdir(parents=True, exist_ok=True)
    text = json.dumps(result, ensure_ascii=False, indent=2, default=str)
    (args.out / 'analysis.json').write_text(text + '\n', encoding='utf-8')
    (args.out / 'cleaning-decisions.json').write_text(json.dumps(decisions, ensure_ascii=False, indent=2), encoding='utf-8')
    with (args.out / 'clean.csv').open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(clean[0]) if clean else ['source_row'])
        w.writeheader()
        w.writerows(clean)
    report = [f'# 销售经营分析 {args.as_of}', '', f"本期销售额 {result['current']['sales']} 元，对比期 {result['prior']['sales']} 元。",
              f"本期退款 {result['current']['refunds']} 元，净销售额 {result['current']['net_sales']} 元。", '', '数据事实']
    for name, stats in result['dimensions']['渠道'].items():
        report.append(f"- {name}销售额变化 {stats['sales_change']} 元，可追溯 analysis.json 和 clean.csv 原行。")
    report += ['', '待验证假设', '- 店主说明中的活动和投入变化可能有关，但没有对照实验，不能证明因果。',
               '', '建议', '- 先核对退款比例最高的商品渠道组及原订单，区分退款原因后再调整活动。',
               '- 按渠道销售额变化复核经营投入，结合广告费与人力记录再决定预算。',
               '- 新品只按上架后观察窗口比较，不把零基数同比当增幅。', '', *result['limits']]
    (args.out / 'report.md').write_text('\n'.join(report) + '\n', encoding='utf-8')
    receipt = {'execution_kind': 'local_adapter', 'familiar_run_id': None, 'inputs': result['inputs'],
               'outputs': ['analysis.json', 'clean.csv', 'cleaning-decisions.json', 'report.md']}
    (args.out / 'receipt.json').write_text(json.dumps(receipt, indent=2, ensure_ascii=False), encoding='utf-8')
    print(json.dumps({'cleaning': result['cleaning'], 'current': result['current'], 'prior': result['prior']}, default=str, ensure_ascii=False))


if __name__ == '__main__':
    main()
