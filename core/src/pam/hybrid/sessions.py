# 会话单写者：云端租约/epoch fencing 与本机独立日志，不接收 SQL 或文件操作。
# 用法：SessionOwners(app).claim/push/release；SessionLog(app).begin/pending/ack。
# 依赖：现有 DB；RPC 鉴权、续跑与上传循环由 app.hybrid 接线。
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import time
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from ..store import ledger, tables
from ..store.db import dumps, now

if TYPE_CHECKING:
    from ..app import App

LEASE_S = 60
STOP_EARLY_S = 10
MAX_BATCH = 1000
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}\Z")
# 镜像的表和列白名单在登记表（tables.MIRROR_COLS）：已部署版本没有的迁移列不接收，不凭请求扩充表结构。
SESSION_TABLES = tables.MIRROR_TABLES
OWNER_SCHEMA = """
CREATE TABLE IF NOT EXISTS session_owner (
 session_id TEXT PRIMARY KEY, owner TEXT NOT NULL, epoch INTEGER NOT NULL,
 lease_until REAL NOT NULL DEFAULT 0, uploaded_upto INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS session_push_receipts (
 origin_core TEXT NOT NULL, session_id TEXT NOT NULL, lseq INTEGER NOT NULL,
 epoch INTEGER NOT NULL, digest TEXT NOT NULL, outcome TEXT NOT NULL,
 PRIMARY KEY(origin_core,session_id,lseq));
CREATE TABLE IF NOT EXISTS session_conflicts (
 origin_core TEXT NOT NULL, session_id TEXT NOT NULL, lseq INTEGER NOT NULL,
 epoch INTEGER NOT NULL, tbl TEXT NOT NULL, op TEXT NOT NULL, row_json TEXT NOT NULL,
 ts REAL NOT NULL, PRIMARY KEY(origin_core,session_id,lseq));
"""
LOG_SCHEMA = """
CREATE TABLE IF NOT EXISTS session_log (
 lseq INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, epoch INTEGER NOT NULL,
 tbl TEXT NOT NULL, op TEXT NOT NULL, row_json TEXT NOT NULL, ts REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_session_log_pending ON session_log(session_id,lseq);
CREATE TABLE IF NOT EXISTS session_local_owner (
 session_id TEXT PRIMARY KEY, epoch INTEGER NOT NULL, lease_until REAL NOT NULL);
CREATE TABLE IF NOT EXISTS session_log_ack (session_id TEXT PRIMARY KEY, upto INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS session_log_control (id INTEGER PRIMARY KEY CHECK(id=1), applying INTEGER NOT NULL DEFAULT 0);
INSERT OR IGNORE INTO session_log_control(id,applying) VALUES(1,0);
"""


def set_applying(c: sqlite3.Connection, applying: bool) -> None:
    """会话变更记录的触发器开关（session_log_control）：换数据、重置、套用对端的行时关掉，这些写入不记进待上送日志。表还没建时什么也不做。"""
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_log_control'").fetchone():
        c.execute("UPDATE session_log_control SET applying=? WHERE id=1", (int(applying),))


def table_info(conn: sqlite3.Connection, t: str) -> tuple[list[str], list[str]]:
    info = conn.execute(f'PRAGMA table_info("{t}")').fetchall()
    cols = [r[1] for r in info]
    pk = [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]]
    return cols, pk


def apply_row(app: "App", c: sqlite3.Connection, tbl: str, op: str, data: dict, cache: dict) -> None:
    if tbl not in cache:
        cache[tbl] = table_info(c, tbl) if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)).fetchone() else None
    info = cache[tbl]
    if not info:
        return  # 本地没有这张表（版本差异）：跳过
    cols, pk = info
    old = data.get("old")
    row = data.get("row")
    if old and (op == "delete" or (row and any(row.get(k) != old.get(k) for k in pk))):
        tables.delete_where(app, tbl, {k: old.get(k) for k in pk}, c=c)
    if op == "upsert" and row:
        tables.upsert_row(app, tbl, row, c=c)


def apply_session_row(app: "App", c: sqlite3.Connection, tbl: str, op: str, data: dict, cache: dict, ts: float = 0) -> bool:
    """会话上送：更新时间不倒退，审批的已决定状态不可被待定或另一决定覆盖。"""
    row, old = data.get("row") or {}, data.get("old") or {}
    key = {"sessions": "session_id", "todos": "session_id", "messages": "message_id", "presentations": "presentation_id",
           "approvals": "approval_id"}.get(tbl)
    if key and (row or old).get(key) is not None:
        current = c.execute(f'SELECT * FROM "{tbl}" WHERE "{key}"=?', ((row or old)[key],)).fetchone()
        if current:
            cur = dict(current)
            if tbl == "approvals" and cur.get("invocation_id") and cur.get("executor") == "core":
                return False  # 执行 Core 的请求只接 tools.approve，不让显示副本覆盖执行状态
            if tbl == "approvals" and cur["status"] != "pending":
                if op == "delete" or row.get("status", "pending") != cur["status"]:
                    return False
                if float(row.get("decided_at") or 0) < float(cur.get("decided_at") or 0):
                    return False
            if tbl == "presentations" and "state_seq" in cur and "state_seq" in row:
                incoming_seq, current_seq = int(row.get("state_seq") or 0), int(cur.get("state_seq") or 0)
                if incoming_seq < current_seq:
                    return False
                if incoming_seq > current_seq:
                    apply_row(app, c, tbl, op, data, cache)
                    return True
            incoming = (row.get("updated_at") or row.get("created_at") or ts) if op == "upsert" else ts
            if tbl != "approvals" and incoming < float(cur.get("updated_at") or cur.get("created_at") or 0):
                return False
    apply_row(app, c, tbl, op, data, cache)
    return True


def _error(code: str, message: str, **extra) -> dict:
    return {"error": {"code": code, "message": message}, **extra}


def _id(value: str) -> bool:
    return isinstance(value, str) and bool(ID.fullmatch(value))


def _positive(value, zero: bool = False) -> bool:
    return type(value) is int and (0 if zero else 1) <= value <= 9_223_372_036_854_775_807


def _session_column(tbl: str) -> str:
    return "parent_session_id" if tbl == "subagents" else "session_id"


def _normalise(entry: dict, c: sqlite3.Connection) -> dict:
    if not isinstance(entry, dict) or entry.get("tbl") not in SESSION_TABLES or entry.get("op") not in ("upsert", "delete"):
        raise ValueError("仅允许会话表的 upsert/delete")
    tbl = entry["tbl"]
    data = entry.get("row_json", entry.get("data"))
    if isinstance(data, str):
        data = json.loads(data)
    if not isinstance(data, dict) or set(data) - {"row", "old"}:
        raise ValueError("row_json 必须为 row/old 对象")
    cols, pk = table_info(c, tbl)
    if not pk:
        raise ValueError("当前版本没有这张会话表")
    append = tbl in tables.MIRROR_APPEND
    if append:
        if entry["op"] != "upsert" or data.get("old") is not None or not isinstance(data.get("row"), dict):
            raise ValueError(f"{tbl} 只能追加")
        data = {"row": {k: v for k, v in data["row"].items() if k not in pk}}  # 老版本带来的本机自增号不收
    for part in ("row", "old"):
        obj = data.get(part)
        if obj is not None and (not isinstance(obj, dict) or set(obj) - (tables.MIRROR_COLS[tbl] & set(cols))):
            raise ValueError("存在非法会话列")
        if obj is not None and any(not isinstance(v, (str, int, float, type(None))) or isinstance(v, float) and not math.isfinite(v) for v in obj.values()):
            raise ValueError("会话列必须为有限的 SQLite 标量")
    obj = data.get("row" if entry["op"] == "upsert" else "old")
    if not obj or any(obj.get(k) is None for k in pk if not append):
        raise ValueError("缺少会话行主键")
    if data.get("old") and entry["op"] == "upsert" and any(obj.get(k) != data["old"].get(k) for k in pk):
        raise ValueError("不能修改会话行主键")
    ts = entry.get("ts", 0)
    if not isinstance(ts, (float, int)) or not math.isfinite(ts):
        raise ValueError("非法会话时间")
    return {"tbl": tbl, "op": entry["op"], "row_json": data, "ts": float(ts)}


def _scope(c: sqlite3.Connection, sid: str, e: dict, *, origin: str | None = None) -> None:
    tbl, data = e["tbl"], e["row_json"]
    obj = data.get("row" if e["op"] == "upsert" else "old")
    sc = _session_column(tbl)
    if sc in obj and obj[sc] != sid:
        raise ValueError("不能修改其他会话")
    if tbl in tables.MIRROR_APPEND:
        if obj.get(sc) != sid:
            raise ValueError("缺少会话归属")
        return
    _, pk = table_info(c, tbl)
    existing = c.execute(f'SELECT * FROM "{tbl}" WHERE ' + " AND ".join(f'"{k}"=?' for k in pk), [obj[k] for k in pk]).fetchone()
    if existing and existing[sc] != sid:
        raise ValueError("主键已属于其他会话")
    if e["op"] == "delete":
        if not existing and obj.get(sc) != sid:
            raise ValueError("删除行缺少会话归属")
        return
    if obj.get(sc) != sid:
        raise ValueError("缺少会话归属")
    if tbl == "sessions":
        if obj.get("kind") not in ("main", "side", "subagent") or sid.startswith("rc:"):
            raise ValueError("后台会话只能由云端写入")
        if existing and (obj.get("kind") != existing["kind"] or obj.get("parent_id") != existing["parent_id"]):
            raise ValueError("不能改变会话类型或父会话")
    if tbl == "uploads" and "path" in obj:
        path = obj["path"]
        parts = PurePosixPath(path).parts if isinstance(path, str) else ()
        if len(parts) < 2 or parts[0] != "uploads" or any(p in (".", "..") for p in parts) or "\\" in path or "\x00" in path or not parts[-1].startswith(str(obj["file_id"]) + "-"):
            raise ValueError("上传路径必须是该 file_id 的 uploads 相对路径")
    refs = {"messages": ("reply_to", "reply_target"), "presentations": ("message_id",), "approvals": ("message_id",),
            "message_reactions": ("message_id",), "compactions": ("first_message_id", "last_message_id", "summary_message_id")}
    for key in refs.get(tbl, ()):
        if obj.get(key):
            r = c.execute("SELECT session_id FROM messages WHERE message_id=?", (obj[key],)).fetchone()
            if r and r[0] != sid:
                raise ValueError("消息引用属于其他会话")
    if tbl == "subagents":
        child = c.execute("SELECT kind,parent_id FROM sessions WHERE session_id=?", (obj.get("session_id"),)).fetchone()
        if not child or child[0] != "subagent" or child[1] != sid:
            raise ValueError("子 agent 必须属于该父会话")


class SessionOwners:
    def __init__(self, app: "App"):
        self.app, self.db, self.bus = app, app.db, app.bus
        self.ensure_schema()

    @property
    def sessions_store(self):
        return self.app.session_store

    def ensure_schema(self) -> None:
        self.db.ensure(OWNER_SCHEMA)

    def get(self, session_id: str) -> dict:
        return self.db.one("SELECT * FROM session_owner WHERE session_id=?", (session_id,)) or {
            "session_id": session_id, "owner": "cloud", "epoch": 0, "lease_until": 0, "uploaded_upto": 0}

    def owns(self, origin: str, session_id: str, epoch: int) -> bool:
        r = self.get(session_id)
        return r["owner"] == origin and r["epoch"] == epoch and r["lease_until"] > now()

    @staticmethod
    def _applied_upto(c: sqlite3.Connection, origin: str, session_id: str) -> int:
        return c.execute(
            "SELECT COALESCE(MAX(lseq),0) FROM session_push_receipts WHERE origin_core=? AND session_id=? AND outcome='applied'",
            (origin, session_id)).fetchone()[0]

    def _expire(self, c: sqlite3.Connection) -> list[dict]:
        expired = [dict(r) for r in c.execute("SELECT * FROM session_owner WHERE owner!='cloud' AND lease_until<=?", (now(),))]
        for r in expired:
            c.execute("UPDATE session_owner SET owner='cloud',epoch=epoch+1,lease_until=0 WHERE session_id=?", (r["session_id"],))
            session = c.execute("SELECT context FROM sessions WHERE session_id=?", (r["session_id"],)).fetchone()
            if session:
                ctx = json.loads(session[0] or "{}")
                ctx["handoff_incomplete"] = True
                if ctx.get("desktop_turn") == "running":
                    ctx["desktop_resume"] = {"epoch": r["epoch"] + 1, "incomplete": True}
                self.sessions_store.session_patch(r["session_id"], context=dumps(ctx), updated_at=now(), c=c)
        return [{**r, "owner": "cloud", "epoch": r["epoch"] + 1, "lease_until": 0, "handoff_incomplete": True, "resume": True} for r in expired]

    def expire(self) -> list[dict]:
        with self.db.write() as c:
            return self._expire(c)

    def claim(self, origin: str, session_id: str, create: bool = False, from_epoch: int | None = None, title: str | None = None,
              kind: str = "side", parent_id: str | None = None, depth: int = 0) -> dict:
        if (not _id(origin) or origin == "cloud" or not _id(session_id) or session_id.startswith("rc:") or type(create) is not bool or
                from_epoch is not None and not _positive(from_epoch, True) or title is not None and (not isinstance(title, str) or len(title) > 120)):
            return _error("bad_request", "非法会话认领参数")
        with self.db.write() as c:
            self._expire(c)
            session = c.execute("SELECT kind,parent_id FROM sessions WHERE session_id=?", (session_id,)).fetchone()
            if not session and not create:
                return _error("not_found", "会话不存在")
            if session:
                if session[0] not in ("main", "side", "subagent"):
                    return _error("denied", "后台会话只能由云端拥有")
                if session[0] == "subagent":
                    parent = c.execute("SELECT owner,lease_until FROM session_owner WHERE session_id=?", (session[1],)).fetchone()
                    if not parent or parent[0] != origin or parent[1] <= now():
                        return _error("denied", "须先认领父会话")
            if self.app.agent.busy(session_id):
                return _error("busy", "云端正在执行这个会话", reason="cloud-busy")
            old = self.get(session_id)
            if from_epoch is not None and old["epoch"] != from_epoch:
                return _error("owner_changed", "会话 epoch 已变化", **old)
            if old["owner"] not in ("cloud", origin):
                return _error("owner_changed", "会话已由其他本地核拥有", **old)
            t = now()
            if not session:
                if kind not in ("main", "side", "subagent") or type(depth) is not int or not 0 <= depth <= 2:
                    return _error("bad_request", "非法会话类型或深度")
                kind = "main" if session_id == "main" else kind
                if kind == "main" and session_id != "main":
                    return _error("bad_request", "只能有一个主要聊天")
                if kind == "subagent":
                    parent = c.execute("SELECT s.depth,o.owner,o.lease_until FROM sessions s JOIN session_owner o USING(session_id) WHERE s.session_id=?", (parent_id,)).fetchone()
                    if not parent or parent["owner"] != origin or parent["lease_until"] <= t or depth != parent["depth"] + 1:
                        return _error("denied", "须先认领子 agent 的父会话")
                elif parent_id is not None or depth:
                    return _error("bad_request", "普通会话不能声明子 agent 关系")
                self.sessions_store.new_session(kind, title=title, parent_id=parent_id, depth=depth, session_id=session_id, seen=False, notify=False, c=c)
            epoch = old["epoch"] + (old["owner"] != origin)
            if old["owner"] == origin:
                uploaded_upto = old["uploaded_upto"]
            else:
                uploaded_upto = self._applied_upto(c, origin, session_id)
            c.execute("INSERT INTO session_owner(session_id,owner,epoch,lease_until,uploaded_upto) VALUES(?,?,?,?,?) "
                      "ON CONFLICT(session_id) DO UPDATE SET owner=excluded.owner,epoch=excluded.epoch,lease_until=excluded.lease_until,uploaded_upto=excluded.uploaded_upto",
                      (session_id, origin, epoch, t + LEASE_S, uploaded_upto))
            return {**self.get(session_id), "lease_s": LEASE_S}

    def renew(self, origin: str, session_id: str, epoch: int) -> dict:
        if not _id(origin) or not _id(session_id) or not _positive(epoch):
            return _error("bad_request", "非法会话续租参数")
        with self.db.write() as c:
            self._expire(c)
            if not self.owns(origin, session_id, epoch):
                return _error("owner_changed", "会话租约已失效", **self.get(session_id))
            c.execute("UPDATE session_owner SET lease_until=? WHERE session_id=?", (now() + LEASE_S, session_id))
            return {**self.get(session_id), "lease_s": LEASE_S}

    def release(self, origin: str, session_id: str, epoch: int, uploaded_upto: int = 0, resume: bool = False) -> dict:
        if not _id(origin) or not _id(session_id) or not _positive(epoch) or not _positive(uploaded_upto, True) or type(resume) is not bool:
            return _error("bad_request", "非法会话交还参数")
        with self.db.write() as c:
            self._expire(c)
            old = self.get(session_id)
            if not self.owns(origin, session_id, epoch):
                return _error("owner_changed", "会话租约已失效", **old)
            if uploaded_upto != old["uploaded_upto"]:
                return _error("pending_uploads", "交还位置尚未被云端确认", **old)
            c.execute("UPDATE session_owner SET owner='cloud',epoch=epoch+1,lease_until=0 WHERE session_id=?", (session_id,))
            session = c.execute("SELECT context FROM sessions WHERE session_id=?", (session_id,)).fetchone()
            if resume and session:
                context = json.loads(session[0] or "{}")
                context["desktop_resume"] = {"epoch": epoch + 1, "incomplete": False}
                self.sessions_store.session_patch(session_id, context=dumps(context), updated_at=now(), c=c)
            return {**self.get(session_id), "resume": resume}

    def push(self, origin: str, session_id: str, epoch: int, rows: list[dict]) -> dict:
        if not _id(origin) or origin == "cloud" or not _id(session_id) or not _positive(epoch) or not isinstance(rows, list) or len(rows) > MAX_BATCH:
            return _error("bad_request", "非法会话上送参数")
        counts = {"applied": 0, "skipped": 0, "conflicts": 0}
        upto = 0
        late: list[tuple[int, dict]] = []  # 租约超期、云端已接管之后才送到的旧 epoch 行：并进会话尾部（_merge_offline）
        merged: dict = {}
        try:
            with self.db.write() as c:
                self._expire(c)
                current = self.get(session_id)
                active = self.owns(origin, session_id, epoch)
                cache: dict = {}
                previous = 0
                for raw in rows:
                    lseq = raw.get("lseq") if isinstance(raw, dict) else None
                    if not _positive(lseq) or lseq <= previous:
                        raise ValueError("lseq 必须为严格递增正整数")
                    previous, upto = lseq, lseq
                    e = _normalise(raw, c)
                    _scope(c, session_id, e, origin=origin if active else None)
                    digest = hashlib.sha256(json.dumps({"epoch": epoch, **e}, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
                    seen = c.execute("SELECT digest,outcome FROM session_push_receipts WHERE origin_core=? AND session_id=? AND lseq=?", (origin, session_id, lseq)).fetchone()
                    if seen:
                        if seen[0] != digest:
                            raise ValueError("lseq_reused")
                        counts["skipped"] += 1
                        counts["conflicts"] += seen[1] == "conflict"
                        continue
                    if active and lseq <= current["uploaded_upto"]:
                        applied_upto = self._applied_upto(c, origin, session_id)
                        if lseq <= applied_upto:
                            raise ValueError("out_of_order")
                        # 认领游标可能属于另一来源，按当前来源的已应用回执校正。
                        current["uploaded_upto"] = applied_upto
                        c.execute("UPDATE session_owner SET uploaded_upto=? WHERE session_id=?", (applied_upto, session_id))
                    outcome = "applied" if active else "conflict"
                    if not active:
                        c.execute("INSERT INTO session_conflicts(origin_core,session_id,lseq,epoch,tbl,op,row_json,ts) VALUES(?,?,?,?,?,?,?,?)",
                                  (origin, session_id, lseq, epoch, e["tbl"], e["op"], dumps(e["row_json"]), e["ts"]))
                        counts["conflicts"] += 1
                        if epoch < current["epoch"]:
                            late.append((lseq, e))
                    else:
                        if e["tbl"] in tables.MIRROR_APPEND:
                            ledger.import_row(c, e["row_json"]["row"])
                            changed = True
                        else:
                            changed = apply_session_row(self.app, c, e["tbl"], e["op"], e["row_json"], cache, e["ts"])
                        counts["applied" if changed else "skipped"] += 1
                    c.execute("INSERT INTO session_push_receipts(origin_core,session_id,lseq,epoch,digest,outcome) VALUES(?,?,?,?,?,?)", (origin, session_id, lseq, epoch, digest, outcome))
                if upto:
                    if active:
                        c.execute("UPDATE session_owner SET uploaded_upto=MAX(uploaded_upto,?) WHERE session_id=?", (upto, session_id))
                if late:
                    merged = self._merge_offline(c, origin, session_id, epoch, current, late)
        except (ValueError, TypeError, sqlite3.IntegrityError) as exc:
            return _error("bad_request", str(exc))
        if merged:
            self._after_merge(session_id, origin, merged)
        if counts["applied"]:
            self.bus.emit("session.synced", {"session_id": session_id, "upto": upto})
            self._notify_clients(session_id, rows)
        result = self.get(session_id)
        return {**result, **counts, "upto": upto, "ack_upto": upto, "owner_changed": not active}

    def _merge_offline(self, c: sqlite3.Connection, origin: str, sid: str, epoch: int, current: dict, late: list[tuple[int, dict]]) -> dict:
        """断网超过租约后的合并规则：云端已经接管（epoch 变了），本机在离线期间写的行不能再按「持有者」直接套用。
        其中的消息（用户的话、本机当时的回复、工具结果）作为一段独立的离线消息追加到会话尾部：
          · 按它们在本机发生的先后（ts、lseq）排，各自带 meta.offline 记下来自哪台、哪个 epoch、本机上的原时间；
          · 同一个 message_id 云端已有的不再写（重送不重复）；本机离线时又删掉的不写；
          · 离线段里一直没等到回复的用户的话不落成回复过的样子，留给 _after_merge 排进云端的输入队列，由云端接着答。
        其他表的行（演示、审批、待办…）不并，原样留在 session_conflicts；并进的消息带 meta.offline，并发 sessions.updated{change:"conflict"}，端上据此向用户显示这段是离线时写的。
        返回 {message_ids, queue: [待云端回答的用户消息行], rows}。"""
        final: dict[str, tuple[float, int, dict]] = {}
        for lseq, e in late:
            if e["tbl"] != "messages":
                continue
            data = e["row_json"]
            if e["op"] == "delete":
                final.pop((data.get("old") or {}).get("message_id"), None)
                continue
            row = data.get("row") or {}
            if row.get("message_id"):
                final[row["message_id"]] = (e["ts"], lseq, row)
        ordered = sorted(final.values(), key=lambda x: (x[0], x[1]))
        have = {r[0] for r in c.execute("SELECT message_id FROM messages WHERE session_id=?", (sid,))}
        fresh = [(ts, row) for ts, _, row in ordered if row["message_id"] not in have]
        if not fresh:
            return {}
        answered_after: dict[str, bool] = {}
        waiting: list[str] = []
        for _, row in fresh:  # 离线段里用户的话后面有没有本机的回复
            if row.get("role") == "user":
                waiting.append(row["message_id"])
            elif row.get("role") == "assistant" and (row.get("content") or "").strip():
                for mid in waiting:
                    answered_after[mid] = True
                waiting = []
        owner_is_cloud = self.get(sid)["owner"] == "cloud"
        unanswered = {row["message_id"] for _, row in fresh if row.get("role") == "user" and not answered_after.get(row["message_id"]) and owner_is_cloud
                      and not json.loads(row.get("meta") or "{}").get("hidden")}
        top = c.execute("SELECT MAX(created_at) FROM messages WHERE session_id=?", (sid,)).fetchone()[0] or 0.0
        base, step = max(top, now()) + 0.001, 1e-5
        matched = {r["tool_call_id"] for _, r in fresh if r.get("role") == "tool" and r.get("tool_call_id")}
        queue, ids = [], []
        for i, (ts, row) in enumerate(fresh):
            meta = json.loads(row.get("meta") or "{}")
            meta["offline"] = {"from": origin, "epoch": epoch, "at": row.get("created_at"), **({"unanswered": True} if row["message_id"] in unanswered else {})}
            if row.get("role") == "assistant" and row.get("tool_calls"):  # 没拿到结果的工具调用不带过来：云端按它重放历史会因缺结果被拒
                calls = [t for t in json.loads(row["tool_calls"]) if t.get("id") in matched]
                row = {**row, "tool_calls": dumps(calls) if calls else None}
            row = {**row, "meta": dumps(meta), "created_at": base + i * step, "session_id": sid}
            if row["message_id"] in unanswered:
                queue.append(row)
                continue
            tables.upsert_row(self.app, "messages", row, c=c)
            ids.append(row["message_id"])
        # 追加的消息里有云端上正在用的会话行时间戳：让会话列表把它排到最新
        self.sessions_store.session_patch(sid, updated_at=base + len(fresh) * step, c=c)
        return {"message_ids": ids, "queue": queue, "rows": len(late)}

    def _after_merge(self, sid: str, origin: str, merged: dict) -> None:
        """并进去之后（事务外）：没等到回复的离线输入排进云端的输入队列（和用户当时发的是同一个 message_id，不重复），再把冲突告诉端。"""
        queued = []
        agent = self.app.agent
        for row in merged["queue"]:
            try:
                agent.queue.queue_input(sid, row["content"], json.loads(row["meta"]), row.get("reply_target"), row["message_id"], queued=agent.busy(sid), created_at=row["created_at"])
                queued.append(row["message_id"])
            except ValueError:  # 同一个编号已属于别的会话：不排
                continue
        if queued:
            try:
                agent.queue.open(sid)
            except RuntimeError:  # 没有事件循环（同步调用）：下一次 kick / 启动恢复会接上
                pass
        self.bus.emit("sessions.updated", {"session_id": sid, "change": "conflict", "from": origin, "merged": merged["message_ids"], "queued": queued, "rows": merged["rows"]})

    def _notify_clients(self, sid, rows):
        """同步来的是已完成的整条消息：不发 delta.message_start（v2 里它表示一条正在生成的流），只发 sessions.updated{synced}，端上以 chat.history 为准重拉。"""
        pids = set()
        for entry in rows:
            data = entry.get("row_json", {})
            data = json.loads(data) if isinstance(data, str) else data
            row = data.get("row") or {}
            if entry["tbl"] == "presentations" and row.get("presentation_id"):
                pids.add(row["presentation_id"])
        for pid in pids:
            row = self.db.one("SELECT * FROM presentations WHERE presentation_id=? AND session_id=?", (pid, sid))
            if row:
                payload = {"session_id": sid, "host_message_id": row["message_id"], "presentation_id": pid, "kind": row["kind"],
                           "data": json.loads(row["data"]), "state": json.loads(row["state"])}
                self.bus.emit("delta.presentation", {**payload, "update": False})
                self.bus.emit("delta.presentation", {**payload, "update": True})
        context = json.loads(self.db.one("SELECT context FROM sessions WHERE session_id=?", (sid,))["context"])
        running = context.get("desktop_turn") == "running"
        if context.get("desktop_turn") == "done":
            self.bus.emit("delta.turn_done", {"session_id": sid, "status": "done", "origin": "chat"})
        self.bus.emit("agent.status", {"session_id": sid, "activity": "working" if running else "idle", "background": 0})
        self.bus.emit("sessions.updated", {"session_id": sid, "change": "synced"})

    def snapshot(self, session_id: str, origin: str | None = None) -> dict:
        """仅列出一个已认领会话的行；不包含文件、所有权写入口或其他全局表。"""
        if not _id(session_id) or not self.db.one("SELECT 1 FROM sessions WHERE session_id=?", (session_id,)):
            return _error("not_found", "会话不存在")
        if origin is not None and (not _id(origin) or origin == "cloud"):
            return _error("bad_request", "非法快照来源")
        owner = self.get(session_id)
        if origin is not None and (owner["owner"] not in ("cloud", origin) or
                                   owner["owner"] == origin and owner["lease_until"] <= now()):
            return _error("denied", "会话由其他 Familiar 持有")
        rows = []
        with self.db.snapshot():
            for tbl in tables.MIRROR_COLS:
                for row in self.db.all(f'SELECT * FROM "{tbl}" WHERE "{_session_column(tbl)}"=?', (session_id,)):
                    # 只导白名单里的列：表后来加的列（如 usage 的来源 / 状态）旧版接收端不认，整份快照会被当作非法列退回
                    row = {k: v for k, v in row.items() if k in tables.MIRROR_COLS[tbl]}
                    rows.append({"tbl": tbl, "op": "upsert", "row_json": {"row": row}})
            return {"session_id": session_id, "ownership": self.get(session_id), "rows": rows}


class SessionLog:
    """本机持有的会话自动记独立 lseq；进程重启后必须重新确认租约才可写。"""
    def __init__(self, app: "App", origin: str = "mac-local"):
        self.app, self.db, self.origin = app, app.db, origin
        self.deadlines: dict[str, tuple[int, float]] = {}
        self._released = False
        self.ensure_schema()

    def release_all(self) -> None:
        """新进程里租约都要重新确认：本进程第一次 init 时清一次。App.init 重跑（重置 / 导入之后）不再清，不该把还持有的会话放掉。"""
        if self._released:
            return
        self._released = True
        with self.db.write() as c:
            c.execute("DELETE FROM session_local_owner")

    def ensure_schema(self) -> None:
        self.db.ensure(LOG_SCHEMA)
        with self.db.write() as c:
            for (name,) in c.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'session_capture_%'").fetchall():
                c.execute(f'DROP TRIGGER "{name}"')
            for tbl in tables.MIRROR_COLS:
                cols, pk = table_info(c, tbl)
                cols = [k for k in cols if k in tables.MIRROR_COLS[tbl]]
                sc = _session_column(tbl)
                for prefix, action in (("i", "INSERT"), ("u", "UPDATE"), ("d", "DELETE")):
                    if tbl in tables.MIRROR_APPEND and action != "INSERT":
                        continue
                    ref = "OLD" if action == "DELETE" else "NEW"
                    # 删除只带主键和会话号（云端删行只认这两样，见 _normalise / _scope / apply_row）：整行带上会让已删的消息原文留在上送日志里
                    cols_here = [k for k in cols if k in pk or k == sc] if action == "DELETE" else cols
                    # 文本列拼一个空串再放进 json_object：UPDATE ... SET meta=json_set(...) 算出来的值在触发器里仍带 JSON 子类型，
                    # json_object 会把它当嵌套对象而不是字符串（meta 变 dict，云端 _normalise 拒收）；拼接后恢复成普通文本
                    obj = "json_object(" + ",".join(f"'{k}',CASE WHEN typeof({ref}.\"{k}\")='text' THEN {ref}.\"{k}\"||'' ELSE {ref}.\"{k}\" END" for k in cols_here) + ")"
                    if action == "DELETE":
                        data = f"json_object('old',{obj})"
                    else:
                        data = f"json_object('row',{obj})"
                    c.execute(f'CREATE TRIGGER "session_capture_{prefix}_{tbl}" AFTER {action} ON "{tbl}" '
                              f'WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS '
                              f'(SELECT 1 FROM session_local_owner WHERE session_id={ref}."{sc}") BEGIN '
                              f"INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT {ref}.\"{sc}\",epoch,'{tbl}',"
                              f"'{('delete' if action == 'DELETE' else 'upsert')}',{data},((julianday('now')-2440587.5)*86400.0) "
                              f'FROM session_local_owner WHERE session_id={ref}."{sc}"; END')

    def begin(self, session_id: str, epoch: int, lease_until: float, lease_s: float = LEASE_S) -> None:
        if not _id(session_id) or not _positive(epoch):
            raise ValueError("非法本地会话租约")
        with self.db.write() as c:
            c.execute("INSERT INTO session_local_owner(session_id,epoch,lease_until) VALUES(?,?,?) ON CONFLICT(session_id) "
                      "DO UPDATE SET epoch=excluded.epoch,lease_until=excluded.lease_until", (session_id, epoch, lease_until))
        self.deadlines[session_id] = (epoch, time.monotonic() + max(0.0, min(float(lease_s), LEASE_S) - STOP_EARLY_S))

    def renew(self, session_id: str, epoch: int, lease_until: float, lease_s: float = LEASE_S) -> bool:
        old = self.db.one("SELECT epoch FROM session_local_owner WHERE session_id=?", (session_id,))
        if not old or old["epoch"] != epoch:
            return False
        self.begin(session_id, epoch, lease_until, lease_s)
        return True

    def valid(self, session_id: str, epoch: int | None = None) -> bool:
        held = self.deadlines.get(session_id)
        return bool(held and (epoch is None or held[0] == epoch) and held[1] > time.monotonic())

    def pending(self, session_id: str | None = None, limit: int = 500) -> list[dict]:
        sql = "SELECT l.* FROM session_log l LEFT JOIN session_log_ack a ON a.session_id=l.session_id WHERE l.lseq>COALESCE(a.upto,0)"
        args = []
        if session_id is not None:
            sql += " AND l.session_id=?"
            args.append(session_id)
        return self.db.all(sql + " ORDER BY l.lseq LIMIT ?", (*args, max(1, min(int(limit), MAX_BATCH))))

    def ack(self, session_id: str, upto: int) -> None:
        if not _positive(upto, True):
            raise ValueError("非法上送确认位置")
        top = self.db.one("SELECT MAX(lseq) AS n FROM session_log WHERE session_id=?", (session_id,))["n"] or 0
        if upto > top:
            raise ValueError("确认位置超出本地日志")
        with self.db.write() as c:
            c.execute("INSERT INTO session_log_ack(session_id,upto) VALUES(?,?) ON CONFLICT(session_id) DO UPDATE SET upto=MAX(upto,excluded.upto)", (session_id, upto))
            # 已确认的行不会再上送：整行带着消息原文，留着就是一份永久副本。确认位置那一行留作 ack 校验的上界（MAX(lseq)），只清掉正文
            c.execute("DELETE FROM session_log WHERE session_id=? AND lseq<?", (session_id, upto))
            c.execute("UPDATE session_log SET row_json='{}' WHERE session_id=? AND lseq<=? AND row_json<>'{}'", (session_id, upto))

    def end(self, session_id: str, epoch: int) -> bool:
        if self.pending(session_id, 1):
            return False
        with self.db.write() as c:
            c.execute("DELETE FROM session_local_owner WHERE session_id=? AND epoch=?", (session_id, epoch))
        if self.deadlines.get(session_id, (None,))[0] == epoch:
            self.deadlines.pop(session_id, None)
        return True

    def import_snapshot(self, session_id: str, snapshot: dict) -> None:
        if snapshot.get("session_id") != session_id or snapshot.get("error"):
            raise ValueError("会话快照不匹配")
        held = self.db.one("SELECT epoch FROM session_local_owner WHERE session_id=?", (session_id,))
        pending = self.pending(session_id, 1)
        if held and self.valid(session_id, held["epoch"]):
            raise ValueError("本机会话仍持有或尚有未上送行")
        if pending:
            raise ValueError("本机会话仍持有或尚有未上送行")
        if held:
            with self.db.write() as c:
                c.execute("DELETE FROM session_local_owner WHERE session_id=?", (session_id,))
        with self.db.write() as c:
            entries = [_normalise(e, c) for e in snapshot.get("rows", [])]
            # 删除前验证，防止错误快照导致旧会话清空。
            for e in entries:
                _scope(c, session_id, e)
            if not any(e["tbl"] == "sessions" and e["op"] == "upsert" for e in entries):
                raise ValueError("快照缺少会话行")
            set_applying(c, True)
            for tbl in tables.MIRROR_COLS:
                tables.delete_where(self.app, tbl, {_session_column(tbl): session_id}, c=c)
            cache = {}
            for e in entries:
                if e["tbl"] in tables.MIRROR_APPEND:
                    ledger.import_row(c, e["row_json"]["row"])
                else:
                    apply_row(self.app, c, e["tbl"], e["op"], e["row_json"], cache)
            set_applying(c, False)


def drop_log(c: sqlite3.Connection) -> None:
    """重置：待上送日志整行删（行里是聊天原文；会话都删了，推上去只会把重置前的内容写回云端）。lseq 是 AUTOINCREMENT，之后新记的编号不会回头。"""
    c.execute("DELETE FROM session_log")


def forget(app, scope, cx=None) -> dict[str, int]:
    """遗忘钩子（session_log 的属主）：删消息时，上送日志里还带着这条消息原文的行清掉——
    还没上送的 upsert 整行删（消息已不存在，云端不该再收到）；删除记录只留主键和会话号（云端删行只认这两样）。"""
    d = scope.conn(app, cx)
    if not d.has("session_log"):
        return {}
    n = 0
    for m in scope.messages:
        with d.write() as c:
            n += c.execute("DELETE FROM session_log WHERE tbl='messages' AND op='upsert' AND json_extract(row_json,'$.row.message_id')=?", (m,)).rowcount or 0
            n += c.execute("UPDATE session_log SET row_json=json_object('old',json_object('message_id',?,'session_id',session_id)) "
                           "WHERE tbl='messages' AND op='delete' AND json_extract(row_json,'$.old.message_id')=?",
                           (m, m)).rowcount or 0
    return {"session_log": n} if n else {}
