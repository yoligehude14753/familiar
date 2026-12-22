#!/usr/bin/env python3
"""连续播放验收：逐帧解码出片，读烧入帧号查丢帧/重复/机位切点，跟踪道具查跨帧和跨机位连续，再把声轨起音和画面事件对齐。
Run: "$PAM_PYTHON" check_playback.py --video outputs/previs/edit.mp4 --expect expect.json [--report outputs/previs/edit-check.json]
Needs: ffmpeg/ffprobe。只看视频文件本身，不读渲染脚本写的 timeline.json。
expect.json：{"fps", "frames", "size", "cameras": {名: {center, width_m}}, "shots": [[机位, 首帧, 末帧+1]],
              "sounds": [{"kind", "t"}], "sync": {"contact": 声音kind, "placed": 声音kind}}
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

RATE = 48000
CAMERA_IDS = {1: "wide", 2: "close"}


def probe(video):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,nb_read_frames,r_frame_rate,duration",
                          "-count_frames", "-of", "json", str(video)], capture_output=True, text=True, check=True, encoding="utf-8", errors="replace").stdout
    return json.loads(out)["streams"]


def frames(video, size):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True).stdout
    step = size[0] * size[1] * 3
    return [raw[i:i + step] for i in range(0, len(raw) - step + 1, step)]


def pixel(buf, size, x, y):
    i = (int(y) * size[0] + int(x)) * 3
    return buf[i], buf[i + 1], buf[i + 2]


def burn_in(buf, size):
    code = 0
    for bit in range(16):
        r, g, b = pixel(buf, size, 4 + bit * 8 + 3.5, size[1] - 8.5)
        code = (code << 1) | (1 if (r + g + b) / 3 > 128 else 0)
    return code >> 4, CAMERA_IDS.get(code & 15, f"未知{code & 15}")


def parcel(buf, size):
    xs = ys = n = 0
    for y in range(0, size[1] - 20, 2):
        row = y * size[0] * 3
        for x in range(0, size[0], 2):
            r, g, b = buf[row + x * 3], buf[row + x * 3 + 1], buf[row + x * 3 + 2]
            if r > 200 and 80 < g < 170 and b < 80:
                xs, ys, n = xs + x, ys + y, n + 1
    return (xs / n, ys / n) if n >= 6 else None


def to_world(cam, size, px, py):
    w = cam["width_m"]
    h = w * size[1] / size[0]
    cx, cy = cam["center"]
    return px / size[0] * w + cx - w / 2, cy + h / 2 - py / size[1] * h


def onsets(video):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vn", "-f", "s16le", "-ac", "1", "-ar", str(RATE), "-"],
                         capture_output=True, check=True).stdout
    win = RATE // 200  # 5 ms
    samples = memoryview(raw).cast("h")
    energy = [sum(abs(v) for v in samples[i:i + win]) / win / 32768 for i in range(0, len(samples) - win, win)]
    found = []
    for i, e in enumerate(energy):
        if e > 0.05 and max(energy[max(0, i - 30):i] or [0]) < 0.02:
            found.append(round(i * win / RATE, 4))
    return found, len(samples) / RATE


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", type=Path, required=True)
    ap.add_argument("--expect", type=Path, required=True)
    ap.add_argument("--report", type=Path)
    a = ap.parse_args()
    ex = json.loads(a.expect.read_text(encoding="utf-8"))
    fps, size, frame_s = ex["fps"], ex["size"], 1 / ex["fps"]
    checks, detail = {}, {}
    streams = {s["codec_type"]: s for s in probe(a.video)}
    checks["has_video_and_audio"] = "video" in streams and "audio" in streams
    imgs = frames(a.video, size)
    codes = [burn_in(b, size) for b in imgs]
    idx = [c[0] for c in codes]
    checks["frame_count"] = len(imgs) == ex["frames"]
    checks["no_dropped_or_repeated_frames"] = idx == list(range(len(imgs)))
    detail["frame_gaps"] = [[i, a2, b2] for i, (a2, b2) in enumerate(zip(idx, idx[1:])) if b2 != a2 + 1][:10]
    want = [cam for cam, f0, f1 in ex["shots"] for _ in range(f0, f1)]
    got = [c[1] for c in codes]
    checks["camera_per_frame_matches_edit"] = got == want
    detail["cuts_seen"] = [i for i in range(1, len(got)) if got[i] != got[i - 1]]

    world = []
    for b, (_, cam) in zip(imgs, codes):
        p = parcel(b, size)
        world.append(to_world(ex["cameras"][cam], size, *p) if p and cam in ex["cameras"] else None)
    checks["prop_visible_every_frame"] = all(w is not None for w in world)
    steps = [((w2[0] - w1[0]) ** 2 + (w2[1] - w1[1]) ** 2) ** 0.5 if w1 and w2 else 99 for w1, w2 in zip(world, world[1:])]
    cut_steps = [round(steps[c - 1], 3) for c in detail["cuts_seen"] if 0 < c <= len(steps)]
    checks["prop_moves_continuously"] = bool(steps) and max(steps) <= 0.12  # 每帧不超过 0.12 m（约 2.9 m/s）
    checks["prop_continuous_across_cuts"] = all(s <= 0.12 for s in cut_steps)
    detail["max_prop_step_m"] = round(max(steps), 3) if steps else None
    detail["prop_step_at_cuts_m"] = cut_steps

    still = [s < 0.004 for s in steps]
    runs, start = [], None
    for i, st in enumerate(still + [False]):
        if st and start is None:
            start = i
        elif not st and start is not None:
            if i - start >= 4:
                runs.append([start, i])
            start = None
    moving_before = lambda f: any(not s for s in still[:f])
    hold = next((r for r in runs if moving_before(r[0])), None)
    placed = runs[-1] if runs and runs[-1][1] >= len(still) and moving_before(runs[-1][0]) else None
    visual = {"contact": hold[0] * frame_s if hold else None, "placed": placed[0] * frame_s if placed else None}
    detail["visual_events_s"] = {k: (round(v, 4) if v is not None else None) for k, v in visual.items()}

    heard, audio_len = onsets(a.video)
    detail["audio_onsets_s"] = heard
    checks["audio_length_matches_video"] = abs(audio_len - len(imgs) * frame_s) <= frame_s
    matched = []
    for snd in ex["sounds"]:
        near = min(heard, key=lambda h: abs(h - snd["t"])) if heard else None
        matched.append({**snd, "heard": near, "offset_ms": None if near is None else round((near - snd["t"]) * 1000, 1)})
    detail["sounds"] = matched
    checks["every_sound_at_its_time"] = all(m["heard"] is not None and abs(m["offset_ms"]) <= frame_s * 1000 for m in matched)
    checks["no_extra_sounds"] = len(heard) == len(ex["sounds"])
    sync = {}
    for event, kind in ex["sync"].items():
        snd = next((m for m in matched if m["kind"] == kind), None)
        v = visual.get(event)
        sync[event] = None if v is None or not snd or snd["heard"] is None else round((snd["heard"] - v) * 1000, 1)
    detail["av_offset_ms"] = sync
    checks["picture_and_sound_in_sync"] = all(v is not None and abs(v) <= frame_s * 1000 for v in sync.values())
    ok = all(checks.values())
    report = {"status": "ok" if ok else "failed", "video": a.video.name, "frames": len(imgs), "fps": fps, "checks": checks, "detail": detail}
    if a.report:
        a.report.parent.mkdir(parents=True, exist_ok=True)
        a.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], **{k: v for k, v in checks.items() if not v}, "av_offset_ms": sync,
                      "cuts_seen": detail["cuts_seen"]}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
