import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "evaluate_math.py"
SPEC = importlib.util.spec_from_file_location("evaluate_math", SCRIPT)
evaluate_math = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(evaluate_math)


class AnswerExtractionTests(unittest.TestCase):
    def test_long_reasoning_scores_only_marked_final_answer(self):
        self.assertEqual(
            evaluate_math.extract_prediction("Step 1 gives 42; another check gives 900. #### 42."),
            "42",
        )

    def test_gold_in_reasoning_does_not_override_wrong_final_answer(self):
        record = {
            "id": "wrong-final",
            "question": "q",
            "gold_answer": "42",
            "prediction": "Intermediate result 42; final #### 41",
        }
        report = evaluate_math.score_records([record])
        self.assertEqual(report["summary"]["incorrect"], 1)
        self.assertFalse(report["samples"][0]["correct"])

    def test_normalizes_declared_numeric_equivalences(self):
        self.assertEqual(evaluate_math.normalize_gold("#### 1,234"), "1234")
        self.assertEqual(evaluate_math.extract_prediction("Answer #### $1,234.00."), "1234")
        self.assertEqual(evaluate_math.normalize_gold("-0.00"), "0")
        self.assertEqual(evaluate_math.normalize_gold("123456789012345678901234567890.00"), "123456789012345678901234567890")

    def test_numeric_gold_is_independent_of_float_display_notation(self):
        for gold, prediction in [(1e-7, "0.0000001"), (-2.5e-12, "-0.0000000000025"), (1e20, "100000000000000000000")]:
            with self.subTest(gold=gold):
                sample = {"id": "numeric-gold", "question": "q", "gold_answer": gold,
                          "prediction": "#### " + prediction}
                scored = evaluate_math.score_records([sample])
                self.assertEqual(scored["summary"]["correct"], 1)
                self.assertEqual(scored["summary"]["invalid"], 0)
                self.assertEqual(evaluate_math.normalize_gold(gold), evaluate_math.normalize_gold(prediction))
        self.assertIsNone(evaluate_math.normalize_gold(float("inf")))
        self.assertIsNone(evaluate_math.normalize_gold(float("nan")))

    def test_missing_or_malformed_final_answer_is_not_scored(self):
        self.assertIsNone(evaluate_math.extract_prediction("Reasoning mentions 42 only"))
        self.assertIsNone(evaluate_math.extract_prediction("#### answer is 42"))
        self.assertIsNone(evaluate_math.extract_prediction("#### 1,23"))
        self.assertIsNone(evaluate_math.extract_prediction("#### 42.3.4"))

    def test_failed_missing_and_invalid_have_distinct_denominators(self):
        records = [
            {"id": "ok", "question": "q", "gold_answer": "1", "prediction": "#### 1"},
            {"id": "failed", "question": "q", "gold_answer": "1", "status": "failed"},
            {"id": "missing", "question": "q", "gold_answer": "1"},
            {"id": "invalid", "question": "q", "gold_answer": "1", "prediction": "1"},
        ]
        summary = evaluate_math.score_records(records)["summary"]
        self.assertEqual(
            {key: summary[key] for key in ("total", "scored", "correct", "failed", "missing", "invalid")},
            {"total": 4, "scored": 1, "correct": 1, "failed": 1, "missing": 1, "invalid": 1},
        )
        self.assertEqual(summary["accuracy"], 1.0)

    def test_zero_scored_samples_has_null_accuracy(self):
        records = [{"id": "missing", "question": "q", "gold_answer": "1"}]
        summary = evaluate_math.score_records(records)["summary"]
        self.assertIsNone(summary["accuracy"])
        self.assertEqual(summary["scored"], 0)

    def test_unseen_negative_decimal_and_leading_zero_values_generalize(self):
        cases = [
            ("-987654.125", "Work: #### -987654.125"),
            ("0.00042", "Work: #### 0.000420"),
            ("00073", "Work: #### 73."),
        ]
        for expected, response in cases:
            with self.subTest(expected=expected, response=response):
                record = {
                    "id": f"case-{expected}",
                    "question": "independent boundary input",
                    "gold_answer": expected,
                    "prediction": response,
                }
                scored = evaluate_math.score_records([record])["samples"][0]
                self.assertEqual(scored["score_status"], "scored")
                self.assertTrue(scored["correct"])

    def test_first_marker_is_authoritative_and_later_marker_is_not_fallback(self):
        self.assertIsNone(
            evaluate_math.extract_prediction("reasoning #### not-a-number #### 731")
        )
        self.assertEqual(
            evaluate_math.extract_prediction("reasoning #### -731.25 #### 99"),
            "-731.25",
        )

    def test_distinct_numeric_prediction_is_incorrect_without_tolerance(self):
        record = {
            "id": "different-value",
            "question": "independent boundary input",
            "gold_answer": "731.25",
            "prediction": "#### 731.2501",
        }
        scored = evaluate_math.score_records([record])["samples"][0]
        self.assertEqual(scored["score_status"], "scored")
        self.assertFalse(scored["correct"])


class InputValidationTests(unittest.TestCase):
    def test_duplicate_ids_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "records.jsonl"
            record = {"id": "same", "question": "q", "gold_answer": "1"}
            path.write_text("\n".join(json.dumps(record) for _ in range(2)), encoding="utf-8")
            with self.assertRaises(evaluate_math.InputError):
                evaluate_math._load_records(path)

    def test_malformed_json_is_rejected_with_line_number(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "records.jsonl"
            path.write_text("not-json\n", encoding="utf-8")
            with self.assertRaisesRegex(evaluate_math.InputError, "line 1"):
                evaluate_math._load_records(path)


if __name__ == "__main__":
    unittest.main()
