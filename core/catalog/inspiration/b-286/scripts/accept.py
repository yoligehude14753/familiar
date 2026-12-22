#!/usr/bin/env python3
"""
Acceptance test for b-286 sales analysis outputs.
Usage: python3 accept.py --outputs <dir>
"""
import argparse
import csv
import json
import sys
from decimal import Decimal
from pathlib import Path

D = Decimal

def load_json(path):
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)

def load_csv(path):
    with open(path, 'r', encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))

def money(text):
    value = D((text or '').strip().replace('¥', '').replace(',', '') or '0')
    return value

def check_all(outputs_dir):
    """Run all acceptance checks. Returns True if all pass."""
    outputs = Path(outputs_dir)
    passed = 0
    failed = 0

    # Check 1: Required files exist
    required_files = ['analysis.json', 'clean.csv', 'cleaning-decisions.json', 'receipt.json']
    print("Check 1: Required output files exist")
    for fname in required_files:
        if (outputs / fname).exists():
            print(f"  ✓ {fname} exists")
            passed += 1
        else:
            print(f"  ✗ {fname} missing")
            failed += 1

    # Load data for further checks
    try:
        analysis = load_json(outputs / 'analysis.json')
        clean_rows = load_csv(outputs / 'clean.csv')
        decisions_list = load_json(outputs / 'cleaning-decisions.json')
        receipt = load_json(outputs / 'receipt.json')
    except Exception as e:
        print(f"  ✗ Failed to load output files: {e}")
        return False

    # Check 2: Row counts reconciliation
    print("\nCheck 2: Row counts reconciliation (3117 - 42 - 2 = 3073)")
    cleaning = analysis.get('cleaning', {})
    raw_count = cleaning.get('raw_rows', 0)
    dups = cleaning.get('duplicates', 0)
    test_rows = cleaning.get('test_rows', 0)
    clean_count = len(clean_rows)
    expected_clean = raw_count - dups - test_rows

    if raw_count == 3117:
        print(f"  ✓ Raw rows: {raw_count}")
        passed += 1
    else:
        print(f"  ✗ Raw rows: {raw_count} (expected 3117)")
        failed += 1

    if dups == 42:
        print(f"  ✓ Duplicates removed: {dups}")
        passed += 1
    else:
        print(f"  ✗ Duplicates removed: {dups} (expected 42)")
        failed += 1

    if test_rows == 2:
        print(f"  ✓ Test rows removed: {test_rows}")
        passed += 1
    else:
        print(f"  ✗ Test rows removed: {test_rows} (expected 2)")
        failed += 1

    if clean_count == 3073:
        print(f"  ✓ Clean rows: {clean_count}")
        passed += 1
    else:
        print(f"  ✗ Clean rows: {clean_count} (expected 3073)")
        failed += 1

    if clean_count == expected_clean:
        print(f"  ✓ Reconciliation: {raw_count} - {dups} - {test_rows} = {clean_count}")
        passed += 1
    else:
        print(f"  ✗ Reconciliation failed: {raw_count} - {dups} - {test_rows} = {expected_clean}, got {clean_count}")
        failed += 1

    # Check 3: Order count
    print("\nCheck 3: Order count (2672 orders)")
    orders = {row['订单号'] for row in clean_rows if row.get('订单号')}
    order_count = len(orders)
    if order_count == 2672:
        print(f"  ✓ Order count: {order_count}")
        passed += 1
    else:
        print(f"  ✗ Order count: {order_count} (expected 2672)")
        failed += 1

    # Check 4: Sales totals from analysis
    print("\nCheck 4: Sales totals")
    current_period = analysis.get('current', {})
    prior_period = analysis.get('prior', {})

    current_sales = D(str(current_period.get('sales', 0)))
    prior_sales = D(str(prior_period.get('sales', 0)))

    if current_sales == D('362236.00'):
        print(f"  ✓ Current period sales: {current_sales}")
        passed += 1
    else:
        print(f"  ✗ Current period sales: {current_sales} (expected 362236.00)")
        failed += 1

    if prior_sales == D('325684.00'):
        print(f"  ✓ Prior period sales: {prior_sales}")
        passed += 1
    else:
        print(f"  ✗ Prior period sales: {prior_sales} (expected 325684.00)")
        failed += 1

    # Check 5: Recalculate sales from clean.csv to verify conservation
    print("\nCheck 5: Sales conservation (recalculate from clean.csv)")

    # Parse dates and calculate totals
    from datetime import datetime
    current_start = datetime(2025, 10, 1).date()
    current_end = datetime(2026, 9, 30).date()
    prior_start = datetime(2024, 10, 1).date()
    prior_end = datetime(2025, 9, 30).date()

    recalc_current_sales = D(0)
    recalc_prior_sales = D(0)

    for row in clean_rows:
        date_str = row.get('下单日期', '').strip()
        if not date_str:
            continue

        # Parse date (handle both formats)
        try:
            if '/' in date_str:
                order_date = datetime.strptime(date_str, '%Y/%m/%d').date()
            else:
                order_date = datetime.strptime(date_str, '%Y-%m-%d').date()
        except:
            continue

        price = money(row.get('单价', '0'))
        qty = D(row.get('数量', '0'))
        line_sales = price * qty

        if current_start <= order_date <= current_end:
            recalc_current_sales += line_sales
        elif prior_start <= order_date <= prior_end:
            recalc_prior_sales += line_sales

    if recalc_current_sales == current_sales:
        print(f"  ✓ Current sales recalculated: {recalc_current_sales} matches analysis")
        passed += 1
    else:
        print(f"  ✗ Current sales recalculated: {recalc_current_sales}, analysis has {current_sales}")
        failed += 1

    if recalc_prior_sales == prior_sales:
        print(f"  ✓ Prior sales recalculated: {recalc_prior_sales} matches analysis")
        passed += 1
    else:
        print(f"  ✗ Prior sales recalculated: {recalc_prior_sales}, analysis has {prior_sales}")
        failed += 1

    # Check 6: Required fields in analysis.json
    print("\nCheck 6: Required analysis structure")
    required_keys = ['current', 'prior', 'dimensions', 'cleaning']
    for key in required_keys:
        if key in analysis:
            print(f"  ✓ analysis.json has '{key}'")
            passed += 1
        else:
            print(f"  ✗ analysis.json missing '{key}'")
            failed += 1

    # Check 7: Dimensions exist and have data
    print("\nCheck 7: Dimension analysis exists")
    dimensions = analysis.get('dimensions', {})
    expected_dims = ['商品', '地区', '渠道']
    for dim in expected_dims:
        if dim in dimensions and dimensions[dim]:
            print(f"  ✓ {dim} dimension has data")
            passed += 1
        else:
            print(f"  ✗ {dim} dimension missing or empty")
            failed += 1

    # Check 8: Receipt has required fields
    print("\nCheck 8: Receipt completeness")
    receipt_keys = ['execution_kind', 'inputs', 'outputs']
    for key in receipt_keys:
        if key in receipt:
            print(f"  ✓ receipt.json has '{key}'")
            passed += 1
        else:
            print(f"  ✗ receipt.json missing '{key}'")
            failed += 1

    # Summary
    print(f"\n{'='*60}")
    print(f"Acceptance Results: {passed} passed, {failed} failed")
    print(f"{'='*60}")

    return failed == 0

def main():
    parser = argparse.ArgumentParser(description='Accept b-286 outputs')
    parser.add_argument('--outputs', required=True, help='Output directory to validate')
    args = parser.parse_args()

    if check_all(args.outputs):
        print("\n✓ All acceptance checks passed")
        sys.exit(0)
    else:
        print("\n✗ Some acceptance checks failed")
        sys.exit(1)

if __name__ == '__main__':
    main()
