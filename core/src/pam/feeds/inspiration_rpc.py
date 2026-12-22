from __future__ import annotations

import asyncio

from ..jobs import bg as jobs_bg
from ..base.rpc_base import Route, RpcError, need


def routes(app, bg) -> "list[Route]":
    service = app.inspiration

    def catalog_id(p):
        need(p, "catalog_id")
        if not isinstance(p["catalog_id"], str):
            raise RpcError("bad_request", "catalog_id 必须是字符串")
        return p["catalog_id"]

    async def listing(p, conn):
        query = p.get("query", "")
        category = p.get("market_category", "")
        added = p.get("added_only", False)
        with_hidden = p.get("include_hidden", False)
        if not isinstance(query, str) or not isinstance(category, str) or type(added) is not bool or type(with_hidden) is not bool:
            raise RpcError("bad_request", "query/market_category 必须是字符串，added_only/include_hidden 必须是布尔值")
        # 列表要把整个目录过一遍（有缓存也要 stat 几千个文件），放线程池，不卡事件循环（bugs-0.3.9.2 K2）
        return await asyncio.to_thread(service.list, query=query, market_category=category, added_only=added, include_hidden=with_hidden)

    async def visibility_set(p, conn):
        need(p, "hidden")
        ids = p["hidden"]
        if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
            raise RpcError("bad_request", "hidden 必须是 catalog_id 字符串数组")
        try:
            return await asyncio.to_thread(service.set_hidden, ids)
        except KeyError as e:
            raise RpcError("not_found", f"没有灵感 {e.args[0]}") from None

    async def get(p, conn):
        # 远端目录：取详情可能顺手升级、下载包，放线程池（T-413）
        return await jobs_bg.current().thread(service.get, catalog_id(p), kind="inspiration_net")  # 走网络取详情：登记线程，不挤默认线程池

    async def add(p, conn):
        # 拷文件、算哈希放线程池；和模型 skill_install 同时来时由 Inspiration 里的锁排队，只装一次
        return await jobs_bg.current().thread(service.add, catalog_id(p), kind="inspiration_net")  # 添加 = 下载安装包（走网络）

    async def remove(p, conn):
        try:
            return await asyncio.to_thread(service.remove, catalog_id(p))
        except KeyError:
            raise RpcError("not_found", "没有添加过这条灵感") from None

    async def set_enabled(p, conn):
        if type(p.get("enabled")) is not bool:
            raise RpcError("bad_request", "enabled 必须是布尔值")
        return await asyncio.to_thread(service.set_enabled, catalog_id(p), p["enabled"])

    async def readiness(p, conn):
        cid = catalog_id(p)
        mode = p.get("mode", "demo")
        materials = p.get("materials")
        if mode not in ("demo", "user") or (materials is not None and
                (not isinstance(materials, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in materials.items()))):
            raise RpcError("bad_request", "mode 或 materials 无效")
        return await service.refresh_readiness(cid, mode=mode, materials=materials)

    async def prepare(p, conn):
        cid = catalog_id(p)
        await service.refresh_readiness(cid)
        return await jobs_bg.current().thread(service.prepare, cid, kind="inspiration_net")

    async def run(p, conn):
        cid = catalog_id(p)
        request_id = p.get("request_id")
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
            raise RpcError("bad_request", "request_id 必须为1–128字符")
        if not app.db.one("SELECT run_id FROM inspiration_runs WHERE request_id=?", (request_id,)):
            await service.refresh_readiness(cid)
        row, sid, reused = service.begin_run(cid, request_id)
        if sid and not reused:
            bg(service.run(row["run_id"]))
            await asyncio.sleep(0)
        return {"run": row, "reused": reused}

    async def get_run(p, conn):
        need(p, "run_id")
        if not isinstance(p["run_id"], str):
            raise RpcError("bad_request", "run_id 必须是字符串")
        return {"run": service.get_run(p["run_id"])}

    async def verify(p, conn):
        need(p, "run_id", "accepted", "acceptance_result")
        if not isinstance(p["run_id"], str) or type(p["accepted"]) is not bool or not isinstance(p["acceptance_result"], str):
            raise RpcError("bad_request", "run_id/acceptance_result 必须是字符串，accepted 必须是布尔值")
        return {"run": service.verify_run(p["run_id"], p["accepted"], p["acceptance_result"])}


    def checked(handler):
        async def call(p, conn):
            try:
                return await handler(p, conn)
            except ValueError as exc:
                code = str(exc).split(":", 1)[0]
                if code in ("package_invalid", "package_conflict", "idempotency_conflict"):
                    raise RpcError(code, str(exc)) from exc
                raise
        return call

    return [
        Route("inspiration.list", checked(listing), owner="U20-feed-ideas", kind="read"),
        Route("inspiration.get", checked(get), owner="U20-feed-ideas", kind="read"),
        Route("inspiration.add", checked(add), owner="U20-feed-ideas", kind="write"),
        Route("inspiration.set_enabled", checked(set_enabled), owner="U20-feed-ideas", kind="write"),
        Route("inspiration.remove", checked(remove), owner="U20-feed-ideas", kind="write"),
        Route("inspiration.readiness", checked(readiness), owner="U20-feed-ideas", kind="write"),
        Route("inspiration.demo.prepare", checked(prepare), owner="U20-feed-ideas", kind="write"),
        Route("inspiration.demo.run", checked(run), owner="U20-feed-ideas", kind="write"),
        Route("inspiration.demo.get", checked(get_run), owner="U20-feed-ideas", kind="read"),
        Route("inspiration.demo.verify", checked(verify), owner="U20-feed-ideas", kind="write", audience="internal", category="ops"),
        Route("inspiration.visibility.set", checked(visibility_set), owner="U20-feed-ideas", kind="write"),
    ]
