# 校验 extra-remotion fixture：独立期望、已记录的渲染结果，以及可选的真实重渲。
# 运行：uv run --project core pytest -q --import-mode=importlib core/catalog/inspiration/extra-remotion/tests
# 依赖：Python 3；设置 PAM_REMOTION_RENDER=1 且有 npx、ffprobe 时会真实渲染一次。
import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


prepare = load("prepare_chart_data")
render = load("render_project")
inspect = load("inspect_project")
EXPECTED = json.loads((ROOT / "fixtures/expected.json").read_text(encoding="utf-8"))
VARIANTS = ["running-2026", "running-2026-dec-edit"]


class RemotionFixtureTest(unittest.TestCase):
    def test_prepare_matches_hand_computed_expectation(self):
        for v in VARIANTS:
            result = prepare.prepare(ROOT / f"fixtures/data/{v}.csv", "月份", "跑量(km)", "数据：个人跑表记录（虚构）", "km")
            self.assertEqual(result["total"], EXPECTED[v]["total"])
            self.assertEqual(result["leader"], EXPECTED[v]["leader"])
            self.assertEqual([r["name"] for r in result["CHART_DATA"]], EXPECTED[v]["ranking"])
            self.assertEqual(result["summary"], EXPECTED[v]["summary"])

    def test_props_keep_csv_order_for_entry_sequence(self):
        result = prepare.prepare(ROOT / "fixtures/data/running-2026.csv", "月份", "跑量(km)", "src", "km")
        props = prepare.props(result, "t", "s", "src")
        self.assertEqual([r["name"] for r in props["rows"]], [f"{i}月" for i in range(1, 13)])
        self.assertEqual(props["timing"]["titleFrames"] + 12 * props["timing"]["stepFrames"] + props["timing"]["holdFrames"],
                         EXPECTED["running-2026"]["frames"])

    def test_fixture_project_is_detected_and_pinned(self):
        result = inspect.inspect(ROOT / "fixtures/remotion-project")
        self.assertEqual(result["status"], "remotion_project_detected")
        self.assertEqual(result["remotion_dependencies"]["remotion"], "4.0.540")
        self.assertIn("package-lock.json", result["lockfiles"])

    def test_recorded_renders_pass_checks(self):
        for v in VARIANTS:
            raw = json.loads((ROOT / f"references/local-run/{v}.ffprobe.json").read_text(encoding="utf-8"))
            stream = raw["streams"][0]
            probe = {"codec": stream["codec_name"], "width": stream["width"], "height": stream["height"],
                     "fps": stream["r_frame_rate"], "frames": int(stream["nb_frames"]), "duration": float(raw["format"]["duration"])}
            props = json.loads((ROOT / f"references/local-run/{v}.props.json").read_text(encoding="utf-8"))
            self.assertTrue(render.check(probe, props, EXPECTED[v])["pass"])
            self.assertTrue((ROOT / f"references/local-run/{v}.mp4").is_file())

    def test_check_rejects_short_video(self):
        props = json.loads((ROOT / "references/local-run/running-2026.props.json").read_text(encoding="utf-8"))
        probe = {"codec": "h264", "width": 540, "height": 960, "fps": "30/1", "frames": 300, "duration": 10.0}
        self.assertFalse(render.check(probe, props, EXPECTED["running-2026"])["pass"])

    @unittest.skipUnless(os.environ.get("PAM_REMOTION_RENDER") == "1" and shutil.which("npx") and shutil.which("ffprobe"),
                         "set PAM_REMOTION_RENDER=1 to run a real Remotion render")
    def test_live_render(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = render.render(ROOT / "fixtures/remotion-project", ROOT / "references/local-run/running-2026.props.json",
                                   Path(tmp) / "out.mp4")
            props = json.loads((ROOT / "references/local-run/running-2026.props.json").read_text(encoding="utf-8"))
            self.assertTrue(render.check(result["probe"], props, EXPECTED["running-2026"])["pass"])


if __name__ == "__main__":
    unittest.main()
