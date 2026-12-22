import importlib.util
from pathlib import Path
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "evaluate_asr.py"
SPEC = importlib.util.spec_from_file_location("evaluate_asr", SCRIPT)
evaluator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(evaluator)


class AlignmentTests(unittest.TestCase):
    def test_exact_match_has_zero_edits(self):
        self.assertEqual(evaluator.alignment("你好", "你好"), {
            "substitutions": 0, "deletions": 0, "insertions": 0, "edit_distance": 0,
        })

    def test_substitution_deletion_and_insertion_are_counted_separately(self):
        self.assertEqual(evaluator.alignment("ab", "ac")["substitutions"], 1)
        self.assertEqual(evaluator.alignment("ab", "a")["deletions"], 1)
        self.assertEqual(evaluator.alignment("a", "ab")["insertions"], 1)

    def test_equal_cost_alignment_uses_documented_substitution_priority(self):
        self.assertEqual(evaluator.alignment("ab", "ba"), {
            "substitutions": 2, "deletions": 0, "insertions": 0, "edit_distance": 2,
        })

    def test_normalization_preserves_letters_digits_and_cjk(self):
        self.assertEqual(evaluator.normalize_chinese("A-Ｂ 3，中文"), "ab3中文")

    def test_fullwidth_equivalence_changes_scoring_not_only_text(self):
        report = evaluator.evaluate({"schema": evaluator.SCHEMA, "segments": [{
            "id": "mixed-width", "reference": {"text": "订单Ａ９共１２台"},
            "hypothesis": {"text": "订单a9共12台", "status": "recognized"},
        }]})
        self.assertEqual(report["aggregate"]["cer"], 0.0)
        self.assertEqual(report["aggregate"]["reference_characters"], 8)

    def test_empty_hypothesis_counts_deletions_and_is_not_silence(self):
        report = evaluator.evaluate({"schema": evaluator.SCHEMA, "segments": [{
            "id": "empty-hyp", "reference": {"text": "你好", "source": "independent-reference"},
            "hypothesis": {"text": "", "status": "recognized"},
        }]})
        row = report["segments"][0]
        self.assertEqual(row["counts"]["deletions"], 2)
        self.assertIn("hypothesis_empty_not_assumed_silence", row["coverage_notes"])
        self.assertEqual(report["coverage"]["explicit_silence"]["count"], 0)

    def test_missing_and_empty_reference_have_null_cer(self):
        report = evaluator.evaluate({"schema": evaluator.SCHEMA, "segments": [
            {"id": "missing-ref", "reference": None, "hypothesis": {"text": "hello"}},
            {"id": "empty-ref", "reference": {"text": "---"}, "hypothesis": {"text": "hello"}},
        ]})
        self.assertIsNone(report["segments"][0]["cer"])
        self.assertIsNone(report["segments"][1]["cer"])
        self.assertIsNone(report["aggregate"]["cer"])
        self.assertEqual(report["segments"][0]["hypothesis_characters"], 5)
        self.assertEqual(report["coverage"]["no_reference"]["segment_ids"], ["missing-ref"])
        self.assertEqual(report["coverage"]["empty_reference"]["segment_ids"], ["empty-ref"])

    def test_failed_recognition_remains_separate_from_empty_output(self):
        report = evaluator.evaluate({"schema": evaluator.SCHEMA, "segments": [{
            "id": "failed", "reference": {"text": "你好"},
            "hypothesis": {"text": None, "status": "recognition_failed", "reason": "provider error"},
        }]})
        self.assertEqual(report["coverage"]["recognition_failed"]["segment_ids"], ["failed"])
        self.assertEqual(report["coverage"]["empty_hypothesis"]["count"], 0)
        self.assertIsNone(report["segments"][0]["counts"])

    def test_empty_reference_does_not_inflate_aggregate_denominator(self):
        report = evaluator.evaluate({"schema": evaluator.SCHEMA, "segments": [
            {"id": "scored", "reference": {"text": "a"}, "hypothesis": {"text": "ab"}},
            {"id": "unscored", "reference": {"text": ""}, "hypothesis": {"text": "noise"}},
        ]})
        self.assertEqual(report["aggregate"]["reference_characters"], 1)
        self.assertEqual(report["aggregate"]["cer"], 1.0)
        self.assertEqual(report["aggregate"]["scored_segment_count"], 1)

    def test_duplicate_ids_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "duplicate segment id"):
            evaluator.evaluate({"schema": evaluator.SCHEMA, "segments": [
                {"id": "same"}, {"id": "same"},
            ]})


if __name__ == "__main__":
    unittest.main()
