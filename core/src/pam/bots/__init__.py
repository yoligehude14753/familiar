# 多 Bot（可选模块 bots，docs/design/collab.md §3.2）：bots 表、bots/<bot_id>/ 人设文件、每个 Bot 的主会话、bots.* RPC。
# 用法：app.bots = Bots(app)；rpc.py 的 DOMAINS 调 routes(app) 登记；agent 拼提示时 app.bots.bot_of_session(sid) 取当前会话的 Bot。
# 开关只问 app.modules.enabled("bots")（docs/design/modules.md）：bots.* RPC、bots.updated 事件由注册表 owns 统一拦。主 Bot 固定 bot_main、会话 main，名字现取 IDENTITY.md，不能删、不能归档。
from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from ..base import oscompat
from ..store.db import dumps, new_id, now
from ..store.events import SESSIONS_UPDATED
from ..store.workspace import identity_fields

if TYPE_CHECKING:
    from ..app import App

MODULE = "bots"
MAIN_BOT = "bot_main"
MAIN_NAME_PLACEHOLDER = f"\x00{MAIN_BOT}"  # 主 Bot 在 bots.name 唯一列里的占位：带 NUL，用户起不出这个名字，不会撞；显示时现取 IDENTITY.md
MAIN_SESSION = "main"
NAME_MAX = 40
PERSONA = ("IDENTITY.md", "SOUL.md", "MEMORY.md")  # 每个 Bot 自己的；USER.md 共用
EVENT = "bots.updated"


def _templates(lang: str, name: str, purpose: str) -> dict[str, str]:
    if lang == "en":
        return {
            "IDENTITY.md": f"# IDENTITY\n\nName: {name}\nDescription: {purpose}\n",
            "SOUL.md": "# SOUL\n\n## Personality\n\n## How you talk\n- Direct, short sentences.\n\n## User-set\n",
            "MEMORY.md": "# MEMORY\n\n## Recent\n\n## Preferences\n\n## Long-term facts\n\n## In progress\n\n## Boundaries\n",
        }
    return {
        "IDENTITY.md": f"# IDENTITY\n\n名字：{name}\n描述：{purpose}\n",
        "SOUL.md": "# SOUL\n\n## 性格\n\n## 说话方式\n- 直接，短句。\n\n## 用户定下的\n",
        "MEMORY.md": "# MEMORY\n\n## 近况\n\n## 偏好\n\n## 长期事实\n\n## 进行中\n\n## 边界\n",
    }


def clean_name(name) -> str:
    n = " ".join(str(name or "").split())
    if not n:
        raise ValueError("Bot 名字不能为空")
    if len(n) > NAME_MAX:
        raise ValueError(f"Bot 名字最多 {NAME_MAX} 字")
    if any(ord(ch) < 32 for ch in n):
        raise ValueError("Bot 名字不能带控制字符")  # 主 Bot 的占位名带 NUL（MAIN_NAME_PLACEHOLDER），不许用户起出同样的名字
    return n


class NameTaken(ValueError):
    pass


class MainBot(ValueError):
    pass


class Bots:
    def __init__(self, app: "App"):
        self.app = app
        self.db = app.db

    # ---------- 主 Bot ----------
    def main_name(self) -> str:
        return self.app.persona.identity()["name"]

    def ensure_main(self) -> None:
        """主 Bot 那一行（名字列只占位，读取时现取 IDENTITY.md）。"""
        if not self.db.one("SELECT 1 AS x FROM bots WHERE bot_id=?", (MAIN_BOT,)):
            with self.db.write() as c:
                c.execute("INSERT OR IGNORE INTO bots(bot_id,name,is_main,session_id,created_at) VALUES(?,?,1,?,?)",
                          (MAIN_BOT, MAIN_NAME_PLACEHOLDER, MAIN_SESSION, 0))

    # ---------- 读 ----------
    @staticmethod
    def _main_row() -> dict:
        return {"bot_id": MAIN_BOT, "name": MAIN_NAME_PLACEHOLDER, "avatar": "", "label": "", "model": None, "tools": "[]", "is_main": 1, "session_id": MAIN_SESSION,
                "created_at": 0, "archived": 0}

    def _peek(self, bot_id: str) -> dict:
        r = self.db.one("SELECT * FROM bots WHERE bot_id=?", (bot_id,)) or (self._main_row() if bot_id == MAIN_BOT else None)
        if not r:
            raise KeyError("Bot 不存在")
        return r

    def _row(self, bot_id: str) -> dict:
        self.ensure_main()
        return self._peek(bot_id)

    def out(self, r: dict) -> dict:
        main = bool(r["is_main"])
        ident = self.app.persona.identity() if main else identity_fields(self.app.ws.read(f"bots/{r['bot_id']}/IDENTITY.md"))
        return {"bot_id": r["bot_id"], "name": self.main_name() if main else r["name"], "avatar": r["avatar"] or "", "label": r["label"] or "",
                "model": r["model"], "tools": json.loads(r["tools"] or "[]"), "purpose": ident.get("description") or "",
                "is_main": main, "archived": bool(r["archived"]), "session_id": r["session_id"], "created_at": int((r["created_at"] or 0) * 1000)}

    def get(self, bot_id: str) -> dict:
        return self.out(self._peek(bot_id))

    def list(self, include_archived: bool = False) -> list[dict]:
        rows = self.db.all("SELECT * FROM bots" + ("" if include_archived else " WHERE archived=0") + " ORDER BY is_main DESC, created_at, rowid")
        if not any(r["is_main"] for r in rows):
            rows.insert(0, self._main_row())
        return [self.out(r) for r in rows]

    def by_name(self, name: str) -> dict | None:
        """名字（去首尾空白、忽略大小写）对上的 Bot，含主 Bot 和已归档的。"""
        n = " ".join(str(name or "").split()).casefold()
        for b in self.list(include_archived=True):
            if b["name"].casefold() == n:
                return b
        return None

    def bot_of_session(self, sid: str) -> dict | None:
        """会话属于哪个非主 Bot（主会话或群内工作会话的 context.bot_id）；主 Bot、普通会话、模块关着时返回 None（拼提示不变）。"""
        if not self.app.modules.enabled(MODULE):
            return None
        s = self.db.one("SELECT context FROM sessions WHERE session_id=?", (sid,))
        bid = (json.loads(s["context"] or "{}") or {}).get("bot_id") if s else None
        if not bid or bid == MAIN_BOT:
            return None
        r = self.db.one("SELECT * FROM bots WHERE bot_id=?", (bid,))
        return r

    def persona_rel(self, sid: str | None, name: str) -> str:
        """常驻人设文件按会话取路径：非主 Bot 的 IDENTITY / SOUL / MEMORY 在 bots/<bot_id>/，其余（USER.md 等）不变。"""
        if not sid or name not in PERSONA:
            return name
        r = self.bot_of_session(sid)
        return f"bots/{r['bot_id']}/{name}" if r else name

    # ---------- 写 ----------
    @staticmethod
    def _refused(res, what: str) -> "Exception":
        """人设正文没写下去：库里的那一行也不能留（元数据和正文必须说的是同一个 Bot）。"""
        from ..base.rpc_base import RpcError

        busy = res.outcome == "replaced"  # 数据正被整份替换：这一笔根本没法基于当前内容算，稍后再来
        return RpcError("busy" if busy else "conflict",
                        f"{what}没写下去（{res.outcome}）：{'正在整理数据，稍后再试' if busy else '刚被改过，请再试一次'}")

    def create(self, name, purpose: str = "", avatar: str = "", label: str = "", model: str | None = None) -> dict:
        n = clean_name(name)
        if self.by_name(n):
            raise NameTaken("已经有叫这个名字的 Bot 了")
        bid = new_id("bot")
        purpose = " ".join(str(purpose or "").split())[:200]
        from ..mem import memory_commit as mc

        res = mc.commit(self.app, mc.Change(why=f"bots create {bid}", msg=f"bots: create {bid}",
                                            files=[mc.FileIntent(f"bots/{bid}/{fname}", after=text)
                                                   for fname, text in _templates(self.app.ws.lang, n, purpose).items()]))
        if not res.ok:  # 人设文件没落盘：不建会话、不写 bots 行，别留一个没有正文的 Bot
            raise self._refused(res, f"Bot {n} 的人设文件")
        mc.record(self.app, res, f"bots: create {bid}")
        sid = self.app.session_store.new_session("main", title=n, context={"bot_id": bid})
        try:
            with self.db.write() as c:
                c.execute("INSERT INTO bots(bot_id,name,avatar,label,model,session_id,created_at) VALUES(?,?,?,?,?,?,?)",
                          (bid, n, str(avatar or ""), str(label or ""), model or None, sid, now()))
        except Exception:
            self._purge(bid, sid)
            raise
        self._emit(bid, "created")
        return self.get(bid)

    def update(self, bot_id: str, **f) -> dict:
        r = self._row(bot_id)
        sets: dict = {}
        if r["is_main"] and ("name" in f or "purpose" in f):
            raise ValueError("主 Bot 的名字和描述在记忆页的 IDENTITY 里改")
        if "name" in f:
            n = clean_name(f["name"])
            other = self.by_name(n)
            if other and other["bot_id"] != bot_id:
                raise NameTaken("已经有叫这个名字的 Bot 了")
            sets["name"] = n
        for k in ("avatar", "label"):
            if k in f:
                sets[k] = str(f[k] or "")
        if "model" in f:
            sets["model"] = str(f["model"]).strip() or None if f["model"] else None
        if "tools" in f:
            tools = f["tools"] or []
            if not isinstance(tools, list) or not all(isinstance(x, str) for x in tools):
                raise ValueError("tools 是命名空间字符串数组")
            sets["tools"] = dumps(sorted({x.strip().lower() for x in tools if x.strip()}))
        rewrite = not r["is_main"] and ("name" in sets or "purpose" in f)
        if rewrite:  # 先写正文：写不下去就整笔不落，库里的名字 / 会话标题和页里的名字不会分家
            self._rewrite_identity(bot_id, sets.get("name"), f.get("purpose"))
        if sets:
            with self.db.write() as c:
                c.execute(f"UPDATE bots SET {', '.join(f'{k}=?' for k in sets)} WHERE bot_id=?", (*sets.values(), bot_id))
            if rewrite and "name" in sets and r["session_id"]:
                with self.db.write() as c:
                    c.execute("UPDATE sessions SET title=? WHERE session_id=?", (sets["name"], r["session_id"]))
                self.app.bus.emit(SESSIONS_UPDATED, {"session_id": r["session_id"], "change": "renamed"})
        self._emit(bot_id, "updated")
        return self.get(bot_id)

    def _rewrite_identity(self, bot_id: str, name: str | None, purpose) -> None:
        rel = f"bots/{bot_id}/IDENTITY.md"

        def edit(text: str) -> str:
            en = self.app.ws.lang == "en"
            for val, labels, label in ((name, ("名字", "Name"), "Name" if en else "名字"),
                                       (None if purpose is None else " ".join(str(purpose).split())[:200], ("描述", "Description"), "Description" if en else "描述")):
                if val is None:
                    continue
                pat = re.compile(rf"^(?:{'|'.join(labels)})[ \t]*[：:].*$", re.M)
                line = f"{label}{': ' if en else '：'}{val}"  # 用函数当替换：描述是用户随便写的，带反斜杠（C:\\users、\\1）当模板会报 bad escape、而 DB 那行已经改了，两边就不一致
                text = pat.sub(lambda _m, line=line: line, text, count=1) if pat.search(text) else text.rstrip("\n") + "\n" + line + "\n"
            return text

        from ..mem import memory_commit as mc

        res = mc.commit(self.app, mc.Change(why=f"bots identity {bot_id}", msg=f"bots: update {bot_id}",
                                            files=[mc.FileIntent(rel, transform=edit)]))
        if not res.ok:  # IDENTITY.md 没改成：不动库里的名字和会话标题（调用方已把这次改动排在这一步之后）
            raise self._refused(res, f"Bot {bot_id} 的 IDENTITY")
        mc.record(self.app, res, f"bots: update {bot_id}")

    def set_archived(self, bot_id: str, archived: bool) -> dict:
        r = self._row(bot_id)
        if r["is_main"]:
            raise MainBot("主 Bot 不能归档")
        with self.db.write() as c:
            c.execute("UPDATE bots SET archived=? WHERE bot_id=?", (int(archived), bot_id))
            if r["session_id"]:
                c.execute("UPDATE sessions SET archived=?, archived_at=? WHERE session_id=?", (int(archived), now() if archived else None, r["session_id"]))
        self._emit(bot_id, "archived" if archived else "unarchived")
        return self.get(bot_id)

    def delete(self, bot_id: str) -> None:
        """只给建群回滚用：没有任何消息、不在任何群里的 Bot 才能删。"""
        r = self._row(bot_id)
        if r["is_main"]:
            raise MainBot("主 Bot 不能删")
        if self.db.one("SELECT 1 AS x FROM group_members WHERE bot_id=? LIMIT 1", (bot_id,)):
            raise ValueError("这个 Bot 在群里，不能删")
        used = self.db.one("SELECT 1 AS x FROM messages m JOIN sessions s ON s.session_id=m.session_id"
                           " WHERE json_extract(s.context,'$.bot_id')=? LIMIT 1", (bot_id,))
        if used:
            raise ValueError("这个 Bot 已经有聊天记录，只能归档")
        self._purge(bot_id, r["session_id"])
        self._emit(bot_id, "deleted")

    def _purge(self, bot_id: str, sid: str | None) -> None:
        with self.db.write() as c:
            c.execute("DELETE FROM bots WHERE bot_id=?", (bot_id,))
        if sid:
            self.app.session_store.delete_session(sid)
        d = self.app.ws.path(f"bots/{bot_id}")
        if d.exists():
            # 删掉的这几个文件连同它们原来的路径一起交出去（removed=）：这一版是「这几个文件不存在」，回退到前一版能整目录拿回来。
            # 修复前是整库 `git add -A` 读盘：别的写者这时落盘的内容会被一起 stage 进「bots: delete」，那一笔自己就成了「没有改动」。
            rels = sorted(p.relative_to(self.app.ws.root).as_posix() for p in d.rglob("*") if p.is_file())
            oscompat.rmtree(d)
            if rels:
                self.app.ws.commit(f"bots: delete {bot_id}", removed=rels).result()

    def _emit(self, bot_id: str, change: str) -> None:
        self.app.bus.emit(EVENT, {"bot_id": bot_id, "change": change})  # 模块关着时 EventBus 按 owns events 不发


from ..base.rpc_base import WRAP_ORDER_BOTS, Route, Wrap


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError, need

    def wrap(fn):  # 模块关着时 Rpc.call 按 owns rpc=["bots."] 先回 module_disabled
        async def call(p: dict, conn):
            try:
                return fn(p or {})
            except NameTaken as e:
                raise RpcError("name_taken", str(e)) from None
            except MainBot as e:
                raise RpcError("main_bot", str(e)) from None
        return call

    def _create(p):
        need(p, "name")
        return {"bot": app.bots.create(p["name"], purpose=p.get("purpose") or "", avatar=p.get("avatar") or "",
                                       label=p.get("label") or "", model=p.get("model") or None)}

    def _update(p):
        need(p, "bot_id")
        f = {k: p[k] for k in ("name", "avatar", "label", "model", "tools", "purpose") if k in p}
        return {"bot": app.bots.update(str(p["bot_id"]), **f)}

    def _archive(on: bool):
        def f(p):
            need(p, "bot_id")
            return {"bot": app.bots.set_archived(str(p["bot_id"]), on)}
        return f

    def _delete(p):
        need(p, "bot_id")
        app.bots.delete(str(p["bot_id"]))
        return {}

    return [
        Route("bots.list", wrap(lambda p: {"bots": app.bots.list(include_archived=bool(p.get("include_archived")))}), owner="U22-collab", kind="read"),
        Route("bots.create", wrap(_create), owner="U22-collab", kind="write"),
        Route("bots.update", wrap(_update), owner="U22-collab", kind="write"),
        Route("bots.archive", wrap(_archive(True)), owner="U22-collab", kind="write"),
        Route("bots.unarchive", wrap(_archive(False)), owner="U22-collab", kind="write"),
        Route("bots.delete", wrap(_delete), owner="U22-collab", kind="write", audience="internal"),
    ]


def wraps(app) -> "list[Wrap]":
    from ..base.rpc_base import RpcError

    # Bot 主会话里的单聊：bots 关着时不让发（数据留着，入口已隐藏）
    async def chat_stream(inner, p: dict, conn):
        sid = p.get("session_id")
        if sid and not p.get("side") and not app.modules.enabled(MODULE):
            s = app.db.one("SELECT kind, context FROM sessions WHERE session_id=?", (sid,))
            if s and s["kind"] == "main" and (json.loads(s["context"] or "{}") or {}).get("bot_id"):
                raise RpcError("module_disabled", "功能模块 bots 已关闭")
        return await inner(p, conn)

    return [Wrap("chat.stream", chat_stream, owner="U22-collab", order=WRAP_ORDER_BOTS)]
