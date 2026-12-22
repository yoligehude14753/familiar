from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)

SCRIPT = Path(__file__).parents[1] / "catalog" / "inspiration" / "b-240" / "scripts" / "build_budget.py"
spec = importlib.util.spec_from_file_location("budget_adapter", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_fictional_fixture_preserves_known_ledger_reconciliation():
    fixture = SCRIPT.parents[1] / "fixtures" / "demo"
    _, wx = module.read_export(fixture / "wechat-2026-10.csv", "wechat")
    _, ap = module.read_export(fixture / "alipay-2026-10.csv", "alipay")
    budget = module.budget_rows(fixture / "budget.md")
    rows = wx + ap
    duplicate = module.classify(rows, module.DEFAULT_MAP, ["小周", "小林", "林晓"])
    net = round(sum(r["amount"] if r["included"] == "计入" else -r["amount"] if r["included"] == "冲减" else 0 for r in rows), 2)
    pending = [r for r in rows if r["included"] == "计入" and r["category"] == "待确认"]
    assert len(rows) == 65
    assert duplicate == pytest.approx(256.90)
    assert net == pytest.approx(10447.40)
    assert len(pending) == 1
    assert round(sum(r["amount"] for r in pending), 2) == pytest.approx(50.00)
    assert round(sum(x[1] for x in budget), 2) == 9000.00
    assert module.transfer_names_from_budget(fixture / "budget.md") == ["小周", "小林"]
    assert "=SUMIF(\\'分类汇总\\'!A:A,A{idx},\\'分类汇总\\'!B:B)" in SCRIPT.read_text()
    rows_without_explicit_names = wx + ap
    module.classify(rows_without_explicit_names, module.DEFAULT_MAP, module.transfer_names_from_budget(fixture / "budget.md"))
    assert [r for r in rows_without_explicit_names if r["reason"] == "家庭成员互转"]
    reasons = {r["reason"] for r in rows_without_explicit_names}
    assert "交易关闭或失败" in reasons
    assert "退款冲减原消费" in reasons


def test_unknown_counterparty_remains_pending():
    row = {"time":"2026-10-01 10:00:00", "source":"wechat", "transaction_id":"authorized-input-id",
           "counterparty":"unmapped", "status":"支付成功", "direction":"支出", "description":"item",
           "type":"商户消费", "amount":1.0, "included":"待分类", "reason":"", "row":2}
    module.classify([row], {}, [])
    assert row["included"] == "计入"
    assert row["category"] == "待确认"
