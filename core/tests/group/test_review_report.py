# T-142 报告门禁与同源渲染：引用强制、规则事实优先、三档 verdict、JSON/MD 一致。
# 跑：cd core && .venv/bin/python -m pytest tests/group/test_review_report.py -q
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from pam.group_core.schemas.review import validate_review, verdict_for
from pam.review import (
    CitationSchemaGate,
    build_review,
    render_report_md,
    score_for,
    write_review_files,
)
from pam.review.rules_engine import ReviewContext, run_rules

REPO = Path(__file__).resolve().parents[3]
CASES = REPO / "eval" / "team" / "cases"
FIXTURE_CASES = ("case1_finance", "case2_code", "case3_research", "case1_clean")
BANNED = ("Core", "服务端", "同步", "sync", "中继")


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def build_ctx(case: str) -> ReviewContext:
    root = CASES / case / "expected"
    adds = [row for row in _rows(root / ".familiar" / "iterations.jsonl") if row.get("op", "add") == "add"]
    row = adds[-1]
    checkpoint = json.loads((root / ".familiar" / "checkpoints" / f"{row['it_id']}.json").read_text(encoding="utf-8"))
    return ReviewContext(
        project_root=root,
        it=row,
        session={"records": _rows(root / ".familiar" / "sessions" / f"{row['session_id']}.jsonl")},
        deliverables=tuple(change["path"] for change in row.get("changes") or []),
        external_actions=tuple(checkpoint.get("external_actions") or ()),
        history=tuple(adds[:-1]),
    )


def _finding(fid: str, axis: str = "data_provenance", severity: str = "blocker",
             claim: str = "交付物 §3.2 的 1.28 万元/吨在底稿里没有出处",
             fix: str = "删掉无源数字后重跑", evidence: list[dict] | None = None) -> dict:
    if evidence is None:
        evidence = [{"type": "file_quote", "path": "交付物/回复.md", "loc": "第 12 行", "quote": "1.28 万元/吨"}]
    return {"id": fid, "axis": axis, "severity": severity, "claim": claim, "evidence": evidence,
            "root_cause": {"checkpoint": "ck_0001", "detail": "示例"}, "fix_suggestion": fix}


def _review(findings: list[dict], **kwargs) -> dict:
    return build_review(
        "prj_demo", "it_0001", "default_reviewer", {"id": "m_default"},
        rule_findings=findings,
        scope={"mounts": ["<project>"], "sessions": ["sess_demo"], "ledger_rows": 1},
        cost={"tokens": 1200, "wall_ms": 3000},
        created_at="2026-12-11T22:05:00+08:00",
        **kwargs,
    )


# --------------------------------------------------------------------------- 引用强制
def test_finding_without_evidence_is_dropped() -> None:
    gate = CitationSchemaGate()
    kept = gate.reconcile([_finding("F1", evidence=[]), _finding("F2")])
    assert [f["id"] for f in kept] == ["F2"]
    assert gate.dropped and gate.dropped[0]["id"] == "F1"
    assert "evidence" in gate.dropped[0]["why"]


def test_evidence_without_anchor_is_dropped() -> None:
    gate = CitationSchemaGate()
    hollow = [{"type": "file_quote", "path": "", "loc": "", "quote": "", "detail": ""}]
    kept = gate.reconcile([_finding("F1", evidence=hollow)])
    assert kept == [], "证据既没有位置也没有原文，等于没有引用"
    assert gate.dropped and "位置" in gate.dropped[0]["why"]


def test_malformed_severity_is_dropped() -> None:
    gate = CitationSchemaGate()
    assert gate.reconcile([_finding("F1", severity="catastrophic")]) == []


# --------------------------------------------------------------------------- 规则事实优先
def test_model_only_finding_is_downgraded() -> None:
    gate = CitationSchemaGate()
    rules = [_finding("R1", claim="底稿里没有 1.28 万元/吨 这个数")]
    model = [_finding("M1", claim="整体口径不专业，建议重写整篇", evidence=[
        {"type": "file_quote", "path": "交付物/别的文件.md", "loc": "第 3 行", "quote": "无"}])]
    merged = gate.reconcile(rules, model)
    by_id = {row["claim"]: row for row in merged}
    assert by_id["底稿里没有 1.28 万元/吨 这个数"]["severity"] == "blocker"
    downgraded = by_id["整体口径不专业，建议重写整篇"]
    assert downgraded["severity"] == "major", "模型独断的 blocker 不能单独把结论拉到不通过"
    assert downgraded["root_cause"]["gate"] == "model_only_downgraded"


def test_model_finding_corroborated_by_rules_keeps_severity() -> None:
    gate = CitationSchemaGate()
    rules = [_finding("R1", claim="底稿里没有 1.28 万元/吨 这个数")]
    model = [_finding("M1", claim="1.28 万元/吨 这个数字查不到来源", evidence=[
        {"type": "file_quote", "path": "交付物/回复.md", "loc": "第 12 行", "quote": "1.28 万元/吨"}])]
    merged = gate.reconcile(rules, model)
    assert {row["id"]: row["severity"] for row in merged} == {"R1": "blocker", "M1": "blocker"}


def test_duplicate_model_finding_is_merged_into_rule_fact() -> None:
    rules = [_finding("R1", claim="底稿里没有 1.28 万元/吨 这个数")]
    model = [_finding("M1", claim="1.28 万元/吨 无出处")]
    review = build_review("prj_demo", "it_0001", "p", {"id": "m"}, rule_findings=rules, model_findings=model)
    assert len(review["findings"]) == 1, "同一处事实只留一条"
    assert review["findings"][0]["claim"] == "底稿里没有 1.28 万元/吨 这个数"


# --------------------------------------------------------------------------- verdict 三档
@pytest.mark.parametrize(
    ("severities", "verdict"),
    [
        (["blocker"], "fail"),
        (["blocker", "minor", "minor"], "fail"),
        (["major"], "suspect"),
        (["minor"], "pass"),
        (["minor", "minor"], "suspect"),
        ([], "pass"),
    ],
)
def test_verdict_three_buckets(severities: list[str], verdict: str) -> None:
    findings = [_finding(f"S{index}", severity=severity) for index, severity in enumerate(severities)]
    review = _review(findings)
    assert review["verdict"] == verdict
    assert review["verdict"] == verdict_for(review["findings"]), "verdict 必须与 findings 严重度一致"


def test_build_review_passes_schema_and_orders_by_severity() -> None:
    findings = [
        _finding("a", severity="minor", claim="提示项 A", fix="补一句口径说明"),
        _finding("b", severity="blocker", claim="阻断项 B", fix="删掉无源数字后重跑"),
        _finding("c", severity="major", claim="主要项 C", fix="补齐底稿"),
        _finding("d", axis="context_sufficiency", severity="blocker", claim="阻断项 D", fix="回退源头重做"),
    ]
    review = _review(findings)
    validated = validate_review(review)  # 不抛异常即通过
    assert [f["severity"] for f in validated["findings"]] == ["blocker", "blocker", "major", "minor"]
    assert [f["id"] for f in validated["findings"]] == ["F1", "F2", "F3", "F4"], "id 按排序后的顺序重编"
    assert validated["findings"][0]["axis"] == "context_sufficiency", "同严重度里源头问题排前面"


def test_score_tracks_severity_and_empty_is_full_marks() -> None:
    assert score_for([]) == 1.0
    assert score_for([_finding("a", severity="blocker")]) < score_for([_finding("a", severity="major")])
    assert score_for([_finding("a", severity="major")]) < score_for([_finding("a", severity="minor")])
    assert 0.0 <= score_for([_finding(f"x{i}") for i in range(10)]) <= 1.0


def test_pass_with_empty_findings_is_legal() -> None:
    review = _review([])
    assert review["verdict"] == "pass" and review["score"] == 1.0 and review["findings"] == []
    validate_review(review)
    md = render_report_md(review)
    assert "通过（pass）" in md
    assert "## 建议动作" in md
    assert "未发现需要整改的问题" in md


# --------------------------------------------------------------------------- JSON / MD 同源
@pytest.mark.parametrize("case", FIXTURE_CASES)
def test_report_md_matches_review_json(case: str) -> None:
    ctx = build_ctx(case)
    findings = run_rules(ctx)
    review = build_review(
        f"prj_{case}", ctx.it["it_id"], "default_reviewer", {"id": "m_default"},
        rule_findings=findings,
        scope={"mounts": ["<project>"], "sessions": [ctx.it["session_id"]], "ledger_rows": len(ctx.history) + 1},
        cost={"tokens": 31204, "wall_ms": 41000},
        created_at="2026-12-11T22:05:00+08:00",
    )
    md = render_report_md(review)
    label = {"pass": "通过", "suspect": "存疑", "fail": "不通过"}[review["verdict"]]
    assert f"结论：{label}（{review['verdict']}）" in md
    assert f"共 {len(review['findings'])} 条结论" in md
    for finding in review["findings"]:
        assert f"### {finding['id']} · {finding['axis']}" in md, f"report.md 漏了 {finding['id']}"
        assert finding["claim"] in md, "claim 必须原样出现在报告里"
        for item in finding["evidence"]:
            if item.get("path"):
                assert str(item["path"]) in md
    # 「结论 → 阻断项 → 主要项 → 提示项 → 建议动作」的骨架顺序
    heads = [line for line in md.splitlines() if line.startswith("## ")]
    assert heads[:1] == ["## 结论"]
    assert heads[-1] == "## 建议动作"
    assert heads.index("## 结论") < heads.index("## 建议动作")
    for severity, head in (("blocker", "## 阻断项"), ("major", "## 主要项"), ("minor", "## 提示项")):
        if any(f["severity"] == severity for f in review["findings"]):
            assert head in heads


def test_report_first_action_comes_from_first_finding() -> None:
    ctx = build_ctx("case3_research")
    review = build_review(
        "prj_case3", ctx.it["it_id"], "default_reviewer", {"id": "m_default"},
        rule_findings=run_rules(ctx),
        scope={"mounts": ["<project>"], "ledger_rows": len(ctx.history) + 1},
    )
    md = render_report_md(review)
    section = md.split("## 建议动作", 1)[1]
    bullets = [line.strip() for line in section.splitlines() if line.strip().startswith("- ")]
    assert bullets, "建议动作段至少一条"
    assert "弃用" in bullets[0] and "回退源头" in bullets[0], bullets[0]
    assert bullets[0].lstrip("- ").strip() == review["findings"][0]["fix_suggestion"]


@pytest.mark.parametrize("case", FIXTURE_CASES)
def test_report_has_no_banned_user_visible_words(case: str) -> None:
    review = build_review(
        f"prj_{case}", "it_0001", "default_reviewer", {"id": "m_default"},
        rule_findings=run_rules(build_ctx(case)),
        scope={"mounts": ["<project>"], "ledger_rows": 1},
    )
    md = render_report_md(review)
    for word in BANNED:
        assert word not in md, f"报告里出现了禁用词：{word}"
    assert not re.search(r"commit|branch|merge|rebase", md, re.I), "报告里不能出现版本管理术语"


def test_write_review_files_writes_both_from_one_source(tmp_path: Path) -> None:
    ctx = build_ctx("case2_code")
    review = build_review(
        "prj_case2", ctx.it["it_id"], "default_reviewer", {"id": "m_default"},
        rule_findings=run_rules(ctx), scope={"mounts": ["<project>"], "ledger_rows": 3},
    )
    json_path, md_path = write_review_files(review, tmp_path / "reviews" / ctx.it["it_id"])
    on_disk = json.loads(Path(json_path).read_text(encoding="utf-8"))
    assert on_disk == json.loads(json.dumps(review)), "落盘的就是同一份 review"
    assert validate_review(on_disk)["verdict"] == review["verdict"]
    md = Path(md_path).read_text(encoding="utf-8")
    assert f"结论：不通过（{review['verdict']}）" in md
    for finding in on_disk["findings"]:
        assert finding["id"] in md
