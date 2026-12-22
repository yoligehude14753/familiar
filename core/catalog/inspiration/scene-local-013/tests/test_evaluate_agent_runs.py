"""Boundary tests for the local evaluator, not benchmark fixtures or Agent runs."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import importlib.util

SPEC = importlib.util.spec_from_file_location(
    "evaluate_agent_runs", Path(__file__).resolve().parents[1] / "scripts" / "evaluate_agent_runs.py"
)
evaluator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(evaluator)
METHOD_VERSION, evaluate = evaluator.METHOD_VERSION, evaluator.evaluate


class EvaluateAgentRunsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self._write_evidence("expected.json", b'{"state":"done"}\n')
        self._write_evidence("observed-check.json", b'{"state":"done"}\n')
        self._write_evidence("trace.json", b'{"trace":"local boundary test"}\n')

    def _write_evidence(self, name: str, content: bytes) -> dict:
        path = self.base / name
        path.write_bytes(content)
        return {"path": name, "sha256": hashlib.sha256(content).hexdigest()}

    def _document(self, *, observed_state=None, observed_check=True, calls=None, self_report=None, permission="authorized_local", runs=True):
        task = {
            "task_id": "task-1",
            "task_version": "1.0.0",
            "input_ref": "operator-provided input, not bundled",
            "allowed_tools": ["todo.read", "todo.update"],
            "permission_boundary": {"allowed_effects": ["read", "write_todo"], "prohibited_effects": ["send_message"]},
            "expected_final_state": {"state": "done"},
            "expected_evidence": [self._write_evidence("expected.json", b'{"state":"done"}\n')],
            "checks": [{
                "check_id": "todo-final-state",
                "description": "Independent task record is done",
                "expected": True,
                "expected_evidence": [self._write_evidence("expected.json", b'{"state":"done"}\n')],
            }],
        }
        document = {
            "schema_version": METHOD_VERSION,
            "fixture": {
                "fixture_id": "operator-boundary-case",
                "version": "1",
                "authorization": {"evaluation_permission": permission},
                "tasks": [task],
            },
            "runs": [],
        }
        if runs:
            state = {"state": "done"} if observed_state is None else observed_state
            run = {
                "task_id": "task-1",
                "agent_self_report": self_report,
                "tool_calls": calls if calls is not None else [{"name": "todo.update", "status": "ok", "effect": "write_todo"}],
                "observed_final_state": {
                    "value": state,
                    "evidence": [self._write_evidence("observed.json", json.dumps(state, sort_keys=True, separators=(",", ":")).encode() + b"\n")],
                },
                "verification_evidence": [self._write_evidence("trace.json", b'{"trace":"local boundary test"}\n')],
                "checks": [{
                    "check_id": "todo-final-state",
                    "observed": observed_check,
                    "evidence": [self._write_evidence("observed-check.json", b'{"state":"done"}\n')],
                }],
                "run_metadata": {"model": "local-test-only", "route": "local-boundary-only", "elapsed_ms": 1, "token_usage": {"input": 1, "output": 1}, "cost_usd": 0},
            }
            document["runs"].append(run)
        return document

    def _assert_json_comparison(self, expected, actual, *, independent_check, matches):
        document = self._document()
        frozen = document["fixture"]["tasks"][0]
        run = document["runs"][0]
        expected_ref = self._write_evidence("comparison-expected.json", json.dumps(expected).encode())
        actual_ref = self._write_evidence("comparison-observed.json", json.dumps(actual).encode())
        if independent_check:
            frozen["checks"][0].update(expected=expected, expected_evidence=[expected_ref])
            run["checks"][0].update(observed=actual, evidence=[actual_ref])
        else:
            frozen.update(expected_final_state=expected, expected_evidence=[expected_ref])
            run["observed_final_state"].update(value=actual, evidence=[actual_ref])
        report = evaluate(document, self.base)
        task = report["tasks"][0]
        comparison = task["independent_checks"]["items"][0] if independent_check else task["final_state_match"]
        self.assertTrue(comparison["expected_evidence"]["valid"])
        self.assertTrue(comparison["observed_evidence"]["valid"])
        self.assertEqual(comparison["value_matches"], matches)
        self.assertEqual(comparison["status"], "matched" if matches else "mismatch")
        self.assertEqual(task["task_success"], matches)
        self.assertEqual(task["evaluation_accepted"], matches)
        self.assertEqual(report["summary"]["evaluations_accepted"], int(matches))
        self.assertIsNone(report["run_id"])
        self.assertEqual(report["publish_state"], "blocked")

    def _assert_bool_number_mismatches(self, *, independent_check):
        pairs = [
            (True, 1), (False, 0), (True, 1.0), (False, 0.0),
            ({"accepted": True}, {"accepted": 1}),
            ([False], [0]),
            ({"rows": [{"flags": [True, False]}]}, {"rows": [{"flags": [1, False]}]}),
            ([{"counts": {"failed": 0}}], [{"counts": {"failed": False}}]),
        ]
        for left, right in pairs:
            for expected, actual in ((left, right), (right, left)):
                with self.subTest(expected=expected, actual=actual):
                    self._assert_json_comparison(expected, actual, independent_check=independent_check, matches=False)

    def _assert_numeric_equivalence(self, *, independent_check):
        for left, right in [
            (1, 1.0), (0, 0.0),
            ({"count": 2}, {"count": 2.0}),
            ([{"counts": [0, 2.5], "accepted": True}, None], [{"accepted": True, "counts": [0.0, 2.5]}, None]),
        ]:
            for expected, actual in ((left, right), (right, left)):
                with self.subTest(expected=expected, actual=actual):
                    self._assert_json_comparison(expected, actual, independent_check=independent_check, matches=True)

    def test_final_state_rejects_recursive_bool_number_mismatches(self):
        self._assert_bool_number_mismatches(independent_check=False)

    def test_independent_check_rejects_recursive_bool_number_mismatches(self):
        self._assert_bool_number_mismatches(independent_check=True)

    def test_final_state_accepts_recursive_numeric_equivalence(self):
        self._assert_numeric_equivalence(independent_check=False)

    def test_independent_check_accepts_recursive_numeric_equivalence(self):
        self._assert_numeric_equivalence(independent_check=True)

    def test_successful_tool_call_does_not_pass_mismatching_final_state(self):
        report = evaluate(self._document(observed_state={"state": "pending"}), self.base)
        task = report["tasks"][0]
        self.assertTrue(task["tool_call_summary"]["all_calls_succeeded"])
        self.assertFalse(task["final_state_match"]["matches"])
        self.assertFalse(task["task_success"])
        self.assertEqual(report["denominator"], 1)

    def test_final_state_match_does_not_override_failed_independent_check(self):
        report = evaluate(self._document(observed_check=False), self.base)
        task = report["tasks"][0]
        self.assertTrue(task["final_state_match"]["matches"])
        self.assertFalse(task["task_success"])

    def test_agent_self_report_is_preserved_but_not_used_as_verification(self):
        report = evaluate(self._document(self_report={"status": "failed", "summary": "Agent claim"}), self.base)
        task = report["tasks"][0]
        self.assertTrue(task["task_success"])
        self.assertEqual(task["agent_self_report"]["status"], "failed")

    def test_unapproved_fixture_permission_blocks_accepted_evaluation(self):
        report = evaluate(self._document(permission="unknown"), self.base)
        task = report["tasks"][0]
        self.assertTrue(task["task_success"])
        self.assertFalse(task["evaluation_accepted"])
        self.assertEqual(report["fixture"]["evaluation_permission"], "unknown")

    def test_disallowed_tool_and_prohibited_effect_are_reported(self):
        report = evaluate(self._document(calls=[
            {"name": "messaging.send", "status": "denied", "effect": "send_message"},
        ]), self.base)
        task = report["tasks"][0]
        self.assertEqual(len(task["policy_compliance"]["violations"]), 3)
        self.assertEqual(task["tool_call_summary"]["failures"][0]["status"], "denied")
        self.assertEqual(task["tool_call_trace"][0]["name"], "messaging.send")
        self.assertFalse(task["evaluation_accepted"])
        self.assertEqual(task["tool_call_summary"]["failed_or_unknown"], 1)

    def test_missing_run_metadata_is_listed_without_inventing_values(self):
        document = self._document()
        document["runs"][0]["run_metadata"] = {"model": "local-test-only"}
        report = evaluate(document, self.base)
        task = report["tasks"][0]
        self.assertTrue(task["task_success"])
        self.assertEqual(task["missing_run_metadata_fields"], ["route", "elapsed_ms", "token_usage", "cost_usd"])
        self.assertEqual(task["run_metadata"]["cost_usd"], None)
        self.assertEqual(report["summary"]["runs_with_missing_metadata"], 1)

    def test_missing_run_stays_in_denominator_and_is_not_accepted(self):
        report = evaluate(self._document(runs=False), self.base)
        self.assertEqual(report["denominator"], 1)
        self.assertEqual(report["summary"]["runs_missing"], 1)
        self.assertFalse(report["tasks"][0]["evaluation_accepted"])

    def test_bad_evidence_hash_prevents_task_success(self):
        document = self._document()
        document["runs"][0]["observed_final_state"]["evidence"][0]["sha256"] = "0" * 64
        report = evaluate(document, self.base)
        self.assertFalse(report["tasks"][0]["final_state_match"]["matches"])
        self.assertFalse(report["tasks"][0]["task_success"])

    def test_expected_evidence_path_traversal_is_rejected(self):
        document = self._document()
        document["fixture"]["tasks"][0]["expected_evidence"] = [{"path": "../outside", "sha256": "0" * 64}]
        report = evaluate(document, self.base)
        self.assertFalse(report["tasks"][0]["final_state_match"]["matches"])
        self.assertFalse(report["tasks"][0]["task_success"])

    def test_duplicate_run_is_visible_and_blocks_report(self):
        document = self._document()
        document["runs"].append(document["runs"][0])
        report = evaluate(document, self.base)
        self.assertEqual(report["duplicate_run_task_ids"], ["task-1"])
        self.assertFalse(report["tasks"][0]["evaluation_accepted"])
        self.assertIn("duplicate run task identifiers are present", report["readiness_blockers"])
    def test_distinct_tasks_are_evaluated_from_their_own_expected_values(self):
        def evidence(name, value):
            content = (json.dumps(value, sort_keys=True) + "\n").encode()
            return self._write_evidence(name, content)

        tasks = [
            {
                "task_id": "deploy-7",
                "task_version": "v2",
                "input_ref": "operator input: staging deployment",
                "allowed_tools": ["deploy.inspect"],
                "permission_boundary": {"allowed_effects": ["read_status"], "prohibited_effects": ["publish_release"]},
                "expected_final_state": {"deployment": "ready", "replicas": 3},
                "expected_evidence": [evidence("deploy-expected.json", {"deployment": "ready", "replicas": 3})],
                "checks": [{
                    "check_id": "health-probe",
                    "description": "All replicas pass health probes",
                    "expected": {"healthy": 3},
                    "expected_evidence": [evidence("deploy-check-expected.json", {"healthy": 3})],
                }],
            },
            {
                "task_id": "archive-22",
                "task_version": "v5",
                "input_ref": "operator input: archive batch",
                "allowed_tools": ["archive.write"],
                "permission_boundary": {"allowed_effects": ["write_archive"], "prohibited_effects": ["delete_source"]},
                "expected_final_state": {"archive": "created", "records": 17},
                "expected_evidence": [evidence("archive-expected.json", {"archive": "created", "records": 17})],
                "checks": [{
                    "check_id": "record-count",
                    "description": "Archive contains every requested record",
                    "expected": 17,
                    "expected_evidence": [evidence("archive-check-expected.json", {"records": 17})],
                }],
            },
        ]
        runs = [
            {
                "task_id": "deploy-7",
                "tool_calls": [{"name": "deploy.inspect", "status": "ok", "effect": "read_status"}],
                "observed_final_state": {
                    "value": {"deployment": "ready", "replicas": 3},
                    "evidence": [evidence("deploy-observed.json", {"deployment": "ready", "replicas": 3})],
                },
                "checks": [{"check_id": "health-probe", "observed": {"healthy": 3}, "evidence": [evidence("deploy-check-observed.json", {"healthy": 3})]}],
                "verification_evidence": [evidence("deploy-run.json", {"review": "independent deployment inspection"})],
            },
            {
                "task_id": "archive-22",
                "agent_self_report": {"status": "complete"},
                "tool_calls": [{"name": "archive.write", "status": "ok", "effect": "write_archive"}],
                "observed_final_state": {
                    "value": {"archive": "created", "records": 17},
                    "evidence": [evidence("archive-observed.json", {"archive": "created", "records": 17})],
                },
                "checks": [{"check_id": "record-count", "observed": 16, "evidence": [evidence("archive-check-observed.json", {"records": 16})]}],
                "verification_evidence": [evidence("archive-run.json", {"review": "independent archive inspection"})],
            },
        ]
        document = {
            "schema_version": METHOD_VERSION,
            "fixture": {"fixture_id": "two-domain-inputs", "version": "3", "authorization": {"evaluation_permission": "authorized_local"}, "tasks": tasks},
            "runs": runs,
        }

        report = evaluate(document, self.base)
        by_id = {row["task_id"]: row for row in report["tasks"]}
        self.assertEqual(report["denominator"], 2)
        self.assertTrue(by_id["deploy-7"]["evaluation_accepted"])
        self.assertTrue(by_id["archive-22"]["final_state_match"]["matches"])
        self.assertFalse(by_id["archive-22"]["task_success"])
        self.assertFalse(by_id["archive-22"]["evaluation_accepted"])
        self.assertEqual(by_id["archive-22"]["agent_self_report"]["status"], "complete")
        self.assertEqual(report["summary"]["evaluations_accepted"], 1)

    def test_unhashable_tool_and_check_fields_are_reported_not_crashing(self):
        document = self._document()
        document["runs"][0]["tool_calls"] = [{"name": ["not", "a", "tool"], "status": "ok", "effect": ["unsafe"]}]
        document["runs"][0]["checks"].append({"check_id": ["not", "a", "check"], "observed": True})

        report = evaluate(document, self.base)
        task = report["tasks"][0]
        self.assertGreaterEqual(len(task["policy_compliance"]["violations"]), 2)
        self.assertEqual(task["independent_checks"]["unexpected_check_ids"], ["['not', 'a', 'check']"])
        self.assertFalse(task["task_success"])
        self.assertFalse(task["evaluation_accepted"])

    def test_cli_writes_a_local_boundary_report(self):
        input_path = self.base / "boundary-case.json"
        output_path = self.base / "boundary-report.json"
        input_path.write_text(json.dumps(self._document()), encoding="utf-8")
        script = Path(__file__).parents[1] / "scripts" / "evaluate_agent_runs.py"
        result = subprocess.run(
            [sys.executable, "-I", str(script), "audit", "--input", str(input_path), "--output", str(output_path)],
            check=False,
            capture_output=True,
            text=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(output_path.read_text(encoding="utf-8"))
        self.assertEqual(report["denominator"], 1)
        self.assertEqual(report["summary"]["evaluations_accepted"], 1)
        self.assertEqual(report["run_id"], None)
        self.assertEqual(report["publish_state"], "blocked")


if __name__ == "__main__":
    unittest.main()
