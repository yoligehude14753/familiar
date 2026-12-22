# Test temporal scoring with temporary synthetic algorithm data only, never a formal demo.
# Run: python3 -B -I -m unittest discover -s core/catalog/inspiration/scene-local-003/tests -v
# Requires Python standard library. Temporary evidence and CLI files are deleted after each test.
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "evaluate_memory.py"
spec = importlib.util.spec_from_file_location("evaluate_memory", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=SCRIPT.parents[1])
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.events = [
            {"id": "a", "conversation_id": "c", "at": 1, "key": "slot", "op": "assert", "value": "first"},
            {"id": "b", "conversation_id": "c", "at": 3, "key": "slot", "op": "assert", "value": "second"},
            {"id": "r", "conversation_id": "c", "at": 5, "key": "slot", "op": "retract", "target": "b"},
            {"id": "d", "conversation_id": "c", "at": 8, "key": "slot", "op": "assert", "value": "third"},
        ]
        self.seal()

    def seal(self):
        records = [{k: v for k, v in e.items() if k != "source"} for e in self.events]
        blob = ("\n".join(json.dumps(e) for e in records) + "\n").encode()
        (self.root / "source.jsonl").write_bytes(blob)
        for line, event in enumerate(self.events, 1):
            event["source"] = {"path": "source.jsonl", "line": line, "sha256": hashlib.sha256(blob).hexdigest()}

    def score(self, at=3, answer="second", ids=None, key="slot", conversation="c"):
        query = {"id": "q", "conversation_id": conversation, "at": at, "key": key}
        response = {"id": "q", "answer": answer, "evidence_ids": ["b"] if ids is None else ids}
        return module.evaluate(self.events, [query], [response], self.root)

    def test_latest(self):
        self.assertTrue(self.score()["rows"][0]["correct"])

    def test_old_value_fails(self):
        self.assertFalse(self.score(answer="first", ids=["a"])["rows"][0]["correct"])

    def test_historical_query_excludes_future(self):
        self.assertTrue(self.score(at=2, answer="first", ids=["a"])["rows"][0]["correct"])

    def test_before_any_event_unknown(self):
        self.assertTrue(self.score(at=0, answer=None, ids=[])["rows"][0]["correct"])

    def test_withdrawn_value_fails(self):
        self.assertFalse(self.score(at=5)["rows"][0]["answer_correct"])

    def test_no_resurrection(self):
        result = self.score(at=6, answer="first", ids=["a"])
        self.assertIsNone(result["rows"][0]["expected_answer"])
        self.assertFalse(result["rows"][0]["correct"])

    def test_withdrawal_unknown_has_independent_evidence(self):
        row = self.score(at=5, answer=None, ids=["r"])["rows"][0]
        self.assertTrue(row["correct"])
        self.assertEqual(row["source"]["line"], 3)

    def test_missing_key_unknown(self):
        self.assertTrue(self.score(answer=None, ids=[], key="absent")["rows"][0]["correct"])

    def test_unfounded_answer_fails(self):
        self.assertFalse(self.score(key="absent")["rows"][0]["answer_correct"])

    def test_other_conversation_no_leak(self):
        self.assertTrue(self.score(answer=None, ids=[], conversation="other")["rows"][0]["correct"])

    def test_later_assert_restores_knowledge(self):
        self.assertTrue(self.score(at=8, answer="third", ids=["d"])["rows"][0]["correct"])

    def test_unordered_events_sorted(self):
        self.events.reverse()
        self.assertTrue(self.score()["rows"][0]["correct"])

    def test_retract_superseded_assert_does_not_remove_latest(self):
        self.events[2]["target"] = "a"
        self.seal()
        self.assertTrue(self.score(at=6)["rows"][0]["correct"])

    def test_repeated_retract_no_resurrection(self):
        self.events.insert(3, {"id": "rr", "conversation_id": "c", "at": 6, "key": "slot", "op": "retract", "target": "b"})
        self.seal()
        self.assertTrue(self.score(at=7, answer=None, ids=["r"])["rows"][0]["correct"])

    def test_self_reported_correctness_ignored(self):
        q = [{"id": "q", "conversation_id": "c", "at": 3, "key": "slot"}]
        r = [{"id": "q", "answer": "first", "evidence_ids": ["a"], "correct": True, "verified": True}]
        self.assertEqual(module.evaluate(self.events, q, r, self.root)["counts"]["correct"], 0)

    def test_correct_value_bad_or_future_citation_fails(self):
        for ids in (["fake"], ["d"], ["a"], []):
            with self.subTest(ids=ids):
                row = self.score(ids=ids)["rows"][0]
                self.assertTrue(row["answer_correct"])
                self.assertFalse(row["correct"])

    def test_hash_tampering_rejected(self):
        (self.root / "source.jsonl").write_text("{}\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            self.score()

    def test_source_content_mismatch_rejected(self):
        self.events[0]["value"] = "tampered"
        with self.assertRaisesRegex(ValueError, "differs"):
            self.score()

    def test_missing_source_rejected(self):
        del self.events[0]["source"]
        with self.assertRaises(ValueError):
            self.score()

    def test_path_escape_rejected(self):
        self.events[0]["source"]["path"] = "../scripts/evaluate_memory.py"
        with self.assertRaisesRegex(ValueError, "escapes"):
            self.score()

    def test_invalid_temporal_events_rejected(self):
        original = copy.deepcopy(self.events)
        for changes in ({"at": 1}, {"at": True}, {"at": -1}, {"target": "absent"}, {"target": "d"}, {"key": "other"}):
            with self.subTest(changes=changes):
                self.events = copy.deepcopy(original)
                self.events[2].update(changes)
                self.seal()
                with self.assertRaises(ValueError):
                    self.score()

    def test_duplicate_ids_rejected(self):
        self.events.append(copy.deepcopy(self.events[0]))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.score()

    def test_missing_failed_invalid_in_denominator(self):
        queries = [{"id": str(i), "conversation_id": "c", "at": 3, "key": "slot"} for i in range(4)]
        responses = [{"id": "0", "answer": "second", "evidence_ids": ["b"]},
                     {"id": "1", "status": "failed"}, {"id": "2", "answer": ""}]
        report = module.evaluate(self.events, queries, responses, self.root)
        self.assertEqual(report["accuracy"], .25)
        for key in ("scored", "failed", "invalid", "missing"):
            self.assertEqual(report["counts"][key], 1)

    def test_duplicate_and_orphan_responses_rejected(self):
        q = [{"id": "q", "conversation_id": "c", "at": 3, "key": "slot"}]
        for r in ([{"id": "q"}, {"id": "q"}], [{"id": "other"}]):
            with self.assertRaises(ValueError):
                module.evaluate(self.events, q, r, self.root)

    def test_empty_queries_no_fabricated_score(self):
        self.assertIsNone(module.evaluate(self.events, [], [], self.root)["accuracy"])

    def test_cli_roundtrip(self):
        inputs = {"events": self.events, "queries": [{"id": "q", "conversation_id": "c", "at": 3, "key": "slot"}],
                  "responses": [{"id": "q", "answer": "second", "evidence_ids": ["b"]}]}
        command = [sys.executable, "-B", "-I", str(SCRIPT), "--evidence-root", str(self.root), "--output", str(self.root / "report.json")]
        for name, value in inputs.items():
            path = self.root / (name + ".json")
            path.write_text(json.dumps(value), encoding="utf-8")
            command.extend(["--" + name, str(path)])
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads((self.root / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["accuracy"], 1)
        self.assertIsNone(report["run_id"])
        self.assertIn("sha256", report["inputs"]["events"])
        self.events[0]["value"] = "tampered"
        (self.root / "events.json").write_text(json.dumps(self.events), encoding="utf-8")
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 2)
        self.assertIn("input rejected", result.stderr)


if __name__ == "__main__":
    unittest.main()
