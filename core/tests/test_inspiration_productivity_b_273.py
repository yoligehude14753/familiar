import json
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
PACKAGE = ROOT / "catalog/inspiration/b-273"
SCRIPT = PACKAGE / "scripts/compare_quotes.py"
MATERIALS = PACKAGE / "fixtures"


def run(out, *overrides):
    subprocess.run([sys.executable, "-I", str(SCRIPT), "--materials", str(MATERIALS), "--out", str(out), *overrides], check=True, capture_output=True, text=True)
    return json.loads((out / "result.json").read_text())


def test_quote_totals_come_from_authorized_sources_and_workbook(tmp_path):
    result = run(tmp_path / "baseline")
    assert result["annual_totals"] == {"A": 143600.0, "B": 155000.0, "C": 131796.0}
    assert result["recommended_lowest"] == "C"
    assert result["run_id"] is None
    assert (tmp_path / "baseline/报价比较.xlsx").is_file()


def test_changed_quantities_change_result(tmp_path):
    baseline = run(tmp_path / "base")
    changed = run(tmp_path / "changed", "--working-days", "260", "--carpet-cleans", "5", "--monthly-supplies", "2200")
    assert changed["annual_totals"] == {"A": 145100.0, "B": 158800.0, "C": 137424.0}
    assert changed["annual_totals"] != baseline["annual_totals"]
    assert changed["quantities"]["carpet_cleans"] == 5
