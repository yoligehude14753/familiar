"""Adapter and capability-boundary tests for inspiration a-124.

Temporary inline inputs exercise program behavior only. They are not fixtures,
real order data, expected business results, or permission evidence.
"""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from pam.feeds.inspiration_catalog import STATE_BLOCKED
import pytest

# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "catalog" / "inspiration" / "a-124"
SCRIPT = PACKAGE / "scripts" / "prepare_order.py"


def snapshot(*, available=True, address_ref="address-1", age_minutes=5, budget=5000,
             arrival="2026-11-04T12:20:00+08:00", coupon_eligible=True):
    observed = datetime.fromisoformat("2026-11-04T12:00:00+08:00") - timedelta(minutes=age_minutes)
    return {
        "schema": "food-order-snapshot/v1",
        "user_authorized_private_use": True,
        "request": {
            "address_ref": "address-1",
            "currency": "CNY",
            "budget_minor": budget,
            "latest_arrival": "2026-11-04T12:30:00+08:00",
            "max_quote_age_minutes": 30,
            "items": [{"product_id": "p1", "variant": "v1", "quantity": 2}],
        },
        "candidates": [{
            "candidate_id": "candidate-1",
            "shop_name": "User supplied shop name",
            "currency": "CNY",
            "source_ref": "user-supplied://snapshot/1",
            "observed_at": observed.isoformat(),
            "address_ref": address_ref,
            "estimated_arrival": arrival,
            "items": [{"product_id": "p1", "variant": "v1", "name": "Supplied item",
                       "unit_price_minor": 1000, "available": available}],
            "fees": {"delivery_fee_minor": 300, "other_fee_minor": 100},
            "coupon": {"label": "Supplied coupon", "discount_minor": 200,
                       "eligible": coupon_eligible},
        }],
    }


class FoodOrderAdapterTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-I", str(SCRIPT), *map(str, args)],
                              capture_output=True, text=True, check=False)

    def run_snapshot(self, data):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_path, output_path = root / "input.json", root / "draft.json"
            input_path.write_text(json.dumps(data), encoding="utf-8")
            before = hashlib.sha256(input_path.read_bytes()).hexdigest()
            result = self.run_cli("prepare", "--input", input_path, "--out", output_path,
                                  "--run-id", "boundary-test", "--as-of", "2026-11-04T12:00:00+08:00")
            report = json.loads(output_path.read_text()) if output_path.exists() else None
            self.assertEqual(hashlib.sha256(input_path.read_bytes()).hexdigest(), before)
            return result, report

    def test_explicit_snapshot_calculates_total_and_stops_before_payment(self):
        result, report = self.run_snapshot(snapshot())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["status"], "awaiting_user_confirmation")
        self.assertEqual(report["recommendation"]["subtotal_minor"], 2000)
        self.assertEqual(report["recommendation"]["total_minor"], 2200)
        self.assertEqual(report["recommendation"]["items"][0]["quantity"], 2)
        self.assertEqual(report["payment_status"], "not_started")
        self.assertFalse(report["external_write_performed"])
        self.assertFalse(report["familiar_verified"])
        self.assertEqual(report["publish_state"], STATE_BLOCKED)

    def test_unavailable_exact_variant_is_not_substituted(self):
        result, report = self.run_snapshot(snapshot(available=False))
        self.assertEqual(result.returncode, 0, result.stderr)
        candidate = report["candidates"][0]
        self.assertIsNone(report["recommendation"])
        self.assertIn("unavailable:p1:v1", candidate["exclusion_reasons"])
        self.assertEqual(candidate["items"], [])

    def test_address_deadline_budget_and_staleness_exclude_candidates(self):
        cases = [
            (snapshot(address_ref="other"), "address_ref_mismatch"),
            (snapshot(arrival="2026-11-04T12:40:00+08:00"), "arrival_after_deadline"),
            (snapshot(budget=1000), "over_budget"),
            (snapshot(age_minutes=31), "stale_snapshot"),
        ]
        for data, reason in cases:
            with self.subTest(reason=reason):
                result, report = self.run_snapshot(data)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(report["candidates"][0]["eligible"])
                self.assertIn(reason, report["candidates"][0]["exclusion_reasons"])

    def test_unconfirmed_coupon_is_not_counted_as_discount(self):
        result, report = self.run_snapshot(snapshot(coupon_eligible=False))
        self.assertEqual(result.returncode, 0, result.stderr)
        candidate = report["candidates"][0]
        self.assertEqual(candidate["coupon"]["discount_minor"], 0)
        self.assertEqual(candidate["total_minor"], 2400)
        self.assertTrue(candidate["eligible"])
        self.assertIn("coupon_eligibility_unconfirmed", candidate["warnings"])

    def test_quote_over_freshness_limit_by_seconds_is_stale(self):
        data = snapshot()
        data["candidates"][0]["observed_at"] = "2026-11-04T11:29:30+08:00"
        result, report = self.run_snapshot(data)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("stale_snapshot", report["candidates"][0]["exclusion_reasons"])

    def test_quote_over_freshness_limit_by_fractional_second_is_stale(self):
        data = snapshot()
        data["candidates"][0]["observed_at"] = "2026-11-04T11:29:59.500000+08:00"
        result, report = self.run_snapshot(data)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("stale_snapshot", report["candidates"][0]["exclusion_reasons"])

    def test_private_processing_must_be_explicit_and_input_is_not_overwritten(self):
        data = snapshot()
        data["user_authorized_private_use"] = False
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            original = json.dumps(data).encode()
            path.write_bytes(original)
            result = self.run_cli("prepare", "--input", path, "--out", path,
                                  "--run-id", "boundary-test", "--as-of", "2026-11-04T12:00:00+08:00")
            self.assertEqual(result.returncode, 2)
            self.assertEqual(path.read_bytes(), original)
        result, report = self.run_snapshot(data)
        self.assertEqual(result.returncode, 2)
        self.assertIsNone(report)

    def test_invalid_money_and_timezone_are_rejected(self):
        bad_money = snapshot()
        bad_money["candidates"][0]["items"][0]["unit_price_minor"] = -1
        result, report = self.run_snapshot(bad_money)
        self.assertEqual(result.returncode, 2)
        self.assertIsNone(report)
        bad_time = snapshot()
        bad_time["candidates"][0]["observed_at"] = "2026-11-04T11:55:00"
        result, report = self.run_snapshot(bad_time)
        self.assertEqual(result.returncode, 2)
        self.assertIsNone(report)

    def test_material_audit_reports_missing_permission_without_reading_files(self):
        manifest = {
            "assets": [{"id": "unknown-source", "path": "/definitely/missing/a124-input.json",
                        "permission": "unknown", "included": False}]
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest_path, output_path = root / "manifest.json", root / "audit.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            result = self.run_cli("audit-materials", "--manifest", manifest_path, "--out", output_path,
                                  "--run-id", "boundary-audit")
            report = json.loads(output_path.read_text())
        self.assertEqual(result.returncode, 3)
        self.assertEqual(report["status"], "blocked")
        self.assertFalse(report["assets"][0]["exists"])
        self.assertFalse(report["content_read"])
        self.assertEqual(report["files_copied"], 0)


if __name__ == "__main__":
    unittest.main()
