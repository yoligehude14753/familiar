# S1 misc 工具：注册与受众、对话、真实预授权、主动消息、回收站、本地报告和两段式遗忘。
# 运行：.venv/bin/python -m pytest tests/test_s1_misc.py
# 依赖：conftest 的临时 App / 假 LLM；全部使用本地数据，不连接外部服务。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json
from collections import deque
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from pam.base import design
from pam.initiative import proactive_settings as ps
from pam.datalife.data_controls import RING
from pam.store.db import dumps, new_id, now
from pam.store.events import APPROVAL_REQUESTED, DELTA_TOOL_COMPLETED, DELTA_TOOL_STARTED, MESSAGE_REACTION, SOUL_STATE
from pam.entry.rpc import Rpc
from pam.tasking.sentinel import scope_of
from pam.tools.subagent.subagents import allow_of
from pam.base.tool_api import ToolContext


@pytest.fixture(autouse=True)
def restore_design_state():
    saved = dict(design._state)
    yield
    design._state.update(saved)


async def call(app, name, ctx=None, **args):
    ctx = ctx or ToolContext("main", turn_id="misc-turn", origin=Origin.CHAT, allow=ALLOW_ALL)
    out = await app.tool_executor.exec_tool(new_id("call"), name, args, ctx, "misc-host")
    return json.loads(out["content"])


def schema(app, name, ctx=None, **kw):
    ctx = ctx or ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    return next(s["function"] for s in app.tools.openai_schemas(app=app, ctx=ctx, audience=ctx.audience, **kw)
                if s["function"]["name"] == name)


def test_registration_aliases_and_module_defaults(app):
    actions = {
        "chat": {"list", "create", "read", "react", "rename", "archive", "unarchive"},
        "comm": {"list", "send", "read"}, "avatar": {"get", "set_state"},
        "proactivity": {"read", "select", "settings", "card_accept", "card_decline", "card_wait"}, "trash": {"list", "put", "restore"},
        "permissions": {"list_active", "list_pending", "history", "grant", "revoke"},
        "feedback": {"send"}, "forget": {"plan", "confirm"},
    }
    for name, acts in actions.items():
        assert set(app.tools._tools[name].actions) == acts
    assert app.tools.get("permissions.grant").name == "permissions.grant"  # 聊天里管授权默认开（design.md §6.5 同意原则）
    assert app.tools.get("trash") is not None  # 产物回收站默认开
    assert app.tools.get("comm") is None
    app.modules.set("session_comm", True)
    for name in ("chat.list", "chat.create", "chat.read", "chat.react", "comm.list", "avatar.set_state", "proactivity.settings", "forget.plan", "forget.confirm"):
        assert app.tools.get(name).name == name
    for old in ("chat.list_sessions", "chat.create_session", "chat.read_messages", "comm.list_sessions", "proactive.settings"):  # 旧名对照表已删（M56）：认不得
        assert app.tools.get(old) is None, old
    props = schema(app, "chat")["parameters"]["properties"]
    assert "goal" in props["kind"]["enum"]
    assert app.tools.get("chat.react").silent
    assert app.tools.get("avatar.set_state").ends_turn_with_text


async def test_explorer_can_list_and_read_but_cannot_write(app):
    sid = app.session_store.new_session("subagent", parent_id="main")
    ctx = ToolContext(sid, origin="subagent", audience="subagent", depth=1, allow=allow_of("explorer"), agent_type="explorer", turn_id=NO_TURN)
    sch = schema(app, "chat", ctx=ctx)
    assert set(sch["parameters"]["properties"]["action"]["enum"]) == {"list", "read"}
    mid = app.session_store.add_message("main", "user", "公开的对话内容")
    assert (await call(app, "chat", ctx, action="list"))["sessions"]
    read = await call(app, "chat", ctx, action="read", session_id="main")
    assert [m["message_id"] for m in read["messages"]] == [mid]
    assert "error" in await call(app, "chat", ctx, action="rename", session_id="main", title="不该修改")
    assert "create" not in sch["parameters"]["properties"]["action"]["enum"]


async def test_chat_create_search_rename_archive_and_unarchive(app):
    created = await call(app, "chat", action="create", title="  旁聊   标题  ")
    sid = created["session_id"]
    assert created["title"] == "旁聊 标题" and created["parent_id"] == "main"
    assert app.session_store.session(sid)["parent_id"] == "main"
    assert app.comm.resolve("parent", sid) == "main"
    app.session_store.add_message(sid, "user", "earlier-keyword 在较早的消息里")
    app.session_store.add_message(sid, "assistant", "最近一条没有那个关键词")
    internal = app.session_store.new_session("subagent", title="内部工作")
    found = await call(app, "chat", action="list", query="earlier-keyword")
    assert [s["session_id"] for s in found["sessions"]] == [sid]
    assert internal not in {s["session_id"] for s in (await call(app, "chat", action="list"))["sessions"]}
    assert (await call(app, "chat", action="rename", session_id=sid, title="  改名\n以后  "))["title"] == "改名 以后"
    assert (await call(app, "chat", action="archive", session_id=sid))["changed"]
    assert sid not in {s["session_id"] for s in (await call(app, "chat", action="list"))["sessions"]}
    assert [s["session_id"] for s in (await call(app, "chat", action="list", archived=True))["sessions"]] == [sid]
    assert not (await call(app, "chat", action="archive", session_id=sid))["changed"]
    assert (await call(app, "chat", action="unarchive", session_id=sid))["changed"]
    for act, extra in (("rename", {"title": "不能改"}), ("archive", {}), ("unarchive", {})):
        assert "error" in await call(app, "chat", action=act, session_id="main", **extra)


async def test_chat_create_validates_parent_and_fork(app):
    before = app.db.one("SELECT COUNT(*) AS n FROM sessions")["n"]
    assert "error" in await call(app, "chat", action="create", parent_id="missing")
    assert app.db.one("SELECT COUNT(*) AS n FROM sessions")["n"] == before
    mid = app.session_store.add_message("main", "user", "从这条消息分叉")
    fork = await call(app, "chat", action="create", forked_from_message=mid, title="分叉后的名字")
    row = app.session_store.session(fork["session_id"])
    assert row["parent_id"] == "main" and row["context"]["forked_from"]["message_id"] == mid
    assert row["title"] == "分叉后的名字"
    assert "error" in await call(app, "chat", action="create", forked_from_message=mid, parent_id=fork["session_id"])
    assert "error" in await call(app, "chat", action="create", forked_from_message=mid, kind="goal")
    goal = await call(app, "chat", action="create", kind="goal", parent_id=fork["session_id"])
    assert app.session_store.session(goal["session_id"])["kind"] == "goal"


async def test_chat_read_filters_hidden_and_forgotten_and_pages_same_timestamp(app):
    sid = app.session_store.new_session("side", title="历史")
    stamp = now()
    first = app.session_store.add_message(sid, "user", "needle-public 第一条", created_at=stamp)
    second = app.session_store.add_message(sid, "assistant", "needle-public 第二条", created_at=stamp)
    hidden = app.session_store.add_message(sid, "user", "needle-public 隐藏输入", meta={"hidden": True})
    forgotten = app.session_store.add_message(sid, "user", "needle-public 已遗忘内容")
    app.forget.execute(["已遗忘内容"])  # 遗忘时按行删掉了正文（拍板问题 1 选 (a)），不再靠读侧围栏 / 打码
    with app.db.write() as c:
        c.execute("UPDATE messages SET compacted=1 WHERE message_id=?", (first,))
    read = await call(app, "chat", action="read", session_id=sid)
    msgs = {m["message_id"]: m for m in read["messages"]}
    assert hidden not in msgs and msgs[first]["compacted"]
    assert forgotten not in msgs and app.db.one("SELECT content FROM messages WHERE message_id=?", (forgotten,))["content"] == ""
    prev = await call(app, "chat", action="read", session_id=sid, before_message_id=second, limit=1)
    assert [m["message_id"] for m in prev["messages"]] == [first]
    across = await call(app, "chat", action="read", query="needle-public")
    assert {m["message_id"] for m in across["messages"]} == {first, second}
    across_prev = await call(app, "chat", action="read", query="needle-public", before_message_id=second)
    assert [m["message_id"] for m in across_prev["messages"]] == [first]
    assert (await call(app, "chat", action="list", query="已遗忘内容"))["total"] == 0
    listing = await call(app, "chat", action="list", query="历史")
    assert "已遗忘内容" not in listing["sessions"][0]["snippet"]
    assert "error" in await call(app, "chat", action="read", session_id="missing")


@pytest.mark.parametrize("name,args", [("chat", {"action": "react"}), ("chat__react", {})])
async def test_chat_react_new_and_legacy_names_stay_silent(app, name, args):
    mid = app.session_store.add_message("main", "user", "事情办成了")
    ctx = ToolContext("main", turn={"input_id": mid}, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    after = app.bus.last_seq()
    result = await call(app, name, ctx, emoji="\U0001f389", end_turn=True, **args)
    assert result == {"ok": True} and ctx.turn["react_end_turn"]
    assert app.reactions.of(mid) == [{"by": "assistant", "emoji": "\U0001f389", "tone": "yellow"}]
    events = {e["event"] for e in app.bus.since(after)}
    assert MESSAGE_REACTION in events and not events & {DELTA_TOOL_STARTED, DELTA_TOOL_COMPLETED}


@pytest.mark.parametrize("name,args", [("avatar", {"action": "set_state", "gesture": "wave"}),
                                      ("avatar__set_state", {"action": "wave"})])
async def test_avatar_gesture_and_legacy_action(app, name, args):
    result = await call(app, name, mood="happy", **args)
    assert result == {"ok": True}
    states = [e["payload"] for e in app.bus.since(0) if e["event"] == SOUL_STATE]
    assert states[-1]["action"] == "wave" and states[-1]["mood"] == "happy"
    state = await call(app, "avatar", action="get")
    assert state["used_this_turn"] == 1 and state["state"]["mood"] == "happy"
    assert "error" in await call(app, "avatar", action="set_state", mood="working")
    assert "error" in await call(app, "avatar", action="set_state", mood="happy")


def test_avatar_schema_tracks_policy_without_action_collision(app):
    before = schema(app, "avatar")["parameters"]["properties"]
    assert set(before["action"]["enum"]) == {"get", "set_state"} and "wave" in before["gesture"]["enum"]
    p = design.design_dir() / "policies/soul.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('[tool]\nallowed_moods = ["sad"]\nmax_per_turn = 2\n')
    after = schema(app, "avatar")["parameters"]["properties"]
    assert after["mood"]["enum"] == ["sad"]
    assert app.tools.get("avatar.set_state").params_fn()["required"] == ["mood"]
    # 聊天里 avatar 改成按需（policies/tools.toml deferred_chat）：没加载时不下发（组里标了常驻的 set_state 也一样），加载后两个动作都在
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    assert "avatar" not in {s["function"]["name"] for s in app.tools.openai_schemas(app=app, ctx=ctx, audience=ctx.audience, lazy=True)}
    app.tools.load_groups(app, "main", ["avatar"])
    assert set(schema(app, "avatar", lazy=True)["parameters"]["properties"]["action"]["enum"]) == {"get", "set_state"}


async def test_comm_list_send_read_uses_existing_delivery_queue(app, monkeypatch):
    app.modules.set("session_comm", True)
    side = (await call(app, "chat", action="create", title="通信对象"))["session_id"]
    public = app.session_store.add_message(side, "assistant", "公开的进度")
    app.session_store.add_message(side, "user", "隐藏参数", meta={"hidden": True})
    hidden_by_forget = app.session_store.add_message(side, "assistant", "已遗忘的原话")
    app.forget.execute(["已遗忘的原话"])
    monkeypatch.setattr(app.agent, "busy", lambda sid: sid == side)
    listed = await call(app, "comm", action="list")
    target = next(s for s in listed["sessions"] if s["session_id"] == side)
    result = await call(app, "comm", action="send", to=target["address"], message="请看进度", notify_when_idle=True)
    assert result["status"] == "queued"
    row = app.db.one("SELECT * FROM comm_deliveries WHERE delivery_id=?", (result["delivery_id"],))
    assert row["text"] == "请看进度" and row["from_session"] == "main" and row["to_session"] == side
    assert app.db.one("SELECT target FROM comm_idle_subs")["target"] == side
    read = await call(app, "comm", action="read", session_id=target["address"])
    assert any(m["handle"] == f"msg:{public}" for m in read["messages"])
    assert all(m["text"] not in ("隐藏参数", "已遗忘的原话") for m in read["messages"])
    assert (await call(app, "comm", action="send", to=target["address"], message="hsurr:secret"))["error"] == "credential_surrogate"


async def test_proactivity_read_select_and_settings_persist(app):
    with app.db.write() as c:
        c.execute("INSERT INTO proactive_work(work_id,trigger_id,kind,topic,fp,brief,created_at,updated_at) VALUES('misc-w','tg-misc','material','检查结果','fp-misc','{\"ask\":\"有变化\"}',?,?)",
                  (now(), now()))
    read = await call(app, "proactivity", action="read")
    assert "work:misc-w" in {c["key"] for c in read["candidates"]}
    said = ToolContext("main", turn_id="misc-turn", turn={"input_id": app.session_store.add_message("main", "user", "这条别发了")}, origin=Origin.CHAT, allow=ALLOW_ALL)
    selected = await call(app, "proactivity", said, action="select", key="work:misc-w", forever=True)
    assert selected["outcome"] == "silenced"
    row = app.db.one("SELECT category,fp FROM proactive_log WHERE item_key='work:misc-w' ORDER BY id DESC LIMIT 1")
    assert row["category"] and row["fp"]
    assert app.db.one("SELECT feedback FROM proactive_work WHERE work_id='misc-w'")["feedback"] == "never"
    assert "work:misc-w" not in {c["key"] for c in (await call(app, "proactivity", action="read"))["candidates"]}
    assert "error" in await call(app, "proactivity", said, action="select", key="no-such-key")
    assert "error" in await call(app, "proactivity", said, action="select", key="work:misc-w", decision="send")
    changed = await call(app, "proactivity", said, action="settings", speak_up="urgent")
    assert changed["speak_up"] == "urgent" and ps.settings(app)["speak_up"] == "urgent"
    assert (await call(app, "proactivity.settings"))["speak_up"] == "urgent"


async def test_trash_roundtrip_and_real_restore_failure(app):
    app.modules.set("trash", True)
    art = app.artifacts.create("可回收", "保存的内容", session_id="main")
    aid = art["artifact_id"]
    app.session_store.main_session_id()
    said = lambda: ToolContext("main", turn_id="misc-turn", turn={"input_id": app.session_store.add_message("main", "user", "把它删了")}, origin=Origin.CHAT, allow=ALLOW_ALL)  # noqa: E731  旧入口也要他亲口说删
    put = await call(app, "trash", said(), action="put", id=aid, confirmed=True)
    assert put["artifact_id"] == aid and put["trashed"]
    assert app.ws.path(art["path"]).read_text() == "保存的内容"
    listing = await call(app, "trash", action="list")
    assert listing["items"][0]["kind"] == "artifact" and listing["items"][0]["artifact_kind"] == "markdown"
    assert (await call(app, "trash", action="restore", id=aid))["restored"]
    assert (await call(app, "trash", action="list"))["items"] == []
    await call(app, "trash", said(), action="put", id=aid, confirmed=True)
    app.ws.path(art["path"]).unlink()
    assert "error" in await call(app, "trash", action="restore", id=aid)
    assert app.db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (aid,))["deleted"] == 2


async def test_active_permissions_excludes_expired_and_other_turn_grants(app):
    app.modules.set("permissions", True)
    rows = [("old-day", "today", "main", now() - 3 * 86400, None, None),
            ("other-session", "session", "other", now(), None, None),
            ("other-turn", "session", "main", now(), "turn", "old-turn"),
            ("this-turn", "session", "main", now(), "turn", "misc-turn"),
            ("durable", "durable", "other", now(), None, None)]
    with app.db.write() as c:
        c.executemany("INSERT INTO grants(grant_id,lifetime,session_id,created_at,scope_type,scope_id,tool,effect,scope_kind,scope_value)"
                      " VALUES(?,?,?,?,?,?,'message.use','allow','recipient','bob@example.com')", rows)
    assert {g["grant_id"] for g in (await call(app, "permissions", action="list_active"))["grants"]} == {"this-turn", "durable"}


@pytest.mark.parametrize("origin,hidden", [("comm", False), ("workflow_done", False), ("feed", False), ("hook", False), ("chat", True)])
async def test_background_inputs_cannot_authorize_or_change_user_settings(app, origin, hidden):
    app.modules.set("permissions", True)
    ctx = ToolContext("main", origin=origin, turn={"hidden_input": hidden}, turn_id=NO_TURN, allow=ALLOW_ALL)
    assert "error" in await call(app, "permissions", ctx, action="grant", recipient="bob@example.com")
    assert "error" in await call(app, "permissions", ctx, action="revoke", channel="email")
    assert "error" in await call(app, "proactivity", ctx, action="settings", enabled=False)
    assert "error" in await call(app, "forget", ctx, action="plan", queries=["私人内容"])
    assert "error" in await call(app, "feedback", ctx, action="send", text="不该生成报告")
    assert (await call(app, "proactivity", ctx, action="settings"))["enabled"]
    assert not app.db.all("SELECT * FROM approvals") and not app.db.all("SELECT * FROM grants")


async def test_feedback_saves_local_report_attachments_and_opt_in_logs(app, monkeypatch):
    app.modules.set("data_controls", True)
    monkeypatch.setattr(RING, "lines", deque(["diagnostic-marker"]))
    begun = app.uploads.begin("screen.png", len(b"image-bytes"), "main")
    upload = (await app.uploads.append(begun["upload_id"], 0, SimpleNamespace(read_chunk=AsyncMock(side_effect=[b"image-bytes", b""]))))["file"]
    said = ToolContext("main", turn_id="misc-turn", turn={"input_id": app.session_store.add_message("main", "user", "我要反馈")}, origin=Origin.CHAT, allow=ALLOW_ALL)
    result = await call(app, "feedback", said, action="send", text="按钮不响应", file_ids=[upload["file_id"]])
    assert result["status"] == "saved_locally" and result["sent"] is False
    folder = app.cfg.data_dir / result["saved_to"]
    rep = json.loads((folder / "report.json").read_text())
    assert rep["description"] == "按钮不响应" and rep["include_logs"] is False
    assert (folder / rep["attachments"][0]["file"]).read_bytes() == b"image-bytes"
    assert not (folder / "logs.txt").exists()
    logged = await call(app, "feedback", said, action="send", text="带诊断记录", include_logs=True)
    assert (app.cfg.data_dir / logged["saved_to"] / "logs.txt").read_text() == "diagnostic-marker"
    assert "error" in await call(app, "feedback", said, action="send", text=" ")
    assert "error" in await call(app, "feedback", action="send", text="附件丢了", file_ids=["missing"])


async def test_feedback_send_failure_returns_error_dict_not_exception(app):
    """回归（X35 遗留）：source_error 的海象变量不能挡住 err(e)，create_report 抛 KeyError / ValueError 时要回 {"error": ...}，不是崩在 except 里。"""
    from pam.tools.feedback import _feedback_send

    app.modules.set("data_controls", True)
    said = ToolContext("main", turn_id="misc-turn", turn={"input_id": app.session_store.add_message("main", "user", "我要反馈")}, origin=Origin.CHAT, allow=ALLOW_ALL)
    for args in ({"text": " "}, {"text": "附件丢了", "file_ids": ["missing"]}):
        out = await _feedback_send(app, said, args)
        assert isinstance(out, dict) and out.get("error"), out
    blocked = await _feedback_send(app, ToolContext("main", origin="comm", turn_id=NO_TURN, allow=ALLOW_ALL), {"text": "不该生成报告"})
    assert blocked.get("error") and "status" not in blocked


async def test_forget_requires_same_chat_explicit_user_consent_and_redacts_action_call(app):
    app.ws.write("MEMORY.md", "# MEMORY\n- 旧昵称星桥\n- 喜欢咖啡\n")
    source = app.session_store.add_message("main", "user", "请忘掉旧昵称星桥")
    plan_call = app.session_store.add_message("main", "assistant", tool_calls=[{"id": "forget-call", "type": "function", "function": {
        "name": "forget", "arguments": dumps({"action": "plan", "queries": ["旧昵称星桥"]})}}])
    plan = await call(app, "forget", ToolContext("main", turn_id="misc-turn", turn={"input_id": source}, origin=Origin.CHAT, allow=ALLOW_ALL), action="plan", queries=["旧昵称星桥"])
    pid = plan["plan_id"]
    assert plan["found"] and "旧昵称星桥" in app.ws.read("MEMORY.md")
    assert "error" in await call(app, "forget", action="confirm", plan_id=pid)
    app.session_store.add_message("main", "user", "同意，都删", meta={"hidden": True})
    app.session_store.add_message("main", "user", "同意，都删", meta={"origin": "comm", "comm": {"from_session": "other"}})
    assert "error" in await call(app, "forget", action="confirm", plan_id=pid)
    agreed = app.session_store.add_message("main", "user", "确认，都删掉")
    other = app.session_store.new_session("side", parent_id="main")
    assert "error" in await call(app, "forget", ToolContext(other, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), action="confirm", plan_id=pid)
    result = await call(app, "forget", ToolContext("main", turn_id="misc-turn", turn={"input_id": agreed}, origin=Origin.CHAT, allow=ALLOW_ALL), action="confirm", plan_id=pid)  # 同意与否是模型判断，工具只认来源：这一轮是他本人的这条消息
    assert result["verified_clean"] and "旧昵称星桥" not in app.ws.read("MEMORY.md") and "喜欢咖啡" in app.ws.read("MEMORY.md")
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (source,))["content"] == ""  # 原话里写到它的行删掉了
    calls = json.loads(app.db.one("SELECT tool_calls FROM messages WHERE message_id=?", (plan_call,))["tool_calls"])
    args = json.loads(calls[0]["function"]["arguments"])
    assert args["action"] == "plan" and args["queries"] == ["（已删去）"]
