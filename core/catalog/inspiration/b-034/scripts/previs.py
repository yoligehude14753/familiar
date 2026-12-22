#!/usr/bin/env python3
"""把 scene.json（人物、道具、声音、机位、剪辑表的共同时间轴）渲染成连续排演视频和多机位预演剪辑，带临时声轨。
Run: "$PAM_PYTHON" previs.py --scene scene.json --out outputs/previs
Needs: Pillow（Familiar Core 虚拟环境自带）、ffmpeg。2D 侧视代理几何，每帧左下烧入帧号和机位码（预演常用的 burn-in），不是最终美术。
输出 rehearsal.mp4（wide 连续排演）、edit.mp4（按剪辑表切机位）、timeline.json（逐帧状态）；scene 不合理时 status=error 退出码 2。
"""
import argparse
import json
import math
import random
import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

from PIL import Image, ImageDraw

RATE = 48000
TOL = 0.03       # 交接时两只手、放下时手和桌面落点的允许偏差（米）
ARM = 0.9        # 手离身体中心最远距离（米）
BODY_W, BODY_H, PARCEL = 0.4, 1.7, 0.25
CAMERA_IDS = {"wide": 1, "close": 2}


def fail(msg):
    print(json.dumps({"status": "error", "error": msg}, ensure_ascii=False))
    sys.exit(2)


def lerp_keys(keys, t):
    # keys: [[t, body_x, hand_x, hand_y], ...]，按时间线性插值，首尾外保持
    if t <= keys[0][0]:
        return keys[0][1:]
    for a, b in zip(keys, keys[1:]):
        if a[0] <= t <= b[0]:
            u = 0 if b[0] == a[0] else (t - a[0]) / (b[0] - a[0])
            return [a[i] + (b[i] - a[i]) * u for i in (1, 2, 3)]
    return keys[-1][1:]


def holder_at(holders, t):
    cur = holders[0][1]
    for start, who in holders:
        if t + 1e-9 >= start:
            cur = who
    return cur


def load(path):
    try:
        s = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        fail(f"scene.json 读不了: {exc}")
    for key in ("fps", "duration", "space", "characters", "prop", "sounds", "cameras", "edit"):
        if key not in s:
            fail(f"scene.json 缺 {key}")
    if set(s["cameras"]) - set(CAMERA_IDS):
        fail("cameras 只支持 wide 和 close")
    for name, c in s["characters"].items():
        keys = c.get("keys") or []
        if len(keys) < 2 or any(len(k) != 4 for k in keys) or any(b[0] < a[0] for a, b in zip(keys, keys[1:])):
            fail(f"人物 {name} 的 keys 要至少 2 个、每个 [t, body_x, hand_x, hand_y]、时间递增")
        for k in keys:
            if abs(k[2] - k[1]) > ARM:
                fail(f"人物 {name} 在 {k[0]}s 手离身体 {abs(k[2] - k[1]):.2f}m，超过手臂长度 {ARM}m")
            if not 0 <= k[1] <= s["space"]["width_m"]:
                fail(f"人物 {name} 在 {k[0]}s 走出了空间")
    holders = s["prop"].get("holders") or []
    if not holders or holders[0][0] != 0:
        fail("prop.holders 要从 0 秒开始")
    edit = s["edit"]
    if not edit or edit[0][1] != 0 or abs(edit[-1][2] - s["duration"]) > 1e-9 or any(a[2] != b[1] for a, b in zip(edit, edit[1:])):
        fail("edit 要从 0 连续覆盖到 duration，每段 [机位, 开始, 结束]")
    for cam, _, _ in edit:
        if cam not in s["cameras"]:
            fail(f"edit 用了没定义的机位 {cam}")
    for snd in s["sounds"]:
        if not 0 <= snd["t"] < s["duration"] or snd.get("kind") not in ("contact", "thud", "voice"):
            fail(f"声音 {snd} 时间越界或 kind 不是 contact/thud/voice")
    return s


def prop_pos(s, t):
    hands = {n: lerp_keys(c["keys"], t) for n, c in s["characters"].items()}
    who = holder_at(s["prop"]["holders"], t)
    table = s["space"]["table"]
    if who == "table":
        return [table["x"], table["top"] + PARCEL / 2], who, hands
    if who == "both":
        pts = [hands[n][1:] for n in hands]
        return [sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)], who, hands
    if who not in hands:
        fail(f"prop.holders 里的 {who} 不是人物、both 或 table")
    return hands[who][1:], who, hands


def validate_contacts(s):
    table = s["space"]["table"]
    holders = s["prop"]["holders"]
    for i, (start, who) in enumerate(holders):
        end = holders[i + 1][0] if i + 1 < len(holders) else s["duration"]
        steps = max(2, int((end - start) * s["fps"]) + 1)
        for j in range(steps):
            t = start + (end - start) * j / (steps - 1)
            hands = {n: lerp_keys(c["keys"], t)[1:] for n, c in s["characters"].items()}
            if who == "both":
                (ax, ay), (bx, by) = list(hands.values())[:2]
                if math.dist((ax, ay), (bx, by)) > TOL:
                    fail(f"{t:.2f}s 两人都拿着道具，但两只手相距 {math.dist((ax, ay), (bx, by)):.2f}m，道具会被拉开")
        if i > 0:
            before, _, _ = prop_pos(s, start - 1e-6)
            after, _, _ = prop_pos(s, start)
            if math.dist(before, after) > TOL:
                fail(f"{start}s 道具从 {holders[i - 1][1]} 换到 {who} 时跳了 {math.dist(before, after):.2f}m，交接点不重合")
        if who == "table" and i > 0:
            prev = holders[i - 1][1]
            hand = lerp_keys(s["characters"][prev]["keys"], start)[1:] if prev in s["characters"] else None
            spot = (table["x"], table["top"] + PARCEL / 2)
            if hand and math.dist(hand, spot) > TOL:
                fail(f"{start}s 放到桌上时 {prev} 的手离落点 {math.dist(hand, spot):.2f}m")


def to_px(cam, size, x, y):
    w = cam["width_m"]
    h = w * size[1] / size[0]
    cx, cy = cam["center"]
    return (x - cx + w / 2) / w * size[0], (cy + h / 2 - y) / h * size[1]


def hexrgb(v):
    v = v.lstrip("#")
    return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))


def draw(s, cam_name, t, frame):
    size = tuple(s.get("size", [640, 360]))
    cam = s["cameras"][cam_name]
    scale = size[0] / cam["width_m"]
    img = Image.new("RGB", size, (236, 236, 232))
    d = ImageDraw.Draw(img)
    fx, fy = to_px(cam, size, 0, 0)
    if fy < size[1]:
        d.rectangle([0, max(0, fy), size[0], size[1]], fill=(200, 196, 188))
    table = s["space"]["table"]
    tx0, ty0 = to_px(cam, size, table["x"] - 0.4, table["top"])
    tx1, ty1 = to_px(cam, size, table["x"] + 0.4, 0)
    d.rectangle([tx0, ty0, tx1, ty1], fill=(150, 120, 90))
    pos, _, hands = prop_pos(s, t)
    for name, c in s["characters"].items():
        body_x, hand_x, hand_y = hands[name]
        color = hexrgb(c.get("color", "#3b6fd8"))
        x0, y0 = to_px(cam, size, body_x - BODY_W / 2, BODY_H - 0.25)
        x1, y1 = to_px(cam, size, body_x + BODY_W / 2, 0)
        d.rounded_rectangle([x0, y0, x1, y1], radius=max(2, int(0.1 * scale)), fill=color)
        hx, hy = to_px(cam, size, body_x, BODY_H - 0.12)
        r = 0.13 * scale
        d.ellipse([hx - r, hy - r, hx + r, hy + r], fill=color)
        sx, sy = to_px(cam, size, body_x, 1.35)
        px, py = to_px(cam, size, hand_x, hand_y)
        d.line([sx, sy, px, py], fill=(40, 40, 40), width=max(2, int(0.05 * scale)))
        d.text((x0, y1 + 4), c.get("tag") or name.encode("ascii", "replace").decode()[:3], fill=(30, 30, 30))  # 默认字体没有中文，用 tag
    px0, py0 = to_px(cam, size, pos[0] - PARCEL / 2, pos[1] + PARCEL / 2)
    px1, py1 = to_px(cam, size, pos[0] + PARCEL / 2, pos[1] - PARCEL / 2)
    d.rectangle([px0, py0, px1, py1], fill=hexrgb(s["prop"].get("color", "#ff7a00")))
    # burn-in：12 位帧号 + 4 位机位码，每格 8×8，白=1 黑=0；旁边写可读的时码
    code = (frame << 4) | CAMERA_IDS[cam_name]
    for bit in range(16):
        on = (code >> (15 - bit)) & 1
        d.rectangle([4 + bit * 8, size[1] - 12, 11 + bit * 8, size[1] - 5], fill=(255, 255, 255) if on else (0, 0, 0))
    d.text((140, size[1] - 16), f"{cam_name} F{frame:04d} {t:5.2f}s", fill=(20, 20, 20))
    return img


def tone(buf, t0, dur, fn):
    start = int(t0 * RATE)
    for i in range(int(dur * RATE)):
        if start + i < len(buf):
            buf[start + i] += fn(i / RATE)


def sound_track(s, path):
    n = int(round(s["duration"] * RATE))
    buf = [0.0] * n
    rng = random.Random(34)
    for snd in s["sounds"]:
        if snd["kind"] == "contact":   # 纸箱被抓住的沙沙声：40 ms 噪声
            tone(buf, snd["t"], 0.04, lambda u: 0.6 * (rng.random() * 2 - 1) * (1 - u / 0.04))
        elif snd["kind"] == "thud":    # 放到桌上：80 Hz 衰减
            tone(buf, snd["t"], 0.15, lambda u: 0.8 * math.sin(2 * math.pi * 80 * u) * math.exp(-u * 25))
        else:                          # 临时对白占位：两个音节的哼声，不是真人声
            tone(buf, snd["t"], 0.12, lambda u: 0.5 * math.sin(2 * math.pi * 220 * u))
            tone(buf, snd["t"] + 0.16, 0.12, lambda u: 0.5 * math.sin(2 * math.pi * 262 * u))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"".join(struct.pack("<h", int(max(-1, min(1, v)) * 32767)) for v in buf))


def encode(frames, s, audio, out):
    size = tuple(s.get("size", [640, 360]))
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{size[0]}x{size[1]}",
           "-r", str(s["fps"]), "-i", "-", "-i", str(audio), "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "192k", "-shortest", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for img in frames:
        proc.stdin.write(img.tobytes())
    proc.stdin.close()
    if proc.wait():
        fail("ffmpeg 编码失败")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scene", required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    s = load(a.scene)
    validate_contacts(s)
    a.out.mkdir(parents=True, exist_ok=True)
    n = int(round(s["duration"] * s["fps"]))
    times = [f / s["fps"] for f in range(n)]
    timeline = []
    for f, t in enumerate(times):
        pos, who, hands = prop_pos(s, t)
        shot = next(c for c, t0, t1 in s["edit"] if t0 <= t + 1e-9 < t1 or (t1 == s["duration"] and t >= t0))
        timeline.append({"frame": f, "t": round(t, 4), "prop": [round(v, 4) for v in pos], "holder": who, "edit_camera": shot,
                         "characters": {k: [round(v, 4) for v in h] for k, h in hands.items()}})
    with tempfile.TemporaryDirectory(prefix="b034-") as tmp:
        wav = Path(tmp) / "temp-sound.wav"
        sound_track(s, wav)
        encode((draw(s, "wide", t, f) for f, t in enumerate(times)), s, wav, a.out / "rehearsal.mp4")
        encode((draw(s, timeline[f]["edit_camera"], t, f) for f, t in enumerate(times)), s, wav, a.out / "edit.mp4")
    # 给 check_playback.py 的期望：由 scene 推出逐帧机位和声音时点，rehearsal 全程 wide
    shots = [[c, round(t0 * s["fps"]), round(t1 * s["fps"])] for c, t0, t1 in s["edit"]]
    base = {"fps": s["fps"], "frames": n, "size": list(s.get("size", [640, 360])), "cameras": s["cameras"], "sounds": s["sounds"],
            "sync": s.get("sync", {"contact": "contact", "placed": "thud"})}
    for name, sh in (("rehearsal", [["wide", 0, n]]), ("edit", shots)):
        (a.out / f"{name}.expect.json").write_text(json.dumps({**base, "shots": sh}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (a.out / "timeline.json").write_text(json.dumps({"fps": s["fps"], "frames": timeline}, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"status": "ok", "frames": n, "fps": s["fps"], "outputs": ["rehearsal.mp4", "edit.mp4", "timeline.json"],
                      "cuts": [e[1] for e in s["edit"][1:]]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
