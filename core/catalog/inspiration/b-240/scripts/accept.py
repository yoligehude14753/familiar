#!/usr/bin/env python3
"""
Acceptance script for b-240: Personal Budget Manager
Validates outputs against fixture expectations independently.

Usage: python3 accept.py --outputs <dir>
Exit 0 if all checks pass, exit 1 otherwise.
"""

import argparse
import json
import sys
from pathlib import Path
from decimal import Decimal


def check_receipt(receipt_path: Path) -> tuple[bool, list[str]]:
    """Check receipt.json against expected values."""
    messages = []
    passed = True

    if not receipt_path.exists():
        messages.append(f"FAIL: receipt.json not found at {receipt_path}")
        return False, messages

    try:
        with open(receipt_path, 'r', encoding='utf-8') as f:
            receipt = json.load(f)
    except Exception as e:
        messages.append(f"FAIL: Could not parse receipt.json: {e}")
        return False, messages

    # Expected values from fixture
    expected = {
        'raw_rows': 65,
        'net_expense': Decimal('10447.40'),
        'pending_amount': Decimal('50.00'),
        'duplicate_expense_excluded': Decimal('256.90'),
        'refunds': Decimal('459.00'),
    }

    # Check raw rows
    actual_rows = receipt.get('raw_rows', 0)
    if actual_rows == expected['raw_rows']:
        messages.append(f"PASS: raw_rows = {actual_rows}")
    else:
        messages.append(f"FAIL: raw_rows = {actual_rows}, expected {expected['raw_rows']}")
        passed = False

    # Check net expense
    actual_net = Decimal(str(receipt.get('net_expense', 0)))
    if actual_net == expected['net_expense']:
        messages.append(f"PASS: net_expense = {actual_net}")
    else:
        messages.append(f"FAIL: net_expense = {actual_net}, expected {expected['net_expense']}")
        passed = False

    # Check pending amount
    actual_pending = Decimal(str(receipt.get('pending_amount', 0)))
    if actual_pending == expected['pending_amount']:
        messages.append(f"PASS: pending_amount = {actual_pending}")
    else:
        messages.append(f"FAIL: pending_amount = {actual_pending}, expected {expected['pending_amount']}")
        passed = False

    # Check duplicate amount
    actual_duplicate = Decimal(str(receipt.get('duplicate_expense_excluded', 0)))
    if actual_duplicate == expected['duplicate_expense_excluded']:
        messages.append(f"PASS: duplicate_expense_excluded = {actual_duplicate}")
    else:
        messages.append(f"FAIL: duplicate_expense_excluded = {actual_duplicate}, expected {expected['duplicate_expense_excluded']}")
        passed = False

    # Check refund amount
    actual_refund = Decimal(str(receipt.get('refunds', 0)))
    if actual_refund == expected['refunds']:
        messages.append(f"PASS: refunds = {actual_refund}")
    else:
        messages.append(f"FAIL: refunds = {actual_refund}, expected {expected['refunds']}")
        passed = False

    return passed, messages


def check_workbook(xlsx_path: Path) -> tuple[bool, list[str]]:
    """Check workbook exists and can be opened with openpyxl.

    Note: Must use LibreOffice-recalculated version to read formula values.
    The original Python-generated workbook has formulas but no cached values.
    """
    messages = []
    passed = True

    if not xlsx_path.exists():
        messages.append(f"FAIL: workbook not found at {xlsx_path}")
        return False, messages

    try:
        import openpyxl
        wb = openpyxl.load_workbook(xlsx_path, data_only=True)
        messages.append(f"PASS: workbook opened successfully")

        # Check that main sheet exists
        if '总览' in wb.sheetnames:
            messages.append(f"PASS: '总览' sheet exists")
        else:
            messages.append(f"FAIL: '总览' sheet not found")
            passed = False

        # Check detail sheet exists
        if '合并明细' in wb.sheetnames:
            messages.append(f"PASS: '合并明细' sheet exists")
        else:
            messages.append(f"FAIL: '合并明细' sheet not found")
            passed = False

        # Check category summary sheet exists
        if '分类汇总' in wb.sheetnames:
            messages.append(f"PASS: '分类汇总' sheet exists")
        else:
            messages.append(f"FAIL: '分类汇总' sheet not found")
            passed = False

        wb.close()

    except ImportError:
        messages.append(f"FAIL: openpyxl not available")
        passed = False
    except Exception as e:
        messages.append(f"FAIL: Error reading workbook: {e}")
        passed = False

    return passed, messages


def main():
    parser = argparse.ArgumentParser(description='Validate b-240 outputs')
    parser.add_argument('--outputs', required=True, help='Output directory to validate')
    args = parser.parse_args()

    outputs_dir = Path(args.outputs)
    if not outputs_dir.exists():
        print(f"FAIL: Output directory does not exist: {outputs_dir}")
        sys.exit(1)

    print(f"Validating outputs in: {outputs_dir}")
    print("=" * 60)

    all_passed = True

    # Check receipt.json
    receipt_path = outputs_dir / 'receipt.json'
    receipt_passed, receipt_messages = check_receipt(receipt_path)
    for msg in receipt_messages:
        print(msg)
    all_passed = all_passed and receipt_passed

    print("=" * 60)

    # Find xlsx file (should be budget-*.xlsx)
    xlsx_files = list(outputs_dir.glob('budget-*.xlsx'))
    if not xlsx_files:
        print("FAIL: No budget-*.xlsx file found")
        all_passed = False
    else:
        xlsx_path = xlsx_files[0]
        print(f"Checking workbook: {xlsx_path.name}")
        wb_passed, wb_messages = check_workbook(xlsx_path)
        for msg in wb_messages:
            print(msg)
        all_passed = all_passed and wb_passed

    print("=" * 60)

    if all_passed:
        print("✓ All acceptance checks passed")
        sys.exit(0)
    else:
        print("✗ Some acceptance checks failed")
        sys.exit(1)


if __name__ == '__main__':
    main()
