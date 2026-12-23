# 上传与只读链接域的接口（shares.* / sync.*）：Group §3.4 方法表。
# links.py 是只读链接的属主（库里只存 token 的 sha256），bundle.py 是项目包（CAS 对象 + 清单）的属主，
# transport.py 管通道 / 分块 / 断点。本文件只编排：链接收发、打包、续传状态 —— 不重复实现哈希、分块与脱敏。
#
# 访客只读端点（GET /v1/shared/<tok>/…）在 entry/shared_http.py，入口分发在 entry/shared_router.py，
# 不在本模块的 owns.http 里：/v1/shared 这个前缀 0.6.1 的产物分享（entry/files_http.py）也在用，
# 登记成模块的 http 归属会让「关掉 share_sync」把产物分享一起 404（见 modules/REGISTRY.toml 里那段注释）。
#
# 建链前的项目闸（Review §2.4）：`shares.create` 先过 `ProjectPolicyEngine.authorize_share_create()`，
# restricted 项目直接回 `project_restricted`，**在落库之前**返回 —— `share_links` 不新增行
#（不是「先建再撤」：撤销过的行会留下痕迹，也让 shares.list 的计数说不清）。
from __future__ import annotations

import json
from datetime import datetime, timezone
from functools import partial
from typing import TYPE_CHECKING

from ..base.rpc_base import Route, RpcError, need
from ..base.timeconv import ms
from ..group_core.errors import GroupError
from ..project import service
from ..project.policy import PROJECT_RESTRICTED
from ..project.rpc import project_meta, project_row
from ..share_sync import bundle as bundle_mod
from ..share_sync import links
from ..share_sync.export_gate import ExportRedactionGate
from ..jobs import bg  # 长非 DB 任务走登记线程（各自执行资源，不占 db_write 名额）
from ..team.rpc import engine_of, fail, guard, translated

if TYPE_CHECKING:
    from ..app import App

PAUSE_KV = "group.sync_paused"  # {project_id: true}：暂停发布（不是取消，包里已有的对象照常留着）
JOB_LIMIT = 20


def _now() -> float:
    return datetime.now(timezone.utc).timestamp()


def _share_url(link: dict) -> str:
    """回给端上的分享地址：统一带尾斜杠（`share_sync.links.URL_PREFIX` 给的是不带斜杠的规范形式）。

    带斜杠是「目录」写法：`/v1/shared/<tok>/` 直接命中访客端点的项目头，省掉一次 302；
    不带斜杠的地址**同样 200 且回包一致**（shared_router 的三个 pattern 都指向同一个 dispatch），
    老客户端里存着的不带斜杠地址照旧能开。
    """
    return str(link.get("url") or "").rstrip("/") + "/"


def _as_str(value: object, key: str) -> str:
    """线缆类型约束：给了这个键就必须是字符串（缺省 / 显式 null 当空串）。

    只收值（不收 `p`）：键名仍写在处理函数里（`p.get("link_id", "")`），
    `ops/ci/contract_export.py` 靠 AST 静态看得见它们，`proto/methods.json` 的 params 才对得上。
    这里只管「是不是字符串」；`link_id` 与 `tok` 恰好给一个的业务不变量在 `links.revoke_link` 判
    （单一真源），本层不复制——按「键在不在」判会把 `{link_id: "lnk_x", tok: ""}` 这种正常请求误拒掉。
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        raise RpcError("bad_request", f"参数 {key} 要写成字符串", param=key)
    return value


def _ensure_links(app: "App") -> None:
    if getattr(app, "group_links_ready", False):
        return
    links.ensure_schema(app.db)
    app.group_links_ready = True


def _paused(app: "App") -> dict[str, bool]:
    raw = app.db.kv_get(PAUSE_KV) or ""
    try:
        got = json.loads(raw) if raw else {}
    except ValueError:
        got = {}
    return got if isinstance(got, dict) else {}


def _job_payload(row: dict) -> dict:
    """行内 total 和 offset 是字节计数。按比例展示，无需为每字节构造一件对象。"""
    total = max(0, int(row.get("total") or 0))
    offset = min(total, max(0, int(row.get("offset") or 0)))
    state = "synced" if offset == total else "partial" if offset else "pending"
    if row.get("error") and offset < total:
        state = "blocked"
    return {"job_id": row.get("job_id"), "project_id": row.get("project_id"), "state": state,
            "mode": row.get("mode"), "offset": offset, "total": total,
            "percent": round(100 * offset / total, 1) if total else 100.0,
            "error": row.get("error"), "updated_at": ms(row.get("updated_at"))}


def routes(app: "App") -> "list[Route]":
    # 方法表照常登记（tests/test_modules.py 要按 owns.rpc 逐条核验），开关在 translated() 里判：
    # 模块关着时每个处理函数入口直接回 module_disabled，框架的 owns.rpc 拦截是第一道。

    # ---------------------------------------------------------------- 只读链接
    async def shares_create(p: dict, conn) -> dict:
        """{project_id, scope?, ttl_s?, rotate?} → {url, tok, expires_at(ms), scope, hits}；明文 tok 只在这里回一次。
        rotate=true 换地址：同项目现有链接当场失效，再发一条新的。
        url 一律带尾斜杠（`/v1/shared/<tok>/`）：无斜杠与带斜杠两种地址都 200 且回包一致。"""
        need(p, "project_id")
        row = project_row(app, str(p["project_id"]))
        me = guard(app, conn, "shares.create", project_id=str(row["project_id"]))
        # 项目闸：restricted（或可见性没有合法声明，fail-closed）→ project_restricted，且不落库
        gate = engine_of(app).authorize_share_create(row)
        if not gate.allowed:
            raise RpcError(gate.code or PROJECT_RESTRICTED,
                           f"{PROJECT_RESTRICTED}：这个项目的可见性是受限，访客链接不允许生成")
        _ensure_links(app)
        ttl = p.get("ttl_s")
        if ttl is not None and (not isinstance(ttl, (int, float)) or isinstance(ttl, bool) or ttl <= 0):
            raise ValueError("ttl_s 要写正数秒")
        scope = p.get("scope")
        try:
            if p.get("rotate") is True:
                link = links.rotate(app.db, str(row["project_id"]), scope=scope, ttl_s=ttl,
                                    created_by=me.member_id)
            else:
                link = links.create_link(app.db, str(row["project_id"]), scope=scope or "project",
                                         ttl_s=(float(ttl) if ttl is not None else links.LINK_TTL_S),
                                         created_by=me.member_id or "")
        except (GroupError, ValueError) as e:
            if isinstance(e, GroupError):
                raise fail(e) from None
            raise ValueError(str(e)) from None
        app.bus.emit("sync.state", {"project_id": str(row["project_id"]), "change": "link_created",
                                   "link_id": link.get("link_id")})
        return {"url": _share_url(link), "tok": link["tok"], "expires_at": ms(link.get("expires_ts")),
                "scope": link.get("scope"), "link_id": link.get("link_id"),
                "rotated": link.get("rotated", 0)}

    async def shares_revoke(p: dict, conn) -> dict:
        """{project_id, link_id 或 tok} → {revoked, reason, project_id}。
        本层只认线缆类型（两个键写了就得是字符串），「link_id 与 tok 恰好给一个」由
        `links.revoke_link` 校验：空串与缺键等价，端上默认「撤销链接」时把 tok 写成空串也照收。"""
        need(p, "project_id")
        tok = _as_str(p.get("tok", ""), "tok")
        link_id = _as_str(p.get("link_id", ""), "link_id")
        row = project_row(app, str(p["project_id"]))
        guard(app, conn, "shares.revoke", project_id=str(row["project_id"]))
        _ensure_links(app)
        got = links.revoke_link(app.db, str(row["project_id"]), tok=tok, link_id=link_id)
        if got.get("reason") == "wrong_project":
            raise fail(GroupError("project_forbidden", "这条链接属于另一个项目"))
        app.bus.emit("sync.state", {"project_id": str(row["project_id"]), "change": "link_revoked"})
        return {"revoked": bool(got.get("revoked")), "reason": got.get("reason") or "",
                "project_id": got.get("project_id") or ""}

    async def shares_list(p: dict, conn) -> dict:
        """{project_id, live_only?} → {shares:{items:[{link_id,hits,created_at,expires_at,scope}],total}}。"""
        need(p, "project_id")
        row = project_row(app, str(p["project_id"]))
        guard(app, conn, "shares.list", project_id=str(row["project_id"]))
        _ensure_links(app)
        live_only = p.get("live_only", True) is not False
        rows = links.list_links(app.db, str(row["project_id"]), live_only=live_only)
        items = [{"link_id": r.get("link_id"), "scope": r.get("scope"), "hits": r.get("hits"),
                  "created_at": r.get("created_at"), "expires_at": r.get("expires_at"),
                  "revoked_at": r.get("revoked_at"), "created_by": r.get("created_by")} for r in rows]
        return {"shares": {"items": items, "total": len(items)}}

    # ---------------------------------------------------------------- 上传 / 同步
    async def sync_status(p: dict, conn) -> dict:
        """{project_id} → {sync:{state, paused, channel, jobs:[…], bundle:{…}|null}}。"""
        need(p, "project_id")
        row = project_row(app, str(p["project_id"]))
        guard(app, conn, "sync.status", project_id=str(row["project_id"]))
        pid = str(row["project_id"])
        jobs = [{**_job_payload(j)} for j in app.db.all(
            "SELECT * FROM sync_jobs WHERE project_id=? ORDER BY updated_at DESC LIMIT ?", (pid, JOB_LIMIT))]
        latest = app.db.one("SELECT * FROM bundles WHERE project_id=? ORDER BY built_at DESC LIMIT 1", (pid,))
        meta = project_meta(row)
        state = "paused" if _paused(app).get(pid) else (jobs[0]["state"] if jobs else "idle")
        return {"sync": {"state": state, "paused": bool(_paused(app).get(pid)),
                         "channel": (meta.get("sync") or {}).get("channel") or "relay",
                         "jobs": jobs,
                         "bundle": ({"bundle_id": latest.get("bundle_id"), "built_at": ms(latest.get("built_at")),
                                     "bytes": latest.get("bytes"), "objects": len(json.loads(
                                         latest.get("objects_json") or "[]"))} if latest else None)}}

    async def sync_publish(p: dict, conn) -> dict:
        """{project_id, since?, out_dir?, export_mode?} → {bundle, job, receipt}。
        路径与凭据硬拦截不变。可替换的内容默认只在副本脱敏，receipt 按规则统计。"""
        need(p, "project_id")
        row = project_row(app, str(p["project_id"]))
        me = guard(app, conn, "sync.publish", project_id=str(row["project_id"]))
        pid = str(row["project_id"])
        if _paused(app).get(pid):
            raise fail(GroupError("sync_partial", "这个项目现在是暂停状态，先恢复再发布"))
        since = p.get("since")
        since = int(since) if isinstance(since, int) and not isinstance(since, bool) and since >= 0 else 0
        meta = project_meta(row)
        out_dir = p.get("out_dir") or str(service.familiar_dir(str(row["root"])) / "bundles")
        try:
            gate = ExportRedactionGate.for_publish(p.get("export_mode", "redact"))
            build = partial(
                bundle_mod.build_bundle, str(row["root"]), project_id=pid,
                team_id=str(me.team_id or meta.get("team_id") or "tm_local"),
                quota=meta.get("quota") or None, since_offset=since, out_dir=out_dir,
                built_by=str(me.member_id or ""), export_gate=gate)
            manifest = await bg.current().thread(build, kind="data_controls", name="share.build_bundle", settle=True)
        except GroupError as e:
            raise fail(e) from None
        except OSError as e:
            raise fail(GroupError("disk_full", f"打包写盘失败：{e}")) from None
        epoch = _now()
        with app.db.write() as c:
            c.execute("INSERT OR REPLACE INTO bundles(bundle_id, project_id, team_id, built_at, built_by,"
                      " ledger_upto, ledger_rows_sha, signature, objects_json, excluded_json, bytes, state)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                      (manifest["bundle_id"], pid, manifest.get("team_id"), epoch, str(me.member_id or ""),
                       manifest.get("ledger_upto"), manifest.get("ledger_rows_sha"), manifest.get("signature") or "",
                       json.dumps(manifest.get("objects") or [], ensure_ascii=False),
                       json.dumps(manifest.get("excluded") or [], ensure_ascii=False),
                       int(manifest.get("bytes") or 0), "ready"))
            job_id = f"job_{manifest['bundle_id']}"[:64]
            c.execute("INSERT OR REPLACE INTO sync_jobs(job_id, project_id, state, mode, offset, total, error,"
                      " created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                      (job_id, pid, "pending", "diff" if since else "full", 0,
                       int(manifest.get("bytes") or 0), None, epoch, epoch))
        app.bus.emit("sync.state", {"project_id": pid, "change": "published",
                                   "bundle_id": manifest["bundle_id"]})
        job = app.db.one("SELECT * FROM sync_jobs WHERE job_id=?", (job_id,)) or {}
        return {"bundle": {k: manifest.get(k) for k in ("bundle_id", "bytes", "ledger_upto", "mode")} |
                          {"objects": len(manifest.get("objects") or []),
                           "excluded": len(manifest.get("excluded") or [])},
                "job": _job_payload(job), "receipt": manifest["export_summary"]}

    async def sync_retry(p: dict, conn) -> dict:
        """{project_id, job_id?} → {job:{…}}：从断点接着传（不清已收到的块）。"""
        need(p, "project_id")
        row = project_row(app, str(p["project_id"]))
        guard(app, conn, "sync.retry", project_id=str(row["project_id"]))
        pid = str(row["project_id"])
        job_id = str(p.get("job_id") or "")
        job = (app.db.one("SELECT * FROM sync_jobs WHERE job_id=? AND project_id=?", (job_id, pid)) if job_id
               else app.db.one("SELECT * FROM sync_jobs WHERE project_id=? ORDER BY updated_at DESC LIMIT 1", (pid,)))
        if not job:
            raise fail(GroupError("project_not_found", f"这个项目没有待传的任务 {job_id or ''}".strip()))
        with app.db.write() as c:
            c.execute("UPDATE sync_jobs SET state='pending', error=NULL, updated_at=? WHERE job_id=?",
                      (_now(), job["job_id"]))
        app.bus.emit("sync.state", {"project_id": pid, "change": "retry", "job_id": job["job_id"]})
        got = app.db.one("SELECT * FROM sync_jobs WHERE job_id=?", (job["job_id"],)) or job
        return {"job": _job_payload(got)}

    async def sync_pause(p: dict, conn) -> dict:
        """{project_id, paused?} → {paused}；暂停只挡新的发布，已打包的对象保留。"""
        need(p, "project_id")
        row = project_row(app, str(p["project_id"]))
        guard(app, conn, "sync.pause", project_id=str(row["project_id"]))
        pid = str(row["project_id"])
        paused = p.get("paused", True)
        if not isinstance(paused, bool):
            raise ValueError("paused 要是 true 或 false")
        state = _paused(app)
        if paused:
            state[pid] = True
        else:
            state.pop(pid, None)
        app.db.kv_set(PAUSE_KV, json.dumps(state, ensure_ascii=False, sort_keys=True))
        app.bus.emit("sync.state", {"project_id": pid, "change": "paused" if paused else "resumed"})
        return {"project_id": pid, "paused": paused}

    return [
        Route("shares.create", translated(shares_create, app=app, module="share_sync"), owner="U26-group-sync", kind="write"),
        Route("shares.revoke", translated(shares_revoke, app=app, module="share_sync"), owner="U26-group-sync", kind="write"),
        Route("shares.list", translated(shares_list, app=app, module="share_sync"), owner="U26-group-sync", kind="read"),
        Route("sync.status", translated(sync_status, app=app, module="share_sync"), owner="U26-group-sync", kind="read"),
        Route("sync.publish", translated(sync_publish, app=app, module="share_sync"), owner="U26-group-sync", kind="write"),
        Route("sync.retry", translated(sync_retry, app=app, module="share_sync"), owner="U26-group-sync", kind="write"),
        Route("sync.pause", translated(sync_pause, app=app, module="share_sync"), owner="U26-group-sync", kind="write"),
    ]


__all__ = ["JOB_LIMIT", "PAUSE_KV", "routes"]
