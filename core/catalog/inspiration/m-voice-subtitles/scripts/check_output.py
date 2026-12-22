#!/usr/bin/env python3
# Independent checks for voice_subtitles.py output, ported from qd-voiceover-captions check_general.py.
# Run: python3 -I scripts/check_output.py --plan fixtures/narration.json --output-dir OUT
# Needs: ffmpeg + ffprobe on PATH.
import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path


def parse_srt(text):
    cues = []
    for block in text.strip().split('\n\n'):
        lines = block.strip().splitlines()
        a, b = lines[1].split(' --> ')
        t = lambda s: (lambda h, m, r: int(h) * 3600 + int(m) * 60 + float(r.replace(',', '.')))(*s.split(':'))
        cues.append({'i': int(lines[0]), 'start': t(a), 'end': t(b), 'text': ''.join(lines[2:])})
    return cues


def ebur(ffmpeg, path):
    err = subprocess.run([ffmpeg, '-v', 'info', '-i', str(path), '-af', 'ebur128=peak=true', '-f', 'null', '-'],
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stderr.rsplit('Summary:', 1)[-1]
    return float(err.split('I:', 1)[1].split('LUFS')[0]), float(err.split('Peak:', 1)[1].split('dBFS')[0])


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--plan', type=Path, required=True)
    p.add_argument('--output-dir', type=Path, required=True)
    p.add_argument('--video', default='onboarding-excerpt.mp4')
    args = p.parse_args()
    ffmpeg, ffprobe = shutil.which('ffmpeg'), shutil.which('ffprobe')
    plan = json.loads(args.plan.read_text(encoding='utf-8'))
    out = args.output_dir
    timeline = json.loads((out / 'timeline.json').read_text(encoding='utf-8'))
    srt = parse_srt((out / 'captions.srt').read_text(encoding='utf-8'))
    info = json.loads(subprocess.run([ffprobe, '-v', 'error', '-show_streams', '-show_format', '-of', 'json',
                                      str(out / args.video)], capture_output=True, text=True, check=True, encoding="utf-8", errors="replace").stdout)
    rows = []
    ok = lambda name, cond, detail: rows.append({'check': name, 'pass': bool(cond), 'detail': detail})
    codecs = [s['codec_name'] for s in info['streams']]
    d = float(info['format']['duration'])
    ok('file', codecs == ['h264', 'aac'] and abs(d - timeline['total']) < 0.1, f'{codecs} {d:.3f}s vs timeline {timeline["total"]}s')
    ok('subtitle text equals plan', [c['text'] for c in srt] == [l['text'] for l in plan['lines']], f'{len(srt)} cues')
    ordered = all(a['end'] <= b['start'] for a, b in zip(srt, srt[1:])) and all(c['end'] > c['start'] for c in srt)
    ok('ordered non-overlapping', ordered, 'cue order checked')
    han = lambda t: len(re.findall(r'[一-鿿]', t))
    cps = max(han(c['text']) / (c['end'] - c['start']) for c in srt)
    ok('reading speed <= 9 han/s', cps <= 9, f'max {cps:.2f}')
    durs = [c['end'] - c['start'] for c in srt]
    ok('cue length 0.83-7s', min(durs) >= 5 / 6 and max(durs) <= 7, f'{min(durs):.2f}-{max(durs):.2f}s')
    lufs, peak = ebur(ffmpeg, out / args.video)
    ok('loudness -14+-1 LUFS, peak <= -1 dBFS', abs(lufs + 14) <= 1 and peak <= -1, f'{lufs} LUFS {peak} dBFS')
    voice, _ = ebur(ffmpeg, out / 'voice.wav')
    bed, _ = ebur(ffmpeg, out / 'bgm-ducked.wav')
    ok('voice over bed >= 18 dB', voice - bed >= 18, f'voice {voice} LUFS bed {bed} LUFS')
    # Burned subtitle present: frame at cue midpoint differs from picture without overlay in subtitle band.
    burned = []
    for c in srt:
        t = (c['start'] + c['end']) / 2
        raw = subprocess.run([ffmpeg, '-v', 'error', '-ss', f'{t:.3f}', '-i', str(out / args.video), '-frames:v', '1',
                              '-vf', 'crop=1920:80:0:820,format=gray', '-f', 'rawvideo', '-'], capture_output=True, check=True).stdout
        burned.append(sum(1 for v in raw if v > 235))
    ok('burned subtitle visible at every cue midpoint', all(n > 500 for n in burned), f'white pixels per cue {burned}')
    result = {'checks': rows, 'pass': all(r['pass'] for r in rows)}
    (out / 'check.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['pass'] else 1


if __name__ == '__main__':
    sys.exit(main())
