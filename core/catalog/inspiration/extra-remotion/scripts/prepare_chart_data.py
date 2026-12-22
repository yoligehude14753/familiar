"""Map a real CSV to the inspected Remotion data-ranking template constants.
Run: python3 -I prepare_chart_data.py CSV --name-column NAME --value-column VALUE --source CITATION --unit UNIT
     [--props-out PROPS.json --title T --subtitle S]
Needs: Python 3. Prints the ranking report; --props-out also writes Remotion input props for the
RunningRanking composition (rows keep CSV order, ranking is computed inside the composition).
"""
import argparse
import csv
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
from pathlib import Path


def prepare(path, name_column, value_column, source, unit):
    path = Path(path)
    if not source.strip() or not unit.strip():
        raise ValueError("Source citation and unit are required")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames or name_column not in reader.fieldnames or value_column not in reader.fieldnames:
            raise ValueError("Selected name and value columns must exist in CSV header")
        values = []
        names = set()
        for index, row in enumerate(reader):
            name = row[name_column].strip()
            if not name or name in names:
                raise ValueError("Names must be nonempty and unique")
            names.add(name)
            try:
                number = Decimal(row[value_column])
            except (InvalidOperation, TypeError):
                raise ValueError(f"Invalid value at CSV record {index + 1}") from None
            if not number.is_finite() or number < 0:
                raise ValueError("Bar-ranking values must be finite and nonnegative")
            if not math.isfinite(float(number)):
                raise ValueError("Bar-ranking values must fit in a finite JSON number")
            values.append((name, number, index))
    if not values or max(value for _, value, _ in values) == 0:
        raise ValueError("Supply at least one positive value")
    ranked = sorted(values, key=lambda item: (-item[1], item[2]))
    chart_data = [{"rank": rank, "name": name, "value": float(value)} for rank, (name, value, _) in enumerate(ranked, 1)]
    return {"CHART_DATA": chart_data, "CHART_CONFIG": {"dataSource": source, "unit": unit},
            "input_source": path.name, "input_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "column_mapping": {"name": name_column, "value": value_column},
            "tie_rule": "earlier CSV record first", "total": str(sum(value for _, value, _ in values)),
            "status": "data_prepared_only", "rendered": False, "familiar_run_id": None,
            "rights_status": "not_verified_by_adapter",
            "rows": [{"name": name, "value": float(value), "order": index} for name, value, index in values],
            "leader": ranked[0][0], "summary": f"{ranked[0][0]}最拼：{ranked[0][1]:.1f} {unit}，全年合计 {sum(v for _, v, _ in values):.1f} {unit}"}


def props(report, title, subtitle, source, timing=None):
    """Build Remotion input props; timing defaults give 15 s at 30 fps for 12 rows."""
    return {"title": title, "subtitle": subtitle, "unit": report["CHART_CONFIG"]["unit"], "source": source,
            "rows": report["rows"], "timing": timing or {"fps": 30, "titleFrames": 60, "stepFrames": 25, "holdFrames": 90}}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("csv")
    cli.add_argument("--name-column", required=True)
    cli.add_argument("--value-column", required=True)
    cli.add_argument("--source", required=True)
    cli.add_argument("--unit", required=True)
    cli.add_argument("--props-out")
    cli.add_argument("--title", default="")
    cli.add_argument("--subtitle", default="")
    args = cli.parse_args()
    try:
        result = prepare(args.csv, args.name_column, args.value_column, args.source, args.unit)
        if args.props_out:
            if not args.title.strip():
                raise ValueError("--title is required with --props-out")
            Path(args.props_out).write_text(json.dumps(props(result, args.title, args.subtitle, args.source),
                                                       ensure_ascii=False, indent=2), encoding="utf-8")
            result["props_out"] = Path(args.props_out).name
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"status": "input_rejected", "error": str(exc), "rendered": False}, ensure_ascii=False))
        raise SystemExit(2)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
