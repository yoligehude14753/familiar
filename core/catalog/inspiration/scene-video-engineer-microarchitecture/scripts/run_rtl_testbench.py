#!/usr/bin/env python3
# Compile and run a user-supplied real RTL testbench with the installed Icarus tools.
# Run: python3 run_rtl_testbench.py --top TOP --design design.sv --testbench tb.sv
# Requires iverilog and vvp on PATH. Does not infer architecture or emit diagrams.
import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path


def main():
    p = argparse.ArgumentParser(description="Compile and simulate supplied RTL for review")
    p.add_argument("--top", required=True, help="Top-level module named in the supplied testbench")
    p.add_argument("--design", type=Path, required=True, help="Real design source file")
    p.add_argument("--testbench", type=Path, required=True, help="Matching project testbench source")
    a = p.parse_args()
    compiler, runner = shutil.which("iverilog"), shutil.which("vvp")
    if not compiler or not runner:
        p.error("both iverilog and vvp must be installed")
    files = [a.design.expanduser().resolve(), a.testbench.expanduser().resolve()]
    missing = [str(f) for f in files if not f.is_file()]
    if missing:
        p.error("missing input files: " + ", ".join(missing))
    with tempfile.TemporaryDirectory(prefix="microarchitecture-rtl-") as tmp:
        image = Path(tmp) / "simulation.vvp"
        try:
            compile_result = subprocess.run([compiler, "-g2012", "-s", a.top, "-o", str(image), *map(str, files)], check=False, timeout=30)
            if compile_result.returncode:
                return compile_result.returncode
            return subprocess.run([runner, "-n", str(image)], cwd=tmp, check=False, timeout=30).returncode
        except subprocess.TimeoutExpired:
            print("inconclusive: compile or simulation exceeded the 30-second local limit")
            return 124


if __name__ == "__main__":
    raise SystemExit(main())
