from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from inspiration_state import assert_state_consistent
# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)

PACKAGE = Path(__file__).parents[1] / "catalog" / "inspiration" / "scope-market-monitor"
SCRIPT = PACKAGE / "scripts" / "evaluate.py"
spec = importlib.util.spec_from_file_location("market_monitor_adapter", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_rule_rejects_timezone_naive_window():
    rule = {
        "id": "r", "symbols": ["A"], "source": "provider", "logic": "AND",
        "conditions": [{"field": "close", "operator": "gte", "threshold": 10, "unit": "currency"}],
        "window_start": "2026-01-01T09:00:00", "window_end": "2026-01-01T16:00:00+08:00",
        "max_age_seconds": 60, "cooldown_seconds": 30,
    }
    with pytest.raises(ValueError, match="timezone"):
        module.validate_rule(rule)


def test_change_percent_requires_fraction_unit():
    rule = {
        "id": "r", "symbols": ["A"], "source": "provider", "logic": "OR",
        "conditions": [{"field": "change_pct", "operator": "gte", "threshold": 0.03, "unit": "percent"}],
        "window_start": "2026-01-01T09:00:00+08:00", "window_end": "2026-01-01T16:00:00+08:00",
        "max_age_seconds": 60, "cooldown_seconds": 30,
    }
    with pytest.raises(ValueError, match="fraction"):
        module.validate_rule(rule)


def quote(symbol, quote_at, observed_at, change, amount):
    return {"symbol": symbol, "name": symbol, "source": "sina_hq", "as_of": quote_at, "observed_at": observed_at,
            "close": 10, "change_pct": change, "abs_change_pct": abs(change), "volume": 1, "amount": amount}


def test_fixture_rules_fire_only_on_fresh_quotes_inside_trading_hours():
    rules = json.loads((PACKAGE / "fixtures/demo/watchlist.json").read_text())
    fresh = [quote("sz300750", "2026-11-05T13:20:00+08:00", "2026-11-05T13:20:30+08:00", 0.05, 1.3e10),
             quote("sh600519", "2026-11-05T13:20:00+08:00", "2026-11-05T13:20:30+08:00", -0.001, 3e9)]
    result = module.evaluate_all(fresh, rules, "2026-11-05T13:20:30+08:00", mode="live")
    assert {(a["rule_id"], a["symbol"]) for a in result["alerts"]} == {("big-move", "sz300750"), ("heavy-turnover", "sz300750")}
    assert result["status"] == "live_snapshot_checked" and result["sent"] is False
    # 午间休市：行情停在 11:30，12:00 取数时已超过 180 秒
    lunch = [quote("sz300750", "2026-11-05T11:30:00+08:00", "2026-11-05T11:40:00+08:00", 0.05, 1.3e10)]
    stale = module.evaluate_all(lunch, rules, "2026-11-05T11:40:00+08:00", mode="live")
    assert stale["alerts"] == [] and {d["reason"] for d in stale["decisions"]} == {"stale_quote"}


def test_state_matches_evidence():
    assert_state_consistent(PACKAGE)
