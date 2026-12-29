# 统一事件总线：每个事件先写 events 表（seq 自增），再通知进程内订阅者。
# 跨进程（CLI `pam events --follow`、将来 UI 网关）按 seq 轮询 events 表续推。
# 用法：bus.emit("feed.updated", {...})；q = bus.subscribe(); async for ev in bus.follow(after_seq)
from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections import deque
from weakref import WeakValueDictionary
from typing import TYPE_CHECKING, AsyncIterator, Callable

from ..base import jsonx
from .db import DB, dumps, now, storage_failure, write_off_loop
from .session_tags import is_tagged_session

if TYPE_CHECKING:
    from ..app import App
    from .stream_v2 import MessageStream

log = logging.getLogger("pam.events")

# 事件名照搬 Muse
DELTA_MESSAGE_START = "delta.message_start"
# 正文增量 / 思考流：只经 StreamRegistry 进内存消息流（stream.frame / stream.snapshot），从不写 events 表
DELTA_TEXT_APPEND = "delta.text_append"
DELTA_TOOL_STARTED = "delta.tool_started"
DELTA_TOOL_COMPLETED = "delta.tool_completed"
# 长工具跑的过程中工具卡活动行换一句（phone.use 每走一步）：{session_id, message_id, tool_call_id, name, doing, step?}；只发在线的端，不入库
DELTA_TOOL_PROGRESS = "delta.tool_progress"
# 模型思考流（trace，docs/design/trace.md）：{session_id, message_id, reasoning_id, step, started_at, text}，按时间窗合帧，进 stream v2 的 reasoning:<id> 通道
DELTA_REASONING = "delta.reasoning"
# 一轮上下文装配完成（W3-T5 上下文可观测）：{session_id, turn_id, message_id, step, layout, origin, lang, manifest, manifest_sha256}；
# 只带脱敏后的结构化 manifest（块名 / 大小 / token / 哈希 / 跳过原因），不带提示词原文；只在本进程内传（INTERNAL）
CONTEXT_ASSEMBLED = "context.assembled"
# 一段思考结束：{session_id, message_id, reasoning_id, step, started_at, ended_at, duration_ms, chars}
DELTA_REASONING_DONE = "delta.reasoning_done"
DELTA_MESSAGE_DONE = "delta.message_done"
# stream v2 会话里消息终态已提交后的元数据补丁（核对改写正文、引用、工具步状态）：{session_id, message_id, generation, status?, summary?, notify_body?, model?, model_source?, reply_to?, text?}；不是终态
DELTA_MESSAGE_PATCH = "delta.message_patch"
# stream v2 临时帧（不入 events 表、无 seq，只推给用 chat.stream.snapshot 订阅过的连接；字段见 proto/CONTRACT.md「临时消息流 v2」）
STREAM_FRAME = "stream.frame"
STREAM_SNAPSHOT = "stream.snapshot"
TERMINAL_STATUSES = ("complete", "cancelled", "error", "interrupted", "tool_calls")
DELTA_TURN_DONE = "delta.turn_done"
DELTA_COMPACTION_STARTED = "delta.compaction_started"
DELTA_COMPACTION_DONE = "delta.compaction_done"
FEED_UPDATED = "feed.updated"
GOAL_UPDATED = "goal.updated"
TASKS_UPDATED = "tasks.updated"
IDEAS_UPDATED = "ideas.updated"
APPROVAL_REQUESTED = "approval.requested"
APPROVAL_DECIDED = "approval.decided"
# 定时任务的审批等满没人批、留成「待你批准」：payload 同 approval.requested（status 仍是 pending，多 later:true）；不弹通知，只让开着的端换样子
APPROVAL_LATER = "approval.later"
# 用户把一张已结束（已批准 / 已拒绝 / 已作废 / 已过期）的审批卡从聊天里删了（approvals.delete，sentinel.delete_card）：{approval_id, session_id}；端上整张拿掉。待批的卡不能删
APPROVAL_DELETED = "approval.deleted"
SESSIONS_UPDATED = "sessions.updated"
# 恢复 / 重置换完库（data_controls.py）：{op: import|restore|reset, epoch}；发起的那一端自己会重新载入（端上记着自己在做），其余在线的端收到就整页重拉
DATA_REPLACED = "data.replaced"
ARTIFACTS_UPDATED = "artifacts.updated"
# 逆向 F1：富卡片随聊天事件流下发，挂到宿主消息
DELTA_PRESENTATION = "delta.presentation"
SUBAGENTS_UPDATED = "subagents.updated"
BROWSER_FILE_CHOOSER = "browser.file_chooser"  # agent 控制时网页弹出文件选择框：通知发起会话等用户选文件
# 主动产出完成（C1'-2，proto/CONTRACT.md「主动产出工作单」）：{work_id, artifact_id, goal_id, title, format, summary, reason, trigger_kind, discovery}
PROACTIVE_WORK_DONE = "proactive.work.done"
# 别的 agent 的会话结束（agent_ingest 的 hook 读到最新、收尾之后发）：{agent, session_id, event, observations}。
# 只在进程内传（INTERNAL）：主动产出把它当「新材料到了」的提前信号（proactive_triggers._on_event 排一次判断），端上不处理。
AGENTS_SESSION_ENDED = "agents.session_ended"
PROACTIVE_OFFER_READY = "proactive.offer.ready"  # 差一步的写好了（proactive_work → proactive_exits 出卡）
PROACTIVE_OFFER_ACTED = "proactive.offer.acted"  # 他对提议的回应：{offer_id, work_id, action: accepted/declined, topic, do, conversation, actor}；后台自建跟单等订阅它
MEMORY_UPDATED = "memory.updated"
WORKFLOW_UPDATED = "workflow.updated"
BRIEF_UPDATED = "brief.updated"  # 任务理解变了：{session_id, brief|null}（docs/design/intent.md）
# 主动推送 / 定时任务结果进主聊天时发（Android 用它弹通知）：{session_id, message_id, title, preview}
BOT_MESSAGE = "bot_message"
# 长任务分阶段进度（pam.jobs）：{job_id, workflow, stage, label, done, total, eta_ms, elapsed_ms, status: running/done/failed}
JOB_PROGRESS = "job.progress"
# IDENTITY.md 被任何一方改过后发（B:persona）：{name, creature, description, vibe, emoji, tagline, avatar}，未设为 null
IDENTITY_UPDATED = "identity.updated"
# soul 状态（pam.soul，契约 proto/CONTRACT.md「soul.state」）：{session_id, mood, action?, emoji?, intensity, ttl_ms, next?, source, reason?}
SOUL_STATE = "soul.state"
# 会话工作状态（A:chat-status S02）：{session_id, activity: idle|working|needs_approval, background}
AGENT_STATUS = "agent.status"
# 回合正在做什么（trace）：{session_id, phase: thinking|writing|tool|approval|idle, text, since, tool_call_id?}；只在变化时发，回合结束发 idle
TURN_STATUS = "turn.status"
# 表情回应（B:react-core 发，reactions.py）：{session_id, message_id, message_role, by: user/assistant, emoji|null, reactions:[{by, emoji}]}；soul、proactive 只观察
MESSAGE_REACTION = "message.reaction"
# 单条消息删除（messages.delete 发，sessions.delete_message）：{session_id, message_id}；端收到后移除那条，引用它的块显示「消息已删除」
MESSAGE_DELETED = "message.deleted"
# 排队列表变了（T-019，agent.queue.emit_queue）：{session_id, items:[{message_id, text, attachments?, editing?}]}，按要发的先后；端上整份覆盖
CHAT_QUEUE_UPDATED = "chat.queue.updated"
CHAT_STEER_UPDATED = "chat.steer.updated"  # 排着的话要不要并进正在跑的这一轮：{session_id, message_id, steer:{target:{kind,id}, state}}（M39）
# 清空对话 / 撤销（chat.clear / chat.clear.undo，chat_clear.py）：{session_id, clear_id|null, cleared_at(毫秒)|null, kept:[message_id], undone?}；
# 端上按 cleared_at 收起更早的消息（kept 里的留着），undone 时整段重拉
CHAT_CLEARED = "chat.cleared"
# 删一张卡（messages.delete 带 presentation_id，sessions.delete_card）：{session_id, message_id, presentation_id}；端收到后只移除这张卡，消息其余部分不动
PRESENTATION_DELETED = "presentation.deleted"
# 附件跟着删掉了（cascade.drop_files：删消息 / 会话后没被别处用到的）：{file_ids:[…]}；端上删掉这些文件的本地缓存
FILES_DELETED = "files.deleted"
# 手机任务的过程文件删掉了（cascade.drop_phone_runs：删会话 / 遗忘）：{run_ids:[…]}；手机删掉自己存的那份轨迹和截图
PHONE_RUNS_DELETED = "phone.runs.deleted"
# 人物关系页写入、排序或遗忘后发（B:relationships-skills）：{pages?: ["person:<slug>"], forgotten?: n}
PEOPLE_UPDATED = "people.updated"
# 对客户端开放的设计参数（policies/avatar.toml 等）覆盖文件变了（B:soul-avatar）：{domain, rev}；客户端重拉 design.policy.get
DESIGN_UPDATED = "design.updated"
# mili 首次选好当天的衣服或用户手动换装。与 wardrobe.get 同结构，只应用同一天的新版本。
WARDROBE_UPDATED = "wardrobe.updated"
# 客户端下发配置（policies/client.toml，docs/design/hotcfg.md §2）覆盖文件变了：{values, rev}，端上整份替换（同 hello_ok.client_config）
CONFIG_UPDATED = "config.updated"
# 设备页（A4:settings-devices §8.7）：{change: connected|disconnected|renamed|removed, node_id}
DEVICES_UPDATED = "devices.updated"
# 设备被移除（进程内，见 INTERNAL）：{node_id}；auth 发、history_loop 观察（收起它拉来的候选和目标）。不用 devices.removed——那是接口方法名
DEVICE_REMOVED = "device.removed"
# 计划内重启（pam.drain、gateway 关停）：{phase: draining|ready|cancelled|stopping, drained?, reason?, deadline_ms?}；只发在线的端，不入库。
# draining / ready：顶部提示「服务即将重启，正在做的事会在重启后接着做」；stopping：马上断开，断开期间显示「Familiar 正在升级，马上回来」；cancelled：收起提示
CORE_RESTARTING = "core.restarting"
# Core 自己那份识别模型的下载状态（voice/asr_dist.Stager）：{state: missing|downloading|ready, have, size, error?}；只发在线的端，不入库。
# 开始下、按 policies/voice.toml model_event_interval_s 的进度、下好（ready）、失败（missing + error）
VOICE_MODEL = "voice.model"


# 只在 Core 进程内传的事件（原则 28：原文少留一处）：带短信 / 通知正文、增量上报原文、工作单结果，端上都不处理。
# 不写 events 表（不进断线补推、不占补推窗口、遗忘时不用再清这里），不推给端；进程内观察者照收，hook 和 loop 的「等事件」照样触发。
# data.freeze（freeze.py）：五个端都没有处理分支，只在 Core 内传，冻结结果本来就落在库里。
# （hooks.fired 已在 0.6.1 契约清扫里删掉：hook 跑完的结果只落 hook_runs 表，没人收那条 emit。）
INTERNAL = frozenset({"event.in", "device.data", PROACTIVE_WORK_DONE, PROACTIVE_OFFER_READY, PROACTIVE_OFFER_ACTED, AGENTS_SESSION_ENDED, DEVICE_REMOVED, "data.freeze", CONTEXT_ASSEMBLED})


def is_real(ev: dict) -> bool:
    """真发生的事件：写进了 events 表的，或只在进程内传的内部事件。回填批、只给在线端的流式片段（emit_ephemeral）不算。"""
    return ev.get("seq") is not None or bool(ev.get("internal"))


class _StreamStart(dict):
    """仅返回给本进程发布者的一次性开始回执。重放和网络帧只有普通事件值。"""


class EventBus:
    def __init__(self, db: DB, origin_core: str = "local"):
        self.db = db
        self.origin_core = origin_core
        self._pending_starts: WeakValueDictionary[int, _StreamStart] = WeakValueDictionary()
        self._streams: WeakValueDictionary[str, MessageStream] = WeakValueDictionary()
        self._subs: list[tuple[asyncio.Queue, Callable[[dict], bool] | None]] = []
        self._observers: list[Callable[[dict], None]] = []
        self._muted: set[str] = set()  # 主动投递回合期间不外发的会话（只挡 delta.*，见 mute）
        self.gate: Callable[[str], bool] | None = None  # 功能模块开关（App 设成 app.modules.event_ok）
        self.enrich: Callable[[str, dict], dict] | None = None  # 发出前给卡的事件补最新 menu（App 设成 chat.card_menu.enricher：推来的卡和直接拉的一样带「⋯」菜单）
        self.stamp: Callable[[str, dict], dict] | None = None  # 发出前给 payload 补字段（App 设成 push.stamp：站外通知推不推）
        self._loop: asyncio.AbstractEventLoop | None = None  # 订阅队列和观察者所在的事件循环：第一次在循环里 subscribe / 发事件时记下
        self._deferred_queue: deque = deque()  # 事件循环线程里写锁被占时，同步 emit 的持久化排队交给写线程，避免堵循环
        self._deferred_task: asyncio.Task | None = None

    def register_stream(self, start: dict, stream: MessageStream) -> None:
        """单 owner 传输在消费到自己的提交结果后调用。获授权读者由传输层给定。"""
        marker = start["payload"]
        if self._pending_starts.get(start["seq"]) is not start or marker.get("turn_id") != stream.identity["turn_id"]:
            raise ValueError("cannot upgrade an existing stream")
        del self._pending_starts[start["seq"]]
        mid = stream.identity["message_id"]
        if mid in self._streams:
            raise ValueError("message already has a stream owner")
        self._streams[mid] = stream
        saved = self.db.one("SELECT payload FROM events WHERE seq=? AND session_id=? AND type=?",
                            (start["seq"], stream.identity["session_id"], DELTA_MESSAGE_START))
        if not saved or jsonx.loads_obj(saved["payload"], {}) != start["payload"]:
            stream.close("deleted")
            raise ValueError("message_start is no longer available")
        if self.db.one("SELECT 1 FROM events WHERE session_id=? AND type=? AND seq>? "
                       f"AND {jsonx.sql_meta('payload', '$.message_id')}=? LIMIT 1",
                       (stream.identity["session_id"], DELTA_MESSAGE_DONE, start["seq"], mid)):
            stream.close("interrupted")
            raise ValueError("message has already ended")

    def mute(self, session_id: str) -> None:
        """这个会话的 delta.* 事件先不发也不入库（主动投递回合输出缓冲，B:proactive-design R-D9）；unmute 后照常。"""
        self._muted.add(session_id)

    def is_muted(self, session_id: str) -> bool:
        return session_id in self._muted

    def unmute(self, session_id: str) -> None:
        self._muted.discard(session_id)

    def bind_loop(self) -> None:
        """把活交给线程之前在循环里调：线程里发的事件交回这个循环通知。"""
        self._loop = asyncio.get_running_loop()

    def _dispatch(self, ev: dict) -> None:
        try:
            running: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is None and self._loop is not None and self._loop.is_running():
            # 在线程里发的（记忆写线程、to_thread 的后台活）：行已经在本线程写进库，通知交回事件循环线程做——asyncio.Queue 和观察者都只能在循环线程里碰
            self._loop.call_soon_threadsafe(self._dispatch_now, ev)
            return
        if running is not None:
            self._loop = running
        self._dispatch_now(ev)

    def _dispatch_now(self, ev: dict) -> None:
        if self._streams and ev.get("event") == DEVICE_REMOVED and ev.get("internal"):
            for owner in list(self._streams.values()):
                owner.revoke(ev["payload"]["node_id"])
        if self._streams and ev.get("seq"):
            p = ev["payload"]
            stream = self._streams.get(p.get("message_id"))
            if stream and stream.identity["session_id"] == p.get("session_id") and ev["seq"] > stream.start_seq:
                if ev["event"] == MESSAGE_DELETED:
                    stream.close("deleted")
                elif ev["event"] == DELTA_MESSAGE_DONE and p.get("generation") == stream.identity["generation"]:
                    stream.close(p["status"])
            if ev["event"] in (DATA_REPLACED, CHAT_CLEARED, DELTA_TURN_DONE, SESSIONS_UPDATED):
                for owner in list(self._streams.values()):
                    if ev["event"] == DATA_REPLACED:
                        owner.close("deleted")
                    elif p.get("session_id") == owner.identity["session_id"] and ev["seq"] > owner.start_seq:
                        if (ev["event"] == CHAT_CLEARED and not p.get("undone")) or (ev["event"] == SESSIONS_UPDATED and p.get("change") == "deleted"):
                            owner.close("deleted")
                        elif ev["event"] == DELTA_TURN_DONE and p.get("status") == "interrupted":
                            owner.close("interrupted")
        for q, flt in list(self._subs):
            if flt is None or flt(ev):
                try:
                    q.put_nowait(ev)
                except asyncio.QueueFull:  # 只当唤醒用的队列（subscribe(wake=True)）：已有一个待处理的唤醒就够了
                    pass
        from ..conf.switches import CURRENT

        sw = CURRENT.set(None)  # 观察者起的活归它自己的功能，不继承发事件的那个后台作业的总开关
        try:
            for fn in list(self._observers):  # 进程内同步观察者（soul 引擎）
                try:
                    fn(ev)
                except Exception:
                    log.exception("event observer on %s", ev.get("event"))
        finally:
            CURRENT.reset(sw)

    def emit_ephemeral(self, type_: str, payload: dict) -> dict:
        """发给本 Core 的实时客户端与观察者，但不分配 seq、不写入会复制的 events 表。"""
        if self.gate is not None and not self.gate(type_):
            return {"type": "event", "event": type_, "payload": payload, "seq": None, "ts_ms": int(now() * 1000), "muted": True}
        if self._muted and type_.startswith("delta.") and payload.get("session_id") in self._muted:
            return {"type": "event", "event": type_, "payload": payload, "seq": None, "ts_ms": int(now() * 1000), "muted": True}
        if self.enrich is not None and type_ not in INTERNAL:
            payload = self.enrich(type_, payload)
        ev = {"type": "event", "event": type_, "payload": payload, "seq": None, "ts_ms": int(now() * 1000), **({} if type_ in INTERNAL else {"ephemeral": True})}
        self._dispatch(ev)  # INTERNAL 的回填批：不带 ephemeral（网关不转给端），也不算 is_real（不触发 hook）
        return ev

    def _prepare(self, type_: str, payload: dict, *, isolated: bool = False) -> tuple[dict | None, dict]:
        from ..base.turn_context import REMOTE
        if type_ in (DELTA_TEXT_APPEND, DELTA_REASONING) and not isolated:
            raise ValueError(f"{type_} 只经消息流推送（StreamRegistry.emit），不写 events 表")
        remote = REMOTE.get()
        if isolated and remote is not None:
            raise ValueError("remote frames cannot use an isolated stream")
        if remote is not None and remote.intercept(type_, payload):
            return {"type": "event", "event": type_, "payload": payload, "seq": None, "ts_ms": int(now() * 1000), "muted": True}, payload
        if self.gate is not None and not self.gate(type_):  # 关着的功能模块的事件不发（pam.modules owns.events）
            return {"type": "event", "event": type_, "payload": payload, "seq": None, "ts_ms": int(now() * 1000), "muted": True}, payload
        if self._muted and type_.startswith("delta.") and payload.get("session_id") in self._muted:
            return {"type": "event", "event": type_, "payload": payload, "seq": None, "ts_ms": int(now() * 1000), "muted": True}, payload
        if type_ == SESSIONS_UPDATED and is_tagged_session(self.db, payload.get("session_id")):
            # 测试 / 探针 / 调试会话（origin_kind）不进任何端的列表，它的列表变更也不广播：27 处发事件的地方都经这里，判断只留这一处。
            # 删除时会话行已经没了、判断不出来，删除入口自己先查（sessions.delete、sidechat.purge_tagged）
            return {"type": "event", "event": type_, "payload": payload, "seq": None, "ts_ms": int(now() * 1000), "muted": True}, payload
        if type_ in INTERNAL:
            ev = {"type": "event", "event": type_, "payload": payload, "seq": None, "ts_ms": int(now() * 1000), "internal": True}
            self._dispatch(ev)
            return ev, payload
        if self.enrich is not None:
            payload = self.enrich(type_, payload)
        if self.stamp is not None:
            payload = self.stamp(type_, payload)
        return None, payload

    def _insert(self, type_: str, payload: dict, stream: MessageStream | None = None, save_message=None,
                stored_payload: dict | None = None) -> dict | None:
        ts = now()
        sid = payload.get("session_id")
        try:
            with self.db.write() as c:
                if stream is not None and (stream.state != "finishing" or not c.execute(
                        "SELECT 1 FROM events WHERE seq=? AND type=? AND session_id=?",
                        (stream.start_seq, DELTA_MESSAGE_START, sid)).fetchone()):
                    return {"type": "event", "event": type_, "seq": None, "muted": True}
                if save_message is not None:
                    save_message(c)
                return self._insert_row(c, type_, payload, ts, stored_payload)
        except sqlite3.Error as e:
            # 连着消息一起提交的终态是「必须成功」档（docs/design/errors.md）：吞掉会让上层当成已存好，接着执行工具（STR-01）
            if save_message is not None or storage_failure(e) is None:
                raise
            # 磁盘满 / 库只读：入不了表也照推给在线的端（回合结束推不出去端上会一直挂着「回复中」，G-C7-08），重连补不回来
            log.error("事件没写进库，只推给在线的端：%s %r", type_, e)
            return None

    def _insert_row(self, c: sqlite3.Connection, type_: str, payload: dict, ts: float,
                    stored_payload: dict | None = None) -> dict:
        sid = payload.get("session_id")
        row_payload = payload if stored_payload is None else stored_payload
        cur = c.execute(
            "INSERT INTO events(origin_core,type,payload,ts,session_id) VALUES(?,?,?,?,?)",
            (self.origin_core, type_, dumps(row_payload), ts, sid if isinstance(sid, str) else None),
        )
        return {"type": "event", "event": type_, "payload": payload, "seq": cur.lastrowid, "ts_ms": int(ts * 1000)}

    def append_persistent_tx(self, c: sqlite3.Connection, type_: str, payload: dict,
                             stored_payload: dict | None = None) -> dict:
        """表属主入口：在调用方的写事务连接 c 上写一条持久事件，返回带 seq 的事件值，不派发。
        提交者在最外层 db.write() 成功退出后把返回值交给 dispatch_committed；回滚就丢掉返回值。
        被功能开关 / mute / 远端拦下、INTERNAL、hybrid 本机事件走 _prepare 原来的临时路径（seq=None），不写行。"""
        ev, payload = self._prepare(type_, payload)
        if ev is not None:
            return ev
        return self._insert_row(c, type_, payload, now(), stored_payload)

    def dispatch_committed(self, events: list[dict]) -> None:
        """派发已提交的持久事件（append_persistent_tx 的返回值），按给定顺序（= 插入顺序 = seq 顺序）；seq=None 的已在临时路径上发过。"""
        for ev in events:
            if ev.get("seq") is not None:
                self._publish(ev["event"], ev["payload"], ev)

    def _publish(self, type_: str, payload: dict, ev: dict | None) -> dict:
        if ev is None:
            return self.emit_ephemeral(type_, payload)
        self._dispatch(ev)
        if type_ == DELTA_MESSAGE_START and payload.get("generation"):
            receipt = _StreamStart(ev)
            self._pending_starts[ev["seq"]] = receipt
            return receipt
        return ev

    def _write_lock_busy(self) -> bool:
        """调用方没有写事务时，看库锁是否正被别的线程（写线程）占着：占着就把这次持久化让给写线程，不阻塞事件循环。"""
        lock = getattr(self.db, "_lock", None)
        if lock is None:
            return False
        if not lock.acquire(blocking=False):
            return True
        lock.release()
        return False

    async def _drain_deferred(self) -> None:
        """按顺序把事件循环里同步 emit 排下的持久事件交给写线程落库并派发；占位事件原地补上 seq / ts。"""
        while self._deferred_queue:
            target, type_, payload, stored_payload = self._deferred_queue.popleft()
            try:
                saved = await write_off_loop(self._insert, type_, payload, stored_payload=stored_payload)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # best-effort: 延后事件落库失败只记日志，不影响后面排队的事件（_insert 自己处理可降级库错误）
                log.warning("事件延后落库失败：%s", type_, exc_info=True)
                continue
            if saved is not None:
                target.update(saved)
            self._publish(type_, payload, saved)

    def emit(self, type_: str, payload: dict, *, stored_payload: dict | None = None) -> dict:
        """在本线程打开的写事务里调用：行并进外层事务，最外层提交后按插入顺序派发，回滚则不派发。
        stored_payload：只写进 events 表的持久副本，在线订阅者拿到的仍是 payload（不传时两边相同）。
        事件循环线程里写锁被其它线程占着时不在循环上同步等锁：先排一个占位事件，交给写线程按序落库并补 seq。"""
        if self.db.in_write():
            with self.db.write() as c:
                ev = self.append_persistent_tx(c, type_, payload, stored_payload=stored_payload)
            if ev.get("seq") is not None:
                self.db.after_commit(lambda: self.dispatch_committed([ev]))
            return ev
        ev, payload = self._prepare(type_, payload)
        if ev is not None:
            return ev
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None and self._write_lock_busy():
            self._loop = loop
            target = {"type": "event", "event": type_, "payload": payload, "seq": None, "ts_ms": int(now() * 1000), "pending": True}
            self._deferred_queue.append((target, type_, payload, stored_payload))
            if self._deferred_task is None or self._deferred_task.done():
                self._deferred_task = loop.create_task(self._drain_deferred())
            return target
        return self._publish(type_, payload, self._insert(type_, payload, stored_payload=stored_payload))

    def _isolated_gate(self, type_: str, payload: dict, stream: MessageStream, generation: str, save_message) -> bool:
        """隔离 owner 事件的共同前置校验；False = 不属于当前 owner / 代次，调用方静默丢弃。"""
        if type_ not in (DELTA_TEXT_APPEND, DELTA_REASONING, DELTA_MESSAGE_DONE):
            raise ValueError("unrecognized isolated message event")
        if (self._streams.get(payload.get("message_id")) is not stream or generation != stream.identity["generation"]
                or payload.get("session_id") != stream.identity["session_id"] or stream.state != "streaming"):
            return False
        if type_ == DELTA_MESSAGE_DONE and (save_message is None or payload.get("status") not in TERMINAL_STATUSES):
            raise ValueError("a final message writer and terminal status are required")
        return True

    @staticmethod
    def _claim_final(stream: MessageStream, payload: dict, generation: str) -> dict | None:
        """终态唯一入口的第一步：streaming → finishing 只能成功一次，之后同一消息的任何终态都被静默丢弃。"""
        with stream.lock:
            if stream.state != "streaming":
                return None
            stream.state = "finishing"
            return {**payload, "generation": generation, "channel_ends": dict(stream.ends)}

    def _settle_final(self, stream: MessageStream, payload: dict, saved: dict | None) -> dict:
        if saved is None or saved.get("muted") or stream.state == "deleted":
            stream.close("interrupted")
            return {"type": "event", "event": DELTA_MESSAGE_DONE, "seq": None, "muted": True}
        return self._publish(DELTA_MESSAGE_DONE, payload, saved)

    def emit_final_sync(self, payload: dict, *, stream: MessageStream, generation: str, save_message) -> dict:
        """与 emit_async(DELTA_MESSAGE_DONE, stream=…) 同一套终态语义，供已在写线程 / 同步收尾里的调用方使用。"""
        if not self._isolated_gate(DELTA_MESSAGE_DONE, payload, stream, generation, save_message):
            return {"type": "event", "event": DELTA_MESSAGE_DONE, "seq": None, "muted": True}
        ev, payload = self._prepare(DELTA_MESSAGE_DONE, payload, isolated=True)
        if ev is not None:
            return ev
        final = self._claim_final(stream, payload, generation)
        if final is None:
            return {"type": "event", "event": DELTA_MESSAGE_DONE, "seq": None, "muted": True}
        try:
            saved = self._insert(DELTA_MESSAGE_DONE, final, stream, save_message)
        except Exception:
            stream.close("interrupted")
            raise
        return self._settle_final(stream, final, saved)

    async def emit_async(self, type_: str, payload: dict, *, stream: MessageStream | None = None, generation: str = "", save_message=None) -> dict:
        if stream is not None and not self._isolated_gate(type_, payload, stream, generation, save_message):
            return {"type": "event", "event": type_, "seq": None, "muted": True}
        ev, payload = self._prepare(type_, payload, isolated=stream is not None)
        if ev is not None:
            return ev
        if stream is not None and type_ in (DELTA_TEXT_APPEND, DELTA_REASONING):
            # 只有隔离传输持有这个 owner 对象。普通 Gateway / CLI 继续从持久 seq 读。
            frame = stream.append(payload, generation=generation, reasoning=type_ == DELTA_REASONING)
            return frame or {"type": "event", "event": type_, "seq": None, "muted": True}
        if stream is None:
            return await self._write_event(type_, payload)
        final_payload = self._claim_final(stream, payload, generation)
        if final_payload is None:
            return {"type": "event", "event": type_, "seq": None, "muted": True}
        # 调用方取消仍等已提交给线程的终态结算，让内存状态与实际事务结果一致。
        final = asyncio.create_task(self._write_event(type_, final_payload, stream, save_message))
        try:
            return await asyncio.shield(final)
        except asyncio.CancelledError:
            await asyncio.shield(final)
            raise

    async def _write_event(self, type_: str, payload: dict, stream: MessageStream | None = None, save_message=None) -> dict:
        final_args = (stream, save_message) if stream is not None else ()
        try:
            saved = await write_off_loop(self._insert, type_, payload, *final_args)
        except Exception:
            if stream is not None:
                stream.close("interrupted")
            raise
        if stream is not None:
            return self._settle_final(stream, payload, saved)
        return self._publish(type_, payload, saved)

    def observe(self, fn: Callable[[dict], None]) -> None:
        """注册同步观察者：每条 emit 写库后调用 fn(ev)。观察者自己再 emit 也可以（会递归通知，观察者要自己跳过）。"""
        self._observers.append(fn)

    def subscribe(self, flt: Callable[[dict], bool] | None = None, wake: bool = False) -> asyncio.Queue:
        """wake=True：队列只当「有新事件了」的信号（网关推送按 seq 从表里读），最多攒一条，推送落后时不在内存里攒事件。"""
        q: asyncio.Queue = asyncio.Queue(maxsize=1 if wake else 0)
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        self._subs.append((q, flt))
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs = [(x, f) for x, f in self._subs if x is not q]

    def cursor(self) -> tuple[str, int]:
        row = self.db.one("SELECT (SELECT value FROM kv WHERE key='core.epoch') AS epoch, MAX(seq) AS seq FROM events")
        return row["epoch"] or "", int(row["seq"] or 0)

    def last_seq(self) -> int:
        r = self.db.one("SELECT MAX(seq) AS s FROM events")
        return int(r["s"] or 0)

    def since(self, after_seq: int, limit: int = 500) -> list[dict]:
        rows = self.db.all("SELECT * FROM events WHERE seq>? ORDER BY seq LIMIT ?", (after_seq, limit))
        return [
            {"type": "event", "event": r["type"], "payload": jsonx.loads_obj(r["payload"], {}), "seq": r["seq"], "ts_ms": int(r["ts"] * 1000)}
            for r in rows
        ]

    def drop(self, *, types: tuple[str, ...] | None = None, session_id: str | None = None, json_paths: tuple[str, ...] = (), json_value: str | None = None,
             c: sqlite3.Connection | None = None) -> int:
        """删补推表（events）里的行，条件之间是「且」：type 在 types 里；会话号对得上；
        payload 里 json_paths 任意一处（如 $.message_id）等于 json_value。什么条件都不给就是清空整张表（走 drop_all，这里不许）。c：已经在写事务里的连接。"""
        if not types and not (json_paths and json_value is not None):
            raise ValueError("events.drop 至少要给 types 或 json_paths + json_value；要清空用 drop_all")
        where: list[str] = []
        args: list = []
        if types:
            where.append(f"type IN ({','.join('?' * len(types))})")
            args += list(types)
        if session_id:
            where.append("session_id=?")
            args.append(session_id)
        if json_paths and json_value is not None:
            where.append("(" + " OR ".join("CASE WHEN json_valid(payload) THEN json_extract(payload,?) END=?" for _ in json_paths) + ")")
            for jp in json_paths:
                args += [jp, json_value]
        sql = "DELETE FROM events WHERE " + " AND ".join(where)
        if c is not None:
            return c.execute(sql, args).rowcount
        with self.db.write() as cx:
            return cx.execute(sql, args).rowcount

    def drop_all(self, c: sqlite3.Connection | None = None) -> int:
        """清空补推表（整库重置 / 换数据时用）。"""
        if c is not None:
            return c.execute("DELETE FROM events").rowcount
        with self.db.write() as cx:
            return cx.execute("DELETE FROM events").rowcount

    async def follow(self, after_seq: int | None = None, poll_s: float = 0.3) -> AsyncIterator[dict]:
        """跨进程续推：从 after_seq 之后开始（None=从当前末尾）。"""
        seq = self.last_seq() if after_seq is None else after_seq
        while True:
            batch = self.since(seq)
            for ev in batch:
                seq = ev["seq"]
                yield ev
            if not batch:
                await asyncio.sleep(poll_s)


DELETE_EVENTS = (DELTA_MESSAGE_START, DELTA_TEXT_APPEND, DELTA_REASONING, DELTA_REASONING_DONE, DELTA_MESSAGE_DONE, DELTA_MESSAGE_PATCH, "delta.tool_started", "delta.tool_completed",
                 "delta.presentation", "message.reaction", "bot_message")  # 补推表里带某条正文 / 卡片 / 表情的事件（bot_message 带 preview / notify_text）


def _parts(xs, n: int = 500):
    xs = list(xs)
    return [xs[i:i + n] for i in range(0, len(xs), n)]


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子（forget_run，事件与内存流的属主）。「忘掉 X」按 payload 删行由通用执行器做，STORE_HOOKS 调本钩子结束在途流。
    删会话：补推表里属于这些会话的事件（正文增量、表情、卡片、状态……）删掉，旧 last_seq 重连也补不回正文；sessions.updated 留着（客户端靠它重拉列表，删除这条 deleted 随后才发）。
    删消息：带它正文 / 表情的 delta.* / message.reaction 删掉，别的事件里引用它的 reply_to 改成 missing；scope.request_session 是这些消息所在的会话。"""
    if app is not None and cx is None:
        for stream in list(app.bus._streams.values()):
            if scope.content or stream.identity["session_id"] in scope.sessions or stream.identity["message_id"] in scope.messages:
                stream.close("deleted")
    d = scope.conn(app, cx)
    if not d.has("events"):
        return {}
    by_col = "session_id" in d.cols("events")
    sid_expr = "session_id" if by_col else jsonx.sql_meta("payload", "$.session_id")
    n = 0
    for part in _parts(scope.sessions):
        with d.write() as c:
            n += c.execute(f"DELETE FROM events WHERE type<>? AND {sid_expr} IN ({','.join('?' * len(part))})", (SESSIONS_UPDATED, *part)).rowcount or 0
    if scope.messages:
        in_sid = f" AND {sid_expr}=?" if scope.request_session else ""
        extra = [scope.request_session] if scope.request_session else []
        q = ",".join("?" * len(DELETE_EVENTS))
        for part in _parts(scope.messages, 400):  # 一批一趟（原来每条消息各扫一遍整张补推表：删一个长聊天要扫几百遍几十万行）
            ph = ",".join("?" * len(part))
            with d.write() as c:
                n += c.execute(f"DELETE FROM events WHERE type IN ({q}){in_sid} AND ({jsonx.sql_meta('payload', '$.message_id')} IN ({ph})"
                               f" OR {jsonx.sql_meta('payload', '$.host_message_id')} IN ({ph}))",
                               (*DELETE_EVENTS, *extra, *part, *part)).rowcount or 0
                c.execute(f"UPDATE events SET payload=json_set(payload,'$.reply_to',json_object('message_id',json_extract(payload,'$.reply_to.message_id'),'role',NULL,'excerpt','','missing',json('true'),'deleted',json('true'))) "
                          f"WHERE {jsonx.sql_meta('payload', '$.reply_to.message_id')} IN ({ph}){in_sid}", (*part, *extra))
    return {"events": n} if n else {}
