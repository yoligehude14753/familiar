#!/usr/bin/env python3
# Inspect or export the actual desk-clamp headphone-hook source model.
# Run: python3 run_hook.py --source headphone_hook.py --desk 25 --fit -0.4 [--out model.stl]
# Requires NumPy and trimesh in this interpreter and a reviewed local source file.
import argparse
import importlib.util
import json
import math
import subprocess
import sys
from pathlib import Path


def main():
    p = argparse.ArgumentParser(description="Specialized adapter to the inspected headphone-hook model")
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--desk", type=float, default=25)
    p.add_argument("--fit", type=float, default=-0.4)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    source = a.source.expanduser().resolve()
    if not source.is_file():
        p.error(f"missing source: {source}")
    if not math.isfinite(a.desk) or not math.isfinite(a.fit) or a.desk <= 0 or a.desk + a.fit <= 0:
        p.error("desk thickness and resulting clamp opening must be finite and positive")
    if a.out:
        return subprocess.run([sys.executable, str(source), "--desk", str(a.desk), "--fit", str(a.fit),
                               "--out", str(a.out.resolve())], check=False).returncode
    spec = importlib.util.spec_from_file_location("inspected_headphone_hook", source)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except ModuleNotFoundError as exc:
        print(f"blocked: source dependency unavailable: {exc.name}", file=sys.stderr)
        return 2
    mesh, _ = module.build({"desk_thickness": a.desk, "clamp_fit": a.fit})
    result = {"status": "local_geometry_checked", "source": str(source), "desk_mm": a.desk,
              "fit_mm": a.fit, "declared_clamp_opening_mm": a.desk + a.fit,
              "bounds_mm": mesh.extents.tolist(), "volume_mm3": float(mesh.volume),
              "faces": len(mesh.faces), "watertight": bool(mesh.is_watertight),
              "winding_consistent": bool(mesh.is_winding_consistent), "physical_print": "not_tested",
              "familiar_run": "not_run"}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["watertight"] and result["winding_consistent"] and mesh.volume > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
