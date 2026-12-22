# Match invoices and ledger income conservatively without side effects.
# Run: python3 -I reconcile.py --materials DIR --out DIR [--date-days N] [--amount-tolerance DECIMAL]
# Needs: Python standard library and authorized CSV inputs. No messages or payments are sent.
import argparse
import csv
import itertools
import json
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

D = Decimal


def rows(path):
    with path.open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def load(materials):
    invoices, bank = rows(materials / 'invoices.csv'), rows(materials / 'bank-2026.csv')
    for r in invoices:
        r['金额'] = D(r['金额'])
    for r in bank:
        r['收入'], r['支出'] = D((r['收入'] or '').strip() or '0'), D((r['支出'] or '').strip() or '0')
    return invoices, bank


def reconcile(invoices, bank, date_days=7, amount_tolerance=D('0'), review_ratio=D('0.05')):
    if date_days < 0 or amount_tolerance < 0 or review_ratio < 0:
        raise ValueError('tolerances must be nonnegative')
    ids = [i['账单号'] for i in invoices]
    if len(set(ids)) != len(ids):
        raise ValueError('duplicate invoice IDs')
    outstanding = {i['账单号']: i['金额'] for i in invoices}
    allocations, consumed, source_index = [], set(), {i['账单号']: n for n, i in enumerate(invoices, 2)}
    bank_index = {id(r): n for n, r in enumerate(bank, 2)}
    income = [(n, r) for n, r in enumerate(bank, 2) if r['收入'] > 0]
    for rowno, tx in income:
        memo = tx.get('附言', '')
        found = list(dict.fromkeys(x for x in re.findall(r'(?<![A-Z0-9])([A-Z][A-Z0-9]*-\d{4}-\d{3})(?![A-Z0-9])', memo) if x in outstanding))
        valid_ids = [i for i in found if outstanding[i] > 0]
        if valid_ids:
            remaining = sum((outstanding[i] for i in valid_ids), D(0))
            if tx['收入'] <= remaining and len(valid_ids) == 1:
                target = valid_ids[0]
                amount = min(tx['收入'], outstanding[target])
                allocations.append({'bank_row': rowno, 'invoice_row': source_index[target], 'invoice_id': target,
                                    'amount': amount, 'status': 'matched' if amount == outstanding[target] else 'partial',
                                    'rule': 'unique invoice id in memo'})
                outstanding[target] -= amount
                consumed.add(rowno)
            elif tx['收入'] == remaining and len(valid_ids) > 1:
                for target in valid_ids:
                    amount = outstanding[target]
                    allocations.append({'bank_row': rowno, 'invoice_row': source_index[target], 'invoice_id': target,
                                        'amount': amount, 'status': 'matched', 'rule': 'memo IDs and exact aggregate amount'})
                    outstanding[target] = D(0)
                consumed.add(rowno)
            else:
                allocations.append({'bank_row': rowno, 'invoice_row': None, 'invoice_id': None,
                                    'amount': D(0), 'status': 'ambiguous', 'rule': 'memo IDs do not uniquely explain amount'})
                consumed.add(rowno)
    for rowno, tx in income:
        if rowno in consumed:
            continue
        payer = tx.get('对方户名', '').strip()
        txn_date = date.fromisoformat(tx['交易日期'])
        candidates = []
        for invno, inv in enumerate(invoices, 2):
            if outstanding[inv['账单号']] <= 0 or inv.get('客户', '').strip() != payer:
                continue
            invdate = date.fromisoformat(inv['约定付款日'])
            if abs((txn_date - invdate).days) > date_days:
                continue
            if abs(outstanding[inv['账单号']] - tx['收入']) <= amount_tolerance:
                candidates.append(inv)
        if len(candidates) == 1:
            inv = candidates[0]
            amount = min(tx['收入'], outstanding[inv['账单号']])
            allocations.append({'bank_row': rowno, 'invoice_row': source_index[inv['账单号']],
                                'invoice_id': inv['账单号'], 'amount': amount, 'status': 'matched',
                                'rule': 'unique payer, due date and amount'})
            outstanding[inv['账单号']] -= amount
            consumed.add(rowno)
        elif candidates:
            allocations.append({'bank_row': rowno, 'invoice_row': None, 'invoice_id': None,
                                'amount': D(0), 'status': 'ambiguous', 'rule': 'multiple equal candidates'})
            consumed.add(rowno)
    for rowno, tx in income:
        if rowno in consumed:
            continue
        payer = tx.get('对方户名', '').strip()
        txn_date = date.fromisoformat(tx['交易日期'])
        near = []
        for inv in invoices:
            balance = outstanding[inv['账单号']]
            if balance <= 0 or inv.get('客户', '').strip() != payer:
                continue
            due = date.fromisoformat(inv['约定付款日'])
            difference = abs(balance - tx['收入'])
            if abs((txn_date - due).days) <= date_days and difference <= balance * review_ratio:
                near.append((inv, difference))
        if len(near) == 1:
            inv, difference = near[0]
            allocations.append({'bank_row': rowno, 'invoice_row': source_index[inv['账单号']],
                                'invoice_id': inv['账单号'], 'amount': D(0), 'difference': difference,
                                'status': 'pending_review', 'rule': 'unique payer and due date, amount within review ratio'})
            consumed.add(rowno)
        elif near:
            allocations.append({'bank_row': rowno, 'invoice_row': None, 'invoice_id': None,
                                'amount': D(0), 'status': 'ambiguous', 'rule': 'multiple near-amount candidates'})
            consumed.add(rowno)
    for rowno, tx in income:
        if rowno not in consumed:
            allocations.append({'bank_row': rowno, 'invoice_row': None, 'invoice_id': None,
                                'amount': D(0), 'status': 'unmatched', 'rule': 'no unique evidence'})
    allocations.sort(key=lambda x: (x['bank_row'], x['invoice_id'] or ''))
    bank_income = sum((t['收入'] for _, t in income), D(0))
    allocated = sum((a['amount'] for a in allocations), D(0))
    if allocated > bank_income:
        raise AssertionError('allocations exceed bank income')
    return {'allocations': allocations,
            'outstanding': [{'invoice_row': source_index[i['账单号']], 'invoice_id': i['账单号'], 'amount': outstanding[i['账单号']]} for i in invoices],
            'unallocated_income': bank_income - allocated, 'bank_income': bank_income,
            'invoice_total': sum((i['金额'] for i in invoices), D(0)), 'allocated': allocated}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--materials', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--date-days', type=int, default=7)
    ap.add_argument('--amount-tolerance', type=D, default=D('0'))
    ap.add_argument('--review-ratio', type=D, default=D('0.05'))
    args = ap.parse_args()
    if args.materials.resolve() in args.out.resolve().parents or args.out.resolve() == args.materials.resolve():
        ap.error('output must be separate from input materials')
    invoices, bank = load(args.materials)
    result = reconcile(invoices, bank, args.date_days, args.amount_tolerance, args.review_ratio)
    result['allocation_conservation'] = result['allocated'] + result['unallocated_income'] == result['bank_income']
    result['invoice_conservation'] = result['allocated'] + sum((x['amount'] for x in result['outstanding']), D(0)) == result['invoice_total']
    def normalize(x):
        if isinstance(x, Decimal): return str(x.quantize(D('.01')))
        raise TypeError
    args.out.mkdir(parents=True, exist_ok=True)
    text = json.dumps(result, ensure_ascii=False, indent=2, default=normalize) + '\n'
    (args.out / 'reconciliation.json').write_text(text, encoding='utf-8')
    with (args.out / 'matches.csv').open('w', encoding='utf-8-sig', newline='') as f:
        fields = ['bank_row', 'invoice_row', 'invoice_id', 'amount', 'difference', 'status', 'rule']
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows([{**a, 'amount': normalize(a['amount'])} for a in result['allocations']])
    print(json.dumps({'invoice_total': normalize(result['invoice_total']), 'bank_income': normalize(result['bank_income']),
                      'allocated': normalize(result['allocated']), 'unallocated_income': normalize(result['unallocated_income']),
                      'allocation_conservation': result['allocation_conservation'], 'invoice_conservation': result['invoice_conservation'],
                      'statuses': {s: sum(a['status'] == s for a in result['allocations']) for s in sorted({a['status'] for a in result['allocations']})}}, ensure_ascii=False))


if __name__ == '__main__':
    main()
