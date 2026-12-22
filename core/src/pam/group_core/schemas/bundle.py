# `.familiar/bundles/*/bundle.json` 的校验与规范化（Group 计划 §3.2 冻结行；字段来源 规格 §8.3）。
# 这是什么：项目包的清单（发布时生成，随包走）——内容寻址对象表 + 排除表 + 账本锚点 + 签名。
#           包是团队核之间唯一的共享通道，所以这里同时是出站门禁：派生视图、同步中间物、私有会话
#           一律不许出现在 objects[] 里（宁可拒收整包，也不让私有内容悄悄出站）。
# 用法：
#   from pam.group_core.schemas import validate_bundle
#   manifest = validate_bundle(json.loads(raw))
#   # ValueError: objects[2].path: bundle.objects 禁止包含 ITERATION.md（派生视图由接收端自己渲染，§8.2）
# 强校验（§3.2）：objects[] 禁止包含 ITERATION.md、`.familiar/bundles/` 前缀、任何 visibility=private 的会话
#                 （对象自带 visibility、对象 session_id 命中 private_sessions、或路径命中私有会话文件三种写法都拦）。
# 依赖：本包原语 + pam.group_core.errors.GroupError；只用标准库。
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import (
    as_hex64,
    as_int,
    as_iso,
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

BUNDLE_REQUIRED_FIELDS: tuple[str, ...] = (
    "schema", "project_id", "team_id", "built_at", "ledger_upto",
    "ledger_rows_sha", "objects", "excluded", "signature",
)
BUNDLE_OPTIONAL_FIELDS: tuple[str, ...] = ("bundle_id", "bytes", "private_sessions", "mode", "built_by")
BUNDLE_FIELDS: tuple[str, ...] = BUNDLE_REQUIRED_FIELDS + BUNDLE_OPTIONAL_FIELDS
"""bundle.json 的完整字段清单常量（供前端/文档引用）。"""

BUNDLE_FORBIDDEN_NAMES: tuple[str, ...] = ("ITERATION.md",)
"""派生视图不进包：接收端用同一渲染器本地生成，包永不冲突（§8.2）。"""

BUNDLE_FORBIDDEN_PREFIXES: tuple[str, ...] = (".familiar/bundles/",)
"""上传中间物（分块暂存）不进包、不进账本、不进版本库。"""

BUNDLE_EXCLUDE_REASONS: tuple[str, ...] = ("sync_intermediate", "private", "too_large", "bulk_attachment",
                                           "local_index", "ignored")
"""excluded[].why 的已知取值（文档/前端图标用）。为免新增理由要升 schema，这里只登记不硬校验，why 为空才拒。

`local_index` = `.familiar/index.json`（本机 path -> project_id 索引）：键是本机绝对目录，不进包（L4 验收 P1）。
"""
OBJECT_FIELDS: tuple[str, ...] = (
    "path", "sha256", "bytes", "mode", "offset", "chunked", "chunks", "visibility", "session_id",
)
EXCLUDED_FIELDS: tuple[str, ...] = ("path", "why")
OBJECT_MODES: tuple[str, ...] = ("append", "full")
OBJECT_VISIBILITIES: tuple[str, ...] = ("team", "redacted")


def validate_bundle(obj: Mapping[str, Any] | Any) -> dict[str, Any]:
    """校验 bundle.json 并返回规范化 dict；失败抛 ValueError（消息带 JSON 路径）。"""
    src = require_mapping(obj, "bundle")
    for key in BUNDLE_REQUIRED_FIELDS:
        need(src, key, "")

    out: dict[str, Any] = dict(src)
    out["schema"] = check_schema(src["schema"])
    out["project_id"] = as_str(src["project_id"], "project_id")
    out["team_id"] = as_str(src["team_id"], "team_id")
    out["built_at"] = as_iso(src["built_at"], "built_at")
    out["ledger_upto"] = as_str(src["ledger_upto"], "ledger_upto")
    out["ledger_rows_sha"] = as_str(src["ledger_rows_sha"], "ledger_rows_sha")
    out["signature"] = as_str(src["signature"], "signature", allow_empty=True)  # 空串 = 未签名（同机直连模式）
    private_sessions = as_str_list(take(src, "private_sessions", []), "private_sessions")
    out["private_sessions"] = private_sessions
    out["objects"] = _objects(src["objects"], set(private_sessions))
    out["excluded"] = _excluded(src["excluded"])
    size = take(src, "bytes")
    out["bytes"] = None if size is None else as_int(size, "bytes")
    return out


def _objects(value: Any, private_sessions: set[str]) -> list[dict[str, Any]]:
    """objects[]：相对路径 + sha256，且逐条过「不进包」门禁（派生视图 / 同步中间物 / 私有会话）。"""
    items = require_list(value, "objects")
    out: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    for index, item in enumerate(items):
        path = f"objects[{index}]"
        entry = require_mapping(item, path)
        need(entry, "path", path)
        need(entry, "sha256", path)
        rel = _rel_path(entry["path"], join(path, "path"))
        if rel in seen:
            fail(join(path, "path"), f"对象重复：{rel}（已在 objects[{seen[rel]}] 出现；同一路径只许一条，增量靠 offset）")
        seen[rel] = index
        _reject_forbidden(rel, join(path, "path"))
        _reject_private(rel, entry, private_sessions, path)

        row: dict[str, Any] = dict(entry)
        row["path"] = rel
        row["sha256"] = as_hex64(entry["sha256"], join(path, "sha256"))
        size = take(entry, "bytes")
        row["bytes"] = 0 if size is None else as_int(size, join(path, "bytes"))
        if row["bytes"] < 0:
            fail(join(path, "bytes"), f"不能是负数，实际 {row['bytes']}")
        mode = take(entry, "mode")
        row["mode"] = "" if mode is None else as_str(mode, join(path, "mode"))
        if row["mode"] and row["mode"] not in OBJECT_MODES:
            fail(join(path, "mode"), f"必须是 {'/'.join(OBJECT_MODES)} 之一，实际 {row['mode']!r}")
        offset = take(entry, "offset")
        row["offset"] = None if offset is None else as_int(offset, join(path, "offset"))
        if row["offset"] is not None and row["offset"] < 0:
            fail(join(path, "offset"), f"不能是负数，实际 {row['offset']}")
        chunks = take(entry, "chunks")
        row["chunks"] = None if chunks is None else as_int(chunks, join(path, "chunks"))
        if row["chunks"] is not None and row["chunks"] < 1:
            fail(join(path, "chunks"), f"分块数必须 >= 1，实际 {row['chunks']}")
        visibility = take(entry, "visibility")
        row["visibility"] = "" if visibility is None else as_str(visibility, join(path, "visibility"))
        session_id = take(entry, "session_id")
        row["session_id"] = "" if session_id is None else as_str(session_id, join(path, "session_id"))
        out.append(row)
    return out


def _excluded(value: Any) -> list[dict[str, Any]]:
    """excluded[]：{path, why}；why 必须写清（C4-C 断言就吃 why=private）。"""
    items = require_list(value, "excluded")
    out: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        path = f"excluded[{index}]"
        entry = require_mapping(item, path)
        need(entry, "path", path)
        need(entry, "why", path)
        row: dict[str, Any] = dict(entry)
        row["path"] = _rel_path(entry["path"], join(path, "path"))
        row["why"] = as_str(entry["why"], join(path, "why"))
        out.append(row)
    return out


def _rel_path(value: Any, path: str) -> str:
    """包内路径必须是相对项目根的路径：去掉 `./`，拒绝绝对路径、盘符、`..` 跳根。"""
    text = as_str(value, path).replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    if not text:
        fail(path, "不能是空路径")
    if text.startswith("/"):
        fail(path, "必须是相对项目根的路径（不能以 / 开头）")
    head = text.split("/", 1)[0]
    if len(head) == 2 and head[1] == ":":
        fail(path, "必须是相对项目根的路径（不能带盘符）")
    if any(part == ".." for part in text.split("/")):
        fail(path, "不允许用 .. 跳出项目根")
    return text


def _reject_forbidden(rel: str, path: str) -> None:
    """派生视图与同步中间物不进包（§8.2）：按文件名与目录前缀拦。"""
    name = rel.rsplit("/", 1)[-1]
    if name in BUNDLE_FORBIDDEN_NAMES:
        fail(path, f"bundle.objects 禁止包含 {name}（派生视图由接收端自己渲染，§8.2）")
    for prefix in BUNDLE_FORBIDDEN_PREFIXES:
        stem = prefix.rstrip("/")
        if rel == stem or rel.startswith(prefix):
            fail(path, f"bundle.objects 禁止包含 {prefix} 下的上传中间物（不进包、不进账本）")


def _reject_private(rel: str, entry: Mapping[str, Any], private_sessions: set[str], path: str) -> None:
    """任何 private 会话都不许进包：三种写法都拦（对象自带 visibility / session_id / 归档文件名）。"""
    visibility = take(entry, "visibility")
    if visibility is not None and as_str(visibility, join(path, "visibility")) == "private":
        fail(join(path, "visibility"), "visibility=private 的会话禁止进包（D-04/D-07；只能记在 excluded[]）")
    session_id = take(entry, "session_id")
    if session_id is not None:
        sid = as_str(session_id, join(path, "session_id"))
        if sid in private_sessions:
            fail(join(path, "session_id"), f"会话 {sid} 是 private，禁止进包")
    sid_from_path = _session_id_of(rel)
    if sid_from_path is not None and sid_from_path in private_sessions:
        fail(join(path, "path"), f"会话 {sid_from_path} 是 private，禁止进包")


def _session_id_of(rel: str) -> str | None:
    """从 `sessions/sess_xxx.jsonl` / `.familiar/sessions/sess_xxx.jsonl` 里取出会话 id。"""
    parts = rel.split("/")
    if len(parts) < 2 or parts[-2] != "sessions" or not parts[-1].endswith(".jsonl"):
        return None
    if len(parts) > 2 and parts[-3] != ".familiar":
        return None
    return parts[-1][: -len(".jsonl")]


__all__ = [
    "BUNDLE_EXCLUDE_REASONS", "BUNDLE_FIELDS", "BUNDLE_FORBIDDEN_NAMES", "BUNDLE_FORBIDDEN_PREFIXES",
    "BUNDLE_OPTIONAL_FIELDS", "BUNDLE_REQUIRED_FIELDS", "EXCLUDED_FIELDS", "OBJECT_FIELDS",
    "OBJECT_MODES", "OBJECT_VISIBILITIES", "validate_bundle",
]
