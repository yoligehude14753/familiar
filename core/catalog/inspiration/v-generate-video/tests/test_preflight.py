from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest


PACKAGE = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "inspiration_video_preflight", PACKAGE / "scripts" / "preflight.py"
)
preflight = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(preflight)


def test_catalog_uses_frozen_v1_shape_without_machine_paths():
    catalog = json.loads((PACKAGE / "catalog.json").read_text(encoding="utf-8"))

    assert set(catalog) == {"schema_version", "entry", "prerequisites", "fixture", "media", "evidence"}
    assert catalog["schema_version"] == 1
    entry = catalog["entry"]
    assert set(entry) == {
        "id", "version", "name", "summary", "market_category", "tags", "icon",
        "skill_ref", "source", "publish_state",
    }
    assert entry["id"] == PACKAGE.name == "v-generate-video"
    assert entry["name"] == "AI视频镜头工坊"
    assert entry["market_category"] == "多模态"
    assert entry["skill_ref"] == "inspiration_v_generate_video"
    # main 上保留 showcase（历史示意录屏），GPU 租约到位前没有真实 fixture 或 run
    assert entry["publish_state"] in ("blocked", "showcase")
    assert all(
        set(source) == {"url", "license"} and source["url"] and source["license"]
        for source in entry["source"]
    )
    assert all("/Users/" not in source["url"] for source in entry["source"])
    required_prerequisite_keys = {"id", "type", "required", "description", "setup"}
    optional_prerequisite_keys = {"accepts", "command", "connector_id", "capability"}
    assert catalog["prerequisites"]
    for prerequisite in catalog["prerequisites"]:
        assert required_prerequisite_keys <= prerequisite.keys()
        assert prerequisite.keys() <= required_prerequisite_keys | optional_prerequisite_keys
        assert prerequisite["type"] in {"material", "runtime", "connection", "device"}
        assert isinstance(prerequisite["required"], bool)
    assert catalog["fixture"] is None
    media = catalog["media"]
    assert media is None or (media["recording_kind"] == "illustrative" and media["run_id"] is None
                             and entry["publish_state"] == "showcase")
    assert set(catalog["evidence"]) == {
        "run_id", "verified", "license_verified", "acceptance_result",
    }
    assert catalog["evidence"]["run_id"] is None
    assert catalog["evidence"]["verified"] is False
    assert catalog["evidence"]["license_verified"] is False


def valid_request():
    return {
        "task_type": "I2VA",
        "prompt": "Move the leaves gently. Keep the camera fixed.",
        "first_frame": "inputs/frame.png",
        "duration_seconds": 5,
        "width": 1088,
        "height": 1920,
        "fps": 24,
        "steps": 20,
        "seed": 20261108,
        "model": "operator-confirmed-model",
    }


def test_valid_request_is_only_echoed_for_manual_handoff(tmp_path):
    frame = tmp_path / "inputs" / "frame.png"
    frame.parent.mkdir()
    frame.write_bytes(b"not decoded by preflight")

    result = preflight.validate_planning_record(valid_request(), tmp_path)

    assert result["first_frame"] == "inputs/frame.png"
    assert result["task_type"] == "I2VA"


def test_last_frame_is_rejected_until_supported_by_source_pipeline(tmp_path):
    frame = tmp_path / "inputs" / "frame.png"
    frame.parent.mkdir()
    frame.touch()
    request = valid_request() | {"last_frame": "inputs/end.png"}

    with pytest.raises(ValueError, match="unsupported fields: last_frame"):
        preflight.validate_planning_record(request, tmp_path)


def test_path_traversal_is_rejected(tmp_path):
    request = valid_request() | {"first_frame": "../private/frame.png"}

    with pytest.raises(ValueError, match="stay inside"):
        preflight.validate_planning_record(request, tmp_path)


def test_symlink_escape_is_rejected(tmp_path):
    outside = tmp_path.parent / "outside-frame.png"
    outside.touch()
    link = tmp_path / "frame.png"
    link.symlink_to(outside)
    request = valid_request() | {"first_frame": "frame.png"}

    with pytest.raises(ValueError, match="inside the request directory"):
        preflight.validate_planning_record(request, tmp_path)


def test_cli_output_is_explicitly_not_a_submission(tmp_path):
    frame = tmp_path / "inputs" / "frame.png"
    frame.parent.mkdir()
    frame.touch()
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(valid_request()), encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(PACKAGE / "scripts" / "preflight.py"), str(request_path)],
        check=True,
        capture_output=True,
        text=True, encoding="utf-8",
    )

    output = json.loads(result.stdout)
    assert output["status"] == "planning_record_valid_not_submitted"
    assert output["execution_performed"] is False
    assert output["planning_record"] == valid_request()


def test_integer_parameters_reject_fractional_values(tmp_path):
    request = valid_request() | {"width": 1088.5}

    with pytest.raises(ValueError, match="width must be an integer"):
        preflight.validate_planning_record(request, tmp_path)


def test_booleans_are_not_numeric_generation_parameters(tmp_path):
    request = valid_request() | {"width": True, "seed": False}

    with pytest.raises(ValueError, match="width must be a positive number"):
        preflight.validate_planning_record(request, tmp_path)
