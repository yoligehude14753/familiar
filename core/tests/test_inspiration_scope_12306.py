"""Boundary tests use artificial payloads; the published package also re-runs its own acceptance on the shipped run."""

import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from inspiration_state import assert_state_consistent
import pytest

# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)


PACKAGE = Path(__file__).resolve().parents[1] / "catalog" / "inspiration" / "scope-12306"
SCRIPT = PACKAGE / "scripts" / "ticket.py"
spec = importlib.util.spec_from_file_location("scope_12306_adapter", SCRIPT)
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)
NOW = datetime(2030, 1, 2, 3, 4, tzinfo=timezone.utc)


def request_data():
    return {
        "schema_version": 1,
        "passengers": ["traveler-1"],
        "travel_date": "2030-01-03",
        "origin": "test-origin",
        "destination": "test-destination",
        "seat_preferences": ["test-seat"],
        "deadline": "2030-01-02T04:00:00+00:00",
    }


def boundary_results(request_hash=None):
    observed = "2030-01-02T03:03:00+00:00"
    source = {
        "url": "https://www.12306.cn/test-only",
        "observed_at": observed,
        "verified": False,
        "authorization": {"permission": "unknown", "reference": None},
    }
    return {
        "schema_version": 1,
        "request_sha256": request_hash or hashlib.sha256(b"artificial request").hexdigest(),
        "queried_at": observed,
        "source": source,
        "trains": [{
            "id": "boundary-only-candidate",
            "train_no": "TEST-ONLY",
            "origin": "test-origin",
            "destination": "test-destination",
            "travel_date": "2030-01-03",
            "departure_at": "2030-01-03T08:00:00+00:00",
            "arrival_at": "2030-01-03T09:00:00+00:00",
            "availability": "available",
            "queried_at": observed,
            "source": source.copy(),
            "seats": [{"type": "test-seat", "remaining": 1,
                       "fare": {"amount": "1.00", "currency": "CNY"}}],
        }],
    }


class TicketBoundaryTests(unittest.TestCase):
    def test_request_emits_only_passenger_count_not_identity(self):
        normalized = adapter.validate_request(request_data())
        self.assertEqual(normalized["passenger_count"], 1)
        self.assertNotIn("passengers", normalized)
        for bad_alias in ("Alice", "123456789012345678", "traveler-0"):
            data = request_data()
            data["passengers"] = [bad_alias]
            with self.assertRaises(adapter.InputError):
                adapter.validate_request(data)
        data = request_data()
        data["passenger_name"] = "not-accepted"
        with self.assertRaises(adapter.InputError):
            adapter.validate_request(data)

    def test_request_requires_explicit_route_date_and_seat_preferences(self):
        for field, value in (("origin", ""), ("destination", "test-origin"),
                             ("travel_date", "2030-02-30"), ("seat_preferences", []),
                             ("deadline", "2030-01-02T04:00:00"),
                             ("deadline", "2020-01-02T04:00:00+00:00")):
            with self.subTest(field=field):
                data = request_data()
                data[field] = value
                with self.assertRaises(adapter.InputError):
                    adapter.validate_request(data)

    def test_unreviewed_or_unauthorized_candidate_never_becomes_eligible(self):
        req = request_data()
        normalized = adapter.validate_request(req)
        req_hash = hashlib.sha256(json.dumps(req).encode()).hexdigest()
        result = adapter.review_results(boundary_results(req_hash), normalized, req_hash, NOW, 5)
        self.assertEqual(result["status"], "blocked")
        candidate = result["candidates"][0]
        self.assertEqual(candidate["status"], "blocked")
        self.assertIn("source_not_reviewed", candidate["reasons"])
        self.assertIn("source_authorization_missing", candidate["reasons"])

    def test_route_date_and_preferred_seat_mismatches_are_blocked(self):
        req = request_data()
        normalized = adapter.validate_request(req)
        req_hash = hashlib.sha256(json.dumps(req).encode()).hexdigest()
        for field, value, reason in (("origin", "other-origin", "route_mismatch"),
                                     ("travel_date", "2030-01-04", "travel_date_mismatch")):
            data = boundary_results(req_hash)
            data["trains"][0][field] = value
            reviewed = adapter.review_results(data, normalized, req_hash, NOW, 5)
            self.assertIn(reason, reviewed["candidates"][0]["reasons"])
        req["seat_preferences"] = ["other-seat"]
        normalized = adapter.validate_request(req)
        req_hash = hashlib.sha256(json.dumps(req).encode()).hexdigest()
        reviewed = adapter.review_results(boundary_results(req_hash), normalized, req_hash, NOW, 5)
        self.assertIn("preferred_seat_missing", reviewed["candidates"][0]["reasons"])

    def test_departure_timestamp_must_match_travel_date(self):
        req = request_data()
        normalized = adapter.validate_request(req)
        req_hash = hashlib.sha256(json.dumps(req).encode()).hexdigest()
        data = boundary_results(req_hash)
        data["trains"][0]["departure_at"] = "2030-01-04T08:00:00+00:00"
        data["trains"][0]["arrival_at"] = "2030-01-04T10:00:00+00:00"
        reviewed = adapter.review_results(data, normalized, req_hash, NOW, 5)
        candidate = reviewed["candidates"][0]
        self.assertEqual(candidate["status"], "blocked")
        self.assertIn("departure_date_mismatch", candidate["reasons"])

    def test_passenger_count_and_departure_time_limit_eligibility(self):
        for passengers, travel_date, departure, arrival, expected_reason in (
            (["traveler-1"], "2030-01-03", "2030-01-03T08:00:00+00:00",
             "2030-01-03T09:00:00+00:00", None),
            (["traveler-1", "traveler-2"], "2030-01-03", "2030-01-03T08:00:00+00:00",
             "2030-01-03T09:00:00+00:00", "insufficient_seats_for_passengers"),
            (["traveler-1"], "2030-01-02", "2030-01-02T01:00:00+00:00",
             "2030-01-02T02:00:00+00:00", "train_already_departed"),
        ):
            with self.subTest(reason=expected_reason):
                req = request_data()
                req.update(passengers=passengers, travel_date=travel_date)
                normalized = adapter.validate_request(req)
                request_hash = hashlib.sha256(json.dumps(req).encode()).hexdigest()
                data = boundary_results(request_hash)
                data["source"]["verified"] = True
                data["source"]["authorization"] = {"permission": "private-authorized", "reference": "boundary-only"}
                data["trains"][0].update(travel_date=travel_date, departure_at=departure,
                                          arrival_at=arrival, source=data["source"].copy())
                reviewed = adapter.review_results(data, normalized, request_hash, NOW, 5)
                candidate = reviewed["candidates"][0]
                if expected_reason:
                    self.assertEqual(candidate["status"], "blocked")
                    self.assertIn(expected_reason, candidate["reasons"])
                else:
                    self.assertEqual(candidate["status"], "eligible_for_confirmation")
                    self.assertEqual(candidate["reasons"], [])

    def test_waitlist_sold_out_unknown_and_stale_are_not_bookable(self):
        req = request_data()
        normalized = adapter.validate_request(req)
        req_hash = hashlib.sha256(json.dumps(req).encode()).hexdigest()
        for status, reason in (("waitlist", "waitlist_not_confirmed_ticket"),
                               ("sold_out", "sold_out"), ("unknown", "availability_unknown")):
            data = boundary_results(req_hash)
            data["trains"][0]["availability"] = status
            reviewed = adapter.review_results(data, normalized, req_hash, NOW, 5)
            self.assertIn(reason, reviewed["candidates"][0]["reasons"])
        data = boundary_results(req_hash)
        data["queried_at"] = "2030-01-02T02:00:00+00:00"
        data["source"]["observed_at"] = data["queried_at"]
        data["trains"][0]["queried_at"] = data["queried_at"]
        data["trains"][0]["source"] = data["source"].copy()
        reviewed = adapter.review_results(data, normalized, req_hash, NOW, 5)
        self.assertIn("query_stale", reviewed["candidates"][0]["reasons"])

    def test_booking_preflight_requires_review_and_never_submits(self):
        blocked = {"candidates": [{"id": "boundary", "status": "blocked", "reasons": ["test"]}]}
        pending = adapter.preflight({"passenger_reviewed": False, "itinerary_reviewed": False,
                                     "seat_and_fare_reviewed": False, "user_confirmed": True}, blocked, "boundary")
        self.assertEqual(pending["status"], "blocked_confirmation_required")
        self.assertEqual(len(pending["missing_confirmations"]), 3)
        self.assertIsNone(pending["order_id"])
        self.assertFalse(pending["submitted"])
        confirmations = {key: True for key in ("passenger_reviewed", "itinerary_reviewed",
                                                "seat_and_fare_reviewed", "user_confirmed")}
        rejected = adapter.preflight(confirmations, blocked, "boundary")
        self.assertEqual(rejected["status"], "blocked_candidate_not_eligible")
        self.assertIsNone(rejected["order_id"])
        self.assertFalse(rejected["submitted"])

    def test_missing_price_and_inventory_remain_blocked(self):
        req = request_data()
        normalized = adapter.validate_request(req)
        req_hash = hashlib.sha256(json.dumps(req).encode()).hexdigest()
        data = boundary_results(req_hash)
        data["trains"][0]["seats"][0]["fare"] = {"amount": None, "currency": None}
        data["trains"][0]["seats"][0]["remaining"] = None
        reviewed = adapter.review_results(data, normalized, req_hash, NOW, 5)
        reasons = reviewed["candidates"][0]["reasons"]
        for reason in ("fare_missing", "currency_missing", "seat_count_unknown"):
            self.assertIn(reason, reasons)

    def test_request_hash_mismatch_and_duplicate_json_keys_fail(self):
        req = request_data()
        normalized = adapter.validate_request(req)
        with self.assertRaises(adapter.InputError):
            adapter.review_results(boundary_results("wrong"), normalized, "expected", NOW, 5)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "duplicate.json"
            path.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")
            with self.assertRaises(adapter.InputError):
                adapter.read_json(path)

    def test_cli_preflight_reads_confirmation_separately_and_records_hashes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            request_path = root / "request.json"
            results_path = root / "results.json"
            confirmation_path = root / "confirmation.json"
            output = root / "report.json"
            request_raw = json.dumps(request_data()).encode()
            request_path.write_bytes(request_raw)
            results = boundary_results(hashlib.sha256(request_raw).hexdigest())
            results_raw = json.dumps(results).encode()
            results_path.write_bytes(results_raw)
            confirmation = {key: False for key in ("passenger_reviewed", "itinerary_reviewed",
                                                    "seat_and_fare_reviewed", "user_confirmed")}
            confirmation_raw = json.dumps(confirmation).encode()
            confirmation_path.write_bytes(confirmation_raw)
            result = subprocess.run([sys.executable, "-B", "-I", str(SCRIPT), "booking-preflight",
                                     "--input", str(results_path), "--request", str(request_path),
                                     "--confirmation", str(confirmation_path), "--candidate-id",
                                     "boundary-only-candidate", "--run-id", "boundary", "--out", str(output)],
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "blocked_confirmation_required")
            self.assertEqual(report["request_input"]["sha256"], hashlib.sha256(request_raw).hexdigest())
            self.assertEqual(report["confirmation_input"]["sha256"], hashlib.sha256(confirmation_raw).hexdigest())
            self.assertEqual(report["input"]["sha256"], hashlib.sha256(results_raw).hexdigest())
            self.assertIsNone(report["order_id"])
            self.assertFalse(report["submitted"])
            self.assertFalse(report["familiar_verified"])

    def test_cli_rejects_malformed_input_without_creating_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "input.json", root / "report.json"
            source.write_text("{", encoding="utf-8")
            result = subprocess.run([sys.executable, "-I", str(SCRIPT), "validate-request",
                                     "--input", str(source), "--out", str(output), "--run-id", "boundary"],
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 2)
            self.assertFalse(output.exists())
            self.assertEqual(result.stdout, "")

    def test_catalog_evidence_matches_its_state(self):
        catalog = assert_state_consistent(PACKAGE)
        self.assertEqual(catalog["entry"]["name"], "火车票预订助手")
        if (PACKAGE / "runs" / "run.json").is_file():
            # Shipped run outputs, whatever the state, must still pass the package's own independent acceptance.
            result = subprocess.run([sys.executable, "-B", "-I", str(PACKAGE / "scripts/accept.py"),
                                     "--brief", str(PACKAGE / "fixtures/trip-brief.md"), "--outputs", str(PACKAGE / "runs")],
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stdout[-800:])
            self.assertNotIn("submitOrder", (PACKAGE / "runs/raw.json").read_text(encoding="utf-8"))
        else:
            self.assertIsNone(catalog["media"])


if __name__ == "__main__":
    unittest.main()
