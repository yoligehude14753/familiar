import json
import os
from pathlib import Path
import subprocess
import sys


import pytest
# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)
ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "catalog/inspiration/a-017"


def test_archive_adapter_requires_confirmation_and_is_reversible(tmp_path):
    subprocess.run([sys.executable, "-I", str(PACKAGE / "scripts/verify_local.py"), "--out", str(tmp_path / "run")], check=True)
    result = json.loads((tmp_path / "run/acceptance.json").read_text())
    assert result["run_id"] is None
    assert all("confirmation_required" in item for item in result["passed_checks"] if item.endswith("confirmation_required"))
    assert len(result["passed_checks"]) == 6
    assert sum("undo_restores_paths" in item for item in result["passed_checks"]) == 2
