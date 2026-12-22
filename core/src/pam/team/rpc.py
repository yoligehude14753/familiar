# 团队域的接口（team.* / member.* / audit.*）：Group §3.4 方法表。
# 只调用 team.store / team.invite 的公开函数，不在这里拼业务 SQL（表属主是 team.store）。
# 方法表照常登记（tests/test_modules.py 要按 owns.rpc 逐条核验「这个前缀真的管着已注册的方法」），开关在
# translated() 里判：模块关着时每个处理函数入口直接回 module_disabled，框架的 owns.rpc 拦截（call_text 里
# modules.rpc_ok）是第一道 —— 对调用方来说等于「方法不存在」。
#
# 本文件另外承担 Group 五个域模块共用的网关水管（其余四个 rpc.py 从这里 import，避免同一个判定抄五遍）：
#   principal_of(app, conn)  令牌 / 连接 claims → Principal（单用户核退回 owner，0.6.1 行为不变）
#   engine_of(app)           ProjectPolicyEngine 单例（挂 app.group_policy，装载一次、判定只读）
#   guard(app, conn, rpc名)  先 authorize 再进处理函数；不通过抛 GroupError 转成的 RpcError
#   fail(GroupError)         GroupError → RpcError（错误码逐字保留，文案带下一步）
from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from ..base.rpc_base import Route, RpcError, need
from ..base.timeconv import ms
from ..group_core.dto import PageDTO, normalize_pages
from ..group_core.errors import CODES, GroupError
from ..group_core.principal import Action
from ..identity.principal import Principal
from ..identity import trust
from ..identity.principal import authorize
from ..project.policy import RPC_ACTION, ProjectPolicyEngine
from . import invite as invite_mod
from . import store
from .directory import directory_of

if TYPE_CHECKING:
    from ..app import App

TEAM_POLICY_KV = "group.team_policy"  # 团队策略（口令要求 / 邀请有效期 / 默认角色）：kv 一层 JSON，不另开表
DEFAULT_TEAM_POLICY: dict[str, Any] = {"require_passphrase": False, "invite_ttl_s": invite_mod.TTL_S, "default_role": "write"}
INVITE_TTL_MAX = 7 * 86400  # 邀请最长 7 天（D-07 的语义，链接侧同量级）


# ---------------------------------------------------------------- 共用网关水管


def principal_of(app: "App", conn: Any) -> Principal:
    """这条连接的 Principal：团队核认 claims 里的成员，单用户核 / 老令牌退回 owner(mem_owner)。"""
    return trust_principal(app, conn)


def trust_principal(app: "App", conn: Any) -> Principal:
    """网关 → 主体的唯一入口（identity.principal.principal_of_connection）：这里只是个转发名，
    判定 / 拼装全在那一个函数里，别的模块不许自己拼 Principal。"""
    from ..identity.principal import principal_of_connection

    return principal_of_connection(app, conn)


def engine_of(app: "App") -> ProjectPolicyEngine:
    """鉴权引擎单例（O(1) 内存 ACL）。挂 app.group_policy：进程内一份，判定只读，写路径自己 invalidate。"""
    eng = getattr(app, "group_policy", None)
    if not isinstance(eng, ProjectPolicyEngine):
        eng = ProjectPolicyEngine().load_from_db(app.db)
        app.group_policy = eng
    return eng


def fail(err: GroupError) -> RpcError:
    """GroupError → RpcError：码逐字保留（§3.4 的 19 个契约码），文案带下一步。"""
    text = f"{err.message}：{err.detail}" if err.detail else err.message
    return RpcError(err.code, text)


def guard(app: "App", conn: Any, method: str, **kw: Any) -> Principal:
    """每个 RPC 的统一入口校验：先解析主体，再过 PolicyEngine.authorize（动作取 project/policy.RPC_ACTION）。

    WP-02：AuthZ 拒绝一律是 403 码（fence_denied / role_insufficient / project_frozen / policy_locked /
    readonly_admin_violation），AuthN（401）只由网关的鉴权层发 —— RPC 层不产出 401，也不把权限拒绝
    伪装成 not_found（"存在但你看不到" 那套私有语义随单会话 Private 一起下线了）。"""
    # 五个 group 域模块的每个 RPC 都从这里过：表在这里确保存在（幂等、进程内一次）。
    # 少了这一步，新数据目录里第一个进来的请求就打不出表——实测 acceptance 的播种第一步
    # projects.create 会 `no such table: projects`，projects.get 会 `no such table: iterations`。
    ensure_team(app)
    action = kw.pop("action", None) or RPC_ACTION.get(method)
    if action is None:  # 没登记映射的方法不许蒙混过关：默认按只读项目权限判
        action = Action.PROJECT_READ
    p = principal_of(app, conn)
    d = authorize(action, p, engine_of(app), **kw)
    if d.allowed:
        return p
    code = d.code or "role_insufficient"
    if code not in CODES:  # 契约码之外的判定码：按「权限不足」回，不许凭空造 401 / 静默放行
        code = "role_insufficient"
    raise fail(GroupError(code, d.reason))


def translated(fn, *, app: "App | None" = None, module: str | None = None):
    """处理函数外面套的三件事：
    ① 模块开关：模块关着 → 直接 module_disabled（框架在 call_text 里按 owns.rpc 已经拦了一道，这里是第二道：
       方法表照常登记，所以 tests/test_modules.py 的「每条 owns.rpc 前缀都管着一个已注册方法」照样能核验）；
    ② 错误翻译：域模块内部一律抛 GroupError（§3.4），网关只认 RpcError —— 翻译只在这一层做；
    ③ 分页归一（FIX-05）：出口处 `normalize_pages` 给每一页补齐 `next_cursor`（`PageDTO` 的三键）。
       五个域模块（team / project / iteration / review / share_sync）都从本文件拿 `translated`，
       所以分页形状在这里统一，不用五个 handler 各写一遍、也不用碰别人的 rpc.py。"""
    import functools

    @functools.wraps(fn)
    async def call(params: dict, conn: Any) -> Any:
        if app is not None and module and not app.modules.enabled(module):
            raise fail(GroupError("module_disabled"))
        try:
            out = await fn(params, conn)
        except GroupError as e:
            raise fail(e) from None
        return normalize_pages(out)

    return call


def page_window(p: dict, *, default_limit: int, max_limit: int) -> tuple[int, int]:
    """分页入参 → (offset, limit)。只读 `offset` / `limit` 两个键：方法参数表在 `proto/methods.json` 里冻着
    （`projects.page` = limit / offset / query），这里多读一个键就是接口契约多一条，要改得先改表）。"""
    off = p.get("offset")
    off = off if isinstance(off, int) and not isinstance(off, bool) and off >= 0 else 0
    return max(0, int(off)), limit_param(p, default_limit=default_limit, max_limit=max_limit)


def limit_param(p: dict, *, default_limit: int, max_limit: int) -> int:
    """只取 `limit` 一个键（`member.list` / `audit.list` 的参数表里只有 limit，没有 offset）。"""
    lim = p.get("limit")
    lim = lim if isinstance(lim, int) and not isinstance(lim, bool) and lim >= 1 else default_limit
    return max(1, min(int(lim), max_limit))


def page_of(items: Any, *, offset: int = 0, limit: int = 20, total: int | None = None) -> dict:
    """**已切好**的一页 → `PageDTO` 的三键（`items / total / next_cursor`）+ 老的 `offset/limit`（只加不减）。

    调用方自己切窗口（`rows[off:off + lim]`），这里只负责给游标：`total` 要传「符合条件的一共多少条」，
    不传就按本页条数算（那意味着没有下一页）。
    """
    page = PageDTO.of(list(items or ()), total=total, offset=offset, limit=limit)
    return {**page.to_dict(), "offset": max(0, int(offset)), "limit": max(1, int(limit))}


def member_changed(app: "App", member_id: str) -> None:
    """成员行变了（名字 / 角色 / 状态）：让 `team.directory` 的缓存**当场**失效。

    为什么是显式失效而不是只等事件：`member.updated` 的发射点还没进 `proto/events.json`
    （事件表由 lead 侧统一重新生成，本波次不碰 `proto/*`），所以写路径自己把缓存刷掉——
    下一次读（时间线 / 访客首页 / 成员列表 / 项目成员）立刻是新名，既不靠 TTL 也不靠重启。
    `MemberDirectory.bind` 里对 `member.updated` 的订阅照旧生效：事件一进来，别的持有者用同一口径失效。
    """
    mid = str(member_id or "")
    if not mid:
        return
    directory_of(app).invalidate(mid)


def ensure_team(app: "App") -> None:
    """建表 + M1/M2 迁移（幂等），进程内只跑一次。"""
    if getattr(app, "group_team_ready", False):
        return
    store.ensure_schema(app.db)
    app.group_team_ready = True


# ---------------------------------------------------------------- 序列化


def member_row(m: store.Membership) -> dict:
    return {"member_id": m.member_id, "team_id": m.team_id, "display_name": m.display_name, "role": m.role,
            "status": m.status, "invited_by": m.invited_by, "created_at": ms(m.created_at),
            "updated_at": ms(m.updated_at), "invite_expires_at": ms(m.invite_expires_at),
            "left_at": ms(m.left_at)}


def team_policy(app: "App") -> dict:
    """团队策略：kv 里的值叠在默认值上（缺的键走默认，不返回半份对象）。"""
    raw = app.db.kv_get(TEAM_POLICY_KV) or ""
    try:
        stored = json.loads(raw) if raw else {}
    except ValueError:
        stored = {}
    return {**DEFAULT_TEAM_POLICY, **(stored if isinstance(stored, dict) else {})}


def _team_id(p: Principal) -> str:
    return p.team_id or store.DEFAULT_TEAM_ID


def _team_payload(app: "App", p: Principal) -> dict:
    db, tid = app.db, _team_id(p)
    row = db.one("SELECT * FROM teams WHERE team_id=?", (tid,)) or {}
    members = store.list_members(db, team_id=tid)
    me = store.get_member(db, p.member_id or store.OWNER_MEMBER_ID)
    projects = db.one("SELECT COUNT(*) AS n FROM projects WHERE status='active'")
    return {
        "team": {"team_id": tid, "name": row.get("name") or "我的团队", "kind": row.get("kind") or "local",
                 "members": len(members), "active_members": sum(1 for m in members if m.status == "active"),
                 "projects": int((projects or {}).get("n") or 0)},
        "me": member_row(me) if me is not None else {"member_id": store.OWNER_MEMBER_ID, "team_id": tid,
                                                    "display_name": p.display_name or "我", "role": "write",
                                                    "status": "active"},
        "policy": team_policy(app),
    }


# ---------------------------------------------------------------- 路由


def routes(app: "App") -> "list[Route]":
    # 方法表照常登记（tests/test_modules.py 要按 owns.rpc 逐条核验），开关在 translated() 里判：
    # 模块关着时每个处理函数入口直接回 module_disabled，框架的 owns.rpc 拦截是第一道。

    async def team_info(p: dict, conn) -> dict:
        """{team:{team_id,name,kind,members,active_members,projects}, me:{…}, policy:{require_passphrase,invite_ttl_s,default_role}}"""
        guard(app, conn, "team.info")
        ensure_team(app)
        return _team_payload(app, principal_of(app, conn))

    async def team_init(p: dict, conn) -> dict:
        """建团队（幂等：默认团队与 mem_owner 已在就不动）→ 同 team.info 的形状。
        teams 行的写属主是 team.store（_migrate_owner 建默认行）：改名还没有属主写入口，这里不改任何行。"""
        guard(app, conn, "team.init")
        ensure_team(app)
        store.audit(app.db, "team.init", member_id=principal_of(app, conn).member_id)
        return _team_payload(app, principal_of(app, conn))

    async def team_policy_set(p: dict, conn) -> dict:
        """{require_passphrase?, invite_ttl_s?, default_role?} → {policy:{…}}；只写给了的键。"""
        guard(app, conn, "team.policy.set")
        ensure_team(app)
        cur = team_policy(app)
        if (v := p.get("require_passphrase")) is not None:
            if not isinstance(v, bool):
                raise ValueError("require_passphrase 要是 true 或 false")
            cur["require_passphrase"] = v
        if (v := p.get("invite_ttl_s")) is not None:
            if not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= INVITE_TTL_MAX:
                raise ValueError(f"邀请有效期要写秒数（1～{INVITE_TTL_MAX}）")
            cur["invite_ttl_s"] = v
        if (v := p.get("default_role")) is not None:
            if v not in store.ROLES:
                raise ValueError(f"默认角色只能是 {'/'.join(store.ROLES)}")
            cur["default_role"] = v
        app.db.kv_set(TEAM_POLICY_KV, json.dumps(cur, ensure_ascii=False, sort_keys=True))
        store.audit(app.db, "team.policy_set", member_id=principal_of(app, conn).member_id, meta=cur)
        return {"policy": cur}

    async def member_list(p: dict, conn) -> dict:
        """{status?, limit?, offset?, cursor?} → {members:{items,total,next_cursor,offset,limit}}，owner 在前。"""
        guard(app, conn, "member.list")
        ensure_team(app)
        rows = store.list_members(app.db, team_id=_team_id(principal_of(app, conn)),
                                  status=p.get("status") or None)
        lim = limit_param(p, default_limit=max(1, len(rows)), max_limit=max(1, len(rows)))
        page = [member_row(m) for m in rows[:lim]]
        return {"members": page_of(page, limit=lim, total=len(rows))}

    async def member_invite(p: dict, conn) -> dict:
        """{role?, ttl_s?, display_name?} → {invite_url, token, expires_at(ms), role, member_id}。库里只存 token 的哈希。"""
        guard(app, conn, "member.invite")
        ensure_team(app)
        who = principal_of(app, conn)
        policy = team_policy(app)
        role = p.get("role") or policy["default_role"]
        ttl = p.get("ttl_s")
        ttl = policy["invite_ttl_s"] if ttl is None else ttl
        try:
            made = invite_mod.create_invite(app.db, team_id=_team_id(who), role=str(role), ttl_s=int(ttl),
                                           created_by=who.member_id, display_name=str(p.get("display_name") or ""))
        except GroupError as e:
            raise fail(e) from None
        return {"invite_url": made["url"], "token": made["token"], "expires_at": ms(made["expires_at"]),
                "role": str(role), "member_id": made["member_id"]}

    async def member_update(p: dict, conn) -> dict:
        """{member_id, display_name?, role?} → {member:{…}}。只写给了的字段。"""
        guard(app, conn, "member.update")
        ensure_team(app)
        need(p, "member_id")
        try:
            m = store.upsert_member(app.db, member_id=str(p["member_id"]),
                                    display_name=p.get("display_name"), role=p.get("role"))
        except ValueError as e:
            raise ValueError(str(e)) from None
        store.audit(app.db, "member.update", member_id=principal_of(app, conn).member_id, target=str(p["member_id"]))
        member_changed(app, str(p["member_id"]))
        return {"member": member_row(m)}

    async def member_suspend(p: dict, conn) -> dict:
        """{member_id, suspended?} → {member:{…}}；suspended 缺省 true。不能停自己。"""
        guard(app, conn, "member.suspend")
        ensure_team(app)
        need(p, "member_id")
        me = principal_of(app, conn)
        if str(p["member_id"]) == (me.member_id or ""):
            raise ValueError("不能停用自己的成员身份")
        suspended = p.get("suspended", True)
        if not isinstance(suspended, bool):
            raise ValueError("suspended 要是 true 或 false")
        try:
            m = store.set_status(app.db, str(p["member_id"]), "suspended" if suspended else "active")
        except KeyError:
            raise fail(GroupError("project_not_found", f"没有成员 {p['member_id']}")) from None
        except ValueError as e:
            raise ValueError(str(e)) from None
        store.audit(app.db, "member.suspend" if suspended else "member.resume", member_id=me.member_id,
                    target=str(p["member_id"]))
        member_changed(app, str(p["member_id"]))
        return {"member": member_row(m)}

    async def member_remove(p: dict, conn) -> dict:
        """{member_id} → {member:{…}, removed:true}；记成「已离开」，数据不删（§7.8）。"""
        guard(app, conn, "member.remove")
        ensure_team(app)
        need(p, "member_id")
        me = principal_of(app, conn)
        if str(p["member_id"]) == (me.member_id or ""):
            raise ValueError("不能把自己移出团队")
        try:
            m = store.set_status(app.db, str(p["member_id"]), "left")
        except KeyError:
            raise fail(GroupError("project_not_found", f"没有成员 {p['member_id']}")) from None
        store.audit(app.db, "member.remove", member_id=me.member_id, target=str(p["member_id"]))
        member_changed(app, str(p["member_id"]))  # 离开的人历史上仍署他的名，只是显示成「张三（已离开）」
        return {"member": member_row(m), "removed": True}

    async def member_me(p: dict, conn) -> dict:
        """自己的成员行（单用户核退回 mem_owner）。"""
        guard(app, conn, "member.me")
        ensure_team(app)
        who = principal_of(app, conn)
        m = store.get_member(app.db, who.member_id or store.OWNER_MEMBER_ID)
        return {"me": member_row(m) if m is not None else {"member_id": store.OWNER_MEMBER_ID,
                                                           "role": "write", "status": "active"}}

    async def member_rename_self(p: dict, conn) -> dict:
        """{display_name} → {me:{…}}：改自己的显示名（不用管理权限）。"""
        guard(app, conn, "member.rename_self")
        ensure_team(app)
        need(p, "display_name")
        name = str(p["display_name"]).strip()
        if not name:
            raise ValueError("名字不能为空")
        who = principal_of(app, conn)
        m = store.upsert_member(app.db, member_id=who.member_id or store.OWNER_MEMBER_ID, display_name=name)
        store.audit(app.db, "member.rename_self", member_id=who.member_id, meta={"display_name": name})
        # 改名即时可见（Review §2.3）：目录缓存当场失效 → 时间线 / 访客首页 / 成员列表下一次读就是新名；
        # project.json 里的旧快照**不重写**（历史不追溯，那是离线兜底用的）
        member_changed(app, who.member_id or store.OWNER_MEMBER_ID)
        return {"me": member_row(m)}

    async def member_join(p: dict, conn) -> dict:
        """{token} → {member:{…}, node_id, role, plane, project_roles, member_id, team_id}：
        **`familiar://invite#<token>` 的兑换入口**（自助加入；WP-02 身份平面的第二条腿）。

        v2 之前这条深链在 Core 上没有任何兑换路由（`member.invite` 能把链接发出去，却没有一处把它换成成员身份），
        于是「成员设备」只能各自 `POST /v1/auth/login`，永远落在 `mem_owner`（平面 A）。

        语义（复用既有 pairing 语义，不另造一套）：
          · 调用方必须是一台**已登录的设备**（先配对、再兑换邀请）：绑的是这条连接的主体，不是报文里自称的 node_id；
          · `team.invite.redeem` 在 `team.store.redeem_invite` 的一个写事务里把 members 行 invited → active、
            记 `invite_used_at`、把 `devices.member_id` 绑到这个成员、写一条 `member.join` 审计；
          · 失败按既有码表：过期 / 被撤销 / 不认识 → `invite_expired`(410)，已兑换过 → `invite_used`(409)，
            设备已属于别的团队 → `wrong_team`(409)，邀请是别的 Core 签的 → `wrong_core`(409)，
            成员被挂起 / 已离开 → `member_suspended` / `member_left`(403)；
          · 兑换成功后这条连接的成员关系**当场重读**（`principal_of_connection` 每次现读 `Auth.refresh_claims`）：
            read 成员的下一个写请求就是 `403 role_insufficient`，端上不用重新登录。
        """
        need(p, "token")
        guard(app, conn, "member.join")
        ensure_team(app)
        node_id = trust.subject_of(conn)
        if not node_id:
            raise ValueError("邀请要由一台已登录的设备兑换：先在端上加入这台 Familiar，再打开邀请链接")
        member = invite_mod.redeem(app.db, str(p["token"]), device_id=node_id, host_id=str(app.keys.host_id))
        member_changed(app, member.member_id)  # 成员目录缓存当场失效（成员列表 / 时间线下一步看到的就是新角色）
        who = principal_of(app, conn)  # 兑换后的真实平面（这条连接立刻按新平面判）
        from ..project.rpc import emit_updated  # 函数内 import：project.rpc 反过来 import 本模块，模块级会成环

        for pid in who.project_roles:
            if pid and pid != "*":
                emit_updated(app, str(pid), "members")  # 发布点在项目域（events 归属跟着发布点）
        return {"member": member_row(member), "member_id": member.member_id, "team_id": member.team_id,
                "node_id": node_id, "role": member.role, "plane": str(who.plane),
                "project_roles": {str(k): str(v) for k, v in who.project_roles.items()}}

    async def audit_list(p: dict, conn) -> dict:
        """{limit?, offset?, cursor?, action?} → {audit:{items,total,next_cursor,offset,limit}}，新的在前。

        只记动作与目标号，没有正文。审计表不数全量（COUNT 也是业务 SQL）：多取一条就能判「后面还有没有」，
        `total` 因此是本页位置 + 条数 + （还有 1 条）——端上只用它判「还能翻」。
        """
        guard(app, conn, "audit.list")
        ensure_team(app)
        lim = limit_param(p, default_limit=100, max_limit=500)
        rows = store.list_audit(app.db, team_id=_team_id(principal_of(app, conn)), limit=lim + 1,
                               action=(str(p["action"]) if p.get("action") else None))
        more = len(rows) > lim  # 多取一条就能判「后面还有没有」，不用 COUNT 全表
        items = [{**r, "at": ms(r.get("at"))} for r in rows[:lim]]
        page = PageDTO.of(items, total=len(items) + (1 if more else 0), limit=lim)
        return {"audit": page.to_dict()}

    return [
        Route("team.info", translated(team_info, app=app, module="team"), owner="U26-group-team", kind="read"),
        Route("team.init", translated(team_init, app=app, module="team"), owner="U26-group-team", kind="write"),
        Route("team.policy.set", translated(team_policy_set, app=app, module="team"), owner="U26-group-team", kind="write"),
        Route("member.list", translated(member_list, app=app, module="team"), owner="U26-group-team", kind="read"),
        Route("member.invite", translated(member_invite, app=app, module="team"), owner="U26-group-team", kind="write"),
        Route("member.update", translated(member_update, app=app, module="team"), owner="U26-group-team", kind="write"),
        Route("member.suspend", translated(member_suspend, app=app, module="team"), owner="U26-group-team", kind="write"),
        Route("member.remove", translated(member_remove, app=app, module="team"), owner="U26-group-team", kind="write"),
        Route("member.me", translated(member_me, app=app, module="team"), owner="U26-group-team", kind="read"),
        Route("member.rename_self", translated(member_rename_self, app=app, module="team"), owner="U26-group-team", kind="write"),
        Route("member.join", translated(member_join, app=app, module="team"), owner="U26-group-team", kind="write"),
        Route("audit.list", translated(audit_list, app=app, module="team"), owner="U26-group-team", kind="read"),
    ]


__all__ = ["DEFAULT_TEAM_POLICY", "TEAM_POLICY_KV", "engine_of", "ensure_team", "fail", "guard",
           "limit_param", "member_changed", "member_row", "page_of", "page_window", "principal_of", "routes",
           "team_policy", "translated"]
