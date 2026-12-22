# 团队核域模块（Group 计划 §2.1 的 team 模块；T-110 / T-111 / T-112）：
#   store   —— teams / members / audit_events 的建表、索引、0.6.1 迁移 M1 / M2，成员增查改与审计写入
#   invite  —— 30 分钟 TTL 邀请链接、一次性兑换、成员激活 + 设备绑定（复用 pairing 语义）
# 表结构在 store/tables.py 登记（属主模块 team.store，data=user）；建表与写入口只在本包，别的模块调这里的函数。
# 统一主体从 identity/principal.py 取：claims → Principal，单用户核照样是 OwnerPrincipal(mem_owner)，下游不写 if team_enabled。
# 用法：
#   from pam.team import ensure_schema, list_members, audit
#   from pam.team.invite import create_invite, redeem
from __future__ import annotations

from .invite import create_invite, redeem, revoke
from .store import (
    DEFAULT_TEAM_ID,
    OWNER_MEMBER_ID,
    Membership,
    audit,
    ensure_schema,
    get_member,
    list_members,
    set_status,
    upsert_member,
)

__all__ = [
    "DEFAULT_TEAM_ID", "OWNER_MEMBER_ID", "Membership", "audit", "create_invite", "ensure_schema",
    "get_member", "list_members", "redeem", "revoke", "set_status", "upsert_member",
]
