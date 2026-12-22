# Read an exported hook STL back and measure key dimensions with rays on the mesh itself.
# Run: uv run --no-project --with numpy==2.1.3 --with trimesh==4.5.3 python -I measure_hook.py MODEL.stl
# Needs numpy and trimesh only. Probe positions use the request geometry, values come from the mesh.
import json
import sys

import numpy as np
import trimesh


def ray_hits(mesh, origin, direction):
    """Moller-Trumbore against every triangle, returns sorted unique hit distances."""
    o = np.asarray(origin, float)
    d = np.asarray(direction, float)
    d = d / np.linalg.norm(d)
    tri = mesh.triangles
    v0, e1, e2 = tri[:, 0], tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
    pv = np.cross(d, e2)
    det = np.einsum("ij,ij->i", e1, pv)
    ok = np.abs(det) > 1e-12
    inv = np.where(ok, 1.0 / np.where(ok, det, 1), 0)
    tv = o - v0
    u = np.einsum("ij,ij->i", tv, pv) * inv
    qv = np.cross(tv, e1)
    v = (qv @ d) * inv
    t = np.einsum("ij,ij->i", e2, qv) * inv
    m = ok & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9) & (t > 0)
    return np.unique(np.round(t[m], 6))


def measure(path):
    mesh = trimesh.load(path, force="mesh")
    lo, hi = mesh.bounds
    zc = (lo[2] + hi[2]) / 2
    top = hi[1] + 10
    # Vertical ray through both clamp arms, away from fillets and lead-in chamfers.
    ys = top - ray_hits(mesh, (-12.0, top, zc), (0, -1, 0))
    if len(ys) != 4:
        raise RuntimeError(f"clamp probe expected 4 surfaces, got {len(ys)}")
    gap_top, desk_bottom = ys[1], ys[2]
    # Horizontal ray through the hook trough, 6 mm above its floor.
    x0 = lo[0] - 10
    floor_y = lo[1] + (ys[2] - ys[3])
    xs = x0 + ray_hits(mesh, (x0, floor_y + 6.0, zc), (1, 0, 0))
    if len(xs) != 4:
        raise RuntimeError(f"hook probe expected 4 surfaces, got {len(xs)}")
    vx, vy = mesh.vertices[:, 0], mesh.vertices[:, 1]
    return {
        "model": str(path),
        "faces": int(len(mesh.faces)),
        "watertight": bool(mesh.is_watertight),
        "winding_consistent": bool(mesh.is_winding_consistent),
        "volume_mm3": round(float(mesh.volume), 3),
        "bounds_mm": [round(float(v), 3) for v in mesh.extents],
        "clamp_opening_mm": round(float(gap_top - desk_bottom), 3),
        "top_arm_wall_mm": round(float(ys[0] - ys[1]), 3),
        "bottom_arm_wall_mm": round(float(ys[2] - ys[3]), 3),
        "hook_inner_width_mm": round(float(xs[2] - xs[1]), 3),
        "depth_below_desk_mm": round(float(desk_bottom - vy.min()), 3),
        "top_arm_length_mm": round(float(xs[0] - vx[vy > gap_top - 1e-6].min()), 3),
    }


if __name__ == "__main__":
    print(json.dumps(measure(sys.argv[1]), ensure_ascii=False, indent=2))
