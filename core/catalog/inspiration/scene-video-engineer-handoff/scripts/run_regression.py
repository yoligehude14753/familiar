#!/usr/bin/env python3
"""Run PicoRV32 regression cases with Icarus Verilog and build a handoff index from the results.

Run: python3 -I scripts/run_regression.py --cases fixtures/regression-cases.json --out-dir DIR
Each case compiles fixtures/testbench_ez.v with fixtures/picorv32.v (optionally with one bug macro),
records the bus log and a VCD waveform, reads trap from the VCD, and compares the log with the
golden case. Failing cases become handoff rows through build_handoff_index.build, each pointing at
its own log and waveform by sha256. Nothing is sent to an issue tracker.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
FIXTURES = PACKAGE / "fixtures"
RTL_SHA256 = "0836050971b3c6cdd28ac3b1e5719a67fb645161912bef1e472e63995ceb0622"
_BUS = re.compile(r"^(ifetch|write |read  ) ")


def _builder():
    spec = importlib.util.spec_from_file_location("build_handoff_index", PACKAGE / "scripts/build_handoff_index.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


_VCD_DATE = re.compile(rb"\A\$date\b.*?\$end", re.S)


def normalize_vcd_date(data: bytes) -> bytes:
    """Replace the wall-clock $date header Icarus writes so waveform sha256 is reproducible."""
    return _VCD_DATE.sub(b"$date\n\tnormalized\n$end", data, count=1)


def bus_lines(log: str) -> list[str]:
    return [line for line in log.splitlines() if _BUS.match(line)]


def vcd_first_high(path: Path, signal: str) -> int | None:
    """Return the first timestamp (ps) where testbench.<signal> is 1, or None."""
    scope: list[str] = []
    ident = None
    now = 0
    for raw in path.read_text(encoding="ascii", errors="replace").splitlines():
        parts = raw.split()
        if not parts:
            continue
        if parts[0] == "$scope" and len(parts) > 2:
            scope.append(parts[2])
        elif parts[0] == "$upscope" and scope:
            scope.pop()
        elif parts[0] == "$var" and len(parts) > 4 and scope == ["testbench"] and parts[4] == signal:
            ident = parts[3]
        elif parts[0].startswith("#"):
            now = int(parts[0][1:])
        elif ident and parts[0] == "1" + ident:
            return now
    if ident is None:
        raise RuntimeError(f"testbench.{signal} not found in {path.name}")
    return None


def first_divergence(golden: list[str], other: list[str]) -> int | None:
    """1-based index of the first bus line that differs, or None when identical."""
    for index in range(max(len(golden), len(other))):
        left = golden[index] if index < len(golden) else None
        right = other[index] if index < len(other) else None
        if left != right:
            return index + 1
    return None


def run_case(case: dict, work: Path, out_dir: Path) -> dict:
    name = case["test_case_id"]
    define = case.get("define")
    args = ["-D" + define] if define else []
    case_dir = work / name
    case_dir.mkdir()
    binary = case_dir / "sim.vvp"
    compiled = subprocess.run(["iverilog", "-g2005", *args, "-o", str(binary), "fixtures/testbench_ez.v",
                               "fixtures/picorv32.v"], capture_output=True, text=True, check=False, cwd=PACKAGE, encoding="utf-8", errors="replace")
    if compiled.returncode != 0:
        raise RuntimeError(f"iverilog failed for {name}: {compiled.stderr.strip()}")
    ran = subprocess.run(["vvp", "-n", str(binary), "+vcd"], capture_output=True, text=True, check=False, cwd=case_dir, encoding="utf-8", errors="replace")
    if ran.returncode != 0:
        raise RuntimeError(f"vvp failed for {name}: exit {ran.returncode}")
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / f"{name}.log"
    vcd_path = out_dir / f"{name}.vcd"
    log_path.write_text(ran.stdout, encoding="utf-8")
    vcd_path.write_bytes(normalize_vcd_date((case_dir / "testbench.vcd").read_bytes()))
    lines = bus_lines(ran.stdout)
    trap_at = vcd_first_high(vcd_path, "trap")
    return {"test_case_id": name, "define": define, "issue_id": case.get("issue_id"),
            "command": ["iverilog", "-g2005", *args, "-o", "sim.vvp", "fixtures/testbench_ez.v", "fixtures/picorv32.v"],
            "run_command": ["vvp", "-n", "sim.vvp", "+vcd"], "exit_code": ran.returncode,
            "bus_lines": lines, "data_writes": sum(1 for line in lines if line.startswith("write")),
            "trap": trap_at is not None, "trap_first_high_ps": trap_at,
            "log": log_path.name, "log_sha256": sha256(log_path),
            "waveform": vcd_path.name, "waveform_sha256": sha256(vcd_path)}


def run(cases_path: Path, out_dir: Path) -> dict:
    for tool in ("iverilog", "vvp"):
        if not shutil.which(tool):
            raise RuntimeError(f"{tool} not found on PATH")
    if sha256(FIXTURES / "picorv32.v") != RTL_SHA256:
        raise RuntimeError("fixtures/picorv32.v does not match the pinned upstream hash")
    spec = json.loads(cases_path.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="pv32-regress-") as tmp:
        results = [run_case(case, Path(tmp), out_dir) for case in spec["cases"]]
    golden = next(r for r in results if r["test_case_id"] == spec["golden_case"])
    if golden["trap"] or golden["data_writes"] == 0:
        raise RuntimeError("golden case did not pass, the regression baseline is not usable")
    cases_by_id = {case["test_case_id"]: case for case in spec["cases"]}
    report = []
    issues = []
    for result in results:
        divergence = first_divergence(golden["bus_lines"], result["bus_lines"])
        failed = result["trap"] or divergence is not None
        row = {key: value for key, value in result.items() if key != "bus_lines"}
        row.update({"status": "fail" if failed else "pass", "first_divergence_line": divergence,
                    "golden_line": golden["bus_lines"][divergence - 1] if divergence and divergence <= len(golden["bus_lines"]) else None,
                    "observed_line": result["bus_lines"][divergence - 1] if divergence and divergence <= len(result["bus_lines"]) else None})
        report.append(row)
        if failed:
            case = cases_by_id[result["test_case_id"]]
            if not case.get("issue_id"):
                raise RuntimeError(f"{result['test_case_id']} failed but has no issue_id")
            issues.append({"issue_id": case["issue_id"], "test_case_id": result["test_case_id"],
                           "evidence_ref": f"{result['waveform']}#sha256={result['waveform_sha256']}",
                           "root_cause_status": "evidence_backed",
                           "root_cause_evidence_ref": f"regression-report.json#{result['test_case_id']} (only difference to {golden['test_case_id']} is -D{result['define']}, suspect {case['suspect_ref']})"})
    report_doc = {"schema_version": 1, "report_id": spec["report_id"], "report_revision": spec["report_revision"],
                  "cases": report}
    (out_dir / "regression-report.json").write_text(json.dumps(report_doc, indent=2) + "\n", encoding="utf-8")
    handoff = _builder().build({"report_id": spec["report_id"], "report_revision": spec["report_revision"], "issues": issues})
    (out_dir / "handoff-index.json").write_text(json.dumps(handoff, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"status": "regression_done",
            "cases": {row["test_case_id"]: {"status": row["status"], "trap": row["trap"], "data_writes": row["data_writes"],
                                            "first_divergence_line": row["first_divergence_line"]} for row in report},
            "issue_ids": [row["issue_id"] for row in handoff["handoff_index"]], "tracker_written": False}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", required=True, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        summary = run(args.cases, args.out_dir)
    except (OSError, ValueError, RuntimeError, KeyError, StopIteration) as exc:
        print(json.dumps({"status": "blocked", "error": str(exc), "tracker_written": False}, ensure_ascii=False))
        return 2
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
