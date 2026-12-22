import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location('long_video', ROOT / 'scripts/long_video.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class LongVideoAdapterTest(unittest.TestCase):
    def test_rejects_clip_outside_source(self):
        with self.assertRaises(ValueError):
            mod.plan({'PAD': 0.2, 'parse_srt': lambda _: {1: (0.0, 2.0, 'x')}},
                     {1: (0.0, 2.0, 'x')}, 2.0,
                     [{'first': 1, 'last': 1, 'title': 'clip'}], 0, 10)

    def test_fixture_plan_matches_independent_pad(self):
        scope = mod.load_source(ROOT / 'scripts/source_build.py')
        cues = scope['parse_srt'](ROOT / 'fixtures/lecture-window.srt')
        rows = json.loads((ROOT / 'fixtures/selection.json').read_text(encoding='utf-8'))['clips']
        clip = mod.plan(scope, cues, 41.766667, rows, 5, 15)['clips'][0]
        self.assertEqual((clip['start'], clip['end'], clip['duration']), (6.858, 13.798, 6.94))
        self.assertEqual([(s['start'], s['end']) for s in clip['subtitles']], [(0.2, 2.286), (2.586, 6.74)])

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'ffmpeg needed')
    def test_cut_writes_clip_and_srt(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            done = subprocess.run([sys.executable, '-I', str(ROOT / 'scripts/long_video.py'),
                                   '--srt', str(ROOT / 'fixtures/lecture-window.srt'),
                                   '--video', str(ROOT / 'fixtures/lecture-window.mp4'),
                                   '--selection', str(ROOT / 'fixtures/selection.json'),
                                   '--min-seconds', '5', '--max-seconds', '15', '--cut', '--output-dir', tmp],
                                  capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(done.returncode, 0, done.stdout)
            result = json.loads(done.stdout)
            self.assertEqual(result['operation'], 'source_build_clip_cut')
            self.assertTrue((Path(tmp) / 'clip-01.mp4').stat().st_size > 0)
            self.assertIn('第三天一次 第七天再一次', (Path(tmp) / 'clip-01.srt').read_text(encoding='utf-8'))
            self.assertGreaterEqual(result['clips'][0]['file_duration'], 6.9)


if __name__ == '__main__':
    unittest.main()
