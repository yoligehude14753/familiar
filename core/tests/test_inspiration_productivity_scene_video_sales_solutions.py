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
PACKAGE = ROOT / "catalog/inspiration/scene-video-sales-solutions"
SCRIPT = PACKAGE / "scripts/match_solutions.py"


def test_research_gate_keeps_no_fixture_and_no_recommendation():
    catalog = json.loads((PACKAGE / "catalog.json").read_text())
    fixture = json.loads((PACKAGE / "fixtures/fixture.json").read_text())
    assert_state_consistent(PACKAGE)
    assert fixture["files"] == []
    assert fixture["prompt"] is None
    tree = ast.parse(SCRIPT.read_text())
    imports = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names}
    assert not imports.intersection({"urllib", "requests", "httpx", "socket", "subprocess"})
    assert '"recommendation": None' in SCRIPT.read_text()


def test_read_only_matcher_rejects_outputs_in_protected_inputs(tmp_path):
    requirements = tmp_path / "requirements.json"
    requirements.write_text("{}")
    corpus = tmp_path / "approved-corpus"
    corpus.mkdir()
    for output, message in (
        (requirements, "must not overwrite the requirements file"),
        (corpus / "result.json", "must stay outside the read-only solution corpus"),
    ):
        result = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), "--requirements", str(requirements),
             "--solutions", str(corpus), "--out", str(output)],
            capture_output=True, text=True,
        )
        assert result.returncode != 0
        assert message in result.stderr
        if output == requirements:
            assert requirements.read_text() == "{}"
        else:
            assert requirements.read_text() == "{}"
            assert not output.exists()


def test_read_only_matcher_invocation_is_explicit():
    result = subprocess.run([sys.executable, "-I", str(SCRIPT), "--help"], capture_output=True, text=True, check=True)
    assert "--requirements" in result.stdout and "--solutions" in result.stdout


def test_retired_or_blocked_packages_stay_out_of_the_catalog_entrance():
    # 不变量：非公开状态（含 retired）的包不进入口；不写死某个包当前是哪个状态
    from pam.feeds.inspiration_catalog import PUBLIC_STATES, Catalog
    root = ROOT / "catalog/inspiration"
    ids = {entry["id"] for entry in Catalog(root).entries()}
    nonpublic = set()
    for package in sorted(p for p in root.iterdir() if (p / "catalog.json").is_file()):
        state = json.loads((package / "catalog.json").read_text())["entry"]["publish_state"]
        if state not in PUBLIC_STATES:
            nonpublic.add(package.name)
    assert nonpublic, "夹具目录中必须存在非公开包，才能验证入口过滤"
    assert nonpublic.isdisjoint(ids)
