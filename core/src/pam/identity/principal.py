# 双平面主体（契约 A 的唯一落点；WP-02 / REV-02）。
#
# 这是什么：一次请求的「主体」只有这一个定义 —— `Principal`（frozen dataclass，字段照契约 A）。
#   平面 A `local_owner`：宿主 OS 标准用户，拥有 $HOME 与全部个人会话的完整权限，**不套 Group 围栏**；
#   平面 B `team_member`：薄围栏锁在共享项目根里，项目内只有 read / write 两档（6 角色矩阵已下线）；
#   `guest`：只读链接访客（无账号）；
#   `enterprise_admin`：企业版管理员，平时只读，Break-Glass 激活期内才有跨用户读。
#
# 单一入口：`resolve_principal(claims, ...)` —— 全仓只有这一处把 claims 拼成 Principal；
#   `principal_of_connection(app, conn)` 是网关（WS/RPC/HTTP）拿主体的唯一入口，内部也只调它。
#   任何模块都不许自己拼 `Principal(...)`（要造主体就调 local_owner/team_member/guest/enterprise_admin 或本文件）。
#
# 用法：
#   p = resolve_principal(claims, current_host=app.keys.host_id)          # 令牌 → 主体
#   p = principal_of_connection(app, conn)                                # 网关连接 → 主体（内部同一个入口）
#   require(Action.PROJECT_WRITE, p, engine, project_id="prj_1")          # 不通过抛 GroupError
#   require_upload(p, scope=UPLOAD_SCOPE_SESSION)                         # 上传：按目标归属分流（聊天附件 / 项目）
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Mapping

from ..group_core.errors import GroupError
from ..group_core.principal import (
    ACTION_TIER,
    Action,
    AuthzDecision,
    Plane,
    PolicyEngine,
    ProjectRole,
    tier_covers,
    tier_of,
)

OWNER_MEMBER_ID = "mem_owner"
"""单用户核的 owner 成员号（与 team.store.OWNER_MEMBER_ID 同值）。"""

TEAM_WIDE = "*"
"""`project_roles` 里的通配键：团队级默认档（旧 role_default 的迁移落点）。项目级条目优先于它。"""




@dataclass(frozen=True, slots=True)
class Principal:
    """契约 A 的主体定义。字段顺序与含义逐字对齐规格 §2.2。

    附注字段（不改契约，只为把「现在是哪台核 / 展示名 / 访客 scope / 运行时标注」带上）：
      team_id / display_name / guest_scope / meta。
    """

    plane: Plane
    member_id: str | None = None  # default-ok: 主体字段：单用户核没有成员号时按 mem_owner 走（local_owner() 会显式给）
    device_id: str | None = None  # default-ok: 设备归属标注，不参与权限判定
    host_id: str = "local"
    # 仅 plane == team_member 使用：严格收敛为 read | write（键 = project_id，`*` = 团队级默认）
    project_roles: Mapping[str, ProjectRole] = field(default_factory=dict)
    # 仅 plane == enterprise_admin 且处于 Break-Glass 激活期有效（令牌纯内存，进程重启即失效）
    break_glass_session: Any = None  # default-ok: enterprise 模块的 BreakGlassToken；平时为 None
    team_id: str | None = None  # default-ok: 单团队部署下可为 None（判定不读它）
    display_name: str = ""  # default-ok: 纯展示
    guest_scope: Mapping[str, Any] | None = None  # default-ok: 只有 guest 平面有 scope
    meta: Mapping[str, Any] = field(default_factory=dict)  # default-ok: 运行时标注（it_id 等），不参与权限判定

    # ---- 构造快捷方式（网关与测试只用这四条，不再各自拼字段） ----
    @classmethod
    def local_owner(cls, host_id: str = "local", device_id: str | None = None,  # default-ok: 设备归属标注，不参与权限判定
                    member_id: str | None = None, display_name: str = "") -> "Principal":  # default-ok: 设备标注 + 展示名
        return cls(plane=Plane.LOCAL_OWNER, host_id=str(host_id or "local"),
                   member_id=str(member_id or OWNER_MEMBER_ID), device_id=device_id, display_name=display_name)

    @classmethod
    def team_member(cls, team_id: str, member_id: str, host_id: str = "local",
                    device_id: str | None = None,  # default-ok: 设备标注不参与判定
                    project_roles: Mapping[str, Any] | None = None, display_name: str = "") -> "Principal":
        clean: dict[str, ProjectRole] = {}
        for pid, role in dict(project_roles or {}).items():
            tier = tier_of(role)
            if tier is not None and str(pid):
                clean[str(pid)] = tier
        return cls(plane=Plane.TEAM_MEMBER, host_id=str(host_id or "local"), member_id=str(member_id),
                   device_id=device_id, team_id=str(team_id or ""), project_roles=clean,
                   display_name=display_name)

    @classmethod
    def guest(cls, scope: Mapping[str, Any] | None, host_id: str = "guest", display_name: str = "") -> "Principal":
        return cls(plane=Plane.GUEST, host_id=str(host_id or "guest"), member_id=None,
                   guest_scope=dict(scope or {}), display_name=display_name)

    @classmethod
    def enterprise_admin(cls, host_id: str = "local", member_id: str | None = None,  # default-ok: 单用户核的企业管理员没有成员号（判定只看平面，不看成员号）
                         device_id: str | None = None, break_glass_session: Any = None,  # default-ok: 未激活时无令牌
                         display_name: str = "") -> "Principal":
        return cls(plane=Plane.ENTERPRISE_ADMIN, host_id=str(host_id or "local"), member_id=member_id,
                   device_id=device_id, break_glass_session=break_glass_session, display_name=display_name)

    @classmethod
    def system(cls, name: str = "pipeline") -> "Principal":
        """后台作业 / 采集管线自身：按平面 A 的本地属主走（它跑在同一个 OS 用户下）。"""
        return cls(plane=Plane.LOCAL_OWNER, host_id=name, member_id=None, display_name=name,
                   meta={"system": name})

    # ---- 纯字段判定（查库的判定在 PolicyEngine） ----
    @property
    def is_guest(self) -> bool:
        return self.plane is Plane.GUEST

    @property
    def break_glass_active(self) -> bool:
        token = self.break_glass_session
        return self.plane is Plane.ENTERPRISE_ADMIN and token is not None

    def role_for(self, project_id: str | None = None) -> ProjectRole | None:  # default-ok: None = 问团队级默认档（不是「某个空项目」，代码里显式走 TEAM_WIDE 分支）
        """这个主体在某个项目上的档位：项目级条目 > 团队级默认（`*`）> 没有（None）。"""
        if self.plane is Plane.LOCAL_OWNER:
            return ProjectRole.WRITE  # 平面 A 在自己机器上就是 owner
        if self.plane is Plane.GUEST:
            return ProjectRole.READ
        if not project_id:
            return self.project_roles.get(TEAM_WIDE)
        return self.project_roles.get(str(project_id)) or self.project_roles.get(TEAM_WIDE)


# ---------------------------------------------------------------- 单一入口：claims → Principal


def resolve_principal(claims: Mapping[str, Any] | None, *, current_host: str | None = None,
                      break_glass: Any = None) -> Principal:  # default-ok: 只有 enterprise 平面传 Break-Glass 令牌
    """令牌 claims → Principal。**全仓唯一**的拼装点，四条路按顺序判：

    1) 企业版管理员：claims 带 `plane == "enterprise_admin"`（或 kind=enterprise_admin）→ 平面 enterprise_admin；
       只有显式传入 active 的 Break-Glass 令牌才算「激活期内」（令牌本身不落盘、不进 claims 之外的地方）；
    2) guest：claims 有 `guest_scope`（或 kind=guest）→ 只读访客；
    3) 本机主人：claims 显式 `plane == "local_owner"`（`identity.auth.member_claims` 对 `mem_owner` 就这么标）
       → 平面 local_owner：**有成员行也不降权**（REV-02 坑①：Group 权限不许反向限制本机主人）；
    4) 团队成员：`member_id` 与 `team_id` 都在 → 平面 team_member，按 claims 的 `project_roles`（或旧
       `role_default` 迁移成 `{"*": read|write}`）给档位；
    5) 其余（老令牌、单用户核、字段没带全）→ 平面 local_owner：0.6.1 行为逐字不变。

    `current_host`：当前这台 Core 的 host_id；给了才核对 claims.core_host（另一台核签发的令牌 → wrong_core）。

    `device_id` 缺省取 claims 的 `node_id`：一次请求的「哪台设备」本来就只有一个真源（登录令牌里的节点号），
    没必要让调用方再抄一份。
    """
    src: dict[str, Any] = dict(claims or {})
    host_id = str(src.get("host_id") or "local")
    device_id = str(src.get("device_id") or src.get("node_id") or "") or None
    display_name = str(src.get("display_name") or "")
    plane_hint = str(src.get("plane") or src.get("kind") or "").strip().lower()

    if plane_hint == Plane.ENTERPRISE_ADMIN.value:
        return Principal.enterprise_admin(host_id=host_id, member_id=str(src.get("member_id") or "") or None,
                                          device_id=device_id, break_glass_session=break_glass,
                                          display_name=display_name)

    scope = src.get("guest_scope")
    if scope is not None or plane_hint == Plane.GUEST.value:
        return Principal.guest(scope if isinstance(scope, Mapping) else {}, host_id=host_id, display_name=display_name)

    member_id = str(src.get("member_id") or "").strip()
    team_id = str(src.get("team_id") or "").strip()
    if plane_hint == Plane.LOCAL_OWNER.value:  # 显式平面 A：本机主人，有成员行也不降权
        return Principal.local_owner(host_id=host_id, device_id=device_id, member_id=member_id or None,
                                     display_name=display_name)
    if not member_id or not team_id:  # 单用户核 / 老令牌：不带成员信息就是平面 A，不在这里猜
        return Principal.local_owner(host_id=host_id, device_id=device_id, display_name=display_name)

    ensure_member_usable(str(src.get("member_status") or src.get("status") or "active"))
    check_core(src.get("core_host"), current_host or src.get("current_host"))

    roles = src.get("project_roles")
    grants: dict[str, Any] = {}
    if isinstance(roles, Mapping):
        grants.update({str(k): v for k, v in roles.items()})
    legacy = tier_of(src.get("role_default"))
    if legacy is not None and TEAM_WIDE not in grants:
        grants[TEAM_WIDE] = legacy  # 旧令牌只有 role_default：按团队级默认档迁移（项目级条目仍可覆盖它）
    p = Principal.team_member(team_id=team_id, member_id=member_id, host_id=host_id, device_id=device_id,
                              project_roles=grants, display_name=display_name)
    meta = src.get("meta")
    return replace(p, meta=dict(meta)) if isinstance(meta, dict) and meta else p


def resolve_from_claims(claims: dict | None, *, current_host: str | None = None) -> Principal:
    """`resolve_principal` 的旧名（老调用方 / 老测试用）。行为完全一致，只是不带 Break-Glass 令牌。"""
    return resolve_principal(claims, current_host=current_host)


def principal_of_connection(app: Any, conn: Any) -> Principal:
    """网关唯一入口：一条 WS/RPC 连接 → Principal（claims 取 trust.who_of，Break-Glass 取企业版内存状态）。

    成员关系每次现读（`Auth.refresh_claims`）：握手时拷进 `conn.who` 的 claims 里没有成员字段（令牌不带身份快照），
    而邀请兑换 / 改档 / 挂起都发生在连接还连着的时候。不刷新的话同一条连接会用旧平面一直判到端上重连，
    「只读成员照样能写」就会在「兑换完的那条连接上」继续成立。刷新后的 claims 顺手写回连接，后续读者看到同一份。
    """
    from . import trust

    host = getattr(getattr(app, "keys", None), "host_id", None)
    claims = trust.who_of(conn)
    fresh = _claim_refresh(app, claims)
    if fresh is not None:
        claims = fresh
        if isinstance(getattr(conn, "who", None), dict):
            conn.who = fresh
    plane_hint = str((claims or {}).get("plane") or "").strip().lower()
    token = None
    if plane_hint == Plane.ENTERPRISE_ADMIN.value:
        state = getattr(app, "break_glass", None)
        token = state.current() if state is not None and hasattr(state, "current") else None
    return resolve_principal(claims, current_host=host, break_glass=token)


def _claim_refresh(app: Any, claims: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """成员关系现读一遍；没有可刷新的一层（没装 auth / 老核 / 非人机身份）就返回 None，调用方按原 claims 走。

    **这里不吞读库异常**：库/表读不出来这件事在下面那层（`identity.auth.member_claims`）已经按 sqlite3.Error
    收成「没有成员关系」了，所以走到这里的失败只剩「代码写错了 / 身份链路被破坏」。把它兜成 None 等于把
    「令牌解析炸了」静默降成匿名主体（平面 A 有完整权限），是放行而不是降级 —— 必须当场抛给调用方。
    """
    if not claims:
        return None
    auth = getattr(app, "auth", None)
    refresh = getattr(auth, "refresh_claims", None)
    if not callable(refresh):
        return None
    out = refresh(claims)
    return dict(out) if isinstance(out, Mapping) else None


def principal_of_claims(app: Any, claims: Mapping[str, Any] | None) -> Principal:
    """HTTP 入口用：`trust.bearer` 拿到的 who → Principal（与网关同一条 `resolve_principal`）。

    `check_access` 已经把成员关系现读填好了，所以这里不再刷新一遍。
    """
    host = getattr(getattr(app, "keys", None), "host_id", None)
    return resolve_principal(claims, current_host=host)


UPLOAD_SCOPE_SESSION = "session"
"""上传归属：聊天附件（个人会话 `sessions` 作用域）。落盘仍在工作区 `uploads/`，但**不算**往共享工作区里写。"""

UPLOAD_SCOPE_PROJECT = "project"
"""上传归属：项目工作区 / 交付物（`project_chat` 旁聊与项目目录）。这一档才是「写共享工作区」。"""

UPLOAD_SCOPES: tuple[str, str] = (UPLOAD_SCOPE_SESSION, UPLOAD_SCOPE_PROJECT)


def upload_scope_of(raw: Any) -> str | None:
    """归一上传归属：`None` / 空 → None（**没声明**，调用方按归属推导或按 session 兜底）；只认 session / project。

    认不出的值抛 `ValueError`（HTTP 面回 400 `bad_request`）：不猜、不降级成 session，
    否则端上写错一个词就能悄悄换掉闸位。
    """
    text = str(raw if raw is not None else "").strip().lower()
    if not text:
        return None
    if text in UPLOAD_SCOPES:
        return text
    raise ValueError(f"scope 只能是 {' / '.join(UPLOAD_SCOPES)}")


def upload_scope_of_context(context: Mapping[str, Any] | None) -> str:
    """一段会话上下文 → 上传归属（**全仓唯一**的推导处）：项目旁聊 = `project`，其余会话 = `session`。

    判据与 `project.chat.authorize_chat` 写进会话 context 的键同源（`project_chat` / `project_id`）。
    """
    ctx = dict(context or {})
    return UPLOAD_SCOPE_PROJECT if (ctx.get("project_chat") or ctx.get("project_id")) else UPLOAD_SCOPE_SESSION


def require_upload(principal: Principal, *, scope: str, what: str = "上传文件") -> None:
    """**按上传目标归属分流**的唯一闸位（HTTP 上传与挂到消息都调它；WP-02 之后 P1 的修正）。

    为什么按归属分：上传落盘的位置（工作区 `uploads/<日期>/`）对两种用途是同一个目录，
    但「聊天附件」是**个人会话**里的一件事，和「往共享项目里放东西」不是同一档权限。按目录判会把
    只读成员的聊天附件一起误杀（K20：`ro=read` 的成员发图一律 `403 role_insufficient`，聊天文字却完全放行）。

      · `session`（聊天附件）：已认证、不是只读访客就放行 —— 与 `chat.send` **同一档**（团队成员身份即够，
        不要求 write；主聊天是个人会话，不是项目写）；
      · `project`（项目工作区 / 交付物）：走 `require_workspace_write`，平面 B 的只读成员仍是
        `403 role_insufficient`（文案逐字不变，K20 的 188 B 响应体按这一档复现）；
      · 平面 `guest`：两个归属都 `fence_denied`（只读链接访客没有文件系统）；
      · 平面 `enterprise_admin`：两个归属都 `readonly_admin_violation`（管理员平面只能读）。

    三个码都是 403（`entry/http_status.CODE_STATUS`）。调用方按 scope 传值，别在这里再写 if。
    """
    if principal.plane is Plane.LOCAL_OWNER:
        return
    if principal.plane is Plane.ENTERPRISE_ADMIN:
        raise GroupError("readonly_admin_violation", f"管理员平面只能读：{what}被拒")
    if principal.plane is Plane.GUEST:
        raise GroupError("fence_denied", f"访客平面没有文件系统：{what}被拒")
    if scope == UPLOAD_SCOPE_PROJECT:
        require_workspace_write(principal, what=what)
        return
    # session：与 chat.send 同档 —— 已认证的团队成员就能给自己的会话放附件
    return


def require_workspace_write(principal: Principal, *, what: str = "写共享工作区") -> None:
    """**没有项目维度**的写闸（产物上传 / 产物改名这类动作；WP-02）。

    上传本身不再无脑走这里：`POST /v1/uploads` 现在按**目标归属**判（`require_upload`），
    聊天附件与 `chat.send` 同档，只有 `scope=project` 才落到这条闸上。

    `ProjectFence.resolve(path, required_role)` 管的是「这个路径在不在你的根里、档位够不够」；
    上传、产物改名这些动作手上只有一个文件名，没有共享项目根可比——它们要判的正是围栏里那半条「档位够不够」：

      · 平面 A `local_owner`：放行（本机主人对自己的机器有完整权限）；
      · 平面 `enterprise_admin`：`readonly_admin_violation`（管理员平面只能读）；
      · 平面 `guest`：`fence_denied`（访客没有文件系统）；
      · 平面 B `team_member`：`write` 档（团队级默认 `*` 或任一项目条目）才放行，只读成员 → `role_insufficient`。

    三个码都是 403（`entry/http_status.CODE_STATUS`），端上只就地提示、不清登录态。
    """
    plane = principal.plane
    if plane is Plane.LOCAL_OWNER:
        return
    if plane is Plane.ENTERPRISE_ADMIN:
        raise GroupError("readonly_admin_violation", f"管理员平面只能读：{what}被拒")
    if plane is Plane.GUEST:
        raise GroupError("fence_denied", f"访客平面没有文件系统：{what}被拒")
    tier = principal.role_for(None)
    if tier is ProjectRole.WRITE or any(t is ProjectRole.WRITE for t in principal.project_roles.values()):
        return
    raise GroupError("role_insufficient",
                     f"{principal.member_id or '?'} 是只读成员：{what}需要 write 档（{tier.value if tier else 'none'}）")


# ---------------------------------------------------------------- 成员状态 / 令牌归属


def ensure_member_usable(status: str) -> None:
    """成员状态能不能用：挂起 → member_suspended，已离开 → member_left。其他状态（invited / revoked）不在这里拦，
    由邀请兑换那条路自己报 invite_expired / invite_used。"""
    if status == "suspended":
        raise GroupError("member_suspended")
    if status == "left":
        raise GroupError("member_left")


def check_core(bound: str | None, current: str | None) -> None:
    """令牌是哪台团队核签发的（claims.core_host）和当前这台比：不一致 → wrong_core（同一成员在别的核活跃，
    one-core-per-user）。任何一边没给就不拦（老端 / 本机核首启），行为同 0.6.1。"""
    b, c = str(bound or "").strip().lower(), str(current or "").strip().lower()
    if b and c and b != c:
        raise GroupError("wrong_core", f"令牌属于 {b}，当前是 {c}")


# ---------------------------------------------------------------- 判定


def authorize(action: Action | str, principal: Principal, engine: PolicyEngine | None = None, *,
              project_id: str | None = None,  # default-ok: 团队级动作不立项；项目级动作的调用方都显式传
              rel_path: str | None = None) -> AuthzDecision:  # default-ok: 访客 scope 的路径维度才用
    """做一次鉴权判定并返回结果（不抛错）。给了引擎就走引擎；没给按平面 + 档位兜底。

    WP-02：这里**不再有 Private 硬隔离**（共享项目 100% 全共享），也**不再有 6 角色矩阵**；
    兜底判定只认「平面 → 档位 → 动作档位」这一条链。
    """
    name = action.value if isinstance(action, Action) else str(action)
    if engine is not None:
        return engine.authorize(principal, name, project_id=project_id, rel_path=rel_path)
    act = Action(name) if name in {a.value for a in Action} else None
    if act is None:
        return AuthzDecision.deny("role_insufficient", f"unknown action: {name!r}")
    need = ACTION_TIER[act]
    if principal.plane is Plane.LOCAL_OWNER:
        return AuthzDecision.ok(ProjectRole.WRITE)
    if principal.plane is Plane.ENTERPRISE_ADMIN:
        if need is not None and principal.break_glass_active:
            return AuthzDecision.ok(ProjectRole.READ)
        return AuthzDecision.deny("readonly_admin_violation" if need is not None else "policy_locked",
                                  "管理员平面默认只读：跨用户读需要 Break-Glass")
    if principal.is_guest:
        return AuthzDecision.ok(ProjectRole.READ) if need is not None and need is ProjectRole.READ else \
            AuthzDecision.deny("fence_denied", "访客只有只读能力")
    tier = principal.role_for(project_id)
    if need is not None and tier is not None and tier_covers(tier, need):
        return AuthzDecision.ok(tier)
    return AuthzDecision.deny("role_insufficient", f"{principal.member_id or '?'} 没有 {need or 'owner'} 档")


def require(action: Action | str, principal: Principal, engine: PolicyEngine | None = None, **kw: Any) -> AuthzDecision:
    """authorize 的抛错版：不通过就抛 GroupError（码取自判定结果，缺省 role_insufficient）。"""
    d = authorize(action, principal, engine, **kw)
    if not d.allowed:
        raise GroupError(d.code or "role_insufficient", d.reason)
    return d


__all__ = [
    "OWNER_MEMBER_ID", "Principal", "TEAM_WIDE", "UPLOAD_SCOPES", "UPLOAD_SCOPE_PROJECT", "UPLOAD_SCOPE_SESSION",
    "authorize", "check_core", "ensure_member_usable",
    "principal_of_claims", "principal_of_connection", "require", "require_upload", "require_workspace_write",
    "resolve_from_claims", "resolve_principal", "upload_scope_of", "upload_scope_of_context",
]
