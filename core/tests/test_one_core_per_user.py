# 一个用户一台 Familiar（docs/design/one-core-per-user.md）：设备加入某台 Familiar 之后只连它——
# 登录 / 刷新 / 申请 / 握手带上 bound（那台的 host_id），落到别的 Familiar 上回 wrong_core，绝不签令牌、绝不悄悄换过去；
# /v1/health、hello_ok、core.status 报 host_id；发给别的机器的名册不带这台 Familiar 自己的回环地址；
# 这台电脑上的 Core 退休：数据移进存档不删，pam serve / daemon 不再从这个数据目录起，--undo 能原样恢复。
from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from pam import cli
from pam.datalife import retire
from pam.runtime.core_lock import CoreLock
from pam.identity import trust
from pam.entry.gateway import Gateway
from test_gateway import WS, connect, login
from conftest import gw_tasks

OTHER = "abcdefghijklmnop"  # 另一台 Familiar 的 host_id（16 位小写 base32 形状，a-z2-7）
LAN = "192.168.1.20"


@web.middleware
async def fake_remote(req, handler):
    r = req.headers.get("X-Test-Remote")
    return await handler(req.clone(remote=r) if r else req)


@pytest.fixture
async def client(app, tmp_path):
    (tmp_path / "webdist").mkdir()
    (tmp_path / "webdist" / "index.html").write_text("<html>pam web</html>")
    gw = Gateway(app, tmp_path / "webdist")
    wa = gw.make_app()
    wa.middlewares.insert(0, fake_remote)
    # 本机客户端带 core.json 里的本机口令（测试里是 conftest.TEST_LOCAL_TOKEN）：免登录不再认“对端是回环”本身
    c = TestClient(TestServer(wa), headers={"X-Pam-Local": app.local_token})
    await c.start_server()
    c.gw = gw
    yield c
    for t in list(gw_tasks()):
        t.cancel()
    await c.close()


def body(**kw):
    return {"node_id": "mac1", "platform": "macos", "display_name": "我的 Mac", **kw}


# ---------- host_id 对外可见 ----------
async def test_health_and_hello_report_host_id(client, app):
    host_id = app.keys.host_id
    assert len(host_id) == 16
    h = await (await client.get("/v1/health")).json()
    assert h["host_id"] == host_id
    tok = await login(client, app)
    assert tok["host_id"] == host_id
    w, ok = await connect(client, tok["access_token"])
    assert ok["type"] == "hello_ok" and ok["host_id"] == host_id
    st = await w.req("core.status")
    assert st["result"]["host_id"] == host_id
    await w.ws.close()


# ---------- bound：登录 / 刷新 / 申请 ----------
async def test_login_with_matching_or_missing_bound_works(client, app):
    for extra in ({}, {"bound": app.keys.host_id}, {"bound": app.keys.host_id.upper()}, {"bound": ""}, {"bound": "不是host_id"}, {"bound": "short"}, {"bound": None}):
        r = await client.post("/v1/auth/login", json=body(**extra))
        assert r.status == 200, extra  # 老端 / 坏值 / 对得上：和以前一样


async def test_login_with_other_bound_is_refused_without_token(client, app):
    r = await client.post("/v1/auth/login", json=body(bound=OTHER))
    assert r.status == 409
    err = (await r.json())["error"]
    assert err["code"] == "wrong_core" and err["host_id"] == app.keys.host_id
    assert "access_token" not in err
    assert app.db.one("SELECT 1 FROM devices WHERE node_id = ?", ("mac1",)) is None  # 没登记设备、没签令牌
    assert app.db.one("SELECT 1 FROM auth_tokens LIMIT 1") is None


@pytest.mark.cfg(auto_login=True)
async def test_auto_login_also_checks_bound(client, app):
    # 本机免登录是最容易「悄悄换过去」的一条：设备本来加入的是服务器，落到本机开发进程上，免登录照签——现在要先对得上
    r = await client.post("/v1/auth/login", json={"node_id": "mac1", "platform": "macos", "bound": OTHER})
    assert r.status == 409 and (await r.json())["error"]["code"] == "wrong_core"
    r = await client.post("/v1/auth/login", json={"node_id": "mac1", "platform": "macos", "bound": app.keys.host_id})
    assert r.status == 200


async def test_refresh_checks_bound(client, app):
    tok = await login(client, app)
    r = await client.post("/v1/auth/refresh", json={"refresh_token": tok["refresh_token"], "node_id": "mac1", "bound": OTHER})
    assert r.status == 409 and (await r.json())["error"]["code"] == "wrong_core"
    r = await client.post("/v1/auth/refresh", json={"refresh_token": tok["refresh_token"], "node_id": "mac1", "bound": app.keys.host_id})
    assert r.status == 200  # 上一次被拒没有消耗刷新令牌


async def test_recover_and_login_request_routes_are_gone(client, app):
    """恢复码 / 6 位确认的 HTTP 入口已物理删除：bound 校验在这两条路上不再存在（404 / 405），也没有任何状态被写。"""
    for path in ("/v1/auth/recover", "/v1/auth/login_request"):
        r = await client.post(path, json={"node_id": "new1", "platform": "android", "bound": OTHER})
        assert r.status in (404, 405), path
    assert not app.auth.device("new1")


# ---------- bound：握手 ----------
async def test_hello_with_other_bound_gets_wrong_core_and_close_4412(client, app):
    tok = await login(client, app)
    w = WS(await client.ws_connect("/v1/ws"))
    await w.send({"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"], "node_id": "mac1", "platform": "macos", "last_seq": 0, "bound": OTHER})
    f = await w.until(lambda f: f.get("type") == "error")
    assert f["error"]["code"] == "wrong_core" and f["error"]["host_id"] == app.keys.host_id
    msg = await w.ws.receive()
    assert w.ws.close_code == 4412
    # 带对的 bound / 不带：照常
    for extra in ({"bound": app.keys.host_id}, {}):
        w = WS(await client.ws_connect("/v1/ws"))
        await w.send({"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"], "node_id": "mac1", "platform": "macos", "last_seq": 0, **extra})
        ok = await w.until(lambda f: f.get("type") in ("hello_ok", "error"))
        assert ok["type"] == "hello_ok"
        await w.ws.close()


# ---------- 名册：不把这台 Familiar 的回环地址发给别的机器 ----------
async def test_roster_for_other_machines_drops_own_loopback(client, app):
    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    app.cfg.internet_url = "https://familiar.example.org"
    local = await (await client.post("/v1/auth/login", json=body())).json()
    assert any(r["kind"] == "local" for r in local["roster"])  # Core 本机自己的进程：保留
    remote = app.auth.login("phone1", "android", local=False)  # 局域网里的设备（加入链接 / 设备凭据换来）
    kinds = [r["kind"] for r in remote["roster"]]
    assert "local" not in kinds and kinds, remote["roster"]
    assert [r["priority"] for r in remote["roster"]] == list(range(len(kinds)))  # 优先级连续
    bearer = {"Authorization": "Bearer " + remote["access_token"]}
    h = await (await client.get("/v1/health", headers={"X-Test-Remote": LAN, **bearer})).json()
    assert all(r["kind"] != "local" for r in h["roster"])
    h = await (await client.get("/v1/health", headers={"Authorization": "Bearer " + local["access_token"]})).json()
    assert any(r["kind"] == "local" for r in h["roster"])
    r = await client.post("/v1/auth/refresh", json={"refresh_token": remote["refresh_token"], "node_id": "phone1"}, headers={"X-Test-Remote": LAN})
    assert all(x["kind"] != "local" for x in (await r.json())["roster"])


async def test_roster_keeps_loopback_when_it_is_the_only_address(client, app):
    app.cfg.public_url, app.cfg.public_url_kind, app.cfg.internet_url = "", "", ""
    out = app.auth.login("phone1", "android", local=False)
    assert [r["kind"] for r in out["roster"]] == ["local"]  # 没有别的地址可给：保持以前的样子，不给空名册


def test_loopback_peer():
    def loop(peer):
        return trust.conn_origin(peer, False, "lan").loopback

    assert loop("127.0.0.1") and loop("::1") and loop("::ffff:127.0.0.1")
    assert not loop("192.168.1.2") and not loop("203.0.113.9") and not loop("") and not loop(None)


# ---------- 退休 ----------
def seed(d):
    d.mkdir(parents=True, exist_ok=True)
    (d / "pam.db").write_bytes(b"db")
    (d / "pam.db-wal").write_bytes(b"wal")
    (d / "keys").mkdir()
    (d / "keys" / "noise.key").write_bytes(b"k")
    (d / "config.toml").write_text("[gateway]\n")
    (d / "logs").mkdir()
    (d / "logs" / "core.log").write_text("log")


def test_retire_moves_everything_and_undo_restores(tmp_path):
    d = tmp_path / "solo"
    seed(d)
    dest = retire.retire(d, to=OTHER)
    assert retire.read(d)["to"] == OTHER
    assert sorted(p.name for p in d.iterdir()) == ["archive", "logs", "retired.json"]
    assert (dest / "pam.db").read_bytes() == b"db" and (dest / "keys" / "noise.key").read_bytes() == b"k"  # 一个字节没删
    again = retire.retire(d, to=OTHER)  # 重复退休：不再移、不丢
    assert again == dest and (dest / "pam.db").exists()
    retire.undo(d)
    assert (d / "pam.db").read_bytes() == b"db" and (d / "config.toml").exists() and retire.read(d) is None
    assert not (d / "archive").exists()


def test_undo_refuses_to_overwrite_new_data(tmp_path):
    d = tmp_path / "solo"
    seed(d)
    retire.retire(d)
    (d / "pam.db").write_bytes(b"new")  # 退休后又新建了
    with pytest.raises(ValueError):
        retire.undo(d)
    assert (d / "pam.db").read_bytes() == b"new" and retire.read(d) is not None


def test_undo_when_not_retired(tmp_path):
    with pytest.raises(ValueError):
        retire.undo(tmp_path)


@pytest.mark.parametrize("cmd", ["serve", "daemon"])
def test_serve_and_daemon_refuse_retired_data_dir(tmp_path, cmd, capsys):
    d = tmp_path / "solo"
    seed(d)
    retire.retire(d, to=OTHER)
    before = sorted(p.name for p in d.iterdir())
    assert cli.main(["--data-dir", str(d), cmd]) == retire.EXIT_CODE == 4
    assert "已经退休" in capsys.readouterr().err
    assert sorted(p.name for p in d.iterdir()) == before  # 没开库、没建 pam.db、没起新的 Core


def test_pam_retire_command_and_undo(tmp_path, capsys):
    d = tmp_path / "solo"
    seed(d)
    assert cli.main(["--data-dir", str(d), "retire", "--to", OTHER]) == 0
    assert retire.read(d)["to"] == OTHER and not (d / "pam.db").exists()
    assert cli.main(["--data-dir", str(d), "retire", "--undo"]) == 0
    assert (d / "pam.db").exists() and retire.read(d) is None
    assert cli.main(["--data-dir", str(d), "retire", "--undo"]) == 1  # 没退休过


def test_pam_retire_refuses_while_core_runs(tmp_path, capsys):
    d = tmp_path / "solo"
    seed(d)
    lock = CoreLock.try_acquire(d, role="serve", cmd="serve")
    try:
        assert cli.main(["--data-dir", str(d), "retire"]) == 3
    finally:
        lock.release()
    assert (d / "pam.db").exists() and retire.read(d) is None  # Core 在跑：什么都没动


def test_pam_retire_on_empty_dir_is_noop(tmp_path, capsys):
    d = tmp_path / "empty"
    assert cli.main(["--data-dir", str(d), "retire"]) == 0
    assert retire.read(d) is None
