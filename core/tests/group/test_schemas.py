# T-101 契约用例：project.json / iterations.jsonl / review.json / bundle.json 四份 schema 的校验器。
# 这是什么：把 Group 计划 §3.2 的强校验规则逐条钉成可执行断言——正例证明「合法数据补默认值后能过」，
#           反例证明「每条硬规则各自会拒」；坏行容忍、schema_too_new、evidence 缺失、verdict 一致性各有专测。
# 用法：cd core && .venv/bin/python -m pytest tests/group/test_schemas.py -q
# 依赖：pam.group_core.schemas / pam.group_core.errors（纯函数，无 App、无数据库、无网络）。
from __future__ import annotations

import json
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from pam.group_core.errors import GroupError
from pam.group_core.schemas import (
    ITERATION_SUMMARY_MAX,
    SCHEMA_VERSION,
    validate_bundle,
    validate_iteration,
    validate_iterations_file,
    validate_jsonl,
    validate_project,
    validate_review,
    verdict_for,
)

Mutate = Callable[[dict[str, Any]], None]


# ---------------------------------------------------------------------------
# 夹具：四份 schema 各一份「最小但字段齐全」的基线，反例只在基线上改一处
# ---------------------------------------------------------------------------


def project(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "project_id": "prj_7f3c1a",
        "name": "某项目证监会二轮反馈",
        "kind": "finance",
        "created_at": "2026-12-11T19:00:00+08:00",
        "created_by": "mem_zhangsan",
        "owner": "mem_zhangsan",
        "root": ".",
        "visibility": "team",
        "members": [
            {"member_id": "mem_zhangsan", "role": "owner"},
            {"member_id": "mem_lisi", "role": "editor"},
            {"member_id": "mem_wangwu", "role": "reviewer"},
        ],
        "defaults": {"session_visibility": "inherit", "review_profile": "default_reviewer", "sensitive_scan": "on"},
        "sensitive_rules": ["default_v1", "finance_v1"],
        "quota": {"bundle_max_bytes": 2147483648, "review_tokens_per_day": 400000},
        "sync": {"mode": "auto", "channel": "relay", "last_published": "it_0007"},
    }
    base.update(over)
    return base


def iteration(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "op": "add",
        "it_id": "it_0007",
        "project_id": "prj_7f3c1a",
        "version": "v0.2",
        "parent": "it_0006",
        "at": "2026-12-11T21:40:12+08:00",
        "by": "mem_zhangsan",
        "session_id": "sess_20261211_02",
        "checkpoint": {
            "id": "ck_0007",
            "prompt": "参考北交所同类公司第五章逻辑，补全毛利率变动分析",
            "inputs": [{"path": "底稿/2025财务明细.xlsx", "sha": "a" * 64, "bytes": 281034, "present": True}],
            "model": {"id": "deepseek-chat", "profile": "default"},
            "tools_allowed": ["file.read", "exec.run"],
            "external_actions": [{"kind": "web_search", "count": 2, "queries": ["行业均价"], "authorized": False}],
        },
        "changes": [
            {"path": "交付物/反馈意见_v2.docx", "op": "modify", "bytes": 91234, "summary": "新增 3.2 节"},
            {"path": "交付物/反馈意见_v2.md", "op": "add", "bytes": 8112},
        ],
        "summary": "补齐毛利率同比变动原因及行业对比段落",
        "flags": ["external_unverified", "context_gap"],
        "review": {"id": "rv_0012", "verdict": "suspect", "score": 0.42},
        "visibility": "team",
    }
    base.update(over)
    return base


def finding(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "F1",
        "axis": "data_provenance",
        "severity": "blocker",
        "claim": "交付物 §3.2 中「行业平均单价 1.28 万元/吨」在底稿中不存在",
        "evidence": [
            {"type": "file_quote", "path": "交付物/反馈意见_v2.docx", "loc": "§3.2 表 2",
             "quote": "行业平均单价 1.28 万元/吨"},
            {"type": "source_absent", "path": "底稿/2025财务明细.xlsx", "searched_cols": ["营收", "成本"]},
        ],
        "root_cause": {"checkpoint": "ck_0007", "detail": "提示词未写死「严格基于底稿」"},
        "fix_suggestion": "在 Checkpoint 0 增加约束，补齐底稿后重跑",
    }
    base.update(over)
    return base


def review(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "review_id": "rv_0012",
        "project_id": "prj_7f3c1a",
        "iteration": "it_0007",
        "created_at": "2026-12-11T21:55:00+08:00",
        "profile": "default_reviewer",
        "model": {"id": "deepseek-chat", "role": "reviewer"},
        "scope": {"mounts": ["<project>"], "readonly": True, "sessions": ["sess_20261211_02"], "ledger_rows": 7},
        "verdict": "fail",
        "score": 0.42,
        "findings": [finding()],
        "cost": {"tokens": 31204, "wall_ms": 41000},
        "limits": {"timeout": False, "truncated": []},
    }
    base.update(over)
    return base


def bundle(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "project_id": "prj_7f3c1a",
        "team_id": "tm_2a91",
        "built_at": "2026-12-11T21:41:00+08:00",
        "ledger_upto": "it_0007",
        "ledger_rows_sha": "b" * 64,
        "objects": [
            {"path": ".familiar/iterations.jsonl", "sha256": "c" * 64, "bytes": 8421, "mode": "append", "offset": 7120},
            {"path": "交付物/反馈意见_v2.docx", "sha256": "d" * 64, "bytes": 91234},
            {"path": "底稿/2025财务明细.xlsx", "sha256": "e" * 64, "bytes": 281034, "chunked": True, "chunks": 5},
        ],
        "excluded": [{"path": ".familiar/bundles/", "why": "sync_intermediate"}],
        "signature": "sig_v1:cd12",
    }
    base.update(over)
    return base


def without(obj: dict[str, Any], *keys: str) -> None:
    """反例用：把若干字段从基线上摘掉（模拟「必填字段缺失」）。"""
    for key in keys:
        obj.pop(key, None)


def finding_without(*keys: str) -> dict[str, Any]:
    """反例用：一条摘掉指定字段的 finding（finding() 的结果是新建的，随便改）。"""
    broken = finding()
    without(broken, *keys)
    return broken


# ---------------------------------------------------------------------------
# project.json
# ---------------------------------------------------------------------------


def test_project_accepts_baseline_and_keeps_field_order() -> None:
    out = validate_project(project())
    assert out["schema"] == SCHEMA_VERSION
    assert [m["member_id"] for m in out["members"]] == ["mem_zhangsan", "mem_lisi", "mem_wangwu"]
    assert out["quota"]["bundle_max_bytes"] == 2147483648


def test_project_fills_defaults_when_optional_sections_are_empty() -> None:
    src = project(defaults={}, quota={}, sync={})
    without(src, "created_at", "created_by", "root", "acl")
    out = validate_project(src)
    assert out["defaults"] == {"session_visibility": "inherit", "review_profile": "default_reviewer", "sensitive_scan": "on"}
    assert out["quota"] == {"bundle_max_bytes": None, "review_tokens_per_day": None}  # None = 继承团队策略
    assert out["sync"] == {"mode": "auto", "channel": None, "last_published": None}
    assert out["created_by"] == "mem_zhangsan"
    assert out["root"] == "." and out["acl"] == [] and out["created_at"] is None


def test_project_accepts_two_tiers_and_migrates_legacy_roles() -> None:
    """WP-02：档位只剩 read | write；旧 6 角色读进来按迁移表归一（owner/admin/editor→write，其余→read）。"""
    members = [{"member_id": "mem_owner", "role": "write"}, {"member_id": "mem_r", "role": "read"}]
    out = validate_project(project(owner="mem_owner", members=members))
    assert {m["role"] for m in out["members"]} == {"read", "write"}
    legacy = [{"member_id": f"mem_{role}", "role": role} for role in
              ("owner", "admin", "editor", "reviewer", "viewer", "guest")]
    migrated = validate_project(project(owner="mem_owner", members=legacy))
    assert {m["member_id"]: m["role"] for m in migrated["members"]} == {
        "mem_owner": "write", "mem_admin": "write", "mem_editor": "write",
        "mem_reviewer": "read", "mem_viewer": "read", "mem_guest": "read"}


def test_project_preserves_unknown_forward_compatible_fields() -> None:
    out = validate_project(project(future_flag={"x": 1}, keys={"envelope": "k" * 8}))
    assert out["future_flag"] == {"x": 1} and out["keys"] == {"envelope": "k" * 8}


@pytest.mark.parametrize(
    "mutate, fragment",
    [
        pytest.param(lambda d: d.update(members=[{"member_id": "mem_a", "role": "boss"}]), "members[0].role", id="role-not-in-enum"),
        pytest.param(lambda d: d.update(members=[{"member_id": "mem_a", "role": "owner"},
                                                {"member_id": "mem_a", "role": "editor"}]), "members[1].member_id", id="dup-member"),
        pytest.param(lambda d: without(d, "name"), "name", id="missing-name"),
        pytest.param(lambda d: without(d, "schema"), "schema", id="missing-schema"),
        pytest.param(lambda d: without(d, "sensitive_rules"), "sensitive_rules", id="missing-sensitive-rules"),
        pytest.param(lambda d: without(d, "members", "quota"), "members", id="missing-members-and-quota"),
        pytest.param(lambda d: d.update(kind="law"), "kind", id="kind-not-in-enum"),
        pytest.param(lambda d: d.update(visibility="public"), "visibility", id="visibility-not-in-enum"),
        pytest.param(lambda d: d.update(members=[]), "members", id="empty-members"),
        pytest.param(lambda d: d.update(members={"member_id": "mem_a", "role": "owner"}), "members", id="members-not-array"),
        pytest.param(lambda d: d.update(quota={"bundle_max_bytes": -1}), "quota.bundle_max_bytes", id="negative-quota"),
        pytest.param(lambda d: d.update(sync={"mode": "auto", "channel": "telepathy"}), "sync.channel", id="unknown-channel"),
        pytest.param(lambda d: d.update(schema=True), "schema", id="schema-is-bool"),
        pytest.param(lambda d: d.update(created_at="昨天"), "created_at", id="bad-timestamp"),
    ],
)
def test_project_rejects(mutate: Mutate, fragment: str) -> None:
    src = project()
    mutate(src)
    with pytest.raises(ValueError) as excinfo:
        validate_project(src)
    assert fragment in str(excinfo.value), str(excinfo.value)


# ---------------------------------------------------------------------------
# iterations.jsonl
# ---------------------------------------------------------------------------


def test_iteration_accepts_add_row_and_fills_checkpoint_defaults() -> None:
    src = iteration(checkpoint={"id": "ck_1", "prompt": "首轮指令"})
    out = validate_iteration(src)
    assert out["op"] == "add" and out["visibility"] == "team"
    assert out["checkpoint"]["inputs"] == [] and out["checkpoint"]["tools_allowed"] == []
    assert out["checkpoint"]["external_actions"] == [] and out["checkpoint"]["model"] is None
    assert out["target_it_id"] is None and out["review"]["verdict"] == "suspect"


def test_iteration_accepts_patch_row_with_target() -> None:
    out = validate_iteration(iteration(op="patch", it_id="it_0008", target_it_id="it_0007",
                                       changes=[{"path": "交付物/反馈意见_v2.md", "op": "modify"}]))
    assert out["op"] == "patch" and out["target_it_id"] == "it_0007"
    assert out["changes"][0]["summary"] == "" and out["changes"][0]["bytes"] is None


def test_iteration_accepts_tombstone_row() -> None:
    out = validate_iteration(iteration(op="tombstone", it_id="it_0009", target_it_id="it_0007",
                                       summary="撤回上一版", checkpoint={}, changes=[]))
    assert out["op"] == "tombstone" and out["target_it_id"] == "it_0007"


def test_iteration_migrates_legacy_private_rows_and_keeps_redacted() -> None:
    """老账本行写着 private（单会话 Private 已下线）：迁移读取成 team，不抛；redacted 照旧。"""
    legacy = validate_iteration(iteration(op="patch", it_id="it_0010", target_it_id="it_0007",
                                         visibility="private"))
    redacted = validate_iteration(iteration(visibility="redacted", flags=["redacted"]))
    assert legacy["visibility"] == "team" and redacted["visibility"] == "redacted"


def test_iteration_summary_limit_is_two_hundred_chars() -> None:
    assert validate_iteration(iteration(summary="字" * ITERATION_SUMMARY_MAX))["summary"] == "字" * ITERATION_SUMMARY_MAX


@pytest.mark.parametrize(
    "mutate, fragment",
    [
        pytest.param(lambda d: d.update(op="merge"), "op", id="op-not-in-enum"),
        pytest.param(lambda d: d.update(summary="字" * (ITERATION_SUMMARY_MAX + 1)), "summary", id="summary-too-long"),
        pytest.param(lambda d: d.update(op="patch"), "target_it_id", id="patch-without-target"),
        pytest.param(lambda d: d.update(op="patch", target_it_id="it_0007"), "target_it_id", id="patch-targets-itself"),
        pytest.param(lambda d: d.update(visibility="secret"), "visibility", id="visibility-not-in-enum"),
        pytest.param(lambda d: without(d, "it_id", "by"), "it_id", id="missing-it-id"),
        pytest.param(lambda d: d.update(at="2026/12/11 21:40"), "at", id="bad-timestamp"),
        pytest.param(lambda d: d.update(flags="external_unverified"), "flags", id="flags-not-array"),
        pytest.param(lambda d: d.update(changes=[{"path": "交付物/a.md", "op": "upsert"}]), "changes[0].op", id="change-op-not-in-enum"),
        pytest.param(lambda d: d.update(checkpoint=[]), "checkpoint", id="checkpoint-not-object"),
        pytest.param(lambda d: d.update(review={"id": "rv_1", "verdict": "ok"}), "review.verdict", id="review-stub-verdict"),
        pytest.param(lambda d: d.update(version=""), "version", id="empty-version"),
    ],
)
def test_iteration_rejects(mutate: Mutate, fragment: str) -> None:
    src = iteration()
    mutate(src)
    with pytest.raises(ValueError) as excinfo:
        validate_iteration(src)
    assert fragment in str(excinfo.value), str(excinfo.value)


# ---------------------------------------------------------------------------
# review.json
# ---------------------------------------------------------------------------


def test_review_accepts_blocker_and_fills_scope_defaults() -> None:
    out = validate_review(review(scope={}, cost={}, limits={}))
    assert out["verdict"] == "fail"
    assert out["scope"] == {"mounts": [], "readonly": True, "sessions": [], "ledger_rows": 0}
    assert out["cost"] == {"tokens": 0, "wall_ms": 0} and out["limits"] == {"timeout": False, "truncated": []}


def test_review_accepts_empty_findings_as_pass() -> None:
    out = validate_review(review(findings=[], verdict="pass"))
    assert out["findings"] == [] and out["verdict"] == "pass"


def test_review_accepts_single_major_as_suspect() -> None:
    out = validate_review(review(findings=[finding(severity="major")], verdict="suspect"))
    assert out["verdict"] == "suspect" and out["findings"][0]["root_cause"]["checkpoint"] == "ck_0007"


def test_review_accepts_two_minors_as_suspect() -> None:
    findings = [finding(id="F1", severity="minor"), finding(id="F2", severity="minor")]
    out = validate_review(review(findings=findings, verdict="suspect"))
    assert [f["severity"] for f in out["findings"]] == ["minor", "minor"]


def test_review_accepts_single_minor_as_pass() -> None:
    out = validate_review(review(findings=[finding(severity="minor")], verdict="pass"))
    assert out["verdict"] == "pass"


@pytest.mark.parametrize(
    "mutate, fragment",
    [
        pytest.param(lambda d: d.update(findings=[finding(evidence=[])]), "findings[0].evidence", id="empty-evidence"),
        pytest.param(lambda d: d.update(findings=[finding_without("evidence")]), "findings[0].evidence", id="missing-evidence-key"),
        pytest.param(lambda d: d.update(findings=[finding(evidence=[{}])]), "findings[0].evidence[0]", id="evidence-without-anchor"),
        pytest.param(lambda d: d.update(verdict="pass"), "verdict", id="blocker-claimed-pass"),
        pytest.param(lambda d: d.update(verdict="suspect"), "verdict", id="blocker-claimed-suspect"),
        pytest.param(lambda d: d.update(findings=[finding(severity="critical")]), "findings[0].severity", id="severity-not-in-enum"),
        pytest.param(lambda d: d.update(score=1.7), "score", id="score-out-of-range"),
        pytest.param(lambda d: without(d, "model"), "model", id="missing-model"),
        pytest.param(lambda d: d.update(scope={"mounts": ["<project>"], "readonly": "yes"}), "scope.readonly", id="readonly-not-bool"),
        pytest.param(lambda d: d.update(findings=[finding(id="F1"), finding(id="F1")]), "findings[1].id", id="dup-finding-id"),
        pytest.param(lambda d: d.update(findings=[finding(claim="  ")]), "findings[0].claim", id="empty-claim"),
    ],
)
def test_review_rejects(mutate: Mutate, fragment: str) -> None:
    src = review()
    mutate(src)
    with pytest.raises(ValueError) as excinfo:
        validate_review(src)
    assert fragment in str(excinfo.value), str(excinfo.value)


# ---------------------------------------------------------------------------
# bundle.json
# ---------------------------------------------------------------------------


def test_bundle_accepts_baseline_and_normalizes_relative_paths() -> None:
    src = bundle(objects=[{"path": "./交付物/反馈意见_v2.docx", "sha256": "d" * 64, "bytes": 91234}])
    out = validate_bundle(src)
    assert out["objects"][0]["path"] == "交付物/反馈意见_v2.docx"
    assert out["objects"][0]["mode"] == "" and out["objects"][0]["offset"] is None
    assert out["excluded"][0]["why"] == "sync_intermediate"


def test_bundle_accepts_incremental_and_chunked_objects() -> None:
    out = validate_bundle(bundle())
    ledger, doc, workbook = out["objects"]
    assert (ledger["mode"], ledger["offset"]) == ("append", 7120)
    assert doc["bytes"] == 91234
    assert workbook["chunked"] is True and workbook["chunks"] == 5


def test_bundle_accepts_private_session_only_in_excluded() -> None:
    src = bundle(excluded=[{"path": ".familiar/sessions/sess_20261211_03.jsonl", "why": "private"}],
                 private_sessions=["sess_20261211_03"])
    out = validate_bundle(src)
    assert out["private_sessions"] == ["sess_20261211_03"]
    assert out["excluded"][0]["why"] == "private"
    assert not any(o["path"].endswith("sess_20261211_03.jsonl") for o in out["objects"])


def test_bundle_accepts_unsigned_local_bundle() -> None:
    out = validate_bundle(bundle(signature=""))
    assert out["signature"] == ""


@pytest.mark.parametrize(
    "mutate, fragment",
    [
        pytest.param(lambda d: d.update(objects=[{"path": "ITERATION.md", "sha256": "a" * 64}]), "objects[0].path", id="root-iteration-md"),
        pytest.param(lambda d: d.update(objects=[{"path": ".familiar/ITERATION.md", "sha256": "a" * 64}]), "objects[0].path", id="dot-familiar-iteration-md"),
        pytest.param(lambda d: d.update(objects=[{"path": ".familiar/bundles/ck_0007.part", "sha256": "a" * 64}]), "objects[0].path", id="bundles-prefix"),
        pytest.param(lambda d: d.update(objects=[{"path": ".familiar/bundles", "sha256": "a" * 64}]), "objects[0].path", id="bundles-dir-itself"),
        pytest.param(lambda d: d.update(objects=[{"path": ".familiar/sessions/sess_02.jsonl", "sha256": "a" * 64,
                                                 "visibility": "private"}]), "objects[0].visibility", id="private-visibility"),
        pytest.param(lambda d: d.update(private_sessions=["sess_02"],
                                        objects=[{"path": ".familiar/sessions/sess_02.jsonl", "sha256": "a" * 64}]),
                     "objects[0].path", id="private-session-path"),
        pytest.param(lambda d: d.update(private_sessions=["sess_02"],
                                        objects=[{"path": "交付物/a.md", "sha256": "a" * 64, "session_id": "sess_02"}]),
                     "objects[0].session_id", id="private-session-id"),
        pytest.param(lambda d: d.update(objects=[{"path": "../../etc/passwd", "sha256": "a" * 64}]), "objects[0].path", id="traversal"),
        pytest.param(lambda d: d.update(objects=[{"path": "/etc/passwd", "sha256": "a" * 64}]), "objects[0].path", id="absolute-path"),
        pytest.param(lambda d: d.update(objects=[{"path": "交付物/a.md", "sha256": "not-a-sha"}]), "objects[0].sha256", id="bad-sha256"),
        pytest.param(lambda d: d.update(objects=[{"path": "交付物/a.md", "sha256": "a" * 64},
                                                 {"path": "./交付物/a.md", "sha256": "b" * 64}]), "objects[1].path", id="dup-object"),
        pytest.param(lambda d: without(d, "ledger_rows_sha"), "ledger_rows_sha", id="missing-ledger-sha"),
        pytest.param(lambda d: without(d, "signature"), "signature", id="missing-signature"),
        pytest.param(lambda d: d.update(excluded=[{"path": "交付物/a.md"}]), "excluded[0].why", id="excluded-without-why"),
    ],
)
def test_bundle_rejects(mutate: Mutate, fragment: str) -> None:
    src = bundle()
    mutate(src)
    with pytest.raises(ValueError) as excinfo:
        validate_bundle(src)
    assert fragment in str(excinfo.value), str(excinfo.value)


# ---------------------------------------------------------------------------
# 专测 1：坏行容忍（账本 / 任意 JSONL）
# ---------------------------------------------------------------------------


def _write_jsonl(path: Path, lines: list[str]) -> Path:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_jsonl_keeps_good_lines_and_reports_bad_ones_with_line_numbers(tmp_path: Path) -> None:
    ledger = _write_jsonl(tmp_path / "iterations.jsonl", [
        json.dumps(iteration(), ensure_ascii=False),
        "",
        '{"it_id": "it_0008", "summary": "被截断的一行',
        "[1, 2, 3]",
        json.dumps(iteration(it_id="it_0009"), ensure_ascii=False),
    ])
    good, bad = validate_jsonl(ledger)
    assert [row["it_id"] for row in good] == ["it_0007", "it_0009"]   # 空行不算好行也不算坏行
    assert [row["line"] for row in bad] == [3, 4]
    assert "json 解析失败" in bad[0]["error"] and "不是 JSON 对象" in bad[1]["error"]
    assert bad[0]["raw"].startswith('{"it_id": "it_0008"')


def test_iterations_file_tolerates_bad_rows_instead_of_failing_the_whole_ledger(tmp_path: Path) -> None:
    ledger = _write_jsonl(tmp_path / "iterations.jsonl", [
        json.dumps(iteration(), ensure_ascii=False),
        "not json at all",
        json.dumps(iteration(it_id="it_0008", op="merge"), ensure_ascii=False),      # 语义坏行
        json.dumps(iteration(it_id="it_0009", summary="字" * (ITERATION_SUMMARY_MAX + 1)), ensure_ascii=False),
        json.dumps(iteration(it_id="it_0010", op="patch", target_it_id="it_0007"), ensure_ascii=False),
    ])
    good, bad = validate_iterations_file(ledger)
    assert [row["it_id"] for row in good] == ["it_0007", "it_0010"]
    assert [row["line"] for row in bad] == [2, 3, 4]
    assert bad[1]["error"].startswith("op: ") and bad[2]["error"].startswith("summary: ")


def test_iterations_file_raises_schema_too_new_instead_of_swallowing_it(tmp_path: Path) -> None:
    ledger = _write_jsonl(tmp_path / "iterations.jsonl", [
        json.dumps(iteration(), ensure_ascii=False),
        json.dumps(iteration(it_id="it_0008", schema=SCHEMA_VERSION + 1), ensure_ascii=False),
    ])
    with pytest.raises(GroupError) as excinfo:
        validate_iterations_file(ledger)
    assert excinfo.value.code == "schema_too_new"


# ---------------------------------------------------------------------------
# 专测 2：schema 只读语义（四份 schema 统一）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "validator, make",
    [
        pytest.param(validate_project, lambda: project(schema=SCHEMA_VERSION + 1), id="project"),
        pytest.param(validate_iteration, lambda: iteration(schema=SCHEMA_VERSION + 1), id="iteration"),
        pytest.param(validate_review, lambda: review(schema=SCHEMA_VERSION + 1), id="review"),
        pytest.param(validate_bundle, lambda: bundle(schema=SCHEMA_VERSION + 1), id="bundle"),
    ],
)
def test_schema_too_new_is_group_error(validator: Callable[[Any], dict], make: Callable[[], dict]) -> None:
    with pytest.raises(GroupError) as excinfo:
        validator(make())
    assert excinfo.value.code == "schema_too_new"
    assert excinfo.value.http == 409 and excinfo.value.next_step


def test_schema_equal_to_current_is_accepted() -> None:
    assert validate_project(project(schema=SCHEMA_VERSION))["schema"] == SCHEMA_VERSION
    assert validate_bundle(bundle(schema=SCHEMA_VERSION))["schema"] == SCHEMA_VERSION


# ---------------------------------------------------------------------------
# 专测 3：evidence 缺失 / 无锚点一律拒收（§3.2 硬规则 + §9.4 引用强制）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "evidence, id_suffix",
    [
        pytest.param([], "empty", id="empty-list"),
        pytest.param([{"type": "file_quote", "path": "", "loc": "", "quote": "", "detail": ""}], "blank", id="all-blank-anchors"),
        pytest.param(["docx §3.2"], "string", id="evidence-not-object"),
    ],
)
def test_review_rejects_findings_without_usable_evidence(evidence: list[Any], id_suffix: str) -> None:
    with pytest.raises(ValueError) as excinfo:
        validate_review(review(findings=[finding(evidence=evidence)]))
    assert "findings[0].evidence" in str(excinfo.value)


def test_review_rejects_finding_missing_evidence_entirely() -> None:
    with pytest.raises(ValueError) as excinfo:
        validate_review(review(findings=[finding(id="F0", severity="minor"), finding_without("evidence")],
                              verdict="suspect"))
    message = str(excinfo.value)
    assert message.startswith("findings[1].evidence: "), message


def test_review_accepts_evidence_with_only_a_quote() -> None:
    out = validate_review(review(findings=[finding(evidence=[{"type": "session_quote", "quote": "不得外搜"}])]))
    assert out["findings"][0]["evidence"][0]["quote"] == "不得外搜"


# ---------------------------------------------------------------------------
# 专测 4：verdict 与 findings 严重度必须一致（§3.2 硬规则 / §9.2 报告总判定）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "severities, expected",
    [
        pytest.param([], "pass", id="none"),
        pytest.param(["minor"], "pass", id="one-minor"),
        pytest.param(["minor", "minor"], "suspect", id="two-minor"),
        pytest.param(["minor", "minor", "minor"], "suspect", id="three-minor"),
        pytest.param(["major"], "suspect", id="one-major"),
        pytest.param(["major", "minor"], "suspect", id="major-plus-minor"),
        pytest.param(["blocker"], "fail", id="one-blocker"),
        pytest.param(["blocker", "major", "minor"], "fail", id="mixed"),
    ],
)
def test_verdict_for_matches_frozen_rule(severities: list[str], expected: str) -> None:
    findings = [finding(id=f"F{i}", severity=sev) for i, sev in enumerate(severities)]
    assert verdict_for(findings) == expected
    assert validate_review(review(findings=findings, verdict=expected))["verdict"] == expected


@pytest.mark.parametrize(
    "severities, claimed",
    [
        pytest.param(["blocker"], "pass", id="blocker-as-pass"),
        pytest.param(["blocker"], "suspect", id="blocker-as-suspect"),
        pytest.param(["major"], "pass", id="major-as-pass"),
        pytest.param(["major"], "fail", id="major-as-fail"),
        pytest.param(["minor", "minor"], "pass", id="two-minor-as-pass"),
        pytest.param(["minor"], "suspect", id="one-minor-as-suspect"),
        pytest.param([], "fail", id="empty-as-fail"),
    ],
)
def test_review_rejects_verdict_inconsistent_with_findings(severities: list[str], claimed: str) -> None:
    findings = [finding(id=f"F{i}", severity=sev) for i, sev in enumerate(severities)]
    with pytest.raises(ValueError) as excinfo:
        validate_review(review(findings=findings, verdict=claimed))
    message = str(excinfo.value)
    assert message.startswith("verdict: ") and "不一致" in message, message


# ---------------------------------------------------------------------------
# 常量清单（前端/文档引用同一个来源，防止各处手抄）
# ---------------------------------------------------------------------------


def test_schema_version_and_field_constants_are_exposed() -> None:
    from pam.group_core import CURRENT_SCHEMA
    from pam.group_core.schemas import (
        BUNDLE_FORBIDDEN_NAMES,
        BUNDLE_FORBIDDEN_PREFIXES,
        ITERATION_OPS,
        PROJECT_FIELDS,
        PROJECT_ROLES,
        REVIEW_VERDICTS,
    )

    assert SCHEMA_VERSION == CURRENT_SCHEMA == 1
    assert PROJECT_ROLES == ("read", "write")  # 6 角色矩阵已下线（WP-02）
    assert ITERATION_OPS == ("add", "patch", "tombstone")
    assert REVIEW_VERDICTS == ("pass", "suspect", "fail")
    assert BUNDLE_FORBIDDEN_NAMES == ("ITERATION.md",) and BUNDLE_FORBIDDEN_PREFIXES == (".familiar/bundles/",)
    assert {"schema", "members", "defaults", "quota", "sync"} <= set(PROJECT_FIELDS)


def test_validators_do_not_mutate_their_input() -> None:
    for src, validator in ((project(), validate_project), (iteration(), validate_iteration),
                           (review(), validate_review), (bundle(), validate_bundle)):
        snapshot = deepcopy(src)
        validator(src)
        assert src == snapshot
