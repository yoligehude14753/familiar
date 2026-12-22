# 设备没答心跳时的处理（docs/design/presence.md）：在线 / 没响应（连接还在）/ 断开三种状态分开。
# 门槛按平台取（policies/presence.toml，热改）：桌面机连着几次没回音才算没响应、要用它前先试一次、在途命令留着；手机维持原来的行为。
# 前半是 Liveness 和 Nodes 本身（假时钟、假节点），中间走真网关（心跳调到 0.2 s，Frozen 客户端模拟不回 PONG 的进程），最后用假模型跑整轮。
# 怎么跑：cd core && uv run pytest -q tests/test_presence.py
from pam.base.tool_api import ALLOW_ALL, Origin

import asyncio
import json
import os

import pytest

from conftest import tool_call, unwrap_external
from pam.base import presence
from pam.turn import venue
from pam.store.db import new_id
from pam.mesh.nodes import OFFLINE, NodeError, rouse_named
from pam.base.tool_api import ToolContext
from pam.mesh.ws_liveness import Liveness
from test_ws_liveness import Clock, Peer, client, join, spin, until  # noqa: F401  client 是夹具

CMDS = [{"name": "x", "timeout_ms": 20000}]


def override(app, text: str) -> None:
    """写用户覆盖文件 <data_dir>/design/policies/presence.toml，并把 mtime 往后拨（同一时钟刻度里写两次会被当成没改）。"""
    o = app.cfg.data_dir / "design" / "policies" / "presence.toml"
    o.parent.mkdir(parents=True, exist_ok=True)
    o.write_text(text)
    st = o.stat()
    override.n = getattr(override, "n", 0) + 1
    os.utime(o, ns=(st.st_atime_ns, st.st_mtime_ns + override.n * 2_000_000_000))


# ---------- 门槛（policy）----------
def test_default_rules_keep_phone_strict_and_desktop_tolerant(app):
    phone, mac = presence.rule("android"), presence.rule("macos")
    assert phone["misses"] == 1 and phone["probe_wait_s"] == 0 and phone["keep_running"] is False  # 手机：一次没回音就算、不试、在途命令不留
    assert {**presence.rule("ios"), "reconnect_wait_s": 0} == {**phone, "reconnect_wait_s": 0} and presence.rule("") == phone  # iPhone 只是断开不等重连（test_conn_flap）
    assert mac["misses"] > 1 and mac["probe_wait_s"] > 0 and mac["keep_running"] is True


def test_rules_hot_reload(app):
    override(app, "[macos]\nmisses = 5\nprobe_wait_s = 2.5\n[android]\nmisses = 2\n")
    assert presence.rule("macos")["misses"] == 5 and presence.rule("macos")["probe_wait_s"] == 2.5
    assert presence.rule("macos")["keep_running"] is True  # 覆盖文件没写的键仍取默认
    assert presence.rule("android")["misses"] == 2 and presence.rule("ios")["misses"] == 1
    override(app, '[macos]\nmisses = "很多"\n')
    assert presence.rule("macos")["misses"] == 1  # 覆盖文件里写错类型：按 [default]（最严的那档，和改之前的行为一致）


# ---------- Liveness：连着几次没回音才算 ----------
def make(platform: str, limits):
    clock, peer = Clock(), Peer()
    live = Liveness(peer.ping, peer.abort, 20, 10, 1800.0, clock=clock, sleep=clock.sleep)
    peer.live = live

    def on_sleep():
        peer.events.append("sleep")
        peer.at_sleep = (peer.pings, clock.now - 1000)  # 判成没响应那一刻：发过几次心跳、过了多久

    live.bind(platform, on_sleep, lambda slept: peer.events.append(("wake", round(slept))), limits=limits)
    return clock, peer, live


async def test_desktop_needs_consecutive_misses():
    clock, peer, live = make("macos", lambda: (10, 3))
    task = asyncio.create_task(live.run())
    await spin(lambda: live.asleep)
    task.cancel()
    assert peer.events == ["sleep"]
    assert peer.at_sleep == (3, 20 + 3 * 10)  # 空闲 20 s 发第一次，没回音马上再发，连着 3 次各等 10 s


async def test_any_frame_between_misses_starts_over():
    clock, peer, live = make("macos", lambda: (10, 3))
    task = asyncio.create_task(live.run())
    await spin(lambda: peer.pings >= 2)
    live.rx()  # 两次没回音之后来了一帧（忙里抽空回了）：重新数
    await spin(lambda: peer.pings >= 4)
    assert not live.asleep and peer.events == []
    await spin(lambda: live.asleep)
    task.cancel()
    assert peer.events == ["sleep"]


async def test_limits_are_read_every_beat():
    """门槛每拍现取：热改不用等重连。"""
    box = {"v": (10, 50)}
    clock, peer, live = make("macos", lambda: box["v"])
    task = asyncio.create_task(live.run())
    await spin(lambda: peer.pings >= 5)
    assert not live.asleep
    box["v"] = (10, 1)
    await spin(lambda: live.asleep)
    task.cancel()


async def test_phone_limits_unchanged():
    clock, peer, live = make("android", None)  # 没给门槛 = 构造时的超时、1 次
    task = asyncio.create_task(live.run())
    await spin(lambda: live.asleep)
    task.cancel()
    assert peer.at_sleep == (1, 30)


async def test_probe_wakes_when_peer_answers():
    clock, peer, live = make("macos", lambda: (10, 1))
    task = asyncio.create_task(live.run())
    await spin(lambda: live.asleep)
    task.cancel()
    assert await live.probe(0.05) is False  # 还是不回音：等满这一小段，仍没响应
    peer.answer = True
    assert await live.probe(5) is True and not live.asleep
    assert peer.events[0] == "sleep" and peer.events[1][0] == "wake"


# ---------- Nodes：没响应 ≠ 断开 ----------
def silent_mac(app, seen: list, *, wakes: bool, platform="macos", nid="mac"):
    """假节点：登记、连上、再被判没响应。prober（网关的那次试）由用例替身：wakes=True 时那一下把它叫醒。"""
    async def send(frame):
        seen.append(frame)
        if frame.get("type") == "invoke":
            app.nodes.resolve(frame["id"], True, {"done": True})

    app.nodes.register(nid, "书房的电脑" if platform == "macos" else "手机", platform, CMDS)
    app.nodes.attach(nid, send)
    app.nodes.silence(nid, send, keep_running=bool(presence.rule(platform)["keep_running"]))
    tries: list = []

    async def prober(node_id):
        tries.append(node_id)
        if wakes:
            app.nodes.attach(node_id, send)
        return wakes

    app.nodes.prober = prober
    return tries, send


async def call(app, name, **args):
    out = await app.tool_executor.exec_tool(new_id("call"), name, args, ToolContext("main", turn_id="t-presence", origin=Origin.CHAT, allow=ALLOW_ALL), "presence-host")
    return json.loads(unwrap_external(out["content"]))


async def test_silent_is_not_offline(app):
    seen: list = []
    tries, send = silent_mac(app, seen, wakes=False)
    d = app.nodes.describe("mac")
    assert d["online"] is False and d["silent"] is True and app.nodes.silent("mac")
    assert "没响应" in app.nodes.away("mac") and "连接还在" in app.nodes.away("mac") and "不在线" not in app.nodes.away("mac")
    app.nodes.detach("mac", send)  # 连接真断了
    assert app.nodes.away("mac") == OFFLINE and not app.nodes.silent("mac") and "silent" not in app.nodes.describe("mac")


async def test_named_silent_device_is_tried_then_used(app):
    seen: list = []
    tries, _ = silent_mac(app, seen, wakes=True)
    r = await call(app, "device.invoke", node_id="mac", command="x")
    assert tries == ["mac"] and r["result"] == {"done": True} and [f["command"] for f in seen] == ["x"]


async def test_named_silent_device_still_silent_says_so(app):
    seen: list = []
    tries, _ = silent_mac(app, seen, wakes=False)
    r = await call(app, "device.invoke", node_id="mac", command="x")
    assert tries == ["mac"] and seen == []  # 试过、没回音：命令没有发出去
    assert "没响应" in r["error"] and "不在线" not in r["error"] and r["online"] is False
    r = await call(app, "device.invoke", node_id="mac", command="x")
    assert tries == ["mac"] and "没响应" in r["error"]  # 刚试过：这段时间里不再让用户干等一次


async def test_retry_window_is_policy(app):
    seen: list = []
    tries, _ = silent_mac(app, seen, wakes=False)
    override(app, "retry_after_s = 0\n")
    await call(app, "device.invoke", node_id="mac", command="x")
    await call(app, "device.invoke", node_id="mac", command="x")
    assert tries == ["mac", "mac"]


async def test_unnamed_device_tries_the_silent_one(app):
    """没点名设备：能做这件事的只有那台没响应的 Mac，先试它。"""
    seen: list = []
    tries, _ = silent_mac(app, seen, wakes=True)
    r = await call(app, "device.invoke", command="x")
    assert tries == ["mac"] and r["result"] == {"done": True}


async def test_online_device_is_not_probed(app):
    seen: list = []
    tries, send = silent_mac(app, seen, wakes=True)
    app.nodes.attach("mac", send)
    await call(app, "device.invoke", node_id="mac", command="x")
    assert tries == []


async def test_disconnected_device_says_offline_without_trying(app):
    seen: list = []
    tries, send = silent_mac(app, seen, wakes=True)
    app.nodes.detach("mac", send)
    r = await call(app, "device.invoke", node_id="mac", command="x")
    assert tries == [] and "不在线" in r["error"] and "没响应" not in r["error"]


async def test_mac_that_said_it_is_going_to_sleep_is_not_tried(app):
    """它自己报过要睡了（合盖 / 休眠）再没回音：原因是明确的，照实说睡着了，不白等一次。"""
    seen: list = []
    tries, send = silent_mac(app, seen, wakes=True)
    app.nodes.set_state("mac", "sleeping")
    assert not app.nodes.silent("mac") and "silent" not in app.nodes.describe("mac")
    r = await call(app, "device.invoke", node_id="mac", command="x")
    assert tries == [] and "不在线" in r["error"] and "睡着了" in r["error"] and "没响应" not in r["error"]
    app.nodes.attach("mac", send)  # 醒来：同一条连接接着用
    assert app.nodes.online("mac") and app.nodes.state("mac") == "active"


async def test_named_by_display_name_is_tried_too(app):
    seen: list = []
    tries, _ = silent_mac(app, seen, wakes=True)
    await rouse_named(app, "书房的电脑")  # file / exec / computer 的 device_id 可以写设备名
    assert tries == ["mac"] and app.nodes.online("mac")


async def test_silent_named_device_with_another_online_asks_first(app):
    """点名的那台没响应、另一台同类设备在线：照旧不自己换，问的那句照实说「没响应」。"""
    seen: list = []
    tries, _ = silent_mac(app, seen, wakes=False)

    async def send2(frame):
        seen.append(frame)

    app.nodes.register("mac2", "客厅的电脑", "macos", CMDS)
    app.nodes.attach("mac2", send2)
    r = await call(app, "device.invoke", node_id="mac", command="x")
    assert tries == ["mac"] and seen == [] and r["switch_to"] == "mac2"
    assert "没响应" in r["error"] and "客厅的电脑" in r["error"] and "不在线" not in r["error"]


async def test_concurrent_callers_share_one_try(app):
    seen: list = []
    tries, send = silent_mac(app, seen, wakes=False)
    gate = asyncio.Event()

    async def slow(node_id):
        tries.append(node_id)
        await gate.wait()
        app.nodes.attach(node_id, send)
        return True

    app.nodes.prober = slow
    a, b = asyncio.create_task(app.nodes.rouse("mac")), asyncio.create_task(app.nodes.rouse("mac"))
    await asyncio.sleep(0.05)
    gate.set()
    assert await a and await b and tries == ["mac"]


async def test_device_list_tells_silent_from_offline(app):
    seen: list = []
    silent_mac(app, seen, wakes=False)
    app.nodes.register("old", "旧电脑", "macos", CMDS)
    r = await call(app, "device.list")
    rows = {d["node_id"]: d for d in r["devices"]}
    assert rows["mac"].get("silent") is True and rows["mac"]["online"] is False and "silent" not in rows["old"]
    quiet, off = r["note"].split("离线的设备")
    assert "书房的电脑" in quiet and "没响应" in quiet and "旧电脑" in off


async def test_in_flight_command_survives_on_desktop_only(app):
    """Mac 判成没响应时在途命令接着等（它忙完会回结果）；手机被冻结时照旧立刻按结果未知收掉。"""
    out = {}
    for nid, plat in (("mac", "macos"), ("phone", "android")):
        frames: list = []

        async def send(frame, frames=frames):
            frames.append(frame)

        app.nodes.register(nid, nid, plat, CMDS)
        app.nodes.attach(nid, send)
        task = asyncio.create_task(app.nodes.invoke(nid, "x", {}))
        await until(lambda: frames, "命令发出")
        app.nodes.silence(nid, send, keep_running=bool(presence.rule(plat)["keep_running"]))
        await asyncio.sleep(0.05)
        out[nid] = (task, frames, send)
    mac_task, mac_frames, mac_send = out["mac"]
    phone_task = out["phone"][0]
    assert phone_task.done() and isinstance(phone_task.exception(), NodeError) and phone_task.exception().outcome == "unknown"
    assert not mac_task.done()
    app.nodes.attach("mac", mac_send)  # 忙完了：回到在线，把结果交回来
    assert app.nodes.resolve(mac_frames[0]["id"], True, {"v": 1})
    assert (await mac_task)["result"] == {"v": 1}


async def test_in_flight_command_ends_when_silent_connection_drops(app):
    frames: list = []

    async def send(frame):
        frames.append(frame)

    app.nodes.register("mac", "mac", "macos", CMDS)
    app.nodes.attach("mac", send)
    task = asyncio.create_task(app.nodes.invoke("mac", "x", {}))
    await until(lambda: frames, "命令发出")
    app.nodes.silence("mac", send, keep_running=True)
    left = app.nodes._left["mac"]
    app.nodes.detach("mac", send)  # 没响应之后连接真断了：在途命令这时才按结果未知收掉
    with pytest.raises(NodeError) as e:
        await task
    assert e.value.outcome == "unknown"
    assert app.nodes._left["mac"] == left  # 离开时间从没响应那一刻算，不往后刷


# ---------- 执行环境（venue）----------
async def test_venue_tells_silent_from_offline(app):
    """事实里把「没响应（连接还在）」和「不在线」分开说；查事实本身不去叫醒（叫醒在 exec.run / file.* 带 device_id 调用时）。"""
    seen: list = []
    tries, send = silent_mac(app, seen, wakes=False)
    f = await venue.decide(app)
    text = venue.render(f)
    assert tries == [] and f.computers[0]["status"] == "silent" and f.computers[0]["node_id"] == "mac"
    assert "没响应" in text and "不在线" not in text and "试着叫醒" in text
    app.nodes.detach("mac", send)
    f = await venue.decide(app)
    assert f.computers[0]["status"] == "offline" and "此刻不在线" in venue.render(f) and "请他打开电脑上的 Familiar" in venue.render(f)


async def test_work_stays_on_mac_that_went_silent_mid_turn(app):
    """这一轮模型已经在他的 Mac 上干过活，做到一半那台没响应了：漏写 device_id 的命令仍指向那台（先试，照实报没响应），不悄悄落到 Core 主机上跑；
    真断开了才不再指向它。"""
    seen: list = []
    tries, send = silent_mac(app, seen, wakes=False)
    app.nodes.attach("mac", send)
    ctx = ToolContext("main", turn_id="t-presence", origin=Origin.CHAT, allow=ALLOW_ALL)
    ctx.turn["calls"] = [{"name": "exec.run", "status": "ok", "args": {"command": "pwd", "device_id": "mac"}}]
    app.nodes.silence("mac", send, keep_running=True)
    assert venue.aim(app, ctx, "exec.run", {"command": "ls ~/Downloads"}).get("device_id") == "mac"
    app.nodes.detach("mac", send)
    assert "device_id" not in venue.aim(app, ctx, "exec.run", {"command": "ls ~/Downloads"})


# ---------- 走真网关 ----------
async def register(w, node_id: str, platform: str):
    await w.send({"type": "req", "id": "reg", "method": "node.register", "params": {"node_id": node_id, "platform": platform, "commands": CMDS}})
    await until(lambda: any(f.get("id") == "reg" for f in w.frames), "node.register")


async def answer_invokes(w, done: set):
    """假设备：收到 invoke 就回结果（只在不冻结时）。"""
    while True:
        for f in list(w.frames):
            if f.get("type") == "invoke" and f["id"] not in done and not w.frozen:
                done.add(f["id"])
                await w.send({"type": "req", "id": f"r-{f['id']}", "method": "client.invoke.result",
                              "params": {"invoke_id": f["id"], "ok": True, "result": {"echo": f["command"]}}})
        await asyncio.sleep(0.02)


@pytest.mark.cfg(ws_heartbeat_s=0.5, ws_sleep_max_s=600)
async def test_busy_mac_outlasts_frozen_phone(client, app):
    """同时不回 PONG：手机一次没回音就算被冻结；Mac 要连着几次，这时还算在线。"""
    wp, phone = await join(client, app, "phone", "android")
    wm, mac = await join(client, app, "mac", "macos")
    await register(wp, "phone", "android")
    await register(wm, "mac", "macos")
    await until(lambda: phone.asleep, "手机进入睡眠")
    assert not mac.asleep and app.nodes.online("mac")
    wm.frozen = False  # Mac 忙完了，下一次心跳就回音：整个过程没被判过没响应
    await asyncio.sleep(2.5)
    assert not mac.asleep and app.nodes.online("mac") and phone.asleep


@pytest.mark.cfg(ws_heartbeat_s=0.2, ws_sleep_max_s=600)
async def test_silent_mac_is_tried_and_runs_the_command(client, app, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="pam.entry.gateway")
    w, conn = await join(client, app, "mac", "macos")
    await register(w, "mac", "macos")
    worker = asyncio.create_task(answer_invokes(w, set()))
    try:
        await until(lambda: conn.asleep, "判成没响应")
        assert app.nodes.silent("mac") and not app.nodes.online("mac") and conn in client.gw.conns
        assert "连接还在" in app.nodes.away("mac")
        w.frozen = False  # 进程缓过来了，但它自己还没发任何一帧
        r = await call(app, "device.invoke", node_id="mac", command="x")
        assert r["result"] == {"echo": "x"} and not conn.asleep and app.nodes.online("mac")
        assert "ws 试一次 node=mac：有回音" in caplog.text
    finally:
        worker.cancel()


@pytest.mark.cfg(ws_heartbeat_s=0.2, ws_sleep_max_s=600)
async def test_silent_mac_that_stays_silent(client, app):
    override(app, "[macos]\nmisses = 1\nprobe_wait_s = 0.3\n")  # 热改：门槛和试多久都从覆盖文件取
    w, conn = await join(client, app, "mac", "macos")
    await register(w, "mac", "macos")
    await until(lambda: conn.asleep, "判成没响应")
    r = await call(app, "device.invoke", node_id="mac", command="x")
    assert "没响应" in r["error"] and "不在线" not in r["error"]
    assert conn.asleep and conn in client.gw.conns and not w.closed  # 试过没回音：连接照旧留着等它
    assert not any(f.get("type") == "invoke" for f in w.frames)  # 命令没有发过去：它醒来不会执行一条过期的命令
    await w.ws.close()
    await until(lambda: conn not in client.gw.conns, "连接断开")
    r = await call(app, "device.invoke", node_id="mac", command="x")
    assert "不在线" in r["error"] and "没响应" not in r["error"]


@pytest.mark.cfg(ws_heartbeat_s=0.2, ws_sleep_max_s=600)
async def test_frozen_phone_is_not_probed(client, app):
    """手机被系统冻结：不补发心跳去试（默认 probe_wait_s=0），命令不发；它自己醒来发一帧才恢复。"""
    w, conn = await join(client, app, "phone", "android")
    await register(w, "phone", "android")
    await until(lambda: conn.asleep, "进入睡眠")
    probes: list = []
    real = conn.live.probe

    async def spy(wait_s):
        probes.append(wait_s)
        return await real(wait_s)

    conn.live.probe = spy
    # 客户端保持冻结：睡着期间网关本来就每拍照发 PING（保 NAT），这时若让它回 PONG，任何一拍都会把它叫醒——慢机器上 call 跨过一拍就把 conn.asleep 弄没了（daheng 偶发红）。
    # 「不靠 Core 去叫」由 spy 断言：Core 没调 probe，命令也没发出。
    r = await call(app, "device.invoke", node_id="phone", command="x")
    assert probes == [] and r["online"] is False and conn.asleep
    assert not any(f.get("type") == "invoke" for f in w.frames)
    await w.send({"type": "ping"})
    await until(lambda: not conn.asleep, "手机自己醒来")
    assert app.nodes.online("phone")


# ---------- 假模型跑整轮 ----------
async def test_turn_tries_silent_mac_before_answering(app, fake_llm):
    seen: list = []
    tries, _ = silent_mac(app, seen, wakes=False)
    fake_llm.push(tool_call("device.invoke", node_id="mac", command="x"), "电脑没响应，过一会儿再试。")
    await app.agent.run_turn("在我电脑上跑一下 x", session_id="main")
    result = next(m["content"] for m in reversed(fake_llm.calls[-1]["messages"]) if m["role"] == "tool")
    assert tries == ["mac"] and "没响应" in result and "连接还在" in result and "不在线" not in result


async def test_turn_wakes_silent_mac_and_runs(app, fake_llm):
    seen: list = []
    tries, _ = silent_mac(app, seen, wakes=True)
    fake_llm.push(tool_call("device.invoke", node_id="mac", command="x"), "跑完了。")
    await app.agent.run_turn("在我电脑上跑一下 x", session_id="main")
    result = next(m["content"] for m in reversed(fake_llm.calls[-1]["messages"]) if m["role"] == "tool")
    assert tries == ["mac"] and '"done"' in result and "没响应" not in result and [f["command"] for f in seen] == ["x"]
