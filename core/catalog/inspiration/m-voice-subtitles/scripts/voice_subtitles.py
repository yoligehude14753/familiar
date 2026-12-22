#!/usr/bin/env python3
# Voice, music bed and synced subtitles for still pictures, generalized from the self-made
# qd-voiceover-captions build_general.py (same timing, ducking and loudness rules, no numpy).
# Run: python3 -I scripts/voice_subtitles.py --plan fixtures/narration.json --output-dir OUT
# Needs: ffmpeg + ffprobe on PATH (overlay, alimiter, ebur128), Pillow for caption images,
# macOS say for synthesized voice (or --voice-dir with recorded lNN.wav files), a CJK font via --font.
import argparse
import array
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

W, H, FPS, SR = 1920, 1080, 30, 44100
HEAD, GAP, SEG_GAP, TAIL, LEAD = 1.0, 0.25, 1.2, 1.5, 0.3
BG_UNDER_VOICE_DB, DUCK_DB, ATTACK, RELEASE, MERGE = -20.0, 10.0, 0.3, 0.6, 0.6
TARGET_I, TARGET_TP = -14.0, -1.5
MAX_CHARS = 16
SUB_Y, SUB_SIZE, BOX_PAD = 860, 58, 18


def run(*args, **kw):
    done = subprocess.run([str(a) for a in args], capture_output=True, text=True, **kw)
    if done.returncode:
        raise RuntimeError(f"{Path(str(args[0])).name} failed: {done.stderr[-800:]}")
    return done


def duration(ffprobe, path):
    return float(run(ffprobe, '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', path).stdout)


def read_pcm(ffmpeg, path):
    raw = subprocess.run([ffmpeg, '-v', 'error', '-i', str(path), '-f', 'f32le', '-ac', '1', '-ar', str(SR), '-'],
                         capture_output=True, check=True).stdout
    data = array.array('f')
    data.frombytes(raw)
    return data


def write_pcm(ffmpeg, path, data):
    subprocess.run([ffmpeg, '-y', '-v', 'error', '-f', 'f32le', '-ar', str(SR), '-ac', '1', '-i', '-', str(path)],
                   input=data.tobytes(), check=True)


def integrated_lufs(ffmpeg, path, start=None, end=None):
    cmd = [ffmpeg, '-v', 'info']
    if start is not None:
        cmd += ['-ss', f'{start:.3f}', '-to', f'{end:.3f}']
    cmd += ['-i', str(path), '-af', 'ebur128=peak=true', '-f', 'null', '-']
    err = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    summary = err.rsplit('Summary:', 1)[-1]
    lufs = float(summary.split('I:', 1)[1].split('LUFS')[0])
    peak = float(summary.split('Peak:', 1)[1].split('dBFS')[0])
    return lufs, peak


def rms_db(data, a, b):
    seg = data[int(a * SR):int(b * SR)]
    if not seg:
        return -120.0
    return 20 * math.log10(math.sqrt(sum(x * x for x in seg) / len(seg)) + 1e-12)


def ts(x):
    ms = round(x * 1000)
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f'{h:02d}:{m:02d}:{s:02d},{ms:03d}'


def load_plan(path):
    plan = json.loads(path.read_text(encoding='utf-8'))
    base = path.resolve().parent.parent if path.parent.name == 'fixtures' else path.resolve().parent
    lines = plan.get('lines')
    if not isinstance(lines, list) or not lines:
        raise ValueError('plan.lines must be a nonempty list')
    for row in lines:
        text = row.get('text')
        if not isinstance(text, str) or not text.strip():
            raise ValueError('every line needs subtitle text')
        if len(text.replace(' ', '')) > MAX_CHARS:
            raise ValueError(f'subtitle longer than {MAX_CHARS} characters: {text}')
        if any(ch in text for ch in '，。、；！？,.!?;'):
            raise ValueError(f'subtitle keeps punctuation, split or strip it first: {text}')
        pic = (base / row['pic']).resolve()
        if not pic.is_file():
            raise ValueError(f'picture not found: {row["pic"]}')
        row['_pic'] = pic
    music = (base / plan['music']).resolve() if plan.get('music') else None
    if music is not None and not music.is_file():
        raise ValueError('music file not found')
    return plan, lines, music


def build(args):
    ffmpeg, ffprobe = shutil.which('ffmpeg'), shutil.which('ffprobe')
    if not (ffmpeg and ffprobe):
        raise ValueError('ffmpeg and ffprobe must be on PATH')
    plan, lines, music = load_plan(args.plan)
    voice_cfg = plan.get('voice') or {}
    out = args.output_dir.resolve()
    work = out / '_work'
    work.mkdir(parents=True, exist_ok=True)

    # 1 per-line voice and timeline
    cues, t, prev = [], HEAD, None
    for i, row in enumerate(lines, 1):
        wav = work / f'l{i:02d}.wav'
        if args.voice_dir:
            src = args.voice_dir / f'l{i:02d}.wav'
            if not src.is_file():
                raise ValueError(f'missing recorded line {src.name}')
            run(ffmpeg, '-y', '-v', 'error', '-i', src, '-ar', SR, '-ac', 1, wav)
        else:
            say = shutil.which('say')
            if not say:
                raise ValueError('macOS say not found; pass --voice-dir with recorded lines')
            aiff = work / f'l{i:02d}.aiff'
            run(say, '-v', voice_cfg.get('name', 'Tingting'), '-r', voice_cfg.get('rate', 170), '-o', aiff,
                row.get('spoken') or row['text'])
            run(ffmpeg, '-y', '-v', 'error', '-i', aiff, '-ar', SR, '-ac', 1, wav)
        d = duration(ffprobe, wav)
        if prev is not None:
            t += SEG_GAP if row['_pic'] != prev else GAP
        cues.append({'i': i, 'pic': row['pic'], 'text': row['text'], 'spoken': row.get('spoken') or row['text'],
                     'start': round(t, 3), 'end': round(t + d, 3)})
        t += d
        prev = row['_pic']
    total = round(t + TAIL, 3)
    segments = []
    for c, row in zip(cues, lines):
        if not segments or segments[-1]['_pic'] != row['_pic']:
            segments.append({'pic': c['pic'], '_pic': row['_pic'],
                             'start': 0.0 if not segments else round(c['start'] - LEAD, 3)})
    for k, s in enumerate(segments):
        s['end'] = segments[k + 1]['start'] if k + 1 < len(segments) else total

    # 2 voice track
    n = int(total * SR)
    voice = array.array('f', bytes(4 * n))
    for c in cues:
        x = read_pcm(ffmpeg, work / f"l{c['i']:02d}.wav")
        s = int(c['start'] * SR)
        for k in range(min(len(x), n - s)):
            voice[s + k] += x[k]
    write_pcm(ffmpeg, out / 'voice.wav', voice)

    # 3 music bed: crossfade loop, duck under speech with linear attack/release
    mix_source = out / 'voice.wav'
    duck_report = None
    if music is not None:
        g = read_pcm(ffmpeg, music)
        xf = int(2.0 * SR)
        bed = array.array('f', g)
        while len(bed) < n + SR:
            tail = bed[-xf:]
            del bed[-xf:]
            bed.extend(tail[k] * (1 - k / xf) + g[k] * (k / xf) for k in range(xf))
            bed.extend(g[xf:])
        del bed[n:]
        intervals = []
        for c in cues:
            if intervals and c['start'] - intervals[-1][1] < MERGE:
                intervals[-1][1] = c['end']
            else:
                intervals.append([c['start'], c['end']])
        target = bytearray(n)
        for a, b in intervals:
            target[int(max(0, a - ATTACK) * SR):int(b * SR)] = b'\x01' * (int(b * SR) - int(max(0, a - ATTACK) * SR))
        write_pcm(ffmpeg, work / 'bed_raw.wav', bed)
        lv = integrated_lufs(ffmpeg, out / 'voice.wav')[0]
        lb = integrated_lufs(ffmpeg, work / 'bed_raw.wav')[0]
        base_db = (lv + BG_UNDER_VOICE_DB + DUCK_DB) - lb
        up, dn, e = 1 / (ATTACK * SR), 1 / (RELEASE * SR), 0.0
        fi, fo = int(1.0 * SR), int(TAIL * SR)
        for k in range(n):
            goal = target[k]
            e = min(goal, e + up) if goal > e else max(goal, e - dn)
            fade = min(1.0, k / fi, (n - k) / fo)
            bed[k] *= (10 ** ((base_db - DUCK_DB * e) / 20)) * fade
        write_pcm(ffmpeg, out / 'bgm-ducked.wav', bed)
        mixed = array.array('f', (a + b for a, b in zip(voice, bed)))
        write_pcm(ffmpeg, work / 'mix_raw.wav', mixed)
        mix_source = work / 'mix_raw.wav'
        speech = [rms_db(bed, c['start'] + 0.3, c['end'] - 0.1) for c in cues]
        gaps = [(c['start'] - 0.75, c['start'] - 0.35) for k, c in enumerate(cues) if k and cues[k - 1]['pic'] != c['pic']]
        duck_report = {'bed_under_speech_db': round(sum(speech) / len(speech), 2),
                       'bed_in_picture_gap_db': round(sum(rms_db(bed, a, b) for a, b in gaps) / len(gaps), 2) if gaps else None,
                       'voice_lufs': round(lv, 2)}

    # 4 subtitles
    srt = out / 'captions.srt'
    srt.write_text(''.join(f"{c['i']}\n{ts(c['start'])} --> {ts(c['end'])}\n{c['text']}\n\n" for c in cues), encoding='utf-8')

    # 5 picture sequence + burned subtitles + measured loudness gain
    listing = work / 'slides.txt'
    listing.write_text(''.join(f"file '{s['_pic']}'\nduration {s['end'] - s['start']:.3f}\n" for s in segments)
                       + f"file '{segments[-1]['_pic']}'\n", encoding='utf-8')
    # Loudness: gain to the integrated target measured on the mix, then a peak limiter below TARGET_TP.
    # A second measurement corrects the loudness the limiter removed.
    limit = 10 ** ((TARGET_TP - 0.5) / 20)
    gain = TARGET_I - integrated_lufs(ffmpeg, mix_source)[0]
    for _ in range(2):
        probe = work / 'loud_probe.wav'
        run(ffmpeg, '-y', '-v', 'error', '-i', mix_source, '-af',
            f'volume={gain:.2f}dB,alimiter=limit={limit:.4f}:attack=5:release=50:level=false', probe)
        gain += TARGET_I - integrated_lufs(ffmpeg, probe)[0]
    loud = f'volume={gain:.2f}dB,alimiter=limit={limit:.4f}:attack=5:release=50:level=false'
    from PIL import Image, ImageDraw, ImageFont
    face = ImageFont.truetype(str(args.font.resolve()), SUB_SIZE)
    inputs, chain, last = [], [f'[0:v]fps={FPS},scale={W}:{H},format=yuv420p[v0]'], 'v0'
    for k, c in enumerate(cues, 1):
        left, top, right, bottom = face.getbbox(c['text'])
        tw, th = right - left, bottom - top
        img = Image.new('RGBA', (tw + 2 * BOX_PAD, th + 2 * BOX_PAD), (0, 0, 0, 140))
        ImageDraw.Draw(img).text((BOX_PAD - left, BOX_PAD - top), c['text'], font=face, fill=(255, 255, 255, 255))
        png = work / f"sub{c['i']:02d}.png"
        img.save(png)
        inputs += ['-loop', 1, '-t', total, '-i', png]
        x, y = (W - img.width) // 2, SUB_Y - img.height // 2
        chain.append(f"[{last}][{k + 1}:v]overlay={x}:{y}:enable='between(t,{c['start']},{c['end']})'[v{k}]")
        last = f'v{k}'
    chain.append(f"[{last}]format=yuv420p[v]")
    chain.append(f"[1:a]{loud},aresample={SR}[a]")
    video = out / (args.name + '.mp4')
    run(ffmpeg, '-y', '-v', 'error', '-f', 'concat', '-safe', 0, '-i', listing, '-i', mix_source, *inputs,
        '-filter_complex', ';'.join(chain),
        '-map', '[v]', '-map', '[a]', '-t', total, '-c:v', 'libx264', '-crf', 20, '-preset', 'medium',
        '-c:a', 'aac', '-b:a', '192k', video)

    lufs, peak = integrated_lufs(ffmpeg, video)
    timeline = {'total': total, 'segments': [{k: v for k, v in s.items() if k != '_pic'} for s in segments], 'cues': cues}
    (out / 'timeline.json').write_text(json.dumps(timeline, ensure_ascii=False, indent=1), encoding='utf-8')
    report = {'operation': 'voice_music_subtitles', 'video': video.name, 'srt': srt.name, 'total': total,
              'video_duration': round(duration(ffprobe, video), 3), 'cues': len(cues),
              'integrated_lufs': lufs, 'true_peak_dbfs': peak, 'ducking': duck_report,
              'voice': 'recorded' if args.voice_dir else voice_cfg.get('name', 'Tingting'), 'familiar_run': False}
    if not args.keep_work:
        shutil.rmtree(work)
    return report


def main():
    p = argparse.ArgumentParser(description='Narrate still pictures with ducked music and synced subtitles')
    p.add_argument('--plan', type=Path, required=True, help='JSON with lines[{pic,text,spoken}], voice, music')
    p.add_argument('--output-dir', type=Path, required=True)
    p.add_argument('--font', type=Path, required=True, help='CJK .ttf/.otf covering every subtitle character')
    p.add_argument('--voice-dir', type=Path, help='Use recorded lNN.wav files instead of macOS say')
    p.add_argument('--name', default='narrated')
    p.add_argument('--keep-work', action='store_true')
    args = p.parse_args()
    try:
        report = build(args)
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as error:
        print(json.dumps({'error': str(error), 'familiar_run': False}, ensure_ascii=False))
        return 2
    (args.output_dir / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
