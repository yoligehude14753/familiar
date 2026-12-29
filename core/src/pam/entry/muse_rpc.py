# 第二轮新增的网关方法（逆向 H5–H7）：skills / connectors / people / alignment 只读查看，后台管线手动触发。rpc.py 只加注册点。
# 用法：Rpc.__init__ 里 DOMAINS 调 routes(app, bg) 登记
from __future__ import annotations

import asyncio
import re

from ..mem import memory_ops, people_graph
from ..base import yamlish
from ..mem.forget import FOLLOWUP_NOTE
from ..base.locale import effective
from ..mem.relationships import parse_page
from ..store.workspace import GROUPS_INDEX, PEOPLE_INDEX


from ..base.rpc_base import Field, Route, Schema

# 服务卡片（D9）：connectors.configure 的入参契约。values 的键是卡片上声明过的变量名（见 connectors.list 回包里的 fields），
# test=true（默认）先探活、通了才落盘。回包 {connector, check}，check 与 connectors.get(check=true) 同形。
CONFIGURE = Schema(fields={"id": Field("str", required=True), "values": Field("dict"), "test": Field("bool")})


def routes(app, bg) -> "list[Route]":

    def _text(zh: str, en: str) -> str:
        return en if effective(app) == "en" else zh

    def _managed_search() -> str:
        return _text("请在 Agent Computer 上修改联网搜索脚本。", "Edit the web search script on your Agent Computer.")

    def ui_text(s: dict) -> dict:
        """技能页给用户看的标题和一句话（memory-ui）：skill.yaml 的 ui_title_<lang> / ui_summary_<lang>；没写就标题回退 title、一句话留空。
        description 是给 agent 的触发说明，界面不显示。"""
        lang, m = effective(app), s["meta"]
        title = str(m.get(f"ui_title_{lang}") or "").strip()
        if not title:  # 没写 ui_title_<lang>：title 是内部名（snake_case / 目录名）或另一种语言时不显示，换成固定文案（memory-ui 审查 #11）
            t = str(s["title"]).strip()
            cjk = bool(re.search(r"[\u3400-\u9fff]", t))
            internal = not t or t == s.get("dir") or re.fullmatch(r"[a-z0-9_\-]+", t) is not None
            title = t if not internal and cjk == (lang == "zh") else ("学到的做法" if lang == "zh" else "A way of working I learned")
        return {"ui_title": title, "ui_summary": str(m.get(f"ui_summary_{lang}") or "")}

    async def skills_list(p, conn):
        # 技能页（T-411）：只列模型能看到的（连同停用的），带开关、来源；灵感库条目要查是否已下架，放线程池
        rows = await asyncio.to_thread(app.skills.page)
        keys = ("name", "title", "description", "category", "include_in_prompt", "learned", "builtin", "status", "path", "enabled", "deletable", "source")
        extra = ("catalog_id", "added_by", "delisted", "module_off")
        return {"skills": [{**{k: s[k] for k in keys}, **{k: s[k] for k in extra if k in s},
                            **ui_text(s), "amends": s["amends"].get("skill") if isinstance(s["amends"], dict) else None}
                           for s in rows]}

    def skill_name(p) -> str:
        name = p.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError(_text("请选择一个技能。", "Select a skill."))
        return name

    async def skills_set_enabled(p, conn):
        from ..base.rpc_base import RpcError

        if type(p.get("enabled")) is not bool:
            raise ValueError(_text("请选择开启或关闭。", "Choose whether to turn the skill on or off."))
        try:
            return await asyncio.to_thread(app.skills.set_enabled, skill_name(p), p["enabled"])
        except ValueError as e:
            if str(e).startswith("module_off"):
                raise RpcError("module_off", str(e).split(": ", 1)[-1]) from None
            raise

    async def skills_delete(p, conn):
        from ..base.rpc_base import RpcError

        try:
            return await asyncio.to_thread(app.skills.delete, skill_name(p))
        except PermissionError as e:
            raise RpcError("forbidden", str(e)) from None

    async def skills_changes(p, conn):
        """技能页顶上「最近变化」（DEC-113）：7 天内每晚审计新增、改写、淘汰的，和自带技能升级时另存、下线的；kept 是还没找回的另存副本（T-420）。"""
        cur = {s["dir"]: s for s in app.skills.list(include_retired=True)}
        out = []
        for c in app.skills.changes():
            s = cur.get(c["name"])
            out.append({**c, "ui_title": ui_text(s)["ui_title"] if s else c.get("title") or c["name"]})
        return {"changes": out, "kept": app.skills.local_copies()}

    async def skills_restore_local(p, conn):
        local = p.get("local")
        if not isinstance(local, str) or not local:
            raise ValueError(_text("请选择要恢复的副本。", "Select a copy to restore."))
        return await asyncio.to_thread(app.skills.restore_local, local)

    # 设置 > 服务（settings-connectors）：界面只拿 id/name/summary/icon/status，不给路径、命令行
    async def connectors_list(p, conn):
        # 合并本地 CLI 连接器 + MCP servers
        cli_connectors = [app.connectors.public(c) for c in app.connectors.visible()]
        mcp_servers = app.connectors.mcp_servers()
        return {"connectors": cli_connectors + mcp_servers}

    def _need_on(cid):
        """自带连接器归的功能模块关着（邮箱、日历）：连、断、查详情都回 module_disabled，和列表里不出现一致。"""
        c = app.connectors._need(cid)
        if off := app.connectors.module_off(c):
            from ..base.rpc_base import RpcError
            raise RpcError("module_disabled", _text(f"「{off}」功能已关闭", "This feature is turned off."))
        return c

    async def connectors_get(p, conn):
        cid = str(p.get("id") or "")
        mcp = app.connectors.get_mcp(cid)
        if mcp:
            return {"connector": mcp}
        if card := app.connectors.search_entry(cid):  # 搜索卡：打开详情时顺手探一次（只读，不改任何东西）
            out = app.connectors.search_card(card)
            if p.get("check") and out["status"] == "connected" and not out.get("managed_by"):
                out["check"] = await app.connectors.probe_search(card)
            return {"connector": out}
        c = _need_on(cid)
        out = app.connectors.public(c)
        if p.get("check") and c["state"] == "connected":
            # 打开详情自动查只看状态；用户点「检查连接」（pin=true）才按现在的程序记哈希（自建连接器的代调认这个）
            out["check"] = await app.connectors.check(c, pin=bool(p.get("pin")))
        return {"connector": out}

    async def connectors_connect(p, conn):
        cid = str(p.get("id") or "")
        if mcp := app.connectors.get_mcp(cid):
            if not mcp["capabilities"]["connect"]:
                from ..base.rpc_base import RpcError
                raise RpcError("not_supported", _text("此服务不支持手动连接。", "This service can't be connected manually."))
            return {"connector": await app.connectors.mcp_connect(cid)}  # 推荐清单里的 / 从清单连上后掉线的；用户自己配的不走这里
        if card := app.connectors.search_entry(cid):
            from ..base.rpc_base import RpcError
            if app.connectors.search_card(card)["capabilities"]["configure"] is False:
                raise RpcError("not_supported", _managed_search())
            return {"connector": (await app.connectors.configure_search(card, {}, test=True))["connector"]}
        _need_on(cid)
        return {"connector": app.connectors.public(app.connectors.connect(cid))}

    async def connectors_disconnect(p, conn):
        cid = str(p.get("id") or "")
        if mcp := app.connectors.get_mcp(cid):
            if mcp.get("login"):  # 内置连接器（飞书）：断开 = 删掉本地令牌，不碰 MCP 配置
                from ..tools.connectors.lark_auth import LarkStore, login_reset
                LarkStore(app.cfg.data_dir).forget()
                login_reset()
                return {"connector": app.connectors.get_mcp(cid) or app.connectors._mcp_gone(cid)}
            if not mcp["capabilities"]["disconnect"]:
                from ..base.rpc_base import RpcError
                raise RpcError("not_supported", _text("此服务不支持手动断开。", "This service can't be disconnected manually."))
            return {"connector": await app.connectors.mcp_disconnect(cid)}
        if card := app.connectors.search_entry(cid):  # 搜索卡：断开 = 把写进 familiar.env 的那几行删掉，回到默认
            from ..base.rpc_base import RpcError
            current = app.connectors.search_card(card)
            if not current["capabilities"]["disconnect"]:
                message = _managed_search() if current.get("managed_by") else _text("此服务尚未连接。", "This service isn't connected.")
                raise RpcError("not_supported", message)
            return {"connector": app.connectors.forget_search(card)}
        _need_on(cid)
        return {"connector": app.connectors.public(app.connectors.disconnect(cid))}

    async def connectors_configure(p, conn):
        """服务卡片「测试并保存」：卡片上填的几项交给 Core，探活通过才落盘（搜索卡写 familiar.env、API Key 型 MCP 写密钥文件），
        随后清掉这个后端的冷却态，一次填卡就把聊天里的联网搜索、今日动态、配图、Research、Goals 一起喂饱。
        回 {connector, check}：check 与 connectors.get(check=true) 同形（connected / not_configured / reauth_required / unreachable）。"""
        from ..base.rpc_base import RpcError

        cid = str(p.get("id") or "").strip()
        if not cid:
            raise RpcError("bad_request", _text("请选择一个服务。", "Select a service."))
        if card := app.connectors.search_entry(cid):
            if app.connectors.search_card(card)["capabilities"]["configure"] is False:
                raise RpcError("not_supported", _managed_search())
        try:
            return await app.connectors.configure(cid, p.get("values") or {}, test=bool(p.get("test", True)))
        except KeyError:
            raise RpcError("not_found", _text("没有这个服务", "Service not found.")) from None
        except ValueError as error:
            raise RpcError("bad_request", str(error)) from None

    # 远程 MCP 服务的登录（浏览器一键授权）：connect 只负责起服务，401 之后由端上引导点「登录」。
    def _mcp_server(cid: str) -> tuple[str, dict]:
        """cid = mcp:<server>：回 (server_id, 配置)；不是远程服务、没配 url、或不是 OAuth 的都不许登录。"""
        from ..base.rpc_base import RpcError

        sid = cid.removeprefix("mcp:")
        from ..tools.mcp.mcp_client import load_mcp_config

        config = load_mcp_config(app.cfg.data_dir / "mcp_servers.toml").get(sid)
        if not isinstance(config, dict):
            raise RpcError("not_found", _text("没有这个服务", "Service not found."))
        if str(config.get("transport") or "") not in ("http", "sse") or not config.get("url"):
            raise RpcError("not_supported", _text("这个服务不需要登录", "This service doesn't require sign-in."))
        return sid, config

    async def connectors_login_begin(p, conn):
        """内置连接器（飞书）的「连接」：照 lark-cli 的建应用协议开始一次登录，返回要在浏览器里打开的飞书确认页。
        前端每 2 秒调 connectors.login_poll 推进一步（建应用 → 授权权限 → 令牌存进 Core）。"""
        from ..base.rpc_base import RpcError
        from ..tools.connectors import lark_auth

        if str(p.get("id") or "") not in ("mcp:feishu", "feishu"):
            raise RpcError("not_supported", _text("这个服务没有一键连接", "This service doesn't support one-click setup."))
        try:
            started = await lark_auth.login_begin()
        except lark_auth.LarkAuthError as error:
            raise RpcError("bad_request", str(error)) from None
        return {"state": str(started["state"]), "step": str(started["step"]),
                "open_url": str(started["open_url"]), "user_code": str(started.get("user_code") or "")}

    async def connectors_login_poll(p, conn):
        """推进内置连接器的登录：pending 继续等；authorize 时返回第二个确认页地址（要再打开一次）；done 时令牌已落盘并回连接器。"""
        from ..base.rpc_base import RpcError
        from ..tools.connectors import lark_auth

        try:
            result = await lark_auth.login_step(app.cfg.data_dir)
        except lark_auth.LarkAuthError as error:
            lark_auth.login_reset()
            raise RpcError("bad_request", str(error)) from None
        done = result.get("state") == "done"
        return {"state": str(result.get("state") or "idle"), "open_url": str(result.get("open_url") or ""),
                "connector": (app.connectors.get_mcp("mcp:feishu") or app.connectors._mcp_gone("mcp:feishu")) if done else None}

    async def connectors_login_save(p, conn):
        """端上在本机走完浏览器授权（本机回环监听 /callback、换到令牌）后，把 {tokens, client, metadata, resource_metadata?} 交给 Core 保管；
        Core 存下、换掉旧的 provider、把服务重新起一遍注册工具。之后的续期由 Core 自己做（mcp_oauth.py）。
        起不来也照样回 connector，原因在它的 issues 里。"""
        from .. import mcp_tools
        from ..base.rpc_base import RpcError
        from ..tools.mcp.mcp_oauth import LoginPayloadError, forget_provider

        sid, _ = _mcp_server(str(p.get("id") or ""))
        try:
            app.mcp_oauth.save(sid, p.get("login"))
        except LoginPayloadError as error:
            raise RpcError("bad_request", str(error)) from None
        forget_provider(app, sid)
        await mcp_tools.stop_mcp_server(app, sid)
        try:
            await mcp_tools.start_mcp_server(app, sid)
        except KeyError:  # 配置里这一段被人删了：令牌留着，界面刷新列表会看到
            pass
        return {"connector": app.connectors.get_mcp(f"mcp:{sid}") or app.connectors._mcp_gone(f"mcp:{sid}")}

    async def connectors_logout(p, conn):
        """退出登录：删掉存的令牌、停掉服务，回到「未登录」的样子（清单连上的仍可再点登录）。"""
        sid, _ = _mcp_server(str(p.get("id") or ""))
        from .. import mcp_tools
        from ..tools.mcp.mcp_oauth import forget_provider

        await mcp_tools.stop_mcp_server(app, sid)
        forget_provider(app, sid)
        app.mcp_oauth.forget(sid)
        return {"connector": app.connectors.get_mcp(f"mcp:{sid}") or app.connectors._mcp_gone(f"mcp:{sid}")}

    async def people_index(p, conn):
        # 整份名单（老客户端用；新的界面走 people.page，一页页取）。roster() 缺 display_name 时回退成 slug（管线要用），给界面的名字另算（people_graph._name）
        return {"people": app.ws.read(PEOPLE_INDEX), "groups": app.ws.read(GROUPS_INDEX),
                "roster": [{**r, "display_name": people_graph._name(app.relationships, r)} for r in app.relationships.roster(facts=True)]}

    async def people_page(p, conn):
        """名单一页页给（people_graph.page）：part = home / circles / loose / members / find，另带 slug、q、offset、limit。"""
        return people_graph.page(app.relationships, str(p.get("part") or "home"), slug=str(p.get("slug") or ""), q=str(p.get("q") or ""),
                                 offset=int(p.get("offset") or 0), limit=int(p["limit"]) if p.get("limit") else None)

    async def people_same(p, conn):
        """他答了记忆页上那句「是不是同一个人」：same=true 合并（不调模型），false 记下不是、之后不再问。"""
        return people_graph.answer(app.relationships, str(p.get("pair_id") or ""), bool(p.get("same")))

    async def people_merge(p, conn):
        """他自己把两页合成一页：src 并进 dst。"""
        return people_graph.merge_pages(app.relationships, str(p.get("src") or ""), str(p.get("dst") or ""))

    async def people_split(p, conn):
        """把并进来的一页拆回去（pair_id 来自 people.get 的 merged）。"""
        return people_graph.split_pages(app.relationships, str(p.get("pair_id") or ""))

    async def people_get(p, conn):
        return {"page": app.relationships.get(str(p.get("kind") or ""), str(p.get("slug") or ""))}

    async def people_forget(p, conn):  # 界面已确认过，这里直接执行（R-REL-19）
        """人：先删页并进遗忘清单，再按名字、昵称、名（两字以上）走 forget.execute，连带清 MEMORY.md、USER.md、日记、claims、摘要、
        待办、承诺、画像、相处线索和别的页 summary 里的提及，并围住相关消息。名单上别人也叫这个名字的不拿去扫（会删到那个人），
        这时 verified_clean 为 false、partial 为 true。目标、提醒、点子里的不改，followups 报给界面。
        圈子：只删圈子页并进遗忘清单（圈子名多是“家人”“同事”这类常用词，不拿它去扫记忆）。"""
        return await memory_ops.run(app, _people_forget, p)

    def _people_forget(p):
        kind, slug = str(p.get("kind") or ""), str(p.get("slug") or "")
        page = app.relationships.get(kind, slug)
        if page is None:
            raise KeyError(_text("没有这一页", "Page not found."))
        m = page["meta"]
        names = {str(m.get(k) or "").strip().lower() for k in ("display_name", "nickname", "first_name")} - {""}
        others = {str(r.get(k) or "").strip().lower() for r in app.relationships.roster() if not (r["kind"] == kind and r["slug"] == slug)
                  for k in ("display_name", "nickname", "first_name")}
        out = app.relationships.forget(slugs=[slug], kind=kind)
        if kind == "person":
            terms = sorted(n for n in names if len(n) >= 2 and n not in others)  # 一个字的称呼（“妈”）和别人也在用的名字不扫
            # 同聊天里的「忘掉 X」先过「说法太宽」（DEC-151）：名字是常用词（“小雨”“阿杰”撞上日常用语、规则文件里的词）时这个名字不拿去扫，
            # 不改规则文件、不围住一大片无关消息；页已经删了、进了遗忘清单，只是记忆里的提及没法按这个名字清，照实报 partial
            broad = [t for t in terms if app.forget.too_broad(app.forget._matches([t]))]
            terms = [t for t in terms if t not in broad]
            res = app.forget.execute(terms) if terms else {"cleared": [], "verified_clean": True, "remaining": []}
            partial = bool(broad) or any(len(n) >= 2 and n in others for n in names)
            follow = any(r == FOLLOWUP_NOTE.get(effective(app)) for r in res.get("remaining") or [])
            out = {**out, "cleared": res["cleared"], "verified_clean": res["verified_clean"] and not partial, "partial": partial, "followups": follow,
                   "too_broad": bool(broad)}
        return out

    return [
        Route("skills.list", skills_list, owner="U15-tool-registry", kind="read"),
        Route("skills.changes", skills_changes, owner="U15-tool-registry", kind="read"),
        Route("skills.restore_local", skills_restore_local, owner="U15-tool-registry", kind="write"),
        Route("skills.set_enabled", skills_set_enabled, owner="U15-tool-registry", kind="write"),
        Route("skills.delete", skills_delete, owner="U15-tool-registry", kind="write"),
            Route("connectors.list", connectors_list, owner="U22-collab", kind="read"),
            Route("connectors.get", connectors_get, owner="U22-collab", kind="read"),
            Route("connectors.connect", connectors_connect, owner="U15-tool-registry", kind="write"),
            Route("connectors.disconnect", connectors_disconnect, owner="U22-collab", kind="write"),
            Route("connectors.login_begin", connectors_login_begin, owner="U15-tool-registry", kind="write"),
            Route("connectors.login_poll", connectors_login_poll, owner="U15-tool-registry", kind="write"),
            Route("connectors.login_save", connectors_login_save, owner="U15-tool-registry", kind="write"),
            Route("connectors.logout", connectors_logout, owner="U15-tool-registry", kind="write"),
            Route("connectors.configure", connectors_configure, owner="U15-tool-registry", kind="write", params_schema=CONFIGURE),
            Route("people.index", people_index, owner="U15-tool-registry", kind="read"),
            Route("people.get", people_get, owner="U15-tool-registry", kind="read"),
            Route("people.forget", people_forget, owner="U15-tool-registry", kind="write"),
            Route("people.page", people_page, owner="U15-tool-registry", kind="read", shrink="limit"),
            Route("people.same", people_same, owner="U15-tool-registry", kind="write"),
            Route("people.merge", people_merge, owner="U15-tool-registry", kind="write"),
            Route("people.split", people_split, owner="U15-tool-registry", kind="write")]
