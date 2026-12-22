# Boundary tests for suite validation, SSE accounting, and denominator reporting only.
# Run: python -I -m unittest discover -s <package>/tests -v
# Requires Python stdlib. No model service or public demo fixture is used.
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]


def load_module(name):
    spec = importlib.util.spec_from_file_location(name, PACKAGE / f"scripts/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


benchmark = load_module("benchmark_h3")
history_audit = load_module("audit_history")


def suite_fixture():
    return {
        "schema_version": 1,
        "study": {
            "id": "boundary-test",
            "model": {"name": "test-model", "version": "test-version"},
            "endpoint": "http://127.0.0.1:8000/v1/chat/completions",
            "auth_env": "TEST_MODEL_KEY",
            "parameters": {"max_tokens": 8, "temperature": 0},
            "fixture": {"id": "test-only", "version": "1", "permission": "approved_for_model_submission"},
            "warmup_repeats": 1,
            "measurement_repeats": 2,
            "timeout_seconds": 3,
        },
        "cases": [{"id": "case-1", "context_tier": "tier-from-test-input",
                   "target_prompt_tokens": 4, "tolerance_tokens": 1,
                   "messages": [{"role": "user", "content": "boundary only"}]}],
    }


class BenchmarkBoundaryTests(unittest.TestCase):
    def test_suite_accepts_explicit_local_service_and_authorized_fixture(self):
        study = benchmark.validate_suite(suite_fixture())
        self.assertEqual(study["model"]["version"], "test-version")

    def test_suite_rejects_unapproved_fixture(self):
        suite = suite_fixture()
        suite["study"]["fixture"]["permission"] = "unknown"
        with self.assertRaisesRegex(ValueError, "not approved"):
            benchmark.validate_suite(suite)

    def test_suite_rejects_non_loopback_plain_http(self):
        suite = suite_fixture()
        suite["study"]["endpoint"] = "http://model.example/v1/chat/completions"
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            benchmark.validate_suite(suite)

    def test_usage_must_contain_actual_completion_tokens_and_match_total(self):
        self.assertIsNone(benchmark._usage({"prompt_tokens": 9, "total_tokens": 9}))
        self.assertIsNone(benchmark._usage({"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 8}))
        self.assertEqual(benchmark._usage({"prompt_tokens": 3, "completion_tokens": 2}),
                         {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5})

    def test_sse_counts_returned_usage_and_timing_only_between_output_chunks(self):
        events = [
            b'data: {"model":"resolved-test","choices":[{"delta":{"content":"a"}}]}\n',
            b'data: {"choices":[{"delta":{"content":"b"},"finish_reason":"stop"}]}\n',
            b'data: {"choices":[],"usage":{"prompt_tokens":4,"completion_tokens":2,"total_tokens":6}}\n',
            b"data: [DONE]\n",
        ]
        clock = iter((10.0, 10.5)).__next__
        parsed = benchmark.parse_sse(events, clock)
        self.assertEqual(parsed["usage"]["completion_tokens"], 2)
        self.assertEqual(parsed["generation_seconds"], 0.5)
        self.assertEqual(parsed["response_model"], "resolved-test")

    def test_malformed_delta_is_rejected_as_stream_evidence(self):
        events = [b'data: {"choices":[{"delta":"not-an-object"}]}', b"data: [DONE]"]
        with self.assertRaisesRegex(ValueError, "malformed SSE delta"):
            benchmark.parse_sse(events, lambda: 0.0)

    def test_provider_sse_error_is_rejected_even_if_stream_ends_cleanly(self):
        events = [
            b'data: {"error":{"message":"different failure"}}\n',
            b"data: [DONE]\n",
        ]
        with self.assertRaisesRegex(ValueError, "SSE error event"):
            benchmark.parse_sse(events, lambda: 0.0)

    def test_sse_without_done_or_actual_usage_is_not_promoted(self):
        with self.assertRaisesRegex(ValueError, "without \\[DONE\\]"):
            benchmark.parse_sse([b'data: {"choices":[]}\n'], lambda: 0.0)
        parsed = benchmark.parse_sse([b'data: {"choices":[]}\n', b"data: [DONE]\n"], lambda: 0.0)
        self.assertIsNone(parsed["usage"])
        self.assertIsNone(parsed["generation_seconds"])

    def test_http_200_incomplete_completion_fails_and_preserves_usage(self):
        suite = suite_fixture()
        for contents, finish_reason, completion_tokens, error in (
            ([], None, 0, "missing_output"),
            ([], "stop", 0, "missing_output"),
            (["a", "b"], None, 2, "missing_finish_reason"),
            (["a", "b"], "", 2, "missing_finish_reason"),
            (["a", "b"], "  ", 2, "missing_finish_reason"),
        ):
            with self.subTest(contents=contents, finish_reason=finish_reason):
                events = [
                    {"choices": [{"delta": {"content": content}}]} for content in contents
                ]
                if finish_reason is not None:
                    events.append({"choices": [{"delta": {}, "finish_reason": finish_reason}]})
                events.append({"choices": [], "usage": {
                    "prompt_tokens": 4, "completion_tokens": completion_tokens,
                    "total_tokens": 4 + completion_tokens,
                }})
                response = io.BytesIO(b"".join(
                    b"data: " + json.dumps(event).encode() + b"\n" for event in events
                ) + b"data: [DONE]\n")
                response.status = 200
                with patch.object(benchmark, "urlopen", return_value=response) as request:
                    row = benchmark._request_once(
                        suite["study"], suite["cases"][0], "test-only-key",
                        "measurement_cold", "cold", "test-only attestation",
                    )
                request.assert_called_once()
                self.assertEqual(row["status"], "failed")
                self.assertEqual(row["error_code"], error)
                self.assertEqual(row["http_status"], 200)
                self.assertEqual(row["finish_reason"], finish_reason)
                self.assertEqual(row["output_characters"], len("".join(contents)))
                self.assertEqual(row["prompt_tokens"], 4)
                self.assertEqual(row["completion_tokens"], completion_tokens)
                self.assertEqual(row["total_tokens"], 4 + completion_tokens)
                self.assertTrue(row["context_target_match"])
                self.assertIsNone(row["completion_tokens_per_second"])
                group = benchmark.summarize([row], suite["cases"], suite["study"])["groups"][0]
                self.assertEqual(group["attempted_measurements"], 1)
                self.assertEqual(group["completed_measurements"], 0)
                self.assertEqual(group["failed_measurements"], 1)
                self.assertEqual(group["throughput_denominator"], 0)
                self.assertEqual(group["missing_completion_token_count"], 0)
                self.assertEqual(group["median_completion_tokens"], completion_tokens)

    def test_empty_http_200_run_keeps_all_attempts_and_blocked_null_run(self):
        suite = suite_fixture()
        def response_for_attempt(*args, **kwargs):
            response = io.BytesIO(
                b'data: {"choices":[],"usage":{"prompt_tokens":4,"completion_tokens":0}}\n'
                b'data: [DONE]\n'
            )
            response.status = 200
            return response
        with patch.object(benchmark, "urlopen", side_effect=response_for_attempt) as request:
            report = benchmark.run_case(suite, suite["study"], suite["cases"][0],
                                        "test-only-key", "test-only attestation")
        self.assertEqual(request.call_count, 4)
        self.assertEqual(len(report["records"]), 4)
        self.assertTrue(all(row["status"] == "failed" for row in report["records"]))
        self.assertTrue(all(row["error_code"] == "missing_output" for row in report["records"]))
        self.assertEqual(report["summary"]["measurement_count"], 3)
        self.assertEqual(report["summary"]["warmup_count"], 1)
        cold, warm = report["summary"]["groups"]
        for group, attempted in ((cold, 1), (warm, 2)):
            self.assertEqual(group["attempted_measurements"], attempted)
            self.assertEqual(group["completed_measurements"], 0)
            self.assertEqual(group["failed_measurements"], attempted)
            self.assertEqual(group["median_completion_tokens"], 0)
        self.assertIsNone(report["run_id"])
        self.assertIsNone(report["familiar_run_id"])
        self.assertEqual(report["publish_state"], "blocked")

    def test_http_200_output_with_finish_reason_remains_completed(self):
        suite = suite_fixture()
        response = io.BytesIO(
            b'data: {"choices":[{"delta":{"content":"a"}}]}\n'
            b'data: {"choices":[{"delta":{"content":"b"},"finish_reason":"stop"}]}\n'
            b'data: {"choices":[],"usage":{"prompt_tokens":4,"completion_tokens":2}}\n'
            b'data: [DONE]\n'
        )
        response.status = 200
        with patch.object(benchmark, "urlopen", return_value=response), \
                patch.object(benchmark.time, "monotonic", side_effect=[1.0, 1.5, 2.0, 2.5]):
            row = benchmark._request_once(suite["study"], suite["cases"][0], "test-only-key",
                                          "measurement_cold", "cold", "test-only attestation")
        self.assertEqual(row["status"], "completed")
        self.assertIsNone(row["error_code"])
        self.assertEqual(row["completion_tokens_per_second"], 4.0)
        self.assertEqual(row["output_characters"], 2)

    def test_summary_uses_unfamiliar_case_ids_tiers_and_token_counts(self):
        suite = suite_fixture()
        first = dict(suite["cases"][0], id="long-context-x", context_tier="tier-17x",
                     target_prompt_tokens=17321, tolerance_tokens=11)
        second = dict(suite["cases"][0], id="short-context-y", context_tier="tier-3y",
                      target_prompt_tokens=317, tolerance_tokens=2)
        records = [
            {"case_id": first["id"], "context_tier": first["context_tier"],
             "condition": "cold", "attempt_kind": "measurement_cold", "status": "completed",
             "prompt_tokens": 17330, "completion_tokens": 43, "request_seconds": 8.0,
             "completion_tokens_per_second": 10.75, "context_target_match": True},
            {"case_id": second["id"], "context_tier": second["context_tier"],
             "condition": "cold", "attempt_kind": "measurement_cold", "status": "completed",
             "prompt_tokens": 310, "completion_tokens": 7, "request_seconds": 1.0,
             "completion_tokens_per_second": 7.0, "context_target_match": False},
        ]
        result = benchmark.summarize(records, [first, second], suite["study"])
        first_group, second_group = result["groups"][0], result["groups"][2]
        self.assertEqual((first_group["case_id"], first_group["context_tier"]),
                         ("long-context-x", "tier-17x"))
        self.assertEqual(first_group["median_completion_tokens"], 43)
        self.assertEqual(first_group["median_completion_tokens_per_second"], 10.75)
        self.assertEqual(first_group["context_matches"], 1)
        self.assertEqual((second_group["case_id"], second_group["context_tier"]),
                         ("short-context-y", "tier-3y"))
        self.assertEqual(second_group["median_completion_tokens"], 7)
        self.assertEqual(second_group["context_matches"], 0)

    def test_report_keeps_failure_and_missing_token_denominators(self):
        suite = suite_fixture()
        study = suite["study"]
        records = [
            {"case_id": "case-1", "context_tier": "tier-from-test-input", "condition": "cold",
             "attempt_kind": "measurement_cold", "status": "completed", "prompt_tokens": 4,
             "completion_tokens": 10, "request_seconds": 2.0, "completion_tokens_per_second": 5.0,
             "context_target_match": True},
            {"case_id": "case-1", "context_tier": "tier-from-test-input", "condition": "warm",
             "attempt_kind": "measurement_warm_1", "status": "failed", "prompt_tokens": None,
             "completion_tokens": None, "request_seconds": 1.0, "completion_tokens_per_second": None,
             "context_target_match": None},
            {"case_id": "case-1", "context_tier": "tier-from-test-input", "condition": "warm",
             "attempt_kind": "measurement_warm_2", "status": "completed", "prompt_tokens": 5,
             "completion_tokens": None, "request_seconds": 1.5, "completion_tokens_per_second": None,
             "context_target_match": False},
            {"case_id": "case-1", "context_tier": "tier-from-test-input", "condition": "warmup",
             "attempt_kind": "warmup_1", "status": "completed", "completion_tokens": 500},
        ]
        result = benchmark.summarize(records, suite["cases"], study)
        cold, warm = result["groups"]
        self.assertEqual(cold["throughput_denominator"], 1)
        self.assertEqual(warm["attempted_measurements"], 2)
        self.assertEqual(warm["failed_measurements"], 1)
        self.assertEqual(warm["missing_completion_token_count"], 2)
        self.assertEqual(warm["context_match_denominator"], 1)
        self.assertEqual(result["warmup_count"], 1)
        self.assertEqual(result["historical_comparison"]["status"], "not_comparable")


class HistoricalAuditTests(unittest.TestCase):
    def test_video_history_is_summarized_without_token_or_context_claims(self):
        summary = {
            "warmup_batch": 1, "measured_batches": [2, 3], "timing_scope": "submission to receipt",
            "batches": [
                {"batch": 1, "status": "COMPLETE", "workers": [{"ok": True}]},
                {"batch": 2, "status": "COMPLETE", "workers": [
                    {"ok": True, "completion_seconds": 12.0, "execution_seconds": 9.0,
                     "download_seconds": 0.2, "ffprobe": {"frames": "226"}}]},
                {"batch": 3, "status": "FAILED", "workers": []},
            ],
        }
        result = history_audit.inspect_history(summary)
        self.assertEqual(result["matched_measured_batches"], 2)
        self.assertEqual(result["measured_worker_attempts"], 1)
        self.assertEqual(result["distinct_recorded_output_frame_counts"], [226])
        self.assertFalse(result["text_completion_token_fields_present"])
        self.assertFalse(result["context_tier_fields_present"])
        self.assertEqual(result["comparison"], "not_comparable_to_text_completion_or_context_benchmarks")

    def test_batch_timing_scope_is_found_without_importing_its_values(self):
        summary = {"warmup_batch": 1, "measured_batches": [2],
                   "batches": [{"batch": 2, "status": "COMPLETE", "workers": []}]}
        batch_note = {"source_file": "batch-1.json", "batch_id": 1,
                      "timing_scope_present": True, "worker_records": 3}
        result = history_audit.inspect_history(summary, source_batch_records=[batch_note])
        self.assertTrue(result["timing_scope_present"])
        self.assertEqual(result["batch_timing_scope_record_count"], 1)
        self.assertEqual(result["source_batch_records"][0]["worker_records"], 3)
        self.assertEqual(result["comparison"], "not_comparable_to_text_completion_or_context_benchmarks")

    def test_duplicate_batch_rows_are_rejected(self):
        summary = {"warmup_batch": 1, "measured_batches": [2],
                   "batches": [{"batch": 2}, {"batch": 2}]}
        with self.assertRaisesRegex(ValueError, "unique integer id"):
            history_audit.inspect_history(summary)


if __name__ == "__main__":
    unittest.main()
