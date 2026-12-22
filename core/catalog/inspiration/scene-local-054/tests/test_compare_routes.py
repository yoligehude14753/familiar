# Boundary tests for the local route evidence auditor, not a public demo fixture.
# Run: python -I -m unittest discover -s <package>/tests -v
# Requires Python stdlib. All ephemeral inputs remain inside this tests directory.
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

PACKAGE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("compare_routes", PACKAGE / "scripts/compare_routes.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class RouteAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=PACKAGE / "tests")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.serial = 0
        self.bundle = self.make_bundle()

    def ref(self, value):
        self.serial += 1
        path = self.root / f"artifact-{self.serial}.json"
        raw = json.dumps(value, ensure_ascii=False).encode()
        path.write_bytes(raw)
        return {"path": path.name, "sha256": hashlib.sha256(raw).hexdigest()}

    def make_bundle(self):
        # Original algorithm test values. Never export as authorized video-node material.
        fixed = {"node": "boundary-test", "promptVersion": "test@1", "schemaVersion": "test@1",
                 "evaluatorVersion": module.VERSION, "targetDuration": 7,
                 "input": self.ref({"testOnly": True}), "prompt": self.ref("boundary test"),
                 "nodeSchema": self.ref({"type": "object", "properties": {"duration": {"type": "number"}},
                                         "required": ["duration"], "additionalProperties": False}),
                 "checks": self.ref([{"id": "duration", "pointer": "/duration", "equals": 7}])}
        context = {key + "Hash": fixed[key]["sha256"] for key in module.FIXED}
        context.update({key: fixed[key] for key in ("node", "promptVersion", "schemaVersion", "evaluatorVersion", "targetDuration")})
        arms = []
        for model in ("test_model_a", "test_model_b"):
            catalog = self.ref([model, "test_alias"])
            route = self.ref({"requestedModel": model, "resolvedModel": model, "reason": "test exact ID",
                              "recordedAt": "test-clock", "catalogHash": catalog["sha256"]})
            attempt = {"attempt": 1, "requestedModel": model, "resolvedModel": model,
                       "context": copy.deepcopy(context), "paramsHash": module.digest({"temperature": 0}),
                       "status": "success", "cache": "miss", "httpStatus": 200,
                       "finishReason": "stop", "errorCode": None, "tokens": {"prompt": 2, "completion": 3, "total": 5},
                       "latencyMs": 1, "costMicros": None, "routeEvidence": route,
                       "output": self.ref({"duration": 7})}
            arms.append({"id": model, "requestedModel": model, "params": {"temperature": 0},
                         "allowFallback": False, "fallbackRequestedModels": [], "catalog": catalog, "attempts": [attempt]})
        return {"version": module.VERSION, "frozen": fixed, "arms": arms}

    def audit(self):
        return module.compare(self.bundle, self.root)

    def first(self):
        return self.bundle["arms"][0]["attempts"][0]

    def test_independent_checks_and_nullable_cost(self):
        result = self.audit()
        self.assertTrue(result["modelOnlyComparisonAllowed"])
        self.assertIsNone(result["arms"][0]["attempts"][0]["costMicros"])
        self.assertEqual(result["arms"][0]["attempts"][0]["capabilityState"], "NODE_QUALIFIED")
        self.assertIsNone(result["run_id"])
        self.assertEqual(result["publish_state"], "blocked")

    def test_output_changes_score_and_qualification(self):
        self.first()["output"] = self.ref({"duration": 8})
        row = self.audit()["arms"][0]["attempts"][0]
        self.assertEqual(row["checkPassFraction"], 0)
        self.assertEqual(row["capabilityState"], "STRUCTURED_OK")

    def test_reasoning_envelope_and_json_fence_are_removed(self):
        raw = b'''<think>private reasoning</think>
```json
{"duration":7}
```'''
        path = self.root / "wrapped-response.txt"
        path.write_bytes(raw)
        self.first()["output"] = {"path": path.name, "sha256": hashlib.sha256(raw).hexdigest()}
        row = self.audit()["arms"][0]["attempts"][0]
        self.assertEqual(row["capabilityState"], "NODE_QUALIFIED")
        self.assertNotIn("private reasoning", json.dumps(row))

    def test_schema_failure_is_not_structured_success(self):
        self.first()["output"] = self.ref({"duration": True})
        self.assertEqual(self.audit()["arms"][0]["attempts"][0]["capabilityState"], "TRANSPORT_OK")

    def test_cache_and_failures_have_separate_counts(self):
        self.first()["cache"] = "hit"
        other = self.bundle["arms"][1]["attempts"][0]
        other.update(status="failed", httpStatus=429, errorCode="test_failure", output=None)
        result = self.audit()
        self.assertFalse(result["modelOnlyComparisonAllowed"])
        self.assertEqual(result["counts"]["failed"], 1)
        self.assertEqual(result["counts"]["cacheHit"], 1)
        self.assertEqual(result["counts"]["eligible"], 0)

    def test_unknown_cache_is_not_model_evidence(self):
        self.first()["cache"] = "unknown"
        self.assertFalse(self.audit()["modelOnlyComparisonAllowed"])

    def test_parameter_differences_are_reported(self):
        self.bundle["arms"][0]["params"]["seed"] = None
        self.first()["paramsHash"] = module.digest(self.bundle["arms"][0]["params"])
        result = self.audit()
        self.assertEqual(result["parameterDifferences"], ["seed"])
        self.assertFalse(result["modelOnlyComparisonAllowed"])

    def test_frozen_input_mismatch_rejected(self):
        self.first()["context"]["promptVersion"] = "changed"
        with self.assertRaisesRegex(ValueError, "context mismatch"):
            self.audit()

    def test_route_identity_mismatch_rejected(self):
        self.first()["resolvedModel"] = "test_alias"
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            self.audit()

    def test_alias_is_attributed_to_resolved_model(self):
        attempt = self.first()
        attempt["resolvedModel"] = "test_alias"
        attempt["routeEvidence"] = self.ref({"requestedModel": attempt["requestedModel"], "resolvedModel": "test_alias",
                                              "reason": "test alias mapping", "recordedAt": "test-clock",
                                              "catalogHash": self.bundle["arms"][0]["catalog"]["sha256"]})
        self.assertEqual(self.audit()["arms"][0]["attempts"][0]["resolvedModel"], "test_alias")

    def test_silent_fallback_rejected(self):
        self.first()["requestedModel"] = "not_configured"
        with self.assertRaisesRegex(ValueError, "unconfigured fallback"):
            self.audit()

    def test_explicit_fallback_retains_all_attempts(self):
        arm = self.bundle["arms"][0]
        arm.update(allowFallback=True, fallbackRequestedModels=["test_alias"])
        retry = copy.deepcopy(self.first())
        retry.update(attempt=2, requestedModel="test_alias", resolvedModel="test_alias")
        retry["routeEvidence"] = self.ref({"requestedModel": "test_alias", "resolvedModel": "test_alias",
                                           "reason": "test explicit fallback", "recordedAt": "test-clock",
                                           "catalogHash": arm["catalog"]["sha256"]})
        self.first().update(status="failed", httpStatus=503, errorCode="test_unavailable", output=None)
        arm["attempts"].append(retry)
        result = self.audit()
        self.assertEqual(result["counts"]["attempts"], 3)
        self.assertFalse(result["modelOnlyComparisonAllowed"])

    def test_hash_tampering_rejected(self):
        (self.root / self.first()["output"]["path"]).write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            self.audit()

    def test_unsupported_schema_fails_closed(self):
        self.bundle["frozen"]["nodeSchema"] = self.ref({"type": "object", "oneOf": []})
        with self.assertRaisesRegex(ValueError, "unsupported node schema"):
            self.audit()

    def test_symlink_and_traversal_rejected(self):
        with self.assertRaisesRegex(ValueError, "inside bundle"):
            module.artifact(self.root, {"path": "../x", "sha256": "x"})
        # Do not create any symlink, including in tests.

    def test_bad_token_total_rejected(self):
        self.first()["tokens"]["total"] = 99
        with self.assertRaisesRegex(ValueError, "totals mismatch"):
            self.audit()

    def test_duplicate_json_keys_rejected(self):
        path = self.root / "duplicate-keys.json"
        path.write_text('{"model":"first","model":"second"}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
            module.load(path)

    def test_array_pointer_rejects_python_indices(self):
        for path in ("/shots/-1", "/shots/01", "/shots/+1", "/shots/ 1"):
            with self.subTest(path=path):
                checks = [{"id": "last", "pointer": path, "equals": "last"}]
                self.assertFalse(module.check_output({"shots": ["first", "last"]}, checks)[0]["passed"])

    def test_pointer_requires_container_and_valid_escape(self):
        for value, path, expected in (("abc", "/1", "b"), ({"bad~2key": 3}, "/bad~2key", 3)):
            with self.subTest(path=path):
                checks = [{"id": "invalid", "pointer": path, "equals": expected}]
                self.assertFalse(module.check_output(value, checks)[0]["passed"])

    def test_type_specific_schema_keywords_fail_closed(self):
        for schema in ({"type": "string", "required": ["duration"]},
                       {"type": "object", "minItems": 2},
                       {"type": "array", "items": {"type": "string"}, "properties": {}},
                       {"type": "boolean", "items": {"type": "number"}}):
            with self.subTest(schema=schema), self.assertRaises(ValueError):
                module.schema_check(None, schema)

    def test_different_nested_frozen_inputs_and_checks(self):
        # Three different inputs and expected values exercise the full replay pipeline.
        for duration, source_ids in ((2.5, ["clip-z"]), (31, ["clip-b", "clip-a"]), (0.25, ["独立素材"])):
            with self.subTest(duration=duration):
                fixed = self.bundle["frozen"]
                fixed.update(targetDuration=duration,
                             input=self.ref({"sources": source_ids, "duration": duration}),
                             prompt=self.ref({"task": "select sources", "duration": duration}),
                             nodeSchema=self.ref({"type": "object", "properties": {
                                 "shots": {"type": "array", "minItems": 1, "items": {"type": "string"}},
                                 "meta/~duration": {"type": "number", "minimum": 0}},
                                 "required": ["shots", "meta/~duration"], "additionalProperties": False}),
                             checks=self.ref([{"id": "sources", "pointer": "/shots", "equals": source_ids},
                                              {"id": "duration", "pointer": "/meta~1~0duration", "equals": duration}]))
                context = {key + "Hash": fixed[key]["sha256"] for key in module.FIXED}
                context.update({key: fixed[key] for key in ("node", "promptVersion", "schemaVersion", "evaluatorVersion", "targetDuration")})
                for arm in self.bundle["arms"]:
                    arm["attempts"][0].update(context=copy.deepcopy(context), output=self.ref({
                        "shots": source_ids, "meta/~duration": duration}))
                self.assertTrue(self.audit()["modelOnlyComparisonAllowed"])
                self.first()["output"] = self.ref({"shots": list(reversed(source_ids)) + ["wrong"],
                                                   "meta/~duration": duration + 1})
                row = self.audit()["arms"][0]["attempts"][0]
                self.assertEqual(row["capabilityState"], "STRUCTURED_OK")
                self.assertEqual(row["checkPassFraction"], 0)

    def test_same_resolved_model_blocks_model_comparison(self):
        for arm in self.bundle["arms"]:
            attempt = arm["attempts"][0]
            attempt["resolvedModel"] = "test_alias"
            attempt["routeEvidence"] = self.ref({"requestedModel": attempt["requestedModel"],
                "resolvedModel": "test_alias", "reason": "shared alias target", "recordedAt": "test-clock",
                "catalogHash": arm["catalog"]["sha256"]})
        self.assertFalse(self.audit()["modelOnlyComparisonAllowed"])

    def test_cancelled_200_cannot_qualify(self):
        self.first()["status"] = "cancelled"
        report = self.audit()
        self.assertEqual(report["counts"]["cancelled"], 1)
        self.assertEqual(report["arms"][0]["attempts"][0]["capabilityState"], "STRUCTURED_OK")
        self.assertFalse(report["modelOnlyComparisonAllowed"])

    def test_cli_and_no_overwrite(self):
        input_path = self.root / "test-bundle.json"
        output = self.root / "local-report.json"
        input_path.write_text(json.dumps(self.bundle), encoding="utf-8")
        command = [sys.executable, "-I", str(PACKAGE / "scripts/compare_routes.py"),
                   "--input", str(input_path), "--output", str(output)]
        run = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIsNone(json.loads(output.read_text(encoding="utf-8"))["run_id"])
        repeated = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(repeated.returncode, 2)
        self.assertIn("output already exists", repeated.stderr)


if __name__ == "__main__":
    unittest.main()
