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
ROOT = Path(__file__).parents[1] / "catalog/inspiration/b-192"


class FeishuPackageContract(unittest.TestCase):
    def test_required_package_records_and_scope(self):
        catalog = json.loads((ROOT / "catalog.json").read_text())
        contract = json.loads((ROOT / "references/work-contract.json").read_text())
        self.assertEqual(catalog["entry"]["id"], "b-192")
        self.assertEqual(catalog["entry"]["publish_state"], "blocked")
        self.assertEqual(contract["fixture"]["status"], "blocked")
        self.assertFalse(contract["fixture"]["files"])
        self.assertIn("Lark 连接", " ".join(contract["familiar_run"]["blockers"]))

    def test_skill_validates_and_script_is_syntax_loadable(self):
        from pam.base import yamlish
        from pam.tools.skills.skills import Skills
        descriptor = yamlish.loads((ROOT / "skill.yaml").read_text())
        markdown = (ROOT / "SKILL.md").read_text()
        self.assertEqual(Skills.validate(descriptor, markdown), [])
        spec = importlib.util.spec_from_file_location("feishu_adapter", ROOT / "scripts/run.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(callable(module.prepare))
        self.assertTrue(callable(module.normalize))

    def test_scope_and_export_inputs_change_outputs(self):
        spec = importlib.util.spec_from_file_location("feishu_adapter_inputs", ROOT / "scripts/run.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        scope = {
            "identity": "user",
            "chat_ids": ["oc_authorized_test"],
            "start": "2026-11-01T00:00:00+08:00",
            "end": "2026-11-02T00:00:00+08:00",
            "query": "planning",
        }
        changed_scope = {**scope, "query": "budget"}
        self.assertNotEqual(module.prepare(scope), module.prepare(changed_scope))
        row = {
            "message_id": "om_test_1",
            "chat_id": "oc_authorized_test",
            "create_time": "2026-11-01T09:00:00+08:00",
            "sender": "test-user",
            "content": "Planning starts Monday",
        }
        first = module.normalize({"data": {"items": [row], "has_more": False}}, scope)
        changed_export = module.normalize({"data": {"items": [{**row, "content": "Planning starts Tuesday"}], "has_more": False}}, scope)
        self.assertNotEqual(first["messages"][0]["content"], changed_export["messages"][0]["content"])


if __name__ == "__main__":
    unittest.main()
