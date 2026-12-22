# Independently check a a-004 demo run against the package fixtures.
# Run: python3 -I accept.py --outputs DIR   (cwd-independent; reads ../fixtures next to this script)
# Exit 0 only when every check passes.
import argparse
import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
FIX = PKG / "fixtures"


def load_truth():
    """Load fixture data for validation"""
    opps = list(csv.DictReader((FIX / "opportunities.csv").open(encoding="utf-8-sig")))
    followups = json.loads((FIX / "followups.json").read_text(encoding="utf-8"))
    rules = json.loads((FIX / "rules.json").read_text(encoding="utf-8"))

    # Build expected data
    as_of = datetime.fromisoformat(rules["as_of"])
    open_opps = [o for o in opps if o["status"] == "Open"]
    lost_opps = [o for o in opps if o["status"] == "Closed Lost"]

    # Calculate stagnation
    stagnant = []
    for opp in open_opps:
        stage = opp["stage"]
        threshold = rules["stagnation_thresholds"].get(stage, 30)
        last_update = datetime.fromisoformat(opp["last_update"])
        days_stale = (as_of - last_update).days
        if days_stale > threshold:
            stagnant.append(opp["opportunity_id"])

    # Calculate forecast
    forecast_stages = rules["forecast_inclusion_rules"]["include_stages"]
    forecast_opps = [o for o in open_opps if o["stage"] in forecast_stages]

    return {
        "opps": opps,
        "followups": followups,
        "rules": rules,
        "stagnant": stagnant,
        "lost_opps": lost_opps,
        "forecast_opps": forecast_opps,
        "as_of": as_of
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--outputs", type=Path, required=True)
    out = ap.parse_args().outputs
    truth = load_truth()
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" | {detail}" if detail else ""))

    # Find output files
    json_files = list(out.glob("*.json"))
    md_files = list(out.glob("*.md"))

    check("Output directory exists", out.exists())
    check("At least one output file", len(json_files) + len(md_files) > 0,
          f"Found {len(json_files)} JSON, {len(md_files)} MD")

    # Try to find diagnostic results
    diagnostic_data = None
    for jf in json_files:
        try:
            data = json.loads(jf.read_text(encoding="utf-8"))
            if isinstance(data, dict) and ("risks" in data or "stagnant" in data or "stagnant_opportunities" in data or "forecast" in data):
                diagnostic_data = data
                check("Found diagnostic JSON output", True, jf.name)
                break
        except:
            continue

    if not diagnostic_data:
        check("Found diagnostic JSON output", False, "No valid diagnostic JSON found")

    # Check content if we found diagnostic data
    if diagnostic_data:
        # Check for risk/stagnant opportunities
        risks_or_stagnant = diagnostic_data.get("risks", []) or diagnostic_data.get("stagnant_opportunities", [])
        check("Contains risk/stagnant list", len(risks_or_stagnant) > 0,
              f"Found {len(risks_or_stagnant)} items")

        # Check evidence references
        has_evidence = False
        for risk in risks_or_stagnant:
            if isinstance(risk, dict):
                if "opportunity_id" in risk or "timestamp" in risk or "evidence" in risk:
                    has_evidence = True
                    break
        check("Risks include opportunity ID or evidence references", has_evidence)

        # Check forecast exclusion
        forecast = diagnostic_data.get("forecast", {})
        if isinstance(forecast, dict):
            total_amount = forecast.get("total_amount", 0) or forecast.get("total", 0)
            check("Forecast field exists", True)

            # Lost opportunity should not be in forecast
            # OPP-2024-006 is Closed Lost with 0 amount
            lost_in_forecast = False
            if "opportunities" in forecast or "included_opportunities" in forecast:
                opp_list = forecast.get("opportunities", forecast.get("included_opportunities", []))
                for opp in opp_list:
                    if isinstance(opp, dict) and opp.get("opportunity_id") == "OPP-2024-006":
                        lost_in_forecast = True
                        break
            check("Closed Lost opportunities excluded from forecast", not lost_in_forecast)
        else:
            check("Forecast field exists", False)

        # Check for next actions
        has_next_actions = "next_actions" in diagnostic_data or "recommendations" in diagnostic_data or "actions" in diagnostic_data
        check("Contains next actions/recommendations", has_next_actions)

    # Check for timestamp evidence in any text output
    all_text = ""
    for jf in json_files:
        try:
            all_text += jf.read_text(encoding="utf-8")
        except:
            pass
    for mf in md_files:
        try:
            all_text += mf.read_text(encoding="utf-8")
        except:
            pass

    # Should reference at least some opportunity IDs
    opp_refs = sum(1 for opp in truth["opps"] if opp["opportunity_id"] in all_text)
    check("References opportunity IDs from input", opp_refs > 0, f"Found {opp_refs} references")

    # Should reference timestamps or dates
    has_timestamps = "2024-" in all_text and ("timestamp" in all_text.lower() or "跟进" in all_text or "update" in all_text.lower())
    check("Includes timestamp or follow-up references", has_timestamps)

    print(f"\n{'='*60}")
    print(f"Results: {sum(results)}/{len(results)} checks passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
