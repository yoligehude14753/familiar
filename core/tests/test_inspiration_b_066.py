"""Boundary tests only. Temporary request values are not rental fixtures or service evidence."""
import importlib.util
from datetime import datetime, timezone
from pathlib import Path
import unittest
import pytest

# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)


PACKAGE = Path(__file__).resolve().parents[1] / "catalog" / "inspiration" / "b-066"
SCRIPT = PACKAGE / "scripts" / "rental.py"
SPEC = importlib.util.spec_from_file_location("b066_rental_adapter", SCRIPT)
ADAPTER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ADAPTER)


class RentalAdapterBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 4, 0, 0, tzinfo=timezone.utc)
        self.request = {
            "timezone": "Asia/Shanghai",
            "pickupRentalInfo": {
                "latitude": "31.2", "longitude": "121.4", "cityCode": "021",
                "dateStr": "2026年11月10日 09:00"
            },
            "dropoffRentalInfo": {
                "latitude": "31.2", "longitude": "121.4", "cityCode": "021",
                "dateStr": "2026年11月11日 09:00"
            },
        }

    def test_request_adapter_emits_first_call_only(self):
        report = ADAPTER.adapt(self.request, self.now)
        self.assertEqual(report["network_calls"], 0)
        self.assertEqual(report["status"], "request_ready")
        self.assertEqual(report["search_call"]["name"], "search_carList_page_v3")
        self.assertEqual(report["search_call"]["arguments"]["groupCode"], 0)
        self.assertNotIn("vehicles", report)
        self.assertFalse(report["familiar_verified"])

    def test_invalid_or_ambiguous_time_location_is_rejected(self):
        bad_time = {**self.request, "pickupRentalInfo": {**self.request["pickupRentalInfo"], "dateStr": "2026-11-10T09:00:00"}}
        with self.assertRaisesRegex(ValueError, "dateStr"):
            ADAPTER.validate_request(bad_time, self.now)
        bad_city = {**self.request, "pickupRentalInfo": {**self.request["pickupRentalInfo"], "cityCode": "310101"}}
        with self.assertRaisesRegex(ValueError, "cityCode"):
            ADAPTER.validate_request(bad_city, self.now)
        reversed_time = {**self.request, "dropoffRentalInfo": {**self.request["dropoffRentalInfo"], "dateStr": "2026年11月09日 09:00"}}
        with self.assertRaisesRegex(ValueError, "after pickup"):
            ADAPTER.validate_request(reversed_time, self.now)

    def test_qr_or_quote_cannot_be_adapted_without_search_response(self):
        with self.assertRaisesRegex(ValueError, "search capture required"):
            ADAPTER.adapt(self.request, self.now, quotes={"content": []}, vehicle_id="unknown")

    def test_capture_envelope_binds_response_to_exact_invocation(self):
        with self.assertRaisesRegex(ValueError, "does not match this"):
            ADAPTER.captured_result(
                {"tool_name": "search_carList_page_v3", "arguments": {"cityCode": "999"}, "result": {}},
                "search_carList_page_v3", {"cityCode": "021"},
            )

    def test_unrecognized_capture_shape_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "isError=false"):
            ADAPTER.captured_rows({"content": []})
        with self.assertRaisesRegex(ValueError, r"content\[0\]\.data"):
            ADAPTER.captured_rows({"isError": False, "content": [{"text": "no authoritative rows"}]})

    def test_authorization_hash_must_match_each_consumed_file(self):
        with self.assertRaisesRegex(ValueError, "hash mismatch or absent"):
            ADAPTER.authorize({
                "local_processing_approved": True,
                "permission_basis": "test boundary only",
                "sha256": {"request": "not-the-file-hash"},
            }, {"request": SCRIPT})

    def test_budget_without_price_unit_evidence_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "price unit evidence"):
            ADAPTER.adapt({**self.request, "budget_yuan": "500"}, self.now)

    def test_quote_vehicle_identity_must_match_search_selection(self):
        with self.assertRaisesRegex(ValueError, "does not match selected"):
            ADAPTER.quote_report(
                {"isError": False, "content": [{"data": [{"vehicleInfo": {"vehicleDisplayGroupId": "other"}}]}]},
                self.request, "selected", None,
            )

    def test_arbitrary_qr_domain_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "service URL mismatch"):
            ADAPTER.validate_qr(
                {"isError": False, "content": [{"text": "下单链接: https://example.invalid/qrcode?text=irrelevant"}]},
                self.request, "selected",
            )

    def test_empty_supplier_capture_stays_empty_and_unranked(self):
        response = {"isError": False, "content": [{"requestId": "", "data": []}]}
        report = ADAPTER.quote_report(response, self.request, "selected-from-search", None)
        self.assertEqual(report["status"], "no_suppliers")
        self.assertEqual(report["offers"], [])
        self.assertIsNone(report["full_cost_winner"])
        self.assertEqual(report["ranking"], "unranked_unit_unknown")


if __name__ == "__main__":
    unittest.main()
