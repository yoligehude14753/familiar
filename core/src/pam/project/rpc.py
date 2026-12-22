# 项目域的接口（projects.*）：Group §3.4 方法表。
# 目录即项目：`.familiar/project.json` 是唯一真相（属主 project.service），SQLite 里的 projects / project_members
# 只是可重建的投影（policy.py 的 O(1) 缓存从这里装载）。所以本文件里所有写操作都走
# 「改 project.json（属主的原子写盘）→ 刷投影 → invalidate 缓存」这条固定顺序，不在这里另造写入口。
#
# 名字为什么不是 projects.list：0.6.1 的云电脑页（works.projects）已经占了 projects.list / projects.versions /
# projects.rekey（托管网页与工作区做过的项目，另一套东西）。RouteTable 重名直接报错，把 projects.list 抢过来
# 会让云电脑页在组模块打开时换掉返回结构。所以团队项目的分页列表注册成 projects.page，其余方法名与契约一致。
#
# WP-02（REV-02）：6 角色矩阵与路径级 ACL 一起下线 ——
#   · 成员档位只剩 read | write（`projects.members.add` 的缺省档位是 read）；
#   · `projects.acl.list` / `projects.acl.set` 两个方法**不再登记**（调用走 unknown_method，不是 403：
#     403 等于承认这个方法还在，见 entry/rpc.py 的同一口径）；
#   · 管理动作（增删成员 / 删项目 / 改策略）只认项目 owner（平面 A 的 local_owner），由 policy 的
#     ACTION_TIER 判（Action.PROJECT_ADMIN / TEAM_ADMIN → 需要 owner）。
from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..base.rpc_base import Route, need
from ..base.timeconv import ms
from ..group_core.dto import MemberSummaryDTO
from ..group_core.errors import GroupError
from ..group_core.principal import ProjectRole, tier_of
from ..project import deliverables as deliverables_mod
from ..project import service
from ..team.directory import directory_of
from ..team.rpc import engine_of, fail, guard, page_of, page_window, principal_of, translated

if TYPE_CHECKING:
    from ..app import App

PAGE_MAX = 100


# ---------------------------------------------------------------- 读写 helpers


def project_row(app: "App", project_id: str) -> dict:
    """projects 投影表的一行；没有就抛 project_not_found（契约码，不另造）。"""
    row = app.db.one("SELECT * FROM projects WHERE project_id=?", (str(project_id or ""),))
    if not row:
        raise fail(GroupError("project_not_found", f"没有项目 {project_id}"))
    return row


def project_meta(row: dict) -> dict:
    try:
        meta = json.loads(row.get("meta_json") or "{}")
    except ValueError:
        meta = {}
    return meta if isinstance(meta, dict) else {}


def emit_updated(app: "App", project_id: str, change: str) -> None:
    """`project.updated` 的**唯一发布点**：项目本身改了、以及别的域改了与项目有关的东西（检视设置、成员资格）都走它。

    为什么不各自 `app.bus.emit("project.updated", …)`：事件的归属跟着发布点走（`tests/test_modules.py` 的门禁），
    在检视 / 团队目录里各写一句就会让「project.updated 到底归哪个模块」变成多处声明；
    这里一句之后，那几个模块只管调用，发布点仍然只有这一处。
    `project_id` 可以是 `"*"`：全局检视设置改了，所有**继承全局**的项目都要重拉。
    """
    app.bus.emit("project.updated", {"project_id": str(project_id), "change": str(change)})


def member_rows(app: "App", meta: dict) -> list[dict]:
    """项目成员名单（`project.json::members[]`）+ 显示名水合：真名优先、快照兜底（Review §2.3）。

    快照（`project.json` 里那份）只在目录里查不到这个人时用：成员改名后这里给的立刻是新名，而快照保持旧名。
    """
    return directory_of(app).hydrate_members(meta.get("members") or [])


def project_payload(app: "App", row: dict, p, *, with_deliverables: bool = False) -> dict:
    """给端上的项目对象：字段名照 project.json（name / kind / owner / visibility / members …）。

    ``with_deliverables=True`` 时多带 `deliverables[]`（D-03）：清单**只有一处序列化**
    （``project.deliverables.items``），与访客端 `/v1/shared/<tok>/` 的项目头逐键相同，没有交付物时是空数组
    而不是缺字段。列表页不带它：一页 20 个项目各读一遍账本不值得，页面也用不到。
    """
    meta = project_meta(row)
    pid = str(row["project_id"])
    role = engine_of(app).role_for(p, pid) if p is not None else None
    out = {"project_id": pid, "name": row.get("name"), "kind": row.get("kind"),
           "owner": row.get("owner_member"), "visibility": row.get("visibility"),
           "status": row.get("status"), "root": row.get("root"),
           "frozen": meta.get("frozen") is True, "forked_to": meta.get("forked_to"),
           "created_at": ms(row.get("created_at")), "updated_at": ms(row.get("updated_at")),
           "members": member_rows(app, meta), "defaults": meta.get("defaults") or {},
           "quota": meta.get("quota") or {}, "sync": meta.get("sync") or {},
           "sensitive_rules": meta.get("sensitive_rules") or [],
           "role": str(role) if role is not None else None}
    if with_deliverables:
        out["deliverables"] = deliverables_mod.items(row["root"], deliverables_mod.records_newest_first(row["root"]))
    return out


def write_meta(app: "App", row: dict, meta: dict) -> dict:
    """改 project.json → 刷 projects / project_members 投影 → 失效该项目的鉴权缓存（三段固定顺序）。"""
    root = str(row["root"])
    meta = {**meta, "updated_at": service._now_iso()}
    service._write_json(service.project_json_path(root), meta)  # 属主自己的原子写盘（tmp + fsync + rename）
    service._db_upsert_project(app.db, meta, root)              # 属主自己的投影刷新
    engine_of(app).invalidate(project_id=str(row["project_id"]))
    return meta


def _authorize(app: "App", conn, method: str, project_id: str | None = None, **kw) -> tuple[dict | None, Any]:  # default-ok: 团队级方法（team.info 等）不立项；项目级方法由 RPC_ACTION 表逐个传
    p = guard(app, conn, method, project_id=project_id, **kw)
    return (project_row(app, project_id) if project_id else None), p


def _default_root(app: "App", name: str) -> Path:
    safe = "".join(ch for ch in str(name) if ch not in '/\\:*?"<>|').strip() or "项目"
    return Path(app.ws.root) / "projects" / safe


# ---------------------------------------------------------------- 路由


def routes(app: "App") -> "list[Route]":
    # 方法表照常登记（tests/test_modules.py 要按 owns.rpc 逐条核验），开关在 translated() 里判：
    # 模块关着时每个处理函数入口直接回 module_disabled，框架的 owns.rpc 拦截是第一道。

    async def projects_page(p: dict, conn) -> dict:
        """{limit?, offset?, query?} → {projects:{items,total,next_cursor,offset,limit}}，最近更新的在前。"""
        me = guard(app, conn, "projects.page")  # RPC_ACTION 没这一条：缺省按 project.read 判
        off, lim = page_window(p, default_limit=20, max_limit=PAGE_MAX)
        rows = app.db.all("SELECT * FROM projects WHERE status='active' ORDER BY updated_at DESC, project_id")
        q = str(p.get("query") or "").strip().lower()
        if q:
            rows = [r for r in rows if q in str(r.get("name") or "").lower()]
        items = [project_payload(app, r, me) for r in rows[off:off + lim]]
        return {"projects": page_of(items, offset=off, limit=lim, total=len(rows))}

    async def projects_get(p: dict, conn) -> dict:
        """{project_id} → {project:{…, deliverables:[…]}, iterations:{total,latest}}。

        D-03：项目头里带交付物清单（与访客端 `/v1/shared/<tok>/` 的项目头同一个序列化函数），
        成员页的「交付物」区因此不再恒为空态。
        """
        need(p, "project_id")
        row, me = _authorize(app, conn, "projects.get", str(p["project_id"]))
        assert row is not None
        total = app.db.one("SELECT COUNT(*) AS n FROM iterations WHERE project_id=? AND op IN ('add','patch')",
                           (str(row["project_id"]),))
        latest = app.db.one("SELECT it_id, version, summary, at FROM iterations WHERE project_id=? "
                            "ORDER BY at DESC LIMIT 1", (str(row["project_id"]),))
        return {"project": project_payload(app, row, me, with_deliverables=True),
                "iterations": {"total": int((total or {}).get("n") or 0),
                               "latest": ({**latest, "at": ms(latest.get("at"))} if latest else None)}}

    async def projects_create(p: dict, conn) -> dict:
        """{name, root?, kind?, visibility?} → {project:{…}}；root 缺省落在工作区的 projects/<名字>。"""
        need(p, "name")
        me = guard(app, conn, "projects.create")
        name = str(p["name"]).strip()
        if not name:
            raise ValueError("项目名字不能为空")
        root = p.get("root")
        root_path = Path(str(root)).expanduser() if root else _default_root(app, name)
        kind = p.get("kind") or "mixed"
        vis = p.get("visibility") or "team"
        try:
            pid = service.create_project(app.db, root_path, name=name, kind=kind,
                                         owner_member=me.member_id or "mem_owner", visibility=vis,
                                         created_by=me.member_id, team_id=me.team_id)
        except ValueError as e:  # kind / visibility 写错：参数错（网关统一转 bad_request）
            raise ValueError(str(e)) from None
        row = project_row(app, pid)
        engine_of(app).invalidate(project_id=pid)
        app.bus.emit("project.updated", {"project_id": pid, "change": "created"})
        return {"project": project_payload(app, row, me)}

    async def projects_update(p: dict, conn) -> dict:
        """{project_id, name?} → {project:{…}}；改名不动 project_id、账本与只读链接。"""
        need(p, "project_id")
        row, me = _authorize(app, conn, "projects.update", str(p["project_id"]))
        assert row is not None
        if p.get("name") is not None:
            name = str(p["name"]).strip()
            if not name:
                raise ValueError("项目名字不能为空")
            service.rename(app.db, str(row["root"]), name)
        row = project_row(app, str(row["project_id"]))
        engine_of(app).invalidate(project_id=str(row["project_id"]))
        app.bus.emit("project.updated", {"project_id": str(row["project_id"]), "change": "updated"})
        return {"project": project_payload(app, row, me)}

    async def projects_delete(p: dict, conn) -> dict:
        """{project_id} → {project_id, deleted:true}；软删除（文件与账本一律不删）。"""
        need(p, "project_id")
        row, _me = _authorize(app, conn, "projects.delete", str(p["project_id"]))
        assert row is not None
        service.delete(app.db, str(row["root"]), soft=True)
        engine_of(app).invalidate(project_id=str(row["project_id"]))
        app.bus.emit("project.updated", {"project_id": str(row["project_id"]), "change": "deleted"})
        return {"project_id": str(row["project_id"]), "deleted": True}

    async def projects_members_list(p: dict, conn) -> dict:
        """{project_id} → {members:{items:[{member_id,display_name,role,status,granted_at}],total,next_cursor}}。

        显示名走 `team.directory`（一次查询建表、命中不查库）：真名优先，目录里没有这个人时退
        `project.json::members[].display_name` 快照（离线兜底，Review §2.3）。
        """
        need(p, "project_id")
        row, _me = _authorize(app, conn, "projects.members.list", str(p["project_id"]))
        assert row is not None
        rows = app.db.all("SELECT * FROM project_members WHERE project_id=?", (str(row["project_id"]),))
        meta = project_meta(row)
        snapshots = {str(m.get("member_id") or ""): m.get("display_name")
                     for m in (meta.get("members") or []) if isinstance(m, dict)}
        directory = directory_of(app)
        items = [MemberSummaryDTO(member_id=mid, role=str(r["role"]),
                                  display_name=directory.display_name(mid, snapshot=snapshots.get(mid)),
                                  status=(directory.get(mid).status if directory.get(mid) is not None else ""),
                                  granted_at=ms(r.get("granted_at"))).to_dict()
                 for mid, r in ((str(r["member_id"]), r) for r in rows)]
        # 排序口径（WP-02 改写）：项目属主排第一，其余按 member_id。
        # 以前按 `role == "owner"` 排，6 角色下线后 read/write 两档里没有 "owner" 这个字符串，排序会整队掉成
        # 「按成员号」——属主不再排第一。属主是谁只有 `project.json::owner` 一份真相，就按它排。
        owner_mid = str(meta.get("owner") or "")
        items.sort(key=lambda x: (x["member_id"] != owner_mid, x["member_id"]))
        return {"members": page_of(items, limit=max(1, len(items)), total=len(items))}

    async def projects_members_add(p: dict, conn) -> dict:
        """{project_id, member_id, role?} → {member:{…}}；写进 project.json 的 members 再刷投影。"""
        need(p, "project_id", "member_id")
        row, _me = _authorize(app, conn, "projects.members.add", str(p["project_id"]))
        assert row is not None
        role = tier_of(p.get("role") or ProjectRole.READ)
        if role is None:
            raise ValueError("角色只能是 read / write")
        from ..team import store as team_store

        if team_store.get_member(app.db, str(p["member_id"])) is None:
            raise fail(GroupError("project_not_found", f"没有成员 {p['member_id']}"))
        meta = project_meta(row)
        members = [m for m in (meta.get("members") or []) if str(m.get("member_id")) != str(p["member_id"])]
        members.append({"member_id": str(p["member_id"]), "role": role.value})
        # 加人时把当前显示名一起拍进快照（离线兜底；之后改名不回写这里）
        write_meta(app, row, {**meta, "members": service.snapshot_members(app.db, members)})
        app.bus.emit("project.updated", {"project_id": str(row["project_id"]), "change": "members"})
        return {"member": {"member_id": str(p["member_id"]), "role": role.value}}

    async def projects_members_remove(p: dict, conn) -> dict:
        """{project_id, member_id} → {member_id, removed:true}；属主不能移出项目。"""
        need(p, "project_id", "member_id")
        row, _me = _authorize(app, conn, "projects.members.remove", str(p["project_id"]))
        assert row is not None
        meta = project_meta(row)
        if str(meta.get("owner")) == str(p["member_id"]):
            raise ValueError("不能把项目属主移出项目，先换属主")
        members = [m for m in (meta.get("members") or []) if str(m.get("member_id")) != str(p["member_id"])]
        write_meta(app, row, {**meta, "members": members})
        app.bus.emit("project.updated", {"project_id": str(row["project_id"]), "change": "members"})
        return {"member_id": str(p["member_id"]), "removed": True}

    async def projects_members_role(p: dict, conn) -> dict:
        """{project_id, member_id, role} → {member:{…}}；属主的角色不能改。"""
        need(p, "project_id", "member_id", "role")
        row, _me = _authorize(app, conn, "projects.members.role", str(p["project_id"]))
        assert row is not None
        role = tier_of(p["role"])
        if role is None:
            raise ValueError("角色只能是 read / write")
        meta = project_meta(row)
        if str(meta.get("owner")) == str(p["member_id"]) and role is not ProjectRole.WRITE:
            raise ValueError("项目属主的档位不能降（owner 恒为 write）")
        members = [dict(m) for m in (meta.get("members") or [])]
        for m in members:
            if str(m.get("member_id")) == str(p["member_id"]):
                m["role"] = role.value
                break
        else:
            members.append({"member_id": str(p["member_id"]), "role": role.value})
        write_meta(app, row, {**meta, "members": members})
        app.bus.emit("project.updated", {"project_id": str(row["project_id"]), "change": "members"})
        return {"member": {"member_id": str(p["member_id"]), "role": role.value}}

    async def projects_doctor(p: dict, conn) -> dict:
        """{project_id} → {ok, checks, issues}：项目体检（账本坏行、MD 漂移、索引），永远不抛。"""
        need(p, "project_id")
        row, _me = _authorize(app, conn, "projects.doctor", str(p["project_id"]))
        assert row is not None
        report = service.doctor(str(row["root"]))
        return {"project_id": str(row["project_id"]), "ok": bool(report.get("ok")),
                "checks": report.get("checks") or {}, "issues": report.get("issues") or []}

    return [
        Route("projects.page", translated(projects_page, app=app, module="project"), owner="U26-group-project", kind="read"),
        Route("projects.get", translated(projects_get, app=app, module="project"), owner="U26-group-project", kind="read"),
        Route("projects.create", translated(projects_create, app=app, module="project"), owner="U26-group-project", kind="write"),
        Route("projects.update", translated(projects_update, app=app, module="project"), owner="U26-group-project", kind="write"),
        Route("projects.delete", translated(projects_delete, app=app, module="project"), owner="U26-group-project", kind="write"),
        Route("projects.members.list", translated(projects_members_list, app=app, module="project"), owner="U26-group-project", kind="read"),
        Route("projects.members.add", translated(projects_members_add, app=app, module="project"), owner="U26-group-project", kind="write"),
        Route("projects.members.remove", translated(projects_members_remove, app=app, module="project"), owner="U26-group-project", kind="write"),
        Route("projects.members.role", translated(projects_members_role, app=app, module="project"), owner="U26-group-project", kind="write"),
        Route("projects.doctor", translated(projects_doctor, app=app, module="project"), owner="U26-group-project", kind="read"),
    ]


def _now() -> float:
    import time

    return time.time()


__all__ = ["PAGE_MAX", "project_meta", "project_payload", "project_row", "routes", "write_meta"]
