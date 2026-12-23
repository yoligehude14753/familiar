# 设备登录体系（docs/design/user-device-management.md §5 M2–M4、docs/design/identity-system.md）：
#   M2 auth.logout：吊销本设备令牌、名册保留、可再登录
#   M3 auth.logout_others：除本机外全部作废、名册不动（口令 / 恢复码 / 6 位确认已物理删除，只剩「已登录」这一个条件）
#   M4 登录事件 + security.notice 系统通知（push 恒为 security 类）、设备页读 auth.events.list（返回体不再有 guard）
#   以及：口令时代的三条路径（设口令 / 恢复码 / 跨设备确认 / 连错限速）确实已经消失。
import argparse
import json
import time
from types import SimpleNamespace

import pytest

from pam.entry.rpc import Rpc
from pam.identity.auth import Auth
from pam.base.rpc_base import RpcError
from test_gateway import client, connect, login  # noqa: F401  client 是 fixture


def conn(node="web-1", platform="web", **who):
    return SimpleNamespace(who={"node_id": node, "platform": platform, **who}, platform=platform, node_ids=set(), public=False)


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def notices(app):
    """这个用例里发出的 security.notice 载荷（按顺序）。"""
    return [e["payload"] for e in app.bus_seen if e["event"] == "security.notice"]


@pytest.fixture(autouse=True)
def _watch(app):
    app.bus_seen = []
    app.bus.observe(lambda ev: app.bus_seen.append(ev))


def is_unauthorized(f: dict) -> bool:
    return f.get("type") == "error" and "unauthorized" in json.dumps(f)


def remote(n: int, **extra) -> dict:
    """模拟从别处（公网入口）来的请求：CF-Connecting-IP 让 Core 不把它当本机。"""
    return {"CF-Connecting-IP": f"5.5.5.{n}", **extra}


def kinds(app):
    return [r["kind"] for r in reversed(app.db.all("SELECT kind FROM login_events ORDER BY id"))]


# ---------- 口令 / 恢复码 / 跨设备确认：确认已经物理删除 ----------
async def test_passphrase_recovery_and_approval_are_gone(app, client):
    """auth.passphrase.* / auth.recovery.* / auth.guard.release / login_requests.* 都不再登记；/v1/auth/recover 等三条 HTTP 路由也没了。"""
    r = rpc(app)
    app.auth._issue("web-1", "web", "")
    for method, params in (("auth.passphrase.get", {}), ("auth.passphrase.set", {"passphrase": "xxxxxxxx"}),
                           ("auth.recovery.get", {}), ("auth.recovery.generate", {}), ("auth.recovery.ack", {}),
                           ("auth.guard.release", {}), ("login_requests.list", {}), ("login_requests.decide", {"request_id": "x"})):
        with pytest.raises(RpcError) as e:
            await r.call(method, params, conn())
        assert e.value.code == "unknown_method", method
    for path in ("/v1/auth/recover", "/v1/auth/login_request", "/v1/auth/login_poll"):
        res = await client.post(path, json={"node_id": "n1", "platform": "web"})
        assert res.status in (404, 405), (path, res.status)
    # 口令删掉之后，auth 上也不该再有那几个方法
    for gone in ("set_passphrase", "verify_passphrase", "configured", "recovery_status", "generate_recovery", "ack_recovery",
                 "verify_recovery", "recover", "reset_passphrase_local", "_recovery_norm"):
        assert not hasattr(app.auth, gone), gone


def test_owner_passphrase_commands_are_gone():
    """终端 pam owner set-passphrase / reset-passphrase / recovery-code 也没了：argparse 直接拒绝（没有「半套命令」）。"""
    from pam import cli

    p = cli.build_parser()
    subs = next(a for a in p._actions if isinstance(a, argparse._SubParsersAction))
    owner = next(a for a in subs.choices["owner"]._actions if isinstance(a, argparse._SubParsersAction))
    assert not {"set-passphrase", "reset-passphrase", "recovery-code"} & set(owner.choices)
    for argv in (["owner", "reset-passphrase", "--stdin"], ["owner", "recovery-code"], ["owner", "set-passphrase", "--stdin"]):
        with pytest.raises(SystemExit):
            p.parse_args(argv)


def test_access_keeps_only_network_mode():
    """identity/access.py 只剩联网方式那几个方法：登录队列 / 口令守卫 / 长轮询全部删除。"""
    from pam.identity.access import Access

    for gone in ("LOGIN_REQUESTED", "request", "_view", "list", "drop_node", "settle_node", "drop_pending", "decide", "poll", "poll_wait",
                 "_sweep", "_wake", "check_login", "login_failed", "login_ok", "guard", "release_guard", "sweep"):
        assert not hasattr(Access, gone) and not hasattr(__import__("pam.identity.access", fromlist=["x"]), gone), gone
    for kept in ("mode", "set_mode", "public_urls", "open_base", "noise_urls"):
        assert callable(getattr(Access, kept)), kept


# ---------- M2 登出本设备 ----------
async def test_logout_revokes_this_device_only_and_keeps_roster(client, app):
    mac = await login(client, app, "mac1", "macos")
    ph = await login(client, app, "ph1", "android")
    r = rpc(app)
    await r.call("auth.logout", {}, conn("mac1", "macos"))
    assert not app.auth.has_live_tokens("mac1") and app.auth.has_live_tokens("ph1")
    assert (await client.post("/v1/auth/refresh", json={"refresh_token": mac["refresh_token"], "node_id": "mac1"})).status == 401
    d = app.auth.device("mac1")
    assert d and not d["removed_at"]  # 名册保留，不是「已移除」
    assert "device_removed" not in [e["kind"] for e in notices(app)] and "logout" in kinds(app)
    # 再登录：本机免登录，不用重新「加入」
    assert (await client.post("/v1/auth/login", json={"node_id": "mac1", "platform": "macos"})).status == 200
    assert ph["access_token"]


async def test_logout_closes_its_connections_after_reply(client, app):
    tok = await login(client, app, "mac1")
    w, ok = await connect(client, tok["access_token"])
    res = await w.req("auth.logout")
    assert "error" not in res
    f = await w.until(is_unauthorized, timeout=5)
    assert f["type"] == "error"


async def test_logout_internal_forbidden(app):
    app.auth._issue("vnc-viewer", "web", "", internal=True)
    with pytest.raises(RpcError) as e:
        await rpc(app).call("auth.logout", {}, conn("vnc-viewer", "web", internal=True))
    assert e.value.code == "forbidden"


# ---------- M3 退出所有其他设备 ----------
async def test_logout_others_keeps_this_and_roster(app):
    r = rpc(app)
    app.auth._issue("mac1", "macos", "Mac"), app.auth._issue("ph1", "android", "手机"), app.auth._issue("web-1", "web", "网页")
    for n, p in (("mac1", "macos"), ("ph1", "android"), ("web-1", "web")):
        app.auth.upsert_device(n, p, n)
    out = await r.call("auth.logout_others", {}, conn("mac1", "macos"))  # 已登录即可，不再有口令校验
    assert out["signed_out"] == 2
    assert app.auth.has_live_tokens("mac1") and not app.auth.has_live_tokens("ph1") and not app.auth.has_live_tokens("web-1")
    assert all(not d["removed_at"] for d in app.auth.devices())  # 名册保留
    n = [x for x in notices(app) if x["kind"] == "logout_others"]
    assert len(n) == 1 and n[0]["actor_node_id"] == "mac1"


async def test_logout_others_ignores_legacy_verify_fields(app):
    """旧端还可能带 verify.passphrase / current：不再有任何口令分支，既不当场报 verify_required、也不因此被挡。"""
    r = rpc(app)
    app.auth._issue("web-1", "web", ""), app.auth._issue("ph1", "android", "")
    out = await r.call("auth.logout_others", {"verify": {"passphrase": "nope"}, "current": "nope"}, conn())
    assert out["signed_out"] == 1 and not app.auth.has_live_tokens("ph1")


async def test_logout_others_needs_logged_in_device(app):
    with pytest.raises(RpcError) as e:
        await rpc(app).call("auth.logout_others", {}, None)
    assert e.value.code == "forbidden"


# ---------- M4 登录事件与系统通知 ----------
async def test_join_events_and_notice_for_new_device(client, app):
    """本机免登录只记事件、不通知（那是本机自己）；真正新设备（加入链接）进来时才发一条 device_joined 通知，
    同一台设备用凭据换令牌（fresh=False）不再重复通知。"""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1", "192.168.5.9"], 18810  # 加入链接要给别的设备用：名册里得有它连得上的入口
    tok_mac = await login(client, app, "mac1", "macos")  # 第一台：没有别的设备，只记事件、不通知
    assert [e["kind"] for e in notices(app)] == []
    pairing = (await rpc(app).call("devices.pairing.create", {}, conn("mac1", "macos")))["token"]
    ph = app.auth.redeem_pairing(pairing, "ph1", "android", "手机", "phone", route="relay")
    n = notices(app)
    assert len(n) == 1 and n[0]["kind"] == "device_joined" and n[0]["node_id"] == "ph1" and n[0]["method"] == "pairing"
    assert n[0]["actor_node_id"] == "ph1" and "已加入" in n[0]["notify_body"]
    app.auth.redeem_device_secret(ph["device_secret"], "ph1", "android", "手机", "")  # 同一台设备用凭据回来：不重复通知
    assert len(notices(app)) == 1
    assert tok_mac["access_token"]
    ev = await rpc(app).call("auth.events.list", {}, conn("mac1", "macos"))
    assert ev["events"][0]["node_id"] == "ph1" and ev["this_node_id"] == "mac1"
    assert {e["method"] for e in ev["events"]} == {"local", "pairing", "device_secret"}
    assert "guard" not in ev  # 口令守卫删了，返回体不再带这个字段
    assert "token" not in json.dumps(ev) and "5.5.5" not in json.dumps(ev)


async def test_pairing_path_records_who_and_how(client, app):
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1", "192.168.5.9"], 18810  # 同上：加入链接要有一个别的设备连得上的入口
    await login(client, app, "mac1", "macos")
    r = rpc(app)
    tok = (await r.call("devices.pairing.create", {}, conn("mac1", "macos")))["token"]
    app.auth.redeem_pairing(tok, "ph2", "android", "新手机", route="relay")
    ev = [e for e in (await r.call("auth.events.list", {}, conn("mac1", "macos")))["events"] if e["node_id"] == "ph2"]
    assert ev[0]["method"] == "pairing" and ev[0]["route"] == "relay" and ev[0]["by_name"]
    assert [x["method"] for x in notices(app) if x["kind"] == "device_joined"] == ["pairing"]


async def test_security_notice_push_stamp_is_always_on(app):
    """security.notice 走 push 盖戳：恒为 security 类，不受推送档位和安静时段限制。"""
    from pam.initiative import push

    app.auth._issue("mac1", "macos", ""), app.auth._issue("ph1", "android", "")
    app.auth.event("logout_others", node_id="ph1", name="手机", platform="android", actor="ph1", notify=True)
    p = notices(app)[0]
    assert p["push"]["cls"] == push.SECURITY and p["push"]["alert"] is True and p["push"]["key"].startswith("sec:")
    # 通知关了推送各档、安静时段全天，security 仍然放行
    app.bus_seen.clear()
    app.cfg.language = "en"
    app.auth.event("device_removed", node_id="ph1", platform="android", actor="ph1", notify=True)
    q = notices(app)[0]
    assert q["push"] and q["push"]["cls"] == push.SECURITY


async def test_apns_payload_for_security_notice(app):
    msg = app.apns.build("security.notice", {"event_id": 7, "notify_title": "标题", "notify_body": "正文", "push": {"cls": "security", "alert": True, "key": "sec:7"}})
    blob = json.dumps(msg, ensure_ascii=False)
    assert msg and "标题" in blob and "正文" in blob and "sec:7" in blob
    assert app.apns.build("security.notice", {"event_id": 8, "notify_title": "x", "push": None}) is None  # 没盖戳（旧路径）不推


async def test_events_survive_data_reset_and_not_exported(app):
    from pam.datalife import data_controls as dc

    assert "login_events" in dc.KEEP_TABLES and "auth_throttle" in dc.KEEP_TABLES
    app.auth.event("logout", node_id="a", notify=False)
    assert app.db.one("SELECT COUNT(*) AS n FROM login_events")["n"] == 1


async def test_events_pruned_by_age_and_count(app, monkeypatch):
    from pam.identity import auth_security as sec

    t0 = time.time()
    app.auth.event("logout", node_id="old", notify=False)
    monkeypatch.setattr(time, "time", lambda: t0 + (sec.EVENT_KEEP_DAYS + 1) * 86400)
    app.auth.event("logout", node_id="new", notify=False)
    assert [e["node_id"] for e in sec.events.recent(app)] == ["new"]


async def test_events_list_only_for_devices(app):
    with pytest.raises(RpcError) as e:
        await rpc(app).call("auth.events.list", {}, conn("drv-chat", "web", internal=True))
    assert e.value.code == "forbidden"


def test_old_db_gets_new_tables(tmp_path):
    """没有新表的旧库升级：打开即建（CREATE IF NOT EXISTS），不动既有列，库版本不变。"""
    import sqlite3

    from pam.store.db import DB, SCHEMA_VERSION

    p = tmp_path / "pam.db"
    DB(p).close()
    c = sqlite3.connect(p)
    c.execute("DROP TABLE login_events"), c.execute("DROP TABLE auth_throttle"), c.commit()
    cols_before = [r[1] for r in c.execute("PRAGMA table_info(auth_tokens)")]
    c.close()
    d = DB(p)
    assert d.one("SELECT COUNT(*) AS n FROM login_events")["n"] == 0 and d.one("SELECT COUNT(*) AS n FROM auth_throttle")["n"] == 0
    assert [r["name"] for r in d.all("PRAGMA table_info(auth_tokens)")] == cols_before
    assert d.one("PRAGMA user_version")["user_version"] == SCHEMA_VERSION
    d.close()


# ---------- 本机免登录这一条路 ----------
async def test_local_auto_login_is_the_only_http_path(client, app):
    """本机 + 首台设备照旧免登录：不要口令、不要恢复码、不弹通知、不被任何限速挡；唯一记录是 method=local 的加入事件。"""
    for i in range(3):
        r = await client.post("/v1/auth/login", json={"node_id": f"d{i}", "platform": "web"})
        assert r.status == 200
    assert notices(app) == []  # 本机免登录：只记事件，不发通知
    assert kinds(app) == ["device_joined"] * 3 and {e["method"] for e in app.db.all("SELECT method FROM login_events")} == {"local"}
    assert (await client.get("/v1/health")).status == 200


async def test_public_entry_and_auto_login_off_reject_plain_login(client, app):
    """公网入口 / 本机免登录关着：POST /v1/auth/login 一律 401（口令已删除，没有第二条路）。"""
    pub = {"CF-Connecting-IP": "5.5.5.5"}
    app.cfg.internet_url = "https://familiar.example.com"
    assert (await client.post("/v1/auth/login", json={"node_id": "p1", "platform": "web"}, headers=pub)).status == 401
    app.cfg.auto_login = False
    assert (await client.post("/v1/auth/login", json={"node_id": "p2", "platform": "web"})).status == 401
    assert not app.auth.device("p1") and not app.auth.device("p2")


def test_login_no_longer_takes_a_passphrase_argument(app):
    """Auth.login 的签名里没有 passphrase 了：口令不是「忽略」，是根本不存在。"""
    import inspect

    sig = inspect.signature(Auth.login)
    assert "passphrase" not in sig.parameters
    assert list(sig.parameters)[0] == "self" and list(sig.parameters)[1] == "node_id"


# ---------- 设备凭据换令牌不冲掉已有设备名（E2E-Sunny 回归） ----------
async def test_device_secret_redeem_keeps_existing_display_name(client, app):
    """配对时记下的 sunny_friend，不能被随后前端种 cookie 的 POST /v1/auth/device（没带 display_name / 空串）
    用 owner=node_id 覆盖成「未命名设备」；明确传了新的非空名字才更新，原本没有有效名字时仍回落 node_id。"""
    r = await client.post("/v1/auth/login", json={"node_id": "win-1", "platform": "web", "display_name": "sunny_friend"})
    assert r.status == 200
    tok = await r.json()
    assert app.auth.device("win-1")["display_name"] == "sunny_friend"

    for extra in ({}, {"display_name": ""}, {"display_name": None}):
        r = await client.post("/v1/auth/device", json={"secret": tok["device_secret"], "node_id": "win-1", "platform": "web", **extra})
        assert r.status == 200, await r.text()
        tok = await r.json()
        assert tok["node_id"] == "win-1"
        assert app.auth.device("win-1")["display_name"] == "sunny_friend", extra
        assert app.auth.devices() and next(d["name"] for d in app.auth.devices() if d["node_id"] == "win-1") == "sunny_friend"
        assert app.auth.check_access(tok["access_token"])["display_name"] == "sunny_friend"

    r = await client.post("/v1/auth/device", json={"secret": tok["device_secret"], "node_id": "win-1", "platform": "web", "display_name": "新名字"})
    assert r.status == 200
    tok = await r.json()
    assert app.auth.device("win-1")["display_name"] == "新名字"
    assert app.auth.check_access(tok["access_token"])["display_name"] == "新名字"

    # 设备原本就没有有效名字（空或等于 node_id）：空 display_name 照旧回落 node_id
    app.auth.upsert_device("win-2", "web", "")
    tok2 = app.auth.login("win-2", "web", "")
    r = await client.post("/v1/auth/device", json={"secret": tok2["device_secret"], "node_id": "win-2", "platform": "web"})
    assert r.status == 200, await r.text()
    assert app.auth.device("win-2")["display_name"] == "win-2"
