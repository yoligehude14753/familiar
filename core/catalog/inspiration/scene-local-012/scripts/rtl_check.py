#!/usr/bin/env python3
"""Validate an RTL fixture and compare cycle-level DUT output records."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any


FIXTURE_SCHEMA = "rtl-fixture.v1"
OBSERVATION_SCHEMA = "rtl-observation.v1"
RESULT_SCHEMA = "rtl-verification-result.v1"
PERMISSION_STATES = {"public_approved", "private_authorized", "unknown"}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_object(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise ValueError("input must be a regular, non-symlink file")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("JSON root must be an object")
    return value


def _is_scalar(value: Any) -> bool:
    return isinstance(value, (str, int, bool)) and not isinstance(value, float)


def validate_fixture(fixture: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    if fixture.get("schema") != FIXTURE_SCHEMA:
        issues.append("schema must be rtl-fixture.v1")
    for key in ("fixture_id", "revision"):
        if not isinstance(fixture.get(key), str) or not fixture[key].strip():
            issues.append(f"{key} must be a non-empty string")
    permission = fixture.get("permission_status")
    if not isinstance(permission, str) or permission not in PERMISSION_STATES:
        issues.append("permission_status must be public_approved, private_authorized, or unknown")

    provenance = fixture.get("provenance")
    if not isinstance(provenance, dict):
        issues.append("provenance must be an object")
    else:
        if not isinstance(provenance.get("expected_basis"), str) or not provenance["expected_basis"].strip():
            issues.append("provenance.expected_basis must identify the independent expected-value basis")
        if provenance.get("independent_of_dut") is not True:
            issues.append("provenance.independent_of_dut must be true")

    inputs = fixture.get("inputs")
    outputs = fixture.get("outputs")
    for label, names in (("inputs", inputs), ("outputs", outputs)):
        if not isinstance(names, list) or not names or any(not isinstance(name, str) or not name.strip() for name in names):
            issues.append(f"{label} must be a non-empty list of signal names")
        elif len(names) != len(set(names)):
            issues.append(f"{label} contains duplicate signal names")

    reset = fixture.get("reset")
    if not isinstance(reset, dict):
        issues.append("reset must be an object")
        reset = {}
    reset_signal = reset.get("signal")
    active_value = reset.get("active_value")
    reset_cycles = reset.get("cycles")
    if not isinstance(reset_signal, str) or not isinstance(inputs, list) or reset_signal not in inputs:
        issues.append("reset.signal must name a declared input")
    if not _is_scalar(active_value):
        issues.append("reset.active_value must be a scalar")
    if not isinstance(reset_cycles, int) or isinstance(reset_cycles, bool) or reset_cycles < 1:
        issues.append("reset.cycles must be a positive integer")

    cycles = fixture.get("cycles")
    if not isinstance(cycles, list) or not cycles:
        issues.append("cycles must be a non-empty list")
        return issues
    if isinstance(reset_cycles, int) and not isinstance(reset_cycles, bool) and len(cycles) <= reset_cycles:
        issues.append("cycles must include at least one functional cycle after reset")

    seen: set[int] = set()
    for index, row in enumerate(cycles):
        if not isinstance(row, dict):
            issues.append(f"cycle entry {index} must be an object")
            continue
        cycle = row.get("cycle")
        if not isinstance(cycle, int) or isinstance(cycle, bool) or cycle != index:
            issues.append(f"cycle entry {index} must have contiguous cycle number {index}")
        if isinstance(cycle, int) and not isinstance(cycle, bool):
            seen.add(cycle)
        stimulus = row.get("inputs")
        expected = row.get("expected")
        if not isinstance(stimulus, dict):
            issues.append(f"cycle {index} inputs must be an object")
        else:
            if isinstance(inputs, list) and set(stimulus) != set(inputs):
                issues.append(f"cycle {index} inputs must match the declared input signals")
            if any(not _is_scalar(value) for value in stimulus.values()):
                issues.append(f"cycle {index} inputs must contain only scalar values")
            if (isinstance(reset_cycles, int) and not isinstance(reset_cycles, bool)
                    and isinstance(reset_signal, str) and _is_scalar(active_value)):
                active = stimulus.get(reset_signal) == active_value
                if index < reset_cycles and not active:
                    issues.append(f"cycle {index} must assert reset")
                if index >= reset_cycles and active:
                    issues.append(f"cycle {index} must deassert reset")
        if not isinstance(expected, dict):
            issues.append(f"cycle {index} expected outputs must be an object")
        else:
            if isinstance(outputs, list) and set(expected) != set(outputs):
                issues.append(f"cycle {index} expected outputs must match the declared output signals")
            if any(not _is_scalar(value) for value in expected.values()):
                issues.append(f"cycle {index} expected outputs must contain only scalar values")

    if len(seen) != len(cycles):
        issues.append("cycle numbers must be unique")
    return sorted(set(issues))


def _validate_observation(observation: dict[str, Any], fixture: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    if observation.get("schema") != OBSERVATION_SCHEMA:
        issues.append("schema must be rtl-observation.v1")
    if observation.get("fixture_id") != fixture.get("fixture_id"):
        issues.append("fixture_id does not match the fixture")
    if observation.get("fixture_revision") != fixture.get("revision"):
        issues.append("fixture_revision does not match the fixture revision")
    if not isinstance(observation.get("dut_revision"), str) or not observation["dut_revision"].strip():
        issues.append("dut_revision must be a non-empty string")
    actual_cycles = observation.get("cycles")
    expected_cycles = fixture.get("cycles")
    outputs = fixture.get("outputs")
    if not isinstance(actual_cycles, list):
        issues.append("cycles must be a list")
        return issues
    if not isinstance(expected_cycles, list):
        issues.append("fixture cycles are unavailable")
        return issues
    if len(actual_cycles) != len(expected_cycles):
        issues.append("cycle count does not match the fixture")
    if not isinstance(outputs, list):
        issues.append("fixture output declarations are unavailable")
        return issues
    for index, row in enumerate(actual_cycles):
        if not isinstance(row, dict):
            issues.append(f"observation cycle entry {index} must be an object")
            continue
        cycle = row.get("cycle")
        if not isinstance(cycle, int) or isinstance(cycle, bool) or cycle != index:
            issues.append(f"observation cycle entry {index} must have cycle number {index}")
        values = row.get("outputs")
        if not isinstance(values, dict):
            issues.append(f"observation cycle {index} outputs must be an object")
            continue
        if set(values) != set(outputs):
            issues.append(f"observation cycle {index} outputs must match the declared output signals")
        if any(not _is_scalar(value) for value in values.values()):
            issues.append(f"observation cycle {index} outputs must contain only scalar values")
    return sorted(set(issues))


def _observation_location(observation: dict[str, Any], fixture: dict[str, Any]) -> dict[str, Any] | None:
    expected_cycles = fixture.get("cycles")
    actual_cycles = observation.get("cycles")
    if not isinstance(expected_cycles, list) or not isinstance(actual_cycles, list):
        return None
    for index in range(min(len(expected_cycles), len(actual_cycles))):
        actual = actual_cycles[index]
        if isinstance(actual, dict):
            cycle = actual.get("cycle")
            if isinstance(cycle, int) and not isinstance(cycle, bool) and cycle == index:
                continue
            return {
                "cycle": index,
                "signal": "__cycle__",
                "expected": {"cycle": index, "present": True},
                "observed": {"cycle": actual.get("cycle"), "present": True},
            }
    if len(expected_cycles) != len(actual_cycles):
        index = min(len(expected_cycles), len(actual_cycles))
        actual = actual_cycles[index] if index < len(actual_cycles) else None
        return {
            "cycle": index,
            "signal": "__cycle__",
            "expected": {"cycle": index, "present": index < len(expected_cycles)},
            "observed": ({"cycle": actual.get("cycle"), "present": True}
                         if isinstance(actual, dict) else {"present": actual is not None}),
        }
    return None


def _json_equal(left: Any, right: Any) -> bool:
    return type(left) is type(right) and left == right


def compare(fixture: dict[str, Any], observation: dict[str, Any]) -> dict[str, Any]:
    for index, expected_row in enumerate(fixture["cycles"]):
        actual_row = observation["cycles"][index]
        for signal in fixture["outputs"]:
            expected = expected_row["expected"][signal]
            actual = actual_row["outputs"][signal]
            if not _json_equal(expected, actual):
                return {
                    "status": "fail",
                    "first_difference": {
                        "cycle": index,
                        "signal": signal,
                        "expected": expected,
                        "observed": actual,
                    },
                }
    return {"status": "pass", "first_difference": None}


def verify(fixture_path: Path, observation_path: Path, waveform_path: Path | None = None) -> dict[str, Any]:
    fixture: dict[str, Any] | None = None
    observation: dict[str, Any] | None = None
    fixture_error: str | None = None
    observation_error: str | None = None
    try:
        fixture = _read_object(fixture_path)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        fixture_error = str(exc)
    if fixture is not None:
        fixture_issues = validate_fixture(fixture)
    else:
        fixture_issues = [fixture_error or "fixture could not be read"]

    if not fixture_issues and fixture is not None:
        try:
            observation = _read_object(observation_path)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            observation_error = str(exc)
    observation_issues = (
        _validate_observation(observation, fixture)
        if observation is not None and fixture is not None and not fixture_issues
        else ([observation_error] if observation_error else [])
    )

    if fixture_issues:
        dut_result = {"status": "not_evaluated", "issues": []}
        exit_code = 2
    elif observation_issues or observation is None:
        dut_result = {
            "status": "invalid_observation",
            "issues": observation_issues or ["observation could not be read"],
            "first_difference": _observation_location(observation, fixture)
            if observation is not None and fixture is not None else None,
        }
        exit_code = 2
    else:
        dut_result = compare(fixture, observation)
        exit_code = 0 if dut_result["status"] == "pass" else 1

    if waveform_path is None:
        timing = {"status": "not_verified", "reason": "no waveform supplied"}
    elif waveform_path.is_symlink() or not waveform_path.is_file():
        timing = {"status": "not_verified", "reason": "waveform is not a regular non-symlink file"}
    else:
        timing = {
            "status": "attached_not_analyzed",
            "file_name": waveform_path.name,
            "sha256": _sha256(waveform_path),
            "reason": "waveform content was not parsed; timing properties remain unverified",
        }

    fixture_summary = {
        "status": "invalid" if fixture_issues else "valid",
        "issues": fixture_issues,
        "fixture_id": fixture.get("fixture_id") if fixture else None,
        "revision": fixture.get("revision") if fixture else None,
        "permission_status": fixture.get("permission_status") if fixture else None,
        "sha256": _sha256(fixture_path) if fixture_path.is_file() and not fixture_path.is_symlink() else None,
    }
    observation_summary = {
        "sha256": _sha256(observation_path) if observation_path.is_file() and not observation_path.is_symlink() else None,
        "dut_revision": observation.get("dut_revision") if observation else None,
    }
    identity = json.dumps(
        {"fixture": fixture_summary["sha256"], "observation": observation_summary["sha256"],
         "waveform": timing.get("sha256")}, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return {
        "schema": RESULT_SCHEMA,
        "execution_kind": "local_cycle_record_comparison",
        "run_signature": hashlib.sha256(identity).hexdigest(),
        "fixture": fixture_summary,
        "observation": observation_summary,
        "dut": dut_result,
        "timing_evidence": timing,
        "run_id": None,
        "familiar_run_id": None,
        "publish_state": "blocked",
        "exit_code": exit_code,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, required=True, help="rtl-fixture.v1 JSON")
    parser.add_argument("--observation", type=Path, required=True, help="rtl-observation.v1 JSON")
    parser.add_argument("--waveform", type=Path, help="optional waveform attachment, not parsed")
    parser.add_argument("--output", type=Path, required=True, help="new result JSON path")
    args = parser.parse_args(argv)
    result = verify(args.fixture, args.observation, args.waveform)
    target = args.output.absolute()
    if target.is_symlink() or target.exists():
        parser.error("output must be a new non-symlink file")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps({"result": str(target), "fixture": result["fixture"]["status"],
                      "dut": result["dut"]["status"], "familiar_run_id": None,
                      "publish_state": result["publish_state"]}, ensure_ascii=False))
    return result["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
