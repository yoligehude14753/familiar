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
ROOT = Path(__file__).parents[1] / "catalog/inspiration/a-223"
SRC = Path(__file__).parents[1] / "src"
HASHES = {"fixtures/notes.txt": "bea6eb55b447b9f9d1daaff41f63839d665b6caf0054412414283fa34e9048c0",
          "fixtures/transcript.txt": "5968179036ee674d7b804b941c94fc200aa72b5d54f40ade258050bd3cae71c8"}


def accept(out: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(ROOT / "scripts/accept.py"), "--outputs", str(out)], capture_output=True, text=True)


from inspiration_state import assert_state_consistent
class MeetingMinutesPackageContract(unittest.TestCase):
    def test_catalog_validates_and_fixture_reuses_historical_materials(self):
        sys.path.insert(0, str(SRC))
        from pam.feeds.inspiration_catalog import Catalog
        self.assertEqual(Catalog.validate(ROOT), [])
        catalog = json.loads((ROOT / "catalog.json").read_text())
        self.assertEqual(catalog["entry"]["id"], "a-223")
        fixture = catalog["fixture"]
        if fixture is None:
            self.skipTest("main 上的 showcase 版没有 fixture，真实跑通后才换成带 fixture 的版本")
        self.assertEqual({f["path"] for f in fixture["files"]}, set(HASHES))
        for path, digest in HASHES.items():
            self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), digest)
        materials = {p["id"]: p for p in catalog["prerequisites"] if p["type"] == "material"}
        for f in fixture["files"]:
            self.assertIn(f["prerequisite_id"], materials)
            self.assertIn(Path(f["path"]).suffix, materials[f["prerequisite_id"]]["accepts"])
        self.assertTrue(catalog["evidence"]["license_verified"])
        self.assertTrue(any("不发送纪要" in r for r in fixture["restrictions"]))

    def test_publish_state_matches_run_evidence(self):
        catalog = json.loads((ROOT / "catalog.json").read_text())
        state, evidence = catalog["entry"]["publish_state"], catalog["evidence"]
        assert_state_consistent(ROOT)
        if state in ("package_ready", "published"):
            self.assertTrue(evidence["verified"])
            self.assertTrue(evidence["run_id"].startswith("insrun"))
            self.assertIn("SUMMARY", evidence["acceptance_result"])
            receipt = json.loads((ROOT / "evidence/demo-run/receipt.json").read_text())
            self.assertEqual(receipt["run_id"], evidence["run_id"])
            self.assertEqual(receipt["acceptance_exit"], 0)
            self.assertEqual(accept(ROOT / "evidence/demo-run/outputs").returncode, 0)
            self.assertEqual(catalog["media"]["run_id"], evidence["run_id"])
            self.assertTrue((ROOT / catalog["media"]["gif"]).is_file())
        else:
            self.assertIn(state, ("blocked", "showcase"))
            self.assertIsNone(evidence["run_id"])

    def test_skill_validation_and_renderer_contract(self):
        sys.path.insert(0, str(SRC))
        from pam.base import yamlish
        from pam.tools.skills.skills import Skills
        self.assertEqual(Skills.validate(yamlish.loads((ROOT / "skill.yaml").read_text()), (ROOT / "SKILL.md").read_text()), [])
        spec = importlib.util.spec_from_file_location("minutes_adapter", ROOT / "scripts/run.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        extracted = {"meeting": "Test", "source_files": ["a.txt"], "decisions": [{"text": "A", "source": "line 4", "quote": "We use A."}]}
        changed = {**extracted, "decisions": [{"text": "B", "source": "line 4", "quote": "We use B."}]}
        self.assertNotEqual(module.render(extracted), module.render(changed))
        self.assertIn("We use A.", module.render(extracted))

    def test_accept_rejects_proposal_as_decision_and_invented_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            data = {"meeting": {"date": "2026-11-04", "timezone": "未明确", "attendees": ["林舟"]},
                    "decisions": [{"text": "红点只互动显示数字", "source": "transcript.txt [17:05]", "quote": "只有互动 tab 显示数字"}],
                    "open_items": [], "actions": [{"task": "退订文案过法务", "owner": "苏蔓", "due": "下周例会前",
                                                   "source": "transcript.txt [14:50]", "quote": "谁去对一下法务？"}],
                    "discrepancies": [], "transcript_corrections": []}
            (out / "minutes-data.json").write_text(json.dumps(data, ensure_ascii=False))
            (out / "minutes.md").write_text("# 会议纪要\n" + "苏蔓 退订文案 " * 40)
            result = accept(out)
            self.assertEqual(result.returncode, 1)
            self.assertIn("FAIL no proposal/deferred item mixed into decisions", result.stdout)
            self.assertIn("FAIL action legal unsubscribe copy 待认领", result.stdout)
            self.assertIn("FAIL attendees are exactly the 7 named speakers", result.stdout)


if __name__ == "__main__":
    unittest.main()
