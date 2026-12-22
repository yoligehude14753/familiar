"""Independent behavior and boundary tests for inspiration b-127."""

import hashlib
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

PACKAGE = Path(__file__).resolve().parents[1] / "catalog" / "inspiration" / "b-127"
SCRIPT = PACKAGE / "scripts" / "checkin.py"
FIXTURES = PACKAGE / "fixtures"
GENERALIZE = FIXTURES / "generalize"
BACKUP = FIXTURES / "xiaolu-backup-2026-11-04.json"
BROKEN = FIXTURES / "broken-backup.json"
NEEDS = FIXTURES / "needs.md"
FIXTURE_SHA256 = {
    "fixtures/xiaolu-backup-2026-11-04.json": "15fc4ffedc6c789227cb3a79bd700382633d6ea2489748f319f1191f88aaac16",
    "fixtures/demo-operations.json": "376c56b0e5ab991d8c1ef0c0838e0de2d454e9c569487cc5f00bea93c5fde07b",
    "fixtures/broken-backup.json": "c63fb938a18656030e82ed00f04810becf6137618ac91221e623ec23eaf34870",
    "fixtures/needs.md": "f3110ca1c1135451b5d74f8f9ea03b45764d9e9ca62d55193cf9ac111f757303",
    "fixtures/wireframe.png": "330910ee62263d6fd8824bb6f27b5bd1a32295a79c8ed4da34fd591589e9e13c",
    "fixtures/generalize/ahe-backup-2026-12-06.json": "29f9c909644234b78707f613c07404f16ffd05f435d190f2498fd9c7df4a3022",
    "fixtures/generalize/confirmed-operations.json": "4fbdd79cb7aceb6989cb1a495752d3a4d41dc2bcd5642e1e902de3dfa1c2bda1",
    "fixtures/generalize/out-of-week-uncheck.json": "ed35e1f91dba87dd74d7dd45eaa7f0460d41bf8c893cc712b39c8db18c39d906",
    "fixtures/generalize/needs-note.md": "af31a3854066490bc7e57b1481a3037c5d2e4818b84710f1aa96334f695e6a6b",
}


class CheckinCliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-I", str(SCRIPT), *map(str, args)],
            check=False,
            capture_output=True,
            text=True,
        )

    def test_fixture_backup_generates_read_only_report(self):
        before = hashlib.sha256(BACKUP.read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            report_path = Path(directory) / "report.json"
            result = self.run_cli("--backup", BACKUP, "--today", "2026-11-04", "--out", report_path)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(report_path.read_text())
        self.assertEqual(report["input_sha256"], before)
        self.assertEqual(report["week"]["start"], "2026-11-02")
        self.assertEqual(len(report["week"]["by_task"]), 3)
        self.assertEqual(report["week"]["completed_records"], 8)
        self.assertEqual(report["week"]["full_days"], 2)
        self.assertEqual([r["days"] for r in report["week"]["by_task"]], [3, 2, 3])
        nov_3 = next(day for day in report["daily_status"] if day["date"] == "2026-11-03")
        self.assertFalse(next(task for task in nov_3["tasks"] if task["task_id"] == "t-math")["checked"])
        nov_2 = next(day for day in report["daily_status"] if day["date"] == "2026-11-02")
        self.assertTrue(next(task for task in nov_2["tasks"] if task["task_id"] == "t-stretch")["late"])
        self.assertEqual(report["current_streak_days"], 1)
        self.assertEqual(report["longest_streak"]["days"], 5)
        self.assertEqual(report["future_records_ignored"], 0)
        self.assertEqual(hashlib.sha256(BACKUP.read_bytes()).hexdigest(), before)

    def test_future_fixture_dates_are_not_counted_as_today(self):
        result = self.run_cli("--backup", BACKUP, "--today", "2026-10-26")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertGreater(report["future_records_ignored"], 0)
        self.assertLess(report["week"]["completed_records"], 28)
        self.assertNotIn("2026-11-04", report["complete_days"])

    def test_needs_notes_preflight_does_not_invent_records(self):
        result = self.run_cli("--notes", NEEDS)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "blocked_pending_confirmation")
        self.assertEqual(report["records_created"], 0)
        self.assertTrue(report["required_before_recording"])

    def test_truncated_backup_fails_without_success_report(self):
        result = self.run_cli("--backup", BROKEN, "--today", "2026-11-04")
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid JSON", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_confirmed_changes_round_trip_without_touching_source(self):
        # Unit-test operations over the genuine fixture, not an extra demo dataset.
        original = BACKUP.read_bytes()
        changes = [{"op": "check", "taskId": "t-math", "date": "2026-11-03"}]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ops, exported = root / "ops.json", root / "saved.json"
            ops.write_text(json.dumps(changes))
            result = self.run_cli("--backup", BACKUP, "--today", "2026-11-04", "--operations", ops,
                                  "--checked-at", "2026-11-04T19:00:00+08:00", "--confirm-changes", "--export", exported)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["week"]["completed_records"], 9)
            self.assertEqual(report["current_streak_days"], 7)
            restored = self.run_cli("--backup", exported, "--today", "2026-11-04")
            self.assertEqual(restored.returncode, 0, restored.stderr)
            self.assertEqual(json.loads(restored.stdout)["week"], report["week"])
            saved = json.loads(exported.read_text())
            record = next(r for r in saved["records"] if r["taskId"] == "t-math" and r["date"] == "2026-11-03")
            self.assertTrue(record["late"])
            again = root / "again.json"
            repeated = self.run_cli("--backup", exported, "--today", "2026-11-04", "--operations", ops,
                                    "--checked-at", "2026-11-04T19:00:00+08:00", "--confirm-changes", "--export", again)
            self.assertEqual(repeated.returncode, 0, repeated.stderr)
            self.assertEqual(len(json.loads(again.read_text())["records"]), len(saved["records"]))
        self.assertEqual(BACKUP.read_bytes(), original)

    def test_future_and_unconfirmed_delete_do_not_export(self):
        for change, expected in [
            ({"op": "check", "taskId": "t-read", "date": "2026-11-05"}, "future"),
            ({"op": "delete_task", "taskId": "t-read"}, "confirmed=true"),
        ]:
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                ops, exported = Path(directory) / "ops.json", Path(directory) / "saved.json"
                ops.write_text(json.dumps([change]))
                result = self.run_cli("--backup", BACKUP, "--today", "2026-11-04", "--operations", ops,
                                      "--checked-at", "2026-11-04T19:00:00+08:00", "--confirm-changes", "--export", exported)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(expected, result.stderr)
                self.assertFalse(exported.exists())

    def test_duplicate_record_and_bad_reference_rejected(self):
        data = json.loads(BACKUP.read_text())
        for record, expected in [(dict(data["records"][0]), "duplicate record"),
                                 ({**data["records"][0], "taskId": "unknown"}, "unknown task")]:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / "bad.json"
                source.write_text(json.dumps({**data, "records": data["records"] + [record]}))
                result = self.run_cli("--backup", source, "--today", "2026-11-04")
                self.assertEqual(result.returncode, 2)
                self.assertIn(expected, result.stderr)

    def test_add_cancel_and_delete_task_are_persisted(self):
        changes = [
            {"op": "add_task", "task": {"id": "boundary-task", "name": "unit-test only", "createdOn": "2026-11-04"}},
            {"op": "check", "taskId": "boundary-task", "date": "2026-11-04"},
            {"op": "uncheck", "taskId": "boundary-task", "date": "2026-11-04"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            ops, exported = Path(directory) / "ops.json", Path(directory) / "saved.json"
            ops.write_text(json.dumps(changes))
            result = self.run_cli("--backup", BACKUP, "--today", "2026-11-04", "--operations", ops,
                                  "--checked-at", "2026-11-04T21:00:00+08:00", "--confirm-changes", "--export", exported)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(exported.read_text())
            self.assertEqual(len(data["tasks"]), 4)
            self.assertFalse(any(r["taskId"] == "boundary-task" for r in data["records"]))
            self.assertEqual(json.loads(result.stdout)["week"]["full_days"], 1)
            ops.write_text(json.dumps([{"op": "delete_task", "taskId": "t-read", "confirmed": True}]))
            deleted = Path(directory) / "deleted.json"
            result = self.run_cli("--backup", exported, "--today", "2026-11-04", "--operations", ops,
                                  "--checked-at", "2026-11-04T21:00:00+08:00", "--confirm-changes", "--export", deleted)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(deleted.read_text())
            self.assertFalse(any(t["id"] == "t-read" for t in data["tasks"]))
            self.assertFalse(any(r["taskId"] == "t-read" for r in data["records"]))

    def test_changes_require_confirmation_and_new_export_path(self):
        with tempfile.TemporaryDirectory() as directory:
            ops, exported = Path(directory) / "ops.json", Path(directory) / "saved.json"
            ops.write_text("[]")
            common = ("--backup", BACKUP, "--today", "2026-11-04", "--operations", ops,
                      "--checked-at", "2026-11-04T21:00:00+08:00", "--export", exported)
            result = self.run_cli(*common)
            self.assertEqual(result.returncode, 2)
            self.assertFalse(exported.exists())
            exported.write_text("existing data")
            result = self.run_cli(*common, "--confirm-changes")
            self.assertEqual(result.returncode, 2)
            self.assertEqual(exported.read_text(), "existing data")

    def test_fixture_files_exist_and_match_hashes(self):
        catalog = json.loads((PACKAGE / "catalog.json").read_text())
        files = catalog["fixture"]["files"] + catalog["generalization_fixture"]["files"]
        materials = {p["id"]: p["accepts"] for p in catalog["prerequisites"] if p["type"] == "material"}
        for item in files:
            path = PACKAGE / item["path"]
            self.assertTrue(path.is_file() and not path.is_symlink(), item["path"])
            self.assertTrue(item["public"])
            self.assertIn(path.suffix, materials[item["prerequisite_id"]])
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), FIXTURE_SHA256[item["path"]])
        self.assertEqual(set(FIXTURE_SHA256), {item["path"] for item in files})
        for path in PACKAGE.rglob("*"):
            if path.is_file() and path.suffix in (".json", ".md", ".py", ".html", ".yaml"):
                text = path.read_text(encoding="utf-8")
                self.assertNotIn("/Users/", text, path)
                self.assertNotIn("file://", text, path)

    def test_generalize_backup_regenerates_identically(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "regen.json"
            result = subprocess.run([sys.executable, "-I", str(PACKAGE / "scripts" / "make_generalize_materials.py"),
                                     "--out", str(out)], capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(out.read_bytes(), (GENERALIZE / "ahe-backup-2026-12-06.json").read_bytes())

    def run_group(self, backup, ops, today, checked_at):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        out, exported = Path(directory.name) / "report.json", Path(directory.name) / "export.json"
        result = self.run_cli("--backup", backup, "--today", today, "--operations", ops, "--checked-at", checked_at,
                              "--confirm-changes", "--export", exported, "--out", out)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(out.read_text())
        self.assertEqual(report["export_sha256"], hashlib.sha256(exported.read_bytes()).hexdigest())
        return report, json.loads(exported.read_text())

    def test_demo_group_actual_run(self):
        report, saved = self.run_group(BACKUP, FIXTURES / "demo-operations.json", "2026-11-05",
                                       "2026-11-05T18:30:00+08:00")
        self.assertEqual(report["week"]["completed_records"], 13)
        self.assertEqual({t["task_id"]: t["days"] for t in report["week"]["by_task"]},
                         {"t-read": 4, "t-math": 4, "t-stretch": 4, "t-rope": 1})
        self.assertEqual(report["week"]["full_days"], 4)
        self.assertEqual(report["current_streak_days"], 8)
        self.assertEqual(report["longest_streak"], {"days": 8, "ending": "2026-11-05"})
        self.assertEqual(len(saved["records"]), 33)
        self.assertEqual(sorted((r["date"], r["taskId"]) for r in saved["records"] if r["late"]),
                         [("2026-11-02", "t-stretch"), ("2026-11-03", "t-math")])

    def test_generalize_group_actual_run(self):
        report, saved = self.run_group(GENERALIZE / "ahe-backup-2026-12-06.json",
                                       GENERALIZE / "confirmed-operations.json", "2026-12-10",
                                       "2026-12-10T21:00:00+08:00")
        self.assertEqual(report["week"]["start"], "2026-12-07")
        self.assertEqual(report["week"]["completed_records"], 13)
        self.assertEqual({t["task_id"]: t["days"] for t in report["week"]["by_task"]},
                         {"h-water": 4, "h-walk": 3, "h-words": 3, "h-meditate": 3})
        self.assertEqual(report["week"]["full_days"], 2)
        self.assertEqual([d for d in report["complete_days"] if d >= "2026-12-07"], ["2026-12-07", "2026-12-09"])
        self.assertEqual(report["current_streak_days"], 1)
        self.assertEqual(report["longest_streak"], {"days": 9, "ending": "2026-12-07"})
        self.assertEqual(len(saved["records"]), 54)
        today = [r for r in saved["records"] if r["date"] == "2026-12-10"]
        self.assertEqual(sorted(r["taskId"] for r in today), ["h-meditate", "h-walk", "h-water"])
        self.assertFalse(any(r["late"] for r in today))
        with tempfile.TemporaryDirectory() as directory:
            exported = Path(directory) / "rejected.json"
            result = self.run_cli("--backup", GENERALIZE / "ahe-backup-2026-12-06.json", "--today", "2026-12-10",
                                  "--operations", GENERALIZE / "out-of-week-uncheck.json",
                                  "--checked-at", "2026-12-10T21:00:00+08:00", "--confirm-changes", "--export", exported)
            self.assertEqual(result.returncode, 2)
            self.assertIn("current ISO week", result.stderr)
            self.assertFalse(exported.exists())

    def test_run_records_and_publish_state_match_contract(self):
        catalog = assert_state_consistent(PACKAGE)
        self.assertIn(catalog["entry"]["publish_state"], ("published", "retired"))  # 11-06 下线为 retired，证据不变
        evidence = catalog["evidence"]
        self.assertTrue(evidence["verified"] and evidence["license_verified"])
        self.assertEqual(catalog["media"]["recording_kind"], "actual_run")
        self.assertEqual(catalog["media"]["run_id"], evidence["run_id"])
        self.assertIn("本周13次", evidence["acceptance_result"])
        for name in ("demo", "generalize"):
            record = json.loads((PACKAGE / "examples" / "demo" / "runs" / f"{name}.json").read_text())
            self.assertTrue(record["passed"])
            self.assertTrue(all(record["checks"].values()))
            for path, digest in record["inputs_sha256"].items():
                self.assertEqual(digest, FIXTURE_SHA256[path])

    def test_report_cannot_overwrite_input(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input.json"
            source.write_bytes(BACKUP.read_bytes())
            before = source.read_bytes()
            result = self.run_cli("--backup", source, "--today", "2026-11-04", "--out", source)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(source.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
