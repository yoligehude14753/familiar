# Compute timestamped call metrics and validate a current assessment against exact cues.
# Run: python3 -I review_call.py --srt INPUT --speaker NAME --other NAME --output OUTPUT [--assessment JSON --handbook FILE]
# Requires Python 3 standard library; speaker-labelled SRT and authorized current materials.
import argparse
import hashlib
import json
import re
from pathlib import Path


def timestamp(value):
    m = re.fullmatch(r'(\d{2,}):([0-5]\d):([0-5]\d)[,.](\d{3})', value)
    if not m:
        raise ValueError('invalid timestamp: ' + value)
    h, minute, sec, ms = map(int, m.groups())
    return h * 3600 + minute * 60 + sec + ms / 1000


def parse_srt(text, speakers):
    if len(set(speakers)) != 2 or not all(speakers):
        raise ValueError('two distinct speaker labels required')
    cues = []
    for block in re.split(r'\n\s*\n', text.lstrip('﻿').strip()):
        lines = block.strip().splitlines()
        if len(lines) < 3 or not lines[0].isdigit():
            raise ValueError('empty or malformed SRT cue')
        times = re.fullmatch(r'(\S+)\s+-->\s+(\S+)', lines[1])
        if not times:
            raise ValueError('invalid cue interval')
        start, end = map(timestamp, times.groups())
        body = ' '.join(lines[2:])
        label = re.match(r'^([^：:]+)[：:]\s*(.+)$', body)
        if not label or label[1] not in speakers:
            raise ValueError('missing or unknown speaker')
        idx = int(lines[0])
        if end <= start or (cues and (start < cues[-1]['end'] or idx <= cues[-1]['cue_id'])):
            raise ValueError('overlapping, unordered or nonpositive cue interval')
        cues.append(dict(cue_id=idx, start=start, end=end, speaker=label[1], text=label[2]))
    if not cues or any(not any(c['speaker'] == s for c in cues) for s in speakers):
        raise ValueError('both speakers must have cues')
    return cues


def metrics(cues, speaker, other):
    durations = {s: sum(c['end'] - c['start'] for c in cues if c['speaker'] == s) for s in (speaker, other)}
    turns, turn = [], []
    for cue in cues:
        if cue['speaker'] == speaker:
            turn.append(cue)
        elif turn:
            turns.append(turn)
            turn = []
    if turn:
        turns.append(turn)
    longest = max(turns, key=lambda t: t[-1]['end'] - t[0]['start'])
    return {'cue_count': len(cues), 'speech_seconds': {s: round(v, 1) for s, v in durations.items()},
            'reviewed_speaker': speaker, 'talk_ratio': round(durations[speaker] / sum(durations.values()), 3),
            'question_marks': sum(c['text'].count('?') + c['text'].count('？') for c in cues if c['speaker'] == speaker),
            'longest_turn': {'cue_ids': [c['cue_id'] for c in longest], 'start': longest[0]['start'],
                             'end': longest[-1]['end'], 'elapsed_seconds': round(longest[-1]['end'] - longest[0]['start'], 1)},
            'method': 'Speech seconds sum cue durations; turn elapsed includes pauses. Question marks are punctuation, not discovery intent. No ASR/audio verification.'}


def validate_assessment(assessment, cues, handbook):
    by_id = {c['cue_id']: c for c in cues}
    rubric = assessment.get('rubric')
    if not isinstance(rubric, list) or not rubric or len(set(rubric)) != len(rubric):
        raise ValueError('explicit unique rubric required')
    scores = assessment.get('scores', [])
    if len(scores) != len(rubric) or {s.get('dimension') for s in scores} != set(rubric):
        raise ValueError('score each rubric dimension exactly once')
    fixes = assessment.get('fixes', [])
    if len(fixes) != 3 or not str(assessment.get('practice_focus', '')).strip():
        raise ValueError('three fixes and one practice focus required')
    for row in scores + fixes:
        evidence = row.get('evidence')
        if not isinstance(evidence, list) or not evidence:
            raise ValueError('every score and fix needs cue evidence')
        for ref in evidence:
            cue = by_id.get(ref.get('cue_id'))
            if not cue or ref.get('speaker') != cue['speaker'] or not ref.get('quote') or ref['quote'] not in cue['text']:
                raise ValueError('quote or speaker does not match cited cue')
            ref.update(start=cue['start'], end=cue['end'])
        if not row.get('reason') or not row.get('handbook_quote') or row['handbook_quote'] not in handbook:
            raise ValueError('exact handbook quote and reason required')
        if row in scores and (type(row.get('score')) is not int or not 1 <= row['score'] <= 5):
            raise ValueError('score outside 1..5')
        if row in fixes and not row.get('replacement'):
            raise ValueError('fix requires replacement expression')
    return assessment


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--srt', required=True)
    p.add_argument('--speaker', required=True)
    p.add_argument('--other', required=True)
    p.add_argument('--assessment')
    p.add_argument('--handbook')
    p.add_argument('--output', required=True)
    args = p.parse_args()
    try:
        inputs = [Path(args.srt)] + ([Path(args.assessment), Path(args.handbook)] if args.assessment and args.handbook else [])
        if Path(args.output).resolve() in [f.resolve() for f in inputs]:
            raise ValueError('output must differ from inputs')
        if bool(args.assessment) != bool(args.handbook):
            raise ValueError('assessment and handbook must be supplied together')
        cues = parse_srt(Path(args.srt).read_text(encoding='utf-8-sig'), [args.speaker, args.other])
        result = {'status': 'metrics_only', 'metrics': metrics(cues, args.speaker, args.other), 'cues': cues,
                  'input_sha256': {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in inputs}}
        if args.assessment:
            result['assessment'] = validate_assessment(json.loads(Path(args.assessment).read_text(encoding="utf-8")), cues, Path(args.handbook).read_text(encoding="utf-8"))
            result['status'] = 'assessment_evidence_checked'
        result['limits'] = ['Human/agent judgment is not independently verified by quote validation.', 'Single-call coaching is not an employee performance conclusion.']
        Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding="utf-8")
        print(json.dumps({'status': result['status'], 'cue_count': len(cues)}))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        p.exit(2, 'blocked: ' + str(exc) + '\n')


if __name__ == '__main__':
    main()
