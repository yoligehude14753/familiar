import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mod = load('systemc_run', ROOT / 'scripts/systemc_run.py')
replica = load('independent_replica', ROOT / 'fixtures/independent_replica.py')


class SystemCAdapterTest(unittest.TestCase):
    def test_missing_systemc_home_is_reported(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(RuntimeError):
                mod.find_systemc(Path(temp) / 'missing')

    def test_metrics_parse_sc_time_units(self):
        text = ('Fifo size is: 18\nAverage fifo fill depth: 10.9964\nMaximum fifo fill depth: 18\n'
                'Average transfer time per character: 109824 ps\nTotal characters transferred: 100015\n'
                'Total time: 10984 us\n')
        metrics = mod.parse_metrics(text)
        self.assertEqual(metrics['total_time_ns'], 10984000)
        self.assertEqual(metrics['transfer_time_ps'], 109824)

    def test_missing_metric_is_rejected(self):
        with self.assertRaises(ValueError):
            mod.parse_metrics('Fifo size is: 3\n')

    def test_replica_reproduces_expected_file(self):
        expected = json.loads((ROOT / 'fixtures/expected.json').read_text(encoding="utf-8"))
        for size in ('1', '18', '32'):
            result = replica.simulate(int(size))
            self.assertEqual(result['total_time_ns'], expected['simple_perf'][size]['total_time_ns'])
            self.assertEqual(result['max_depth'], expected['simple_perf'][size]['max_depth'])

    def test_replica_park_miller_matches_probe_constant(self):
        generator = replica.park_miller()
        self.assertEqual([next(generator) for _ in range(5)], mod.PARK_MILLER)

    def test_recorded_run_hashes_match_files(self):
        record = json.loads((ROOT / 'references/local-run/run-record.json').read_text(encoding="utf-8"))
        self.assertEqual(record['status'], 'verified')
        self.assertTrue(all(record['acceptance'].values()))
        for name, digest in record['outputs_sha256'].items():
            self.assertEqual(mod.sha256(ROOT / 'references/local-run' / name), digest, name)

    @unittest.skipUnless(os.environ.get('SYSTEMC_HOME'), 'SYSTEMC_HOME not set')
    def test_fixture_end_to_end(self):
        with tempfile.TemporaryDirectory() as temp:
            report = mod.run_fixture(ROOT / 'fixtures', Path(temp), None)
        self.assertEqual(report['status'], 'verified', report['acceptance'])


if __name__ == '__main__':
    unittest.main()
