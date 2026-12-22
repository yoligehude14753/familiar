import json
from pathlib import Path
import shutil
import subprocess

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
CHECKER = REPO_ROOT / "scripts/lib/check_release_assets.sh"
MANIFEST = REPO_ROOT / "scripts/lib/release_assets.txt"
TAG = "v9.9.9"


def _expected_asset_names(tag: str) -> list[str]:
    lines = [line.strip() for line in MANIFEST.read_text().splitlines()]
    return [line.replace("<tag>", tag) for line in lines if line and not line.startswith("#")]


def test_manifest_names_are_unique_and_tagged():
    names = _expected_asset_names(TAG)
    assert names, "release asset manifest must not be empty"
    assert len(names) == len(set(names))
    assert all(TAG in name for name in names)


@pytest.mark.skipif(shutil.which("jq") is None, reason="release inventory checker needs jq")
@pytest.mark.parametrize("defect", [None, "missing", "wrong_tag", "extra", "duplicate", "empty", "starter", "invalid"])
def test_release_requires_every_manifest_asset_complete_for_this_tag(defect):
    assets = [{"name": name, "state": "uploaded", "size": 42} for name in _expected_asset_names(TAG)]
    if defect == "missing":
        assets.pop()
    elif defect == "wrong_tag":
        assets[0]["name"] = assets[0]["name"].replace(TAG, "v9.9.8")
    elif defect == "extra":
        assets.append({"name": "unexpected.zip", "state": "uploaded", "size": 42})
    elif defect == "duplicate":
        assets[0] = assets[1].copy()
    elif defect == "empty":
        assets[0]["size"] = 0
    elif defect == "starter":
        assets[0]["state"] = "starter"
    inventory = "not JSON" if defect == "invalid" else json.dumps({"assets": assets})
    result = subprocess.run(["bash", CHECKER, TAG], input=inventory, text=True, capture_output=True, check=False)
    assert result.returncode == (0 if defect is None else 1), result.stderr
