# 群聊（可选模块 groups，docs/design/collab.md §3.3–3.6）：groups / group_members 表、群会话（kind=group）与成员的群内工作会话（kind=group_member）、
# §3.4 路由（@、fanout、pass、post、hop、每轮上限、停止）、groups.* RPC 与模型工具、提示块 group_member、建群原子性与回滚。
# 用法：app.groups = Groups(app)；rpc.py 的 DOMAINS 调 routes(app) 登记。依赖 bots（只经 bots.* RPC）与 session_comm（只经 comm.deliver RPC）：会话协作单元暂缓，是唯一仍收 rpc 的域模块。
# 开关只问 app.modules.enabled("groups")（依赖关着也算关）：groups.* RPC / 工具 / 提示块 / 事件由注册表 owns 统一拦，这里只管转接的 chat.*。
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import TYPE_CHECKING, Any

from ..base import design, jsonx, locale as i18n
from .. import prompts
from ..chat import user_input
from ..base.turn_context import SLASH
from ..store.db import new_id, now
from ..store.events import BOT_MESSAGE, DELTA_MESSAGE_DONE, DELTA_MESSAGE_START, DELTA_TURN_DONE, SESSIONS_UPDATED
from ..base.tool_api import Tool, ToolContext

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.groups")
MODULE = "groups"
NAME_MAX = 60
UPDATED, TYPING = "groups.updated", "groups.typing"


def enabled(app: "App") -> bool:
    return app.modules.enabled(MODULE)


def _pol():
    return design.policy("groups")


class GroupError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def display_name(names: list[str], lang: str) -> str:
    """不填群名时按成员拼：A、B 和 C / A, B and C。"""
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    if lang == "en":
        return ", ".join(names[:-1]) + " and " + names[-1]
    return "、".join(names[:-1]) + " 和 " + names[-1]


def mentions(text: str, names: dict[str, str]) -> list[str]:
    """正文里 @<名字> 了哪些 Bot（names: 名字 -> bot_id）；长名字先匹配，大小写不敏感，按出现先后。"""
    hits: list[tuple[int, str]] = []
    low = text.casefold()
    taken: list[tuple[int, int]] = []
    for n in sorted(names, key=len, reverse=True):
        for m in re.finditer(re.escape("@" + n.casefold()), low):
            a, b = m.span()
            if any(a < y and x < b for x, y in taken):
                continue
            taken.append((a, b))
            hits.append((a, names[n]))
    out: list[str] = []
    for _, bid in sorted(hits):
        if bid not in out:
            out.append(bid)
    return out


class Groups:
    def __init__(self, app: "App"):
        self.app = app
        self.db = app.db
        self.rpc = None  # routes 时设置：bots.* / comm.deliver 都经它调（暂留的例外）
        self.typing: dict[str, list[str]] = {}  # group_id -> 正在处理的 bot_id
        self.round: dict[str, bool] = {}  # group_id -> 这一轮还没发 turn_done
        self._workers: dict[str, tuple[str, str] | None] = {}  # 会话 -> (group_id, bot_id)；不是工作会话为 None
        app.bus.observe(self._on_event)

    # ---------- 跨模块调用（只走 RPC） ----------
    async def call(self, method: str, params: dict) -> Any:
        if self.rpc is None:  # 没有网关的环境（CLI、daemon）：建一个方法表，同样只走 RPC
            from ..entry.rpc import Rpc

            Rpc(self.app, background=asyncio.ensure_future)  # routes 里把自己设成 self.rpc
        return await self.rpc.call(method, params)

    async def bots_map(self) -> dict[str, dict]:
        return {b["bot_id"]: b for b in (await self.call("bots.list", {}))["bots"]}

    # ---------- 读 ----------
    def _row(self, group_id: str) -> dict:
        r = self.db.one("SELECT * FROM groups WHERE group_id=?", (group_id,))
        if not r:
            raise KeyError("群聊不存在")
        return r

    def by_session(self, sid: str) -> dict | None:
        return self.db.one("SELECT * FROM groups WHERE session_id=?", (sid,))

    def member_ids(self, group_id: str) -> list[str]:
        return [r["bot_id"] for r in self.db.all("SELECT bot_id FROM group_members WHERE group_id=? ORDER BY joined_at, rowid", (group_id,))]

    def out(self, g: dict, bots: dict[str, dict]) -> dict:
        from ..chat import sessions as ss

        mem = [bots[b] for b in self.member_ids(g["group_id"]) if b in bots]
        members = [{"bot_id": b["bot_id"], "name": b["name"], "avatar": b["avatar"], "label": b["label"], "is_main": b["is_main"]} for b in mem]
        s = self.db.one("SELECT updated_at FROM sessions WHERE session_id=?", (g["session_id"],)) or {}
        return {"group_id": g["group_id"], "session_id": g["session_id"], "name": g["name"] or "",
                "display_name": g["name"] or display_name([m["name"] for m in members], i18n.effective(self.app)),
                "avatar": g["avatar"] or "", "members": members, "typing": list(self.typing.get(g["group_id"], [])),
                "snippet": ss.snippet(ss.last_visible(self.app, g["session_id"])), "unread_count": ss.unread_count(self.app, g["session_id"]),
                "updated_at": int((s.get("updated_at") or g["created_at"]) * 1000), "archived": bool(g["archived"])}

    async def get(self, group_id: str) -> dict:
        return self.out(self._row(group_id), await self.bots_map())

    async def list(self, archived: bool = False) -> list[dict]:
        bots = await self.bots_map()
        rows = self.db.all("SELECT g.* FROM groups g JOIN sessions s ON s.session_id=g.session_id WHERE g.archived=? ORDER BY s.updated_at DESC",
                           (int(archived),))
        return [self.out(g, bots) for g in rows]

    # ---------- 建群（§3.6：原子，失败回滚刚建的 Bot） ----------
    async def create(self, name: str = "", member_bot_ids: list | None = None, new_bots: list | None = None) -> dict:
        bots = await self.bots_map()
        ids: list[str] = []
        archived = {b["bot_id"]: b for b in (await self.call("bots.list", {"include_archived": True}))["bots"] if b["archived"]}
        for b in member_bot_ids or []:
            if b in archived:
                raise GroupError("bot_archived", f"「{archived[b]['name']}」已归档，恢复后才能加进群")
            if b not in bots:
                raise GroupError("bad_request", "成员里有不存在的 Bot")
            if b not in ids:
                ids.append(b)
        all_bots = {b["bot_id"]: b for b in (await self.call("bots.list", {"include_archived": True}))["bots"]}
        by_name = {b["name"].casefold(): b for b in all_bots.values()}
        todo: list[dict] = []
        for nb in new_bots or []:
            n = " ".join(str((nb or {}).get("name") or "").split())
            if not n:
                raise GroupError("bad_request", "新 Bot 的名字不能为空")
            hit = by_name.get(n.casefold())
            if hit:  # 和已有 Bot 重名：直接选中已有的，不新建
                if hit["archived"]:  # 照 Grok 的 Hidden Bots：已归档的还是那个 Bot，客户端选中它、问要不要恢复后先 bots.unarchive 再建群
                    raise GroupError("bot_archived", f"「{hit['name']}」已归档，恢复后才能加进群")
                if hit["bot_id"] not in ids:
                    ids.append(hit["bot_id"])
                continue
            if any(t["name"].casefold() == n.casefold() for t in todo):
                continue
            todo.append({"name": n, "purpose": str((nb or {}).get("purpose") or "")})
        if not ids and not todo:
            raise GroupError("group_needs_bot", "群里至少要有一个 Bot")
        name = " ".join(str(name or "").split())[:NAME_MAX]
        created: list[dict] = []
        try:
            for t in todo:
                created.append((await self.call("bots.create", t))["bot"])
            ids += [b["bot_id"] for b in created]
            gid = self._insert(name, ids)
        except Exception as e:  # noqa: BLE001
            log.warning("groups.create failed: %r", e)
            left = []
            for b in created:
                try:
                    await self.call("bots.delete", {"bot_id": b["bot_id"]})
                except Exception:
                    log.exception("rollback bot %s", b["bot_id"])
                    left.append(b["name"])
            if left:
                raise GroupError("group_rollback_failed", "没删掉的 Bot：" + "、".join(left)) from None
            raise GroupError("group_create_failed", "群聊没建成") from None
        self._emit(UPDATED, {"group_id": gid, "change": "created"})
        return {"group": await self.get(gid), "created_bots": created}

    def _insert(self, name: str, bot_ids: list[str]) -> str:
        gid = new_id("grp")
        sid = self.app.session_store.new_session("group", title=name or None, context={"group_id": gid})
        try:
            t = now()
            with self.db.write() as c:
                c.execute("INSERT INTO groups(group_id,session_id,name,created_at) VALUES(?,?,?,?)", (gid, sid, name, t))
                c.executemany("INSERT INTO group_members(group_id,bot_id,joined_at) VALUES(?,?,?)", [(gid, b, t + i * 1e-6) for i, b in enumerate(bot_ids)])
        except Exception:
            self.app.session_store.delete_session(sid)
            raise
        return gid

    # ---------- 改 ----------
    async def update(self, group_id: str, **f) -> dict:
        g = self._row(group_id)
        sets = {}
        if "name" in f:
            sets["name"] = " ".join(str(f["name"] or "").split())[:NAME_MAX]
        if "avatar" in f:
            sets["avatar"] = str(f["avatar"] or "")
        if sets:
            with self.db.write() as c:
                c.execute(f"UPDATE groups SET {', '.join(f'{k}=?' for k in sets)} WHERE group_id=?", (*sets.values(), group_id))
                if "name" in sets:
                    c.execute("UPDATE sessions SET title=? WHERE session_id=?", (sets["name"] or None, g["session_id"]))
        self._emit(UPDATED, {"group_id": group_id, "change": "updated"})
        return await self.get(group_id)

    async def add_members(self, group_id: str, bot_ids: list) -> dict:
        self._row(group_id)
        bots = await self.bots_map()
        have = set(self.member_ids(group_id))
        new = [b for b in dict.fromkeys(bot_ids or []) if b not in have]
        if any(b not in bots for b in new):
            raise GroupError("bad_request", "成员里有不存在或已归档的 Bot")
        t = now()
        with self.db.write() as c:
            c.executemany("INSERT OR IGNORE INTO group_members(group_id,bot_id,joined_at) VALUES(?,?,?)", [(group_id, b, t + i * 1e-6) for i, b in enumerate(new)])
        self._emit(UPDATED, {"group_id": group_id, "change": "members"})
        return await self.get(group_id)

    async def remove_members(self, group_id: str, bot_ids: list) -> dict:
        self._row(group_id)
        gone = set(bot_ids or [])
        with self.db.write() as c:  # 剩余人数在同一个写事务里查：查和删之间不会插进别的改动（G10-F9）
            left = [r[0] for r in c.execute("SELECT bot_id FROM group_members WHERE group_id=?", (group_id,)).fetchall() if r[0] not in gone]
            if not left:
                raise GroupError("group_needs_bot", "群里至少要有一个 Bot")
            c.executemany("DELETE FROM group_members WHERE group_id=? AND bot_id=?", [(group_id, b) for b in gone])
        self._emit(UPDATED, {"group_id": group_id, "change": "members"})
        return await self.get(group_id)

    async def set_archived(self, group_id: str, archived: bool) -> dict:
        g = self._row(group_id)
        with self.db.write() as c:
            c.execute("UPDATE groups SET archived=? WHERE group_id=?", (int(archived), group_id))
            c.execute("UPDATE sessions SET archived=?, archived_at=? WHERE session_id=?", (int(archived), now() if archived else None, g["session_id"]))
        self._emit(UPDATED, {"group_id": group_id, "change": "archived" if archived else "unarchived"})
        return await self.get(group_id)

    # ---------- 群内工作会话 ----------
    def worker(self, group: dict, bot_id: str) -> str:
        r = self.db.one("SELECT session_id FROM sessions WHERE kind='group_member' AND parent_id=? AND json_extract(context,'$.bot_id')=?",
                        (group["session_id"], bot_id))
        if r:
            return r["session_id"]
        sid = self.app.session_store.new_session("group_member", title=None, parent_id=group["session_id"],
                                         context={"group_id": group["group_id"], "bot_id": bot_id})
        self._workers[sid] = (group["group_id"], bot_id)
        return sid

    def _worker_of(self, sid: str | None) -> tuple[str, str] | None:
        if not sid:
            return None
        if sid not in self._workers:
            s = self.db.one("SELECT kind, context FROM sessions WHERE session_id=?", (sid,))
            ctx = json.loads(s["context"] or "{}") if s else {}
            self._workers[sid] = (ctx["group_id"], ctx["bot_id"]) if s and s["kind"] == "group_member" and ctx.get("group_id") else None
        return self._workers[sid]

    def _prompt(self, group: dict, bot: dict, bots: dict[str, dict]) -> str:
        from ..chat.persona import user_call_name

        lang = i18n.effective(self.app)
        mem = [bots[b] for b in self.member_ids(group["group_id"]) if b in bots]
        sep = ", " if lang == "en" else "、"
        names = sep.join(m["name"] + (" (main Bot)" if lang == "en" and m["is_main"] else "（主 Bot）" if m["is_main"] else "") for m in mem)
        gname = group["name"] or display_name([m["name"] for m in mem], lang)
        block = "blocks/group/group_member_en" if lang == "en" else "blocks/group/group_member"
        if not self.app.modules.prompt_ok(block):
            return ""
        return prompts.render(block, bot_name=bot["name"], group_name=gname,
                              members=names, user_call_name=user_call_name(self.app.ws.read("USER.md"), lang),
                              max_posts=int(_pol().get("max_posts_per_turn", 2))).strip()

    def _transcript(self, group: dict, bots: dict[str, dict], upto: str) -> str:
        n = int(_pol().get("history_n", 20))
        rows = self.db.all("SELECT message_id, role, content, meta FROM messages WHERE session_id=? AND role IN ('user','assistant') AND content<>''"
                           f" AND COALESCE({jsonx.sql_meta('meta', '$.hidden')},0) IN (0,'false') ORDER BY created_at DESC, rowid DESC LIMIT ?", (group["session_id"], n * 2))
        rows = list(reversed(rows))
        cut = next((i for i, r in enumerate(rows) if r["message_id"] == upto), len(rows) - 1)
        rows = rows[max(0, cut + 1 - n):cut + 1]
        user = "User" if i18n.effective(self.app) == "en" else "用户"
        out = []
        for r in rows:
            bid = (json.loads(r["meta"] or "{}") or {}).get("bot_id")
            who = bots[bid]["name"] if bid in bots else (user if r["role"] == "user" else "?")
            out.append(f"{who}：{r['content']}")
        return "\n".join(out)

    async def _deliver(self, group: dict, bot: dict, bots: dict[str, dict], root: str, trigger: str, hop: int, from_bot: str | None = None) -> dict:
        wsid = self.worker(group, bot["bot_id"])
        with self.db.write() as c:  # 提示块 group_member：经 context.extra 拼进 side_chat 的 {{extra}}，成员变了下一条就更新
            s = self.db.one("SELECT context FROM sessions WHERE session_id=?", (wsid,))
            ctx = {**json.loads(s["context"] or "{}"), "extra": self._prompt(group, bot, bots)}
            c.execute("UPDATE sessions SET context=? WHERE session_id=?", (json.dumps(ctx, ensure_ascii=False), wsid))
        text = self._transcript(group, bots, trigger)
        r = await self.call("comm.deliver", {
            "from_session": group["session_id"], "to_session": wsid, "text": text,
            "meta": {"client_msg_id": f"{trigger}:{bot['bot_id']}", "hop": hop, **({"from_bot": from_bot} if from_bot else {})}})
        with self.db.write() as c:  # 这次投递属于哪条用户消息（post 上限、停止都按它）；同一条重放时不重复记
            c.execute("INSERT OR IGNORE INTO group_deliveries(delivery_id,group_id,bot_id,root_message_id,trigger_message_id,hop,created_at)"
                      " VALUES(?,?,?,?,?,?,?)", (r["delivery_id"], group["group_id"], bot["bot_id"], root, trigger, hop, now()))
        return r

    # ---------- §3.4 一条群消息 ----------
    async def route(self, group: dict, text: str, bots: dict[str, dict]) -> list[str]:
        mem = [b for b in self.member_ids(group["group_id"]) if b in bots]
        hit = mentions(text, {bots[b]["name"]: b for b in mem})
        if hit:
            return hit
        pol = _pol()
        if len(mem) <= int(pol.get("fanout_max", 4)):
            return mem
        recent = self.db.all(f"SELECT {jsonx.sql_meta('meta', '$.bot_id')} AS b FROM messages WHERE session_id=? AND role='assistant'"
                             f" AND {jsonx.sql_meta('meta', '$.bot_id')} IS NOT NULL ORDER BY created_at DESC, rowid DESC LIMIT ?",
                             (group["session_id"], int(pol.get("recent_speakers", 3))))
        pick = [r["b"] for r in recent if r["b"] in mem]
        pick += [b for b in mem if bots[b]["is_main"]]
        if not pick:  # 还没人发过言、主 Bot 也不在群里：按入群顺序取前 fanout_max 个，不让群冷场
            pick = mem[:int(pol.get("fanout_max", 4))]
        return list(dict.fromkeys(pick))

    async def user_message(self, sid: str, text: str, client_tz: str | None = None) -> dict:
        from ..chat.sessions import on_user_message

        g = self.by_session(sid)
        if not g:
            raise KeyError("群聊不存在")
        if g["archived"]:
            with self.db.write() as c:
                c.execute("UPDATE groups SET archived=0 WHERE group_id=?", (g["group_id"],))
            g["archived"] = 0
            self._emit(UPDATED, {"group_id": g["group_id"], "change": "unarchived"})
        on_user_message(self.app, sid)
        # 走统一收话口（user_input.record）：同样校验、密码 / 验证码打码、盖来源章；群会话里只存这一条，由下面的路由转给各 Bot 的工作会话再开轮
        mid, text = user_input.record(self.app, sid, text, via=user_input.TYPED, meta={"client_tz": client_tz} if client_tz else None)
        bots = await self.bots_map()
        targets = await self.route(g, text, bots)
        routed = []
        self.round[g["group_id"]] = True
        for b in targets:
            try:
                await self._deliver(g, bots[b], bots, mid, mid, 1)
                routed.append(b)
            except Exception as e:  # noqa: BLE001  一个 Bot 投递失败不挡别的
                log.warning("deliver to %s failed: %r", b, e)
        if not routed:
            self._finish_soon(g)
        return {"message_id": mid, "session_id": sid, "routed": routed}

    def _finish_soon(self, g: dict) -> None:
        async def done():
            await asyncio.sleep(0)
            if self.round.pop(g["group_id"], False) and not self.typing.get(g["group_id"]):
                self.app.bus.emit(DELTA_TURN_DONE, {"session_id": g["session_id"], "status": "done", "origin": "group"})
        asyncio.ensure_future(done())

    # ---------- 模型工具 ----------
    def _ctx_group(self, ctx: ToolContext) -> tuple[dict, str, dict]:
        """当前工作会话这一轮是哪次群投递（入站消息 meta.comm.delivery_id → group_deliveries）。"""
        w = self._worker_of(ctx.session_id)
        if not w:
            raise GroupError("bad_request", "只在群内工作会话里可用")
        g = self._row(w[0])
        inbound = self.db.one(f"SELECT meta FROM messages WHERE session_id=? AND role='user' AND {jsonx.sql_meta('meta', '$.comm.delivery_id')} IS NOT NULL"
                              " ORDER BY created_at DESC, rowid DESC LIMIT 1", (ctx.session_id,))
        did = (json.loads(inbound["meta"] or "{}").get("comm") or {}).get("delivery_id") if inbound else None
        d = self.db.one("SELECT * FROM group_deliveries WHERE delivery_id=?", (did,)) if did else None
        return g, w[1], d or {}

    async def tool_post(self, ctx: ToolContext, a: dict) -> dict:
        g, bot_id, d = self._ctx_group(ctx)
        text = str(a.get("text") or "").strip()
        if not text:
            return {"error": "text 不能为空"}
        root = d.get("root_message_id")
        hop = int(d.get("hop") or 0)
        cap = int(_pol().get("max_posts_per_turn", 2))
        n = self.db.one(f"SELECT COUNT(*) AS n FROM messages WHERE session_id=? AND {jsonx.sql_meta('meta', '$.bot_id')}=? AND {jsonx.sql_meta('meta', '$.group_root')}=?",
                        (g["session_id"], bot_id, root))["n"] if root else 0
        if n >= cap:
            return {"error": "post_limit", "note": f"这条消息你已经在群里发了 {n} 条，到上限了；本轮结束就好"}
        reply_to = a.get("reply_to") or None
        if reply_to and not self.db.one("SELECT 1 AS x FROM messages WHERE message_id=? AND session_id=?", (reply_to, g["session_id"])):
            reply_to = None
        sid = g["session_id"]
        m = {"bot_id": bot_id, "group_root": root, "hop": hop, "origin": "group"}
        mid = new_id("msg")
        bus = self.app.bus
        bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": mid, "role": "assistant", "meta": {"bot_id": bot_id}})
        self.app.session_store.add_message(sid, "assistant", text, meta=m, message_id=mid, reply_target=reply_to)
        bus.emit(DELTA_MESSAGE_DONE, {"session_id": sid, "message_id": mid, "status": "complete", "summary": text[:120], "text": text})
        bus.emit(SESSIONS_UPDATED, {"session_id": sid, "change": "message"})
        bots = await self.bots_map()
        from ..chat.presentations import plain_preview

        bus.emit(BOT_MESSAGE, {"session_id": sid, "message_id": mid, "title": bots.get(bot_id, {}).get("name", ""), "preview": plain_preview(text),
                               "job_id": None, "run_id": None, "source": "group"})
        out: dict = {"message_id": mid, "posted": n + 1, "post_limit": cap}
        mem = [b for b in self.member_ids(g["group_id"]) if b in bots and b != bot_id]
        woke, stopped = [], []
        for b in mentions(text, {bots[x]["name"]: x for x in mem}):
            try:
                await self._deliver(g, bots[b], bots, root or mid, mid, hop + 1, from_bot=bot_id)
                woke.append(bots[b]["name"])
            except Exception as e:  # noqa: BLE001
                code = getattr(e, "code", "") or str(e)
                stopped.append(f"{bots[b]['name']}（{code}）")
        if woke:
            out["woke"] = woke
        if stopped:
            out["not_woken"] = stopped
        return out

    async def tool_pass(self, ctx: ToolContext, a: dict) -> dict:
        self._ctx_group(ctx)
        ctx.turn["terminal"] = "nothing_to_do"
        ctx.turn["reason"] = str(a.get("reason") or "")
        return {"ok": True, "note": "这次不发言"}

    async def tool_members(self, ctx: ToolContext, a: dict) -> dict:
        g, bot_id, _ = self._ctx_group(ctx)
        grp = await self.get(g["group_id"])
        return {"group": grp["display_name"], "members": [{**{k: m[k] for k in ("bot_id", "name", "label", "is_main")}, "is_you": m["bot_id"] == bot_id}
                                                          for m in grp["members"]]}

    # ---------- 停止 ----------
    def stop(self, group_id: str) -> list[str]:
        """停掉所有成员这一轮；comm 里还没开轮的投递标 dropped，轮到它开轮时立刻取消（comm 没有撤销接口）。"""
        g = self._row(group_id)
        with self.db.write() as c:
            pend = c.execute("SELECT DISTINCT bot_id FROM group_deliveries WHERE group_id=? AND started_at IS NULL AND dropped=0", (group_id,)).fetchall()
            c.execute("UPDATE group_deliveries SET dropped=1 WHERE group_id=? AND started_at IS NULL", (group_id,))
        out = [r[0] for r in pend]
        for w in self.db.all("SELECT session_id, context FROM sessions WHERE kind='group_member' AND parent_id=?", (g["session_id"],)):
            bid = json.loads(w["context"] or "{}").get("bot_id")
            if self.app.agent.cancel(w["session_id"]) and bid not in out:
                out.append(bid)
        if not self.typing.get(group_id):
            self._finish_soon(g)
        return out

    # ---------- 多人输入中、整轮结束 ----------
    def _on_event(self, ev: dict) -> None:
        t, p = ev["event"], ev["payload"]
        if t not in (DELTA_MESSAGE_START, DELTA_TURN_DONE):
            return
        w = self._worker_of(p.get("session_id"))
        if not w:
            return
        gid, bid = w
        cur = self.typing.setdefault(gid, [])
        if t == DELTA_MESSAGE_START:
            if p.get("role") != "user" or p.get("origin") != "comm":
                return
            r = self.db.one(f"SELECT {jsonx.sql_meta('meta', '$.comm.delivery_id')} AS d FROM messages WHERE message_id=?", (p.get("message_id"),))
            did = r["d"] if r else None
            if did:
                d = self.db.one("SELECT dropped FROM group_deliveries WHERE delivery_id=?", (did,))
                with self.db.write() as c:
                    c.execute("UPDATE group_deliveries SET started_at=? WHERE delivery_id=?", (now(), did))
                if d and d["dropped"]:  # 停止之前排进 comm 的：开轮就取消，不算输入中
                    self.app.agent.cancel(p["session_id"])
                    return
            if bid in cur:
                return
            cur.append(bid)
        else:
            if bid not in cur:
                return
            cur.remove(bid)
        g = self.db.one("SELECT session_id FROM groups WHERE group_id=?", (gid,))
        if not g:
            return
        self._emit(TYPING, {"group_id": gid, "session_id": g["session_id"], "bot_ids": list(cur)})
        if t == DELTA_TURN_DONE and not cur and not self.db.one(
                "SELECT 1 AS x FROM group_deliveries WHERE group_id=? AND started_at IS NULL AND dropped=0 LIMIT 1", (gid,)):
            self.round.pop(gid, None)
            self.app.bus.emit(DELTA_TURN_DONE, {"session_id": g["session_id"], "status": p.get("status") or "done", "origin": "group"})

    def _emit(self, ev: str, payload: dict) -> None:
        self.app.bus.emit(ev, payload)  # 模块关着时 EventBus 按 owns events 不发


# ---------- 工具注册 ----------
def _in_group(app, ctx: ToolContext) -> bool:
    return enabled(app) and app.groups._worker_of(ctx.session_id) is not None


def register_tools(reg) -> None:
    S = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}  # noqa: E731
    STR = {"type": "string"}
    side = frozenset({"side"})  # 群内工作会话按 side_chat 拼提示，受众 side

    async def post(app, ctx, a):
        return await app.groups.tool_post(ctx, a)

    async def pass_(app, ctx, a):
        return await app.groups.tool_pass(ctx, a)

    async def members(app, ctx, a):
        return await app.groups.tool_members(ctx, a)

    reg.register(Tool("groups.post", "在群里发一条消息（群里只看得到用这个工具发的话）。text 是群里显示的原话；要叫另一个 Bot 接着做就在 text 里写 @它的名字。"
                      "同一条用户消息最多发几条有上限。reply_to 可选：要回应的群消息 id。",
                      S({"text": STR, "reply_to": STR}, ["text"]), post, audiences=side, available=_in_group, approval="never"))
    reg.register(Tool("groups.pass", "这次不在群里发言（跟你无关、别人已经说清楚、没有新东西）。调用后本轮结束。",
                      S({"reason": STR}), pass_, audiences=side, terminal=True, available=_in_group, approval="never"))
    reg.register(Tool("groups.members", "列出这个群的成员 Bot（名字、标签、是不是主 Bot、哪个是你）。", S({}), members, audiences=side, available=_in_group, approval="never"))


# ---------- RPC ----------
from ..base.rpc_base import WRAP_ORDER_GROUPS, Route, Wrap


async def with_bot_ids(app, r: dict) -> dict:
    """history 结果里每条消息带上 meta.bot_id（群聊里区分是哪个 bot 说的）。"""
    ids = [m["message_id"] for m in r.get("messages", [])]
    if ids:
        sql = f"SELECT message_id, {jsonx.sql_meta('meta', '$.bot_id')} AS b FROM messages WHERE message_id IN ({','.join('?' * len(ids))})"
        control_read = getattr(getattr(app, "db", None), "control_read", None)
        rows = await control_read(app.db.all, sql, ids) if callable(control_read) else app.db.all(sql, ids)
        bmap = {x["message_id"]: x["b"] for x in rows if x["b"]}
        for m in r["messages"]:
            if m["message_id"] in bmap:
                m["bot_id"] = bmap[m["message_id"]]
    return r


def gid_of(app, p: dict) -> str:
    """请求里的 group_id，没有就按 session_id 找群；找不到抛 KeyError。"""
    if p.get("group_id"):
        return str(p["group_id"])
    g = app.groups.by_session(str(p.get("session_id") or ""))
    if not g:
        raise KeyError("群聊不存在")
    return g["group_id"]


def routes(app, rpc) -> "list[Route]":
    """会话协作（暂缓）单元的例外：群聊经 RPC 调 bots / comm，所以这里仍收 rpc 对象（域模块里唯一的一个）。"""
    from ..base.rpc_base import RpcError, need

    app.groups.rpc = rpc

    def wrap(fn):  # 模块关着时 Rpc.call 按 owns rpc=["groups."] 先回 module_disabled
        async def call(p: dict, conn):
            try:
                return await fn(p or {})
            except GroupError as e:
                raise RpcError(e.code, str(e)) from None
        return call

    async def g_list(p):
        return {"groups": await app.groups.list(archived=bool(p.get("archived")))}

    async def g_get(p):
        return {"group": await app.groups.get(gid_of(app, p))}

    async def g_create(p):
        mids = p.get("member_bot_ids") or []
        nbs = p.get("new_bots") or []
        if not isinstance(mids, list) or not isinstance(nbs, list):
            raise RpcError("bad_request", "member_bot_ids / new_bots 是数组")
        return await app.groups.create(p.get("name") or "", mids, nbs)

    async def g_update(p):
        need(p, "group_id")
        return {"group": await app.groups.update(str(p["group_id"]), **{k: p[k] for k in ("name", "avatar") if k in p})}

    async def g_add(p):
        need(p, "group_id", "bot_ids")
        return {"group": await app.groups.add_members(str(p["group_id"]), list(p["bot_ids"]))}

    async def g_remove(p):
        need(p, "group_id", "bot_ids")
        return {"group": await app.groups.remove_members(str(p["group_id"]), list(p["bot_ids"]))}

    def g_archive(on: bool):
        async def f(p):
            need(p, "group_id")
            return {"group": await app.groups.set_archived(str(p["group_id"]), on)}
        return f

    async def g_stop(p):
        return {"stopped": app.groups.stop(gid_of(app, p))}

    async def g_history(p):
        g = app.groups._row(gid_of(app, p))
        inner_history = rpc.route("chat.history").fn  # 群聊自己的包裹（wraps）之前的那一层
        return await with_bot_ids(app, await inner_history({**{k: p[k] for k in ("limit", "before") if k in p}, "session_id": g["session_id"]}, None))

    return [
        Route("groups.list", wrap(g_list), owner="U22-collab", kind="read"),
        Route("groups.get", wrap(g_get), owner="U22-collab", kind="read"),
        Route("groups.create", wrap(g_create), owner="U22-collab", kind="write"),
        Route("groups.update", wrap(g_update), owner="U22-collab", kind="write"),
        Route("groups.add_members", wrap(g_add), owner="U22-collab", kind="write"),
        Route("groups.remove_members", wrap(g_remove), owner="U22-collab", kind="write"),
        Route("groups.archive", wrap(g_archive(True)), owner="U22-collab", kind="write"),
        Route("groups.unarchive", wrap(g_archive(False)), owner="U22-collab", kind="write"),
        Route("groups.stop", wrap(g_stop), owner="U22-collab", kind="write", audience="internal"),
        Route("groups.history", wrap(g_history), owner="U22-collab", kind="read", audience="internal"),
    ]


def wraps(app) -> "list[Wrap]":
    from ..guard import safety
    from ..base.rpc_base import RpcError
    from ..chat.user_input import check_chat_text

    # 群会话复用 chat.stream / chat.cancel / chat.history（collab.md §3.5）：按会话 kind=group 转给群聊
    def is_group(sid) -> bool:
        return bool(sid) and bool(app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=? AND kind='group'", (sid,)))

    async def chat_stream(inner_stream, p: dict, conn):
        sid = p.get("session_id")
        if p.get("side") or not is_group(sid):
            return await inner_stream(p, conn)
        if not enabled(app):
            raise RpcError("module_disabled", "功能模块 groups 已关闭")
        items = p.get("items")
        if items is not None:
            if not isinstance(items, list) or any(x.get("type") != "text" for x in items if isinstance(x, dict)):
                raise RpcError("bad_request", "群聊里不能发附件")
            text = "\n".join(str(x.get("text") or "") for x in items if isinstance(x, dict)).strip("\n")
        else:
            text = str(p.get("text") or "")
        check_chat_text(text)
        if not text.strip():
            raise RpcError("bad_request", "缺少参数：text")
        if p.get("reply_to"):
            raise RpcError("bad_request", "群聊里不支持引用")
        if text.strip().startswith("/") and text.strip().split()[0].lower() in SLASH:  # 只拦真命令名（agent.SLASH）；/路径、「/ 和 \\」之类原样给模型
            raise RpcError("bad_request", "群聊里不支持斜杠命令")
        try:
            return await app.groups.user_message(str(sid), text, safety.client_tz(p.get("client_tz")))
        except GroupError as e:
            raise RpcError(e.code, str(e)) from None

    async def chat_cancel(inner_cancel, p: dict, conn):
        if is_group(p.get("session_id")) and enabled(app):
            app.groups.stop(gid_of(app, {"session_id": p["session_id"]}))
            return {}
        return await inner_cancel(p, conn)

    async def chat_history(inner_history, p: dict, conn):
        r = await inner_history(p, conn)
        return await with_bot_ids(app, r) if is_group(p.get("session_id")) else r

    return [Wrap("chat.stream", chat_stream, owner="U22-collab", order=WRAP_ORDER_GROUPS),
            Wrap("chat.cancel", chat_cancel, owner="U22-collab", order=WRAP_ORDER_GROUPS),
            Wrap("chat.history", chat_history, owner="U22-collab", order=WRAP_ORDER_GROUPS)]
