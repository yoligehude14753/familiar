#!/usr/bin/env python3
# Reuse the vendored source build.py (parse_srt/tc/wrap/build_clip) with explicit source and selections.
# Run: python3 -I scripts/long_video.py --srt fixtures/lecture-window.srt --video fixtures/lecture-window.mp4
#      --selection fixtures/selection.json --min-seconds 5 --max-seconds 15 --cut --output-dir OUT
# --cut writes stream-copy clip files plus per-clip SRT; --render reuses source build_clip (drawtext ffmpeg, font).
import argparse
import ast
import json
import math
import re
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent

FUNCTIONS = {'parse_srt', 'tc', 'wrap', 'esc_path', 'run', 'measure_loudness', 'build_clip'}
CONSTANTS = {'PAD', 'W', 'H', 'FPS', 'FG_H', 'FG_Y', 'TITLE_BOX', 'TITLE_SIZE',
             'SUB_SIZE', 'SUB_BORDER', 'BG_BLUR', 'BG_DARK', 'BG_CROP_TOP',
             'SUB_BOTTOM', 'SUB_LINE_GAP', 'SUB_CX', 'MAX_LINE', 'FADE', 'LOUD'}


def load_source(path):
    tree = ast.parse(path.read_text(encoding='utf-8'))
    selected = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in FUNCTIONS:
            selected.append(node)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            names = [target.id] if isinstance(target, ast.Name) else [n.id for n in target.elts] if isinstance(target, ast.Tuple) else []
            if names and set(names) <= CONSTANTS:
                ast.literal_eval(node.value)
                selected.append(node)
    if {n.name for n in selected if isinstance(n, ast.FunctionDef)} != FUNCTIONS:
        raise ValueError('Source build.py interface differs from inspected project')
    scope = {'re': re, 'json': json, 'subprocess': subprocess, 'Path': Path}
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), 'exec'), scope)
    return scope


def plan(scope, cues, duration, selection, minimum, maximum):
    if not math.isfinite(duration) or duration <= 0 or not cues:
        raise ValueError('Need a finite positive source duration and nonempty SRT')
    previous = 0
    for start, end, _text in cues.values():
        if not previous <= start < end <= duration:
            raise ValueError('SRT must be ordered, non-overlapping and inside source duration')
        previous = end
    output = []
    for n, row in enumerate(selection, 1):
        first = int(row.get('first_cue', row.get('first')))
        last = int(row.get('last_cue', row.get('last')))
        if first > last or any(i not in cues for i in range(first, last + 1)):
            raise ValueError('Each selection needs a contiguous range of existing cue IDs')
        start, end = cues[first][0] - scope['PAD'], cues[last][1] + scope['PAD']
        if not 0 <= start < end <= duration:
            raise ValueError('Source build_clip padding exceeds source boundaries. Revise the cue range.')
        if any(abs(float(row[key]) - value) > 0.001 for key, value in [('start', start), ('end', end)] if key in row):
            raise ValueError('Recorded selection differs from source build_clip PAD calculation')
        if not minimum <= end - start <= maximum:
            raise ValueError('Clip duration is outside the requested range')
        title = row['title']
        if not isinstance(title, str) or not title.strip():
            raise ValueError('Each clip needs a title')
        subtitles = []
        for i in range(first, last + 1):
            a, b, text = cues[i]
            lines = scope['wrap'](text)
            subtitles.append({'source_cue': i, 'start': round(a - start, 6),
                              'end': round(b - start, 6), 'lines': lines})
        output.append({'n': n, 'first': first, 'last': last, 'start': round(start, 6),
                       'end': round(end, 6), 'duration': round(end - start, 6), 'title': title,
                       'reason': row.get('reason'), 'subtitles': subtitles})
    if not output:
        raise ValueError('Need at least one selected clip')
    return {'operation': 'source_build_clip_plan', 'source_duration': duration, 'clips': output,
            'selection_pass': True, 'semantic_review': 'pending: check each rationale, standalone context and prohibited omissions',
            'encoded': False, 'familiar_run': False}


def probe_duration(ffprobe, video):
    out = subprocess.run([ffprobe, '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', str(video)],
                         capture_output=True, text=True, check=True, encoding="utf-8", errors="replace").stdout.strip()
    return float(out)


def cut(scope, result, video, output_dir, ffmpeg, ffprobe):
    # Stream copy keeps the original encoding. The MP4 edit list starts playback at the cue-derived start.
    output_dir.mkdir(parents=True, exist_ok=True)
    for row in result['clips']:
        name = f"clip-{row['n']:02d}"
        clip = output_dir / f'{name}.mp4'
        cmd = [ffmpeg, '-hide_banner', '-v', 'error', '-y', '-ss', f"{row['start']:.3f}", '-i', str(video),
               '-t', f"{row['duration']:.3f}", '-map', '0:v:0', '-map', '0:a:0', '-c', 'copy',
               '-movflags', '+faststart', str(clip)]
        done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if done.returncode:
            raise ValueError('ffmpeg cut failed: ' + done.stderr[-500:])
        lines = []
        for k, sub in enumerate(row['subtitles'], 1):
            lines += [str(k), f"{scope['tc'](sub['start'], ',')} --> {scope['tc'](sub['end'], ',')}", *sub['lines'], '']
        (output_dir / f'{name}.srt').write_text('\n'.join(lines), encoding='utf-8')
        row['file'] = f'{name}.mp4'
        row['srt'] = f'{name}.srt'
        row['file_duration'] = round(probe_duration(ffprobe, clip), 6)
    result['operation'] = 'source_build_clip_cut'
    result['cut_mode'] = 'stream_copy'
    result['encoded'] = False
    (output_dir / 'clips.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source-script', type=Path, default=HERE / 'source_build.py')
    parser.add_argument('--srt', type=Path, required=True)
    parser.add_argument('--source-duration', type=float, help='Defaults to ffprobe duration of --video')
    parser.add_argument('--selection', type=Path, required=True)
    parser.add_argument('--min-seconds', type=float, default=0)
    parser.add_argument('--max-seconds', type=float, required=True)
    parser.add_argument('--cut', action='store_true', help='Write stream-copy clip files and SRT to --output-dir')
    parser.add_argument('--render', action='store_true', help='Resource-intensive mode; not permitted during package production')
    parser.add_argument('--video', type=Path)
    parser.add_argument('--font', type=Path, help='Single-face .otf/.ttf file, not a .ttc collection')
    parser.add_argument('--ffmpeg', type=Path)
    parser.add_argument('--output-dir', type=Path)
    args = parser.parse_args()
    try:
        if not math.isfinite(args.min_seconds) or not math.isfinite(args.max_seconds) or not 0 <= args.min_seconds <= args.max_seconds:
            raise ValueError('Invalid requested clip duration range')
        scope = load_source(args.source_script)
        cues = scope['parse_srt'](args.srt)
        data = json.loads(args.selection.read_text(encoding='utf-8'))
        rows = data if isinstance(data, list) else data['clips']
        ffmpeg = str(args.ffmpeg) if args.ffmpeg else shutil.which('ffmpeg')
        ffprobe = shutil.which('ffprobe')
        duration = args.source_duration
        if duration is None:
            if not (args.video and args.video.is_file() and ffprobe):
                raise ValueError('Pass --source-duration or an existing --video with ffprobe on PATH')
            duration = probe_duration(ffprobe, args.video)
        result = plan(scope, cues, duration, rows, args.min_seconds, args.max_seconds)
        if args.cut:
            if not (args.video and args.video.is_file() and args.output_dir and ffmpeg and ffprobe):
                raise ValueError('Cutting needs an existing --video, --output-dir, ffmpeg and ffprobe')
            result = cut(scope, result, args.video, args.output_dir, ffmpeg, ffprobe)
        if args.render:
            if not all(p and p.is_file() for p in (args.video, args.font, args.ffmpeg)) or not args.output_dir:
                raise ValueError('Rendering needs existing --video, --font, --ffmpeg and --output-dir')
            if args.font.suffix.lower() not in {'.otf', '.ttf'}:
                raise ValueError('Pass an extracted single-face .otf/.ttf font')
            args.output_dir.mkdir(parents=True, exist_ok=True)
            work = args.output_dir / '_work'
            work.mkdir(exist_ok=True)
            scope.update(SRC=args.video.resolve(), OUT=args.output_dir.resolve(),
                         FONT_PATH=args.font.resolve(), FFMPEG=str(args.ffmpeg.resolve()))
            for row in result['clips']:
                scope['build_clip'](row['n'], row['first'], row['last'], row['title'], cues, work.resolve())
            result['encoded'] = True
            result['operation'] = 'source_build_clip_encode'
            result['render_acceptance'] = 'pending ffprobe, loudness and continuous playback checks'
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError, TypeError, IndexError, SystemExit, subprocess.CalledProcessError) as error:
        print(json.dumps({'error': str(error), 'encoded': False, 'familiar_run': False}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
