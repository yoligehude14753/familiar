#!/usr/bin/env python3
# Independent boundary tests for route checks, never public demo fixtures.
# Run: python3 -I core/catalog/inspiration/scene-local-028/tests/test_compare.py
# Uses only the standard library and temporary files inside this package's tests directory.
import sys
sys.dont_write_bytecode = True
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('checker', ROOT / 'scripts/compare_explainers.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class Boundaries(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / 'tests')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.evidence = []
        self.put('video', b'test bytes, not a playable movie')
        self.put('narration', 'Test capacity is at most 17 units.')
        self.put('captions', '1\n00:00:00,000 --> 00:00:02,000\nTest capacity is at most 17 units.\n')
        self.put('storyboard', json.dumps({'scenes': [{'start': 0, 'end': 2, 'on_screen_text': ['Test capacity is at most 17 units.']}]}))
        self.put('source', 'Independent boundary assertion for test only.')
        self.put('call_manifest', '{}')
        self.route = {'id': 'test', 'task_version': 'boundary-v1',
                      'artifacts': {k: k for k in ('video', 'captions', 'narration', 'storyboard', 'call_manifest')},
                      'attempts': [{'id': 1, 'seconds': 3, 'evidence': 'call_manifest'},
                                   {'id': 2, 'seconds': None, 'evidence': 'call_manifest'}],
                      'attempt_inventory_complete': True,
                      'audio_publication_state': 'PREVIEW_ONLY'}
        self.bundle = {'schema_version': 1, 'task': {'version': 'boundary-v1', 'duration_seconds': 2},
                       'facts': [{'id': 'capacity', 'source': 'source', 'anchor': 'Test capacity',
                                  'expected': 'at most 17 units'}],
                       'evidence': self.evidence, 'routes': [self.route]}

    def put(self, key, content):
        path = self.base / key
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        ref = {'id': key, 'path': key, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'permission': 'private'}
        self.evidence[:] = [e for e in self.evidence if e['id'] != key] + [ref]

    def report(self):
        return m.compare(self.bundle, self.base)

    def checks(self):
        return {c['id']: c for c in self.report()['routes'][0]['checks']}

    def test_matches_stay_unknown_without_semantic_review(self):
        self.assertEqual(self.checks()['fact.capacity.narration']['status'], 'unknown')
        self.assertEqual(self.checks()['review.av_sync']['status'], 'unknown')
        self.assertEqual(self.checks()['captions.timeline']['status'], 'completed')

    def test_changed_number_and_qualifier_are_detected(self):
        for value in ('Test capacity is at most 18 units.', 'Test capacity is at least 17 units.',
                      'Test capacity is at most 17 kilograms.'):
            self.put('narration', value)
            self.assertEqual(self.checks()['fact.capacity.narration']['status'], 'failed')

    def test_distinct_fact_and_duration_inputs_are_not_fixture_specific(self):
        self.bundle['task']['duration_seconds'] = 7.25
        self.bundle['task']['tolerance_seconds'] = 0.01
        self.bundle['facts'] = [{'id': 'sampling', 'source': 'source',
                                 'anchor': '采样频率', 'expected': '不低于 48 kHz',
                                 'surfaces': ['narration']}]
        self.put('narration', '采样频率不低于 48 kHz。')
        self.assertEqual(self.checks()['fact.sampling.narration']['status'], 'unknown')
        state, issues = m.timeline([{'start': 0, 'end': 3.5}, {'start': 3.5, 'end': 7.25}], 7.25, 0.01)
        self.assertEqual((state, issues), ('completed', []))
        for value in ('采样频率不低于 44.1 kHz。', '采样频率不高于 48 kHz。',
                      '采样频率至少为 48 MHz。'):
            self.put('narration', value)
            self.assertEqual(self.checks()['fact.sampling.narration']['status'], 'failed')

    def test_known_partial_attempt_sum_stays_incomplete(self):
        self.route['attempts'] = [{'id': 1, 'seconds': 12.5, 'evidence': 'call_manifest'}]
        self.route['attempt_inventory_complete'] = False
        timing = self.report()['routes'][0]['timing']
        self.assertEqual(timing['known_seconds_sum'], 12.5)
        self.assertIsNone(timing['total_model_seconds'])
        self.assertEqual(timing['unknown_attempt_ids'], [])

    def test_selected_response_and_later_request_provenance_remain_distinct(self):
        self.route['provenance'] = {'selected_response_attempt': 3, 'request_attempt': 4,
                                    'request_response_pair_verified': False,
                                    'raw_response_note': 'attempt 4 returned content=null'}
        provenance = self.report()['routes'][0]['provenance']
        self.assertEqual(provenance['selected_response_attempt'], 3)
        self.assertEqual(provenance['request_attempt'], 4)
        self.assertFalse(provenance['request_response_pair_verified'])
        self.assertIn('content=null', provenance['raw_response_note'])

    def test_absent_anchor_is_unknown(self):
        self.put('narration', 'No capacity claim here.')
        self.assertEqual(self.checks()['fact.capacity.narration']['status'], 'unknown')

    def test_subtitle_gap_fails(self):
        self.put('captions', '1\n00:00:00,500 --> 00:00:02,000\nTest capacity is at most 17 units.\n')
        self.assertEqual(self.checks()['captions.timeline']['status'], 'failed')

    def test_overlap_and_duration_failure(self):
        state, issues = m.timeline([{'start': 0, 'end': 1.4}, {'start': 1, 'end': 2.5}], 2, 0.05)
        self.assertEqual(state, 'failed')
        self.assertTrue(any('overlap' in i for i in issues))
        self.assertIn('end_duration_mismatch', issues)

    def test_unknown_retry_never_becomes_total(self):
        timing = self.report()['routes'][0]['timing']
        self.assertEqual(timing['known_seconds_sum'], 3)
        self.assertIsNone(timing['total_model_seconds'])
        self.assertEqual(timing['unknown_attempt_ids'], [2])

    def test_missing_step_records_cannot_be_completed(self):
        self.route['steps'] = {'render': {'status': 'completed'}, 'model': {'status': 'completed', 'evidence': 'gone'}}
        self.assertEqual(self.checks()['step.render']['status'], 'missing')
        self.assertEqual(self.checks()['step.model']['status'], 'missing')

    def test_self_or_historical_review_is_not_independent(self):
        review = {'topic': 'independent_qa', 'reviewer': 'test reviewer', 'independent': False,
                  'historical': False, 'task_version': 'boundary-v1', 'result': 'pass',
                  'video_sha256': next(e['sha256'] for e in self.evidence if e['id'] == 'video'), 'evidence': 'source'}
        self.route['reviews'] = [review]
        self.assertEqual(self.checks()['review.independent_qa']['status'], 'unknown')
        review.update(independent=True, historical=True)
        self.assertEqual(self.checks()['review.independent_qa']['status'], 'unknown')
        review['historical'] = False
        self.assertEqual(self.checks()['review.independent_qa']['status'], 'completed')
        review['video_sha256'] = '0' * 64
        self.assertEqual(self.checks()['review.independent_qa']['status'], 'unknown')

    def test_preview_edits_and_publish_boundary(self):
        self.route['editing_steps'] = [{'operation': 'test repair', 'evidence': 'source'}]
        report = self.report()
        self.assertEqual(self.checks()['audio.publication']['status'], 'failed')
        self.assertEqual(report['routes'][0]['editing_steps'], self.route['editing_steps'])
        self.assertIsNone(report['run_id'])
        self.assertEqual(report['publish_state'], 'blocked')
        self.assertIsNone(report['ranking'])

    def test_hash_mismatch_and_missing_source(self):
        (self.base / 'narration').write_text('tampered', encoding="utf-8")
        self.assertEqual(self.checks()['artifact.narration']['status'], 'failed')
        (self.base / 'source').unlink()
        self.assertEqual(self.checks()['facts.baseline']['status'], 'missing')

    def test_markdown_preamble_and_scene_headings_are_excluded(self):
        markdown = '# Title\n\n- source metadata\n\n## 00:00 Scene one\nLine one.\n\n## 00:10 Scene two\nLine two.'
        self.assertEqual(m.narration_body(markdown), 'Line one.\nLine two.')
        self.route['narration_format'] = 'scene_markdown'
        self.put('narration', markdown)
        self.put('captions', '1\n00:00:00,000 --> 00:00:02,000\nLine one. Line two.\n')
        self.assertEqual(self.checks()['captions.narration_text']['status'], 'completed')

    def test_invalid_time_and_nonfinite_rejected(self):
        for stamp in ('00:99:00.000', '00:00:99.000', -1, float('nan')):
            with self.assertRaises(ValueError):
                m.timestamp(stamp)

    def test_na_reason_and_denominator(self):
        self.route['steps'] = {'editing': {'status': 'not_applicable', 'reason': 'test no edit'}}
        route = self.report()['routes'][0]
        self.assertEqual(route['applicable_check_denominator'], len(route['checks']) - 1)
        self.assertGreater(route['counts']['missing'], 0)

    def test_version_mismatch_rejected(self):
        self.route['task_version'] = 'other'
        with self.assertRaises(ValueError):
            self.report()


if __name__ == '__main__':
    unittest.main(verbosity=2)
