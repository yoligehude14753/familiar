# Exercise the replay checker using synthetic algorithm inputs, never public fixtures.
# Run: python3 -I -B -m unittest discover -s core/catalog/inspiration/scene-local-052/tests -v
# Requires standard library only. No private source assets or model calls.
import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("check_replay", ROOT / "scripts/check_replay.py")
checker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checker)


def sample(prefix="x", cause="阀门关闭", result="水流停止"):
    causal_text = cause + "导致" + result
    texts = [cause, result, causal_text]
    sources = [{"id": prefix + str(i), "text": t, "at": f"t{i}"} for i, t in enumerate(texts)]
    def record(i):
        return {"id": prefix + "f" + str(i), "text": texts[i], "at": sources[i]["at"],
                "refs": [{"source_id": sources[i]["id"], "start": 0,
                          "end": len(texts[i]), "quote": texts[i]}]}
    edge = record(2)
    edge.pop("at")
    edge.update({"id": prefix + "edge", "from": prefix + "f0", "to": prefix + "f1", "relation": "causes"})
    graph = {"checkpoint": prefix + "checkpoint", "facts": [record(0), record(1)], "edges": [edge]}
    return {"schema_version": 1, "sources": sources, "original": graph,
            "replay": copy.deepcopy(graph), "requirements": {"facts": [], "edges": [edge["id"]]}}


class ReplayTests(unittest.TestCase):
    def codes(self, data):
        return {f["code"] for f in checker.check(data)["consistency"]["failures"]}

    def test_different_inputs_pass_with_trace(self):
        for args in [("a", "阀门关闭", "水流停止"), ("b", "Circuit opened", "Motor stopped"),
                     ("c", "🌧雨落", "地面湿润")]:
            with self.subTest(args=args):
                report = checker.check(sample(*args))
                self.assertTrue(report["consistency"]["passed"])
                self.assertEqual(len(report["consistency"]["traces"]), 3)
                self.assertEqual(report["retention"]["facts"]["required"], 2)

    def test_deleted_cause_detected_despite_smaller_size(self):
        data = sample()
        intact = checker.check(data)
        data["replay"]["edges"] = []
        broken = checker.check(data)
        self.assertIn("missing_required_edge", self.codes(data))
        self.assertGreater(broken["size"]["reduction_fraction"], intact["size"]["reduction_fraction"])
        self.assertFalse(broken["consistency"]["passed"])
        self.assertFalse(broken["size"]["used_for_consistency"])

    def test_reversed_edge_and_changed_relation(self):
        for field, value in [("from", "xf1"), ("relation", "correlates")]:
            data = sample()
            data["replay"]["edges"][0][field] = value
            self.assertIn("changed_original_record", self.codes(data))

    def test_missing_endpoint(self):
        data = sample()
        data["replay"]["facts"].pop()
        self.assertTrue({"missing_required_fact", "dangling_endpoint"} <= self.codes(data))

    def test_quote_offset_text_and_time_mutations(self):
        for field, value in [("start", 1), ("end", True), ("end", 999), ("quote", "无证据")]:
            data = sample()
            data["replay"]["facts"][0]["refs"][0][field] = value
            self.assertIn("quote_mismatch", self.codes(data))
        data = sample()
        data["replay"]["facts"][0]["text"] = "反向结论"
        self.assertIn("text_not_exact_quote", self.codes(data))
        data = sample()
        data["replay"]["facts"][0]["at"] = "another-time"
        self.assertIn("time_mismatch", self.codes(data))

    def test_checkpoint(self):
        data = sample()
        data["replay"]["checkpoint"] = "later"
        self.assertIn("checkpoint_mismatch", self.codes(data))

    def test_unsupported_fact_even_with_real_quote(self):
        data = sample()
        extra = copy.deepcopy(data["replay"]["facts"][0])
        extra["id"] = "invented"
        data["replay"]["facts"].append(extra)
        self.assertIn("unsupported_id", self.codes(data))

    def test_duplicate_ids_and_unknown_or_empty_requirements(self):
        for mutation in [lambda d: d["replay"]["facts"].append(d["replay"]["facts"][0]),
                         lambda d: d["requirements"].update(edges=[]),
                         lambda d: d["requirements"].update(facts=["unknown"]),
                         lambda d: d["requirements"].update(edges=["xedge", "xedge"]),
                         lambda d: d["sources"].clear()]:
            data = sample()
            mutation(data)
            with self.assertRaises(checker.InvalidInput):
                checker.check(data)

    def test_original_is_checked_independently(self):
        data = sample()
        data["original"]["facts"][0]["refs"][0]["quote"] = "forged"
        with self.assertRaises(checker.InvalidInput):
            checker.check(data)

    def test_optional_deletion_and_size_not_acceptance(self):
        data = sample()
        data["requirements"] = {"facts": ["xf0"], "edges": []}
        data["replay"]["facts"].pop()
        data["replay"]["edges"] = []
        self.assertTrue(checker.check(data)["consistency"]["passed"])
        data["replay"]["padding"] = "large" * 1000
        report = checker.check(data)
        self.assertLess(report["size"]["reduction_fraction"], 0)
        self.assertTrue(report["consistency"]["passed"])

    def test_hash_changes_with_oracle_and_input(self):
        data = sample()
        first = checker.check(data)
        data["requirements"]["facts"] = ["xf0"]
        second = checker.check(data)
        self.assertNotEqual(first["requirements_sha256"], second["requirements_sha256"])
        self.assertNotEqual(first["input_sha256"], second["input_sha256"])

    def test_cli_exit_codes(self):
        # Temporary test inputs stay inside this authorized scene directory and are removed.
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            path = Path(directory) / "input.json"
            for mode, expected in [("valid", 0), ("deleted", 1), ("invalid", 2)]:
                data = sample()
                if mode == "deleted":
                    data["replay"]["edges"] = []
                if mode == "invalid":
                    data["requirements"] = None
                path.write_text(json.dumps(data), encoding="utf-8")
                proc = subprocess.run([sys.executable, "-I", "-B", str(ROOT / "scripts/check_replay.py"),
                                       "--input", str(path)], capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
                self.assertIsInstance(json.loads(proc.stdout), dict)


if __name__ == "__main__":
    unittest.main()
