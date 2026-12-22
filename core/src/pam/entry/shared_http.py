# 访客只读端点（无账号，纯浏览器可访问）：Group §3.4 / D-04 / D-07 / Review §2.1 §2.4。
#    GET /v1/shared/<tok>/                项目头信息（名字、成员名单、迭代数、最新一版、交付物清单）
#    GET /v1/shared/<tok>/timeline        分页时间线（默认 20 条，每条带记录人 / 会话 / 外部动作摘要）
#    GET /v1/shared/<tok>/i/<it_id>       单条迭代详情（与 ITERATION.md 那一段同源，同级带 checkpoint）
#    GET /v1/shared/<tok>/s/<sid>         归档会话原文（Private 一律 404；正文折叠成 messages）
#    GET /v1/shared/<tok>/f/<path>        交付物只读下载（越界或 Private 一律 404）
# 规矩：链接不存在 / 过期 / 已撤销 / 项目受限 / 目标 Private / 路径越界 → 一律 404（不区分原因：
#      D-04 不暴露「存在但你看不到」）；只登记 GET（写方法由路由层回 405）；每次成功解析记一次命中。
#
# 鉴权：**不在这里拼判定**。请求进来的第一件事是 `ProjectPolicyEngine.authorize_guest()`（project/policy.py），
#      它按「链接存活 → 项目不是 restricted → 目标不是私有/越界」四步给一个 AuthzDecision；
#      可见性本身由 `group_core.visibility.VisibilityResolver` 判（WP-02 之后只有 redacted 一种遮蔽；
#      单会话 Private 已下线，共享项目 100% 全共享）。
#      本文件只把「目标是什么类型 + 私有吗 + 路径」这一组事实交给 policy，不再出现 `== "private"`。
#
# 分发：`/v1/shared/` 前缀上还住着 0.6.1 的产物分享，入口由 `entry/shared_router.py` 统一分发
#      （按 token 查 share_links 一次，命中才进来；未命中交回 files_http 的产物分享处理器）。
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from ..base.timeconv import ms
from ..group_core.dto import (IterationDetailDTO, IterationItemDTO, ProjectDTO, SessionTranscriptDTO,
                              decode_cursor, encode_cursor)
from ..group_core.errors import GroupError
from ..group_core.principal import Action
from ..identity.principal import Principal
from ..identity.principal import authorize, resolve_principal
from ..iteration import archiver, renderer
from ..project import deliverables as deliverables_mod
from ..project.policy import ProjectPolicyEngine
from ..project.rpc import project_meta
from ..share_sync import links
from ..team.directory import directory_of

if TYPE_CHECKING:
    from ..app import App

HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"}
TIMELINE_DEFAULT = 20
TIMELINE_MAX = 100
MAX_FILE_BYTES = 256 << 20  # 访客下载上限：更大的走成员自己的下载口，不在这里给
DELIVERABLE_DIR = deliverables_mod.DELIVERABLE_DIR  # 交付物目录（project/deliverables 是唯一口径）


def _json(payload: dict) -> web.Response:
    return web.json_response(payload, headers=HEADERS,
                             dumps=lambda o: json.dumps(o, ensure_ascii=False, default=str))


def _not_found() -> web.Response:
    return web.Response(status=404, headers=HEADERS)


def _checkpoint(rec: dict) -> dict:
    """账本行上的 checkpoint（唯一真相）；没有就空 dict，不补假值。"""
    cp = rec.get("checkpoint")
    return cp if isinstance(cp, dict) else {}


def _external_actions(rec: dict) -> list[dict]:
    """这一版的外部动作（账本 checkpoint.external_actions），逐条原样给，计次聚合交给端上。"""
    return [a for a in (_checkpoint(rec).get("external_actions") or []) if isinstance(a, dict)]


def guest_target(tail: str) -> tuple[str, str]:
    """/v1/shared/<tok>/<tail> → (目标类型, 目标标识)。

    目标类型就是 `project.policy.GUEST_TARGET_KINDS` 里的那六个（`unknown` = 认不出来的 tail，一律 404）。
    空 tail 是项目头（`project`）。`iteration` / `session` / `file` 的第二项分别是要看的 it_id / sid / 相对路径。
    """
    clean = (tail or "").strip("/")
    if not clean:
        return ("project", "")
    head, _, rest = clean.partition("/")
    if head == "timeline" and not rest:
        return ("timeline", "")
    if head == "i" and rest:
        return ("iteration", rest)
    if head == "s" and rest:
        return ("session", rest)
    if head == "f" and rest:
        return ("file", rest)
    return ("unknown", rest)


class SharedHttp:
    """访客只读端点的处理器。fallback = 产物分享的处理器（入口分发器未命中时才会用到，这里兜底同一条）。"""

    def __init__(self, app: "App", fallback: Any = None):
        self.app = app
        self.fallback = fallback

    async def handle(self, req: web.Request) -> web.StreamResponse:
        tok = req.match_info.get("token") or ""
        tail = req.match_info.get("tail") or ""
        link = self._link(tok)
        if link is None:  # 不是项目级链接 / 已撤销 / 已过期：交产物分享（0.6.1 的链接照旧能开）
            return await self._fallback(req)
        row = self.app.db.one("SELECT * FROM projects WHERE project_id=?", (str(link["project_id"]),))
        if not row:  # 项目已删除 / 不在这台核上：一律 404
            return await self._fallback(req)
        kind, ref = guest_target(tail)
        # 第一道也是唯一一道鉴权：链接存活 → 项目不是 restricted → 目标类型 / 路径合法。
        if not self._guest_ok(link, row, kind, rel_path=(ref if kind == "file" else None)):
            return _not_found()
        # 链接自己也绑定 project_id（share_links.project_id）：scope 里没写就补上，policy 的访客判定按它放行
        scope = dict(link.get("scope") or {})
        scope.setdefault("project_id", str(link["project_id"]))
        # 主体只在一处拼装（identity.principal.resolve_principal）：访客链接的"令牌"就是链接本身，
        # 这里只把它换成 guest_scope 交进去，不自己造 Principal（全仓唯一入口，见 tests/group/test_dual_plane.py）。
        guest = resolve_principal({"guest_scope": scope, "host_id": str(req.remote or "guest")})
        links.hit(self.app.db, tok)  # 命中计数（解析成功才记，404 不刷数）
        if kind == "project":
            return self._project(row, project_meta(row), guest)
        if kind == "timeline":
            return self._timeline(row, guest, req)
        if kind == "iteration":
            return self._iteration(row, guest, ref)
        if kind == "session":
            return self._session(row, guest, ref, link)
        if kind == "file":
            return self._file(row, guest, ref, link)
        return _not_found()

    # ---------------------------------------------------------------- 内部

    async def _fallback(self, req: web.Request) -> web.StreamResponse:
        if self.fallback is not None:  # 产物分享：同一个 URL 前缀，0.6.1 的链接照旧能开
            return await self.fallback(req)
        return _not_found()

    def _link(self, tok: str) -> dict | None:
        if not self.app.modules.enabled("share_sync"):
            return None
        try:
            return links.resolve(self.app.db, tok)
        except (GroupError, OSError, ValueError):  # 链接表还没建 / 读不出来：当没有这条链接
            return None

    def _engine(self) -> ProjectPolicyEngine:
        eng = getattr(self.app, "group_policy", None)
        if not isinstance(eng, ProjectPolicyEngine):
            eng = ProjectPolicyEngine().load_from_db(self.app.db)
            self.app.group_policy = eng
        return eng

    def _guest_ok(self, link: dict, row: dict, kind: str, *, rel_path: str | None = None) -> bool:
        """把「目标类型 + 路径」交给 policy 的唯一访客判定；不通过一律 404。

        WP-02：没有「私有目标」这个维度了（单会话 Private 下线）。"""
        try:
            d = self._engine().authorize_guest(link, row, kind, rel_path=rel_path)
        except (GroupError, ValueError):
            return False
        return bool(d.allowed)

    def _allowed(self, guest: Principal, row: dict, *, it_id: str | None = None) -> bool:  # default-ok: 不传=这个端点不是迭代级（项目/时间线/产物）；迭代端点必须显式传 it_id（322/346 两行）
        """访客 scope 判定（走 project.policy 的 _guest_allows，不在这里另写一套）：不通过一律 404。"""
        p = replace(guest, meta={**(guest.meta or {}), "it_id": str(it_id)}) if it_id else guest
        try:
            d = authorize(Action.PROJECT_READ, p, self._engine(), project_id=str(row["project_id"]))
        except (GroupError, ValueError):
            return False
        return bool(d.allowed)

    def _records(self, row: dict) -> list[dict]:
        return deliverables_mod.records_newest_first(str(row["root"]))

    # ---------------------------------------------------------------- 五个端点

    def _project(self, row: dict, meta: dict, guest: Principal) -> web.Response:
        if not self._allowed(guest, row):
            return _not_found()
        recs = self._records(row)
        latest = recs[0] if recs else None
        # members 给数组（页面按成员名一个个画，不给计数）：显示名走 team.directory 实时水合（真名优先），
        # 查不到这个人（离线 / 跨核项目）才退 project.json 里的快照；键名照旧（只加不减，见
        # tests/group/test_shared_visitor_shape.py）
        members = directory_of(self.app).hydrate_members(
            [m for m in (meta.get("members") or []) if isinstance(m, dict) and m.get("member_id")])
        project = ProjectDTO(project_id=str(row["project_id"]), name=row.get("name"), kind=row.get("kind"),
                             visibility=row.get("visibility"), status=row.get("status"),
                             created_at=ms(row.get("created_at")), updated_at=ms(row.get("updated_at")),
                             members=tuple(members), deliverables=tuple(self._deliverables(row, recs)))
        return _json({"project": project.to_dict(),
                      "iterations": {"total": len(recs),
                                     "latest": ({"it_id": latest.get("it_id"), "version": latest.get("version"),
                                                 "at": latest.get("at"), "summary": latest.get("summary") or ""}
                                                if latest else None)},
                      "read_only": True})

    def _deliverables(self, row: dict, recs: list[dict]) -> list[dict]:
        """交付物清单：账本 `changes[]` 里交付物目录下的路径，每个路径取最新一版（带产出它的 it_id / 版本 / 时间）。

        D-03：这份清单的序列化只有一处（`project.deliverables.items`），成员端 `projects.get` 的项目头
        吃的是同一个函数 —— 成员页与访客页看到的交付物逐键相同，不再出现「访客看得见、成员恒空态」。
        """
        return deliverables_mod.items(row["root"], recs)

    def _timeline(self, row: dict, guest: Principal, req: web.Request) -> web.Response:
        if not self._allowed(guest, row):
            return _not_found()
        try:
            limit = int(req.query.get("limit") or TIMELINE_DEFAULT)
        except ValueError:
            limit = TIMELINE_DEFAULT
        limit = max(1, min(limit, TIMELINE_MAX))
        # `?cursor=` 是 `PageDTO.next_cursor` 的消费口（不透明串，端上原样回传）；没有就照老写法用 `?offset=`
        cursor = req.query.get("cursor") or ""
        try:
            offset = decode_cursor(cursor) if cursor else max(0, int(req.query.get("offset") or 0))
        except ValueError:  # 坏游标当没给：访客页不该因为一个参数 500，回到第一页
            offset = 0
        recs = self._records(row)
        directory = directory_of(self.app)
        # 账本行只有成员编号（by = mem_xxx）：显示名由目录实时水合（真名优先），查不到才退 project.json 快照。
        # 两个并列的键：by_display_name（Review §2.3 定的名字）+ display_name（访客页已经按这个读记录人）
        snapshots = {str(m.get("member_id") or ""): m.get("display_name")
                     for m in (project_meta(row).get("members") or []) if isinstance(m, dict)}
        items = []
        for rec in recs[offset:offset + limit]:
            by = rec.get("by")
            name = directory.display_name(by, snapshot=snapshots.get(str(by or "")))
            items.append(IterationItemDTO(
                it_id=str(rec.get("it_id") or ""), version=rec.get("version"), parent=rec.get("parent"),
                at=rec.get("at"), summary=rec.get("summary"), visibility=rec.get("visibility"),
                flags=tuple(rec.get("flags") or ()),
                # 记录人（账本 by）与它所在的会话：时间线要能看出「谁记的这一版」、点开还能回原会话
                by=by, by_display_name=name, session_id=rec.get("session_id"),
                # 外部动作摘要（账本 checkpoint.external_actions）：端上按 kind 聚合计次才说得清「检索 2 次」
                external_actions=tuple(_external_actions(rec)),
                changes=tuple(c.get("path") for c in (rec.get("changes") or []) if isinstance(c, dict)),
                display_name=name,
            ).to_dict())
        return _json({"iterations": items, "total": len(recs), "offset": offset, "limit": limit,
                      "next_offset": (offset + limit if offset + limit < len(recs) else None),
                      # 分页游标（与 RPC 侧同一口径，`PageDTO` 的三键）：老端上照旧用 next_offset，新端上用这个
                      "next_cursor": (None if offset + limit >= len(recs) else encode_cursor(offset + limit))})

    def _iteration(self, row: dict, guest: Principal, it_id: str) -> web.Response:
        if not self._allowed(guest, row, it_id=it_id):
            return _not_found()
        rec = next((r for r in self._records(row) if str(r.get("it_id")) == str(it_id)), None)
        if rec is None:
            return _not_found()  # 账本里没有这一条（旧 private 行由 schemas 的迁移读取归一成 team，不在这里拦）
        return _json(IterationDetailDTO(
            iteration={**{k: rec.get(k) for k in
                          ("it_id", "project_id", "version", "parent", "at", "summary", "visibility",
                           "flags", "changes", "review")},
                       # 会话号在账本行上（it_0001 → sess_…）：端上据此渲染「查看原会话」
                       "session_id": rec.get("session_id")},
            # 当时的指令 / 上下文文件 / 模型 / 外部动作都在账本 checkpoint 里，同级给出（同一行数据）
            checkpoint={k: _checkpoint(rec).get(k) for k in
                        ("id", "prompt", "inputs", "model", "tools_allowed", "external_actions")},
            lines=renderer.render_block(rec)).to_dict())

    def _session(self, row: dict, guest: Principal, sid: str, link: dict) -> web.Response:
        index = archiver.read_index(str(row["root"]))
        entry = (index.get("sessions") or {}).get(str(sid)) or {}
        if not entry:
            return _not_found()  # 没有归档：一律 404
        if not self._guest_ok(link, row, "session"):
            return _not_found()
        if not self._allowed(guest, row, it_id=str(entry.get("it_id") or "") or None):
            return _not_found()
        path = archiver.archive_path(str(row["root"]), str(sid))
        if not path.is_file():
            return _not_found()
        records = []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                records.append(item)
        return _json(SessionTranscriptDTO(
            session_id=str(sid), it_id=entry.get("it_id"), visibility=entry.get("visibility") or "team",
            summary=entry.get("summary") or "", bytes=entry.get("bytes"), records=tuple(records),
            # 端上要的是折叠后的正文（role/text，工具调用带参数与结果）：与成员端 sessions.read
            # 同一份折叠规则（archiver.fold_messages），老归档的 `t` 写法也认
            messages=tuple(archiver.fold_messages(records))).to_dict())

    def _file(self, row: dict, guest: Principal, rel: str, link: dict) -> web.StreamResponse:
        if not self._allowed(guest, row):
            return _not_found()
        root = Path(str(row["root"])).resolve()
        try:  # 越界（../、绝对路径、软链逃逸）一律 404
            target = (root / rel).resolve()
            target.relative_to(root)
        except (OSError, ValueError):
            return _not_found()
        try:
            size = target.stat().st_size
        except OSError:
            return _not_found()
        if not target.is_file() or size > MAX_FILE_BYTES:
            return _not_found()
        if not self._guest_ok(link, row, "file", rel_path=rel):
            return _not_found()
        headers = {**HEADERS, "Content-Disposition": f'attachment; filename="{target.name}"'}
        return web.FileResponse(target, headers=headers)


def handler(app: "App", fallback: Any = None):
    """`entry/shared_router.build_shared_dispatcher` 要的处理器：接管 /v1/shared/<tok>/… 的访客只读请求。

    注册只在 `shared_router.register_shared_routes` 一处发生（三个 pattern 共用一个 dispatch），
    本函数不再被 files_http 直接挂到 router 上。
    """
    return SharedHttp(app, fallback=fallback).handle


__all__ = ["MAX_FILE_BYTES", "SharedHttp", "guest_target", "handler"]
