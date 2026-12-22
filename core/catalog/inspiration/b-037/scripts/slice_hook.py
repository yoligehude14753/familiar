# End to end: build the hook STL, measure it back, slice it with BambuStudio system profiles.
# Run: uv run --no-project --with numpy==2.1.3 --with trimesh==4.5.3 python -I slice_hook.py --out-dir DIR [--desk 25 --fit -0.4]
# Needs BambuStudio.app (its bundled BBL profiles). Writes only inside --out-dir. No printer access.
import argparse
import hashlib
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import headphone_hook  # noqa: E402
import measure_hook  # noqa: E402

APP = Path("/Applications/BambuStudio.app")
PRINTER = "Bambu Lab A1 0.4 nozzle"
PROCESS = "0.20mm Strength @BBL A1"
FILAMENT = "Bambu PETG Basic @BBL A1"
PLATE = "Textured PEI Plate"
HEADER_KEYS = ("model printing time", "total layer number", "total filament weight [g]",
               "total filament length [mm]", "max_z_height")
CONFIG_KEYS = ("printer_model", "filament_type", "nozzle_diameter", "layer_height", "wall_loops",
               "sparse_infill_density", "nozzle_temperature", "textured_plate_temp", "curr_bed_type",
               "enable_support")


def flatten(profiles, kind, name):
    """Resolve the inherits chain of a system preset into one standalone JSON preset."""
    chain = []
    current = name
    while current:
        data = json.loads((profiles / kind / f"{current}.json").read_text(encoding="utf-8"))
        chain.append(data)
        current = data.get("inherits")
    merged = {}
    for data in reversed(chain):
        merged.update(data)
    merged.pop("inherits", None)
    merged.update(name=name, **{"from": "system", "instantiation": "true"})
    return merged, [c["name"] for c in chain]


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def gcode_facts(text):
    facts = {}
    for key in HEADER_KEYS:
        m = re.search(r"^; " + re.escape(key) + r"\s*:\s*(.+)$", text, re.M)
        facts[key] = m.group(1).strip() if m else None
    for key in CONFIG_KEYS:
        m = re.search(r"^; " + re.escape(key) + r" = (.*)$", text, re.M)
        facts[key] = m.group(1).strip() if m else None
    return facts


def main():
    ap = argparse.ArgumentParser(description="Build, measure and slice the desk-edge headphone hook")
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--desk", type=float, default=25.0)
    ap.add_argument("--fit", type=float, default=-0.4)
    ap.add_argument("--app", type=Path, default=APP)
    a = ap.parse_args()
    out = a.out_dir.resolve()
    slicer = a.app / "Contents/MacOS/BambuStudio"
    profiles = a.app / "Contents/Resources/profiles/BBL"
    if not slicer.is_file() or not profiles.is_dir():
        print(json.dumps({"status": "blocked", "reason": f"slicer not found: {slicer}"}))
        return 2
    out.mkdir(parents=True, exist_ok=True)
    stl = out / f"hook_t{a.desk:g}.stl"
    mesh, _ = headphone_hook.build({"desk_thickness": a.desk, "clamp_fit": a.fit})
    mesh.export(stl)
    measured = measure_hook.measure(stl)
    measured["model"] = stl.name

    prof_dir = out / "profiles"
    prof_dir.mkdir(exist_ok=True)
    chains = {}
    paths = {}
    for kind, name, fname in (("machine", PRINTER, "machine.json"), ("process", PROCESS, "process.json"),
                              ("filament", FILAMENT, "filament.json")):
        data, chains[kind] = flatten(profiles, kind, name)
        if kind == "process":
            data["curr_bed_type"] = PLATE  # the request has a textured PEI plate, PETG is refused on Cool Plate
        paths[kind] = prof_dir / fname
        paths[kind].write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    slice_dir = out / "slice"
    cmd = [str(slicer), "--debug", "1", "--orient", "0", "--arrange", "1",
           "--load-settings", f"{paths['machine']};{paths['process']}",
           "--load-filaments", str(paths["filament"]), "--slice", "0",
           "--outputdir", str(slice_dir), "--export-3mf", "hook.3mf", str(stl)]
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=out, encoding="utf-8", errors="replace")
    (out / "slicer.log").write_text(proc.stdout + proc.stderr, encoding="utf-8")
    gcode = slice_dir / "plate_1.gcode"
    project = slice_dir / "hook.3mf"
    result_json = slice_dir / "result.json"
    record = {"status": "sliced" if proc.returncode == 0 and gcode.is_file() else "slice_failed",
              "slicer_exit_code": proc.returncode, "slicer": "BambuStudio "
              + (re.search(r"BambuStudio (\S+)", gcode.read_text(errors="replace", encoding="utf-8")[:400]).group(1)
                 if gcode.is_file() else "unknown"),
              "presets": {"printer": PRINTER, "process": PROCESS, "filament": FILAMENT, "plate": PLATE,
                          "inherits": chains},
              "parameters": {"desk_mm": a.desk, "fit_mm": a.fit},
              "measured": measured, "physical_print": "not_tested", "device_submission": "not_attempted"}
    if record["status"] == "sliced":
        text = gcode.read_text(encoding="utf-8", errors="replace")
        record["gcode"] = gcode_facts(text)
        record["gcode_bytes"] = gcode.stat().st_size
        record["gcode_sha256"] = sha256(gcode)
        with zipfile.ZipFile(project) as z:
            record["project_3mf_members"] = sorted(z.namelist())
            embedded = z.read("Metadata/plate_1.gcode")
        record["project_3mf_embedded_gcode_sha256"] = hashlib.sha256(embedded).hexdigest()
        result = json.loads(result_json.read_text(encoding="utf-8"))
        plate = result["sliced_plates"][0]
        record["slicer_result"] = {"return_code": result["return_code"], "error_string": result["error_string"],
                                   "total_predication_s": plate["total_predication"],
                                   "filament_used_g": plate["filaments"][0]["total_used_g"],
                                   "object_bbox": plate["objects"][0]["bbox"],
                                   "warning_message": plate["warning_message"]}
        # The full G-code stays inside the 3MF only, the bare copy is removed to keep the run small.
        gcode.unlink()
    record["files"] = {p.relative_to(out).as_posix(): sha256(p) for p in sorted(out.rglob("*"))
                       if p.is_file() and p.name != "run.json"}
    (out / "run.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(record, ensure_ascii=False, indent=2))
    return 0 if record["status"] == "sliced" else 1


if __name__ == "__main__":
    raise SystemExit(main())
