# Mac 睡眠、锁屏、退出让 Core 分得清（T-387）：Mac 报 node.state（active / locked / sleeping / quitting，node.register 也可带 state）；
# 锁屏时屏幕上的命令（computer.* / screen.*）不照发、如实说要先解锁，命令行和文件照常；断开前报了要睡 / 要退出的，不在线的原因照实说。假 Mac 节点。
from __future__ import annotations

from types import SimpleNamespace

import pytest

from pam.turn import venue
from pam.tools import _common
from pam.mesh.nodes import NodeError
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


def _mac(app, sent: list):
    app.nodes.register("mac1", "我的 Mac", "macos", [{"name": "system.run"}, {"name": "computer.click"}, {"name": "fs.read"}])

    async def send(frame):
        sent.append(frame["command"])
        app.nodes.resolve(frame["id"], True, {"ok": True})

    app.nodes.attach("mac1", send)
    return send


async def test_locked_mac_refuses_screen_commands_but_runs_shell(app):
    sent: list = []
    _mac(app, sent)
    rpc = Rpc(app, background=lambda c: None)
    conn = SimpleNamespace(node_ids={"mac1"})
    await rpc.call("node.state", {"state": "locked"}, conn)
    assert app.nodes.state("mac1") == "locked"
    with pytest.raises(NodeError) as e:
        await app.nodes.invoke("mac1", "computer.click", {"x": 1, "y": 1})
    assert "锁屏" in str(e.value) and "解锁" in str(e.value) and e.value.outcome == "not_sent"
    await app.nodes.invoke("mac1", "system.run", {"cmd": "ls"})
    assert sent == ["system.run"]  # 点按没发出去
    await rpc.call("node.state", {"state": "active"}, conn)
    await app.nodes.invoke("mac1", "computer.click", {"x": 1, "y": 1})
    assert sent == ["system.run", "computer.click"]


async def test_sleep_and_quit_are_told_apart_from_plain_offline(app):
    sent: list = []
    send = _mac(app, sent)
    rpc = Rpc(app, background=lambda c: None)
    conn = SimpleNamespace(node_ids={"mac1"})
    await rpc.call("node.state", {"state": "sleeping"}, conn)
    app.nodes.detach("mac1")
    assert app.nodes.state("mac1") == "sleeping"
    with pytest.raises(NodeError) as e:
        await app.nodes.invoke("mac1", "system.run", {"cmd": "ls"})
    assert "睡着了" in str(e.value)
    assert "睡着了" in _common.mac_node(app, {"device_id": "mac1"})[1]
    app.nodes.attach("mac1", send)  # 醒了连回来：不再算睡着
    assert app.nodes.state("mac1") == "active"
    await rpc.call("node.state", {"state": "quitting"}, conn)
    app.nodes.detach("mac1")
    assert app.nodes.state("mac1") == "quit" and "重新打开 Familiar" in app.nodes.offline_note("mac1")
    app.nodes.attach("mac1", send)
    app.nodes.detach("mac1")  # 没报就断了（断网等）：说不清，不乱讲原因
    assert app.nodes.state("mac1") is None and app.nodes.offline_note("mac1") == ""


async def test_register_carries_state_and_bad_state_rejected(app):
    rpc = Rpc(app, background=lambda c: None)
    conn = SimpleNamespace(node_ids=set(), platform="macos", send=None)

    async def send(frame):
        pass

    conn.send = send
    await rpc.call("node.register", {"node_id": "mac2", "display_name": "Mac", "platform": "macos", "commands": [], "state": "locked"}, conn)
    assert app.nodes.state("mac2") == "locked"
    with pytest.raises(RpcError):
        await rpc.call("node.state", {"state": "napping"}, conn)
    other = SimpleNamespace(node_ids={"mac9"})
    with pytest.raises(RpcError):
        await rpc.call("node.state", {"node_id": "mac2", "state": "active"}, other)  # 别的连接不能改这台的状态（第一个写入前就拒）
    assert app.nodes.state("mac2") == "locked"


async def test_venue_note_says_locked(app):
    sent: list = []
    _mac(app, sent)
    app.nodes.set_state("mac1", "locked")
    envs = venue._envs(app, "offline", None, None, venue._macs(app))
    note = next(e["note"] for e in envs if e["venue"] == "computer")
    assert "锁屏" in note and "解锁" in note
