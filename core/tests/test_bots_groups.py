# 多 Bot（bots）与群聊（groups）可选模块（docs/design/collab.md §3、§5 第 1–2 条）：关着时隐藏；Bot 增改归档、主 Bot 不可删；
# 群聊 @ 路由、fanout、pass、post 上限、hop、停止、建群回滚；关了再开数据还在。投递走 session_comm 的 comm.deliver（测试里打开 session_comm）。
# 跑：PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_bots_groups.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json
import re

import pytest

from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.tools.aliases import expand_ns

ON = {"bots": True, "groups": True, "session_comm": True}


@pytest.fixture
def rpc(app):
    return Rpc(app, background=asyncio.ensure_future)


async def call(rpc, m, p=None):
    return await rpc.call(m, p or {})


async def err(rpc, m, p=None) -> str:
    with pytest.raises(RpcError) as e:
        await rpc.call(m, p or {})
    return e.value.code


def tc(name, **args):
    return {"text": "", "tool_calls": [(name, args)]}


def who(messages) -> str:
    m = re.search(r"你是 (.+?)，现在在群聊", messages[0]["content"])
    return m.group(1) if m else ""


async def until(cond, timeout=5.0):
    t0 = asyncio.get_event_loop().time()
    while not cond():
        if asyncio.get_event_loop().time() - t0 > timeout:
            raise AssertionError("等超时了")
        await asyncio.sleep(0.02)


def group_msgs(app, gsid):
    return app.db.all("SELECT content, json_extract(meta,'$.bot_id') AS bot FROM messages WHERE session_id=? AND role='assistant' ORDER BY created_at", (gsid,))


def deliveries(app):
    return app.db.all("SELECT d.*, g.hop AS hop, g.bot_id AS bot FROM group_deliveries g JOIN comm_deliveries d ON d.delivery_id=g.delivery_id ORDER BY g.created_at, g.rowid")


# ---------- 模块关着 ----------
async def test_modules_off_by_default(app, rpc):
    for m in ("bots.list", "bots.create", "groups.list", "groups.create"):
        assert await err(rpc, m, {"name": "x", "group_id": "g"}) == "module_disabled"
    assert await err(rpc, "groups.stop", {"group_id": "g"}) != "module_disabled"  # 停止类永远放行（T-106）
    from pam.base.tool_api import ToolContext

    names = [t["function"]["name"] for t in app.tools.openai_schemas(audience="side", app=app, ctx=ToolContext(session_id="main", audience="side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL))]
    assert not [n for n in names if n.startswith("groups__")]
    assert await err(rpc, "comm.deliver", {"from_session": "a", "to_session": "b", "text": "x"}) == "module_disabled"
    assert await err(rpc, "chat.stream", {"session_id": app.session_store.new_session("group", context={"group_id": "g"}), "text": "hi"}) == "module_disabled"


@pytest.mark.cfg(modules={"bots": True, "groups": True})  # 依赖 session_comm 关着：groups 也算关
async def test_groups_off_when_dependency_off(app, rpc):
    assert (await call(rpc, "bots.list"))["bots"][0]["is_main"] is True
    assert await err(rpc, "groups.list") == "module_disabled"


# ---------- bots ----------
@pytest.mark.cfg(modules=ON)
async def test_bots_crud_and_main(app, rpc, fake_llm):
    app.modules.set("skills", True)  # skill_search 归 skills 模块（默认关）；本用例要看它和 connector_search 随 pam 白名单下发
    bots = (await call(rpc, "bots.list"))["bots"]
    assert [b["bot_id"] for b in bots] == ["bot_main"] and bots[0]["name"] == app.persona.identity()["name"] and bots[0]["session_id"] == "main"
    r = (await call(rpc, "bots.create", {"name": " 研究员 ", "purpose": "查资料、写摘要", "label": "研究"}))["bot"]
    bid, sid = r["bot_id"], r["session_id"]
    assert r["name"] == "研究员" and r["purpose"] == "查资料、写摘要" and r["is_main"] is False
    assert "名字：研究员" in app.ws.read(f"bots/{bid}/IDENTITY.md") and app.ws.read(f"bots/{bid}/SOUL.md") and app.ws.read(f"bots/{bid}/MEMORY.md")
    s = app.session_store.session(sid)
    assert s["kind"] == "main" and s["context"]["bot_id"] == bid and s["title"] == "研究员"
    assert await err(rpc, "bots.create", {"name": "研究员"}) == "name_taken"
    assert await err(rpc, "bots.create", {"name": app.persona.identity()["name"]}) == "name_taken"
    # 改名同步 IDENTITY 名字行和主会话标题
    r = (await call(rpc, "bots.update", {"bot_id": bid, "name": "侦探", "purpose": "追线索", "tools": ["pam", "Browser"], "model": "m-x"}))["bot"]
    assert r["name"] == "侦探" and r["tools"] == ["browser", "pam"] and r["model"] == "m-x" and r["purpose"] == "追线索"
    assert "名字：侦探" in app.ws.read(f"bots/{bid}/IDENTITY.md") and app.session_store.session(sid)["title"] == "侦探"
    # 主 Bot：不能改名、不能归档、不能删
    assert await err(rpc, "bots.update", {"bot_id": "bot_main", "name": "新名字"}) == "bad_request"
    assert await err(rpc, "bots.archive", {"bot_id": "bot_main"}) == "main_bot"
    assert await err(rpc, "bots.delete", {"bot_id": "bot_main"}) == "main_bot"
    assert (await call(rpc, "bots.update", {"bot_id": "bot_main", "label": "管家"}))["bot"]["label"] == "管家"
    # 归档：列表不见、会话一并归档；恢复
    await call(rpc, "bots.archive", {"bot_id": bid})
    assert bid not in [b["bot_id"] for b in (await call(rpc, "bots.list"))["bots"]]
    assert bid in [b["bot_id"] for b in (await call(rpc, "bots.list", {"include_archived": True}))["bots"]]
    assert app.session_store.session(sid)["archived"] == 1
    await call(rpc, "bots.unarchive", {"bot_id": bid})
    assert app.session_store.session(sid)["archived"] == 0
    # Bot 主会话不进 sessions.list
    assert sid not in [x["session_id"] for x in (await call(rpc, "sessions.list"))["sessions"]]

    # 单聊用这个 Bot 的 IDENTITY / SOUL / MEMORY、名字、工具白名单和模型；主聊天不变
    app.ws.write(f"bots/{bid}/SOUL.md", "# SOUL\n侦探专用的说话方式\n")
    models: list = []
    orig = fake_llm.chat

    async def spy(messages, *, model=None, **kw):
        models.append(model)
        return await orig(messages, model=model, **kw)
    fake_llm.chat = spy
    fake_llm.push("你好")
    await app.agent.run_turn("在吗", session_id=sid)
    c = fake_llm.calls[-1]
    sysm = c["messages"][0]["content"]
    assert f"bots/{bid}/SOUL.md" in sysm and "侦探专用的说话方式" in sysm and "名字：侦探" in sysm
    # 保存的旧 namespace 白名单在下发 schema 时展开到新工具组，仍然不能漏出其他组。
    groups = {t["function"]["name"].split("__")[0] for t in c["tools"]}
    # connector_search 在聊天里改成按需（policies/tools.toml deferred_chat）：没加载时不下发，仍在白名单范围内
    assert {"exec", "memory", "context", "skill_search"} <= groups <= expand_ns(["pam", "browser"]) and "connector_search" not in groups
    assert models[-1] == "m-x"
    fake_llm.push("好")
    await app.agent.run_turn("在吗", session_id="main")
    c = fake_llm.calls[-1]
    assert "侦探专用的说话方式" not in c["messages"][0]["content"] and "bots/" not in c["messages"][0]["content"] and models[-1] is None


@pytest.mark.cfg(modules=ON)
async def test_bots_hidden_when_module_off(app, rpc, fake_llm):
    b = (await call(rpc, "bots.create", {"name": "小助手"}))["bot"]
    app.ws.write(f"bots/{b['bot_id']}/SOUL.md", "# SOUL\n小助手的口气\n")
    app.modules.set("bots", False)  # 关掉：数据还在，单聊不让发，拼提示回到主 Bot
    assert await err(rpc, "bots.list") == "module_disabled"
    assert await err(rpc, "chat.stream", {"session_id": b["session_id"], "text": "hi"}) == "module_disabled"
    assert app.db.one("SELECT 1 AS x FROM bots WHERE bot_id=?", (b["bot_id"],))
    assert "小助手的口气" not in app.agent.prompt.build_system(b["session_id"], "hi", None)
    app.modules.set("bots", True)
    assert b["bot_id"] in [x["bot_id"] for x in (await call(rpc, "bots.list"))["bots"]]


# ---------- groups ----------
async def _bots(rpc, *names):
    return [(await call(rpc, "bots.create", {"name": n}))["bot"]["bot_id"] for n in names]


async def _send(app, rpc, gsid, text, idle_s=10.0):
    """发一条群消息，等这一轮的群 turn_done。不设总时限（负载高时整轮可以很慢）：只在总线上连续 idle_s 秒没有任何事件时判失败，
    并带上群这一轮的状态，分得清是丢了事件还是单纯慢。"""
    done, progress = asyncio.Event(), asyncio.Event()

    def obs(ev):
        progress.set()
        if ev["event"] == "delta.turn_done" and ev["payload"]["session_id"] == gsid:
            done.set()
    app.bus.observe(obs)
    try:
        r = await call(rpc, "chat.stream", {"session_id": gsid, "text": text})
        while not done.is_set():
            progress.clear()
            waiters = [asyncio.ensure_future(done.wait()), asyncio.ensure_future(progress.wait())]
            fin, pend = await asyncio.wait(waiters, timeout=idle_s, return_when=asyncio.FIRST_COMPLETED)
            for w in pend:
                w.cancel()
            if not fin:
                g = app.groups.by_session(gsid)
                gid = g["group_id"] if g else None
                raise AssertionError(f"群 {gid} 连续 {idle_s}s 没有事件也没收到 turn_done：round={app.groups.round.get(gid)} "
                                     f"typing={app.groups.typing.get(gid)} deliveries="
                                     f"{app.db.all('SELECT bot_id, started_at, dropped FROM group_deliveries WHERE group_id=?', (gid,))}")
    finally:
        app.bus._observers.remove(obs)
    return r


@pytest.mark.cfg(modules=ON)
async def test_group_mention_routing_and_pass(app, rpc, fake_llm):
    a, b = await _bots(rpc, "阿甲", "阿乙")
    g = (await call(rpc, "groups.create", {"member_bot_ids": [a, b]}))["group"]
    assert g["display_name"] == "阿甲 和 阿乙" and g["name"] == "" and len(g["members"]) == 2
    assert app.session_store.session(g["session_id"])["kind"] == "group"
    assert g["session_id"] not in [s["session_id"] for s in (await call(rpc, "sessions.list"))["sessions"]]

    def resp(messages, role, tools):
        if not tools and messages[-1]["role"] == "tool":
            return "好"
        if messages[-1]["role"] == "tool":
            return "好"
        return tc("groups__post", text=f"{who(messages)}收到") if who(messages) == "阿甲" else tc("groups__pass", reason="不关我事")
    fake_llm.responder = resp
    # 没 @：两个都收到；阿乙 pass，群里只有阿甲的话
    r = await _send(app, rpc, g["session_id"], "大家好")
    assert sorted(r["routed"]) == sorted([a, b])
    assert [(m["content"], m["bot"]) for m in group_msgs(app, g["session_id"])] == [("阿甲收到", a)]
    # 只 @ 阿乙：只投给它
    n0 = len(deliveries(app))
    r = await _send(app, rpc, g["session_id"], "@阿乙 你看看")
    assert r["routed"] == [b] and [d["bot"] for d in deliveries(app)[n0:]] == [b]
    # 群内工作会话里有提示块 group_member 和群里的记录；用户看不到工作会话
    w = app.db.one("SELECT session_id FROM sessions WHERE kind='group_member' AND json_extract(context,'$.bot_id')=?", (b,))["session_id"]
    call_b = next(c for c in reversed(fake_llm.calls) if who(c["messages"]) == "阿乙")
    assert "群成员：阿甲、阿乙" in call_b["messages"][0]["content"] and "groups__post" in [t["function"]["name"] for t in call_b["tools"]]
    assert "阿甲：阿甲收到" in json.dumps(call_b["messages"], ensure_ascii=False)
    assert w not in [s["session_id"] for s in (await call(rpc, "sessions.list"))["sessions"]]
    # history 带 bot_id
    h = (await call(rpc, "groups.history", {"group_id": g["group_id"]}))["messages"]
    assert [m.get("bot_id") for m in h if m["role"] == "assistant"] == [a]
    h2 = (await call(rpc, "chat.history", {"session_id": g["session_id"]}))["messages"]
    assert [m.get("bot_id") for m in h2 if m["role"] == "assistant"] == [a]
    # 群里不支持附件、引用、斜杠命令
    assert await err(rpc, "chat.stream", {"session_id": g["session_id"], "text": "/status"}) == "bad_request"
    # 只拦真命令名；/路径、「/ 和 \\ 有啥区别」不是命令，原样交给成员（unify-structured-fields）
    for t in ("/Users/me/Downloads 里这个文件帮我看看", "/ 和 \\ 有啥区别"):
        r = await _send(app, rpc, g["session_id"], t)
        assert sorted(r["routed"]) == sorted([a, b])
    # 工具只在群内工作会话里下发
    assert not [t for t in app.tools.openai_schemas(audience="side", app=app, ctx=__import__("pam.base.tool_api", fromlist=["ToolContext"]).ToolContext(session_id="main", audience="side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)) if t["function"]["name"].startswith("groups__")]


@pytest.mark.cfg(modules=ON)
async def test_group_fanout_limits(app, rpc, fake_llm):
    ids = await _bots(rpc, "一号", "二号", "三号", "四号", "五号")
    g = (await call(rpc, "groups.create", {"name": "大群", "member_bot_ids": ["bot_main", *ids]}))["group"]
    fake_llm.responder = lambda m, r, t: tc("groups__pass") if t else "好"
    # 还没人发过言：成员 6 > fanout_max 4，只给主 Bot（主 Bot 在群里）
    r = await _send(app, rpc, g["session_id"], "随便聊聊")
    assert r["routed"] == ["bot_main"]
    # 最近 3 条 Bot 发言的作者 + 主 Bot
    for bid in (ids[0], ids[3], ids[3], ids[4]):
        app.session_store.add_message(g["session_id"], "assistant", "嗯", meta={"bot_id": bid})
    r = await _send(app, rpc, g["session_id"], "接着说")
    assert sorted(r["routed"]) == sorted([ids[3], ids[4], "bot_main"])
    # @ 了就只给被 @ 的，不受 fanout 限制
    r = await _send(app, rpc, g["session_id"], "@二号 @一号 你俩")
    assert r["routed"] == [ids[1], ids[0]]


@pytest.mark.cfg(modules=ON)
async def test_group_post_limit_and_hop(app, rpc, fake_llm):
    a, b = await _bots(rpc, "阿甲", "阿乙")
    g = (await call(rpc, "groups.create", {"member_bot_ids": [a, b]}))["group"]
    results: list = []

    # 阿甲连发三条：第三条被每轮上限挡住
    def spam(messages, role, tools):
        if messages[-1]["role"] == "tool":
            results.append(json.loads(messages[-1]["content"]))
            n = sum(1 for m in messages if m["role"] == "tool")
            return tc("groups__post", text=f"第{n + 1}条") if n < 3 else "完"
        return tc("groups__post", text="第1条")
    fake_llm.responder = spam
    await _send(app, rpc, g["session_id"], "@阿甲 说三句")
    assert [m["content"] for m in group_msgs(app, g["session_id"])] == ["第1条", "第2条"]
    assert results[-1]["error"] == "post_limit"

    # 互相 @：每次 hop + 1，到 max_hop（4）为止；没 @ 不叫醒别人
    results.clear()

    def relay(messages, role, tools):
        me = who(messages)
        if messages[-1]["role"] == "tool":
            results.append(json.loads(messages[-1]["content"]))
            return "好"
        return tc("groups__post", text="@阿乙 该你了" if me == "阿甲" else "@阿甲 该你了")
    fake_llm.responder = relay
    await _send(app, rpc, g["session_id"], "@阿甲 开始接力")
    hops = [d["hop"] for d in deliveries(app)][-4:]
    assert hops == [1, 2, 3, 4]
    assert any("not_woken" in r for r in results)  # 第 5 跳被 hop_limit 挡住
    n0 = len(deliveries(app))
    fake_llm.responder = lambda m, r, t: "好" if m[-1]["role"] == "tool" else tc("groups__post", text="说完了")
    await _send(app, rpc, g["session_id"], "@阿甲 一句话")
    assert [d["bot"] for d in deliveries(app)[n0:]] == [a]


@pytest.mark.cfg(modules=ON)
async def test_group_stop(app, rpc, fake_llm):
    a, b = await _bots(rpc, "阿甲", "阿乙")
    g = (await call(rpc, "groups.create", {"member_bot_ids": [a, b]}))["group"]
    gate = asyncio.Event()
    typing: list = []
    app.bus.observe(lambda ev: typing.append(ev["payload"]["bot_ids"]) if ev["event"] == "groups.typing" else None)

    async def hook(messages):
        await gate.wait()
    fake_llm.hook = hook
    done = asyncio.Event()
    statuses = []

    def obs(ev):
        if ev["event"] == "delta.turn_done" and ev["payload"]["session_id"] == g["session_id"]:
            statuses.append(ev["payload"]["status"])
            done.set()
    app.bus.observe(obs)
    await call(rpc, "chat.stream", {"session_id": g["session_id"], "text": "大家好"})
    await until(lambda: typing and len(typing[-1]) == 2)
    assert (await call(rpc, "groups.get", {"group_id": g["group_id"]}))["group"]["typing"] == [a, b]
    stopped = (await call(rpc, "chat.cancel", {"session_id": g["session_id"]}))
    assert stopped == {}
    await asyncio.wait_for(done.wait(), 5)
    assert typing[-1] == [] and statuses == ["cancelled"]
    assert not group_msgs(app, g["session_id"])
    fake_llm.hook = None
    gate.set()
    # 没有在跑的：groups.stop 也收尾
    assert (await call(rpc, "groups.stop", {"group_id": g["group_id"]}))["stopped"] == []


@pytest.mark.cfg(modules=ON)
async def test_group_create_atomic_and_members(app, rpc, fake_llm):
    (a,) = await _bots(rpc, "阿甲")
    # 重名的新 Bot 直接选已有的；少于 1 个 Bot 不让建
    r = await call(rpc, "groups.create", {"member_bot_ids": [], "new_bots": [{"name": "阿甲"}, {"name": "新来的"}]})
    assert [m["name"] for m in r["group"]["members"]] == ["阿甲", "新来的"] and [b["name"] for b in r["created_bots"]] == ["新来的"]
    assert await err(rpc, "groups.create", {"member_bot_ids": []}) == "group_needs_bot"
    # 已归档的 Bot：重名或直接选中都回 bot_archived（客户端问要不要恢复）；恢复后就能建
    (z,) = await _bots(rpc, "老将")
    await call(rpc, "bots.archive", {"bot_id": z})
    assert await err(rpc, "groups.create", {"new_bots": [{"name": "老将"}]}) == "bot_archived"
    assert await err(rpc, "groups.create", {"member_bot_ids": [z]}) == "bot_archived"
    await call(rpc, "bots.unarchive", {"bot_id": z})
    assert (await call(rpc, "groups.create", {"new_bots": [{"name": "老将"}]}))["created_bots"] == []
    n_bots = len((await call(rpc, "bots.list", {"include_archived": True}))["bots"])

    # 建群失败：刚建的 Bot 回滚掉
    real = app.groups._insert

    def boom(name, ids):
        raise RuntimeError("disk full")
    app.groups._insert = boom
    assert await err(rpc, "groups.create", {"member_bot_ids": [a], "new_bots": [{"name": "临时工"}]}) == "group_create_failed"
    assert len((await call(rpc, "bots.list", {"include_archived": True}))["bots"]) == n_bots
    assert not any("临时工" in p.read_text() for p in app.ws.path("bots").glob("*/IDENTITY.md"))
    # 回滚也失败
    real_delete = app.bots.delete
    app.bots.delete = lambda bid: (_ for _ in ()).throw(RuntimeError("locked"))
    with pytest.raises(RpcError) as e:
        await rpc.call("groups.create", {"member_bot_ids": [a], "new_bots": [{"name": "临时工"}]})
    assert e.value.code == "group_rollback_failed" and "临时工" in str(e.value)
    app.groups._insert, app.bots.delete = real, real_delete
    assert not app.db.one("SELECT 1 AS x FROM groups g JOIN group_members m ON m.group_id=g.group_id JOIN bots b ON b.bot_id=m.bot_id WHERE b.name='临时工'")

    # 改名、成员增减（移除到 0 不让）、归档；发消息自动恢复
    gid = r["group"]["group_id"]
    assert (await call(rpc, "groups.update", {"group_id": gid, "name": "小组"}))["group"]["display_name"] == "小组"
    assert (await call(rpc, "groups.update", {"group_id": gid, "name": ""}))["group"]["display_name"] == "阿甲 和 新来的"
    new = r["created_bots"][0]["bot_id"]
    await call(rpc, "groups.remove_members", {"group_id": gid, "bot_ids": [new]})
    assert await err(rpc, "groups.remove_members", {"group_id": gid, "bot_ids": [a]}) == "group_needs_bot"
    g = (await call(rpc, "groups.add_members", {"group_id": gid, "bot_ids": ["bot_main"]}))["group"]
    assert [m["bot_id"] for m in g["members"]] == [a, "bot_main"]
    await call(rpc, "groups.archive", {"group_id": gid})
    assert gid not in [x["group_id"] for x in (await call(rpc, "groups.list"))["groups"]]
    fake_llm.responder = lambda m, r_, t: tc("groups__pass") if t else "好"
    await _send(app, rpc, g["session_id"], "还在吗")
    assert gid in [x["group_id"] for x in (await call(rpc, "groups.list"))["groups"]]
    # 在群里的 Bot 不能删（只给回滚用）
    assert await err(rpc, "bots.delete", {"bot_id": a}) == "bad_request"


@pytest.mark.cfg(modules=ON)
async def test_off_then_on_keeps_data(app, rpc, fake_llm):
    """关掉 groups / bots 不删数据：Bot、群、成员、群消息都在；打开后原样回来、还能接着聊。"""
    a, b = await _bots(rpc, "阿甲", "阿乙")
    g = (await call(rpc, "groups.create", {"name": "老群", "member_bot_ids": [a, b]}))["group"]
    fake_llm.responder = lambda m, r, t: "好" if m[-1]["role"] == "tool" else (tc("groups__post", text="在") if who(m) == "阿甲" else tc("groups__pass"))
    await _send(app, rpc, g["session_id"], "在吗")
    before = (await call(rpc, "groups.history", {"group_id": g["group_id"]}))["messages"]
    app.modules.set("groups", False)
    assert await err(rpc, "groups.list") == "module_disabled"
    assert await err(rpc, "chat.stream", {"session_id": g["session_id"], "text": "hi"}) == "module_disabled"
    app.modules.set("bots", False)  # bots 关着时 groups 也算关
    assert app.modules.enabled("groups") is False
    app.modules.set("bots", True)
    app.modules.set("groups", True)
    g2 = (await call(rpc, "groups.get", {"group_id": g["group_id"]}))["group"]
    assert g2["name"] == "老群" and [m["bot_id"] for m in g2["members"]] == [a, b]
    assert (await call(rpc, "groups.history", {"group_id": g["group_id"]}))["messages"] == before
    r = await _send(app, rpc, g["session_id"], "又来了")
    assert sorted(r["routed"]) == sorted([a, b])


@pytest.mark.cfg(modules=ON)
async def test_group_delivery_dedup(app, rpc, fake_llm):
    """同一条群消息对同一个 Bot 只投一次（client_msg_id = 群消息 id:bot_id，comm.deliver 去重）。"""
    (a,) = await _bots(rpc, "阿甲")
    g = (await call(rpc, "groups.create", {"member_bot_ids": [a]}))["group"]
    row = app.groups._row(g["group_id"])
    bots = await app.groups.bots_map()
    fake_llm.responder = lambda m, r, t: tc("groups__pass") if t else "好"
    mid = app.session_store.add_message(g["session_id"], "user", "一条")
    r1 = await app.groups._deliver(row, bots[a], bots, mid, mid, 1)
    r2 = await app.groups._deliver(row, bots[a], bots, mid, mid, 1)
    assert r1["delivery_id"] == r2["delivery_id"]
    assert app.db.one("SELECT COUNT(*) AS n FROM group_deliveries WHERE root_message_id=?", (mid,))["n"] == 1


@pytest.mark.cfg(modules=ON)
@pytest.mark.parametrize("lang,notice", [
    ("zh", "只有主助理能修改你的资料，其他助理可以在各自的记忆里记录。"),
    ("en", "Only the main assistant can edit your profile. Other assistants can use their own memory."),
])
async def test_only_main_bot_writes_user_md(app, rpc, monkeypatch, lang, notice):
    from pam.tools.file.local import edit_local as _edit, write_local as _write
    from pam.base.tool_api import ToolContext

    monkeypatch.setattr(app.tool_executor, "was_read", lambda sid, rel: True)
    b = (await call(rpc, "bots.create", {"name": "小助手"}))["bot"]
    app.cfg.language = lang
    before = app.ws.read("USER.md")
    bot_ctx = ToolContext(session_id=b["session_id"], audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    with pytest.raises(PermissionError, match=f"^{re.escape(notice)}$"):
        await _write(app, bot_ctx, {"path": "USER.md", "content": "改掉"}, app.tool_executor)
    with pytest.raises(PermissionError, match=f"^{re.escape(notice)}$"):
        await _edit(app, bot_ctx, {"path": "./USER.md", "old_string": "x", "new_string": "y"}, app.tool_executor)
    w = app.groups.worker(app.groups._row((await call(rpc, "groups.create", {"member_bot_ids": [b["bot_id"]]}))["group"]["group_id"]), b["bot_id"])
    with pytest.raises(PermissionError, match=f"^{re.escape(notice)}$"):
        await _write(app, ToolContext(session_id=w, audience="side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"path": "USER.md", "content": "改掉"}, app.tool_executor)
    assert app.ws.read("USER.md") == before
    # 自己的 MEMORY.md 能写；主 Bot 不受这条限制（主聊天的 USER.md 仍按 memory 的唯一写手规则走）
    r = await _write(app, bot_ctx, {"path": f"bots/{b['bot_id']}/MEMORY.md", "content": "# MEMORY\n记一条\n"}, app.tool_executor)
    assert r["path"].endswith("MEMORY.md")
    from pam.base import design

    monkeypatch.setattr(design, "policy", lambda d, _p=design.policy: type("P", (), {"get": lambda self, k, dflt=None: False if k == "note.single_writer" else _p(d).get(k, dflt)})())
    await _write(app, ToolContext(session_id="main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"path": "USER.md", "content": "主 Bot 写的"}, app.tool_executor)
    assert "主 Bot 写的" in app.ws.read("USER.md")
