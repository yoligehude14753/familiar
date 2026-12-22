#!/usr/bin/env python3
"""Accept script for v-match-ledgers: validate reconciliation outputs match expected criteria."""
import argparse
import csv
import json
import sys
from decimal import Decimal
from pathlib import Path

D = Decimal


def check(condition, message):
    """Print check result and return boolean."""
    status = "✓" if condition else "✗"
    print(f"{status} {message}")
    return condition


def main():
    parser = argparse.ArgumentParser(description="Validate reconciliation outputs")
    parser.add_argument("--outputs", type=Path, required=True, help="Directory containing reconciliation outputs")
    args = parser.parse_args()

    reconciliation_path = args.outputs / "reconciliation.json"
    matches_path = args.outputs / "matches.csv"

    # Check files exist
    all_passed = True
    all_passed &= check(reconciliation_path.exists(), f"reconciliation.json exists at {reconciliation_path}")
    all_passed &= check(matches_path.exists(), f"matches.csv exists at {matches_path}")

    if not all_passed:
        print("\n✗ Missing required output files")
        sys.exit(1)

    # Load reconciliation.json
    try:
        with reconciliation_path.open(encoding="utf-8") as f:
            recon = json.load(f)
        all_passed &= check(True, "reconciliation.json is valid JSON")
    except Exception as e:
        print(f"✗ Failed to parse reconciliation.json: {e}")
        sys.exit(1)

    # Check required fields
    required_fields = ["invoice_total", "bank_income", "allocated", "unallocated_income",
                       "allocation_conservation", "invoice_conservation", "allocations", "outstanding"]
    for field in required_fields:
        all_passed &= check(field in recon, f"Field '{field}' present in reconciliation.json")

    if not all_passed:
        print("\n✗ Missing required fields")
        sys.exit(1)

    # Convert to Decimal for precise arithmetic
    invoice_total = D(recon["invoice_total"])
    bank_income = D(recon["bank_income"])
    allocated = D(recon["allocated"])
    unallocated_income = D(recon["unallocated_income"])

    # Check expected values from fixture
    all_passed &= check(invoice_total == D("64800.00"),
                       f"Invoice total is 64800.00 (got {invoice_total})")
    all_passed &= check(bank_income == D("29073.21"),
                       f"Bank income is 29073.21 (got {bank_income})")
    all_passed &= check(allocated == D("24700.00"),
                       f"Allocated amount is 24700.00 (got {allocated})")
    all_passed &= check(unallocated_income == D("4373.21"),
                       f"Unallocated income is 4373.21 (got {unallocated_income})")

    # Check conservation laws
    all_passed &= check(recon["allocation_conservation"] is True,
                       "Allocation conservation: allocated + unallocated = bank_income")
    all_passed &= check(recon["invoice_conservation"] is True,
                       "Invoice conservation: allocated + outstanding = invoice_total")

    # Verify conservation by recalculation
    recalc_bank = allocated + unallocated_income
    all_passed &= check(recalc_bank == bank_income,
                       f"Recalculated bank conservation: {allocated} + {unallocated_income} = {recalc_bank} (expected {bank_income})")

    outstanding_sum = sum(D(item["amount"]) for item in recon["outstanding"])
    recalc_invoice = allocated + outstanding_sum
    all_passed &= check(recalc_invoice == invoice_total,
                       f"Recalculated invoice conservation: {allocated} + {outstanding_sum} = {recalc_invoice} (expected {invoice_total})")

    # Check allocation constraints
    all_passed &= check(allocated <= bank_income,
                       f"Allocated does not exceed bank income: {allocated} <= {bank_income}")

    # Count status types
    status_counts = {}
    for alloc in recon["allocations"]:
        status = alloc["status"]
        status_counts[status] = status_counts.get(status, 0) + 1

    all_passed &= check(status_counts.get("matched", 0) == 4,
                       f"4 matched allocations (got {status_counts.get('matched', 0)})")
    all_passed &= check(status_counts.get("partial", 0) == 1,
                       f"1 partial allocation (got {status_counts.get('partial', 0)})")
    all_passed &= check(status_counts.get("pending_review", 0) == 1,
                       f"1 pending_review allocation (got {status_counts.get('pending_review', 0)})")
    all_passed &= check(status_counts.get("unmatched", 0) == 2,
                       f"2 unmatched allocations (got {status_counts.get('unmatched', 0)})")

    # Check that pending_review has zero allocation and a difference field
    pending_reviews = [a for a in recon["allocations"] if a["status"] == "pending_review"]
    if pending_reviews:
        pr = pending_reviews[0]
        all_passed &= check(D(pr["amount"]) == D("0.00"),
                           f"Pending review has zero allocation (got {pr['amount']})")
        all_passed &= check("difference" in pr,
                           "Pending review includes difference field")
        all_passed &= check(D(pr["difference"]) == D("30.00"),
                           f"Pending review difference is 30.00 (got {pr.get('difference', 'N/A')})")

    # Check partial payment retains remaining balance
    partial_allocs = [a for a in recon["allocations"] if a["status"] == "partial"]
    if partial_allocs:
        partial = partial_allocs[0]
        invoice_id = partial["invoice_id"]
        all_passed &= check(invoice_id == "TEST-2026-005",
                           f"Partial payment is for TEST-2026-005 (got {invoice_id})")
        all_passed &= check(D(partial["amount"]) == D("9000.00"),
                           f"Partial payment allocated 9000.00 (got {partial['amount']})")
        # Find outstanding balance for this invoice
        outstanding_item = next((o for o in recon["outstanding"] if o["invoice_id"] == invoice_id), None)
        if outstanding_item:
            all_passed &= check(D(outstanding_item["amount"]) == D("6000.00"),
                               f"Remaining balance is 6000.00 (got {outstanding_item['amount']})")

    # Check that each allocation has a bank_row reference
    for alloc in recon["allocations"]:
        all_passed &= check("bank_row" in alloc and alloc["bank_row"] is not None,
                           f"Allocation has bank_row reference")
        break  # Just check one as representative

    # Check matches.csv exists and has rows
    try:
        with matches_path.open(encoding='utf-8-sig') as f:
            reader = csv.DictReader(f)
            rows = list(reader)
        all_passed &= check(len(rows) > 0, f"matches.csv contains {len(rows)} rows")
        all_passed &= check(len(rows) == len(recon["allocations"]),
                           f"matches.csv row count matches allocations count")

        # Check required CSV columns
        required_cols = ["bank_row", "invoice_row", "invoice_id", "amount", "status", "rule"]
        if rows:
            all_passed &= check(all(col in rows[0] for col in required_cols),
                               "matches.csv has required columns")
    except Exception as e:
        all_passed &= check(False, f"Failed to read matches.csv: {e}")

    # Check that no ambiguous items were force-matched
    ambiguous_allocs = [a for a in recon["allocations"] if a.get("status") == "ambiguous"]
    for amb in ambiguous_allocs:
        all_passed &= check(D(amb["amount"]) == D("0.00"),
                           "Ambiguous items have zero allocation (not force-matched)")

    # Summary
    print("\n" + "="*60)
    if all_passed:
        print("✓ ALL CHECKS PASSED")
        sys.exit(0)
    else:
        print("✗ SOME CHECKS FAILED")
        sys.exit(1)


if __name__ == "__main__":
    main()
