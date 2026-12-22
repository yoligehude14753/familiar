# 干什么：生成夹在桌边、挂头戴耳机的挂钩（C 形夹 + J 形钩）参数化 STL，改桌板厚度就能重出。
# 怎么跑：python headphone_hook.py [--desk 25] [--fit -0.4] [--out hook_t25.stl]
# 需要什么：Python 3 + numpy + trimesh（不需要 OpenSCAD、shapely、Blender）。
#
# 侧视坐标（单位 mm）：x 向桌外为正，桌板外侧边在 x=0；y 向上，y=0 是桌板下沿。
# 导出的 STL 已是打印摆放：侧面轮廓贴床（XY 平面），沿 Z 挤出 part_width，平放直接打。

import argparse
import math
import sys

import numpy as np
import trimesh

# ---------------- 参数（改这里，或用命令行覆盖） ----------------
desk_thickness = 25.0   # 桌板名义厚度 mm。request.md 三处实测 24.8 / 25.0 / 25.1，按 25 算
clamp_fit = -0.4        # 夹口配合余量 mm，夹口内宽 = desk_thickness + clamp_fit。
                        # 负值 = 过盈夹紧。参考经验值：Sovol 公差指南压配每边 0.05~0.15mm，
                        # 合计 -0.2 起；但最薄处 24.8，-0.2 时夹口刚好 24.8 夹不紧，故取 -0.4，
                        # 对 24.8~25.1 过盈 0.2~0.5mm，靠 PETG 臂弹性张开。经验值，非实测。
wall = 4.2              # 壁厚 mm = 10 × 0.42mm 线宽，受力件 ≥ 3mm
part_width = 30.0       # 零件宽度（挤出方向）mm，自定值：头梁宽 42，30 足够托住且省料
top_arm_len = 35.0      # 桌面上那段臂从桌边往里的长度 mm，自定值，< 60 不顶显示器底座
bottom_arm_len = 25.0   # 桌下那段臂从桌边往里的长度 mm，自定值，只需抵住桌板下表面
hook_inner_width = 32.0 # 钩子内宽 mm = 头梁厚 28 + 4 余量，耳机从上方挂入
hook_drop = 38.0        # 钩底外表面到桌板下沿的距离 mm，≤ 40（抽屉滑轨限高）留 2mm
lip_height = 12.0       # 钩子末端上翘高度 mm（从钩底内表面算起），自定值，挡住头梁
fillet_r = 2.5          # 受力内角圆角半径 mm，≥ wall/2 = 2.1
chamfer = 1.5           # 夹口两臂末端内侧导入斜角 mm（45°），方便手推进去，自定值
arc_segments = 12       # 每个圆角的采样段数，只影响网格精细度
# ------------------------------------------------------------------

PARAM_NAMES = ["desk_thickness", "clamp_fit", "wall", "part_width", "top_arm_len",
               "bottom_arm_len", "hook_inner_width", "hook_drop", "lip_height",
               "fillet_r", "chamfer", "arc_segments"]


def default_params():
    g = globals()
    return {k: g[k] for k in PARAM_NAMES}


def _fillet(prev, corner, nxt, r, n):
    """在 corner 处用半径 r 的切圆弧替代尖角，返回弧上的点（从 prev 侧到 nxt 侧）。"""
    p0, c, p1 = (np.asarray(v, float) for v in (prev, corner, nxt))
    u0 = (p0 - c) / np.linalg.norm(p0 - c)
    u1 = (p1 - c) / np.linalg.norm(p1 - c)
    theta = math.acos(np.clip(np.dot(u0, u1), -1, 1))   # 两条边夹角
    t = r / math.tan(theta / 2)                          # 切点到角点距离
    bis = (u0 + u1) / np.linalg.norm(u0 + u1)
    center = c + bis * (r / math.sin(theta / 2))
    a0, a1 = c + u0 * t, c + u1 * t
    ang0 = math.atan2(*(a0 - center)[::-1])
    ang1 = math.atan2(*(a1 - center)[::-1])
    d = (ang1 - ang0 + math.pi) % (2 * math.pi) - math.pi  # 走短弧
    return [center + r * np.array([math.cos(ang0 + d * i / n), math.sin(ang0 + d * i / n)])
            for i in range(n + 1)]


def profile(p):
    """侧面轮廓，逆时针闭合多边形 (N,2)。"""
    w, g = p["wall"], p["desk_thickness"] + p["clamp_fit"]
    W, D, L = p["hook_inner_width"], p["hook_drop"], p["lip_height"]
    c, r, n = p["chamfer"], p["fillet_r"], p["arc_segments"]
    ro = r + w  # 内角对面的外角用同心圆角，壁厚保持均匀
    # (x, y, 圆角半径)。0 = 尖角
    pts = [
        (-p["top_arm_len"], g, 0),             # 上臂末端下沿（导入斜角起点在后面插）
        (0, g, r),                             # 夹口内角（上）
        (0, 0, r),                             # 夹口内角（下）
        (-p["bottom_arm_len"], 0, 0),          # 下臂末端上沿
        (-p["bottom_arm_len"], -w, 0),         # 下臂末端下沿
        (0, -w, r),                            # 下臂根部下侧内角（凹，悬臂受弯处）
        (0, -D, ro),                           # 钩底外角（凸）
        (w + W + w, -D, ro),                   # 钩底外角（凸，外侧）
        (w + W + w, -D + w + L, 0),            # 上翘末端外上角
        (w + W, -D + w + L, 0),                # 上翘末端内上角
        (w + W, -D + w, r),                    # 钩槽内角（外侧）
        (w, -D + w, r),                        # 钩槽内角（脊柱侧）
        (w, g + w, ro),                        # 脊柱顶外角（凸）
        (-p["top_arm_len"], g + w, 0),         # 上臂末端上沿
    ]
    out = []
    N = len(pts)
    for i, (x, y, rad) in enumerate(pts):
        if rad > 0:
            prev = pts[i - 1][:2]
            nxt = pts[(i + 1) % N][:2]
            out.extend(_fillet(prev, (x, y), nxt, rad, n))
        else:
            out.append(np.array([x, y], float))
    # 导入斜角：上臂末端下沿、下臂末端上沿各切 45°
    poly = [np.asarray(v) for v in out]
    tlx, blx = -p["top_arm_len"], -p["bottom_arm_len"]
    res = []
    for v in poly:
        if np.allclose(v, (tlx, g)):
            res += [np.array([tlx, g + c]), np.array([tlx + c, g])]
        elif np.allclose(v, (blx, 0)):
            res += [np.array([blx + c, 0.0]), np.array([blx, -c])]
        else:
            res.append(v)
    P = np.array(res)
    # 去掉相邻重复点
    keep = np.r_[True, np.linalg.norm(np.diff(P, axis=0), axis=1) > 1e-9]
    P = P[keep]
    if np.linalg.norm(P[0] - P[-1]) < 1e-9:
        P = P[:-1]
    area = 0.5 * np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1])
    return P if area > 0 else P[::-1]


def _triangulate(P):
    """耳切法三角化简单多边形（逆时针），返回三角形顶点索引。"""
    idx = list(range(len(P)))
    tris = []

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    guard = 0
    while len(idx) > 3 and guard < 100000:
        guard += 1
        found = False
        for k in range(len(idx)):
            i0, i1, i2 = idx[k - 1], idx[k], idx[(k + 1) % len(idx)]
            a, b, c = P[i0], P[i1], P[i2]
            if cross(a, b, c) <= 1e-12:      # 凹或共线，不是耳
                continue
            inside = False
            for j in idx:
                if j in (i0, i1, i2):
                    continue
                q = P[j]
                if cross(a, b, q) >= -1e-12 and cross(b, c, q) >= -1e-12 and cross(c, a, q) >= -1e-12:
                    inside = True
                    break
            if inside:
                continue
            tris.append((i0, i1, i2))
            idx.pop(k)
            found = True
            break
        if not found:
            raise RuntimeError("三角化失败：轮廓可能自交")
    tris.append(tuple(idx))
    return np.array(tris)


def build(p=None):
    """按参数生成网格，返回 (trimesh.Trimesh, 侧面轮廓)。"""
    p = {**default_params(), **(p or {})}
    P = profile(p)
    n = len(P)
    T = _triangulate(P)
    h = p["part_width"]
    verts = np.vstack([np.c_[P, np.zeros(n)], np.c_[P, np.full(n, h)]])
    faces = [T[:, ::-1], T + n]                      # 底面朝下、顶面朝上
    i = np.arange(n)
    j = (i + 1) % n
    faces.append(np.c_[i, j, j + n])                 # 侧面：逆时针轮廓的外法向
    faces.append(np.c_[i, j + n, i + n])
    mesh = trimesh.Trimesh(verts, np.vstack(faces), process=True)
    trimesh.repair.fix_normals(mesh)
    return mesh, P


def main(argv=None):
    ap = argparse.ArgumentParser(description="桌边耳机挂钩参数化 STL")
    ap.add_argument("--desk", type=float, default=desk_thickness, help="桌板厚度 mm，默认 25")
    ap.add_argument("--fit", type=float, default=clamp_fit, help="夹口配合余量 mm，默认 -0.4")
    ap.add_argument("--out", default=None, help="输出 STL 路径，默认 hook_t<厚度>.stl")
    a = ap.parse_args(argv)
    mesh, _ = build({"desk_thickness": a.desk, "clamp_fit": a.fit})
    out = a.out or f"hook_t{a.desk:g}.stl"
    mesh.export(out)
    ext = mesh.extents
    print(f"{out}: 夹口内宽 {a.desk + a.fit:.2f}mm，包围盒 {ext[0]:.1f}×{ext[1]:.1f}×{ext[2]:.1f}mm，"
          f"体积 {mesh.volume / 1000:.2f}cm³，闭合 {mesh.is_watertight}")


if __name__ == "__main__":
    sys.exit(main())
