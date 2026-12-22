import importlib.util
from pathlib import Path
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "evaluate.py"
SPEC = importlib.util.spec_from_file_location("app_eval", SCRIPT)
app_eval = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(app_eval)


def sample(sample_id, status="succeeded", **extra):
    row = {
        "sample_id": sample_id,
        "input_version": "input-v1",
        "status": status,
        "request": "synthetic boundary test request",
        "response": "synthetic boundary test response",
        "error_reason": None,
        "evidence_refs": ["test-only://evidence"],
        "automatic_scores": [{"metric": "format", "status": "pass", "value": 1,
                              "rule_version": "rule-v1", "reason": "test", "evidence_ref": "test-only://score"}],
        "human_review_required": True,
        "human_adjudication": None,
    }
    row.update(extra)
    if status in {"failed", "missing", "candidate_not_evaluable"}:
        row["error_reason"] = "synthetic non-success reason"
        row["response"] = None
    return row


def document(samples):
    return {
        "schema": app_eval.SCHEMA,
        "evaluation_id": "synthetic-boundary-test",
        "recorded_at": "2026-11-04T00:00:00Z",
        "task_version": "task-v1",
        "scoring_rules_version": "rules-v1",
        "target": {"id": "synthetic-target", "version": "target-v1"},
        "fixture_authorization": "authorized",
        "declared_metrics": ["format"],
        "expected_sample_count": len(samples),
        "samples": samples,
    }


class EvalAcceptanceTests(unittest.TestCase):
    def test_failure_is_retained_in_denominator(self):
        report = app_eval.evaluate(document([sample("ok"), sample("failed", status="failed")]))
        self.assertEqual(report["sample_counts"]["denominator"], 2)
        self.assertEqual(report["sample_counts"]["failed"], 1)
        self.assertEqual(len(report["samples"]), 2)
        self.assertNotEqual(report["status"], "complete")

    def test_non_success_pass_score_is_blocked_without_losing_sample_or_evidence(self):
        for status in ("failed", "candidate_not_evaluable", "missing"):
            with self.subTest(status=status):
                row = sample("conflict", status=status)
                report = app_eval.evaluate(document([row]))
                self.assertEqual(report["status"], "blocked")
                self.assertIn("automatic_score_status_conflict:conflict:format", report["binding_issues"])
                self.assertEqual(report["sample_counts"]["denominator"], 1)
                self.assertEqual(report["sample_counts"][status], 1)
                self.assertEqual(report["metric_counts"]["format"], {
                    "denominator": 1, "pass": 0, "fail": 0, "not_scored": 1, "missing": 0,
                })
                result = report["samples"][0]
                self.assertEqual(result["error_reason"], row["error_reason"])
                self.assertIsNone(result["response"])
                self.assertEqual(result["automatic_scores"]["format"]["status"], "not_scored")
                self.assertEqual(result["automatic_scores"]["format"]["value"], 1)
                self.assertEqual(result["automatic_scores"]["format"]["evidence_ref"], "test-only://score")
                self.assertIsNone(report["run_id"])
                self.assertEqual(report["publish_state"], "blocked")

    def test_succeeded_without_response_cannot_keep_pass_score(self):
        report = app_eval.evaluate(document([sample("empty", response=None)]))
        self.assertEqual(report["sample_counts"]["candidate_not_evaluable"], 1)
        self.assertEqual(report["metric_counts"]["format"]["denominator"], 1)
        self.assertEqual(report["metric_counts"]["format"]["pass"], 0)
        self.assertEqual(report["metric_counts"]["format"]["not_scored"], 1)
        self.assertIn("response_missing:empty", report["binding_issues"])
        self.assertIn("automatic_score_status_conflict:empty:format", report["binding_issues"])

    def test_missing_sample_result_is_counted_not_dropped(self):
        missing = sample("missing", status="missing", request=None, response=None, automatic_scores=[])
        report = app_eval.evaluate(document([missing]))
        self.assertEqual(report["sample_counts"]["denominator"], 1)
        self.assertEqual(report["sample_counts"]["missing"], 1)
        self.assertEqual(report["metric_counts"]["format"]["denominator"], 1)
        self.assertEqual(report["metric_counts"]["format"]["missing"], 1)

    def test_automatic_and_human_verdicts_remain_separate(self):
        row = sample("judged", human_review_required=True, human_adjudication={
            "status": "fail", "rationale": "synthetic discrepancy", "evidence_refs": ["test-only://review"]
        })
        report = app_eval.evaluate(document([row]))
        result = report["samples"][0]
        self.assertEqual(result["automatic_scores"]["format"]["status"], "pass")
        self.assertEqual(result["human_adjudication"]["status"], "fail")

    def test_unconfirmed_permission_blocks_conclusion(self):
        source = document([sample("x")])
        source["fixture_authorization"] = "unknown"
        report = app_eval.evaluate(source)
        self.assertEqual(report["status"], "blocked")
        self.assertIn("fixture_authorization_unconfirmed", report["binding_issues"])

    def test_missing_versions_and_reasons_block(self):
        failed = sample("x", status="failed", input_version=None)
        failed["error_reason"] = None
        source = document([failed])
        report = app_eval.evaluate(source)
        self.assertEqual(report["status"], "blocked")
        self.assertIn("error_reason_missing:x", report["binding_issues"])
        self.assertIn("input_version_missing:x", report["binding_issues"])

    def test_missing_review_requirement_blocks_complete_result(self):
        row = sample("x")
        row.pop("human_review_required")
        row.pop("human_adjudication")
        report = app_eval.evaluate(document([row]))
        self.assertEqual(report["status"], "blocked")
        self.assertIn("human_review_requirement_missing:x", report["binding_issues"])

    def test_pending_human_review_is_incomplete(self):
        report = app_eval.evaluate(document([sample("x")]))
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual(report["human_adjudication_counts"]["pending"], 1)

    def test_missing_outcome_without_reason_is_blocked(self):
        row = sample("missing", status="missing", automatic_scores=[])
        row["error_reason"] = None
        report = app_eval.evaluate(document([row]))
        self.assertIn("error_reason_missing:missing", report["binding_issues"])
        self.assertEqual(report["sample_counts"]["denominator"], 1)

    def test_sample_identity_duplicates_are_reported(self):
        report = app_eval.evaluate(document([sample("dup"), sample("dup")]))
        self.assertIn("sample_id_duplicate:dup", report["binding_issues"])
        self.assertEqual(report["sample_counts"]["denominator"], 2)

    def test_unseen_metric_and_changed_values_are_not_hardcoded(self):
        source = document([sample("alpha")])
        source["declared_metrics"] = ["grounding", "latency"]
        source["samples"][0]["request"] = "Compare the changed request"
        source["samples"][0]["response"] = "A different recorded response"
        source["samples"][0]["automatic_scores"] = [
            {"metric": "grounding", "status": "fail", "value": 0.25,
             "rule_version": "grounding-v7", "reason": "unsupported claim",
             "evidence_ref": "test-only://grounding"},
            {"metric": "latency", "status": "pass", "value": 840,
             "rule_version": "latency-v2", "reason": "within threshold",
             "evidence_ref": "test-only://latency"},
        ]
        source["samples"][0]["human_review_required"] = False

        report = app_eval.evaluate(source)

        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["metric_counts"]["grounding"]["fail"], 1)
        self.assertEqual(report["metric_counts"]["latency"]["pass"], 1)
        self.assertEqual(report["samples"][0]["request"], "Compare the changed request")
        self.assertEqual(report["samples"][0]["automatic_scores"]["grounding"]["value"], 0.25)
        self.assertEqual(report["samples"][0]["human_adjudication"]["status"], "not_required")

    def test_arbitrary_sample_count_and_mixed_outcomes_keep_real_denominator(self):
        rows = [
            sample("new-1", human_review_required=False),
            sample("new-2", status="failed"),
            sample("new-3", status="candidate_not_evaluable"),
        ]
        rows[1]["automatic_scores"] = []
        rows[2]["automatic_scores"] = []
        report = app_eval.evaluate(document(rows))

        self.assertEqual(report["sample_counts"], {
            "denominator": 3, "succeeded": 1, "failed": 1,
            "candidate_not_evaluable": 1, "missing": 0,
        })
        self.assertEqual(report["metric_counts"]["format"]["denominator"], 3)
        self.assertEqual(report["metric_counts"]["format"]["missing"], 2)
        self.assertNotEqual(report["status"], "complete")


if __name__ == "__main__":
    unittest.main()
