#!/usr/bin/env python3
# Test package audit boundaries with temporary algorithm-only pixel arrays, not demo media.
# Run: python3 -I tests/test_compare_media.py --result tests/local-checks.json
# Needs Python, Pillow and the repository's skill validator. No model calls or generated video.
import argparse
from datetime import datetime, timezone
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
PACKAGE = Path(__file__).resolve().parents[1]
SCRIPT = PACKAGE / "scripts/compare_media.py"
spec = importlib.util.spec_from_file_location("compare_media_014", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class AuditBoundaries(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="algorithm-only-", dir=PACKAGE / "tests")
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        from PIL import Image
        self.image = Image
        self.image.new("RGB", (2, 1), (10, 10, 10)).save(self.root / "original.png")
        self.image.new("L", (2, 1), 0).save(self.root / "protected.png")
        for name, pixels in (("protected.png", [255, 0]), ("edit.png", [0, 255])):
            im = self.image.new("L", (2, 1))
            im.putdata(pixels)
            im.save(self.root / name)
        (self.root / "execution.txt").write_text("Algorithm boundary test execution only. Not a model response or Familiar run.", encoding="utf-8")
        self.criteria = {"dimensions": [{"id": "edit", "definition": "Boundary assertion only, not a generation quality standard"}],
                         "protection": {"metric": module.METRIC, "channel_delta": 0, "max_fraction": 0,
                            "source_input": 0, "standard_basis": "Unit-test exact-pixel criterion only",
                            "protected_mask": self.ref("protected.png"), "edit_mask": self.ref("edit.png")}}
        self.task = {"task_id": "boundary-only", "version": "1", "kind": "image_edit", "prompt": "Pixel-array algorithm boundary only",
                     "inputs": [dict(self.ref("original.png"), version="1")], "criteria": self.criteria,
                     "candidates": [self.candidate("a"), self.candidate("b")]}

    def ref(self, name):
        return {"path": name, "sha256": module.digest(self.root / name)}

    def candidate(self, name):
        return {"id": name, "status": "succeeded", "model": "algorithm-test-only", "model_version": "1",
                "config": {}, "output": self.ref("original.png"), "execution_evidence": self.ref("execution.txt"),
                "elapsed_seconds": 0, "usage": {"unknown_reason": "No model invoked in algorithm test"}}

    def review(self):
        return {"output_sha256": self.ref("original.png")["sha256"], "reviewer": "unit-test-only",
                "reviewed_at": "unit-test-only", "evidence": self.ref("execution.txt"),
                "dimensions": [{"id": "edit", "verdict": "pass", "evidence": "Unit-test boundary assertion only"}], "issues": []}

    def save(self):
        target = self.root / "task.json"
        target.write_text(json.dumps(self.task), encoding="utf-8")
        return target

    def test_missing_output_is_failed_and_denominator_kept(self):
        self.task["candidates"][0].pop("output")
        report = module.audit(self.save())
        self.assertEqual(report["summary"], {"expected": 2, "passed": 0, "failed": 1, "pending": 1})
        self.assertEqual(report["candidates"][0]["status"], "failed")
        self.assertIsNone(report["run_id"])
        self.assertEqual(report["publish_state"], "blocked")

    def test_success_logs_cannot_replace_missing_real_output(self):
        self.task["candidates"][0]["output"] = {"path": "missing.png", "sha256": "0" * 64}
        report = module.audit(self.save())
        self.assertEqual(report["candidates"][0]["status"], "failed")
        self.assertIn("missing", report["candidates"][0]["problems"][0])

    def test_hash_mismatch_fails(self):
        self.task["candidates"][0]["output"]["sha256"] = "0" * 64
        self.assertEqual(module.audit(self.save())["candidates"][0]["status"], "failed")

    def test_explicit_protection_threshold_required(self):
        del self.criteria["protection"]["max_fraction"]
        with self.assertRaisesRegex(ValueError, "max_fraction"):
            module.validate_task(self.task)

    def test_edit_target_change_does_not_fail_protected_region(self):
        im = self.image.new("RGB", (2, 1))
        im.putdata([(10, 10, 10), (255, 0, 0)])
        im.save(self.root / "output.png")
        result = module.protection(self.root, self.criteria["protection"], [{"path": str(self.root / "original.png")}], self.root / "output.png")
        self.assertEqual(result["value"], 0)
        self.assertEqual(result["edit_region_pixels"], 1)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["edit_success"], "requires_dimension_review")

    def test_changed_protected_pixel_fails(self):
        im = self.image.new("RGB", (2, 1), (255, 0, 0))
        im.save(self.root / "output.png")
        result = module.protection(self.root, self.criteria["protection"], [{"path": str(self.root / "original.png")}], self.root / "output.png")
        self.assertEqual(result["value"], 1)
        self.assertEqual(result["status"], "failed")

    def test_overlapping_masks_rejected(self):
        self.criteria["protection"]["edit_mask"] = self.ref("protected.png")
        with self.assertRaisesRegex(ValueError, "overlap"):
            module.protection(self.root, self.criteria["protection"], [{"path": str(self.root / "original.png")}], self.root / "original.png")

    def test_empty_or_hashed_wrong_mask_rejected(self):
        self.criteria["protection"]["protected_mask"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "sha256 mismatch"):
            module.protection(self.root, self.criteria["protection"], [{"path": str(self.root / "original.png")}], self.root / "original.png")

    def test_stale_review_rejected(self):
        review = self.review()
        review["output_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "stale"):
            module.review_candidate(self.root, self.criteria, review, self.ref("original.png")["sha256"], {}, False)

    def test_full_video_watch_and_listen_are_separate(self):
        review = self.review()
        review["video"] = {"watched_intervals": [[0, 5]], "listened_intervals": [[0, 2]],
                           "continuity_issues": [], "continuity_notes": "Boundary attestation only"}
        technical = {"duration_seconds": 5, "has_audio": True}
        with self.assertRaisesRegex(ValueError, "unheard"):
            module.review_candidate(self.root, self.criteria, review, self.ref("original.png")["sha256"], technical, True)
        review["video"]["listened_intervals"] = [[0, 5]]
        result = module.review_candidate(self.root, self.criteria, review, self.ref("original.png")["sha256"], technical, True)
        self.assertEqual(result["status"], "passed")
        self.assertIn("not_machine_verified", result["verification"])

    def test_video_contact_sheet_or_gapped_review_rejected(self):
        self.assertFalse(module.full_coverage([[0, 1], [4, 5]], 5))
        self.assertFalse(module.full_coverage([[0, 5]], 5.01))
        self.assertFalse(module.full_coverage([[0, float("nan")]], 5))
        self.assertTrue(module.full_coverage([[0, 2], [1.5, 5]], 5))

    def test_report_preserves_failed_and_uncertain_dimensions(self):
        task = self.save()
        review = self.review()
        review["dimensions"][0]["verdict"] = "uncertain"
        other = self.review()
        other["dimensions"][0]["verdict"] = "fail"
        reviews = self.root / "reviews.json"
        reviews.write_text(json.dumps({"task_sha256": module.digest(task), "candidates": {"a": review, "b": other}}), encoding="utf-8")
        report = module.audit(task, reviews)
        self.assertEqual(report["summary"], {"expected": 2, "passed": 0, "failed": 1, "pending": 1})
        self.assertEqual(report["quality_acceptance"], "not_passed")

    def test_cli_writes_real_failed_import_report(self):
        self.task["candidates"][0].pop("output")
        out = self.root / "report.json"
        result = subprocess.run([sys.executable, "-I", str(SCRIPT), "audit", "--task", str(self.save()), "--output", str(out)], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 2, result.stderr)
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["summary"]["failed"], 1)
        self.assertEqual(report["publish_state"], "blocked")

    def test_cli_does_not_overwrite_a_rejected_candidate_output(self):
        # The artifact exists but has the wrong expected hash: it still must be preserved.
        self.task["candidates"][0]["output"]["sha256"] = "0" * 64
        before = (self.root / "original.png").read_bytes()
        result = subprocess.run([sys.executable, "-I", str(SCRIPT), "audit", "--task", str(self.save()),
                                 "--output", str(self.root / "original.png")], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 1)
        self.assertIn("overwrite frozen evidence", result.stderr)
        self.assertEqual((self.root / "original.png").read_bytes(), before)

    def test_readiness_stays_blocked_without_assets(self):
        report = module.readiness(PACKAGE)
        self.assertFalse(report["effect_passed"])
        self.assertIsNone(report["run_id"])
        self.assertEqual(report["public_approved_count"], 0)

    def test_nontrivial_protection_thresholds_on_different_pixels(self):
        # Six protected pixels in a 4x2 image: one channel exceeds delta,
        # one equals delta, and edit-region changes must not enter the denominator.
        size = (4, 2)
        original = self.image.new("RGB", size, (60, 120, 180))
        original.save(self.root / "wide-original.png")
        pixels = [(60, 120, 180)] * 8
        pixels[0] = (60, 127, 180)
        pixels[1] = (66, 120, 180)
        pixels[6:] = [(255, 0, 0), (0, 255, 0)]
        output = self.image.new("RGB", size)
        output.putdata(pixels)
        output.save(self.root / "wide-output.png")
        for name, values in (("wide-protected.png", [255] * 6 + [0, 0]),
                             ("wide-edit.png", [0] * 6 + [255, 255])):
            mask = self.image.new("L", size)
            mask.putdata(values)
            mask.save(self.root / name)
        rule = dict(self.criteria["protection"], channel_delta=6, max_fraction=1 / 6,
                    protected_mask=self.ref("wide-protected.png"), edit_mask=self.ref("wide-edit.png"))
        inputs = [{"path": str(self.root / "wide-original.png")}]
        result = module.protection(self.root, rule, inputs, self.root / "wide-output.png")
        self.assertEqual(result["protected_pixels"], 6)
        self.assertEqual(result["changed_pixels"], 1)
        self.assertEqual(result["value"], 1 / 6)
        self.assertEqual(result["status"], "passed")
        rule["max_fraction"] = 0.16
        self.assertEqual(module.protection(self.root, rule, inputs, self.root / "wide-output.png")["status"], "failed")

    def test_truncated_jpeg_is_technical_failure(self):
        self.image.new("RGB", (19, 13), (34, 87, 211)).save(self.root / "truncated.jpg")
        target = self.root / "truncated.jpg"
        target.write_bytes(target.read_bytes()[:-10])
        self.task["kind"] = "image_generation"
        self.task["candidates"][0]["output"] = self.ref("truncated.jpg")
        row = module.audit(self.save())["candidates"][0]
        self.assertEqual(row["status"], "failed")
        self.assertTrue(any("truncated" in issue for issue in row["problems"]))

    def test_four_candidates_preserve_execution_failure_and_review(self):
        self.task["candidates"] += [self.candidate("third"), self.candidate("fourth")]
        self.task["candidates"][1]["status"] = "failed"
        self.task["candidates"][2].pop("output")
        self.task["candidates"][3]["execution_evidence"]["sha256"] = "0" * 64
        task = self.save()
        reviews = self.root / "reviews.json"
        reviews.write_text(json.dumps({"task_sha256": module.digest(task), "candidates": {"a": self.review()}}), encoding="utf-8")
        report = module.audit(task, reviews)
        self.assertEqual(report["summary"], {"expected": 4, "passed": 1, "failed": 3, "pending": 0})
        self.assertEqual([r["id"] for r in report["candidates"]], ["a", "b", "third", "fourth"])
        self.assertEqual(report["quality_acceptance"], "not_passed")

    def test_coverage_unordered_intervals_and_silent_video(self):
        self.assertTrue(module.full_coverage([[2.75, 9.25], [0, 1.25], [1.25, 2.75]], 9.25))
        self.assertFalse(module.full_coverage([[0, 2.75], [2.75001, 9.25]], 9.25))
        self.assertFalse(module.full_coverage([[False, 9.25]], 9.25))
        review = self.review()
        review["video"] = {"watched_intervals": [[0, 9.25]], "continuity_issues": [],
                           "continuity_notes": "Algorithm test only"}
        technical = {"duration_seconds": 9.25, "has_audio": False}
        with self.assertRaisesRegex(ValueError, "absent-audio"):
            module.review_candidate(self.root, self.criteria, review, self.ref("original.png")["sha256"], technical, True)
        review["video"]["audio_absent_confirmed"] = True
        self.assertEqual(module.review_candidate(self.root, self.criteria, review, self.ref("original.png")["sha256"], technical, True)["status"], "passed")

    def test_publication_claims_match_real_run(self):
        catalog = json.loads((PACKAGE / "catalog.json").read_text(encoding="utf-8"))
        run_id = catalog["evidence"]["run_id"]
        self.assertTrue(catalog["evidence"]["verified"])
        self.assertTrue(run_id)
        self.assertEqual(catalog["entry"]["publish_state"], "published")
        self.assertEqual(catalog["media"]["run_id"], run_id)
        self.assertEqual(catalog["media"]["recording_kind"], "actual_run")
        self.assertEqual(json.loads((PACKAGE / "media/recording.json").read_text(encoding="utf-8"))["run_id"], run_id)
        self.assertEqual(json.loads((PACKAGE / "references/familiar-run.json").read_text(encoding="utf-8"))["demo"]["run_id"], run_id)
        self.assertEqual(json.loads((PACKAGE / "assets/manifest.json").read_text(encoding="utf-8"))["assets"], [])

    def test_descriptor_passes_real_core_validator(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "src"))
        from pam import skills, yamlish
        descriptor = yamlish.loads((PACKAGE / "skill.yaml").read_text(encoding="utf-8"))
        self.assertEqual(skills.Skills.validate(descriptor, (PACKAGE / "SKILL.md").read_text(encoding="utf-8")), [])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--result", type=Path)
    args = parser.parse_args()
    stream = io.StringIO()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(AuditBoundaries)
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
    print(stream.getvalue())
    if args.result:
        target = args.result.resolve()
        if target.parent != Path(__file__).resolve().parent:
            parser.error("result must be inside this package's tests directory")
        target.write_text(json.dumps({"record_type": "local_algorithm_checks_not_demo", "checked_at": datetime.now(timezone.utc).isoformat(),
             "command": "python3 -I tests/test_compare_media.py --result tests/local-checks.json", "tests_run": result.testsRun,
             "failures": len(result.failures), "errors": len(result.errors), "passed": result.wasSuccessful(), "run_id": None,
             "publish_state": "blocked", "test_log": stream.getvalue(), "limitations": "Temporary pixel arrays test audit boundaries only. No model generation, Familiar run, real fixture quality review, video decode, or public demo was performed."}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    raise SystemExit(0 if result.wasSuccessful() else 1)
