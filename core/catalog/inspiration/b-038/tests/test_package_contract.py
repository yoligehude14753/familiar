# Check the b-038 package contract, fixture wiring and the recorded scene build.
# Run: uv run --project core pytest core/catalog/inspiration/b-038/tests
# Reads the saved run. The GLB is parsed with the standard library, no trimesh needed.
import hashlib
import json
import math
import struct
from pathlib import Path

from pam import yamlish
from pam.skills import Skills


PACKAGE = Path(__file__).resolve().parents[1]
RUN = PACKAGE / "references/local-run/cabin"


def read_json(relative):
    return json.loads((PACKAGE / relative).read_text(encoding="utf-8"))


def glb_json(path):
    data = path.read_bytes()
    magic, version, length = struct.unpack_from("<III", data, 0)
    assert magic == 0x46546C67 and version == 2 and length == len(data)
    chunk_len, chunk_type = struct.unpack_from("<II", data, 12)
    assert chunk_type == 0x4E4F534A
    return json.loads(data[20:20 + chunk_len])


def test_frozen_catalog_and_skill_contract():
    catalog = read_json("catalog.json")
    descriptor = yamlish.loads((PACKAGE / "skill.yaml").read_text(encoding="utf-8"))
    markdown = (PACKAGE / "SKILL.md").read_text(encoding="utf-8")
    entry = catalog["entry"]
    assert entry["id"] == "b-038"
    assert entry["skill_ref"] == descriptor["name"] == "inspiration_b_038"
    assert Skills.validate(descriptor, markdown) == []
    media, evidence = catalog["media"], catalog["evidence"]
    if entry["publish_state"] == "published":
        # Published only after a Core-verified Familiar run with its own recording.
        assert evidence["verified"] and evidence["run_id"].startswith("insrun_")
        assert media["recording_kind"] == "actual_run" and media["run_id"] == evidence["run_id"]
        run = read_json(evidence["run_record"])
        assert run["run_id"] == evidence["run_id"] and run["outputs"]
    else:
        assert entry["publish_state"] in ("package_ready", "showcase")
        assert media is None or (media["recording_kind"] == "illustrative" and media["run_id"] is None)
        assert evidence["run_id"] is None
        assert not evidence["verified"]


def test_fixture_files_match_accepts_and_manifest():
    catalog = read_json("catalog.json")
    accepts = {p["id"]: p.get("accepts", []) for p in catalog["prerequisites"] if p["type"] == "material"}
    assets = {a["path"]: a["sha256"] for a in read_json("assets/manifest.json")["assets"]}
    for item in catalog["fixture"]["files"]:
        path = PACKAGE / item["path"]
        assert path.suffix.lower() in accepts[item["prerequisite_id"]]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == assets[item["path"]]
    required_runtime = [p for p in catalog["prerequisites"] if p["type"] == "runtime" and p["required"]]
    assert all(p.get("command") for p in required_runtime)


def test_glb_nodes_and_colors_match_spec():
    spec = read_json("fixtures/scene-spec.json")
    gltf = glb_json(RUN / "cabin.glb")
    names = {n["name"] for n in gltf["nodes"] if "mesh" in n}
    assert names == {"ground", "house_body", "roof", "chimney", "door", "window_1", "window_2", "fence"}
    colors = {m["name"]: m["pbrMetallicRoughness"]["baseColorFactor"][:3] for m in gltf["materials"]}
    hexes = {"ground": spec["ground"]["color"], "roof": spec["roof"]["color"], "fence": spec["fence"]["color"]}
    for name, hx in hexes.items():
        want = [int(hx[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        assert all(abs(a - b) < 1e-3 for a, b in zip(colors[name], want)), name
    assert gltf["asset"]["version"] == "2.0"


def test_report_matches_independent_geometry():
    spec = read_json("fixtures/scene-spec.json")
    report = json.loads((RUN / "report.json").read_text(encoding="utf-8"))
    assert report["status"] == "passed" and all(report["checks"].values())
    hb, roof = spec["house_body"], spec["roof"]
    pitch = math.radians(roof["pitch_deg"])
    ridge = hb["wall_height"] + hb["width_z"] / 2 * math.tan(pitch) + roof["thickness"] / math.cos(pitch)
    assert abs(report["ridge_top_m"] - ridge) < 1e-3
    assert abs(report["roof_pitch_deg"] - roof["pitch_deg"]) < 0.01
    assert report["chimney_above_ridge_m"] >= spec["chimney"]["min_above_ridge"]
    assert report["triangles_total"] <= spec["triangle_budget"]
    assert report["print_stl"]["bodies"] == 1 and report["print_stl"]["watertight"]
    assert abs(report["print_stl"]["bounds_mm"][0] - spec["ground"]["size_x"] * 10) < 0.01
    assert abs(report["print_stl"]["bounds_mm"][2] - spec["ground"]["size_z"] * 10) < 0.01
    for name, digest in report["outputs_sha256"].items():
        assert hashlib.sha256((RUN / name).read_bytes()).hexdigest() == digest


def test_viewer_and_turntable_not_claimed():
    status = read_json("references/production-status.json")
    assert "viewer" in status["not_produced"] and "turntable" in status["not_produced"]
    # The status record follows the catalog: a run id only once Core has verified the run.
    assert status["familiar_run"]["run_id"] == read_json("catalog.json")["evidence"]["run_id"]
    assert (status["recording"]["media"] is None) == (status["familiar_run"]["run_id"] is None)
