from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path

import pytest
# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)

SCRIPT = Path(__file__).parents[1] / "catalog" / "inspiration" / "b-007" / "scripts" / "build_report.py"
spec = importlib.util.spec_from_file_location("company_research_adapter", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def row(metric, value, kind="actual", disclosed="2026-01-15", filing="2026-01-14", unit="USD"):
    return {"ticker": "TEST", "period": "FY2025", "kind": kind, "metric": metric, "value": value,
            "unit": unit, "filing_date": filing, "disclosed_at": disclosed, "source_url": "https://example.invalid/filing"}


def test_report_calculates_ratio_and_keeps_fact_kinds_separate():
    facts = [row("revenue", 200), row("net_income", 20), row("revenue", 250, "estimate")]
    report, ratios = module.make_report(facts, date(2026, 2, 1))
    assert ratios == [{"kind": "actual", "period": "FY2025", "metric": "net_margin", "value": 0.1,
                       "unit": "ratio", "formula": "net_income / revenue",
                       "sources": ["https://example.invalid/filing"] * 2, "disclosed_at": "2026-01-15"}]
    assert "estimate | FY2025 | revenue | 250" in report
    assert "actual | FY2025 | revenue | 200" in report


def test_report_rejects_post_cutoff_disclosure(tmp_path):
    source = tmp_path / "facts.csv"
    source.write_text("ticker,period,kind,metric,value,unit,filing_date,disclosed_at,source_url\n"
                      "TEST,FY2025,actual,revenue,200,USD,2026-01-14,2026-02-02,https://example.invalid/x\n")
    with pytest.raises(ValueError, match="after the research as-of"):
        module.load_rows(source, date(2026, 2, 1))
