import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))

from analyze_stability import analyze, main


BASE = {
    "schema": "model-stability-trace.v1",
    "run": {
        "input_version": "fixture-v1",
        "sample_version": "sample-v1",
        "sample_set_sha256": hashlib.sha256(b"package-boundary-test-identifiers").hexdigest(),
        "service_id": "service-test",
        "model_id": "model-test",
        "recorded_at": "2026-11-04T12:00:00Z",
        "task_version": "task-v1",
        "trace_ref": "private-run-log.jsonl",
        "client_retries": 0,
        "concurrency": 1,
        "complete_terminal_states": ["completed", "end_turn"],
        "tiers": [
            {"id": "short", "case_count": 5, "repetitions_per_case": 4,
             "target_attempts": 20, "calibration_attempts": 1, "required": True,
             "extension": False, "target_prompt_tokens": 100, "token_tolerance": 0.05},
            {"id": "extended", "case_count": 5, "repetitions_per_case": 4,
             "target_attempts": 20, "calibration_attempts": 1, "required": False,
             "extension": True, "target_prompt_tokens": 200, "token_tolerance": 0.05},
        ],
    },
    "requests": [],
}


def request(request_id, tier="short", **overrides):
    repeat_number = int(request_id[1:])
    start = repeat_number * 10 + (220 if tier == "extended" else 0)
    row = {
        "phase": "formal",
        "request_id": request_id,
        "case_id": f"{tier}-case-{(repeat_number - 1) // 4 + 1}",
        "tier_id": tier,
        "repeat_index": (repeat_number - 1) % 4 + 1,
        "retry_count": 0,
        "transport": "stream",
        "http_status": 200,
        "terminal_state": "end_turn",
        "stream_done": True,
        "final_content_bytes": 8,
        "prompt_tokens": 100 if tier == "short" else 200,
        "completion_tokens": 12,
        "started_at_ms": start,
        "finished_at_ms": start + 10,
        "elapsed_ms": 10,
        "infra_error": False,
    }
    row.update(overrides)
    return row


def calibration(tier="short", attempt=1, **overrides):
    row = request("s1", tier, phase="calibration",
                  attempt=attempt, started_at_ms=0 if tier == "short" else 220,
                  finished_at_ms=10 if tier == "short" else 230)
    row["request_id"] = f"cal-{tier}-{attempt}"
    row.pop("case_id")
    row.pop("repeat_index")
    row.update(overrides)
    return row


def formal(doc):
    return [row for row in doc["requests"] if row["phase"] == "formal"]


def completed_document():
    doc = {**BASE, "run": {**BASE["run"], "tiers": [dict(t) for t in BASE["run"]["tiers"]]}}
    doc["requests"] = ([calibration()] + [request(f"s{i}") for i in range(1, 21)]
                       + [calibration("extended")]
                       + [request(f"e{i}", "extended") for i in range(1, 21)])
    return doc


class StabilityAnalysisTests(unittest.TestCase):
    def test_all_required_requests_complete_and_metrics_are_reported(self):
        report = analyze(completed_document())
        self.assertEqual(report["state"], "passed")
        self.assertTrue(report["required_tiers_passed"])
        short = report["tiers"][0]
        self.assertEqual((short["attempted"], short["succeeded"], short["failed"]), (20, 20, 0))
        self.assertEqual(short["latency_ms"], {"median": 10.0, "p95": 10, "max": 10})
        self.assertEqual(report["familiar_run_id"], None)

    def test_stream_without_done_is_incomplete_even_with_response_and_usage(self):
        doc = completed_document()
        formal(doc)[0].update(stream_done=False, response_id="resp-1", usage_tokens=42)
        report = analyze(doc)
        first = report["tiers"][0]["failures"][0]
        self.assertIn("stream_terminal_marker_missing", first["failure_reasons"])
        self.assertEqual(report["state"], "failed")

    def test_empty_terminal_state_and_empty_content_are_not_success(self):
        doc = completed_document()
        formal(doc)[0].update(terminal_state="empty", final_content_bytes=0,
                                   response_id="resp-2", usage_tokens=42)
        report = analyze(doc)
        reasons = report["tiers"][0]["failures"][0]["failure_reasons"]
        self.assertIn("complete_terminal_state_missing", reasons)
        self.assertIn("final_content_missing", reasons)

    def test_failed_request_keeps_attempted_denominator(self):
        doc = completed_document()
        formal(doc)[0].update(http_status=503, infra_error=True)
        report = analyze(doc)
        tier = report["tiers"][0]
        self.assertEqual((tier["attempted"], tier["succeeded"], tier["failed"]), (20, 19, 1))
        self.assertEqual(tier["infra_errors"], 1)

    def test_requests_after_failure_are_reported_as_stop_rule_violation(self):
        doc = completed_document()
        formal(doc)[0].update(http_status=429)
        report = analyze(doc)
        codes = {issue["code"] for tier in report["tiers"] for issue in tier["protocol_issues"]}
        self.assertIn("request_after_first_failure", codes)
        self.assertEqual(report["tiers"][1]["attempted"], 20)
        self.assertEqual(report["state"], "failed")

    def test_too_few_attempts_blocks_instead_of_passing(self):
        doc = completed_document()
        doc["requests"] = [request("s1")]
        report = analyze(doc)
        self.assertEqual(report["tiers"][0]["state"], "blocked")
        self.assertFalse(report["required_tiers_passed"])

    def test_nonstream_still_requires_explicit_terminal_state_and_content(self):
        doc = completed_document()
        formal(doc)[0].update(transport="nonstream", stream_done=None,
                                   terminal_state=None, final_content_bytes=20)
        report = analyze(doc)
        reasons = report["tiers"][0]["failures"][0]["failure_reasons"]
        self.assertIn("complete_terminal_state_missing", reasons)
        self.assertNotIn("stream_terminal_marker_missing", reasons)

    def test_calibration_outside_five_percent_blocks(self):
        doc = completed_document()
        formal(doc)[0]["prompt_tokens"] = 106
        report = analyze(doc)
        self.assertFalse(report["tiers"][0]["prompt_tokens_calibrated"])
        self.assertEqual(report["tiers"][0]["state"], "blocked")

    def test_tier_order_violation_is_not_hidden(self):
        doc = completed_document()
        doc["requests"] = [request("e1", "extended"), request("s1")]
        report = analyze(doc)
        self.assertIn("tier_order_violation",
                      {issue["code"] for tier in report["tiers"] for issue in tier["protocol_issues"]})

    def test_invalid_retry_or_parallel_conditions_block(self):
        doc = completed_document()
        doc["run"]["client_retries"] = 1
        doc["run"]["concurrency"] = 2
        report = analyze(doc)
        codes = {item["code"] for item in report["protocol_issues"]}
        self.assertEqual(codes, {"client_retries_not_zero", "concurrency_not_serial"})
        self.assertFalse(report["required_tiers_passed"])

    def test_overlapping_request_intervals_are_detected_even_if_run_claims_serial(self):
        doc = completed_document()
        formal(doc)[1].update(started_at_ms=5, finished_at_ms=15)
        report = analyze(doc)
        self.assertIn("requests_not_serial",
                      {issue["code"] for tier in report["tiers"] for issue in tier["protocol_issues"]})

    def test_extension_failure_does_not_change_required_tier_result(self):
        doc = completed_document()
        formal(doc)[20].update(http_status=503, infra_error=True)
        report = analyze(doc)
        self.assertTrue(report["required_tiers_passed"])
        self.assertEqual(report["state"], "passed")
        self.assertEqual(report["tiers"][0]["state"], "passed")
        self.assertEqual(report["tiers"][1]["state"], "failed")
        self.assertTrue(report["tiers"][1]["protocol_issues"])

    def test_calibration_count_is_separate_from_formal_denominator(self):
        report = analyze(completed_document())
        self.assertEqual((report["total_recorded_attempts"], report["formal_attempts"],
                          report["calibration_attempts"]), (42, 40, 2))
        self.assertEqual(report["tiers"][0]["calibration"]["attempted"], 1)
        self.assertTrue(report["tiers"][0]["calibration"]["passed"])

    def test_missing_or_invalid_calibration_declaration_is_rejected(self):
        for value in (None, 0, 4, True, 1.0, "1"):
            with self.subTest(value=value):
                doc = completed_document()
                doc["run"]["tiers"][0]["calibration_attempts"] = value
                with self.assertRaisesRegex(ValueError, "calibration_attempts"):
                    analyze(doc)

    def test_missing_calibration_records_block_even_with_twenty_successes(self):
        doc = completed_document()
        doc["requests"] = formal(doc)
        report = analyze(doc)
        self.assertEqual(report["state"], "blocked")
        self.assertEqual(report["tiers"][0]["attempted"], 20)
        self.assertIn("calibration_count_mismatch", {i["code"] for i in report["tiers"][0]["protocol_issues"]})

    def test_three_calibrations_may_adjust_tokens_before_formal(self):
        doc = completed_document()
        doc["run"]["tiers"][0]["calibration_attempts"] = 3
        doc["requests"][:1] = [calibration(attempt=i + 1, prompt_tokens=t,
                                            started_at_ms=i * 3, finished_at_ms=(i + 1) * 3,
                                            elapsed_ms=3)
                                for i, t in enumerate((50, 90, 105))]
        report = analyze(doc)
        self.assertEqual(report["state"], "passed")
        self.assertEqual(report["tiers"][0]["attempted"], 20)
        self.assertEqual(report["tiers"][0]["calibration"]["prompt_tokens"], [50, 90, 105])

    def test_failed_calibration_retains_failure_and_following_formal_rows(self):
        doc = completed_document()
        doc["requests"][0].update(http_status=503, stream_done=False)
        report = analyze(doc)
        tier = report["tiers"][0]
        self.assertFalse(report["required_tiers_passed"])
        self.assertEqual(tier["attempted"], 20)
        self.assertEqual(tier["calibration"]["failed"], 1)
        self.assertEqual(tier["calibration"]["infra_errors"], 1)
        self.assertIn("stream_terminal_marker_missing", tier["calibration"]["failures"][0]["failure_reasons"])
        self.assertIn("request_after_first_failure", {i["code"] for i in tier["protocol_issues"]})

    def test_calibration_outside_target_or_after_formal_blocks(self):
        for tokens, move in ((106, False), (100, True)):
            with self.subTest(tokens=tokens, move=move):
                doc = completed_document()
                doc["requests"][0]["prompt_tokens"] = tokens
                if move:
                    doc["requests"][0], doc["requests"][1] = doc["requests"][1], doc["requests"][0]
                self.assertEqual(analyze(doc)["state"], "blocked")

    def test_calibration_cannot_continue_after_reaching_target(self):
        doc = completed_document()
        doc["run"]["tiers"][0]["calibration_attempts"] = 2
        doc["requests"].insert(1, calibration(attempt=2))
        report = analyze(doc)
        self.assertIn("calibration_after_target_reached", {i["code"] for i in report["tiers"][0]["protocol_issues"]})
        self.assertEqual(report["state"], "blocked")

    def test_health_readiness_and_preparation_do_not_fill_formal_samples(self):
        for phase in ("health", "readiness", "preparation"):
            with self.subTest(phase=phase):
                doc = completed_document()
                for row in formal(doc)[:20]:
                    row["phase"] = phase
                report = analyze(doc)
                self.assertEqual(report["tiers"][0]["attempted"], 0)
                self.assertEqual(report["tiers"][0]["excluded_requests"]["attempted"], 20)
                self.assertEqual(report["state"], "blocked")

    def test_missing_or_unknown_phase_is_not_assumed_formal(self):
        for value in (None, "warmup", ""):
            doc = completed_document()
            formal(doc)[0]["phase"] = value
            with self.assertRaisesRegex(ValueError, "phase"):
                analyze(doc)

    def test_retries_remain_visible_without_inventing_hidden_attempts(self):
        doc = completed_document()
        formal(doc)[0].update(http_status=429, retry_count=0)
        formal(doc)[1].update(retry_count=1, case_id=formal(doc)[0]["case_id"], repeat_index=1)
        report = analyze(doc)
        tier = report["tiers"][0]
        self.assertEqual((tier["attempted"], tier["succeeded"], tier["failed"]), (20, 18, 2))
        self.assertEqual(tier["retry_accounting"], {"without_retries": 19, "with_retries": 1,
                                                  "declared_retry_count": 1})
        self.assertEqual(len(tier["failures"]), 2)
        self.assertEqual(tier["failures"][1]["retry_count"], 1)

    def test_boolean_and_float_retry_or_concurrency_values_cannot_pass(self):
        for field, values in (("client_retries", (False, 0.0)), ("concurrency", (True, 1.0))):
            for value in values:
                doc = completed_document()
                doc["run"][field] = value
                self.assertFalse(analyze(doc)["required_tiers_passed"])
        for value in (False, 0.0, None, -1):
            doc = completed_document()
            formal(doc)[0]["retry_count"] = value
            self.assertEqual(analyze(doc)["tiers"][0]["failed"], 1)

    def test_stream_marker_must_be_literal_true_and_terminal_must_be_complete(self):
        for value in (None, False, 1, "true"):
            doc = completed_document()
            formal(doc)[0]["stream_done"] = value
            self.assertEqual(analyze(doc)["tiers"][0]["failed"], 1)
        for state in ("truncated", "usage_only", "streaming", "incomplete"):
            doc = completed_document()
            formal(doc)[0]["terminal_state"] = state
            self.assertEqual(analyze(doc)["tiers"][0]["failed"], 1)

    def test_missing_timing_reports_issue_without_dropping_failed_row(self):
        doc = completed_document()
        formal(doc)[0].pop("elapsed_ms")
        formal(doc)[0]["http_status"] = 503
        report = analyze(doc)
        self.assertEqual(report["tiers"][0]["attempted"], 20)
        self.assertIn("request_timing_missing_or_invalid", {i["code"] for i in report["tiers"][0]["protocol_issues"]})

    def test_duplicate_repeat_and_excess_attempts_do_not_pass(self):
        doc = completed_document()
        formal(doc)[1]["repeat_index"] = 1
        self.assertEqual(analyze(doc)["state"], "blocked")
        doc = completed_document()
        extra = request("s21", case_id="short-case-1", repeat_index=1)
        doc["requests"].insert(21, extra)
        self.assertEqual(analyze(doc)["tiers"][0]["attempted"], 21)
        self.assertEqual(analyze(doc)["state"], "blocked")

    def test_missing_metadata_blocks_without_filling_from_history(self):
        for field in ("sample_version", "sample_set_sha256", "model_id", "trace_ref"):
            doc = completed_document()
            doc["run"].pop(field)
            report = analyze(doc)
            self.assertEqual(report["state"], "blocked")
            self.assertIn(field, report["missing_run_fields"])

    def test_calibration_count_and_sequence_cannot_be_forged(self):
        for count, attempt in ((2, 1), (1, 2)):
            doc = completed_document()
            doc["run"]["tiers"][0]["calibration_attempts"] = count
            doc["requests"][0]["attempt"] = attempt
            self.assertEqual(analyze(doc)["state"], "blocked")

    def test_retry_in_preparation_still_blocks_compliance(self):
        doc = completed_document()
        doc["requests"].insert(0, calibration(phase="preparation", request_id="prep", retry_count=1))
        report = analyze(doc)
        self.assertFalse(report["required_tiers_passed"])
        self.assertEqual(report["tiers"][0]["excluded_requests"]["with_retries"], 1)

    def test_cli_outputs_and_exit_codes_for_passed_blocked_and_failed(self):
        for mode, expected_code in (("passed", 0), ("blocked", 2), ("failed", 2)):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                doc = completed_document()
                if mode == "blocked":
                    doc["run"].pop("sample_version")
                if mode == "failed":
                    formal(doc)[0]["stream_done"] = False
                source, output, markdown = (root / name for name in ("trace.json", "report.json", "report.md"))
                source.write_text(json.dumps(doc), encoding="utf-8")
                with contextlib.redirect_stdout(io.StringIO()):
                    code = main(["--input", str(source), "--output", str(output), "--markdown", str(markdown)])
                self.assertEqual(code, expected_code)
                report = json.loads(output.read_text(encoding="utf-8"))
                self.assertEqual(report["state"], mode)
                self.assertIsNone(report["familiar_run_id"])
                text = markdown.read_text(encoding="utf-8")
                self.assertIn("Attempted/succeeded/failed: 20/", text)
                self.assertIn("Calibration:", text)
                self.assertIn("Retry accounting:", text)

    def test_cli_invalid_input_and_aliased_paths_do_not_overwrite_trace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "trace.json"
            source.write_text(json.dumps(completed_document()), encoding="utf-8")
            original = source.read_bytes()
            subdir = root / "subdir"
            subdir.mkdir()
            with contextlib.redirect_stderr(io.StringIO()):
                code = main(["--input", str(source), "--output", str(subdir / ".." / "trace.json"),
                             "--markdown", str(root / "report.md")])
            self.assertEqual(code, 1)
            self.assertEqual(source.read_bytes(), original)
            source.write_text('{"schema": NaN}', encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                code = main(["--input", str(source), "--output", str(root / "report.json"),
                             "--markdown", str(root / "report.md")])
            self.assertEqual(code, 1)
            self.assertFalse((root / "report.json").exists())

    def test_zero_usage_cannot_be_recalibrated_into_a_pass(self):
        doc = completed_document()
        doc["run"]["tiers"][0]["calibration_attempts"] = 2
        doc["requests"][:1] = [calibration(prompt_tokens=0, elapsed_ms=3, finished_at_ms=3),
                                calibration(attempt=2, elapsed_ms=3, started_at_ms=3, finished_at_ms=6)]
        report = analyze(doc)
        self.assertEqual(report["state"], "blocked")
        self.assertIn("calibration_after_invalid_usage", {i["code"] for i in report["tiers"][0]["protocol_issues"]})

    def test_calibration_failure_alone_blocks_and_is_preserved(self):
        doc = completed_document()
        doc["requests"] = [calibration(http_status=503)]
        report = analyze(doc)
        self.assertEqual(report["state"], "blocked")
        self.assertEqual(report["total_recorded_attempts"], 1)
        self.assertEqual(report["formal_attempts"], 0)
        self.assertEqual(report["tiers"][0]["calibration"]["failed"], 1)

    def test_nested_overlaps_do_not_reset_the_serial_high_watermark(self):
        doc = completed_document()
        formal(doc)[0].update(started_at_ms=10, finished_at_ms=100, elapsed_ms=90)
        formal(doc)[1].update(started_at_ms=20, finished_at_ms=30, elapsed_ms=10)
        report = analyze(doc)
        overlapping = {i["request_id"] for i in report["tiers"][0]["protocol_issues"]
                       if i["code"] == "requests_not_serial"}
        self.assertIn("s3", overlapping)

    def test_empty_cannot_be_configured_as_a_complete_terminal_state(self):
        doc = completed_document()
        doc["run"]["complete_terminal_states"] = ["empty"]
        with self.assertRaises(ValueError):
            analyze(doc)


if __name__ == "__main__":
    unittest.main()
