# 动态页的接口（feed.*）：feed.list / feed.mentions.list 只读；自动开写一期、备无限流、读聊天里的偏好都在 feed.beat（gateway 的拍式循环）。

from __future__ import annotations

import asyncio
import logging

from ..base import locale as i18n

from ..base.rpc_base import Route, RpcError, need
from ..base.timeconv import ms


log = logging.getLogger("pam.feed_rpc")

SEEN_MAX_UNITS = 200  # feed.units.seen 一次最多标几张（一屏最多几十张；再多是端上写坏或有人乱传，每张一次同步写库）
SEEN_MAX_DWELL_MS = 24 * 3600 * 1000  # 一次停留最长按一天算


def routes(app) -> "list[Route]":
    # ---------- feed ----------
    async def feed_list(p: dict, conn) -> dict:
        generating = app.feed.generating()
        eds = app.feed.show(days=3)
        if p.get("day"):
            eds = [e for e in eds if e["day"] == p["day"]]
        from ..feeds.feed_stream import unit_out
        lang = i18n.effective(app)
        days: dict[str, list[str]] = {}
        for e in sorted(eds, key=lambda e: e["day"], reverse=True):
            days.setdefault(e["day"], []).append(e["edition_id"])  # 按日期分组、日期倒序；同一天的几期合成一组（端上不再自己分组）
        return {"generating": generating, "editions": [{"edition_id": e["edition_id"], "kind": e["kind"], "day": e["day"], "units": [unit_out(u, lang) for u in e["units"]]} for e in eds],
                "days": [{"day": d, "edition_ids": ids} for d, ids in days.items()]}

    async def feed_prompt_get(p: dict, conn) -> dict:
        return {"prompts": [{"name": x["name"], "prompt": x["prompt"]} for x in app.feed.prompts()]}

    async def feed_prompt_update(p: dict, conn) -> dict:
        need(p, "prompt")
        app.feed.set_prompt(str(p["prompt"]), name=p.get("name") or "default")
        return await feed_prompt_get({}, conn)

    async def feed_regenerate(p: dict, conn) -> dict:
        from ..feeds.feed import FeedUnavailable
        try:
            r = await app.feed.generate(kind=p.get("kind") or "adhoc", trigger="manual")
        except FeedUnavailable as e:
            raise RpcError("unavailable", str(e)) from e
        eds = [e for e in r.get("editions") or [] if e.get("edition_id")]
        if not eds:
            raise RpcError("unavailable", "这一期没有写出内容，稍后再试")
        return {"edition_id": eds[0]["edition_id"]}

    async def feed_reaction(p: dict, conn) -> dict:
        """{unit_id, reaction: 任意一个表情 | null}（旧值 like/love/dislike 照收）→ {reaction, reading?}。
        reading = 模型对这个表情的解读与一句回执（约 2 s）；超时或失败只是没有回执，表情照样记下。"""
        need(p, "unit_id")
        try:
            u = app.feed.react(p["unit_id"], p.get("reaction"))
        except ValueError as e:
            raise RpcError("bad_request", "这不是一个表情") from e
        except KeyError as e:
            raise RpcError("not_found", "找不到这条动态了") from e
        out: dict = {"reaction": u["reaction"]}
        if u["reaction"]:
            try:
                r = await asyncio.wait_for(app.feed.read_reactions([p["unit_id"]]), timeout=15)
                if r.get(p["unit_id"]):
                    out["reading"] = r[p["unit_id"]]
            except Exception as e:  # noqa: BLE001
                log.info("feed reaction_read skipped: %s", e)
        return out

    async def feed_mentions_list(p: dict, conn) -> dict:
        """「调整我的动态 → 你在聊天里说过」：列出生效中的；主聊天里的话由 feed.beat 读。"""
        return {"mentions": [{"mention_id": m["mention_id"], "kind": m["kind"], "what": m["what"], "topic": m["topic"], "quote": m["quote"],
                              "until": ms(m["until"])} for m in app.feed.mentions()]}

    async def feed_unit_delete(p: dict, conn) -> dict:
        """{unit_id} → {unit_id}：用户删掉动态里的一条（所有设备随 feed.updated unit_deleted 消失）；做好的结果同步来的那条只删动态里这条，产物和原消息不动。重复删照样成功。"""
        need(p, "unit_id")
        try:
            app.feed.delete_unit(str(p["unit_id"]), by_user=True)
        except KeyError as e:
            raise RpcError("not_found", "找不到这条动态了") from e
        return {"unit_id": str(p["unit_id"])}

    async def feed_mentions_delete(p: dict, conn) -> dict:
        need(p, "mention_id")
        app.feed.delete_mention(str(p["mention_id"]))
        return {}

    async def feed_seen(p: dict, conn) -> dict:
        ids = p.get("unit_ids") or []
        if not isinstance(ids, list):
            raise RpcError("bad_request", "unit_ids 必须是数组")
        if len(ids) > SEEN_MAX_UNITS:
            raise RpcError("bad_request", f"unit_ids 一次最多 {SEEN_MAX_UNITS} 个")
        try:
            dwell = int(p.get("dwell_ms") or 0)
        except (TypeError, ValueError, OverflowError):
            raise RpcError("bad_request", "dwell_ms 必须是整数毫秒") from None
        dwell = max(0, min(dwell, SEEN_MAX_DWELL_MS))  # 负数、离谱的大数不进库
        for uid in ids:
            app.feed.seen(uid, dwell)
        return {}

    async def feed_discuss(p: dict, conn) -> dict:
        need(p, "unit_id")
        return {"session_id": app.feed.discuss_session(p["unit_id"])}

    return [
        Route("feed.list", feed_list, owner="U25-entry-shell", kind="read", shrink="limit"),
        Route("feed.prompt.get", feed_prompt_get, owner="U25-entry-shell", kind="read"),
        Route("feed.prompt.update", feed_prompt_update, owner="U25-entry-shell", kind="write"),
        Route("feed.regenerate", feed_regenerate, owner="U25-entry-shell", kind="write"),
        Route("feed.unit.reaction", feed_reaction, owner="U25-entry-shell", kind="write"),
        Route("feed.units.seen", feed_seen, owner="U25-entry-shell", kind="write"),
        Route("feed.unit.discuss", feed_discuss, owner="U25-entry-shell", kind="write"),
        Route("feed.unit.delete", feed_unit_delete, owner="U25-entry-shell", kind="write"),
        Route("feed.mentions.list", feed_mentions_list, owner="U25-entry-shell", kind="read"),
        Route("feed.mentions.delete", feed_mentions_delete, owner="U25-entry-shell", kind="write"),
    ]
