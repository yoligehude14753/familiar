import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1] / "scripts"


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


score_qa = load("score_qa")
evaluate = load("evaluate")
REFS = {"questions_name": "q.jsonl", "gold_name": "g.jsonl", "responses_name": "r.jsonl", "questions_sha": "abc"}


def build(questions, gold, responses, authorization="authorized"):
    return score_qa.build_records(questions, gold, responses, evaluation_id="synthetic", target_id="t",
                                  target_version="v", task_version="task", authorization=authorization,
                                  f1_threshold=0.5, refs=REFS)


class ScoreQaTests(unittest.TestCase):
    def test_normalization_ignores_case_punctuation_and_articles(self):
        self.assertEqual(score_qa.normalize("The  Blue-Lake!"), "bluelake")
        self.assertAlmostEqual(score_qa.token_f1("red apple", "a red pear"), 0.5)

    def test_mixed_outcomes_keep_denominator_and_leave_human_pending(self):
        questions = [{"id": i, "question": f"synthetic {i}"} for i in ("a", "b", "c", "d")]
        gold = [{"id": "a", "answers": ["Red Fox"]}, {"id": "b", "answers": ["blue"]},
                {"id": "c", "answers": ["green"]}, {"id": "d", "answers": []}]
        responses = [{"id": "a", "response": "the red fox."}, {"id": "b", "response": "violet"},
                     {"id": "d", "response": "anything"}]
        doc = build(questions, gold, responses)
        report = evaluate.evaluate(doc)
        self.assertEqual(report["sample_counts"], {"denominator": 4, "succeeded": 2, "failed": 0,
                                                   "candidate_not_evaluable": 1, "missing": 1})
        self.assertEqual(report["metric_counts"]["exact_match"]["pass"], 1)
        self.assertEqual(report["metric_counts"]["exact_match"]["fail"], 1)
        self.assertEqual(report["human_adjudication_counts"]["pending"], 1)
        self.assertEqual(report["binding_issues"], [])
        self.assertEqual(report["status"], "incomplete")

    def test_failed_call_is_kept_with_reason(self):
        doc = build([{"id": "x", "question": "q"}], [{"id": "x", "answers": ["y"]}],
                    [{"id": "x", "status": "failed", "error": "timeout"}])
        self.assertEqual(doc["samples"][0]["status"], "failed")
        self.assertEqual(doc["samples"][0]["error_reason"], "timeout")
        self.assertEqual(evaluate.evaluate(doc)["sample_counts"]["failed"], 1)

    def test_unknown_authorization_blocks(self):
        doc = build([{"id": "x", "question": "q"}], [{"id": "x", "answers": ["y"]}],
                    [{"id": "x", "response": "y"}], authorization="unknown")
        self.assertEqual(evaluate.evaluate(doc)["status"], "blocked")

    def test_context_is_part_of_request(self):
        doc = build([{"id": "x", "question": "q", "context": "ctx"}], [{"id": "x", "answers": ["y"]}],
                    [{"id": "x", "response": "y"}])
        self.assertIn("Context: ctx", doc["samples"][0]["request"])
        self.assertEqual(evaluate.evaluate(doc)["status"], "complete")


if __name__ == "__main__":
    unittest.main()
