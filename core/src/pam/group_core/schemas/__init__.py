# Familiar Group 四份核心 schema 的纯函数校验包（契约冻结见 Group 计划 §3.1/§3.2，T-101）。
# 这是什么：把 project.json / iterations.jsonl 单行 / review.json / bundle.json 从「磁盘上的裸 JSON」
#           收敛成字段齐全、可安全下游消费的 dict；不写盘、不读库、没有副作用（只读契约层）。
# 用法：
#   from pam.group_core.schemas import validate_project, validate_iterations_file
#   proj = validate_project(json.loads(Path(".familiar/project.json").read_text("utf-8")))
#   rows, bad = validate_iterations_file(".familiar/iterations.jsonl")   # 坏行只收集，不抛异常
# 失败语义：字段问题一律 ValueError，消息前缀是 JSON 路径（如 `findings[0].evidence: ...`）；
#           读到比本机新的 schema 一律 GroupError("schema_too_new")，由调用方改成只读打开（§3.1/§4.8）。
# 依赖：标准库（json/os/re/datetime）+ pam.group_core.errors / principal；不引第三方依赖（仓库没有 pydantic）。
from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any, NoReturn

from .. import CURRENT_SCHEMA
from ..errors import GroupError

SCHEMA_VERSION = CURRENT_SCHEMA
"""当前 schema 版本号（与 group_core.CURRENT_SCHEMA 同源；文档与前端引用这一个常量，不要各写一份）。"""

BAD_ROW_RAW_MAX = 500
"""坏行回执里保留的原始文本上限（字符），够看是哪种坏法，不把整行塞进错误体。"""

_HEX64 = re.compile(r"\A[0-9a-f]{64}\Z")


# ---------------------------------------------------------------------------
# 校验原语：只在 schemas 包内用；所有失败都带 JSON 路径，前端能直接定位到字段
# ---------------------------------------------------------------------------


def fail(path: str, message: str) -> NoReturn:
    """统一抛校验失败：`<json 路径>: <原因>`，例如 `members[1].role: 必须是 owner/admin/... 之一`。"""
    raise ValueError(f"{path}: {message}")


def join(path: str, key: str) -> str:
    """拼 JSON 路径：join("", "schema") -> "schema"；join("findings[0]", "evidence") -> "findings[0].evidence"。"""
    return f"{path}.{key}" if path else key


def need(obj: Mapping[str, Any], key: str, path: str) -> Any:
    """必填字段取值：缺键直接失败（显式 null 算「有键」，由各字段自己决定是否允许 null）。"""
    if key not in obj:
        fail(join(path, key), "必填字段缺失")
    return obj[key]


def take(obj: Mapping[str, Any], key: str, default: Any = None) -> Any:
    """可选字段取值：缺键与显式 null 一律返回 default（默认 None）。

    这样「没写这个字段」和「写了 null」在规范化后是同一种状态，下游不用两套分支。
    """
    value = obj[key] if key in obj else None
    return default if value is None else value


def require_mapping(value: Any, path: str) -> Mapping[str, Any]:
    """必须是 JSON 对象（dict 及其 Mapping 实现）。"""
    if not isinstance(value, Mapping):
        fail(path, f"必须是 JSON 对象，实际是 {type(value).__name__}")
    return value


def require_list(value: Any, path: str) -> list[Any]:
    """必须是 JSON 数组；字符串/对象不算（不要给 `"a,b"` 蒙混过关的机会）。"""
    if isinstance(value, (str, bytes)) or isinstance(value, Mapping) or not isinstance(value, (list, tuple)):
        fail(path, f"必须是 JSON 数组，实际是 {type(value).__name__}")
    return list(value)


def as_str(value: Any, path: str, *, allow_empty: bool = False) -> str:
    """字符串字段：StrEnum 按其值落成普通 str；默认不允许空串。"""
    if not isinstance(value, str):
        fail(path, f"必须是字符串，实际是 {type(value).__name__}")
    text = str(value)
    if not allow_empty and not text.strip():
        fail(path, "不能是空字符串")
    return text


def as_str_list(value: Any, path: str) -> list[str]:
    """字符串数组：逐项校验，返回普通 str 列表（顺序保留）。"""
    items = require_list(value, path)
    return [as_str(item, f"{path}[{i}]") for i, item in enumerate(items)]


def as_int(value: Any, path: str) -> int:
    """整数字段：bool 不算 int（`true` 混进版本号/字节数是真事故）。"""
    if isinstance(value, bool) or not isinstance(value, int):
        fail(path, f"必须是整数，实际是 {type(value).__name__}")
    return value


def as_number(value: Any, path: str) -> float:
    """浮点/整数字段：bool 不算数字；统一返回 float 便于比较。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        fail(path, f"必须是数字，实际是 {type(value).__name__}")
    return float(value)


def as_bool(value: Any, path: str) -> bool:
    """布尔字段：只收真正的 true/false，不收 0/1/'true'。"""
    if not isinstance(value, bool):
        fail(path, f"必须是布尔值，实际是 {type(value).__name__}")
    return value


def as_enum(value: Any, allowed: tuple[str, ...], path: str) -> str:
    """枚举字段：必须是 allowed 之一（StrEnum 成员自动按其值判定）。"""
    text = as_str(value, path)
    if text not in allowed:
        fail(path, f"必须是 {'/'.join(allowed)} 之一，实际 {text!r}")
    return text


def as_iso(value: Any, path: str) -> str:
    """ISO8601 时间串：能被 datetime 解析才收（允许 `Z` 结尾）；原样返回，不做时区改写。"""
    text = as_str(value, path)
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        fail(path, f"必须是 ISO8601 时间，实际 {text!r}")
    return text


def as_hex64(value: Any, path: str) -> str:
    """内容寻址的 sha256：64 位小写十六进制。"""
    text = as_str(value, path)
    if not _HEX64.match(text):
        fail(path, "必须是 64 位小写十六进制 sha256")
    return text


def check_schema(value: Any, path: str = "schema") -> int:
    """schema 版本闸：本机读得懂就返回，比本机新就 GroupError("schema_too_new")（上层只读打开）。"""
    version = as_int(value, path)
    if version < 1:
        fail(path, f"schema 必须 >= 1，实际 {version}")
    if version > CURRENT_SCHEMA:
        raise GroupError("schema_too_new", f"{path}={version} > CURRENT_SCHEMA={CURRENT_SCHEMA}")
    return version


# ---------------------------------------------------------------------------
# JSONL 读取：坏行容忍（账本 / 会话归档 / 索引都吃这一套）
# ---------------------------------------------------------------------------


def _iter_jsonl(path: str | os.PathLike[str]) -> list[tuple[int, str]]:
    """读 JSONL 成 [(行号, 去掉首尾空白的行文本)]，空行直接跳过（不算好行也不算坏行）。"""
    with open(path, "r", encoding="utf-8") as fh:
        return [(lineno, stripped) for lineno, raw in enumerate(fh, start=1) if (stripped := raw.strip())]


def _parse_line(text: str) -> tuple[dict[str, Any] | None, str]:
    """单行解析：返回 (对象, "") 或 (None, 原因)；不改写、不抛异常。"""
    try:
        row = json.loads(text)
    except json.JSONDecodeError as exc:
        return None, f"json 解析失败：{exc.msg}（第 {exc.colno} 列）"
    if not isinstance(row, dict):
        return None, f"不是 JSON 对象，实际是 {type(row).__name__}"
    return row, ""


def validate_jsonl(path: str | os.PathLike[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """逐行读 JSONL，返回 (合法行, 坏行)；坏行不抛异常，带 line（1 起）/raw/error。

    只做「能不能解析成 JSON 对象」，不套任何 schema——账本语义校验走 validate_iterations_file。
    """
    good: list[dict[str, Any]] = []
    bad: list[dict[str, Any]] = []
    for lineno, text in _iter_jsonl(path):
        row, error = _parse_line(text)
        if error:
            bad.append({"line": lineno, "raw": text[:BAD_ROW_RAW_MAX], "error": error})
            continue
        good.append(row)
    return good, bad


# 四个校验器与字段清单常量放在子模块里，这里只做再导出（import 顺序：原语 → 子模块 → __all__）。
from . import bundle as _bundle  # noqa: E402  （必须在原语定义之后导入，避免循环 import）
from . import iteration as _iteration  # noqa: E402
from . import project as _project  # noqa: E402
from . import review as _review  # noqa: E402
from .bundle import (  # noqa: E402
    BUNDLE_EXCLUDE_REASONS,
    BUNDLE_FIELDS,
    BUNDLE_FORBIDDEN_NAMES,
    BUNDLE_FORBIDDEN_PREFIXES,
    BUNDLE_OPTIONAL_FIELDS,
    BUNDLE_REQUIRED_FIELDS,
    OBJECT_FIELDS,
    validate_bundle,
)
from .iteration import (  # noqa: E402
    CHANGE_FIELDS,
    CHANGE_OPS,
    CHECKPOINT_FIELDS,
    ITERATION_FIELDS,
    ITERATION_OPS,
    ITERATION_OPTIONAL_FIELDS,
    ITERATION_REQUIRED_FIELDS,
    ITERATION_SUMMARY_MAX,
    ITERATION_VISIBILITIES,
    validate_iteration,
    validate_iterations_file,
)
from .project import (  # noqa: E402
    MEMBER_FIELDS,
    PROJECT_DEFAULTS_FIELDS,
    PROJECT_FIELDS,
    PROJECT_KINDS,
    PROJECT_OPTIONAL_FIELDS,
    PROJECT_QUOTA_FIELDS,
    PROJECT_REQUIRED_FIELDS,
    PROJECT_ROLES,
    PROJECT_SESSION_VISIBILITIES,
    PROJECT_SYNC_CHANNELS,
    PROJECT_SYNC_FIELDS,
    PROJECT_SYNC_MODES,
    PROJECT_VISIBILITIES,
    validate_project,
)
from .review import (  # noqa: E402
    EVIDENCE_FIELDS,
    EVIDENCE_TYPES,
    FINDING_FIELDS,
    REVIEW_AXES,
    REVIEW_FIELDS,
    REVIEW_OPTIONAL_FIELDS,
    REVIEW_REQUIRED_FIELDS,
    REVIEW_SEVERITIES,
    REVIEW_VERDICTS,
    validate_review,
    verdict_for,
)

__all__ = [
    "BAD_ROW_RAW_MAX",
    "BUNDLE_EXCLUDE_REASONS",
    "BUNDLE_FIELDS",
    "BUNDLE_FORBIDDEN_NAMES",
    "BUNDLE_FORBIDDEN_PREFIXES",
    "BUNDLE_OPTIONAL_FIELDS",
    "BUNDLE_REQUIRED_FIELDS",
    "CHANGE_FIELDS",
    "CHANGE_OPS",
    "CHECKPOINT_FIELDS",
    "EVIDENCE_FIELDS",
    "EVIDENCE_TYPES",
    "FINDING_FIELDS",
    "ITERATION_FIELDS",
    "ITERATION_OPS",
    "ITERATION_OPTIONAL_FIELDS",
    "ITERATION_REQUIRED_FIELDS",
    "ITERATION_SUMMARY_MAX",
    "ITERATION_VISIBILITIES",
    "MEMBER_FIELDS",
    "OBJECT_FIELDS",
    "PROJECT_DEFAULTS_FIELDS",
    "PROJECT_FIELDS",
    "PROJECT_KINDS",
    "PROJECT_OPTIONAL_FIELDS",
    "PROJECT_QUOTA_FIELDS",
    "PROJECT_REQUIRED_FIELDS",
    "PROJECT_ROLES",
    "PROJECT_SESSION_VISIBILITIES",
    "PROJECT_SYNC_CHANNELS",
    "PROJECT_SYNC_FIELDS",
    "PROJECT_SYNC_MODES",
    "PROJECT_VISIBILITIES",
    "REVIEW_AXES",
    "REVIEW_FIELDS",
    "REVIEW_OPTIONAL_FIELDS",
    "REVIEW_REQUIRED_FIELDS",
    "REVIEW_SEVERITIES",
    "REVIEW_VERDICTS",
    "SCHEMA_VERSION",
    "as_bool",
    "as_enum",
    "as_hex64",
    "as_int",
    "as_iso",
    "as_number",
    "as_str",
    "as_str_list",
    "check_schema",
    "fail",
    "join",
    "need",
    "require_list",
    "require_mapping",
    "take",
    "validate_bundle",
    "validate_iteration",
    "validate_iterations_file",
    "validate_jsonl",
    "validate_project",
    "validate_review",
    "verdict_for",
]
