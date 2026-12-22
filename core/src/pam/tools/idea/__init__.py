# idea 工具：点子。（X35 拆分，纯搬家）
from __future__ import annotations

from ...feeds.ideas import _idea_finish
from ...base.tool_api import Action, action_tool
from .. import ToolRegistry, err
from .._schema import INT, STR, USER_FACING, WRITERS

U, W = USER_FACING, WRITERS


def _idea_safe(fn):
    async def run(app, ctx, a):
        try:
            return await fn(app, ctx, a)
        except KeyError as e:
            return err(e)
    return run


IDEA_FIELDS = ("idea_id", "title", "summary", "lane", "domain", "composite")


async def _idea_list(app, ctx, a):
    return {"ideas": [{k: i[k] for k in IDEA_FIELDS} for i in app.ideas.active()[: max(1, min(int(a.get("limit") or 10), 30))]]}


async def _idea_get(app, ctx, a):
    return app.ideas.detail(a["idea_id"])


async def _idea_search(app, ctx, a):
    q = str(a.get("query") or "").strip()
    if not q:
        return {"error": "缺 query"}
    rows = app.ideas.search(q, limit=max(1, min(int(a.get("limit") or 10), 30)), all_=bool(a.get("include_closed")))
    return {"ideas": [{k: i[k] for k in IDEA_FIELDS} | {"status": i["status"], "build_status": i["build_status"]} for i in rows]}


async def _idea_present(app, ctx, a):
    return app.presentations.create("idea", app.ideas.card(a["idea_id"]), ctx.session_id)


async def _idea_share(app, ctx, a):
    return {**app.ideas.share_text(a["idea_id"]), "note": "这是给他转发用的文字和应用内链接（打开的人要能进 Familiar）；不会替他发出去，要发用对外发送工具并经他批准。"}


async def _idea_starters(app, ctx, a):
    return app.ideas.starters(max(1, min(int(a.get("limit") or 3), 10)))


def _idea_session(app, ctx) -> bool:
    return bool(app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=? AND kind='idea'", (ctx.session_id,)))


def _idea_tool():
    from ...feeds.ideas import OUTCOMES

    A = lambda h, p, r, d: Action(_idea_safe(h), p, r, d, audiences=U)  # noqa: E731
    return action_tool("idea", "点子：点子页上助理能直接替他做成的事。idea_id 来自 list / search。", {
        "list": A(_idea_list, {"limit": INT}, [], "列出当前的点子卡（按综合分从高到低，默认 10 张）。"),
        "get": A(_idea_get, {"idea_id": STR}, ["idea_id"], "看一张点子卡的详情：为什么提、会怎么做、包含什么、开始前需要他、用到的来源、做出来的东西。"),
        "search": A(_idea_search, {"query": STR, "limit": INT, "include_closed": {"type": "boolean"}}, ["query"],
                    "按关键词找点子；include_closed=true 连做完、忽略、过期的一起找。"),
        "present": A(_idea_present, {"idea_id": STR}, ["idea_id"], "把一张点子卡做成卡片给用户看，返回 embed_token，原样写进回复。"),
        "finish": Action(_idea_finish, {"outcome": {"type": "string", "enum": list(OUTCOMES)}}, ["outcome"],
                         "点子执行会话里，和最后的回复同一步调用，交这一轮的结果：completed 全部做到、自查过；partial 做了一部分，回复里说了差什么；"
                         "needs_user 在等他回答、确认或批准草稿；failed 没做成。拿不准就选 partial，不选 completed。",
                         audiences=frozenset({"side"}), silent=True, ends_turn_with_text=True, available=_idea_session, resident=True),
        "share": A(_idea_share, {"idea_id": STR}, ["idea_id"], "把点子卡做成可转发的文字和应用内链接给他（不对外发送）。"),
        "list_starters": A(_idea_starters, {"limit": INT}, [], "起步点子：几条现在就能让我做的事。有点子卡时从里面挑最容易做成的；没有时给能力清单里能做的事。返回 source 说明来源。"),
    }, summary="点子：看点子卡和详情、按关键词找、做成卡片给他看、转发用的文字、起步点子；点子执行会话里交结果",
        read_only=("list", "get", "search", "list_starters"), approval="never")


def register(reg: ToolRegistry) -> None:
    reg.register(_idea_tool())
