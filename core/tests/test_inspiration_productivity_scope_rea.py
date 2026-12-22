from __future__ import annotations

import importlib.util
from pathlib import Path
import pytest

# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)

SCRIPT = Path(__file__).parents[1] / "catalog" / "inspiration" / "scope-rea" / "scripts" / "analyze_js.py"
spec = importlib.util.spec_from_file_location("rea_static_source_adapter", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_upstream_source_graph_cites_checkout_and_tax_chain():
    root = SCRIPT.parents[1] / "fixtures" / "upstream-javascript-recovery" / "scripts" / "fixtures" / "javascript-recovery" / "code-split"
    result = module.analyze(root, Path("entry.mjs"))
    files = {x["file"] for x in result["file_graph"]}
    assert files == {"entry.mjs", "checkout.mjs", "shared.mjs"}
    claims = {(x["file"], x["line"]) for x in result["evidence"]}
    assert {("entry.mjs", 3), ("checkout.mjs", 3), ("checkout.mjs", 5),
            ("shared.mjs", 10), ("shared.mjs", 14)} <= claims
    assert result["analysis_mode"] == "static_source_text_only"
    assert result["runtime_observed"] is False
    assert result["target_executed"] is False
