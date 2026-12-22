#!/usr/bin/env python3
# Bind the two researched K3 routes to local paths without copying private material.
# Run: python3 -I import_history.py --source-root DIR --glm52-video FILE --v4flash-video FILE --output bundle.json
# Requires Python 3.11+ and the original local call/content records. Never runs source scripts.
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def build(root, videos):
    refs, routes = [], []

    def bind(route, name, path):
        if not path.is_file():
            return None
        if any(p.is_symlink() for p in (path, *path.parents)):
            raise ValueError('symlink input forbidden')
        key = f'{route}.{name}'
        refs.append({'id': key, 'path': str(path.resolve()), 'sha256': digest(path),
                     'permission': 'private', 'license_evidence': None, 'usage': 'method_reference'})
        return key

    for route_id, video in videos.items():
        folder = root / route_id
        call = json.loads((folder / 'call_manifest.json').read_text(encoding="utf-8"))
        artifacts = {kind: bind(route_id, kind, path) for kind, path in {
            'video': video, 'captions': folder / 'content/captions.srt',
            'storyboard': folder / 'content/storyboard.json', 'narration': folder / 'content/narration.md',
            'call_manifest': folder / 'call_manifest.json'}.items()}
        call_ref = artifacts['call_manifest']
        attempts = []
        for attempt in call.get('attempts', [call]):
            value = attempt.get('latency_seconds')
            attempts.append({'id': attempt.get('attempt', 1), 'seconds': value if type(value) in (int, float) else None,
                             'recorded_seconds': value, 'evidence': call_ref,
                             'status': attempt.get('status', 'recorded'),
                             'validation': attempt.get('validation'),
                             'usable_response': attempt.get('usable_response'),
                             'purpose': attempt.get('purpose'),
                             'usage': attempt.get('usage'), 'response_sha256': attempt.get('response_sha256')})
        facts_ref = bind(route_id, 'facts_and_boundaries', folder / 'content/facts_and_boundaries.md')
        request_ref = bind(route_id, 'redacted_request', folder / 'request_redacted.json')
        historical_qa = bind(route_id, 'historical_qa', folder / ('qa_independent/independent_qa_report.json'
                                  if route_id == 'glm52' else 'qa_independent/report.md'))
        audio_state = 'unknown'
        audio_detail = None
        if route_id == 'glm52' and historical_qa:
            qa = json.loads((folder / 'qa_independent/independent_qa_report.json').read_text(encoding="utf-8"))
            audio_detail = {k: qa.get('audio_preview', {}).get(k) for k in
                            ('classification', 'max_speed_factor', 'cues_over_1_25', 'cue21_speed_factor')}
            audio_state = audio_detail.get('classification') or 'unknown'
        raw = bind(route_id, 'raw_response', folder / 'raw_response.txt')
        timing_ref = bind(route_id, 'audio_timing', folder / 'audio/final/timing_report.json')
        audio_ref = bind(route_id, 'audio_mix', folder / 'audio/final/mix.m4a')
        provenance = {'historical': True, 'final_raw_response': raw,
                      'model_identity': 'imported_manifest_claim_not_independently_verified',
                      'call_manifest': call_ref, 'historical_qa': historical_qa,
                      'facts_and_boundaries': facts_ref, 'redacted_request': request_ref,
                      'historical_audio_preview': audio_detail,
                      'response_identity_and_usage_not_inferred_from_body': True}
        edits = [{'operation': 'comparison_view_excludes_markdown_preamble_and_headings',
                  'evidence': artifacts['narration'], 'changes_source_file': False}]
        if route_id == 'glm52':
            provenance['caption_derivation'] = call.get('validation', {}).get('caption_derivation')
            edits.append({'operation': 'caption_derivation_from_storyboard_not_speech_alignment', 'evidence': call_ref})
        else:
            provenance.update({'content_provenance': call.get('content_provenance'),
                               'raw_response_note': call.get('raw_response_note'),
                               'request_attempt': 4, 'request_evidence': request_ref,
                               'selected_response_attempt': 3,
                               'request_response_pair_verified': False})
            edits.append({'operation': 'editorial_boundary_sanitization',
                          'recorded': call.get('content_validation', {}).get('editorial_boundary_sanitization'),
                          'evidence': call_ref})
        routes.append({'id': route_id, 'task_version': 'k3-historical-20260717', 'artifacts': artifacts,
                       'attempts': attempts, 'attempt_inventory_complete': False,
                       'narration_format': 'scene_markdown',
                       'steps': {'model': {'status': 'completed', 'evidence': call_ref},
                                 'editing': {'status': 'completed', 'evidence': call_ref},
                                 'audio': {'status': 'completed' if timing_ref and audio_ref else 'missing', 'evidence': audio_ref},
                                 'render': {'status': 'missing', 'reason': 'render event evidence not imported'}},
                       'timing': {}, 'reviews': [], 'provenance': provenance, 'editing_steps': edits,
                       'audio_publication_state': audio_state})
    return {'schema_version': 1, 'task': {'version': 'k3-historical-20260717', 'duration_seconds': 270,
                                        'tolerance_seconds': 0.05},
            'facts': [], 'evidence': refs, 'routes': routes,
            'import_limitations': ['historical locator only, not public demo', 'no independent fact baseline imported',
                                   'render and phase timings unimported, remain missing',
                                   'historical QA not accepted as current independent review']}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source-root', required=True, type=Path)
    p.add_argument('--glm52-video', required=True, type=Path)
    p.add_argument('--v4flash-video', required=True, type=Path)
    p.add_argument('--output', required=True, type=Path)
    args = p.parse_args()
    bundle = build(args.source_root, {'glm52': args.glm52_video, 'v4flash': args.v4flash_video})
    paths = {Path(ref['path']).resolve() for ref in bundle['evidence']}
    if args.output.resolve() in paths:
        raise ValueError('output cannot overwrite evidence')
    args.output.write_text(json.dumps(bundle, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding="utf-8")
    print(json.dumps({'routes': len(bundle['routes']), 'copied_source_files': 0, 'run_id': None}))


if __name__ == '__main__':
    main()
