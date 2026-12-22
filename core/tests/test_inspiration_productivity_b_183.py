import importlib.util
import json
import shutil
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
ROOT = Path(__file__).parents[1] / "catalog/inspiration/b-183"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


from inspiration_state import assert_state_consistent
class ProjectTrackerPackageContract(unittest.TestCase):
    def test_catalog_validates_with_fixture_and_evidence(self):
        from pam.feeds.inspiration_catalog import Catalog
        self.assertEqual(Catalog.validate(ROOT), [])
        catalog = json.loads((ROOT / "catalog.json").read_text())
        self.assertEqual(catalog["entry"]["id"], "b-183")
        fixture = catalog["fixture"]
        material_ids = {p["id"] for p in catalog["prerequisites"] if p["type"] == "material"}
        self.assertEqual(len(fixture["files"]), 3)
        for item in fixture["files"]:
            self.assertIn(item["prerequisite_id"], material_ids)
            self.assertTrue((ROOT / item["path"]).is_file())
            self.assertTrue(item["public"])
        self.assertTrue(catalog["evidence"]["license_verified"])
        self.assertNotIn("unknown", [s["license"].casefold() for s in catalog["entry"]["source"]])
        state = catalog["entry"]["publish_state"]
        assert_state_consistent(ROOT)
        if state in ("package_ready", "published"):
            self.assertTrue(catalog["evidence"]["verified"])
            self.assertTrue(catalog["evidence"]["run_id"])
            self.assertEqual(catalog["media"]["run_id"], catalog["evidence"]["run_id"])
            receipt = json.loads((ROOT / "evidence/demo-run/receipt.json").read_text())
            self.assertEqual(receipt["run_id"], catalog["evidence"]["run_id"])
            self.assertEqual(receipt["acceptance_exit"], 0)
        else:
            self.assertEqual(state, "blocked")

    def test_skill_validation_and_graph_validator_exist(self):
        from pam.base import yamlish
        from pam.tools.skills.skills import Skills
        self.assertEqual(Skills.validate(yamlish.loads((ROOT / "skill.yaml").read_text()), (ROOT / "SKILL.md").read_text()), [])
        module = load("project_tracker", ROOT / "scripts/run.py")
        self.assertTrue(callable(module.check))
        self.assertTrue(callable(module.digest))

    def test_task_dependencies_change_graph_and_cycles_are_rejected(self):
        module = load("project_tracker_inputs", ROOT / "scripts/run.py")
        state = {
            "tasks": [
                {"id": "task-a", "title": "A", "source": "input row 1", "status": "todo", "depends_on": []},
                {"id": "task-b", "title": "B", "source": "input row 2", "status": "todo", "depends_on": ["task-a"]},
            ],
            "events": [],
        }
        graph = module.check(state)
        self.assertEqual(graph["task-b"]["depends_on"], ["task-a"])
        cyclic = {
            "tasks": [
                {"id": "task-a", "source": "input row 1", "status": "todo", "depends_on": ["task-b"]},
                {"id": "task-b", "source": "input row 2", "status": "todo", "depends_on": ["task-a"]},
            ],
            "events": [],
        }
        with self.assertRaisesRegex(ValueError, "dependency cycle"):
            module.check(cyclic)

    def test_accept_distinguishes_correct_and_wrong_outputs(self):
        run = ROOT / "scripts/run.py"
        accept = ROOT / "scripts/accept.py"
        with tempfile.TemporaryDirectory() as temp:
            good = Path(temp) / "good"
            good.mkdir()
            rows = [("T01", "需求冻结评审", "周敏", "2026-11-20", "done", []),
                    ("T02", "积分规则技术方案", "陈立", "2026-11-24", "in_progress", ["T01"]),
                    ("T03", "UI 设计稿定稿", "林夏", "2026-11-25", "todo", ["T01"]),
                    ("T04", "接口联调", "陈立", "2026-12-02", "todo", ["T02", "T03"]),
                    ("T05", "支付回调改造", "王强", "2026-11-28", "in_progress", ["T02"]),
                    ("T06", "前端积分页面开发", "林夏", "2026-12-01", "todo", ["T03"]),
                    ("T07", "压测方案", "赵一鸣", "2026-12-05", "todo", []),
                    ("T08", "数据迁移脚本", "未明确", "2026-12-06", "todo", ["T02"]),
                    ("T09", "压测环境准备", "赵一鸣", "2026-12-04", "todo", []),
                    ("T10", "灰度发布", "周敏", "未明确", "todo", ["T04", "T05", "T06"])]
            tasks = [{"id": i, "title": t, "owner": o, "due": d, "status": s, "depends_on": dep, "source": f"tasks.csv 第{n}行"}
                     for n, (i, t, o, d, s, dep) in enumerate(rows, start=1)]
            issues = [{"type": "duplicate", "task_ids": ["T11", "T04"], "source": "tasks.csv 第11行", "detail": "重复"},
                      {"type": "unknown_dependency", "task_ids": ["T10", "T99"], "source": "tasks.csv 第10行", "detail": "无T99"},
                      {"type": "dependency_cycle", "task_ids": ["T07", "T09"], "source": "tasks.csv 第7、9行", "detail": "环"},
                      {"type": "missing_field", "task_ids": ["T08"], "source": "tasks.csv 第8行", "detail": "owner"},
                      {"type": "missing_field", "task_ids": ["T10"], "source": "tasks.csv 第10行", "detail": "due"},
                      {"type": "status_conflict", "task_ids": ["T05"], "source": "F2-1 F3-1", "detail": "冲突"},
                      {"type": "unknown_task", "task_ids": ["T13"], "source": "F4-1", "detail": "无T13"}]
            state = good / "project-state.json"
            state.write_text(json.dumps({"tasks": tasks, "events": [], "issues": issues}, ensure_ascii=False))
            for tid, status, fid in (("T03", "done", "F1-2"), ("T06", "in_progress", "F1-3")):
                subprocess.run([sys.executable, "-I", str(run), str(state), "set-status", tid, status,
                                "--source", f"status-feedback.md {fid}", "--note", "fixture"], check=True, capture_output=True)
            report = subprocess.run([sys.executable, "-I", str(run), str(state), "report"], check=True, capture_output=True, text=True).stdout
            (good / "progress-report.md").write_text(report + "\n问题：T11 重复，T99 不存在，T07 与 T09 成环，T05 F2-1/F3-1 冲突，T13 不存在\n")
            ok = subprocess.run([sys.executable, "-I", str(accept), "--outputs", str(good)], capture_output=True, text=True)
            self.assertEqual(ok.returncode, 0, ok.stdout)
            bad = Path(temp) / "bad"
            shutil.copytree(good, bad)
            subprocess.run([sys.executable, "-I", str(run), str(bad / "project-state.json"), "set-status", "T05", "done",
                            "--source", "status-feedback.md F2-1", "--note", "conflict ignored"], check=True, capture_output=True)
            wrong = subprocess.run([sys.executable, "-I", str(accept), "--outputs", str(bad)], capture_output=True, text=True)
            self.assertEqual(wrong.returncode, 1)
            self.assertIn("[FAIL] T05 status", wrong.stdout)


if __name__ == "__main__":
    unittest.main()
