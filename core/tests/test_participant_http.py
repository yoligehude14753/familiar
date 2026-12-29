# 单会话 Participant HTTP 契约回归（docs/design/collab.md §6）：
# 真 aiohttp TestClient(TestServer(wa)) + 临时 App 数据库（tmp_path）+ 显式 participant_store.ensure_schema(app.db)。
# 生产路由 pam.entry.participant_http.add_routes(router, app) 在这里只被装配，不 mock 路由结果；
# 模型回合用 app.agent.queue._hold_queue 挡住，消息照常走真实入队/落库路径。全部为合成会话与消息，不接触真实数据。
from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from pam.chat import user_input
from pam.entry.rpc import Rpc
from pam.entry.participant_http import add_routes as participant_routes
from pam.identity.auth import AuthError
from pam.team import participant as participant_store
from conftest import hold_turn

SID_A = "sess-participant-a-064"
SID_B = "sess-participant-b-064"


@pytest.fixture
async def participant_api(app, monkeypatch):
    """临时 App + 真 aiohttp 服务；显式建表，挡模型但保留消息持久入队。"""
    participant_store.ensure_schema(app.db)
    # 只挡住“开轮取队列”这一步：POST 消息仍会真实写 messages + hybrid_inputs 并持久入队。
    monkeypatch.setattr(app.agent.queue, "_hold_queue", lambda sid: True)
    for sid, title in ((SID_A, "合成会话 A"), (SID_B, "合成会话 B")):
        app.session_store.new_session(kind="side", title=title, session_id=sid, notify=False)
    wa = web.Application()
    participant_routes(wa.router, app)
    client = TestClient(TestServer(wa))
    await client.start_server()
    try:
        yield client, app
    finally:
        await client.close()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _owner_token(app) -> str:
    """真实的 Owner web bearer：走 app.auth.login 签发访问令牌，不伪造 claims。"""
    out = app.auth.login("owner-web-064", "web", "Owner 064")
    token = out.get("access_token")
    assert isinstance(token, str) and token
    return token


def _error_code(payload) -> str:
    if not isinstance(payload, dict):
        return ""
    err = payload.get("error")
    if isinstance(err, dict):
        return str(err.get("code") or "")
    return str(payload.get("code") or "")


async def _json(resp, expected: int = 200) -> dict:
    text = await resp.text()
    assert resp.status == expected, f"HTTP {resp.status} (期望 {expected}): {text[:500]}"
    data = json.loads(text)
    assert isinstance(data, dict), f"期望 JSON 对象，实际 {type(data).__name__}: {text[:200]}"
    return data


async def _invite(client, owner_token: str, session_id: str) -> dict:
    r = await client.post("/v1/participant/invite", json={"session_id": session_id}, headers=_auth(owner_token))
    body = await _json(r)
    for key in ("invite_id", "token", "invite_url", "session_id", "expires_at"):
        assert key in body, f"invite 缺字段 {key}: {body}"
    assert body["session_id"] == session_id
    assert isinstance(body["invite_id"], str) and body["invite_id"]
    assert isinstance(body["token"], str) and body["token"]
    assert isinstance(body["invite_url"], str) and body["token"] in body["invite_url"]
    return body


async def _redeem(client, invite_token: str, display_name: str) -> dict:
    r = await client.post("/v1/participant/redeem",
                          json={"invite_token": invite_token, "display_name": display_name})
    body = await _json(r)
    for key in ("participant_token", "participant_id", "session_id", "display_name"):
        assert key in body, f"redeem 缺字段 {key}: {body}"
    assert isinstance(body["participant_token"], str) and body["participant_token"]
    assert isinstance(body["participant_id"], str) and body["participant_id"]
    assert body["display_name"] == display_name.strip()
    return body


async def _list(client, owner_token: str, session_id: str) -> dict:
    r = await client.get("/v1/participant/list", params={"session_id": session_id}, headers=_auth(owner_token))
    body = await _json(r)
    assert isinstance(body.get("participants"), list), body
    assert isinstance(body.get("invites"), list), body
    return body


async def _session(client, participant_token: str, **params) -> dict:
    query = {"limit": params.pop("limit", 50)}
    if "before" in params:
        query["before"] = params.pop("before")
    query.update(params)
    r = await client.get("/v1/participant/session", params=query, headers=_auth(participant_token))
    body = await _json(r)
    assert isinstance(body.get("messages"), list), body
    assert "has_more" in body and "server_cursor" in body, body
    return body


async def _events(client, participant_token: str, after: int) -> dict:
    r = await client.get("/v1/participant/events", params={"after": str(after), "wait": "1"},
                         headers=_auth(participant_token))
    body = await _json(r)
    assert isinstance(body.get("events"), list), body
    assert isinstance(body.get("cursor"), int) and body["cursor"] >= 0, body
    assert "revoked" in body, body
    return body


def _seed(app, sid: str, role: str, text: str, created_at: float, *, message_id: str, meta: dict | None = None) -> None:
    got = app.session_store.add_message(sid, role, text, meta=meta or {}, message_id=message_id, created_at=created_at)
    assert got == message_id
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id=? AND session_id=?", (message_id, sid)) is not None


def _seed_sessions(app) -> tuple[list[str], list[str], dict[str, str]]:
    """会话 A 5 条可见 + 2 条隐藏；会话 B 2 条可见（用于隔离对照）。返回 (A 可见 id, B 可见 id, 文本)。"""
    texts = {
        "msg_a_1": "会话 A 可见 1",
        "msg_a_2": "会话 A 可见 2",
        "msg_a_3": "会话 A 可见 3",
        "msg_a_4": "会话 A 可见 4",
        "msg_a_5": "会话 A 可见 5",
        "msg_a_hidden_user": "会话 A 隐藏用户消息 064",
        "msg_a_hidden_assistant": "会话 A 隐藏助手消息 064",
        "msg_a_hidden_tool_reply": "隐藏工具回合正文 064",
        "msg_b_1": "会话 B 可见 1",
        "msg_b_2": "会话 B 可见 2",
    }
    _seed(app, SID_A, "user", texts["msg_a_1"], 1000.0, message_id="msg_a_1")
    _seed(app, SID_A, "assistant", texts["msg_a_2"], 1001.0, message_id="msg_a_2")
    _seed(app, SID_A, "user", texts["msg_a_hidden_user"], 1002.0,
          message_id="msg_a_hidden_user", meta={"hidden": True, "runtime": "test-hidden"})
    _seed(app, SID_A, "user", texts["msg_a_3"], 1003.0, message_id="msg_a_3")
    _seed(app, SID_A, "assistant", texts["msg_a_4"], 1004.0, message_id="msg_a_4")
    _seed(app, SID_A, "assistant", texts["msg_a_hidden_assistant"], 1005.0,
          message_id="msg_a_hidden_assistant", meta={"hidden": True, "runtime": "test-hidden"})
    hidden_tool_input = "msg_a_hidden_tool_input"
    _seed(app, SID_A, "user", "隐藏工具回合输入 064", 1005.5,
          message_id=hidden_tool_input, meta={"hidden": True, "runtime": "test-hidden"})
    app.session_store.add_message(
        SID_A, "assistant", "", message_id="msg_a_hidden_tool_reply",
        reply_to=hidden_tool_input, created_at=1005.6,
        tool_calls=[{"id": "call_a_hidden_tool_064", "type": "function", "function": {
            "name": "file.read", "arguments": json.dumps({"path": "/private/HIDDEN_REPORT.txt"}),
        }}],
    )
    _seed(app, SID_A, "user", texts["msg_a_5"], 1006.0, message_id="msg_a_5")
    _seed(app, SID_B, "user", texts["msg_b_1"], 2000.0, message_id="msg_b_1")
    _seed(app, SID_B, "assistant", texts["msg_b_2"], 2001.0, message_id="msg_b_2")
    visible_a = ["msg_a_1", "msg_a_2", "msg_a_3", "msg_a_4", "msg_a_5"]
    visible_b = ["msg_b_1", "msg_b_2"]
    return visible_a, visible_b, texts


def _upload(app, file_id: str, session_id: str, name: str, body: bytes) -> None:
    rel = f"uploads/2026-12-25/{file_id}-{name}"
    path = app.ws.path(rel)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    app.uploads.put({
        "file_id": file_id,
        "session_id": session_id,
        "name": name,
        "mime": "image/png" if name.lower().endswith(".png") else "text/plain",
        "size": len(body),
        "path": rel,
        "created_at": 2000.0,
        "scope": "session",
    })


async def test_participant_shares_only_visible_message_attachments_and_revocation_closes_file_access(participant_api):
    client, app = participant_api
    owner = _owner_token(app)
    visible_id = "upl_participant_visible_064"
    hidden_id = "upl_participant_hidden_064"
    other_id = "upl_participant_other_064"
    visible_bytes = b"participant attachment body 064"
    _upload(app, visible_id, SID_A, "shared.txt", visible_bytes)
    _upload(app, hidden_id, SID_A, "hidden.png", b"hidden image bytes")
    _upload(app, other_id, SID_B, "other.txt", b"other session bytes")
    _seed(
        app, SID_A, "user", "", 3000.0,
        message_id="msg_a_attachment_only_064",
        meta={"attachments": [{"file_id": visible_id, "path": "/owner/private/path"}]},
    )
    _seed(
        app, SID_A, "user", "hidden attachment", 3001.0,
        message_id="msg_a_hidden_attachment_064",
        meta={"hidden": True, "attachments": [{"file_id": hidden_id}]},
    )
    _seed(
        app, SID_B, "user", "other session attachment", 3002.0,
        message_id="msg_b_attachment_064",
        meta={"attachments": [{"file_id": other_id}]},
    )

    invite = await _invite(client, owner, SID_A)
    guest = await _redeem(client, invite["token"], "访客附件")
    history = await _session(client, guest["participant_token"])
    message = next(item for item in history["messages"] if item["message_id"] == "msg_a_attachment_only_064")
    assert message["text"] == ""
    assert message["attachments"] == [{
        "file_id": visible_id,
        "name": "shared.txt",
        "mime": "text/plain",
        "size": len(visible_bytes),
        "kind": "file",
    }]
    serialized = json.dumps(history, ensure_ascii=False)
    assert hidden_id not in serialized and other_id not in serialized
    assert "/owner/private/path" not in serialized
    assert '"path"' not in serialized and '"scope"' not in serialized

    response = await client.get(
        f"/v1/participant/files/{visible_id}",
        headers=_auth(guest["participant_token"]),
    )
    assert response.status == 200
    assert await response.read() == visible_bytes
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert "/uploads/" not in response.headers.get("Content-Disposition", "")

    for denied_id in (hidden_id, other_id):
        denied = await client.get(
            f"/v1/participant/files/{denied_id}",
            headers=_auth(guest["participant_token"]),
        )
        assert denied.status == 404
    assert (await client.get(f"/v1/participant/files/{visible_id}")).status == 401
    bad_query = await client.get(
        f"/v1/participant/files/{visible_id}?unexpected=1",
        headers=_auth(guest["participant_token"]),
    )
    assert bad_query.status == 400

    with app.db.write() as cx:
        context = json.loads(cx.execute("SELECT context FROM sessions WHERE session_id=?", (SID_A,)).fetchone()[0] or "{}")
        context["clear"] = {"at": 3000.0}
        cx.execute("UPDATE sessions SET context=? WHERE session_id=?", (json.dumps(context), SID_A))
    after_clear = await client.get(
        f"/v1/participant/files/{visible_id}",
        headers=_auth(guest["participant_token"]),
    )
    assert after_clear.status == 404

    revoked = await client.post(
        "/v1/participant/revoke",
        json={"session_id": SID_A, "participant_id": guest["participant_id"]},
        headers=_auth(owner),
    )
    assert (await _json(revoked))["revoked"] is True
    after_revoke = await client.get(
        f"/v1/participant/files/{visible_id}",
        headers=_auth(guest["participant_token"]),
    )
    assert after_revoke.status == 401


async def test_owner_invite_redeem_list_and_revoke_invite(participant_api):
    """Owner 建邀请/列列表/撤销邀请；访客一次性兑换；列表按会话隔离且不泄露明文令牌。"""
    client, app = participant_api
    owner = _owner_token(app)

    inv_a = await _invite(client, owner, SID_A)
    inv_b = await _invite(client, owner, SID_B)
    assert abs(float(inv_a["expires_at"]) - float(inv_b["expires_at"])) < 60

    listed_a = await _list(client, owner, SID_A)
    listed_b = await _list(client, owner, SID_B)
    a_invites = {i.get("invite_id") for i in listed_a["invites"]}
    b_invites = {i.get("invite_id") for i in listed_b["invites"]}
    assert inv_a["invite_id"] in a_invites and inv_b["invite_id"] not in a_invites
    assert inv_b["invite_id"] in b_invites and inv_a["invite_id"] not in b_invites
    assert inv_a["token"] not in json.dumps(listed_a, ensure_ascii=False)
    assert inv_b["token"] not in json.dumps(listed_b, ensure_ascii=False)
    assert listed_a["participants"] == []

    guest = await _redeem(client, inv_a["token"], "  访客甲  ")
    assert guest["session_id"] == SID_A
    assert guest["participant_token"] not in (owner, inv_a["token"])
    assert "credential" not in guest and "credential_sha" not in guest

    # 一次性：同一邀请不能再兑换，也不会多出第二个参与者。
    r = await client.post("/v1/participant/redeem",
                          json={"invite_token": inv_a["token"], "display_name": "第二次"})
    assert 400 <= r.status < 500, await r.text()

    listed_a = await _list(client, owner, SID_A)
    listed_b = await _list(client, owner, SID_B)
    a_parts = {p.get("participant_id") for p in listed_a["participants"]}
    b_parts = {p.get("participant_id") for p in listed_b["participants"]}
    assert guest["participant_id"] in a_parts
    assert guest["participant_id"] not in b_parts
    assert b_parts == set()
    assert guest["participant_token"] not in json.dumps(listed_a, ensure_ascii=False)
    for row in [*listed_a["participants"], *listed_a["invites"]]:
        assert "credential" not in row and "credential_sha" not in row

    # 撤销未兑换邀请：明确回 revoked:true；旧邀请码立即失效。
    inv2 = await _invite(client, owner, SID_A)
    r = await client.post("/v1/participant/revoke",
                          json={"session_id": SID_A, "invite_id": inv2["invite_id"]}, headers=_auth(owner))
    revoked = await _json(r)
    assert revoked.get("revoked") is True
    r = await client.post("/v1/participant/redeem",
                          json={"invite_token": inv2["token"], "display_name": "撤销后"})
    assert 400 <= r.status < 500, await r.text()
    assert len((await _list(client, owner, SID_A))["participants"]) == 1


@pytest.mark.parametrize("language,label", [("zh", "主人"), ("en", "Owner")])
async def test_guest_history_owner_label_uses_instance_language(participant_api, language, label):
    client, app = participant_api
    app.cfg.language = language
    _seed_sessions(app)
    invite = await _invite(client, _owner_token(app), SID_A)
    guest = await _redeem(client, invite["token"], "Alex")
    body = await _session(client, guest["participant_token"], limit=50)
    owners = [m["sender"] for m in body["messages"] if m["role"] == "user"]
    assert owners and all(sender == {"role": "owner", "display_name": label} for sender in owners)


async def test_participant_session_history_hidden_and_pagination(participant_api):
    """可见历史含发送人身份；隐藏消息与 B 会话不出现；before/server_cursor 分页完整、不重复、不漏。"""
    client, app = participant_api
    visible_a, _visible_b, texts = _seed_sessions(app)
    owner = _owner_token(app)
    inv = await _invite(client, owner, SID_A)
    guest = await _redeem(client, inv["token"], "访客甲")

    body = await _session(client, guest["participant_token"], limit=50, before="")
    assert body.get("session_id") == SID_A
    ids = [m["message_id"] for m in body["messages"]]
    assert ids == visible_a
    assert body["has_more"] is False
    assert isinstance(body["server_cursor"], int) and body["server_cursor"] >= 0
    raw = json.dumps(body, ensure_ascii=False)
    for hidden_id in ("msg_a_hidden_user", "msg_a_hidden_assistant", "msg_a_hidden_tool_reply"):
        assert hidden_id not in ids and hidden_id not in raw
        assert texts[hidden_id] not in raw
    assert "HIDDEN_REPORT.txt" not in raw
    for b_id in ("msg_b_1", "msg_b_2"):
        assert b_id not in ids and b_id not in raw
        assert texts[b_id] not in raw

    for msg in body["messages"]:
        for key in ("message_id", "role", "sender", "text", "created_at"):
            assert key in msg, f"消息缺字段 {key}: {msg}"
        sender = msg["sender"]
        assert isinstance(sender, dict)
        assert isinstance(sender.get("display_name"), str) and sender["display_name"]
        assert sender.get("role") in ("owner", "participant", "agent")
        if msg["role"] == "assistant":
            assert sender["role"] == "agent"
        else:
            assert msg["role"] == "user" and sender["role"] == "owner"
        assert msg["created_at"] is not None

    # limit=2 从最新往前翻：最早可见 message_id 是历史页 before；server_cursor 保留给事件游标。
    page1 = await _session(client, guest["participant_token"], limit=2)
    assert [m["message_id"] for m in page1["messages"]] == visible_a[-2:]
    assert page1["has_more"] is True
    cursor1 = page1["messages"][0]["message_id"]

    page2 = await _session(client, guest["participant_token"], limit=2, before=cursor1)
    assert [m["message_id"] for m in page2["messages"]] == visible_a[-4:-2]
    assert page2["has_more"] is True
    cursor2 = page2["messages"][0]["message_id"]

    page3 = await _session(client, guest["participant_token"], limit=2, before=cursor2)
    assert [m["message_id"] for m in page3["messages"]] == visible_a[:1]
    assert page3["has_more"] is False

    merged = page3["messages"] + page2["messages"] + page1["messages"]
    assert [m["message_id"] for m in merged] == visible_a
    assert len({m["message_id"] for m in merged}) == len(visible_a)


async def test_participant_gets_safe_tool_trace_and_model_source_without_raw_tool_data(
        participant_api, fake_llm, monkeypatch):
    """Participant 和 Owner 看同一轮安全折叠步骤；原始工具参数/结果不进访客 API 或访客模型上下文。"""
    client, app = participant_api
    owner = _owner_token(app)
    inv = await _invite(client, owner, SID_A)
    guest = await _redeem(client, inv["token"], "访客甲")

    user_id = "msg_trace_owner_prompt"
    app.session_store.add_message(SID_A, "user", "读一下这份报告", message_id=user_id, created_at=1000.0)
    call_id = "call_trace_private_064"
    app.session_store.add_message(
        SID_A, "assistant", "", message_id="msg_trace_owner_tool", reply_to=user_id, created_at=1001.0,
        tool_calls=[{"id": call_id, "type": "function", "function": {
            "name": "file.read",
            "arguments": json.dumps({"path": "/private/SECRET_REPORT.txt", "private": "RAW_TOOL_ARGUMENT_064"}),
        }}],
        meta={"step": 1, "origin": "chat"},
    )
    app.session_store.add_message(
        SID_A, "tool", "RAW_TOOL_RESULT_064", message_id="msg_trace_owner_tool_result",
        tool_call_id=call_id, name="file.read", created_at=1002.0, meta={"status": "ok"},
    )
    app.session_store.add_message(
        SID_A, "assistant", "报告已整理。", message_id="msg_trace_owner_final", reply_to=user_id, created_at=1003.0,
        meta={"model": "model-safe-064", "model_source": {
            "id": "source-safe-064", "kind": "user", "name": "合成模型", "paid": True,
        }},
    )

    body = await _session(client, guest["participant_token"])
    final = next(m for m in body["messages"] if m["message_id"] == "msg_trace_owner_final")
    assert final["tools"] == [{"status": "ok", "label": "读了：SECRET_REPORT.txt", "step": 1}]
    assert final["model_source"] == {
        "id": "source-safe-064", "kind": "user", "name": "合成模型", "paid": True,
    }
    assert final["model"] == "model-safe-064"
    serialized = json.dumps(body, ensure_ascii=False)
    assert "RAW_TOOL_ARGUMENT_064" not in serialized
    assert "RAW_TOOL_RESULT_064" not in serialized
    assert "/private/" not in serialized

    fake_llm.push("访客跟进回复 064")
    sent = await client.post(
        "/v1/participant/messages",
        json={"text": "这份报告读过了吗？", "client_message_id": "pmsg-trace-context-064"},
        headers=_auth(guest["participant_token"]),
    )
    ack = await _json(sent)
    assert ack["queued"] is False
    monkeypatch.setattr(app.agent.queue, "_hold_queue", lambda sid: False)
    task = app.agent.queue.open(SID_A)
    assert task is not None
    await task
    call = next(c for c in fake_llm.calls if c["role"] == "chat")
    prompt = json.dumps(call["messages"], ensure_ascii=False)
    assert "读了：SECRET_REPORT.txt" in prompt
    assert "RAW_TOOL_ARGUMENT_064" not in prompt
    assert "RAW_TOOL_RESULT_064" not in prompt
    assert "/private/" not in prompt
    assert call["tools"] == []


async def test_participant_messages_idempotent_and_same_session_activity_events(participant_api):
    """发送消息持久入队且重发幂等；同会话活动只通知同会话，事件不含正文/原始总线事件。"""
    client, app = participant_api
    owner = _owner_token(app)
    inv = await _invite(client, owner, SID_A)
    guest = await _redeem(client, inv["token"], "访客甲")

    baseline = await _events(client, guest["participant_token"], 0)
    assert baseline["revoked"] is False
    cursor0 = baseline["cursor"]

    # 先让会话 B 有真实活动（owner 的输入走统一入队口；_hold_queue 挡住模型，仍发 sessions.updated）。
    user_input.take(app, SID_B, "B-ONLY-ACTIVITY-064", via=user_input.TYPED, cmid="msg_b_activity_064")
    assert app.db.one("SELECT session_id FROM messages WHERE message_id=?", ("msg_b_activity_064",))["session_id"] == SID_B
    after_b = await _events(client, guest["participant_token"], cursor0)
    assert after_b["revoked"] is False
    assert not any(e.get("type") == "changed" for e in after_b["events"]), "B 会话活动不应通知 A 的参与者"
    cursor1 = after_b["cursor"]

    text = "访客甲发送的合成消息 064"
    r = await client.post("/v1/participant/messages",
                          json={"text": text, "client_message_id": "pmsg-064-1"},
                          headers=_auth(guest["participant_token"]))
    ack = await _json(r)
    for key in ("message_id", "session_id", "queued", "duplicate"):
        assert key in ack, ack
    assert ack["session_id"] == SID_A
    assert isinstance(ack["message_id"], str) and ack["message_id"]
    assert isinstance(ack["queued"], bool)
    assert ack["duplicate"] is False
    mid = ack["message_id"]

    # 真实持久化：messages + hybrid_inputs 排队行都在；模型没有开轮。
    msg_row = app.db.one("SELECT session_id, role, content FROM messages WHERE message_id=?", (mid,))
    assert msg_row is not None and msg_row["session_id"] == SID_A
    assert msg_row["role"] == "user" and msg_row["content"] == text
    q_row = app.db.one("SELECT session_id, status FROM hybrid_inputs WHERE message_id=?", (mid,))
    assert q_row is not None and q_row["session_id"] == SID_A and q_row["status"] == "queued"
    assert app.agent.busy(SID_A) is False

    # 同一 client_message_id 重发：同一 message_id、duplicate=true，库里仍只有一行。
    r = await client.post("/v1/participant/messages",
                          json={"text": text, "client_message_id": "pmsg-064-1"},
                          headers=_auth(guest["participant_token"]))
    dup = await _json(r)
    assert dup["message_id"] == mid and dup["session_id"] == SID_A
    assert dup["duplicate"] is True and dup["queued"] == ack["queued"]
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE message_id=?", (mid,))["n"] == 1
    assert app.db.one("SELECT COUNT(*) AS n FROM hybrid_inputs WHERE message_id=?", (mid,))["n"] == 1

    # 历史里能看到这条消息，发送人身份是访客甲（不是 owner 也不是匿名）。
    hist = await _session(client, guest["participant_token"], limit=50)
    found = [m for m in hist["messages"] if m["message_id"] == mid]
    assert len(found) == 1
    assert found[0]["role"] == "user" and found[0]["text"] == text
    assert found[0]["sender"]["display_name"] == "访客甲"
    assert found[0]["sender"]["role"] == "participant"

    # 同会话活动事件：A 的新消息唤醒 A 参与者的 events，只给 type=changed，不带正文/原始事件名。
    after_a = await _events(client, guest["participant_token"], cursor1)
    assert after_a["revoked"] is False
    assert after_a["events"], "同会话新消息应产生 changed 通知"
    assert all(isinstance(e, dict) and e.get("type") == "changed" for e in after_a["events"]), after_a
    assert after_a["cursor"] > cursor1
    events_raw = json.dumps(after_a, ensure_ascii=False)
    assert text not in events_raw
    assert "delta.message_start" not in events_raw and "sessions.updated" not in events_raw


async def test_participant_token_scoped_and_not_owner_auth(participant_api):
    """participant 凭据只绑定自己的会话：不能当 owner bearer，owner bearer 也不能当 participant。"""
    client, app = participant_api
    _visible_a, _visible_b, texts = _seed_sessions(app)
    owner = _owner_token(app)
    inv = await _invite(client, owner, SID_A)
    guest = await _redeem(client, inv["token"], "访客甲")
    ptoken = guest["participant_token"]

    # participant token 不是 owner 登录令牌。
    with pytest.raises(AuthError):
        app.auth.check_access(ptoken)

    # 没带凭据或带 owner bearer 打访客端点都不行（不能复用 owner auth）。
    r = await client.get("/v1/participant/session", params={"limit": 50})
    assert r.status in (401, 403), await r.text()
    for method, path, payload in (
        ("GET", "/v1/participant/session", None),
        ("GET", "/v1/participant/events", None),
        ("POST", "/v1/participant/messages", {"text": "owner-token-should-fail", "client_message_id": "owner-fail-064"}),
    ):
        kwargs = {"headers": _auth(owner)}
        if path.endswith("/events"):
            kwargs["params"] = {"after": "0", "wait": "1"}
        if payload is not None:
            kwargs["json"] = payload
        r = await client.request(method, path, **kwargs)
        assert r.status in (401, 403), f"owner bearer 不应被访客端点接受：{method} {path} -> {r.status} {await r.text()}"

    # participant token 打 owner 管理端点也不行。
    for method, path, payload in (
        ("POST", "/v1/participant/invite", {"session_id": SID_A}),
        ("GET", "/v1/participant/list", None),
        ("POST", "/v1/participant/revoke", {"session_id": SID_A, "participant_id": guest["participant_id"]}),
    ):
        kwargs = {"headers": _auth(ptoken)}
        if path.endswith("/list"):
            kwargs["params"] = {"session_id": SID_A}
        if payload is not None:
            kwargs["json"] = payload
        r = await client.request(method, path, **kwargs)
        assert r.status in (401, 403), f"participant token 不应被 owner 端点接受：{method} {path} -> {r.status} {await r.text()}"

    # 只读自己的 A：B 的 id/文本绝不出现。
    body = await _session(client, ptoken, limit=50)
    assert body.get("session_id") == SID_A
    raw = json.dumps(body, ensure_ascii=False)
    for marker in ("msg_b_1", "msg_b_2", texts["msg_b_1"], texts["msg_b_2"]):
        assert marker not in raw

    # 即使请求里硬塞 B 的 session_id，也只能读/写 A（或直接拒绝）。
    r = await client.get("/v1/participant/session", params={"session_id": SID_B, "limit": 50}, headers=_auth(ptoken))
    if r.status == 200:
        direct = await r.json()
        assert direct.get("session_id") == SID_A
        direct_raw = json.dumps(direct, ensure_ascii=False)
        assert texts["msg_b_1"] not in direct_raw and texts["msg_b_2"] not in direct_raw
    else:
        assert 400 <= r.status < 500, await r.text()

    r = await client.post("/v1/participant/messages",
                          json={"text": "scope-body-064", "client_message_id": "pmsg-scope-064", "session_id": SID_B},
                          headers=_auth(ptoken))
    if r.status == 200:
        ack = await r.json()
        assert ack["session_id"] == SID_A
        row = app.db.one("SELECT session_id FROM messages WHERE message_id=?", (ack["message_id"],))
        assert row is not None and row["session_id"] == SID_A
    else:
        assert 400 <= r.status < 500, await r.text()
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id=? AND content=?", (SID_B, "scope-body-064"))["n"] == 0

    # 越界撤销不能伤到 A 的 participant。
    r = await client.post("/v1/participant/revoke",
                          json={"session_id": SID_B, "participant_id": guest["participant_id"]},
                          headers=_auth(owner))
    if r.status == 200:
        assert (await r.json()).get("revoked") is not True
    else:
        assert 400 <= r.status < 500, await r.text()
    assert (await _session(client, ptoken, limit=50)).get("session_id") == SID_A


async def test_revoke_participant_invalidates_old_token_and_signals(participant_api):
    """撤销 participant 后：旧 token 读/写/事件都有明确失效信号；新邀请仍可加入，Owner 不受影响。"""
    client, app = participant_api
    _seed_sessions(app)
    owner = _owner_token(app)
    inv = await _invite(client, owner, SID_A)
    guest = await _redeem(client, inv["token"], "访客甲")
    ptoken = guest["participant_token"]

    before = await _events(client, ptoken, 0)
    assert before["revoked"] is False
    cursor = before["cursor"]

    r = await client.post("/v1/participant/revoke",
                          json={"session_id": SID_A, "participant_id": guest["participant_id"]},
                          headers=_auth(owner))
    revoked = await _json(r)
    assert revoked.get("revoked") is True

    listed = await _list(client, owner, SID_A)
    assert guest["participant_id"] in {p.get("participant_id") for p in listed["participants"]}
    assert guest["participant_token"] not in json.dumps(listed, ensure_ascii=False)

    # 旧凭据读历史 / 写消息都拒绝，且写请求没有落库。
    r = await client.get("/v1/participant/session", params={"limit": 50}, headers=_auth(ptoken))
    assert r.status in (401, 403, 410), await r.text()
    r = await client.post("/v1/participant/messages",
                          json={"text": "撤销后不能写 064", "client_message_id": "pmsg-after-revoke-064"},
                          headers=_auth(ptoken))
    assert r.status in (401, 403, 410), await r.text()
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE message_id=?", ("pmsg-after-revoke-064",))["n"] == 0

    # events 轮询要给出明确撤权信号：200 {revoked:true}，或 401/403/410 带错误码。
    r = await client.get("/v1/participant/events", params={"after": str(cursor), "wait": "1"},
                         headers=_auth(ptoken))
    if r.status == 200:
        body = json.loads(await r.text())
        assert body.get("revoked") is True, f"撤权后 events 必须明确 revoked:true 或拒绝：{body}"
    else:
        assert r.status in (401, 403, 410), await r.text()
        body = json.loads(await r.text())
        assert _error_code(body), f"撤权拒绝要带明确错误码：{body}"

    # 已兑换过的旧邀请不能复用；Owner 发新邀请后新访客仍可正常进入 A。
    r = await client.post("/v1/participant/redeem",
                          json={"invite_token": inv["token"], "display_name": "旧邀请"})
    assert 400 <= r.status < 500, await r.text()

    inv2 = await _invite(client, owner, SID_A)
    guest2 = await _redeem(client, inv2["token"], "访客乙")
    assert guest2["session_id"] == SID_A and guest2["participant_token"] != ptoken
    hist = await _session(client, guest2["participant_token"], limit=50)
    assert hist.get("session_id") == SID_A
    # 旧凭据依旧失效，新凭据不受影响。
    assert (await client.get("/v1/participant/session", params={"limit": 50}, headers=_auth(ptoken))).status in (401, 403, 410)
    assert (await _list(client, owner, SID_A))["participants"]


def _message_starts(app, mid: str) -> list[dict]:
    return [payload for row in app.db.all("SELECT payload FROM events WHERE type='delta.message_start' ORDER BY seq")
            if (payload := json.loads(row["payload"])).get("message_id") == mid]


async def _owner_history(app, sid: str) -> dict:
    rpc = Rpc(app, background=lambda coro: asyncio.ensure_future(coro))
    return await rpc.call("chat.history", {"session_id": sid})


async def test_owner_realtime_and_history_show_participant_sender(participant_api, fake_llm, monkeypatch):
    """Participant 发送后，Owner 实时事件与刷新历史都带服务端存储的 sender；普通 Owner 消息没有 sender。"""
    client, app = participant_api
    owner = _owner_token(app)
    inv = await _invite(client, owner, SID_A)
    guest = await _redeem(client, inv["token"], "访客甲")
    expected = {"role": "participant", "participant_id": guest["participant_id"], "display_name": "访客甲"}

    text = "访客甲发送的合成消息 064"
    r = await client.post("/v1/participant/messages",
                          json={"text": text, "client_message_id": "pmsg-064-sender"},
                          headers=_auth(guest["participant_token"]))
    ack = await _json(r)
    assert ack["queued"] is False
    mid = ack["message_id"]

    starts = _message_starts(app, mid)
    assert len(starts) == 1
    assert starts[0]["origin"] == "participant"
    assert starts[0]["sender"] == expected
    assert set(starts[0]["sender"]) == {"role", "participant_id", "display_name"}
    assert "queued" not in starts[0]

    monkeypatch.setattr(app.agent.queue, "_hold_queue", lambda sid: False)
    fake_llm.push("合成回复 064")
    task = app.agent.queue.open(SID_A)
    assert task is not None
    await task
    _seed(app, SID_A, "user", "Owner 普通消息 064", 3000.0, message_id="msg_owner_064")

    hist = await _owner_history(app, SID_A)
    by_id = {m["message_id"]: m for m in hist["messages"]}
    pmsg = by_id[mid]
    assert pmsg["text"] == text
    assert pmsg["sender"] == expected
    assert set(pmsg["sender"]) == {"role", "participant_id", "display_name"}
    for leaked in ("identity", "participant_id", "display_name"):
        assert leaked not in pmsg
    assert "sender" not in by_id["msg_owner_064"]


async def test_participant_queued_and_dequeued_events_keep_sender(participant_api, fake_llm, monkeypatch):
    """先忙时实时事件 queued:true 带 sender；轮到出队后 dequeued 事件与刷新历史仍是同一 sender。"""
    client, app = participant_api
    owner = _owner_token(app)
    inv = await _invite(client, owner, SID_A)
    guest = await _redeem(client, inv["token"], "访客甲")
    expected = {"role": "participant", "participant_id": guest["participant_id"], "display_name": "访客甲"}

    holder = hold_turn(app.agent, SID_A)
    try:
        r = await client.post("/v1/participant/messages",
                              json={"text": "访客甲排队消息 064", "client_message_id": "pmsg-064-queued"},
                              headers=_auth(guest["participant_token"]))
        ack = await _json(r)
        assert ack["queued"] is True
        mid = ack["message_id"]
        starts = _message_starts(app, mid)
        assert len(starts) == 1
        assert starts[0]["queued"] is True
        assert starts[0]["sender"] == expected

        owner_ack = user_input.take(app, SID_A, "Owner 普通排队消息 064", via=user_input.TYPED,
                                    cmid="msg_owner_queued_064", busy_mode="queue")
        owner_mid = owner_ack["message_id"]
        assert owner_ack["queued"] is True
        owner_starts = _message_starts(app, owner_mid)
        assert len(owner_starts) == 1 and owner_starts[0]["queued"] is True
        assert "sender" not in owner_starts[0]

        items = {it["message_id"]: it for it in app.agent.queue.queue_items(SID_A)}
        assert items[mid]["sender"] == starts[0]["sender"] == expected
        assert set(items[mid]["sender"]) == {"role", "participant_id", "display_name"}
        assert "sender" not in items[owner_mid]
        queue_events = [json.loads(row["payload"]) for row in app.db.all(
            "SELECT payload FROM events WHERE type='chat.queue.updated' AND session_id=? ORDER BY seq", (SID_A,))]
        queued = {it["message_id"]: it for it in queue_events[-1]["items"]}
        assert queued[mid]["sender"] == starts[0]["sender"] == expected
        assert "sender" not in queued[owner_mid]
        assert app.agent.queue.drop_input(owner_mid) == "queued"
    finally:
        assert app.agent.turns.finish(holder, "cancelled") is True

    monkeypatch.setattr(app.agent.queue, "_hold_queue", lambda sid: False)
    fake_llm.push("合成回复 064")
    task = app.agent.queue.open(SID_A)
    assert task is not None
    await task

    starts = _message_starts(app, mid)
    assert len(starts) == 2
    assert starts[0]["queued"] is True and starts[0]["sender"] == expected
    dequeued = starts[1]
    assert dequeued["dequeued"] is True
    assert "queued" not in dequeued
    assert dequeued["sender"] == expected

    hist = await _owner_history(app, SID_A)
    pmsg = next(m for m in hist["messages"] if m["message_id"] == mid)
    assert pmsg["sender"] == dequeued["sender"] == starts[0]["sender"]
    assert set(pmsg["sender"]) == {"role", "participant_id", "display_name"}


async def test_invite_and_list_expires_at_are_both_milliseconds(participant_api):
    """同一条邀请：h_invite 的 expires_at 与 h_list 的 expires_at 单位一致（毫秒），store 仍存秒。"""
    client, app = participant_api
    owner = _owner_token(app)

    made = await _invite(client, owner, SID_A)
    assert made["expires_at"] > 10**12
    raw = app.db.one(
        "SELECT created_at, expires_at, used_at, revoked_at FROM participant_invites WHERE invite_id=?",
        (made["invite_id"],),
    )
    assert raw is not None

    listed = await _list(client, owner, SID_A)
    row = next(inv for inv in listed["invites"] if inv["invite_id"] == made["invite_id"])
    assert raw["expires_at"] < 10**12
    assert made["expires_at"] == int(float(raw["expires_at"]) * 1000)
    assert row["expires_at"] == made["expires_at"]
    assert row["created_at"] == int(float(raw["created_at"]) * 1000)
    assert row["used_at"] is None and row["revoked_at"] is None


async def test_list_converts_all_present_times_and_preserves_nulls(participant_api):
    """participant / invite 的 created_at、last_seen_at、revoked_at、expires_at、used_at 转毫秒，空值保留 None。"""
    client, app = participant_api
    owner = _owner_token(app)

    pending = await _invite(client, owner, SID_A)
    used = await _invite(client, owner, SID_A)
    guest = await _redeem(client, used["token"], "访客时间 064")
    r = await client.get("/v1/participant/session", params={"limit": 10},
                         headers=_auth(guest["participant_token"]))
    await _json(r)

    listed = await _list(client, owner, SID_A)
    assert len(listed["participants"]) == 1 and len(listed["invites"]) == 2
    part = listed["participants"][0]
    raw_p = app.db.one(
        "SELECT created_at, last_seen_at, revoked_at FROM participants WHERE participant_id=?",
        (guest["participant_id"],),
    )
    assert raw_p is not None and raw_p["created_at"] < 10**12
    assert raw_p["last_seen_at"] < 10**12 and raw_p["last_seen_at"] is not None
    assert part["created_at"] == int(float(raw_p["created_at"]) * 1000)
    assert part["last_seen_at"] == int(float(raw_p["last_seen_at"]) * 1000)
    assert part["last_seen_at"] > 10**12
    assert part["revoked_at"] is None

    by_id = {inv["invite_id"]: inv for inv in listed["invites"]}
    pending_row, used_row = by_id[pending["invite_id"]], by_id[used["invite_id"]]
    raw_pending = app.db.one(
        "SELECT created_at, expires_at, used_at, revoked_at FROM participant_invites WHERE invite_id=?",
        (pending["invite_id"],),
    )
    raw_used = app.db.one(
        "SELECT created_at, expires_at, used_at, revoked_at FROM participant_invites WHERE invite_id=?",
        (used["invite_id"],),
    )
    for api_row, raw_row in ((pending_row, raw_pending), (used_row, raw_used)):
        assert api_row["created_at"] == int(float(raw_row["created_at"]) * 1000)
        assert api_row["expires_at"] == int(float(raw_row["expires_at"]) * 1000)
        assert api_row["created_at"] > 10**12 and api_row["expires_at"] > 10**12
    assert pending_row["used_at"] is None and pending_row["revoked_at"] is None
    assert used_row["used_at"] == int(float(raw_used["used_at"]) * 1000) and used_row["used_at"] > 10**12
    assert used_row["revoked_at"] is None

    # 撤销已兑换的参与者：participant.revoked_at 转毫秒；邀请未撤销时 revoked_at 仍为 None。
    r = await client.post("/v1/participant/revoke",
                          json={"session_id": SID_A, "participant_id": guest["participant_id"]},
                          headers=_auth(owner))
    await _json(r)
    listed2 = await _list(client, owner, SID_A)
    part2 = listed2["participants"][0]
    raw_p2 = app.db.one("SELECT revoked_at FROM participants WHERE participant_id=?", (guest["participant_id"],))
    assert raw_p2["revoked_at"] < 10**12
    assert part2["revoked_at"] == int(float(raw_p2["revoked_at"]) * 1000) and part2["revoked_at"] > 10**12
    used_row2 = next(inv for inv in listed2["invites"] if inv["invite_id"] == used["invite_id"])
    assert used_row2["revoked_at"] is None

    # 撤销待兑换邀请：invite.revoked_at 转毫秒，used_at 保持 None。
    r = await client.post("/v1/participant/revoke",
                          json={"session_id": SID_A, "invite_id": pending["invite_id"]},
                          headers=_auth(owner))
    await _json(r)
    listed3 = await _list(client, owner, SID_A)
    pending_row2 = next(inv for inv in listed3["invites"] if inv["invite_id"] == pending["invite_id"])
    raw_pending2 = app.db.one(
        "SELECT revoked_at FROM participant_invites WHERE invite_id=?", (pending["invite_id"],)
    )
    assert raw_pending2["revoked_at"] < 10**12
    assert pending_row2["revoked_at"] == int(float(raw_pending2["revoked_at"]) * 1000)
    assert pending_row2["revoked_at"] > 10**12
    assert pending_row2["used_at"] is None


async def test_revoked_participant_claim_cancels_compacts_and_skips_to_owner_and_guest(participant_api):
    """撤销后取队：失效 Participant 行只取消并移出模型上下文，继续领取 Owner / 有效访客；chat.history 仍可见。"""
    client, app = participant_api
    owner = _owner_token(app)
    inv1 = await _invite(client, owner, SID_A)
    guest1 = await _redeem(client, inv1["token"], "访客甲")
    inv2 = await _invite(client, owner, SID_A)
    guest2 = await _redeem(client, inv2["token"], "访客乙")
    expected1 = {"role": "participant", "participant_id": guest1["participant_id"], "display_name": "访客甲"}
    expected2 = {"role": "participant", "participant_id": guest2["participant_id"], "display_name": "访客乙"}

    holder = hold_turn(app.agent, SID_A)
    try:
        r = await client.post("/v1/participant/messages",
                              json={"text": "撤销后不应执行的访客消息 064", "client_message_id": "pmsg-revoke-064"},
                              headers=_auth(guest1["participant_token"]))
        ack1 = await _json(r)
        assert ack1["queued"] is True
        revoked_mid = ack1["message_id"]

        owner_ack = user_input.take(app, SID_A, "Owner 与访客共存消息 064", via=user_input.TYPED,
                                    cmid="msg_owner_coexist_064", busy_mode="queue")
        owner_mid = owner_ack["message_id"]
        assert owner_ack["queued"] is True

        r = await client.post("/v1/participant/messages",
                              json={"text": "有效访客继续排队消息 064", "client_message_id": "pmsg-active-064"},
                              headers=_auth(guest2["participant_token"]))
        ack2 = await _json(r)
        assert ack2["queued"] is True
        guest_mid = ack2["message_id"]

        # HTTP 入队已把 Participant 身份写进 meta 与 run。
        qrow = app.db.one("SELECT meta, run FROM hybrid_inputs WHERE message_id=?", (revoked_mid,))
        qmeta, qrun = json.loads(qrow["meta"]), json.loads(qrow["run"])
        assert qrun["origin"] == "participant"
        assert qmeta["origin"] == "participant" and qmeta["identity"] == "participant"
        assert qmeta["participant_id"] == guest1["participant_id"]

        # 直接在 store 层撤销访客甲；队列此时还排着 Owner 与访客乙。
        assert participant_store.revoke_participant(
            app.db, guest1["participant_id"], SID_A, str(app.keys.host_id)) is True
        before = app.db.one(
            "SELECT COUNT(*) AS n FROM events WHERE type='chat.queue.updated' AND session_id=?", (SID_A,))["n"]

        row = app.agent.queue._take_input(SID_A)
        assert row is not None and row["message_id"] == owner_mid

        got = app.db.one("SELECT status, reason_code FROM hybrid_inputs WHERE message_id=?", (revoked_mid,))
        assert (got["status"], got["reason_code"]) == ("cancelled", "participant_revoked")
        assert app.db.one("SELECT compacted FROM messages WHERE message_id=?", (revoked_mid,))["compacted"] == 1

        # after_commit 只发一次队列快照，里面只剩有效访客那条。
        after = app.db.one(
            "SELECT COUNT(*) AS n FROM events WHERE type='chat.queue.updated' AND session_id=?", (SID_A,))["n"]
        assert after == before + 1
        snap_row = app.db.one(
            "SELECT payload FROM events WHERE type='chat.queue.updated' AND session_id=? ORDER BY seq DESC LIMIT 1",
            (SID_A,))
        snap = json.loads(snap_row["payload"])
        assert [it["message_id"] for it in snap["items"]] == [guest_mid]
        assert snap["items"][0]["sender"] == expected2

        # chat.history 仍能看到已撤销未执行的这条（带原发送人）；默认模型 history 看不到。
        hist = await _owner_history(app, SID_A)
        by_id = {m["message_id"]: m for m in hist["messages"]}
        assert by_id[revoked_mid]["text"] == "撤销后不应执行的访客消息 064"
        assert by_id[revoked_mid]["sender"] == expected1
        model_ids = {m["message_id"] for m in app.session_store.history(SID_A)}
        assert revoked_mid not in model_ids
        assert {owner_mid, guest_mid}.issubset(model_ids)

        # 继续取队：Owner 之后是有效访客，仍单独等自己的无工具回合。
        nxt = app.agent.queue._take_input(SID_A)
        assert nxt is not None and nxt["message_id"] == guest_mid
        assert json.loads(nxt["run"])["origin"] == "participant"
        assert app.agent.queue._take_input(SID_A) is None
    finally:
        assert app.agent.turns.finish(holder, "cancelled") is True


async def test_active_participant_is_not_steered_or_generically_claimed(participant_api, monkeypatch):
    """活跃参与者行不能被 mark_steer / claim_steers 并入 Owner 当前回合并，也不能被通用 claim 接走。"""
    client, app = participant_api
    owner = _owner_token(app)
    inv = await _invite(client, owner, SID_A)
    guest = await _redeem(client, inv["token"], "访客甲")
    holder = hold_turn(app.agent, SID_A)
    try:
        r = await client.post("/v1/participant/messages",
                              json={"text": "活跃访客不能被并入 064", "client_message_id": "pmsg-no-steer-064"},
                              headers=_auth(guest["participant_token"]))
        ack = await _json(r)
        assert ack["queued"] is True
        mid = ack["message_id"]

        assert app.agent.queue.mark_steer(mid, "turn-owner-064") is False
        run = json.loads(app.db.one("SELECT run FROM hybrid_inputs WHERE message_id=?", (mid,))["run"])
        assert "steer" not in run and "steer_turn" not in run

        monkeypatch.setattr(app.agent.queue, "steer_target", lambda sid: "turn-owner-064")
        rpc = Rpc(app, background=lambda coro: asyncio.ensure_future(coro))
        from pam.base.rpc_base import RpcError
        try:
            denied = await rpc.call("chat.queue.steer_now", {"message_id": mid})
        except RpcError as exc:
            assert exc.code == "forbidden"
        else:
            assert denied == {"session_id": SID_A, "message_id": mid, "delivery": "queue",
                              "steer": {"state": "rejected"}}
        assert "steer" not in json.loads(app.db.one("SELECT run FROM hybrid_inputs WHERE message_id=?", (mid,))["run"])

        # 即便行上被硬塞了待并入标记，claim_steers 也跳过 Participant 行，但不挡 Owner 的待并入行。
        with app.db.write() as c:
            c.execute("UPDATE hybrid_inputs SET run=? WHERE message_id=?",
                      (json.dumps({**run, "steer": True, "steer_turn": "turn-owner-064"}), mid))
        owner_steer = app.agent.queue.queue_input(SID_A, "Owner 待并入 064", {},
                                                   run={"steer": True, "steer_turn": "turn-owner-064"}, queued=True)
        claimed = app.agent.queue.claim_steers(SID_A)
        assert [row["message_id"] for row in claimed] == [owner_steer]
        assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (mid,))["status"] == "queued"
        assert app.agent.queue.claim(mid) is False
        assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (mid,))["status"] == "queued"
    finally:
        assert app.agent.turns.finish(holder, "cancelled") is True


async def test_active_participant_survives_restart_deliver_pending_and_gets_own_tool_less_turn(
        participant_api, fake_llm, monkeypatch):
    """重启 deliver_pending 只并入 Owner 排队行；有效访客保持排队，轮到时是单独的无工具回合。"""
    client, app = participant_api
    owner = _owner_token(app)
    inv = await _invite(client, owner, SID_A)
    guest = await _redeem(client, inv["token"], "访客乙")
    holder = hold_turn(app.agent, SID_A)
    try:
        r = await client.post("/v1/participant/messages",
                              json={"text": "重启后仍需单独处理的访客消息 064", "client_message_id": "pmsg-restart-064"},
                              headers=_auth(guest["participant_token"]))
        ack = await _json(r)
        assert ack["queued"] is True
        guest_mid = ack["message_id"]
        owner_ack = user_input.take(app, SID_A, "Owner 重启续跑排队消息 064", via=user_input.TYPED,
                                    cmid="msg_owner_restart_064", busy_mode="queue")
        owner_mid = owner_ack["message_id"]
        assert owner_ack["queued"] is True
        assert participant_store.list_participants(app.db, SID_A, str(app.keys.host_id))[0]["status"] == "active"
    finally:
        assert app.agent.turns.finish(holder, "cancelled") is True

    assert app.agent.queue.claim(guest_mid) is False
    app.agent.queue.deliver_pending(SID_A)
    statuses = {r["message_id"]: r["status"] for r in app.db.all(
        "SELECT message_id, status FROM hybrid_inputs WHERE session_id=?", (SID_A,))}
    assert statuses[owner_mid] == "succeeded"
    assert statuses[guest_mid] == "queued"
    assert app.db.one("SELECT compacted FROM messages WHERE message_id=?", (guest_mid,))["compacted"] == 0

    monkeypatch.setattr(app.agent.queue, "_hold_queue", lambda sid: False)
    fake_llm.push("访客自己的回复 064")
    task = app.agent.queue.open(SID_A)
    assert task is not None
    await task
    call = next(c for c in fake_llm.calls if c["role"] == "chat")
    assert call["tools"] == []
    assert "重启后仍需单独处理的访客消息 064" in json.dumps(call["messages"], ensure_ascii=False)
    assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (guest_mid,))["status"] == "succeeded"


async def test_participant_claim_cancels_missing_sender_and_scope_mismatch(participant_api):
    """严格 sender 缺失或 participants 作用域不符都只取消该行并 compacted=1，继续找下一条。"""
    client, app = participant_api
    owner = _owner_token(app)
    inv = await _invite(client, owner, SID_A)
    guest = await _redeem(client, inv["token"], "访客甲")
    holder = hold_turn(app.agent, SID_A)
    try:
        r = await client.post("/v1/participant/messages",
                              json={"text": "缺少身份字段的访客消息 064", "client_message_id": "pmsg-missing-064"},
                              headers=_auth(guest["participant_token"]))
        missing_mid = (await _json(r))["message_id"]
        with app.db.write() as c:
            row = c.execute("SELECT meta FROM hybrid_inputs WHERE message_id=?", (missing_mid,)).fetchone()
            meta = json.loads(row["meta"])
            meta.pop("identity")
            c.execute("UPDATE hybrid_inputs SET meta=? WHERE message_id=?", (json.dumps(meta), missing_mid))
            c.execute("UPDATE messages SET meta=? WHERE message_id=?", (json.dumps(meta), missing_mid))
        r = await client.post("/v1/participant/messages",
                              json={"text": "作用域不符的访客消息 064", "client_message_id": "pmsg-scope-064"},
                              headers=_auth(guest["participant_token"]))
        scope_mid = (await _json(r))["message_id"]
        with app.db.write() as c:
            c.execute("UPDATE participants SET owner_core=? WHERE participant_id=?",
                      ("other-core-064", guest["participant_id"]))

        assert app.agent.queue._take_input(SID_A) is None
        for mid in (missing_mid, scope_mid):
            got = app.db.one("SELECT status, reason_code FROM hybrid_inputs WHERE message_id=?", (mid,))
            assert (got["status"], got["reason_code"]) == ("cancelled", "participant_revoked")
            assert app.db.one("SELECT compacted FROM messages WHERE message_id=?", (mid,))["compacted"] == 1
    finally:
        assert app.agent.turns.finish(holder, "cancelled") is True


async def test_participant_claim_without_membership_table_is_denied(participant_api):
    """恢复的队列仍有有效形状的身份数据，但当前 Core 已无法核实授权。"""
    client, app = participant_api
    invitation = await _invite(client, _owner_token(app), SID_A)
    guest = await _redeem(client, invitation['token'], '合成访客')
    response = await client.post('/v1/participant/messages', json={
        'client_message_id': 'missing-membership', 'text': '不得在授权信息丢失时执行',
    }, headers=_auth(guest['participant_token']))
    mid = (await _json(response))['message_id']
    with app.db.write() as cx:
        cx.execute('ALTER TABLE participants RENAME TO unavailable_participants')
    assert app.agent.queue._take_input(SID_A) is None
    state = app.db.one('SELECT status, reason_code FROM hybrid_inputs WHERE message_id=?', (mid,))
    assert (state['status'], state['reason_code']) == ('cancelled', 'participant_revoked')


async def test_participant_session_pages_past_long_hidden_gap(participant_api, monkeypatch):
    """可见消息间夹超过 HISTORY_WINDOW_MAX 的隐藏/工具行时，仍按 before 有界向前翻页并如实报告 has_more。"""
    from pam.entry import participant_http

    client, app = participant_api
    # 缩小窗口做合成回归：旧实现会在 32 行硬上限处停止并把 has_more 误报为 false。
    monkeypatch.setattr(participant_http, "HISTORY_WINDOW_MAX", 32)
    owner = _owner_token(app)
    inv = await _invite(client, owner, SID_A)
    guest = await _redeem(client, inv["token"], "访客长历史 064")
    ptoken = guest["participant_token"]

    # 清空分界点之前的可见行必须被 chat_clear 截断，即使向前翻到顶也不能出现。
    _seed(app, SID_A, "user", "清空前可见 064", 100.0, message_id="msg_pre_clear_064")
    app.session_store.session_patch(
        SID_A, context=json.dumps({"clear": {"id": "clr-064", "at": 100.5, "t": 100.5}}),
    )
    # 另一会话的行用作“跨会话 before”对照，不能当作 SID_A 的游标。
    _seed(app, SID_B, "user", "会话 B 可见 064", 150.0, message_id="msg_b_prev_064")

    # SID_A 清空后：最老可见行，随后 40 条隐藏/工具/压缩/轮次上下文行（> HISTORY_WINDOW_MAX=32），
    # 再是新的可见行，以及同一时间戳下夹着隐藏行的两条可见消息。
    _seed(app, SID_A, "user", "间隙前可见 064", 200.0, message_id="msg_gap_old_064")
    for i in range(40):
        t = 201.0 + i
        if i % 4 == 0:
            _seed(app, SID_A, "tool", f"工具输出 064 {i}", t, message_id=f"msg_gap_tool_{i:02d}")
        elif i % 4 == 1:
            _seed(app, SID_A, "user", f"隐藏用户 064 {i}", t, message_id=f"msg_gap_hidden_user_{i:02d}",
                  meta={"hidden": True, "runtime": "test-hidden"})
        elif i % 4 == 2:
            _seed(app, SID_A, "assistant", f"压缩摘要 064 {i}", t, message_id=f"msg_gap_compaction_{i:02d}",
                  meta={"compaction": True})
        else:
            _seed(app, SID_A, "assistant", f"轮次上下文 064 {i}", t, message_id=f"msg_gap_turn_context_{i:02d}",
                  meta={"turn_context": True})
    _seed(app, SID_A, "assistant", "间隙后可见 064", 300.0, message_id="msg_gap_new_064")
    _seed(app, SID_A, "user", "同时间戳可见旧 064", 310.0, message_id="msg_same_old_064")
    _seed(app, SID_A, "user", "同时间戳隐藏 064", 310.0, message_id="msg_same_hidden_064",
          meta={"hidden": True})
    _seed(app, SID_A, "assistant", "同时间戳可见新 064", 310.0, message_id="msg_same_new_064")
    _seed(app, SID_A, "tool", "同时间戳工具 064", 310.0, message_id="msg_same_tool_064")

    expected = ["msg_gap_old_064", "msg_gap_new_064", "msg_same_old_064", "msg_same_new_064"]
    pages = []
    cursor = ""
    for idx, expected_more in enumerate((True, True, True, False)):
        body = await _session(client, ptoken, limit=1, before=cursor)
        assert [m["message_id"] for m in body["messages"]] == [expected[-1 - idx]], (
            f"第 {idx + 1} 页消息不对: {body}"
        )
        assert body["has_more"] is expected_more, f"第 {idx + 1} 页 has_more 不对: {body}"
        raw = json.dumps(body, ensure_ascii=False)
        for forbidden in ("msg_pre_clear_064", "清空前可见 064", "msg_gap_tool_", "工具输出 064",
                          "msg_gap_hidden_user_", "隐藏用户 064", "msg_gap_compaction_", "压缩摘要 064",
                          "msg_gap_turn_context_", "轮次上下文 064", "msg_same_hidden_064",
                          "同时间戳隐藏 064", "msg_same_tool_064", "同时间戳工具 064",
                          "msg_b_prev_064", "会话 B 可见 064"):
            assert forbidden not in raw, f"第 {idx + 1} 页泄露了不应返回的行 {forbidden}: {raw}"
        pages.append(body["messages"])
        cursor = body["messages"][0]["message_id"]
    assert [m["message_id"] for page in reversed(pages) for m in page] == expected

    # 未知 before 与跨会话 before 都保持 not_found，绝不退化成第一页。
    for bad_before in ("msg_unknown_064", "msg_b_prev_064"):
        r = await client.get("/v1/participant/session",
                             params={"limit": "1", "before": bad_before},
                             headers=_auth(ptoken))
        err = await _json(r, expected=404)
        assert _error_code(err) == "not_found", err
