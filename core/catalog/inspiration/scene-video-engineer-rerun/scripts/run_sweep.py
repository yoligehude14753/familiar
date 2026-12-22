#!/usr/bin/env python3
"""Run a PicoRV32 shifter sweep with Icarus Verilog and rerun only runs hit by a parameter fix.

Baseline: python3 -I scripts/run_sweep.py baseline --params fixtures/sweep-params-v1.json --out-dir DIR
Rerun:    python3 -I scripts/run_sweep.py rerun --old fixtures/sweep-params-v1.json \
              --new fixtures/sweep-params-v2.json --manifest DIR/run-manifest.json --out-dir DIR
The rerun step diffs the two parameter revisions, feeds the changed parameter IDs and the
baseline manifest to select_affected_runs.select, simulates only the selected runs, and keeps
every unaffected baseline result byte-for-byte (same log hash, marked reused).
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
RTL_SHA256 = "0836050971b3c6cdd28ac3b1e5719a67fb645161912bef1e472e63995ceb0622"
_WRITE = re.compile(r"write cycle=(\d+) addr=0x000003fc data=0x([0-9a-f]{8})")


def _selector():
    spec = importlib.util.spec_from_file_location("select_affected_runs", PACKAGE / "scripts/select_affected_runs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_params(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1 or not isinstance(data.get("revision"), str):
        raise ValueError(f"{path} must be schema_version 1 with a revision")
    for key in ("shifter_configs", "shift_amounts"):
        if not isinstance(data.get(key), dict) or not data[key]:
            raise ValueError(f"{path}.{key} must be a nonempty object")
    for name, value in data["shift_amounts"].items():
        if type(value) is not int or not 0 <= value <= 31:
            raise ValueError(f"{path}.shift_amounts.{name} must be an integer 0..31")
    return data


def plan(params: dict) -> list[dict]:
    runs = []
    for cfg_id, defines in sorted(params["shifter_configs"].items()):
        for shamt_id, shamt in sorted(params["shift_amounts"].items()):
            full = {**defines, "SHAMT": shamt}
            runs.append({"run_id": f"{cfg_id}__{shamt_id}", "parameter_ids": [cfg_id, shamt_id],
                         "defines": full,
                         "input_sha256": sha256_bytes(json.dumps(full, sort_keys=True).encode())})
    return runs


def loop_cycles(log: str) -> int:
    writes = [(int(cycle), int(data, 16)) for cycle, data in _WRITE.findall(log)]
    if len(writes) < 4:
        raise RuntimeError("fewer than four counter writes")
    if any(data != index for index, (_, data) in enumerate(writes)):
        raise RuntimeError("counter sequence mismatch")
    deltas = {b[0] - a[0] for a, b in zip(writes[1:], writes[2:])}
    if len(deltas) != 1:
        raise RuntimeError(f"loop period is not constant: {sorted(deltas)}")
    return deltas.pop()


def simulate(run: dict, work: Path, logs: Path) -> dict:
    args = [f"-DCFG_{key}={value}" for key, value in sorted(run["defines"].items())]
    binary = work / f"{run['run_id']}.vvp"
    compiled = subprocess.run(["iverilog", "-g2005", *args, "-o", str(binary), "fixtures/tb_sweep.v",
                               "fixtures/picorv32.v"], capture_output=True, text=True, check=False, cwd=PACKAGE, encoding="utf-8", errors="replace")
    if compiled.returncode != 0:
        raise RuntimeError(f"iverilog failed for {run['run_id']}: {compiled.stderr.strip()}")
    ran = subprocess.run(["vvp", "-n", str(binary)], capture_output=True, text=True, check=False, cwd=work, encoding="utf-8", errors="replace")
    if ran.returncode != 0 or "trap=1" in ran.stdout:
        raise RuntimeError(f"simulation failed for {run['run_id']}")
    logs.mkdir(parents=True, exist_ok=True)
    (logs / f"{run['run_id']}.log").write_text(ran.stdout, encoding="utf-8")
    return {**run, "status": "simulated", "loop_cycles": loop_cycles(ran.stdout),
            "log": f"logs/{run['run_id']}.log", "log_sha256": sha256_bytes(ran.stdout.encode())}


def _check_tools() -> None:
    for tool in ("iverilog", "vvp"):
        if not shutil.which(tool):
            raise RuntimeError(f"{tool} not found on PATH")
    if sha256_bytes((FIXTURES / "picorv32.v").read_bytes()) != RTL_SHA256:
        raise RuntimeError("fixtures/picorv32.v does not match the pinned upstream hash")


def baseline(params_path: Path, out_dir: Path) -> dict:
    _check_tools()
    params = load_params(params_path)
    with tempfile.TemporaryDirectory(prefix="pv32-sweep-") as tmp:
        runs = [simulate(run, Path(tmp), out_dir / "baseline" / "logs") for run in plan(params)]
    manifest = {"schema_version": 1, "params_revision": params["revision"],
                "model_revision": f"picorv32.v sha256 {RTL_SHA256[:16]}",
                "runs": [{**run, "model_revision": f"picorv32@{RTL_SHA256[:12]}"} for run in runs]}
    (out_dir / "baseline").mkdir(parents=True, exist_ok=True)
    (out_dir / "baseline" / "run-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return {"status": "baseline_done", "runs": len(runs),
            "loop_cycles": {run["run_id"]: run["loop_cycles"] for run in runs}}


def changed_parameter_ids(old: dict, new: dict) -> list[str]:
    changed = set()
    for key in ("shifter_configs", "shift_amounts"):
        for name in set(old[key]) | set(new[key]):
            if old[key].get(name) != new[key].get(name):
                changed.add(name)
    return sorted(changed)


def rerun(old_path: Path, new_path: Path, manifest_path: Path, out_dir: Path) -> dict:
    _check_tools()
    old, new = load_params(old_path), load_params(new_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("params_revision") != old["revision"]:
        raise ValueError("manifest was not produced from the old parameter revision")
    changed = changed_parameter_ids(old, new)
    if not changed:
        raise ValueError("no parameter changed between the two revisions")
    selection = _selector().select({"changed_parameter_ids": changed, "runs": manifest["runs"]})
    if selection["unresolved_run_ids"]:
        raise ValueError(f"runs without parameter records: {selection['unresolved_run_ids']}")
    selected = {row["run_id"] for row in selection["selection"]}
    new_plan = {run["run_id"]: run for run in plan(new)}
    if set(new_plan) != {run["run_id"] for run in manifest["runs"]}:
        raise ValueError("run set changed, a full sweep is needed instead of a selective rerun")
    merged = []
    with tempfile.TemporaryDirectory(prefix="pv32-rerun-") as tmp:
        for prior in manifest["runs"]:
            run_id = prior["run_id"]
            if run_id in selected:
                fresh = simulate(new_plan[run_id], Path(tmp), out_dir / "rerun" / "logs")
                merged.append({**fresh, "model_revision": prior["model_revision"], "status": "rerun",
                               "supersedes": {"input_sha256": prior["input_sha256"], "loop_cycles": prior["loop_cycles"],
                                              "log_sha256": prior["log_sha256"]}})
            else:
                if prior["input_sha256"] != new_plan[run_id]["input_sha256"]:
                    raise RuntimeError(f"{run_id} input changed but was not selected")
                merged.append({**prior, "status": "reused", "log": f"../baseline/{prior['log']}"})
    result = {"schema_version": 1, "from_revision": old["revision"], "to_revision": new["revision"],
              "changed_parameter_ids": changed, "selection": selection,
              "rerun_run_ids": sorted(selected), "reused_run_ids": sorted(r["run_id"] for r in merged if r["status"] == "reused"),
              "runs": merged}
    (out_dir / "rerun").mkdir(parents=True, exist_ok=True)
    (out_dir / "rerun" / "rerun-result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return {"status": "rerun_done", "changed_parameter_ids": changed, "rerun_run_ids": sorted(selected),
            "reused_run_count": len(result["reused_run_ids"]),
            "corrected_loop_cycles": {r["run_id"]: r["loop_cycles"] for r in merged if r["status"] == "rerun"}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    base = sub.add_parser("baseline")
    base.add_argument("--params", required=True, type=Path)
    base.add_argument("--out-dir", required=True, type=Path)
    again = sub.add_parser("rerun")
    again.add_argument("--old", required=True, type=Path)
    again.add_argument("--new", required=True, type=Path)
    again.add_argument("--manifest", required=True, type=Path)
    again.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.mode == "baseline":
            summary = baseline(args.params, args.out_dir)
        else:
            summary = rerun(args.old, args.new, args.manifest, args.out_dir)
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        print(json.dumps({"status": "blocked", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
