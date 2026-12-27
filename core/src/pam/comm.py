# 跨会话通信 session_comm（docs/design/collab.md §2）：唯一投递函数 deliver()、RPC comm.*、模型工具 comm.list_sessions / send / read。
# 投递先落 comm_deliveries（client_msg_id 去重），接收方空闲就开一轮（同用户发消息，origin="comm"），在忙就排队，回合结束按 created_at 依次处理。
# 用法：app.comm.deliver(from_sid, to_sid, text, meta)。模块开关（docs/design/modules.md）：comm.* RPC、comm.* 工具、提示块 comm.inbound
# 都登记在 modules/REGISTRY.toml 的 owns 里由 Core 统一拦；代码里只在 owns 管不到的进程内入口（deliver() 被直接调用、回合结束后处理排队）问 app.modules.enabled。
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import TYPE_CHECKING, Any

from .base import design, locale as i18n
from .store.db import dumps, new_id, now
from .store.events import DELTA_TURN_DONE
from .modules import EVENT as MODULES_UPDATED
from .base.rpc_base import Route

if TYPE_CHECKING:
    from .app import App
    from .base.tool_api import ToolContext

log = logging.getLogger("pam.comm")
MODULE_ID = "session_comm"
OPEN_KINDS = ("main", "side", "feed", "idea", "goal")  # 任意会话都能发进来（§2.2）
ADDRESSABLE = (*OPEN_KINDS, "subagent")  # comm.list_sessions / 地址解析认的会话
SLUG_MAX = 24
WINDOW_S = 60.0
_PUNCT = re.compile(r"[^\w\s-]+", re.UNICODE)
_SURR = re.compile(r"hsurr:[A-Za-z0-9_\-]+")  # 凭据替身（§2.3：不能带出原会话）

PREFIX = {"zh": "来自 {title}（{address}）：", "en": "From {title} ({address}):"}
IDLE_TEXT = {"zh": "{title}（{address}）已完成，现在空闲。", "en": "{title} ({address}) has finished and is now idle."}
MAIN_TITLE = {"zh": "主要聊天", "en": "Main chat"}


class CommError(Exception):
    """投递失败：code 即 RPC 错误码 / 工具结果里的 error。candidates 只在 ambiguous 时有。"""

    def __init__(self, code: str, message: str, candidates: list[dict] | None = None):
        super().__init__(message)
        self.code = code
        self.candidates = candidates or []

    def as_result(self) -> dict:
        return {"error": self.code, "message": str(self), **({"candidates": self.candidates} if self.candidates else {})}


def pol() -> design.Policy:
    return design.policy("comm")


def slug(title: str) -> str:
    """会话标题的短 slug：中文保留、去标点、空白换成 -、最多 24 字（§2.5）。"""
    s = _PUNCT.sub("", (title or "").replace("_", " ")).strip().lower()
    s = re.sub(r"\s+", "-", s)
    return s[:SLUG_MAX].strip("-")


def _meta(row: dict) -> dict:
    try:
        return json.loads(row.get("meta") or "{}") or {}
    except (TypeError, ValueError):
        return {}


def _scrub_meta(scope, meta: dict) -> dict:
    """把 comm 元数据里可能带用户原文的字段按当前策略清一遍（summary / comm.*）。"""
    out = dict(meta) if isinstance(meta, dict) else {}
    if isinstance(out.get("summary"), str):
        out["summary"] = scope.sanitize_text(out["summary"])
    if isinstance(out.get("comm"), dict):
        out["comm"] = scope.scrub_value(out["comm"])
    return out


class Comm:
    def __init__(self, app: "App"):
        self.app = app
        self.db = app.db
        self._bg: set[asyncio.Future] = set()  # 开轮 / 回合后续处理的任务（保留引用）
        app.bus.observe(self._on_event)

    # ---------- 会话与地址（§2.5） ----------
    def _lang(self) -> str:
        return i18n.effective(self.app)

    def _session(self, sid: str) -> dict | None:
        s = self.db.one("SELECT * FROM sessions WHERE session_id=?", (sid,))
        if s:
            s["context"] = json.loads(s["context"] or "{}")
        return s

    def title_of(self, s: dict) -> str:
        if s["session_id"] == "main" or (s["kind"] == "main" and not s.get("title")):
            return MAIN_TITLE.get(self._lang(), MAIN_TITLE["zh"])
        return s.get("title") or s["session_id"]

    def addresses(self) -> dict[str, str]:
        """session_id -> address。主聊天固定 main（带 bot 的主会话 main@<bot>）；重名加 # + session_id 末 4 位；标题为空用 kind。"""
        rows = self.db.all(f"SELECT session_id, kind, title, context FROM sessions WHERE kind IN ({','.join('?' * len(ADDRESSABLE))})"
                           " ORDER BY created_at", ADDRESSABLE)
        base: dict[str, str] = {}
        for r in rows:
            ctx = json.loads(r["context"] or "{}")
            if r["kind"] == "main":
                bot = ctx.get("bot_name") or ctx.get("bot_id")
                base[r["session_id"]] = "main" if r["session_id"] == "main" or not bot else f"main@{slug(str(bot)) or bot}"
            else:
                base[r["session_id"]] = slug(r["title"] or "") or r["kind"]
        count: dict[str, int] = {}
        for a in base.values():
            count[a] = count.get(a, 0) + 1
        return {sid: (a if count[a] == 1 and a != "parent" else f"{a}#{sid[-4:]}") for sid, a in base.items()}

    def address_of(self, sid: str) -> str:
        return self.addresses().get(sid, sid)

    def resolve(self, to: str, from_sid: str) -> str:
        """to = address / session_id / parent -> session_id。找不到 not_found，多个 ambiguous（带候选）。"""
        to = str(to or "").strip()
        if not to:
            raise CommError("bad_request", "缺少 to")
        if to == "parent":
            s = self._session(from_sid)
            if not s or not s.get("parent_id"):
                raise CommError("not_found", "这个会话没有父会话")
            return s["parent_id"]
        if self._session(to):
            return to
        addrs = self.addresses()
        exact = [sid for sid, a in addrs.items() if a == to]
        if len(exact) == 1:
            return exact[0]
        want = slug(to)
        hits = [sid for sid, a in addrs.items() if a.split("#", 1)[0] == want] if want else []
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            cands = [{"address": addrs[s], "session_id": s, "title": self.title_of(self._session(s) or {"session_id": s, "kind": ""})} for s in hits]
            raise CommError("ambiguous", f"{to} 对应 {len(hits)} 个会话，用 address 或 session_id 指定", cands)
        raise CommError("not_found", f"没有叫 {to} 的会话")

    # ---------- 允许 / 拒绝（§2.2） ----------
    def check_pair(self, src: dict, dst: dict) -> None:
        if dst["session_id"] == src["session_id"]:
            raise CommError("bad_request", "不能发给自己")
        if dst.get("archived"):
            raise CommError("session_archived", "对方会话已归档")
        k = dst["kind"]
        if k in OPEN_KINDS:
            return
        if k == "subagent":
            par = dst.get("parent_id")
            if src["session_id"] == par or (src["kind"] == "subagent" and par and src.get("parent_id") == par):
                return
            raise CommError("not_allowed", "子 agent 只收父会话和同一父会话下兄弟的消息")
        if k == "group":
            raise CommError("use_groups_post", "群聊用 groups.post，不走 comm")
        if k == "group_member" and src["session_id"] == dst.get("parent_id"):
            return  # 群内工作会话只收所在群的投递（groups 模块经 comm.deliver 送进来，§3.4）
        raise CommError("not_allowed", f"不能给 {k} 会话发消息")

    def _hop_of_turn(self, sid: str, input_id: str | None = None) -> int:
        """触发 sid 当前这一轮的入站消息的 hop（用户发的为 0）。给了 input_id 就看那条；否则取最近一条不隐藏或来自 comm 的用户消息。"""
        if input_id:
            r = self.db.one("SELECT meta FROM messages WHERE message_id=?", (input_id,))
            rows = [r] if r else []
        else:
            rows = self.db.all("SELECT meta FROM messages WHERE session_id=? AND role='user' ORDER BY created_at DESC, rowid DESC LIMIT 20", (sid,))
        for r in rows:
            m = _meta(r)
            if m.get("comm"):
                return int(m["comm"].get("hop") or 0)
            if not m.get("hidden"):
                return 0
        return 0

    # ---------- 投递（§2.4） ----------
    def _row(self, did: str) -> dict:
        return self.db.one("SELECT * FROM comm_deliveries WHERE delivery_id=?", (did,)) or {}

    @staticmethod
    def result(row: dict) -> dict:
        """一条 delivery 给调用方的结果：成功 {status, message_id, delivery_id}；失败抛 CommError（同一 client_msg_id 重放结果相同）。"""
        if row["status"] == "failed":
            code, _, msg = (row.get("error") or "failed").partition(":")
            raise CommError(code, msg.strip() or code)
        return {"status": row["status"], "message_id": row["message_id"], "delivery_id": row["delivery_id"]}

    def _fail(self, did: str, cmid: str, src: str, dst: str, hop: int, e: CommError) -> None:
        """永久性失败写一条 failed（同 id 重放返回同一个错误）；限速、ambiguous、参数错不落库，调用方可以稍后重试。"""
        with self.db.write() as c:
            c.execute("INSERT OR IGNORE INTO comm_deliveries(delivery_id,from_session,to_session,message_id,client_msg_id,hop,status,created_at,error,origin)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?)", (did, src, dst, None, cmid, hop, "failed", now(), f"{e.code}: {e}", "comm"))

    def deliver(self, from_session: str, to_session: str, text: str, meta: dict | None = None) -> dict:
        """唯一投递函数。meta：summary? / from_bot? / hop? / client_msg_id? / notify_when_idle? / origin?（comm|workflow_done）/ hidden?。
        返回 {status: delivered|queued, message_id, delivery_id}；失败抛 CommError（code 见 CONTRACT「跨会话通信」）。"""
        if not self.app.modules.enabled(MODULE_ID):  # 进程内直接调 deliver()（不经 RPC）也要拦
            raise CommError("module_disabled", "跨会话通信没开")
        meta = dict(meta or {})
        did = new_id("dlv")
        cmid = str(meta.get("client_msg_id") or did)
        old = self.db.one("SELECT * FROM comm_deliveries WHERE client_msg_id=?", (cmid,))
        if old:
            return self.result(old)  # 工具重试、断线重放：同一条，不重复写消息
        text = str(text or "").strip()
        if not text:
            raise CommError("bad_request", "缺少 text")
        from .mem import privacy_scope

        scope = privacy_scope.load(self.app)  # 跨会话投递的单一隐私输入边界：策略不可读直接抛出（fail closed），不落库
        text = scope.sanitize_text(text)
        if not text.strip():
            raise CommError("bad_request", "内容命中已遗忘或屏蔽规则")  # 全部被屏蔽/遗忘：不写 comm_deliveries、不开轮
        if meta.get("summary"):
            meta["summary"] = scope.sanitize_text(str(meta["summary"]))
        if isinstance(meta.get("comm"), dict):
            meta["comm"] = scope.scrub_value(meta["comm"])
        src = self._session(str(from_session or ""))
        if not src:
            raise CommError("bad_request", "发送方会话不存在")
        hop = int(meta["hop"]) if meta.get("hop") is not None else self._hop_of_turn(src["session_id"]) + 1
        dst = self._session(str(to_session or ""))
        try:
            if not dst:
                raise CommError("not_found", "对方会话不存在")
            self.check_pair(src, dst)
            if hop > int(pol().get("max_hop", 4)):
                raise CommError("hop_limit", f"转发层数 {hop} 超过上限 {pol().get('max_hop', 4)}")
        except CommError as e:
            if e.code != "bad_request":
                self._fail(did, cmid, src["session_id"], str(to_session or ""), hop, e)
            raise
        n = self.db.one("SELECT COUNT(*) AS n FROM comm_deliveries WHERE from_session=? AND to_session=? AND status<>'failed' AND created_at>?",
                        (src["session_id"], dst["session_id"], now() - WINDOW_S))["n"]
        if n >= int(pol().get("max_per_minute", 6)):
            raise CommError("rate_limited", f"60 秒内已给这个会话发了 {n} 条")
        info = {"delivery_id": did, "from_session": src["session_id"], "from_title": self.title_of(src),
                "from_address": self.address_of(src["session_id"]), "hop": hop,
                **({"from_bot": meta["from_bot"]} if meta.get("from_bot") else {}),
                **({"summary": str(meta["summary"])[:200]} if meta.get("summary") else {})}
        info = scope.scrub_value(info)  # 标题 / 地址 / 摘要也是用户内容，不能把遗忘或屏蔽词带进库里
        origin = "workflow_done" if meta.get("origin") == "workflow_done" else "comm"
        self._enqueue(did, cmid, src["session_id"], dst["session_id"], text, info, hop, origin, bool(meta.get("hidden")))
        if meta.get("notify_when_idle"):
            with self.db.write() as c:
                c.execute("INSERT INTO comm_idle_subs(sub_id,watcher,target,delivery_id,hop,created_at) VALUES(?,?,?,?,?,?)",
                          (new_id("cis"), src["session_id"], dst["session_id"], did, hop, now()))
        self.pump(dst["session_id"])
        return self.result(self._row(did))

    def _enqueue(self, did: str, cmid: str, src: str, dst: str, text: str, info: dict, hop: int, origin: str, hidden: bool) -> None:
        mid = new_id("msg")
        with self.db.write() as c:
            c.execute("INSERT INTO comm_deliveries(delivery_id,from_session,to_session,message_id,client_msg_id,hop,status,created_at,text,meta,origin)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (did, src, dst, mid, cmid, hop, "queued", now(), text, dumps({"comm": info, **({"hidden": True} if hidden else {})}), origin))

    # ---------- 开轮 / 排队 ----------
    def pump(self, sid: str) -> str | None:
        """sid 空闲就把它最早的一条排队消息开轮（同用户发消息）；返回开轮的 delivery_id。在忙什么也不做，回合结束时再来。"""
        ag = self.app.agent
        if ag.busy(sid) or (ag.app.session_store.archived(sid) and self._session(sid)):  # 已归档：排着的留着，不往里起回合（T-154）；已删的照旧往下记失败
            return None
        row = self.db.one("SELECT * FROM comm_deliveries WHERE to_session=? AND status='queued' ORDER BY created_at, rowid LIMIT 1", (sid,))
        if not row:
            return None
        dst = self._session(sid)
        err = None if dst else CommError("not_found", "对方会话已删除")
        if err:
            with self.db.write() as c:
                c.execute("UPDATE comm_deliveries SET status='failed', error=? WHERE delivery_id=?", (f"{err.code}: {err}", row["delivery_id"]))
            return self.pump(sid)
        meta = _meta(row)
        from .mem import privacy_scope

        scope = privacy_scope.load(self.app)  # 排队之后规则可能变了：转成回合输入前按当前策略再洗一遍（fail closed）
        meta = _scrub_meta(scope, meta)
        text = scope.sanitize_text(row["text"] or "")
        if not text.strip():
            with self.db.write() as c:
                c.execute("UPDATE comm_deliveries SET status='failed', error='forgotten', text='', meta=? WHERE delivery_id=?",
                          (dumps(meta), row["delivery_id"]))
            return self.pump(sid)  # 这条永久失败，继续看下一条排队消息
        with self.db.write() as c:
            c.execute("UPDATE comm_deliveries SET status='delivered', delivered_at=?, text=?, meta=? WHERE delivery_id=?",
                      (now(), text, dumps(meta), row["delivery_id"]))
        role = "subagent" if dst["kind"] == "subagent" else "chat"
        # 工作流做完经这里交回（client_msg_id = run_id）：谁派的跟谁（workflows.dispatch_tier），不固定按交办
        wf = getattr(self.app, "workflows", None)
        tier = wf.dispatch_tier(row["client_msg_id"]) if row["origin"] == "workflow_done" and wf is not None and row.get("client_msg_id") else None
        t = asyncio.ensure_future(ag.queue.submit(text, session_id=sid, origin=row["origin"] or "comm", input_message_id=row["message_id"],
                                              input_meta=meta, hidden_input=bool(meta.get("hidden")), role=role, tier=tier))
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)
        return row["delivery_id"]

    def resume(self) -> list[str]:
        """启动时（pam serve 事件循环起来后）和模块被打开时：上次留下的 queued 投递，接收方空闲的立刻开轮，在忙的等它这轮结束。
        每个接收方只开最早的一条，其余照旧按 created_at 排在后面。模块关着时不扫。返回开了轮的 delivery_id。"""
        if not self.app.modules.enabled(MODULE_ID):
            return []
        rows = self.db.all("SELECT to_session, MIN(created_at) AS t FROM comm_deliveries WHERE status='queued' GROUP BY to_session ORDER BY t")
        out = []
        for r in rows:
            try:
                did = self.pump(r["to_session"])
            except Exception:  # 一个会话出错不挡别的
                log.exception("comm resume %s", r["to_session"])
                continue
            if did:
                out.append(did)
        if out:
            log.info("跨会话通信：启动时投出 %s 条排队消息", len(out))
        return out

    def _on_event(self, ev: dict) -> None:
        if ev["event"] == MODULES_UPDATED and MODULE_ID in ((ev.get("payload") or {}).get("changed") or []):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return
            self.resume()  # 模块刚打开：扫一次排队的（刚关掉时 resume 自己会跳过）
            return
        if ev["event"] != DELTA_TURN_DONE:
            return
        sid = (ev.get("payload") or {}).get("session_id")
        if not sid:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        t = asyncio.ensure_future(self._after_turn(sid))
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    async def _after_turn(self, sid: str) -> None:
        """回合结束：让 run_turn 收尾时起的 handoff / todo 续跑先占住会话，之后还空闲才处理排队；队列也空了就发空闲通知。"""
        for _ in range(3):
            await asyncio.sleep(0)
        if self.app.agent.busy(sid) or not self.app.modules.enabled(MODULE_ID):  # 模块关着：排队的留着，打开后下一次回合结束接着投
            return
        try:
            if self.pump(sid):
                return
            self._fire_idle(sid)
        except Exception:  # 后续处理出错不影响别的会话
            log.exception("comm after turn %s", sid)

    # ---------- 空闲通知（§2.4-7） ----------
    def _fire_idle(self, target: str) -> None:
        subs = self.db.all("SELECT * FROM comm_idle_subs WHERE target=? AND fired_at IS NULL ORDER BY created_at", (target,))
        if not subs:
            return
        dst = self._session(target)
        lang = self._lang()
        title = self.title_of(dst) if dst else target
        address = self.address_of(target)
        with self.db.write() as c:
            c.executemany("UPDATE comm_idle_subs SET fired_at=? WHERE sub_id=?", [(now(), s["sub_id"]) for s in subs])
        for s in subs:
            if not self._session(s["watcher"]):
                continue
            info = {"delivery_id": None, "from_session": target, "from_title": title, "from_address": address, "hop": int(s["hop"] or 0) + 1,
                    "idle_of": s["delivery_id"]}
            did = new_id("dlv")
            info["delivery_id"] = did
            text = IDLE_TEXT.get(lang, IDLE_TEXT["zh"]).format(title=title, address=address)
            self._enqueue(did, f"idle:{s['sub_id']}", target, s["watcher"], text, info, info["hop"], "comm_idle", False)
            self.pump(s["watcher"])

    # ---------- 给模型看的前缀、关联会话 ----------
    def model_rows(self, rows: list[dict]) -> list[dict]:
        """只在发给模型时改写：跨会话消息前拼「来自 <标题>（<address>）：」一行（库里正文不变）。空闲通知本身就是一句说明，不加。
        当前策略快照再过一遍 comm / workflow_done 的正文（纵深防御：库里旧行、规则刚改都挡得住；策略读坏 fail closed）。"""
        from .mem import privacy_scope

        scope = privacy_scope.load(self.app)
        lang = self._lang()
        out = []
        for r in rows:
            if r.get("role") == "user":
                raw_meta = r.get("meta")
                m = raw_meta if isinstance(raw_meta, dict) else _meta(r)
                c = m.get("comm")
                if c:
                    clean_meta = _scrub_meta(scope, m)
                    origin = m.get("origin")
                    content = scope.sanitize_text(r.get("content") or "")
                    if origin != "comm_idle":
                        head = PREFIX.get(lang, PREFIX["zh"]).format(
                            title=scope.sanitize_text(c.get("from_title") or ""),
                            address=scope.sanitize_text(c.get("from_address") or c.get("from_session") or ""))
                        head = scope.sanitize_text(head)  # 整个前缀再过一遍，地址 slug 也不能漏
                        content = (head + "\n" + content) if content else head
                    meta_out = clean_meta if isinstance(raw_meta, dict) else dumps(clean_meta)
                    r = {**r, "content": content, "meta": meta_out}
            out.append(r)
        return out

    def linked(self, sid: str, limit: int = 20) -> list[dict]:
        """最近和 sid 互发过消息的会话（信息面板「关联会话」）：对方 session_id、标题、kind、address、最后一次时间。"""
        rows = self.db.all("SELECT CASE WHEN from_session=? THEN to_session ELSE from_session END AS other, MAX(created_at) AS at, COUNT(*) AS n"
                           " FROM comm_deliveries WHERE (from_session=? OR to_session=?) AND status<>'failed' AND origin<>'comm_idle'"
                           " GROUP BY other ORDER BY at DESC LIMIT ?", (sid, sid, sid, limit))
        addrs = self.addresses()
        out = []
        for r in rows:
            s = self._session(r["other"])
            if not s or r["other"] == sid:
                continue
            from .chat.sessions import KIND
            from .base.timeconv import ms

            out.append({"session_id": s["session_id"], "title": self.title_of(s), "kind": KIND.get(s["kind"], s["kind"]),
                        "address": addrs.get(s["session_id"], s["session_id"]), "archived": bool(s["archived"]),
                        "last_at": ms(r["at"]), "count": r["n"]})
        return out

    def list_for(self, sid: str, query: str = "", kind: str = "", limit: int = 20) -> list[dict]:
        """sid 能发消息的会话（comm.list_sessions）：不含自己、已归档、不允许的。"""
        me = self._session(sid)
        if not me:
            return []
        addrs = self.addresses()
        rows = self.db.all(f"SELECT * FROM sessions WHERE kind IN ({','.join('?' * len(ADDRESSABLE))}) AND archived=0 ORDER BY (session_id='main') DESC, updated_at DESC",
                           ADDRESSABLE)
        q = (query or "").strip().lower()
        from .chat.sessions import KIND
        from .chat.sessions import kinds_of

        wanted = kinds_of(kind) if kind else ()  # 过滤参数认契约名（discuss / side）也认内部名（feed / goal）
        out = []
        for s in rows:
            s["context"] = json.loads(s["context"] or "{}")
            if kind and s["kind"] not in wanted:
                continue
            try:
                self.check_pair(me, s)
            except CommError:
                continue
            title = self.title_of(s)
            addr = addrs.get(s["session_id"], s["session_id"])
            if q and q not in title.lower() and q not in addr:
                continue
            out.append({"address": addr, "session_id": s["session_id"], "kind": KIND.get(s["kind"], s["kind"]), "title": title,  # 契约 kind，同 comm.history / sessions.list
                        **({"bot": s["context"]["bot_id"]} if s["context"].get("bot_id") else {}),
                        "busy": self.app.agent.busy(s["session_id"]), "last_active_at": s["updated_at"]})
            if len(out) >= max(1, min(int(limit or 20), 100)):
                break
        return out

    def read(self, sid: str, target: str, limit: int = 20, before: str | None = None) -> dict:
        """comm.read：对方最近的公开消息（形状同 pam.context_fetch 的 conversation），只读。"""
        from .guard.safety import iso_local

        to = self.resolve(target, sid)
        me, dst = self._session(sid), self._session(to)
        if not dst:
            raise CommError("not_found", "对方会话不存在")
        self.check_pair(me, dst)
        rows = self.app.session_store.history(to, limit=max(1, min(int(limit or 20), 100)) * 3, before=before)
        rows = [r for r in rows if r["role"] in ("user", "assistant") and (r["content"] or "").strip() and not _meta(r).get("hidden")]
        rows = rows[-max(1, min(int(limit or 20), 100)):]
        return {"category": "conversation", "session_id": to, "address": self.address_of(to), "title": self.title_of(dst), "messages": [
            {"handle": f"msg:{r['message_id']}", "role": r["role"], "from_user": r["role"] == "user" and not _meta(r).get("comm"),
             **({"from_session": _meta(r)["comm"].get("from_session")} if _meta(r).get("comm") else {}),
             "at": iso_local(self.app, r["created_at"]), "text": r["content"][:1500]} for r in rows]}


# ---------- 模型工具（§2.3） ----------
STR, INT, BOOL = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}


def _S(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or []}


async def _list_sessions(app: "App", ctx: "ToolContext", a: dict):
    return {"sessions": app.comm.list_for(ctx.session_id, str(a.get("query") or ""), str(a.get("kind") or ""), int(a.get("limit") or 20))}


async def _send(app: "App", ctx: "ToolContext", a: dict):
    msg = str(a.get("message") or "")
    if _SURR.search(msg) or _SURR.search(str(a.get("summary") or "")):
        return CommError("credential_surrogate", "消息里有凭据替身（hsurr:…），不能带到别的会话").as_result()
    try:
        to = app.comm.resolve(str(a.get("to") or ""), ctx.session_id)
        call = ctx.turn.get("tool_call_id") or new_id("call")
        return app.comm.deliver(ctx.session_id, to, msg, {
            "summary": a.get("summary"), "notify_when_idle": bool(a.get("notify_when_idle")),
            "hop": app.comm._hop_of_turn(ctx.session_id, ctx.turn.get("input_id")) + 1,
            "client_msg_id": f"{ctx.session_id}:{ctx.turn_id or ''}:{call}"})
    except CommError as e:
        return e.as_result()


async def _read(app: "App", ctx: "ToolContext", a: dict):
    try:
        return app.comm.read(ctx.session_id, str(a.get("session_id") or ""), int(a.get("limit") or 20), a.get("before") or None)
    except CommError as e:
        return e.as_result()


# ---------- RPC（comm.*） ----------


def routes(app) -> "list[Route]":
    from .base.rpc_base import RpcError, need

    def wrap(e: CommError) -> RpcError:
        # 网关的错误帧只有 code / message：ambiguous 的候选 address 写进 message
        return RpcError(e.code, str(e) + (" 候选：" + "、".join(c["address"] for c in e.candidates) if e.candidates else ""))

    async def deliver(p, conn):
        """groups / workflows 用：{from_session, to_session, text, meta?} -> {status, message_id, delivery_id}。"""
        need(p, "from_session", "to_session", "text")
        meta = dict(p.get("meta") or {})
        for k in ("client_msg_id", "hop", "summary", "from_bot", "notify_when_idle", "origin", "hidden"):
            if k in p and k not in meta:
                meta[k] = p[k]
        try:
            return app.comm.deliver(str(p["from_session"]), str(p["to_session"]), str(p["text"]), meta)
        except CommError as e:
            raise wrap(e) from None

    async def linked(p, conn):
        need(p, "session_id")
        return {"sessions": app.comm.linked(str(p["session_id"]), int(p.get("limit") or 20))}

    async def sessions(p, conn):
        """comm.sessions：当前会话能发消息的会话列表（同 comm.list_sessions 工具，但供 UI 直调）。
        {session_id?, query?, kind?, limit?} -> {sessions:[{address,session_id,kind,title,busy,last_active_at}]}"""
        sid = str(p.get("session_id") or conn.session_id or "")
        return {"sessions": app.comm.list_for(sid, str(p.get("query") or ""), str(p.get("kind") or ""), int(p.get("limit") or 50))}

    return [
        Route("comm.deliver", deliver, owner="U22-collab", kind="write", audience="internal"),
        Route("comm.linked", linked, owner="U22-collab", kind="read"),
        Route("comm.sessions", sessions, owner="U22-collab", kind="write", audience="internal")]  # 开关由 Rpc.call 按 owns rpc=["comm."] 统一拦（module_disabled）
