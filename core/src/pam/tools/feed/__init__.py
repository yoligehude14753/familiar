# feed 工具：动态。（X35 拆分，纯搬家）
from __future__ import annotations

from ...base.tool_api import Action, action_tool
from .. import ToolRegistry, err
from .._common import url_seen
from .._schema import INT, STR, STRS, USER_FACING, WRITERS

U, W = USER_FACING, WRITERS
CS = frozenset({"chat", "side"})  # 写类 / 只在用户对话里


def _unit_brief(u: dict) -> dict:
    return {k: u.get(k) for k in ("unit_id", "edition_id", "title", "kicker", "beat", "act_by", "origin")} | {"reaction": u.get("reaction") or None}


def _feed_safe(fn):
    async def run(app, ctx, a):
        try:
            return await fn(app, ctx, a)
        except (KeyError, ValueError) as e:
            return err(e)
    return run


async def _brief_get(app, ctx, a):
    ps = app.feed.prompts()
    return {"prompts": [{k: p[k] for k in ("name", "prompt", "enabled")} for p in ps]} if ps else {"prompts": [], "note": "还没写过指令，生成时用默认指令", "default": app.feed.default_brief()}


async def _brief_update(app, ctx, a):
    p = app.feed.set_prompt(str(a["prompt"]), name=a.get("name") or "default")
    return {"name": p["name"], "prompt": p["prompt"], "changed": p["changed"]}


async def _brief_reset(app, ctx, a):
    p = app.feed.reset_prompt(a.get("name") or "default")
    return {"name": p["name"], "prompt": p["prompt"]}


async def _regenerate(app, ctx, a):
    started = app.feed.start(a.get("kind") or "adhoc", trigger="manual")
    return {"started": True, "note": "已开始在后台写一期，写完动态页会更新"} if started else {"started": False, "generating": True, "note": "已经有一期在写，写完一起更新"}


async def _status(app, ctx, a):
    if not app.feed.prompts():
        app.feed.auto_bootstrap_instructions()
    return app.feed.status()


async def _search(app, ctx, a):
    q = str(a.get("query") or "").strip()
    if not q:
        return {"error": "缺 query"}
    return {"units": [_unit_brief(u) for u in app.feed.search(q, limit=max(1, min(int(a.get("limit") or 10), 30)))]}


async def _list(app, ctx, a):
    days = max(1, min(int(a.get("days") or 1), 14))
    return {"units": [_unit_brief(u) for u in app.feed.recent(days=days, limit=max(1, min(int(a.get("limit") or 20), 50)))]}


async def _get(app, ctx, a):
    u = app.feed.unit(a["unit_id"])
    if u["deleted"]:
        return {"error": "这条帖子已删除"}
    return {**_unit_brief(u), **{k: u.get(k) for k in ("body_md", "why_did_i_see_this", "verify_hint", "category", "stake_type")},
            "sources": [{"title": s.get("title", ""), "url": s.get("url", "")} for s in u["sources"]]}


def _sources(app, ctx, a) -> list[dict]:
    out = []
    for x in a.get("sources") or []:
        x = x if isinstance(x, dict) else {"title": str(x)}
        url = str(x.get("url") or "").strip()
        if url and not url_seen(app, ctx, url):
            raise ValueError(f"来源链接只能用这轮对话里工具真实拿到的网址：{url}")
        if x.get("title") or url:
            out.append({"title": str(x.get("title") or url).strip(), "url": url, "type": "web" if url else "note"})
    return out


async def _create(app, ctx, a):
    u = app.feed.add_unit(a.get("title", ""), a.get("body_md", ""), name=a.get("name") or "default", sources=_sources(app, ctx, a),
                          **{k: a.get(k) for k in ("kicker", "why_did_i_see_this", "verify_hint", "category", "act_by", "beat")})
    return _unit_brief(u)


async def _update(app, ctx, a):
    u = app.feed.update_unit(a["unit_id"], **{k: a.get(k) for k in app.feed.UNIT_FIELDS})
    return _unit_brief(u)


async def _delete(app, ctx, a):
    app.feed.delete_unit(a["unit_id"])
    return {"deleted": a["unit_id"]}


async def _reorder(app, ctx, a):
    return {"units": app.feed.reorder(a.get("unit_ids") or [])}


def _feed_tool():
    unit = {"title": STR, "body_md": STR, "kicker": STR, "why_did_i_see_this": STR, "verify_hint": STR, "category": STR, "act_by": {"type": "string", "description": "YYYY-MM-DD"},
            "beat": STR}
    A = lambda h, p, r, d, aud=U: Action(_feed_safe(h), p, r, d, audiences=aud)  # noqa: E731
    return action_tool("feed", "动态（信息流）：用户写的 brief 决定每期写什么；每天定时出几期，也能立即生成一期。帖子 id 是 unit_id。", {
        "get_brief": A(_brief_get, {}, [], "读动态指令（brief）。", CS),
        "update_brief": A(_brief_update, {"prompt": STR, "name": STR}, ["prompt"], "改动态指令：交完整的新指令，不是只写改动。name 默认 default。", CS),
        "reset_brief": A(_brief_reset, {"name": STR}, [], "把动态指令恢复成默认指令（按他的资料和目标重新拼）。", CS),
        "regenerate": A(_regenerate, {"kind": {"type": "string", "enum": ["adhoc", "update"]}}, [],
                        "立即在后台生成一期（默认 adhoc），马上返回已开始；写完动态页自己更新，不用等。", CS),
        "status": A(_status, {}, [], "今天出了几期、下一期什么时候、现在是不是正在写。"),
        "search": A(_search, {"query": STR, "limit": INT}, ["query"], "按关键词找帖子（标题、正文、kicker、为什么推给他）。"),
        "list": A(_list, {"days": INT, "limit": INT}, [], "最近几天的帖子（days 默认 1，最多 14），新的期在前。"),
        "get": A(_get, {"unit_id": STR}, ["unit_id"], "读一条帖子的全文和来源。"),
        "create": A(_create, {**unit, "sources": {"type": "array", "items": {"type": "object"}, "description": "[{title, url?}]，url 必须是本轮工具真实拿到的"}, "name": STR},
                    ["title", "body_md"], "手工加一条帖子到今天的这一期（还没有就开一期），排在最后。", CS),
        "update": A(_update, {"unit_id": STR, **unit}, ["unit_id"], "改一条帖子的标题、正文、kicker 等。", CS),
        "delete": A(_delete, {"unit_id": STR}, ["unit_id"], "删一条帖子。", CS),
        "reorder": A(_reorder, {"unit_ids": STRS}, ["unit_ids"], "给同一期帖子的新顺序（没列出的接在后面）；排过的期不再按有用性自动重排。", CS),
    }, summary="动态（信息流）：读改 brief、立即生成一期、看今天几期、找帖子、读全文、增删改帖子、调顺序",
        read_only=("get_brief", "status", "search", "list", "get"), volatile=("status",), approval="never")


def register(reg: ToolRegistry) -> None:
    reg.register(_feed_tool())
