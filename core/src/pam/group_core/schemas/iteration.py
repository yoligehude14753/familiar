# `iterations.jsonl` 单行校验与 JSONL 坏行容忍读取（Group 计划 §3.2 冻结行；字段来源 规格 §4.3）。
# 这是什么：账本是唯一追加写真相（红线 R-02），一行一条迭代；本文件只做「一行 JSON → 规范化 row」的纯函数校验，
#           以及「整份文件 → (合法行, 坏行)」的容忍式读取（坏行跳过不阻塞整份账本，T-103 依赖这个语义）。
# 注意两种 op 不要混：
#   row.op      = add | patch | tombstone        （账本行语义：新增一条迭代 / 给已有迭代补记 / 撤回一条迭代）
#   changes[].op = add | modify | delete | rename （文件级变更语义，渲染 MD 的第 3 行用）
# 用法：
#   from pam.group_core.schemas import validate_iteration, validate_iterations_file, validate_jsonl
#   row = validate_iteration(json.loads(line))            # ValueError: summary: 上限 200 字，实际 231 字
#   rows, bad = validate_iterations_file(path)            # bad: [{"line": 7, "raw": "...", "error": "..."}]
#   good, bad = validate_jsonl(path)                     # 只判能不能解析成 JSON 对象，不套 schema（会话归档也用它）
# 强校验（§3.2）：op 三枚举；summary ≤ 200 字；patch 行必须带 target_it_id；visibility=private 禁止 op=add（D-04/§4.7）。
# 依赖：本包原语 + pam.group_core.errors.GroupError；只用标准库。
from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from ..errors import GroupError
from . import (
    BAD_ROW_RAW_MAX,
    _iter_jsonl,
    _parse_line,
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

ITERATION_REQUIRED_FIELDS: tuple[str, ...] = (
    "op", "it_id", "project_id", "version", "parent", "at", "by",
    "session_id", "checkpoint", "changes", "summary", "flags", "visibility",
)
ITERATION_OPTIONAL_FIELDS: tuple[str, ...] = (
    "review", "target_it_id", "backfilled", "confidence", "schema", "origin_kind",
    "external_search_digest", "capture_coverage", "source_completeness",
)
ITERATION_FIELDS: tuple[str, ...] = ITERATION_REQUIRED_FIELDS + ITERATION_OPTIONAL_FIELDS
"""iterations.jsonl 单行的完整字段清单常量（供前端/文档引用）。"""

ITERATION_OPS: tuple[str, ...] = ("add", "patch", "tombstone")
ITERATION_VISIBILITIES: tuple[str, ...] = ("team", "redacted")
"""账本行可见性：`team` = 全共享，`redacted` = 正文已脱敏（占位）。

WP-02（REV-03）下线了单会话 Private：`private` 不再是合法值；老账本里写着它的行由 `_visibility()` 迁移读取成
`team` 并记一条日志（读到旧文件不许抛，见 group_core.visibility.note_legacy_private）。"""
ITERATION_SUMMARY_MAX = 200
"""摘要硬上限（字）：ITERATION.md 是给人扫的，不是给模型看的（§4.4 第 4 条）。"""

CHECKPOINT_FIELDS: tuple[str, ...] = ("id", "prompt", "inputs", "model", "tools_allowed", "external_actions")
CHANGE_FIELDS: tuple[str, ...] = ("path", "op", "bytes", "summary")
CHANGE_OPS: tuple[str, ...] = ("add", "modify", "delete", "rename")
REVIEW_STUB_FIELDS: tuple[str, ...] = ("id", "verdict", "score")
REVIEW_STUB_VERDICTS: tuple[str, ...] = ("pass", "suspect", "fail")
CAPTURE_COVERAGE_FIELDS: tuple[str, ...] = ("sessions_captured", "files_hashed", "tool_calls_logged")
"""采集覆盖度（§2.2 契约 B）：采集链路本身有没有把该采的都采到，与业务底稿齐不齐是两回事。"""
SOURCE_COMPLETENESS_FIELDS: tuple[str, ...] = ("inputs_declared", "inputs_present", "unverified_external_refs")
"""来源完备度（§2.2 契约 B）：业务底稿声明了几份、真在场几份、有几处外搜没留底稿。"""
DIGEST_FIELDS: tuple[str, ...] = ("count", "domains", "kinds", "queries", "redacted")
"""外搜脱敏摘要：域名 + 脱敏后的查询片段 + 次数，URL 查询串里的访问凭据一律不入账。"""


def validate_iteration(obj: Mapping[str, Any] | Any) -> dict[str, Any]:
    """校验一行账本并返回规范化 dict；失败抛 ValueError（消息带 JSON 路径）。"""
    src = require_mapping(obj, "iteration")
    for key in ITERATION_REQUIRED_FIELDS:
        need(src, key, "")

    out: dict[str, Any] = dict(src)
    op = as_enum(src["op"], ITERATION_OPS, "op")
    out["op"] = op
    out["it_id"] = as_str(src["it_id"], "it_id")
    out["project_id"] = as_str(src["project_id"], "project_id")
    out["version"] = as_str(src["version"], "version")
    parent = src["parent"]
    out["parent"] = None if parent is None else as_str(parent, "parent")
    out["at"] = as_iso(src["at"], "at")
    out["by"] = as_str(src["by"], "by")
    session_id = src["session_id"]
    out["session_id"] = None if session_id is None else as_str(session_id, "session_id")
    out["summary"] = _summary(src["summary"])
    out["flags"] = as_str_list(src["flags"], "flags")
    out["visibility"] = _visibility(src["visibility"], op)
    out["checkpoint"] = _checkpoint(src["checkpoint"])
    out["changes"] = _changes(src["changes"])

    if op == "patch":
        target = take(src, "target_it_id")
        if target is None:
            fail("target_it_id", "op=patch 的行必须带 target_it_id（补记到哪一条迭代）")
        target_id = as_str(target, "target_it_id")
        if target_id == out["it_id"]:
            fail("target_it_id", f"不能指向自己（{target_id}）：patch 行要用新的 it_id 记一次补记")
        out["target_it_id"] = target_id
    else:
        target = take(src, "target_it_id")
        out["target_it_id"] = None if target is None else as_str(target, "target_it_id")

    out["review"] = _review_stub(take(src, "review"))
    if "external_search_digest" in src:
        out["external_search_digest"] = _digest(src["external_search_digest"])
    if "capture_coverage" in src:
        out["capture_coverage"] = _counts(src["capture_coverage"], CAPTURE_COVERAGE_FIELDS, "capture_coverage")
    if "source_completeness" in src:
        out["source_completeness"] = _counts(src["source_completeness"], SOURCE_COMPLETENESS_FIELDS,
                                             "source_completeness")
    backfilled = take(src, "backfilled", False)
    out["backfilled"] = False if backfilled is None else as_bool(backfilled, "backfilled")
    confidence = take(src, "confidence")
    out["confidence"] = None if confidence is None else as_number(confidence, "confidence")
    if "schema" in src:
        check_schema(src["schema"])
    return out


def validate_iterations_file(path: str | os.PathLike[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """整份账本读取：返回 (规范化合法行, 坏行)；坏行带行号不抛异常，schema_too_new 仍然冒泡（只读语义）。"""
    good: list[dict[str, Any]] = []
    bad: list[dict[str, Any]] = []
    for lineno, text in _iter_jsonl(path):
        row, error = _parse_line(text)
        if error:
            bad.append({"line": lineno, "raw": text[:BAD_ROW_RAW_MAX], "error": error})
            continue
        try:
            good.append(validate_iteration(row))
        except GroupError:
            raise  # schema 比本机新：不能当坏行跳过，上层必须改成只读打开（§3.1/§4.8）
        except ValueError as exc:
            bad.append({"line": lineno, "raw": text[:BAD_ROW_RAW_MAX], "error": str(exc)})
    return good, bad


def _summary(value: Any) -> str:
    """摘要：字符串 + 200 字上限（按字符算，中文一个字算一个；去掉首尾空白后再量）。"""
    text = as_str(value, "summary")
    if len(text.strip()) > ITERATION_SUMMARY_MAX:
        fail("summary", f"上限 {ITERATION_SUMMARY_MAX} 字，实际 {len(text.strip())} 字")
    return text


def _visibility(value: Any, op: str) -> str:
    """可见性：`team`（全共享）| `redacted`（正文已脱敏）。

    WP-02 迁移读取：老账本行里写着 `private` 的（单会话 Private 已下线）按 `team` 处理并记一条迁移日志，
    不抛异常 —— 升级后第一次打开旧项目必须能读。"""
    if isinstance(value, str) and value.strip().lower() == "private":
        from ..visibility import note_legacy_private

        note_legacy_private("schemas.iteration.visibility", op)
        return "team"
    return as_enum(value, ITERATION_VISIBILITIES, "visibility")


def _checkpoint(value: Any) -> dict[str, Any]:
    """checkpoint：首轮指令 + 输入清单 + 模型指纹 + 工具白名单 + 外部动作；缺的补空值，不编内容。"""
    src = require_mapping(value, "checkpoint")
    out: dict[str, Any] = dict(src)
    ck_id = take(src, "id")
    out["id"] = None if ck_id is None else as_str(ck_id, "checkpoint.id")
    prompt = take(src, "prompt")
    out["prompt"] = "" if prompt is None else as_str(prompt, "checkpoint.prompt", allow_empty=True)
    out["inputs"] = _inputs(take(src, "inputs", []))
    out["model"] = _model(take(src, "model"))
    out["tools_allowed"] = as_str_list(take(src, "tools_allowed", []), "checkpoint.tools_allowed")
    out["external_actions"] = _external(take(src, "external_actions", []))
    return out


def _inputs(value: Any) -> list[dict[str, Any]]:
    """inputs[]：path 必填；sha/bytes/present 可选（present=false 表示当时文件已不在，不是数据错误）。"""
    items = require_list(value, "checkpoint.inputs")
    out: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        path = f"checkpoint.inputs[{index}]"
        entry = require_mapping(item, path)
        need(entry, "path", path)
        row: dict[str, Any] = dict(entry)
        row["path"] = as_str(entry["path"], join(path, "path"))
        sha = take(entry, "sha")
        row["sha"] = "" if sha is None else as_str(sha, join(path, "sha"), allow_empty=True)
        size = take(entry, "bytes")
        row["bytes"] = None if size is None else as_int(size, join(path, "bytes"))
        present = take(entry, "present", True)
        row["present"] = True if present is None else as_bool(present, join(path, "present"))
        out.append(row)
    return out


def _model(value: Any) -> dict[str, Any] | None:
    """model：{id, profile}（规格 §4.3 checkpoint.model）；允许 null（回填时模型信息不可知）。"""
    if value is None:
        return None
    src = require_mapping(value, "checkpoint.model")
    model_id = take(src, "id")
    profile = take(src, "profile")
    out: dict[str, Any] = dict(src)
    out["id"] = "" if model_id is None else as_str(model_id, "checkpoint.model.id", allow_empty=True)
    out["profile"] = "" if profile is None else as_str(profile, "checkpoint.model.profile", allow_empty=True)
    return out


def _external(value: Any) -> list[dict[str, Any]]:
    """external_actions[]：kind 必填；count 非负整数；queries 字符串数组；authorized 缺省 false（未授权是默认假设）。"""
    items = require_list(value, "checkpoint.external_actions")
    out: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        path = f"checkpoint.external_actions[{index}]"
        entry = require_mapping(item, path)
        need(entry, "kind", path)
        row: dict[str, Any] = dict(entry)
        row["kind"] = as_str(entry["kind"], join(path, "kind"))
        count = take(entry, "count", 0)
        row["count"] = 0 if count is None else as_int(count, join(path, "count"))
        row["queries"] = as_str_list(take(entry, "queries", []), join(path, "queries"))
        authorized = take(entry, "authorized", False)
        row["authorized"] = False if authorized is None else as_bool(authorized, join(path, "authorized"))
        out.append(row)
    return out


def _changes(value: Any) -> list[dict[str, Any]]:
    """changes[]：path/op 必填，bytes 可选，summary 缺省空串（渲染 MD 第 3 行用）。"""
    items = require_list(value, "changes")
    out: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        path = f"changes[{index}]"
        entry = require_mapping(item, path)
        need(entry, "path", path)
        need(entry, "op", path)
        row: dict[str, Any] = dict(entry)
        row["path"] = as_str(entry["path"], join(path, "path"))
        row["op"] = as_enum(entry["op"], CHANGE_OPS, join(path, "op"))
        size = take(entry, "bytes")
        row["bytes"] = None if size is None else as_int(size, join(path, "bytes"))
        summary = take(entry, "summary")
        row["summary"] = "" if summary is None else as_str(summary, join(path, "summary"), allow_empty=True)
        out.append(row)
    return out


def _review_stub(value: Any) -> dict[str, Any] | None:
    """review 摘要：{id, verdict, score}；未检视为 null（时间线显示「未检视」徽标，不阻塞交付 D-09）。"""
    if value is None:
        return None
    src = require_mapping(value, "review")
    need(src, "id", "review")
    need(src, "verdict", "review")
    out: dict[str, Any] = dict(src)
    out["id"] = as_str(src["id"], "review.id")
    out["verdict"] = as_enum(src["verdict"], REVIEW_STUB_VERDICTS, "review.verdict")
    score = take(src, "score")
    out["score"] = None if score is None else as_number(score, "review.score")
    return out


def _counts(value: Any, fields: tuple[str, ...], path: str) -> dict[str, Any]:
    """计数块（capture_coverage / source_completeness）：每个键都是非负整数，缺的补 0。"""
    src = require_mapping(value, path)
    out: dict[str, Any] = dict(src)
    for key in fields:
        raw = take(src, key, 0)
        n = 0 if raw is None else as_int(raw, join(path, key))
        if n < 0:
            fail(join(path, key), f"不能是负数：{n}")
        out[key] = n
    return out


def _digest(value: Any) -> dict[str, Any]:
    """外搜脱敏摘要：{count, domains[], kinds{}, queries[], redacted}；查询片段只留脱敏后的文本。

    这里只做形状校验（次数非负、域名/片段是字符串），脱敏本身在采集管线里做（`pipeline` 侧唯一入口），
    账本读回来时**不再二次加工**——写进去什么就是什么，审计才对得上。
    """
    src = require_mapping(value, "external_search_digest")
    out: dict[str, Any] = dict(src)
    count = take(src, "count", 0)
    out["count"] = 0 if count is None else as_int(count, "external_search_digest.count")
    if out["count"] < 0:
        fail("external_search_digest.count", f"不能是负数：{out['count']}")
    out["domains"] = as_str_list(take(src, "domains", []), "external_search_digest.domains")
    kinds = require_mapping(take(src, "kinds", {}), "external_search_digest.kinds")
    out["kinds"] = {str(k): as_int(v, join("external_search_digest.kinds", str(k))) for k, v in kinds.items()}
    queries = require_list(take(src, "queries", []), "external_search_digest.queries")
    rows: list[dict[str, Any]] = []
    for index, item in enumerate(queries):
        path = f"external_search_digest.queries[{index}]"
        entry = require_mapping(item, path)
        rows.append({"domain": as_str(take(entry, "domain") or "", join(path, "domain"), allow_empty=True),
                     "kind": as_str(take(entry, "kind") or "", join(path, "kind"), allow_empty=True),
                     "text": as_str(take(entry, "text") or "", join(path, "text"), allow_empty=True)})
    out["queries"] = rows
    redacted = take(src, "redacted", 0)
    out["redacted"] = 0 if redacted is None else as_int(redacted, "external_search_digest.redacted")
    return out


__all__ = [
    "CAPTURE_COVERAGE_FIELDS", "CHANGE_FIELDS", "CHANGE_OPS", "CHECKPOINT_FIELDS", "DIGEST_FIELDS",
    "ITERATION_FIELDS", "ITERATION_OPS",
    "ITERATION_OPTIONAL_FIELDS", "ITERATION_REQUIRED_FIELDS", "ITERATION_SUMMARY_MAX",
    "ITERATION_VISIBILITIES", "REVIEW_STUB_FIELDS", "REVIEW_STUB_VERDICTS", "SOURCE_COMPLETENESS_FIELDS",
    "validate_iteration", "validate_iterations_file",
]
