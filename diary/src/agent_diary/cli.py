# 命令行：生成 / 列出 / 起服务（HTTP 接口 + 网页组件 + 每日定时）。
# 用法：agent-diary generate --date 2026-10-28 [--force]；agent-diary list；agent-diary serve --port 18830
# 参数默认值读环境变量：DIARY_DB(~/.pam/diary.db) DIARY_PAM_DB(~/.pam/pam.db) DIARY_OWNER(default) DIARY_TZ(Asia/Shanghai)
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path

from aiohttp import web

from .generator import DiaryGenerator, LLMConfig
from .http import add_routes
from .schedule import run_daily
from .sources import PamSource
from .store import DiaryStore

WEB_DIR = Path(__file__).parent / "web"


def _gen(a) -> DiaryGenerator:
    return DiaryGenerator(DiaryStore(a.db), PamSource(a.pam_db), LLMConfig.from_env(), tz=a.tz,
                          agent_name=a.agent_name, user_name=a.user_name)


def build_app(gen: DiaryGenerator, owner: str, at: str | None) -> web.Application:
    app = web.Application()
    add_routes(app, gen.store, owner_of=lambda _: owner, generator=gen)
    app.router.add_get("/", lambda _: web.FileResponse(WEB_DIR / "index.html"))
    app.router.add_static("/web", WEB_DIR)
    if at:
        async def start(app):
            app["daily"] = asyncio.create_task(run_daily(gen, owner, at))

        async def stop(app):
            app["daily"].cancel()
        app.on_startup.append(start)
        app.on_cleanup.append(stop)
    return app


def main() -> None:
    p = argparse.ArgumentParser("agent-diary")
    p.add_argument("--db", default=os.environ.get("DIARY_DB", str(Path.home() / ".pam/diary.db")))
    p.add_argument("--pam-db", default=os.environ.get("DIARY_PAM_DB", str(Path.home() / ".pam/pam.db")))
    p.add_argument("--owner", default=os.environ.get("DIARY_OWNER", "default"))
    p.add_argument("--tz", default=os.environ.get("DIARY_TZ", "Asia/Shanghai"))
    p.add_argument("--agent-name", default=os.environ.get("DIARY_AGENT_NAME", "我"))
    p.add_argument("--user-name", default=os.environ.get("DIARY_USER_NAME", "用户"))
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate")
    g.add_argument("--date", help="YYYY-MM-DD，默认今天")
    g.add_argument("--force", action="store_true")
    sub.add_parser("list")
    s = sub.add_parser("serve")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=18830)
    s.add_argument("--at", default="22:00", help="每日生成时间；传空字符串关闭定时")
    a = p.parse_args()

    gen = _gen(a)
    if a.cmd == "generate":
        d = asyncio.run(gen.generate(a.owner, a.date or gen.today(), force=a.force))
        print(json.dumps(d.to_detail() if d else None, ensure_ascii=False, indent=2))
    elif a.cmd == "list":
        items, *_ = gen.store.list(a.owner, 90)
        for d in items:
            print(f"{d.date}  {d.title}\n  {d.diary}\n")
    else:
        web.run_app(build_app(gen, a.owner, a.at or None), host=a.host, port=a.port)
