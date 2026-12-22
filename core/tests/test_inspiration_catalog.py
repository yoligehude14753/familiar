import json

import pytest

from pam.feeds.inspiration_catalog import Catalog, STATE_BLOCKED


SKILL_YAML = """name: proposal_writer
title: Proposal writer
description: Create a sales proposal
category: Writing
"""
SKILL_MD = """# Proposal writer

## Plan the proposal

- Identify the audience.

## Draft the proposal

- Write a concise proposal.

## Available connectors

- Use connectors only when available.

## Alternatives for better results

- Ask for missing context.
"""


def package(tmp_path, *, state="draft", fixture=True, media=True):
    root = tmp_path / "catalog"
    path = root / "proposal-demo"
    path.mkdir(parents=True)
    (path / "skill.yaml").write_text(SKILL_YAML)
    (path / "SKILL.md").write_text(SKILL_MD)
    data = {
        "schema_version": 1,
        "entry": {
            "id": "proposal-demo", "version": "1.0.0", "name": "Sales proposal designer",
            "summary": "Draft a sales proposal", "market_category": "生产力", "tags": ["sales"],
            "icon": "presentation", "skill_ref": "proposal_writer",
            "source": [{"url": "https://example.test/source", "license": "CC-BY-4.0"}],
            "publish_state": state,
        },
        "prerequisites": [{"id": "brief", "type": "material", "required": True,
                            "description": "Sales brief", "accepts": [".pdf"], "setup": "Upload a brief"}],
        "fixture": None,
        "media": None,
        "evidence": None,
    }
    if fixture:
        (path / "fixtures").mkdir()
        (path / "fixtures" / "brief.pdf").write_bytes(b"pdf")
        data["fixture"] = {
            "id": "example", "version": "1", "prompt": "Use this brief", "files": [
                {"path": "fixtures/brief.pdf", "prerequisite_id": "brief", "source": "Synthetic example",
                 "license": "CC0-1.0", "public": True}],
            "expected": ["A proposal"], "acceptance": "Check the output", "restrictions": [],
            "estimated_seconds": 60, "cost_note": "Model usage may cost money",
        }
    if media:
        (path / "media").mkdir()
        (path / "media" / "demo.gif").write_bytes(b"GIF")
        (path / "media" / "poster.png").write_bytes(b"PNG")
        (path / "media" / "demo.mp4").write_bytes(b"MP4")
        data["media"] = {
            "gif": "media/demo.gif", "poster": "media/poster.png", "source_video": "media/demo.mp4",
            "run_id": "run-real-1", "recorded_at": "2026-10-31T12:00:00Z",
            "recording_kind": "actual_run", "public": True,
        }
        data["evidence"] = {"run_id": "run-real-1", "verified": True, "license_verified": True,
                            "acceptance_result": "Passed"}
    (path / "catalog.json").write_text(json.dumps(data, ensure_ascii=False))
    return root, path, data


def test_draft_validates_but_is_not_public(tmp_path):
    root, path, data = package(tmp_path)
    catalog = Catalog(root)

    assert Catalog.validate(path) == []
    assert catalog.entries() == []
    with pytest.raises(KeyError):
        catalog.get("proposal-demo")
    assert catalog.package_dir("proposal-demo") == path


def test_published_entry_filter_get_and_declared_assets(tmp_path):
    root, path, data = package(tmp_path, state="published")
    catalog = Catalog(root)

    assert Catalog.validate(path) == []
    assert catalog.entries(query="SALES proposal", market_category="生产力") == [data["entry"]]
    assert catalog.get("proposal-demo") == data
    assert catalog.asset("proposal-demo", "fixtures/brief.pdf").read_bytes() == b"pdf"
    assert catalog.asset("proposal-demo", "media/demo.gif").read_bytes() == b"GIF"
    with pytest.raises(KeyError):
        catalog.asset("proposal-demo", "SKILL.md")
    assert catalog.asset("proposal-demo", "media/demo.mp4").read_bytes() == b"MP4"


def test_publication_requires_fixture_recording_and_verified_known_license(tmp_path):
    root, path, data = package(tmp_path, state="published", fixture=False)
    catalog = Catalog(root)
    errors = Catalog.validate(path)
    assert any("public fixture" in error for error in errors)
    assert catalog.entries() == []

    data["fixture"] = {
        "id": "example", "version": "1", "prompt": "Try", "files": [], "expected": [],
        "acceptance": "Check", "restrictions": [], "estimated_seconds": 60, "cost_note": "None",
    }
    data["media"]["recording_kind"] = "placeholder"
    data["media"]["run_id"] = "different"
    data["evidence"]["license_verified"] = False
    data["entry"]["source"][0]["license"] = "unknown"
    (path / "catalog.json").write_text(json.dumps(data))
    errors = Catalog.validate(path)
    assert any("recording_kind" in error for error in errors)
    assert any("run_id" in error for error in errors)
    assert any("license_verified" in error for error in errors)
    assert any("source licenses" in error for error in errors)


def test_unrun_blocked_package_accepts_null_run_and_optional_prerequisite_fields(tmp_path):
    root, path, data = package(tmp_path, fixture=False, media=False)
    data["entry"]["publish_state"] = STATE_BLOCKED
    data["prerequisites"] = [
        {"id": "material", "type": "material", "required": True, "description": "Input", "setup": "Upload"},
        {"id": "runtime", "type": "runtime", "required": True, "description": "Runtime", "setup": "Prepare runtime"},
        {"id": "connection", "type": "connection", "required": False, "description": "Connection", "setup": "Connect"},
        {"id": "device", "type": "device", "required": False, "description": "Device", "setup": "Connect"},
    ]
    data["evidence"] = {"run_id": None, "verified": False, "license_verified": False, "acceptance_result": None}
    (path / "catalog.json").write_text(json.dumps(data, ensure_ascii=False))
    assert Catalog.validate(path) == []
    assert Catalog(root).entries() == []


def test_demo_verified_requires_real_run_claim_and_nonempty_acceptance(tmp_path):
    root, path, data = package(tmp_path, state="demo_verified")
    data["media"] = None
    data["evidence"] = {"run_id": None, "verified": False, "license_verified": False, "acceptance_result": None}
    (path / "catalog.json").write_text(json.dumps(data, ensure_ascii=False))
    assert any("demo_verified requires a real run" in item for item in Catalog.validate(path))


def test_published_catalog_rejects_absolute_local_source_paths(tmp_path):
    root, path, data = package(tmp_path, state="published")
    data["entry"]["source"][0]["url"] = "file:///Users/yoligehude/private/research.md"
    (path / "catalog.json").write_text(json.dumps(data, ensure_ascii=False))
    assert any("public URLs" in item for item in Catalog.validate(path))


def test_rejects_unsafe_missing_and_escaping_asset_paths(tmp_path):
    root, path, data = package(tmp_path, state="published")
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"secret")
    (path / "fixtures" / "escape.pdf").symlink_to(outside)

    data["fixture"]["files"].append({
        "path": "fixtures/escape.pdf", "prerequisite_id": "brief", "source": "external",
        "license": "CC0-1.0", "public": True,
    })
    data["fixture"]["files"].append({
        "path": "../outside.pdf", "prerequisite_id": "brief", "source": "external",
        "license": "CC0-1.0", "public": True,
    })
    data["fixture"]["files"].append({
        "path": "/etc/passwd", "prerequisite_id": "brief", "source": "external",
        "license": "CC0-1.0", "public": True,
    })
    (path / "catalog.json").write_text(json.dumps(data))

    assert Catalog.validate(path)
    with pytest.raises(KeyError):
        Catalog(root).asset("proposal-demo", "fixtures/escape.pdf")


def test_rejects_symlinked_package_and_unknown_or_missing_assets(tmp_path):
    root, path, _ = package(tmp_path, state="published")
    outside = tmp_path / "external-package"
    outside.mkdir()
    (root / "outside-link").symlink_to(outside)
    catalog = Catalog(root)

    with pytest.raises(KeyError):
        catalog.package_dir("outside-link")
    with pytest.raises(KeyError):
        catalog.asset("proposal-demo", "fixtures/missing.pdf")
    with pytest.raises(KeyError):
        catalog.package_dir("../proposal-demo")


def test_version_is_stable_and_tracks_public_package_content(tmp_path):
    root, path, _ = package(tmp_path, state="published")
    catalog = Catalog(root)
    initial = catalog.version()
    assert initial == catalog.version()

    (path / "SKILL.md").write_text(SKILL_MD + "\nAn edit.\n")
    assert catalog.version() != initial


def test_missing_or_empty_root_returns_no_entries_and_validation_reports_missing(tmp_path):
    catalog = Catalog(tmp_path / "not-created")
    assert catalog.entries() == []
    assert catalog.version() == Catalog(tmp_path / "also-missing").version()
    assert Catalog.validate(tmp_path / "not-created") == ["package_dir does not exist"]


def test_invalid_schema_and_skill_are_rejected(tmp_path):
    root, path, data = package(tmp_path, state="published")
    data["schema_version"] = 2
    data["entry"]["id"] = "wrong-id"
    (path / "catalog.json").write_text(json.dumps(data))
    (path / "SKILL.md").write_text("# Missing required sections\n")

    problems = Catalog.validate(path)
    assert any("schema_version" in item for item in problems)
    assert any("directory name" in item for item in problems)
    assert any("Available connectors" in item for item in problems)
    with pytest.raises(KeyError):
        Catalog(root).get("proposal-demo")
