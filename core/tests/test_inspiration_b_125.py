"""Boundary tests for inspiration b-125; no appliance fixture is claimed."""

import hashlib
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


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "catalog" / "inspiration" / "b-125"
SCRIPT = PACKAGE / "scripts" / "triage.py"
SPEC = importlib.util.spec_from_file_location("b125_triage", SCRIPT)
TRIAGE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(TRIAGE)


def boundary_case(**updates):
    """A transient structure for software validation, not a demo fixture."""
    case = {
        "schema_version": 1,
        "appliance": {"type": "boundary-test"},
        "symptoms": ["transient test input"],
        "manual": {
            "document": "transient user-supplied placeholder",
            "section": "transient section",
            "code_meaning": "unverified test placeholder",
            "safety_notes": [],
            "causes": [
                {"id": "c1", "label": "placeholder", "question": "placeholder?", "check": "observation only", "reference": "section 1"},
                {"id": "c2", "label": "placeholder 2", "question": "another?", "check": "observation only", "reference": "section 2"},
            ],
        },
        "hazards": {key: False for key in TRIAGE.HAZARDS},
        "answers": {},
    }
    case.update(updates)
    return case


class ApplianceTriageBoundaryTests(unittest.TestCase):
    def test_first_unanswered_check_is_the_only_next_question(self):
        report = TRIAGE.build_report(boundary_case(answers={"c1": "no"}), "a" * 64, "case.json")
        self.assertEqual(report["status"], "in_progress")
        self.assertEqual(report["next_question"], {"kind": "cause", "cause_id": "c2", "question": "another?"})
        self.assertEqual(report["checks"][0]["status"], "not_indicated_by_answer")
        self.assertEqual(report["checks"][1]["status"], "unresolved")

    def test_unknown_answer_is_not_a_negative_result(self):
        report = TRIAGE.build_report(boundary_case(answers={"c1": "unknown"}), "b" * 64, "case.json")
        self.assertEqual(report["checks"][0]["status"], "unresolved")
        self.assertEqual(report["next_question"]["cause_id"], "c1")

    def test_hazard_stops_questions_and_marks_other_signals_unconfirmed(self):
        report = TRIAGE.build_report(
            boundary_case(hazards={"water_near_electricity": True}), "c" * 64, "case.json"
        )
        self.assertEqual(report["status"], "stop")
        self.assertIsNone(report["next_question"])
        self.assertEqual(report["active_hazards"], ["water_near_electricity"])
        self.assertEqual(report["checks"], [])
        self.assertEqual(report["possible_causes"], [])
        self.assertIn("Stop troubleshooting", report["safety_stop_guidance"])
        self.assertEqual(report["hazards"]["gas_smell"], "unconfirmed")

    def test_unconfirmed_hazard_blocks_device_check_question(self):
        case = boundary_case()
        case["hazards"].pop("gas_smell")
        report = TRIAGE.build_report(case, "e" * 64, "case.json")
        self.assertEqual(report["status"], "safety_check_required")
        self.assertEqual(report["next_question"]["kind"], "safety")
        self.assertIn("gas_smell", report["next_question"]["hazard_keys"])
        self.assertEqual(report["checks"], [])
        self.assertEqual(report["possible_causes"], [])
        self.assertEqual(report["hazards"]["gas_smell"], "unconfirmed")

    def test_yes_is_unconfirmed_indication_not_diagnosis(self):
        report = TRIAGE.build_report(boundary_case(answers={"c1": "yes", "c2": "no"}), "d" * 64, "case.json")
        self.assertEqual(report["status"], "review_needed")
        self.assertEqual(report["checks"][0]["status"], "indicated_unconfirmed")
        self.assertIsNone(report["next_question"])
        self.assertFalse(report["familiar_verified"])

    def test_missing_manual_and_duplicate_references_are_rejected(self):
        missing = boundary_case()
        missing["manual"] = None
        duplicate = boundary_case()
        duplicate["manual"]["causes"][1]["id"] = "c1"
        for case, message in ((missing, "manual object is required"), (duplicate, "duplicate cause id")):
            with self.subTest(message=message), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "case.json"
                path.write_text(json.dumps(case))
                with self.assertRaisesRegex(TRIAGE.CaseError, message):
                    TRIAGE.load_case(path)

    def test_cli_records_hash_and_refuses_to_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "input.json"
            output = root / "private-report.json"
            source.write_text(json.dumps(boundary_case()))
            before = hashlib.sha256(source.read_bytes()).hexdigest()
            args = [sys.executable, "-I", str(SCRIPT), "--input", str(source), "--out", str(output)]
            first = subprocess.run(args, capture_output=True, text=True, check=False)
            self.assertEqual(first.returncode, 0, first.stderr)
            report = json.loads(output.read_text())
            self.assertEqual(report["input"]["sha256"], before)
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), before)
            output.write_text("keep-existing")
            second = subprocess.run(args, capture_output=True, text=True, check=False)
            self.assertEqual(second.returncode, 2)
            self.assertEqual(output.read_text(), "keep-existing")

    def test_cli_rejects_unknown_answer_ids(self):
        case = boundary_case(answers={"not-a-cause": "yes"})
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input.json"
            source.write_text(json.dumps(case))
            with self.assertRaisesRegex(TRIAGE.CaseError, "unknown cause id"):
                TRIAGE.load_case(source)

    def test_answer_value_type_is_validated_without_type_error(self):
        case = boundary_case(answers={"c1": []})
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input.json"
            source.write_text(json.dumps(case))
            with self.assertRaisesRegex(TRIAGE.CaseError, "answers must be yes"):
                TRIAGE.load_case(source)


if __name__ == "__main__":
    unittest.main()
