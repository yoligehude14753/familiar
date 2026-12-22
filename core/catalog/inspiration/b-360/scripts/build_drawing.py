"""Build a dimensioned CAD part and drawing from a JSON feature spec, then re-open and check both.

Run: uv run --no-project --python 3.12 --with build123d==0.10.0 --with ocp_gordon==0.1.17 --with ezdxf==1.4.2 \
     python -I scripts/build_drawing.py --spec fixtures/nema17-mount-plate.json --out-dir DIR
Needs build123d (OpenCascade kernel) and ezdxf. Writes STEP, DXF and a JSON check record only into --out-dir.
Supports a rectangular plate with round through holes, the feature set of the bundled spec.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path

import build123d as bd
import ezdxf


def build_part(spec):
    f = spec["features"]
    plate = f["plate"]
    w, h, t = plate["width"], plate["height"], plate["thickness"]
    holes = [(0.0, 0.0, f["pilot_clearance_hole"]["diameter"])]
    s = f["motor_screw_holes"]["spacing"] / 2
    d = f["motor_screw_holes"]["diameter"]
    holes += [(x, y, d) for x in (-s, s) for y in (-s, s)]
    holes += [(x, y, f["frame_slots_holes"]["diameter"]) for x, y in f["frame_slots_holes"]["positions"]]
    with bd.BuildPart() as part:
        bd.Box(w, h, t, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
        for x, y, dia in holes:
            with bd.Locations((x, y, t / 2)):
                bd.Cylinder(dia / 2, t * 2, mode=bd.Mode.SUBTRACT)
    return part.part, holes


def drawing(part, spec, holes):
    """Top view outline plus dimension annotations, all on the XY plane in model millimetres.

    ExtensionLine offsets are positive to the right of the measured direction, so negative values here
    put the dimension above or left of the plate, outside the outline.
    """
    f = spec["features"]
    w, h = f["plate"]["width"], f["plate"]["height"]
    s = f["motor_screw_holes"]["spacing"] / 2
    top = part.faces().sort_by(bd.Axis.Z)[-1]
    outline = [e.moved(bd.Location((0, 0, -e.center().Z))) for e in top.edges()]
    draft = bd.Draft(font_size=3.0, decimal_precision=1, display_units=False, arrow_length=2.0,
                     line_width=0.25, pad_around_text=1.0)
    dims = []
    dims.append(("plate width", w, bd.ExtensionLine([(-w / 2, -h / 2, 0), (w / 2, -h / 2, 0)], 10, draft)))
    dims.append(("plate height", h, bd.ExtensionLine([(w / 2, -h / 2, 0), (w / 2, h / 2, 0)], 10, draft)))
    dims.append(("screw spacing x", 2 * s, bd.ExtensionLine([(-s, s, 0), (s, s, 0)], -(h / 2 - s + 8), draft)))
    dims.append(("screw spacing y", 2 * s, bd.ExtensionLine([(-s, -s, 0), (-s, s, 0)], -(w / 2 - s + 8), draft)))
    fx = [p for p in f["frame_slots_holes"]["positions"]]
    dims.append(("frame hole spacing", abs(fx[1][0] - fx[0][0]),
                 bd.ExtensionLine([(fx[0][0], fx[0][1], 0), (fx[1][0], fx[1][1], 0)], -(h / 2 + 16), draft)))
    labels = []
    for name, dia, (x, y) in (("pilot diameter", f["pilot_clearance_hole"]["diameter"], (0.0, 0.0)),
                              ("screw diameter", f["motor_screw_holes"]["diameter"], (s, -s)),
                              ("frame hole diameter", f["frame_slots_holes"]["diameter"], tuple(fx[1]))):
        r = dia / 2
        a = math.radians(45)
        p0 = (x - r * math.cos(a), y - r * math.sin(a), 0)
        p1 = (x + r * math.cos(a), y + r * math.sin(a), 0)
        dims.append((name, dia, bd.DimensionLine([p0, p1], draft, label=f"\u00d8{dia:g}")))
    note = bd.Text(f"{spec['part']} rev {spec['revision']}  t={f['plate']['thickness']:g} {spec['material']}  "
                   f"unit {spec['unit']}  general tol {spec['tolerances']['general']}", 2.5)
    note = note.moved(bd.Location((0, -h / 2 - 26, 0)))
    return outline, dims, note


def check_step(path, spec, holes):
    shape = bd.import_step(path)
    solids = shape.solids()
    bb = shape.bounding_box()
    cyl = []
    for face in shape.faces():
        if face.geom_type == bd.GeomType.CYLINDER:
            rim = [e for e in face.edges() if e.geom_type == bd.GeomType.CIRCLE][0]
            c = rim.arc_center  # the cylinder axis, a face centroid would sit on the wall
            cyl.append((round(c.X, 3) + 0.0, round(c.Y, 3) + 0.0, round(face.radius * 2, 3)))
    cyl = sorted(set(cyl))
    expected = sorted((round(x, 3) + 0.0, round(y, 3) + 0.0, round(d, 3)) for x, y, d in holes)
    f = spec["features"]
    t = f["plate"]["thickness"]
    vol = f["plate"]["width"] * f["plate"]["height"] * t - sum(math.pi * (d / 2) ** 2 * t for _, _, d in holes)
    return {"solids": len(solids), "valid": bool(shape.is_valid), "volume_mm3": round(shape.volume, 3),
            "expected_volume_mm3": round(vol, 3), "bbox_mm": [round(bb.size.X, 3), round(bb.size.Y, 3), round(bb.size.Z, 3)],
            "holes_found": [list(c) for c in cyl], "holes_expected": [list(e) for e in expected],
            "holes_match": cyl == expected, "volume_match": abs(shape.volume - vol) < 1e-4 * vol}


def check_dxf(path):
    doc = ezdxf.readfile(path)
    msp = doc.modelspace()
    circles = sorted((round(e.dxf.center.x, 3) + 0.0, round(e.dxf.center.y, 3) + 0.0, round(2 * e.dxf.radius, 3))
                     for e in msp.query("CIRCLE"))
    lines = len(msp.query("LINE"))
    layers = sorted({e.dxf.layer for e in msp})
    by_layer = {layer: len(msp.query(f'*[layer=="{layer}"]')) for layer in layers}
    return {"dxf_version": doc.dxfversion, "units": doc.header.get("$INSUNITS"), "circles": [list(c) for c in circles],
            "line_count": lines, "entities_by_layer": by_layer}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    ap = argparse.ArgumentParser(description="Build STEP and dimensioned DXF from a plate-with-holes spec")
    ap.add_argument("--spec", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args()
    spec = json.loads(a.spec.read_text(encoding="utf-8"))
    if spec.get("unit") != "mm":
        raise SystemExit("blocked: spec unit must be mm")
    out = a.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    part, holes = build_part(spec)
    step = out / "nema17-mount-plate.step"
    bd.export_step(part, step, timestamp="2026-11-04T00:00:00")
    outline, dims, note = drawing(part, spec, holes)
    dxf = out / "nema17-mount-plate.dxf"
    exporter = bd.ExportDXF(unit=bd.Unit.MM)
    exporter.add_layer("OUTLINE", line_weight=0.5)
    exporter.add_layer("DIMENSIONS", line_weight=0.18)
    exporter.add_layer("NOTES", line_weight=0.18)
    exporter.add_shape(outline, layer="OUTLINE")
    for _, _, dim in dims:
        exporter.add_shape(dim, layer="DIMENSIONS")
    exporter.add_shape(note, layer="NOTES")
    exporter.write(dxf)
    svg = out / "nema17-mount-plate.svg"
    sv = bd.ExportSVG(unit=bd.Unit.MM, line_weight=0.25)
    sv.add_layer("OUTLINE", line_weight=0.5)
    sv.add_layer("DIMENSIONS", line_weight=0.18)
    sv.add_shape(outline, layer="OUTLINE")
    for _, _, dim in dims:
        sv.add_shape(dim, layer="DIMENSIONS")
    sv.add_shape(note, layer="DIMENSIONS")
    sv.write(svg)
    record = {"build123d": bd.__version__ if hasattr(bd, "__version__") else "unknown", "ezdxf": ezdxf.__version__,
              "spec": a.spec.name, "dimensions": [{"name": n, "value_mm": v} for n, v, _ in dims],
              "step_check": check_step(step, spec, holes), "dxf_check": check_dxf(dxf),
              "outputs_sha256": {p.name: sha(p) for p in (step, dxf, svg)}}
    ok = (record["step_check"]["valid"] and record["step_check"]["solids"] == 1 and record["step_check"]["holes_match"]
          and record["step_check"]["volume_match"])
    hole_circles = {(round(x, 3), round(y, 3), round(d, 3)) for x, y, d in holes}
    record["dxf_check"]["hole_circles_present"] = hole_circles <= {tuple(c) for c in record["dxf_check"]["circles"]}
    ok = ok and record["dxf_check"]["hole_circles_present"]
    record["status"] = "passed" if ok else "failed"
    (out / "check.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(record, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
