# `.familiar/project.json` 的校验与规范化（Group 计划 §3.2 冻结行；字段来源 规格 §4.2）。
# 这是什么：项目身份（project_id/name/kind/owner/visibility）+ 成员与档位 + 默认策略 + 敏感规则 +
#           配额 + 同步段。校验通过返回补默认值后的 dict（未知字段原样保留，schema 1 的向前照旧读要求
#           「新增字段必须可选」）；失败抛 ValueError，前缀是 JSON 路径。
# 用法：
#   from pam.group_core.schemas import validate_project
#   proj = validate_project(json.loads(raw))      # ValueError: members[1].role: 必须是 read/write 之一
#   proj["members"], proj["visibility"], proj["defaults"]["session_visibility"]
# WP-02（REV-02）：6 角色枚举下线 —— members[].role 只剩 read | write；`acl` 字段不再校验也不再落盘
#   （路径级 ACL 表已下线，老 project.json 里的 acl 数组读到时原样透传、不做判定，见 `_legacy_acl`）。
# 依赖：pam.group_core.principal.ProjectRole + 本包原语；只用标准库。
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..principal import ProjectRole, tier_of
from . import (
    as_enum,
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

# §3.2 冻结的必填字段顺序（文档与前端按这个顺序展示）
PROJECT_REQUIRED_FIELDS: tuple[str, ...] = (
    "schema", "project_id", "name", "kind", "owner", "visibility",
    "members", "defaults", "sensitive_rules", "quota", "sync",
)
PROJECT_OPTIONAL_FIELDS: tuple[str, ...] = ("created_at", "created_by", "root", "acl", "keys", "meta")
PROJECT_FIELDS: tuple[str, ...] = PROJECT_REQUIRED_FIELDS + PROJECT_OPTIONAL_FIELDS
"""project.json 的完整字段清单常量（供前端/文档引用；缺的必填字段会被校验器拒绝）。"""

PROJECT_KINDS: tuple[str, ...] = ("finance", "code", "research", "mixed")
PROJECT_VISIBILITIES: tuple[str, ...] = ("team", "restricted", "link")
PROJECT_ROLES: tuple[str, ...] = tuple(role.value for role in ProjectRole)
"""项目内档位两枚举（read / write），与 principal.ProjectRole 同源（6 角色矩阵已下线）。"""

MEMBER_FIELDS: tuple[str, ...] = ("member_id", "role", "display_name")
PROJECT_DEFAULTS_FIELDS: tuple[str, ...] = ("session_visibility", "review_profile", "sensitive_scan")
PROJECT_SESSION_VISIBILITIES: tuple[str, ...] = ("inherit", "shared")
"""会话默认可见性：`inherit` = 跟团队策略（缺省），`shared` = 明示全共享。
单会话 Private 已下线（REV-03）：老 project.json 里写着 `private` 的读到时归一成 `shared`（迁移读取，不抛）。"""
PROJECT_SENSITIVE_SCANS: tuple[str, ...] = ("on", "off")
PROJECT_QUOTA_FIELDS: tuple[str, ...] = ("bundle_max_bytes", "review_tokens_per_day")
PROJECT_SYNC_FIELDS: tuple[str, ...] = ("mode", "channel", "last_published")
PROJECT_SYNC_MODES: tuple[str, ...] = ("auto", "manual", "paused")
PROJECT_SYNC_CHANNELS: tuple[str, ...] = ("fs", "lan", "direct", "relay")
ACL_PERMS: tuple[str, ...] = ()  # 已下线（WP-02）：路径级 ACL 表与读写路径一起移除，常量留着只为老代码 import 不炸
ACL_FIELDS: tuple[str, ...] = ()  # 同上

# 默认值（规格 §4.2：quota 缺省继承团队策略，None 即「继承」；sync.channel 由能力探测决定，不手填）
DEFAULT_DEFAULTS: dict[str, Any] = {
    "session_visibility": "inherit",
    "review_profile": "default_reviewer",
    "sensitive_scan": "on",
}
DEFAULT_QUOTA: dict[str, Any] = {"bundle_max_bytes": None, "review_tokens_per_day": None}
DEFAULT_SYNC: dict[str, Any] = {"mode": "auto", "channel": None, "last_published": None}


def validate_project(obj: Mapping[str, Any] | Any) -> dict[str, Any]:
    """校验 project.json 并返回规范化 dict；失败抛 ValueError（消息带 JSON 路径）。"""
    src = require_mapping(obj, "project")
    for key in PROJECT_REQUIRED_FIELDS:
        need(src, key, "")

    out: dict[str, Any] = dict(src)  # 未知字段透传：schema 1 只允许新增可选字段，不能就地丢数据
    out["schema"] = check_schema(src["schema"])
    out["project_id"] = as_str(src["project_id"], "project_id")
    out["name"] = as_str(src["name"], "name")
    out["kind"] = as_enum(src["kind"], PROJECT_KINDS, "kind")
    out["owner"] = as_str(src["owner"], "owner")
    out["visibility"] = as_enum(src["visibility"], PROJECT_VISIBILITIES, "visibility")
    out["members"] = _members(src["members"])
    out["defaults"] = _defaults(src["defaults"])
    out["sensitive_rules"] = as_str_list(src["sensitive_rules"], "sensitive_rules")
    out["quota"] = _quota(src["quota"])
    out["sync"] = _sync(src["sync"])

    out["created_at"] = _optional_iso(take(src, "created_at"), "created_at")
    created_by = take(src, "created_by")
    out["created_by"] = out["owner"] if created_by is None else as_str(created_by, "created_by")
    root = take(src, "root")
    out["root"] = "." if root is None else as_str(root, "root")
    out["acl"] = _legacy_acl(take(src, "acl", []))
    return out


def _members(value: Any) -> list[dict[str, Any]]:
    """members[]：member_id 必填且全局唯一（§3.2 去重），role 只有 read / write 两档（旧 6 角色读进来归一）。"""
    items = require_list(value, "members")
    if not items:
        fail("members", "至少要有一个成员（owner 自己）")
    seen: dict[str, int] = {}
    out: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        path = f"members[{index}]"
        entry = require_mapping(item, path)
        need(entry, "member_id", path)
        need(entry, "role", path)
        member_id = as_str(entry["member_id"], join(path, "member_id"))
        if member_id in seen:
            fail(join(path, "member_id"), f"成员重复：{member_id}（已在 members[{seen[member_id]}] 出现）")
        seen[member_id] = index
        raw_role = entry["role"]
        if tier_of(raw_role) is None:
            fail(join(path, "role"), f"必须是 {'/'.join(PROJECT_ROLES)} 之一")
        role = tier_of(raw_role).value  # 旧 6 角色（owner/admin/editor→write，reviewer/viewer/guest→read）迁移读取
        display_name = take(entry, "display_name")
        row: dict[str, Any] = dict(entry)
        row["member_id"] = member_id
        row["role"] = role
        row["display_name"] = "" if display_name is None else as_str(display_name, join(path, "display_name"), allow_empty=True)
        out.append(row)
    return out


def _defaults(value: Any) -> dict[str, Any]:
    """defaults：会话默认可见性 inherit|shared、检视 Profile 名、敏感扫描开关；缺的补默认值。

    老 project.json 里写 `session_visibility = "private"` 的（单会话 Private 已下线）归一成 `shared`，
    这是迁移读取：不抛异常，也不让一个已废止的取值把整份项目元数据卡死。"""
    src = require_mapping(value, "defaults")
    out = dict(DEFAULT_DEFAULTS)
    out.update(src)
    raw_vis = src.get("session_visibility", out["session_visibility"])
    if isinstance(raw_vis, str) and raw_vis.strip().lower() == "private":
        raw_vis = "shared"
    out["session_visibility"] = as_enum(raw_vis, PROJECT_SESSION_VISIBILITIES, "defaults.session_visibility")
    out["review_profile"] = as_str(src.get("review_profile", out["review_profile"]), "defaults.review_profile")
    out["sensitive_scan"] = as_enum(src.get("sensitive_scan", out["sensitive_scan"]),
                                    PROJECT_SENSITIVE_SCANS, "defaults.sensitive_scan")
    return out


def _quota(value: Any) -> dict[str, Any]:
    """quota：项目包上限/每日检视 token；None 表示继承团队策略（规格 §4.2），负数直接拒。"""
    src = require_mapping(value, "quota")
    out: dict[str, Any] = dict(DEFAULT_QUOTA)
    for key in PROJECT_QUOTA_FIELDS:
        raw = src.get(key, out[key])
        if raw is None:
            out[key] = None
            continue
        if isinstance(raw, bool) or not isinstance(raw, int):
            fail(join("quota", key), f"必须是整数或 null（null = 继承团队策略），实际是 {type(raw).__name__}")
        if raw < 0:
            fail(join("quota", key), f"不能是负数，实际 {raw}")
        out[key] = raw
    return out


def _sync(value: Any) -> dict[str, Any]:
    """sync：mode 手填，channel 由能力探测决定（本机校验只认已知通道），last_published 记最后一次发布到的版本。"""
    src = require_mapping(value, "sync")
    out: dict[str, Any] = dict(DEFAULT_SYNC)
    mode = src.get("mode", out["mode"])
    out["mode"] = as_enum(mode, PROJECT_SYNC_MODES, "sync.mode")
    channel = src.get("channel", out["channel"])
    out["channel"] = None if channel is None else as_enum(channel, PROJECT_SYNC_CHANNELS, "sync.channel")
    last = src.get("last_published", None)
    out["last_published"] = None if last is None else as_str(last, "sync.last_published")
    return out


def _legacy_acl(value: Any) -> list[dict[str, Any]]:
    """`acl[]` 的迁移读取：路径级 ACL 表与读写路径已在 WP-02 下线。

    老 project.json 里可能还留着这个数组：原样透传（不校验、不判定、不写库），只为「读到旧文件不炸」；
    新写的 project.json 不会再带它（service.write_meta 的字段集里没有 acl）。"""
    if not isinstance(value, (list, tuple)):
        return []
    return [dict(item) for item in value if isinstance(item, Mapping)]


def _optional_iso(value: Any, path: str) -> str | None:
    """可选时间字段：缺省/null 记 null，有值必须是 ISO8601。"""
    return None if value is None else as_iso(value, path)


__all__ = [
    "ACL_FIELDS", "ACL_PERMS", "DEFAULT_DEFAULTS", "DEFAULT_QUOTA", "DEFAULT_SYNC", "MEMBER_FIELDS",
    "PROJECT_DEFAULTS_FIELDS", "PROJECT_FIELDS", "PROJECT_KINDS", "PROJECT_OPTIONAL_FIELDS",
    "PROJECT_QUOTA_FIELDS", "PROJECT_REQUIRED_FIELDS", "PROJECT_ROLES", "PROJECT_SESSION_VISIBILITIES",
    "PROJECT_SENSITIVE_SCANS", "PROJECT_SYNC_CHANNELS", "PROJECT_SYNC_FIELDS", "PROJECT_SYNC_MODES",
    "PROJECT_VISIBILITIES", "validate_project",
]
