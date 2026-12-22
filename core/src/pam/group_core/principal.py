# 统一主体与鉴权契约（Group §2.2 抽象 1；WP-02 双平面改造）。
# 目的：单用户模式与团队模式在网关层就收敛成同一个 Principal（定义在 identity/principal.py，
#      本文件只留「动作 / 判定结果 / 引擎协议」这些与主体无关的契约），下游域模块只认 Principal + PolicyEngine。
#
# WP-02（REV-02）之后**没有 6 角色矩阵了**：角色收敛成两档 `read | write`，管理动作（增删成员 / 删项目 /
# 改策略）不再有角色，只认项目 owner（即平面 A 的 local_owner）。所以本文件里：
#   · `Role`（owner/admin/editor/reviewer/viewer/guest）已下线，替换为 `ProjectRole`（read/write）；
#   · `Action` 保留 9 个动作名（RPC → 动作的映射表在 project/policy.RPC_ACTION，改名字会动 44 个 RPC 的登记），
#     但每个动作只映射到三档之一：read / write / owner（`ACTION_TIER`）。
# 用法：
#   d = engine.authorize(p, Action.PROJECT_WRITE, project_id="prj_1")
#   if not d.allowed: raise GroupError(d.code or "role_insufficient")
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class Plane(StrEnum):
    """权限平面（契约 A）。平面 A = local_owner（宿主 OS 标准用户完整权限）；
    平面 B = team_member（薄围栏锁在共享项目根，只有 read/write 两档）；guest = 只读链接访客；
    enterprise_admin = 企业版管理员（默认只读，Break-Glass 激活期内才有跨用户读）。"""

    LOCAL_OWNER = "local_owner"
    TEAM_MEMBER = "team_member"
    GUEST = "guest"
    ENTERPRISE_ADMIN = "enterprise_admin"


class ProjectRole(StrEnum):
    """项目内角色：只有两档（WP-02 把 6 角色矩阵下线后的唯一真相）。"""

    READ = "read"
    WRITE = "write"


TIER_RANK: dict[ProjectRole, int] = {ProjectRole.READ: 1, ProjectRole.WRITE: 2}
"""两档强弱：write 覆盖 read（写的人当然能读自己的交付物）。"""

LEGACY_ROLE_TIERS: dict[str, ProjectRole] = {
    # 旧 6 角色（owner/admin/editor/reviewer/viewer/guest）的迁移读取口径：写权限的归一成 write，
    # 只读的归一成 read。只看不写的老数据读进来不会变成可写（fail-closed 方向）。
    "owner": ProjectRole.WRITE,
    "admin": ProjectRole.WRITE,
    "editor": ProjectRole.WRITE,
    "reviewer": ProjectRole.READ,
    "viewer": ProjectRole.READ,
    "guest": ProjectRole.READ,
}
"""旧角色 → 两档的迁移读取表（只用于读老库 / 老 project.json，不再有写入口）。"""


def tier_of(value: object) -> ProjectRole | None:
    """把库里的 / 配置里的角色字符串收成 ProjectRole：新值原样，旧 6 角色按迁移表归一，脏值 None（不抛）。"""
    if isinstance(value, ProjectRole):
        return value
    text = str(value or "").strip().lower()
    if not text:
        return None
    if text in LEGACY_ROLE_TIERS:
        return LEGACY_ROLE_TIERS[text]
    try:
        return ProjectRole(text)
    except ValueError:
        return None


def tier_covers(have: ProjectRole | str | None, need: ProjectRole | str) -> bool:
    """`have` 这一档够不够做 `need`：没有角色 = 不够（default-deny）；write 覆盖 read。"""
    got = tier_of(have)
    want = tier_of(need)
    if got is None or want is None:
        return False
    return TIER_RANK[got] >= TIER_RANK[want]


class Action(StrEnum):
    """鉴权动作清单（9 项，冻结；名字不动，改的是「动作 → 档位」的映射）。"""

    TEAM_ADMIN = "team.admin"
    PROJECT_READ = "project.read"
    PROJECT_WRITE = "project.write"
    PROJECT_SHARE = "project.share"
    PROJECT_REVIEW = "project.review"
    PROJECT_EXPORT = "project.export"
    SESSION_READ = "session.read"
    AUDIT_READ = "audit.read"
    PROJECT_ADMIN = "project.admin"


ACTION_TIER: dict[Action, ProjectRole | None] = {
    # None = 管理动作：两档角色都不够，只认项目 owner（平面 A 的 local_owner）。
    Action.TEAM_ADMIN: None,
    Action.PROJECT_ADMIN: None,
    Action.PROJECT_READ: ProjectRole.READ,
    Action.SESSION_READ: ProjectRole.READ,
    Action.AUDIT_READ: ProjectRole.READ,
    Action.PROJECT_EXPORT: ProjectRole.READ,
    Action.PROJECT_WRITE: ProjectRole.WRITE,
    Action.PROJECT_SHARE: ProjectRole.WRITE,
    Action.PROJECT_REVIEW: ProjectRole.WRITE,
}
"""动作 → 需要的档位（None = owner 专属）。

口径说明（改动前先看 tests/group/test_dual_plane.py 的矩阵）：
  · read 档：看项目 / 账本 / 会话原文 / 审计流水 / 导出（导出是只读打包，不写项目内容）；
  · write 档：写项目文件 / 生成只读链接 / 发起与撤销检视（落 review.json + 调模型，是写动作）；
  · owner：团队级设置与成员增删改、项目增删与成员增删改（"管理操作仅允许项目 owner"）。
"""


@dataclass(frozen=True, slots=True)
class AuthzDecision:
    """鉴权结果。allowed=False 时 code 必须是 group_core.errors.CODES 里的合法码（或调用方自定的 404 码）。"""

    allowed: bool
    code: str | None = None
    reason: str = ""
    tier: ProjectRole | None = None  # default-ok: 只用于端上显示「以什么档通过」，不参与判定

    @classmethod
    def ok(cls, tier: ProjectRole | None = None) -> AuthzDecision:  # default-ok: 允许时的附加信息；不传=不声明档位
        return cls(True, tier=tier)

    @classmethod
    def deny(cls, code: str, reason: str = "") -> AuthzDecision:
        return cls(False, code=code, reason=reason)


class PolicyEngine(Protocol):
    """O(1) 内存判定（实现见 project/policy.py）。"""

    def authorize(
        self,
        principal: "object",
        action: Action | str,
        project_id: str | None = None,  # default-ok: 团队级动作（team.admin / audit.read）没有项目维度
        rel_path: str | None = None,
        **kw: object,
    ) -> AuthzDecision: ...

    def invalidate(self, *, member_id: str | None = None, project_id: str | None = None) -> None: ...  # default-ok: 精确失效，缺省=整份缓存失效


__all__ = [
    "ACTION_TIER", "Action", "AuthzDecision", "LEGACY_ROLE_TIERS", "Plane", "PolicyEngine",
    "ProjectRole", "TIER_RANK", "tier_covers", "tier_of",
]
