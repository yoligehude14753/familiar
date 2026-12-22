# 桌面混合执行的装配与会话路由：本地 loop、云端工具、租约与睡眠交接。
# 用法：App.hybrid，由 Gateway 启停；desk_hybrid 默认关闭。
# 依赖：SessionOwners/SessionLog（hybrid/sessions.py）、现有 agent、Noise CloudLink；不触发部署或数据迁移。
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import time
import uuid
from pathlib import Path

from ..base import oscompat
from ..store import tables
from ..base import tail as tailshape
from ..identity import trust
from ..store.db import dumps, new_id, now
from ..jobs import bg
from ..base.textclip import preview_args_clipped
from ..base.tool_api import ALLOW_ALL, ToolContext
from ..base.turn_context import REMOTE
from ..store.session_tags import is_tagged_session
from .identity import Identity, CORE_METHODS, digest
from .link import CloudLink
from .options import Options, placement
from .remote import ToolsService, RemoteError
from .sessions import SessionOwners, SessionLog, set_applying
from ..turn.turn_registry import Busy, TurnHandle

log = logging.getLogger("pam.hybrid")
FORGET_CURSOR_KV = "desktop.forget_cursor"  # 云端遗忘记录处理到哪一条（at）


async def resolved(value):
    return await value if inspect.isawaitable(value) else value


class DesktopHybrid:
    def __init__(self, app, db, cfg, bus, ws, executor):
        self.app, self.db, self.cfg, self.bus, self.ws = app, db, cfg, bus, ws
        self.options = Options.read(cfg.data_dir)
        self.owners = SessionOwners(app)
        self.sessions = SessionLog(app, origin=self.options.node_id)
        self.identity = Identity(app)
        self.tools = ToolsService(app, executor)
        self.link = CloudLink(self)
        self.gateway = None
        self.task = None
        self.sleeping = False
        self.sleep_budget_s: float | None = 2.25  # 系统睡眠前交接的总时限；None = 不限时（测试用，避免按真实时钟判超时）
        self.owned = {}
        self.proxy_sessions = set()
        self.watchers = {}
        self.last_activity = {}
        self.receive_locks = {}
        self.session_locks = {}
        self.sync_lock = asyncio.Lock()
        self.approve_lock = asyncio.Lock()
        self.restored = False
        self.sync_error = None
        self._forget_at = 0.0  # 上次取云端遗忘记录的时刻（monotonic）
        self.lease_task = None
        self._beat_stop: asyncio.Event | None = None
        self.up = False  # 网关在跑（start 调过、stop 还没调）：模块开关变化只在这时起停循环
        self.resuming = set()
        self.bus.observe(self._event)

    @property
    def local(self):
        return self.options.runtime == "local"

    @property
    def enabled(self):
        return self.app.modules.enabled("desk_hybrid")

    @property
    def mode(self):
        return self.db.kv_get("desktop.mode") or self.options.mode

    def status(self):
        return {"enabled": self.enabled, "module_enabled": self.enabled, "runtime": "local" if self.local else "cloud",
                "mode": self.mode, "role": self.cfg.core_role, "connected": self.link.connected, "sleeping": self.sleeping, "sync_error": self.sync_error}

    def background(self, coro):
        """转调 bg.spawn（登记在 jobs/bg.py，名字 hybrid.task）。不是自己的起任务小函数：user_input._enqueue 默认用它（user_input.py 归 M65，本包不动）。"""
        return bg.spawn(coro, name="hybrid.task")

    def begin_turn(self, sid):
        if not self.enabled or not self.local or sid not in self.owned:
            return
        with self.db.write() as c:
            c.execute("INSERT INTO hybrid_turns(session_id,state,epoch,updated_at) VALUES(?,'running',?,?) "
                      "ON CONFLICT(session_id) DO UPDATE SET state='running',epoch=excluded.epoch,updated_at=excluded.updated_at",
                      (sid, self.owned[sid]["epoch"], now()))
            row = c.execute("SELECT context FROM sessions WHERE session_id=?", (sid,)).fetchone()
            context = json.loads(row[0] or "{}")
            context["desktop_turn"] = "running"
            self.app.session_store.session_patch(sid, context=dumps(context), updated_at=now(), c=c)

    def turn_finished(self, sid, status):
        if self.local:
            if sid not in self.owned:  # 先看归属再开写事务：不归本机 / 没开混合执行时每轮都是空事务
                return
        elif not self.enabled:
            return
        with self.db.write() as c:
            if self.local:
                ok = status in ("done", "max_steps", "nothing_to_do")
                c.execute("UPDATE hybrid_turns SET state=?,reason_code=?,updated_at=? WHERE session_id=? AND state='running'",
                          ("succeeded" if ok else "failed", None if ok else "interrupted", now(), sid))
            row = c.execute("SELECT context FROM sessions WHERE session_id=?", (sid,)).fetchone()
            if row:
                context = json.loads(row[0] or "{}")
                context["desktop_turn"] = "running" if self.local and (self.sleeping or not self.sessions.valid(sid)) else "done"
                if not self.local:
                    context.pop("desktop_resume", None)
                self.app.session_store.session_patch(sid, context=dumps(context), updated_at=now(), c=c)

    def _watch_leases(self):
        """租约巡检的一拍（hybrid_watch_leases，每 0.25 s）：本机持有的会话租约失效了就按交接取消。"""
        for sid, owner in list(self.owned.items()):
            if self.cfg.core_role == "hybrid" and not self.sessions.valid(sid, owner["epoch"]):
                self._handoff_cancel(sid)

    # ---------- 起停：跟模块开关走（desk_hybrid 关着不起任何循环，开关一开就起、一关就停）----------
    async def start(self):
        """网关起来时调一次：从此「网关在跑」，模块开着就起两条拍（hybrid_maintain、本机运行时再加 hybrid_watch_leases）；模块关着什么都不起，开关打开时再起。"""
        self.up = True
        if not self.enabled or self.task:
            return
        if self.local:
            self.app.agent.queue.settle_running(hybrid=True)  # 跑到一半的那条：这一轮由 _recover_interrupted 接着做的就算并进去了，不再从头回一遍（G-C7-10）
        self._beat_stop = stop = asyncio.Event()
        jm = self.app.job_manager
        if self.local:
            self.lease_task = jm.loop("hybrid_watch_leases", self._watch_leases, every_s=0.25, stop=stop)
        self.task = jm.loop("hybrid_maintain", self._maintain, every_s=2.0, stop=stop)

    async def stop(self):
        """网关收尾：不再响应开关，收掉全部。"""
        self.up = False
        await self._shutdown()

    def _module_switched(self, changed: list) -> None:
        """模块开关变了（modules.updated）：网关在跑时，开了就起拍、关了就收掉（同步的事件回调里只能派后台任务）。"""
        if "desk_hybrid" not in changed or not self.up:
            return
        if self.enabled:
            bg.spawn(self.start(), name="hybrid.module_on", quiet=True)
        else:
            bg.spawn(self._module_off(), name="hybrid.module_off", quiet=True)

    async def _module_off(self):
        """模块被关：本机还持有的会话先交回云端（和 Mac 睡眠前同一套），再收掉循环；交接做完不留「正在交接」的状态，下次打开从头连。"""
        if self.local and self.owned:
            try:
                await self.sleep()
            except Exception:  # 交不回去也要把循环收掉（会话租约到期云端自己接管）
                log.exception("hybrid 关模块时交回会话")
            self.sleeping = False
        await self._shutdown()

    async def _shutdown(self):
        if self._beat_stop is not None:
            self._beat_stop.set()
        for t in (self.lease_task, self.task):
            if t:
                t.cancel()
                await asyncio.gather(t, return_exceptions=True)
        self.lease_task = self.task = self._beat_stop = None
        kids = [t for t in bg.pending("hybrid.") if t is not asyncio.current_task()]  # 桌面混合起的任务（登记在 jobs/bg.py，名字以 hybrid. 开头）；关模块的任务自己就在里面，不能等自己
        for t in kids:
            t.cancel()
        await asyncio.gather(*kids, return_exceptions=True)
        await self.link.close()
        for t in list(self.tools.tasks.values()):
            t.cancel()
        await asyncio.gather(*list(self.tools.tasks.values()), return_exceptions=True)

    def _event(self, ev):
        if ev["event"] == "modules.updated":
            self._module_switched(ev["payload"].get("changed") or [])
            return
        if ev["event"] == "approval.decided" and self.up and self.enabled and self.local and self.cfg.core_role == "hybrid":
            bg.spawn(self._send_decided(), name="hybrid.approve_send", quiet=True)  # 云端代批的卡在本机做了决定：马上送过去，等卡的那次调用不必再等下一拍（2 s）
            return
        if not self.enabled or self.local:
            return
        sid = ev["payload"].get("session_id")
        for conn in list(self.watchers.get(sid, ())):
            if self.gateway and conn in self.gateway.conns:
                bg.spawn(conn.send({"type": "session.event", "event": ev}), name="hybrid.send")

    async def _maintain(self):
        """维护的一拍（hybrid_maintain，每 2 s；只在模块开着时有这条循环）：本机运行时续租、冲会话、续跑；云端运行时让到期的租约过期、接着做没做完的回合。"""
        err: Exception | None = None
        try:
            if self.local:
                if self.sleeping:
                    return
                await self.link.connect()
                if not self.restored:
                    await self._restore_owned()
                    self.restored = True
                for sid, owner in list(self.owned.items()):
                    if self.sleeping:
                        break
                    if now() - self.last_activity.get(sid, now()) >= self.options.idle_seconds and not self.app.agent.busy(sid):
                        await self.release(sid)
                        continue
                    try:
                        result = await self.link.request("sessions.renew", {"session_id": sid, "epoch": owner["epoch"]})
                    except RemoteError as e:  # 云端按 RPC 错误回 owner_changed（hybrid.rpc 的 _check 把它抛成错误帧），不是正常结果里带 error
                        if e.code != "owner_changed":
                            raise
                        result = {"error": {"code": "owner_changed"}}
                    if isinstance(result, dict) and (result.get("error") or {}).get("code") == "owner_changed":
                        await self._lost_session(sid)  # 断网超过租约、云端已接管：离线期间本机写的行送过去并进会话尾部，然后跟云端的版本
                        continue
                    self._check(result)
                    self.sessions.renew(sid, result["epoch"], result["lease_until"], result.get("lease_s", 60))
                    self.owned[sid] = result
                await self.flush_sessions()
                self.sync_error = None
                await self.resume_calls()
                await self._recover_interrupted()
                await self._send_approvals()
                await self.sync_forget()
                for sid in list(self.proxy_sessions):
                    if sid in self.owned or self.sessions.pending(sid, 1):
                        continue  # 本机还持有、或还有没送走的行：不拿云端的版本盖掉
                    await self.refresh(sid)
            else:
                self.owners.expire()
                for row in self.db.all("SELECT s.session_id,s.context FROM sessions s JOIN session_owner o USING(session_id) WHERE o.owner='cloud' AND json_extract(s.context,'$.desktop_resume.epoch')=o.epoch"):
                    marker = json.loads(row["context"])["desktop_resume"]
                    self.resume_turn(row["session_id"], incomplete=marker.get("incomplete", False))
        except asyncio.CancelledError:
            raise
        except (RemoteError, ConnectionError, OSError) as e:
            if isinstance(e, RemoteError) and e.code not in ("unavailable", "busy"):
                self._sync_failed(e)
        except Exception as e:  # noqa: BLE001  不挡下面的租约检查；这一拍的错交给登记
            err = e
        for sid, owner in list(self.owned.items()):
            if not self.sessions.valid(sid, owner["epoch"]):
                self._handoff_cancel(sid)
        if err is not None:
            raise err

    def _sync_failed(self, e):
        """云端拒收（bad_request 等）不是连不上：上送会一直卡在这一批。留在状态里让端上显示，并通知端；原因变了才再通知。"""
        err = {"code": e.code, "message": str(e)[:200], "since": now()}
        if (self.sync_error or {}).get("message") != err["message"]:
            log.warning("混合同步被云端拒收：%s %s", e.code, e)
            self.bus.emit("sessions.updated", {"session_id": "main", "change": "sync_error", **{k: err[k] for k in ("code", "message")}})
        self.sync_error = {**err, "since": (self.sync_error or err)["since"]}

    @property
    def sentinel(self):
        return self.app.sentinel

    def _handoff_cancel(self, sid):
        self.app.agent.cancel(sid, how="handoff")

    def _preview(self, args):
        return preview_args_clipped(self.app.redactor.redact_obj(args, self.cfg.language))

    async def forget_pull(self, p, conn):
        """云端：给 Mac 禁用表 forget_block 里新写进的说法（核对身份同 rpc）。"""
        if not self.enabled or conn is None or not trust.allows(conn.who, "core_peer"):
            raise RemoteError("denied", "此接口只允许已配对的 Familiar 使用")
        return {"entries": self._forget().mirror_pull(float(p.get("after") or 0))}

    def _forget(self):
        return self.app.forget

    def forget_cursor(self) -> float:
        return float(self.db.kv_get(FORGET_CURSOR_KV) or 0)

    def set_forget_cursor(self, at: float) -> None:
        self.db.kv_set(FORGET_CURSOR_KV, repr(float(at)))

    async def sync_forget(self, force: bool = False):
        """取云端新的遗忘记录、清本机副本（平时每 30 s 一次，刚调过 forget.* 立刻做；连不上、清不完都只是下次再来，不挡调用结果）。"""
        if not force and time.monotonic() - self._forget_at < 30:
            return
        self._forget_at = time.monotonic()
        try:
            while True:
                got = (await self.link.request("forget.pull", {"after": self.forget_cursor()})).get("entries") or []
                done = await self._forget().mirror_apply(got) if got else []
                if done:
                    self.set_forget_cursor(done[-1])
                if len(done) < len(got) or not got:
                    break
        except (RemoteError, ConnectionError, OSError):
            self._forget_at = 0.0
        except Exception:
            log.exception("本机遗忘同步失败，稍后重试")

    @staticmethod
    def _check(result):
        if isinstance(result, dict) and result.get("error"):
            err = result["error"]
            raise RemoteError(err.get("code", "bad_request"), err.get("message", "会话操作失败"))
        return result

    def exec_command(self, command):
        """Mac 本机跑命令：和 Procs.darwin_argv 同一份沙箱（只写工作区与临时目录，凭证路径和被屏蔽的文件夹读写都拒）。"""
        try:
            return self.app.procs.darwin_argv(command)
        except RuntimeError as e:
            raise RemoteError("sandbox_unavailable", str(e)) from e

    def should_remote(self, tool, args, ctx):
        return self.enabled and self.local and self.cfg.core_role == "hybrid" and REMOTE.get() is None and placement(tool, args, self.app) == "cloud"

    async def _restore_owned(self):
        if not self.local:
            return
        await self.flush_sessions()
        rows = self.db.all("SELECT * FROM session_owner WHERE owner=?", (self.options.node_id,))
        for old in rows:
            sid, epoch = old["session_id"], old["epoch"]
            if sid in self.owned:
                continue
            try:
                result = self._check(await self.link.request("sessions.renew", {"session_id": sid, "epoch": epoch}))
            except RemoteError:
                continue
            self.sessions.begin(sid, epoch, result["lease_until"], result.get("lease_s", 60))
            self.owned[sid] = result
            self.last_activity.setdefault(sid, now())

    async def _recover_interrupted(self):
        if not self.local or not self.enabled or self.cfg.core_role != "hybrid":
            return
        for sid, owner in list(self.owned.items()):
            turn = self.db.one("SELECT state,epoch FROM hybrid_turns WHERE session_id=?", (sid,))
            if not turn or turn["state"] != "running" or turn["epoch"] != owner["epoch"] or self.app.agent.busy(sid):
                continue
            rows = self.db.all("SELECT * FROM messages WHERE session_id=? AND role='assistant' AND tool_calls IS NOT NULL ORDER BY created_at", (sid,))
            waiting = False
            missing = []
            for msg in rows:
                for tc in json.loads(msg["tool_calls"] or "[]"):
                    if self.db.one("SELECT 1 FROM messages WHERE session_id=? AND role='tool' AND tool_call_id=?", (sid, tc["id"])):
                        continue
                    pending = self.db.one("SELECT * FROM pending_remote_calls WHERE session_id=? AND tool_call_id=?", (sid, tc["id"]))
                    if pending and pending["state"] != "done":
                        waiting = True
                        continue
                    missing.append((tc, pending))
            if waiting:
                continue
            shape = tailshape.classify(self.app.session_store.history(sid, limit=50))
            if not missing and not tailshape.interrupted(shape):
                with self.db.write() as c:
                    c.execute("UPDATE hybrid_turns SET state='succeeded',updated_at=? WHERE session_id=?", (now(), sid))
                continue
            for tc, pending in missing:
                name = tc.get("function", {}).get("name", "unknown")
                content = "Familiar 重启时这一步还没有结果，动作可能已部分执行；请先核对状态，不要自动重复执行。"
                if pending:
                    result = self.app.redactor.redact_obj(json.loads(pending["result_json"] or "{}"), self.cfg.language)
                    content = str(result.get("content") or content)
                    result_mid = pending["result_message_id"]
                else:
                    result_mid = new_id("msg")
                self.app.session_store.add_message(sid, "tool", content, tool_call_id=tc["id"], name=name, meta={"interrupted": True},
                                                   message_id=result_mid, touch=False, on_conflict="ignore")
            if not self.db.kv_get(f"desktop.recovered:{sid}:{owner['epoch']}"):
                self.db.kv_set(f"desktop.recovered:{sid}:{owner['epoch']}", "1")
                text = tailshape.resume_text(shape, "Familiar 重启后接着做没做完的那一轮。请先核对每个结果未知的动作是否已生效；不要自动重发消息、付款或其他外部操作。")
                # 档位照被打断的那一轮（agent.recovery.resume_tier）：用户的仍是用户的，系统发起的不因这句隐藏输入（来源默认 chat）抬进 1、2 档
                bg.spawn(self.app.agent.queue.submit(text, session_id=sid, hidden_input=True,
                                                        input_meta={"desktop_recovery": True}, tier=self.app.agent.recovery.resume_tier(sid), llm_kind="hybrid.turn"), name="hybrid.run_turn")

    def store_owner(self, row):
        if self.local:
            with self.db.write() as c:
                c.execute("INSERT OR REPLACE INTO session_owner(session_id,owner,epoch,lease_until,uploaded_upto) VALUES(?,?,?,?,?)",
                          tuple(row[k] for k in ("session_id", "owner", "epoch", "lease_until", "uploaded_upto")))

    async def claim(self, sid):
        async with self.session_locks.setdefault(sid, asyncio.Lock()):
            if self.sleeping:
                raise RemoteError("unavailable", "Mac 正在交接会话")
            if sid in self.owned and self.sessions.valid(sid, self.owned[sid]["epoch"]):
                return self.owned[sid]
            await self.link.connect()
            await self.flush_sessions()
            session = self.app.session_store.session(sid)
            result = self._check(await self.link.request("sessions.claim", {"session_id": sid, "create": True,
                         "title": session.get("title"), "kind": session["kind"], "parent_id": session.get("parent_id"), "depth": session.get("depth", 0)}))
            await self.refresh(sid)
            self.store_owner(result)
            self.sessions.begin(sid, result["epoch"], result["lease_until"], result.get("lease_s", 60))
            self.owned[sid] = result
            self.proxy_sessions.discard(sid)
            self.last_activity[sid] = now()
            return result

    async def flush_memory(self, transcript, sid=None):
        if is_tagged_session(self.db, sid):
            return 0
        if self.enabled and self.local and self.cfg.core_role == "hybrid":
            result = await self.link.request("memory.flush", {"transcript": transcript, "session_id": sid}, timeout=self.cfg.tool_timeout_s)
            return int(result.get("flushed", 0))
        return await self.app.memory.flush(transcript)

    async def refresh(self, sid, origin=None):
        result = await self.link.request("sessions.snapshot", {"session_id": sid, "origin": origin or self.options.node_id})
        self._check(result)
        await resolved(self.sessions.import_snapshot(sid, result))
        self.bus.emit("sessions.updated", {"session_id": sid, "change": "synced"})

    async def flush_sessions(self):
        if not self.local:
            return True
        async with self.sync_lock:
            rows = self.sessions.pending(limit=500)
            while rows:
                groups = {}
                for row in rows:
                    groups.setdefault((row["session_id"], row["epoch"]), []).append(row)
                for (sid, epoch), batch in groups.items():
                    result = self._check(await self.link.request("sessions.push", {"session_id": sid, "epoch": epoch, "rows": batch}))
                    self.sessions.ack(sid, result["ack_upto"])
                    if result.get("owner_changed"):
                        self._handoff_cancel(sid)
                        self.sessions.end(sid, epoch)
                        self.owned.pop(sid, None)
                        self.proxy_sessions.add(sid)  # 这个会话现在归云端：之后的状态从云端取（离线期间的输入云端已并进会话尾部）
                    elif sid in self.owned and self.owned[sid]["epoch"] == epoch:
                        self.owned[sid]["uploaded_upto"] = result["uploaded_upto"]
                rows = self.sessions.pending(limit=500)
        return True

    async def _lost_session(self, sid):
        """云端因租约超期接管了这个会话（本机续租收到 owner_changed）：把离线期间本机记下的行按原来的 epoch 送过去（云端并进会话尾部、冲突留痕），
        送完本机交出写权、改跟云端的版本（proxy_sessions 每拍对一次快照）。送不过去就留着，下一拍再来——日志在本机没确认前不会清。"""
        await self.flush_sessions()
        owner = self.owned.get(sid)
        if owner and not self.sessions.pending(sid, 1):
            self._handoff_cancel(sid)
            self.sessions.end(sid, owner["epoch"])
            self.owned.pop(sid, None)
            self.proxy_sessions.add(sid)

    async def release(self, sid, resume=False):
        async with self.session_locks.setdefault(sid, asyncio.Lock()):
            owner = self.owned.get(sid)
            if not owner:
                return {}
            await self.flush_sessions()
            if sid not in self.owned:
                raise RemoteError("owner_changed", "会话所有权已改变")
            try:
                result = self._check(await self.link.request("sessions.release", {"session_id": sid, "epoch": owner["epoch"], "uploaded_upto": owner.get("uploaded_upto", 0), "resume": resume}))
            except RemoteError as e:
                if e.code != "owner_changed":
                    raise
                await self._lost_session(sid)  # 云端已因租约超期接管：没有什么可交还的，和续租收到 owner_changed 同一个收尾，不留在 owned 里每拍重试
                return {}
            self.sessions.end(sid, owner["epoch"])
            self.store_owner(result)
            self.owned.pop(sid, None)
            if resume:
                self.proxy_sessions.add(sid)
            return result

    def _awaiting_card(self, rc):
        """这次云端调用正在等的审批卡（云端出了卡、本机已登记、还没决定）；没有返回 None。"""
        row = self.db.one("SELECT a.approval_id,a.tool FROM approvals a JOIN remote_approval_links l ON l.approval_id=a.approval_id WHERE l.rc_id=? AND a.status='pending' LIMIT 1", (rc,))
        return row

    async def execute(self, call_id, tool, args, ctx, message_id):
        owner = await self.claim(ctx.session_id)
        began = time.monotonic()  # 此后用户说话（点卡）都要叫醒这一次的等待，哪怕落在两次 watch 之间
        mid = new_id("msg")
        rc = None
        parked = self.db.one("SELECT * FROM pending_remote_calls WHERE session_id=? AND tool_call_id=? AND state IN ('parked','parked_done')",
                             (ctx.session_id, call_id))
        if parked and (parked["name"] != tool.name or json.loads(parked["args"]) != args):
            raise ValueError("原远端调用参数已改变")
        if parked and parked["owner_epoch"] == owner["epoch"]:
            # 只接同一 invocation 的原 rc_id，参数相同的新调用不能认领。
            rc = parked["rc_id"]
            with self.db.write() as c:
                c.execute("UPDATE pending_remote_calls SET tool_call_id=?,result_message_id=?,state=? WHERE rc_id=? AND state IN ('parked','parked_done')",
                          (call_id, mid, "done" if parked["state"] == "parked_done" else "sent", rc))
            if parked["state"] == "parked_done":
                result = json.loads(parked["result_json"])
                self.bus.emit("delta.tool_started", {"session_id": ctx.session_id, "message_id": message_id, "tool_call_id": call_id, "name": tool.name,
                                                         "args": self._preview(args)})
                self.bus.emit("delta.tool_completed", {"session_id": ctx.session_id, "tool_call_id": call_id, "name": tool.name, "status": result.get("status", "error"),
                                                           "summary": str(result.get("content", ""))[:300]})
                return result
            self.bus.emit("delta.tool_started", {"session_id": ctx.session_id, "message_id": message_id, "tool_call_id": call_id, "name": tool.name,
                                                     "args": self._preview(args)})
            await self._send_approvals()  # 本机攒着没发的「批准」现在可以放行了
        elif parked:
            await self._abandon_parked(parked)
        if rc is None:
            rc = "rc_" + uuid.uuid4().hex
            with self.db.write() as c:
                c.execute("INSERT INTO pending_remote_calls(rc_id,tool_call_id,session_id,owner_epoch,name,args,state,result_message_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                          (rc, call_id, ctx.session_id, owner["epoch"], tool.name, dumps(args), "sent", mid, now()))
            self.bus.emit("delta.tool_started", {"session_id": ctx.session_id, "message_id": message_id, "tool_call_id": call_id, "name": tool.name,
                                                     "args": self._preview(args)})
            try:
                # 触发这一轮的用户消息要先到云端：云端工具的「要用户本人这一轮发的消息」检查（tools.source_error）按 input_id 去父会话里查（N07）。
                if ctx.turn.get("input_id") or ctx.turn.get("steered_ids"):
                    await self.flush_sessions()
                # 只有这里发送 tools.call；任何异常/重启之后都只允许 tools.resume。
                response = await self.link.request("tools.call", {"rc_id": rc, "tool_call_id": call_id, "name": tool.name, "args": args,
                           "args_sha256": digest(args), "ctx": {"session_id": ctx.session_id, "owner_epoch": owner["epoch"], "audience": ctx.audience,
                           "depth": ctx.depth, "turn_id": ctx.turn_id, "message_id": message_id or None, "result_message_id": mid,
                           # 这次委托实际有效的工具范围（原则 23）：远端只能按它收窄，缺了不是「不限」。ALLOW_ALL 显式写成 "all"
                           "allow": "all" if ctx.allow is ALLOW_ALL else sorted(ctx.allow),
                           # 发起方原样带上（原则 23）：定时任务、主动、后台的回合到了云端照样按后台规则判审批，不当成当面聊天
                           "input_id": ctx.turn.get("input_id"), "steered_ids": list(ctx.turn.get("steered_ids") or [])[:20],
                           "origin": ctx.origin, "job_id": ctx.job_id, "goal_id": ctx.goal_id, "idea_id": ctx.idea_id}})
                with self.db.write() as c:
                    c.execute("UPDATE pending_remote_calls SET accepted_term=COALESCE(accepted_term,?) WHERE rc_id=?", (response.get("term", self.link.term), rc))
            except RemoteError as e:
                if e.code != "unavailable":
                    await self.complete(rc, {"id": call_id, "name": tool.name, "args": {}, "status": "error", "content": f"{e.code}: {e}"})
        disconnected = None
        try:
            while True:
                row = self.db.one("SELECT * FROM pending_remote_calls WHERE rc_id=?", (rc,))
                if row["state"] == "done":
                    if tool.name.startswith("forget."):
                        await self.sync_forget(force=True)  # 云端刚忘完：本机的副本趁这一轮就清，不等下一拍
                    return {**json.loads(row["result_json"]), "_message_id": row["result_message_id"]}
                try:
                    await self.resume_calls(rc)
                    disconnected = None
                except RemoteError:
                    disconnected = disconnected or time.monotonic()
                    if time.monotonic() - disconnected > 35:
                        result = {"id": call_id, "name": tool.name, "args": {}, "status": "error", "content": "云端连接已中断，调用结果暂时未知。已保留调用标识，恢复后只取原结果，请勿重复执行。"}
                        self._tool_message(row, result)
                        return {**result, "_message_id": mid}
                card = self._awaiting_card(rc) if ctx.audience in ("chat", "side") else None
                if card:
                    # 云端那次调用在等这张卡：和本机 gate 同一套等法（决定 / 用户说话马上醒），而不是干轮询。
                    # 用户插话只结束本机等待，远端保留原 rc_id；批准后继续原执行并交回结果。
                    if await self.sentinel.watch(card["approval_id"], ctx.session_id, 2.0, since=began) == "spoke":
                        return self._park(rc, call_id, tool, card["approval_id"])
                    continue
                await asyncio.sleep(0.1)
        except asyncio.CancelledError:
            # 睡眠交接保留云端任务；用户取消才显式取消远端。
            if not self.sleeping:
                try:
                    await self.link.request("tools.cancel", {"rc_id": rc})
                except RemoteError:
                    pass
            raise

    def _park(self, rc, call_id, tool, approval_id):
        """把还在等批的云端调用留按原 rc_id 接续，并给模型本机 gate 同款的「在等用户确认」结果（卡仍是待批）。"""
        sn = self.sentinel
        with self.db.write() as c:
            c.execute("UPDATE pending_remote_calls SET state='parked' WHERE rc_id=? AND state='sent'", (rc,))
        result = {"error": "在等用户确认，他刚说了话", "decision": sn.USER_SPOKE, "approval_id": approval_id, "reason": sn.USER_SPOKE_REASON}
        return {"id": call_id, "name": tool.name, "args": {}, "status": "denied", "content": dumps(result)}

    async def _abandon_parked(self, row):
        """留着没人认领、又过期或换了会话写权的那一份：通知云端不要再等，本机记作结束（不写消息：它对应的那次调用早已回过「在等用户确认」）。"""
        with self.db.write() as c:
            c.execute("UPDATE pending_remote_calls SET state='done',result_json=? WHERE rc_id=? AND state IN ('parked','parked_done')",
                      (dumps({"status": "cancelled", "content": "没有认领，已放弃"}), row["rc_id"]))
        try:
            await self.link.request("tools.cancel", {"rc_id": row["rc_id"]})
        except RemoteError:
            pass

    async def resume_calls(self, rc=None):
        rows = self.db.all("SELECT * FROM pending_remote_calls WHERE state NOT IN ('done','parked_done')" + (" AND rc_id=?" if rc else ""), (rc,) if rc else ())
        if not rows:
            return
        reply = await self.link.request("tools.resume", {"calls": [{"rc_id": r["rc_id"], "after_seq": r["after_seq"]} for r in rows]})
        for item in reply.get("calls", []):
            for frame in item.get("frames", []):
                await self.receive(frame)
            if item.get("state") == "failover_unknown" and not item.get("frames"):
                row = self.db.one("SELECT * FROM pending_remote_calls WHERE rc_id=?", (item["rc_id"],))
                if row:
                    await self.complete(row["rc_id"], {"id": row["tool_call_id"], "name": row["name"], "args": {}, "status": "error", "content": "云端切换后原调用结果未知；不会自动重放。"})

    def _tool_message(self, row, result, c=None):
        def write(cx):
            self.app.session_store.add_message(row["session_id"], "tool", str(result.get("content", "")), tool_call_id=row["tool_call_id"], name=row["name"],
                                               meta={"remote_call": row["rc_id"]}, message_id=row["result_message_id"], on_conflict="update", c=cx)
        if c is None:
            with self.db.write() as cx:
                write(cx)
        else:
            write(c)

    async def complete(self, rc, result, seq=None, term=None):
        row = self.db.one("SELECT * FROM pending_remote_calls WHERE rc_id=?", (rc,))
        if not row or row["state"] in ("done", "parked_done"):
            return
        result = self.app.redactor.redact_obj(result, self.cfg.language)
        if row["state"] == "parked":
            self.app.session_store.post_agent_message(row["session_id"], str(result.get("content", "")),
                                                     meta={"rc_id": rc, "tool_call_id": row["tool_call_id"]})
            with self.db.write() as c:
                c.execute("UPDATE pending_remote_calls SET state='done',result_json=?,after_seq=COALESCE(?,after_seq),accepted_term=COALESCE(?,accepted_term) WHERE rc_id=?", (dumps(result), seq, term, rc))
            return
        with self.db.write() as c:
            self._tool_message(row, result, c)
            c.execute("UPDATE pending_remote_calls SET state='done',result_json=?,after_seq=COALESCE(?,after_seq),accepted_term=COALESCE(?,accepted_term) WHERE rc_id=?", (dumps(result), seq, term, rc))
        self.bus.emit("delta.tool_completed", {"session_id": row["session_id"], "tool_call_id": row["tool_call_id"], "name": row["name"], "status": result.get("status", "error"), "summary": str(result.get("content", ""))[:300]})

    async def receive(self, frame):
        kind = frame.get("type", "")
        if kind == "session.event":
            ev = frame.get("event") or {}
            payload = ev.get("payload") or {}
            sid = payload.get("session_id")
            if sid in self.proxy_sessions:
                if ev.get("event") in ("delta.message_done", "delta.turn_done"):
                    await self.refresh(sid)
                # 助手消息的流在云端：本机不转发它的开始 / 终态 / 补丁，整条消息由 refresh 写进历史后发 sessions.updated{synced}
                if ev.get("event") in ("delta.message_done", "delta.message_patch") or (ev.get("event") == "delta.message_start" and payload.get("role") != "user"):
                    return
                self.bus.emit(ev["event"], payload)
            return
        if kind == "session.cancel":
            p = frame.get("params") or {}
            sid = p.get("session_id")
            owner = self.owned.get(sid)
            if owner and owner["epoch"] == p.get("owner_epoch") and self.sessions.valid(sid, owner["epoch"]):
                from ..turn.agent import STOP_HOWS

                how = p.get("how")
                self.app.agent.cancel(sid, how=how if how in STOP_HOWS else "user")  # 帧里没带（或不是五个来源之一）按用户停
            return
        if kind == "session.click":
            p = frame.get("params") or {}
            sid = p.get("session_id")
            owner = self.owned.get(sid)
            if owner and owner["epoch"] == p.get("owner_epoch") and self.sessions.valid(sid, owner["epoch"]):
                try:
                    await self.gateway.rpc.route("approval.decide").fn({k: v for k, v in p.items() if k not in ("session_id", "owner_epoch")}, None)
                except Exception as e:  # noqa: BLE001  已决定 / 已作废等：按那张卡当前的状态为准，不回给点的那一端
                    log.info("转来的点卡没收：%s", e)
            return
        if kind == "session.input":
            p = frame.get("params") or {}
            sid = p.get("session_id")
            if sid in self.owned and self.sessions.valid(sid):
                await self.gateway.rpc.route("chat.stream").fn(p, None)
            return
        rc = frame.get("rc_id")
        async with self.receive_locks.setdefault(rc, asyncio.Lock()):
            row = self.db.one("SELECT * FROM pending_remote_calls WHERE rc_id=?", (rc,))
            if not row:
                return
            seq, term = frame.get("seq", 0), frame.get("term", 0)
            if row["accepted_term"] is not None and term < row["accepted_term"]:
                return
            if seq <= row["after_seq"]:
                return
            if seq != row["after_seq"] + 1:
                return  # 留给下一次 resume 补齐，不能越过缺帧确认。
            if row["state"] == "detached":
                with self.db.write() as c:
                    c.execute("UPDATE pending_remote_calls SET after_seq=?,accepted_term=? WHERE rc_id=?", (seq, term, rc))
                try:
                    await self.link.request("tools.ack", {"rc_id": rc, "seq": seq})
                except RemoteError:
                    pass
                return
            if kind == "tool.result":
                await self.complete(rc, frame["result"], seq, term)
            elif kind == "tool.effect":
                await self.import_effect(row, frame)
            elif kind == "tool.approval_needed":
                appr = {**frame["approval"], "session_id": row["session_id"]}
                appr["message_id"] = self._tool_parent(row)
                appr["created_at"] = now()  # 本机的卡按本机时钟记：用户点卡、说话的时间都是本机时钟，和云端时钟比会差出时钟偏差
                with self.db.write() as c:
                    self.app.sentinel.adopt(appr)  # 审批表只由哨兵写；同一个事务里再记关联
                    c.execute("INSERT OR IGNORE INTO remote_approval_links(approval_id,rc_id) VALUES(?,?)", (appr["approval_id"], rc))
                view = self.app.sentinel.view(appr)
                self.bus.emit("approval.requested", {**view, "tool": appr["tool"], "payload": json.loads(appr["payload"]),
                                                          "scope": json.loads(appr["scope"]), "reason": appr["reason"]})
            elif kind == "tool.approval_resolved":
                appr = self.db.one("SELECT * FROM approvals WHERE approval_id=?", (frame.get("approval_id"),))
                if appr and appr["status"] == "pending":
                    self.app.sentinel.decide(appr["approval_id"], frame.get("decision", "timed_out"))
            with self.db.write() as c:
                c.execute("UPDATE pending_remote_calls SET after_seq=?,accepted_term=? WHERE rc_id=?", (seq, term, rc))
            # 结果与去重标记均已提交；ack 失败时重推也不会重复写消息。
            try:
                await self.link.request("tools.ack", {"rc_id": rc, "seq": seq})
            except RemoteError:
                pass

    def _tool_parent(self, row):
        found = self.db.all("SELECT message_id,tool_calls FROM messages WHERE session_id=? AND tool_calls IS NOT NULL ORDER BY created_at DESC LIMIT 30", (row["session_id"],))
        return next((m["message_id"] for m in found if any(c.get("id") == row["tool_call_id"] for c in json.loads(m["tool_calls"]))), None)

    async def import_effect(self, call, frame):
        tbl, row = frame.get("table"), dict(frame.get("row") or {})
        if tbl not in ("presentations", "todos", "artifacts", "messages"):
            raise RemoteError("bad_request", "未知工具副作用")
        row["session_id"] = call["session_id"]
        if tbl == "presentations":
            row["message_id"] = self._tool_parent(call)
        if tbl == "artifacts":
            aid = str(row.get("artifact_id", ""))
            if not aid or not all(ch.isalnum() or ch in "_-" for ch in aid):
                raise RemoteError("bad_request", "产物标识无效")
            relative = f"artifacts/hybrid/{aid}/{oscompat.safe_filename(Path(row['path']).name)}"
            dest = self.ws.path(relative)
            dest.parent.mkdir(parents=True, exist_ok=True)
            temp = dest.with_suffix(dest.suffix + ".part")
            try:
                with temp.open("wb") as sink:
                    status, _, _ = await self.link.http("GET", f"/v1/artifacts/{aid}/file", sink=sink)
                if status != 200:
                    raise RemoteError("unavailable", "云端产物尚未取回")
                temp.replace(dest)
            finally:
                temp.unlink(missing_ok=True)
            row["path"] = relative
        # 云端副作用写进本机：不记进待上送日志（N07）。上送回去的行主键在云端已属于影子会话，云端会按「主键已属于其他会话」拒收，
        # 而这一行不被确认，之后这台 Mac 所有会话的上送都被它卡住。
        with self.db.write() as c:
            set_applying(c, True)
            try:
                tables.upsert_row(self.app, tbl, row, c=c)
            finally:
                set_applying(c, False)
        if tbl == "presentations":
            self.bus.emit("delta.presentation", {"session_id": call["session_id"], "host_message_id": row.get("message_id"),
                              "presentation_id": row["presentation_id"], "kind": row["kind"], "data": json.loads(row["data"]), "state": json.loads(row["state"]), "update": True})

    async def _send_approvals(self):
        """本机上已决定的、云端代批那一次调用在等的审批卡，把决定发给云端（每拍一次；本机一做出决定也马上发，不等下一拍）。"""
        async with self.approve_lock:
            await self._send_approvals_locked()

    async def _send_approvals_locked(self):
        # 决定直接交给执行 Core；parked 表示本机等待者已返回，不改变请求身份或执行权。
        rows = self.db.all("SELECT a.*,l.rc_id,l.decision_sent FROM approvals a JOIN remote_approval_links l ON l.approval_id=a.approval_id "
                            "LEFT JOIN pending_remote_calls p ON p.rc_id=l.rc_id "
                            "WHERE a.status!='pending' AND COALESCE(l.decision_sent,'')!=COALESCE(a.decision,'')")
        for row in rows:
            grant = json.loads(row.get("decided_by") or "{}").get("rule", {})
            try:
                # option_id 是这次决定真正落在卡上的那一项：执行方按它解析范围和寿命（两张卡上的 range / lifetime 只是同一份的备份）
                await self.link.request("tools.approve", {"rc_id": row["rc_id"], "approval_id": row["approval_id"], "decision": row["decision"],
                                                          "option_id": grant.get("option_id"),
                                                          "edited_payload": json.loads(row["edited_payload"]) if row.get("edited_payload") else None,
                                                          "scope": grant.get("scope_kind"), "lifetime": grant.get("lifetime")})
                with self.db.write() as c:
                    c.execute("UPDATE remote_approval_links SET decision_sent=? WHERE approval_id=?", (row["decision"], row["approval_id"]))
            except RemoteError as e:
                if e.code != "not_found":
                    raise

    async def _send_decided(self):
        try:
            await self._send_approvals()
        except (RemoteError, ConnectionError, OSError):
            pass  # 连不上：_maintain 下一拍再送

    async def handle_chat(self, p, conn, rpc):
        if not self.enabled:
            return None
        sid = p.get("session_id") or self.app.session_store.main_session_id()
        if self.local:
            if self.cfg.core_role == "local":
                return None  # A 容灾：沿用本地运行和恢复合并。
            if self.cfg.core_role != "hybrid":
                return await self._proxy_chat(p, sid)
            if p.get("background") or p.get("runtime") == "cloud" or self.mode != "auto":
                if sid in self.owned:
                    if self.app.agent.busy(sid):
                        raise RemoteError("busy", "本机回合完成后才能切换到云端")
                    await self.release(sid)
                return await self._proxy_chat(p, sid)
            if not self.sleeping:
                try:
                    await self.claim(sid)
                    self.last_activity[sid] = now()
                    return None
                except RemoteError as e:
                    if e.code not in ("busy", "unavailable"):
                        raise
            if sid in self.owned:
                if self.app.agent.busy(sid):
                    return None  # 当前本机回合不被另一条输入抢走。
                await self.release(sid)
            return await self._proxy_chat(p, sid)
        owner = self.db.one("SELECT * FROM session_owner WHERE session_id=?", (sid,))
        if owner and owner["owner"] != "cloud" and owner["lease_until"] > now():
            if conn is not None and trust.allows(conn.who, "core_peer") and conn.who["node_id"] != owner["owner"]:
                raise RemoteError("owner_changed", "只有会话持有 Familiar 可以继续该会话")
            target = next((c for c in self.gateway.conns if trust.allows(c.who, "core_peer") and c.who["node_id"] == owner["owner"]), None)
            if target:
                mid = str(p.get("client_message_id") or new_id("msg"))
                await target.send({"type": "session.input", "params": {**p, "session_id": sid, "owner_epoch": owner["epoch"], "client_message_id": mid}})
                return {"message_id": mid, "session_id": sid}
            raise RemoteError("busy", "会话仍由 Mac 持有，等待其租约到期")
        if conn and trust.allows(conn.who, "core_peer"):
            self.watchers.setdefault(sid, set()).add(conn)
        return None

    async def forward_click(self, sid, p, conn):
        """云端收到点审批卡、而这个会话归 Mac 持有（卡的等待者在 Mac 的回合里）：把点击转给持有者，返回 True；不是这种情况返回 False（照常在本机处理）。"""
        if not self.enabled or self.local:
            return False
        owner = self.db.one("SELECT * FROM session_owner WHERE session_id=?", (sid,))
        if not owner or owner["owner"] == "cloud" or owner["lease_until"] <= now():
            return False
        target = next((c for c in self.gateway.conns if trust.allows(c.who, "core_peer") and c.who["node_id"] == owner["owner"]), None)
        if not target:
            raise RemoteError("busy", "会话仍由 Mac 持有，等待其在线")
        await target.send({"type": "session.click", "params": {**p, "session_id": sid, "owner_epoch": owner["epoch"]}})
        return True

    async def _proxy_chat(self, params, sid):
        # 新建旁聊先在云端建档；用现有 claim/release 保证不会覆盖正在云端执行的会话。
        if sid not in self.owned:
            try:
                await self.claim(sid)
            except RemoteError as e:
                if e.code != "busy":
                    raise
        if sid in self.owned:
            await self.release(sid)
        self.proxy_sessions.add(sid)
        response = await self.link.request("chat.stream", {**params, "session_id": sid, "side": False})
        await self.refresh(sid)
        return response

    async def cancel_chat(self, sid, conn=None, how="user"):
        if not self.enabled:
            return False
        if self.local and sid in self.proxy_sessions:
            await self.link.request("chat.cancel", {"session_id": sid})
            return True
        if not self.local:
            owner = self.db.one("SELECT * FROM session_owner WHERE session_id=?", (sid,))
            if owner and owner["owner"] != "cloud" and owner["lease_until"] > now():
                if conn is not None and trust.allows(conn.who, "core_peer") and conn.who["node_id"] != owner["owner"]:
                    raise RemoteError("owner_changed", "只有会话持有 Familiar 可以停止该会话")
                target = next((c for c in self.gateway.conns if trust.allows(c.who, "core_peer") and c.who["node_id"] == owner["owner"]), None)
                if not target:
                    raise RemoteError("busy", "会话仍由 Mac 持有，等待其在线")
                await target.send({"type": "session.cancel", "params": {"session_id": sid, "owner_epoch": owner["epoch"], "how": how}})
                return True
        return False

    def resume_turn(self, sid, incomplete=False):
        if sid in self.resuming or self.app.agent.busy(sid):
            return
        if self.owners.get(sid)["owner"] != "cloud":
            return
        claimed = self.app.agent.turns.claim(sid, new_id("run"))  # 等待云端原工具期间也保留会话，不能并行抢写。
        if isinstance(claimed, Busy):
            return
        self.resuming.add(sid)
        task = bg.spawn(self._resume_cloud(sid, incomplete, claimed), name="hybrid.resume_cloud")
        self.app.agent.turns.bind(claimed, task, None, None, visible=None, run=None)

    async def _resume_cloud(self, sid, incomplete, handle: TurnHandle):
        try:
            await self.tools.adopt(sid)
            shape = tailshape.classify(self.app.session_store.history(sid, limit=50))
            self.close_pending_tools(sid)
            text = tailshape.resume_text(shape, "从 Mac 转到云端，请根据已有消息继续完成任务，不要重复已完成的动作。")
            if incomplete:
                text += "Mac 侧可能有尚未更新的步骤；无法确认结果的外部动作先确认状态。"
            await self.app.agent.run_turn(text, session_id=sid, hidden_input=True, input_meta={"desktop_handoff": True, "incomplete": incomplete},
                                          tier=self.app.agent.recovery.resume_tier(sid), llm_kind="hybrid.turn", handle=handle)  # 档位照 Mac 上那一轮（同 _recover_interrupted）
        finally:
            self.resuming.discard(sid)
            self.app.agent.turns.finish(handle, "aborted")  # 没走到 run_turn（接管工具出错 / 被取消）时由这里交还；走到了的早由 run_turn 交还，这里是空操作

    async def sleep(self):
        self.sleeping = True
        budget = self.sleep_budget_s
        deadline = time.monotonic() + budget if budget is not None else None

        def left(cap: float | None = None) -> float | None:
            if deadline is None:  # 不限时：等到真的结束
                return None
            rest = max(0.05, deadline - time.monotonic())
            return min(cap, rest) if cap is not None else rest
        report = []
        for sid in list(self.owned):
            active = self.app.agent.turns.task(sid)
            running = bool(active and not active.done())
            if running:
                active.cancel()
                try:
                    await asyncio.wait_for(asyncio.shield(active), left(0.4))
                except (asyncio.CancelledError, asyncio.TimeoutError):
                    pass
            for parked in self.db.all("SELECT * FROM pending_remote_calls WHERE session_id=? AND state IN ('parked','parked_done')", (sid,)):
                await self._abandon_parked(parked)  # 没人认领的留存：交给云端接管会写出重复的结果消息，睡前直接放弃
            self._detach_pending_tools(sid)
            self.close_pending_tools(sid)
            epoch = (self.owned.get(sid) or {}).get("epoch")  # release 中途可能已经把这个会话从 owned 里摘了（flush 之后才失败），出错时再取就是 KeyError，后面的会话全没处理
            try:
                await asyncio.wait_for(self.release(sid, resume=running), left())
                report.append({"session_id": sid, "released": True})
            except (RemoteError, asyncio.TimeoutError):
                # 不清日志/租约。云端到期收回，旧epoch记录将进入隔离区。
                if epoch is not None:
                    self.sessions.end(sid, epoch)
                report.append({"session_id": sid, "released": False, "state": "handoff_incomplete"})
        return {"sessions": report, "sleeping": True}

    def _detach_pending_tools(self, sid):
        # 原云端任务继续跑；取得所有权的云端等待并接收其结果，本机不再落库。
        with self.db.write() as c:
            c.execute("UPDATE pending_remote_calls SET state='detached' WHERE session_id=? AND state NOT IN ('done','parked','parked_done')", (sid,))

    def close_pending_tools(self, sid):
        rows = self.app.session_store.history(sid, limit=400, include_compacted=True)
        complete = {r["tool_call_id"] for r in rows if r["role"] == "tool"}
        remote = {r["tool_call_id"] for r in self.db.all("SELECT tool_call_id FROM pending_remote_calls WHERE session_id=? AND state='detached'", (sid,))} if self.local else set()
        for row in rows:
            for call in json.loads(row.get("tool_calls") or "[]"):
                if call["id"] not in complete and call["id"] not in remote:
                    self.app.session_store.add_message(sid, "tool", "Mac 已休眠，本机调用中断；外部动作结果不确定，不能自动重复执行。", tool_call_id=call["id"], name=call.get("function", {}).get("name", ""), meta={"interrupted": True})
                    complete.add(call["id"])

    async def rpc(self, method, p, conn):
        if method.startswith("desktop."):
            if conn is not None and not trust.allows(trust.who_of(conn), "mac_device", origin=conn.origin):
                raise RemoteError("denied", "桌面运行设置只允许本机 Mac 访问")
            if method == "desktop.status":
                return self.status()
            if method == "desktop.configure":
                if p.get("mode") not in ("auto", "cloud"):
                    raise RemoteError("bad_request", "mode 取 auto/cloud")
                self.db.kv_set("desktop.mode", p["mode"])
                return self.status()
            if method == "desktop.sleep":
                return await self.sleep() if self.enabled and self.local else {"sessions": []}
            if method == "desktop.wake":
                self.sleeping = False
                if self.local:
                    for sid in list(self.owned):
                        self.app.agent.queue.open(sid)
                return self.status()
        if not self.enabled or conn is None or not trust.allows(conn.who, "core_peer"):
            raise RemoteError("denied", "此接口只允许已配对的 Familiar 使用")
        origin = conn.who["node_id"]
        if method.startswith("sessions."):
            sid = str(p.get("session_id") or "")
            if method == "sessions.claim":
                title = str(p.get("title") or "")[:120]
                return self._check(await resolved(self.owners.claim(origin, sid, p.get("create", False), p.get("from_epoch"), title or None,
                                 kind=p.get("kind", "side"), parent_id=p.get("parent_id"), depth=p.get("depth", 0))))
            if method == "sessions.renew":
                return self._check(await resolved(self.owners.renew(origin, sid, p.get("epoch"))))
            if method == "sessions.release":
                result = self._check(await resolved(self.owners.release(origin, sid, p.get("epoch"), p.get("uploaded_upto", 0), p.get("resume", False))))
                if p.get("resume"):
                    self.watchers.setdefault(sid, set()).add(conn)
                    self.resume_turn(sid)
                return result
            if method == "sessions.push":
                return self._check(await resolved(self.owners.push(origin, sid, p.get("epoch"), p.get("rows", []))))
            if method == "sessions.snapshot":
                return await resolved(self.owners.snapshot(sid, origin))
        if method == "memory.flush":
            from ..base.turn_context import CURRENT_SESSION
            session_id = str(p.get("session_id") or "")
            if is_tagged_session(self.db, session_id):
                return {"flushed": 0}
            token = CURRENT_SESSION.set(session_id)
            try:
                return {"flushed": await self.app.memory.flush(str(p.get("transcript", ""))[:120000])}
            finally:
                CURRENT_SESSION.reset(token)
        if method == "tools.list":
            return self.tools.listing(p.get("audience", "chat"), int(p.get("depth", 0)))
        if method == "tools.call":
            return await self.tools.call(origin, p)
        if method == "tools.resume":
            return self.tools.resume(origin, p.get("calls", [])[:100])
        if method == "tools.ack":
            return self.tools.ack(origin, p.get("rc_id"), p.get("seq"))
        if method == "tools.cancel":
            return await self.tools.cancel(origin, p.get("rc_id"))
        if method == "tools.approve":
            return self.tools.approve(origin, p)
        raise RemoteError("unknown_method", "无此混合执行方法")


def routes(app) -> list:
    """Core 间专用方法（hybrid.identity.CORE_METHODS，chat.stream / chat.cancel 除外）与 desktop.*：一律转给 hybrid 的 rpc（核对身份后再处理）。"""
    from functools import partial

    from ..base.rpc_base import Route

    h = app.hybrid
    return [
        Route("desktop.configure", partial(h.rpc, "desktop.configure"), owner="U07-transport-mesh", kind="write"),
        Route("desktop.sleep", partial(h.rpc, "desktop.sleep"), owner="U07-transport-mesh", kind="write"),
        Route("desktop.status", partial(h.rpc, "desktop.status"), owner="U07-transport-mesh", kind="read"),
        Route("desktop.wake", partial(h.rpc, "desktop.wake"), owner="U07-transport-mesh", kind="write"),
        Route("forget.pull", h.forget_pull, owner="U07-transport-mesh", kind="read", audience="core"),
        Route("memory.flush", partial(h.rpc, "memory.flush"), owner="U07-transport-mesh", kind="write", audience="core"),
        Route("sessions.claim", partial(h.rpc, "sessions.claim"), owner="U07-transport-mesh", kind="write", audience="core"),
        Route("sessions.push", partial(h.rpc, "sessions.push"), owner="U07-transport-mesh", kind="write", audience="core"),
        Route("sessions.release", partial(h.rpc, "sessions.release"), owner="U07-transport-mesh", kind="write", audience="core"),
        Route("sessions.renew", partial(h.rpc, "sessions.renew"), owner="U07-transport-mesh", kind="write", audience="core"),
        Route("sessions.snapshot", partial(h.rpc, "sessions.snapshot"), owner="U07-transport-mesh", kind="write", audience="core"),
        Route("tools.ack", partial(h.rpc, "tools.ack"), owner="U07-transport-mesh", kind="write", audience="core"),
        Route("tools.approve", partial(h.rpc, "tools.approve"), owner="U07-transport-mesh", kind="write", audience="core"),
        Route("tools.call", partial(h.rpc, "tools.call"), owner="U07-transport-mesh", kind="write", audience="core"),
        Route("tools.cancel", partial(h.rpc, "tools.cancel"), owner="U07-transport-mesh", kind="write", audience="core"),
        Route("tools.list", partial(h.rpc, "tools.list"), owner="U07-transport-mesh", kind="read", audience="core"),
        Route("tools.resume", partial(h.rpc, "tools.resume"), owner="U07-transport-mesh", kind="write", audience="core"),
    ]


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("hybrid.release_leases", "U07-transport-mesh", "recover", "hybrid.sessions.release_all"),
            Service("hybrid.start", "U07-transport-mesh", "listen", "hybrid.start", after=("gateway.runner",), stop="hybrid.stop", stop_timeout_s=10.0, needs_gateway=True)]
