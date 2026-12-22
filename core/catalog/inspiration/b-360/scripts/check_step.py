"""Call CADGenBench's inspected STEP validator on an existing STEP file.

Run: python3 -I scripts/check_step.py PART.step --cadgenbench-src /path/to/cadgenbench/src
Requires CADGenBench's declared Python environment and CAD kernel dependencies.
This checks file validity only, not engineering dimensions or manufacture safety.
"""
import argparse
from dataclasses import asdict, is_dataclass
import importlib
import json
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description="Run CADGenBench STEP validity against a real STEP file")
    parser.add_argument("step_file", type=Path)
    parser.add_argument("--cadgenbench-src", type=Path, required=True)
    args = parser.parse_args()
    source = args.cadgenbench_src.expanduser().resolve()
    step = args.step_file.expanduser().resolve()
    if not (source / "cadgenbench/common/validity.py").is_file():
        parser.error("configured source has no inspected cadgenbench.common.validity module")
    if not step.is_file():
        parser.error("STEP input file does not exist")
    sys.path.insert(0, str(source))
    validity = importlib.import_module("cadgenbench.common.validity")
    result = validity.validate_step(step)
    payload = asdict(result) if is_dataclass(result) else {"result": repr(result)}
    print(json.dumps(payload, ensure_ascii=False, default=list, sort_keys=True))
    return 0 if getattr(result, "is_valid", False) else 1


if __name__ == "__main__":
    raise SystemExit(main())
