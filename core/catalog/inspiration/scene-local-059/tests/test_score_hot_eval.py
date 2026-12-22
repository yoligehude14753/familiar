import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "score_hot_eval.py"
SPEC = importlib.util.spec_from_file_location("score_hot_eval", SCRIPT)
score_hot_eval = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(score_hot_eval)


class ScoreProtocolTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "inputs").mkdir()
        task_input = b"synthetic input, unit test only"
        prompt = b"synthetic prompt, unit test only"
        config = b"synthetic configuration, unit test only"
        (self.root / "inputs" / "case-1.txt").write_bytes(task_input)
        (self.root / "prompt.txt").write_bytes(prompt)
        (self.root / "config.json").write_bytes(config)
        task_hash = hashlib.sha256(task_input).hexdigest()
        task_manifest = [{"id": "case-1", "input_sha256": task_hash}]
        manifest_bytes = json.dumps(task_manifest, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
        prompt_hash = hashlib.sha256(prompt).hexdigest()
        config_hash = hashlib.sha256(config).hexdigest()
        self.bundle = {
            "format": "hot-review-records.v1",
            "test_only": True,
            "evaluation": {
                "id": "unit-eval",
                "version": "1",
                "rubric_version": "1",
                "repeats": 2,
                "independent_expected_results": True,
                "sample_set": {
                    "id": "ephemeral-test-cases",
                    "version": "1",
                    "source": "generated inside unit test",
                    "sha256": hashlib.sha256(manifest_bytes).hexdigest(),
                    "permission_status": "unknown",
                },
                "tasks": [
                    {
                        "id": "case-1",
                        "input_ref": "inputs/case-1.txt",
                        "input_sha256": task_hash,
                        "weight": 2,
                        "objective_checks": [{"id": "exact", "path": "/answer", "op": "equals", "expected": "yes", "weight": 1}],
                        "rubric": [{"id": "clarity", "weight": 1, "max_score": 4}],
                    }
                ],
            },
            "models": [{
                "id": "model-x", "version": "test-only", "route": "test-only", "prompt_version": "test-only",
                "prompt_ref": "prompt.txt", "prompt_sha256": prompt_hash,
                "config_ref": "config.json", "config_sha256": config_hash,
            }],
            "runs": [
                {
                    "run_id": "local-record-1",
                    "model_id": "model-x",
                    "repeat": 1,
                    "status": "complete",
                    "started_at": "test-only",
                    "finished_at": "test-only",
                    "task_results": [
                        {
                            "task_id": "case-1",
                            "status": "complete",
                            "output": {"answer": "yes"},
                            "human_scores": [{"id": "clarity", "score": 2, "reason": "test-only boundary assertion"}],
                        }
                    ],
                }
            ],
        }

    def _assert_equals_score(self, expected, actual, *, passed):
        task = self.bundle["evaluation"]["tasks"][0]
        task["objective_checks"] = [{"id": "exact", "path": "/answer", "op": "equals", "expected": expected, "weight": 1}]
        task["rubric"] = []
        row = self.bundle["runs"][0]["task_results"][0]
        row["output"] = {"answer": actual}
        row["human_scores"] = []
        report = score_hot_eval.score_bundle(self.bundle, self.root)
        model = report["models"][0]
        record = model["records"][0]
        self.assertEqual(record["status"], "complete")
        self.assertEqual(record["objective_checks"][0]["passed"], passed)
        self.assertEqual(record["score_percent"], 100.0 if passed else 0.0)
        self.assertEqual(model["completed_denominator"]["score_percent"], 100.0 if passed else 0.0)
        self.assertEqual(model["planned_denominator"]["score_percent"], 50.0 if passed else 0.0)
        self.assertIsNone(report["familiar"]["run_id"])
        self.assertFalse(report["familiar"]["integrated"])
        self.assertEqual(report["publish_state"], "blocked")

    def test_equals_rejects_recursive_bool_number_mismatches(self):
        for left, right in [
            (True, 1), (False, 0), (True, 1.0), (False, 0.0),
            ({"failed": 0}, {"failed": False}),
            ([True], [1]),
            ({"rows": [{"flags": [True, False]}]}, {"rows": [{"flags": [True, 0]}]}),
            ([{"counts": {"failed": 0}}], [{"counts": {"failed": False}}]),
        ]:
            for expected, actual in ((left, right), (right, left)):
                with self.subTest(expected=expected, actual=actual):
                    self._assert_equals_score(expected, actual, passed=False)

    def test_equals_accepts_recursive_numeric_equivalence(self):
        for left, right in [
            (1, 1.0), (0, 0.0),
            ({"count": 2}, {"count": 2.0}),
            ([{"counts": [0, 2.5], "accepted": True}, None], [{"accepted": True, "counts": [0.0, 2.5]}, None]),
        ]:
            for expected, actual in ((left, right), (right, left)):
                with self.subTest(expected=expected, actual=actual):
                    self._assert_equals_score(expected, actual, passed=True)

    def test_equals_preserves_json_structure_and_scalar_boundaries(self):
        for expected, actual, passed in [
            ({"ok": True, "rows": [None, "yes", False]}, {"rows": [None, "yes", False], "ok": True}, True),
            (None, None, True), ([], [], True), ({}, {}, True),
            ({"a": 1}, {"b": 1}, False), ({"a": 1}, {"a": 1, "b": 2}, False),
            ([1, 2], [2, 1], False), ([1], [1, 2], False),
            ([], {}, False), ("1", 1, False), (None, False, False), (2, 3, False),
        ]:
            with self.subTest(expected=expected, actual=actual):
                self._assert_equals_score(expected, actual, passed=passed)

    def test_scores_a_distinct_record_shape_and_changes_with_its_output(self):
        task = self.bundle["evaluation"]["tasks"][0]
        task["id"] = "novel-task-99"
        task["input_ref"] = "inputs/novel.json"
        task_input = b'{"topic":"different boundary case"}'
        (self.root / task["input_ref"]).write_bytes(task_input)
        task["input_sha256"] = hashlib.sha256(task_input).hexdigest()
        task["weight"] = 5
        task["objective_checks"] = [
            {"id": "accuracy", "path": "/metrics/accuracy", "op": "equals", "expected": 0.63, "weight": 4},
            {"id": "build", "path": "/metadata/build", "op": "required", "weight": 1},
            {"id": "count", "path": "/metrics/count", "op": "type", "expected_type": "integer", "weight": 2},
        ]
        task["rubric"] = [{"id": "coverage", "weight": 3, "max_score": 6}]
        task_manifest = [{"id": task["id"], "input_sha256": task["input_sha256"]}]
        manifest_bytes = json.dumps(task_manifest, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
        self.bundle["evaluation"]["sample_set"]["sha256"] = hashlib.sha256(manifest_bytes).hexdigest()
        result = self.bundle["runs"][0]["task_results"][0]
        result["task_id"] = task["id"]
        result["output"] = {"metrics": {"accuracy": 0.63, "count": 7}, "metadata": {"build": "r42"}}
        result["human_scores"] = [{"id": "coverage", "score": 3, "reason": "test-only independent boundary rationale"}]

        report = score_hot_eval.score_bundle(self.bundle, self.root)
        model = report["models"][0]
        self.assertEqual(model["tasks"][0]["task_id"], "novel-task-99")
        self.assertEqual(model["records"][0]["score_percent"], 85.0)
        self.assertEqual(model["planned_denominator"]["score_percent"], 42.5)
        self.assertEqual(model["completed_denominator"]["score_percent"], 85.0)

        result["output"]["metrics"]["accuracy"] = 0.64
        changed_report = score_hot_eval.score_bundle(self.bundle, self.root)
        changed_record = changed_report["models"][0]["records"][0]
        self.assertEqual(changed_record["score_percent"], 45.0)
        self.assertFalse(changed_record["objective_checks"][0]["passed"])

    def test_preflight_reports_actual_script_compilation_and_keeps_release_blocked(self):
        receipt = score_hot_eval._preflight()
        self.assertTrue(receipt["method_script_compiled"])
        self.assertFalse(receipt["familiar_runner"])
        self.assertIsNone(receipt["familiar_run_id"])
        self.assertEqual(receipt["publish_state"], "blocked")
        self.assertFalse(receipt["run_demo_enabled"])
        self.assertFalse(receipt["show_demo_enabled"])

    def test_keeps_plan_and_completed_denominators_separate(self):
        report = score_hot_eval.score_bundle(self.bundle, self.root)
        model = report["models"][0]
        self.assertEqual(model["counts"], {"planned": 2, "complete": 1, "failed": 0, "missing": 1, "invalid": 0})
        self.assertEqual(model["planned_denominator"]["score_percent"], 37.5)
        self.assertEqual(model["completed_denominator"]["score_percent"], 75.0)
        self.assertEqual(report["evidence_class"], "synthetic_test_only")
        self.assertEqual(report["familiar"]["run_id"], None)
        self.assertEqual(report["publish_state"], "blocked")

    def test_failed_run_is_not_relabelled_as_missing(self):
        self.bundle["runs"][0]["status"] = "failed"
        self.bundle["runs"][0].pop("finished_at")
        self.bundle["runs"][0]["failure"] = "transport failure"
        model = score_hot_eval.score_bundle(self.bundle, self.root)["models"][0]
        self.assertEqual(model["counts"]["failed"], 1)
        self.assertEqual(model["counts"]["missing"], 1)

    def test_invalid_human_score_blocks_its_record(self):
        self.bundle["runs"][0]["task_results"][0]["human_scores"][0]["score"] = 5
        model = score_hot_eval.score_bundle(self.bundle, self.root)["models"][0]
        self.assertEqual(model["counts"]["invalid"], 1)
        self.assertEqual(model["completed_denominator"]["score_percent"], None)

    def test_unverified_permission_is_rejected_for_non_test_input(self):
        self.bundle["test_only"] = False
        with self.assertRaisesRegex(score_hot_eval.InputError, "permission must be verified"):
            score_hot_eval.score_bundle(self.bundle, self.root)

    def test_rejects_duplicate_and_traversing_paths(self):
        self.bundle["runs"].append(dict(self.bundle["runs"][0], run_id="another-id"))
        with self.assertRaisesRegex(score_hot_eval.InputError, "duplicate run for model/repeat"):
            score_hot_eval.score_bundle(self.bundle, self.root)
        with self.assertRaisesRegex(score_hot_eval.InputError, "stay inside"):
            score_hot_eval._safe_relative_file(self.root, "../private.json", "test path")

    def test_rejects_frozen_manifest_or_input_hash_mismatch(self):
        valid_manifest_hash = self.bundle["evaluation"]["sample_set"]["sha256"]
        self.bundle["evaluation"]["sample_set"]["sha256"] = "c" * 64
        with self.assertRaisesRegex(score_hot_eval.InputError, "sample-set SHA-256"):
            score_hot_eval.score_bundle(self.bundle, self.root)
        self.bundle["evaluation"]["sample_set"]["sha256"] = valid_manifest_hash
        (self.root / "inputs" / "case-1.txt").write_text("changed test input", encoding="utf-8")
        with self.assertRaisesRegex(score_hot_eval.InputError, "input hash mismatch"):
            score_hot_eval.score_bundle(self.bundle, self.root)

    def test_rejects_symlinked_evidence_path(self):
        target = self.root / "actual.txt"
        target.write_text("test-only evidence", encoding="utf-8")
        link = self.root / "linked.txt"
        link.symlink_to(target)
        with self.assertRaisesRegex(score_hot_eval.InputError, "symbolic link"):
            score_hot_eval._safe_relative_file(self.root, "linked.txt", "test evidence")

    def test_cli_scores_ephemeral_test_only_bundle(self):
        input_path = self.root / "records.json"
        output_path = self.root / "report.json"
        input_path.write_text(json.dumps(self.bundle), encoding="utf-8")
        self.assertEqual(score_hot_eval.main(["--input", str(input_path), "--output", str(output_path)]), 0)
        report = json.loads(output_path.read_text(encoding="utf-8"))
        self.assertEqual(report["evidence_class"], "synthetic_test_only")
        self.assertEqual(report["publish_state"], "blocked")
        self.assertIsNone(report["familiar"]["run_id"])

    def test_verifies_evidence_hash_before_including_reference(self):
        evidence = self.root / "trace.txt"
        evidence.write_text("ephemeral test trace", encoding="utf-8")
        self.bundle["runs"][0]["task_results"][0]["evidence"] = [{
            "path": "trace.txt", "sha256": hashlib.sha256(evidence.read_bytes()).hexdigest()
        }]
        report = score_hot_eval.score_bundle(self.bundle, self.root)
        self.assertEqual(report["models"][0]["records"][0]["evidence"][0]["path"], "trace.txt")
        self.bundle["runs"][0]["task_results"][0]["evidence"][0]["sha256"] = "b" * 64
        invalid = score_hot_eval.score_bundle(self.bundle, self.root)["models"][0]
        self.assertEqual(invalid["counts"]["invalid"], 1)


if __name__ == "__main__":
    unittest.main()
