#!/usr/bin/env python3
"""Narrate finance-explainer beats with macOS say and write upstream-format timings.json.

Run: python3 -I narrate_say.py episode.json OUT_DIR [--voice Tingting --rate 200]
Writes OUT_DIR/audio/<beat>.wav and OUT_DIR/timings.json in the format documented by
digital-human-koubo skills/finance-explainer/references/episode-schema.md:
beats[id] = {file, text, start, end, duration, words, chars, cues, align}.
Each punctuation-delimited segment is synthesized separately, so segment boundaries are measured
exactly; characters inside a segment are spread evenly over its measured duration (align = 0.0
marks this as interpolated, not recognized). Needs macOS say, ffmpeg and ffprobe on PATH.
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

CUE_RE = re.compile(r"\[\[([a-z][a-z0-9_]*)\]\]")
PUNCT = "，。！？；：、,.!?;:"
SR = 44100
SEG_PAUSE = 0.12


def run(*args):
    done = subprocess.run([str(a) for a in args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    if done.returncode:
        raise RuntimeError(f"{Path(str(args[0])).name}: {done.stderr[-400:]}")
    return done.stdout


def duration(ffprobe, path):
    return float(run(ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path))


def strip_cues(text):
    out, cues, pos = [], {}, 0
    for m in CUE_RE.finditer(text):
        out.append(text[pos:m.start()])
        cues[m.group(1)] = sum(len(p) for p in out)
        pos = m.end()
    out.append(text[pos:])
    return "".join(out), cues


def segments(clean):
    """[(i0, i1)] spans of non-punctuation text, i1 exclusive, plus trailing punctuation kept out."""
    spans, start = [], None
    for i, ch in enumerate(clean):
        if ch in PUNCT:
            if start is not None:
                spans.append((start, i))
                start = None
        elif start is None:
            start = i
    if start is not None:
        spans.append((start, len(clean)))
    return spans


def apply_lexicon(text, lexicon):
    for k in sorted(lexicon, key=len, reverse=True):
        text = text.replace(k, lexicon[k])
    return text


def narrate(episode_path, out, voice=None, rate=None):
    say, ffmpeg, ffprobe = shutil.which("say"), shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not (say and ffmpeg and ffprobe):
        raise ValueError("macOS say, ffmpeg and ffprobe must be on PATH")
    ep = json.loads(Path(episode_path).read_text(encoding="utf-8"))
    cfg = ep.get("voice") or {}
    voice = voice or cfg.get("voice", "Tingting")
    rate = rate or cfg.get("rate", 200)
    lexicon = ep.get("lexicon") or {}
    out = Path(out)
    (out / "audio").mkdir(parents=True, exist_ok=True)
    work = out / "_seg"
    work.mkdir(exist_ok=True)
    timings, t = {"engine": "macOS say", "voice": voice, "rate": rate, "beats": {}}, 0.0
    for b in ep["beats"]:
        if b.get("kind") == "chapter":
            continue
        clean, cue_pos = strip_cues(b["narration"])
        spans = segments(clean)
        if not spans:
            raise ValueError(f"beat {b['id']} has no speakable text")
        pieces, chars, cursor = [], [None] * len(clean), 0.0
        for n, (i0, i1) in enumerate(spans):
            aiff, wav = work / f"{b['id']}_{n}.aiff", work / f"{b['id']}_{n}.wav"
            run(say, "-v", voice, "-r", rate, "-o", aiff, apply_lexicon(clean[i0:i1], lexicon))
            run(ffmpeg, "-y", "-v", "error", "-i", aiff, "-ar", SR, "-ac", 1, wav)
            d = duration(ffprobe, wav)
            step = d / (i1 - i0)
            for k in range(i0, i1):
                chars[k] = round(t + cursor + (k - i0) * step, 3)
            pieces.append(wav)
            cursor += d + (SEG_PAUSE if n < len(spans) - 1 else 0.0)
        for k in range(len(clean)):  # punctuation takes the start of the next spoken character
            if chars[k] is None:
                nxt = next((chars[j] for j in range(k + 1, len(clean)) if chars[j] is not None), round(t + cursor, 3))
                chars[k] = nxt
        listing = work / f"{b['id']}.txt"
        silence = work / "pause.wav"
        if not silence.exists():
            run(ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", f"anullsrc=r={SR}:cl=mono", "-t", SEG_PAUSE, silence)
        entries = []
        for n, wav in enumerate(pieces):
            entries.append(f"file '{wav.resolve()}'")
            if n < len(pieces) - 1:
                entries.append(f"file '{silence.resolve()}'")
        listing.write_text("\n".join(entries) + "\n", encoding="utf-8")
        beat_wav = out / "audio" / f"{b['id']}.wav"
        run(ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", 0, "-i", listing, "-c", "pcm_s16le", beat_wav)
        d = duration(ffprobe, beat_wav)
        words = []
        for k, ch in enumerate(clean):
            if ch in PUNCT or ch.isspace():
                continue
            nxt = next((chars[j] for j in range(k + 1, len(clean)) if clean[j] not in PUNCT), round(t + d, 3))
            words.append({"text": ch, "start": chars[k], "end": min(nxt, round(t + d, 3)), "i0": k, "i1": k + 1})
        cues = {name: next((w["start"] for w in words if w["i0"] >= pos), round(t + d, 3)) for name, pos in cue_pos.items()}
        timings["beats"][b["id"]] = {"file": f"audio/{b['id']}.wav", "text": clean, "start": round(t, 3), "end": round(t + d, 3),
                                     "duration": round(d, 3), "words": words, "chars": chars, "cues": cues, "align": 0.0}
        t += d
    shutil.rmtree(work)
    (out / "timings.json").write_text(json.dumps(timings, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"beats": len(timings["beats"]), "voice_seconds": round(t, 3), "voice": voice}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("episode")
    cli.add_argument("out")
    cli.add_argument("--voice")
    cli.add_argument("--rate", type=int)
    a = cli.parse_args()
    try:
        print(json.dumps(narrate(a.episode, a.out, a.voice, a.rate), ensure_ascii=False))
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        sys.exit(2)
