#!/usr/bin/env python3
# Plan a talking-head cleanup from reviewed speech-chunk decisions and rebuild subtitles on the cut timeline.
# Run: python3 -I scripts/talking_head.py --chunks fixtures/decisions.json --out-dir DIR [--verify] [--render OUT.mp4]
#      python3 -I scripts/talking_head.py --source-script cut.py --srt raw.srt --fps 25 --audit-edl segments.json
# --chunks splits the source audio into speech chunks with ffmpeg silencedetect, applies the keep/delete decisions,
# writes segments.json, cut-list.csv, clean.srt and a crossing report that explains every auto-caption cue that a cut
# bisects. --verify runs the cut through the ffmpeg null muxer and re-detects speech in the cut audio, no video encode.
# Needs ffmpeg and ffprobe for --chunks. The audit modes need the inspected historical cut.py source.
import argparse
import ast
import csv
import json
import math
import re
import subprocess
import tempfile
from pathlib import Path

FUNCTIONS = {'parse_ts', 'read_srt', 'snap', 'plan', 'mapper', 'ts'}
CONSTANTS = {'FPS', 'GAP_SENTENCE', 'GAP_CLAUSE', 'MERGE_GAP', 'PAD_MAX',
             'FADE', 'HEAD_LEAD', 'TAIL_HOLD', 'MIN_SEG'}


def load_planner(path, fps):
    tree = ast.parse(path.read_text(encoding='utf-8'))
    selected = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in FUNCTIONS:
            selected.append(node)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            name = getattr(node.targets[0], 'id', '')
            if name in CONSTANTS:
                ast.literal_eval(node.value)
                selected.append(node)
    found = {n.name for n in selected if isinstance(n, ast.FunctionDef)}
    if found != FUNCTIONS:
        raise ValueError('Source planner interface differs from inspected cut.py')
    scope = {'re': re}
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), 'exec'), scope)
    scope['FPS'] = fps
    return scope


def audit(scope, cues, segments, total):
    if not math.isfinite(total) or total <= 0 or not segments:
        raise ValueError('Need finite positive source duration and retained intervals')
    previous = 0.0
    for start, end in segments:
        if not (math.isfinite(start) and math.isfinite(end) and previous <= start < end <= total):
            raise ValueError('Retained intervals must be finite, ordered, non-overlapping, within source')
        previous = end
    previous = 0.0
    for cue in cues:
        if not previous <= cue['start'] < cue['end'] <= total:
            raise ValueError('SRT must have ordered, non-overlapping cues within source duration')
        previous = cue['end']
    map_time, duration = scope['mapper'](segments)
    mapped, removed, crossing = [], [], []
    for cue in cues:
        overlaps = [(s, e) for s, e in segments if max(s, cue['start']) < min(e, cue['end'])]
        inside = [(s, e) for s, e in overlaps if s <= cue['start'] and cue['end'] <= e]
        if inside:
            mapped.append({'idx': cue['idx'], 'source_start': cue['start'], 'source_end': cue['end'],
                           'start': round(map_time(cue['start']), 6),
                           'end': round(map_time(cue['end']), 6), 'text': cue['text']})
        elif overlaps:
            crossing.append(cue['idx'])
        else:
            removed.append(cue['idx'])
    return {'operation': 'edit_plan_and_subtitle_mapping', 'source_duration': total,
            'keep_segments': segments, 'planned_duration': round(duration, 6),
            'kept_cues': mapped, 'removed_cue_ids': removed, 'bisected_cue_ids': crossing,
            'timeline_pass': not crossing and bool(mapped),
            'semantic_acceptance': 'requires human review of all removals and continuous AV playback',
            'video_encoded': False, 'familiar_run': False}


def media_duration(path):
    out = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', str(path)],
                         capture_output=True, text=True, check=True, encoding="utf-8", errors="replace").stdout
    return float(out.strip())


def speech_chunks(path, noise_db, min_seconds):
    """Return voiced [start, end] spans between silencedetect silences."""
    log = subprocess.run(['ffmpeg', '-hide_banner', '-nostats', '-i', str(path), '-af',
                          f'silencedetect=n={noise_db}dB:d={min_seconds}', '-f', 'null', '-'],
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    total = media_duration(path)
    starts = [float(x) for x in re.findall(r'silence_start: ([\d.]+)', log)]
    ends = [float(x) for x in re.findall(r'silence_end: ([\d.]+)', log)]
    spans, cursor = [], 0.0
    for start, end in zip(starts, ends + [total] * (len(starts) - len(ends))):
        if start - cursor > 0.02:
            spans.append([round(cursor, 4), round(start, 4)])
        cursor = end
    if total - cursor > 0.02:
        spans.append([round(cursor, 4), round(total, 4)])
    return spans, total


def read_vtt(path):
    cues = []
    pattern = re.compile(r'(\d+)\n(\d+):(\d\d):(\d\d)[.,](\d+) --> (\d+):(\d\d):(\d\d)[.,](\d+)[^\n]*\n(.+?)(?:\n\n|\Z)', re.S)
    for m in pattern.finditer(path.read_text(encoding='utf-8').replace('\r', '')):
        g = m.groups()
        start = int(g[1]) * 3600 + int(g[2]) * 60 + int(g[3]) + int(g[4]) / 1000
        end = int(g[5]) * 3600 + int(g[6]) * 60 + int(g[7]) + int(g[8]) / 1000
        cues.append({'idx': int(g[0]), 'start': start, 'end': end, 'text': g[9].strip()})
    return cues


def plan_chunks(decisions, spans, total):
    """Assign reviewed decisions to detected chunks and compute retained source segments."""
    chunks = decisions['chunks']
    if len(chunks) != len(spans):
        raise ValueError(f'decisions list {len(chunks)} chunks but silencedetect found {len(spans)}')
    for chunk, (start, end) in zip(chunks, spans):
        if chunk['action'] not in ('keep', 'delete'):
            raise ValueError('chunk action must be keep or delete')
        if chunk['action'] == 'delete' and not chunk.get('reason', '').strip():
            raise ValueError('every deleted chunk needs a reason')
        chunk['start'], chunk['end'] = start, end
    keep = [i for i, c in enumerate(chunks) if c['action'] == 'keep']
    if not keep:
        raise ValueError('cannot delete all speech')
    fps, pad = decisions['fps'], decisions['pad']
    frame = lambda t: round(round(t * fps) / fps, 4)
    segments = [[max(0.0, chunks[keep[0]]['start'] - decisions['lead']), chunks[keep[0]]['end']]]
    for n, i in enumerate(keep):
        if n + 1 == len(keep):
            segments[-1][1] = min(total, chunks[i]['end'] + decisions['tail'])
            break
        nxt = keep[n + 1]
        gap_target = chunks[i].get('gap_after')
        next_start = chunks[nxt]['start']
        if nxt == i + 1 and gap_target is None and next_start - chunks[i]['end'] <= 0.8:
            segments[-1][1] = chunks[nxt]['end']
            continue
        half = max(pad, (gap_target if gap_target is not None else decisions['default_gap']) / 2)
        if next_start - chunks[i]['end'] <= 2 * half and nxt == i + 1:
            segments[-1][1] = chunks[nxt]['end']
        else:
            # pads never reach into a deleted chunk: stop 1.5 frames short of its edge
            guard = 1.5 / fps
            tail_limit = chunks[i + 1]['start'] - guard if i + 1 < nxt else next_start
            head_limit = chunks[nxt - 1]['end'] + guard if nxt - 1 > i else chunks[i]['end']
            segments[-1][1] = min(chunks[i]['end'] + half, tail_limit)
            segments.append([max(next_start - half, head_limit), chunks[nxt]['end']])
    snapped = []
    for a, b in segments:
        fa, fb = frame(a), frame(b)
        fa = fa if fa >= a - 0.5 / fps and not any(c['action'] == 'delete' and c['start'] < a and fa < c['end'] for c in chunks) else round(math.ceil(a * fps) / fps, 4)
        fb = fb if not any(c['action'] == 'delete' and fb > c['start'] and b <= c['start'] for c in chunks) else round(math.floor(b * fps) / fps, 4)
        if fb - fa >= 0.2:
            snapped.append([fa, fb])
    segments = snapped
    for chunk in chunks:
        inside = any(a <= chunk['start'] and chunk['end'] <= b for a, b in segments)
        touched = any(max(a, chunk['start']) < min(b, chunk['end']) - 1e-3 for a, b in segments)
        if chunk['action'] == 'keep' and not inside:
            raise ValueError(f"kept chunk {chunk['text']} is cut")
        if chunk['action'] == 'delete' and touched:
            raise ValueError(f"deleted chunk {chunk['text']} still overlaps a kept segment")
    return chunks, segments


def remapper(segments):
    def to_out(t):
        acc = 0.0
        for a, b in segments:
            if a - 1e-6 <= t <= b + 1e-6:
                return acc + t - a
            acc += b - a
        raise ValueError(f'{t} is not inside a retained segment')
    return to_out, sum(b - a for a, b in segments)


def ts(t, sep=','):
    ms = int(round(t * 1000))
    return f'{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}{sep}{ms % 1000:03d}'


def rebuild_cues(decisions, chunks, segments):
    """Time each reviewed cue from its own kept chunks so no cue spans a removed interval."""
    to_out, duration = remapper(segments)
    cues, previous = [], 0.0
    for n, cue in enumerate(decisions['cues'], 1):
        ids = cue['chunks']
        if any(chunks[i]['action'] != 'keep' for i in ids):
            raise ValueError(f'cue {n} uses a deleted chunk')
        start, end = chunks[ids[0]]['start'], chunks[ids[-1]]['end']
        if not any(a <= start and end <= b for a, b in segments):
            raise ValueError(f'cue {n} would span a cut')
        out_start = max(to_out(start), previous + 0.07)
        out_end = min(duration, max(to_out(end) + 0.1, out_start + 0.83))
        if any(len(line) > 16 for line in cue['text'].split('\n')):
            raise ValueError(f'cue {n} line longer than 16 characters')
        cues.append({'idx': n, 'start': round(out_start, 3), 'end': round(out_end, 3), 'text': cue['text'],
                     'source_start': start, 'source_end': end})
        previous = out_end
    return cues


def crossing_report(raw_cues, chunks, segments):
    """Explain every raw auto-caption cue: kept whole, removed, or bisected only by deleted chunks or pauses."""
    report = []
    for cue in raw_cues:
        overlaps = [[a, b] for a, b in segments if max(a, cue['start']) < min(b, cue['end'])]
        inside = any(a <= cue['start'] and cue['end'] <= b for a, b in overlaps)
        status = 'kept_whole' if inside else ('removed' if not overlaps else 'bisected')
        deleted = [c['text'] for c in chunks if c['action'] == 'delete'
                   and max(c['start'], cue['start']) < min(c['end'], cue['end'])]
        kept = [c for c in chunks if c['action'] == 'keep' and max(c['start'], cue['start']) < min(c['end'], cue['end'])]
        lost = [c['text'] for c in kept if not any(a <= c['start'] and c['end'] <= b for a, b in segments)]
        report.append({'idx': cue['idx'], 'source': [cue['start'], cue['end']], 'status': status,
                       'deleted_chunks_inside': deleted, 'kept_speech_lost': lost,
                       'explained': status != 'bisected' or not lost})
    return report


def run_chunks(args):
    decisions = json.loads(args.chunks.read_text(encoding='utf-8'))
    base = args.chunks.resolve().parent
    media = base / decisions['media']
    spans, total = speech_chunks(media, decisions['silence']['noise_db'], decisions['silence']['min_seconds'])
    chunks, segments = plan_chunks(decisions, spans, total)
    cues = rebuild_cues(decisions, chunks, segments)
    report = crossing_report(read_vtt(base / decisions['captions']), chunks, segments)
    _, duration = remapper(segments)
    out = args.out_dir
    out.mkdir(parents=True, exist_ok=True)
    (out / 'segments.json').write_text(json.dumps({'source_duration': total, 'keep_segments': segments,
                                                   'clean_duration': round(duration, 4)}, indent=1), encoding='utf-8')
    (out / 'clean.srt').write_text('\n'.join(f"{c['idx']}\n{ts(c['start'])} --> {ts(c['end'])}\n{c['text']}\n" for c in cues),
                                   encoding='utf-8')
    with (out / 'cut-list.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['序号', '原片开始', '原片结束', '原话', '处理', '原因'])
        for n, c in enumerate(chunks, 1):
            writer.writerow([n, ts(c['start'], '.'), ts(c['end'], '.'), c['text'], '删除' if c['action'] == 'delete' else '保留', c.get('reason', '')])
    (out / 'crossing-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    result = {'operation': 'chunk_plan_and_subtitle_rebuild', 'source_duration': total, 'chunks': len(chunks),
              'deleted': sum(c['action'] == 'delete' for c in chunks), 'keep_segments': segments,
              'clean_duration': round(duration, 4), 'cues': len(cues),
              'raw_cues_bisected': [r['idx'] for r in report if r['status'] == 'bisected'],
              'raw_crossings_explained': all(r['explained'] for r in report),
              'rebuilt_cues_crossing_cuts': [], 'video_encoded': False, 'familiar_run': False}
    if args.verify:
        result['verify'] = verify_cut(media, segments, cues, decisions, chunks)
    if args.render:
        subprocess.run(['ffmpeg', '-hide_banner', '-v', 'error', '-y', '-i', str(media), '-filter_complex', cut_graph(segments, decisions['fps']),
                        '-map', '[v]', '-map', '[a]', '-r', str(decisions['fps']), '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
                        '-crf', '20', '-c:a', 'aac', '-b:a', '160k', '-movflags', '+faststart', str(args.render)], check=True)
        result['rendered'] = {'path': args.render.name, 'duration': media_duration(args.render)}
        result['video_encoded'] = True
    result['pass'] = result['raw_crossings_explained'] and result.get('verify', {}).get('pass', True)
    return result


def cut_graph(segments, fps=30, fade=0.006):
    """Frame-exact cut: video by frame index, audio by the same frame times, so concat never pads audio."""
    parts, labels = [], []
    for k, (a, b) in enumerate(segments):
        fa, fb = round(a * fps), round(b * fps)
        ta, tb = fa / fps, fb / fps
        parts.append(f'[0:v]trim=start_frame={fa}:end_frame={fb},setpts=PTS-STARTPTS[v{k}]')
        parts.append(f'[0:a]atrim=start={ta:.6f}:end={tb:.6f},asetpts=PTS-STARTPTS,afade=t=in:d={fade},'
                     f'afade=t=out:st={tb - ta - fade:.6f}:d={fade}[a{k}]')
        labels.append(f'[v{k}][a{k}]')
    return ';'.join(parts) + ';' + ''.join(labels) + f'concat=n={len(segments)}:v=1:a=1[v][a]'


def verify_cut(media, segments, cues, decisions, chunks):
    """Run the cut graph without encoding video, then re-detect speech in the cut audio."""
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / 'clean.wav'
        proc = subprocess.run(['ffmpeg', '-hide_banner', '-nostdin', '-y', '-i', str(media), '-filter_complex', cut_graph(segments, decisions['fps']),
                               '-map', '[v]', '-f', 'null', '-', '-map', '[a]', '-c:a', 'pcm_s16le', str(wav)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr[-2000:])
        frames = re.findall(r'frame=\s*(\d+)', proc.stderr)
        spans, audio_duration = speech_chunks(wav, decisions['silence']['noise_db'], decisions['silence']['min_seconds'])
    to_out, duration = remapper(segments)
    kept = [c for c in chunks if c['action'] == 'keep']
    expected_spans = [[to_out(c['start']), to_out(c['end'])] for c in kept]
    lead = decisions['silence']['min_seconds']  # leading silence shorter than this is not reported by silencedetect
    matched = len(spans) == len(expected_spans) and all(
        (abs(a[0] - b[0]) < 0.06 or (n == 0 and a[0] == 0.0 and b[0] < lead)) and abs(a[1] - b[1]) < 0.06
        for n, (a, b) in enumerate(zip(spans, expected_spans)))
    drift = max(abs(a[1] - b[1]) for a, b in zip(spans, expected_spans)) if matched else None
    measured = [list(x) for x in spans]
    if measured and measured[0][0] == 0.0 and expected_spans and expected_spans[0][0] < lead:
        measured[0][0] = expected_spans[0][0]  # same leading-silence limit as above
    covered = all(any(c['start'] - 0.01 <= s and e <= c['end'] + 0.12 for c in cues)
                  for s, e in measured)
    video_frames = int(frames[-1]) if frames else None
    planned_frames = sum(round(b * decisions['fps']) - round(a * decisions['fps']) for a, b in segments)
    checks = {'audio_duration_matches_plan': abs(audio_duration - planned_frames / decisions['fps']) < 0.01,
              'video_frames_match_plan': video_frames == planned_frames,
              'only_kept_speech_remains': matched, 'every_speech_span_has_a_cue': covered}
    return {'audio_duration': audio_duration, 'video_frames': video_frames, 'speech_spans_after_cut': len(spans), 'max_speech_end_drift': drift,
            'kept_chunks': len(kept), 'checks': checks, 'pass': all(checks.values())}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source-script', type=Path)
    parser.add_argument('--srt', type=Path)
    parser.add_argument('--fps', type=float)
    parser.add_argument('--out-dir', type=Path)
    parser.add_argument('--verify', action='store_true')
    parser.add_argument('--render', type=Path)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--audit-edl', type=Path)
    group.add_argument('--decisions', type=Path, help='JSON object: source_duration, delete_cues [{idx, reason}]')
    group.add_argument('--chunks', type=Path, help='JSON reviewed speech-chunk decisions with cue grouping')
    args = parser.parse_args()
    if args.chunks:
        try:
            if not args.out_dir:
                raise ValueError('--chunks needs --out-dir')
            result = run_chunks(args)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.CalledProcessError) as error:
            print(json.dumps({'error': str(error), 'video_encoded': False, 'familiar_run': False}, ensure_ascii=False))
            return 2
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result['pass'] else 1
    if not (args.source_script and args.srt and args.fps):
        parser.error('--audit-edl and --decisions need --source-script, --srt and --fps')
    try:
        if not math.isfinite(args.fps) or args.fps <= 0:
            raise ValueError('FPS must be finite and positive')
        scope = load_planner(args.source_script, args.fps)
        cues = scope['read_srt'](args.srt)
        if not cues or len({c['idx'] for c in cues}) != len(cues):
            raise ValueError('Need nonempty SRT with unique cue IDs')
        if args.audit_edl:
            data = json.loads(args.audit_edl.read_text(encoding="utf-8"))
            segments = data['keep_segments']
            total = float(data['source_duration'])
        else:
            data = json.loads(args.decisions.read_text(encoding="utf-8"))
            total = float(data['source_duration'])
            removed = data['delete_cues']
            if any(not row['reason'].strip() for row in removed):
                raise ValueError('Each deleted cue needs an explicit contextual reason')
            ids = {c['idx'] for c in cues}
            if any(row['idx'] not in ids for row in removed):
                raise ValueError('Decision references an absent source cue')
            if len({row['idx'] for row in removed}) != len(removed):
                raise ValueError('Duplicate deletion decisions')
            if len(removed) == len(cues):
                raise ValueError('Cannot delete all source speech')
            scope['DECISIONS'] = {row['idx']: ('delete', row['reason']) for row in removed}
            segments, _cuts = scope['plan'](cues, total)
        result = audit(scope, cues, segments, total)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result['timeline_pass'] else 1
    except (OSError, ValueError, KeyError, TypeError, IndexError, ZeroDivisionError) as error:
        print(json.dumps({'error': str(error), 'video_encoded': False, 'familiar_run': False}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
