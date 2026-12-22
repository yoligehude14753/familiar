# 跨会话通信 session_comm（docs/design/collab.md §2、§5）：模块关着时不下发、RPC 回 module_disabled；幂等、同对顺序、排队、hop、限速、
# 空闲通知、地址解析（含 ambiguous）、已归档、允许/拒绝矩阵、模型工具与来源前缀。
# 跑：PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_comm.py；需要 conftest 的 app 夹具（假 LLM），不连网。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

import pytest

from pam import comm as cm
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

from conftest import schema_names, tool_call
from pam import prompts


@pytest.fixture
def comm_prompt_marker(monkeypatch):
    marker = "<test-comm-inbound/>"
    real = prompts.load

    def load(name):
        return marker if name == "blocks/shared/comm_inbound" else real(name)

    monkeypatch.setattr(prompts, "load", load)
    return marker


def turn_on(app, on: bool = True) -> None:
    app.modules.set("session_comm", on)


async def settle(app, rounds: int = 400) -> None:
    """等所有回合和 comm 的后续处理跑完。"""
    for _ in range(rounds):
        await asyncio.sleep(0.01)
        if not app.agent.turns.tasks() and not app.comm._bg:
            await asyncio.sleep(0.02)
            if not app.agent.turns.tasks() and not app.comm._bg:
                return
    raise AssertionError("回合没跑完")


def comm_msgs(app, sid: str) -> list[dict]:
    rows = app.db.all("SELECT * FROM messages WHERE session_id=? AND role='user' ORDER BY created_at, rowid", (sid,))
    return [r for r in rows if json.loads(r["meta"] or "{}").get("comm")]


def hold(fake_llm, marker: str = "HOLD") -> asyncio.Event:
    """消息里带 marker 的那次模型调用卡住，直到 set()。"""
    gate = asyncio.Event()

    async def hook(messages):
        if any(marker in str(m.get("content") or "") for m in messages if m.get("role") == "user"):
            await gate.wait()

    fake_llm.hook = hook
    return gate


def tool_names(app, sid: str = "main") -> set[str]:
    from pam.base.tool_api import ToolContext

    ctx = ToolContext(session_id=sid, audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    return schema_names(app.tools.openai_schemas(audience="chat", app=app, ctx=ctx))


@pytest.fixture
def rpc(app):
    return Rpc(app, background=lambda c: asyncio.ensure_future(c))


# ---------- 模块关着 ----------
async def test_disabled_hides_everything(app, rpc, fake_llm, comm_prompt_marker):
    assert not app.modules.enabled("session_comm")  # 注册表 default = false
    assert not {"comm.send", "comm.list", "comm.read"} & tool_names(app)
    for m, p in (("comm.deliver", {"from_session": "main", "to_session": "main", "text": "x"}), ("comm.linked", {"session_id": "main"}), ("comm.sessions", {"session_id": "main"})):
        with pytest.raises(RpcError) as e:
            await rpc.call(m, p)
        assert e.value.code == "module_disabled"
    side = app.session_store.new_session("side", title="甲")
    with pytest.raises(cm.CommError) as e:
        app.comm.deliver("main", side, "你好")
    assert e.value.code == "module_disabled"
    assert app.db.one("SELECT COUNT(*) AS n FROM comm_deliveries")["n"] == 0
    # 模型硬调也只拿到 module_disabled
    fake_llm.push(tool_call("comm__send", to=side, message="hi"), "好")
    await app.agent.run_turn("发一下", session_id="main")
    tool = app.db.one("SELECT content FROM messages WHERE role='tool' ORDER BY created_at DESC LIMIT 1")
    # 模块关着：旧契约回「未知工具」，新 toolfail 契约回结构化 module_off；两者都表示"不可执行"
    assert ("未知工具" in tool["content"]) or ('"kind": "module_off"' in tool["content"]) or ('"kind":"module_off"' in tool["content"])
    assert fake_llm.calls
    assert all(comm_prompt_marker not in c["messages"][0]["content"] for c in fake_llm.calls)
    assert all(not any(n.startswith("comm.") for n in schema_names(c["tools"] or [])) for c in fake_llm.calls)


async def test_enabled_exposes_tools_and_prompt(app, rpc, fake_llm, comm_prompt_marker):
    turn_on(app)
    assert {"comm.send", "comm.list", "comm.read"} <= tool_names(app)
    await app.agent.run_turn("你好", session_id="main")
    assert comm_prompt_marker in fake_llm.calls[-1]["messages"][0]["content"]


# ---------- 投递 ----------
async def test_deliver_opens_turn_and_is_idempotent(app, rpc, fake_llm):
    turn_on(app)
    side = app.session_store.new_session("side", title="查资料")
    seen = []
    q = app.bus.subscribe()
    r = await rpc.call("comm.deliver", {"from_session": side, "to_session": "main", "text": "资料查完了", "meta": {"client_msg_id": "c1", "summary": "资料"}})
    assert r["status"] == "delivered" and r["delivery_id"].startswith("dlv_")
    again = await rpc.call("comm.deliver", {"from_session": side, "to_session": "main", "text": "资料查完了", "meta": {"client_msg_id": "c1"}})
    assert again == r  # 同一个 client_msg_id：同一条 delivery，不重复写消息
    await settle(app)
    rows = comm_msgs(app, "main")
    assert len(rows) == 1 and rows[0]["message_id"] == r["message_id"] and rows[0]["content"] == "资料查完了"
    meta = json.loads(rows[0]["meta"])
    assert meta["origin"] == "comm"
    assert meta["comm"]["from_session"] == side and meta["comm"]["from_title"] == "查资料" and meta["comm"]["hop"] == 1
    assert meta["comm"]["summary"] == "资料" and meta["comm"]["delivery_id"] == r["delivery_id"]
    while not q.empty():
        seen.append(q.get_nowait())
    start = next(e for e in seen if e["event"] == "delta.message_start" and e["payload"].get("message_id") == r["message_id"])
    assert start["payload"]["origin"] == "comm" and start["payload"]["meta"]["comm"]["from_session"] == side
    assert not any(e["event"] == "comm.delivered" for e in seen)  # 这个事件已删（r2 S27-F4：三端都没订阅）
    # 模型看到的有来源前缀，库里正文不变
    user_lines = [m["content"] for m in fake_llm.calls[-1]["messages"] if m["role"] == "user"]
    assert any("来自 查资料（查资料）：\n资料查完了" in str(c) for c in user_lines)
    # chat.history 带 origin 和 meta.comm
    h = (await rpc.call("chat.history", {"session_id": "main"}))["messages"]
    m = next(x for x in h if x["message_id"] == r["message_id"])
    assert m["origin"] == "comm" and m["meta"]["comm"]["from_title"] == "查资料"
    # 关联会话两边都有
    assert [x["session_id"] for x in (await rpc.call("comm.linked", {"session_id": "main"}))["sessions"]] == [side]
    assert [x["session_id"] for x in (await rpc.call("comm.linked", {"session_id": side}))["sessions"]] == ["main"]


async def test_busy_receiver_queues_in_order(app, fake_llm):
    turn_on(app)
    gate = hold(fake_llm)
    a = app.session_store.new_session("side", title="甲")
    b = app.session_store.new_session("side", title="乙")
    t = asyncio.ensure_future(app.agent.run_turn("HOLD 先忙着", session_id="main"))
    for _ in range(100):
        await asyncio.sleep(0.01)
        if app.agent.busy("main"):
            break
    r1 = app.comm.deliver(a, "main", "第一条")
    r2 = app.comm.deliver(b, "main", "第二条")
    r3 = app.comm.deliver(a, "main", "第三条")
    assert [r1["status"], r2["status"], r3["status"]] == ["queued"] * 3
    assert comm_msgs(app, "main") == []  # 排队的还没进接收方
    gate.set()
    await t
    await settle(app)
    assert [r["content"] for r in comm_msgs(app, "main")] == ["第一条", "第二条", "第三条"]  # 按 created_at 依次处理，同对严格有序
    st = {r["delivery_id"]: r["status"] for r in app.db.all("SELECT delivery_id, status FROM comm_deliveries")}
    assert set(st.values()) == {"delivered"}


async def test_new_delivery_waits_behind_queue_even_if_idle(app):
    """接收方此刻空闲但队里还有更早的：新的一条排后面（重启后遗留的队列也一样）。"""
    turn_on(app)
    a = app.session_store.new_session("side", title="甲")
    app.comm._enqueue("dlv_old", "old", a, "main", "旧的", {"from_session": a, "from_title": "甲", "hop": 1}, 1, "comm", False)
    r = app.comm.deliver(a, "main", "新的")
    assert r["status"] == "queued"
    await settle(app)
    assert [x["content"] for x in comm_msgs(app, "main")] == ["旧的", "新的"]


# ---------- hop / 限速 ----------
async def test_hop_limit(app, rpc, fake_llm):
    turn_on(app)
    a = app.session_store.new_session("side", title="甲")
    b = app.session_store.new_session("side", title="乙")
    assert app.comm.deliver(a, b, "四层", {"hop": 4})["status"] in ("delivered", "queued")
    with pytest.raises(RpcError) as e:
        await rpc.call("comm.deliver", {"from_session": a, "to_session": b, "text": "五层", "meta": {"hop": 5, "client_msg_id": "h5"}})
    assert e.value.code == "hop_limit"
    with pytest.raises(RpcError) as e:  # 失败也落库：同 id 重放同一个错误
        await rpc.call("comm.deliver", {"from_session": a, "to_session": b, "text": "五层", "meta": {"hop": 5, "client_msg_id": "h5"}})
    assert e.value.code == "hop_limit"
    assert app.db.one("SELECT status, error FROM comm_deliveries WHERE client_msg_id='h5'")["status"] == "failed"
    await settle(app)
    # 乙这轮是 hop=4 的消息触发的：模型再转发就是 5，回 hop_limit
    fake_llm.push(tool_call("comm__send", to="甲", message="再转一次"), "好")
    app.comm.deliver(a, b, "又一条四层", {"hop": 4})
    await settle(app)
    res = app.db.all("SELECT content FROM messages WHERE session_id=? AND role='tool'", (b,))
    assert any("hop_limit" in r["content"] for r in res)
    # 没给 hop：取发送方当前入站消息的 hop + 1（用户发的为 0）
    assert app.comm._hop_of_turn(b) == 4
    assert app.comm._hop_of_turn("main") == 0


async def test_rate_limit_per_pair(app):
    turn_on(app)
    a = app.session_store.new_session("side", title="甲")
    b = app.session_store.new_session("side", title="乙")
    c = app.session_store.new_session("side", title="丙")
    for i in range(6):
        app.comm.deliver(a, b, f"第{i}条")
    with pytest.raises(cm.CommError) as e:
        app.comm.deliver(a, b, "第七条", {"client_msg_id": "r7"})
    assert e.value.code == "rate_limited"
    assert app.db.one("SELECT 1 AS x FROM comm_deliveries WHERE client_msg_id='r7'") is None  # 限速不落库，稍后可用同 id 重试
    assert app.comm.deliver(a, c, "别的会话不受影响")["status"] in ("delivered", "queued")
    assert app.comm.deliver(b, a, "反方向是另一对")["status"] in ("delivered", "queued")
    await settle(app)


# ---------- 空闲通知 ----------
async def test_notify_when_idle_once(app, fake_llm):
    turn_on(app)
    gate = hold(fake_llm)
    a = app.session_store.new_session("side", title="甲")
    t = asyncio.ensure_future(app.agent.run_turn("HOLD 主聊天在忙", session_id="main"))
    for _ in range(100):
        await asyncio.sleep(0.01)
        if app.agent.busy("main"):
            break
    r = app.comm.deliver(a, "main", "做完告诉我", {"notify_when_idle": True})
    assert r["status"] == "queued"
    gate.set()
    await t
    await settle(app)
    idle = [x for x in comm_msgs(app, a) if json.loads(x["meta"])["origin"] == "comm_idle"]
    assert len(idle) == 1 and "主要聊天（main）已完成" in idle[0]["content"]
    assert json.loads(idle[0]["meta"])["comm"]["from_session"] == "main"
    # 排队那条之后才通知：主聊天里的跨会话消息早于甲收到的通知
    assert comm_msgs(app, "main")[0]["created_at"] < idle[0]["created_at"]
    await app.agent.run_turn("再来一轮", session_id="main")
    await settle(app)
    assert len([x for x in comm_msgs(app, a) if json.loads(x["meta"])["origin"] == "comm_idle"]) == 1  # 一次性


# ---------- 地址（§2.5） ----------
def test_slug():
    assert cm.slug("查一下：明天的天气！") == "查一下明天的天气"
    assert cm.slug("Weekly Report, v2") == "weekly-report-v2"
    assert len(cm.slug("长" * 40)) == 24


async def test_address_resolution(app):
    turn_on(app)
    ag = app.agent
    x1 = ag.app.session_store.new_session("side", title="旅行计划")
    x2 = ag.app.session_store.new_session("side", title="旅行计划！")
    solo = ag.app.session_store.new_session("side", title="Weekly Report")
    sub = ag.app.session_store.new_session("subagent", title="子任务", parent_id=x1, depth=1)
    addrs = app.comm.addresses()
    assert addrs["main"] == "main" and addrs[solo] == "weekly-report"
    assert addrs[x1] == f"旅行计划#{x1[-4:]}" and addrs[x2] == f"旅行计划#{x2[-4:]}"  # 重名加 # + session_id 末 4 位
    r = app.comm.resolve
    assert r("main", solo) == "main" and r(solo, "main") == solo and r("weekly-report", "main") == solo
    assert r("Weekly Report", "main") == solo  # 按 slug 认
    assert r(addrs[x2], "main") == x2
    assert r("parent", sub) == x1
    with pytest.raises(cm.CommError) as e:
        r("旅行计划", "main")
    assert e.value.code == "ambiguous" and {c["session_id"] for c in e.value.candidates} == {x1, x2}
    with pytest.raises(cm.CommError) as e:
        r("没有这个", "main")
    assert e.value.code == "not_found"
    with pytest.raises(cm.CommError) as e:
        r("parent", "main")
    assert e.value.code == "not_found"
    # 工具里 ambiguous 带候选
    from pam.base.tool_api import ToolContext

    out = await cm._send(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"to": "旅行计划", "message": "hi"})
    assert out["error"] == "ambiguous" and len(out["candidates"]) == 2


# ---------- 允许 / 拒绝（§2.2）与已归档 ----------
async def test_matrix_and_archived(app, rpc):
    turn_on(app)
    ag = app.agent
    p1 = ag.app.session_store.new_session("side", title="父一")
    p2 = ag.app.session_store.new_session("side", title="父二")
    s1 = ag.app.session_store.new_session("subagent", title="子一", parent_id=p1, depth=1)
    s2 = ag.app.session_store.new_session("subagent", title="子二", parent_id=p1, depth=1)
    s3 = ag.app.session_store.new_session("subagent", title="子三", parent_id=p2, depth=1)
    grp = ag.app.session_store.new_session("group", title="群")
    wf = ag.app.session_store.new_session("workflow", title="步骤", parent_id=p1)
    goal = ag.app.session_store.new_session("goal", title="目标会话")
    ok = app.comm.check_pair
    S = app.comm._session
    ok(S(s1), S(goal))  # 任意 → 目标/旁聊/主聊天
    ok(S(p1), S(s1))  # 父 → 子
    ok(S(s2), S(s1))  # 兄弟 → 子
    for src, dst, code in ((p2, s1, "not_allowed"), (s3, s1, "not_allowed"), (p1, grp, "use_groups_post"), (p1, wf, "not_allowed"), (p1, p1, "bad_request")):
        with pytest.raises(cm.CommError) as e:
            ok(S(src), S(dst))
        assert e.value.code == code, (src, dst)
    member = ag.app.session_store.new_session("group_member", title="成员", parent_id=grp)
    ok(S(grp), S(member))  # 群内工作会话只收所在群的投递
    with pytest.raises(cm.CommError):
        ok(S(p1), S(member))
    # 已归档
    await rpc.call("session.archive", {"session_id": p2})
    with pytest.raises(RpcError) as e:
        await rpc.call("comm.deliver", {"from_session": p1, "to_session": p2, "text": "在吗"})
    assert e.value.code == "session_archived"
    assert S(p2)["archived"]  # 投递不会把它恢复
    listed = {x["session_id"] for x in app.comm.list_for(p1)}
    assert p2 not in listed and grp not in listed and wf not in listed and s3 not in listed and p1 not in listed
    assert {"main", s1, goal} <= listed
    with pytest.raises(RpcError) as e:
        await rpc.call("comm.deliver", {"from_session": p1, "to_session": "ses_nope", "text": "在吗"})
    assert e.value.code == "not_found"
    await settle(app)


# ---------- 模型工具 ----------
async def test_tool_send_list_read(app, fake_llm):
    turn_on(app)
    ag = app.agent
    side = ag.app.session_store.new_session("side", title="写周报")
    ag.app.session_store.add_message(side, "user", "帮我写周报")
    ag.app.session_store.add_message(side, "assistant", "周报写好了")
    ag.app.session_store.add_message(side, "user", "隐藏的", meta={"hidden": True})
    fake_llm.push(tool_call("comm__list"), tool_call("comm__read", session_id="写周报"),
                  tool_call("comm__send", to="写周报", message="周报再加一段风险", summary="加风险"), "已经转过去了")
    await ag.run_turn("让写周报那边加一段风险", session_id="main")
    tools = app.db.all("SELECT name, content FROM messages WHERE session_id='main' AND role='tool' ORDER BY created_at, rowid")
    listed = json.loads(tools[0]["content"])["sessions"]
    assert any(x["address"] == "写周报" and x["session_id"] == side and x["busy"] is False for x in listed)
    read = json.loads(tools[1]["content"])
    assert [m["text"] for m in read["messages"]] == ["帮我写周报", "周报写好了"]
    sent = json.loads(tools[2]["content"])
    assert sent["status"] in ("delivered", "queued") and sent["delivery_id"]
    await settle(app)
    got = comm_msgs(app, side)
    assert len(got) == 1 and got[0]["content"] == "周报再加一段风险"
    meta = json.loads(got[0]["meta"])["comm"]
    assert meta["from_session"] == "main" and meta["from_title"] == "主要聊天" and meta["from_address"] == "main" and meta["hop"] == 1
    # 同一次工具调用重放：同一条 delivery
    row = app.db.one("SELECT client_msg_id FROM comm_deliveries WHERE delivery_id=?", (sent["delivery_id"],))
    assert row["client_msg_id"].startswith("main:")
    again = app.comm.deliver("main", side, "周报再加一段风险", {"client_msg_id": row["client_msg_id"]})
    assert again["delivery_id"] == sent["delivery_id"]
    await settle(app)
    assert len(comm_msgs(app, side)) == 1


async def test_tool_rejects_credential_surrogate(app):
    turn_on(app)
    from pam.base.tool_api import ToolContext

    side = app.session_store.new_session("side", title="甲")
    out = await cm._send(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"to": side, "message": "密码是 hsurr:abc123"})
    assert out["error"] == "credential_surrogate"
    assert app.db.one("SELECT COUNT(*) AS n FROM comm_deliveries")["n"] == 0


# ---------- 关了再开，数据还在（modules.md 清单第 6 条） ----------
async def test_off_then_on_keeps_data(app, rpc):
    turn_on(app)
    side = app.session_store.new_session("side", title="写周报")
    r = app.comm.deliver(side, "main", "周报好了")
    await settle(app)
    turn_on(app, False)
    with pytest.raises(RpcError) as e:
        await rpc.call("comm.linked", {"session_id": "main"})
    assert e.value.code == "module_disabled"
    # 历史照常可读，origin / meta.comm 还在（客户端据此退化成「来自 X：」）
    h = (await rpc.call("chat.history", {"session_id": "main"}))["messages"]
    assert next(m for m in h if m["message_id"] == r["message_id"])["meta"]["comm"]["from_title"] == "写周报"
    # 关着时排队的不丢：直接塞一条排队的，回合结束也不投
    app.comm._enqueue("dlv_wait", "wait", side, "main", "关着时排队的", {"from_session": side, "from_title": "写周报", "hop": 1}, 1, "comm", False)
    await app.agent.run_turn("你好", session_id="main")
    await settle(app)
    assert app.db.one("SELECT status FROM comm_deliveries WHERE delivery_id='dlv_wait'")["status"] == "queued"
    turn_on(app)
    assert [x["session_id"] for x in (await rpc.call("comm.linked", {"session_id": "main"}))["sessions"]] == [side]
    assert app.db.one("SELECT status FROM comm_deliveries WHERE delivery_id=?", (r["delivery_id"],))["status"] == "delivered"
    await app.agent.run_turn("再来", session_id="main")
    await settle(app)
    assert app.db.one("SELECT status FROM comm_deliveries WHERE delivery_id='dlv_wait'")["status"] == "delivered"  # 打开后下一次回合结束接着投


# ---------- 重启后排队的照原顺序投出 ----------
async def test_resume_after_restart(app, fake_llm):
    from pam.app import App

    turn_on(app)
    a = app.session_store.new_session("side", title="甲")
    b = app.session_store.new_session("side", title="乙")
    info = lambda s: {"from_session": s, "from_title": "x", "hop": 1}  # noqa: E731
    # 上次进程排进队、还没投出去就退出了（直接写库模拟：没有回合结束来触发）
    for did, src, dst, text in (("d1", a, "main", "第一条"), ("d2", b, "main", "第二条"), ("d3", "main", a, "给甲的"), ("d4", a, "main", "第三条")):
        app.comm._enqueue(did, did, src, dst, text, info(src), 1, "comm", False)
    await app.close()
    app2 = App(app.cfg, llm=fake_llm)
    app2.init()
    try:
        assert app2.comm.resume() == ["d1", "d3"]  # 每个接收方先投最早的一条，空闲的立刻开轮
        await settle(app2)
        assert [r["content"] for r in comm_msgs(app2, "main")] == ["第一条", "第二条", "第三条"]
        assert [r["content"] for r in comm_msgs(app2, a)] == ["给甲的"]
        assert {r["status"] for r in app2.db.all("SELECT status FROM comm_deliveries")} == {"delivered"}
    finally:
        await app2.close()
        app.db = app2.db  # 夹具收尾再 close 一次也无妨


async def test_resume_skips_when_off_and_runs_on_enable(app):
    side = app.session_store.new_session("side", title="甲")
    app.comm._enqueue("q1", "q1", side, "main", "关着时留下的", {"from_session": side, "from_title": "甲", "hop": 1}, 1, "comm", False)
    assert app.comm.resume() == []  # 模块关着不扫
    assert app.db.one("SELECT status FROM comm_deliveries WHERE delivery_id='q1'")["status"] == "queued"
    turn_on(app)  # 打开时扫一次（modules.updated）
    await settle(app)
    assert app.db.one("SELECT status FROM comm_deliveries WHERE delivery_id='q1'")["status"] == "delivered"
    assert [r["content"] for r in comm_msgs(app, "main")] == ["关着时留下的"]


async def test_rpc_sessions(app, rpc):
    """comm.sessions RPC：模块开着返回可寻址会话列表。"""
    turn_on(app)
    side = app.session_store.new_session("side", title="旁聊甲")
    r = await rpc.call("comm.sessions", {"session_id": "main"})
    sids = [s["session_id"] for s in r["sessions"]]
    assert side in sids
    assert all(s["session_id"] != "main" for s in r["sessions"])  # 不含发送方自己
    # 支持 query 过滤
    r2 = await rpc.call("comm.sessions", {"session_id": "main", "query": "旁聊"})
    assert len(r2["sessions"]) >= 1
    r3 = await rpc.call("comm.sessions", {"session_id": "main", "query": "不存在xyz"})
    assert r3["sessions"] == []
