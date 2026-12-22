"""Keep life/entertainment packages on the frozen v1 contract and behind their real publication gate."""

import hashlib
import json
import unittest
from pathlib import Path

from pam.base import yamlish
from pam.tools.skills.skills import Skills
from inspiration_state import assert_state_consistent, states
import pytest

# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)


ROOT = Path(__file__).resolve().parents[1] / "catalog" / "inspiration"
NAMES = {
    "scope-mika": "Mika手机助理", "scope-smzdm": "值得买比价助手",
    "a-124": "外卖点餐助手", "a-054": "淘宝选购助手",
    "scope-12306": "火车票预订助手", "b-066": "租车比价助手",
    "b-125": "家电排障顾问", "b-127": "习惯打卡管家",
    "scene-video-engineer-rest": "职场休息顾问", "a-352": "体检趋势分析师",
    "b-258": "睡前故事屋",
}
# 包只升不降，分组按包当前的 publish_state 取，不写死哪项是哪个状态（证据是否对得上由 assert_state_consistent 查）。
STATE = states(ROOT, NAMES)
# Real Familiar run accepted through inspiration.demo.verify, with an actual-run recording of that session.
PUBLISHED = {i for i, s in STATE.items() if s == "published"}
# Materials verified with two real local runs; still waiting for a same-version Familiar run and recording.
READY = {i for i, s in STATE.items() if s == "package_ready"}
# Coordinator kept these as illustrative showcases on main until a real Familiar recording replaces them.
SHOWCASE = {i for i, s in STATE.items() if s == "showcase"}
# 契约：已核验真实运行的状态；其余状态都不能声称跑过
VERIFIED = {i for i, s in STATE.items() if s in ("demo_verified", "published")}
# 下线（用户 11-06 从配置关掉）：不进公开目录、不可跑，证据保留原样，不参与「不得声称跑过」的检查
RETIRED = {i for i, s in STATE.items() if s == "retired"}
# 契约：loader 公开入口和可跑演示入口接受的状态（见 Catalog.get / get_for_run）
PUBLIC = {i for i, s in STATE.items() if s in ("showcase", "published")}
RUNNABLE = {i for i, s in STATE.items() if s in ("package_ready", "demo_verified")}
# User decision 2026-11-04: accounts, suppliers and devices wait (b-258 multimodal is a showcase on main).
ON_HOLD = {"a-124", "a-054", "b-066", "scope-12306", "scope-mika"}


def load(catalog_id):
    return json.loads((ROOT / catalog_id / "catalog.json").read_text())


class LifeCatalogTests(unittest.TestCase):
    def test_frozen_contract_for_every_package(self):
        for catalog_id, name in NAMES.items():
            with self.subTest(catalog_id=catalog_id):
                package = ROOT / catalog_id
                document = load(catalog_id)
                self.assertEqual(document["schema_version"], 1)
                entry = document["entry"]
                self.assertEqual(entry["id"], catalog_id)
                self.assertEqual(entry["name"], name)
                self.assertEqual(entry["market_category"], "娱乐" if catalog_id == "b-258" else "生活健康")
                self.assertNotIn("publish_state", document)
                for field in ("summary", "icon", "version", "skill_ref"):
                    self.assertTrue(entry[field].strip())
                self.assertIsInstance(entry["tags"], list)
                self.assertTrue(entry["source"])
                prerequisite_ids = set()
                for prerequisite in document["prerequisites"]:
                    self.assertNotIn(prerequisite["id"], prerequisite_ids)
                    prerequisite_ids.add(prerequisite["id"])
                    self.assertIn(prerequisite["type"], ("runtime", "material", "connection", "device"))
                    self.assertIsInstance(prerequisite["required"], bool)
                    self.assertTrue(prerequisite["description"].strip())
                    self.assertTrue(prerequisite["setup"].strip())
                descriptor = yamlish.loads((package / "skill.yaml").read_text())
                self.assertEqual(entry["skill_ref"], descriptor["name"])
                self.assertEqual(Skills.validate(descriptor, (package / "SKILL.md").read_text()), [])
                self.assertFalse(any(path.is_symlink() for path in package.rglob("*")))
                for path in package.rglob("*"):
                    if path.is_file() and path.suffix in (".json", ".md", ".py", ".yaml"):
                        text = path.read_text()
                        self.assertNotIn("/Users/", text, str(path))
                        self.assertNotIn("file://", text, str(path))

    def test_published_packages_carry_a_real_run_and_recording(self):
        for catalog_id in PUBLISHED:
            with self.subTest(catalog_id=catalog_id):
                package = ROOT / catalog_id
                document = assert_state_consistent(package)
                evidence, media = document["evidence"], document["media"]
                self.assertTrue(evidence["run_id"].startswith("insrun_"))
                self.assertIs(evidence["verified"], True)
                self.assertIs(evidence["license_verified"], True)
                self.assertEqual(media["recording_kind"], "actual_run")
                self.assertEqual(media["run_id"], evidence["run_id"])
                self.assertIs(media["public"], True)
                run = json.loads((package / "runs" / "run.json").read_text())
                self.assertEqual(run["run_id"], evidence["run_id"])
                self.assertEqual(run["status"], "succeeded")
                self.assertEqual(run["acceptance_result"], evidence["acceptance_result"])
                self.assertEqual(run["receipt"]["model"], "qwen3.8-flash-next-gyro-gyro-s")
                self.assertTrue(run["outputs"])
                for output in run["outputs"]:
                    data = (package / "runs" / output["file"]).read_bytes()
                    self.assertEqual(hashlib.sha256(data).hexdigest(), output["sha256"])
                recording = json.loads((package / "media" / "recording.json").read_text())
                self.assertEqual(recording["run_id"], evidence["run_id"])
                for name, digest in recording["sha256"].items():
                    self.assertEqual(hashlib.sha256((package / "media" / name).read_bytes()).hexdigest(), digest)
                self.assertLessEqual((package / "media" / "demo.gif").stat().st_size, 2_000_000)

    def test_no_package_claims_a_familiar_run_or_recording(self):
        for catalog_id in set(NAMES) - VERIFIED - RETIRED:
            with self.subTest(catalog_id=catalog_id, state=STATE[catalog_id]):
                document = load(catalog_id)
                if catalog_id in SHOWCASE:
                    # 示意录屏不能冒充实跑
                    self.assertEqual(document["media"]["recording_kind"], "illustrative")
                    self.assertIsNone(document["media"]["run_id"])
                else:
                    # 未实跑也非 showcase：不能挂任何录屏
                    self.assertIsNone(document["media"])
                self.assertIsNone(document["evidence"]["run_id"])
                self.assertIs(document["evidence"]["verified"], False)
                self.assertTrue(document["evidence"]["acceptance_result"].strip())
                self.assertTrue(document["blockers"])

    def test_ready_packages_ship_real_public_fixtures(self):
        for catalog_id in READY:
            with self.subTest(catalog_id=catalog_id):
                package = ROOT / catalog_id
                document = load(catalog_id)
                self.assertIs(document["evidence"]["license_verified"], True)
                fixture = document["fixture"]
                for field in ("id", "version", "prompt", "acceptance"):
                    self.assertTrue(fixture[field].strip())
                self.assertTrue(fixture["expected"])
                self.assertTrue(fixture["restrictions"])
                materials = {p["id"]: p for p in document["prerequisites"] if p["type"] == "material"}
                for item in fixture["files"]:
                    path = package / item["path"]
                    self.assertTrue(path.is_file() and not path.is_symlink(), item["path"])
                    self.assertGreater(path.stat().st_size, 0, item["path"])
                    self.assertIs(item["public"], True)
                    self.assertIn(item["prerequisite_id"], materials)
                    accepts = materials[item["prerequisite_id"]].get("accepts")
                    if accepts:
                        self.assertIn(path.suffix.lower(), accepts, item["path"])
                self.assertTrue((package / "references" / "provenance.md").is_file())

    def test_ready_package_run_records_match_fixture_hashes(self):
        for catalog_id in READY:
            with self.subTest(catalog_id=catalog_id):
                package = ROOT / catalog_id
                runs = sorted((package / "examples" / "demo" / "runs").glob("*.json"))
                self.assertGreaterEqual(len(runs), 2, "demo and generalization runs are both required")
                text = "".join(run.read_text() for run in runs)
                recorded = [item for item in load(catalog_id)["fixture"]["files"]
                            if hashlib.sha256((package / item["path"]).read_bytes()).hexdigest()[:12] in text]
                # Reference-only files (needs notes, wireframes) are not adapter inputs, but at least one real input must be pinned.
                self.assertTrue(recorded, "no fixture file hash is pinned by a run record")

    def test_every_package_state_matches_its_evidence(self):
        for catalog_id in NAMES:
            with self.subTest(catalog_id=catalog_id, state=STATE[catalog_id]):
                assert_state_consistent(ROOT / catalog_id)

    def test_held_packages_record_why_they_wait(self):
        # 只升不降：暂缓包可能已经升级，这里不断言它们仍是 blocked；只要还挂着 hold 记录就必须是 pending 且写明原因
        for catalog_id in ON_HOLD & set(NAMES):
            with self.subTest(catalog_id=catalog_id, state=STATE[catalog_id]):
                document = load(catalog_id)
                if "hold" in document:
                    self.assertEqual(document["hold"]["state"], "pending")
                    self.assertTrue(document["hold"]["reason"].strip())

    def test_core_loader_gate(self):
        try:
            from pam.feeds.inspiration_catalog import Catalog
        except ImportError:
            self.skipTest("Core loader is not available on this branch")
        catalog = Catalog(ROOT)
        for catalog_id in NAMES:
            with self.subTest(catalog_id=catalog_id):
                self.assertEqual(Catalog.validate(ROOT / catalog_id), [])
                if catalog_id in PUBLIC:
                    self.assertEqual(catalog.get(catalog_id)["entry"]["id"], catalog_id)
                    continue
                with self.assertRaises(KeyError):
                    catalog.get(catalog_id)
                if catalog_id in RUNNABLE:
                    self.assertEqual(catalog.get_for_run(catalog_id)["entry"]["id"], catalog_id)
                else:
                    with self.assertRaises(KeyError):
                        catalog.get_for_run(catalog_id)


if __name__ == "__main__":
    unittest.main()
