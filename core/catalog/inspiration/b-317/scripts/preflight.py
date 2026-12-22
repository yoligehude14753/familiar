#!/usr/bin/env python3
"""Check required research inputs without creating financial facts.
Run: python3 -I scripts/preflight.py --brief FILE --data FILE --template FILE
Needs: Python 3.10+ standard library. No network or external writes.
"""
import argparse
import json
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--brief", type=Path)
parser.add_argument("--data", type=Path)
parser.add_argument("--template", type=Path)
args = parser.parse_args()
missing = [name for name, path in (("brief", args.brief), ("data", args.data), ("template", args.template)) if path is None or not path.is_file()]
result = {"ready": not missing, "missing": missing, "familiar_run_id": None, "generated_outputs": []}
print(json.dumps(result, ensure_ascii=False, indent=2))
raise SystemExit(0 if not missing else 2)
