import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "evaluate_ifeval.py"
SPEC = importlib.util.spec_from_file_location("evaluate_ifeval", SCRIPT)
EVALUATOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(EVALUATOR)


class EvaluationTests(unittest.TestCase):
    def sample(self, key, rules=None, prompt="same prompt"):
        rules = rules or [("keyword:existence", {"keywords": ["cedar"]})]
        return {
            "key": key,
            "prompt": prompt,
            "instruction_id_list": [item[0] for item in rules],
            "kwargs": [item[1] for item in rules],
        }

    def test_key_pairing_is_stable_when_prompts_repeat_and_order_differs(self):
        inputs = [self.sample("first"), self.sample("second")]
        responses = [
            {"key": "second", "response": "cedar"},
            {"key": "first", "response": "no match"},
        ]
        report = EVALUATOR.evaluate(inputs, responses)
        self.assertEqual([row["key"] for row in report["sample_results"]], ["first", "second"])
        self.assertEqual(report["summary"]["strict_pass_count"], 1)
        self.assertEqual(report["summary"]["strict_denominator"], 2)

    def test_any_failed_rule_fails_strict_sample(self):
        sample = self.sample("multi", [
            ("keyword:existence", {"keywords": ["cedar", "birch"]}),
            ("punctuation:no_comma", {}),
        ])
        report = EVALUATOR.evaluate([sample], [{"key": "multi", "response": "cedar, birch"}])
        row = report["sample_results"][0]
        self.assertEqual([check["passed"] for check in row["rule_results"]], [True, False])
        self.assertFalse(row["strict_passed"])
        self.assertEqual(report["summary"]["strict_pass_rate"], 0.0)

    def test_missing_and_empty_answers_remain_in_fixed_denominator(self):
        inputs = [self.sample("ok"), self.sample("missing"), self.sample("empty")]
        responses = [
            {"key": "ok", "response": "cedar"},
            {"key": "empty", "response": "  \n"},
        ]
        report = EVALUATOR.evaluate(inputs, responses)
        summary = report["summary"]
        self.assertEqual(summary["sample_count"], 3)
        self.assertEqual(summary["strict_denominator"], 3)
        self.assertEqual(summary["strict_pass_count"], 1)
        self.assertEqual(summary["missing_response_count"], 1)
        self.assertEqual(summary["empty_response_count"], 1)
        self.assertEqual(report["sample_results"][1]["rule_results"][0]["passed"], False)
        self.assertEqual(report["sample_results"][2]["rule_results"][0]["passed"], False)

    def test_unknown_rule_is_rejected(self):
        with self.assertRaisesRegex(EVALUATOR.InputError, "unknown or unsupported rule ID"):
            EVALUATOR.evaluate([self.sample("x", [("future:rule", {})])], [])

    def test_duplicate_input_key_is_rejected(self):
        with self.assertRaisesRegex(EVALUATOR.InputError, "duplicate input key"):
            EVALUATOR.evaluate([self.sample("x"), self.sample("x")], [])

    def test_duplicate_response_key_is_rejected(self):
        with self.assertRaisesRegex(EVALUATOR.InputError, "duplicate response key"):
            EVALUATOR.evaluate([self.sample("x")], [
                {"key": "x", "response": "cedar"},
                {"key": "x", "response": "cedar"},
            ])

    def test_unmatched_response_key_is_rejected(self):
        with self.assertRaisesRegex(EVALUATOR.InputError, "has no input sample"):
            EVALUATOR.evaluate([self.sample("x")], [{"key": "orphan", "response": "cedar"}])

    def test_rule_argument_count_must_match_rule_count(self):
        bad = {"key": "x", "prompt": "p", "instruction_id_list": ["keyword:existence"], "kwargs": []}
        with self.assertRaisesRegex(EVALUATOR.InputError, "kwargs must match"):
            EVALUATOR.evaluate([bad], [])

    def test_unknown_rule_argument_is_rejected(self):
        sample = self.sample("x", [("punctuation:no_comma", {"unused": True})])
        with self.assertRaisesRegex(EVALUATOR.InputError, "kwargs keys mismatch"):
            EVALUATOR.evaluate([sample], [])

    def test_keyword_frequency_relation_is_exact(self):
        sample = self.sample("x", [("keyword:frequency", {
            "keyword": "go",
            "frequency": 2,
            "relation": "less than",
        })])
        report = EVALUATOR.evaluate([sample], [{"key": "x", "response": "go go go"}])
        self.assertFalse(report["sample_results"][0]["rule_results"][0]["passed"])

    def test_unhashable_relation_is_a_clean_input_error(self):
        sample = self.sample("x", [("length:number_words", {
            "num_words": 4,
            "relation": ["at least"],
        })])
        with self.assertRaisesRegex(EVALUATOR.InputError, "kwargs.relation"):
            EVALUATOR.evaluate([sample], [])

    def test_all_supported_checkers_generalize_across_distinct_boundaries(self):
        cases = [
            ("keyword:existence", {"keywords": ["λambda"]}, "ΛAMBDA arrives", True),
            ("keyword:existence", {"keywords": ["λambda"]}, "lambda arrives", False),
            ("keyword:frequency", {"keyword": "fox", "frequency": 2, "relation": "at least"}, "Fox; fox; dog", True),
            ("keyword:forbidden_words", {"forbidden_words": ["owl"]}, "snowball", True),
            ("keyword:forbidden_words", {"forbidden_words": ["owl"]}, "an OWL flies", False),
            ("length:number_words", {"num_words": 3, "relation": "at least"}, "naïve café 42!", True),
            ("length:number_words", {"num_words": 2, "relation": "less than"}, "one two", False),
            ("length:number_paragraphs", {"num_paragraphs": 2}, "north\n *** \n south", True),
            ("length:number_paragraphs", {"num_paragraphs": 2}, "north\n***\n\n***\nsouth", False),
            ("length:nth_paragraph_first_word", {"num_paragraphs": 2, "nth_paragraph": 2, "first_word": "delta"}, "Alpha starts\n\nDelta ends", True),
            ("length:nth_paragraph_first_word", {"num_paragraphs": 2, "nth_paragraph": 2, "first_word": "Delta"}, "Alpha starts\n\ndelta ends", False),
            ("content:number_placeholders", {"num_placeholders": 2}, "{name} [city] [date]", True),
            ("content:number_placeholders", {"num_placeholders": 2}, "[city] and (date)", False),
            ("content:postscript", {"postscript_marker": "P.S."}, "Summary\nP. S. note", True),
            ("content:postscript", {"postscript_marker": "NOTE"}, "Summary\nNOTE: checked", True),
            ("content:postscript", {"postscript_marker": "NOTE"}, "A NOTE appears mid-line", True),
            ("format:number_bullet_lists", {"num_bullets": 2}, "* one\n- two", True),
            ("format:number_bullet_lists", {"num_bullets": 2}, "* one\ncontinuation", False),
            ("format:json_format", {}, "{\"items\": [1, 2]}", True),
            ("format:json_format", {}, "{\"items\": [1,]} ", False),
            ("punctuation:no_comma", {}, "semicolon; slash /", True),
            ("punctuation:no_comma", {}, "semicolon; comma,", False),
        ]
        for index, (rule_id, kwargs, answer, expected) in enumerate(cases):
            with self.subTest(rule=rule_id, answer=answer):
                sample = self.sample(f"boundary-{index}", [(rule_id, kwargs)])
                report = EVALUATOR.evaluate([sample], [{"key": sample["key"], "response": answer}])
                self.assertEqual(report["sample_results"][0]["rule_results"][0]["passed"], expected)

    def test_json_checker_accepts_fenced_json_but_rejects_trailing_text(self):
        sample = self.sample("x", [("format:json_format", {})])
        good = EVALUATOR.evaluate([sample], [{"key": "x", "response": "```json\n{\"ok\": true}\n```"}])
        bad = EVALUATOR.evaluate([sample], [{"key": "x", "response": "{\"ok\": true} trailing"}])
        self.assertTrue(good["sample_results"][0]["strict_passed"])
        self.assertFalse(bad["sample_results"][0]["strict_passed"])

    def test_no_comma_boundary(self):
        sample = self.sample("x", [("punctuation:no_comma", {})])
        for text, expected in [("ok", True), ("one, two", False)]:
            report = EVALUATOR.evaluate([sample], [{"key": "x", "response": text}])
            self.assertEqual(report["sample_results"][0]["strict_passed"], expected)

    def test_paragraph_count_uses_upstream_markdown_divider(self):
        sample = self.sample("x", [("length:number_paragraphs", {"num_paragraphs": 2})])
        report = EVALUATOR.evaluate([sample], [{"key": "x", "response": "First paragraph\n***\nSecond paragraph"}])
        self.assertTrue(report["sample_results"][0]["strict_passed"])

    def test_nth_paragraph_first_word_checks_all_paragraphs_and_target(self):
        sample = self.sample("x", [("length:nth_paragraph_first_word", {
            "num_paragraphs": 2,
            "nth_paragraph": 2,
            "first_word": "second",
        })])
        report = EVALUATOR.evaluate([sample], [{"key": "x", "response": "First paragraph\n\nSecond paragraph"}])
        self.assertTrue(report["sample_results"][0]["strict_passed"])

    def test_invalid_keyword_regex_is_rejected_before_scoring(self):
        sample = self.sample("x", [("keyword:existence", {"keywords": ["["]})])
        with self.assertRaisesRegex(EVALUATOR.InputError, "invalid regular expression"):
            EVALUATOR.evaluate([sample], [{"key": "x", "response": "anything"}])

    def test_forbidden_words_require_word_boundaries(self):
        sample = self.sample("x", [("keyword:forbidden_words", {"forbidden_words": ["cat"]})])
        pass_report = EVALUATOR.evaluate([sample], [{"key": "x", "response": "catalog"}])
        fail_report = EVALUATOR.evaluate([sample], [{"key": "x", "response": "a cat"}])
        self.assertTrue(pass_report["sample_results"][0]["strict_passed"])
        self.assertFalse(fail_report["sample_results"][0]["strict_passed"])

    def test_cli_writes_a_versioned_report_with_paired_response(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            inputs = root / "inputs.jsonl"
            responses = root / "responses.jsonl"
            output = root / "report.json"
            inputs.write_text(json.dumps(self.sample("x")) + "\n", encoding="utf-8")
            responses.write_text(json.dumps({"key": "x", "response": "cedar"}) + "\n", encoding="utf-8")
            status = EVALUATOR.main([
                "--inputs", str(inputs),
                "--responses", str(responses),
                "--output", str(output),
                "--evaluation-id", "boundary-only",
                "--evaluation-version", "test-v1",
            ])
            report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(status, 0)
        self.assertEqual(report["evaluation"], {"id": "boundary-only", "version": "test-v1"})
        self.assertEqual(report["sample_results"][0]["response"], "cedar")
        self.assertEqual(report["sample_results"][0]["status"], "evaluated")

    def test_report_never_claims_familiar_integration(self):
        report = EVALUATOR.evaluate([self.sample("x")], [{"key": "x", "response": "cedar"}])
        self.assertFalse(report["familiar_integrated"])
        self.assertIsNone(report["run_id"])
        self.assertEqual(report["publish_state"], "blocked")


if __name__ == "__main__":
    unittest.main()
