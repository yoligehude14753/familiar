import ast
import json
from pathlib import Path
import subprocess
import sys

from inspiration_state import assert_state_consistent


import pytest
# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)
ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "catalog/inspiration/scope-xianyu-listing"
SCRIPT = PACKAGE / "scripts/prepare_listing.py"


def test_listing_preflight_is_read_only_and_no_fixture_is_fabricated():
    fixture = json.loads((PACKAGE / "fixtures/fixture.json").read_text())
    state = assert_state_consistent(PACKAGE)["entry"]["publish_state"]
    if state in ("blocked", "draft"):
        # 没有真实授权的商品材料前，不能放编造的示例
        assert fixture["files"] == []
        assert fixture["prompt"] is None
    else:
        # 升级后示例必须是随包真实文件，不能空壳
        assert fixture["prompt"] and fixture["files"]
        for item in fixture["files"]:
            assert (PACKAGE / item["path"]).is_file(), item["path"]
    tree = ast.parse(SCRIPT.read_text())
    imports = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names}
    assert not imports.intersection({"urllib", "requests", "httpx", "socket", "subprocess"})
    assert "external_write_performed" in SCRIPT.read_text()


def test_preflight_rejects_output_that_would_overwrite_manifest(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text("{}")
    result = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--manifest", str(manifest),
         "--images", str(tmp_path / "images"), "--out", str(manifest)],
        capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert "must not overwrite the listing manifest" in result.stderr
    assert manifest.read_text() == "{}"


def test_preflight_documents_supported_invocation():
    result = subprocess.run([sys.executable, "-I", str(SCRIPT), "--help"], capture_output=True, text=True, check=True)
    assert "--manifest" in result.stdout and "--images" in result.stdout
