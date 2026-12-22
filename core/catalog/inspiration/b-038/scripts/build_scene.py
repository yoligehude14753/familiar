# Build a named-part low-poly cabin scene from a JSON spec, export GLB and a 1:100 print STL, read both back.
# Run: uv run --no-project --with numpy==2.1.3 --with trimesh==4.5.3 --with manifold3d==3.0.0 \
#      python -I scripts/build_scene.py --spec fixtures/scene-spec.json --out-dir DIR
# Needs numpy, trimesh and manifold3d (boolean union for the print body). Writes only into --out-dir.
import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import trimesh

NAMES_ZH = {"ground": "草坪", "house_body": "房体", "roof": "屋顶", "chimney": "烟囱", "door": "门",
            "window_1": "窗1", "window_2": "窗2", "fence": "栅栏"}


def box(x0, x1, y0, y1, z0, z1):
    b = trimesh.creation.box(extents=(x1 - x0, y1 - y0, z1 - z0))
    b.apply_translation(((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2))
    return b


def rgba(hex_color):
    h = hex_color.lstrip("#")
    return [int(h[i:i + 2], 16) for i in (0, 2, 4)] + [255]


def hexa(corners):
    """Closed 8-corner solid. corners[i] for i = 4*a + 2*b + c over three binary axes, like a box."""
    v = np.array(corners, float)
    quads = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
    faces = [f for a, b, c, d in quads for f in ((a, b, c), (a, c, d))]
    m = trimesh.Trimesh(v, faces, process=True)
    if m.volume < 0:
        m.invert()
    trimesh.repair.fix_winding(m)
    return m


def gable_body(hx, hz, wall, ridge):
    """Closed pentagonal prism along X: walls up to `wall`, gable ends rising to `ridge` at z=0."""
    prof = [(-hz, 0.0), (hz, 0.0), (hz, wall), (0.0, ridge), (-hz, wall)]
    v = [(x, y, z) for x in (-hx, hx) for z, y in prof]
    n = len(prof)
    faces = []
    for i in range(1, n - 1):
        faces += [(0, i + 1, i), (n, n + i, n + i + 1)]
    for i in range(n):
        j = (i + 1) % n
        faces += [(i, j, n + j), (i, n + j, n + i)]
    m = trimesh.Trimesh(np.array(v), faces, process=True)
    trimesh.repair.fix_winding(m)
    if m.volume < 0:
        m.invert()
    return m


def roof_parts(spec):
    """Two slope slabs. Underside follows the wall-top line extended by the overhang, ridge along X."""
    hb, r = spec["house_body"], spec["roof"]
    half_w = hb["width_z"] / 2
    tan = math.tan(math.radians(r["pitch_deg"]))
    rise_t = r["thickness"] / math.cos(math.radians(r["pitch_deg"]))
    x = hb["length_x"] / 2 + r["overhang"]
    eave = half_w + r["overhang"]
    under = lambda z: hb["wall_height"] + (half_w - abs(z)) * tan
    slabs = []
    for sign in (1, -1):
        pts = [(xx, under(zz) + dy, zz) for xx in (-x, x) for zz in (0.0, sign * eave) for dy in (0.0, rise_t)]
        slabs.append(hexa(pts))
    ridge_top = under(0.0) + rise_t
    return slabs, ridge_top


def fence_parts(f, gate_x):
    hx, hz = f["size_x"] / 2, f["size_z"] / 2
    ps, pw, pt, pitch = f["post_section"] / 2, f["picket_width"] / 2, f["picket_thickness"] / 2, f["picket_pitch"]
    gate = f["gate_width"] / 2
    parts = [box(sx * hx - ps, sx * hx + ps, 0, f["height"], sz * hz - ps, sz * hz + ps) for sx in (-1, 1) for sz in (-1, 1)]
    rail_h, rail_t = 0.03, 0.015  # chosen rail section 0.06 x 0.03 m, not given in the request
    pickets = 0
    for sz in (-1, 1):  # front (+Z) and back (-Z) sides run along X
        n = round(2 * hx / pitch)
        for k in range(1, n):
            x = -hx + k * pitch
            if sz == 1 and abs(x - gate_x) < gate:
                continue
            parts.append(box(x - pw, x + pw, 0, f["height"], sz * hz - pt, sz * hz + pt))
            pickets += 1
        spans = [(-hx, gate_x - gate), (gate_x + gate, hx)] if sz == 1 else [(-hx, hx)]
        for y in f["rail_heights"]:
            for a, b in spans:
                parts.append(box(a, b, y - rail_h, y + rail_h, sz * hz - pt - rail_t, sz * hz - pt))
    for sx in (-1, 1):  # left and right sides run along Z
        n = round(2 * hz / pitch)
        for k in range(1, n):
            z = -hz + k * pitch
            parts.append(box(sx * hx - pt, sx * hx + pt, 0, f["height"], z - pw, z + pw))
            pickets += 1
        for y in f["rail_heights"]:
            parts.append(box(sx * hx - pt - rail_t, sx * hx - pt, y - rail_h, y + rail_h, -hz, hz))
    return parts, pickets


def build(spec):
    g, hb, ch = spec["ground"], spec["house_body"], spec["chimney"]
    hx, hz = hb["length_x"] / 2, hb["width_z"] / 2
    meshes = {"ground": box(-g["size_x"] / 2, g["size_x"] / 2, -g["thickness"], 0, -g["size_z"] / 2, g["size_z"] / 2),
              # gable top sits 0.05 m inside the 0.12 m roof slab so the print union has volume overlap, not a touching face
              "house_body": gable_body(hx, hz, hb["wall_height"] + 0.05,
                                       hb["wall_height"] + 0.05 + hz * math.tan(math.radians(spec["roof"]["pitch_deg"])))}
    roof_slabs, ridge_top = roof_parts(spec)
    meshes["roof"] = trimesh.util.concatenate(roof_slabs)
    top = ridge_top + ch["min_above_ridge"] + 0.1  # chosen 0.1 margin over the requested minimum
    cx = hx / 2 if ch["side"] == "right" else -hx / 2
    cz = -hz / 2 if ch["slope"] == "back" else hz / 2
    s = ch["section"] / 2
    meshes["chimney"] = box(cx - s, cx + s, hb["wall_height"] - 0.5, top, cz - s, cz + s)
    d = spec["door"]
    meshes["door"] = box(d["offset_x"] - d["width"] / 2, d["offset_x"] + d["width"] / 2, 0, d["height"], hz, hz + d["thickness"])
    for w in spec["windows"]:
        a, y0 = w["size"] / 2, w["sill"]
        if w["wall"] == "front":
            meshes[w["name"]] = box(w["offset"] - a, w["offset"] + a, y0, y0 + w["size"], hz, hz + w["thickness"])
        else:
            meshes[w["name"]] = box(-hx - w["thickness"], -hx, y0, y0 + w["size"], w["offset"] - a, w["offset"] + a)
    fence, pickets = fence_parts(spec["fence"], d["offset_x"])  # gate centred on the door
    meshes["fence"] = trimesh.util.concatenate(fence)
    pieces = {"fence": fence, "roof": roof_slabs}
    colors = {"ground": g["color"], "house_body": hb["color"], "roof": spec["roof"]["color"], "chimney": ch["color"],
              "door": d["color"], "fence": spec["fence"]["color"]}
    colors.update({w["name"]: w["color"] for w in spec["windows"]})
    return meshes, colors, {"ridge_top": ridge_top, "chimney_top": top, "pickets": pickets, "pieces": pieces}


def export_glb(meshes, colors, path):
    scene = trimesh.Scene()
    for name, mesh in meshes.items():
        m = mesh.copy()
        m.visual = trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(
            name=name, baseColorFactor=rgba(colors[name]), metallicFactor=0.0, roughnessFactor=1.0))
        scene.add_geometry(m, node_name=name, geom_name=name)
    path.write_bytes(scene.export(file_type="glb"))


def print_body(meshes, pieces):
    """1:100 scale in mm, parts thinner than 1 mm thickened to 1 mm, ground plate thickened to 2 mm, one union."""
    changes = []
    parts = []
    for name, mesh in meshes.items():
        for p in pieces.get(name, [mesh]):
            q = p.copy()
            q.apply_scale(10.0)  # 1 m at 1:100 is 10 mm
            lo, hi = q.bounds
            ext = hi - lo
            if name == "ground":
                q = box(lo[0], hi[0], hi[1] - 2.0, hi[1], lo[2], hi[2])
                changes.append("ground thickness 1.0 -> 2.0 mm (downwards)")
            elif name != "roof" and ext.min() < 1.0 - 1e-9:
                new_lo, new_hi = lo.copy(), hi.copy()
                for axis in range(3):
                    if ext[axis] < 1.0 - 1e-9:
                        c = (lo[axis] + hi[axis]) / 2
                        new_lo[axis], new_hi[axis] = c - 0.5, c + 0.5
                q = box(new_lo[0], new_hi[0], new_lo[1], new_hi[1], new_lo[2], new_hi[2])
                changes.append(f"{name} min feature {ext.min():.2f} -> 1.00 mm")
            parts.append(q)
    body = trimesh.boolean.union(parts, engine="manifold")
    summary = {}
    for c in changes:
        summary[c] = summary.get(c, 0) + 1
    return body, [f"{k} x{v}" for k, v in sorted(summary.items())]


def components(mesh):
    """Count edge-connected face groups with union-find (keeps scipy out of the environment)."""
    parent = np.arange(len(mesh.faces))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for f0, f1 in mesh.face_adjacency:
        r0, r1 = find(f0), find(f1)
        if r0 != r1:
            parent[r0] = r1
    return len({find(i) for i in range(len(parent))})


def readback(glb, stl, spec, facts):
    scene = trimesh.load(glb, force="scene")
    report = {"nodes": {}, "triangles_total": 0}
    for node in scene.graph.nodes_geometry:
        _, geom = scene.graph[node]
        mesh = scene.geometry[geom]
        mat = mesh.visual.material
        color = [int(round(c)) for c in np.asarray(mat.baseColorFactor)[:3]] if mat.baseColorFactor is not None else None
        report["nodes"][node] = {"zh_en": f"{NAMES_ZH.get(node, node)} {node}", "triangles": int(len(mesh.faces)),
                                 "watertight": bool(mesh.is_watertight),
                                 "bounds_m": [[round(float(v), 4) for v in row] for row in mesh.bounds],
                                 "base_color_rgb": color, "metallic": float(mat.metallicFactor)}
        report["triangles_total"] += int(len(mesh.faces))
    roof = scene.geometry["roof"]
    hb = spec["house_body"]
    # actual pitch from roof underside: eave underside point vs ridge underside point
    v = roof.vertices
    eave_z = v[:, 2].max()
    eave_low = v[np.isclose(v[:, 2], eave_z)][:, 1].min()
    ridge_low = v[np.isclose(v[:, 2], 0.0)][:, 1].min()
    pitch = math.degrees(math.atan2(ridge_low - eave_low, eave_z))
    ridge_top = float(roof.bounds[1][1])
    chim_top = float(scene.geometry["chimney"].bounds[1][1])
    body = trimesh.load(stl, force="mesh")
    report.update({"roof_pitch_deg": round(pitch, 3), "ridge_top_m": round(ridge_top, 4),
                   "chimney_above_ridge_m": round(chim_top - ridge_top, 4),
                   "print_stl": {"bounds_mm": [round(float(x), 3) for x in body.extents], "watertight": bool(body.is_watertight),
                                 "bodies": components(body), "triangles": int(len(body.faces)),
                                 "volume_mm3": round(float(body.volume), 1)},
                   "pickets": facts["pickets"], "wall_height_m": hb["wall_height"]})
    return report


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def main():
    ap = argparse.ArgumentParser(description="Named-part low-poly scene to GLB and print STL")
    ap.add_argument("--spec", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args()
    spec = json.loads(a.spec.read_text(encoding="utf-8"))
    out = a.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    meshes, colors, facts = build(spec)
    glb, stl = out / "cabin.glb", out / "cabin_print_1to100.stl"
    export_glb(meshes, colors, glb)
    body, changes = print_body(meshes, facts["pieces"])
    body.export(stl)
    report = readback(glb, stl, spec, facts)
    report["print_changes"] = changes
    r = spec["roof"]
    lo_p, hi_p = r["pitch_range_deg"]
    checks = {
        "all_named_nodes": sorted(report["nodes"]) == sorted(NAMES_ZH),
        "all_parts_watertight": all(n["watertight"] for n in report["nodes"].values()),
        "triangle_budget": report["triangles_total"] <= spec["triangle_budget"],
        "colors_match": all(report["nodes"][k]["base_color_rgb"] == rgba(c)[:3] for k, c in colors.items()),
        "non_metallic": all(n["metallic"] == 0.0 for n in report["nodes"].values()),
        "roof_pitch_in_range": lo_p <= report["roof_pitch_deg"] <= hi_p,
        "chimney_clears_ridge": report["chimney_above_ridge_m"] >= spec["chimney"]["min_above_ridge"],
        "print_single_watertight_body": report["print_stl"]["bodies"] == 1 and report["print_stl"]["watertight"],
        "print_plate_about_120x100": abs(report["print_stl"]["bounds_mm"][0] - 120) < 0.5 and abs(report["print_stl"]["bounds_mm"][2] - 100) < 0.5,
    }
    report["checks"] = checks
    report["status"] = "passed" if all(checks.values()) else "failed"
    report["not_produced"] = ["browser viewer", "36-frame turntable GIF"]
    report["outputs_sha256"] = {p.name: sha(p) for p in (glb, stl)}
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("status", "checks", "triangles_total", "roof_pitch_deg", "ridge_top_m",
                                             "chimney_above_ridge_m", "print_stl", "print_changes")}, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
