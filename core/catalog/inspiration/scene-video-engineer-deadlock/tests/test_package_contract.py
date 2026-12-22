import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('deadlock_analyze', PACKAGE / 'scripts/deadlock_analyze.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class PackageContractTests(unittest.TestCase):
    def test_run_evidence_matches_publish_state(self):
        catalog = json.loads((PACKAGE / 'catalog.json').read_text(encoding="utf-8"))
        self.assertEqual(catalog['entry']['id'], PACKAGE.name)
        evidence, media = catalog['evidence'], catalog['media']
        if catalog['entry']['publish_state'] == 'published':
            # Published only after a Core-verified Familiar run with its own recording.
            self.assertTrue(evidence['verified'])
            self.assertTrue(evidence['run_id'].startswith('insrun_'))
            self.assertEqual(media['recording_kind'], 'actual_run')
            self.assertEqual(media['run_id'], evidence['run_id'])
            run = json.loads((PACKAGE / evidence['run_record']).read_text(encoding="utf-8"))
            self.assertEqual(run['run_id'], evidence['run_id'])
            self.assertTrue(run['outputs'])
        else:
            self.assertEqual(catalog['entry']['publish_state'], 'package_ready')
            self.assertIsNone(media)
            self.assertIsNone(evidence['run_id'])
            self.assertFalse(evidence['verified'])

    def test_cycle_detection_on_small_graph(self):
        edges = {('a', 'b'): '', ('b', 'c'): '', ('c', 'a'): '', ('c', 'd'): ''}
        self.assertEqual(mod.cycles_of(edges), [('a', 'b', 'c')])
        self.assertEqual(mod.cycles_of({('a', 'b'): '', ('b', 'c'): ''}), [])

    def test_summary_line_is_required(self):
        with self.assertRaises(ValueError):
            mod.testbench_summary('no summary here')

    def test_recorded_run_matches_files(self):
        record = json.loads((PACKAGE / 'references/local-run/run-record.json').read_text(encoding="utf-8"))
        self.assertEqual(record['status'], 'analysed')
        verdicts = {case['id']: case['deadlock'] for case in record['cases']}
        self.assertEqual(verdicts, {'no_flow_control': True, 'bubble_free2': True, 'bubble_free3': False})
        for name, digest in record['outputs_sha256'].items():
            self.assertEqual(mod.sha256(PACKAGE / 'references/local-run' / name), digest, name)

    def test_recorded_vcd_reproduces_verdict(self):
        trace = mod.Trace(PACKAGE / 'references/local-run/no_flow_control.vcd')
        result = mod.analyse(trace, 4, 4, 100)
        self.assertTrue(result['deadlock'])
        self.assertEqual(result['deadlock_cycles'][0]['length'], 8)
        self.assertEqual(result['deadlock_cycles'][0]['cycle_edge_transfers_after_formation'], 0)
        live = mod.analyse(mod.Trace(PACKAGE / 'references/local-run/bubble_free3.vcd'), 4, 4, 100)
        self.assertFalse(live['deadlock'])

    @unittest.skipUnless(shutil.which('iverilog') and shutil.which('vvp'), 'Icarus Verilog not installed')
    def test_fixture_end_to_end(self):
        with tempfile.TemporaryDirectory() as temp:
            report = mod.run_fixture(PACKAGE / 'fixtures', Path(temp))
        self.assertEqual(report['status'], 'analysed', [c['acceptance'] for c in report['cases']])


if __name__ == '__main__':
    unittest.main()
