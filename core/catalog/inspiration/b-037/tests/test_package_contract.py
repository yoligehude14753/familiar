# Check the b-037 package contract, fixture wiring and the recorded local slice run.
# Run: python3 -I -m unittest discover -s tests (or via pytest). Optional geometry test needs numpy and trimesh.
# Does not call the slicer, it reads the saved run record instead.
import hashlib
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
RUN = PACKAGE / "references/local-run/slice-t25"


def load(relative):
    return json.loads((PACKAGE / relative).read_text(encoding="utf-8"))


class PackageContractTests(unittest.TestCase):
    def test_run_evidence_matches_publish_state(self):
        catalog = load("catalog.json")
        self.assertEqual(catalog["entry"]["id"], PACKAGE.name)
        evidence, media = catalog["evidence"], catalog["media"]
        if catalog["entry"]["publish_state"] == "published":
            # Published only after a Core-verified Familiar run with its own recording.
            self.assertTrue(evidence["verified"])
            self.assertTrue(evidence["run_id"].startswith("insrun_"))
            self.assertEqual(media["recording_kind"], "actual_run")
            self.assertEqual(media["run_id"], evidence["run_id"])
            run = load(evidence["run_record"])
            self.assertEqual(run["run_id"], evidence["run_id"])
            self.assertTrue(run["outputs"])
        else:
            self.assertIn(catalog["entry"]["publish_state"], ("package_ready", "showcase"))
            self.assertTrue(media is None or (media["recording_kind"] == "illustrative" and media["run_id"] is None))
            self.assertIsNone(evidence["run_id"])
            self.assertFalse(evidence["verified"])

    def test_fixture_files_exist_and_match_material_accepts(self):
        catalog = load("catalog.json")
        materials = {p["id"]: p for p in catalog["prerequisites"] if p["type"] == "material"}
        used = set()
        for item in catalog["fixture"]["files"]:
            path = PACKAGE / item["path"]
            self.assertTrue(path.is_file(), item["path"])
            self.assertLess(path.stat().st_size, 2 * 1024 * 1024)
            prereq = materials[item["prerequisite_id"]]
            self.assertIn(path.suffix.lower(), prereq["accepts"])
            used.add(item["prerequisite_id"])
        self.assertEqual(used, {p["id"] for p in materials.values() if p["required"]})

    def test_runtime_commands_are_concrete(self):
        catalog = load("catalog.json")
        for item in catalog["prerequisites"]:
            if item["type"] == "runtime":
                self.assertTrue(item.get("command"))

    def test_recorded_run_matches_independent_expectations(self):
        run = json.loads((RUN / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(run["status"], "sliced")
        self.assertEqual(run["slicer_exit_code"], 0)
        m = run["measured"]
        self.assertAlmostEqual(m["clamp_opening_mm"], 25 + (-0.4), delta=0.05)
        self.assertAlmostEqual(m["hook_inner_width_mm"], 28 + 4, delta=0.05)
        self.assertLessEqual(m["depth_below_desk_mm"], 40)
        self.assertLess(m["top_arm_length_mm"], 60)
        self.assertTrue(m["watertight"] and m["winding_consistent"])
        g = run["gcode"]
        self.assertEqual(g["printer_model"], "Bambu Lab A1")
        self.assertEqual(g["filament_type"], "PETG")
        self.assertEqual(g["nozzle_diameter"], "0.4")
        self.assertEqual(g["curr_bed_type"], "Textured PEI Plate")
        self.assertEqual(g["enable_support"], "0")
        self.assertEqual(g["max_z_height"], "30.00")
        self.assertEqual(run["gcode_sha256"], run["project_3mf_embedded_gcode_sha256"])
        for relative, digest in run["files"].items():
            self.assertEqual(hashlib.sha256((RUN / relative).read_bytes()).hexdigest(), digest, relative)

    def test_adapter_help_is_available_without_cad_imports(self):
        result = subprocess.run([sys.executable, str(PACKAGE / "scripts/run_hook.py"), "--help"],
                                capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--desk", result.stdout)

    @unittest.skipUnless(shutil.which("uv"), "uv not available")
    def test_regenerated_mesh_measures_like_the_record(self):
        code = ("import sys,json;sys.path.insert(0,sys.argv[1]);import headphone_hook as h,measure_hook as m,tempfile,os;"
                "mesh,_=h.build({'desk_thickness':18.0,'clamp_fit':-0.4});d=tempfile.mkdtemp();p=os.path.join(d,'t18.stl');"
                "mesh.export(p);print(json.dumps(m.measure(p)))")
        result = subprocess.run(["uv", "run", "--no-project", "--with", "numpy==2.1.3", "--with", "trimesh==4.5.3",
                                 "python", "-I", "-c", code, str(PACKAGE / "scripts")],
                                capture_output=True, text=True, timeout=300, encoding="utf-8")
        if result.returncode != 0 and "Failed to fetch" in result.stderr:
            self.skipTest("uv package cache unavailable offline")
        self.assertEqual(result.returncode, 0, result.stderr)
        m = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertAlmostEqual(m["clamp_opening_mm"], 17.6, delta=0.05)
        self.assertAlmostEqual(m["hook_inner_width_mm"], 32.0, delta=0.05)
        self.assertAlmostEqual(m["depth_below_desk_mm"], 38.0, delta=0.05)


if __name__ == "__main__":
    unittest.main()
