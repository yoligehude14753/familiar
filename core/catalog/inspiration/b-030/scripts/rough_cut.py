"""Turn a reviewed edit plan into a traceable timeline and an ffmpeg edit graph, then verify it.

Run: python3 -I scripts/rough_cut.py plan   PLAN.json --out-dir DIR
     python3 -I scripts/rough_cut.py verify PLAN.json --out-dir DIR [--font FONT]
     python3 -I scripts/rough_cut.py render PLAN.json --out-dir DIR --output OUT.mp4 [--font FONT]
plan writes cut-list.csv, timeline.json, edit.edl and speech windows found by silencedetect.
verify runs the full edit graph through the ffmpeg null muxer, grabs one still per segment, writes the
BGM stem as WAV and checks bounds, crops, frames, ducking and black frames, without encoding video.
render encodes the final H.264/AAC file with the same graph.
Both first cut every segment on its own into a temporary intermediate, so only one source decoder is open at a
time, and every ffmpeg call runs with THREADS threads: ffmpeg otherwise starts threads per CPU core and per input,
which on a many-core host exceeds the memory and task limits commands run under. render writes OUT.mp4 only when
the encode and its check succeed; a failed run leaves no file behind.
Needs: ffmpeg and ffprobe on PATH, Pillow for captions and frame checks, a CJK font (macOS STHeiti by default).
"""
from __future__ import annotations

import argparse
import array
import csv
import hashlib
import json
import math
import re
import subprocess
import tempfile
import wave
from pathlib import Path

FONTS = ["/System/Library/Fonts/STHeiti Medium.ttc", "/System/Library/Fonts/Hiragino Sans GB.ttc",
         "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"]


THREADS = "2"  # per decoder, filter graph and encoder
FFMPEG = ["ffmpeg", "-hide_banner", "-nostdin", "-filter_threads", THREADS, "-filter_complex_threads", THREADS]


def run(cmd):
    """Run a command; on failure raise with the tool's own error text, and say so when it was killed."""
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode in (-9, 137):
        raise RuntimeError(f"{cmd[0]} was killed (exit {proc.returncode}), most likely by the memory limit: {proc.stderr[-1500:]}")
    if proc.returncode:
        raise RuntimeError(f"{cmd[0]} failed (exit {proc.returncode}): {proc.stderr[-3000:]}")
    return proc


def fps_passthrough():
    """Option that writes selected frames as they come: -fps_mode since ffmpeg 5.1, -vsync before."""
    return "-fps_mode" if "-fps_mode" in subprocess.run(["ffmpeg", "-hide_banner", "-h", "full"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout else "-vsync"


def probe(path):
    data = json.loads(run(["ffprobe", "-v", "error", "-show_entries",
                           "stream=codec_type,width,height,r_frame_rate:format=duration", "-of", "json", str(path)]).stdout)
    video = next(s for s in data["streams"] if s["codec_type"] == "video")
    num, den = video["r_frame_rate"].split("/")
    return {"width": video["width"], "height": video["height"], "fps": round(int(num) / int(den), 3),
            "duration": float(data["format"]["duration"]),
            "has_audio": any(s["codec_type"] == "audio" for s in data["streams"]),
            "audio_streams": sum(s["codec_type"] == "audio" for s in data["streams"])}


def speech_windows(path, threshold="-30dB", min_silence=0.3):
    """Return non-silent ranges [start, end] of the source audio using ffmpeg silencedetect."""
    log = run([*FFMPEG, "-nostats", "-threads", THREADS, "-i", str(path), "-vn", "-af",
               f"silencedetect=n={threshold}:d={min_silence}", "-f", "null", "-"]).stderr
    duration = probe(path)["duration"]
    starts = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", log)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", log)]
    voiced, cursor = [], 0.0
    for s, e in zip(starts, ends + [duration] * (len(starts) - len(ends))):
        if s - cursor > 0.05:
            voiced.append([round(cursor, 3), round(s, 3)])
        cursor = e
    if duration - cursor > 0.05:
        voiced.append([round(cursor, 3), round(duration, 3)])
    merged = []
    for lo, hi in voiced:  # pauses shorter than 0.5 s are commas inside one sentence
        if merged and lo - merged[-1][1] < 0.5:
            merged[-1][1] = hi
        else:
            merged.append([lo, hi])
    return merged


def crop_for(info, subject_x, canvas):
    """Even-width 9:16 crop centred on subject_x for landscape sources, None for portrait sources."""
    target = canvas["width"] / canvas["height"]
    if info["width"] / info["height"] <= target + 1e-6:
        return None
    width = int(round(info["height"] * target / 2)) * 2
    left = int(round(subject_x * info["width"] - width / 2))
    left = max(0, min(info["width"] - width, left)) // 2 * 2
    return [width, info["height"], left, 0]


def build_timeline(plan, base):
    segments, cursor, problems = [], 0.0, []
    for index, seg in enumerate(plan["segments"]):
        path = base / seg["source"]
        info = probe(path)
        start_in, end_in = float(seg["in"]), float(seg["out"])
        if not 0 <= start_in < end_in <= info["duration"] + 1e-6:
            problems.append(f"segment {index} range outside source")
        for lo, hi, why in seg.get("bad", []):
            if start_in < hi and end_in > lo:
                problems.append(f"segment {index} overlaps bad range {lo}-{hi} ({why})")
        duration = round(end_in - start_in, 3)
        item = {"index": index, "source": seg["source"], "in": start_in, "out": end_in, "start": round(cursor, 3),
                "duration": duration, "crop": crop_for(info, seg.get("subject_x", 0.5), plan["canvas"]),
                "source_spec": f"{info['width']}x{info['height']}@{info['fps']:g}", "has_audio": info["has_audio"],
                "caption": seg["caption"], "caption_y": seg["caption_y"], "note": seg.get("note", ""), "speech": []}
        if seg.get("keep_speech"):
            for lo, hi in speech_windows(path):
                if lo < start_in - 0.01 or hi > end_in + 0.01:
                    if lo < end_in and hi > start_in:
                        problems.append(f"segment {index} cuts speech {lo}-{hi}")
                    continue
                item["speech"].append([round(lo - start_in + cursor, 3), round(hi - start_in + cursor, 3)])
            if not item["speech"]:
                problems.append(f"segment {index} keeps no complete speech")
        segments.append(item)
        cursor += duration
    total = round(cursor, 3)
    if total > plan["max_duration"]:
        problems.append(f"duration {total} exceeds {plan['max_duration']}")
    return {"canvas": plan["canvas"], "duration": total, "segments": segments, "problems": problems}


def _tc(seconds, fps):
    frames = int(round(seconds * fps))
    return f"{frames // (3600 * fps):02d}:{frames // (60 * fps) % 60:02d}:{frames // fps % 60:02d}:{frames % fps:02d}"


def write_plan(timeline, out):
    out.mkdir(parents=True, exist_ok=True)
    (out / "timeline.json").write_text(json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8")
    with (out / "cut-list.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["序号", "源文件", "源入点秒", "源出点秒", "成片起点秒", "时长秒", "源规格", "裁切 w,h,x,y", "字幕", "保留人声(成片秒)", "理由"])
        for s in timeline["segments"]:
            writer.writerow([s["index"] + 1, s["source"], f"{s['in']:.2f}", f"{s['out']:.2f}", f"{s['start']:.2f}",
                             f"{s['duration']:.2f}", s["source_spec"], ",".join(map(str, s["crop"])) if s["crop"] else "无（竖拍）",
                             s["caption"], ";".join(f"{a:.3f}-{b:.3f}" for a, b in s["speech"]), s["note"]])
    fps = timeline["canvas"]["fps"]
    lines = ["TITLE: rough cut", "FCM: NON-DROP FRAME", ""]
    for s in timeline["segments"]:
        lines.append(f"{s['index'] + 1:03d}  {Path(s['source']).stem[:8]:<8} AA/V  C        "
                     f"{_tc(s['in'], fps)} {_tc(s['out'], fps)} {_tc(s['start'], fps)} {_tc(s['start'] + s['duration'], fps)}")
        lines.append(f"* FROM CLIP NAME: {s['source']}")
    (out / "edit.edl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def caption_png(text, path, width, font, size=58):
    from PIL import Image, ImageDraw, ImageFont
    face = ImageFont.truetype(font, size)
    probe_draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    box = probe_draw.textbbox((0, 0), text, font=face, stroke_width=4)
    while box[2] - box[0] > width - 120 and size > 30:
        size -= 2
        face = ImageFont.truetype(font, size)
        box = probe_draw.textbbox((0, 0), text, font=face, stroke_width=4)
    w, h = box[2] - box[0] + 40, box[3] - box[1] + 30
    image = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle([0, 0, w - 1, h - 1], 18, fill=(0, 0, 0, 120))
    draw.text((20 - box[0], 15 - box[1]), text, font=face, fill="white", stroke_width=4, stroke_fill=(30, 30, 30))
    image.save(path)
    return w, h


def precut(timeline, canvas, base, work):
    """Cut, crop and scale each segment on its own into work/segN.mkv and return the concat list of those files.
    One ffmpeg per segment keeps a single source decoder open at a time, however many segments the plan has."""
    lines = []
    for seg in timeline["segments"]:
        crop = f"crop={seg['crop'][0]}:{seg['crop'][1]}:{seg['crop'][2]}:{seg['crop'][3]}," if seg["crop"] else ""
        video = f"[0:v]setpts=PTS-STARTPTS,{crop}scale={canvas['width']}:{canvas['height']},fps={canvas['fps']},format=yuv420p,setsar=1[v]"
        cmd = [*FFMPEG, "-v", "error", "-y", "-threads", THREADS, "-ss", str(seg["in"]), "-t", str(seg["duration"]),
               "-i", str(base / seg["source"])]
        if seg["has_audio"]:
            gain = 1.0 if seg["speech"] else 0.35
            audio = f"[0:a]aresample=48000,aformat=channel_layouts=stereo,volume={gain},apad[a]"
        else:  # silence made inside this graph: a lavfi input would start its own graph with a thread per core
            audio = f"anullsrc=r=48000:cl=stereo,atrim=0:{seg['duration']}[a]"
        part = work / f"seg{seg['index']}.mkv"
        # near-lossless intermediate: quick to write, and verify still compares its frames with the sources
        run([*cmd, "-filter_complex", f"{video};{audio}", "-map", "[v]", "-map", "[a]", "-t", str(seg["duration"]),
             "-c:v", "libx264", "-threads", THREADS, "-preset", "ultrafast", "-crf", "12", "-c:a", "pcm_s16le", str(part)])
        lines.append(f"file '{part}'")
    listing = work / "segments.txt"
    listing.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return listing


def build_graph(plan, timeline, parts, base, work, font, stem=False):
    """parts is the concat list from precut. stem=True also exposes the ducked BGM alone as [bgmstem] for verify
    to measure; render must not get it, because ffmpeg refuses a filter graph with an unconnected output."""
    canvas = plan["canvas"]
    inputs = ["-threads", THREADS, "-f", "concat", "-safe", "0", "-i", str(parts),
              "-threads", THREADS, "-i", str(base / plan["bgm"]["path"])]
    bgm_index, chains = 1, []
    boxes = []
    layers = []
    title = plan["title"]
    tpath = work / "title.png"
    _, th = caption_png(title["main"], tpath, canvas["width"], font, 96)
    spath = work / "subtitle.png"
    caption_png(title["sub"], spath, canvas["width"], font, 54)
    layers.append((tpath, 0, title["until"], 260))
    layers.append((spath, 0, title["until"], 260 + th + 20))
    for s in timeline["segments"]:
        path = work / f"cap{s['index']}.png"
        _, h = caption_png(s["caption"], path, canvas["width"], font)
        begin = s["start"] + (title["until"] if s["index"] == 0 and plan["segments"][0].get("caption_after_title") else 0)
        layers.append((path, begin, s["start"] + s["duration"], s["caption_y"]))
        boxes.append([s["caption_y"], s["caption_y"] + h])
    from PIL import Image
    last = "0:v"
    for n, (path, begin, end, y) in enumerate(layers):
        inputs += ["-threads", "1", "-loop", "1", "-i", str(path)]
        idx = len([x for x in inputs if x == "-i"]) - 1
        width = Image.open(path).size[0]
        chains.append(f"[{last}][{idx}:v]overlay=x={(canvas['width'] - width) // 2}:y={y}:"
                      f"enable='between(t,{begin:.3f},{end - 0.001:.3f})':shortest=1[o{n}]")
        last = f"o{n}"
    total, fade = timeline["duration"], plan["fade_out"]
    chains.append(f"[{last}]fade=t=out:st={total - fade:.3f}:d={fade},format=yuv420p[vout]")
    duck = "+".join(f"between(t,{a - 0.2:.3f},{b + 0.2:.3f})" for s in timeline["segments"] for a, b in s["speech"]) or "0"
    b = plan["bgm"]
    chains.append(f"[{bgm_index}:a]aresample=48000,aformat=channel_layouts=stereo,asplit[b1][b2]")
    chains.append(f"[b1][b2]acrossfade=d={b['loop_crossfade']}[bl]")
    chains.append(f"[bl]atrim=0:{total},asetpts=PTS-STARTPTS,volume='if({duck},{b['duck_gain']},{b['gain']})':eval=frame,"
                  f"afade=t=out:st={total - fade:.3f}:d={fade}" + (",asplit[bgm][bgmstem]" if stem else "[bgm]"))
    chains.append(f"[0:a][bgm]amix=inputs=2:normalize=0:duration=first,afade=t=out:st={total - fade:.3f}:d={fade}[aout]")
    return inputs, ";".join(chains), boxes


def rms_db(path, windows, inside):
    with wave.open(str(path)) as w:
        rate, data = w.getframerate(), array.array("h", w.readframes(w.getnframes()))
    samples = [abs(x) for x in data[::2]]
    total = 0.0
    count = 0
    for k, value in enumerate(samples):
        t = k / rate
        hit = any(a <= t <= b for a, b in windows)
        if hit == inside and t < len(samples) / rate - 2:
            total += value * value
            count += 1
    return 20 * math.log10(math.sqrt(total / max(count, 1)) + 1e-9)


def frame_diff(a, b, skip):
    from PIL import Image, ImageChops, ImageStat
    a, b = a.convert("L"), b.convert("L").resize(a.size)
    mask = Image.new("L", a.size, 255)
    for top, bottom in skip:
        mask.paste(0, (0, max(0, top - 10), a.size[0], min(a.size[1], bottom + 10)))
    return ImageStat.Stat(ImageChops.difference(a, b), mask).mean[0]


def verify(plan, timeline, base, out, font):
    canvas = plan["canvas"]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        inputs, graph, boxes = build_graph(plan, timeline, precut(timeline, canvas, base, work), base, work, font, stem=True)
        mids =[s["start"] + s["duration"] / 2 for s in timeline["segments"]]
        picks = "+".join(f"eq(n,{int(round(t * canvas['fps']))})" for t in mids)
        # one video branch: a split with a second, slower output queues whole frames in memory (1.5 GB on a 55 s cut)
        graph = graph.replace("[vout]", "[vfin]") + f";[vfin]blackdetect=d=0.3:pix_th=0.10,select='{picks}'[vpick]"
        stem = work / "bgm-stem.wav"
        proc = run([*FFMPEG, "-y", *inputs, "-filter_complex", graph,
                    "-map", "[aout]", "-f", "null", "-",
                    "-map", "[vpick]", fps_passthrough(), "passthrough", "-threads", THREADS, str(work / "pick%02d.png"),
                    "-map", "[bgmstem]", "-c:a", "pcm_s16le", str(stem)])
        blacks = [[float(a), float(b)] for a, b in re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", proc.stderr)]
        from PIL import Image
        diffs = []
        for n, s in enumerate(timeline["segments"]):
            shot = Image.open(work / f"pick{n + 1:02d}.png")
            if n == len(timeline["segments"]) - 1:
                shot.copy().save(out / "still-last.png")
            if n == 0:
                shot.copy().save(out / "still-first.png")
            src_t = s["in"] + (mids[n] - s["start"])
            raw = work / f"src{n}.png"
            run([*FFMPEG, "-v", "error", "-y", "-threads", THREADS, "-ss", f"{src_t:.3f}", "-i", str(base / s["source"]),
                 "-frames:v", "1", "-threads", THREADS, str(raw)])
            src = Image.open(raw)
            if s["crop"]:
                w, h, x, y = s["crop"]
                src = src.crop((x, y, x + w, y + h))
            skip = [boxes[n]] + ([[200, 600]] if n == 0 else [])
            diffs.append(round(frame_diff(shot, src.resize((canvas["width"], canvas["height"])), skip), 2))
        speech = [w for s in timeline["segments"] for w in s["speech"]]
        duck_db = round(rms_db(stem, speech, True) - rms_db(stem, speech, False), 1)
        stem_sha = hashlib.sha256(stem.read_bytes()).hexdigest()
    expected_duck = round(20 * math.log10(plan["bgm"]["duck_gain"] / plan["bgm"]["gain"]), 1)
    end_black = [b for b in blacks if b[0] < timeline["duration"] - plan["fade_out"] - 0.1]
    checks = {"plan_problems_empty": not timeline["problems"],
              "duration_within_limit": timeline["duration"] <= plan["max_duration"],
              "frames_match_sources": all(d < 8 for d in diffs),
              "captions_in_safe_zone": all(plan["safe_zone"]["top"] <= a and b <= plan["safe_zone"]["bottom"] for a, b in boxes),
              "bgm_ducked_under_speech": abs(duck_db - expected_duck) <= 2.0,
              "no_black_before_fade": not end_black}
    return {"frame_mean_abs_diff": diffs, "caption_rows": boxes, "black_ranges": blacks, "bgm_duck_db": duck_db,
            "expected_duck_db": expected_duck, "bgm_stem_sha256": stem_sha, "checks": checks, "pass": all(checks.values()),
            "encoded_video": False}


def render(plan, timeline, base, font, output):
    """Encode to a temporary name next to output and move it into place only after the file checks out."""
    part = output.with_name(f"{output.stem}.part{output.suffix}")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            inputs, graph, _ = build_graph(plan, timeline, precut(timeline, plan["canvas"], base, work), base, work, font)
            run([*FFMPEG, "-v", "error", "-y", *inputs, "-filter_complex", graph,
                 "-map", "[vout]", "-map", "[aout]", "-c:v", "libx264", "-threads", THREADS, "-preset", "veryfast", "-crf", "21",
                 "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(part)])
        info = probe(part)
        if info["audio_streams"] != 1:
            raise RuntimeError(f"render wrote {info['audio_streams']} audio streams, expected exactly one mixed track")
        part.replace(output)
        return info
    finally:
        part.unlink(missing_ok=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("command", choices=["plan", "verify", "render"])
    cli.add_argument("plan", type=Path)
    cli.add_argument("--out-dir", type=Path, required=True)
    cli.add_argument("--output", type=Path)
    cli.add_argument("--font")
    args = cli.parse_args()
    try:
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
        base = args.plan.resolve().parent
        timeline = build_timeline(plan, base)
        write_plan(timeline, args.out_dir)
        result = {"duration": timeline["duration"], "segments": len(timeline["segments"]), "problems": timeline["problems"],
                  "speech_program": [w for s in timeline["segments"] for w in s["speech"]]}
        font = args.font or next((f for f in FONTS if Path(f).is_file()), None)
        if args.command != "plan" and not font:
            raise FileNotFoundError("no CJK font found; pass --font")
        if args.command == "verify":
            result.update(verify(plan, timeline, base, args.out_dir, font))
        elif args.command == "render":
            if not args.output:
                raise ValueError("render needs --output")
            result["output"] = render(plan, timeline, base, font, args.output)
    except (OSError, ValueError, KeyError, RuntimeError, StopIteration) as exc:
        print(json.dumps({"command": args.command, "error": str(exc)[-2000:]}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if not timeline["problems"] and result.get("pass", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
