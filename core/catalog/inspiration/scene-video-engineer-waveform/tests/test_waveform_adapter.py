import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location('waveform_diff', ROOT / 'scripts/waveform_diff.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

TINY_A = """$timescale 1ns $end
$scope module tb $end
$var wire 1 ! clk $end
$var wire 1 \" v $end
$var wire 4 # d [3:0] $end
$upscope $end
$enddefinitions $end
#0
0!
1\"
b0 #
#5
1!
#10
0!
b11 #
#15
1!
#20
0!
"""


class WaveformAdapterTest(unittest.TestCase):
    def write(self, folder, name, text):
        path = Path(folder) / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_identical_waveforms_match(self):
        with tempfile.TemporaryDirectory() as temp:
            a = self.write(temp, 'a.vcd', TINY_A)
            b = self.write(temp, 'b.vcd', TINY_A)
            result = mod.compare(a, b, ['tb.*'], 'tb.clk', [('tb.v', 'tb.v')])
        self.assertEqual(result['status'], 'matched')
        self.assertEqual(result['handshakes'][0]['actual']['total'], 2)

    def test_vector_difference_is_located(self):
        with tempfile.TemporaryDirectory() as temp:
            a = self.write(temp, 'a.vcd', TINY_A)
            b = self.write(temp, 'b.vcd', TINY_A.replace('b11 #', 'b10 #'))
            result = mod.compare(a, b, ['tb.d'], 'tb.clk')
        self.assertEqual(result['status'], 'different')
        self.assertEqual(result['first_divergence_time'], 10)
        self.assertEqual(result['differences'][0]['actual_value'], '0011')
        self.assertEqual(result['differences'][0]['expected_value'], '0010')

    def test_timescale_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            a = self.write(temp, 'a.vcd', TINY_A)
            b = self.write(temp, 'b.vcd', TINY_A.replace('1ns', '1ps'))
            with self.assertRaises(ValueError):
                mod.compare(a, b, ['tb.*'])

    def test_patch_context_mismatch_is_rejected(self):
        patch = (ROOT / 'fixtures/fifo_full_off_by_one.patch').read_text(encoding="utf-8")
        with self.assertRaises(ValueError):
            mod.apply_patch('module x;\nendmodule\n', patch)

    def test_patch_applies_to_upstream_fixture(self):
        source = (ROOT / 'fixtures/rtl/axis_fifo.v').read_text(encoding="utf-8")
        patched = mod.apply_patch(source, (ROOT / 'fixtures/fifo_full_off_by_one.patch').read_text(encoding="utf-8"))
        self.assertIn('INJECTED BUG', patched)
        self.assertEqual(len(patched.splitlines()), len(source.splitlines()) + 1)

    @unittest.skipUnless(shutil.which('iverilog') and shutil.which('vvp'), 'Icarus Verilog not installed')
    def test_fixture_end_to_end_matches_independent_expected(self):
        with tempfile.TemporaryDirectory() as temp:
            report = mod.run_fixture(ROOT / 'fixtures', Path(temp))
        expected = json.loads((ROOT / 'fixtures/expected.json').read_text(encoding="utf-8"))
        self.assertTrue(report['acceptance']['passed'], report['acceptance'])
        self.assertEqual(report['first_divergence_time'], expected['first_divergence_time'])

    def test_recorded_run_hashes_match_files(self):
        record = json.loads((ROOT / 'references/local-run/run-record.json').read_text(encoding="utf-8"))
        self.assertEqual(record['exit_code'], 0)
        self.assertTrue(record['acceptance']['passed'])
        for name, digest in record['outputs_sha256'].items():
            self.assertEqual(mod.sha256(ROOT / 'references/local-run' / name), digest, name)


if __name__ == '__main__':
    unittest.main()
