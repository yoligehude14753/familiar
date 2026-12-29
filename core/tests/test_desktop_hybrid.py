# 桌面混合执行集成：两套临时 Core 通过真实 Noise/HTTP 通道通信。
# 运行：cd core && uv run pytest tests/test_desktop_hybrid.py
# 依赖：pytest/aiohttp，使用 FakeLLM 与临时密钥，不连接线上或真实模型。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json
import secrets
import sys

import pytest
from aiohttp.test_utils import TestClient, TestServer

from conftest import FakeLLM
from pam.base import oscompat
from pam.app import App
from pam.conf.config import load_config
from pam.entry.gateway import Gateway
from pam.hybrid.remote import RemoteError
from pam.base.tool_api import Tool, ToolContext


def make_app(root, local=False):
    root.mkdir()
    (root / "config.toml").write_text('[modules]\ndesk_hybrid = true\n[desktop]\nruntime = "' + ("local" if local else "cloud") + '"\n')
    app = App(load_config(root), llm=FakeLLM())
    app.init()
    return app


@pytest.fixture
async def pair(tmp_path):
    cloud = make_app(tmp_path / "cloud")
    local = make_app(tmp_path / "mac", True)
    key = secrets.token_hex(32)
    keys = cloud.cfg.data_dir / "hybrid-keys"
    keys.mkdir()
    (keys / "mac-local.key").write_text(key)
    local.hybrid.options.node_key_file.write_text(key)
    server = TestServer(Gateway(cloud).make_app())
    await server.start_server()
    cloud.cfg.gw_port = server.port
    local.hybrid.options.cloud_urls = [str(server.make_url("/")).rstrip("/")]
    local.cfg.core_role = "hybrid"
    # 睡眠交接默认 2.25 s 按真实时钟截止，负载高时 release 来不及会误报 handoff_incomplete；
    # 这里不限时，截止时的行为单独由 test_sleep_budget_exhausted_reports_handoff_incomplete 覆盖
    local.hybrid.sleep_budget_s = None
    yield local, cloud
    await local.hybrid.stop()
    for task in list(local.agent.turns.tasks().values()):
        task.cancel()
    for task in list(cloud.agent.turns.tasks().values()):
        task.cancel()
    await asyncio.gather(*list(local.agent.turns.tasks().values()), *list(cloud.agent.turns.tasks().values()), return_exceptions=True)
    await server.close()
    await local.close()
    await cloud.close()


def install(local, cloud, handler, approval="never"):
    async def forbidden(*_):
        raise AssertionError("云端工具不能在 Mac 执行")
    params = {"type": "object", "properties": {"value": {"type": "string"}}}
    local_tool = Tool("test.cloud", "test", params, forbidden, approval=approval)
    cloud_tool = Tool("test.cloud", "test", params, handler, approval=approval)
    local_tool.placement = cloud_tool.placement = "cloud"
    local.tools.register(local_tool)
    cloud.tools.register(cloud_tool)


async def test_remote_tool_uses_shadow_and_private_outbox(pair):
    local, cloud = pair
    hits = []
    async def handler(app, ctx, args):
        assert local.db.one("SELECT type FROM events WHERE json_extract(payload,'$.tool_call_id')='call_0' AND type='delta.tool_started'")
        hits.append(ctx.session_id)
        app.bus.emit("delta.tool_completed", {"session_id": ctx.session_id, "secret": "private payload"})
        return {"answer": args["value"]}
    install(local, cloud, handler)
    result = await asyncio.wait_for(local.tool_executor.exec_tool("call_0", "test.cloud", {"value": "hello"}, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), ""), 10)
    assert result["status"] == "ok" and "hello" in result["content"]
    assert len(hits) == 1 and hits[0].startswith("rc:mac-local:")
    assert cloud.session_store.history("main") == []
    assert not cloud.db.one("SELECT 1 FROM events WHERE payload LIKE '%private payload%'")
    assert local.db.one("SELECT COUNT(*) n FROM messages WHERE role='tool'")["n"] == 1
    assert local.db.one("SELECT state FROM pending_remote_calls")["state"] == "done"
    events = local.db.all("SELECT type, ts, payload FROM events WHERE json_extract(payload,'$.tool_call_id')='call_0'"
                          " AND type IN ('delta.tool_started','delta.tool_completed') ORDER BY seq")
    assert [e["type"] for e in events] == ["delta.tool_started", "delta.tool_completed"]
    assert events[0]["ts"] <= events[1]["ts"]
    assert json.loads(events[0]["payload"])["args"] == result["args"] == {"value": "hello"}


async def test_turn_tools_waits_for_start_before_fast_local_call(app, fake_llm, monkeypatch):
    """同步 emit 遇写锁会排队。即使工具立即返回，开始事件也必须已经可读。"""
    from conftest import tool_call
    from pam.entry.rpc import Rpc

    pending = []
    emit = app.bus.emit

    def defer_start(kind, payload, **kw):
        if kind == "delta.tool_started":
            pending.append((kind, payload))
            return {"pending": True}
        return emit(kind, payload, **kw)

    monkeypatch.setattr(app.bus, "emit", defer_start)
    fake_llm.push(tool_call("memory__search", queries=["晨间安排"]), "查过了。")
    turn = await app.agent.run_turn("查一下晨间安排", session_id="main")
    for event in pending:
        emit(*event)
    call = turn["tool_calls"][0]
    rows = app.db.all("SELECT type, payload FROM events WHERE json_extract(payload,'$.tool_call_id')=?"
                      " AND type IN ('delta.tool_started','delta.tool_completed') ORDER BY seq", (call["id"],))
    assert [r["type"] for r in rows] == ["delta.tool_started", "delta.tool_completed"]
    assert json.loads(rows[0]["payload"])["args"]["queries"] == ["晨间安排"]
    hist = await Rpc(app, background=lambda c: None).call("chat.history", {"session_id": "main"}, None)
    item = next(t for m in hist["messages"] for t in m.get("tools", []) if t["tool_call_id"] == call["id"])
    assert item["started_at"] <= item["ended_at"]


async def test_hybrid_recovered_result_finishes_one_pending_start(pair):
    local, _ = pair
    await local.bus.emit_async("delta.tool_started", {"session_id": "main", "tool_call_id": "resume", "name": "test.cloud",
                                                      "args": {"value": "resume"}})
    with local.db.write() as c:
        c.execute("INSERT INTO pending_remote_calls(rc_id,tool_call_id,session_id,owner_epoch,name,args,state,result_message_id,created_at)"
                  " VALUES('rc_resume','resume','main',1,'test.cloud','{}','sent','msg_resume',1)")
    for _ in range(2):
        await local.hybrid.complete("rc_resume", {"status": "ok", "content": "done"})
    rows = local.db.all("SELECT type, ts FROM events WHERE json_extract(payload,'$.tool_call_id')='resume' ORDER BY seq")
    assert [r["type"] for r in rows] == ["delta.tool_started", "delta.tool_completed"]
    assert rows[0]["ts"] <= rows[1]["ts"]


async def test_turn_tools_cancellation_during_completion_commits_once(app, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    emit = app.bus.emit_async

    async def pause_completion(kind, payload, **kw):
        if kind == "delta.tool_completed" and payload.get("status") == "ok":
            entered.set()
            await release.wait()
        return await emit(kind, payload, **kw)

    monkeypatch.setattr(app.bus, "emit_async", pause_completion)
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    task = asyncio.create_task(app.tool_executor.exec_tool("finish", "memory.search", {"queries": ["午饭"]}, ctx, "msg"))
    await asyncio.wait_for(entered.wait(), 5)
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    rows = app.db.all("SELECT type, payload FROM events WHERE json_extract(payload,'$.tool_call_id')='finish' ORDER BY seq")
    assert [r["type"] for r in rows] == ["delta.tool_started", "delta.tool_completed"]
    assert json.loads(rows[-1]["payload"])["status"] == "ok"


async def test_model_call_id_is_not_remote_dedup_key(pair):
    local, cloud = pair
    count = []
    async def handler(app, ctx, args):
        count.append(args["value"])
        return args["value"]
    install(local, cloud, handler)
    for value in ("one", "two"):
        await local.tool_executor.exec_tool("call_0", "test.cloud", {"value": value}, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "")
    assert count == ["one", "two"]
    assert cloud.db.one("SELECT COUNT(*) n FROM remote_calls")["n"] == 2


async def test_reconnect_resumes_without_reexecuting(pair):
    local, cloud = pair
    entered, release = asyncio.Event(), asyncio.Event()
    count = []
    async def handler(app, ctx, args):
        count.append(1)
        entered.set()
        await release.wait()
        return {"done": True}
    install(local, cloud, handler)
    task = asyncio.create_task(local.tool_executor.exec_tool("call_0", "test.cloud", {}, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), ""))
    await asyncio.wait_for(entered.wait(), 10)
    await local.hybrid.link.close()
    release.set()
    result = await asyncio.wait_for(task, 10)
    assert result["status"] == "ok" and len(count) == 1


async def test_remote_approval_appears_only_in_local_session(pair):
    local, cloud = pair
    count = []
    async def handler(app, ctx, args):
        count.append(1)
        return "sent"
    install(local, cloud, handler, "ask")
    task = asyncio.create_task(local.tool_executor.exec_tool("call_0", "test.cloud", {}, ToolContext("main", turn_id="turn_test", origin=Origin.CHAT, allow=ALLOW_ALL), ""))
    async def pending():
        while not (row := local.db.one("SELECT * FROM approvals WHERE status='pending'")):
            await asyncio.sleep(0.02)
        return row
    row = await asyncio.wait_for(pending(), 10)
    assert row["session_id"] == "main" and count == []
    assert cloud.db.one("SELECT executor FROM approvals WHERE approval_id=?", (row["approval_id"],))["executor"] == "core"
    local.sentinel.decide(row["approval_id"], "allow_once")
    await local.hybrid._send_approvals()
    result = await asyncio.wait_for(task, 10)
    assert result["content"] == "sent" and count == [1]


async def test_remote_approval_card_carries_option_labels(pair):
    """N07：云端出的卡要带选项文字（和本地出卡同一入口），否则 Mac 上的卡没有选项、点击必 bad_request。"""
    local, cloud = pair
    async def labeler(card, slots, sid):
        return {s["id"]: f"选项-{s['id']}" for s in slots}
    cloud.sentinel.labeler = labeler
    async def handler(app, ctx, args):
        return "ok"
    install(local, cloud, handler, "ask")
    task = asyncio.create_task(local.tool_executor.exec_tool("call_0", "test.cloud", {}, ToolContext("main", turn_id="turn_test", origin=Origin.CHAT, allow=ALLOW_ALL), ""))
    async def pending():
        while not (row := local.db.one("SELECT * FROM approvals WHERE status='pending'")):
            await asyncio.sleep(0.02)
        return row
    row = await asyncio.wait_for(pending(), 10)
    opts = local.sentinel.options(json.loads(row["card"]), [], row["origin"], "pending")
    assert opts and all(o["label"].startswith("选项-") for o in opts)
    local.sentinel.decide(row["approval_id"], "deny")  # 卡上只有 allow_once / deny：决定只能用卡上真有的那一项（F07）
    await local.hybrid._send_approvals()
    await asyncio.wait_for(task, 10)


async def test_adopted_card_is_stamped_on_the_local_clock(pair, monkeypatch):
    """云端出的卡带云端时钟的 created_at；用户的点 / 说按本机时钟记，两台机器时钟差几秒时，点卡不能因为「早于卡」被拒。本机登记这张卡时按本机时钟记时间。"""
    import pam.hybrid as hybrid_mod
    local, cloud = pair
    real = hybrid_mod.now
    monkeypatch.setattr(hybrid_mod, "now", lambda: real() + 100)
    async def handler(app, ctx, args):
        return "ok"
    install(local, cloud, handler, "ask")
    task = asyncio.create_task(local.tool_executor.exec_tool("call_0", "test.cloud", {}, ToolContext("main", turn_id="turn_test", origin=Origin.CHAT, allow=ALLOW_ALL), ""))
    await wait_for(lambda: local.db.one("SELECT 1 FROM approvals WHERE status='pending'"))
    row = local.db.one("SELECT approval_id,created_at FROM approvals WHERE status='pending'")
    assert row["created_at"] > real() + 50
    sent = json.loads(cloud.db.one("SELECT row_json FROM remote_approvals WHERE approval_id=?", (row["approval_id"],))["row_json"])
    assert sent["created_at"] < real() + 50
    local.sentinel.decide(row["approval_id"], "deny")  # 卡上只有 allow_once / deny：决定只能用卡上真有的那一项（F07）
    await local.hybrid._send_approvals()
    await asyncio.wait_for(task, 10)


async def test_cloud_tool_sees_the_users_message_of_this_turn(pair):
    """N07：云端执行的工具查「要用户本人这一轮发的消息」（tools.source_error）时，要能在父会话里找到触发这一轮的那条，不能被影子会话挡住。"""
    from pam import tools as tools_mod
    local, cloud = pair
    seen = []
    async def handler(app, ctx, args):
        seen.append(tools_mod._source_check(app, ctx, "loose", "测试动作"))
        return "ok"
    install(local, cloud, handler)
    await local.hybrid.claim("main")
    mid = local.session_store.add_message("main", "user", "请执行")
    ctx = ToolContext("main", turn_id="turn_test", origin=Origin.CHAT, allow=ALLOW_ALL)
    ctx.turn["input_id"] = mid
    result = await asyncio.wait_for(local.tool_executor.exec_tool("call_0", "test.cloud", {}, ctx, ""), 20)
    assert result["content"] == "ok" and seen == [None]


async def test_core_scope_and_noise_binding(pair):
    local, cloud = pair
    listing = await local.hybrid.link.request("tools.list")
    assert listing["tools"]
    with pytest.raises(RemoteError) as err:
        await local.hybrid.link.request("data.reset", {})
    assert err.value.code == "denied"
    assert cloud.auth.check_access(local.hybrid.link.token)["platform"] == "core"
    # 相同 pct 令牌不能在明文 WS 或别人的 Noise 静态公钥上复用。
    who = cloud.auth.check_access(local.hybrid.link.token)
    assert who["noise_pub"] == local.keys.pub_b64


async def test_effect_is_written_to_real_local_session(pair):
    local, cloud = pair
    async def handler(app, ctx, args):
        with app.db.write() as c:
            c.execute("INSERT INTO presentations(presentation_id,kind,data,session_id,state,created_at) VALUES(?,?,?,?,?,?)",
                      ("pre_remote", "generic_list", '{"items":[]}', ctx.session_id, "{}", 1))
        app.bus.emit("delta.presentation", {"session_id": ctx.session_id})
        return "card made"
    install(local, cloud, handler)
    await local.tool_executor.exec_tool("call_0", "test.cloud", {}, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "")
    assert local.db.one("SELECT session_id FROM presentations WHERE presentation_id='pre_remote'")["session_id"] == "main"
    assert cloud.db.one("SELECT session_id FROM presentations WHERE presentation_id='pre_remote'")["session_id"].startswith("rc:")
    # N07：套进本机的副作用行不能再作为本机改动上送，否则云端按「主键已属于其他会话」拒收、卡住这台 Mac 的全部上送
    assert not [r for r in local.hybrid.sessions.pending() if r["tbl"] == "presentations"]
    assert await local.hybrid.flush_sessions()


async def test_artifact_name_from_cloud_is_made_valid_for_this_machine(pair, monkeypatch):
    local, _ = pair
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    asked = []

    async def http(method, path, sink=None):
        asked.append(path)
        sink.write("内容".encode())
        return 200, {}, None

    monkeypatch.setattr(local.hybrid.link, "http", http)
    row = {"artifact_id": "art_x1", "title": "报告", "kind": "doc", "path": 'artifacts/季度报告: 第3版?.md', "created_at": 1.0}
    await local.hybrid.import_effect({"session_id": "main"}, {"table": "artifacts", "row": row})
    got = local.db.one("SELECT path FROM artifacts WHERE artifact_id='art_x1'")["path"]
    assert got == "artifacts/hybrid/art_x1/季度报告_ 第3版_.md"
    assert local.ws.path(got).read_bytes() == "内容".encode() and asked == ["/v1/artifacts/art_x1/file"]


async def test_dict_meta_message_syncs_to_cloud(pair):
    """消息 meta 用 json_set 就地改写后（档位 tier 就是这样补记的），上送行里的 meta 仍是 JSON 文本，云端收得下、内容一致。"""
    local, cloud = pair
    await local.hybrid.claim("main")
    mid = local.session_store.add_message("main", "user", "hello", meta={"origin": "chat"})
    with local.db.write() as c:
        c.execute("UPDATE messages SET meta=json_set(COALESCE(meta,'{}'),'$.origin',?,'$.tier',?) WHERE message_id=?", ("chat", 2, mid))
    rows = [json.loads(r["row_json"])["row"] for r in local.hybrid.sessions.pending("main") if r["tbl"] == "messages"]
    assert rows and all(isinstance(r["meta"], str) for r in rows)
    await local.hybrid.flush_sessions()
    synced = cloud.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))
    assert synced and json.loads(synced["meta"]) == {"origin": "chat", "tier": 2}


async def test_idle_session_whose_lease_the_cloud_already_took_is_given_up_not_retried_forever(pair):
    """S3l 首轮 0/10 的根因：会话闲置到期要交还，但云端早因租约超期接管了它（断网 > 租约）。
    交还被拒 owner_changed 却不走「租约丢了」的收尾，会话永远留在 owned，每拍都在同一处抛错，后面的会话（含该跟云端版本的）一律不同步。"""
    local, cloud = pair
    side = local.session_store.new_session()
    await local.hybrid.claim("main")
    await local.hybrid.claim(side)
    local.hybrid.last_activity["main"] = 0.0
    with cloud.db.write() as c:
        c.execute("UPDATE session_owner SET lease_until=0 WHERE session_id IN ('main',?)", (side,))
    cloud.hybrid.owners.expire()
    cloud.session_store.add_message(side, "user", "手机在云端发的", message_id="msg_cloud_side")
    await local.hybrid._maintain()
    assert "main" not in local.hybrid.owned and "main" in local.hybrid.proxy_sessions
    for _ in range(2):
        await local.hybrid._maintain()
    assert side not in local.hybrid.owned
    assert local.db.one("SELECT 1 FROM messages WHERE message_id='msg_cloud_side'")


async def test_sleep_releases_idle_session_and_wake_does_not_claim(pair):
    local, cloud = pair
    await local.hybrid.claim("main")
    before = cloud.db.one("SELECT * FROM session_owner WHERE session_id='main'")
    report = await local.hybrid.sleep()
    assert report["sessions"][0]["released"]
    after = cloud.db.one("SELECT * FROM session_owner WHERE session_id='main'")
    assert after["owner"] == "cloud" and after["epoch"] > before["epoch"]
    await local.hybrid.rpc("desktop.wake", {}, None)
    assert cloud.db.one("SELECT owner FROM session_owner WHERE session_id='main'")["owner"] == "cloud"


async def test_sleep_budget_exhausted_reports_handoff_incomplete(pair, monkeypatch):
    """交接时限到了 release 还没回：不清租约，报 handoff_incomplete（时限用事件卡住 release 触发，不靠机器快慢）。"""
    local, cloud = pair
    await local.hybrid.claim("main")
    hold = asyncio.Event()
    real = local.hybrid.link.request

    async def stuck(method, params, **kw):
        if method == "sessions.release":
            await hold.wait()
        return await real(method, params, **kw)
    monkeypatch.setattr(local.hybrid.link, "request", stuck)
    local.hybrid.sleep_budget_s = 0.05
    report = await local.hybrid.sleep()
    assert report["sessions"] == [{"session_id": "main", "released": False, "state": "handoff_incomplete"}]
    assert cloud.db.one("SELECT owner FROM session_owner WHERE session_id='main'")["owner"] != "cloud"
    hold.set()
    local.hybrid.link.request = real


async def test_desktop_http_denies_browser_and_tunnel(tmp_path):
    app = make_app(tmp_path / "http")
    client = TestClient(TestServer(Gateway(app).make_app()))
    await client.start_server()
    try:
        ok = await client.post("/v1/desktop", json={"method": "desktop.status"})
        assert ok.status == 200 and (await ok.json())["enabled"] is True
        for headers in ({"Origin": "https://example.com"}, {"X-Pam-Via": "noise"}, {"Forwarded": "for=127.0.0.1"}):
            res = await client.post("/v1/desktop", json={"method": "desktop.sleep"}, headers=headers)
            assert res.status == 403
    finally:
        await client.close()
        await app.close()


async def test_desktop_ws_rpc_module_disabled_when_off(app, tmp_path):
    """bugs-0.3.8 C7：desk_hybrid 关着时 WS 上的 desktop.* 回 module_disabled（和其他模块一致），不是「只允许本机 Mac」的 denied；
    本机 HTTP 入口（不经 Rpc.call）照旧能查到 module_enabled=false。模块开着时非本机 Mac 仍是 denied。"""
    from types import SimpleNamespace

    from pam.entry.rpc import Rpc
    from pam.base.rpc_base import RpcError

    phone = SimpleNamespace(platform="android", public=False, origin=None, who={"platform": "android", "node_id": "phone1"})
    assert app.modules.enabled("desk_hybrid") is False
    r = Rpc(app, background=lambda c: None)
    for m in ("desktop.status", "desktop.configure", "desktop.sleep", "desktop.wake"):
        with pytest.raises(RpcError) as e:
            await r.call(m, {}, phone)
        assert e.value.code == "module_disabled", m
    st = await app.hybrid.rpc("desktop.status", {}, None)  # POST /v1/desktop 走的就是这条
    assert st["enabled"] is False and st["module_enabled"] is False
    on = make_app(tmp_path / "on")
    try:
        with pytest.raises(RpcError) as e:
            await Rpc(on, background=lambda c: None).call("desktop.status", {}, phone)
        assert e.value.code == "denied"
        mac = SimpleNamespace(platform="macos", public=False, origin=None, who={"platform": "macos", "node_id": "mac1"})
        assert (await Rpc(on, background=lambda c: None).call("desktop.status", {}, mac))["module_enabled"] is True
    finally:
        await on.close()


async def test_hybrid_loops_follow_the_module_switch(app, tmp_path):
    """桌面混合的两条拍（hybrid_maintain、hybrid_watch_leases）跟模块开关走：关着不起、账里没有；开关打开就起、关上就收（本机运行时才有 watch_leases）。"""
    hy = app.hybrid
    assert app.modules.enabled("desk_hybrid") is False
    await hy.start()  # 网关起来：模块关着
    assert hy.task is None and hy.lease_task is None
    assert not [n for n in app.job_manager.bg.names("loop") if n.startswith("hybrid")]
    app.modules.set("desk_hybrid", True)  # 打开：modules.updated 触发起拍（local 默认 cloud 运行时：只有 maintain）
    await asyncio.sleep(0.05)
    assert hy.task is not None and not hy.task.done()
    assert [n for n in app.job_manager.bg.names("loop") if n.startswith("hybrid")] == ["hybrid_maintain"]
    app.modules.set("desk_hybrid", False)
    await asyncio.sleep(0.1)
    assert hy.task is None and not [n for n in app.job_manager.bg.names("loop") if n.startswith("hybrid")]
    await hy.stop()


async def test_local_runtime_registers_the_lease_watch_only_when_module_on(tmp_path):
    local = make_app(tmp_path / "mac", True)
    try:
        await local.hybrid.start()
        assert sorted(n for n in local.job_manager.bg.names("loop") if n.startswith("hybrid")) == ["hybrid_maintain", "hybrid_watch_leases"]
        await local.hybrid.stop()
        assert local.hybrid.task is None and not [n for n in local.job_manager.bg.names("loop") if n.startswith("hybrid")]
    finally:
        await local.close()


async def test_module_switch_before_gateway_up_starts_nothing(app):
    """网关还没起（start 没调）时改开关：不起循环，等 start 来。"""
    app.modules.set("desk_hybrid", True)
    await asyncio.sleep(0.05)
    assert app.hybrid.task is None


@pytest.mark.skipif(sys.platform != "darwin", reason="本机 Mac shell 沙箱集成测试")
async def test_local_shell_runs_inside_workspace_sandbox(pair):
    local, _ = pair
    result = await local.procs.run("main", "echo sandbox-ok")
    assert not result.get("error"), result
    assert result["exit_code"] == 0 and result["output"].strip() == "sandbox-ok"


async def test_busy_local_session_queues_one_input(pair, monkeypatch):
    # 本用例占住一个回合后验证满额排队，单独固定该用例的容量。
    from pam.model import concurrency

    monkeypatch.setattr(concurrency, "model_capacity", lambda app=None: 1)
    local, cloud = pair
    await local.hybrid.claim("main")
    local.hybrid.gateway = Gateway(local)
    wait = asyncio.Event()
    busy = asyncio.create_task(wait.wait())
    from conftest import hold_turn

    holder = hold_turn(local.agent, 'main', busy)
    ack = await local.hybrid.gateway.rpc.call("chat.stream", {"session_id": "main", "text": "queued once"}, None)
    ack2 = await local.hybrid.gateway.rpc.call("chat.stream", {"session_id": "main", "text": "queued twice"}, None)
    assert ack["queued"] is True and ack2["queued"] is True
    assert local.db.one("SELECT COUNT(*) n FROM messages WHERE role='user' AND content IN ('queued once','queued twice')")["n"] == 2
    local.agent.turns.finish(holder, "cancelled")
    busy.cancel()
    await asyncio.gather(busy, return_exceptions=True)
    result = await asyncio.wait_for(local.agent.queue.open("main"), 10)
    assert result["status"] == "done"
    assert local.db.one("SELECT COUNT(*) n FROM messages WHERE role='user' AND content='queued once'")["n"] == 1
    assert local.db.one("SELECT status FROM hybrid_inputs")['status'] == "succeeded"


async def wait_for(predicate, timeout=8):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


async def test_chat_moves_cloud_and_back_without_stale_proxy(pair):
    local, cloud = pair
    gateway = Gateway(local)
    local.llm.push("local first", "local again")
    cloud.llm.push("cloud middle")
    await gateway.rpc.call("chat.stream", {"text": "one"}, None)
    await wait_for(lambda: not local.agent.busy("main"))
    await local.hybrid.flush_sessions()
    await gateway.rpc.call("chat.stream", {"text": "two", "runtime": "cloud"}, None)
    await wait_for(lambda: not cloud.agent.busy("main"))
    await local.hybrid.refresh("main")
    await gateway.rpc.call("chat.stream", {"text": "three"}, None)
    await wait_for(lambda: not local.agent.busy("main"))
    await local.hybrid.flush_sessions()
    assert "main" not in local.hybrid.proxy_sessions
    assert [r["content"] for r in cloud.session_store.history("main") if r["role"] == "assistant"] == ["local first", "cloud middle", "local again"]


async def test_mac_owned_reply_opens_a_committed_v2_stream(pair):
    local, _ = pair
    gateway = Gateway(local)
    local.llm.push("answered on the mac")
    await gateway.rpc.call("chat.stream", {"text": "ask the mac"}, None)
    await wait_for(lambda: not local.agent.busy("main"))
    assert "main" in local.hybrid.owned
    message_id = local.db.one("SELECT message_id FROM messages WHERE session_id='main' AND role='assistant'")["message_id"]
    start = local.db.one("SELECT payload FROM events WHERE type='delta.message_start' AND json_extract(payload,'$.message_id')=?", (message_id,))
    assert start and json.loads(start["payload"]).get("generation")
    assert local.db.one("SELECT 1 FROM events WHERE type='delta.message_done' AND json_extract(payload,'$.message_id')=?", (message_id,))


async def test_cloud_owned_reply_reaches_mac_clients_through_history_not_a_fake_stream(pair):
    local, cloud = pair
    gateway = Gateway(local)
    cloud.llm.push("answered in cloud")
    seen = []
    local.bus.observe(seen.append)
    await gateway.rpc.call("chat.stream", {"text": "ask the cloud", "runtime": "cloud"}, None)
    await wait_for(lambda: not cloud.agent.busy("main"))
    await local.hybrid.refresh("main")
    cloud_message_id = cloud.db.one("SELECT message_id FROM messages WHERE session_id='main' AND role='assistant'")["message_id"]
    replayed_starts = [ev for ev in seen if ev["event"] == "delta.message_start" and ev["payload"].get("message_id") == cloud_message_id]
    assert replayed_starts == []
    assert any(ev["event"] == "sessions.updated" and ev["payload"] == {"session_id": "main", "change": "synced"} and ev.get("seq") for ev in seen)
    history = await gateway.rpc.call("chat.history", {"session_id": None}, None)
    assert any(m["message_id"] == cloud_message_id and m["text"] == "answered in cloud" for m in history["messages"])


async def test_sleep_keeps_cloud_tool_running_and_delivers_result(pair):
    local, cloud = pair
    gateway = Gateway(local)
    entered, release = asyncio.Event(), asyncio.Event()
    cancelled = []
    count = []
    async def handler(app, ctx, args):
        count.append(1)
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise
        return {"proof": "cloud-finished-after-sleep"}
    install(local, cloud, handler)
    local.llm.push({"tool_calls": [("test.cloud", {})]})
    cloud.llm.push("continued in cloud")
    await gateway.rpc.call("chat.stream", {"text": "do the task"}, None)
    await asyncio.wait_for(entered.wait(), 8)
    report = await local.hybrid.sleep()
    assert report["sessions"][0]["released"] is True
    assert cancelled == []
    assert not local.db.one("SELECT 1 FROM events WHERE type='delta.tool_completed' AND json_extract(payload,'$.status')='cancelled'")
    assert cloud.agent.busy("main")
    release.set()
    await wait_for(lambda: bool(cloud.db.one("SELECT 1 FROM messages WHERE session_id='main' AND role='tool' AND content LIKE '%cloud-finished-after-sleep%'")))
    await wait_for(lambda: not cloud.agent.busy("main"))
    assert count == [1]
    assert cloud.db.one("SELECT owner FROM session_owner WHERE session_id='main'")["owner"] == "cloud"
    await local.hybrid.rpc("desktop.wake", {}, None)
    await local.hybrid.refresh("main")
    assert any(r["content"] == "continued in cloud" for r in local.session_store.history("main"))


async def test_sleep_preserves_pending_approval_and_runs_once(pair):
    local, cloud = pair
    gateway = Gateway(local)
    hits = []
    async def handler(app, ctx, args):
        hits.append(args)
        return "approved after sleep"
    install(local, cloud, handler, "ask")
    local.llm.push({"tool_calls": [("test.cloud", {"value": "send once"})]})
    cloud.llm.push("finished in cloud")
    await gateway.rpc.call("chat.stream", {"text": "send after approval"}, None)
    await wait_for(lambda: local.db.one("SELECT 1 FROM approvals WHERE status='pending'"))
    approval = local.db.one("SELECT * FROM approvals WHERE status='pending'")
    report = await local.hybrid.sleep()
    assert report["sessions"][0]["released"] is True
    await wait_for(lambda: cloud.db.one("SELECT 1 FROM approvals WHERE approval_id=?", (approval["approval_id"],)))
    assert hits == []
    assert cloud.db.one("SELECT status FROM approvals WHERE approval_id=?", (approval["approval_id"],))["status"] == "pending"
    cloud.sentinel.decide(approval["approval_id"], "allow_once")
    await wait_for(lambda: not cloud.agent.busy("main"))
    assert hits == [{"value": "send once"}]
    assert cloud.db.one("SELECT COUNT(*) n FROM approvals WHERE audit=0")["n"] == 1
    assert any(r["role"] == "tool" and r["content"] == "approved after sleep" for r in cloud.session_store.history("main"))


async def test_user_stop_voids_pending_card_in_hybrid(pair):
    """T-147：混合执行开着时按停止，本轮待批的卡也作废，云端那次调用拿到 timed_out、不执行"""
    local, cloud = pair
    gateway = Gateway(local)
    hits = []
    async def handler(app, ctx, args):
        hits.append(args)
        return "sent"
    install(local, cloud, handler, "ask")
    local.llm.push({"tool_calls": [("test.cloud", {"value": "send"})]})
    await gateway.rpc.call("chat.stream", {"text": "send it"}, None)
    await wait_for(lambda: local.db.one("SELECT 1 FROM approvals WHERE status='pending'"))
    aid = local.db.one("SELECT approval_id FROM approvals WHERE status='pending'")["approval_id"]
    assert local.agent.cancel("main")
    await wait_for(lambda: "main" not in local.agent.turns.tasks())  # busy 在回合任务一结束就变 False，收尾（作废卡、写汇报）还在 run_turn 里
    assert local.db.one("SELECT status FROM approvals WHERE approval_id=?", (aid,))["status"] == "timed_out"
    await local.hybrid._send_approvals()
    await wait_for(lambda: (cloud.db.one("SELECT decision FROM remote_approvals WHERE approval_id=?", (aid,)) or {}).get("decision") == "timed_out")
    assert hits == []
    said = [m["content"] or "" for m in local.session_store.history("main") if m["role"] == "assistant"]
    assert any("审批卡已作废" in s for s in said)


async def test_handoff_cancel_is_not_a_user_stop(pair):
    local, _ = pair
    entered = asyncio.Event()
    async def hook(_m):
        entered.set()
        await asyncio.sleep(3600)
    local.llm.hook = hook
    task = asyncio.create_task(local.agent.run_turn("想一想", session_id="main"))
    await asyncio.wait_for(entered.wait(), 10)
    local.agent.cancel("main", how="handoff")
    await asyncio.gather(task, return_exceptions=True)
    assert "main" not in local.agent._stopping
    assert not any("已停止" in (m.get("content") or "") for m in local.session_store.history("main") if m["role"] == "assistant")


async def test_new_side_chat_in_cloud_preserves_title(pair):
    local, cloud = pair
    gateway = Gateway(local)
    cloud.llm.push("cloud side reply")
    ack = await gateway.rpc.call("chat.stream", {"text": "a new side chat", "side": True, "runtime": "cloud"}, None)
    sid = ack["session_id"]
    await wait_for(lambda: not cloud.agent.busy(sid))
    assert cloud.session_store.session(sid)["title"] == "a new side chat"
    assert sid != "main"


async def test_core_token_is_rejected_on_plain_websocket(pair):
    local, cloud = pair
    gw = Gateway(cloud)
    client = TestClient(TestServer(gw.make_app()))
    await client.start_server()
    try:
        ws = await client.ws_connect("/v1/ws")
        await ws.send_str(json.dumps({"type": "hello", "stream_modes": ["v2"], "access_token": local.hybrid.link.token, "node_id": "mac-local", "platform": "core"}))
        frame = json.loads((await ws.receive()).data)
        assert frame["type"] == "error" and frame["error"]["code"] == "unauthorized"
        await ws.close()
    finally:
        await client.close()


async def test_card_click_wakes_waiting_turn_and_cloud_call_runs_once(pair):
    """N07 缺陷 1：混合会话里 Mac 的回合在等云端代批的卡，用户说话 / 点卡要能叫醒它；批准后模型重调同一个工具，认领原来那次云端调用，只执行一次。"""
    local, cloud = pair
    hits = []
    async def handler(app, ctx, args):
        hits.append(args)
        return "sent"
    install(local, cloud, handler, "ask")
    args = {"value": "once"}
    first = asyncio.create_task(local.tool_executor.exec_tool("call_1", "test.cloud", args, ToolContext("main", turn_id="turn_x", origin=Origin.CHAT, allow=ALLOW_ALL), ""))
    await wait_for(lambda: local.db.one("SELECT 1 FROM approvals WHERE status='pending'"))
    aid = local.db.one("SELECT approval_id FROM approvals WHERE status='pending'")["approval_id"]
    local.sentinel.user_spoke("main")  # 点卡 / 打字的消息进来：叫醒正在等这张卡的那一轮（哪怕恰好落在两次等待之间也不丢）
    woke = await asyncio.wait_for(first, 5)
    assert woke["status"] == "denied" and json.loads(woke["content"])["decision"] == "user_spoke"
    assert local.db.one("SELECT status FROM approvals WHERE approval_id=?", (aid,))["status"] == "pending"  # 卡仍是待批
    assert local.db.one("SELECT state FROM pending_remote_calls")["state"] == "parked" and hits == []
    local.sentinel.decide(aid, "allow_once")  # 模型调 approval.decide
    await local.hybrid._send_approvals()
    assert cloud.db.one("SELECT decision FROM remote_approvals WHERE approval_id=?", (aid,))["decision"] == "allow_once"
    await wait_for(lambda: hits == [args])
    await local.hybrid.resume_calls()
    assert hits == [args]
    assert cloud.db.one("SELECT COUNT(*) n FROM remote_calls")["n"] == 1
    row = local.db.one("SELECT tool_call_id,state FROM pending_remote_calls")
    assert row == {"tool_call_id": "call_1", "state": "done"}
    assert cloud.db.one("SELECT consumed_at FROM approvals WHERE approval_id=?", (aid,))["consumed_at"]


async def test_card_click_denied_while_parked_ends_the_cloud_call(pair):
    local, cloud = pair
    hits = []
    async def handler(app, ctx, args):
        hits.append(args)
        return "sent"
    install(local, cloud, handler, "ask")
    args = {"value": "no"}
    first = asyncio.create_task(local.tool_executor.exec_tool("call_1", "test.cloud", args, ToolContext("main", turn_id="turn_x", origin=Origin.CHAT, allow=ALLOW_ALL), ""))
    await wait_for(lambda: local.db.one("SELECT 1 FROM approvals WHERE status='pending'"))
    aid = local.db.one("SELECT approval_id FROM approvals WHERE status='pending'")["approval_id"]
    local.sentinel.user_spoke("main")
    await asyncio.wait_for(first, 5)
    local.sentinel.decide(aid, "deny")
    await local.hybrid._send_approvals()  # 拒绝照发：云端那一份收到就结束
    await wait_for(lambda: cloud.db.one("SELECT state FROM remote_calls")["state"] == "done")
    await local.hybrid.resume_calls()
    assert local.db.one("SELECT state FROM pending_remote_calls")["state"] == "done"
    again = await asyncio.wait_for(local.tool_executor.exec_tool("call_2", "test.cloud", args, ToolContext("main", turn_id="turn_x", origin=Origin.CHAT, allow=ALLOW_ALL), ""), 10)
    assert hits == [] and cloud.db.one("SELECT COUNT(*) n FROM remote_calls")["n"] == 2
    assert again["status"] != "ok"


async def test_lease_expired_offline_rows_are_merged_then_mac_follows_cloud(pair):
    """N07 缺陷 3：断网超过租约、云端接管后，Mac 离线期间写的消息在重连时并进云端会话尾部（不丢、不重复），Mac 随后跟云端的版本。"""
    local, cloud = pair
    await local.hybrid.claim("main")
    local.session_store.add_message("main", "user", "离线时我说的", message_id="msg_offline_me", created_at=100.0)
    assert local.hybrid.sessions.pending("main", 1)
    with cloud.db.write() as c:  # 云端侧租约超期，接管
        c.execute("UPDATE session_owner SET lease_until=0 WHERE session_id='main'")
    cloud.hybrid.owners.expire()
    cloud.session_store.add_message("main", "user", "手机在云端发的", message_id="msg_cloud_phone")
    await local.hybrid._maintain()  # 续租收到 owner_changed：先把离线的行送过去
    assert "main" not in local.hybrid.owned and "main" in local.hybrid.proxy_sessions
    assert not local.hybrid.sessions.pending("main", 1)
    mids = [m["message_id"] for m in cloud.db.all("SELECT message_id FROM messages WHERE session_id='main' ORDER BY created_at")]
    assert mids.index("msg_offline_me") > mids.index("msg_cloud_phone") and mids.count("msg_offline_me") == 1
    assert cloud.db.one("SELECT COUNT(*) n FROM session_conflicts")["n"] >= 1
    await local.hybrid._maintain()  # 下一拍对云端的快照
    assert sorted(m["message_id"] for m in local.db.all("SELECT message_id FROM messages WHERE session_id='main'")) == sorted(mids)


async def test_forget_plan_follows_logical_session_across_shadow_sessions(pair):
    """遗忘计划绑逻辑会话：云端每次调用各有一个影子会话，plan 和 confirm 落在两个影子会话里也要能确认；
    清完之后两端的父会话和云端影子会话里都不再有原话。"""
    from pam.mem import forget as forget_mod
    local, cloud = pair
    word = "KWZQhybridforget"
    shadows, out = [], {}

    async def handler(app, ctx, args):
        shadows.append(ctx.session_id)
        if args["value"] == "plan":
            out["plan"] = await forget_mod._plan(app, ctx, {"queries": [word]})
        else:
            out["confirm"] = await forget_mod._confirm(app, ctx, {"plan_id": out["plan"]["plan_id"]})
        return "ok"

    install(local, cloud, handler)
    await local.hybrid.claim("main")

    async def turn(text, value):
        mid = local.session_store.add_message("main", "user", text)
        ctx = ToolContext("main", turn_id="turn_" + value, origin=Origin.CHAT, allow=ALLOW_ALL)
        ctx.turn["input_id"] = mid
        await asyncio.wait_for(local.tool_executor.exec_tool("call_" + value, "test.cloud", {"value": value}, ctx, ""), 20)

    local.session_store.add_message("main", "user", f"记一下 {word} 这件事")  # 有可忘的内容，预览卡才是待确认
    await turn(f"忘掉 {word}", "plan")
    assert out["plan"].get("plan_id"), out
    await asyncio.sleep(0.02)
    await turn("好，忘掉", "confirm")
    assert len(set(shadows)) == 2 and all(s.startswith("rc:") for s in shadows)
    assert "error" not in out["confirm"], out["confirm"]
    for name, app in (("mac", local), ("cloud", cloud)):
        left = _where_is(app, word)
        # 按设计留着的只有三处：聊天里他自己说的原话（CHAT_KEPT）、禁用表 forget_block（存说法才能挡住以后的材料和重放）、遗忘卡上的话题名；
        # 影子会话、远程调用副本、上送日志、发件箱等派生副本里一处都不能有
        # forget_tombstones 是 B4 的新设计：墓碑必须留说法（≥2 字）才能挡住恢复备份/重放，属"按设计留着"
        assert set(left) <= {"messages", "kv", "presentations", "forget_block", "forget_tombstones"}, (name, left)
        assert not app.db.all("SELECT 1 FROM presentations WHERE kind!='forget' AND data LIKE ?", (f"%{word}%",)), name
        assert all(r["key"].startswith(("forget", "memory", "blocked")) for r in app.db.all("SELECT key FROM kv WHERE value LIKE ?", (f"%{word}%",))), name
        assert not app.db.all("SELECT 1 FROM messages WHERE session_id LIKE 'rc:%' AND content LIKE ?", (f"%{word}%",)), name


def _where_is(app, word):
    """全库每张表每个文本列找 word，返回 {表.列: 命中行数}"""
    hits = {}
    for t in [r["name"] for r in app.db.all("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%fts%'")]:
        for col in [r["name"] for r in app.db.all(f"PRAGMA table_info({t})")]:
            try:
                n = app.db.one(f'SELECT count(*) n FROM "{t}" WHERE CAST("{col}" AS TEXT) LIKE ?', (f"%{word}%",))["n"]
            except Exception:  # noqa: BLE001 虚拟表等读不了的跳过
                continue
            if n:
                hits[t] = hits.get(t, 0) + n
    return hits


async def test_forget_on_cloud_clears_the_macs_derived_copies(pair):
    """云端是遗忘的执行方；Mac 上发给云端的调用参数 / 结果这类派生副本，要按云端禁用表 forget_block 里的说法在本机也清掉（隐私优先：两端都清）。"""
    local, cloud = pair
    word = "KWZQmacderived"
    cloud.forget.block([word])  # 禁用表里的说法都是小写
    with local.db.write() as c:
        c.execute("INSERT INTO pending_remote_calls(rc_id,tool_call_id,session_id,owner_epoch,name,args,state,result_message_id,created_at,result_json) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  ("rc_x", "call_x", "main", 1, "test.cloud", json.dumps({"value": word}), "done", "msg_x", 1.0, json.dumps({"content": word})))
    await local.hybrid.link.connect()
    await local.hybrid.sync_forget(force=True)
    assert local.hybrid.forget_cursor() > 0
    assert word not in json.dumps(local.db.all("SELECT args,result_json FROM pending_remote_calls"))
    cursor = local.hybrid.forget_cursor()
    await local.hybrid.sync_forget(force=True)
    assert local.hybrid.forget_cursor() == cursor  # 没有新记录，游标不动
    assert local.hybrid.forget_cursor() > 0


def _usage(app, sid, n=1):
    from pam.store import ledger
    for _ in range(n):
        ledger.insert(app.db, role="chat", model="stub-model", prompt=10, completion=5, session_id=sid)


async def test_usage_same_local_id_in_different_sessions_pushes_without_loss_or_blocking(pair):
    """两端各有同号不同会话的 usage 行：上送后云端一行不丢、不串到别的会话，也不卡后面的会话。"""
    local, cloud = pair
    _usage(cloud, None, 3)
    _usage(cloud, "ses_cloud_only", 2)
    _usage(local, None, 1)
    await local.hybrid.claim("main")
    _usage(local, "main", 4)
    first = local.db.all("SELECT id FROM usage WHERE session_id='main'")
    assert {r["id"] for r in first} & {r["id"] for r in cloud.db.all("SELECT id FROM usage")}
    assert all("id" not in json.loads(r["row_json"])["row"] for r in local.db.all("SELECT row_json FROM session_log WHERE tbl='usage'"))
    await local.hybrid.flush_sessions()
    assert cloud.db.one("SELECT COUNT(*) n FROM usage WHERE session_id='main'")["n"] == 4
    assert cloud.db.one("SELECT COUNT(*) n FROM usage WHERE session_id='ses_cloud_only'")["n"] == 2
    assert cloud.db.one("SELECT COUNT(*) n FROM usage WHERE session_id IS NULL")["n"] == 3
    other = await local.hybrid.claim(local.session_store.new_session())
    _usage(local, other["session_id"], 2)
    local.session_store.add_message(other["session_id"], "user", "后一个会话的话", message_id="msg_after_usage")
    await local.hybrid.flush_sessions()
    assert cloud.db.one("SELECT COUNT(*) n FROM usage WHERE session_id=?", (other["session_id"],))["n"] == 2
    assert cloud.db.one("SELECT 1 FROM messages WHERE message_id='msg_after_usage'")
    assert not local.hybrid.sessions.pending()
    assert cloud.db.one("SELECT COUNT(*) n FROM usage WHERE session_id='main'")["n"] == 4


async def test_push_rejection_is_visible_in_status_and_events_until_it_clears(pair, monkeypatch):
    local, cloud = pair
    await local.hybrid.claim("main")
    seen = []
    local.bus.observe(seen.append)
    local.session_store.add_message("main", "user", "会被拒的一批", message_id="msg_rejected")
    real = cloud.hybrid.owners.push
    monkeypatch.setattr(cloud.hybrid.owners, "push", lambda *a, **k: {"error": {"code": "bad_request", "message": "非法会话列"}})
    await local.hybrid._maintain()
    assert local.hybrid.status()["sync_error"]["code"] == "bad_request"
    notes = [e["payload"] for e in seen if e["event"] == "sessions.updated" and e["payload"].get("change") == "sync_error"]
    assert len(notes) == 1 and notes[0]["message"] == "非法会话列"
    await local.hybrid._maintain()
    assert len([e for e in seen if e["payload"].get("change") == "sync_error"]) == 1  # 原因没变不重复通知
    cloud.hybrid.owners.push = real
    await local.hybrid._maintain()
    assert local.hybrid.status()["sync_error"] is None
    assert cloud.db.one("SELECT 1 FROM messages WHERE message_id='msg_rejected'")
