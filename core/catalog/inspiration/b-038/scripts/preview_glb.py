# Flat-shaded painter's-algorithm preview of a GLB, read back from disk, for a quick visual check.
# Run: uv run --no-project --with numpy==2.1.3 --with trimesh==4.5.3 --with pillow==11.0.0 python -I scripts/preview_glb.py IN.glb OUT.png
# CPU only, no GPU or browser. Not a substitute for an interactive viewer.
import math
import sys

import numpy as np
import trimesh
from PIL import Image, ImageDraw


def main(src, dst, yaw=35.0, pitch=28.0, size=900):
    scene = trimesh.load(src, force="scene")
    tris, cols = [], []
    for node in scene.graph.nodes_geometry:
        tf, geom = scene.graph[node]
        mesh = scene.geometry[geom].copy()
        mesh.apply_transform(tf)
        c = np.asarray(mesh.visual.material.baseColorFactor[:3], float)
        v, f = trimesh.remesh.subdivide_to_size(mesh.vertices, mesh.faces, max_edge=0.25)
        mesh = trimesh.Trimesh(v, f, process=False)  # small triangles make painter sorting reliable
        tris.append(mesh.triangles)
        cols.append(np.repeat(c[None], len(mesh.faces), 0))
    tri, col = np.vstack(tris), np.vstack(cols)
    y, p = math.radians(yaw), math.radians(pitch)
    ry = np.array([[math.cos(y), 0, math.sin(y)], [0, 1, 0], [-math.sin(y), 0, math.cos(y)]])
    rx = np.array([[1, 0, 0], [0, math.cos(p), -math.sin(p)], [0, math.sin(p), math.cos(p)]])
    v = tri @ (rx @ ry).T
    n = np.cross(v[:, 1] - v[:, 0], v[:, 2] - v[:, 0])
    n = n / (np.linalg.norm(n, axis=1, keepdims=True) + 1e-12)
    light = np.array([0.4, 0.8, 0.45]) / np.linalg.norm([0.4, 0.8, 0.45])
    with np.errstate(all="ignore"):  # numpy on macOS Accelerate can flag spurious matmul FP warnings
        shade = np.nan_to_num(0.45 + 0.55 * np.abs(n @ light), nan=1.0)
    xy = v[:, :, :2]
    lo, hi = xy.reshape(-1, 2).min(0), xy.reshape(-1, 2).max(0)
    scale = 0.9 * size / (hi - lo).max()
    img = Image.new("RGB", (size, int(size * 0.75)), "white")
    draw = ImageDraw.Draw(img)
    for i in np.argsort(v[:, :, 2].mean(1)):
        pts = [((q[0] - lo[0]) * scale + 0.05 * size, img.height - ((q[1] - lo[1]) * scale + 0.08 * size)) for q in xy[i]]
        c = tuple(int(min(255, x * shade[i])) for x in col[i])
        draw.polygon(pts, fill=c)
    img.save(dst)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
