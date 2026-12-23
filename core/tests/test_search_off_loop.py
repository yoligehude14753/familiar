# 搜索不占事件循环：search RPC 每次按键都会扫消息表、读产物正文、过记忆和人物页，必须放线程里跑（不然心跳、回合、别的请求都被卡住）。
# core.status 的「模型服务可达」缓存过期时，几个端同时问共用同一次探测。
from __future__ import annotations

import asyncio
import threading

from pam.entry import status_rpc
from pam.entry.rpc import Rpc
from pam.store.db import new_id


async def test_search_query_runs_off_the_event_loop(app, monkeypatch):
    app.modules.set("search", True)
    main = app.session_store.main_session_id()
    app.session_store.add_message(main, "user", "周末想去喝咖啡", message_id=new_id("msg"))
    loop_thread = threading.get_ident()
    seen: list[int] = []
    real = app.search.query

    def spy(*a, **k):
        seen.append(threading.get_ident())
        return real(*a, **k)

    monkeypatch.setattr(app.search, "query", spy)
    r = await Rpc(app, background=lambda c: None).call("search", {"query": "咖啡", "types": ["chat"]})
    assert seen and seen[0] != loop_thread  # 不在事件循环线程里
    assert r["groups"] and r["groups"][0]["total"] == 1  # 结果不变


async def test_relay_probe_is_shared_by_concurrent_status_calls(app, monkeypatch):
    calls = {"n": 0}
    loop_thread = threading.get_ident()
    tokens = []

    def read_token():
        tokens.append(threading.get_ident())
        return None

    class R:
        status_code = 200

    class C:
        def __init__(self, *a, **k): ...
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def get(self, *a, **k):
            calls["n"] += 1
            await asyncio.sleep(0.05)
            return R()

    monkeypatch.setattr(app.cfg.providers[0], "read_token", read_token)
    monkeypatch.setattr(status_rpc.httpx, "AsyncClient", C)
    status_rpc._relay.pop(app, None)
    getattr(status_rpc, "_probing", {}).pop(app, None)
    got = await asyncio.gather(*(status_rpc.relay_ok(app) for _ in range(6)))
    assert got == [True] * 6
    assert calls["n"] == 1  # 6 个同时问只探一次（第一个 provider 就通）
    assert len(tokens) == 1 and tokens[0] != loop_thread


async def test_relay_probe_cache_still_used_and_expires(app, monkeypatch):
    status_rpc.prime_relay(app, True)
    assert await status_rpc.relay_ok(app) is True  # 缓存内不探
    status_rpc._relay[app] = (0.0, False)  # 过期后重新探
    getattr(status_rpc, "_probing", {}).pop(app, None)
    n = {"n": 0}

    class C:
        def __init__(self, *a, **k): ...
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def get(self, *a, **k):
            n["n"] += 1
            raise status_rpc.httpx.ConnectError("x")

    monkeypatch.setattr(status_rpc.httpx, "AsyncClient", C)
    assert await status_rpc.relay_ok(app) is False


async def test_search_bad_params_still_rejected(app):
    from pam.base.rpc_base import RpcError
    import pytest

    rpc = Rpc(app, background=lambda c: None)
    with pytest.raises(RpcError):
        await rpc.call("search", {"query": "x", "types": ["nope"]})
    with pytest.raises(RpcError):
        await rpc.call("search", {"query": "x", "limit": "abc"})
