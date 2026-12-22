# 输入队列：用户在 AI 正忙时发来的话先入库排队，轮到再一条一条开轮；含排队列表的增删、调序、置顶、编辑。
# 外部在用的名字（queued_row / open / result_of / run_input）不带下划线。hybrid_inputs 表归本单元所有。
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from typing import TYPE_CHECKING

from ..base import jsonx, locale as i18n
from ..base.rpc_base import RpcError
from .. import prompts
from ..chat.session_store import MAIN
from . import reply_prefs
from ..store.db import dumps, missing_table, new_id, now, storage_failure
from ..store.events import CHAT_QUEUE_UPDATED, CHAT_STEER_UPDATED, DELTA_MESSAGE_START, SESSIONS_UPDATED
from ..jobs import bg, vocab
from .turn_registry import Busy, TurnHandle

log = logging.getLogger("pam.turn_queue")

if TYPE_CHECKING:
    from .agent import Agent
    from ..app import App
    from ..base.tool_api import ToolContext


INPUT_COLS = frozenset({"message_id", "session_id", "text", "meta", "reply_target", "status", "created_at", "reason_code", "run",
                        "sort_order", "was_queued"})  # upsert_row 收的列
# 排队先后只认 sort_order（块2，C2-12）：拖动、立即发送只改它，不碰 created_at（那是「这句话什么时候说的」）；
# 老行开库时补成 created_at，所以读的时候 COALESCE 一下就够了（镜像来的新行没带 sort_order 时也按发言时间排）。
ORDER = "COALESCE(sort_order, created_at), rowid"
ORDER_H = "COALESCE(h.sort_order, h.created_at), h.rowid"  # 和 messages 连查时（created_at 两边都有）
# 排队状态偏序（块2，C2-06）：只许往后走，终态 / 运行态绝不回退。镜像合并按它判能不能推进。
STATUS_RANK = {"queued": 1, "running": 2, "succeeded": 3, "cancelled": 3}
RANK_SQL = "CASE status WHEN 'queued' THEN 1 WHEN 'running' THEN 2 ELSE 3 END"


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子（hybrid_inputs：回合进行中又发来的消息的队列，所有会话共用，存的是用户原话）。
    「忘掉 X」：命中的行原话清空，还排着的作废（不会在轮到时按原文写回聊天）；来源消息在围栏里的也算；删会话：这些会话的行整批删，只处理这一遍。"""
    d = scope.conn(app, cx)
    if not d.has("hybrid_inputs"):
        return {}
    n = 0
    if scope.matching or scope.fence:
        gone = [r["_rid"] for r in d.scan("text, message_id", "hybrid_inputs")
                if (scope.matching and scope.hit(r["text"] or "")) or (scope.fence and r["message_id"] in scope.fence)]
        for part in scope.chunks(gone):
            with d.write() as c:
                c.execute(f"UPDATE hybrid_inputs SET text='', status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END, reason_code=CASE WHEN status='queued' THEN 'dropped' ELSE reason_code END WHERE rowid IN ({','.join('?' * len(part))})", part)
        n += len(gone)
    for part in scope.chunks(scope.sessions):
        with d.write() as c:
            n += c.execute(f"DELETE FROM hybrid_inputs WHERE session_id IN ({','.join('?' * len(part))})", part).rowcount or 0
    for part in scope.chunks(scope.messages):
        with d.write() as c:
            n += c.execute(f"DELETE FROM hybrid_inputs WHERE message_id IN ({','.join('?' * len(part))})", part).rowcount or 0
    return {"background": n} if n else {}


SCHEMA = """
CREATE TABLE IF NOT EXISTS hybrid_inputs (
 message_id TEXT PRIMARY KEY,session_id TEXT NOT NULL,text TEXT NOT NULL,meta TEXT NOT NULL,
 reply_target TEXT,status TEXT NOT NULL DEFAULT 'queued',created_at REAL NOT NULL,reason_code TEXT,run TEXT NOT NULL DEFAULT '{}',
 sort_order REAL,was_queued INTEGER NOT NULL DEFAULT 0,ack TEXT);
"""  # 回合进行中又发来的消息的队列：表归本模块，建表只走 DB.ensure（原先登记在 hybrid/remote.py 的 SCHEMA 里）
# sort_order：排队先后（拖动 / 立即发送只改它，created_at 是发言时间）；
# was_queued：这一行确实在排队列表里出现过（离开 queued 时据此精确发一次 dequeued，不再猜时间区间）；
# ack：首次落库时返回给端上的回执快照（delivery / queued / steer，不含正文），重发时原样回它，不重算瞬态。


def ensure_schema(db) -> None:
    """建表、补 reason_code / run / sort_order / was_queued / ack 列，并把老库的旧词换成统一词（静态语句；已是新词的行不匹配，重复打开无副作用）。"""
    db.ensure(SCHEMA, {"hybrid_inputs": {"reason_code": "TEXT", "run": "TEXT NOT NULL DEFAULT '{}'", "sort_order": "REAL",
                                         "was_queued": "INTEGER NOT NULL DEFAULT 0", "ack": "TEXT"}})
    with db.write() as c:
        c.execute("UPDATE hybrid_inputs SET status='queued' WHERE status='pending'")
        c.execute("UPDATE hybrid_inputs SET status='succeeded' WHERE status='delivered'")
        c.execute("UPDATE hybrid_inputs SET status='cancelled', reason_code='dropped' WHERE status='dropped'")
        c.execute("UPDATE hybrid_inputs SET sort_order=created_at WHERE sort_order IS NULL")  # 先后从 created_at 迁到 sort_order：只补空的，重复打开无副作用
    migrate_single_content(db)


def migrate_single_content(db) -> None:
    """一次性迁移旧点击正文：只改还没开轮的排队消息（队列里 status=queued 的，或消息 meta.queued=true 的），
    已执行的历史消息和隐藏运行记录一行不碰（user-input-gate.md §1）。历史行留着的旧键没有代码再读。
    只在开库的启动路径上跑：不能整表改写（messages 每改一行都要重建全文索引，几万行的库会让 Core 起不来）。"""
    from ..guard import safety

    from ..chat.session_store import message_patch_in

    if db.kv_get("migration.single_content.v1"):
        return
    old_meta_keys = ("card_do", "card_data", "_run")
    started_at = now()
    queued = db.all("SELECT message_id, text, meta FROM hybrid_inputs WHERE status='queued'")
    waiting = {r["message_id"] for r in queued}
    pending_messages = [r for r in db.all("SELECT message_id, content, meta FROM messages "
                                          "WHERE CASE WHEN json_valid(meta) THEN json_extract(meta, '$.queued') END = 1")
                        if r["message_id"] not in waiting]
    pending_messages += [r for mid in waiting if (r := db.one("SELECT message_id, content, meta FROM messages WHERE message_id=?", (mid,)))]
    if not queued and not pending_messages:
        db.kv_set("migration.single_content.v1", "done")
        log.info("消息正文迁移：没有排队中的消息，直接记完成（%.1f s）", now() - started_at)
        return
    old_meta = any(any(k in json.loads(r["meta"] or "{}") for k in old_meta_keys) for r in [*queued, *pending_messages])
    if old_meta and db._pre_upgrade_backup(db.one("PRAGMA user_version")["user_version"]) is None:
        raise RuntimeError("消息正文迁移前备份失败，未迁移")

    def convert(text, meta, pending):
        ref = meta.pop("card_data", "")
        meta.pop("card_do", None)
        run = meta.pop("_run", {}) if pending else {}
        if pending:
            if ref:
                text += "\n\n" + ref
            if context := run.get("extra_system"):
                text += "\n\n" + safety.wrap_external(context, "灵感 / Inspiration")
            src = dict(meta.get("input") or {})
            was_tainted = src.pop("tainted", False)
            if was_tainted or safety.has_external(text):
                src["tainted"] = True
            if src:
                meta["input"] = src
        return text, meta, {k: v for k, v in run.items() if k in ("queued", "steer", "steer_turn", "origin", "idea_id", "goal_id", "llm_kind")}

    with db.write() as c:
        converted = {}
        for row in queued:
            text, meta, run = convert(row["text"], json.loads(row["meta"] or "{}"), True)
            c.execute("UPDATE hybrid_inputs SET text=?, meta=?, run=? WHERE message_id=?", (text, dumps(meta), dumps(run), row["message_id"]))
            converted[row["message_id"]] = (text, meta)
        changed_messages = 0
        for row in pending_messages:
            meta = json.loads(row["meta"] or "{}")
            if meta.get("hidden") and meta.get("runtime") == "card_do":
                continue
            if row["message_id"] in converted:
                text, updated = converted[row["message_id"]]
                _, meta, _ = convert(row["content"], meta, False)
                meta.pop("_run", None)
                meta.update(updated)
            else:
                text, meta, _ = convert(row["content"], meta, True)
            message_patch_in(db, row["message_id"], content=text, meta=dumps(meta), c=c)
            changed_messages += 1
        db.kv_set("migration.single_content.v1", "done")
    log.info("消息正文迁移：改了 %d 条排队记录、%d 条消息（%.1f s）", len(queued), changed_messages, now() - started_at)


class InputQueue:
    def __init__(self, app: "App", agent: "Agent"):
        self.app = app
        self.cfg = agent.cfg
        self.ws = agent.ws
        self.db = agent.db
        ensure_schema(self.db)
        self.bus = agent.bus
        self.agent = agent
        self._results: dict[str, asyncio.Future] = {}
        self._queue_hold: set[str] = set()  # 正在清空的会话（chat_clear）：停下这一轮到记好分界点之间不取排队的下一条

    # ---------- 用户的话：先入库排队，再一条一条开轮（T-001 / T-019 / T-020，docs/design/chat-queue.md） ----------
    # hybrid_inputs.status（13 词）：queued 排着（正在跑的那一轮看不到）/ running 正在为它跑一轮 / succeeded 处理过了（回过、或被手机任务接走）/ cancelled + reason_code=dropped 作废。
    # 先后按 hybrid_inputs.sort_order（拖动、立即发送只改它，不碰发言时间 created_at）；messages.created_at 轮到时才挪到末尾。
    def queue_input_tx(self, connection, sid: str, text: str, meta: dict, quote: str | None, cmid: str,
                       *, run: dict | None, queued: bool, created_at: float | None = None, ack: dict | None = None,
                       first_screen_consumed: bool = False) -> tuple[str, list]:
        """事务内入队：只做 SQL（写 messages + hybrid_inputs），不通知、不开轮、不取消活动回合。
        在 db.write() 的连接上执行；返回 (message_id, effects)，effects 由 after_input_commit 在提交后执行。
        queued 只有一个含义：这句话排在排队列表里等下一轮（与回执里的 delivery == "queue" 同一件事）；
        标了待并入（run.steer）的那条不进排队列表——它马上并进正在跑的这一轮，端上不该多留一条排队项（BUG-47）。"""
        queued = bool(queued) and not (run or {}).get("steer")
        run_resolved = {**(run or {}), **({"queued": True} if queued else {})}
        timestamp = now() if created_at is None else created_at
        self.app.session_store.add_message(sid, "user", text, meta=meta, message_id=cmid, created_at=timestamp, reply_target=quote, c=connection)
        connection.execute("INSERT INTO hybrid_inputs(message_id,session_id,text,meta,reply_target,status,created_at,run,sort_order,was_queued,ack)"
                           " VALUES(?,?,?,?,?,'queued',?,?,?,?,?)",
                           (cmid, sid, text, dumps(meta), quote, timestamp, dumps(run_resolved), timestamp,
                            1 if queued else 0, dumps(ack or {}) if ack is not None else None))
        post_commit_effects = self._collect_post_commit_effects(connection, sid, cmid, text, meta, quote, run_resolved, queued, first_screen_consumed)
        return cmid, post_commit_effects

    def _collect_post_commit_effects(self, connection, sid: str, mid: str, text: str, meta: dict, quote: str | None,
                                     run_resolved: dict, queued: bool, first_screen_consumed: bool = False) -> list:
        """消息开始与会话变更事件和消息行同事务写入；返回的 effects 先按 seq 派发它们，再做依赖已提交状态的通知。"""
        from ..feeds.inspiration import selection_metadata

        if meta.get("hidden"):
            return []
        atts = meta.get("attachments") or []
        steer = steer_of(run_resolved)
        message_start_payload = {"session_id": sid, "message_id": mid, "role": "user", "text": text,
                                  "origin": run_resolved.get("origin") or "chat",  # 跨会话投递 / 后台提交带着自己的来源（comm / idea / workflow_done）
                                  **({"steer": steer} if steer else {}),
                                  **({"attachments": self._public_atts(atts)} if atts else {}),
                                  **({"reply_to": self.app.reactions.quote(quote)} if quote else {}),
                                  **({"meta": {"comm": meta["comm"]}} if meta.get("comm") else {}),  # 跨会话消息的来源条（session_comm）
                                  **selection_metadata(meta), **({"queued": True} if queued else {})}
        committed_events = [
            self.bus.append_persistent_tx(connection, DELTA_MESSAGE_START, message_start_payload),
            self.bus.append_persistent_tx(connection, SESSIONS_UPDATED, {"session_id": sid, "change": "message"}),
        ]
        if first_screen_consumed:
            from ..chat.first_screen import FIRST_SCREEN_CONSUMED_CHANGE, HOME_UPDATED

            committed_events.append(self.bus.append_persistent_tx(connection, HOME_UPDATED, {"change": FIRST_SCREEN_CONSUMED_CHANGE}))
        effects: list = [
            lambda: self.bus.dispatch_committed(committed_events),
            lambda: self.store._side_visible(sid, text),
        ]
        if queued:
            effects.append(lambda: self.emit_queue(sid))
        return effects

    def after_input_commit(self, effects: list) -> None:
        """提交后派发：在事件循环线程执行，不在事务内。worker 线程禁止调用。"""
        for effect in effects:
            effect()

    def check_message(self, text: str, meta: dict) -> None:
        """一条用户消息的硬上限（块2，C2-03）：正文 ≤ CHAT_TEXT_MAX（超了 text_too_long，端上照原样提示）、附件 ≤ MAX_PER_MESSAGE。
        端上入口（user_input.prepare）已经校过一遍；镜像 / 后台 submit / 直接调 queue_input 的路径都在这里再过一遍——同一个口，同一套数。"""
        from ..chat.user_input import check_chat_text
        from ..ingest.uploads import check_count

        check_chat_text(text)
        check_count(len((meta or {}).get("attachments") or []))

    def _existing(self, connection, mid: str) -> dict | None:
        """同一个编号已经落过：{session_id, role, ack}；没落过返回 None。在写事务的连接上读，和落库是同一笔。"""
        row = connection.execute("SELECT session_id, role FROM messages WHERE message_id=?", (mid,)).fetchone()
        if row is None:
            row = connection.execute("SELECT session_id, 'user' FROM hybrid_inputs WHERE message_id=?", (mid,)).fetchone()
            if row is None:
                return None
        snap = connection.execute("SELECT ack FROM hybrid_inputs WHERE message_id=?", (mid,)).fetchone()
        return {"session_id": row[0], "role": row[1], "ack": _json_of(snap[0]) if snap else {}}

    def intake(self, sid: str, text: str, meta: dict, reply_target: str | None = None, message_id: str | None = None,
               *, run: dict | None = None, queued: bool = False, created_at: float | None = None,
               ack: dict | None = None) -> tuple[str, dict, bool]:
        """用户的话落库的唯一入口（块2，C2-02 / C2-03 / C2-04）：去重、校验、双表落库在同一个 db.write() 里。

        去重：同一个 client_message_id 已经在库里——归属另一会话（或不是他发的话）→ bad_request；
        同会话 → 一行都不改，回首次落库时记下的回执快照（ack 列）并标 duplicate（并发重发只有一次非重复）。
        校验：正文 ≤ CHAT_TEXT_MAX、附件 ≤ MAX_PER_MESSAGE（镜像 / 后台 submit 也走这里）。
        返回 (message_id, 回执快照, 是否重发)。"""
        text = self.app.redactor.redact(text, i18n.effective(self.app))
        snapshot = dict(ack or {})
        mid = message_id or new_id("msg")
        with self.db.write() as connection:
            existing = self._existing(connection, mid)  # 校验与去重都在这一笔里：中间没有 await，两个并发重发只有一个落库
            if existing is not None:
                if existing["session_id"] != sid or existing["role"] != "user":
                    raise RpcError("bad_request", "client_message_id 已被另一条消息占用")
                return mid, (existing["ack"] or snapshot), True
            self.check_message(text, meta)
            first_screen_consumed = False
            if sid == MAIN and not (meta or {}).get("hidden"):
                from ..onboarding.state import first_screen_consume_tx

                was_first_screen_pending = first_screen_consume_tx(connection)
                if run and run.get("annual_report_trigger") and not was_first_screen_pending:
                    # 两台设备同时点击时，后到的旧按钮不能再变成一条普通聊天请求。
                    from ..chat.first_screen import starter_expired_error

                    raise starter_expired_error(self.app, "already_consumed")
                first_screen_consumed = was_first_screen_pending
            mid, effects = self.queue_input_tx(connection, sid, text, meta, reply_target, mid,
                                               run=run, queued=queued, created_at=created_at, ack=snapshot,
                                               first_screen_consumed=first_screen_consumed)
            self.db.after_commit(lambda _e=effects: self.after_input_commit(_e))
        return mid, snapshot, False

    def queue_input(self, sid: str, text: str, meta: dict, reply_target: str | None = None, message_id: str | None = None,
                    *, run: dict | None = None, queued: bool = False, created_at: float | None = None,
                    ack: dict | None = None) -> str:
        """用户的一句话先入库（回执之前就落盘，重启、压缩出错都不丢），再由 kick / 正在跑的那一轮收尾时开轮。
        message_id 是端上带的编号（client_message_id）：同一个编号已在库里就什么都不做、原样返回（重发不重复）。
        run：队列表独立列，只放通道、插入目标等执行参数，不放正文。
        queued：前面还有一轮在跑，这条要等（delta.message_start 带 queued:true，进排队列表）。
        created_at：入库时间（断网合并时按离线时的先后排在会话尾部用；平时取当下）。
        ack：回执快照，重发时原样回它（delivery / queued / steer，不含正文）。
        去重、校验、双表落库在同一个写事务里（intake），这里只取 message_id。"""
        mid, _snapshot, _duplicate = self.intake(sid, text, meta, reply_target, message_id,
                                                 run=run, queued=queued, created_at=created_at, ack=ack)
        return mid

    def ack_snapshot(self, mid: str) -> dict:
        """这条消息首次落库时回给端上的那半张回执（不含正文）；老行没有 ack 列时按 run / 状态补一份等价形状。"""
        row = self.db.one("SELECT ack, run FROM hybrid_inputs WHERE message_id=?", (mid,))
        if row is None:
            return {}
        if snap := _json_of(row["ack"]):
            return snap
        run = _run_of(row["run"])
        if steer := steer_of(run):  # 待并入这一轮：回执只说 steer、不带 queued（queued 严格等于 delivery == "queue"）
            return {"delivery": "steer", "steer": steer}
        return {"delivery": "queue", "queued": True} if run.get("queued") else {"delivery": "start"}

    def _public_atts(self, atts: list[dict]) -> list[dict]:
        from ..ingest.uploads import public

        return [public(a, self.ws) for a in atts]

    def retry_input(self, sid: str, mid: str) -> None:
        """「重试」：这句话已经在聊天里，重新为它开一轮，不再插一条一模一样的（以前端上是把原文再发一遍）。
        排队记录改回 pending（旧库里没有记录的补一条），会话闲着就开轮；正在回复时抛 RuntimeError，由端上等这一轮说完再点。"""
        msg = self.db.one("SELECT session_id, role, content, meta, reply_target, created_at FROM messages WHERE message_id=?", (mid,))
        if not msg or msg["session_id"] != sid or msg["role"] != "user":
            raise KeyError(mid)
        from ..chat.session_store import VISIBLE_KINDS

        if self.store.session(sid)["kind"] not in VISIBLE_KINDS:
            raise ValueError("kind")
        if self.agent.busy(sid):
            raise RuntimeError("busy")
        t = msg["created_at"]  # 排队时间记成这句原来的时间：run_input 才看得出后面已有回复，把它挪到末尾并通知端上
        with self.db.write() as c:
            row = c.execute("SELECT status FROM hybrid_inputs WHERE message_id=?", (mid,)).fetchone()
            if row is None:
                c.execute("INSERT INTO hybrid_inputs(message_id,session_id,text,meta,reply_target,status,created_at,run,sort_order,was_queued)"
                          " VALUES(?,?,?,?,?,'queued',?,'{}',?,1)",
                          (mid, sid, msg["content"], msg["meta"] or "{}", msg["reply_target"], t, t))
            elif row[0] != "queued":
                # 重试是他按下的：这一行放回排队（唯一允许往回走的一条路，只走这里）；位置回到它原来的发言时间，dequeued 照常发一次
                c.execute("UPDATE hybrid_inputs SET status='queued', reason_code=NULL, sort_order=?, was_queued=1 WHERE message_id=?", (t, mid))
        self._results.pop(mid, None)
        self.open(sid)

    def has_input(self, mid: str) -> dict | None:
        """端上带的编号已经收过：{session_id, role}；没收过为 None（chat.stream 判重发）。"""
        return self.db.one("SELECT session_id, role FROM messages WHERE message_id=?", (mid,))

    def waiting_ids(self, sid: str) -> set[str]:
        """这个会话里还排着、没轮到的用户消息：正在跑的回合取历史、压缩时都跳过它们（只处理一次，R3-02）。"""
        return {r["message_id"] for r in self.db.all("SELECT message_id FROM hybrid_inputs WHERE session_id=? AND status='queued'", (sid,))}

    def queue_items(self, sid: str) -> list[dict]:
        """排队列表（chat.queue.list / chat.queue.updated）：按要发的先后。"""
        out = []
        for r in self.db.all("SELECT h.message_id, h.text, h.run, m.meta FROM hybrid_inputs h JOIN messages m ON m.message_id=h.message_id "
                             "WHERE h.session_id=? AND h.status='queued' AND "
                             f"COALESCE({jsonx.sql_meta('h.meta', '$.hidden')},0)=0 ORDER BY {ORDER_H}", (sid,)):
            atts = jsonx.loads_obj(r["meta"], {}).get("attachments") or []
            run = _run_of(r["run"])
            out.append({"message_id": r["message_id"], "text": r["text"], "delivery": "steer" if run.get("steer") else "queue",
                        **({"annual_report_trigger": True} if run.get("annual_report_trigger") else {}),
                        **({"attachments": self._public_atts(atts)} if atts else {})})
        return out

    def emit_queue(self, sid: str) -> None:
        self.bus.emit(CHAT_QUEUE_UPDATED, {"session_id": sid, "items": self.queue_items(sid)})

    def queued_row(self, mid: str) -> dict:
        row = self.db.one("SELECT * FROM hybrid_inputs WHERE message_id=? AND status='queued'", (mid,))
        if row is None:
            raise KeyError(f"排队里没有这条：{mid}")
        return row

    def drop_input(self, mid: str, *, cx=None) -> str | None:
        """排着的消息被删了（messages.delete）：排队记录一起删，轮到时不会按原文写回来。点主动卡排进来的那一句被删，卡上的「排队中」一并收掉。
        给了 cx 就在调用方那一笔写事务里删、读也是同一笔（块2，C2-07 / C2-11）：消息行和排队记录同生同死，
        不会留下「消息没了、队列里还躺着正文」的窗口，也就没有句可复活。
        正在为它跑一轮（running）→ 抛 busy 拒删：收尾还要写回这一行，删了它这一轮就没有出处了。返回被删那一行的 status。"""
        row = self._row_for(mid, cx)
        if row is None:
            return None
        if row["status"] == "running":
            raise RpcError("busy", "这条正在处理，等它回完再删")
        if row["status"] != "queued":
            return None
        meta = _json_of(row["meta"])
        sid = row["session_id"]
        after = [lambda: self.complete([mid], {"status": "cancelled", "text": "", "session_id": sid}),
                 lambda: self.emit_queue(sid)]
        if steer := steer_of(_run_of(row["run"])):  # 待并入的这条被删了
            after.append(lambda: self._emit_steer(sid, mid, {**steer, "state": "cancelled"}))
        if card := meta.get("proactive_item"):
            after.append(lambda: self._card_dropped(str(card), meta.get("proactive_attempt")))
        if cx is not None:
            cx.execute("DELETE FROM hybrid_inputs WHERE message_id=? AND status='queued'", (mid,))
            self.db.after_commit(lambda: [fn() for fn in after])  # 提交后才发（回滚了就当没删过，不发）
            return row["status"]
        with self.db.write() as c:
            c.execute("DELETE FROM hybrid_inputs WHERE message_id=? AND status='queued'", (mid,))
            self.db.after_commit(lambda: [fn() for fn in after])
        return row["status"]

    def _row_for(self, mid: str, cx=None) -> dict | None:
        """读一行排队记录；给了连接就在那一笔里读（要读到同一笔里刚写的状态）。"""
        sql = "SELECT session_id, status, meta, run FROM hybrid_inputs WHERE message_id=?"
        if cx is None:
            return self.db.one(sql, (mid,))
        cur = cx.execute(sql, (mid,))
        r = cur.fetchone()
        return None if r is None else {"session_id": r[0], "status": r[1], "meta": r[2], "run": r[3]}

    def _card_dropped(self, card: str, attempt) -> None:
        """点主动卡排进来的那一句被删了：卡上的「排队中」收掉；卡写不上不挡删除。"""
        try:
            self.app.proactive_exits.click_dropped(card, attempt)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 原 best-effort 捕获，收窄后保持静默
            log.exception("点卡排着的话被删：卡上状态没收掉（card=%s）", card)

    def queue_reorder(self, sid: str, ids: list[str]) -> list[dict]:
        """拖动后的先后（ids 是排队里的全部或一部分，按新顺序）：这几条占回它们原来那几个位置，没列的不动。
        只改 sort_order（块2，C2-12）：created_at 是这句话什么时候说的，拖动不该动它。"""
        rows = self.db.all(f"SELECT message_id, COALESCE(sort_order, created_at) AS pos FROM hybrid_inputs "
                           f"WHERE session_id=? AND status='queued' ORDER BY {ORDER}", (sid,))
        have = {r["message_id"] for r in rows}
        ids = [i for i in dict.fromkeys(ids) if i in have]
        slots = sorted(r["pos"] for r in rows if r["message_id"] in ids)
        if len(slots) != len(set(slots)):  # 同一时刻排进来的几条：先拉开，按位置重新编
            base = min(slots)
            slots = [base + i * 1e-3 for i in range(len(slots))]
        with self.db.write() as c:
            c.executemany("UPDATE hybrid_inputs SET sort_order=? WHERE message_id=? AND status='queued'", list(zip(slots, ids)))
        self.emit_queue(sid)
        return self.queue_items(sid)

    def queue_front(self, mid: str) -> str:
        """这条排到最前（立即发送）；返回会话。"""
        row = self.queued_row(mid)
        first = self.db.one(f"SELECT MIN(COALESCE(sort_order, created_at)) AS t FROM hybrid_inputs WHERE session_id=? AND status='queued'",
                            (row["session_id"],))["t"]
        pos = row["sort_order"] if row["sort_order"] is not None else row["created_at"]
        with self.db.write() as c:
            c.execute("UPDATE hybrid_inputs SET sort_order=? WHERE message_id=?", (min(first, pos) - 1e-3, mid))
        return row["session_id"]

    def queue_edit(self, mid: str, text: str, meta: dict) -> tuple[str, str]:
        """保存本地草稿：仅替换仍排着的正文和附件，身份、位置和其他 metadata 不变。
        返回 (session_id, transformed_text)：transformed_text 是服务器处理后的正文（打码后）。"""
        text = self.app.redactor.redact(text, i18n.effective(self.app))
        with self.db.write() as c:
            row = c.execute("SELECT * FROM hybrid_inputs WHERE message_id=? AND status='queued'", (mid,)).fetchone()
            if row is None:
                raise KeyError("这条已经开始处理或已移除，改动未保存")
            sid = row["session_id"]
            old = json.loads(c.execute("SELECT meta FROM messages WHERE message_id=?", (mid,)).fetchone()["meta"] or "{}")
            message_meta = {**{k: v for k, v in old.items() if k not in ("attachments", "credential_masked")}, **meta}
            queued_meta = json.loads(row["meta"] or "{}")
            queued_meta = {**{k: v for k, v in queued_meta.items() if k not in ("attachments", "credential_masked")}, **meta}
            # 只有原始首屏按钮对应的请求可以直跑年报，编辑内容后按普通消息处理。
            run = _run_of(row["run"])
            if text != row["text"] or queued_meta.get("attachments"):
                run.pop("annual_report_trigger", None)
                run.pop("annual_report_trigger_year", None)
            if c.execute("UPDATE hybrid_inputs SET text=?, meta=?, run=? WHERE message_id=? AND status='queued'",
                         (text, dumps(queued_meta), dumps(run), mid)).rowcount != 1:
                raise KeyError("这条已经开始处理或已移除，改动未保存")
            self.app.session_store.message_patch(mid, content=text, meta=dumps(message_meta), c=c)
        self.emit_queue(sid)
        self.open(sid)
        return sid, text

    def hold_queue(self, sid: str, on: bool) -> None:
        """清空对话期间（chat_clear）先不取排队的下一条：停下的这一轮收尾时不接着发，等分界点记好再放开、会话闲着就接着发。"""
        if on:
            self._queue_hold.add(sid)
            return
        self._queue_hold.discard(sid)
        if not self.agent.busy(sid) and self.waiting_ids(sid):
            self.open(sid)

    def take_dequeued(self, mid: str) -> bool:
        """这条确实在排队列表里出现过（was_queued=1）：同事务把标记清掉并返回 True，端上因此只收到一次 dequeued。
        以前按「入库时间和现在之间有没有夹着别的消息」猜，猜错了就漏发或重发（块2，C2-14）。"""
        with self.db.write() as c:
            return c.execute("UPDATE hybrid_inputs SET was_queued=0 WHERE message_id=? AND was_queued=1", (mid,)).rowcount == 1

    def _take_input(self, sid: str) -> dict | None:
        """排着的下一条，同事务读取正文并改成 running；没有返回 None。"""
        if sid in self._queue_hold:
            return None
        if not self.owned_here(sid):
            return None
        with self.db.write() as c:
            row = c.execute(f"SELECT * FROM hybrid_inputs WHERE session_id=? AND status='queued' ORDER BY {ORDER} LIMIT 1", (sid,)).fetchone()
            if row is None:
                return None
            if c.execute("UPDATE hybrid_inputs SET status='running' WHERE message_id=? AND status='queued'", (row["message_id"],)).rowcount != 1:
                return None
            return dict(row)

    def owned_here(self, sid: str) -> bool:
        """混合执行下这个会话是不是归本机（休眠、会话不归本机时不取排队的话、也不并入）。"""
        hybrid = self.app.hybrid
        return not (hybrid.local and self.cfg.core_role == "hybrid" and (hybrid.sleeping or not hybrid.sessions.valid(sid)))

    @property
    def store(self):
        return self.app.session_store  # 会话与消息的仓库（U14）

    def busy_send_pref(self) -> str:
        return reply_prefs.get(self.app)  # 设置里「回复进行中再发话」怎么处理：queue / steer

    def draining(self) -> bool:
        return self.app.drain.active()  # 准备重启（排空中）

    def _hold_queue(self, sid: str) -> bool:
        """排着的先不取：会话正忙；准备重启（重启后 resume_after_restart 接上，撤销排空时再取）；会话已归档；
        会话刚被删（排着的话已作废，不在删掉的对话里接着干）。"""
        return (self.agent.busy(sid) or self.draining() or self.store.archived(sid)
                or not self.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,)))

    def open(self, sid: str) -> asyncio.Task | None:
        """会话空闲就把排着的下一条开成一轮：先占住会话（并发的下一条拿到 Busy、排在后面），再取那一条。照 Mika FollowUpQueue.deferOrStart。
        占到的句柄交给 run_input → run_turn，由 run_turn 在这一轮结束时交还。"""
        if self._hold_queue(sid):
            return None
        claimed = self.agent.turns.claim(sid, new_id("run"))
        if isinstance(claimed, Busy):
            return None
        row = self._take_input(sid)
        if not row:
            self.agent.turns.finish(claimed, "nothing_queued")
            return None
        t = self.app.hybrid.background(self.run_input(sid, row, claimed))
        self.agent.turns.bind(claimed, t, row["message_id"], None, visible=None, run=None)
        return t

    async def result_of(self, message_id: str) -> dict:
        future = self._results.setdefault(message_id, asyncio.get_running_loop().create_future())
        result = await asyncio.shield(future)
        if isinstance(result, BaseException):
            raise result
        return result

    def complete(self, mids: list[str], result: dict | BaseException) -> None:
        for mid in mids:
            future = self._results.get(mid)
            if future is not None and not future.done():
                future.set_result(result)

    async def submit(self, text: str, *, session_id: str, input_meta: dict | None = None,
                     input_message_id: str | None = None, **turn) -> dict:
        """用户会话里的后台回合也普通入队，轮到后返回结果。
        镜像（对端 Core 转发过来的那条，带它自己的 message_id）与后台提交走同一个入口（块2，C2-04）：
        去重、校验、双表落库都在 intake 的同一个写事务里——对端重发不会把已经处理过的队列行改回 queued 再跑一遍。"""
        meta = {**(input_meta or {}), **({"hidden": True} if turn.get("hidden_input") else {})}
        queued = self.agent.busy(session_id)
        mid, _snapshot, duplicate = self.intake(session_id, text, meta, None, input_message_id, run=turn, queued=queued,
                                                ack={"delivery": "queue" if queued else "start", **({"queued": True} if queued else {})})
        if duplicate:  # 这句话已经在处理 / 处理过了：不重跑，回它现在的状态
            status = (self.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (mid,)) or {}).get("status")
            if status != "queued":
                return {"session_id": session_id, "message_id": mid, "status": status or "succeeded", "duplicate": True}
        self.open(session_id)
        return await self.result_of(mid)

    async def run_input(self, sid: str, row: dict, handle: TurnHandle) -> dict:
        mid = row["message_id"]
        meta = json.loads(row["meta"] or "{}")
        run = _run_of(row["run"])
        t = now()
        result: dict | BaseException = asyncio.CancelledError()
        ended = "succeeded"  # 被取消（停止、重启）照旧记处理过了：重启后的接着做另走 turn_recovery
        try:
            if not self.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (mid,)):
                # 这条排队消息已被删（messages.delete 与队列同事务删掉了两张表）：什么都不写、也不按队列正文把它复活（块2，C2-07）
                log.info("排队消息已被删除，不处理：%s", mid)
                result = {"session_id": sid, "status": "cancelled", "text": "", "deleted_input": True}
                return result
            # 轮到时这条挪到聊天末尾：排队期间那一轮的回复都在它前面，模型看到的最后一条是这句话；端上把它从排队列表挪进聊天
            moved = self.db.one("SELECT 1 AS x FROM messages WHERE session_id=? AND message_id!=? AND created_at>? AND created_at<?",
                                (sid, mid, row["created_at"], t))
            msg = self.db.one("SELECT content, meta FROM messages WHERE message_id=?", (mid,))
            if moved:  # 没有消息夹在中间时顺序本来就对，不为挪一个时间戳开写事务
                self.app.session_store.message_patch(mid, created_at=t + 1e-6)
            if not meta.get("hidden") and self.take_dequeued(mid):  # 确实排过队：挪回聊天末尾的通知只发这一次
                atts = json.loads((msg or {}).get("meta") or "{}").get("attachments") or []
                self.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": mid, "role": "user", "text": (msg or {}).get("content") or row["text"],
                                                    "origin": "chat", "dequeued": True, **({"attachments": self._public_atts(atts)} if atts else {})})
                self.emit_queue(sid)
            dtier = meta.pop("delegated_tier", None)  # 点了「好，去办」排着的那一句：轮到时照交办档（jobs.delegated.root，proactive_exits._claim 记的）
            # 排队时记在 run 列的开轮参数（通道、点子 / 目标、llm_kind，submit 记的整组开轮参数）：轮到时照原样带上（点子排着、轮到仍按点子通道跑）
            kw = {k: v for k, v in run.items() if k not in ("queued", "steer", "steer_turn", "first_screen", "first_screen_id", "annual_report_delivery")}
            kw.setdefault("tier", dtier)
            kw.setdefault("input_reply_target", row["reply_target"])
            result = await self.agent.run_turn(row["text"], session_id=sid, input_message_id=mid,
                                               input_meta={**meta, "queued_input": True}, handle=handle, **kw)
            return result
        except BaseException as exc:
            result = exc
            ended = "failed"  # 这一轮自己崩了（不是返回 error 状态）：队列里记失败，不再记成「处理过了」；用户点重试会把它放回排队
            raise
        finally:
            self.complete([mid], result)
            delivery = _annual_delivery_state(result, run, sid) if run.get("annual_report_trigger") else None
            with self.db.write() as c:
                c.execute("UPDATE hybrid_inputs SET status=?, reason_code=? WHERE message_id=?", (ended, "crashed" if ended == "failed" else None, mid))
                if delivery is not None:
                    qrow = c.execute("SELECT meta FROM hybrid_inputs WHERE message_id=?", (mid,)).fetchone()
                    qmeta = _json_of(qrow[0]) if qrow else {}
                    # 已经实际挂卡并持久化的成功事实优先于收尾异常/崩溃后的“未交付”推导。
                    old = (qmeta.get("delivery") or {}).get("annual_report") if isinstance(qmeta.get("delivery"), dict) else None
                    mrow = c.execute("SELECT meta FROM messages WHERE message_id=?", (mid,)).fetchone()
                    mmeta = _json_of(mrow[0]) if mrow else {}
                    m_old = (mmeta.get("delivery") or {}).get("annual_report") if isinstance(mmeta.get("delivery"), dict) else None
                    persisted = old if isinstance(old, dict) and old.get("delivered") is True else (
                        m_old if isinstance(m_old, dict) and m_old.get("delivered") is True else None)
                    if persisted is not None and not delivery.get("delivered"):
                        delivery = dict(persisted)
                    qmeta["delivery"] = {"annual_report": delivery}
                    c.execute("UPDATE hybrid_inputs SET meta=? WHERE message_id=?", (dumps(qmeta), mid))
                    self.store.message_meta_merge(mid, {"delivery": {"annual_report": delivery}}, role="user", c=c)
            if self.agent.turns.finish(handle, ended):  # 没走到 run_turn 就出错 / 被取消：句柄还在这里，交还后接着取；走到了的早由 run_turn 交还，这里是空操作
                self.open(sid)

    # ---------- 并入当前这一轮（M39，界面上叫「插入」）：排队行 run 列记 steer，下一个模型步之前由 claim_steers 一条条拿走 ----------
    def steer_target(self, sid: str) -> str | None:
        """这个会话现在能不能把新发的话并进正在跑的这一轮：返回这一轮的 turn_id，不能返回 None。
        不能：正在跑的不是可见回合（投递、交回、续跑）；准备重启；混合执行下会话不归本机。"""
        agent = self.agent
        if not agent.visible_busy(sid) or agent.delivering(sid) or self.draining() or not self.owned_here(sid):
            return None
        return (agent.turns.runs().get(sid) or {}).get("turn_id")

    def pending_meta(self, mid: str) -> dict | None:
        """排着的这一条的 meta（不在排队里返回 None）；要不要自己开一轮由入口层按 user_input.own_turn 判（队列不认识输入闸门）。"""
        row = self.db.one("SELECT meta FROM hybrid_inputs WHERE message_id=? AND status='queued'", (mid,))
        return None if row is None else json.loads(row["meta"] or "{}")

    def mark_steer(self, mid: str, turn_id: str) -> bool:
        """只有仍排队且允许并入的普通消息才能插入当前轮。"""
        with self.db.write() as c:
            row = c.execute("SELECT run FROM hybrid_inputs WHERE message_id=? AND status='queued'", (mid,)).fetchone()
            if row is None:
                return False
            run = _run_of(row["run"])
            if run.get("steer") or run.get("annual_report_trigger"):
                return False
            run.update(steer=True, steer_turn=turn_id)
            return c.execute("UPDATE hybrid_inputs SET run=? WHERE message_id=? AND status='queued'", (dumps(run), mid)).rowcount == 1

    def claim_steers(self, sid: str) -> list[dict]:
        """步首：同事务读取并认领排着、标了待并入的行（按先后），交出已认领的内容快照。
        认领同时清掉 was_queued：dequeued 由 deliver_steers 发这一次，之后不会再补发（块2，C2-14）。"""
        out = []
        with self.db.write() as c:
            for row in c.execute(f"SELECT * FROM hybrid_inputs WHERE session_id=? AND status='queued' ORDER BY {ORDER}", (sid,)).fetchall():
                if not _run_of(row["run"]).get("steer"):
                    continue
                if c.execute("UPDATE hybrid_inputs SET status='succeeded', was_queued=0 WHERE message_id=? AND status='queued'", (row["message_id"],)).rowcount != 1:
                    continue
                out.append(dict(row))
        return out

    def unclaim_steers(self, mids: list[str]) -> None:
        """claim_steers 认领了、但没能并进这一轮：状态退回 pending（待并入标记留着，收尾 release_steers 会去掉）。"""
        try:
            with self.db.write() as c:
                for mid in mids:
                    c.execute("UPDATE hybrid_inputs SET status='queued' WHERE message_id=? AND status='succeeded'", (mid,))
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:  # best-effort: 调用方正在把原来的错往上抛，这里再抛会盖掉它；退不回的那句话见 docs/design/errors.md「已知缺口」
            log.error("认领的待并入消息退不回排队：%r", e)

    def deliver_steers(self, sid: str, state: dict, ctx: "ToolContext") -> int:
        """步首：排着、标了待并入的用户消息交给这一轮（M39，界面上叫「插入」）。认领走输入队列（hybrid_inputs 的 UPDATE 只在那里），
        和「立即发送」/ 收尾接排队抢同一条只有一方拿到；拿到的消息时间改成此刻（排在上一步的工具结果之后），后面补一条隐藏的运行时说明。"""
        rows = self.claim_steers(sid)
        if not rows:
            return 0
        steer = {"turn_id": ctx.turn_id, "step": state.get("steps"), "state": "delivered"}
        try:
            ids = self.store.deliver_steered(sid, [r["message_id"] for r in rows], steer, prompts.render("blocks/runtime/steer").strip())
        except BaseException:
            self.unclaim_steers([r["message_id"] for r in rows])  # 认领了却没写进这一轮：退回排队，别让这句话悄悄丢掉
            raise
        state["all_ids"].extend(ids)
        state.setdefault("steered", []).extend(r["message_id"] for r in rows)
        ctx.turn.setdefault("steered_ids", []).extend(r["message_id"] for r in rows)  # 工具里查「并入这一轮的用户消息」用（tools.trigger_messages，M65）
        for row in rows:
            self.emit_dequeued(sid, row["message_id"], row["text"], {"target": {"kind": "turn", "id": ctx.turn_id}, "state": "delivered"})
        self.emit_queue(sid)
        return len(rows)

    def release_steers(self, sid: str) -> list[str]:
        """回合收尾（接排队之前）：这一轮没来得及并入、还带待并入标记的排队行去掉标记，留在排队列表里等下一轮（was_queued 补上，
        轮到时照常发那一次 dequeued）；发 chat.queue.updated，每条发一次 chat.steer.updated。"""
        rows = [(r["message_id"], r["run"]) for r in self.db.all("SELECT message_id, run FROM hybrid_inputs WHERE session_id=? AND status='queued'", (sid,))
                if _run_of(r["run"]).get("steer")]
        if not rows:
            return []
        try:
            with self.db.write() as c:
                for mid, raw in rows:
                    run = {k: v for k, v in _run_of(raw).items() if k not in ("steer", "steer_turn")}
                    # 退回排队：这一行从此确实在排队列表里，was_queued 补上——它入库时是待并入的（入库没发 queued:true，队列广播也没有），
                    # 轮到时端上要照常收到那一次 dequeued 把它从排队列表挪进聊天末尾（C2-14）。
                    c.execute("UPDATE hybrid_inputs SET run=?, was_queued=1 WHERE message_id=? AND status='queued'", (dumps(run), mid))
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:  # 原 best-effort 捕获，收窄后保持静默
            if storage_failure(e) is None:
                raise
            log.error("待并入的话退不回排队（session=%s）：%r", sid, e)
            return []
        self.emit_queue(sid)
        for mid, raw in rows:
            self._emit_steer(sid, mid, {**steer_of(_run_of(raw)), "state": "queued_for_next_turn"})
        return [m for m, _ in rows]

    def emit_dequeued(self, sid: str, mid: str, text: str, steer: dict | None = None) -> None:
        """排着的这条轮到了 / 并进了这一轮：端上把它从排队列表挪进聊天末尾（delta.message_start dequeued:true）。"""
        msg = self.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))
        atts = json.loads((msg or {}).get("meta") or "{}").get("attachments") or []
        self.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": mid, "role": "user", "text": text, "origin": "chat", "dequeued": True,
                                            **({"steer": steer} if steer else {}), **({"attachments": self._public_atts(atts)} if atts else {})})
        if steer:
            self._emit_steer(sid, mid, steer)

    def _emit_steer(self, sid: str, mid: str, steer: dict) -> None:
        self.bus.emit(CHAT_STEER_UPDATED, {"session_id": sid, "message_id": mid, "steer": steer})

    # ---------- 小接口：别的单元要动输入队列这张表时调这里（hybrid_inputs 只从本文件写） ----------
    def claim(self, mid: str) -> bool:
        """这一句由别处接走（手机任务）：排着（pending）的改成 delivered，之后不再起聊天回合。已经在跑 / 处理过了返回 False（同一句认领两次，第二次失败）。"""
        with self.db.write() as c:
            return c.execute("UPDATE hybrid_inputs SET status='succeeded' WHERE message_id=? AND status='queued'", (mid,)).rowcount == 1

    def release(self, mid: str) -> bool:
        """认领后又不要了（接走的没成）：delivered 放回 pending。"""
        with self.db.write() as c:
            return c.execute("UPDATE hybrid_inputs SET status='queued' WHERE message_id=? AND status='succeeded'", (mid,)).rowcount == 1

    def annotate(self, mid: str, **meta) -> bool:
        """排队那一行的 meta 里记几个键（起回合时读，如 steer_note）；没有这一行返回 False。"""
        row = self.db.one("SELECT meta FROM hybrid_inputs WHERE message_id=?", (mid,))
        if row is None:
            return False
        with self.db.write() as c:
            c.execute("UPDATE hybrid_inputs SET meta=? WHERE message_id=?", (json.dumps({**json.loads(row["meta"] or "{}"), **meta}, ensure_ascii=False), mid))
        return True

    def drop(self, *, session_ids: list[str] | None = None, ids: list[str] | None = None) -> int:
        """删排队的行（按会话或按消息）；返回删掉几行。"""
        n = 0
        with self.db.write() as c:
            for col, vals in (("session_id", session_ids), ("message_id", ids)):
                vals = list(vals or [])
                for i in range(0, len(vals), 500):
                    part = vals[i:i + 500]
                    mids = [r[0] for r in c.execute(f"SELECT message_id FROM hybrid_inputs WHERE {col} IN ({','.join('?' * len(part))})", part)]
                    self.db.after_commit(lambda mids=mids: self.complete(mids, {"status": "cancelled", "text": ""}))
                    n += c.execute(f"DELETE FROM hybrid_inputs WHERE {col} IN ({','.join('?' * len(part))})", part).rowcount or 0
        return n

    def drop_pending(self, sids: list[str]) -> int:
        """这些会话排着没回的话作废（status=dropped）：被停的那一轮收尾时不会再接着起。删会话 / 停回合前先调，删行由 forget 钩子做。"""
        if not sids:
            return 0
        try:
            with self.db.write() as c:
                mids = [r[0] for r in c.execute(f"SELECT message_id FROM hybrid_inputs WHERE status='queued' AND session_id IN ({','.join('?' * len(sids))})", tuple(sids))]
                self.db.after_commit(lambda: self.complete(mids, {"status": "cancelled", "text": ""}))
                return c.execute(f"UPDATE hybrid_inputs SET status='cancelled', reason_code='dropped' WHERE status='queued' AND session_id IN ({','.join('?' * len(sids))})", tuple(sids)).rowcount or 0
        except sqlite3.OperationalError as e:
            # 只有「没有排队表」算没事可做；作废没写进去时往上抛，删会话就此停下，免得被停的那一轮收尾把排着的话回进已删的会话
            if not missing_table(e):
                raise
            return 0

    def settle_running(self, delivered_sids: set[str] | None = None, *, hybrid: bool = False) -> None:
        """重启后「正在为它跑一轮」（running）的行：属于被打断那一轮的就算并进去了（delivered），其余改回排队（pending）。
        hybrid=True：桌面混合的本机 Core 按 hybrid_turns 里还在跑的会话判（这一轮由 _recover_interrupted 接着做的算并进去）。"""
        with self.db.write() as c:
            if hybrid:
                c.execute("UPDATE hybrid_inputs SET status=CASE WHEN session_id IN (SELECT session_id FROM hybrid_turns WHERE state='running') "
                          "THEN 'succeeded' ELSE 'queued' END WHERE status='running'")
                return
            for r in c.execute("SELECT message_id, session_id FROM hybrid_inputs WHERE status='running'").fetchall():
                c.execute("UPDATE hybrid_inputs SET status=? WHERE message_id=?", ("succeeded" if r[1] in (delivered_sids or ()) else "queued", r[0]))

    def deliver_pending(self, sid: str) -> None:
        """这个会话排着的话并进已经起的续跑那一轮（不回两遍）：pending 改成 delivered。"""
        with self.db.write() as c:
            c.execute("UPDATE hybrid_inputs SET status='succeeded' WHERE session_id=? AND status='queued'", (sid,))

    def upsert_row(self, row: dict, *, c=None) -> None:
        """镜像 / 搬数据时按行写入：只收本表的列（INPUT_COLS），未知列丢弃。
        已存在的行不再整行覆盖（块2，C2-06）：INSERT ... ON CONFLICT(message_id) DO NOTHING，状态只按偏序单调推进
        （queued < running < succeeded / cancelled）；正文、meta 只补给还排着的那一行。
        以前的 INSERT OR REPLACE 会把跑完的队列行改回 queued 再跑一遍，正文也一并被对端的旧副本盖掉。"""
        row = dict(row)
        if row.get("status") is not None:  # 对端同步来的行可能还带 pending / delivered / dropped：落库前换成统一词
            row["status"], code = vocab.convert("hybrid_inputs", str(row["status"]))
            if code and not row.get("reason_code"):
                row["reason_code"] = code
        keys = [k for k in row if k in INPUT_COLS]
        if not keys:
            return
        status = row.get("status")
        rank = STATUS_RANK.get(str(status), 3)

        def go(cx) -> None:
            cols, vals = list(keys), [row[k] for k in keys]
            if status == "queued" and "was_queued" not in keys:  # 对端排着的行：本地也会出现在排队列表里，轮到时照常发一次 dequeued
                cols, vals = [*cols, "was_queued"], [*vals, 1]
            cx.execute(f"INSERT INTO hybrid_inputs({','.join(cols)}) VALUES({','.join('?' for _ in cols)}) ON CONFLICT(message_id) DO NOTHING", vals)
            mid = row["message_id"]
            if status is not None:  # 状态只往后走：终态 / 运行态绝不回退
                cx.execute(f"UPDATE hybrid_inputs SET status=?, reason_code=COALESCE(?, reason_code) WHERE message_id=? AND {RANK_SQL} < ?",
                           (status, row.get("reason_code"), mid, rank))
            rest = [k for k in keys if k not in ("message_id", "status", "reason_code", "was_queued")]
            if rest:  # 还排着的那一行：正文 / meta / run 跟着对端走（已经开跑的行一个字都不动）
                cx.execute(f"UPDATE hybrid_inputs SET {','.join(f'{k}=?' for k in rest)} WHERE message_id=? AND status='queued'",
                           [row[k] for k in rest] + [mid])
            if status == "queued":
                cx.execute("UPDATE hybrid_inputs SET was_queued=1 WHERE message_id=? AND status='queued' AND was_queued=0", (mid,))

        if c is not None:
            go(c)
        else:
            with self.db.write() as cx:
                go(cx)

    async def preempt_then_kick(self, sid: str) -> None:
        """回执已经回了：撤下正在跑的主动投递回合（它收尾要等工具），再开用户这一轮。"""
        try:
            await self.agent.preempt_delivery(sid)
        finally:
            self.open(sid)


def _run_of(raw: str | None) -> dict:
    """hybrid_inputs.run 中的执行参数。"""
    try:
        return json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}


def _json_of(raw: str | None) -> dict:
    """hybrid_inputs.ack 里的回执快照；空的 / 坏掉的当没有（老行）。"""
    try:
        got = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _annual_delivery_state(result: object, run: dict, sid: str) -> dict:
    """把年报专用触发的实际交付结果记成独立于展示卡的结构化事实。"""
    if not isinstance(result, dict):
        return {"delivered": False, "status": "not_delivered"}
    if result.get("status") == "done":
        for p in result.get("presentations") or []:
            if not isinstance(p, dict) or p.get("session_id") not in (None, sid):
                continue
            data = p.get("data") if isinstance(p.get("data"), dict) else {}
            aid = data.get("artifact_id")
            if not isinstance(aid, str) or not aid:
                continue
            if (p.get("kind") == "html_widget" and data.get("annual_report") is True) or (p.get("kind") == "file" and data.get("kind") == "html"):
                return {
                    "delivered": True,
                    "status": "delivered",
                    "artifact_id": aid,
                    "presentation_id": p.get("presentation_id") or p.get("id"),
                    "message_id": p.get("host_message_id") or p.get("attached_to") or p.get("message_id"),
                }
    return {"delivered": False, "status": str(result.get("status") or "not_delivered")}


def steer_of(run: dict | None) -> dict | None:
    """排队行 run 列记的待并入：{target:{kind:"turn", id}, state:"queued"}；没标返回 None。"""
    if not run or not run.get("steer"):
        return None
    return {"target": {"kind": "turn", "id": run.get("steer_turn")}, "state": "queued"}
