# 校验 b-030 剪辑方案：时间线与手算期望一致，坏段与切断原话会被拒绝，可选完整 verify 与 render；
# 逐段预裁、线程数上限、失败不留成品这几条用假 ffmpeg 校验，没装 ffmpeg 也跑。
# 运行：uv run --project core pytest -q --import-mode=importlib core/catalog/inspiration/b-030/tests
# 依赖：ffmpeg 与 ffprobe；完整 verify 需要 Pillow 和中文字体，缺失时跳过。
import copy
import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("rough_cut", ROOT / "scripts/rough_cut.py")
cut = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cut)
PLAN = json.loads((ROOT / "fixtures/edit-plan.json").read_text(encoding="utf-8"))
EXPECTED = json.loads((ROOT / "fixtures/expected.json").read_text(encoding="utf-8"))
BASE = ROOT / "fixtures"


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg unavailable")
class RoughCutTest(unittest.TestCase):
    def test_timeline_matches_expected(self):
        timeline = cut.build_timeline(PLAN, BASE)
        self.assertEqual(timeline["problems"], [])
        self.assertAlmostEqual(timeline["duration"], EXPECTED["duration"], places=3)
        self.assertEqual([s["start"] for s in timeline["segments"]], EXPECTED["starts"])
        crops = {s["source"]: s["crop"] for s in timeline["segments"] if s["crop"]}
        self.assertEqual(crops, EXPECTED["crops"])
        speech = [w for s in timeline["segments"] for w in s["speech"]]
        self.assertEqual(len(speech), len(EXPECTED["speech_program"]))
        for got, want in zip(speech, EXPECTED["speech_program"]):
            self.assertAlmostEqual(got[0], want[0], delta=EXPECTED["speech_tolerance"])
            self.assertAlmostEqual(got[1], want[1], delta=EXPECTED["speech_tolerance"])

    def test_cut_list_and_edl_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            cut.write_plan(cut.build_timeline(PLAN, BASE), Path(tmp))
            rows = (Path(tmp) / "cut-list.csv").read_text(encoding="utf-8-sig").splitlines()
            self.assertEqual(len(rows), 9)
            edl = (Path(tmp) / "edit.edl").read_text(encoding="utf-8")
            self.assertIn("00:00:30:21 00:00:39:06", edl)

    def test_rejects_cutting_speech(self):
        plan = copy.deepcopy(PLAN)
        plan["segments"][3]["out"] = 4.0
        self.assertTrue(any("cuts speech" in p for p in cut.build_timeline(plan, BASE)["problems"]))

    def test_rejects_bad_range(self):
        plan = copy.deepcopy(PLAN)
        plan["segments"][1]["in"] = 0.5
        self.assertTrue(any("bad range" in p for p in cut.build_timeline(plan, BASE)["problems"]))

    def test_rejects_overlong_cut(self):
        plan = copy.deepcopy(PLAN)
        plan["max_duration"] = 30
        self.assertTrue(any("exceeds" in p for p in cut.build_timeline(plan, BASE)["problems"]))

    def test_recorded_verify_passed(self):
        result = json.loads((ROOT / "references/local-run/verify-stdout.json").read_text(encoding="utf-8"))
        self.assertTrue(result["pass"])
        self.assertAlmostEqual(result["bgm_duck_db"], result["expected_duck_db"], delta=2)

    def font_or_skip(self):
        font = next((f for f in cut.FONTS if Path(f).is_file()), None)
        try:
            import PIL  # noqa: F401
        except ImportError:
            self.skipTest("Pillow unavailable")
        if not font:
            self.skipTest("CJK font unavailable")
        return font

    def test_full_verify(self):
        font = self.font_or_skip()
        with tempfile.TemporaryDirectory() as tmp:
            result = cut.verify(PLAN, cut.build_timeline(PLAN, BASE), BASE, Path(tmp), font)
        self.assertTrue(result["pass"], result["checks"])

    def test_render_graph_has_one_audio_output(self):
        # The BGM stem is only for verify. Left in the render graph it is an unconnected output, ffmpeg refuses the
        # graph, and a hand-patched graph adds it to the file as a default track without the kept speech.
        font = self.font_or_skip()
        timeline = cut.build_timeline(PLAN, BASE)
        with tempfile.TemporaryDirectory() as tmp:
            parts = cut.precut(timeline, PLAN["canvas"], BASE, Path(tmp))
            _, verify_graph, _ = cut.build_graph(PLAN, timeline, parts, BASE, Path(tmp), font, stem=True)
            inputs, graph, _ = cut.build_graph(PLAN, timeline, parts, BASE, Path(tmp), font)
            self.assertIn("[bgmstem]", verify_graph)
            self.assertNotIn("[bgmstem]", graph)
            proc = cut.subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", *inputs, "-filter_complex", graph,
                                       "-map", "[vout]", "-map", "[aout]", "-t", "1", "-f", "null", "-"],
                                      capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr[-1000:])

    def test_render_writes_one_checked_file(self):
        font = self.font_or_skip()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "cut.mp4"
            info = cut.render(PLAN, cut.build_timeline(PLAN, BASE), BASE, font, out)
            self.assertEqual(sorted(x.name for x in Path(tmp).iterdir()), ["cut.mp4"])
            self.assertAlmostEqual(cut.probe(out)["duration"], EXPECTED["duration"], delta=0.2)
        self.assertEqual(info["audio_streams"], 1)
        self.assertEqual((info["width"], info["height"]), (PLAN["canvas"]["width"], PLAN["canvas"]["height"]))


def inputs_of(cmd):
    """(options given for this input, input path) for every -i of an ffmpeg command."""
    found, since = [], 0
    for n, word in enumerate(cmd):
        if word == "-i":
            found.append((cmd[since:n], cmd[n + 1]))
            since = n + 2
    return found


class ResourceUseTest(unittest.TestCase):
    """A host with many cores must not make ffmpeg open more threads or decoders than the plan needs.
    These tests replace ffmpeg with a recorder, so they run without it."""

    SEGMENTS = [{"index": 0, "source": "a.mp4", "in": 2.0, "duration": 5.0, "crop": [608, 1080, 656, 0], "has_audio": True, "speech": []},
                {"index": 1, "source": "b.mp4", "in": 0.0, "duration": 3.5, "crop": None, "has_audio": False, "speech": []},
                {"index": 2, "source": "c.mp4", "in": 1.0, "duration": 4.0, "crop": None, "has_audio": True, "speech": [[9.0, 11.0]]}]

    def test_precut_decodes_one_source_at_a_time_with_capped_threads(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cut, "run", calls.append):
            listing = cut.precut({"segments": self.SEGMENTS}, PLAN["canvas"], Path("/src"), Path(tmp))
            listed = listing.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(calls), 3)
        self.assertEqual(listed, [f"file '{tmp}/seg{n}.mkv'" for n in range(3)])
        for cmd, seg in zip(calls, self.SEGMENTS):
            sources = [(opts, path) for opts, path in inputs_of(cmd) if path.startswith("/src/")]
            self.assertEqual([path for _, path in sources], [f"/src/{seg['source']}"])
            opts = sources[0][0]
            self.assertEqual(opts[opts.index("-threads") + 1], cut.THREADS)  # decoder
            self.assertEqual((opts[opts.index("-ss") + 1], opts[opts.index("-t") + 1]), (str(seg["in"]), str(seg["duration"])))
            self.assertEqual(cmd[cmd.index("-filter_threads") + 1], cut.THREADS)
            self.assertEqual(cmd[cmd.index("-filter_complex_threads") + 1], cut.THREADS)
            encoder = cmd[cmd.index("-c:v"):]
            self.assertEqual(encoder[encoder.index("-threads") + 1], cut.THREADS)
        self.assertIn("volume=0.35", " ".join(calls[0]))
        self.assertIn("anullsrc=r=48000:cl=stereo,atrim=0:3.5[a]", calls[1][calls[1].index("-filter_complex") + 1])
        self.assertNotIn("lavfi", calls[1])  # a lavfi input runs its own filter graph with default threads
        self.assertIn("volume=1.0", " ".join(calls[2]))

    def render_with(self, fake_run, audio_streams=1):
        """Run render with ffmpeg replaced by fake_run; returns (files left in the output folder, result or error)."""
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "成片.mp4"
            with mock.patch.object(cut, "precut", lambda *a: Path(tmp) / "segments.txt"), \
                    mock.patch.object(cut, "build_graph", lambda *a, **k: (["-i", "x"], "graph", [])), \
                    mock.patch.object(cut, "run", fake_run), \
                    mock.patch.object(cut, "probe", lambda path: {"audio_streams": audio_streams}):
                try:
                    result = cut.render(PLAN, {"segments": []}, BASE, "font", out)
                except RuntimeError as exc:
                    result = exc
            return sorted(x.name for x in Path(tmp).iterdir()), result

    def test_failed_render_leaves_no_file(self):
        def killed(cmd):
            Path(cmd[-1]).write_bytes(b"")  # ffmpeg creates the output before it dies
            raise RuntimeError("ffmpeg was killed")
        left, result = self.render_with(killed)
        self.assertEqual(left, [])
        self.assertIsInstance(result, RuntimeError)

    def test_render_with_wrong_audio_tracks_leaves_no_file(self):
        left, result = self.render_with(lambda cmd: Path(cmd[-1]).write_bytes(b"video"), audio_streams=2)
        self.assertEqual(left, [])
        self.assertIn("2 audio streams", str(result))

    def test_finished_render_appears_only_under_the_requested_name(self):
        seen = []
        def encode(cmd):
            seen.append(cmd)
            Path(cmd[-1]).write_bytes(b"video")
        left, result = self.render_with(encode)
        self.assertEqual(left, ["成片.mp4"])
        self.assertEqual(result, {"audio_streams": 1})
        self.assertNotEqual(Path(seen[0][-1]).name, "成片.mp4")
        self.assertEqual(Path(seen[0][-1]).suffix, ".mp4")  # ffmpeg picks the container from the suffix

    def test_killed_command_is_reported_as_such(self):
        with self.assertRaises(RuntimeError) as caught:
            cut.run(["sh", "-c", "echo out of luck >&2; kill -9 $$"])
        self.assertIn("was killed", str(caught.exception))
        self.assertIn("memory limit", str(caught.exception))

    def test_failed_command_carries_its_own_error_text(self):
        with self.assertRaises(RuntimeError) as caught:
            cut.run(["sh", "-c", "echo Resource temporarily unavailable >&2; exit 1"])
        self.assertIn("Resource temporarily unavailable", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
