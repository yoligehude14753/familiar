# 规则引擎拆包的**行为等价性**证明（WP-06 ④ / AR-08 / Review §2.5）：拆分前后同一输入 → 同一报告 JSON。
#
# 证据链三层，缺一层这条 DoD 就不算过：
#   ① **旧实现冻结进版本库**：`tests/fixtures/review/rules_engine_pre_split.py` 是拆包前那份 1482 行单体
#      （`fe69ec81:core/src/pam/review/rules_engine.py`）的原样字节，sha256 钉在下面对。谁改了这份「历史」必红
#      —— 判据不能跟着实现一起漂。
#   ② **产物冻结成 fixture**：`rules_equivalence_golden.json` 是**旧实现**在 8 个 Golden Case 的每一轮上的
#      `run_rules` 返回值的规范化 JSON（键排序 + 紧凑分隔符 + 中文不转义），逐轮带 sha256。
#      本文件第二条用例现场重跑旧实现，断言它与 golden 逐轮一致 —— 证明这 fixture 真的是旧实现的产物。
#   ③ **新实现与旧产物逐字节相同**：现在 `pam.review.rules` 四轴包跑出来的 findings，与 golden 逐轮
#      JSON 相等（不是「条数相同」、不是「axis 相同」，是整个对象树相等）。
#
# 跑：cd core && PYTHONPATH=src .venv/bin/python -m pytest tests/group/test_rules_equivalence.py -q
# 重新冻结（只有规格变了才该跑）：仓库根 `core/.venv/bin/python tools/group/freeze_rules_equivalence.py`
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from pam.review.rules_engine import ReviewContext, run_rules

REPO = Path(__file__).resolve().parents[3]
FIXTURES = REPO / "core" / "tests" / "fixtures" / "review"
LEGACY_SRC = FIXTURES / "rules_engine_pre_split.py"
GOLDEN = FIXTURES / "rules_equivalence_golden.json"
CASES = REPO / "eval" / "team" / "cases"

LEGACY_PIN = "83d8c79cdcbf35f32e3eadbe12951805c77a267cf59ee019a7c96bc1b88f8be8"
"""冻结单体的 sha256：`git show fe69ec81:core/src/pam/review/rules_engine.py | shasum -a 256`。"""

LEGACY_LINES = 1482
ALL_CASES = ("case1_finance", "case2_code", "case3_research", "case4_privacy",
             "case1_clean", "case2_clean", "case3_clean", "case4_clean")


# ---------------------------------------------------------------- 夹具装载（与 tools/group/freeze_rules_equivalence.py 同口径）
def rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def add_rows(root: Path) -> list[dict]:
    return [r for r in rows(root / ".familiar" / "iterations.jsonl") if r.get("op", "add") == "add"]


def ctx_kwargs(case: str, index: int) -> dict:
    root = CASES / case / "expected"
    adds = add_rows(root)
    row = adds[index]
    checkpoint = json.loads((root / ".familiar" / "checkpoints" / f"{row['it_id']}.json").read_text(encoding="utf-8"))
    session_file = root / ".familiar" / "sessions" / f"{row['session_id']}.jsonl"
    return {"project_root": root, "it": row, "session": {"records": rows(session_file)},
            "deliverables": [c["path"] for c in row.get("changes") or []],
            "external_actions": list(checkpoint.get("external_actions") or ()),
            "history": list(adds[:index])}


def canonical(findings: list[dict]) -> str:
    return json.dumps(findings, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@pytest.fixture(scope="module")
def golden() -> dict:
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def legacy():
    """旧实现（冻结源码）当独立模块 exec 起来；不注册成 `pam.*`，与当前实现完全隔离。"""
    spec = importlib.util.spec_from_file_location("pam_legacy_rules_engine_wp06", LEGACY_SRC)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = mod  # dataclasses 解析注解要能在 sys.modules 里找到本模块
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- ① 旧实现冻结没被动过
def test_frozen_legacy_source_is_the_pre_split_monolith() -> None:
    assert LEGACY_SRC.is_file(), "拆包前的单体必须冻结在 tests/fixtures/review/ 里（判据不能随时间消失）"
    data = LEGACY_SRC.read_bytes()
    assert hashlib.sha256(data).hexdigest() == LEGACY_PIN, "冻结的旧实现被改过：等价性判据失去意义"
    assert len(data.decode("utf-8").splitlines()) == LEGACY_LINES, "拆包前的单体是 1482 行"


def test_golden_records_its_lineage(golden: dict) -> None:
    assert golden["lineage"] == "fe69ec81:core/src/pam/review/rules_engine.py"
    assert golden["axis_order"] == ["context_sufficiency", "data_provenance", "constraint_drift",
                                    "workaround_detection"]
    assert golden["frozen_source"] == "core/tests/fixtures/review/rules_engine_pre_split.py"


# ---------------------------------------------------------------- ② golden 确实是旧实现的产物
def test_golden_is_reproducible_from_the_frozen_legacy(golden: dict, legacy) -> None:
    got = []
    for case in ALL_CASES:
        for index in range(len(add_rows(CASES / case / "expected"))):
            findings = legacy.run_rules(legacy.ReviewContext(**ctx_kwargs(case, index)))
            got.append((case, index, canonical(findings)))
    want = [(r["case"], r["index"], canonical(r["findings"])) for r in golden["runs"]]
    assert [(c, i) for c, i, _ in got] == [(c, i) for c, i, _ in want], "轮次覆盖不一致（case/轮次）"
    bad = [(c, i) for (c, i, text), (_c, _i, wtext) in zip(got, want) if text != wtext]
    assert not bad, f"golden 不是冻结旧实现的产物：{bad}（fixture 被手改过？）"


# ---------------------------------------------------------------- ③ 新实现 == 旧产物（逐字节）
def test_new_implementation_matches_the_frozen_output(golden: dict) -> None:
    bad: list[tuple[str, int]] = []
    total = 0
    for run in golden["runs"]:
        findings = run_rules(ReviewContext(**ctx_kwargs(run["case"], run["index"])))
        text = canonical(findings)
        total += len(findings)
        if findings != run["findings"] or hashlib.sha256(text.encode()).hexdigest() != run["findings_sha256"]:
            bad.append((run["case"], run["index"]))
    assert not bad, f"拆包后行为变了：{bad}（同一输入必须产出同一报告 JSON）"
    assert total == golden["total_findings"], "finding 总数也要一致（不是逐轮碰巧对上）"


def test_every_axis_is_exercised_by_the_frozen_runs(golden: dict) -> None:
    """冻结集不能只覆盖一条轴（否则「等价」是局部等价）。四轴各至少有一条 finding。"""
    seen = {f["axis"] for run in golden["runs"] for f in run["findings"]}
    assert seen == {"context_sufficiency", "data_provenance", "constraint_drift", "workaround_detection"}, seen


def test_severity_and_evidence_shape_is_identical(golden: dict) -> None:
    """拆包最容易悄悄丢的东西：严重度字段与证据数组。逐条比（顺序也算）。"""
    for run in golden["runs"]:
        now = run_rules(ReviewContext(**ctx_kwargs(run["case"], run["index"])))
        for old, new in zip(run["findings"], now):
            assert (old["id"], old["axis"], old["severity"]) == (new["id"], new["axis"], new["severity"])
            assert old.get("evidence") == new.get("evidence"), f"{run['case']}#{run['index']} 证据变了"
        assert len(run["findings"]) == len(now)
