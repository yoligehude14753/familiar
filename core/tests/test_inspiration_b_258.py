"""Boundary tests for the b-258 adapter. Inputs are temporary method probes, not demo fixtures."""

import csv
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
import pytest

# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)


REPO = Path(__file__).resolve().parents[2]
PACKAGE = REPO / "core" / "catalog" / "inspiration" / "b-258"
SCRIPT = PACKAGE / "scripts" / "story_ops.py"
SPEC = importlib.util.spec_from_file_location("b258_story_ops", SCRIPT)
OPS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(OPS)


class StoryMethodBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.profile = OPS.validate_profile({
            "closing_line": "晚安。",
            "target_characters": {"min": 1, "max": 100},
            "target_seconds": {"min": 30, "max": 120},
            "avoid_terms": ["惊吓"],
            "preferred_terms": ["星星"],
        })
        self.story = "# 安静的夜晚\n\n星星照着窗台。\n\n寓意：慢慢等待。\n晚安。\n"
        self.metadata = {
            "theme": "星星陪伴夜晚", "conflict": "小灯暂时变暗", "setting": "安全的房间",
            "characters": "小朋友;家人", "moral": "耐心等待",
        }
        self.rows = [{
            "date": "2026-11-03", "title": "早前故事", "theme": "雨天捡到叶子",
            "conflict": "雨水打湿叶子", "setting": "窗边", "characters": "小朋友",
            "moral": "互相帮助", "char_count": "20", "audio_seconds": "60",
            "audio_file": "old.m4a", "note": "",
        }]

    def test_valid_candidate_is_counted_without_creating_a_story(self):
        found = OPS.validate_candidate(self.profile, self.rows, "2026-11-04", self.story, self.metadata)
        self.assertEqual(found["title"], "安静的夜晚")
        self.assertEqual(found["char_count"], 8)
        self.assertEqual(found["paragraphs"][-1], "晚安。")

    def test_duplicate_date_and_exactly_repeated_theme_are_rejected(self):
        with self.assertRaisesRegex(OPS.InputError, "date already exists"):
            OPS.validate_candidate(self.profile, self.rows, "2026-11-03", self.story, self.metadata)
        repeated = {**self.metadata, "theme": self.rows[0]["theme"]}
        with self.assertRaisesRegex(OPS.InputError, "overlaps an earlier"):
            OPS.validate_candidate(self.profile, self.rows, "2026-11-04", self.story, repeated)

    def test_configured_avoid_term_and_wrong_closing_line_are_rejected(self):
        with self.assertRaisesRegex(OPS.InputError, "avoid terms"):
            OPS.parse_story(self.story.replace("照着", "惊吓着"), self.profile)
        with self.assertRaisesRegex(OPS.InputError, "closing_line"):
            OPS.parse_story(self.story.replace("晚安。", "再见。"), self.profile)

    def test_invalid_ranges_and_date_formats_are_rejected(self):
        bad = {"closing_line": "晚安", "target_characters": {"min": 10, "max": 2},
               "target_seconds": {"min": 1, "max": 30}}
        with self.assertRaisesRegex(OPS.InputError, "target_characters"):
            OPS.validate_profile(bad)
        with self.assertRaisesRegex(OPS.InputError, "YYYY-MM-DD"):
            OPS.parse_date("20261104")

    def test_preflight_reports_blocked_assets_without_copying_a_fixture(self):
        report = OPS.preflight(PACKAGE / "assets" / "manifest.json")
        self.assertEqual(report["status"], "blocked_pending_permission")
        self.assertFalse(report["demo_fixture_available"])
        self.assertEqual(report["public_approved_assets"], 0)
        self.assertFalse(report["familiar_verified"])

    def test_processing_requires_adult_approval_before_audio_or_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            profile_path = root / "profile.json"
            profile_path.write_text(json.dumps({
                "closing_line": "晚安。", "target_characters": {"min": 1, "max": 100},
                "target_seconds": {"min": 30, "max": 120}, "preferred_terms": ["星星"],
            }), encoding="utf-8")
            log_path = root / "log.csv"
            with log_path.open("w", encoding="utf-8", newline="") as output:
                csv.writer(output).writerow(OPS.COLUMNS)
            story_path = root / "story.md"
            story_path.write_text(self.story, encoding="utf-8")
            out = root / "new-output"
            command = [sys.executable, "-I", str(SCRIPT), "process", "--profile", str(profile_path),
                       "--log", str(log_path), "--story", str(story_path), "--date", "2026-11-04",
                       "--theme", self.metadata["theme"], "--conflict", self.metadata["conflict"],
                       "--setting", self.metadata["setting"], "--characters", self.metadata["characters"],
                       "--moral", self.metadata["moral"], "--out", str(out)]
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 2)
            self.assertIn("adult review is required", result.stderr)
            self.assertFalse(out.exists())
            self.assertTrue(story_path.exists())
            self.assertEqual(len(OPS.read_log(log_path)), 0)


if __name__ == "__main__":
    unittest.main()
