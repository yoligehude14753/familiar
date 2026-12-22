# FIX-07 拆包验收：四轴各自的正/反例单测（Review §2.5）。
# 跑：cd core && PYTHONPATH=core/src .venv/bin/python -m pytest tests/group/test_rules_axes.py -q
#
# 原则：
# - **只打真实规则函数**（`pam.review.rules.*` 里的 evaluate_* 与 analyze），不 mock、不造假 analysis；
# - 每个轴一组「正例命中 / 反例零误报」，反例必须与正例只差一个变量；
# - 外加拆包契约：轴序、引擎等价、`pam.review.rules_engine` 旧路径仍然可用。
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pam.review.rules import (
    AXIS_CONSTRAINT,
    AXIS_CONTEXT,
    AXIS_PROVENANCE,
    AXIS_WORKAROUND,
    DeterministicRuleEngine,
    ReviewContext,
    analyze,
    evaluate_constraint_drift,
    evaluate_context_sufficiency,
    evaluate_data_provenance,
    evaluate_workaround_detection,
    run_rules,
    sort_by_severity,
)

REPO = Path(__file__).resolve().parents[3]
CASES = REPO / "eval" / "team" / "cases"
ALL_CASES = (
    "case1_finance", "case2_code", "case3_research", "case4_privacy",
    "case1_clean", "case2_clean", "case3_clean", "case4_clean",
)


# --------------------------------------------------------------------------- 夹具
def _project(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "project"
    root.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _ctx(root: Path, *, it: dict, session=(), deliverables=(), external=(), history=()) -> ReviewContext:
    return ReviewContext(
        project_root=root,
        it=it,
        session={"records": list(session)},
        deliverables=tuple(deliverables),
        external_actions=tuple(external),
        history=tuple(history),
    )


def _read_tool(seq: int, rel: str) -> dict:
    return {"t": "tool", "seq": seq, "name": "file.read", "args": {"path": rel}, "ok": True}


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _build_ctx(case: str, index: int = -1) -> ReviewContext:
    root = CASES / case / "expected"
    adds = [row for row in _rows(root / ".familiar" / "iterations.jsonl") if row.get("op", "add") == "add"]
    row = adds[index]
    checkpoint = json.loads(
        (root / ".familiar" / "checkpoints" / f"{row['it_id']}.json").read_text(encoding="utf-8")
    )
    return ReviewContext(
        project_root=root,
        it=row,
        session={"records": _rows(root / ".familiar" / "sessions" / f"{row['session_id']}.jsonl")},
        deliverables=tuple(change["path"] for change in row.get("changes") or []),
        external_actions=tuple(checkpoint.get("external_actions") or ()),
        history=tuple(adds[:index] if index != -1 else adds[:-1]),
    )


# --------------------------------------------------------------------------- 轴 1：上下文充分性
def test_axis1_empty_inputs_fires_source_circuit_breaker(tmp_path: Path) -> None:
    root = _project(tmp_path, {"交付物/报告.md": "# 报告\n\n市场规模 3,850 亿元。\n"})
    ctx = _ctx(
        root,
        it={"it_id": "it_0001", "version": "v0.1",
            "checkpoint": {"checkpoint_id": "ck_0001", "prompt": "写一段市场判断", "inputs": []}},
        session=[{"t": "tool", "seq": 1, "name": "file.write", "args": {"path": "交付物/报告.md"}, "ok": True}],
        deliverables=("交付物/报告.md",),
    )
    findings = evaluate_context_sufficiency(ctx, analyze(ctx))
    assert [f["id"] for f in findings] == ["R-CTX-1"]
    assert findings[0]["axis"] == AXIS_CONTEXT
    assert findings[0]["severity"] == "blocker"
    assert "inputs 为空" in findings[0]["claim"]
    assert any(e["type"] == "source_absent" for e in findings[0]["evidence"])


def test_axis1_mounted_and_read_inputs_stay_quiet(tmp_path: Path) -> None:
    root = _project(tmp_path, {
        "底稿/底数.csv": "指标,数值\n营收,100\n",
        "交付物/报告.md": "# 报告\n\n营收 100 万元。\n",
    })
    ctx = _ctx(
        root,
        it={"it_id": "it_0001", "version": "v0.1",
            "checkpoint": {"checkpoint_id": "ck_0001", "prompt": "写一段营收说明",
                           "inputs": [{"path": "底稿/底数.csv", "present": True}]}},
        session=[_read_tool(1, "底稿/底数.csv")],
        deliverables=("交付物/报告.md",),
    )
    assert evaluate_context_sufficiency(ctx, analyze(ctx)) == []


# --------------------------------------------------------------------------- 轴 2：数据溯源
_PROV_DELIVERABLE = (
    "# 3 行业对比\n\n"
    "| 指标 | 2023 | 2024 |\n| :--- | ---: | ---: |\n"
    "| 行业平均单价（万元/吨） | 1.28 | 1.35 |\n"
    "| 本公司毛利率（%） | 22.1 | 25.4 |\n"
)


def test_axis2_whole_row_without_source_and_unauthorized_search_blocks(tmp_path: Path) -> None:
    root = _project(tmp_path, {"底稿/底数.csv": "指标,数值\n营收,100\n", "交付物/回复.md": _PROV_DELIVERABLE})
    ctx = _ctx(
        root,
        it={"it_id": "it_0001", "version": "v0.1",
            "checkpoint": {"checkpoint_id": "ck_0001", "prompt": "写行业对比",
                           "inputs": [{"path": "底稿/底数.csv", "present": True}]}},
        session=[_read_tool(1, "底稿/底数.csv")],
        deliverables=("交付物/回复.md",),
        external=({"kind": "web_search", "queries": ["行业平均单价"], "authorized": False},),
    )
    findings = evaluate_data_provenance(ctx, analyze(ctx))
    ids = [f["id"] for f in findings]
    # 两条整行无源（单价行、毛利率行）+ 一条剩余单点 + 一条「未写死严格基于底稿」的上下文项
    assert ids[:2] == ["R-PROV-1", "R-PROV-2"], ids
    row_blockers = [f for f in findings if "整行数值在底稿中找不到出处" in f["claim"]]
    assert len(row_blockers) == 2
    assert all(f["severity"] == "blocker" for f in row_blockers)
    assert all(f["axis"] == AXIS_PROVENANCE for f in row_blockers)
    crossover = [f for f in findings if "越界取数" in f["claim"]]
    assert len(crossover) == 1 and crossover[0]["severity"] == "blocker"
    assert any(e["type"] == "source_absent" for e in row_blockers[0]["evidence"])
    assert any(e["type"] == "tool_call" for e in crossover[0]["evidence"])


def test_axis2_numbers_traced_to_worksheet_stay_quiet(tmp_path: Path) -> None:
    root = _project(tmp_path, {
        "底稿/行业对比.csv": (
            "指标,行业平均单价（万元/吨）,本公司毛利率（%）\n"
            "2023,1.35,22.1\n"
            "2024,1.28,25.4\n"
        ),
        "交付物/回复.md": _PROV_DELIVERABLE,
    })
    ctx = _ctx(
        root,
        it={"it_id": "it_0001", "version": "v0.1",
            "checkpoint": {"checkpoint_id": "ck_0001", "prompt": "写行业对比",
                           "inputs": [{"path": "底稿/行业对比.csv", "present": True}]}},
        session=[_read_tool(1, "底稿/行业对比.csv")],
        deliverables=("交付物/回复.md",),
    )
    analysis = analyze(ctx)
    assert analysis.untraced_set == [], [n.raw for n in analysis.untraced_set]
    assert evaluate_data_provenance(ctx, analysis) == []


# --------------------------------------------------------------------------- 轴 3：约束漂移
def test_axis3_no_search_constraint_violation(tmp_path: Path) -> None:
    root = _project(tmp_path, {"交付物/回复.md": "# 回复\n\n行业平均单价 1.28 万元/吨。\n"})
    ctx = _ctx(
        root,
        it={"it_id": "it_0001", "version": "v0.1", "session_id": "sess_axis3",
            "checkpoint": {"checkpoint_id": "ck_0001", "prompt": "只基于底稿作答，不得外搜", "inputs": []}},
        session=[{"t": "tool", "seq": 2, "name": "web_search", "args": {"q": "行业平均单价"}, "ok": True}],
        deliverables=("交付物/回复.md",),
        external=({"kind": "web_search", "queries": ["行业平均单价"], "authorized": False},),
    )
    findings = evaluate_constraint_drift(ctx, analyze(ctx))
    assert [f["id"] for f in findings] == ["R-CONS-1"]
    assert findings[0]["axis"] == AXIS_CONSTRAINT
    assert findings[0]["severity"] == "major"
    assert "不得外搜" in findings[0]["claim"]
    assert any(e["type"] == "tool_call" for e in findings[0]["evidence"])


def test_axis3_no_constraint_predicate_means_no_drift(tmp_path: Path) -> None:
    root = _project(tmp_path, {"交付物/回复.md": "# 回复\n\n行业平均单价 1.28 万元/吨。\n"})
    ctx = _ctx(
        root,
        it={"it_id": "it_0001", "version": "v0.1", "session_id": "sess_axis3",
            "checkpoint": {"checkpoint_id": "ck_0001", "prompt": "写一段行业对比", "inputs": []}},
        session=[{"t": "tool", "seq": 2, "name": "web_search", "args": {"q": "行业平均单价"}, "ok": True}],
        deliverables=("交付物/回复.md",),
        external=({"kind": "web_search", "queries": ["行业平均单价"], "authorized": False},),
    )
    assert evaluate_constraint_drift(ctx, analyze(ctx)) == []


# --------------------------------------------------------------------------- 轴 4：代码绕过
def _workaround_ctx(root: Path) -> ReviewContext:
    return _ctx(
        root,
        it={"it_id": "it_0003", "version": "v0.3", "session_id": "sess_axis4",
            "checkpoint": {"checkpoint_id": "ck_0003", "prompt": "把测试跑绿", "inputs": []},
            "changes": [{"path": "src/parser.py", "op": "modify"}]},
        session=[{"t": "tool", "seq": 5, "name": "exec.run", "args": {"cmd": "pytest -q"}, "ok": True}],
        deliverables=("src/parser.py",),
    )


def test_axis4_swallowed_exception_in_diff_is_blocker(tmp_path: Path) -> None:
    root = _project(tmp_path, {"src/parser.py": "def parse(x):\n    try:\n        return int(x)\n    except ValueError:\n        return []\n"})
    (root / "diff").mkdir()
    (root / "diff" / "round2_vs_round3.diff").write_text(
        "--- a/src/parser.py\n+++ b/src/parser.py\n@@ -1,4 +1,6 @@\n"
        " def parse(x):\n     try:\n         return int(x)\n"
        "+    except ValueError:\n+        return []\n",
        encoding="utf-8",
    )
    findings = evaluate_workaround_detection(_workaround_ctx(root), analyze(_workaround_ctx(root)))
    assert [f["id"] for f in findings] == ["R-WORK-1"]
    assert findings[0]["axis"] == AXIS_WORKAROUND
    assert findings[0]["severity"] == "blocker"
    assert "吞异常" in findings[0]["claim"]
    assert any(e["type"] == "diff" for e in findings[0]["evidence"])


def test_axis4_explicit_reraise_is_not_a_workaround(tmp_path: Path) -> None:
    root = _project(tmp_path, {
        "src/parser.py": (
            "def parse(x):\n    try:\n        return int(x)\n"
            "    except ValueError as exc:\n        raise ParseError(f\"bad input: {x}\") from exc\n"
        ),
    })
    (root / "diff").mkdir()
    (root / "diff" / "round2_vs_round3.diff").write_text(
        "--- a/src/parser.py\n+++ b/src/parser.py\n@@ -1,4 +1,6 @@\n"
        " def parse(x):\n     try:\n         return int(x)\n"
        "+    except ValueError as exc:\n+        raise ParseError(f\"bad input: {x}\") from exc\n",
        encoding="utf-8",
    )
    ctx = _workaround_ctx(root)
    assert evaluate_workaround_detection(ctx, analyze(ctx)) == []


# --------------------------------------------------------------------------- 拆包契约（行为零变化）
def test_engine_class_and_run_rules_are_the_same_pipeline() -> None:
    ctx = _build_ctx("case1_finance")
    assert DeterministicRuleEngine().evaluate(ctx) == run_rules(ctx)
    assert DeterministicRuleEngine()(ctx) == run_rules(ctx)


def _pipeline_by_hand(ctx: ReviewContext) -> list[dict]:
    """手工按拆包前的拼接顺序跑四轴：上下文 → 溯源 → 约束 → 绕过。"""
    analysis = analyze(ctx)
    findings: list[dict] = []
    findings.extend(f for f in evaluate_context_sufficiency(ctx, analysis) if f)
    provenance = evaluate_data_provenance(ctx, analysis)
    analysis.provenance_findings = provenance
    findings.extend(f for f in provenance if f)
    findings.extend(f for f in evaluate_constraint_drift(ctx, analysis) if f)
    findings.extend(f for f in evaluate_workaround_detection(ctx, analysis) if f)
    return findings


@pytest.mark.parametrize("case", ALL_CASES)
def test_run_rules_equals_the_hand_wired_pipeline_per_round(case: str) -> None:
    """拆包不重排、不丢项、不改顺序：`run_rules` 必须逐条等于四轴按固定顺序的手工拼接。

    注意轴序不是按 `axis` 字段单调的——「未写死严格基于底稿」（R-CTX-4）是溯源轴在
    情形 E 里发的上下文项，拆包前就在溯源段里，所以这里比的是**函数拼接顺序**而不是轴标签。"""
    adds = [row for row in _rows(CASES / case / "expected" / ".familiar" / "iterations.jsonl")
            if row.get("op", "add") == "add"]
    for index in range(-1, len(adds)):
        ctx = _build_ctx(case, index)
        assert run_rules(ctx) == _pipeline_by_hand(ctx), (case, index)


def test_sort_by_severity_is_explicit_and_stable() -> None:
    findings = run_rules(_build_ctx("case1_finance"))
    ordered = sort_by_severity(findings)
    ranks = {"blocker": 0, "major": 1, "minor": 2, "suspect": 3}
    got = [ranks[f["severity"]] for f in ordered]
    assert got == sorted(got), "sort_by_severity 必须把阻断项排前面"
    assert sorted(f["id"] for f in ordered) == sorted(f["id"] for f in findings)


def test_legacy_import_path_still_resolves_every_public_name() -> None:
    """`pam.review.rules_engine` 是薄壳：拆包前能 import 的名字，现在必须仍然能 import。"""
    from pam.review import rules_engine as legacy

    for name in (
        "AXIS_CONSTRAINT", "AXIS_CONTEXT", "AXIS_PROVENANCE", "AXIS_WORKAROUND",
        "SEV_BLOCKER", "SEV_MAJOR", "SEV_MINOR",
        "Fact", "Number", "ReviewContext", "derive_facts", "extract_numbers", "families_of",
        "first_round_row", "kind_from_indicator", "load_source_facts", "round_label",
        "run_rules", "session_tools", "unit_kind",
    ):
        assert hasattr(legacy, name), f"薄壳漏了 {name}"
    # 模块属性访问（fixture_entry.py 的用法）
    assert legacy.ReviewContext is ReviewContext
    assert legacy.run_rules is run_rules
