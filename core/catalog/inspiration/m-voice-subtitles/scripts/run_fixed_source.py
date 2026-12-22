#!/usr/bin/env python3
# Inspect or invoke the existing fixed voice/subtitle scenario without inventing arguments.
# Run: python3 run_fixed_source.py inspect|build|check --source-root /path/to/generalize
# Requires reviewed source, authorized scenario assets and the upstream dependencies for build/check.
import argparse
import ast
import json
import subprocess
import sys
from pathlib import Path


def main():
    p = argparse.ArgumentParser(description="Adapter for the inspected fixed voice/subtitle source scenario")
    p.add_argument("action", choices=["inspect", "build", "check"])
    p.add_argument("--source-root", type=Path, required=True)
    args = p.parse_args()
    root = args.source_root.expanduser().resolve()
    script = root / "scripts" / ("check_general.py" if args.action == "check" else "build_general.py")
    if not script.is_file():
        p.error(f"missing inspected source script: {script}")
    if args.action == "inspect":
        tree = ast.parse(script.read_text(encoding="utf-8"))
        values = {}
        for node in tree.body:
            if isinstance(node, ast.Assign):
                try:
                    value = ast.literal_eval(node.value)
                except (ValueError, TypeError):
                    continue
                if any(isinstance(t, ast.Name) and t.id in {"LINES", "VOICE", "RATE"} for t in node.targets):
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            values[t.id] = value
        print(json.dumps({"status": "source_inspected", "source": str(script), "fixed_inputs": values,
                          "scope": "fixed scenario only; no media or Familiar execution"}, ensure_ascii=False, indent=2))
        return 0
    return subprocess.run([sys.executable, str(script)], cwd=root, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
