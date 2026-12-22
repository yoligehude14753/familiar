# Build a cited company research worksheet from user-authorized CSV, without fetching.
# Run: python3 -I build_report.py --input FILE --as-of YYYY-MM-DD --out EMPTY_DIR
# Requires Python standard library and a material whose use is authorized by its owner.
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from collections import defaultdict
from datetime import date
from pathlib import Path

REQUIRED = ("ticker", "period", "kind", "metric", "value", "unit", "filing_date", "disclosed_at", "source_url")
KINDS = {"actual", "estimate", "assumption"}


def load_rows(path: Path, as_of: date):
    rows = []
    with path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        missing = set(REQUIRED) - set(reader.fieldnames or ())
        if missing:
            raise ValueError("missing columns: " + ", ".join(sorted(missing)))
        for number, row in enumerate(reader, 2):
            try:
                kind = row["kind"].strip().lower()
                filing = date.fromisoformat(row["filing_date"].strip())
                disclosed = date.fromisoformat(row["disclosed_at"].strip())
                value = float(row["value"])
                if not math.isfinite(value):
                    raise ValueError("value must be finite")
                if kind not in KINDS or not row["ticker"].strip() or not row["metric"].strip():
                    raise ValueError("ticker, metric and kind are required")
                if not row["period"].strip() or not row["unit"].strip() or not row["source_url"].strip():
                    raise ValueError("period, unit and source_url are required")
                if filing > as_of or disclosed > as_of:
                    raise ValueError("filing/disclosure is after the research as-of date")
                rows.append({**{k: row[k].strip() for k in REQUIRED if k != "value"}, "value": value})
            except (ValueError, TypeError) as exc:
                raise ValueError(f"CSV row {number}: {exc}") from exc
    if not rows:
        raise ValueError("input contains no financial facts")
    tickers = {r["ticker"] for r in rows}
    if len(tickers) != 1:
        raise ValueError("one company per report; got multiple tickers")
    units = defaultdict(set)
    for row in rows:
        units[row["metric"]].add(row["unit"])
    inconsistent = [metric for metric, values in units.items() if len(values) > 1]
    if inconsistent:
        raise ValueError("inconsistent units by metric: " + ", ".join(sorted(inconsistent)))
    return sorted(rows, key=lambda r: (r["kind"], r["period"], r["metric"], r["disclosed_at"]))


def make_report(rows, as_of):
    grouped = defaultdict(dict)
    for r in rows:
        key = (r["kind"], r["period"])
        if r["metric"] in grouped[key]:
            raise ValueError(f"duplicate metric {r['metric']} for {r['kind']} {r['period']}")
        grouped[key][r["metric"]] = r
    ratios = []
    for (kind, period), values in grouped.items():
        revenue, profit = values.get("revenue"), values.get("net_income")
        if revenue and profit:
            if revenue["unit"] != profit["unit"] or revenue["value"] == 0:
                raise ValueError(f"cannot calculate net margin for {period}: unit mismatch or zero revenue")
            ratios.append({"kind": kind, "period": period, "metric": "net_margin",
                           "value": profit["value"] / revenue["value"], "unit": "ratio",
                           "formula": "net_income / revenue",
                           "sources": [revenue["source_url"], profit["source_url"]],
                           "disclosed_at": max(revenue["disclosed_at"], profit["disclosed_at"])})
    ticker = rows[0]["ticker"]
    lines = [f"# Research worksheet: {ticker}", "", f"As of: {as_of.isoformat()}",
             "", "This is a cited input worksheet, not investment advice. No live data was fetched.",
             "", "## Derived metrics", "", "kind | period | metric | value | formula | disclosed | sources",
             "--- | --- | --- | ---: | --- | --- | ---"]
    for r in ratios:
        lines.append(f"{r['kind']} | {r['period']} | net_margin | {r['value']:.8g} | {r['formula']} | {r['disclosed_at']} | " + ", ".join(r["sources"]))
    lines.extend(["", "## Source facts", "", "kind | period | metric | value | unit | filing date | disclosed date | source", "--- | --- | --- | ---: | --- | --- | --- | ---"])
    for r in rows:
        lines.append(f"{r['kind']} | {r['period']} | {r['metric']} | {r['value']:.12g} | {r['unit']} | {r['filing_date']} | {r['disclosed_at']} | {r['source_url']}")
    return "\n".join(lines) + "\n", ratios


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", type=Path)
    p.add_argument("--as-of")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    try:
        if not a.input or not a.as_of:
            raise ValueError("authorized financial CSV and --as-of are required; no public sample is cleared")
        as_of = date.fromisoformat(a.as_of)
        rows = load_rows(a.input, as_of)
        report, ratios = make_report(rows, as_of)
        (a.out / "research.md").write_text(report, encoding="utf-8")
        receipt = {"status": "local_input_checked", "run_id": None, "ticker": rows[0]["ticker"],
                   "as_of": a.as_of, "input_sha256": hashlib.sha256(a.input.read_bytes()).hexdigest(),
                   "fact_count": len(rows), "derived_metrics": ratios, "network_fetch": False,
                   "investment_recommendation": False}
        code = 0
    except (ValueError, OSError, TypeError, KeyError) as exc:
        receipt, code = {"status": "blocked", "run_id": None, "blockers": [str(exc)],
                         "network_fetch": False, "investment_recommendation": False}, 2
    (a.out / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
