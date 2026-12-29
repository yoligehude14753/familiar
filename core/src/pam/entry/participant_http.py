# 单会话 Participant HTTP 入口（docs/design/collab.md §6）：
#   Owner 管理（Authorization Bearer + owner_device + local_owner 平面）：
#     POST /v1/participant/invite  GET /v1/participant/list  POST /v1/participant/revoke
#   Participant 兑换与自助（独立 Authorization: Bearer <participant_token>，绑定单一会话）：
#     POST /v1/participant/redeem  GET /v1/participant/session  GET /v1/participant/events  POST /v1/participant/messages
# 用法：add_routes(router, app)（gateway_edge.make_app 调用）。建表只走 team.participant.ensure_schema；不写 DDL。
# 访客凭据不进入 auth_tokens，也不复用 Owner 的 RPC / 通用事件流。
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from typing import TYPE_CHECKING, Any

from aiohttp import web

from ..base.rpc_base import RpcError
from ..chat import chat_clear, user_input
from ..base import locale as i18n, steplabel
from ..group_core.principal import Plane
from ..identity import trust
from ..identity.auth import AuthError
from ..identity.principal import principal_of_claims
from ..team import participant
from ..team.participant import ParticipantError
from ..tools.web import steps as websteps
from .http_common import SANDBOX_HTML, disposition, json_body
from .http_status import canonical_code, status_for

if TYPE_CHECKING:
    from ..app import App

NO_STORE = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex",
}
OWNER_SESSION_KINDS = ("main", "side")
PARTICIPANT_EVENT_WAKE = "participant.changed"
CLIENT_MESSAGE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
SESSION_LIMIT_DEFAULT = 50
SESSION_LIMIT_MAX = 500
WAIT_MAX_S = 30.0
HISTORY_WINDOW_MAX = 4000


def _json(payload: dict[str, Any], status: int = 200) -> web.Response:
    return web.json_response(payload, status=status, headers=dict(NO_STORE),
                             dumps=lambda o: json.dumps(o, ensure_ascii=False))


def _error(code: str, message: str = "", *, status: int | None = None) -> web.Response:
    clean = canonical_code(code) or "bad_request"
    http_status = status_for(clean) if status is None else status
    return _json({"error": {"code": clean, "message": str(message or "")}}, status=http_status)


def _auth_error(e: AuthError) -> web.Response:
    code = canonical_code(e.code) or "token_invalid"
    extra = dict(getattr(e, "extra", {}) or {})
    return _json({"error": {"code": code, "message": str(e), **extra}}, status=status_for(code))


def _participant_error(e: ParticipantError) -> web.Response:
    code = getattr(e, "code", "") or "bad_request"
    message = getattr(e, "detail", "") or str(e)
    return _error(code, message)


def _meta_of(row: dict) -> dict:
    raw = row.get("meta")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _bearer_only(req: web.Request) -> str:
    """只从 Authorization: Bearer 取凭据；query / cookie / ticket 一律不走这条路。"""
    header = req.headers.get("Authorization", "")
    if not header.lower().startswith("bearer "):
        raise AuthError("token_invalid", "需要 Authorization: Bearer")
    token = header[7:].strip()
    if not token:
        raise AuthError("token_invalid", "需要 Authorization: Bearer")
    return token


def _need_str(body: dict, key: str) -> str:
    if key not in body:
        raise AuthError("bad_request", f"缺少参数：{key}")
    value = body[key]
    if not isinstance(value, str) or not value.strip():
        raise AuthError("bad_request", f"{key} 必须是非空字符串")
    return value


def _need_query(req: web.Request, key: str) -> str:
    value = req.query.get(key)
    if not isinstance(value, str) or not value.strip():
        raise AuthError("bad_request", f"缺少参数：{key}")
    return value


def _message_id(owner_core: str, participant_id: str, client_message_id: str) -> str:
    """owner_core + participant_id + client_message_id 隔离的幂等消息编号（不直接使用客户端编号）。"""
    key = "\x00".join((str(owner_core), str(participant_id), str(client_message_id)))
    return "msg_" + hashlib.sha256(key.encode("utf-8")).hexdigest()


def _event_session_id(ev: Any) -> Any:
    payload = ev.get("payload") if isinstance(ev, dict) else None
    return payload.get("session_id") if isinstance(payload, dict) else None


class _SessionUnavailable(Exception):
    """会话不存在 / 已归档 / 不是 main/side（用于回滚事务内部的分支）。"""


class ParticipantHttp:
    def __init__(self, app: "App"):
        self.app = app

    # ---------- 鉴权 ----------

    def _owner_principal(self, req: web.Request):
        """Owner 三段检验：仅 Authorization Bearer → trust.bearer → owner_device → local_owner 平面。"""
        header = req.headers.get("Authorization", "")
        if not header.lower().startswith("bearer ") or not header[7:].strip():
            return None, _error("token_invalid", "需要 Authorization: Bearer")
        try:
            who = trust.bearer(req, self.app)
            trust.require(who, "owner_device")
        except AuthError as e:
            return None, _auth_error(e)
        except RpcError as e:
            return None, _error("forbidden", str(e) or "这个登录不能做这件事")
        principal = principal_of_claims(self.app, who)
        if principal.plane is not Plane.LOCAL_OWNER:
            return None, _error("forbidden", "只有本机主人能管理这个会话的参与者")
        return principal, None

    def _guest_row(self, req: web.Request):
        """访客凭据：仅 Authorization Bearer，经 participant.resolve 按 owner_core 绑定校验。"""
        token = _bearer_only(req)
        row = participant.resolve(self.app.db, token,
                                  owner_core=str(self.app.keys.host_id))
        if row is None:
            return None, None, _error("token_invalid", "参与者凭据无效或已失效")
        return token, row, None

    # ---------- 校验 ----------

    async def _body(self, req: web.Request, allowed: set[str] | frozenset[str]) -> dict:
        body = await json_body(req)
        unknown = [str(k) for k in body if k not in allowed]
        if unknown:
            raise AuthError("bad_request", f"不认识的参数：{'、'.join(sorted(unknown))}")
        return body

    def _query(self, req: web.Request, allowed: set[str] | frozenset[str]) -> None:
        unknown = [str(k) for k in req.query.keys() if k not in allowed]
        if unknown:
            raise AuthError("bad_request", f"不认识的查询参数：{'、'.join(sorted(unknown))}")

    def _live_session(self, sid: Any) -> dict | None:
        if not isinstance(sid, str) or not sid.strip():
            return None
        row = self.app.db.one("SELECT session_id, kind, title, archived FROM sessions WHERE session_id=?", (sid,))
        if row is None or str(row["kind"]) not in OWNER_SESSION_KINDS or int(row["archived"] or 0) != 0:
            return None
        return dict(row)

    def _session_max_seq(self, sid: str) -> int:
        row = self.app.db.one("SELECT MAX(seq) AS s FROM events WHERE session_id=?", (sid,))
        return int((row or {}).get("s") or 0)

    def _wake(self, sid: str) -> None:
        """事务提交后只唤醒订阅了该会话的 long poll；不进 events 表，不带 payload。"""
        self.app.bus.emit_ephemeral(PARTICIPANT_EVENT_WAKE, {"session_id": sid})

    # ---------- Owner 端点 ----------

    async def h_invite(self, req: web.Request) -> web.Response:
        principal, denied = self._owner_principal(req)
        if denied is not None:
            return denied
        try:
            body = await self._body(req, {"session_id"})
            sid = _need_str(body, "session_id")
        except AuthError as e:
            return _auth_error(e)
        if self._live_session(sid) is None:
            return _error("not_found", "会话不存在或已归档")
        owner_core = str(self.app.keys.host_id)
        try:
            made = participant.create_invite(self.app.db, sid, owner_core,
                                             created_by=str(principal.member_id or ""))
        except ValueError as e:
            return _error("bad_request", str(e))
        origin = trust.origin_of(req, self.app)
        scheme = origin.scheme or req.scheme
        host = origin.host or req.host or self.app.cfg.gw_hosts[0]
        invite_url = f"{scheme}://{host}/#/participant?invite={made['token']}"
        return _json({
            "invite_id": str(made["invite_id"]),
            "token": str(made["token"]),
            "session_id": str(made["session_id"]),
            "expires_at": int(float(made["expires_at"]) * 1000),
            "invite_url": invite_url,
        })

    async def h_list(self, req: web.Request) -> web.Response:
        _principal, denied = self._owner_principal(req)
        if denied is not None:
            return denied
        try:
            self._query(req, {"session_id"})
            sid = _need_query(req, "session_id")
        except AuthError as e:
            return _auth_error(e)
        if self._live_session(sid) is None:
            return _error("not_found", "会话不存在或已归档")
        owner_core = str(self.app.keys.host_id)
        try:
            participants = participant.list_participants(self.app.db, sid, owner_core)
            invites = participant.list_invites(self.app.db, sid, owner_core)
        except ValueError as e:
            return _error("bad_request", str(e))

        def ms_row(row: dict) -> dict:
            # store 存秒；列表时间字段与 h_invite 一致转毫秒，None / 缺省字段原样保留。
            out = dict(row)
            for key in ("created_at", "last_seen_at", "revoked_at", "expires_at", "used_at"):
                value = out.get(key)
                if value is not None:
                    out[key] = int(float(value) * 1000)
            return out

        return _json({
            "participants": [ms_row(p) for p in participants],
            "invites": [ms_row(i) for i in invites],
        })

    async def h_revoke(self, req: web.Request) -> web.Response:
        _principal, denied = self._owner_principal(req)
        if denied is not None:
            return denied
        try:
            body = await self._body(req, {"session_id", "invite_id", "participant_id"})
            sid = _need_str(body, "session_id")
            has_invite = "invite_id" in body
            has_participant = "participant_id" in body
            if has_invite == has_participant:
                raise AuthError("bad_request", "invite_id 和 participant_id 必须且只能给一个")
            invite_id = _need_str(body, "invite_id") if has_invite else None
            participant_id = _need_str(body, "participant_id") if has_participant else None
        except AuthError as e:
            return _auth_error(e)
        if self._live_session(sid) is None:
            return _error("not_found", "会话不存在或已归档")
        owner_core = str(self.app.keys.host_id)
        try:
            with self.app.db.write():
                if invite_id is not None:
                    changed = participant.revoke_invite_and_participant(self.app.db, invite_id, sid, owner_core)
                else:
                    changed = participant.revoke_participant(self.app.db, participant_id, sid, owner_core)
                if changed:
                    self.app.db.after_commit(lambda _sid=sid: self._wake(_sid))
        except ValueError as e:
            return _error("bad_request", str(e))
        return _json({"revoked": bool(changed)})

    # ---------- 兑换 ----------

    async def h_redeem(self, req: web.Request) -> web.Response:
        try:
            body = await self._body(req, {"invite_token", "display_name"})
            token = _need_str(body, "invite_token")
            display_name = _need_str(body, "display_name")
        except AuthError as e:
            return _auth_error(e)
        owner_core = str(self.app.keys.host_id)
        try:
            with self.app.db.write():
                got = participant.redeem(self.app.db, token, display_name, owner_core=owner_core)
                if self._live_session(got["session_id"]) is None:
                    raise _SessionUnavailable()
        except ParticipantError as e:
            return _participant_error(e)
        except _SessionUnavailable:
            return _error("not_found", "会话不存在或已归档")
        except ValueError as e:
            return _error("bad_request", str(e))
        return _json({
            "participant_token": str(got["credential"]),
            "participant_id": str(got["participant_id"]),
            "session_id": str(got["session_id"]),
            "display_name": str(got["display_name"]),
        })

    # ---------- 访客端点 ----------

    async def h_session(self, req: web.Request) -> web.Response:
        try:
            self._query(req, {"limit", "before"})
            _token, row, denied = self._guest_row(req)
            if denied is not None:
                return denied
            raw_limit = req.query.get("limit")
            if raw_limit is None or str(raw_limit).strip() == "":
                limit = SESSION_LIMIT_DEFAULT
            else:
                try:
                    parsed = int(str(raw_limit))
                except ValueError:
                    raise AuthError("bad_request", "limit 必须是正整数") from None
                if parsed < 1:
                    raise AuthError("bad_request", "limit 必须是正整数")
                limit = min(parsed, SESSION_LIMIT_MAX)
            before = req.query.get("before")
            before = str(before) if before else None
        except AuthError as e:
            return _auth_error(e)
        sid = str(row["session_id"])
        session = self._live_session(sid)
        if session is None:
            return _error("not_found", "会话不存在或已归档")
        history_cut = chat_clear.cut(self.app.db, sid)
        try:
            visible = self._visible_page(sid, limit, before, history_cut)
        except KeyError:
            return _error("not_found", "往前翻的那条消息不在了")
        has_more = len(visible) > limit
        page = visible[-limit:]
        waiting = self.app.agent.queue.waiting_ids(sid)
        trace_targets: dict[str, str] = {}
        for item in page:
            if item.get("role") != "assistant":
                continue
            reply_to = item.get("reply_to")
            if isinstance(reply_to, str) and reply_to:
                trace_targets[reply_to] = str(item["message_id"])
            elif item.get("tool_calls"):
                trace_targets[str(item["message_id"])] = str(item["message_id"])
        traces = self._tool_traces(sid, trace_targets)
        messages = [self._message_view(r, waiting, traces.get(str(r["message_id"]), [])) for r in page]
        return _json({
            "session_id": sid,
            "title": str(session.get("title") or ""),
            "messages": messages,
            "has_more": has_more,
            "server_cursor": self._session_max_seq(sid),
        })

    def _visible_page(self, sid: str, limit: int, before: str | None, since: float) -> list[dict]:
        batch = min(max(limit * 4, 16), HISTORY_WINDOW_MAX)
        cursor = before
        visible: list[dict] = []
        while True:
            rows = self.app.session_store.history(
                sid, limit=batch, include_compacted=True, before=cursor,
                since=since or None,
            )
            older = [row for row in rows if self._visible_row(row)]
            if older:
                visible = older + visible
            if len(visible) > limit:
                return visible[-(limit + 1):]
            if len(rows) < batch:
                return visible
            cursor = rows[0]["message_id"]

    def _visible_row(self, row: dict) -> bool:
        """只留可见对话：user/assistant、有正文或普通用户附件、非隐藏。"""
        if row.get("role") not in ("user", "assistant"):
            return False
        content = row.get("content")
        meta = _meta_of(row)
        if meta.get("hidden") or meta.get("compaction") or meta.get("turn_context"):
            return False
        attachments = meta.get("attachments")
        has_attachment = (
            row.get("role") == "user"
            and isinstance(attachments, list)
            and any(
                isinstance(item, dict)
                and isinstance(item.get("file_id"), str)
                and item["file_id"]
                for item in attachments
            )
        )
        if not (isinstance(content, str) and content.strip()) and not has_attachment:
            return False
        return True

    def _tool_traces(self, sid: str, targets: dict[str, str]) -> dict[str, list[dict]]:
        """给每轮最后一条可见助手消息附上与 Owner 时间线相同的安全折叠步骤。"""
        if not targets:
            return {}
        reply_ids = [key for key in targets if key != targets[key]]
        own_ids = [key for key in targets if key == targets[key]]
        clauses: list[str] = []
        params: list[Any] = [sid]
        if reply_ids:
            clauses.append(f"reply_to IN ({','.join('?' for _ in reply_ids)})")
            params.extend(reply_ids)
        if own_ids:
            clauses.append(f"message_id IN ({','.join('?' for _ in own_ids)})")
            params.extend(own_ids)
        rows = self.app.db.all(
            "SELECT message_id, reply_to, tool_calls, meta FROM messages WHERE session_id=? "
            "AND role='assistant' AND tool_calls IS NOT NULL AND (" + " OR ".join(clauses) + ") "
            "ORDER BY created_at, rowid",
            params,
        )
        calls_by_target: dict[str, list[tuple[str, str, dict, int | None, str | None]]] = {}
        call_ids: list[str] = []
        for row in rows:
            target = targets.get(str(row.get("reply_to") or "")) or targets.get(str(row["message_id"]))
            if not target:
                continue
            step_meta = _meta_of(row)
            step = step_meta.get("step") if isinstance(step_meta.get("step"), int) else None
            try:
                calls = json.loads(row.get("tool_calls") or "[]")
            except (TypeError, ValueError):
                continue
            if not isinstance(calls, list):
                continue
            for call in calls:
                if not isinstance(call, dict):
                    continue
                call_id = call.get("id")
                function = call.get("function")
                if not isinstance(call_id, str) or not call_id or not isinstance(function, dict):
                    continue
                name = function.get("name")
                if not isinstance(name, str) or not name:
                    continue
                try:
                    args = json.loads(function.get("arguments") or "{}")
                except (TypeError, ValueError):
                    args = {}
                if not isinstance(args, dict):
                    args = {}
                shown_name, silent = self.app.tools.call_info(name, args)
                if silent:
                    continue
                calls_by_target.setdefault(target, []).append((call_id, shown_name, args, step, row.get("reply_to")))
                call_ids.append(call_id)

        results: dict[str, dict] = {}
        for start in range(0, len(call_ids), 400):
            batch = call_ids[start:start + 400]
            for row in self.app.db.all(
                "SELECT tool_call_id, meta FROM messages WHERE session_id=? AND role='tool' "
                f"AND tool_call_id IN ({','.join('?' for _ in batch)})",
                [sid, *batch],
            ):
                if isinstance(row.get("tool_call_id"), str):
                    results[row["tool_call_id"]] = _meta_of(row)

        out: dict[str, list[dict]] = {}
        live_turn = self.app.agent.turns.running_input(sid)
        for target, calls in calls_by_target.items():
            for call_id, name, raw_args, step, reply_to in calls:
                result = results.get(call_id)
                status = str(
                    (result.get("status") if isinstance(result, dict) else None)
                    or ("running" if live_turn and reply_to == live_turn else "cancelled")
                )
                lang = i18n.effective(self.app)
                args = self.app.redactor.redact_obj(raw_args, lang)
                web = None
                if isinstance(result, dict) and isinstance(result.get("web"), dict):
                    web = result["web"]
                if not web:
                    web = websteps.step(name, raw_args)
                    if web:
                        web = self.app.redactor.redact_obj(web, lang)
                label = steplabel.label(
                    name,
                    args if isinstance(args, dict) else {},
                    status=status,
                    web=web,
                    lang=lang,
                )
                item = {"status": status, "label": label}
                if step is not None:
                    item["step"] = step
                out.setdefault(target, []).append(item)
        return out

    def _attachment_view(self, attachment: dict) -> dict | None:
        """只从上传记录生成公开字段；消息正文里缓存的路径与其它客户端字段不外发。"""
        file_id = attachment.get("file_id")
        if not isinstance(file_id, str) or not file_id:
            return None
        stored = self.app.uploads.get(file_id)
        if not stored:
            return None
        return {
            "file_id": file_id,
            "name": str(stored.get("name") or i18n.t("participant.attachment", i18n.effective(self.app))),
            "mime": str(stored.get("mime") or "application/octet-stream"),
            "size": int(stored.get("size") or 0),
            "kind": str(stored.get("kind") or "file"),
        }

    def _message_view(self, row: dict, waiting: set[str], tools: list[dict] | None = None) -> dict:
        role = str(row["role"])
        mid = str(row["message_id"])
        meta = _meta_of(row)
        if role == "assistant":
            sender = {"display_name": "Familiar", "role": "agent"}
        else:
            if meta.get("identity") == "participant" or meta.get("origin") == "participant":
                name = str(meta.get("display_name") or "").strip() or i18n.t("participant.guest", i18n.effective(self.app))
                sender = {"display_name": name, "role": "participant"}
            else:
                sender = {"display_name": i18n.t("participant.owner", i18n.effective(self.app)), "role": "owner"}
        created_at = row.get("created_at")
        out = {
            "message_id": mid,
            "role": role,
            "sender": sender,
            "text": str(row["content"]),
            "created_at": int(float(created_at) * 1000) if created_at is not None else None,
        }
        if tools:
            out["tools"] = tools
        if role == "user":
            raw_attachments = meta.get("attachments")
            if isinstance(raw_attachments, list):
                attachments = [
                    view for item in raw_attachments
                    if isinstance(item, dict)
                    if (view := self._attachment_view(item)) is not None
                ]
                if attachments:
                    out["attachments"] = attachments
        if role == "assistant":
            model_source = meta.get("model_source")
            if isinstance(model_source, dict):
                safe_source = {
                    key: model_source[key]
                    for key in ("id", "kind", "name")
                    if isinstance(model_source.get(key), str)
                }
                for key in ("paid", "official"):
                    if isinstance(model_source.get(key), bool):
                        safe_source[key] = model_source[key]
                if safe_source.get("id") and safe_source.get("kind") and safe_source.get("name"):
                    out["model_source"] = safe_source
            model = meta.get("model")
            if isinstance(model, str) and model:
                out["model"] = model[:128]
        if mid in waiting:
            out["queued"] = True
        return out

    def _message_references_file(self, sid: str, file_id: str) -> bool:
        """要求文件仍被本会话清空分界点后的可见 user 消息直接引用。"""
        cut = chat_clear.cut(self.app.db, sid)
        rows = self.app.db.all(
            "SELECT role, content, meta FROM messages "
            "WHERE session_id=? AND role='user' AND created_at>? ORDER BY created_at DESC",
            (sid, cut),
        )
        for message in rows:
            if not self._visible_row(message):
                continue
            attachments = _meta_of(message).get("attachments")
            if isinstance(attachments, list) and any(
                isinstance(item, dict) and item.get("file_id") == file_id
                for item in attachments
            ):
                return True
        return False

    async def h_file(self, req: web.Request) -> web.StreamResponse:
        """GET /v1/participant/files/{id}：访客只能读取当前共享会话可见消息引用的附件。"""
        try:
            self._query(req, {"inline"})
            token = _bearer_only(req)
        except AuthError as e:
            return _auth_error(e)
        owner_core = str(self.app.keys.host_id)
        row = participant.resolve(self.app.db, token, owner_core=owner_core)
        if row is None:
            return _error("token_invalid", "参与者凭据无效或已失效")
        sid = str(row["session_id"])
        if self._live_session(sid) is None:
            return _error("not_found", "会话不存在或已归档")
        file_id = str(req.match_info.get("id") or "")
        if not file_id or not self._message_references_file(sid, file_id):
            return _error("not_found", "附件不存在")
        stored = self.app.uploads.get(file_id)
        if not stored:
            return _error("not_found", "附件不存在")
        try:
            path = self.app.ws.path(stored["path"])
        except (KeyError, TypeError, ValueError):
            return _error("not_found", "附件不存在")
        if not path.is_file():
            return _error("not_found", "附件不存在")
        from ..works.artifacts import is_text

        ctype = str(stored.get("mime") or "application/octet-stream")
        if is_text(str(stored.get("name") or "")) or ctype.startswith("text/"):
            ctype += "; charset=utf-8"
        inline = req.query.get("inline") in ("1", "true")
        headers = {
            **NO_STORE,
            "Content-Type": ctype,
            "Content-Disposition": disposition(str(stored.get("name") or i18n.t("participant.attachment", i18n.effective(self.app))), inline),
            "X-Content-Type-Options": "nosniff",
            **SANDBOX_HTML.get(ctype.split(";")[0], {}),
        }
        return web.FileResponse(path, headers=headers)

    async def h_events(self, req: web.Request) -> web.Response:
        try:
            self._query(req, {"after", "wait"})
            token = _bearer_only(req)
            raw_after = req.query.get("after", "0")
            try:
                after = int(str(raw_after))
            except ValueError:
                raise AuthError("bad_request", "after 必须是非负整数") from None
            if after < 0:
                raise AuthError("bad_request", "after 必须是非负整数")
            raw_wait = req.query.get("wait", "0")
            try:
                wait = int(str(raw_wait))
            except ValueError:
                raise AuthError("bad_request", "wait 必须是非负整数") from None
            if wait < 0:
                raise AuthError("bad_request", "wait 必须是非负整数")
            wait_s = min(float(wait), WAIT_MAX_S)
        except AuthError as e:
            return _auth_error(e)
        owner_core = str(self.app.keys.host_id)
        row = participant.resolve(self.app.db, token, owner_core=owner_core)
        if row is None:
            return _error("token_invalid", "参与者凭据无效或已失效")
        sid = str(row["session_id"])
        if self._live_session(sid) is None:
            return _error("not_found", "会话不存在或已归档")
        wake_q: asyncio.Queue | None = None
        try:
            if wait_s > 0:
                # 先订阅再比游标：避免在「查完游标」与「挂上队列」之间漏掉事件。
                wake_q = self.app.bus.subscribe(
                    lambda ev, _sid=sid: _event_session_id(ev) == _sid,
                    wake=True,
                )
                # 覆盖订阅前的撤权窗口。之后的撤权会唤醒这个按会话过滤的订阅。
                if participant.resolve(self.app.db, token, owner_core=owner_core) is None:
                    return _error("token_invalid", "参与者凭据无效或已失效")
                if self._live_session(sid) is None:
                    return _error("not_found", "会话不存在或已归档")
            cursor = self._session_max_seq(sid)
            if cursor > after:
                return _json({"events": [{"type": "changed"}], "cursor": cursor, "revoked": False})
            if wake_q is not None:
                loop = asyncio.get_running_loop()
                deadline = loop.time() + wait_s
                while True:
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        break
                    try:
                        await asyncio.wait_for(wake_q.get(), timeout=remaining)
                    except asyncio.TimeoutError:
                        break
                    # 醒来先重验权限（撤权必须立即拒绝，不能继续读）。
                    fresh = participant.resolve(self.app.db, token, owner_core=owner_core)
                    if fresh is None:
                        return _error("token_invalid", "参与者凭据无效或已失效")
                    if self._live_session(sid) is None:
                        return _error("not_found", "会话不存在或已归档")
                    cursor = self._session_max_seq(sid)
                    if cursor > after:
                        return _json({"events": [{"type": "changed"}], "cursor": cursor, "revoked": False})
                # 超时后也重验一次，防止撤权恰好落在收尾窗口里。
                fresh = participant.resolve(self.app.db, token, owner_core=owner_core)
                if fresh is None:
                    return _error("token_invalid", "参与者凭据无效或已失效")
                if self._live_session(sid) is None:
                    return _error("not_found", "会话不存在或已归档")
                cursor = self._session_max_seq(sid)
                if cursor > after:
                    return _json({"events": [{"type": "changed"}], "cursor": cursor, "revoked": False})
            return _json({"events": [], "cursor": cursor, "revoked": False})
        finally:
            if wake_q is not None:
                self.app.bus.unsubscribe(wake_q)

    async def h_messages(self, req: web.Request) -> web.Response:
        from ..hybrid.remote import RemoteError

        try:
            token = _bearer_only(req)
        except AuthError as e:
            return _auth_error(e)
        try:
            body = await self._body(req, {"client_message_id", "text"})
        except AuthError as e:
            return _auth_error(e)
        owner_core = str(self.app.keys.host_id)
        try:
            # 先只读校验凭据 / 会话 / 正文，再按混合模式做单写者 / owner 检查与转发（转发要 await，不能放在写事务里）。
            row = participant.resolve(self.app.db, token, owner_core=owner_core)
            if row is None:
                return _error("token_invalid", "参与者凭据无效或已失效")
            sid = str(row["session_id"])
            if self._live_session(sid) is None:
                return _error("not_found", "会话不存在或已归档")
            client_id = _need_str(body, "client_message_id")
            if not CLIENT_MESSAGE_ID.fullmatch(client_id):
                raise AuthError("bad_request", "client_message_id 只能是 1–128 个字母、数字或 _ - . :")
            text = _need_str(body, "text")
            if text.lstrip().startswith("/"):
                raise AuthError("bad_request", "参与者消息不能是斜杠命令")
            meta = {
                "origin": "participant",
                "identity": "participant",
                "participant_id": str(row["participant_id"]),
                "display_name": str(row["display_name"]),
            }
            prepared = user_input.prepare(text, via=user_input.TYPED, origin=user_input.OUTSIDE, meta=meta)
            mid = _message_id(owner_core, str(row["participant_id"]), client_id)
            routed = await self._hybrid_route(sid, prepared, client_id, meta)
            if routed is not None:
                return _json({
                    "message_id": str(routed.get("message_id") or mid),
                    "session_id": str(routed.get("session_id") or sid),
                    "queued": bool(routed.get("queued")),
                    "duplicate": bool(routed.get("duplicate")),
                })
            with self.app.db.write():
                # 写事务内再次复核凭据与会话，防转发判定 / 读校验后被撤权或归档。
                row = participant.resolve(self.app.db, token, owner_core=owner_core)
                if row is None:
                    return _error("token_invalid", "参与者凭据无效或已失效")
                if self._live_session(sid) is None:
                    return _error("not_found", "会话不存在或已归档")
                agent = self.app.agent
                queued = bool(agent.busy(sid)) or bool(agent.queue.draining())
                ack = {"delivery": "queue" if queued else "start", **({"queued": True} if queued else {})}
                mid, snapshot, duplicate = agent.queue.intake(
                    sid, prepared.text, prepared.meta, message_id=mid,
                    run={"origin": "participant"}, queued=queued, ack=ack,
                )
                if not duplicate:
                    self.app.db.after_commit(lambda _sid=sid: agent.queue.open(_sid))
                queued_out = bool((snapshot or ack).get("queued"))
        except RemoteError as e:
            return _error(canonical_code(e.code) or "bad_request", str(e))
        except AuthError as e:
            return _auth_error(e)
        except RpcError as e:
            if e.code == "text_too_long":
                return _json({"error": {"code": e.code, "message": str(e)}}, status=413)
            return _json({"error": {"code": e.code, "message": str(e)}}, status=status_for(e.code, default=400))
        except ValueError as e:
            return _error("bad_request", str(e))
        return _json({
            "message_id": str(mid),
            "session_id": sid,
            "queued": queued_out,
            "duplicate": bool(duplicate),
        })

    async def _hybrid_route(self, sid: str, prepared, client_id: str, meta: dict) -> dict | None:
        """混合模式走与 chat.stream 同一处 handle_chat：本机可写会完成 claim（单写者）并返回 None，
        会话归云端 / 另一台 Core 时转发过去并返回对方回执；转发失败映成对应错误码。"""
        hybrid = getattr(self.app, "hybrid", None)
        if hybrid is None or not getattr(hybrid, "enabled", False):
            return None
        params = {
            "session_id": sid,
            "text": prepared.text,
            "client_message_id": client_id,
            "side": False,
        }
        routed = await hybrid.handle_chat(params, None, None)
        return routed if isinstance(routed, dict) else None


def add_routes(router, app: "App") -> None:
    participant.ensure_schema(app.db)
    h = ParticipantHttp(app)
    router.add_post("/v1/participant/invite", h.h_invite)
    router.add_get("/v1/participant/list", h.h_list)
    router.add_post("/v1/participant/revoke", h.h_revoke)
    router.add_post("/v1/participant/redeem", h.h_redeem)
    router.add_get("/v1/participant/session", h.h_session)
    router.add_get("/v1/participant/events", h.h_events)
    router.add_post("/v1/participant/messages", h.h_messages)
    router.add_get("/v1/participant/files/{id}", h.h_file)
