"""Check knowledge B package identity and declared evidence without executing skills."""
import json
from pathlib import Path
import sys
import unittest

CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE / "src"))
from pam.base import yamlish
from pam.tools.skills.skills import Skills
import pytest

# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)

NAMES = {
    "scene-local-028": "讲解视频路线对比台",
    "scene-local-020": "Agent自报核验器",
    "scene-local-014": "多模态生成评测台",
    "scene-local-054": "视频节点路由评测台",
    "scene-local-018": "模型基准成绩册",
    "scene-local-059": "模型热评审工具箱",
    "a-372": "AI应用评测台",
    "scene-local-053": "H3推理性能实验台",
    "scene-local-012": "RTL验证台",
    "scene-local-015": "具身控制试验场",
    "scene-local-055": "会议转写评测台",
    "scene-local-013": "Agent长任务试验台",
    "scene-local-001": "指令遵循检验器",
    "scene-local-002": "数学推理评测台",
    "scene-local-060": "模型服务稳定性检测器",
    "scene-local-004": "信息抽取评测台",
    "scene-local-003": "长会话记忆评测台",
    "scene-local-052": "上下文图回放验证台",
}


class KnowledgeBPackagesTests(unittest.TestCase):
    def test_frozen_identity_and_core_skill_contract(self):
        skill_refs = set()
        for catalog_id, name in NAMES.items():
            with self.subTest(catalog_id=catalog_id):
                package = CORE / "catalog" / "inspiration" / catalog_id
                document = json.loads((package / "catalog.json").read_text())
                entry = document["entry"]
                descriptor = yamlish.loads((package / "skill.yaml").read_text())
                self.assertEqual(document["schema_version"], 1)
                self.assertEqual(entry["id"], catalog_id)
                self.assertEqual(entry["name"], name)
                self.assertEqual(entry["market_category"], "知识工作")
                self.assertEqual(entry["skill_ref"], descriptor["name"])
                self.assertNotIn(entry["skill_ref"], skill_refs)
                skill_refs.add(entry["skill_ref"])
                self.assertEqual(Skills.validate(descriptor, (package / "SKILL.md").read_text()), [])
                self.assertTrue(list((package / "scripts").glob("*.py")))
                self.assertTrue(list((package / "tests").glob("test_*.py")))

    def test_missing_demo_evidence_cannot_be_published(self):
        for catalog_id in NAMES:
            with self.subTest(catalog_id=catalog_id):
                package = CORE / "catalog" / "inspiration" / catalog_id
                document = json.loads((package / "catalog.json").read_text())
                evidence = document["evidence"]
                self.assertIs(type(evidence["verified"]), bool)
                self.assertIs(type(evidence["license_verified"]), bool)
                self.assertTrue(evidence["acceptance_result"].strip())
                if document["fixture"] is None or document["media"] is None or not evidence["run_id"]:
                    self.assertNotIn(document["entry"]["publish_state"], ("published", "demo_verified"))
                    self.assertFalse(evidence["verified"])
                if document["entry"]["publish_state"] == "published":
                    self.assertTrue(evidence["verified"])
                    self.assertTrue(evidence["license_verified"])
                self.assertFalse(any(path.is_symlink() for path in package.rglob("*")))


if __name__ == "__main__":
    unittest.main()
