"""Method-boundary tests only. Temporary invented inputs are never real/demo price fixtures."""
import copy
import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from inspiration_state import assert_state_consistent
import pytest

# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)

PACKAGE = Path(__file__).resolve().parents[1] / "catalog" / "inspiration" / "scope-smzdm"
SCRIPT = PACKAGE / "scripts" / "compare.py"
spec = importlib.util.spec_from_file_location("scope_smzdm_adapter", SCRIPT)
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)
AS_OF = "2026-11-04T12:00:00+08:00"


def boundary_input():
    """Clearly artificial incomplete evidence, intentionally never a deliverable fixture."""
    identity = {"brand": "boundary-test", "model": "boundary-model", "specification": "variant-A", "sku": "boundary-variant-A"}
    result = {"schema_version": 1, "product": identity, "offers": []}
    for kind, platform, url in (("historical", "smzdm", "https://www.smzdm.com/p/184926490/"),
                                ("current", "jd", "https://item.jd.com/100146079413.html")):
        result["offers"].append({"id": kind, "kind": kind, "identity": identity.copy(),
                                 "identity_verified": False, "eligibility_verified": False,
                                 "source": {"platform": platform, "url": url, "verified": False,
                                            "observed_at": AS_OF, "published_at": "2026-10-01T00:00:00+08:00",
                                            "authorization": {"permission": "unknown", "reference": None}},
                                 "price": {"amount": None, "currency": "CNY", "basis": "listed"},
                                 "seller": None, "conditions": [],
                                 "context": {"region": None, "membership": None, "shipping": None}})
    return result


class EvidenceBoundaryTests(unittest.TestCase):
    def report(self, data):
        with tempfile.TemporaryDirectory() as directory:
            return adapter.compare(data, Path(directory), adapter.timestamp(AS_OF, "test"), 24)

    def reason(self, report, expected):
        self.assertIn(expected, report["offers"][0]["reasons"])
        self.assertEqual(report["comparisons"][0]["difference_current_minus_historical"], "N/A")
        self.assertEqual(report["minimum_reviewed_sample"], "N/A")

    def run_cli(self, source, *args, mode="compare"):
        command = [sys.executable, "-I", str(SCRIPT), mode, "--input", str(source), "--run-id", "unit-boundary"]
        if mode == "compare":
            command += ["--as-of", AS_OF]
        return subprocess.run([*command, *map(str, args)], capture_output=True, text=True, check=False)

    def test_unknown_qualification_and_authorization_never_yield_price(self):
        result = self.report(boundary_input())
        self.assertEqual(result["status"], "blocked")
        for reason in ("source_authorization_missing", "identity_not_reviewed", "source_not_reviewed", "eligibility_not_verified", "price_missing"):
            self.reason(result, reason)
        self.assertEqual(result["offers"][0]["price"], "N/A")

    def test_all_identity_dimensions_must_match_target(self):
        for field in ("brand", "model", "specification", "sku"):
            with self.subTest(field=field):
                data = boundary_input()
                data["offers"][0]["identity"][field] = "different"
                self.reason(self.report(data), f"identity_{field}_mismatch")

    def test_missing_or_na_identity_is_unknown(self):
        for value in (None, "", "N/A"):
            data = boundary_input()
            data["offers"][0]["identity"]["sku"] = value
            self.reason(self.report(data), "identity_sku_missing")

    def test_stale_and_future_observations_are_blocked(self):
        data = boundary_input()
        data["offers"][1]["source"]["observed_at"] = "2026-11-01T12:00:00+08:00"
        self.assertIn("current_price_stale", self.report(data)["offers"][1]["reasons"])
        data["offers"][0]["source"]["observed_at"] = "2026-11-05T00:00:00+08:00"
        self.reason(self.report(data), "future_observation")

    def test_historical_post_time_required_and_chronological(self):
        data = boundary_input()
        del data["offers"][0]["source"]["published_at"]
        self.reason(self.report(data), "historical_post_time_missing")
        data["offers"][0]["source"]["published_at"] = "2026-11-05T00:00:00+08:00"
        self.reason(self.report(data), "historical_post_after_observation")

    def test_historical_post_must_precede_current_capture(self):
        data = boundary_input()
        data["offers"][0]["source"]["published_at"] = "2026-11-04T11:00:00+08:00"
        data["offers"][1]["source"]["observed_at"] = "2026-11-04T10:00:00+08:00"
        result = self.report(data)
        self.assertIn("historical_post_after_current_capture", result["comparisons"][0]["reasons"])
        self.assertEqual(result["comparisons"][0]["difference_current_minus_historical"], "N/A")

    def test_region_membership_and_shipping_mismatches_never_collapse(self):
        for field in ("region", "membership", "shipping"):
            data = boundary_input()
            data["offers"][0]["context"][field] = "review-required"
            result = self.report(data)
            self.assertIn("offer_context_mismatch", result["comparisons"][0]["reasons"])

    def test_cashback_deposit_and_coupon_are_not_automatically_subtracted(self):
        for basis in ("cashback", "deposit", "coupon", "presale", None):
            data = boundary_input()
            data["offers"][0]["price"]["basis"] = basis
            self.reason(self.report(data), "unsupported_price_basis")
        data = boundary_input()
        data["offers"][0]["conditions"] = ["unverified cashback claim"]
        self.assertIn("price_conditions_or_basis_mismatch", self.report(data)["comparisons"][0]["reasons"])

    def test_search_and_method_urls_are_not_direct_evidence(self):
        for url in ("https://search.smzdm.com/", "https://www.smzdm.com/p/184926490/?token=private",
                    "https://github.com/terencefan/inority-comparison", "https://www.smzdm.com.evil.invalid/p/184926490/",
                    "https://person:secret@www.smzdm.com/p/184926490/", "https://www.smzdm.com:bad/p/184926490/"):
            self.assertFalse(adapter.direct_url("smzdm", url))

    def test_currency_mismatch_is_not_converted(self):
        data = boundary_input()
        data["offers"][0]["price"]["currency"] = "USD"
        self.reason(self.report(data), "only_CNY_supported")

    def test_invalid_money_is_not_accepted(self):
        for value in (-1, True, "NaN", "Infinity", "10.001", [], "not-price"):
            with self.subTest(value=value), self.assertRaises(adapter.InputError):
                adapter.money(value, "test")
        self.assertIsNone(adapter.money(None, "test"))

    def test_no_timezone_is_not_inferred(self):
        for value in ("2026-11-04", "2026-11-04T12:00:00", False, "bad"):
            with self.assertRaises(adapter.InputError):
                adapter.timestamp(value, "test")

    def test_duplicate_ids_and_wrong_schema_fail(self):
        data = boundary_input()
        data["offers"][1]["id"] = "historical"
        with self.assertRaises(adapter.InputError):
            self.report(data)
        data = boundary_input()
        data["schema_version"] = True
        with self.assertRaises(adapter.InputError):
            self.report(data)

    def test_authorization_gate_prevents_opening_missing_source(self):
        reasons = []
        self.assertIsNone(adapter.source_text({"file": "missing-private.txt", "authorization": {"permission": "unknown"}}, Path("/nonexistent"), reasons))
        self.assertEqual(reasons, ["source_authorization_missing"])

    def test_hash_quote_and_path_boundaries(self):
        # This marker is only a file-integrity test, with no product or price content.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            evidence = root / "marker.txt"
            evidence.write_text("method-boundary-marker", encoding="utf-8")
            source = {"file": "marker.txt", "sha256": "wrong", "quote": "method-boundary-marker",
                      "authorization": {"permission": "private-authorized", "reference": "unit-test marker only"}}
            reasons = []
            adapter.source_text(source, root, reasons)
            self.assertEqual(reasons, ["source_hash_mismatch"])
            source["sha256"] = hashlib.sha256(evidence.read_bytes()).hexdigest()
            source["quote"] = "absent"
            reasons = []
            adapter.source_text(source, root, reasons)
            self.assertEqual(reasons, ["source_quote_not_found"])
            for path in ("../marker.txt", str(evidence)):
                with self.assertRaises(adapter.InputError):
                    adapter.source_text({**source, "file": path}, root, [])
            link = root / "link.txt"
            link.symlink_to(evidence)
            with self.assertRaises(adapter.InputError):
                adapter.source_text({**source, "file": "link.txt"}, root, [])

    def test_cli_does_not_overwrite_input_or_referenced_source_even_hash_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "input.json"
            data = boundary_input()
            marker = root / "marker.txt"
            marker.write_text("method-boundary-marker", encoding="utf-8")
            data["offers"][0]["source"]["file"] = "marker.txt"
            source.write_text(json.dumps(data), encoding="utf-8")
            before = source.read_bytes()
            for output in (source, marker):
                result = self.run_cli(source, "--out", output)
                self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(marker.read_text(), "method-boundary-marker")

    def test_cli_malformed_json_and_bad_types_produce_no_new_report(self):
        for data in ("{", "NaN", json.dumps({"schema_version": 1, "product": [], "offers": []})):
            with tempfile.TemporaryDirectory() as directory:
                source, output = Path(directory) / "bad.json", Path(directory) / "output.json"
                source.write_text(data, encoding="utf-8")
                result = self.run_cli(source, "--out", output)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse(output.exists())
                self.assertEqual(result.stdout, "")

    def test_cli_report_omits_private_host_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "input.json", root / "report.json"
            source.write_text(json.dumps(boundary_input()), encoding="utf-8")
            result = self.run_cli(source, "--out", output)
            self.assertEqual(result.returncode, 0, result.stderr)
            serialized = output.read_text()
            self.assertNotIn(str(root), serialized)
            report = json.loads(serialized)
            self.assertIn("INPUT_JSON", report["command"])
            self.assertIn("REPORT_JSON", report["command"])
            self.assertIn("Template", report["command_path_policy"])
            self.assertEqual(report["input"]["sha256"], hashlib.sha256(source.read_bytes()).hexdigest())
            self.assertEqual(report["status"], "blocked")

    def test_empty_evidence_has_no_sample_minimum(self):
        result = self.report({"schema_version": 1, "product": {}, "offers": []})
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["minimum_reviewed_sample"], "N/A")

    def test_research_extracts_only_assigned_id_and_never_price(self):
        data = {"skills": [{"id": "other", "private": "not emitted"}, {"id": "scope-smzdm", "specific_material_files": [{}, {}]}]}
        result = adapter.audit(data)
        self.assertEqual(result["verified_price_records"], 0)
        self.assertEqual(result["price"], "N/A")
        self.assertEqual(result["identified_records"], 2)
        self.assertNotIn("private", json.dumps(result))
        with self.assertRaises(adapter.InputError):
            adapter.audit({"skills": [{"id": "other"}]})

    def test_catalog_evidence_matches_its_state(self):
        catalog = assert_state_consistent(PACKAGE)
        self.assertEqual(catalog["entry"]["name"], "值得买比价助手")
        if (PACKAGE / "runs" / "run.json").is_file():
            # Shipped run outputs, whatever the state, must still pass the package's own independent acceptance.
            result = subprocess.run([sys.executable, "-B", "-I", str(PACKAGE / "scripts/accept.py"),
                                     "--brief", str(PACKAGE / "fixtures/compare-brief.md"), "--outputs", str(PACKAGE / "runs")],
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stdout[-800:])
        else:
            self.assertIsNone(catalog["media"])


if __name__ == "__main__":
    unittest.main()
