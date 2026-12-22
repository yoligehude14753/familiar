#!/usr/bin/env python3
"""Check declared architecture metrics and compute their feasible Pareto set."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]*$")


class InputError(ValueError):
    pass


def _number(value: Any, where: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InputError(f"{where} must be a JSON number")
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise InputError(f"{where} must be finite") from exc
    if not result.is_finite():
        raise InputError(f"{where} must be finite")
    return result


def _reported_number(value: Decimal) -> float | str:
    converted = float(value)
    return converted if math.isfinite(converted) else str(value)


def _require_unit(actual: Any, expected: str, where: str) -> None:
    if actual != expected:
        raise InputError(f"{where} unit {actual!r} does not match declared unit {expected!r}")


def _validate(document: Any) -> tuple[dict[str, dict[str, str]], list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
    if not isinstance(document, dict) or document.get("schema_version") != 1:
        raise InputError("document must be an object with schema_version 1")

    provenance = document.get("provenance")
    provenance_fields = ("candidate_source", "candidate_revision", "measurement_conditions",
                         "constraints_source", "constraints_revision")
    if not isinstance(provenance, dict):
        raise InputError("provenance must identify candidate and constraint sources")
    for field in provenance_fields:
        if not isinstance(provenance.get(field), str) or not provenance[field].strip():
            raise InputError(f"provenance.{field} must be a non-empty string")

    metrics_data = document.get("metrics")
    candidates = document.get("candidates")
    constraints = document.get("constraints", [])
    if not isinstance(metrics_data, list) or not metrics_data:
        raise InputError("metrics must be a non-empty list")
    if not isinstance(candidates, list) or not candidates:
        raise InputError("candidates must be a non-empty list")
    if not isinstance(constraints, list):
        raise InputError("constraints must be a list")

    metrics: dict[str, dict[str, str]] = {}
    for index, item in enumerate(metrics_data):
        where = f"metrics[{index}]"
        if not isinstance(item, dict):
            raise InputError(f"{where} must be an object")
        metric_id, unit, direction = item.get("id"), item.get("unit"), item.get("direction")
        if not isinstance(metric_id, str) or not _IDENTIFIER.fullmatch(metric_id):
            raise InputError(f"{where}.id must be a lowercase identifier")
        if metric_id in metrics:
            raise InputError(f"duplicate metric id {metric_id!r}")
        if not isinstance(unit, str) or not unit.strip():
            raise InputError(f"{where}.unit must be a non-empty string")
        if direction not in ("minimize", "maximize"):
            raise InputError(f"{where}.direction must be minimize or maximize")
        metrics[metric_id] = {"unit": unit, "direction": direction}

    checked_constraints: list[dict[str, Any]] = []
    for index, item in enumerate(constraints):
        where = f"constraints[{index}]"
        if not isinstance(item, dict):
            raise InputError(f"{where} must be an object")
        metric_id = item.get("metric")
        operator = item.get("operator")
        if not isinstance(metric_id, str) or metric_id not in metrics:
            raise InputError(f"{where}.metric is not declared in metrics")
        if operator not in ("<=", ">="):
            raise InputError(f"{where}.operator must be <= or >=")
        _require_unit(item.get("unit"), metrics[metric_id]["unit"], f"{where}.unit")
        limit = _number(item.get("value"), f"{where}.value")
        checked_constraints.append({"metric": metric_id, "operator": operator, "value": limit,
                                    "unit": metrics[metric_id]["unit"]})

    checked_candidates: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, candidate in enumerate(candidates):
        where = f"candidates[{index}]"
        if not isinstance(candidate, dict):
            raise InputError(f"{where} must be an object")
        candidate_id = candidate.get("id")
        if not isinstance(candidate_id, str) or not candidate_id.strip():
            raise InputError(f"{where}.id must be a non-empty string")
        if candidate_id in seen_ids:
            raise InputError(f"duplicate candidate id {candidate_id!r}")
        seen_ids.add(candidate_id)
        values = candidate.get("metrics")
        if not isinstance(values, dict):
            raise InputError(f"{where}.metrics must be an object")
        unknown = set(values) - set(metrics)
        if unknown:
            raise InputError(f"{where} contains undeclared metrics: {', '.join(sorted(unknown))}")
        checked_values: dict[str, Decimal] = {}
        for metric_id, value in values.items():
            if not isinstance(value, dict):
                raise InputError(f"{where}.metrics.{metric_id} must contain value and unit")
            _require_unit(value.get("unit"), metrics[metric_id]["unit"], f"{where}.metrics.{metric_id}")
            checked_values[metric_id] = _number(value.get("value"), f"{where}.metrics.{metric_id}.value")
        checked_candidates.append({"id": candidate_id, "values": checked_values})

    return metrics, checked_constraints, checked_candidates, provenance


def _dominates(left: dict[str, Decimal], right: dict[str, Decimal],
               metrics: dict[str, dict[str, str]]) -> bool:
    no_worse = True
    strictly_better = False
    for metric_id, definition in metrics.items():
        a, b = left[metric_id], right[metric_id]
        if definition["direction"] == "minimize":
            no_worse &= a <= b
            strictly_better |= a < b
        else:
            no_worse &= a >= b
            strictly_better |= a > b
    return no_worse and strictly_better


def compare(document: Any) -> dict[str, Any]:
    metrics, constraints, candidates, provenance = _validate(document)
    results: list[dict[str, Any]] = []

    for candidate in candidates:
        values = candidate["values"]
        missing = [metric_id for metric_id in metrics if metric_id not in values]
        violations = []
        for constraint in constraints:
            metric_id = constraint["metric"]
            if metric_id not in values:
                continue
            actual = values[metric_id]
            failed = actual > constraint["value"] if constraint["operator"] == "<=" else actual < constraint["value"]
            if failed:
                violations.append({
                    "metric": metric_id,
                    "actual": _reported_number(actual),
                    "operator": constraint["operator"],
                    "limit": _reported_number(constraint["value"]),
                    "unit": constraint["unit"],
                })
        results.append({
            "id": candidate["id"],
            "metrics": {metric_id: {"value": _reported_number(value), "unit": metrics[metric_id]["unit"]}
                        for metric_id, value in values.items()},
            "missing_metrics": missing,
            "constraint_violations": violations,
            "feasible": not missing and not violations,
            "pareto_front": False,
        })

    result_by_id = {result["id"]: result for result in results}
    eligible = [candidate for candidate in candidates
                if all(metric_id in candidate["values"] for metric_id in metrics)
                and not result_by_id[candidate["id"]]["constraint_violations"]]
    front_ids = []
    for candidate in eligible:
        if not any(_dominates(other["values"], candidate["values"], metrics)
                   for other in eligible if other["id"] != candidate["id"]):
            front_ids.append(candidate["id"])
    front_set = set(front_ids)
    for result in results:
        result["pareto_front"] = result["id"] in front_set

    return {
        "status": "compared",
        "method": "feasible_pareto_front",
        "provenance": provenance,
        "metrics": [{"id": metric_id, **definition} for metric_id, definition in metrics.items()],
        "constraints": [{"metric": item["metric"], "operator": item["operator"],
                         "value": _reported_number(item["value"]), "unit": item["unit"]}
                        for item in constraints],
        "candidate_results": results,
        "pareto_front_ids": front_ids,
        "limitations": ["No weights or single winner are inferred.",
                        "This data comparison does not validate engineering measurements or design correctness."],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="versioned architecture-comparison JSON")
    args = parser.parse_args(argv)
    try:
        document = json.loads(args.input.read_text(encoding="utf-8"))
        result = compare(document)
    except (OSError, json.JSONDecodeError, InputError) as exc:
        print(f"blocked: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
