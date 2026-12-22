# 云端工具服务：稳定调用 id、私有出箱、影子会话和远程审批。
# 用法：ToolsService(app).call(origin, params)；RPC 只允许经过专用 Core 身份的连接。
# 依赖：原工具执行器与 sentinel；同 id 不重跑，重启/换主的在途调用记结果未知。
from __future__ import annotations

from ..base.tool_api import ALLOW_ALL

import asyncio
import json
import re
import time
from dataclasses import replace

from ..store import tables
from ..store.db import dumps, new_id, now
from ..base.tool_api import ToolContext
from ..jobs.approval_card import DECISIONS
from ..base.turn_context import REMOTE
from ..tools import allowed
from .identity import digest
from .options import placement

SCHEMA = """
CREATE TABLE IF NOT EXISTS remote_calls (
 origin_core TEXT NOT NULL,rc_id TEXT NOT NULL,args_sha256 TEXT NOT NULL,tool_call_id TEXT NOT NULL,
 session_id TEXT NOT NULL,owner_epoch INTEGER NOT NULL,name TEXT NOT NULL,
 state TEXT NOT NULL,term INTEGER NOT NULL,shadow_id TEXT NOT NULL,result_json TEXT,
 parent_message_id TEXT,result_message_id TEXT,adopted_epoch INTEGER,applied INTEGER NOT NULL DEFAULT 0,
 seq INTEGER NOT NULL DEFAULT 0,created_at REAL NOT NULL,finished_at REAL,
 PRIMARY KEY(origin_core,rc_id));
CREATE TABLE IF NOT EXISTS remote_outbox (
 origin_core TEXT NOT NULL,rc_id TEXT NOT NULL,seq INTEGER NOT NULL,kind TEXT NOT NULL,payload TEXT NOT NULL,
 created_at REAL NOT NULL,PRIMARY KEY(origin_core,rc_id,seq));
CREATE TABLE IF NOT EXISTS remote_approvals (
 approval_id TEXT PRIMARY KEY,origin_core TEXT NOT NULL,rc_id TEXT NOT NULL,row_json TEXT NOT NULL,
 decision TEXT,edited_payload TEXT,grant_json TEXT,created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS remote_approval_links (
 approval_id TEXT PRIMARY KEY,rc_id TEXT NOT NULL,decision_sent TEXT);
CREATE TABLE IF NOT EXISTS hybrid_turns (
 session_id TEXT PRIMARY KEY,state TEXT NOT NULL,epoch INTEGER,updated_at REAL NOT NULL,reason_code TEXT);
CREATE TABLE IF NOT EXISTS pending_remote_calls (
 rc_id TEXT PRIMARY KEY,tool_call_id TEXT NOT NULL,session_id TEXT NOT NULL,owner_epoch INTEGER NOT NULL,
 name TEXT NOT NULL,args TEXT NOT NULL,state TEXT NOT NULL,accepted_term INTEGER,after_seq INTEGER NOT NULL DEFAULT 0,
 result_json TEXT,result_message_id TEXT NOT NULL,created_at REAL NOT NULL);
"""


def _origin(info: dict) -> str:
    """本机核带来的发起方（chat / schedule / proactive / hook …）；旧本机核不带、或不是一个发起方名字时按 chat。"""
    o = info.get("origin")
    return o if isinstance(o, str) and re.fullmatch(r"[a-z_]{1,32}", o) else "chat"


def delegated_allow(info: dict) -> tuple[object, str | None]:
    """这次委托声明的工具范围。只有发起方明确写了才有效：**缺了不是「不限」，是「不许」**。
    "all" = 发起方自己不限（它已按自己的上下文算过）；
    数组 = 只许这些组 / 显示名。接收端再按自己的受众 / 深度 / 注册表收窄一次（turn_tools._scope_error）。"""
    v = (info or {}).get("allow")
    if v == "all":
        return ALLOW_ALL, None
    if isinstance(v, list) and v and all(isinstance(x, str) and 0 < len(x) <= 120 for x in v):
        return frozenset(v), None
    return frozenset(), "delegated_scope_missing"


class RemoteError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def ensure_schema(db) -> None:
    """建表、补列，并把 hybrid_turns 老库的旧词换成统一词（静态语句，重复打开无副作用）。"""
    db.ensure(SCHEMA, {"remote_calls": {"parent_message_id": "TEXT", "result_message_id": "TEXT", "adopted_epoch": "INTEGER",
                                        "applied": "INTEGER NOT NULL DEFAULT 0"},
                       "hybrid_turns": {"reason_code": "TEXT"}})
    with db.write() as c:
        c.execute("UPDATE hybrid_turns SET state='succeeded' WHERE state='done'")
        c.execute("UPDATE hybrid_turns SET state='failed', reason_code='interrupted' WHERE state='interrupted'")


class ToolsService:
    def __init__(self, app, executor):
        self.app, self.db, self.executor = app, app.db, executor
        ensure_schema(self.db)
        self.tasks: dict[tuple[str, str], asyncio.Task] = {}

    term = 0  # 单核没有选主任期；帧和 remote_calls 里仍带 term 字段，与已部署的 Mac 端兼容

    def row(self, origin, rc_id):
        return self.db.one("SELECT * FROM remote_calls WHERE origin_core=? AND rc_id=?", (origin, rc_id))

    def emit(self, origin, rc_id, kind, payload):
        with self.db.write() as c:
            row = c.execute("SELECT seq,term,state FROM remote_calls WHERE origin_core=? AND rc_id=?", (origin, rc_id)).fetchone()
            if not row or row["state"] in ("done", "cancelled", "failover_unknown"):
                return
            seq = row["seq"] + 1
            frame = {"type": kind, "rc_id": rc_id, "seq": seq, "term": row["term"], **payload}
            c.execute("UPDATE remote_calls SET seq=? WHERE origin_core=? AND rc_id=?", (seq, origin, rc_id))
            c.execute("INSERT INTO remote_outbox VALUES(?,?,?,?,?,?)", (origin, rc_id, seq, kind, dumps(frame), now()))

    def finish(self, origin, rc_id, result, state="done"):
        with self.db.write() as c:
            row = c.execute("SELECT * FROM remote_calls WHERE origin_core=? AND rc_id=?", (origin, rc_id)).fetchone()
            if not row or row["state"] in ("done", "cancelled", "failover_unknown"):
                return
            seq = row["seq"] + 1
            term = self.term if state == "failover_unknown" else row["term"]
            frame = {"type": "tool.result", "rc_id": rc_id, "seq": seq, "term": term, "result": result}
            c.execute("INSERT INTO remote_outbox VALUES(?,?,?,?,?,?)", (origin, rc_id, seq, "tool.result", dumps(frame), now()))
            c.execute("UPDATE remote_calls SET state=?,result_json=?,seq=?,term=?,finished_at=? WHERE origin_core=? AND rc_id=?",
                      (state, dumps(result), seq, term, now(), origin, rc_id))

    def listing(self, audience="chat", depth=0):
        tools = []
        for t in self.app.tools.for_audience(audience, depth):
            tools.append({"name": t.name, "description": t.desc_fn() if t.desc_fn else t.description,
                          "parameters": t.params_fn() if t.params_fn else t.parameters, "approval": t.approval,
                          "placement": placement(t, {}, self.app), "long_running": t.name in ("browser.browse", "workflow.run")})
        return {"tools": tools, "hash": digest(tools)}

    async def call(self, origin: str, p: dict):
        rc = p.get("rc_id")
        if not isinstance(rc, str) or not re.fullmatch(r"rc_[a-f0-9]{32}", rc):
            raise RemoteError("bad_request", "rc_id 必须是独立的 UUID 调用标识")
        name, args, ctx = p.get("name"), p.get("args", {}), p.get("ctx", {})
        if not isinstance(args, dict) or not isinstance(ctx, dict) or not isinstance(name, str):
            raise RemoteError("bad_request", "工具名、参数或上下文格式错误")
        if p.get("args_sha256") != digest(args):
            raise RemoteError("bad_request", "工具参数摘要不匹配")
        previous = self.row(origin, rc)
        if previous:
            if previous["name"] != name or previous["args_sha256"] != digest(args) or previous["session_id"] != ctx.get("session_id") or previous["owner_epoch"] != ctx.get("owner_epoch"):
                raise RemoteError("rc_id_reused", "同一 rc_id 不可对应另一个调用")
            return self.view(previous)
        sid, epoch = str(ctx.get("session_id", "")), ctx.get("owner_epoch")
        owner = self.db.one("SELECT * FROM session_owner WHERE session_id=?", (sid,))
        if not owner or owner["owner"] != origin or owner["epoch"] != epoch or owner["lease_until"] <= now():
            raise RemoteError("owner_changed", "会话所有权已改变")
        tool = self.app.tools.get(name)
        audience, depth = ctx.get("audience", "chat"), ctx.get("depth", 0)
        if not isinstance(depth, int) or not 0 <= depth <= 2 or audience not in ("chat", "side", "subagent"):
            raise RemoteError("denied", "远程执行上下文不允许")
        allow, why = delegated_allow(ctx)  # 没有声明范围的一次调用不进执行：不能按「不限」跑
        if why:
            raise RemoteError("denied", "这次委托没有带声明的工具范围（allow），不能在远端按不限执行")
        if not tool or audience not in tool.audiences or not tool.depth_ok(depth):
            raise RemoteError("not_found", "该工具当前不可用")
        if allow is not ALLOW_ALL and tool.actions is None and not any(allowed(allow, x) for x in (tool.name, tool.wire)):
            raise RemoteError("denied", "该工具不在这次委托声明的范围里")
        if sum(not t.done() for t in self.tasks.values()) >= 8:
            raise RemoteError("busy", "云端工具执行位已满")
        shadow = f"rc:{origin}:{rc[3:]}"
        with self.db.write() as c:
            self.app.session_store.new_session("remote", title="", session_id=shadow, seen=False, notify=False, c=c)
            c.execute("INSERT INTO remote_calls(origin_core,rc_id,args_sha256,tool_call_id,session_id,owner_epoch,name,state,term,shadow_id,created_at,parent_message_id,result_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (origin, rc, digest(args), str(p.get("tool_call_id", "")), sid, epoch, name, "running", self.term, shadow, now(),
                       ctx.get("message_id"), ctx.get("result_message_id") or new_id("msg")))
        task = asyncio.create_task(self._run(origin, rc, tool.name, args, ctx))
        self.tasks[origin, rc] = task
        task.add_done_callback(lambda _: self.tasks.pop((origin, rc), None))
        return self.view(self.row(origin, rc))

    @staticmethod
    def view(row):
        return {"rc_id": row["rc_id"], "state": row["state"], "term": row["term"], **({"result": json.loads(row["result_json"])} if row.get("result_json") else {})}

    async def _run(self, origin, rc, name, args, info):
        row = self.row(origin, rc)
        scope = RemoteScope(self, row)
        token = REMOTE.set(scope)
        allow, _ = delegated_allow(info)  # 和 call() 同一份判据：只按声明的范围重建上下文，缺了就是空集，不退回 ALLOW_ALL
        ctx = ToolContext(session_id=row["shadow_id"], origin=_origin(info), audience=info.get("audience", "chat"), depth=info.get("depth", 0), turn_id=info.get("turn_id"),
                          **{k: v for k in ("job_id", "goal_id", "idea_id") if isinstance(v := info.get(k), str) and 0 < len(v) <= 80}, allow=allow)
        # 触发这一轮的用户消息在父会话里（影子会话里没有）：source_error / trigger_messages 按 source_session 去查（N07）。
        ids = [x for x in [info.get("input_id"), *(info.get("steered_ids") or [])] if isinstance(x, str) and 0 < len(x) <= 80][:21]
        ctx.turn["source_session"] = row["session_id"]
        if isinstance(info.get("input_id"), str) and info["input_id"] in ids:
            ctx.turn["input_id"] = info["input_id"]
        ctx.turn["steered_ids"] = [x for x in ids if x != info.get("input_id")]
        try:
            result = await self.executor.exec_tool(row["tool_call_id"], name, args, ctx, "", progress=self.app.agent if ctx.origin != "workflow" else None)
            # 浏览器与后台子任务把回流写到影子会话；这里只等已有任务，不再派一个父 agent。
            while True:
                scope.effects()
                pending = self.db.all("SELECT agent_id FROM subagents WHERE parent_session_id=? AND status='running'", (row["shadow_id"],))
                if not pending:
                    break
                await asyncio.sleep(0.1)
            scope.effects()
            self.finish(origin, rc, result)
        except asyncio.CancelledError:
            self.finish(origin, rc, {"id": row["tool_call_id"], "name": name, "args": {}, "status": "cancelled", "content": "已中断；动作可能已部分执行，请勿自动重试。"}, "cancelled")
            raise
        except Exception as e:  # noqa: BLE001  既有异常边界，吞错数量由 ratchet_swallow 限制
            self.finish(origin, rc, {"id": row["tool_call_id"], "name": name, "args": {}, "status": "error", "content": f"{type(e).__name__}: {e}"})
        finally:
            REMOTE.reset(token)

    def resume(self, origin, calls):
        out = []
        for item in calls:
            row = self.row(origin, item.get("rc_id"))
            if not row:
                out.append({"rc_id": item.get("rc_id"), "state": "failover_unknown", "term": self.term, "error": {"code": "failover_unknown", "retryable": False}})
                continue
            if row["state"] in ("running", "awaiting_approval") and (origin, row["rc_id"]) not in self.tasks:
                self.finish(origin, row["rc_id"], {"id": row["tool_call_id"], "name": row["name"], "status": "error", "args": {}, "content": "云端执行进程已切换，原调用结果未知；不会自动重放。"}, "failover_unknown")
                row = self.row(origin, row["rc_id"])
            frames = self.db.all("SELECT payload FROM remote_outbox WHERE origin_core=? AND rc_id=? AND seq>? ORDER BY seq", (origin, row["rc_id"], max(0, int(item.get("after_seq", 0)))))
            out.append({**self.view(row), "frames": [json.loads(r["payload"]) for r in frames]})
        return {"calls": out}

    def ack(self, origin, rc, seq):
        row = self.row(origin, rc)
        if row and isinstance(seq, int) and 0 <= seq <= row["seq"]:
            with self.db.write() as c:
                c.execute("DELETE FROM remote_outbox WHERE origin_core=? AND rc_id=? AND seq<=?", (origin, rc, seq))
        return {}

    async def cancel(self, origin, rc):
        row = self.row(origin, rc)
        if not row:
            raise RemoteError("not_found", "没有这次调用")
        task = self.tasks.get((origin, rc))
        if task and not task.done():
            for child in self.db.all("SELECT agent_id FROM subagents WHERE parent_session_id=? AND status='running'", (row["shadow_id"],)):
                active = self.app.subagents.tasks.get(child["agent_id"])
                if active:
                    active.cancel()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return {**self.view(self.row(origin, rc)), "cancelled": bool(task)}

    def approve(self, origin, p):
        row = self.db.one("SELECT * FROM remote_approvals WHERE approval_id=? AND origin_core=? AND rc_id=?", (p.get("approval_id"), origin, p.get("rc_id")))
        if not row:
            raise RemoteError("not_found", "没有这次审批")
        if row["decision"]:
            return {"decision": row["decision"]}
        if p.get("decision") not in DECISIONS:
            raise RemoteError("bad_request", "无效的审批决定")
        edited = p.get("edited_payload")
        original = json.loads(row["row_json"])
        if edited is not None:
            card = json.loads(original["card"])
            if not isinstance(edited, dict) or not card.get("editable"):
                raise RemoteError("bad_request", "这张审批卡不允许改写")
            args = json.loads(original["payload"])
            if original["tool"] == "device.invoke":
                original_params, edited_params = args.get("params") or {}, edited.get("params") or {}
                key = next((k for k in ("body", "text", "message", "content") if k in original_params), "text")
                body = edited_params.get(key)
            else:
                key = next((k for k in ("body", "text", "message", "content") if k in args), "body")
                body = edited.get(key)
            from ..jobs.approval_card import with_body
            if not isinstance(body, str) or not body.strip() or with_body(original["tool"], args, body) != edited:
                raise RemoteError("bad_request", "只能改写审批卡中的正文")
        # 范围 / 寿命不采信报文里的字符串：按本机这张卡自己下发过的选项解析，只把选项 id 存下来（和 Origin 侧同一份规则）
        from ..tasking import approval_decide as ad

        live = self.db.one("SELECT * FROM approvals WHERE approval_id=?", (row["approval_id"],))
        try:
            option = ad.resolve(self.app, live or original, {"decision": p["decision"], "option_id": p.get("option_id"),
                                                             "scope": p.get("scope"), "lifetime": p.get("lifetime")})
        except ad.DecideError as e:
            raise RemoteError("bad_request" if e.code != "not_pending" else "not_pending", e.msg) from e
        with self.db.write() as c:
            c.execute("UPDATE remote_approvals SET decision=?,edited_payload=?,grant_json=? WHERE approval_id=? AND decision IS NULL",
                      (p["decision"], dumps(edited) if edited is not None else None, dumps({"option_id": option["id"]}), row["approval_id"]))
        return {"decision": p["decision"]}

    async def adopt(self, session_id):
        """云端取得会话写权后等待原调用，搬回影子会话结果，不重新执行工具。"""
        owner = self.app.hybrid.owners.get(session_id)
        if owner["owner"] != "cloud":
            raise RemoteError("owner_changed", "云端尚未取得会话写权")
        rows = self.db.all("SELECT * FROM remote_calls WHERE session_id=? AND applied=0 ORDER BY created_at", (session_id,))
        for row in rows:
            with self.db.write() as c:
                c.execute("UPDATE remote_calls SET adopted_epoch=? WHERE origin_core=? AND rc_id=?", (owner["epoch"], row["origin_core"], row["rc_id"]))
            task = self.tasks.get((row["origin_core"], row["rc_id"]))
            if task and not task.done():
                await asyncio.shield(task)
            elif row["state"] in ("running", "awaiting_approval"):
                self.finish(row["origin_core"], row["rc_id"], {"id": row["tool_call_id"], "name": row["name"], "args": {}, "status": "error", "content": "云端进程已切换，原调用结果未知；不会自动重放。"}, "failover_unknown")
            current = self.row(row["origin_core"], row["rc_id"])
            if self.app.hybrid.owners.get(session_id)["epoch"] != owner["epoch"]:
                raise RemoteError("owner_changed", "交接期间会话写权已变化")
            if current["applied"]:
                continue
            scope = RemoteScope(self, current)
            with self.db.write() as c:
                for table, data in scope.rows():
                    data = {**data, "session_id": session_id}
                    if table == "presentations":
                        data["message_id"] = current["parent_message_id"] or None
                    tables.upsert_row(self.app, table, data, c=c)
                result = json.loads(current["result_json"] or "{}")
                self.app.session_store.add_message(session_id, "tool", result.get("content", "结果未知"), tool_call_id=row["tool_call_id"], name=row["name"],
                                                   meta={"remote_call": row["rc_id"], "status": result.get("status", "error")},
                                                   message_id=current["result_message_id"], touch=False, on_conflict="update", c=c)
                c.execute("UPDATE remote_calls SET applied=1 WHERE origin_core=? AND rc_id=?", (row["origin_core"], row["rc_id"]))


class RemoteScope:
    def __init__(self, service, row):
        self.service, self.row = service, row
        self.seen = {}

    def emit(self, kind, payload):
        self.service.emit(self.row["origin_core"], self.row["rc_id"], kind, payload)

    def intercept(self, name, payload):
        if name.startswith(("delta.", "approval.", "subagents.", "sessions.", "agent.", "todo.")):
            if name == "delta.tool_started":
                self.emit("tool.progress", {"text": f"正在执行 {payload.get('name', '')}"})
            self.effects()
            return True
        return False

    def rows(self):
        db, sid = self.service.db, self.row["shadow_id"]
        for table in ("artifacts", "presentations", "todos", "messages"):
            for row in db.all(f"SELECT * FROM {table} WHERE session_id=?", (sid,)):
                if table == "messages" and not json.loads(row.get("meta") or "{}").get("handoff"):
                    continue
                yield table, self.service.app.redactor.redact_obj(row, self.service.app.cfg.language)

    def effects(self):
        for table, row in self.rows():
            key = (table, row.get("presentation_id") or row.get("artifact_id") or row.get("message_id") or self.row["shadow_id"])
            sig = digest(row)
            if self.seen.get(key) == sig:
                continue
            self.seen[key] = sig
            self.emit("tool.effect", {"table": table, "row": row})

    async def request(self, tool, args, scope, ctx, reason, message_id=None, card_extra=None):
        app, db = self.service.app, self.service.db
        sentinel = app.sentinel
        parent = self.row["session_id"]
        card_extra = {**(card_extra or {}), **await sentinel.labels_for(tool, args, scope, ctx, card_extra)}
        ctx.turn["approval_display_session"] = parent
        aid = sentinel.prepare_request(tool, args, scope, ctx, reason, message_id=message_id, card_extra=card_extra)
        row = db.one("SELECT * FROM approvals WHERE approval_id=?", (aid,))
        row = {**row, "session_id": parent, "message_id": self.row.get("parent_message_id"), "executor": "remote"}
        with db.write() as c:
            c.execute("INSERT INTO remote_approvals(approval_id,origin_core,rc_id,row_json,created_at) VALUES(?,?,?,?,?)", (aid, self.row["origin_core"], self.row["rc_id"], dumps(row), now()))
            c.execute("UPDATE remote_calls SET state='awaiting_approval' WHERE origin_core=? AND rc_id=?", (self.row["origin_core"], self.row["rc_id"]))
        self.emit("tool.approval_needed", {"approval": row})
        until = time.monotonic() + sentinel.timeout_for(tool.approval == "payment")
        try:
            while True:
                answer = db.one("SELECT * FROM remote_approvals WHERE approval_id=?", (aid,))
                call = self.service.row(self.row["origin_core"], self.row["rc_id"])
                if call.get("adopted_epoch") is not None:
                    # 同一个 approval_id 转到云端会话，继续等待用户；不会把一次发送当作已经批准。
                    sentinel.adopt(row)
                    approved = db.one("SELECT decision,edited_payload FROM approvals WHERE approval_id=? AND status!='pending'", (aid,))
                    if approved:
                        with db.write() as c:
                            c.execute("UPDATE remote_approvals SET decision=?,edited_payload=? WHERE approval_id=? AND decision IS NULL",
                                      (approved["decision"] or "timed_out", approved["edited_payload"], aid))
                        answer = db.one("SELECT * FROM remote_approvals WHERE approval_id=?", (aid,))
                if answer["decision"]:
                    break
                if time.monotonic() >= until:
                    with db.write() as c:
                        c.execute("UPDATE remote_approvals SET decision='timed_out' WHERE approval_id=? AND decision IS NULL", (aid,))
                    continue
                await asyncio.sleep(0.05)
            decision = answer["decision"]
            grant = json.loads(answer["grant_json"] or "{}")
            # 只消费上面按本机卡片选项解析出来的那个决定（option_id）；报文里的 scope_kind / lifetime 不再进 sentinel.decide
            sentinel.decide(aid, decision, option_id=grant.get("option_id"),
                            edited_payload=json.loads(answer["edited_payload"]) if answer["edited_payload"] else None,
                            by={"via": "remote", "rc_id": self.row["rc_id"]})
            self.emit("tool.approval_resolved", {"approval_id": aid, "decision": decision})
            return sentinel.execute_request(aid, ctx, tool.name, args)
        except asyncio.CancelledError:
            with db.write() as c:
                c.execute("UPDATE remote_approvals SET decision='timed_out' WHERE approval_id=? AND decision IS NULL", (aid,))
            self.emit("tool.approval_resolved", {"approval_id": aid, "decision": "timed_out"})
            raise
        finally:
            with db.write() as c:
                c.execute("UPDATE remote_approvals SET row_json='{}',edited_payload=NULL,grant_json=NULL WHERE approval_id=?", (aid,))
                c.execute("UPDATE remote_calls SET state='running' WHERE origin_core=? AND rc_id=? AND state='awaiting_approval'", (self.row["origin_core"], self.row["rc_id"]))
