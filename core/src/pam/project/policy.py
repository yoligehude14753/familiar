# 项目鉴权平面（契约 A 的判定入口；WP-02 / REV-02 之后只有两档）。
#
# 职责：把「谁 / 对哪个项目 / 能做哪个动作」收敛成唯一入口 `authorize()`，业务 Handler 只认
#      Principal + AuthzDecision，不再各写 `if role == "owner"`。平面 A（local_owner）与平面 B（team_member）
#      走同一条判定路径，没有 `if team_enabled:` 分支。
#
# WP-02 下线了什么（看 git 历史就知道以前这里是 6 角色 × 9 能力矩阵 + 路径级 ACL）：
#   · `Role` 6 枚举 → `ProjectRole`（read | write）两档；
#   · 路径级 ACL 表与它派生的一切（PERM_ACTIONS / ACL_PERMS / 最长前缀裁决）→ 全部删除；
#   · 单会话 Private 硬隔离 → 删除（共享项目内 100% 全共享）。
# 判定顺序（顺序即优先级；矩阵见 tests/group/test_dual_plane.py）：
#   1. 动作 → 档位（`group_core.principal.ACTION_TIER`）：read / write / owner（None = 管理动作，只认项目 owner）；
#   2. Guest：只按 principal.guest_scope（project_id / it_ids / paths）放行 project.read，越界 fence_denied；
#   3. 冻结（FIX-10）：fork 之后原项目只读，写动作 → project_frozen（先于档位判：冻结不是「你档位不够」）；
#   4. 平面 A：直接放行（本机主人不掉权，REV-02 坑①）；
#   5. 平面 enterprise_admin：只读放行；Break-Glass 激活期内才有跨用户读；写 → readonly_admin_violation；
#   6. 平面 B：取项目档位（项目级条目 > 团队级默认 `*`），write 覆盖 read；管理动作一律 role_insufficient。
#
# 用法：
#   eng = ProjectPolicyEngine(); eng.load_from_db(db)
#   d = eng.authorize(p, Action.PROJECT_WRITE, project_id="prj_1")
#   if not d.allowed: raise GroupError(d.code or "role_insufficient")
#   g = eng.authorize_guest(link, project_row, "file", rel_path="交付物/a.md")   # 访客只读端点
from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime
from typing import Any

from ..group_core.principal import ACTION_TIER, Action, AuthzDecision, Plane, ProjectRole, tier_covers, tier_of
from ..group_core.schemas import PROJECT_VISIBILITIES
from ..store.tables import columns_of

# 动作 → 它算不算「写」（冻结要拦的那几类）。读与导出照常放行：冻结不是删除，
# 原项目还要能被看、被导出、被对账 —— 正是「两线对比」要读它的历史。
WRITE_ACTIONS: frozenset[Action] = frozenset({
    Action.PROJECT_WRITE, Action.PROJECT_ADMIN, Action.PROJECT_SHARE, Action.PROJECT_REVIEW,
})
"""冻结要拦的动作：会改写项目内容 / 成员 / 分享面 / 检视调度的四类写。"""

FROZEN_CODE = "project_frozen"
"""冻结项目的写操作拦截码（Review §3 FIX-10：fork 之后原项目只读）。已在 group_core.errors.CODES 登记为 403。"""

# ---- 访客链接的判定口径（Review §2.4；与 §3.4 的契约码一致，另有两个只在这里用的码）----
SHARE_NOT_FOUND = "share_not_found"
"""链接不存在 / 已撤销 / 已过期：入口一律 404（不区分原因，否则等于告诉对方「这条链接曾经存在」）。"""

PROJECT_RESTRICTED = "project_restricted"
"""项目可见性是 restricted：不许访客链接访问，也不许再建访客链接。入口按 404 回（不暴露项目状态）。"""

GUEST_TARGET_NOT_FOUND = "not_found"
"""访客目标本身不该给（路径越界 / 落在 .familiar/private / 不认识的目标类型）：404。"""

PROJECT_RESTRICTED_VISIBILITY = "restricted"
"""禁止访客链接的项目可见性（`group_core.schemas.project.PROJECT_VISIBILITIES` 里的 restricted）。"""

GUEST_TARGET_KINDS: tuple[str, ...] = ("project", "timeline", "iteration", "session", "file", "unknown")
"""访客只读端点的目标类型（前五个对应 shared_http 的五个端点，unknown = 认不出来的 tail，一律 404）。"""

# RPC → 动作的映射（规格 §13.2），给网关拦截器用；写在这里是为了「权限只在一处定义」。
# projects.doctor 按 §13.2 只给 owner，9 动作里没有单独的自检动作，取团队级管理动作承载。
# WP-02：`projects.acl.list` / `projects.acl.set` 两条随路径级 ACL 一起下线，这里不再有映射。
RPC_ACTION: dict[str, Action] = {
    "team.info": Action.TEAM_ADMIN,
    "team.init": Action.TEAM_ADMIN,
    "team.policy.set": Action.TEAM_ADMIN,
    # member.list 是**读名单**，不是管理动作：§2.2 的管理操作只有「增删成员 / 删项目 / 改策略」，
    # 而成员名单连匿名访客首页（/v1/shared/<tok>/ 的 project.members）都会给。旧映射用团队管理动作承载，
    # 6 角色下线后 TEAM_ADMIN 变成 owner 专属，会让普通成员连「这个项目里有谁」都看不到 —— 那不是权限收紧，
    # 是功能坏了。9 动作是冻结的，团队级只读面用 AUDIT_READ（read 档）承载。
    "member.list": Action.AUDIT_READ,
    # member.join 是**自助加入**（`familiar://invite#<token>` 的兑换口）：它不改别人的身份，
    # 只把「调用它的这台设备」绑到邀请行上（role 由发邀请的人定）。读档 —— 谁都能兑换发给自己的邀请。
    "member.join": Action.PROJECT_READ,
    "member.invite": Action.TEAM_ADMIN,
    "member.update": Action.TEAM_ADMIN,
    "member.suspend": Action.TEAM_ADMIN,
    "member.remove": Action.TEAM_ADMIN,
    "projects.list": Action.PROJECT_READ,
    "projects.get": Action.PROJECT_READ,
    # Worker 设备名单是 Owner Core 本地的项目执行授权，不给项目 write 成员或共享项目访客。
    "project.worker_nodes.get": Action.PROJECT_ADMIN,
    "project.worker_nodes.set": Action.PROJECT_ADMIN,
    "projects.create": Action.PROJECT_ADMIN,
    "projects.update": Action.PROJECT_ADMIN,
    "projects.delete": Action.PROJECT_ADMIN,
    "projects.members.list": Action.PROJECT_READ,
    "projects.members.add": Action.PROJECT_ADMIN,
    "projects.members.remove": Action.PROJECT_ADMIN,
    "projects.members.role": Action.PROJECT_ADMIN,
    "projects.doctor": Action.TEAM_ADMIN,
    "iterations.list": Action.PROJECT_READ,
    "iterations.get": Action.PROJECT_READ,
    "iterations.rebuild": Action.PROJECT_WRITE,
    "iterations.record_manual": Action.PROJECT_WRITE,
    "iterations.fork": Action.PROJECT_WRITE,
    "iterations.compare": Action.PROJECT_READ,
    "sessions.read": Action.SESSION_READ,
    "reviews.start": Action.PROJECT_REVIEW,
    "reviews.get": Action.PROJECT_READ,
    "reviews.list": Action.PROJECT_READ,
    "reviews.cancel": Action.PROJECT_REVIEW,
    "reviews.appeal": Action.PROJECT_REVIEW,
    "shares.create": Action.PROJECT_SHARE,
    "shares.revoke": Action.PROJECT_SHARE,
    "shares.list": Action.PROJECT_SHARE,
    "sync.status": Action.PROJECT_READ,
    "sync.publish": Action.PROJECT_WRITE,
    "sync.retry": Action.PROJECT_WRITE,
    "sync.pause": Action.PROJECT_WRITE,
    "audit.list": Action.AUDIT_READ,
}

_MEMBERS_TABLE = "project_members"


def _norm_path(rel_path: str | None) -> str:
    p = (rel_path or "").strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.lstrip("/")


def _norm_prefix(prefix: str | None) -> str:
    """前缀归一：去首尾空白与 ./ 前缀，末尾不留 /（"docs/" 与 "docs" 同一前缀）。"""
    p = (prefix or "").strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.strip("/") if p not in ("", "/") else ""


def prefix_matches(prefix: str, rel_path: str) -> bool:
    """路径前缀匹配（访客 scope 的 paths 用）：空前缀 = 全项目；"docs" 匹配 "docs" 与 "docs/x"。"""
    p = _norm_prefix(prefix)
    if not p:
        return True
    path = _norm_path(rel_path)
    return path == p or path.startswith(p + "/")


class ProjectPolicyEngine:
    """PolicyEngine 的真实实现（契约见 group_core.principal.PolicyEngine）。

    O(1) 缓存形状：
      _roles:  dict[member_id, dict[project_id, ProjectRole]]  # 来自 project_members（唯一数据源）
      _frozen: dict[project_id, {reason, forked_to}]           # 冻结位（FIX-10）
    两者都是「装载一次、判定只读」，变更时只清命中的那一格，不整表重载。
    冻结位的真相是 `.familiar/project.json` 的 `frozen` / `frozen_reason` / `forked_to`；
    这里缓存一份是为了让 authorize() 保持 O(1)、不去每个请求读一次盘。
    """

    __slots__ = ("_roles", "_frozen", "_loaded", "_db")

    def __init__(self) -> None:
        self._roles: dict[str, dict[str, ProjectRole]] = {}
        self._frozen: dict[str, dict[str, Any]] = {}
        self._loaded = False
        self._db: Any = None

    # ---- 装载与失效 ----
    def load_from_db(self, db: Any, *, force: bool = False) -> "ProjectPolicyEngine":
        """一次装载 project_members（表还没登记时当空表，不抛）。返回 self 便于链式调用。"""
        if self._loaded and not force:
            return self
        self._db = db
        self._roles = {}
        for row in _table_rows(db, _MEMBERS_TABLE, ("project_id", "member_id", "role")):
            tier = tier_of(row.get("role"))  # 旧 6 角色读进来按迁移表归一（owner/editor→write，viewer→read）
            pid, mid = row.get("project_id"), row.get("member_id")
            if not pid or not mid or tier is None:
                continue
            self._roles.setdefault(str(mid), {})[str(pid)] = tier
        frozen: dict[str, dict[str, Any]] = {}
        for row in _table_rows(db, "projects", ("project_id", "meta_json")):
            pid = row.get("project_id")
            if not pid:
                continue
            try:
                meta = json.loads(row.get("meta_json") or "{}")
            except ValueError:
                continue
            if isinstance(meta, Mapping) and meta.get("frozen") is True:
                frozen[str(pid)] = {"reason": str(meta.get("frozen_reason") or "forked"),
                                    "forked_to": meta.get("forked_to")}
        self._frozen = {**frozen, **self._frozen}
        self._loaded = True
        return self

    def reload(self) -> "ProjectPolicyEngine":
        """整表重载（schema 变更 / 迁移完成后用；日常变更走 invalidate）。"""
        return self.load_from_db(self._db, force=True)

    def invalidate(self, *, member_id: str | None = None, project_id: str | None = None) -> None:  # default-ok: 两个都给才精确失效，缺省=整份缓存失效（更严）
        """精确失效：给 member_id → 只清这个成员的档位表；给 project_id → 清该项目的成员档位；
        两个都给 → 只清这一格；都不给 → 全清（事件总线丢消息时的兜底）。"""
        if member_id is None and project_id is None:
            self._roles.clear()
            return
        if member_id is not None and project_id is not None:
            per = self._roles.get(member_id)
            if per is not None:
                per.pop(project_id, None)
                if not per:
                    self._roles.pop(member_id, None)
            return
        if member_id is not None:
            self._roles.pop(member_id, None)
            return
        assert project_id is not None
        for per in self._roles.values():
            per.pop(project_id, None)
        self._roles = {mid: per for mid, per in self._roles.items() if per}

    # ---- 冻结位（Review §3 FIX-10：fork 之后原项目只读） ----
    def mark_frozen(self, project_id: str, reason: str = "forked", forked_to: str | None = None) -> dict[str, Any]:
        """记下「这个项目被冻住了」：fork 写完 project.json 当场调它，authorize() 立刻开始拦写。"""
        pid = str(project_id or "")
        if not pid:
            raise ValueError("mark_frozen 需要 project_id")
        record = {"reason": str(reason or "forked"), "forked_to": str(forked_to) if forked_to else None}
        self._frozen[pid] = record
        return dict(record)

    def frozen_record(self, project_id: str | None) -> dict[str, Any] | None:
        """冻结记录 `{reason, forked_to}`；没冻着返回 None。"""
        record = self._frozen.get(str(project_id or ""))
        return dict(record) if record else None

    def is_frozen(self, project_id: str | None) -> bool:
        return bool(project_id) and str(project_id) in self._frozen

    # ---- 写缓存（事件增量更新 / 单测直接摆状态；正式路径由 load_from_db + invalidate 承担） ----
    def set_role(self, member_id: str, project_id: str, role: ProjectRole | str) -> None:
        """设某成员在某项目上的档位（read | write；旧 6 角色按迁移表归一）。"""
        tier = tier_of(role)
        if tier is None:
            raise ValueError(f"unknown role: {role!r}（只能是 read / write）")
        self._roles.setdefault(member_id, {})[project_id] = tier

    def role_for(self, principal: Any, project_id: str | None) -> ProjectRole | None:
        """这个主体在某个项目上的档位：项目级条目 > 团队级默认（`*`）；什么都没有 = None（default-deny）。"""
        if principal.plane is Plane.LOCAL_OWNER:
            return ProjectRole.WRITE
        if principal.is_guest:
            return ProjectRole.READ
        per = self._roles.get(principal.member_id or "", {})
        if project_id:
            tier = per.get(str(project_id))
            if tier is not None:
                return tier
        return per.get("*") or principal.role_for(project_id)

    # ---- 判定 ----
    def authorize(
        self,
        principal: Any,
        action: Action | str,
        project_id: str | None = None,  # default-ok: 团队级动作没有项目维度；项目级动作的调用方都显式传 project_id
        rel_path: str | None = None,  # default-ok: 只有访客 scope 的路径维度用
        **kwargs: Any,
    ) -> AuthzDecision:
        """`allow_frozen=True` 只给「冻结项目的正当出口」用：从这一版重跑（fork）本身要读它的历史、写它的冻结位。
        其余写入口一律不许传它。其余未知关键字（老的 visibility= / resource_owner=）忽略并记一次迁移日志。"""
        allow_frozen = bool(kwargs.pop("allow_frozen", False))
        if kwargs:
            _note_legacy_kwargs(kwargs)
        act = _action_of(action)
        if act is None:
            # 认不出来的动作 = 调用方写错了动作名：default-deny 用 role_insufficient（与 identity.principal.authorize
            # 的兜底同一个码）。这里不许回 fence_denied —— 那是「路径越界」，会把程序员的错说成用户的错。
            return AuthzDecision.deny("role_insufficient", f"unknown action: {action!r}")
        need = ACTION_TIER[act]

        # 1. Guest：只读，且只在自己 scope 内。
        if principal.is_guest:
            if need is not None and need is ProjectRole.READ and self._guest_allows(principal, act, project_id, rel_path):
                return AuthzDecision.ok(ProjectRole.READ)
            return AuthzDecision.deny("fence_denied", "guest scope does not cover this request")

        # 2. 冻结（FIX-10）：先于档位判 —— 冻结不是「你的档位不够」，给 owner 加权也不该解冻。
        if not allow_frozen and project_id and act in WRITE_ACTIONS and self.is_frozen(project_id):
            record = self._frozen.get(str(project_id)) or {}
            where = record.get("forked_to") or "fork 出来的新项目"
            return AuthzDecision.deny(FROZEN_CODE,
                                      f"项目已冻结（{record.get('reason') or 'forked'}）："
                                      f"它是另一条线的起点，改动请到 {where} 那条线做")

        # 3. 平面 A：直接放行（不套 Group 围栏）。
        plane = principal.plane
        if plane is Plane.LOCAL_OWNER:
            return AuthzDecision.ok(ProjectRole.WRITE)

        # 4. 平面 enterprise_admin：只读；Break-Glass 激活期内才有跨用户读；写一律拒。
        if plane is Plane.ENTERPRISE_ADMIN:
            if not principal.break_glass_active:
                return AuthzDecision.deny("policy_locked", "管理员平面需要 Break-Glass 才能跨用户读")
            if need is not None and need is ProjectRole.READ:
                return AuthzDecision.ok(ProjectRole.READ)
            return AuthzDecision.deny("readonly_admin_violation", "管理员平面只能读，写操作一律拒")

        # 5. 平面 B：两档判定；管理动作（need is None）只有项目 owner（平面 A）能做。
        if need is None:
            return AuthzDecision.deny("role_insufficient",
                                      f"管理动作只允许项目 owner（平面 local_owner）：{act}")
        tier = self.role_for(principal, project_id)
        if tier is not None and tier_covers(tier, need):
            return AuthzDecision.ok(tier)
        return AuthzDecision.deny("role_insufficient",
                                  f"{principal.member_id or '?'} 在 {project_id or '-'} 上没有 {need.value} 档")

    # ---- 访客链接（Review §2.4）：建链前的项目闸 + 访客请求的唯一鉴权入口 ----
    @staticmethod
    def project_visibility(project: Any) -> str | None:
        """项目可见性：projects 表行（`visibility` 列）、project.json 元数据（`meta` / `meta_json`）三种形状都认。

        返回 `PROJECT_VISIBILITIES` 里的合法值；没有声明或声明非法 → None（调用方按 fail-closed 处理）。
        """
        if not isinstance(project, Mapping):
            return None
        for candidate in _project_visibility_candidates(project):
            if isinstance(candidate, str):
                text = candidate.strip().lower()
                if text in PROJECT_VISIBILITIES:
                    return text
        return None

    def authorize_share_create(self, project: Any) -> AuthzDecision:
        """建只读链接前的项目闸（`shares.create` 建链前必须过这里）。

        restricted 项目 → `project_restricted`，并且调用方在**建链之前**就返回：`share_links` 表不得新增行。
        """
        if not isinstance(project, Mapping):
            return AuthzDecision.deny("project_not_found", "project row missing")
        visibility = self.project_visibility(project)
        if visibility is None:
            return AuthzDecision.deny(PROJECT_RESTRICTED, "project visibility undeclared (fail-closed)")
        if visibility == PROJECT_RESTRICTED_VISIBILITY:
            return AuthzDecision.deny(PROJECT_RESTRICTED, "project visibility=restricted")
        return AuthzDecision.ok()

    def authorize_guest(self, share_link, project, target_kind, is_target_private: bool = False, *,
                        rel_path: str | None = None) -> AuthzDecision:  # default-ok: WP-02 之后没有私有目标，参数只为老调用点不炸
        """访客只读请求的唯一鉴权入口（`entry/shared_http.py` 调用）。

        判定顺序（顺序即优先级，改动前先看 tests/group/test_guest_authz.py 的矩阵）：

        1. 链接：不存在 / 已撤销 / 已过期 → `share_not_found`（404）；链接绑的 project_id 与目标项目不一致
           也当没有这条链接（能力凭据是绑项目的，串项目一律不认）。
        2. 项目：restricted → `project_restricted`（入口回 404）；可见性没有合法声明 → 同样拒（fail-closed）。
        3. `target_kind == "file"` 且路径穿越（`..` / 绝对路径 / 盘符）或落在 `.familiar/private` 下 → `not_found`。
        4. 认不出来的 `target_kind` → `not_found`（fail-closed）。

        WP-02：`is_target_private` 已无意义（共享项目 100% 全共享，单会话 Private 下线）；传 True 只会记一条
        迁移日志并按公开目标处理 —— 老调用点不会因此拿到 404，也不会因为漏改而把私密语义带回来。

        通过时返回 `AuthzDecision.ok(ProjectRole.READ)`：访客只有只读能力，具体能看哪几条还要过 `guest_scope`。
        """
        if is_target_private:
            _note_legacy_kwargs({"is_target_private": True})
        if not _link_live(share_link):
            return AuthzDecision.deny(SHARE_NOT_FOUND, "link missing / revoked / expired")
        if _link_bound_elsewhere(share_link, project):
            return AuthzDecision.deny(SHARE_NOT_FOUND, "link belongs to another project")
        if not isinstance(project, Mapping):
            return AuthzDecision.deny("project_not_found", "project row missing")
        visibility = self.project_visibility(project)
        if visibility is None:
            return AuthzDecision.deny(PROJECT_RESTRICTED, "project visibility undeclared (fail-closed)")
        if visibility == PROJECT_RESTRICTED_VISIBILITY:
            return AuthzDecision.deny(PROJECT_RESTRICTED, "visitor links are forbidden on a restricted project")
        kind = str(target_kind or "").strip().lower()
        if kind not in GUEST_TARGET_KINDS or kind == "unknown":
            return AuthzDecision.deny(GUEST_TARGET_NOT_FOUND, f"unknown guest target kind: {target_kind!r}")
        if kind == "file" and not guest_path_allowed(rel_path):
            return AuthzDecision.deny(GUEST_TARGET_NOT_FOUND, f"path not allowed for guests: {rel_path!r}")
        return AuthzDecision.ok(ProjectRole.READ)

    def _guest_allows(self, principal: Any, act: Action, project_id: str | None,
                      rel_path: str | None) -> bool:
        if act is not Action.PROJECT_READ:
            return False  # 访客只有账本与产物，没有会话原文 / 导出 / 分享
        scope = principal.guest_scope or {}
        scope_pid = scope.get("project_id")
        it_ids = [str(x) for x in (scope.get("it_ids") or [])]
        paths = [str(x) for x in (scope.get("paths") or [])]
        if scope_pid:
            if not project_id or str(scope_pid) != str(project_id):
                return False
        elif not (it_ids or paths):
            return False  # 空 scope 不放行任何东西
        if it_ids:
            cur = (principal.meta or {}).get("it_id")
            if cur is not None and str(cur) not in it_ids:
                return False
        if paths and rel_path is not None:
            if not any(prefix_matches(p, rel_path) for p in paths):
                return False
        return True

    # ---- 观测 ----
    def stats(self) -> dict[str, int]:
        return {"members": len(self._roles), "role_cells": sum(len(v) for v in self._roles.values())}


def _note_legacy_kwargs(kwargs: Mapping[str, Any]) -> None:
    """老的 visibility= / resource_owner= / is_target_private= 参数：忽略但留一条迁移日志（不抛、不改变判定）。"""
    from ..group_core.visibility import note_legacy_private

    note_legacy_private("policy.authorize", dict(kwargs))


def _action_of(action: Action | str) -> Action | None:
    if isinstance(action, Action):
        return action
    try:
        return Action(str(action))
    except ValueError:
        return None


def _project_visibility_candidates(project: Mapping[str, Any]) -> Iterator[Any]:
    """项目可见性的候选值，按可信度：投影列 → meta 对象 → meta_json 原文（读得出来就给）。"""
    yield project.get("visibility")
    meta = project.get("meta")
    if isinstance(meta, Mapping):
        yield meta.get("visibility")
    raw = project.get("meta_json")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
        if isinstance(parsed, Mapping):
            yield parsed.get("visibility")


def _link_live(link: Any) -> bool:
    """链接还在有效期内且没被撤销。看不懂的到期时间当已过期（fail-closed）。"""
    if not isinstance(link, Mapping):
        return False
    if link.get("revoked_at") not in (None, "", 0):
        return False
    expires = link.get("expires_ts", link.get("expires_at"))
    if expires in (None, ""):
        return True
    when = _epoch(expires)
    return when is not None and when > time.time()


def _epoch(value: Any) -> float | None:
    """到期时间 → epoch 秒；数值原样，ISO 字符串按 UTC/带偏移解析，认不出来返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            pass
        try:
            got = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        return got.timestamp() if got.tzinfo is not None else got.replace(tzinfo=None).timestamp()
    return None


def _link_bound_elsewhere(link: Mapping[str, Any], project: Any) -> bool:
    """链接绑的 project_id 与目标项目不一致：能力凭据是绑项目的，串项目一律当没有这条链接。"""
    if not isinstance(project, Mapping):
        return False
    a, b = link.get("project_id"), project.get("project_id")
    return bool(a) and bool(b) and str(a) != str(b)


def guest_path_allowed(rel_path: str | None) -> bool:
    """访客能碰的项目内相对路径：必须是相对路径、不含 `..`、不带盘符、不在 `.familiar/private` 下。

    `.familiar/private` 这条规则留着（它现在只是一个保留目录名：历史数据里可能还有东西，访客一律不给）。
    `None` 也算不放行 —— file 目标没有路径不是「整个项目」，是调用方漏传（fail-closed）。
    """
    if not isinstance(rel_path, str):
        return False
    text = rel_path.replace("\\", "/").strip()
    if not text or text.startswith("/"):
        return False
    head = text.split("/", 1)[0]
    if head.endswith(":") or ":" in head:  # C: / a:b 这类盘符或 ADS 写法
        return False
    parts = [seg for seg in text.split("/") if seg not in ("", ".")]
    if not parts or any(seg == ".." for seg in parts):
        return False
    norm = "/".join(parts)
    return not (norm == ".familiar/private" or norm.startswith(".familiar/private/"))


def _table_rows(db: Any, table: str, wanted: tuple[str, ...]) -> Iterator[dict]:
    """按「表里真有的列」取数：缺的列补 None，整表缺就空迭代；不因 schema 差一列而炸。"""
    cols = columns_of(db, table)
    if "project_id" not in cols:
        return iter(())
    select = [c for c in wanted if c in cols]
    try:
        rows = db.all(f"SELECT {', '.join(select)} FROM {table}")
    except sqlite3.Error:
        return iter(())
    return iter([{c: r.get(c) for c in wanted} for r in rows])


__all__ = [
    "FROZEN_CODE", "GUEST_TARGET_KINDS", "GUEST_TARGET_NOT_FOUND", "PROJECT_RESTRICTED",
    "PROJECT_RESTRICTED_VISIBILITY", "ProjectPolicyEngine", "RPC_ACTION", "SHARE_NOT_FOUND",
    "WRITE_ACTIONS", "guest_path_allowed", "prefix_matches",
]
