# 校验 b-031 口播精剪：删留规划、字幕重建、原始字幕交叉说明和剪后读回检查。
# 运行：uv run --project core pytest -q --import-mode=importlib core/catalog/inspiration/b-031/tests
# 依赖：ffmpeg 与 ffprobe，缺失时跳过媒体相关用例。
import copy
import importlib.util
import json
import shutil
from pathlib import Path
import unittest

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location('talking_head', ROOT / 'scripts/talking_head.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
DECISIONS = json.loads((ROOT / 'fixtures/decisions.json').read_text(encoding="utf-8"))
EXPECTED = json.loads((ROOT / 'fixtures/expected.json').read_text(encoding="utf-8"))
HAS_FFMPEG = bool(shutil.which('ffmpeg') and shutil.which('ffprobe'))


class TalkingHeadAdapterTest(unittest.TestCase):
    def test_rejects_bisected_subtitle(self):
        scope = {'mapper': lambda segments: (lambda t: t, 2.0)}
        cues = [{'idx': 1, 'start': 0.0, 'end': 1.0, 'text': 'x'}]
        result = mod.audit(scope, cues, [(0.2, 0.8)], 1.0)
        self.assertFalse(result['timeline_pass'])
        self.assertEqual(result['bisected_cue_ids'], [1])

    def test_vtt_parser_reads_all_cues(self):
        cues = mod.read_vtt(ROOT / 'fixtures/lesson-07-autocaption.vtt')
        self.assertEqual([c['idx'] for c in cues], list(range(1, 11)))
        self.assertAlmostEqual(cues[0]['start'], 1.194)

    def test_recorded_outputs_match_expected(self):
        srt = (ROOT / 'references/local-run/clean.srt').read_text(encoding="utf-8")
        texts = [block.split('\n', 2)[2].strip() for block in srt.strip().split('\n\n')]
        self.assertEqual(texts, EXPECTED['cue_texts'])
        report = json.loads((ROOT / 'references/local-run/crossing-report.json').read_text(encoding="utf-8"))
        self.assertTrue(all(r['explained'] for r in report))
        for status, ids in EXPECTED['raw_vtt'].items():
            self.assertEqual(sorted(r['idx'] for r in report if r['status'] == status), ids)
        result = json.loads((ROOT / 'references/local-run/chunks-stdout.json').read_text(encoding="utf-8"))
        self.assertTrue(result['pass'])
        self.assertEqual(result['verify']['video_frames'], EXPECTED['clean_frames'])


@unittest.skipUnless(HAS_FFMPEG, 'ffmpeg unavailable')
class ChunkPlanTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spans, cls.total = mod.speech_chunks(ROOT / 'fixtures/lesson-07-raw.mp4', -35, 0.15)

    def plan(self, decisions=None):
        return mod.plan_chunks(copy.deepcopy(decisions or DECISIONS), self.spans, self.total)

    def test_plan_matches_expected(self):
        chunks, segments = self.plan()
        self.assertEqual(len(chunks), EXPECTED['chunks'])
        self.assertEqual([c['text'] for c in chunks if c['action'] == 'delete'], EXPECTED['deleted'])
        frames = sum(round(b * 30) - round(a * 30) for a, b in segments)
        self.assertEqual(frames, EXPECTED['clean_frames'])

    def test_no_deleted_chunk_survives(self):
        chunks, segments = self.plan()
        for chunk in chunks:
            if chunk['action'] == 'delete':
                self.assertFalse(any(max(a, chunk['start']) < min(b, chunk['end']) for a, b in segments), chunk['text'])

    def test_historical_cut_leaked_deleted_retake(self):
        historical = json.loads((ROOT / 'fixtures/historical-segments.json').read_text(encoding="utf-8"))['keep_segments']
        chunks, _ = self.plan()
        retake = next(c for c in chunks if c['text'] == '第二个')
        self.assertTrue(any(max(a, retake['start']) < min(b, retake['end']) for a, b in historical))

    def test_rebuilt_cues_stay_inside_segments(self):
        chunks, segments = self.plan()
        cues = mod.rebuild_cues(copy.deepcopy(DECISIONS), chunks, segments)
        self.assertEqual(len(cues), len(EXPECTED['cue_texts']))
        for cue in cues:
            self.assertTrue(any(a <= cue['source_start'] and cue['source_end'] <= b for a, b in segments))
            self.assertLess(cue['start'], cue['end'])

    def test_rejects_cue_using_deleted_chunk(self):
        decisions = copy.deepcopy(DECISIONS)
        decisions['cues'][1]['chunks'] = [3]
        chunks, segments = self.plan(decisions)
        with self.assertRaisesRegex(ValueError, 'deleted chunk'):
            mod.rebuild_cues(decisions, chunks, segments)

    def test_rejects_delete_without_reason(self):
        decisions = copy.deepcopy(DECISIONS)
        decisions['chunks'][3]['reason'] = ''
        with self.assertRaisesRegex(ValueError, 'reason'):
            self.plan(decisions)

    def test_rejects_chunk_count_mismatch(self):
        decisions = copy.deepcopy(DECISIONS)
        decisions['chunks'].pop()
        with self.assertRaisesRegex(ValueError, 'silencedetect found'):
            self.plan(decisions)

    def test_live_verify(self):
        chunks, segments = self.plan()
        cues = mod.rebuild_cues(copy.deepcopy(DECISIONS), chunks, segments)
        result = mod.verify_cut(ROOT / 'fixtures/lesson-07-raw.mp4', segments, cues, DECISIONS, chunks)
        self.assertTrue(result['pass'], result['checks'])


if __name__ == '__main__':
    unittest.main()
