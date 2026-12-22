# 升级后首次打开聊天页转约 30 s 的排查缺口：事后要能证明「Core 收没收到 node.register 这类调用、等了多久、断线时还欠几个回包」
import asyncio
import logging

from pam.base.rpc_base import Route, conn_tag
from test_gateway import client, connect, login  # noqa: F401  client 是 fixture


def _warns(caplog, needle=""):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING and needle in r.getMessage()]


async def _settled(gw, n=100):
    for _ in range(n):
        await asyncio.sleep(0.02)
        if not gw.conns:
            return


async def test_conn_tag_has_node_and_via_only():
    class C:
        who = {"node_id": "android-a9ee", "platform": "android"}
        via = "edge+noise"

    assert conn_tag(C()) == "node=android-a9ee via=edge+noise"
    assert conn_tag(None) == "node=- via=-"


async def test_arrival_is_debug_only(client, app, caplog):
    """每个 RPC 记到达，但只在 debug 级：info 级（线上默认）不出，高频方法不刷日志。"""
    tok = await login(client, app, node_id="phone1")
    w, _ = await connect(client, tok["access_token"], node_id="phone1")
    with caplog.at_level(logging.INFO, logger="pam"):
        await w.req("core.status")
    assert "rpc 到达" not in caplog.text
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="pam"):
        await w.req("core.status")
    arrived = [r for r in caplog.records if "rpc 到达 core.status" in r.getMessage()]
    assert len(arrived) == 1 and arrived[0].levelno == logging.DEBUG and "node=phone1" in arrived[0].getMessage()
    await w.ws.close()


async def test_disconnect_with_inflight_request_warns(client, app, caplog):
    """没有回包就断线：断开时 warning 列出没回的方法、node、已等多久；handler 之后跑完、回包送不出去再记一条。"""
    gw = client.gw
    gate = asyncio.Event()
    started = asyncio.Event()

    async def hang(p, conn):
        started.set()
        await gate.wait()
        return {}

    gw.rpc.register([Route("demo.hang", hang, owner="test")])
    tok = await login(client, app, node_id="phone1")
    w, _ = await connect(client, tok["access_token"], node_id="phone1")
    with caplog.at_level(logging.INFO, logger="pam"):
        await w.send({"type": "req", "id": "x1", "method": "demo.hang", "params": {}})
        await asyncio.wait_for(started.wait(), 5)
        await asyncio.sleep(0.1)
        await w.ws.close()
        await _settled(gw)
        left = _warns(caplog, "没回包")
        assert len(left) == 1 and "demo.hang" in left[0] and "node=phone1" in left[0] and "via=" in left[0] and "已等" in left[0]
        assert not _warns(caplog, "回包没送出")
        gate.set()
        for _ in range(100):
            await asyncio.sleep(0.02)
            if _warns(caplog, "回包没送出"):
                break
    late = _warns(caplog, "回包没送出")
    assert len(late) == 1 and "demo.hang" in late[0] and "node=phone1" in late[0]


async def test_clean_disconnect_has_no_inflight_warning(client, app, caplog):
    """请求都回完了再断线：不报「没回包」，也不留在途记录。"""
    tok = await login(client, app, node_id="phone1")
    w, _ = await connect(client, tok["access_token"], node_id="phone1")
    with caplog.at_level(logging.INFO, logger="pam"):
        await w.req("core.status")
        conn = next(iter(client.gw.conns))
        assert conn.inflight == {}
        await w.ws.close()
        await _settled(client.gw)
    assert not _warns(caplog, "没回包") and not _warns(caplog, "回包没送出")
