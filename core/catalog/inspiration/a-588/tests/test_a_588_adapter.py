# 校验 a-588 GIF 适配器：本地运行产物与独立期望一致，可用临时环境时重跑编码。
# 运行：uv run --project core pytest -q --import-mode=importlib core/catalog/inspiration/a-588/tests
# 依赖：Pillow；重跑编码需要 uv，否则跳过。
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location('gif_sticker', ROOT / 'scripts/gif_sticker.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
EXPECTED = json.loads((ROOT / 'fixtures/expected.json').read_text(encoding="utf-8"))


class GifAdapterTest(unittest.TestCase):
    def check(self, result):
        self.assertTrue(result['technical_pass'])
        self.assertEqual(result['frames'], EXPECTED['frames'])
        self.assertEqual(result['duration_ms'], EXPECTED['loop_ms'])
        self.assertEqual(set(result['durations_ms']), {EXPECTED['frame_ms']})
        self.assertEqual(result['dimensions'], EXPECTED['size'])
        self.assertLessEqual(result['bytes'], EXPECTED['max_bytes'])
        self.assertLess(result['seam_mean_absolute_rgb_difference'], 5)

    def test_fixture_manifest_files_exist(self):
        manifest = json.loads((ROOT / 'fixtures/frames.json').read_text(encoding="utf-8"))
        self.assertEqual(len(manifest['frames']), EXPECTED['frames'])
        for frame in manifest['frames']:
            self.assertTrue((ROOT / 'fixtures' / frame).is_file())

    def test_recorded_local_run_matches_expected(self):
        self.check(mod.inspect(ROOT / 'references/local-run/goodnight-128.gif', 128, EXPECTED['max_bytes']))

    def test_inspect_rejects_wrong_size(self):
        result = mod.inspect(ROOT / 'references/local-run/goodnight-128.gif', 480, EXPECTED['max_bytes'])
        self.assertFalse(result['technical_pass'])

    def test_encode_reruns_in_ephemeral_env(self):
        if not shutil.which('uv'):
            self.skipTest('uv unavailable')
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'out.gif'
            proc = subprocess.run(['uv', 'run', '--no-project', '--python', '3.12', '--with', 'pillow==11.3.0', '--with', 'numpy==2.3.4',
                                   '--with', 'imageio==2.37.0', 'python', '-I', str(ROOT / 'scripts/gif_sticker.py'), 'encode',
                                   '--source', str(ROOT / 'scripts/vendor/slack-gif-creator'),
                                   '--manifest', str(ROOT / 'fixtures/frames.json'), '--output', str(out),
                                   '--size', '128', '--max-bytes', '204800', '--fps', '8'],
                                  capture_output=True, text=True, cwd=tmp, timeout=600, encoding="utf-8")
            if proc.returncode != 0 and 'Failed to' in proc.stderr:
                self.skipTest('uv could not resolve packages offline')
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.check(mod.inspect(out, 128, EXPECTED['max_bytes']))


if __name__ == '__main__':
    unittest.main()
