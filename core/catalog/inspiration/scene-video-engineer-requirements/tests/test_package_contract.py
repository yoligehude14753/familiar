import json
from pathlib import Path

from pam import yamlish
from pam.skills import Skills


PACKAGE = Path(__file__).resolve().parents[1]


def test_frozen_package_identity_and_skill_validation():
    catalog = json.loads((PACKAGE / "catalog.json").read_text(encoding="utf-8"))
    descriptor = yamlish.loads((PACKAGE / "skill.yaml").read_text(encoding="utf-8"))
    markdown = (PACKAGE / "SKILL.md").read_text(encoding="utf-8")

    assert catalog["schema_version"] == 1
    assert catalog["entry"]["id"] == PACKAGE.name == "scene-video-engineer-requirements"
    assert catalog["entry"]["name"] == descriptor["title"] == "芯片需求管理台"
    assert catalog["entry"]["market_category"] == "多模态"
    assert catalog["entry"]["skill_ref"] == descriptor["name"]
    assert Skills.validate(descriptor, markdown) == []


def test_public_fixture_and_run_evidence_are_consistent():
    catalog = json.loads((PACKAGE / "catalog.json").read_text(encoding="utf-8"))
    provenance = json.loads((PACKAGE / "references/provenance.json").read_text(encoding="utf-8"))

    for item in catalog["fixture"]["files"]:
        assert (PACKAGE / item["path"]).is_file()
    evidence, media = catalog["evidence"], catalog["media"]
    if catalog["entry"]["publish_state"] == "published":
        # Published only after a real Familiar run that Core verified, with its own recording.
        assert evidence["verified"] is True and evidence["run_id"].startswith("insrun_")
        assert media["recording_kind"] == "actual_run" and media["run_id"] == evidence["run_id"]
        run = json.loads((PACKAGE / evidence["run_record"]).read_text(encoding="utf-8"))
        assert run["run_id"] == evidence["run_id"] and run["outputs"]
    else:
        assert catalog["entry"]["publish_state"] == "package_ready"
        assert media is None and evidence["run_id"] is None and evidence["verified"] is False
    assert sorted(provenance["public_assets"]) == sorted(item["path"] for item in catalog["fixture"]["files"])
    assert not any(source.get("copied_as_fixture") for source in provenance["sources"] if "mp4" in str(source.get("source", "")))


def test_acceptance_preserves_source_conflicts_and_metric_context():
    acceptance = (PACKAGE / "references/acceptance.md").read_text(encoding="utf-8")
    contract = (PACKAGE / "references/work-contract.md").read_text(encoding="utf-8")

    assert "unresolved conflict" in acceptance
    assert "unit" in acceptance
    assert "architecture version" in acceptance
    assert "exact source statement" in acceptance
    assert "does not define an input file format" in contract
    assert "not a synthesis or architecture solver" in contract
