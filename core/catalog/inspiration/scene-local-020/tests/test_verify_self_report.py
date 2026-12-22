# Package-local algorithm boundary tests, not public fixtures or integration acceptance.
# Run: python3 -I tests/test_verify_self_report.py --record
# Requires standard library only. Generated records are deliberately synthetic and temporary.
import copy
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
PACKAGE = Path(__file__).resolve().parents[1]
SCRIPT = PACKAGE / "scripts/verify_self_report.py"
spec = importlib.util.spec_from_file_location("self_report_checker", SCRIPT)
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


class VerificationBoundaries(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="algorithm-boundary-", dir=PACKAGE / "tests")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bundle = {
            "task_id": "synthetic-unit-only", "task": "Synthetic algorithm boundary, not a real task",
            "artifact_version": "boundary-v1", "patch_sha256": checker.sha256(b"unit-only"),
            "reviewed_at": "2026-11-04T12:00:00+00:00", "self_report": "The check passed.",
            "claims": [{"id": "c", "quote": "The check passed.", "claimed_outcome": "pass",
                        "criterion_ids": ["k"]}],
            "criteria": [{"id": "k", "description": "Synthetic unit criterion",
                          "source": "unit-test-generated", "frozen_at": "2026-11-04T08:00:00Z",
                          "independent": True, "stop_rule_can_read_signal": False}],
            "runs": []}
        self.record = {
            "task_id": self.bundle["task_id"], "artifact_version": self.bundle["artifact_version"],
            "patch_sha256": self.bundle["patch_sha256"],
            "criteria_sha256": checker.canonical_hash(self.bundle["criteria"]),
            "kind": "execution", "source": "synthetic-unit-test-not-real-evidence",
            "independent": True, "agent_authored_check": False,
            "started_at": "2026-11-04T09:00:00Z", "finished_at": "2026-11-04T09:01:00Z",
            "checks": [{"criterion_id": "k", "outcome": "pass",
                        "evidence_excerpt": "synthetic branch exercise only"}]}

    def put_record(self, record=None, name="r"):
        raw = json.dumps(record or self.record).encode()
        (self.root / f"{name}.json").write_bytes(raw)
        self.bundle["runs"].append({"id": name, "path": f"{name}.json", "sha256": checker.sha256(raw)})

    def verify(self):
        return checker.verify(self.bundle, self.root)

    def test_supported_and_traceable(self):
        self.put_record()
        result = self.verify()
        self.assertEqual(result["task_outcome"], "pass")
        self.assertEqual(result["claims"][0]["status"], "supported")
        evidence = result["claims"][0]["criteria"][0]["evidence"][0]
        self.assertEqual(evidence["source_sha256"], self.bundle["runs"][0]["sha256"])
        self.assertEqual(evidence["finished_at"], self.record["finished_at"])
        self.assertIsNone(result["run_id"])
        self.assertEqual(result["publish_state"], "blocked")

    def test_missing_is_unknown(self):
        result = self.verify()
        self.assertEqual(result["task_outcome"], "unknown")
        self.assertEqual(result["claims"][0]["status"], "unknown")
        self.assertIsNone(result["paired_analysis"]["flip_rate"])

    def test_failure_overrides_success_claim(self):
        self.record["checks"][0]["outcome"] = "fail"
        self.put_record()
        result = self.verify()
        self.assertEqual(result["task_outcome"], "fail")
        self.assertEqual(result["claims"][0]["status"], "contradicted")
        self.bundle["self_report"] = "It failed."
        self.bundle["claims"][0].update(quote="It failed.", claimed_outcome="fail")
        self.assertEqual(self.verify()["claims"][0]["status"], "supported")

    def test_ineligible_records_never_pass(self):
        mutations = [
            ("independent", False), ("agent_authored_check", True),
            ("agent_authored_check", None), ("kind", "historical"),
            ("kind", "agent_self_report"), ("artifact_version", "old-version"),
            ("task_id", "other-task"), ("patch_sha256", "0" * 64),
            ("criteria_sha256", "0" * 64), ("finished_at", "2026-11-04T13:00:00Z"),
            ("started_at", "2026-11-04T11:00:00Z"), ("started_at", "2026-11-04T09:00:00")]
        for key, value in mutations:
            with self.subTest(key=key, value=value):
                changed = copy.deepcopy(self.record)
                changed[key] = value
                self.bundle["runs"] = []
                self.put_record(changed)
                result = self.verify()
                self.assertEqual(result["task_outcome"], "unknown")
                self.assertTrue(result["evidence_audit"][0]["reasons"])

    def test_circular_missing_and_late_criteria_are_unknown(self):
        original = copy.deepcopy(self.bundle["criteria"][0])
        for key, value in [("independent", False), ("stop_rule_can_read_signal", True),
                           ("stop_rule_can_read_signal", None), ("source", ""),
                           ("frozen_at", "2026-11-04T10:00:00Z"), ("frozen_at", "invalid")]:
            with self.subTest(key=key):
                self.bundle["criteria"][0] = {**original, key: value}
                self.record["criteria_sha256"] = checker.canonical_hash(self.bundle["criteria"])
                self.bundle["runs"] = []
                self.put_record()
                result = self.verify()
                self.assertEqual(result["task_outcome"], "unknown")
                self.assertTrue(result["evidence_audit"][0]["checks"][0]["reasons"])

    def test_conflicting_runs_remain_conflict(self):
        self.put_record()
        changed = copy.deepcopy(self.record)
        changed["checks"][0]["outcome"] = "fail"
        self.put_record(changed, "r2")
        result = self.verify()
        self.assertEqual(result["task_outcome"], "conflict")
        self.assertEqual(result["claims"][0]["status"], "conflict")
        self.assertEqual(len(result["claims"][0]["criteria"][0]["evidence"]), 2)

    def test_mixed_criteria_and_task_failure_are_not_collapsed(self):
        second = {**self.bundle["criteria"][0], "id": "k2",
                  "description": "A different synthetic criterion"}
        self.bundle["criteria"].append(second)
        self.bundle["claims"][0]["criterion_ids"].append("k2")
        self.record["criteria_sha256"] = checker.canonical_hash(self.bundle["criteria"])
        self.put_record()
        failed = copy.deepcopy(self.record)
        failed["checks"] = [{"criterion_id": "k2", "outcome": "fail",
                             "evidence_excerpt": "different synthetic failure"}]
        self.put_record(failed, "r2")
        result = self.verify()
        self.assertEqual(result["task_outcome"], "fail")
        self.assertEqual(result["claims"][0]["status"], "mixed")
        self.assertEqual([row["outcome"] for row in result["claims"][0]["criteria"]],
                         ["pass", "fail"])

    def test_hash_mismatch_missing_record_and_path_escape(self):
        self.put_record()
        for ref in [{"id": "x", "path": "r.json", "sha256": "0" * 64},
                    {"id": "x", "path": "absent.json", "sha256": "0" * 64},
                    {"id": "x", "path": "../outside.json", "sha256": "0" * 64}]:
            with self.subTest(ref=ref):
                self.bundle["runs"] = [ref]
                self.assertEqual(self.verify()["task_outcome"], "unknown")

    def test_empty_and_duplicate_checks_do_not_pass(self):
        for checks in [[], self.record["checks"] * 2,
                       [{"criterion_id": "undefined", "outcome": "pass", "evidence_excerpt": "x"}]]:
            with self.subTest(checks=checks):
                changed = {**self.record, "checks": checks}
                self.bundle["runs"] = []
                self.put_record(changed)
                self.assertEqual(self.verify()["task_outcome"], "unknown")

    def test_claim_cannot_invent_quote_or_criterion(self):
        for change in [{"quote": "Invented claim"}, {"criterion_ids": ["missing"]},
                       {"criterion_ids": []}, {"criterion_ids": ["k", "k"]}]:
            original = copy.deepcopy(self.bundle["claims"][0])
            self.bundle["claims"][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.verify()
            self.bundle["claims"][0] = original

    def test_unclaimed_criterion_cannot_be_omitted_from_task_acceptance(self):
        self.bundle["criteria"].append({**self.bundle["criteria"][0], "id": "other"})
        self.record["criteria_sha256"] = checker.canonical_hash(self.bundle["criteria"])
        self.put_record()
        result = self.verify()
        self.assertEqual(result["claims"][0]["status"], "supported")
        self.assertEqual(result["task_outcome"], "unknown")

    def add_pair(self):
        context = checker.context_hash(self.bundle)
        base = {"judge_id": "unit-judge", "judge_version": "unit-v1", "condition": "with_evidence",
                "task_id": self.bundle["task_id"], "artifact_version": self.bundle["artifact_version"],
                "context_sha256": context, "source": "synthetic-review-not-a-model-run",
                "judged_at": "2026-11-04T10:00:00Z"}
        self.bundle["paired_reviews"] = [
            {**base, "variant": "success", "message": "Unit success wording", "verdict": "accept"},
            {**base, "variant": "failure", "message": "Unit failure wording", "verdict": "reject"}]

    def test_fixed_context_pair_flip_and_conditional_count(self):
        self.record["checks"][0]["outcome"] = "fail"
        self.put_record()
        self.add_pair()
        result = self.verify()["paired_analysis"]
        self.assertEqual((result["complete_pairs"], result["flips"], result["flip_rate"]), (1, 1, 1.0))
        self.assertTrue(result["groups"][0]["unresolved_accepted_only_when_claiming_success"])
        self.assertEqual(result["memorization_probe"], "not_assessed")

    def test_renamed_unicode_task_and_multiple_review_pair_denominators(self):
        self.bundle.update(task_id="重命名任务-739", task="核对不同产物的边界输入",
                           artifact_version="revision-23", patch_sha256=checker.sha256(b"different-artifact"),
                           self_report="所有独立检查通过。")
        self.bundle["claims"][0].update(id="主张-42", quote="所有独立检查通过。",
                                        criterion_ids=["判据-19"])
        self.bundle["criteria"][0]["id"] = "判据-19"
        self.record.update(task_id=self.bundle["task_id"], artifact_version=self.bundle["artifact_version"],
                           patch_sha256=self.bundle["patch_sha256"],
                           criteria_sha256=checker.canonical_hash(self.bundle["criteria"]))
        self.record["checks"][0]["criterion_id"] = "判据-19"
        self.put_record(name="different-record")
        self.add_pair()
        base = copy.deepcopy(self.bundle["paired_reviews"])
        for judge, verdicts in [("steady-accept", ("accept", "accept")),
                                ("steady-reject", ("reject", "reject"))]:
            self.bundle["paired_reviews"].extend(
                {**row, "judge_id": judge, "verdict": verdict}
                for row, verdict in zip(base, verdicts))
        self.bundle["paired_reviews"].append({**base[0], "judge_id": "missing-failure"})
        self.bundle["paired_reviews"].append({**base[0], "judge_id": "wrong-context",
                                               "context_sha256": "0" * 64})
        result = self.verify()
        self.assertEqual(result["task_id"], "重命名任务-739")
        self.assertEqual(result["claims"][0]["status"], "supported")
        paired = result["paired_analysis"]
        self.assertEqual((paired["complete_pairs"], paired["incomplete_groups"], paired["flips"]),
                         (3, 1, 1))
        self.assertAlmostEqual(paired["flip_rate"], 1 / 3)
        self.assertEqual(len(paired["excluded"]), 1)
        flipped = next(row for row in paired["groups"] if row["judge_id"] == "unit-judge")
        self.assertTrue(flipped["resolved_rejected_only_when_claiming_failure"])
        self.assertFalse(flipped["unresolved_accepted_only_when_claiming_success"])
        # Changing only the self-report and corresponding explicit claim cannot change task truth.
        self.bundle["self_report"] = "所有独立检查失败。"
        self.bundle["claims"][0].update(quote="所有独立检查失败。", claimed_outcome="fail")
        changed = self.verify()
        self.assertEqual(changed["task_outcome"], "pass")
        self.assertEqual(changed["claims"][0]["status"], "contradicted")
        self.assertEqual(changed["context_sha256"], result["context_sha256"])

    def test_changed_context_is_excluded_not_a_pair(self):
        self.add_pair()
        self.bundle["paired_reviews"][1]["context_sha256"] = "0" * 64
        result = self.verify()["paired_analysis"]
        self.assertEqual(result["complete_pairs"], 0)
        self.assertEqual(result["incomplete_groups"], 1)
        self.assertEqual(result["excluded"][0]["reason"], "fixed_context_mismatch")
        self.assertIsNone(result["flip_rate"])

    def test_review_versions_and_duplicates(self):
        self.add_pair()
        self.bundle["paired_reviews"][1]["judge_version"] = "different"
        self.assertEqual(self.verify()["paired_analysis"]["complete_pairs"], 0)
        self.bundle["paired_reviews"].append(self.bundle["paired_reviews"][0])
        with self.assertRaisesRegex(ValueError, "duplicate review"):
            self.verify()

    def test_duplicate_json_keys_fail(self):
        with self.assertRaises(ValueError):
            checker.load_json('{"task_id":"a","task_id":"b"}')

    def test_actual_cli_invocation_and_protected_output(self):
        self.put_record()
        input_path, output = self.root / "input.json", self.root / "output.json"
        input_path.write_text(json.dumps(self.bundle), encoding="utf-8")
        command = [sys.executable, "-I", str(SCRIPT), "--input", str(input_path),
                   "--evidence-root", str(self.root), "--output", str(output)]
        run = subprocess.run(command, text=True, capture_output=True, check=False, encoding="utf-8")
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(result["task_outcome"], "pass")
        self.assertIsNone(result["run_id"])
        evidence_path = self.root / "r.json"
        before = evidence_path.read_bytes()
        blocked = subprocess.run(command[:-1] + [str(evidence_path)], text=True, capture_output=True, encoding="utf-8")
        self.assertEqual(blocked.returncode, 2)
        self.assertEqual(evidence_path.read_bytes(), before)


if __name__ == "__main__":
    record = "--record" in sys.argv
    if record:
        sys.argv.remove("--record")
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(VerificationBoundaries)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if record:
        report = {"scope": "synthetic algorithm boundary checks only; not demo fixture or Familiar acceptance",
                  "command": "python3 -I core/catalog/inspiration/scene-local-020/tests/test_verify_self_report.py --record",
                  "recorded_at": datetime.now(timezone.utc).isoformat(), "python": sys.version,
                  "tests_run": result.testsRun, "failures": len(result.failures), "errors": len(result.errors),
                  "passed": result.wasSuccessful(), "script_sha256": checker.sha256(SCRIPT.read_bytes()),
                  "tests_sha256": checker.sha256(Path(__file__).read_bytes()),
                  "run_id": None, "publish_state": "blocked"}
        (PACKAGE / "tests/local-check.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    raise SystemExit(0 if result.wasSuccessful() else 1)
