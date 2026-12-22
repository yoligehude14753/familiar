import importlib.util
import json
from pathlib import Path

import aiohttp
import pytest
from aiohttp.test_utils import TestServer

from pam.entry.gateway import Gateway


@pytest.mark.parametrize("keep", [False, True])
async def test_e2e_cleanup_only_removes_current_run(app, monkeypatch, keep, tmp_path):
    monkeypatch.delenv("E2E_SSH", raising=False)
    monkeypatch.delenv("E2E_RESULTS", raising=False)
    spec = importlib.util.spec_from_file_location("e2e_cleanup", Path(__file__).resolve().parents[2] / "e2e" / "conftest.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.KEEP_DEVICES = keep
    app.auth.login("real-user", "macos", "My Mac")
    server = TestServer(Gateway(app).make_app())
    await server.start_server()
    mod.URL = str(server.make_url("")).rstrip("/")
    mod.DATA_DIR = str(tmp_path)
    (tmp_path / "core.json").write_text(json.dumps({"role": "serve", "ready": True, "port": server.port, "token": app.local_token}))
    pending = []
    monkeypatch.setattr(mod, "run", lambda coro, timeout: pending.append(coro))
    try:
        async with aiohttp.ClientSession(trust_env=False) as http:
            a = mod.Client(http, "e2e-test-a", "macos")
            b = mod.Client(http, "e2e-test-b", "android", internal=False)
            for c in (a, b):
                await c.login()
                await c.connect()
            assert "e2e-test-b" in {d["node_id"] for d in (await a.req("devices.list"))["devices"]}
            for c in (a, b):
                await c.close()
        mod.pytest_sessionfinish(None, 0)
        for coro in pending:
            await coro
        devices = {d["node_id"] for d in app.auth.devices()}
        assert "real-user" in devices
        if keep:
            assert not pending
            assert "e2e-test-b" in devices
        else:
            assert pending
            assert devices == {"real-user"}
            assert not app.db.one("SELECT 1 FROM auth_tokens WHERE (node_id='e2e-test-b' OR node_id LIKE 'e2e-cleanup-%') AND revoked=0")
    finally:
        await server.close()
        mod.LOOP.close()
