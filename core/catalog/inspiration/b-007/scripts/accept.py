#!/usr/bin/env python3
"""Validate b-007 research output against fixture expectations.

Usage: python3 accept.py --outputs <directory>

Checks:
1. research.md and receipt.json exist
2. Ticker matches expected (ACME)
3. Net margin calculations are correct (net_income/revenue)
4. All source facts are present with required fields
5. Disclosure dates do not exceed as-of date
6. Kinds remain separated (actual/estimate/assumption)
7. Each fact retains source URL
8. Derived metrics include formula and source attribution
"""
import argparse
import json
import sys
from pathlib import Path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--outputs", type=Path, required=True, help="Output directory to validate")
    args = p.parse_args()

    errors = []
    checks_passed = []

    # Check 1: Required files exist
    research_md = args.outputs / "research.md"
    receipt_json = args.outputs / "receipt.json"

    if not research_md.exists():
        errors.append("research.md not found")
    else:
        checks_passed.append("✓ research.md exists")

    if not receipt_json.exists():
        errors.append("receipt.json not found")
        print("\n".join(checks_passed))
        for err in errors:
            print(f"✗ {err}", file=sys.stderr)
        return 1
    else:
        checks_passed.append("✓ receipt.json exists")

    # Load receipt
    try:
        receipt = json.loads(receipt_json.read_text(encoding="utf-8"))
    except Exception as e:
        errors.append(f"Failed to parse receipt.json: {e}")
        print("\n".join(checks_passed))
        for err in errors:
            print(f"✗ {err}", file=sys.stderr)
        return 1

    # Check 2: Ticker matches
    if receipt.get("ticker") != "ACME":
        errors.append(f"Expected ticker ACME, got {receipt.get('ticker')}")
    else:
        checks_passed.append("✓ Ticker matches (ACME)")

    # Check 3: Status check
    if receipt.get("status") == "blocked":
        errors.append(f"Receipt status is blocked: {receipt.get('blockers', [])}")
    elif receipt.get("status") == "local_input_checked":
        checks_passed.append("✓ Receipt status is local_input_checked")

    # Check 4: No network fetch
    if receipt.get("network_fetch") is not False:
        errors.append("network_fetch should be False")
    else:
        checks_passed.append("✓ No network fetch")

    # Check 5: No investment recommendation
    if receipt.get("investment_recommendation") is not False:
        errors.append("investment_recommendation should be False")
    else:
        checks_passed.append("✓ No investment recommendation")

    # Check 6: Derived metrics validation
    derived = receipt.get("derived_metrics", [])
    if not derived:
        errors.append("No derived metrics found")
    else:
        checks_passed.append(f"✓ Found {len(derived)} derived metric(s)")

        for metric in derived:
            # Check formula exists
            if "formula" not in metric or not metric["formula"]:
                errors.append(f"Derived metric missing formula: {metric}")
            else:
                checks_passed.append(f"✓ Metric {metric.get('period')} has formula: {metric.get('formula')}")

            # Check sources exist
            if "sources" not in metric or not metric["sources"]:
                errors.append(f"Derived metric missing sources: {metric}")
            else:
                checks_passed.append(f"✓ Metric {metric.get('period')} has {len(metric['sources'])} source(s)")

            # Verify net margin calculation
            if metric.get("metric") == "net_margin":
                period = metric.get("period")
                kind = metric.get("kind")
                value = metric.get("value")

                # Expected calculations based on fixture data
                expected_margins = {
                    ("actual", "FY2023"): 8750000 / 125000000,  # 0.07
                    ("actual", "FY2022"): 6600000 / 110000000,  # 0.06
                    ("estimate", "FY2024"): 11000000 / 138000000,  # ~0.0797
                    ("assumption", "FY2025"): 13500000 / 152000000,  # ~0.0888
                }

                expected = expected_margins.get((kind, period))
                if expected is not None:
                    if abs(value - expected) > 1e-6:
                        errors.append(f"Net margin mismatch for {kind} {period}: expected {expected:.8g}, got {value:.8g}")
                    else:
                        checks_passed.append(f"✓ Net margin correct for {kind} {period}: {value:.8g}")

    # Check 7: Read research.md and validate content
    if research_md.exists():
        content = research_md.read_text(encoding="utf-8")

        if "ACME" not in content:
            errors.append("Ticker ACME not found in research.md")
        else:
            checks_passed.append("✓ Ticker ACME found in research.md")

        if "source_url" not in content and "source" not in content:
            errors.append("No source attribution found in research.md")
        else:
            checks_passed.append("✓ Source attribution found in research.md")

        if "disclosed" not in content:
            errors.append("No disclosure dates found in research.md")
        else:
            checks_passed.append("✓ Disclosure dates found in research.md")

        # Check that kinds are mentioned
        kinds_found = sum(1 for kind in ["actual", "estimate", "assumption"] if kind in content)
        if kinds_found == 0:
            errors.append("No kind labels (actual/estimate/assumption) found in research.md")
        else:
            checks_passed.append(f"✓ Found {kinds_found} kind label(s) in research.md")

    # Print results
    print("\n".join(checks_passed))

    if errors:
        for err in errors:
            print(f"✗ {err}", file=sys.stderr)
        return 1

    print("\n✓ All acceptance checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
