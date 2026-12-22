#!/usr/bin/env python3
"""Measure PicoRV32 loop cycles with Icarus Verilog and compare published area numbers.

Run: python3 -I scripts/run_picorv32_compare.py --out-dir references/local-run
Inputs (package fixtures): picorv32-candidates.json, comparison-rules.json, picorv32.v, tb_sweep.v.
Each candidate is simulated with its synthesized parameter set, the steady-state cycles per
loop iteration are measured from the testbench write log, and the resulting table is passed to
compare_architectures.compare for the hard-constraint and Pareto check.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
FIXTURES = PACKAGE / "fixtures"
_WRITE = re.compile(r"write cycle=(\d+) addr=0x000003fc data=0x([0-9a-f]{8})")


def _load_comparator():
    spec = importlib.util.spec_from_file_location("compare_architectures", PACKAGE / "scripts/compare_architectures.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def loop_cycles(log: str) -> tuple[int, int]:
    """Return (steady-state cycles per iteration, completed iterations) from the write log."""
    writes = [(int(cycle), int(data, 16)) for cycle, data in _WRITE.findall(log)]
    if len(writes) < 4:
        raise RuntimeError("fewer than four counter writes; the core did not run the loop")
    for index, (_, data) in enumerate(writes):
        if data != index:
            raise RuntimeError(f"counter write {index} stored {data}; functional mismatch")
    deltas = {b[0] - a[0] for a, b in zip(writes[1:], writes[2:])}
    if len(deltas) != 1:
        raise RuntimeError(f"loop period is not constant: {sorted(deltas)}")
    return deltas.pop(), len(writes)


def simulate(candidate: dict, shamt: int, work: Path) -> dict:
    defines = {"SHAMT": shamt, **candidate["parameters"]}
    args = [f"-DCFG_{key}={value}" for key, value in sorted(defines.items())]
    binary = work / f"{candidate['id']}.vvp"
    compile_cmd = ["iverilog", "-g2005", *args, "-o", str(binary), "fixtures/tb_sweep.v", "fixtures/picorv32.v"]
    compiled = subprocess.run(compile_cmd, capture_output=True, text=True, check=False, cwd=PACKAGE, encoding="utf-8", errors="replace")
    if compiled.returncode != 0:
        raise RuntimeError(f"iverilog failed for {candidate['id']}: {compiled.stderr.strip()}")
    ran = subprocess.run(["vvp", "-n", str(binary)], capture_output=True, text=True, check=False, cwd=work, encoding="utf-8", errors="replace")
    if ran.returncode != 0 or "trap=1" in ran.stdout:
        raise RuntimeError(f"simulation failed for {candidate['id']}: exit {ran.returncode}")
    cycles, iterations = loop_cycles(ran.stdout)
    return {"candidate": candidate["id"], "defines": defines,
            "compile_command": ["iverilog", "-g2005", *args, "-o", f"{candidate['id']}.vvp",
                                "fixtures/tb_sweep.v", "fixtures/picorv32.v"],
            "loop_cycles": cycles, "iterations_completed": iterations,
            "log_sha256": hashlib.sha256(ran.stdout.encode()).hexdigest()}


def build(out_dir: Path) -> dict:
    for tool in ("iverilog", "vvp"):
        if not shutil.which(tool):
            raise RuntimeError(f"{tool} not found on PATH")
    candidates = json.loads((FIXTURES / "picorv32-candidates.json").read_text(encoding="utf-8"))
    rules = json.loads((FIXTURES / "comparison-rules.json").read_text(encoding="utf-8"))
    if sha256(FIXTURES / "picorv32.v") != candidates["source"]["rtl_sha256"]:
        raise RuntimeError("fixtures/picorv32.v does not match the pinned upstream hash")
    units = {metric["id"]: metric["unit"] for metric in rules["metrics"]}
    with tempfile.TemporaryDirectory(prefix="picorv32-compare-") as tmp:
        runs = [simulate(item, rules["shamt"], Path(tmp)) for item in candidates["candidates"]]
    measured = {run["candidate"]: run["loop_cycles"] for run in runs}
    document = {
        "schema_version": 1,
        "provenance": {
            "candidate_source": f"{candidates['source']['repository']} README utilization table",
            "candidate_revision": candidates["source"]["commit"],
            "measurement_conditions": f"area: {candidates['source']['area_tool']}. cycles: {rules['workload']}",
            "constraints_source": "fixtures/comparison-rules.json",
            "constraints_revision": rules["revision"],
        },
        "metrics": rules["metrics"],
        "constraints": rules["constraints"],
        "candidates": [
            {"id": item["id"], "metrics": {
                "slice_luts": {"value": item["area"]["slice_luts"], "unit": units["slice_luts"]},
                "slice_registers": {"value": item["area"]["slice_registers"], "unit": units["slice_registers"]},
                "loop_cycles": {"value": measured[item["id"]], "unit": units["loop_cycles"]},
            }} for item in candidates["candidates"]
        ],
    }
    result = _load_comparator().compare(document)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "compare-input.json").write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "simulation-runs.json").write_text(json.dumps(runs, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "compare-result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"status": "compared", "loop_cycles": measured, "pareto_front_ids": result["pareto_front_ids"],
            "infeasible": [row["id"] for row in result["candidate_results"] if not row["feasible"]],
            "outputs": {name: sha256(out_dir / name) for name in
                        ("compare-input.json", "simulation-runs.json", "compare-result.json")}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        summary = build(args.out_dir)
    except (OSError, ValueError, RuntimeError) as exc:
        print(json.dumps({"status": "blocked", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
