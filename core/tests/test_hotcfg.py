# 热配置的只读视图（pam.hotcfg，docs/design/hotcfg.md §3）：config.overrides 列出每个参数覆盖文件改了哪些键、Core 吃没吃上、哪些后台功能被关了；
# /v1/health.design_overrides 只给内容指纹和吃没吃上（ops/hotcfg.sh 写完在那台上走回环核对），不带内容；health 不要登录，只有本机回环直连（没经过隧道、反代、公网入口）才带。
from __future__ import annotations

import hashlib

import pytest
from aiohttp.test_utils import TestClient, TestServer

from pam.conf import hotcfg
from pam.mesh import tunnel
from pam.entry.gateway import Gateway
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）
from test_lan_login import LAN, RELAYED, TAILNET, fake_remote
from conftest import gw_tasks


def _write(app, name: str, text: str):
    p = app.cfg.data_dir / "design" / "policies" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_no_overrides(app):
    o = hotcfg.overrides()
    assert o["overrides"] == [] and hotcfg.fingerprints() == {}
    assert all(f["enabled"] for f in o["features"]) and o["client_config"]["values"] == {"tunnel": {"deny": list(tunnel.DENY)}, "edition": {"unrestricted": True}, "media": {"bulk_min_mb": 8, "bulk_parallel": 2}, "orchestration": {"unlimited": True}}


def test_lists_applied_and_rejected(app):
    feat = _write(app, "features.toml", "feed = false\n")
    _write(app, "goals.toml", "[history]\npull = false\n")
    _write(app, "nosuchdomain.toml", "a = 1\n")
    _write(app, "client.toml", "[links\n")
    rows = {r["domain"]: r for r in hotcfg.overrides()["overrides"]}
    assert rows["features"]["applied"] and rows["features"]["keys"] == ["feed"] and rows["features"]["values"] == {"feed": False}
    assert rows["goals"]["applied"] and rows["goals"]["keys"] == ["history.pull"]
    assert not rows["nosuchdomain"]["applied"] and "包里没有" in rows["nosuchdomain"]["error"]
    assert not rows["client"]["applied"] and rows["client"]["error"]
    assert [f["id"] for f in hotcfg.overrides()["features"] if not f["enabled"]] == ["feed"]

    fp = hotcfg.fingerprints()
    assert fp["policies/features.toml"] == {"sha": hashlib.sha1(feat.read_bytes()).hexdigest()[:12], "applied": True}
    assert fp["policies/client.toml"]["applied"] is False and set(fp) == {f"policies/{n}.toml" for n in rows}


async def test_rpc_and_health(client, app):
    _write(app, "features.toml", "ideas = false\n")
    h = await (await client.get("/v1/health")).json()
    assert set(h["design_overrides"]) == {"policies/features.toml"} and set(h["design_overrides"]["policies/features.toml"]) == {"sha", "applied"}
    tok = await login(client, app)
    w, ok = await connect(client, tok["access_token"])
    r = await w.req("config.overrides")
    assert r["ok"], r
    assert r["result"]["overrides"][0]["values"] == {"ideas": False}
    await w.ws.close()


@pytest.fixture
async def remote_client(app, tmp_path):
    """对端地址可改写（X-Test-Remote）的网关，同 test_lan_login。"""
    (tmp_path / "webdist").mkdir()
    (tmp_path / "webdist" / "index.html").write_text("<html>pam web</html>")
    gw = Gateway(app, tmp_path / "webdist")
    wa = gw.make_app()
    wa.middlewares.insert(0, fake_remote)
    c = TestClient(TestServer(wa))
    await c.start_server()
    yield c
    for t in list(gw_tasks()):
        t.cancel()
    await c.close()


async def test_health_fingerprints_only_for_direct_loopback(remote_client, app):
    _write(app, "features.toml", "ideas = false\n")

    async def health(remote=None, headers=None):
        h = {**({"X-Test-Remote": remote} if remote else {}), **(headers or {})}
        return await (await remote_client.get("/v1/health", headers=h)).json()

    assert "policies/features.toml" in (await health())["design_overrides"]  # 本机回环直连：ops/hotcfg.sh 的核对
    assert "policies/features.toml" in (await health("::1"))["design_overrides"]
    for remote in (LAN, TAILNET, "203.0.113.9"):
        h = await health(remote)
        assert h["ok"] and "design_overrides" not in h, remote
    for hdr in RELAYED:  # 回环但经过 Noise 隧道 / 中继、公网入口、本机反代
        h = await health(headers=hdr)
        assert h["ok"] and "design_overrides" not in h, hdr
