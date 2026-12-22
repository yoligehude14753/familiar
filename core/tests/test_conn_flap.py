# 设备连接意外断掉（换线路、App 更新后重开、Familiar 服务刚重启）那几秒：算「在重连」，不算不在线（docs/design/presence.md）。
# 要用它的工具先等它连回来（policies/presence.toml 的 reconnect_wait_s），等不到才照实说不在线；这一轮的执行环境照旧指向那台电脑。
# 被移除、先没响应再断、断开前自己报了睡眠 / 退出、iPhone 切后台断开都不算在重连，照旧马上说不在线。
# 怎么跑：cd core && uv run pytest -q tests/test_conn_flap.py
from pam.base.tool_api import ALLOW_ALL, Origin

import asyncio
import time

from pam.base import presence
from pam.turn import venue
from pam.store.db import now
from pam.mesh.nodes import Nodes
from pam.base.tool_api import ToolContext
from test_presence import CMDS, call, override

ASK = "看下我 Mac 下载文件夹里最大的几个文件"


def mac(app, frames: list, nid="mac"):
    """假 Mac：登记、连上；fs.read 回一小段文本，其余命令回 done。"""
    async def send(frame):
        frames.append(frame)
        if frame.get("type") != "invoke":
            return
        if frame["command"] == "fs.read":
            app.nodes.resolve(frame["id"], True, {"text": "hi", "bytes": 2, "size": 2, "more": False})
        else:
            app.nodes.resolve(frame["id"], True, {"done": True})

    app.nodes.register(nid, "书房的电脑", "macos", [*CMDS, {"name": "fs.read", "timeout_ms": 20000}])
    app.nodes.attach(nid, send)
    return send


def back_after(app, nid: str, send, delay: float):
    async def later():
        await asyncio.sleep(delay)
        app.nodes.attach(nid, send)
    return asyncio.ensure_future(later())


# ---------- 门槛（policy）----------
def test_reconnect_window_is_policy(app):
    assert presence.rule("macos")["reconnect_wait_s"] == 30 and presence.rule("android")["reconnect_wait_s"] == 30
    assert presence.rule("ios")["reconnect_wait_s"] == 0  # iPhone 切后台就断开，不是在重连
    override(app, "[macos]\nreconnect_wait_s = 5\n")
    assert presence.rule("macos")["reconnect_wait_s"] == 5 and presence.rule("android")["reconnect_wait_s"] == 30


# ---------- 状态 ----------
async def test_dropped_connection_is_reconnecting_not_offline(app):
    frames: list = []
    send = mac(app, frames)
    app.nodes.detach("mac", send)  # 连接意外断了（1006）
    d = app.nodes.describe("mac")
    assert d["online"] is False and d.get("reconnecting") is True and "silent" not in d
    assert 0 < app.nodes.reconnecting("mac") <= 30
    assert next(n for n in app.nodes.list() if n["node_id"] == "mac").get("reconnecting") is True
    app.nodes.attach("mac", send)  # 连回来
    assert app.nodes.online("mac") and app.nodes.reconnecting("mac") == 0 and "reconnecting" not in app.nodes.describe("mac")


async def test_not_reconnecting_when_removed_silent_or_said_bye(app):
    frames: list = []
    send = mac(app, frames)
    app.nodes.detach("mac")  # 移除配对：全部作废
    assert app.nodes.reconnecting("mac") == 0
    app.nodes.attach("mac", send)
    app.nodes.silence("mac", send, keep_running=True)  # 先没响应、再断：睡着或卡住，不是换线路
    app.nodes.detach("mac", send)
    assert app.nodes.reconnecting("mac") == 0 and "reconnecting" not in app.nodes.describe("mac")
    app.nodes.attach("mac", send)
    app.nodes.set_state("mac", "sleeping")  # 断开前自己报了要睡
    app.nodes.detach("mac", send)
    assert app.nodes.reconnecting("mac") == 0 and "睡着了" in app.nodes.away("mac")


async def test_iphone_going_background_is_not_waited_for(app):
    async def send(frame):
        pass

    app.nodes.register("iph", "iPhone", "ios", CMDS)
    app.nodes.attach("iph", send)
    app.nodes.detach("iph", send)
    assert app.nodes.reconnecting("iph") == 0


async def test_window_runs_out(app):
    frames: list = []
    send = mac(app, frames)
    override(app, "[macos]\nreconnect_wait_s = 0.3\n")
    app.nodes.detach("mac", send)
    t = time.monotonic()
    r = await call(app, "file.read", path="/Users/x/Downloads/a.txt", device_id="mac")
    assert time.monotonic() - t >= 0.2  # 先等了，没等到
    assert "不在线" in r["error"] and not [f for f in frames if f.get("type") == "invoke"]
    t = time.monotonic()
    r = await call(app, "file.read", path="/Users/x/Downloads/a.txt", device_id="mac")
    assert time.monotonic() - t < 0.2 and "不在线" in r["error"]  # 窗口过了：马上照实说，不再等


# ---------- 工具先等它连回来 ----------
async def test_named_mac_drops_and_comes_back_file_read_waits(app):
    frames: list = []
    send = mac(app, frames)
    app.nodes.detach("mac", send)
    back = back_after(app, "mac", send, 0.3)
    r = await call(app, "file.read", path="/Users/x/Downloads/a.txt", device_id="mac")
    await back
    assert "error" not in r, r
    assert [f["command"] for f in frames if f.get("type") == "invoke"] == ["fs.read"]


async def test_named_by_display_name_waits_too(app):
    frames: list = []
    send = mac(app, frames)
    app.nodes.detach("mac", send)
    back = back_after(app, "mac", send, 0.2)
    r = await call(app, "file.read", path="/Users/x/Downloads/a.txt", device_id="书房的电脑")  # device_id 写设备名
    await back
    assert "error" not in r, r
    assert [f["command"] for f in frames if f.get("type") == "invoke"] == ["fs.read"]


async def test_unnamed_device_waits_for_the_reconnecting_one(app):
    frames: list = []
    send = mac(app, frames)
    app.nodes.detach("mac", send)
    back = back_after(app, "mac", send, 0.2)
    r = await call(app, "device.invoke", command="x")
    await back
    assert r["result"] == {"done": True}


async def test_removed_device_says_offline_at_once(app):
    frames: list = []
    mac(app, frames)
    app.nodes.detach("mac")
    t = time.monotonic()
    r = await call(app, "file.read", path="/Users/x/Downloads/a.txt", device_id="mac")
    assert time.monotonic() - t < 0.5 and "不在线" in r["error"]


# ---------- 执行环境（venue）----------
async def test_venue_keeps_the_reconnecting_mac(app):
    """这一轮刚开始时电脑正在重连：事实里写「刚断开几秒、多半在重连」，不给「电脑不在线」的说法，照常指向那台，工具调用时再等它。"""
    frames: list = []
    send = mac(app, frames)
    app.nodes.detach("mac", send)
    f = await venue.decide(app)
    text = venue.render(f)
    assert [(c["node_id"], c["status"]) for c in f.computers] == [("mac", "reconnecting")]
    assert "device_id=mac" in text and "此刻不在线" not in text and "读不到" not in text
    env = next(e for e in f.envs if e["venue"] == "computer")
    assert env["status"] == "reconnecting" and "重连" in env["note"]
    ctx = ToolContext("main", turn_id="t-flap", origin=Origin.CHAT, allow=ALLOW_ALL)
    ctx.turn["calls"] = [{"name": "exec.run", "status": "ok", "args": {"device_id": "mac"}}]  # 这一轮模型已经在这台上干过活
    assert venue.aim(app, ctx, "exec.run", {"command": "ls ~/Downloads"}).get("device_id") == "mac"
    override(app, "[macos]\nreconnect_wait_s = 0\n")  # 等不回来（窗口过了）：照旧按不在线说
    f = await venue.decide(app)
    assert f.computers[0]["status"] == "offline" and "此刻不在线" in venue.render(f)


async def test_core_restart_counts_recent_devices_as_reconnecting(app):
    """Familiar 服务刚重启：重启前不久还连着的设备都还没来得及连回来，算在重连；早就断开的照旧不在线。"""
    frames: list = []
    mac(app, frames)
    app.nodes.register("old", "旧电脑", "macos", CMDS)
    with app.db.write() as c:
        c.execute("UPDATE nodes SET last_seen_at=? WHERE node_id=?", (now() - 86400, "old"))
    fresh = Nodes(app.db, app.bus)
    assert fresh.reconnecting("mac") > 0 and fresh.reconnecting("old") == 0
    assert fresh.left_within("mac", 5)
    app.nodes = fresh
    f = await venue.decide(app)
    assert f.computers[0]["status"] == "reconnecting" and f.computers[0]["node_id"] == "mac"
