"""Method-boundary tests for the Taobao snapshot adapter.

No fixture data here represents a product, listing, expected shopping result,
or Taobao/Familiar execution evidence.
"""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pam.feeds.inspiration_catalog import STATE_BLOCKED
import pytest

# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "catalog" / "inspiration" / "a-054"
SCRIPT = PACKAGE / "scripts" / "taobao_order.py"
ASSETS = PACKAGE / "assets" / "manifest.json"


class TaobaoAdapterBoundaryTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-I", str(SCRIPT), *map(str, args)],
                              capture_output=True, text=True, check=False)

    def test_unconsented_payload_is_rejected_without_output_or_overwrite(self):
        data = {"schema": "taobao-shopping-snapshot/v1",
                "user_authorized_private_processing": False}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_path, output_path = root / "input.json", root / "output.json"
            original = json.dumps(data).encode()
            input_path.write_bytes(original)
            result = self.run_cli("prepare", "--input", input_path, "--out", output_path,
                                  "--run-id", "boundary-unauthorized",
                                  "--as-of", "2026-11-04T12:00:00+08:00")
            self.assertEqual(result.returncode, 2)
            self.assertFalse(output_path.exists())
            self.assertEqual(hashlib.sha256(input_path.read_bytes()).digest(),
                             hashlib.sha256(original).digest())

    def test_output_cannot_overwrite_input(self):
        with tempfile.TemporaryDirectory() as directory:
            input_path = Path(directory) / "input.json"
            original = b'{"schema":"not-a-valid-snapshot"}'
            input_path.write_bytes(original)
            result = self.run_cli("prepare", "--input", input_path, "--out", input_path,
                                  "--run-id", "boundary-overwrite",
                                  "--as-of", "2026-11-04T12:00:00+08:00")
            self.assertEqual(result.returncode, 2)
            self.assertEqual(input_path.read_bytes(), original)

    def test_timezone_free_timestamp_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_path, output_path = root / "input.json", root / "output.json"
            input_path.write_text("{}", encoding="utf-8")
            result = self.run_cli("prepare", "--input", input_path, "--out", output_path,
                                  "--run-id", "boundary-timezone",
                                  "--as-of", "2026-11-04T12:00:00")
            self.assertEqual(result.returncode, 2)
            self.assertFalse(output_path.exists())

    def test_material_audit_does_not_read_or_copy_unapproved_source(self):
        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "audit.json"
            result = self.run_cli("audit-materials", "--manifest", ASSETS,
                                  "--out", output_path, "--run-id", "boundary-material-audit")
            audit = json.loads(output_path.read_text(encoding="utf-8"))
        self.assertEqual(result.returncode, 3)
        self.assertEqual(audit["status"], "blocked")
        self.assertFalse(audit["content_read"])
        self.assertEqual(audit["files_copied"], 0)
        self.assertTrue(all(asset["status"] == "blocked" for asset in audit["assets"]))
        self.assertFalse(audit["familiar_verified"])
        self.assertEqual(audit["publish_state"], STATE_BLOCKED)

    def test_snapshot_matching_arithmetic_and_exclusions(self):
        # Artificial boundary data exercises calculations, not a real shopping fixture.
        data = {
            "schema": "taobao-shopping-snapshot/v1",
            "user_authorized_private_processing": True,
            "request": {"currency": "CNY", "destination_ref": "test-location",
                        "budget_minor": 6000, "max_quote_age_minutes": 30,
                        "items": [{"product_id": "test-product", "sku_id": "test-sku", "quantity": 2}]},
            "listings": [],
        }
        for listing_id in ("eligible", "wrong-sku", "stale", "over-budget", "unavailable"):
            item = {"product_id": "test-product", "sku_id": "test-sku", "quantity": 2,
                    "title": "boundary data", "available": True, "unit_price_minor": 2500}
            listing = {"listing_id": listing_id, "seller": "test-seller", "source_ref": "boundary-only",
                       "currency": "CNY", "destination_ref": "test-location",
                       "observed_at": "2026-11-04T11:30:00+08:00", "items": [item],
                       "fees": {"shipping_minor": 500, "other_minor": 100},
                       "coupon": {"description": "boundary discount", "eligible": True, "discount_minor": 300}}
            if listing_id == "wrong-sku":
                item["sku_id"] = "other-sku"
            elif listing_id == "stale":
                listing["observed_at"] = "2026-11-04T11:29:59.999999+08:00"
            elif listing_id == "over-budget":
                item["unit_price_minor"] = 4000
            elif listing_id == "unavailable":
                item["available"] = False
            data["listings"].append(listing)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_path, output_path = root / "input.json", root / "output.json"
            original = json.dumps(data).encode()
            input_path.write_bytes(original)
            result = self.run_cli("prepare", "--input", input_path, "--out", output_path,
                                  "--run-id", "boundary-calculation",
                                  "--as-of", "2026-11-04T12:00:00+08:00")
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(output_path.read_text())
            self.assertEqual(input_path.read_bytes(), original)
        self.assertEqual(report["recommendation"]["listing_id"], "eligible")
        self.assertEqual(report["recommendation"]["total_minor"], 5300)
        candidates = {item["listing_id"]: item for item in report["candidates"]}
        for listing_id, reason in (("wrong-sku", "missing_requested_sku:test-product:test-sku"),
                                   ("stale", "stale_snapshot"), ("over-budget", "over_budget"),
                                   ("unavailable", "unavailable:test-product:test-sku")):
            self.assertFalse(candidates[listing_id]["eligible"])
            self.assertIn(reason, candidates[listing_id]["exclusion_reasons"])
        self.assertFalse(report["external_write_performed"])
        self.assertFalse(report["familiar_verified"])

    def test_contract_has_no_checkout_or_payment_command(self):
        script = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('"checkout_state": "not_opened"', script)
        self.assertIn('"payment_status": "not_started"', script)
        self.assertIn('"external_write_performed": False', script)
        self.assertNotIn("requests.", script)
        self.assertNotIn("urllib.request", script)


if __name__ == "__main__":
    unittest.main()
