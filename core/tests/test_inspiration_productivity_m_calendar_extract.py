import importlib.util
import json
import unittest
from pathlib import Path


import pytest
# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)
ROOT = Path(__file__).parents[1] / "catalog/inspiration/m-calendar-extract"


from inspiration_state import assert_state_consistent
class CalendarPackageContract(unittest.TestCase):
    def test_catalog_fixture_and_acceptance_contract(self):
        import subprocess
        import sys
        import tempfile
        from pam.feeds.inspiration_catalog import Catalog
        catalog = json.loads((ROOT / "catalog.json").read_text())
        self.assertEqual(catalog["entry"]["id"], "m-calendar-extract")
        assert_state_consistent(ROOT)
        self.assertEqual(Catalog.validate(ROOT), [])
        fixture = catalog["fixture"]
        if fixture is None:
            self.skipTest("main 上的 showcase 版没有 fixture，真实跑通后才换成带 fixture 的版本")
        self.assertEqual(len(fixture["files"]), 4)
        material = next(p for p in catalog["prerequisites"] if p["id"] == "notices")
        for item in fixture["files"]:
            self.assertEqual(item["prerequisite_id"], "notices")
            self.assertIn(Path(item["path"]).suffix, material["accepts"])
            self.assertTrue((ROOT / item["path"]).is_file())
        self.assertTrue(catalog["evidence"]["license_verified"])
        if catalog["entry"]["publish_state"] in ("package_ready", "published"):
            self.assertTrue(catalog["evidence"]["verified"])
            self.assertTrue(catalog["evidence"]["run_id"].startswith("insrun"))
            self.assertTrue((ROOT / catalog["media"]["gif"]).is_file())
        # accept.py must reject an ICS generated from wrong data (parents meeting moved a day).
        spec = importlib.util.spec_from_file_location("calendar_adapter_accept", ROOT / "scripts/run.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        event = {"event_id": "chat-1108-meeting", "title": "期中家长会", "start": "2026-11-19T18:30:00+08:00",
                 "end": "2026-11-19T20:00:00+08:00", "timezone": "Asia/Shanghai", "source": "班级群导出 11-08 09:00"}
        md, ics = module.build({"events": [event]})
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "calendar.ics").write_bytes(ics.encode("utf-8"))
            (Path(tmp) / "calendar.md").write_text(md)
            done = subprocess.run([sys.executable, "-I", str(ROOT / "scripts/accept.py"), "--outputs", tmp],
                                  capture_output=True, text=True)
        self.assertEqual(done.returncode, 1)
        self.assertIn("FAIL exactly 5 new VEVENTs", done.stdout)

    def test_skill_and_adapter_contract(self):
        from pam.base import yamlish
        from pam.tools.skills.skills import Skills
        self.assertEqual(Skills.validate(yamlish.loads((ROOT / "skill.yaml").read_text()), (ROOT / "SKILL.md").read_text()), [])
        spec = importlib.util.spec_from_file_location("calendar_adapter", ROOT / "scripts/run.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(callable(module.build))
        self.assertIn("calendar_write", (ROOT / "scripts/run.py").read_text())

    def test_rescheduling_keeps_uid_and_updates_output(self):
        spec = importlib.util.spec_from_file_location("calendar_adapter_reschedule", ROOT / "scripts/run.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        event = {
            "event_id": "message-17:event-1",
            "title": "Planning",
            "start": "2026-11-12T09:00:00+08:00",
            "end": "2026-11-12T10:00:00+08:00",
            "timezone": "Asia/Shanghai",
            "source": "message-17",
        }
        first = {"events": [event]}
        rescheduled = {"events": [{**event, "title": "Planning moved", "start": "2026-11-13T09:00:00+08:00", "end": "2026-11-13T10:00:00+08:00"}]}
        _, first_ics = module.build(first)
        _, moved_ics = module.build(rescheduled)
        first_uid = next(line for line in first_ics.splitlines() if line.startswith("UID:"))
        moved_uid = next(line for line in moved_ics.splitlines() if line.startswith("UID:"))
        self.assertEqual(first_uid, moved_uid)
        self.assertIn("SUMMARY:Planning moved", moved_ics)
        self.assertIn("DTSTART:20261113T010000Z", moved_ics)

    def test_ics_text_cannot_inject_properties(self):
        spec = importlib.util.spec_from_file_location("calendar_adapter_escape", ROOT / "scripts/run.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        event = {
            "event_id": "message-18:event-1",
            "title": "Planning\r\nBEGIN:VEVENT",
            "start": "2026-11-12T09:00:00+08:00",
            "end": "2026-11-12T10:00:00+08:00",
            "timezone": "Asia/Shanghai",
            "source": "message-18",
        }
        _, ics = module.build({"events": [event]})
        self.assertEqual(sum(line == "BEGIN:VEVENT" for line in ics.splitlines()), 1)
        self.assertIn("SUMMARY:Planning\\nBEGIN:VEVENT", ics)
        self.assertNotIn("\rBEGIN:VEVENT", ics)


if __name__ == "__main__":
    unittest.main()
