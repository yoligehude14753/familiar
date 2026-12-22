import importlib.util
import json
import tempfile
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("diff_requirements", PACKAGE / "scripts/diff_requirements.py")
DIFF = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DIFF)
FIX = PACKAGE / "fixtures"
EXPECTED = json.loads((FIX / "expected-result.json").read_text(encoding="utf-8"))


def run(tmp):
    return DIFF.run(FIX / "picorv32-README-d9d52200.md", FIX / "picorv32-README-31588b87.md",
                    FIX / "thresholds.json", FIX / "synth_area_top.v", Path(tmp))


def test_upstream_revision_diff_matches_manual_reading():
    with tempfile.TemporaryDirectory() as tmp:
        summary = run(tmp)
        report = json.loads((Path(tmp) / "requirements-diff.json").read_text(encoding="utf-8"))
    assert summary["change_count"] == EXPECTED["change_count"]
    assert summary["transitions"] == EXPECTED["transitions"]
    assert summary["consistency_problems"] == EXPECTED["consistency_problems"]
    assert summary["unresolved_conflicts"] == EXPECTED["unresolved_conflicts"]
    timing = sorted({c["subject"] for c in report["changes"] if c["kind"] == "timing_value"})
    area = sorted({c["subject"] for c in report["changes"] if c["kind"] == "area_value"})
    assert timing == EXPECTED["changed_timing_devices"]
    assert area == EXPECTED["changed_area_rows"]
    assert all(c["change_ref"].startswith("picorv32-README-31588b87.md:") for c in report["changes"])


def test_inconsistent_mhz_is_reported():
    doc = {"file": "x.md", "timing": {"d": {"period_ns": 2.0, "fmax_mhz": 499, "line": 3}}}
    assert DIFF.consistency(doc)[0]["floor_1000_over_period"] == 500


def test_unit_mismatch_is_rejected():
    old = DIFF.parse(FIX / "picorv32-README-d9d52200.md")
    bad = [{"id": "X", "metric": "fmax", "subject": "xc7k70t-fbg676-3", "operator": ">=", "value": 1, "unit": "GHz"}]
    with pytest.raises(ValueError, match="MHz"):
        DIFF.check(old, old, bad)


def test_missing_section_blocks():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "empty.md"
        path.write_text("# nothing\n", encoding="utf-8")
        with pytest.raises(ValueError, match="section"):
            DIFF.parse(path)


def test_saved_local_run_matches_expected():
    report = json.loads((PACKAGE / "references/local-run/requirements-diff.json").read_text(encoding="utf-8"))
    assert {r["id"]: r["transition"] for r in report["threshold_results"]} == EXPECTED["transitions"]
