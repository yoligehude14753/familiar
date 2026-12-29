# 产物与回收站的接口（artifacts.* / trash.*）：从 rpc.py 搬来（X37 批 ②），行为与返回结构不变。

from __future__ import annotations

import asyncio

from anyio import from_thread

from ..base.rpc_base import Route, RpcError, need
from ..base.timeconv import ms
from ..identity import trust
from ..jobs import bg


def _versions_of(app, p: dict) -> tuple[dict, list[dict]]:
    from ..works.builders import versions

    need(p, "artifact_id")
    row = app.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (str(p["artifact_id"]),))
    if not row:
        raise RpcError("not_found", "产物不存在或已删除")
    return row, versions(app, row)


def _version_pick(app, p: dict) -> tuple[dict, list[dict], dict]:
    """按 commit 取一版（稳定标识，r2 S30-F2）；旧端只带 version（「最近 1000 个提交里的位置」，提交超过 1000 后会整体挪位）时照旧按位置取。
    version 参数在下一个大版本删。"""
    row, vs = _versions_of(app, p)
    commit = p.get("commit")
    if commit is not None:
        hit = next((v for v in vs if isinstance(commit, str) and v.get("commit") == commit), None)
        if hit is None:
            raise RpcError("not_found", "没有这一版")
        return row, vs, hit
    n = p.get("version")
    if not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= len(vs):
        raise RpcError("not_found", "没有这一版")
    return row, vs, vs[n - 1]


def routes(app) -> "list[Route]":
    # ---------- artifacts / approvals / memory ----------
    async def artifacts_list(p: dict, conn) -> dict:
        items = await bg.current().thread(app.artifacts.list_items, kind="data_controls", name="artifacts.list")
        lim = p.get("limit")
        if isinstance(lim, int) and not isinstance(lim, bool) and lim >= 1 and len(items) > lim:  # shrink="limit" 减半重跑时真的收窄
            return {"artifacts": items[:lim], "truncated": True}
        return {"artifacts": items}

    async def artifacts_get(p: dict, conn) -> dict:
        need(p, "artifact_id")
        from ..works.artifacts import file_sha256

        a = app.artifacts.show(p["artifact_id"])
        card = app.artifacts.card(a)  # 文件信息（二进制产物 content 为空，端上按 file 显示文件卡 + 下载）
        tok = app.artifacts._share_tokens().get(a["artifact_id"])
        share_url = app.artifacts.share_url(tok) if tok else None
        shared = bool(tok)
        current_sha = file_sha256(app.ws.path(a["path"])) or a.get("sha256")
        meta = app.artifacts._meta(a)
        report_version = meta.get("report_version")
        if not isinstance(report_version, int) or isinstance(report_version, bool):
            report_version = None
        return {"artifact_id": a["artifact_id"], "title": a["title"], "kind": a["kind"], "created_at": ms(a["created_at"]),
                "preview": card.get("summary", "") if a["binary"] else a["content"][:200], "content": a["content"],
                "binary": a["binary"], "truncated": a["truncated"], "file": card,
                "sha256": current_sha, "version": report_version, "artifact_version": report_version,
                "shared": shared, **({"share_url": share_url} if share_url else {}),  # 没有对外地址时不给裸路径
                "available": bool(share_url), "copyable": bool(share_url), "visitor_url": share_url,
                **({"unavailable": "no_public_base"} if shared and not share_url else {}),
                "session_id": a.get("session_id"), "source": app.artifacts.source(a)}

    async def artifacts_versions(p: dict, conn) -> dict:
        """{artifact_id} → {artifact_id, title, total, versions:[{version, at, kind, reverted_to?, change, current?, file}], no_history?}：新的在前，最多 50 项；
        没有 git 时 versions:[]；视频和大文件不留版本，versions:[] 且 no_history:"too_large"。"""
        from ..works.builders import site_token, version_items

        def read_versions():
            row, vs = _versions_of(app, p)
            items = version_items(app, row, vs)
            big = not vs and not site_token(row["path"]) and app.ws.bulk(row["path"])
            return row, vs, items, big

        row, vs, items, big = await bg.current().thread(read_versions, kind="data_controls", name="artifacts.versions")
        return {"artifact_id": row["artifact_id"], "title": row["title"], "total": len(vs), "versions": items, **({"no_history": "too_large"} if big else {})}

    async def artifacts_version(p: dict, conn) -> dict:
        """{artifact_id, version} → 形状同 artifacts.get（预览页照样渲染），另带 version / of / at / current / kind / change（同 artifacts.versions 那一项）；
        file.url 是这一版的 /versions/{n}/file。"""
        from ..works.artifacts import TEXT_LIMIT, decode_text, is_text
        from ..works.builders import version_change, version_file_info, version_files, version_kind

        def read_version():
            row, vs, v = _version_pick(app, p)
            i = v["version"] - 1
            file = version_file_info(app, row, v)
            binary = bool(file.get("site_url")) or not is_text(v["src"])
            content, truncated = "", False
            if not binary:
                data = next(iter(version_files(app, v).values()), b"")
                truncated = len(data) > TEXT_LIMIT
                content = decode_text(data[:TEXT_LIMIT]) if not truncated else data[:TEXT_LIMIT].decode("utf-8", "ignore")
            return {"artifact_id": row["artifact_id"], "title": row["title"], "kind": row["kind"], "created_at": ms(row["created_at"]),
                    "version": v["version"], "commit": v.get("commit"), "of": len(vs), "at": v["at"] * 1000, **version_kind(v), **({"current": True} if v is vs[-1] else {}),
                    "change": version_change(app, row, vs[i - 1] if i else None, v), "content": content, "binary": binary, "truncated": truncated, "file": file}

        return await bg.current().thread(read_version, kind="data_controls", name="artifacts.version")

    # revert_to 按整个工作区记一版。两次恢复要依次选版、写回、读回，才能各自撤销。
    revert_lock = asyncio.Lock()

    async def artifacts_revert(p: dict, conn) -> dict:
        """{artifact_id, version} → {artifact_id, version（换回后现在是第几版）, reverted_to, previous（换回前的那一版，撤销 = 再 revert 到它）, version_error?（换回了但没记进历史版本的原因）}。
        记成新的一版，之前的版本都还在；发 artifacts.updated{change:"updated"}，已挂出的文件卡换成新内容。已是现在的版本 bad_request。"""
        from ..works.builders import refresh_cards, revert_to, versions
        from ..store.events import ARTIFACTS_UPDATED

        trust.require_workspace_write(app, conn)  # 平面 B 只读成员 → 403 role_insufficient（WP-02 写闸）

        def notify(aid):
            app.bus.emit(ARTIFACTS_UPDATED, {"artifact_id": aid, "change": "updated"})
            refresh_cards(app, aid)

        def revert_version():
            row, vs, v = _version_pick(app, p)
            if v is vs[-1]:
                raise RpcError("bad_request", "这一版就是现在的样子")
            r = revert_to(app, row, v)
            if isinstance(r, str):
                raise RpcError("gone", r)
            aid = row["artifact_id"]
            # 文件已写回，即使请求被取消也先在事件循环发通知，再读取新版本。
            from_thread.run_sync(notify, aid)
            now = versions(app, app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (aid,)))
            return {"artifact_id": aid, "version": now[-1]["version"] if now else len(vs), "reverted_to": v["version"], "previous": vs[-1]["version"],
                    "previous_commit": vs[-1].get("commit"), **({"version_error": r[2]} if r[2] else {})}

        async with revert_lock:
            return await bg.current().thread(revert_version, kind="data_controls", name="artifacts.revert", settle=True)

    async def artifacts_remove(p: dict, conn) -> dict:
        """删除产物（置 deleted=1），发 artifacts.updated{change:"removed"}；产物预览页与产物列表共用。和模型的 artifact.delete 效果一样（artifact-builders）：
        生成工具写的文件一起清掉（网页整站、outputs/ 下的生成文件和它的 spec），别处登记来的文件不动；历史版本在工作区 git 历史里。"""
        from ..works.builders import purge

        trust.require_workspace_write(app, conn)  # 平面 B 只读成员 → 403 role_insufficient
        need(p, "artifact_id")
        a = app.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted IN (0, 2)", (p["artifact_id"],))
        if not a:
            raise RpcError("not_found", "产物不存在或已删除")
        app.artifacts.remove(p["artifact_id"])
        if app.artifacts._can_purge_path(a):
            purge(app, a)
        return {}

    async def artifacts_pin(p: dict, conn) -> dict:
        """置顶 / 取消置顶（artifacts-list D1）：pinned 缺省 true，非布尔 bad_request；发 artifacts.updated{change:"pinned"}。"""
        trust.require_workspace_write(app, conn)
        need(p, "artifact_id")
        pinned = p.get("pinned", True)
        if not isinstance(pinned, bool):
            raise RpcError("bad_request", "pinned 要是 true 或 false")
        try:
            return app.artifacts.pin(p["artifact_id"], pinned)
        except KeyError:
            raise RpcError("not_found", "产物不存在") from None

    async def artifacts_rename(p: dict, conn) -> dict:
        """重命名（DEC-110）：{artifact_id, title} → {artifact_id, title, file}；只改标题，文件名和下载名跟着变，内容不动、不记新版本。
        标题去首尾空白后为空或超过 80 字 bad_request；已删除 / 不存在 not_found。发 artifacts.updated{change:"renamed"}。"""
        trust.require_workspace_write(app, conn)
        need(p, "artifact_id", "title")
        if not isinstance(p["title"], str):
            raise RpcError("bad_request", "title 要是文字")
        try:
            return app.artifacts.rename(str(p["artifact_id"]), p["title"])
        except KeyError:
            raise RpcError("not_found", "产物不存在或已删除") from None
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from None

    async def artifacts_share(p: dict, conn) -> dict:
        """复制链接（artifacts-list D2）：{url, path, shared, share_url?}，url 是应用内路由，不带访问令牌，给自己别的设备用；从公网入口连进来时给公网入口地址。
        link=true（「转发」，DEC-111）：直接生成只读分享链接 share_url 给别人，不另外确认；已经分享过的给同一个。
        年报必须绑定当前可见版本（presentation_id / expected_sha256 任一或同时）；错、缺、过期版本回 stale 且不签发链接，
        普通产物照常放行。这台电脑还没有对外地址（纯本机核：名册里只有回环 / 中继）时 no_public_base：
        不给裸路径、不置 shared，message 告诉用户去 设置 › 连接 打开通道。"""
        trust.require_workspace_write(app, conn)
        need(p, "artifact_id")
        presentation_id = p.get("presentation_id")
        expected_sha256 = p.get("expected_sha256")
        if presentation_id is not None and not isinstance(presentation_id, str):
            raise RpcError("bad_request", "presentation_id 要是字符串", param="presentation_id")
        if expected_sha256 is not None and not isinstance(expected_sha256, str):
            raise RpcError("bad_request", "expected_sha256 要是字符串", param="expected_sha256")
        kwargs = {"link": p.get("link") is True, "public": bool(getattr(conn, "public", False)),
                  "require_version_binding": True}
        if presentation_id is not None:
            kwargs["presentation_id"] = presentation_id
        if expected_sha256 is not None:
            kwargs["expected_sha256"] = expected_sha256
        try:
            out = app.artifacts.share(p["artifact_id"], **kwargs)
        except KeyError:
            raise RpcError("not_found", "产物不存在") from None
        if out.get("error") == "stale":
            return out
        if out.get("error") == "no_public_base":  # 端上按 toast 显示 message，别当成功返回让它去复制空链接
            raise RpcError("no_public_base", out.get("message") or "",
                           **{k: out[k] for k in ("artifact_id", "shared", "available", "copyable",
                                                  "visitor_url", "app_url_available", "unavailable") if k in out})
        return out

    async def artifacts_unshare(p: dict, conn) -> dict:
        """停止分享：{artifact_id} → {artifact_id, shared:false, revoked}；之前发出去的只读链接立刻打不开。回收站里的也能撤。"""
        trust.require_workspace_write(app, conn)
        need(p, "artifact_id")
        try:
            return app.artifacts.unshare(str(p["artifact_id"]))
        except KeyError:
            raise RpcError("not_found", "产物不存在") from None

    async def artifacts_shares(p: dict, conn) -> dict:
        """设置 › 数据控制「分享出去的链接」：{shares:[{artifact_id, title, kind, type, share_url, shared_at(ms)}]}，最近分享的在前。"""
        return {"shares": [{**s, "shared_at": ms(s["shared_at"])} for s in app.artifacts.shares()]}

    async def artifacts_trash(p: dict, conn) -> dict:
        trust.require_workspace_write(app, conn)
        need(p, "artifact_id")
        a = app.artifacts.trash(p["artifact_id"])
        return {**a, "trashed_at": ms(a["trashed_at"]), "purge_after": ms(a["purge_after"])}

    async def trash_list(p: dict, conn) -> dict:
        """回收站里的产物列表（最近移进的在前）；每项含 artifact_id、title、kind、trashed_at（ms）、purge_after（ms）；retention_days = 保留天数（页面说明文字用，不在前端写死）。"""
        from ..works.artifacts import TRASH_DAYS
        items = []
        for a in app.artifacts.trashed():
            items.append({**a, "trashed_at": int(a["trashed_at"] * 1000), "purge_after": int(a["purge_after"] * 1000)})
        return {"items": items, "retention_days": TRASH_DAYS}

    async def trash_restore(p: dict, conn) -> dict:
        """从回收站恢复一个产物（ART-05）；产物文件已消失时返回 gone 错误。"""
        trust.require_workspace_write(app, conn)
        need(p, "artifact_id")
        try:
            a = app.artifacts.restore(p["artifact_id"])
        except KeyError:
            raise RpcError("not_found", "回收站里没有这个产物") from None
        except ValueError as e:
            raise RpcError("gone", str(e)) from None
        return {"artifact_id": a["artifact_id"], "title": a["title"], "restored": True}

    return [
        Route("artifacts.list", artifacts_list, owner="U25-entry-shell", kind="read", shrink="limit"),
        Route("artifacts.get", artifacts_get, owner="U25-entry-shell", kind="read"),
        Route("artifacts.remove", artifacts_remove, owner="U25-entry-shell", kind="write"),
        Route("artifacts.pin", artifacts_pin, owner="U25-entry-shell", kind="write"),
        Route("artifacts.share", artifacts_share, owner="U25-entry-shell", kind="write"),
        Route("artifacts.trash", artifacts_trash, owner="U25-entry-shell", kind="write"),
        Route("artifacts.unshare", artifacts_unshare, owner="U25-entry-shell", kind="write"),
        Route("artifacts.shares", artifacts_shares, owner="U25-entry-shell", kind="read"),
        Route("artifacts.rename", artifacts_rename, owner="U25-entry-shell", kind="write"),
        Route("artifacts.versions", artifacts_versions, owner="U25-entry-shell", kind="read"),
        Route("artifacts.version", artifacts_version, owner="U25-entry-shell", kind="read"),
        Route("artifacts.revert", artifacts_revert, owner="U25-entry-shell", kind="write"),
        Route("trash.list", trash_list, owner="U25-entry-shell", kind="read"),
        Route("trash.restore", trash_restore, owner="U25-entry-shell", kind="write"),
    ]
