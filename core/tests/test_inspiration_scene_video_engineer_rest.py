"""Boundary tests plus fixture runs for the fictional demo and generalization inputs."""

import importlib.util
from pathlib import Path
import unittest

from inspiration_state import assert_state_consistent

import pytest

# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)


PACKAGE = Path(__file__).resolve().parents[1] / "catalog" / "inspiration" / "scene-video-engineer-rest"
SCRIPT = PACKAGE / "scripts" / "rest_advisor.py"
SPEC = importlib.util.spec_from_file_location("scene_video_engineer_rest_adapter", SCRIPT)
ADAPTER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ADAPTER)


class RestAdvisorBoundaryTests(unittest.TestCase):
    def test_non_object_input_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "input: object required"):
            ADAPTER.validate_request([])

    def test_missing_real_routine_material_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "missing fields"):
            ADAPTER.validate_request({"schema_version": 1})

    def test_unknown_or_future_schema_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "supported version is 1"):
            ADAPTER.validate_request({
                "schema_version": 2,
                "timezone": "UTC",
                "as_of": "2026-11-04T09:00:00+00:00",
                "work_sessions": [],
                "available_windows": [],
                "preferences": {},
            })

    def test_timezone_must_be_valid_iana_name(self):
        with self.assertRaisesRegex(ValueError, "valid IANA timezone"):
            ADAPTER.validate_request({
                "schema_version": 1,
                "timezone": "Not/A_Timezone",
                "as_of": "2026-11-04T09:00:00+00:00",
                "work_sessions": [],
                "available_windows": [],
                "preferences": {},
            })

    def test_timestamp_without_offset_is_rejected(self):
        zone = ADAPTER.ZoneInfo("UTC")
        with self.assertRaisesRegex(ValueError, "explicit UTC offset required"):
            ADAPTER.parse_timestamp("2026-11-04T09:00:00", "as_of", zone)

    def test_timestamp_with_mismatched_offset_is_rejected(self):
        zone = ADAPTER.ZoneInfo("America/Los_Angeles")
        with self.assertRaisesRegex(ValueError, "UTC offset does not match timezone"):
            ADAPTER.parse_timestamp("2026-11-04T09:00:00+00:00", "as_of", zone)

    def test_unknown_input_fields_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "unknown fields"):
            ADAPTER.require_keys({"known": 1, "unexpected": 2}, ("known",), (), "input")

    def test_overlapping_intervals_are_rejected(self):
        from datetime import datetime, timezone

        first = datetime(2026, 11, 4, 9, tzinfo=timezone.utc)
        middle = datetime(2026, 11, 4, 10, tzinfo=timezone.utc)
        later = datetime(2026, 11, 4, 11, tzinfo=timezone.utc)
        with self.assertRaisesRegex(ValueError, "overlapping intervals"):
            ADAPTER.no_overlap([(first, later), (middle, later)], "available_windows")

    def test_rest_preserves_subminute_window_and_activity_conflict(self):
        from datetime import datetime


        zone = ADAPTER.ZoneInfo("Asia/Shanghai")
        instant = lambda value: datetime.fromisoformat(value)
        start = instant("2026-11-04T10:00:30.123456+08:00")
        end = instant("2026-11-04T11:00:30.123456+08:00")
        request = {
            "zone": zone, "as_of": start,
            "sessions": [(instant("2026-11-04T08:00:00+08:00"),
                          instant("2026-11-04T09:00:00+08:00"), "work")],
            "windows": [(start, end, "available")], "rest_minutes": 30,
            "activity_kinds": ["walk"], "max_distance_km": None,
            "activities": [{"name": "boundary", "kind": "walk",
                            "start": instant("2026-11-04T10:30:15+08:00"),
                            "end": instant("2026-11-04T10:45:15+08:00"),
                            "distance_km": None, "source_kind": "user",
                            "location_label": "boundary", "source_label": "boundary",
                            "source_url": None, "checked_at": None}],
        }
        result = ADAPTER.activity_plan(request)
        self.assertEqual(ADAPTER.local_time(start, zone), "2026-11-04T10:00:30.123456+08:00")
        self.assertIn("10:00:30.123456", str(result))
        self.assertIn("overlaps_rest_option", str(result))
        self.assertNotIn("user_supplied_not_independently_verified", str(result))

    def _run(self, relative):
        import hashlib, json, subprocess, sys, tempfile

        source = PACKAGE / relative
        before = source.read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.json"
            proc = subprocess.run([sys.executable, "-I", str(SCRIPT), "--input", str(source), "--out", str(out)],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(report["input_sha256"], hashlib.sha256(before).hexdigest())
        self.assertEqual(report["network_calls"], 0)
        return json.loads(before), report

    def _independent_rest(self, raw):
        from datetime import datetime, timedelta

        latest = max(datetime.fromisoformat(item["end"]) for item in raw["work_sessions"])
        need = timedelta(minutes=raw["preferences"]["rest_minutes"])
        for window in sorted(raw["available_windows"], key=lambda w: datetime.fromisoformat(w["start"])):
            start = max(datetime.fromisoformat(window["start"]), latest + timedelta(minutes=15))
            if start + need <= datetime.fromisoformat(window["end"]):
                return start, start + need, window["label"]
        return None

    def test_demo_fixture_run(self):
        from datetime import datetime

        raw, report = self._run("fixtures/demo-input.json")
        start, end, label = self._independent_rest(raw)
        rest = report["rest_option"]
        self.assertEqual((datetime.fromisoformat(rest["start"]), datetime.fromisoformat(rest["end"])), (start, end))
        self.assertEqual(rest["start"], "2026-11-05T20:20:00+08:00")
        self.assertEqual(rest["end"], "2026-11-05T21:00:00+08:00")
        self.assertEqual(rest["available_window_label"], label)
        crossing = [s for s in raw["work_sessions"] if s["start"][:10] != s["end"][:10]]
        self.assertGreaterEqual(len(crossing), 2)
        self.assertEqual([c["name"] for c in report["nearby_activity_candidates"]], ["园区环湖步道快走", "周六流瑜伽体验课"])
        self.assertEqual(report["activity_exclusions_by_reason"], {"overlaps_rest_option": 1, "not_in_activity_preferences": 1})
        self.assertEqual(report["routine_basis"]["work_sessions_read"], 6)

    def test_generalization_fixture_run(self):
        from datetime import datetime

        raw, report = self._run("fixtures/generalize/input.json")
        self.assertEqual(raw["timezone"], "Europe/Berlin")
        start, end, label = self._independent_rest(raw)
        rest = report["rest_option"]
        self.assertEqual((datetime.fromisoformat(rest["start"]), datetime.fromisoformat(rest["end"])), (start, end))
        self.assertEqual(rest["start"], "2026-11-06T15:00:00+01:00")
        self.assertEqual(label, "afternoon after recovery sleep")
        self.assertEqual([c["name"] for c in report["nearby_activity_candidates"]],
                         ["Guided stretching video at home", "Saturday canal ride"])
        self.assertEqual(report["activity_exclusions_by_reason"], {
            "overlaps_rest_option": 1, "outside_distance_limit": 1, "web_source_older_than_24_hours": 1,
            "outside_available_window": 1, "distance_unknown_under_distance_limit": 1,
            "not_in_activity_preferences": 1})
        self.assertEqual(sum(report["activity_exclusions_by_reason"].values()) + 2, len(raw["nearby_activities"]))

    def test_recorded_runs_match_fixtures(self):
        import hashlib, json

        for name in ("demo", "generalize"):
            run = json.loads((PACKAGE / "examples" / "demo" / "runs" / f"{name}-local-20261104.json").read_text(encoding="utf-8"))
            for key in ("input", "output"):
                path = PACKAGE / run[key]["path"]
                self.assertFalse(path.is_symlink())
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), run[key]["sha256"])
            output = json.loads((PACKAGE / run["output"]["path"]).read_text(encoding="utf-8"))
            self.assertEqual(output["run_id"], run["run_id"])
            self.assertEqual(output["input_sha256"], run["input"]["sha256"])
            self.assertEqual(run["independent_check"]["result"], "matched")

    def test_catalog_fixture_and_state_follow_contract(self):
        import json, sys

        sys.path.insert(0, str(PACKAGE.parents[2] / "src"))
        from pam.feeds.inspiration_catalog import Catalog

        self.assertEqual(Catalog.validate(PACKAGE), [])
        catalog = assert_state_consistent(PACKAGE)
        self.assertEqual(catalog["entry"]["publish_state"], "published")
        evidence = catalog["evidence"]
        self.assertTrue(evidence["verified"] and evidence["license_verified"])
        self.assertEqual(catalog["media"]["recording_kind"], "actual_run")
        self.assertEqual(catalog["media"]["run_id"], evidence["run_id"])
        self.assertIn("20:20–21:00", evidence["acceptance_result"])
        materials = {p["id"]: p for p in catalog["prerequisites"] if p["type"] == "material"}
        paths = []
        for item in catalog["fixture"]["files"]:
            path = PACKAGE / item["path"]
            self.assertTrue(path.is_file() and not path.is_symlink())
            self.assertTrue(item["public"])
            self.assertIn(path.suffix, materials[item["prerequisite_id"]]["accepts"])
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("/Users/", text)
            self.assertNotIn("file://", text)
            paths.append(item["path"])
        self.assertEqual(paths, ["fixtures/demo-input.json", "fixtures/generalize/input.json"])
        manifest = json.loads((PACKAGE / "examples" / "demo" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["publish_state"], "published")
        self.assertEqual(manifest["show_demo"]["run_id"], evidence["run_id"])


if __name__ == "__main__":
    unittest.main()
