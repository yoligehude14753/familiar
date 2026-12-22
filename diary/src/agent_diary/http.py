# aiohttp 路由，响应形状对齐 Today：
#   GET  {prefix}/diaries?limit=1..90&cursor=  -> {object:"list", data:[...], nextCursor, hasMore, total}
#   GET  {prefix}/diaries/{date}               -> {success:true, code:"common.ok", message, data:{date,title,diary,generatedAt}}
#   POST {prefix}/diaries/{date}/generate      -> 同上；需要传 generator（Today 无此接口，供宿主手动触发）
# 用法：add_routes(app, store, owner_of=lambda req: req["user_id"], generator=gen, prefix="/v1")
from __future__ import annotations

import re
from datetime import date as Date
from typing import Callable

from aiohttp import web

from .generator import DiaryGenerator
from .store import MAX_LIMIT, DiaryStore

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _valid_day(day: str) -> bool:
    """形状对且真有这一天（2026-02-30 过得了正则，但 Date.fromisoformat 会抛，生成接口就成了 500）。"""
    if not DATE_RE.match(day):
        return False
    try:
        Date.fromisoformat(day)
    except ValueError:
        return False
    return True


def _ok(data: dict) -> web.Response:
    return web.json_response({"success": True, "code": "common.ok", "message": "OK", "data": data})


def _err(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"success": False, "code": code, "message": message, "data": None}, status=status)


def add_routes(app: web.Application, store: DiaryStore, *, owner_of: Callable[[web.Request], str] = lambda r: "default",
               generator: DiaryGenerator | None = None, prefix: str = "/v1") -> None:
    async def list_diaries(req: web.Request) -> web.Response:
        try:
            limit = int(req.query.get("limit", "30"))
        except ValueError:
            return _err(400, "common.invalid_request", "limit must be an integer")
        if not 1 <= limit <= MAX_LIMIT:
            return _err(400, "common.invalid_request", f"limit must be 1..{MAX_LIMIT}")
        items, next_cursor, has_more, total = store.list(owner_of(req), limit, req.query.get("cursor") or None)
        return web.json_response({"object": "list", "data": [d.to_list_item() for d in items],
                                  "nextCursor": next_cursor, "hasMore": has_more, "total": total})

    async def get_diary(req: web.Request) -> web.Response:
        day = req.match_info["date"]
        if not _valid_day(day):
            return _err(400, "common.invalid_request", "date must be a real calendar day, YYYY-MM-DD")
        d = store.get(owner_of(req), day)
        return _ok(d.to_detail()) if d else _err(404, "diaries.not_found", "Diary not found")

    async def generate(req: web.Request) -> web.Response:
        day = req.match_info["date"]
        if not _valid_day(day):
            return _err(400, "common.invalid_request", "date must be a real calendar day, YYYY-MM-DD")
        d = await generator.generate(owner_of(req), day, force=req.query.get("force") == "true")
        return _ok(d.to_detail()) if d else _err(404, "diaries.no_conversation", "No conversation on this day")

    app.router.add_get(f"{prefix}/diaries", list_diaries)
    app.router.add_get(f"{prefix}/diaries/{{date}}", get_diary)
    if generator:
        app.router.add_post(f"{prefix}/diaries/{{date}}/generate", generate)
