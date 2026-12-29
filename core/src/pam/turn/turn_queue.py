# 输入队列：用户在 AI 正忙时发来的话先入库排队，轮到再一条一条开轮；含排队列表的增删、调序、置顶、编辑。
# 外部在用的名字（queued_row / open / result_of / run_input）不带下划线。hybrid_inputs 表归本单元所有。
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from contextlib import nullcontext
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from ..base import jsonx, locale as i18n
from ..base.rpc_base import RpcError
from .. import prompts
from ..chat.session_store import MAIN
from . import brief, reply_prefs
from ..store import tables
from ..store.db import dumps, missing_table, new_id, now, storage_failure
from ..store.events import CHAT_QUEUE_UPDATED, CHAT_STEER_UPDATED, DELTA_MESSAGE_START, DELTA_TURN_DONE, SESSIONS_UPDATED
from ..jobs import origins, vocab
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
# 待并入的消息也暂存为 queued，只能由目标回合认领，释放为普通排队后才能独立开轮。
_STARTABLE = f"session_id=? AND status='queued' AND COALESCE({jsonx.sql_meta('run', '$.steer')},0)=0"
ORDER_H = "COALESCE(h.sort_order, h.created_at), h.rowid"  # 和 messages 连查时（created_at 两边都有）
# 排队状态偏序（块2，C2-06）：只许往后走，终态 / 运行态绝不回退。镜像合并按它判能不能推进。
STATUS_RANK = {"queued": 1, "running": 2, "succeeded": 3, "cancelled": 3}
RANK_SQL = "CASE status WHEN 'queued' THEN 1 WHEN 'running' THEN 2 ELSE 3 END"
_NO_RUN = object()
_GATE_ORIGINS = frozenset({"chat", "side", "user", "upload", "artifact", "card_confirm", "feed", "idea"})


def _fallback_holds_owner_gate(origin: str | None) -> bool:
    return (origin or "chat") in _GATE_ORIGINS


def participant_sender(meta: dict | None, run: object = _NO_RUN) -> dict | None:
    """Participant HTTP 消息的发言人（{role, participant_id, display_name}，全部取服务端落库值）。
    传 run（实时 / 出队事件）时只认 run.origin == "participant"；meta 的 origin / identity 两项必须同时为
    "participant" 且 participant_id / display_name 是非空字符串，否则没有 sender（普通消息或任意 client meta 都不算）。
    不传 run 只给 chat.history 按已落库 meta 身份判断（messages 行没有 run 列）。"""
    if run is not _NO_RUN and (not isinstance(run, dict) or run.get("origin") != "participant"):
        return None
    if not isinstance(meta, dict) or meta.get("origin") != "participant" or meta.get("identity") != "participant":
        return None
    participant_id = meta.get("participant_id")
    display_name = meta.get("display_name")
    if not isinstance(participant_id, str) or not participant_id:
        return None
    if not isinstance(display_name, str) or not display_name.strip():
        return None
    return {"role": "participant", "participant_id": participant_id, "display_name": display_name}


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
                brief.discard_queued(d, c.execute(f"SELECT session_id, message_id FROM hybrid_inputs WHERE status='queued' AND rowid IN ({','.join('?' * len(part))})", part))
                c.execute(f"UPDATE hybrid_inputs SET text='', status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END, reason_code=CASE WHEN status='queued' THEN 'dropped' ELSE reason_code END WHERE rowid IN ({','.join('?' * len(part))})", part)
        n += len(gone)
    for part in scope.chunks(scope.sessions):
        with d.write() as c:
            n += c.execute(f"DELETE FROM hybrid_inputs WHERE session_id IN ({','.join('?' * len(part))})", part).rowcount or 0
    for part in scope.chunks(scope.messages):
        with d.write() as c:
            brief.discard_queued(d, c.execute(f"SELECT session_id, message_id FROM hybrid_inputs WHERE status='queued' AND message_id IN ({','.join('?' * len(part))})", part))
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


def ensure_schema(db, redactor=None, lang: str = "zh") -> None:
    """建表、补 reason_code / run / sort_order / was_queued / ack 列，并把老库的旧词换成统一词（静态语句；已是新词的行不匹配，重复打开无副作用）。"""
    db.ensure(SCHEMA, {"hybrid_inputs": {"reason_code": "TEXT", "run": "TEXT NOT NULL DEFAULT '{}'", "sort_order": "REAL",
                                         "was_queued": "INTEGER NOT NULL DEFAULT 0", "ack": "TEXT"}})
    with db.write() as c:
        c.execute("UPDATE hybrid_inputs SET status='queued' WHERE status='pending'")
        c.execute("UPDATE hybrid_inputs SET status='succeeded' WHERE status='delivered'")
        c.execute("UPDATE hybrid_inputs SET status='cancelled', reason_code='dropped' WHERE status='dropped'")
        c.execute("UPDATE hybrid_inputs SET sort_order=created_at WHERE sort_order IS NULL")  # 先后从 created_at 迁到 sort_order：只补空的，重复打开无副作用
    migrate_single_content(db, redactor=redactor, lang=lang)


def _fallback_redactor(db):
    """直接调 migrate_single_content(db) 的单元测试没有 App 装配好的 Redactor：给一份只按格式认密钥的默认遮盖器。"""
    from types import SimpleNamespace

    from ..guard.safety import Redactor

    return Redactor(SimpleNamespace(db=db, connectors=None, model_sources=None),
                    SimpleNamespace(providers=[], data_dir=None))


def migrate_single_content(db, redactor=None, lang: str = "zh") -> None:
    """一次性迁移旧点击正文：只改还没开轮的排队消息（队列里 status=queued 的，或消息 meta.queued=true 的），
    已执行的历史消息和隐藏运行记录一行不碰（user-input-gate.md §1）。历史行留着的旧键没有代码再读。
    只在开库的启动路径上跑：不能整表改写（messages 每改一行都要重建全文索引，几万行的库会让 Core 起不来）。"""
    from ..guard import credentials, safety

    from ..chat.session_store import message_patch_in

    if db.kv_get("migration.single_content.v1"):
        return
    old_meta_keys = ("card_do", "card_data", "_run")
    started_at = now()
    queued = db.all("SELECT message_id, text, meta, run FROM hybrid_inputs WHERE status='queued'")
    waiting = {r["message_id"] for r in queued}
    status_of = {r["message_id"]: r["status"] for r in db.all("SELECT message_id, status FROM hybrid_inputs")}
    pending_messages = [r for r in db.all("SELECT message_id, content, meta FROM messages "
                                          "WHERE CASE WHEN json_valid(meta) THEN json_extract(meta, '$.queued') END = 1")
                        if r["message_id"] not in waiting and status_of.get(r["message_id"], "queued") == "queued"]
    pending_messages += [r for mid in waiting if (r := db.one("SELECT message_id, content, meta FROM messages WHERE message_id=?", (mid,)))]
    if not queued and not pending_messages:
        db.kv_set("migration.single_content.v1", "done")
        log.info("消息正文迁移：没有排队中的消息，直接记完成（%.1f s）", now() - started_at)
        return

    def _meta_of(raw):
        return json.loads(raw or "{}")

    def _has_old_keys(meta) -> bool:
        return isinstance(meta, dict) and any(k in meta for k in old_meta_keys)

    # 先只读判断有没有行真的要被改写：已完成的历史行、meta 里没有旧键的排队行都不动，也就不必强制整库备份。
    queued_old_keys = {}
    needs_rewrite = False
    for row in queued:
        changed = _has_old_keys(_meta_of(row["meta"]))
        queued_old_keys[row["message_id"]] = (row["text"], changed)
        needs_rewrite = needs_rewrite or changed
    if not needs_rewrite:
        for row in pending_messages:
            meta = _meta_of(row["meta"])
            if isinstance(meta, dict) and meta.get("hidden") and meta.get("runtime") == "card_do":
                continue
            if row["message_id"] in queued_old_keys:
                text, queued_changed = queued_old_keys[row["message_id"]]
                if queued_changed or _has_old_keys(meta) or text != row["content"]:
                    needs_rewrite = True
                    break
            elif _has_old_keys(meta):
                needs_rewrite = True
                break
    if not needs_rewrite:
        db.kv_set("migration.single_content.v1", "done")
        log.info("消息正文迁移：没有需要改写的旧行，直接记完成（%.1f s）", now() - started_at)
        return

    # 改写前强制做可验证备份：任何一行旧正文都要能回退。备份失败（低磁盘 / 写失败 / 校验失败）直接中止迁移。
    try:
        backup = db._pre_upgrade_backup(db.one("PRAGMA user_version")["user_version"])
    except Exception as e:
        raise RuntimeError("消息正文迁移前备份失败，未迁移") from e
    if backup is None or not Path(backup).is_file():
        raise RuntimeError("消息正文迁移前备份失败，未迁移")
    if redactor is None:
        redactor = _fallback_redactor(db)

    def redact_text(text: str) -> str:
        text, _ = credentials.redact(text)
        return redactor.redact(text, lang)

    def convert(text, meta, pending):
        if not isinstance(meta, dict):
            meta = {}
        if not any(k in meta for k in old_meta_keys):
            return text, meta, {}, False
        ref = meta.pop("card_data", "")
        meta.pop("card_do", None)
        raw_run = meta.pop("_run", {}) if pending else {}
        run = raw_run if isinstance(raw_run, dict) else {}
        if pending:
            if ref:
                text += "\n\n" + ref
            if context := run.get("extra_system"):
                text += "\n\n" + safety.wrap_external(context, "灵感 / Inspiration")
            text = redact_text(text)  # 折叠进正文的旧卡 / 灵感先遮密钥，再同时写 hybrid_inputs 与 messages.content
            src = dict(meta.get("input") or {})
            was_tainted = src.pop("tainted", False)
            if was_tainted or safety.has_external(text):
                src["tainted"] = True
            if src:
                meta["input"] = src
        old_run = {k: v for k, v in run.items() if k in ("queued", "steer", "steer_turn", "origin", "idea_id", "goal_id", "llm_kind")}
        return text, meta, old_run, True

    with db.write() as c:
        converted = {}
        converted_changed = {}
        changed_queued = 0
        for row in queued:
            text, meta, old_run, changed = convert(row["text"], json.loads(row["meta"] or "{}"), True)
            if changed:
                # 保留这一行已有的独立 run 全部字段，只补旧 meta._run 里缺的值；没有旧键的行原样不动。
                merged_run = _run_of(row["run"])
                for k, v in old_run.items():
                    merged_run.setdefault(k, v)
                c.execute("UPDATE hybrid_inputs SET text=?, meta=?, run=? WHERE message_id=? AND status='queued'",
                          (text, dumps(meta), dumps(merged_run), row["message_id"]))
                changed_queued += 1
            converted[row["message_id"]] = (text, meta)
            converted_changed[row["message_id"]] = changed
        changed_messages = 0
        for row in pending_messages:
            meta = json.loads(row["meta"] or "{}")
            if meta.get("hidden") and meta.get("runtime") == "card_do":
                continue
            if row["message_id"] in converted:
                text, updated = converted[row["message_id"]]
                _, meta, _, changed = convert(row["content"], meta, False)
                meta.pop("_run", None)
                meta.update(updated)
                changed = changed or converted_changed.get(row["message_id"], False) or text != row["content"]
            else:
                text, meta, _, changed = convert(row["content"], meta, True)
            if not changed:
                continue
            message_patch_in(db, row["message_id"], content=text, meta=dumps(meta), c=c)
            changed_messages += 1
        db.kv_set("migration.single_content.v1", "done")
    log.info("消息正文迁移：改了 %d 条排队记录、%d 条消息（%.1f s）", changed_queued, changed_messages, now() - started_at)


class InputQueue:
    def __init__(self, app: "App", agent: "Agent"):
        self.app = app
        self.cfg = agent.cfg
        self.ws = agent.ws
        self.db = agent.db
        ensure_schema(self.db, redactor=getattr(app, "redactor", None), lang=i18n.effective(app))
        self.bus = agent.bus
        self.agent = agent
        self._results: dict[str, asyncio.Future] = {}
        self._queue_hold: dict[str, int] = {}  # 正在清空的会话（chat_clear）：每 session 引用计数，重叠 hold 各自释放
        self._opening: set[str] = set()  # 正在补位开轮的会话：防止 release 回调 / open 递归
        add_listener = getattr(self.agent.turns, "add_release_listener", None)
        if callable(add_listener):
            add_listener(self._on_turn_released)
        self._enrich_installed: bool | None = None

    def _ensure_turn_done_turn_id(self) -> None:
        """给 delta.turn_done 补上公共 turn_id（=触发本轮的用户消息 id）：Web 端并发多流按 turn_id 只结算自身回合。
        延后到运行时第一次入队 / 开轮再包 bus.enrich：App 装配时 card_menu 的 enricher 是在 Agent 构造之后装的，这里链式保留它。"""
        if self._enrich_installed:
            return
        self._enrich_installed = True
        bus = self.bus
        prev = getattr(bus, "enrich", None)

        def enrich(type_, payload):
            out = prev(type_, payload) if callable(prev) else payload
            if type_ == "delta.turn_done" and isinstance(out, dict) and not out.get("turn_id"):
                tid = self._done_turn_id(out)
                if tid:
                    out = {**out, "turn_id": tid}
            return out

        try:
            bus.enrich = enrich
        except (AttributeError, TypeError):
            self._enrich_installed = False

    def _done_turn_id(self, payload: dict) -> str | None:
        sid = payload.get("session_id")
        if not sid or self.db is None:
            return None
        mid = payload.get("user_message_id")
        try:
            if mid:
                row = self.db.one("SELECT turn_id, input_message_id FROM turns WHERE session_id=? AND input_message_id=? "
                                  "ORDER BY COALESCE(settled_at, created_at) DESC, rowid DESC LIMIT 1", (sid, mid))
            else:
                row = self.db.one("SELECT turn_id, input_message_id FROM turns WHERE session_id=? "
                                  "ORDER BY COALESCE(settled_at, created_at) DESC, rowid DESC LIMIT 1", (sid,))
        except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
            return None
        if not row:
            return None
        return row.get("input_message_id") or row.get("turn_id")

    # ---------- 用户的话：先入库排队，再一条一条开轮（T-001 / T-019 / T-020，docs/design/chat-queue.md） ----------
    # hybrid_inputs.status（13 词）：queued 排着（正在跑的那一轮看不到）/ running 正在为它跑一轮 / succeeded 处理过了（回过、或被手机任务接走）/ cancelled + reason_code=dropped 作废。
    # 先后按 hybrid_inputs.sort_order（拖动、立即发送只改它，不碰发言时间 created_at）；messages.created_at 轮到时才挪到末尾。
    def queue_input_tx(self, connection, sid: str, text: str, meta: dict, quote: str | None, cmid: str,
                       *, run: dict | None, queued: bool, created_at: float | None = None, ack: dict | None = None,
                       first_screen_consumed: bool = False, sort_order: float | None = None) -> tuple[str, list]:
        """事务内入队：只做 SQL（写 messages + hybrid_inputs），不通知、不开轮、不取消活动回合。
        在 db.write() 的连接上执行；返回 (message_id, effects)，effects 由 after_input_commit 在提交后执行。
        queued 只有一个含义：这句话排在排队列表里等下一轮（与回执里的 delivery == "queue" 同一件事）；
        标了待并入（run.steer）的那条不进排队列表——它马上并进正在跑的这一轮，端上不该多留一条排队项（BUG-47）。"""
        queued = bool(queued) and not (run or {}).get("steer")
        run_resolved = {**(run or {}), **({"queued": True} if queued else {})}
        timestamp = now() if created_at is None else created_at
        order = timestamp if sort_order is None else sort_order
        self.app.session_store.add_message(sid, "user", text, meta=meta, message_id=cmid, created_at=timestamp, reply_target=quote, c=connection)
        connection.execute("INSERT INTO hybrid_inputs(message_id,session_id,text,meta,reply_target,status,created_at,run,sort_order,was_queued,ack)"
                           " VALUES(?,?,?,?,?,'queued',?,?,?,?,?)",
                           (cmid, sid, text, dumps(meta), quote, timestamp, dumps(run_resolved), order,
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
        sender = participant_sender(meta, run_resolved)
        message_start_payload = {"session_id": sid, "message_id": mid, "role": "user", "text": text,
                                  "origin": run_resolved.get("origin") or "chat",  # 跨会话投递 / 后台提交带着自己的来源（comm / idea / workflow_done）
                                  **({"sender": sender} if sender else {}),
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
        self._ensure_turn_done_turn_id()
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
            # 入站历史边界：这条请求进来之前会话最大的消息序号；并发兄弟请求未完成的输出都排在它后面。
            intake_seq = self._intake_seq_tx(connection, sid)
            run = {**(run or {}), **({"intake_seq": intake_seq} if intake_seq is not None else {})}
            first_screen_consumed = False
            if sid == MAIN and not (meta or {}).get("hidden"):
                from ..onboarding.state import first_screen_consume_tx
                from ..chat import first_screen

                was_first_screen_pending = first_screen_consume_tx(connection)
                if first_screen.direct_action_of(run) and not was_first_screen_pending:
                    # 两台设备同时点击时，后到的旧按钮不能再变成一条普通聊天请求。

                    raise first_screen.starter_expired_error(self.app, "already_consumed")
                first_screen_consumed = was_first_screen_pending
            sort_order = None
            if queued and (run or {}).get("priority") in ("high", "steer", "interrupt"):
                first = connection.execute(
                    "SELECT MIN(COALESCE(sort_order, created_at)) FROM hybrid_inputs WHERE session_id=? AND status='queued'",
                    (sid,)).fetchone()[0]
                if first is not None:
                    sort_order = float(first) - 1e-3
            mid, effects = self.queue_input_tx(connection, sid, text, meta, reply_target, mid,
                                               run=run, queued=queued, created_at=created_at, ack=snapshot,
                                               first_screen_consumed=first_screen_consumed, sort_order=sort_order)
            self.db.after_commit(lambda _e=effects: self.after_input_commit(_e))
        return mid, snapshot, False

    def _intake_seq_tx(self, connection, sid: str) -> int | None:
        """入站历史边界（当前最大 session_seq）；没有该列 / 没有库返回 None。"""
        if self.db is None or "session_seq" not in tables.columns_of(self.db, "messages"):
            return None
        try:
            row = connection.execute("SELECT COALESCE(MAX(session_seq),0) FROM messages WHERE session_id=?", (sid,)).fetchone()
        except sqlite3.OperationalError as e:
            if not missing_table(e):
                raise
            return None
        return int(row[0] or 0) if row else 0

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

    def startable_count(self, sid: str) -> int:
        """只计占用新槽位的输入。待并入的答复在认领前仍由 waiting_ids 隔离。"""
        return self.db.one(f"SELECT COUNT(*) AS n FROM hybrid_inputs WHERE {_STARTABLE}", (sid,))["n"]

    def queue_items(self, sid: str) -> list[dict]:
        """排队列表（chat.queue.list / chat.queue.updated）：按要发的先后。"""
        out = []
        from ..chat import first_screen

        for r in self.db.all("SELECT h.message_id, h.text, h.run, m.meta FROM hybrid_inputs h JOIN messages m ON m.message_id=h.message_id "
                             "WHERE h.session_id=? AND h.status='queued' AND "
                             f"COALESCE({jsonx.sql_meta('h.meta', '$.hidden')},0)=0 ORDER BY {ORDER_H}", (sid,)):
            meta = jsonx.loads_obj(r["meta"], {})
            atts = meta.get("attachments") or []
            run = _run_of(r["run"])
            sender = participant_sender(meta, run)
            out.append({"message_id": r["message_id"], "text": r["text"], "delivery": "steer" if run.get("steer") else "queue",
                        **first_screen.projected_queue_fields(run),
                        **({"sender": sender} if sender else {}),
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
        with nullcontext(cx) if cx is not None else self.db.write() as c:
            if not c.execute("DELETE FROM hybrid_inputs WHERE message_id=? AND status='queued'", (mid,)).rowcount:
                return None
            brief.discard_queued(self.db, [(sid, mid)])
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
        first = self.db.one("SELECT MIN(COALESCE(sort_order, created_at)) AS t FROM hybrid_inputs WHERE session_id=? AND status='queued'",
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
            # 只有原始首屏按钮对应的请求可以直跑直接动作，编辑内容后按普通消息处理。
            run = _run_of(row["run"])
            if text != row["text"] or queued_meta.get("attachments"):
                from ..chat import first_screen

                run = first_screen.strip_direct_action(run)
                message_meta.pop("direct_action", None)
                queued_meta.pop("direct_action", None)
            if c.execute("UPDATE hybrid_inputs SET text=?, meta=?, run=? WHERE message_id=? AND status='queued'",
                         (text, dumps(queued_meta), dumps(run), mid)).rowcount != 1:
                raise KeyError("这条已经开始处理或已移除，改动未保存")
            self.app.session_store.message_patch(mid, content=text, meta=dumps(message_meta), c=c)
            brief.discard_queued(self.db, [(sid, mid)])
        self.emit_queue(sid)
        self.open(sid)
        return sid, text

    def hold_queue(self, sid: str, on: bool) -> None:
        """清空对话期间（chat_clear）先不取排队的下一条：每 session 引用计数，重叠 hold 各自释放，归零才接着取。
        停下的这一轮收尾时不接着发，等分界点记好再放开、有空槽就接着发。"""
        if on:
            self._queue_hold[sid] = self._queue_hold.get(sid, 0) + 1
            return
        left = self._queue_hold.get(sid, 0) - 1
        if left > 0:
            self._queue_hold[sid] = left
            return
        self._queue_hold.pop(sid, None)
        if self.waiting_ids(sid) and self.agent.turns.active_count(sid) < self.agent.turns.limit(sid):
            self.open(sid)

    def take_dequeued(self, mid: str) -> bool:
        """这条确实在排队列表里出现过（was_queued=1）：同事务把标记清掉并返回 True，端上因此只收到一次 dequeued。
        以前按「入库时间和现在之间有没有夹着别的消息」猜，猜错了就漏发或重发（块2，C2-14）。"""
        with self.db.write() as c:
            return c.execute("UPDATE hybrid_inputs SET was_queued=0 WHERE message_id=? AND was_queued=1", (mid,)).rowcount == 1

    def _participant_state(self, c, sid: str, meta: dict, run: dict) -> str | None:
        """队列行的 Participant 校验：非 Participant 返回 None（不查 participants 表）；
        严格 sender 或同一事务里的有效 participants 行（participant_id / session_id / owner_core / active / revoked_at IS NULL）
        缺失或失效返回 "invalid"，有效返回 "active"。"""
        meta = meta if isinstance(meta, dict) else {}
        run = run if isinstance(run, dict) else {}
        if not (run.get("origin") == "participant" or meta.get("origin") == "participant"
                or meta.get("identity") == "participant" or "participant_id" in meta):
            return None
        sender = participant_sender(meta, run)
        if sender is None:
            return "invalid"
        try:
            row = c.execute(
                "SELECT 1 AS x FROM participants WHERE participant_id=? AND session_id=? AND owner_core=? "
                "AND status='active' AND revoked_at IS NULL",
                (sender["participant_id"], sid, str(self.app.keys.host_id)),
            ).fetchone()
        except sqlite3.OperationalError as e:
            if not missing_table(e):
                raise
            return "invalid"
        return "active" if row is not None else "invalid"

    def _take_input(self, sid: str) -> dict | None:
        """排着的下一条，同事务读取正文并改成 running；没有返回 None。
        Participant 领取前在同一事务核验严格 sender 与有效 participants 行；缺失或失效只取消该行（保留历史展示、移出模型上下文），
        继续找下一条，不阻塞 Owner 和有效访客。"""
        if self._queue_hold.get(sid, 0) > 0:
            return None
        if not self.owned_here(sid):
            return None
        cancelled = False
        with self.db.write() as c:
            while True:
                row = c.execute(f"SELECT * FROM hybrid_inputs WHERE {_STARTABLE} ORDER BY {ORDER} LIMIT 1", (sid,)).fetchone()
                if row is None:
                    break
                meta, run = _json_of(row["meta"]), _run_of(row["run"])
                if self._participant_state(c, sid, meta, run) == "invalid":
                    if c.execute("UPDATE hybrid_inputs SET status='cancelled', reason_code='participant_revoked' "
                                 "WHERE message_id=? AND status='queued'", (row["message_id"],)).rowcount != 1:
                        row = None
                        break
                    self.store.message_patch(row["message_id"], compacted=1, c=c)
                    cancelled = True
                    continue
                if c.execute("UPDATE hybrid_inputs SET status='running' WHERE message_id=? AND status='queued'", (row["message_id"],)).rowcount != 1:
                    row = None
                else:
                    # 排队时入库的 user 消息拿的是排队那一刻的 session_seq / created_at；开轮前一起挪到此刻的队列尾部，
                    # 让它排在上一轮已落库的助手 / 工具消息之后（session_seq 排序与 clear 分界后的 created_at 顺序都正确）。
                    self.store.reallocate_seq(row["message_id"], c=c)
                break
            if cancelled:
                self.db.after_commit(lambda: self.emit_queue(sid))
        return None if row is None else dict(row)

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
        """排着的先不取：准备重启（重启后 resume_after_restart 接上，撤销排空时再取）；会话已归档；
        会话刚被删（排着的话已作废，不在删掉的对话里接着干）；清空对话 hold 期间不取。
        并发上限由 open 的 active_count < limit 判，不再「有任一活动 turn 就禁止开轮」。"""
        return (self.draining() or self.store.archived(sid) or self._queue_hold.get(sid, 0) > 0
                or not self.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,)))

    def _peek_intake_seq(self, sid: str) -> int | None:
        """下一条排队输入入站时记的 intake_seq（claim 时写进句柄，供历史按入站前状态过滤）。"""
        row = self.db.one(f"SELECT run FROM hybrid_inputs WHERE {_STARTABLE} ORDER BY {ORDER} LIMIT 1", (sid,))
        if not row:
            return None
        seq = _run_of(row.get("run")).get("intake_seq")
        return int(seq) if isinstance(seq, int) and not isinstance(seq, bool) else None

    def _head_waits_idle(self, sid: str) -> bool:
        """排在队首的是隐藏待办续跑（origin=todo）且会话还有活动回合：续跑等这一轮次全部收尾后再起，绝不和活动回合并发。"""
        if self.agent.turns.active_count(sid) <= 0:
            return False
        row = self.db.one(f"SELECT run FROM hybrid_inputs WHERE {_STARTABLE} ORDER BY {ORDER} LIMIT 1", (sid,))
        return bool(row) and _run_of(row.get("run")).get("origin") == "todo"

    def _bind_running_turn(self, mid: str, turn_id: str) -> None:
        """正在跑的这条输入归属哪个 handle（run_input finally 的 CAS 结算凭据）。"""
        with self.db.write() as c:
            row = c.execute("SELECT run FROM hybrid_inputs WHERE message_id=? AND status='running'", (mid,)).fetchone()
            if row is None:
                return
            run = _run_of(row[0])
            if run.get("turn_id") == turn_id:
                return
            run["turn_id"] = turn_id
            c.execute("UPDATE hybrid_inputs SET run=? WHERE message_id=? AND status='running'", (dumps(run), mid))

    def _restore_queued(self, sid: str, mid: str) -> None:
        """开轮中途出错：把已取出的输入立即恢复回 queued，槽位由 finish 释放，不再永久 Busy / 丢消息。"""
        try:
            with self.db.write() as c:
                c.execute("UPDATE hybrid_inputs SET status='queued', reason_code=NULL WHERE message_id=? AND status='running'", (mid,))
        except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # best-effort: 恢复排队输入失败只留日志，槽位仍由 finish 释放
            log.exception("恢复排队输入失败 session=%s mid=%s", sid, mid)
        try:
            self.emit_queue(sid)
        except (sqlite3.DatabaseError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, RpcError):
            log.exception("emit_queue after restore failed")

    def open(self, sid: str) -> asyncio.Task | None:
        """按并发额度持续领排队的输入开轮：active_count(sid) < 动态上限就一直填，直到满额 / 没排队 / 被 hold。
        先 claim 槽位再取输入；claim 之后任何一步抛错都立刻 finish 释放槽位并把已取出的输入恢复回 queued，根治异常永久 Busy。
        占到的句柄交给 run_input → run_turn，由 run_turn 在这一轮结束时交还；绝不先清槽再开新轮突破上限。"""
        if sid in self._opening:
            return None
        self._ensure_turn_done_turn_id()
        last_task: asyncio.Task | None = None
        self._opening.add(sid)
        try:
            while True:
                if self._hold_queue(sid):
                    break
                if self._head_waits_idle(sid):
                    break
                if self.agent.turns.active_count(sid) >= self.agent.turns.limit(sid):
                    break
                claimed = self.agent.turns.claim(sid, new_id("run"), intake_seq=self._peek_intake_seq(sid))
                if isinstance(claimed, Busy):
                    break
                row: dict | None = None
                t = None
                try:
                    row = self._take_input(sid)
                    if not row:
                        self.agent.turns.finish(claimed, "nothing_queued")
                        break
                    self._bind_running_turn(row["message_id"], claimed.turn_id)
                    t = self.app.hybrid.background(self.run_input(sid, row, claimed))
                    self.agent.turns.bind(claimed, t, row["message_id"], None, visible=None, run=None)
                    t.add_done_callback(partial(self._on_input_done, claimed, row))
                    last_task = t
                except (sqlite3.DatabaseError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, RpcError, asyncio.CancelledError) as exc:
                    if t is not None:
                        cancel = getattr(t, "cancel", None)
                        if callable(cancel):
                            try:
                                cancel()
                            except (AttributeError, RuntimeError, TypeError, ValueError):
                                pass
                    if row is not None:
                        self._restore_queued(sid, row["message_id"])
                    self.agent.turns.finish(claimed, "aborted")
                    log.exception("排队开轮失败（session=%s turn=%s）：已释放槽位并恢复排队", sid, claimed.turn_id)
                    break
        finally:
            self._opening.discard(sid)
        return last_task

    def _on_input_done(self, handle: TurnHandle, row: dict, task: asyncio.Task) -> None:
        """首次调度前取消不会进入 run_input 的 finally。已收尾的句柄由 finish 拒绝，不能再发终态。"""
        if not task.cancelled() or not self.agent.turns.finish(handle, "cancelled"):
            return
        sid, mid = handle.session_id, row["message_id"]
        run = _run_of(row["run"])
        result = {"session_id": sid, "status": "cancelled", "error": None, "text": ""}
        try:
            self._settle_input(handle, mid, run, result, "succeeded")
            self.release_steers(sid, handle.turn_id)
            how = self.agent.turns.stop_how_of(handle.turn_id)
            self.bus.emit(DELTA_TURN_DONE, {"session_id": sid, "turn_id": mid, "origin": run.get("origin") or handle.origin,
                                            "status": "cancelled", "error": None, **({"how": how} if how else {})})
            self.agent.emit_status(sid)
        finally:
            if self.waiting_ids(sid):
                self.open(sid)

    def _on_turn_released(self, sid: str) -> None:
        """槽位真正交还后：有待入槽的高优先级插入请求立刻优先补位（普通排队由收尾 / 各入口照常 open）。
        调用发生在 finish 之后，槽位已经真实释放，不会突破物理上限。"""
        if sid in self._opening or self._hold_queue(sid):
            return
        def kick() -> None:
            try:
                if sid in self._opening or self._hold_queue(sid):
                    return
                if not self._has_priority_waiting(sid):
                    return
                if self.agent.turns.active_count(sid) >= self.agent.turns.limit(sid):
                    return
                self.open(sid)
            except (sqlite3.DatabaseError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, RpcError):
                log.exception("释放后补位失败 session=%s", sid)
        try:
            # 让真正的收尾（turn_done / 排队状态结算）先走完，再在事件循环下一拍补位；无事件循环（纯同步单测）就直接补位。
            asyncio.get_running_loop().call_soon(kick)
        except RuntimeError:
            kick()
        except (AttributeError, TypeError, ValueError, asyncio.InvalidStateError):
            log.exception("释放后补位调度失败 session=%s", sid)

    def _has_priority_waiting(self, sid: str) -> bool:
        for r in self.db.all("SELECT run FROM hybrid_inputs WHERE session_id=? AND status='queued'", (sid,)):
            run = _run_of(r.get("run"))
            if run.get("priority") in ("high", "steer", "interrupt"):
                return True
        return False

    def mark_priority(self, mid: str, priority: str = "high") -> bool:
        """把排着的一条标成高优先级（立即发送 / Steer 挤掉最后一个在跑请求）：run 记 priority，位置排到最前。"""
        with self.db.write() as c:
            row = c.execute("SELECT session_id, run FROM hybrid_inputs WHERE message_id=? AND status='queued'", (mid,)).fetchone()
            if row is None:
                return False
            run = _run_of(row[1])
            run["priority"] = priority
            first = c.execute("SELECT MIN(COALESCE(sort_order, created_at)) FROM hybrid_inputs WHERE session_id=? AND status='queued' AND message_id<>?",
                              (row[0], mid)).fetchone()[0]
            own = c.execute("SELECT COALESCE(sort_order, created_at) FROM hybrid_inputs WHERE message_id=?", (mid,)).fetchone()[0]
            pos = float(own) if own is not None else 0.0
            if first is not None and pos > float(first):
                pos = float(first) - 1e-3
            return c.execute("UPDATE hybrid_inputs SET run=?, sort_order=? WHERE message_id=? AND status='queued'",
                             (dumps(run), pos, mid)).rowcount == 1

    def preempt_handle(self, handle: TurnHandle, how: str = "follow_up") -> bool:
        """定向停某一个活动句柄（只停它，不影响同会话兄弟 turn）：置 cancel_event + 落 stop_how，并取消它的任务。
        这里绝不清 slot / 不开新轮；等这次运行自己真正收尾 finish 释放槽位后，再由 open 领高优先级插入请求。"""
        if not self.agent.turns.cancel(handle, how):
            return False
        t = self.agent.turns.task_of(handle)
        if t is not None and not t.done():
            t.cancel()
        return True

    def preempt_last(self, sid: str, how: str = "follow_up") -> TurnHandle | None:
        """定向取消最后一个可抢占的活动用户 turn handle；没有可抢占的返回 None。"""
        handle = self.agent.turns.last_preemptible_handle(sid)
        if handle is not None and self.preempt_handle(handle, how):
            return handle
        return None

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
                     input_message_id: str | None = None, front: bool = False, **turn) -> dict:
        """用户会话里的后台回合也普通入队，轮到后返回结果。
        镜像（对端 Core 转发过来的那条，带它自己的 message_id）与后台提交走同一个入口（块2，C2-04）：
        去重、校验、双表落库都在 intake 的同一个写事务里——对端重发不会把已经处理过的队列行改回 queued 再跑一遍。
        front=True：把这一条排到当前排队最前（重启自动续跑的隐藏输入不能被留下的普通排队行挡住），
        即使会话已被先占了（如 comm.resume）；不改其他行的位置。"""
        meta = {**(input_meta or {}), **({"hidden": True} if turn.get("hidden_input") else {})}
        queued = (self.draining() or self.agent.turns.active_count(session_id) >= self.agent.turns.limit(session_id)
                  or (turn.get("origin") == "todo" and self.agent.turns.active_count(session_id) > 0))
        mid, _snapshot, duplicate = self.intake(session_id, text, meta, None, input_message_id, run=turn, queued=queued,
                                                ack={"delivery": "queue" if queued else "start", **({"queued": True} if queued else {})})
        if duplicate:  # 这句话已经在处理 / 处理过了：不重跑，回它现在的状态
            status = (self.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (mid,)) or {}).get("status")
            if status != "queued":
                return {"session_id": session_id, "message_id": mid, "status": status or "succeeded", "duplicate": True}
        if front and not duplicate:
            with self.db.write() as c:
                other = c.execute("SELECT MIN(COALESCE(sort_order, created_at)) FROM hybrid_inputs "
                                  "WHERE session_id=? AND status='queued' AND message_id<>?", (session_id, mid)).fetchone()[0]
                if other is not None:
                    c.execute("UPDATE hybrid_inputs SET sort_order=? WHERE message_id=? AND status='queued'", (float(other) - 1e-3, mid))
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
                sender = participant_sender(meta, run)
                self.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": mid, "role": "user", "text": (msg or {}).get("content") or row["text"],
                                                    "origin": "chat", "dequeued": True, **({"sender": sender} if sender else {}),
                                                    **({"attachments": self._public_atts(atts)} if atts else {})})
                self.emit_queue(sid)
            dtier = meta.pop("delegated_tier", None)  # 点了「好，去办」排着的那一句：轮到时照交办档（jobs.delegated.root，proactive_exits._claim 记的）
            # 排队时记在 run 列的开轮参数（通道、点子 / 目标、llm_kind，submit 记的整组开轮参数）：轮到时照原样带上（点子排着、轮到仍按点子通道跑）
            from ..chat import first_screen

            action = first_screen.direct_action_of(run)
            kw = {k: v for k, v in run.items() if k not in ("queued", "steer", "steer_turn", "first_screen", "first_screen_id", "direct_action", "intake_seq", "priority", "admit", "turn_id")}
            kw = first_screen.strip_direct_action(kw)
            if action:
                kw["direct_action"] = action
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
            self._settle_input(handle, mid, run, result, ended)
            if self.agent.turns.finish(handle, ended):  # 没走到 run_turn 就出错 / 被取消：句柄还在这里，交还后接着取；走到了的早由 run_turn 交还，这里是空操作
                self.open(sid)

    def _settle_input(self, handle: TurnHandle, mid: str, run: dict, result: dict | BaseException, ended: str) -> None:
        sid = handle.session_id
        self.complete([mid], result)
        from ..chat import first_screen

        action = first_screen.direct_action_of(run)
        owner = action.get("owner") if action else None
        delivery = _direct_delivery_state(result, action, sid) if owner else None
        with self.db.write() as c:
            # (handle, input_id) CAS 结算：只认还处于 running 且归属本 handle 的队列行；
            # 被抢占 / 重试 / 换新轮的迟到 finally 绝不覆盖新状态与交付事实。
            cur = c.execute("SELECT status, run FROM hybrid_inputs WHERE message_id=?", (mid,)).fetchone()
            cur_run = _run_of(cur[1]) if cur else {}
            owned = bool(cur and cur[0] == "running" and (not cur_run.get("turn_id") or cur_run.get("turn_id") == handle.turn_id))
            if owned:
                c.execute("UPDATE hybrid_inputs SET status=?, reason_code=? WHERE message_id=? AND status='running'",
                          (ended, "crashed" if ended == "failed" else None, mid))
                # 首次调度前取消会收到 cancelled，开轮准备中被停止则直接抛 CancelledError。
                if (isinstance(result, dict) and result.get("status") == "cancelled"
                        or isinstance(result, asyncio.CancelledError) and handle.cancelled):
                    brief.discard_queued(self.db, [(sid, mid)])
            if owned and delivery is not None:
                qrow = c.execute("SELECT meta FROM hybrid_inputs WHERE message_id=?", (mid,)).fetchone()
                qmeta = _json_of(qrow[0]) if qrow else {}
                qdelivery = qmeta.get("delivery") if isinstance(qmeta.get("delivery"), dict) else {}
                # 已经实际挂卡并持久化的成功事实优先于收尾异常/崩溃后的“未交付”推导。
                old = qdelivery.get(owner)
                mrow = c.execute("SELECT meta FROM messages WHERE message_id=?", (mid,)).fetchone()
                mmeta = _json_of(mrow[0]) if mrow else {}
                mdelivery = mmeta.get("delivery") if isinstance(mmeta.get("delivery"), dict) else {}
                m_old = mdelivery.get(owner)
                persisted = old if isinstance(old, dict) and old.get("delivered") is True else (
                    m_old if isinstance(m_old, dict) and m_old.get("delivered") is True else None)
                if persisted is not None and not delivery.get("delivered"):
                    delivery = dict(persisted)
                qmeta["delivery"] = {**qdelivery, owner: delivery}
                c.execute("UPDATE hybrid_inputs SET meta=? WHERE message_id=?", (dumps(qmeta), mid))
                self.store.message_meta_merge(mid, {"delivery": {**mdelivery, owner: delivery}}, role="user", c=c)

    # ---------- 并入当前这一轮（M39，界面上叫「插入」）：排队行 run 列记 steer，下一个模型步之前由 claim_steers 一条条拿走 ----------
    def steer_target(self, sid: str, *, pending: list[dict] | None = None) -> str | None:
        """这个会话现在能不能把新发的话并进正在跑的这一轮：返回这一轮的 turn_id，不能返回 None。
        不能：正在跑的不是可见回合（投递、交回、续跑）、来源不持有 Owner 前台让路权（Participant / Comm / Hook 等）；准备重启；混合执行下会话不归本机。"""
        agent = self.agent
        if agent.delivering(sid) or self.draining() or not self.owned_here(sid):
            return None
        holds = getattr(origins, "holds_owner_gate", _fallback_holds_owner_gate)
        if pending:
            # 并发时，最后开跑的可能是另一件事。优先交给正在等卡的可见用户回合。
            owners = {card.get("turn_id") for card in pending}
            for slot in reversed(agent.turns.active_slots(sid)):
                if (slot.handle.turn_id in owners and slot.visible and not slot.handle.cancelled
                        and holds((slot.run or {}).get("origin") or slot.handle.origin)):
                    return slot.handle.turn_id
        if not agent.visible_busy(sid):
            return None
        run = agent.turns.runs().get(sid) or {}
        holder = agent.turns.holder(sid)
        origin = run.get("origin") or (holder.origin if holder is not None else None)
        if not holds(origin):
            return None
        return run.get("turn_id")

    def pending_meta(self, mid: str) -> dict | None:
        """排着的这一条的 meta（不在排队里返回 None）；要不要自己开一轮由入口层按 user_input.own_turn 判（队列不认识输入闸门）。"""
        row = self.db.one("SELECT meta FROM hybrid_inputs WHERE message_id=? AND status='queued'", (mid,))
        return None if row is None else json.loads(row["meta"] or "{}")

    def mark_steer(self, mid: str, turn_id: str) -> bool:
        """只有仍排队且允许并入的普通消息才能插入当前轮；Participant 行不并入当前回合。"""
        with self.db.write() as c:
            row = c.execute("SELECT session_id, meta, run FROM hybrid_inputs WHERE message_id=? AND status='queued'", (mid,)).fetchone()
            if row is None:
                return False
            run = _run_of(row["run"])
            if self._participant_state(c, row["session_id"], _json_of(row["meta"]), run) is not None:
                return False
            if not isinstance(run, dict):
                run = {}
            from ..chat import first_screen

            if run.get("steer") or first_screen.direct_action_of(run):
                return False
            run.update(steer=True, steer_turn=turn_id)
            return c.execute("UPDATE hybrid_inputs SET run=? WHERE message_id=? AND status='queued'", (dumps(run), mid)).rowcount == 1

    def _claim_steers_tx(self, c, sid: str, turn_id: str | None = None) -> list[dict]:  # default-ok: None = 不限回合（只供 claim_steers 透传；正式路径显式传 turn_id）
        """在已打开的写事务里认领待并入的行：只做 SQL，供 claim_steers 与 deliver_steers 共用同一笔事务。"""
        out = []
        for row in c.execute(f"SELECT * FROM hybrid_inputs WHERE session_id=? AND status='queued' ORDER BY {ORDER}", (sid,)).fetchall():
            run = _run_of(row["run"])
            if not isinstance(run, dict) or not run.get("steer"):
                continue
            if turn_id is not None and run.get("steer_turn") != turn_id:
                continue
            if self._participant_state(c, sid, _json_of(row["meta"]), run) is not None:
                continue
            if c.execute("UPDATE hybrid_inputs SET status='succeeded', was_queued=0 WHERE message_id=? AND status='queued'", (row["message_id"],)).rowcount != 1:
                continue
            out.append(dict(row))
        return out

    def claim_steers(self, sid: str, turn_id: str | None = None) -> list[dict]:  # default-ok: None = 不限回合（领取本会话全部待并入行，保留既有直接调用）
        """步首：同事务读取并认领排着、标了待并入的行（按先后），交出已认领的内容快照。
        认领同时清掉 was_queued：dequeued 由 deliver_steers 发这一次，之后不会再补发（块2，C2-14）。Participant 行不并入。
        给了 turn_id 就只认领 steer_turn == turn_id 的行：别的回合标下的补充消息绝不越权领走。"""
        with self.db.write() as c:
            return self._claim_steers_tx(c, sid, turn_id)

    def deliver_steers(self, sid: str, state: dict, ctx: "ToolContext") -> int:
        """步首：排着、标了待并入的用户消息交给这一轮（M39，界面上叫「插入」）。认领走输入队列（hybrid_inputs 的 UPDATE 只在那里），
        和「立即发送」/ 收尾接排队抢同一条只有一方拿到；拿到的消息时间改成此刻（排在上一步的工具结果之后），后面补一条隐藏的运行时说明。
        认领、消息更新与隐藏说明在同一个 db.write() 事务里完成：任一步失败整批回滚，并把这一轮的待并入行退回普通排队，不丢消息。"""
        steer = {"turn_id": ctx.turn_id, "step": state.get("steps"), "state": "delivered"}
        note = prompts.render("blocks/runtime/steer").strip()
        try:
            with self.db.write() as c:
                rows = self._claim_steers_tx(c, sid, ctx.turn_id)
                if not rows:
                    return 0
                ids = self.store.deliver_steered(sid, [r["message_id"] for r in rows], steer, note, c=c)
        except BaseException:
            self.release_steers(sid, ctx.turn_id)  # 认领/写入没成：这一轮的待并入退回普通排队，别让这句话悄悄丢掉
            raise
        state["all_ids"].extend(ids)
        state.setdefault("steered", []).extend(r["message_id"] for r in rows)
        ctx.turn.setdefault("steered_ids", []).extend(r["message_id"] for r in rows)  # 工具里查「并入这一轮的用户消息」用（tools.trigger_messages，M65）
        for row in rows:
            self.emit_dequeued(sid, row["message_id"], row["text"], {"target": {"kind": "turn", "id": ctx.turn_id}, "state": "delivered"})
        self.emit_queue(sid)
        return len(rows)

    def _ending_turn_id(self, sid: str) -> str | None:
        """当前会话正在跑（或刚收尾）的回合号：收尾时句柄已交还，从 turns 账本取最近一条。"""
        active = self.agent.turns.turn_id(sid)
        if active:
            return active
        try:
            row = self.db.one("SELECT turn_id FROM turns WHERE session_id=? "
                              "ORDER BY COALESCE(settled_at, created_at) DESC, rowid DESC LIMIT 1", (sid,))
        except sqlite3.OperationalError as e:
            if not missing_table(e):
                raise
            row = None
        return row["turn_id"] if row else None

    def release_steers(self, sid: str, turn_id: str | None = None) -> list[str]:  # default-ok: None = 不指定回合时只释放刚从回合账本认出的那一轮
        """回合收尾（接排队之前）：这一轮没来得及并入、还带待并入标记的排队行去掉标记，留在排队列表里等下一轮（was_queued 补上，
        轮到时照常发那一次 dequeued）；发 chat.queue.updated，每条发一次 chat.steer.updated。
        给了 turn_id（或能从回合账本认出刚收尾的这一轮）就只释放 steer_turn == turn_id 的行，不碰别的回合的补充消息。"""
        scope = turn_id if turn_id is not None else self._ending_turn_id(sid)
        rows = [(r["message_id"], r["run"]) for r in self.db.all("SELECT message_id, run FROM hybrid_inputs WHERE session_id=? AND status='queued'", (sid,))
                if _run_of(r["run"]).get("steer") and (scope is None or _run_of(r["run"]).get("steer_turn") == scope)]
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
        meta = json.loads((msg or {}).get("meta") or "{}")
        atts = meta.get("attachments") or []
        qrow = self.db.one("SELECT run FROM hybrid_inputs WHERE message_id=?", (mid,))
        sender = participant_sender(meta, _run_of((qrow or {}).get("run")))
        self.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": mid, "role": "user", "text": text, "origin": "chat", "dequeued": True,
                                            **({"sender": sender} if sender else {}),
                                            **({"steer": steer} if steer else {}), **({"attachments": self._public_atts(atts)} if atts else {})})
        if steer:
            self._emit_steer(sid, mid, steer)

    def _emit_steer(self, sid: str, mid: str, steer: dict) -> None:
        self.bus.emit(CHAT_STEER_UPDATED, {"session_id": sid, "message_id": mid, "steer": steer})

    # ---------- 小接口：别的单元要动输入队列这张表时调这里（hybrid_inputs 只从本文件写） ----------
    def claim(self, mid: str) -> bool:
        """这一句由别处接走（手机任务）：排着（pending）的改成 delivered，之后不再起聊天回合。已经在跑 / 处理过了返回 False（同一句认领两次，第二次失败）。Participant 行不接走，留给自己的无工具回合。"""
        with self.db.write() as c:
            row = c.execute("SELECT session_id, meta, run FROM hybrid_inputs WHERE message_id=? AND status='queued'", (mid,)).fetchone()
            if row is None:
                return False
            if self._participant_state(c, row["session_id"], _json_of(row["meta"]), _run_of(row["run"])) is not None:
                return False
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
                    rows = c.execute(f"SELECT session_id, message_id, status FROM hybrid_inputs WHERE {col} IN ({','.join('?' * len(part))})", part).fetchall()
                    mids = [mid for _, mid, _ in rows]
                    brief.discard_queued(self.db, ((sid, mid) for sid, mid, status in rows if status == "queued"))
                    self.db.after_commit(lambda mids=mids: self.complete(mids, {"status": "cancelled", "text": ""}))
                    n += c.execute(f"DELETE FROM hybrid_inputs WHERE {col} IN ({','.join('?' * len(part))})", part).rowcount or 0
        return n

    def drop_pending(self, sids: list[str]) -> int:
        """这些会话排着没回的话作废（status=dropped）：被停的那一轮收尾时不会再接着起。删会话 / 停回合前先调，删行由 forget 钩子做。"""
        if not sids:
            return 0
        try:
            with self.db.write() as c:
                rows = c.execute(f"SELECT session_id, message_id FROM hybrid_inputs WHERE status='queued' AND session_id IN ({','.join('?' * len(sids))})", tuple(sids)).fetchall()
                mids = [mid for _, mid in rows]
                brief.discard_queued(self.db, rows)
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
        """显式保留的辅助入口（只在调用方明确要求整队合并时使用）：这个会话排着的话并进已经起的续跑那一轮（不回两遍）：pending 改成 delivered；Participant 行不并入，留给自己无工具回合。
        重启恢复不再调它（会连普通排队一起消耗）；恢复主流程用 recover_for_resume 只消费明确属于被打断那一轮的补充。"""
        with self.db.write() as c:
            for row in c.execute("SELECT message_id, meta, run FROM hybrid_inputs WHERE session_id=? AND status='queued'", (sid,)).fetchall():
                if self._participant_state(c, sid, _json_of(row["meta"]), _run_of(row["run"])) is not None:
                    continue
                c.execute("UPDATE hybrid_inputs SET status='succeeded' WHERE message_id=? AND status='queued'", (row["message_id"],))

    def recover_for_resume(self, sid: str, interrupted_turn_id: str | None) -> dict:
        """重启恢复（自动续跑前）区分普通排队与定向补充：
        - 明确并进被打断那一轮（steer 且 steer_turn == interrupted_turn_id）→ 记为已交付（succeeded + 消息 meta.steer.recovered），随续跑轮一起消费；
        - 其他带待并入标记（steer 但目标缺失或不匹配）→ 去掉标记退回普通排队（was_queued=1），等下一轮正常处理；
        - 普通排队行原样保留（sort_order 不动）；Participant 行完全不动（留给自己的无工具回合）。
        返回 {"delivered": [...], "released": [...], "kept": [...]}。"""
        out: dict = {"delivered": [], "released": [], "kept": []}
        released: list[tuple[str, dict]] = []
        delivered: list[str] = []
        with self.db.write() as c:
            for row in c.execute(f"SELECT * FROM hybrid_inputs WHERE session_id=? AND status='queued' ORDER BY {ORDER}", (sid,)).fetchall():
                mid = row["message_id"]
                meta = _json_of(row["meta"])
                run = _run_of(row["run"])
                if not isinstance(run, dict):
                    run = {}
                if self._participant_state(c, sid, meta, run) is not None:
                    out["kept"].append(mid)
                    continue
                if not run.get("steer"):
                    out["kept"].append(mid)
                    continue
                if interrupted_turn_id is not None and run.get("steer_turn") == interrupted_turn_id:
                    steer = {"turn_id": interrupted_turn_id, "state": "delivered", "recovered": True}
                    if c.execute("UPDATE hybrid_inputs SET status='succeeded', was_queued=0 WHERE message_id=? AND status='queued'", (mid,)).rowcount != 1:
                        continue
                    self.store.message_meta_merge(mid, {"steer": steer}, c=c)
                    delivered.append(mid)
                    out["delivered"].append(mid)
                else:
                    clean = {k: v for k, v in run.items() if k not in ("steer", "steer_turn")}
                    c.execute("UPDATE hybrid_inputs SET run=?, was_queued=1 WHERE message_id=? AND status='queued'", (dumps(clean), mid))
                    released.append((mid, steer_of(run) or {}))
                    out["released"].append(mid)
        if delivered or released:
            self.emit_queue(sid)
        for mid in delivered:
            self._emit_steer(sid, mid, {"target": {"kind": "turn", "id": interrupted_turn_id}, "state": "delivered", "recovered": True})
        for mid, steer in released:
            self._emit_steer(sid, mid, {**steer, "state": "queued_for_next_turn"})
        return out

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


def _direct_delivery_state(result: object, action: dict | None, sid: str) -> dict:
    """把直接动作的实际交付结果记成独立于展示卡的结构化事实（按 owner 分别合并到消息 meta）。"""
    if not isinstance(result, dict):
        return {"delivered": False, "status": "not_delivered"}
    owner = (action or {}).get("owner")
    facts = result.get("delivery_facts") if isinstance(result.get("delivery_facts"), dict) else {}
    known = facts.get(owner) if owner else None
    if isinstance(known, dict) and known.get("delivered") is True:
        return dict(known)
    if result.get("status") == "done":
        from ..chat import first_screen

        provider = first_screen.direct_action_provider(owner)
        fn = getattr(provider, "delivery_from_presentation", None) if provider is not None else None
        for p in result.get("presentations") or []:
            if not isinstance(p, dict) or p.get("session_id") not in (None, sid) or not callable(fn):
                continue
            fact = fn(p, sid)
            if isinstance(fact, dict) and fact.get("delivered") is True:
                return dict(fact)
    return {"delivered": False, "status": str(result.get("status") or "not_delivered")}


def steer_of(run: dict | None) -> dict | None:
    """排队行 run 列记的待并入：{target:{kind:"turn", id}, state:"queued"}；没标返回 None。"""
    if not run or not run.get("steer"):
        return None
    return {"target": {"kind": "turn", "id": run.get("steer_turn")}, "state": "queued"}
