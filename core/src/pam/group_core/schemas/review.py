# `.familiar/reviews/<it_id>/review.json` 的校验与规范化（Group 计划 §3.2 冻结行；字段来源 规格 §4.6/§9.2）。
# 这是什么：并发只读检视的机读结论（三档 verdict + findings + 成本 + 限制）。report.md 必须与它同源生成，
#           所以这里同时是报告门禁：没引用的 finding 一律拒收（§9.4「引用强制」），verdict 不能自己乱填。
# 用法：
#   from pam.group_core.schemas import validate_review, verdict_for
#   rep = validate_review(json.loads(raw))    # ValueError: findings[0].evidence: 每条 finding 的 evidence 至少 1 条
#   expected = verdict_for(rep["findings"])   # "pass" | "suspect" | "fail"（规则引擎与报告页共用这一个函数）
# 强校验（§3.2 硬规则）：
#   1) 每条 finding 的 evidence[] 长度 ≥ 1，缺引用直接拒收；证据还必须指向位置或原文（不允许「模型觉得」）。
#   2) verdict 与 findings 严重度一致：任一 blocker→fail；任一 major 或 ≥2 minor→suspect；否则 pass。
# 依赖：本包原语；只用标准库。
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from . import (
    as_bool,
    as_enum,
    as_int,
    as_iso,
    as_number,
    as_str,
    as_str_list,
    check_schema,
    fail,
    join,
    need,
    require_list,
    require_mapping,
    take,
)

REVIEW_REQUIRED_FIELDS: tuple[str, ...] = (
    "review_id", "project_id", "iteration", "profile", "model", "scope",
    "verdict", "score", "findings", "cost", "limits",
)
REVIEW_OPTIONAL_FIELDS: tuple[str, ...] = ("created_at", "updated_at", "schema", "rules_only", "appeals", "status",
                                           "security_signals", "evidence_nonce", "axes", "degraded", "degraded_reason")
REVIEW_FIELDS: tuple[str, ...] = REVIEW_REQUIRED_FIELDS + REVIEW_OPTIONAL_FIELDS
"""review.json 的完整字段清单常量（供前端/文档引用）。

``security_signals`` / ``evidence_nonce`` 是 WP-04（规格 §2.2 契约 C）加的两个**可选**字段：
前者是入包前被转义的注入标记留痕（``{path, line, pattern, count}``），后者是这次检视的边界 nonce。
两者都缺省不存在——旧报告照原样可读，不需要迁移。

``axes`` / ``degraded`` / ``degraded_reason`` 是 D-04（模型轴真接线）加的**可选**三元：
``axes = {rules: {ran, findings}, model: {ran, degraded, reason, detail, findings, model_id, provider, tokens, wall_ms}}``
说清这次到底跑了几条轴；``degraded=true`` 时 ``degraded_reason`` 是原因词
（``no_model`` / ``provider_error:<code>`` / ``timeout`` / ``bad_output``）——**降级必须可见**，
不允许静默把「只有规则轴」当成「模型也看过了」。旧报告没有这三个键，读进来仍是原样（不补、不改写）。
"""

REVIEW_AXIS_NAMES: tuple[str, ...] = ("rules", "model")
"""检视的两条轴：规则轴（确定性事实）与模型轴（LLM 结论）。降级只可能发生在模型轴。"""

DEGRADED_REASONS: tuple[str, ...] = ("no_model", "timeout", "bad_output", "rules_only_profile")
"""特别的降级原因词；``provider_error:<code>`` 是带后缀的第 5 类（code 由模型客户端给，如 500 / rate）。"""

REVIEW_VERDICTS: tuple[str, ...] = ("pass", "suspect", "fail")
"""三档结论，取消「严重警告」之类中间态（§9.4）。"""

REVIEW_SEVERITIES: tuple[str, ...] = ("blocker", "major", "minor")
"""三档严重度：blocker→不通过、major→存疑、minor 两条及以上→存疑。"""

REVIEW_AXES: tuple[str, ...] = (
    "context_sufficiency",   # A1 上下文充分性
    "data_provenance",       # A2 数据越界 / 无源自估
    "constraint_drift",      # A3 约束漂移
    "workaround_detection",  # A4 隐性 workaround
    "context_gap",           # 规格 §4.6 示例里的写法（与 A1 同族）
    "other",
)
"""四轴 + 别名清册（文档/前端筛选用）；未知轴只告警不收拒——冻结契约只硬校验 evidence 与 verdict。"""

REVIEW_SECURITY_FIELDS: tuple[str, ...] = ("path", "line", "pattern", "count")
"""``security_signals[]`` 的四个键（WP-04）：命中文件、行号（1 起）、转义规则名、命中次数。"""

SECURITY_PATTERN_RE = re.compile(r"^[a-z][a-z0-9_]*$")
"""规则名形态：``evidence_doc_close`` / ``instruction_hijack`` 这类稳定标识，不是随手写的说明文字。"""

REVIEW_NONCE_RE = re.compile(r"^[0-9a-f]{24}$")
"""边界 nonce 形态：``secrets.token_hex(12)`` 的 24 位小写 hex（规格 §2.2 契约 C）。"""

FINDING_FIELDS: tuple[str, ...] = ("id", "axis", "severity", "claim", "evidence", "root_cause", "fix_suggestion")
EVIDENCE_FIELDS: tuple[str, ...] = ("type", "path", "loc", "quote", "searched_cols", "detail")
EVIDENCE_TYPES: tuple[str, ...] = (
    "file_quote", "source_absent", "did_not_read", "session_quote", "tool_call", "ledger_row", "diff",
)
EVIDENCE_ANCHORS: tuple[str, ...] = ("path", "loc", "quote", "detail")
"""证据至少要落到这四者之一：文件位置、文件内位置、原文引用、或一句话可核对的事实。"""


def validate_review(obj: Mapping[str, Any] | Any) -> dict[str, Any]:
    """校验 review.json 并返回规范化 dict；失败抛 ValueError（消息带 JSON 路径）。"""
    src = require_mapping(obj, "review")
    for key in REVIEW_REQUIRED_FIELDS:
        need(src, key, "")

    out: dict[str, Any] = dict(src)
    out["review_id"] = as_str(src["review_id"], "review_id")
    out["project_id"] = as_str(src["project_id"], "project_id")
    out["iteration"] = as_str(src["iteration"], "iteration")
    out["profile"] = as_str(src["profile"], "profile")
    out["model"] = _model(src["model"])
    out["scope"] = _scope(src["scope"])
    out["score"] = _score(src["score"])
    findings = _findings(src["findings"])
    verdict = as_enum(src["verdict"], REVIEW_VERDICTS, "verdict")
    expected = verdict_for(findings)
    if verdict != expected:
        fail("verdict", f"与 findings 严重度不一致：按规则应为 {expected}，实际 {verdict}")
    out["verdict"] = verdict
    out["findings"] = findings
    out["cost"] = _cost(src["cost"])
    out["limits"] = _limits(src["limits"])
    created_at = take(src, "created_at")
    out["created_at"] = None if created_at is None else as_iso(created_at, "created_at")
    signals = take(src, "security_signals")
    if signals is None:  # 旧报告没有这两个字段：不补、不改写，读进来什么样就是什么样
        out.pop("security_signals", None)
    else:
        out["security_signals"] = _security_signals(signals)
    nonce = take(src, "evidence_nonce")
    if nonce is None:
        out.pop("evidence_nonce", None)
    else:
        out["evidence_nonce"] = _evidence_nonce(nonce)
    axes = take(src, "axes")
    if axes is None:  # 旧报告（D-04 之前的）：三条新键一个都不补，读进来什么样就是什么样
        for key in ("axes", "degraded", "degraded_reason"):
            out.pop(key, None)
    else:
        out["axes"] = _axes(axes)
        degraded = take(src, "degraded", False)
        out["degraded"] = False if degraded is None else as_bool(degraded, "degraded")
        reason = take(src, "degraded_reason", "")
        out["degraded_reason"] = "" if reason is None else as_str(reason, "degraded_reason", allow_empty=True)
    if "schema" in src:
        check_schema(src["schema"])
    return out


def _axes(value: Any) -> dict[str, Any]:
    """``axes``：两条轴各自的执行事实（``rules`` / ``model`` 都必须给，缺一条说明写的人没想清）。

    ``ran`` 跑了没有、``findings`` 产出几条；模型轴另有 ``degraded`` / ``reason`` / ``detail`` /
    ``model_id`` / ``provider`` / ``tokens`` / ``wall_ms``。数字与布尔都从严校验：报告页直接读它上屏，
    形状错了宁可在落盘时红，也不要页面显示一个假的「已检视」。
    """
    src = require_mapping(value, "axes")
    out: dict[str, Any] = dict(src)
    for name in REVIEW_AXIS_NAMES:
        path = join("axes", name)
        if take(src, name) is None:
            fail(path, "axes 里 rules 与 model 两条轴都要写（没有模型轴就写 ran=false + degraded=true）")
        entry = require_mapping(src[name], path)
        row: dict[str, Any] = dict(entry)
        ran = take(entry, "ran")
        if ran is None:
            fail(join(path, "ran"), "要写这条轴跑没跑（true / false）")
        row["ran"] = as_bool(ran, join(path, "ran"))
        findings = take(entry, "findings", 0)
        count = 0 if findings is None else as_int(findings, join(path, "findings"))
        if count < 0:
            fail(join(path, "findings"), f"不能是负数，实际 {count}")
        row["findings"] = count
        if name == "model":
            degraded = take(entry, "degraded", False)
            row["degraded"] = False if degraded is None else as_bool(degraded, join(path, "degraded"))
            for key in ("reason", "detail", "model_id", "provider"):
                raw = take(entry, key, "")
                row[key] = "" if raw is None else as_str(raw, join(path, key), allow_empty=True)
            for key in ("tokens", "wall_ms"):
                raw = take(entry, key, 0)
                number = 0 if raw is None else as_int(raw, join(path, key))
                if number < 0:
                    fail(join(path, key), f"不能是负数，实际 {number}")
                row[key] = number
        out[name] = row
    return out


def verdict_for(findings: Sequence[Mapping[str, Any]]) -> str:
    """三档结论计算（§9.2 报告总判定）：blocker→fail；major 或 ≥2 minor→suspect；其余 pass。

    传入的 finding 必须已经过校验（severity 合法）；空 findings 合法（允许「通过且无 finding」）。
    """
    severities = [str(finding.get("severity", "")) for finding in findings]
    if "blocker" in severities:
        return "fail"
    if "major" in severities or severities.count("minor") >= 2:
        return "suspect"
    return "pass"


def _model(value: Any) -> dict[str, Any]:
    """model：{id, role}；role 缺省 reviewer（检视模型与干活模型可以不同源，P3 才启用）。"""
    src = require_mapping(value, "model")
    need(src, "id", "model")
    out: dict[str, Any] = dict(src)
    out["id"] = as_str(src["id"], "model.id")
    role = take(src, "role", "reviewer")
    out["role"] = "reviewer" if role is None else as_str(role, "model.role")
    return out


def _scope(value: Any) -> dict[str, Any]:
    """scope：挂载目录、是否只读、被检视的会话、账本行数（只读是硬语义，缺省 true）。"""
    src = require_mapping(value, "scope")
    out: dict[str, Any] = dict(src)
    out["mounts"] = as_str_list(take(src, "mounts", []), "scope.mounts")
    readonly = take(src, "readonly", True)
    out["readonly"] = True if readonly is None else as_bool(readonly, "scope.readonly")
    out["sessions"] = as_str_list(take(src, "sessions", []), "scope.sessions")
    rows = take(src, "ledger_rows", 0)
    ledger_rows = 0 if rows is None else as_int(rows, "scope.ledger_rows")
    if ledger_rows < 0:
        fail("scope.ledger_rows", f"不能是负数，实际 {ledger_rows}")
    out["ledger_rows"] = ledger_rows
    return out


def _score(value: Any) -> float:
    """score：0..1，仅用于排序与趋势（§9.2），不参与 verdict 判定。"""
    score = as_number(value, "score")
    if not 0.0 <= score <= 1.0:
        fail("score", f"必须在 0..1 之间，实际 {score}")
    return score


def _cost(value: Any) -> dict[str, Any]:
    """cost：{tokens, wall_ms}；缺省 0（规则引擎独跑时可能没有模型 token）。"""
    src = require_mapping(value, "cost")
    out: dict[str, Any] = dict(src)
    for key in ("tokens", "wall_ms"):
        raw = take(src, key, 0)
        number = 0 if raw is None else as_int(raw, join("cost", key))
        if number < 0:
            fail(join("cost", key), f"不能是负数，实际 {number}")
        out[key] = number
    return out


def _limits(value: Any) -> dict[str, Any]:
    """limits：{timeout, truncated[]}；超时保留部分结论（D-09 不阻塞交付），truncated 记被截断的对象。"""
    src = require_mapping(value, "limits")
    out: dict[str, Any] = dict(src)
    timeout = take(src, "timeout", False)
    out["timeout"] = False if timeout is None else as_bool(timeout, "limits.timeout")
    out["truncated"] = as_str_list(take(src, "truncated", []), "limits.truncated")
    return out


def _security_signals(value: Any) -> list[dict[str, Any]]:
    """``security_signals[]``：每条都是 ``{path, line, pattern, count}``（多一个键也不收——留痕要能对账）。"""
    items = require_list(value, "security_signals")
    out: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        path = f"security_signals[{index}]"
        entry = require_mapping(item, path)
        for key in REVIEW_SECURITY_FIELDS:
            need(entry, key, path)
        rel = as_str(entry["path"], join(path, "path"))
        line = as_int(entry["line"], join(path, "line"))
        if line < 1:
            fail(join(path, "line"), f"行号从 1 起，实际 {line}")
        pattern = as_str(entry["pattern"], join(path, "pattern"))
        if not SECURITY_PATTERN_RE.match(pattern):
            fail(join(path, "pattern"), f"规则名要写成 evidence_doc_close 这种形态，实际 {pattern!r}")
        count = as_int(entry["count"], join(path, "count"))
        if count < 1:
            fail(join(path, "count"), f"命中次数至少 1（没命中就别记这一条），实际 {count}")
        out.append({"path": rel, "line": line, "pattern": pattern, "count": count})
    return out


def _evidence_nonce(value: Any) -> str:
    """边界 nonce：24 位小写 hex；不合格的 nonce 说明这道闸没接对，直接拒收而不是放过。"""
    nonce = as_str(value, "evidence_nonce")
    if not REVIEW_NONCE_RE.match(nonce):
        fail("evidence_nonce", f"必须是 24 位小写 hex（secrets.token_hex(12)），实际 {nonce!r}")
    return nonce


def _findings(value: Any) -> list[dict[str, Any]]:
    """findings[]：每条必须有 id/axis/severity/claim，且 evidence[] 长度 ≥ 1（缺引用直接拒收）。"""
    items = require_list(value, "findings")
    out: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    for index, item in enumerate(items):
        path = f"findings[{index}]"
        entry = require_mapping(item, path)
        for key in ("id", "axis", "severity", "claim", "evidence"):
            need(entry, key, path)
        finding_id = as_str(entry["id"], join(path, "id"))
        if finding_id in seen:
            fail(join(path, "id"), f"finding 编号重复：{finding_id}（已在 findings[{seen[finding_id]}] 出现）")
        seen[finding_id] = index
        row: dict[str, Any] = dict(entry)
        row["id"] = finding_id
        row["axis"] = as_str(entry["axis"], join(path, "axis"))
        row["severity"] = as_enum(entry["severity"], REVIEW_SEVERITIES, join(path, "severity"))
        row["claim"] = as_str(entry["claim"], join(path, "claim"))
        row["evidence"] = _evidence(entry["evidence"], join(path, "evidence"))
        root_cause = take(entry, "root_cause")
        row["root_cause"] = {} if root_cause is None else dict(require_mapping(root_cause, join(path, "root_cause")))
        fix = take(entry, "fix_suggestion")
        row["fix_suggestion"] = "" if fix is None else as_str(fix, join(path, "fix_suggestion"), allow_empty=True)
        out.append(row)
    return out


def _evidence(value: Any, path: str) -> list[dict[str, Any]]:
    """evidence[]：长度必须 ≥ 1；每一条都要带位置或原文（§9.2「证据要求」列）。"""
    items = require_list(value, path)
    if not items:
        fail(path, "每条 finding 的 evidence 至少 1 条（无引用的结论一律拒收，§9.4）")
    out: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        item_path = f"{path}[{index}]"
        entry = require_mapping(item, item_path)
        row: dict[str, Any] = dict(entry)
        kind = take(entry, "type")
        row["type"] = "" if kind is None else as_str(kind, join(item_path, "type"))
        anchors = 0
        for anchor in EVIDENCE_ANCHORS:
            raw = take(entry, anchor)
            if raw is None:
                row[anchor] = ""
                continue
            text = as_str(raw, join(item_path, anchor), allow_empty=True)
            row[anchor] = text
            if text.strip():
                anchors += 1
        if not anchors:
            fail(item_path, "证据要指向具体位置或原文（path/loc/quote/detail 至少一个非空）")
        cols = take(entry, "searched_cols")
        row["searched_cols"] = [] if cols is None else as_str_list(cols, join(item_path, "searched_cols"))
        out.append(row)
    return out


__all__ = [
    "DEGRADED_REASONS", "EVIDENCE_ANCHORS", "EVIDENCE_FIELDS", "EVIDENCE_TYPES", "FINDING_FIELDS", "REVIEW_AXES",
    "REVIEW_AXIS_NAMES", "REVIEW_FIELDS", "REVIEW_NONCE_RE", "REVIEW_OPTIONAL_FIELDS", "REVIEW_REQUIRED_FIELDS",
    "REVIEW_SECURITY_FIELDS", "REVIEW_SEVERITIES", "REVIEW_VERDICTS", "SECURITY_PATTERN_RE",
    "validate_review", "verdict_for",
]
