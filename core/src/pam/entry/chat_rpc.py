# 聊天的接口（chat.* / messages.* / chat.queue.*）：从 rpc.py 搬来（X37 批 ⑥），行为与返回结构不变。
# 覆盖链（bots / groups）仍在 chat.stream / chat.cancel / chat.history 外面按顺序号套（rpc_base 的顺序表）。

from __future__ import annotations

from typing import Any
import asyncio
import json
import logging
import re
import sqlite3
import time

from ..chat import card_menu, chat_clear, msg_label, sidechat, user_input
from ..chat.first_screen import starter_expired_error
from ..chat.presentations import lazy_widget_card, widget_page_start
from ..chat.sessions import meta_of
from ..conf import group_variant
from ..guard import credentials, safety
from ..base import jsonx, locale as i18n, steplabel, tail as tailshape
from ..phone import phone_card
from ..turn import brief, fact_targets, reactions as rx
from ..turn.turn_queue import participant_sender
from ..turn.context_assembler import canonical_manifest_sha256
from ..model import reasoning as thinkflow
from ..identity import trust
from ..identity.principal import principal_of_connection
from ..tools.web import steps as websteps
from .goals_rpc import goal_under
from ..turn.reactions import summary as reaction_summary
from ..base.rpc_base import Field, RpcError, Schema, need, Route
from .tasks_rpc import task_ref
from ..base.timeconv import ms
from ..ingest.uploads import public
from ..store.db import new_id
from ..store.events import DELTA_MESSAGE_DONE, DELTA_MESSAGE_START, DELTA_TOOL_COMPLETED, DELTA_TOOL_STARTED, SESSIONS_UPDATED


log = logging.getLogger("pam.chat_rpc")
CLIENT_MID = re.compile(r"[A-Za-z0-9_.:-]{8,128}")
COMMAND_ID_PARAM = "client_command_id"
BACKGROUND_SLASH = frozenset({"/compact"})
HISTORY_LIMIT_MAX = 500  # chat.history 一页最多多少条
# chat.queue.edit 的参数契约（块2）：底表（proto/methods.json）只列了 items / message_id / text，端上实际还带 session_id
# （同一份队列接口都要它），旧端的 editing 开关也照旧收下、由处理函数回一句「不支持暂停排队消息」——拒在参数层就把这句人话吞掉了。
QUEUE_EDIT = Schema(fields={"session_id": Field("json"), "message_id": Field("json"), "text": Field("json"),
                           "items": Field("json"), "editing": Field("json")})


def _json_obj(raw: object) -> dict:
    try:
        got = json.loads(raw or "{}") if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _strict_bool(raw: object, name: str) -> bool:
    """布尔参数只认 bool 或明确的字符串写法；不把 "false" 这类非空字符串当 True。"""
    if raw is None:
        return False
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        value = raw.strip().lower()
        if value in ("true", "1", "yes", "on"):
            return True
        if value in ("false", "0", "no", "off", ""):
            return False
    raise RpcError("bad_request", f"{name} 要是布尔（true / false）")


def _direct_delivery_meta(raw: object, owner: str) -> bool | None:
    delivery = _json_obj(raw).get("delivery")
    fact = delivery.get(owner) if isinstance(delivery, dict) else None
    if isinstance(fact, dict) and isinstance(fact.get("delivered"), bool):
        return fact["delivered"]
    return None


def _direct_delivery_state(app, mid: str, qrow: dict | None, owner: str) -> bool | None:
    """读原输入消息 / 队列记录里的结构化交付事实；两者都没有时返回 None（由展示卡状态推断）。"""
    states = []
    msg = app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))
    if msg:
        states.append(_direct_delivery_meta(msg["meta"], owner))
    if qrow:
        states.append(_direct_delivery_meta(qrow.get("meta"), owner))
    if True in states:
        return True
    if False in states:
        return False
    return None


def _inferred_direct_card_delivered(app, mid: str, sid: str) -> bool:
    """历史记录没有结构化交付标记时的推断判据：回复上仍挂着文件 / 交互卡。新记录不靠它。"""
    return bool(app.db.one(
        "SELECT 1 AS x FROM messages m JOIN presentations p ON p.message_id=m.message_id "
        "WHERE m.reply_to=? AND m.session_id=? AND m.role='assistant' AND p.kind IN ('file','html_widget') LIMIT 1",
        (mid, sid),
    ))



def _located(app, p: dict, conn) -> None:
    """他在这台设备上发了话：这台算最近在用，它报的时区参与判所在地（R3-29，location.py）。"""
    nid = conn.who.get("node_id") if conn is not None and getattr(conn, "platform", "") != "core" else None
    if nid and app.auth.device(nid):
        from ..base import location

        location.report(app, nid, p.get("client_tz"), used=True)


# ---------- 排队列表（T-019，docs/design/chat-queue.md）：回复进行中发的话排在输入框上方，可拖动、编辑、删除、立即发送、移到新旁聊 ----------
def _queued(app, p: dict) -> tuple[str, str]:
    need(p, "message_id")
    mid = str(p["message_id"])
    try:
        return mid, app.agent.queue.queued_row(mid)["session_id"]
    except KeyError as e:
        raise RpcError("not_found", "排队里没有这条（可能已经发出或删掉了）") from e


def _participant_stored(app, mid: str) -> bool:
    """服务端落库的 participant 消息：两张表的 meta 任一带参与者身份，或队列 run.origin=participant。
    展示身份（messages.meta / hybrid_inputs.meta）与执行通道（hybrid_inputs.run.origin）分开保存，任一处仍标明是参与者都算。"""
    msg = app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))
    qrow = app.db.one("SELECT meta, run FROM hybrid_inputs WHERE message_id=?", (mid,))
    metas = [_json_obj((msg or {}).get("meta")), _json_obj((qrow or {}).get("meta"))]
    if any(participant_sender(meta) or meta.get("origin") == "participant" or meta.get("identity") == "participant"
           for meta in metas):
        return True
    return _json_obj((qrow or {}).get("run")).get("origin") == "participant"


def _forbid_participant_message(app, mid: str, message: str) -> None:
    if _participant_stored(app, mid):
        raise RpcError("forbidden", message)


def _live_card(app, x: dict) -> dict:
    """回放时点子卡按点子当前状态现查（build_status、能不能执行，cards-widgets §2.3）；点子没了就标 expired。"""
    if x["kind"] == "proactive_card":
        return msg_label.card_view(app, x["data"])
    if x["kind"] != "idea" or not x["data"].get("idea_id"):
        return x["data"]
    try:
        return {**x["data"], **app.ideas.card(x["data"]["idea_id"])}
    except KeyError:
        return {**x["data"], "status": "expired", "show_do_it_button": False}


def _turn_error(app: Any, te: dict) -> dict:
    """用户消息 meta.turn_error -> chat.history 的 turn_error：用户已选过「换 / 不换」（付费策略不再是 ask）就不再带按钮。"""
    ms = getattr(app, "model_sources", None)
    if te.get("paid_ask") and ms is not None and ms.paid_policy() != "ask":
        return {k: v for k, v in te.items() if k != "paid_ask"}
    return te


def _slash_reply(session_id: str, text: str | None, command_id: str, status: str | None = None,
                 note_message_id: str | None = None) -> dict:  # default-ok: None = 非持久斜杠回执无关联消息
    """斜杠命令回执：message_id 恒 null（命令不入库），带 command_id / status 供客户端关联完成事件。"""
    reply: dict[str, Any] = {"message_id": None, "session_id": session_id, "command_id": command_id}
    if text is not None:
        reply["text"] = text
    if status is not None:
        reply["status"] = status
    if note_message_id is not None:
        reply["note_message_id"] = note_message_id
    return reply


def _command_id_of(p: dict) -> str | None:
    raw = p.get(COMMAND_ID_PARAM)
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > 128:
        raise RpcError("bad_request", "client_command_id 要写成 1–128 字的非空字符串", param=COMMAND_ID_PARAM)
    return raw.strip()



def _require_session_owner(app, p: dict, conn, sid: str, msg: str) -> None:
    """混合模式对端（core_peer）动别的 Familiar 的会话 = 越权；只挡对端，本机设备 / 本机进程调用（conn 为 None）照旧。
    判据就是 session_owner 里那三样：谁持有、到第几个 epoch、租约还没过期。owner 是 cloud 时不挡（那一轮不归任何 Familiar）。
    chat.stream（发消息）和 chat.cancel（停止）共用这一处：两条都是写路径，漏掉一条就等于换条路能改别人的会话。"""
    if conn is None or not trust.allows(conn.who, "core_peer"):
        return
    owner = app.db.one("SELECT * FROM session_owner WHERE session_id=?", (sid,))
    if owner and owner["owner"] != "cloud":
        if owner["owner"] != conn.who["node_id"] or p.get("owner_epoch") != owner["epoch"] or owner["lease_until"] <= time.time():
            raise RpcError("owner_changed", msg)


def _history_stops(db, sid: str, messages: list[dict]) -> None:
    # 转向也会给输入打 stopped，和实时 turn_done 一样，不为它另起一行停止提示。
    stopped = {m["message_id"]: m for m in messages if m.get("stopped")}
    if stopped:
        rows = db.all(f"SELECT input_message_id, stop_how FROM turns WHERE session_id=? "
                      f"AND input_message_id IN ({','.join('?' * len(stopped))}) ORDER BY created_at, rowid",
                      (sid, *stopped))
        for mid, how in {r["input_message_id"]: r["stop_how"] for r in rows}.items():
            if how in ("follow_up", "interrupt"):
                del stopped[mid]["stopped"]

    # 保存半截回复时可能没有写 messages.reply_to。按这页的消息 ID 一次取回流开始时的输入 ID。
    missing = {m["message_id"]: m for m in messages if m.get("status") == "interrupted" and not m.get("reply_to_message_id")}
    if missing:
        rows = db.all(f"SELECT payload FROM events WHERE session_id=? AND type=? "
                      f"AND {jsonx.sql_meta('payload', '$.message_id')} IN ({','.join('?' * len(missing))}) ORDER BY seq",
                      (sid, DELTA_MESSAGE_START, *missing))
        for row in rows:
            start = _json_obj(row["payload"])
            if uid := start.get("reply_to_message_id") or start.get("turn_id"):
                missing[start["message_id"]]["reply_to_message_id"] = uid


def _tool_stamp(*values: Any) -> int | float | None:
    for value in values:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value
    return None


def _tool_times(app, sid: str, tool_ids: set[str]) -> dict[str, dict[str, int]]:
    """从持久事件表还原历史工具调用的 started_at / ended_at（毫秒）；没有就返回空。"""
    if not sid or not tool_ids:
        return {}
    all_fn = getattr(getattr(app, "db", None), "all", None)
    if not callable(all_fn):
        return {}
    try:
        rows = all_fn(
            "SELECT type, payload, ts FROM events WHERE session_id=? AND type IN (?,?) ORDER BY seq",
            (sid, DELTA_TOOL_STARTED, DELTA_TOOL_COMPLETED))
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        return {}
    out: dict[str, dict[str, int]] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        payload = _json_obj(row.get("payload"))
        tid = str(payload.get("tool_call_id") or "")
        if not tid or tid not in tool_ids:
            continue
        try:
            stamp = int(round(float(row.get("ts")) * 1000))
        except (TypeError, ValueError):
            continue
        slot = out.setdefault(tid, {})
        if row.get("type") == DELTA_TOOL_STARTED:
            slot.setdefault("started_at", stamp)
        else:
            slot["ended_at"] = stamp
    return out


def routes(app, bg, rpc) -> "list[Route]":
    slash_records: dict[str, dict[str, Any]] = {}
    slash_active: dict[str, str] = {}

    def remember_slash(command_id: str, record: dict[str, Any]) -> None:
        slash_records[command_id] = record
        for key in list(slash_records):
            if len(slash_records) <= 256:
                break
            if slash_records[key].get("status") != "running":
                slash_records.pop(key, None)

    def running_slash_text() -> str:
        return "Tidying up earlier messages…" if i18n.effective(app) == "en" else "正在整理较早的对话…"

    def post_slash_note(sid: str, command_id: str, text: str) -> str | None:
        clean = str(text or "").strip()
        if not clean:
            return None
        try:
            app.session_store.session(sid)
        except KeyError:
            return None
        meta = {"slash_note": True, "slash_command_id": command_id}
        mid = new_id("msg")
        publish = app.bus.emit
        publish(DELTA_MESSAGE_START, {"session_id": sid, "message_id": mid, "role": "assistant", "meta": meta,
                                      "slash_note": True, "command_id": command_id})
        app.session_store.add_message(sid, "assistant", clean, meta=meta, message_id=mid)
        publish(DELTA_MESSAGE_DONE, {"session_id": sid, "message_id": mid, "status": "complete", "summary": clean[:120],
                                     "text": clean, "meta": meta, "slash_note": True, "command_id": command_id})
        publish(SESSIONS_UPDATED, {"session_id": sid, "change": "message"})
        return mid

    stream_schema = None
    try:
        from .rpc import SCHEMAS as _rpc_schemas

        base_schema = _rpc_schemas.get("chat.stream")
        if base_schema is not None:
            stream_schema = Schema(fields={**base_schema.fields, COMMAND_ID_PARAM: Field("json")}, strict=base_schema.strict)
    except (ImportError, AttributeError):
        stream_schema = None

    # ---------- chat ----------
    async def chat_stream(p: dict, conn, *, revision: tuple | None = None) -> dict:
        return await take_chat(p, conn, revision=revision)

    async def stream_snapshot(p, conn):
        snap = app.agent.streams.snapshot(conn, {"session_id": p.get("session_id"), "message_id": p.get("message_id"), "request_id": p.get("request_id")})
        if "channel_ends" in snap:
            return {"type": snap["type"], "epoch": snap["epoch"], "session_id": snap["session_id"], "turn_id": snap["turn_id"],
                    "message_id": snap["message_id"], "generation": snap["generation"], "request_id": snap["request_id"],
                    "state": snap["state"], "channels": snap["channels"], "channel_ends": snap["channel_ends"]}
        return {"type": snap["type"], "epoch": snap["epoch"], "session_id": snap["session_id"], "turn_id": snap["turn_id"],
                "message_id": snap["message_id"], "generation": snap["generation"], "request_id": snap["request_id"],
                "state": snap["state"], "channels": snap["channels"]}

    async def take_chat(p: dict, conn, *, revision: tuple | None) -> dict:
        """text 或 items[{type:"text", text} | {type:"file", file_id}]（有 items 以它为准）；文字和附件不能都没有。斜杠命令只看文字。"""
        if app.freeze.on():  # 数据正在恢复 / 重置：先排着，换完照常送进来（freeze.py）
            return app.freeze.queue_chat(p, conn, rpc)
        ag = app.agent
        mode = p.get("mode")  # 回复进行中再发话怎么处理：queue / steer / interrupt（不带取设置 reply.busy_send，M39）
        if mode is not None and mode not in user_input.BUSY_MODES:
            raise RpcError("bad_request", "mode 只能是 queue / steer / interrupt")
        items = p.get("items")
        if items is not None:
            if not isinstance(items, list) or not all(isinstance(x, dict) for x in items):
                raise RpcError("bad_request", "items 必须是对象数组")
            text = "\n".join(str(x.get("text") or "") for x in items if x.get("type") == "text").strip("\n")
            atts = app.uploads.resolve([x.get("file_id") for x in items if x.get("type") == "file"], p.get("session_id") or None,
                                       principal_of_connection(app, conn))  # 附件按**目标会话的归属**判闸（项目旁聊要 write 档）
        else:
            text, atts = str(p.get("text") or ""), []
        user_input.check_chat_text(text)
        text, masked = user_input.scrub(text)  # 密码 / 验证码：旁聊标题、转给云端、排队入库之前就换掉（run_turn 照 meta 补提醒；user_input.prepare 再过一遍是幂等的）
        if masked:
            p = {**p, "text": text, **({"items": [{**x, "text": credentials.redact(str(x.get("text") or ""))[0]} if x.get("type") == "text" else x
                                                   for x in items]} if items is not None else {})}
        if not text.strip() and not atts:
            raise RpcError("bad_request", "缺少参数：text")
        pid = p.get("project_id")
        source = p.get("model_source_id")
        # PAM_GROUP=0 的构建（conf/group_variant.py）里没有项目：老数据目录里带 project_chat 上下文的会话按普通会话处理 ——
        # 不做项目授权判定、不把这一轮绑成项目旁聊、不 import pam.project.chat（三处前置判断共用这一个值）。
        project_on = not group_variant.closed("project")
        if "project_id" in p and (not isinstance(pid, str) or not pid.strip() or p.get("side") is not True or p.get("session_id")):
            raise RpcError("bad_request", "请从项目页新建旁聊，已有聊天不能改绑项目")
        if "model_source_id" in p and (not pid or not isinstance(source, str) or not source.strip()):
            raise RpcError("bad_request", "模型来源只能在新建项目旁聊时指定")
        cmid = p.get("client_message_id")
        if cmid is not None and not (isinstance(cmid, str) and CLIENT_MID.fullmatch(cmid)):
            raise RpcError("bad_request", "client_message_id 只能是 8–128 个字母、数字或 _ - . :")
        if cmid and (seen := ag.queue.has_input(cmid)):  # 重发（回执丢了、断线后点重发）：已收过就回原来的回执，不再建会话、不再开轮
            if seen["role"] != "user" or (p.get("session_id") and seen["session_id"] != p["session_id"]):
                # 这个编号已经用在别的地方了（另一条消息 / 另一个会话）：以前这里会回「旧会话的回执」，端上以为发出去了（C2-02）
                raise RpcError("bad_request", "client_message_id 已被另一条消息占用")
            prev = app.session_store.session(seen["session_id"])["context"]
            if project_on and (pid or prev.get("project_chat")):
                if (pid and pid != prev.get("project_id")) or (not pid and not p.get("session_id")):
                    raise RpcError("bad_request", "client_message_id 已用于其他项目或会话")
                from ..project.chat import authorize_chat
                authorize_chat(app, conn, prev["project_id"])
            return user_input.dup_ack(app, cmid, seen["session_id"])
        inspiration_ids = p.get("inspiration_ids", [])
        if (not isinstance(inspiration_ids, list) or len(inspiration_ids) > 6
                or not all(isinstance(cid, str) and cid for cid in inspiration_ids)
                or len(set(inspiration_ids)) != len(inspiration_ids)):
            raise RpcError("bad_request", "inspiration_ids 必须是最多 6 个不重复的 catalog_id")
        inspiration_context = ""
        if inspiration_ids:
            if not app.modules.enabled("inspiration"):
                raise RpcError("module_disabled", "灵感库模块已关闭")
            try:
                inspiration_context = await asyncio.to_thread(app.inspiration.selected_context, inspiration_ids)  # 可能顺手升级、下载包（T-413）
            except ValueError as exc:
                raise RpcError("bad_request", str(exc)) from exc
        binding = {}
        run = None
        is_slash = ag.is_slash_command(text)
        title = None
        quote = p.get("reply_to") or None  # 引用的那条（B:react-core RC-RPC-3）
        if quote and p.get("side"):
            raise RpcError("bad_request", "新开的旁聊里没有可以引用的消息")
        first_screen_id = p.get("first_screen_id")
        direct_starter_owner = app.first_screen.direct_action_starter_owner(first_screen_id)
        direct_starter = bool(direct_starter_owner)
        direct_action = None
        if direct_starter and p.get("side"):
            # 开新旁聊前先解析动作声明：独立回合动作不能进旁聊，被拒请求不建空旁聊、不落消息；
            # 非独立动作继续走下面正常的建会话 / 校验流程。
            probe_sid = p.get("session_id") or ag.app.session_store.main_session_id()
            probe = app.first_screen.resolve_direct_action(probe_sid, first_screen_id, text)
            if probe is None:
                reason = app.first_screen.direct_action_reject_reason(probe_sid, first_screen_id, text)
                raise starter_expired_error(app, reason)
            if probe.get("block_attachments") and atts:
                raise starter_expired_error(app, "attachments")
            if probe.get("block_side"):
                raise starter_expired_error(app, "side_chat")
        if p.get("side"):
            if is_slash:  # 草稿页不发斜杠命令；发了也不建空旁聊（sidechat S-03）
                raise RpcError("bad_request", "新旁聊的第一条不能是斜杠命令")
            title = sidechat.side_title(app.redactor.mask_text(text)) or (atts[0]["name"][:sidechat.TITLE_MAX] if atts else "")
            ok = sidechat.origin_kind_of(p.get("origin_kind"))  # 测试 / 探针 / 调试开的旁聊带标记，默认不进列表（D-TST-02/04）
            if p.get("origin_kind") not in (None, "") and ok is None:
                raise RpcError("bad_request", f"origin_kind 只能是 {' / '.join(sidechat.ORIGIN_KINDS)}")
            if project_on and pid:
                from ..project.chat import authorize_chat, selected_model
                binding = authorize_chat(app, conn, pid)
                if source:
                    run = {"model": selected_model(app, source)}
            context = {**binding, **({"origin_kind": ok} if ok else {})}
            sid = ag.app.session_store.new_session("side", title=title, context=context or None)
        else:
            sid = p.get("session_id") or ag.app.session_store.main_session_id()
            context = ag.app.session_store.session(sid)["context"]  # 不存在 -> not_found
            if project_on and context.get("project_chat"):
                from ..project.chat import authorize_chat
                binding = authorize_chat(app, conn, context["project_id"])
                if binding["project_root"] != context.get("project_root"):
                    raise RpcError("project_not_found", "项目目录已移动，请从项目页重新发起任务")
        if direct_starter:
            direct_action = app.first_screen.resolve_direct_action(sid, first_screen_id, text)
            if direct_action is None:
                # 过期、侧聊、语言或年份不匹配的直接动作入口都不能降级成普通模型请求。
                reason = app.first_screen.direct_action_reject_reason(sid, first_screen_id, text)
                raise starter_expired_error(app, reason)
            if direct_action.get("block_attachments") and atts:
                raise starter_expired_error(app, "attachments")
            run = {**(run or {}), **app.first_screen.run_fields_for(direct_action, app)}
        # 参考值只供本机这一轮诊断，不能随混合模式的聊天转发至另一台 Core。
        targets = []
        if fact_targets.KEY in p:
            p = p.copy()
            targets = fact_targets.accept(p.pop(fact_targets.KEY))
        routed = None if binding else await user_input.route_hybrid(app, p, sid, conn, rpc)  # 混合模式：会话归云端 / 另一台就转过去（统一入口第 5 步）
        if routed is not None:
            return {**routed, "user_text": text} if masked and isinstance(routed, dict) else routed
        if conn is not None and trust.allows(conn.who, "core_peer"):
            _require_session_owner(app, p, conn, sid, "只有当前会话持有者可以发消息")
        if is_slash:  # 斜杠命令（名单内的 /xxx）：不入库、不排队，直接跑一轮
            command = text.strip().split()[0].lower()
            explicit_id = _command_id_of(p)
            command_id = explicit_id or cmid or new_id("cmd")
            previous = slash_records.get(command_id)
            if previous is not None:
                if previous["session_id"] != sid or previous["command"] != command:
                    raise RpcError("bad_request", "client_command_id 已被另一条命令占用")
                previous_status = previous.get("status", "done")
                previous_text = previous.get("text", "")
                if command in BACKGROUND_SLASH and explicit_id is None and previous_status == "running":
                    previous_text = None
                return _slash_reply(sid, previous_text, command_id, previous_status,
                                    note_message_id=previous.get("note_message_id"))
            active_id = slash_active.get(sid)
            if command in BACKGROUND_SLASH and active_id:
                active = slash_records.get(active_id)
                if active is not None and active.get("status") == "running":
                    slash_records[command_id] = active
                    active_text = None if explicit_id is None else (active.get("text") or running_slash_text())
                    return _slash_reply(sid, active_text, active_id, "running")
            if command in BACKGROUND_SLASH:
                running_text = running_slash_text()
                record: dict[str, Any] = {"session_id": sid, "command": command, "text": running_text, "status": "running"}
                remember_slash(command_id, record)
                slash_active[sid] = command_id

                async def run_background() -> None:
                    result_text = ""
                    outcome = "done"
                    try:
                        result = await ag.run_turn(text, session_id=sid, llm_kind="chat.main")
                        result_text = str((result or {}).get("text") or "")
                    except asyncio.CancelledError:
                        record["status"] = "cancelled"
                        record["text"] = ""
                        raise
                    except Exception:  # 后台任务失败要留可见结果，不能只写日志
                        log.exception("background slash command failed (session=%s command_id=%s)", sid, command_id)
                        result_text = i18n.t("slash.compact_failed", i18n.effective(app))
                        outcome = "failed"
                    try:
                        record["status"] = outcome
                        record["text"] = result_text
                        record["note_message_id"] = post_slash_note(sid, command_id, result_text)
                    finally:
                        if slash_active.get(sid) == command_id:
                            slash_active.pop(sid, None)

                coro = run_background()
                try:
                    task = bg(coro) if bg is not None else None
                except Exception:  # noqa: BLE001 后台调度失败时退回当前事件循环任务，保住命令执行
                    task = None
                if task is None:
                    task = asyncio.ensure_future(coro)
                record["task"] = task
                return _slash_reply(sid, None if explicit_id is None else running_text, command_id, "running")
            result = await ag.run_turn(text, session_id=sid, llm_kind="chat.main")
            reply_text = str((result or {}).get("text") or "")
            remember_slash(command_id, {"session_id": sid, "command": command, "text": reply_text, "status": "done"})
            return _slash_reply(sid, reply_text, command_id, "done")
        if quote and app.reactions.is_held(str(quote)):  # 分条回复的前几段还没入库：这一轮还在跑，按 busy 回，端上照常稍后重发
            raise RpcError("busy", "正在回复")
        if quote:
            try:  # 可以引用一条消息，也可以引用一张卡（presentation_id，F27 / cards-widgets §11）
                if rx.is_card(str(quote)):
                    app.presentations.quote_target(str(quote), sid)
                else:
                    app.reactions.eligible(str(quote), sid)
            except KeyError as e:
                if not p.get("session_id"):  # 没指定会话（通知里直接回复，固定进主聊天）：引用的那条在别的会话就不带引用，消息照发
                    quote = None
                else:
                    raise RpcError("bad_request", "引用的消息不在这个会话里") from e  # 不带消息 id（sidechat S-10）
        _located(app, p, conn)
        sender = {"from_node": str(conn.who["node_id"])} if conn is not None and conn.who.get("node_id") else {}  # 这条从哪台设备发的（助理不能移除正在用的这台）
        if conn is not None:  # 发话人的登录身份：模型代调 approval.decide 时 ad.check 按它限制内部登录（和点卡同一条规则）
            sender["identity"] = "device" if trust.allows(conn.who, "owner_device") else "core" if trust.allows(conn.who, "core_peer") else "internal"
        meta = {**({"attachments": atts} if atts else {}),
                **({"inspiration_ids": inspiration_ids} if inspiration_ids else {}),
                **({"client_tz": ctz} if (ctz := safety.client_tz(p.get("client_tz"))) else {}),  # S-TM-11
                **({fact_targets.KEY: targets} if targets else {}),
                **({"credential_masked": masked} if masked else {}), **sender}
        if binding:
            meta["project_member"] = binding["member_id"]
        if direct_action:
            meta["direct_action"] = direct_action
        if inspiration_context:
            text += "\n\n" + user_input.untrusted("灵感 / Inspiration", inspiration_context, i18n.effective(app))
            text, reference_masked = user_input.scrub(text)
            if reference_masked:
                masked = list(dict.fromkeys([*masked, *reference_masked]))
                meta["credential_masked"] = masked
        if revision is not None:  # brief.revise：沿用聊天校验，修订与新输入一同入库
            return await app.briefs.restart(sid, cmid, text, meta, *revision)
        ack = user_input.take(app, sid, text, via=user_input.TYPED, meta=meta, quote=str(quote) if quote else None, cmid=cmid,
                              title=title, run=run, has_attachments=bool(atts), spawn=bg, busy_mode=mode)
        # 打过码：ack 带打码后的正文（user_text），端上用它换掉乐观气泡里的原文，本机首屏缓存也就存不到原文（同 brief.revise）
        return {**ack, **({"user_text": text} if masked or inspiration_context else {})}

    async def messages_react(p: dict, conn) -> dict:
        """用户给某条消息点表情或撤销（B:react-core RC-RPC-1/2）：只改 by=user 槽；null 撤销；和现有值相同时什么也不做。不开回合、不发通知。"""
        need(p, "message_id")
        if "emoji" not in p:
            raise RpcError("bad_request", "缺少参数：emoji（撤销传 null）")
        mid = str(p["message_id"])
        await app.reactions.ready(mid)  # 分条回复的前几段：端上已可点、库里还没写，等它入库
        app.reactions.eligible(mid)  # 不存在 / 不合格 -> not_found
        app.reactions.set(mid, "user", p["emoji"])  # emoji 不合格 -> ValueError -> bad_request
        now_rx = app.reactions.of(mid)
        return {"message_id": mid, "reactions": now_rx, "reaction_summary": reaction_summary(now_rx)}

    async def messages_delete(p: dict, conn) -> dict:
        """删单条消息（msg-delete）：{message_id} -> {ok:true}；发 message.deleted。错误码 not_found / streaming / not_deletable。
        带 presentation_id 时只删这条上的这张卡（发 presentation.deleted；删完气泡空了整条删，回 message_deleted:true）。"""
        from ..chat.sessions import delete_card, delete_message

        need(p, "message_id")
        if p.get("presentation_id"):
            return delete_card(app, str(p["message_id"]), str(p["presentation_id"]))
        return delete_message(app, str(p["message_id"]))

    async def messages_delete_preview(p: dict, conn) -> dict:
        """删除确认框用：{message_id} -> {doing:[…]}，这条上还挂着、删了会先停下和作废的事（手机任务、待批卡）。"""
        from ..chat.sessions import message_preview

        need(p, "message_id")
        return message_preview(app, str(p["message_id"]))

    async def chat_queue_list(p: dict, conn) -> dict:
        sid = p.get("session_id") or app.session_store.main_session_id()
        app.session_store.session(sid)
        return {"session_id": sid, "items": app.agent.queue.queue_items(sid)}

    async def chat_queue_reorder(p: dict, conn) -> dict:
        ids = p.get("message_ids")
        if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
            raise RpcError("bad_request", "message_ids 必须是字符串数组")
        sid = p.get("session_id") or app.session_store.main_session_id()
        app.session_store.session(sid)
        return {"session_id": sid, "items": app.agent.queue.queue_reorder(sid, ids)}

    async def chat_queue_edit(p: dict, conn) -> dict:
        """保存本地编辑的正文和附件；开始 / 取消编辑不发 RPC。"""
        if p.get("message_id") is not None:
            _forbid_participant_message(app, str(p["message_id"]), "参与者消息不能编辑")
        if "text" not in p and "items" not in p:
            raise RpcError("bad_request", "不支持暂停排队消息，请提供 text 或 items 保存修改")
        need(p, "message_id")
        mid = str(p["message_id"])
        ag = app.agent
        items = p.get("items")
        if items is not None:
            if not isinstance(items, list) or not all(isinstance(x, dict) for x in items):
                raise RpcError("bad_request", "items 必须是对象数组")
            text = "\n".join(str(x.get("text") or "") for x in items if x.get("type") == "text").strip("\n")
            atts = app.uploads.resolve([x.get("file_id") for x in items if x.get("type") == "file"],
                                       (ag.queue.has_input(mid) or {}).get("session_id"), principal_of_connection(app, conn))
        else:
            text, atts = str(p.get("text") or ""), []
        user_input.check_chat_text(text)
        if not text.strip() and not atts:
            raise RpcError("bad_request", "缺少参数：text")
        text, masked = user_input.scrub(text)  # 和直接发送同一份打码（入口的 scrub），队列自己不再打
        prepared = user_input.prepare(text, via=user_input.TYPED, ref=(user_input.of(ag.queue.pending_meta(mid)) or {}).get("ref"),
                                      meta={**({"attachments": atts} if atts else {}), **({"credential_masked": masked} if masked else {})}, has_attachments=bool(atts))
        sid, transformed_text = ag.queue.queue_edit(mid, prepared.text, prepared.meta)
        return {"session_id": sid, "items": ag.queue.queue_items(sid), "text": transformed_text}

    async def chat_queue_send_now(p: dict, conn) -> dict:
        """立即发送（Steer 新语义）：并发未满时直接入槽执行；并发已满时把这条置为高优先级待入槽队列，
        并定向 cancel 最后一个可抢占的活动用户 turn handle；待该 handle 真正收尾释放槽位后优先启动这条插入请求。
        绝不在槽位没释放时先清 slot 再开新轮（不突破物理并发上限）。"""
        mid, sid = _queued(app, p)
        ag = app.agent
        ag.queue.mark_priority(mid, "interrupt")
        ag.queue.queue_front(mid)
        ag.queue.emit_queue(sid)
        if ag.queue.draining() or ag.queue.store.archived(sid):
            return {"session_id": sid, "message_id": mid}
        limit = max(1, int(ag.turns.limit(sid)))
        if ag.turns.active_count(sid) < limit:
            ag.queue.open(sid)
            return {"session_id": sid, "message_id": mid}
        ag.queue.preempt_last(sid, how="follow_up")
        return {"session_id": sid, "message_id": mid}

    async def chat_queue_steer_now(p: dict, conn) -> dict:
        """Steer / 立即发送（新语义）：并发未满时把这条排到最前直接入槽执行；并发已满时置为高优先级待入槽队列，
        并定向 cancel 最后一个可抢占的活动用户 turn handle，等它真正收尾释放槽位后优先启动这条插入请求。
        专用触发 / 主动卡 / Participant 仍拒绝并入：照旧排着并回 steer.state=rejected。"""
        need(p, "message_id")
        _forbid_participant_message(app, str(p["message_id"]), "参与者消息不能插入当前回合")
        mid, sid = _queued(app, p)
        ag = app.agent
        meta = ag.queue.pending_meta(mid)
        direct = user_input.own_turn(meta) or app.first_screen.direct_action_of(None, meta) is not None
        if direct:
            return {"session_id": sid, "message_id": mid, "delivery": "queue", "steer": {"state": "rejected"}}
        if ag.queue.draining() or ag.queue.store.archived(sid):
            return {"session_id": sid, "message_id": mid, "delivery": "queue", "queued": True}
        ag.queue.mark_priority(mid, "steer")
        ag.queue.queue_front(mid)
        limit = max(1, int(ag.turns.limit(sid)))
        if ag.turns.active_count(sid) < limit:
            started = ag.queue.open(sid)
            if started is not None:
                ag.queue.emit_queue(sid)
                return {"session_id": sid, "message_id": mid, "delivery": "start", "admission": "start"}
            return {"session_id": sid, "message_id": mid, "delivery": "queue", "queued": True}
        target = ag.queue.preempt_last(sid, how="follow_up")
        ag.queue.emit_queue(sid)
        if target is not None:
            return {"session_id": sid, "message_id": mid, "delivery": "queue", "queued": True, "admission": "preempt",
                    "steer": {"state": "queued", "target": {"kind": "turn", "id": target.turn_id}},
                    "preempted": target.turn_id}
        return {"session_id": sid, "message_id": mid, "delivery": "queue", "queued": True, "admission": "queued",
                "steer": {"state": "rejected"}}

    async def chat_queue_to_side(p: dict, conn) -> dict:
        """移到新旁聊：这条（文字和附件）作为新旁聊的第一条发出，排队里删掉。回包同 chat.stream side:true。
        在 await 发旁聊之前先在 DB 事务内原子认领并摘除这条 queued 行：并发领取（open / send_now / 另一路 to_side）
        只有一方拿得到，绝不双执行；旁聊没建成时把排队行原样放回。"""
        from ..chat.sessions import delete_message

        need(p, "message_id")
        _forbid_participant_message(app, str(p["message_id"]), "参与者消息不能移到旁聊")
        mid, sid = _queued(app, p)
        gated: list[str] = []
        with app.db.write() as cx:
            # 同一写事务里重读并原子摘除：和 open 的 _take_input / 另一路 to_side 竞争只有一方成功。
            qfull = cx.execute("SELECT * FROM hybrid_inputs WHERE message_id=? AND status='queued'", (mid,)).fetchone()
            if qfull is None:
                raise RpcError("not_found", "排队里没有这条（可能已经发出或删掉了）")
            qfull = dict(qfull)
            direct = app.first_screen.direct_action_of(_json_obj(qfull.get("run")))
            if direct is not None:
                provider = app.first_screen.direct_action_provider(direct.get("owner"))
                fn = getattr(provider, "side_chat_blocked_message", None)
                msg_ = fn(app.cfg.language) if callable(fn) else "这条消息只能留在主聊；如需移到旁聊，请先编辑内容。"
                rfn = getattr(provider, "side_chat_blocked_reason", None)
                reason = rfn() if callable(rfn) else "direct_action"
                raise RpcError("not_supported", msg_, reason=reason)
            if cx.execute("DELETE FROM hybrid_inputs WHERE message_id=? AND status='queued'", (mid,)).rowcount != 1:
                raise RpcError("not_found", "排队里没有这条（可能已经发出或删掉了）")
            row = cx.execute("SELECT content, meta FROM messages WHERE message_id=?", (mid,)).fetchone()
            if row is None:
                cx.execute("INSERT INTO hybrid_inputs(message_id,session_id,text,meta,reply_target,status,created_at,reason_code,run,sort_order,was_queued,ack) "
                           "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                           (mid, qfull["session_id"], qfull["text"], qfull["meta"], qfull["reply_target"], qfull["status"], qfull["created_at"],
                            qfull["reason_code"], qfull["run"], qfull["sort_order"], qfull["was_queued"], qfull["ack"]))
                raise RpcError("not_found", "这条消息已经不在了")
            content, meta_raw = row[0], row[1]
        atts = json.loads(meta_raw or "{}").get("attachments") or []
        items = ([{"type": "text", "text": content}] if (content or "").strip() else []) + [{"type": "file", "file_id": a["file_id"]} for a in atts]

        def restore() -> None:
            try:
                with app.db.write() as cx:
                    cx.execute("INSERT OR IGNORE INTO hybrid_inputs(message_id,session_id,text,meta,reply_target,status,created_at,reason_code,run,sort_order,was_queued,ack) "
                               "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                               (mid, qfull["session_id"], qfull["text"], qfull["meta"], qfull["reply_target"], "queued", qfull["created_at"],
                                None, qfull["run"], qfull["sort_order"], qfull["was_queued"], qfull["ack"]))
                app.agent.queue.emit_queue(sid)
            except (sqlite3.DatabaseError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, RpcError) as exc:  # best-effort: 恢复排队行失败只记日志，不覆盖原始异常
                log.exception("chat.queue.to_side 恢复排队行失败 mid=%s", mid)
        try:
            r = await chat_stream({"items": items, "side": True, **({"client_tz": p["client_tz"]} if p.get("client_tz") else {})}, conn)
        except BaseException:
            restore()
            raise
        with app.db.write():
            brief.discard_queued(app.db, [(sid, mid)])
            delete_message(app, mid)
        # 原排队行已在发送前原子摘除（delete_message 不会再删一次队列行），这里补发队列整份更新。
        app.agent.queue.emit_queue(sid)
        return {**r, "from_session_id": sid}

    async def chat_cancel(p: dict, conn, how: str = "user") -> dict:
        """端上的 chat.cancel 就是用户点停止（how=user，端上不能选来源）；how 只给 Core 内部调用（清空对话传 host）。
        回执（块2，C1-04）：{stopped, turn_id, how, background}——停没停得下来、停的是哪一轮都由回合账本给答案，
        端上不必再猜「返回了就是停了」（claim..bind 之间被停的那一轮以前这里回 True 也停不住）。
        turn_id 在收尾前仍留在句柄上（交还发生在 run_turn 的 finally），所以按停止那一拍取。"""
        need(p, "session_id")
        sid = str(p["session_id"])
        _require_session_owner(app, p, conn, sid, "只有当前会话持有者可以停止它")
        from ..hybrid.remote import RemoteError
        try:
            if await app.hybrid.cancel_chat(sid, conn, how=how):  # 会话在云端 / 另一台：那一轮不归本机，turn_id 由持有者记账
                return {"how": how, "stopped": True, "turn_id": None, "background": 0, "remote": True}
        except RemoteError as e:
            raise RpcError(e.code, str(e)) from e
        handle = app.agent.turns.holder(sid)
        turn_id = getattr(handle, "turn_id", None)
        stopped = app.agent.cancel(sid, how=how)
        from ..jobs import delegated
        # 记下是谁停的：冒烟 444565 那条「一直没回复」是 5 s 时被某个端停掉的，日志里看不出是哪台
        log.info("chat.cancel session=%s node=%s platform=%s stopped=%s turn=%s", sid, conn.who.get("node_id") if conn else None,
                 getattr(conn, "platform", None) if conn else None, stopped, turn_id)
        return {"how": how, "stopped": stopped, "turn_id": turn_id if stopped else None,
                "background": delegated.count(app, sid)}  # 手机 / 浏览器任务已一起停（定时 / 主动发起的除外），其余派出去的还有几件在做

    async def chat_retry(p: dict, conn) -> dict:
        """回复出错后点「重试」：{session_id, message_id(那句用户消息)} -> {message_id, session_id}。为这句话重新开一轮，聊天里不多一条。
        错误码：not_found（不是这个会话里的用户消息）/ busy（这一轮还在回复）。"""
        need(p, "session_id")
        need(p, "message_id")
        sid, mid = str(p["session_id"]), str(p["message_id"])
        _forbid_participant_message(app, mid, "参与者消息不能重试")
        if getattr(getattr(app, "hybrid", None), "enabled", False):
            raise RpcError("not_supported", "这件事在云端处理，请在设备上把原话再发一遍")  # 会话可能归云端 / 另一台 Familiar，本机库里重开不对
        row = app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))
        if row and tailshape.turn_steered(json.loads(row["meta"] or "{}")):  # 并进了当时那一轮的话：那一轮已经处理过它，没有「为它重开一轮」这回事
            raise RpcError("not_supported", "这条已并进当时那一轮，不能重试")
        qrow = app.db.one("SELECT status, run, meta FROM hybrid_inputs WHERE message_id=?", (mid,))
        qrun = _json_obj(qrow["run"] if qrow else None)
        action = app.first_screen.direct_action_of(qrun)
        if action is not None:
            owner = action.get("owner")
            delivery = _direct_delivery_state(app, mid, qrow, owner)
            delivered = delivery is True or (
                delivery is None and qrow is not None and qrow["status"] == "succeeded" and _inferred_direct_card_delivered(app, mid, sid)
            )
            if delivered:
                provider = app.first_screen.direct_action_provider(owner)
                fn = getattr(provider, "retry_delivered_message", None)
                msg_ = fn(app.cfg.language) if callable(fn) else "这份内容已经生成，无需重试。"
                rfn = getattr(provider, "retry_reason", None)
                reason = rfn() if callable(rfn) else str(owner or "")
                raise RpcError("delivered", msg_, reason=reason)
        try:
            app.agent.queue.retry_input(sid, mid)
        except KeyError:
            raise RpcError("not_found", "这条消息不在这个会话里") from None
        except RuntimeError:
            raise RpcError("busy", "正在回复") from None
        except ValueError:
            raise RpcError("not_supported", "这种会话由端上把原话再发一遍") from None  # 群聊等不走普通回合的会话
        return {"message_id": mid, "session_id": sid}

    async def chat_option_select(p: dict, conn) -> dict:
        """选一键选项：持久化选中状态、发 delta.presentation(update=true)，再把选项文字作为用户消息发进该会话（同 chat.stream）。
        两种形态：点某一项 {presentation_id + index} 或 {option_id}；在这张卡上直接回一句话 {presentation_id, text}
        （只对 data.free_input=true 的卡，文字按 typed 进会话，卡记成 selectedIndex=0）。
        错误码（cards-widgets §4.4，端上按码出文案，不显示 message）：busy / already_selected / not_found / bad_request。"""
        if p.get("text") is not None:  # 自由输入回答：端上那张卡上的输入框（Cards.tsx / ChatCards.kt），文字就是他说的话
            pid = str(p.get("presentation_id") or "")
            if not pid:
                raise RpcError("bad_request", "自由回话需要 presentation_id")
            return await _card_send(p, pid, "option", lambda: app.presentations.select_text(pid, str(p["text"])),
                                    conn=conn, via=user_input.TYPED, ref_extra={"free": True})
        if not (p.get("presentation_id") or p.get("option_id")):
            raise RpcError("bad_request", "需要 presentation_id（加 index）或 option_id")
        pid = p.get("presentation_id") or str(p["option_id"]).rsplit(":", 1)[0]
        idx = p.get("index")
        return await _card_send(p, pid, "option", lambda: app.presentations.select_option(
            pid, index=int(idx) if idx is not None else None, option_id=p.get("option_id")), conn=conn)

    async def chat_list_select(p: dict, conn) -> dict:
        """清单卡点一项（cards-widgets §5.3）：{presentation_id, index(1 起)}；该项的 sendText 作为用户消息发进该会话，错误码同 chat.option.select。"""
        need(p, "presentation_id", "index")
        pid = str(p["presentation_id"])
        return await _card_send(p, pid, "generic_list", lambda: app.presentations.select_list(pid, int(p["index"])), conn=conn)

    async def chat_image_picker_select(p: dict, conn) -> dict:
        """图片选择卡：{presentation_id, indices:[从 1 起的编号]}；选择结果作为用户消息发回卡片所属会话，错误码同 chat.option.select。"""
        need(p, "presentation_id", "indices")
        pid = str(p["presentation_id"])
        return await _card_send(p, pid, "image_picker", lambda: app.presentations.select_images(pid, p["indices"]), conn=conn)

    async def _card_send(p: dict, pid: str, kind: str, select, *, conn=None, via: str = user_input.CLICK,
                         ref_extra: dict | None = None) -> dict:
        """卡片上的一个动作变成用户的话发进会话。via：点按钮 = click（ref 记点的是哪张卡哪一项），
        卡上打字 = typed（ref 只记是哪张卡的自由回话，手机任务卡的 _card_apply 只认 click，不会被当成点了按钮）。
        conn：卡片上作答也是写路径（选完就把这句话发进会话），和 chat.stream / chat.cancel 用同一处属主判定：
        漏掉这里，混核（core_peer）就能靠「选一张卡」往别人的会话里塞话。"""
        from ..chat.presentations import AlreadySelected

        pres = app.presentations.get(pid)
        if pres["kind"] != kind:
            raise RpcError("bad_request", f"卡片类型不对：{pres['kind']}")
        sid = p.get("session_id") or pres["session_id"] or app.session_store.main_session_id()
        if pres["session_id"] and sid != pres["session_id"]:
            raise RpcError("bad_request", "这张卡不属于这个会话")
        _require_session_owner(app, p, conn, sid, "只有当前会话持有者可以在这张卡上作答")
        ref = {"card": pid, "kind": kind, **{k: p[k] for k in ("option_id", "index", "indices") if p.get(k) is not None}, **(ref_extra or {})}  # 点的是哪张卡的哪一项（来源字段 meta.input.ref）
        if pres["state"].get("selectedText"):
            app.presentations.push_state(pres)  # 端上按服务端 state 刷新，不回滚成可选
            raise RpcError("already_selected", "这张卡已经选过")
        try:  # 两条取字的路共用同一个「已经选过」出口：按服务端 state 刷新端上的卡，不回滚成可选
            if kind == "option" and isinstance(ph := pres["data"].get("phone"), dict):
                # 手机任务出的按钮：和别的选项卡同一条路，过主模型（M49）。这里只读出点的是哪一项，不标选中——主模型把动作送进任务之后才标（phone_use._card_apply）
                text, idx, opt = app.presentations.option_at(pid, ref.get("index"), ref.get("option_id"))
                ref = {**ref, "index": idx, "phone": {k: str(ph.get(k) or "") for k in ("run_id", "kind", "ask_id")}, "action": str(opt.get("action") or "")}
                ref.pop("option_id", None)
            else:
                text = select()
        except AlreadySelected as e:
            app.presentations.push_state(app.presentations.get(pid))
            raise RpcError("already_selected", "这张卡已经选过") from e
        meta = {**({"client_tz": ctz} if (ctz := safety.client_tz(p.get("client_tz"))) else {})}  # S-TM-11
        # 点按钮 = 把按钮上的字当用户的话发出去（来源 via=click，ref 记点的是哪张卡）；不过手机插话分拣（点的就是这张卡）。
        # 会话正忙（回复中点了选项、重启说明里的「接着做」）：并进当前这一轮（busy_mode=steer），和聊天里插话一样。
        # 卡在点下去这一刻就已经是「已选」了，只排一条看不见的话在后面，端上会出现「卡已选、话还在排队」；
        # 手机任务卡的按钮更是要这一轮就送到 phone_use 的回调（_card_apply 把动作送进任务）——排到下一轮可能那件任务已经收尾。
        # 正在跑的不是可见回合 / 会话不归本机时并入不了：降成排队，回执如实带 delivery=queue（steer.state=rejected），不谎报。
        try:
            ack = user_input.take(app, sid, text, via=via, ref=ref, meta=meta, extra={"text": text}, spawn=bg, busy_mode="steer")
        except Exception:
            app.presentations.restore_state(pid, pres["state"])  # 话没发出去：卡退回没选过，用户还能再点（不能显示「已选」却什么都没发生）
            raise
        # 回执形状固定：message_id 与 queued 一定在（端上按这两个对账乐观气泡：有 message_id 就认这条，queued=false 说明已经并进这一轮 /
        # 已经发出，不再留排队项）——BUG-47 的端上修复依赖这两个键稳定存在。
        return {**ack, "message_id": ack.get("message_id"), "queued": bool(ack.get("queued")), "state": app.presentations.get(pid)["state"]}

    async def chat_history(p: dict, conn) -> dict:
        """可见消息 + 每条助手消息带本轮的工具调用（tools）与挂在它上面的卡片（presentations）。
        只调工具、没有正文的中间步骤不单独返回，它的工具记到同一轮下一条有正文的助手消息上（没有就记到上一条）。
        思考过程（reasoning）同工具一样并过去，每块和每个工具都带 step，端上按步把思考和工具排在一起。"""
        from ..feeds.inspiration import selection_metadata

        ag = app.agent
        sid = p.get("session_id") or ag.app.session_store.main_session_id()
        if not p.get("before"):
            await ag.flush_live(sid)
        limit = max(1, min(int(p.get("limit") or 50), HISTORY_LIMIT_MAX))  # 负数在 SQL 里是「不限」，太大会把整库读进内存
        before = p.get("before")
        if isinstance(before, str) and before.endswith(":tools"):  # 合成的工具气泡（见下）排在那条用户消息前、同一时刻：按那条用户消息往前翻
            before = before[:-len(":tools")]
        live_turns = ag.turns.active_input_ids(sid) if hasattr(ag.turns, "active_input_ids") else {x for x in [ag.turns.running_input(sid)] if x}
        live = [] if p.get("before") else list(ag.live_segments(sid))
        lr = None if p.get("before") else ag.live_reasoning(sid)

        def _read_history() -> dict:
            # 清空对话（chat_clear）：默认只读分界点之后，到分界点为止（has_more=false），清空前的一条不带；
            # cleared:true 或从分界点之前的一条往前翻（搜索结果跳过去）时读全部，分界点之前的标 cleared
            with app.db.snapshot():
                ag.app.session_store.session(sid)
                clr = chat_clear.state(app.db, sid)
                cut_at = float(clr["at"]) if clr else 0.0
                bt = app.db.one("SELECT created_at FROM messages WHERE message_id=?", (before,)) if before and cut_at else None
                whole = not cut_at or p.get("cleared") is True or (bt is not None and bt["created_at"] <= cut_at)
                metas: dict[str, dict] = {}

                def _meta(r: dict) -> dict:
                    mid = r["message_id"]
                    m = metas.get(mid)
                    if m is None:
                        m = meta_of(r)
                        metas[mid] = m
                    return m

                window = min(max(limit * 2 + 64, limit + 16), 4000)
                while True:  # 窗口里可见的不够一页（一轮里工具步很多）就放大窗口再取，免得一页只有一两条、甚至一条都没有、端上没了往前翻的游标
                    rows = ag.app.session_store.history(sid, limit=window, include_compacted=True, before=before, since=None if whole else cut_at)
                    shown = sum(1 for r in rows if r["role"] in ("user", "assistant") and (r["content"] or "").strip() and not _meta(r).get("hidden"))
                    if shown > limit or len(rows) < window or window >= 4000:
                        break
                    window = min(window * 2, 4000)
            full = len(rows) >= window
            pre = {r["message_id"] for r in rows if cut_at and r["created_at"] <= cut_at}
            boundary = next((r["message_id"] for r in rows if r["message_id"] not in pre), None) if pre else None
            results = {r["tool_call_id"]: r for r in rows if r["role"] == "tool"}
            tool_ids = {str(r["tool_call_id"]) for r in rows if r.get("tool_call_id")}
            for r in rows:
                if r["role"] == "assistant" and r.get("tool_calls"):
                    try:
                        for tc in json.loads(r["tool_calls"]):
                            if isinstance(tc, dict) and isinstance(tc.get("id"), str):
                                tool_ids.add(tc["id"])
                    except (TypeError, ValueError):
                        pass
            tool_times = _tool_times(app, sid, tool_ids)
            wg: dict = {}  # 这一次 chat.history 里各目标的归属（_under 用到才读）
            labc: dict = {}  # 同上，标签（msg_label）算整条链用
            stopped = i18n.t("tool.cancelled", i18n.effective(app))
            waiting = ag.queue.waiting_ids(sid)  # 还排着的不在聊天里，单独放在 queue（T-019）
            # 隐藏输入的回合（主动投递、handoff、todo 续跑）最后没发话（pam.nothing_to_do / 没写出正文）：它的工具往来不挂到别的气泡上，
            # 也不补空正文的工具气泡（heyi 10-31：投递回合只调了 nothing_to_do，工具记到了上一条回复下面）
            hidden_in = {r["message_id"] for r in rows if r["role"] == "user" and _meta(r).get("hidden")}
            spoke = {r["reply_to"] for r in rows if r["role"] == "assistant" and (r["content"] or "").strip()}

            def visible_slot(r: dict) -> bool:
                if r["message_id"] in waiting:
                    return False
                if r["role"] == "assistant" and r["tool_calls"] and r["reply_to"] in hidden_in and r["reply_to"] not in spoke:
                    return False
                meta = _meta(r)
                if r["role"] not in ("user", "assistant") or meta.get("hidden"):
                    return False
                return r["role"] == "user" or bool(r["content"])

            slot_rows = [i for i, r in enumerate(rows) if visible_slot(r)]
            cut = slot_rows[len(slot_rows) - limit - 1] if len(slot_rows) > limit else 0
            page_rows = rows[cut:]
            from ..base import design
            lang = i18n.effective(app)
            page_redact = app.redactor.batch_redactor(lang)
            trace_pol = design.policy("trace")
            tool_cache: dict[tuple[str, str], tuple[str, bool]] = {}
            pres_by_mid = app.presentations.for_messages([r["message_id"] for r in page_rows])
            out: list[dict] = []
            carry: list[dict] = []
            pcarry: list[dict] = []  # 挂在没有正文那一步上的卡（停止 / 出错时文件卡挂在那里）：同工具一样并进下一条可见回复
            rcarry: list[dict] = []  # 各步的思考过程（meta.reasoning）：同工具一样并进下一条可见回复

            def with_r(m: dict, rs: list[dict]) -> dict:
                if rs:
                    m["reasoning"] = m.get("reasoning", []) + rs
                return m
            pres = lambda mid: [{"id": x["presentation_id"], "presentation_id": x["presentation_id"], "kind": x["kind"], "data": _live_card(app, x),  # noqa: E731
                                 "state": x["state"], "attached_to": x["message_id"]} for x in pres_by_mid.get(mid, [])]  # attached_to：这张卡挂在哪条消息（card-split）
            last_pre = None
            page_cursors: set[str] = set()
            for r in page_rows:
                if r["message_id"] == boundary and (carry or pcarry or rcarry):  # 清空前那段的工具和卡不并进清空后的第一条回复
                    if out and out[-1]["role"] == "assistant":
                        out[-1]["tools"] += carry
                        out[-1]["presentations"] += pcarry
                        with_r(out[-1], rcarry)
                    else:
                        out.append(with_r({"message_id": f"{last_pre}:tools", "role": "assistant", "text": "", "tools": carry, "presentations": pcarry,
                                           "created_at": out[-1]["created_at"] if out else ms(r["created_at"])}, rcarry))
                    carry, pcarry, rcarry = [], [], []
                if r["message_id"] in pre:
                    last_pre = r["message_id"]
                if r["message_id"] in waiting:
                    continue
                # 只有从原始消息开始的气泡可以作为新页首。否则 before 会再取出已并入它的工具步。
                if not (carry or pcarry or rcarry):
                    page_cursors.add(r["message_id"])
                meta = _meta(r)
                if r["role"] == "assistant" and r["tool_calls"] and r["reply_to"] in hidden_in and r["reply_to"] not in spoke:
                    continue
                if r["role"] == "assistant" and r["tool_calls"]:
                    for tc in json.loads(r["tool_calls"]):
                        res = results.get(tc["id"])
                        try:
                            targs = json.loads(tc["function"].get("arguments") or "{}")
                        except ValueError:
                            targs = {}
                        targs = targs if isinstance(targs, dict) else {}
                        raw_tn = tc["function"]["name"]
                        act_k = targs.get("action") if isinstance(targs.get("action"), str) else ""
                        ck = (raw_tn, act_k)
                        info = tool_cache.get(ck)
                        if info is None:
                            info = app.tools.call_info(raw_tn, targs)
                            tool_cache[ck] = info
                        tname, silent = info
                        if silent:  # avatar.*、chat.react 不进工具记录（RC-HIST-3）
                            continue
                        rmeta = _meta(res) if res else {}
                        if res:
                            tstatus, summ = rmeta.get("status") or "ok", res["content"][:300]
                        elif r.get("reply_to") in live_turns:  # 并发 turn 下任一活动输入的工具还没回都显示 running
                            tstatus, summ = "running", ""
                        else:  # 没有结果行 = 没跑完就被停下（或 Core 中途重启）：不当成成功（K9）
                            tstatus, summ = "cancelled", stopped
                        seen_times = tool_times.get(str(tc["id"]), {})
                        started_at = _tool_stamp(rmeta.get("started_at"), meta.get("started_at"), seen_times.get("started_at"))
                        ended_at = _tool_stamp(rmeta.get("ended_at"), meta.get("ended_at"), seen_times.get("ended_at"))
                        item = {"tool_call_id": tc["id"], "name": tname, "status": tstatus, "summary": summ,
                                **({"step": meta["step"]} if isinstance(meta.get("step"), int) else {}),
                                **({"started_at": started_at} if started_at is not None else {}),
                                **({"ended_at": ended_at} if ended_at is not None else {})}
                        if tname == "phone.use":  # 手机任务卡：结束了的照结果行 meta 画，还在等的取此刻的样子
                            ph = phone_card.fresh(app, rmeta.get("phone")) or (phone_card.live(app, tc["id"]) if tstatus == "running" else None)
                            if ph:
                                item["phone"] = ph
                        # 联网步骤（搜了什么 / 打开了哪个网址）：0.3.9.2 起结果行 meta 里存着；更早的记录从参数现算（ref 打开的找不回网址）
                        web = rmeta.get("web") or websteps.step(tname, targs)
                        if web and not rmeta.get("web"):
                            web = app.redactor.redact_obj(web, lang, fn=page_redact)
                        if web:
                            item["web"] = {**web, **({"error": tstatus} if tstatus not in ("ok", "running") and "error" not in web else {})}
                        if "step" in targs:
                            ag.executor._take_step(app.tools.get(raw_tn, targs), targs)
                        red_args = app.redactor.redact_obj(targs, lang, fn=page_redact) if targs else targs
                        item["args"] = red_args
                        item["label"] = steplabel.label(tname, red_args, status=None if tstatus == "running" else tstatus,
                                                        why=steplabel.reason(summ) if tstatus == "error" else "", web=item.get("web"), lang=lang, pol=trace_pol)
                        carry.append(item)
                if r["role"] not in ("user", "assistant") or meta.get("hidden"):
                    continue
                if r["role"] == "assistant" and isinstance(meta.get("reasoning"), list):
                    rcarry += [thinkflow.view(b) for b in meta["reasoning"] if isinstance(b, dict)]
                if r["role"] == "user":
                    if (carry or pcarry or rcarry) and out and out[-1]["role"] == "assistant":
                        out[-1]["tools"] += carry
                        out[-1]["presentations"] += pcarry
                        with_r(out[-1], rcarry)
                    elif carry or pcarry or rcarry:  # 被停止的一轮没有带文本的回复：补一条空正文的助手消息挂工具卡和文件卡，刷新后不丢
                        out.append(with_r({"message_id": f"{r['message_id']}:tools", "role": "assistant", "text": "", "tools": carry,
                                           "presentations": pcarry, "created_at": ms(r["created_at"])}, rcarry))
                    carry, pcarry, rcarry = [], [], []
                elif not r["content"]:
                    pcarry += pres(r["message_id"])
                    continue
                sender = participant_sender(meta) if r["role"] == "user" else None
                msg = {"message_id": r["message_id"], "role": r["role"], "text": r["content"],
                       "tools": carry if r["role"] == "assistant" else [],
                       "presentations": (pcarry if r["role"] == "assistant" else []) + pres(r["message_id"]),
                       "created_at": ms(r["created_at"]), **(task_ref(app, meta) if meta.get("job_id") else {}),
                       **({"sender": sender} if sender else {}),
                       **({"attachments": [public(a, app.ws) for a in meta["attachments"]]} if r["role"] == "user" and meta.get("attachments") else {}),
                       **(selection_metadata(meta) if r["role"] == "user" else {}),
                       # 这一轮模型调用失败的说明和「换 / 不换」（agent._keep_turn_error）：刷新后端上照样挂在这条下面
                       **({"turn_error": _turn_error(app, meta["turn_error"])} if r["role"] == "user" and isinstance(meta.get("turn_error"), dict) else {}),
                       **({"forked": True} if meta.get("forked_from") else {}),
                       **({"origin": meta.get("origin"), "meta": {"comm": meta["comm"]}} if r["role"] == "user" and meta.get("comm") else {})}  # 跨会话消息（session_comm）
                if meta.get("turn_end"):  # 这一轮怎么结束的（end_reason / dispatch_held / held_calls，W8 派发即收尾）：刷新后与评测侧都读得到
                    msg["turn_end"] = meta["turn_end"]
                if r["role"] == "user":
                    steer = meta["steer"] if isinstance(meta.get("steer"), dict) else {}
                    if meta.get("stopped") is True and not (steer.get("turn_id") and steer.get("state") == "delivered"):
                        msg["stopped"] = True  # 并入本轮的补充输入共用原消息的停止提示
                    if steer.get("target"):  # 这句转给了在途任务（task_steer.py）：刷新后端上照样按状态显示
                        msg["steer"] = {k: steer.get(k) for k in ("target", "as", "state")}
                if r["role"] == "assistant":  # A:chat-status S07-4 / S11-3：被停下、出错的半截消息带 status；主动推送 / 定时任务结果带 source
                    if r["reply_to"] and r["reply_to"] not in hidden_in:
                        msg["reply_to_message_id"] = r["reply_to"]
                    if meta.get("partial") and meta.get("status") in ("cancelled", "error"):
                        msg["status"] = "interrupted" if meta["status"] == "cancelled" else "failed"
                    src = meta.get("source") if meta.get("source") in ("proactive", "task") else ("task" if meta.get("job_id") else None)
                    if src:
                        msg["source"] = src
                    if isinstance(meta.get("model_source"), dict):  # 实际答这条的模型来源（聊天里显示「来自 X · 模型」）
                        msg["model_source"] = {**meta["model_source"], **({"model": meta["model"]} if meta.get("model") else {})}
                    if meta.get("goal_id"):
                        if "sn" in labc and "sn" not in wg:
                            wg["sn"] = labc["sn"]
                        if up := goal_under(app, str(meta["goal_id"]), wg):  # 这条消息说的那个目标属于哪件更大的事（从大到小），标签上显示整条链
                            msg.update(up)
                        if "sn" in wg and "sn" not in labc and wg["sn"] is not None:
                            labc["sn"] = wg["sn"]
                    if isinstance(meta.get("paid_ask"), dict):  # 后台调用被拦在付费来源前的提示：端上给「换 / 不换」
                        msg["paid_ask"] = meta["paid_ask"]
                    if isinstance(meta.get("source_fix"), dict):  # 输入来源断了、自己修不好的那条提示：端上给「去修复」直达系统设置（source_health.py）
                        msg["source_fix"] = meta["source_fix"]
                    if meta.get("segment"):  # B:reply-style：一轮拆成几个气泡时第二段起带序号（CONTRACT「分条」）
                        msg["segment"] = meta["segment"]
                    if lab := msg_label.for_meta(app, meta, r["message_id"], labc):  # Familiar 自己发起的那几类：顶上的标签（哪一类 · 哪一件 · 状态 · 来路 · 点了去哪）
                        msg["label"] = lab
                    if "sn" in labc and "sn" not in wg:
                        wg["sn"] = labc["sn"]
                if r["role"] == "assistant":
                    with_r(msg, rcarry)
                    carry, pcarry, rcarry = [], [], []
                out.append(msg)
            # chat-messages：回合还在写时，已推给端、还没入库的气泡也返回（streaming:true，seq = 截至此刻的事件号；端上丢掉 seq 不大于它的 text_append）
            # 正在想、还没写出正文的这一步：思考快照挂在这一步的消息上（没有正文就补一条 streaming 的空正文），端上丢掉 seq 不大于它的 delta.reasoning
            if lr and not any(x["message_id"] == lr["message_id"] for x in live):
                live.append({"message_id": lr["message_id"], "text": "", "streaming": True})
            if live:
                missing = [s["message_id"] for s in live if s["message_id"] not in pres_by_mid]
                if missing:
                    pres_by_mid.update(app.presentations.for_messages(missing))
                seq, t = app.bus.last_seq(), int(time.time() * 1000)
                known = {m["message_id"] for m in out}
                for i, s in enumerate(x for x in live if x["message_id"] not in known):
                    out.append(with_r({**s, "role": "assistant", "tools": carry if i == 0 else [], "presentations": pcarry + pres(s["message_id"]) if i == 0 else pres(s["message_id"]),
                                       "created_at": t, "seq": seq}, (rcarry if i == 0 else []) + (lr["reasoning"] if lr and s["message_id"] == lr["message_id"] else [])))
                    carry, pcarry, rcarry = [], [], []
            if (carry or pcarry or rcarry) and out and out[-1]["role"] == "assistant":
                out[-1]["tools"] += carry
                out[-1]["presentations"] += pcarry
                with_r(out[-1], rcarry)
            elif carry or pcarry or rcarry:  # 最后一轮被停止、只有工具调用
                out.append(with_r({"message_id": "tools:tail", "role": "assistant", "text": "", "tools": carry, "presentations": pcarry,
                                   "created_at": out[-1]["created_at"] if out else ms(rows[-1]["created_at"])}, rcarry))
            # 一页不满 limit 不代表到顶：行数窗口里工具步、隐藏输入多时可见消息少（0.3.9.1 冒烟 A8）；窗口取满或截掉了可见消息才算还有更早的
            has_more = len(out) > limit or full
            out = out[-limit:]
            if getattr(conn, "lazy_widget_html", False):
                for message in out:
                    message["presentations"] = [lazy_widget_card(card) for card in message["presentations"]]
            elif conn is not None and (start := widget_page_start(out)):
                while start and out[start]["message_id"] not in page_cursors:
                    start -= 1
                if start:
                    out = out[start:]
                    has_more = True
            _history_stops(app.db, sid, out)
            for m in out:
                if m["message_id"].removesuffix(":tools") in pre or (m["message_id"] == "tools:tail" and pre and boundary is None):
                    m["cleared"] = True
                    if not whole:
                        m["kept"] = True
            # 表情与引用（B:react-core RC-HIST-1/2/3）：一次批量取；合成的 :tools / tools:tail 只带空 reactions
            rx = app.reactions.for_messages([m["message_id"] for m in out])
            targets = {r["message_id"]: r.get("reply_target") for r in rows}
            qs = app.reactions.quotes([targets.get(m["message_id"]) for m in out])
            for m in out:
                m["reactions"] = rx.get(m["message_id"], [])
                m["reaction_summary"] = reaction_summary(m["reactions"])
                q = qs.get(targets.get(m["message_id"]) or "")
                if q:
                    m["reply_to"] = q
            card_menu.attach_history(app, out)
            return {"messages": out, "has_more": has_more, **({} if p.get("before") else {"queue": ag.queue.queue_items(sid)}),
                    "cleared_at": ms(cut_at) if cut_at else None, "clear_id": clr.get("id") if clr else None,
                    "undo_left_ms": chat_clear.undo_left_ms(clr)}

        control_read = getattr(getattr(app, "db", None), "control_read", None)
        result = await control_read(_read_history) if callable(control_read) else _read_history()
        for msg in result["messages"]:
            stream = ag.streams.owners.get(msg["message_id"])
            if stream and msg.get("streaming"):
                msg.update(stream.identity)
        return result

    async def chat_delegated(p: dict, conn) -> dict:
        """这个会话派出去、还在做的事（子任务、后台命令、工作流、浏览器任务、手机任务），每行能单停（runs.stop）。"""
        from ..jobs import delegated

        sid = p.get("session_id") or app.session_store.main_session_id()
        return {"items": delegated.items(app, sid)}

    async def chat_delegated_view(p: dict, conn) -> dict:
        """只读看一件派出去的事做到哪了：subagent → 它那段对话（同 chat.history 的 messages，最近 limit 条）；command → 最后 200 行输出（遮过密钥）。
        工作流、浏览器任务、手机任务端上直接开各自的页 / 卡，不走这里。"""
        from ..jobs import delegated

        need(p, "kind", "key")
        kind, key = str(p["kind"]), str(p["key"])
        if kind == "subagent":
            row = app.db.one("SELECT session_id, status FROM subagents WHERE agent_id=?", (key,))
            if not row:
                raise RpcError("not_found", f"没有这个子任务 {key}")
            # 详情没有 before 翻页入口。旧端仍给完整列表，新端可按卡片取正文。
            reader = conn if getattr(conn, "lazy_widget_html", False) else None
            h = await chat_history({"session_id": row["session_id"], "limit": int(p.get("limit") or 30)}, reader)
            return {"kind": kind, "status": row["status"], "messages": h["messages"]}
        if kind == "command":
            item = app.procs.items.get(key)
            if not item:
                raise RpcError("not_found", f"没有后台命令 {key}")
            tail = "\n".join(app.procs._text(item).splitlines()[-200:])
            return {"kind": kind, "status": item["status"], "output": app.redactor.redact(tail)[-20000:]}
        if delegated.supports_view(kind):
            info = delegated.view(app, kind, key)
            if info is None:
                raise RpcError("not_found", f"没有这件事 {key}")
            return {"kind": info["kind"], "status": info["status"], "output": info["output"]}
        raise RpcError("invalid_params", f"{kind} 在端上直接打开")

    async def context_inspect(p: dict, conn) -> dict:
        """上下文可观测（W3-T5）：返回某个会话 / 消息最近一次装配的脱敏 manifest 与各命名块；
        默认不带任何原文；include_text=true 只返回经 redactor + PrivacyScope 处理后的脱敏文本（每块最多 4000 字，
        隐私策略不可读时 fail closed，全部 text_redacted=null 并标 privacy_scope_unavailable）。"""
        trust.require_owner(conn, "只有你自己登录的设备能查看上下文装配")
        sid = str(p.get("session_id") or app.session_store.main_session_id())
        try:
            srow = app.session_store.session(sid)
        except KeyError as e:
            raise RpcError("not_found", f"没有这个会话 {sid}") from e
        _require_session_owner(app, p, conn, sid, "只有当前会话持有者可以查看上下文装配")
        sctx = srow.get("context") if isinstance(srow.get("context"), dict) else {}
        if sctx.get("project_chat") and not group_variant.closed("project"):
            if not all(app.modules.enabled(name) for name in ("team", "project", "iteration")):
                raise RpcError("module_disabled", "请先开启团队、项目和迭代记录")
            from ..group_core.errors import GroupError
            from ..group_core.principal import Action
            from ..team.rpc import fail, guard

            try:
                guard(app, conn, "context.inspect", action=Action.PROJECT_READ, project_id=str(sctx.get("project_id") or ""))
            except GroupError as e:
                raise fail(e) from None
        if srow.get("kind") == "group":
            if not app.modules.enabled("groups"):
                raise RpcError("module_disabled", "功能模块 groups 已关闭")
            groups = getattr(app, "groups", None)
            try:
                found = groups.by_session(sid) if groups is not None and callable(getattr(groups, "by_session", None)) else None
            except (KeyError, AttributeError, TypeError, ValueError):
                found = None
            if not found:
                raise RpcError("not_found", f"没有这个群聊会话 {sid}")
        req_mid = p.get("message_id")
        row = None
        latest_rows = []
        if req_mid is not None:
            mid = str(req_mid)
            asked = app.db.one("SELECT message_id, meta, created_at, role, reply_to FROM messages WHERE message_id=? AND session_id=?", (mid, sid))
            if not asked:
                raise RpcError("not_found", f"没有这条消息 {mid}")
            row = asked
            if not isinstance(_json_obj(row.get("meta")).get("context_manifest"), dict) and row.get("role") == "assistant" and row.get("reply_to"):
                # 助手消息的 manifest 记在它这一轮的输入消息上：经由 reply_to 找回去（重启后照样指得对）。
                parent = app.db.one("SELECT message_id, meta, created_at, role, reply_to FROM messages WHERE message_id=? AND session_id=?",
                                    (str(row["reply_to"]), sid))
                if parent is not None:
                    row = parent
        else:
            latest_rows = app.db.all(
                "SELECT message_id, meta, created_at, role, reply_to FROM messages WHERE session_id=? AND role='user' AND compacted=0 "
                "ORDER BY created_at DESC, rowid DESC LIMIT 50", (sid,))
            for cand in latest_rows:
                if isinstance(_json_obj(cand.get("meta")).get("context_manifest"), dict):
                    row = cand
                    break
            if row is None and latest_rows:
                row = latest_rows[0]
        target_mid = str(row.get("message_id")) if row and row.get("message_id") else None
        entry = _json_obj(row.get("meta")).get("context_manifest") if row else None
        manifest = entry.get("manifest") if isinstance(entry, dict) and isinstance(entry.get("manifest"), dict) else None
        prompt_obj = getattr(getattr(app, "agent", None), "prompt", None)
        if prompt_obj is not None and callable(getattr(prompt_obj, "get_last_assembly", None)):
            asm_mid, asm = prompt_obj.get_last_assembly(sid)
            asm_sid = sid if asm is not None else None
        else:
            asm = getattr(prompt_obj, "last_assembly", None)
            asm_sid = getattr(prompt_obj, "last_assembly_sid", None)
            asm_mid = getattr(prompt_obj, "last_assembly_mid", None)
        if manifest is None and asm is not None and asm_sid == sid and target_mid is not None and asm_mid == target_mid:
            manifest = dict(asm.manifest)
            entry = {"schema": manifest.get("schema"), "layout": manifest.get("layout"), "origin": manifest.get("origin"),
                     "lang": manifest.get("lang"), "manifest": manifest,
                     "manifest_sha256": canonical_manifest_sha256(manifest), "at": int(time.time() * 1000)}
        if manifest is None:
            return {"session_id": sid, "message_id": None, "turn_id": None, "at": None, "layout": None, "origin": None,
                    "lang": None, "manifest": None, "manifest_sha256": None, "redacted": True, "blocks": [],
                    "redaction_note": None}
        message_id = target_mid
        layout = entry.get("layout") or manifest.get("layout")
        origin = entry.get("origin") or manifest.get("origin")
        lang = entry.get("lang") or manifest.get("lang")
        at = entry.get("at")
        if not isinstance(at, int) and row and row.get("created_at") is not None:
            try:
                at = int(float(row["created_at"]) * 1000)
            except (TypeError, ValueError):
                at = None
        manifest_sha256 = entry.get("manifest_sha256") if isinstance(entry, dict) else None
        if not isinstance(manifest_sha256, str) or not manifest_sha256:
            manifest_sha256 = canonical_manifest_sha256(manifest)
        turn_id = None
        try:
            turns = getattr(app.agent, "turns", None)
            if message_id and turns is not None:
                trow = app.db.one("SELECT turn_id FROM turns WHERE session_id=? AND input_message_id=? ORDER BY created_at DESC LIMIT 1",
                                  (sid, message_id))
                turn_id = trow["turn_id"] if trow else None
        except (sqlite3.DatabaseError, AttributeError, KeyError, TypeError):
            turn_id = None
        want_text = _strict_bool(p.get("include_text"), "include_text")
        note = None
        texts: dict[str, str] = {}
        if want_text:
            current_sha = canonical_manifest_sha256(asm.manifest) if asm is not None and isinstance(getattr(asm, "manifest", None), dict) else None
            same_assembly = (
                asm is not None and asm_sid == sid and asm_mid is not None and target_mid is not None
                and asm_mid == target_mid and current_sha == manifest_sha256
                and asm.manifest.get("system_prefix_sha256") == manifest.get("system_prefix_sha256")
                and asm.manifest.get("turn_context_sha256") == manifest.get("turn_context_sha256")
            )
            if same_assembly:
                for blk in (*asm.system_blocks, *asm.turn_blocks, *asm.session_blocks):
                    if blk.included and blk.content:
                        texts.setdefault(blk.name, blk.content)
                try:
                    from ..mem import privacy_scope

                    loader = getattr(privacy_scope.PrivacyScope, "load", None)
                    scope = loader(app) if callable(loader) else privacy_scope.load(app)
                    redacted: dict[str, str] = {}
                    for name, raw in texts.items():
                        if not isinstance(raw, str) or not raw:
                            continue
                        clean = app.redactor.redact(raw, lang or i18n.effective(app))
                        clean = scope.scrub(clean)
                        redacted[name] = clean[:4000]
                    texts = redacted
                except (OSError, ValueError, TypeError, RuntimeError, AttributeError, UnicodeError, sqlite3.DatabaseError):
                    texts = {}
                    note = "privacy_scope_unavailable"
            else:
                note = "block_text_unavailable"
        blocks = []
        for blk in manifest.get("blocks") or []:
            if not isinstance(blk, dict):
                continue
            name = blk.get("name")
            blocks.append({
                "name": name, "scope": blk.get("scope"), "source": blk.get("source"),
                "included": bool(blk.get("included")), "skip_reason": blk.get("skip_reason"),
                "chars": int(blk.get("chars") or 0), "tokens": int(blk.get("tokens") or 0),
                "sha256": blk.get("sha256"), "truncated": bool(blk.get("truncated")),
                "cache_class": blk.get("cache_class"), "persist": bool(blk.get("persist")),
                "text_redacted": texts.get(name) if want_text else None,
            })
        return {"session_id": sid, "message_id": message_id, "turn_id": turn_id, "at": at, "layout": layout,
                "origin": origin, "lang": lang, "manifest": manifest, "manifest_sha256": manifest_sha256,
                "redacted": True, "blocks": blocks, "redaction_note": note}

    return [
        Route("chat.stream", chat_stream, owner="U22-collab", kind="stream", params_schema=stream_schema),
        Route("chat.stream.snapshot", stream_snapshot, owner="U22-collab", kind="read"),
        Route("chat.cancel", chat_cancel, owner="U22-collab", kind="write"),
        Route("chat.history", chat_history, owner="U22-collab", kind="read", shrink="limit"),
        Route("chat.retry", chat_retry, owner="U25-entry-shell", kind="stream"),
        Route("chat.option.select", chat_option_select, owner="U25-entry-shell", kind="write"),
        Route("messages.react", messages_react, owner="U25-entry-shell", kind="write"),
        Route("messages.delete", messages_delete, owner="U25-entry-shell", kind="write"),
        Route("messages.delete_preview", messages_delete_preview, owner="U25-entry-shell", kind="read"),
        Route("chat.queue.list", chat_queue_list, owner="U25-entry-shell", kind="read", audience="internal"),
        Route("chat.queue.reorder", chat_queue_reorder, owner="U25-entry-shell", kind="write"),
        Route("chat.queue.edit", chat_queue_edit, owner="U25-entry-shell", kind="write", params_schema=QUEUE_EDIT),
        Route("chat.queue.send_now", chat_queue_send_now, owner="U25-entry-shell", kind="write"),
        Route("chat.queue.steer_now", chat_queue_steer_now, owner="U25-entry-shell", kind="write"),
        Route("chat.queue.to_side", chat_queue_to_side, owner="U25-entry-shell", kind="write"),
        Route("chat.list.select", chat_list_select, owner="U25-entry-shell", kind="write"),
        Route("chat.image_picker.select", chat_image_picker_select, owner="U25-entry-shell", kind="write"),
        Route("chat.delegated", chat_delegated, owner="U25-entry-shell", kind="read"),  # 「交办的事」（T-021，pam.delegated）
        Route("chat.delegated.view", chat_delegated_view, owner="U25-entry-shell", kind="read"),  # 点开一行只读看过程：子任务的对话、后台命令的输出
        Route("context.inspect", context_inspect, owner="U25-entry-shell", kind="read",
              auth_policy="owner_device"),  # 上下文可观测：脱敏 manifest + 块清单（仅 owner 设备）
    ]
