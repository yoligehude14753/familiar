"""本机核自助开中继（self_relay.py，J4' 手机经中继扫码接入）：uv run pytest tests/test_self_relay.py。
地址与登记口令只有一个来源：<数据目录>/familiar.env（写了就用，没写用配置表默认值），没有优先级叠加。
假中继照 relay/worker.js 的 /join、/register 两个端点；不连真实中继。"""
import base64
import os
import stat
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from pam.conf import config_table, familiar_env
from pam.mesh.self_relay import KV_URL, RelayError, SelfRelay, check_url
from conftest import mk
from test_device_pairing import decode_link
from test_gateway import client, connect, login  # noqa: F401

TOKEN = "ab" * 32
JOIN_KEY = "test-join-key"  # 假中继的登记口令（测试用，不是真实口令）
OFFICIAL = config_table.default("PAM_RELAY_URL")


def verify_sig(body: dict, code: str) -> None:
    """独立验一遍登记签名（和 relay/worker.js 的 verifyRegisterSignature 同一条消息）：验不过会抛 InvalidSignature。"""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    def b64u(s):  # base64url，无 padding
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))

    Ed25519PublicKey.from_public_bytes(b64u(body["sig_pub"])).verify(b64u(body["sig"]), f"{code}|{body['host_id']}|{body['ts']}".encode())


def use(app, url=None, key=JOIN_KEY):
    """把中继地址 / 登记口令写进这个 App 的 familiar.env（用户在文件里改的那一步）。"""
    familiar_env.update(app.cfg.data_dir, {"PAM_RELAY_URL": url, "PAM_RELAY_JOIN_TOKEN": key})


@pytest.fixture
async def relay(app):
    seen = {"join": 0, "register": [], "status": 200}

    async def join(req):
        if req.headers.get("X-Platform-Token") != JOIN_KEY:  # 同 relay/worker.js：口令不对 403（没设 PLATFORM_TOKEN 是 503）
            return web.Response(status=403, text="forbidden")
        seen["join"] += 1
        return web.json_response({"code": "J-0123abcd", "expires_in": 1800})

    async def register(req):
        body = await req.json()
        seen["register"].append((req.query.get("code"), body))
        if seen["status"] != 200:
            return web.Response(status=seen["status"], text="host_id already claimed")
        return web.json_response({"relay_token": TOKEN, "relay_url": "https://ignored.example"})

    a = web.Application()
    a.router.add_post("/join", join)
    a.router.add_post("/register", register)
    srv = TestServer(a, host="127.0.0.1")
    await srv.start_server()
    seen["url"] = str(srv.make_url("")).rstrip("/")
    familiar_env.update(app.cfg.data_dir, {"PAM_RELAY_JOIN_TOKEN": JOIN_KEY})  # 登记口令写在 familiar.env 里（仓库里没有默认口令）
    yield seen
    await srv.close()


@pytest.mark.parametrize("raw,ok", [
    ("https://relay.example.com/", "https://relay.example.com"),
    ("http://127.0.0.1:9", "http://127.0.0.1:9"),
    ("http://relay.example.com", None),
    ("https://u:p@relay.example.com", None),
    ("https://relay.example.com/x", None),
    ("https://relay.example.com?t=1", None),
    ("", None),
])
def test_check_url(raw, ok):
    if ok:
        assert check_url(raw) == ok
    else:
        with pytest.raises(RelayError) as e:
            check_url(raw)
        assert e.value.code == "bad_request"


async def test_enable_registers_once_and_adds_relay_to_pairing_link(app, relay):
    use(app, "https://suggested.example")
    st = app.self_relay.status()
    assert st["relay_url"] == "" and st["suggested"] == "https://suggested.example" and st["source"] == "file" and not st["managed"]
    assert all(r["kind"] != "relay" for r in app.auth.roster())

    st = await app.self_relay.enable(relay["url"])
    assert st["managed"] and st["relay_url"] == relay["url"] and st["entry"] == f"{relay['url']}/h/{app.keys.host_id}"
    code, body = relay["register"][0]
    # 登记体：身份（host_id + Noise pubkey）+ 对 `${code}|${host_id}|${ts}` 的 Ed25519 签名（D2）；没有旧令牌时不带 prev_token
    assert code == "J-0123abcd"
    assert body["host_id"] == app.keys.host_id and body["pubkey"] == app.keys.pub_b64
    assert set(body) == {"host_id", "pubkey", "ts", "sig", "sig_pub"}, body
    assert abs(time.time() - int(body["ts"])) < 60, "ts 要是发请求这一刻的秒（中继只认 ±300s）"
    verify_sig(body, code)
    tf = app.cfg.data_dir / "secrets" / "relay.token"
    assert tf.read_text() == TOKEN and stat.S_IMODE(os.stat(tf).st_mode) == 0o600
    assert app.cfg.relay_token_file == str(tf) and app.db.kv_get(KV_URL) == relay["url"]
    assert app.auth.roster()[-1] == {**app.auth.roster()[-1], "url": f"{relay['url']}/h/{app.keys.host_id}", "kind": "relay"}
    link = decode_link(app.auth.pairing_link(app.auth.create_pairing("mac1")["token"]))
    assert {"url": f"{relay['url']}/h/{app.keys.host_id}", "kind": "relay"} in link["r"]

    # 关掉再开同一个中继：令牌留着复用，不再登记（中继一个 host_id 只能登记一次）
    st = await app.self_relay.disable()
    assert st["relay_url"] == "" and not st["managed"] and app.db.kv_get(KV_URL) is None
    assert all(r["kind"] != "relay" for r in app.auth.roster()) and tf.is_file()
    await app.self_relay.enable(relay["url"])
    assert relay["join"] == 1 and len(relay["register"]) == 1


async def test_restart_picks_up_enabled_relay(app, relay):
    await app.self_relay.enable(relay["url"])
    app.cfg.relay_url = app.cfg.relay_token_file = ""
    again = mk(app, SelfRelay)
    again.adopt()
    assert again.managed and app.cfg.relay_url == relay["url"] and app.cfg.relay_token_file.endswith("relay.token")


async def test_claimed_and_unreachable(app, relay):
    relay["status"] = 409
    with pytest.raises(RelayError) as e:
        await app.self_relay.enable(relay["url"])
    assert e.value.code == "relay_claimed" and app.cfg.relay_url == ""
    with pytest.raises(RelayError) as e:
        await app.self_relay.enable("http://127.0.0.1:9")
    assert e.value.code == "relay_unreachable" and app.db.kv_get(KV_URL) is None


async def test_config_file_relay_is_not_touched(app, relay):
    app.cfg.relay_url, app.cfg.relay_token_file = "https://server-relay.example", "/tmp/x"
    s = mk(app, SelfRelay)
    assert s.status()["configured"]
    for op in (s.enable(relay["url"]), s.disable()):
        with pytest.raises(RelayError) as e:
            await op
        assert e.value.code == "configured"
    assert app.cfg.relay_url == "https://server-relay.example" and relay["join"] == 0


async def test_rpc(client, app, relay):  # noqa: F811
    app.cfg.auto_login = False
    tok = await login(client, app)
    w, ok = await connect(client, tok["access_token"])
    assert ok["type"] == "hello_ok"
    got = (await w.req("relay.get"))["result"]
    assert got["relay_url"] == "" and got["suggested"] == OFFICIAL and got["source"] == "default" and got["error"] == ""  # familiar.env 没写：配置表默认值，只显示不生效
    assert app.cfg.relay_url == "" and relay["join"] == 0
    bad = await w.req("relay.enable", {"relay_url": "http://relay.example.com"})
    assert bad["error"]["code"] == "bad_request" and relay["join"] == 0
    on = await w.req("relay.enable", {"relay_url": relay["url"]})
    assert on["ok"] and on["result"]["managed"], on
    assert app.auth.roster()[-1]["kind"] == "relay"  # 打开后名册立刻多出中继那条
    # 假中继挂在 127.0.0.1 上：配对名册剔掉回环中继（别的设备打开只会连到它自己那台机器），
    # 名册里一条别的设备能连上的入口都不剩 → 照实回 no_reachable_entry，不吐一张必连不上的废码
    res = await w.req("devices.pairing.create")
    assert res["ok"] is False and res["error"]["code"] == "no_reachable_entry", res
    off = await w.req("relay.disable")
    assert off["ok"] and off["result"]["relay_url"] == ""
    await w.ws.close()


async def test_auto_enable_by_default_and_respects_user_off(app, relay):
    """默认开：没配中继时启动就登记推荐中继（不问用户）；用户关过就不再自动开，再手动开清掉标记。"""
    import asyncio

    from pam.mesh.self_relay import KV_OFF

    stop = asyncio.Event()
    use(app, relay["url"])
    app.cfg.relay_auto = False
    assert await app.self_relay.auto_enable(stop) is False and relay["join"] == 0  # relay_auto = false：不动
    app.cfg.relay_auto = True
    st = app.self_relay.status()
    assert st["available"] and not st["managed"]
    assert await app.self_relay.auto_enable(stop) is True
    st = app.self_relay.status()
    assert st["managed"] and st["relay_url"] == relay["url"] and relay["join"] == 1
    assert app.auth.roster()[-1]["kind"] == "relay"

    await app.self_relay.disable()
    assert app.db.kv_get(KV_OFF) and app.self_relay.off_by_user()
    assert await app.self_relay.auto_enable(stop) is False and app.cfg.relay_url == ""  # 用户关过：不自动重开
    await app.self_relay.enable(relay["url"])
    assert app.db.kv_get(KV_OFF) is None and app.cfg.relay_url == relay["url"]


async def test_auto_enable_skips_https_entry_and_lan_only(app, relay):
    import asyncio

    stop = asyncio.Event()
    use(app, relay["url"])
    app.cfg.relay_auto = True
    app.cfg.internet_url = "https://familiar.example.com"
    assert app.self_relay.status()["available"] is False
    assert await app.self_relay.auto_enable(stop) is False
    app.cfg.internet_url = ""
    app.access.set_mode("lan")
    assert await app.self_relay.auto_enable(stop) is False and relay["join"] == 0


async def test_auto_enable_retries_until_relay_reachable(app, relay, monkeypatch):
    import asyncio

    from pam.mesh import self_relay

    monkeypatch.setattr(self_relay, "AUTO_RETRY_S", (0.01,))
    stop = asyncio.Event()
    use(app, relay["url"])
    app.cfg.relay_auto = True
    calls = {"n": 0}
    real = app.self_relay._register

    async def flaky(url):
        calls["n"] += 1
        if calls["n"] < 3:
            raise RelayError("relay_unreachable", "连不上中继")
        return await real(url)

    monkeypatch.setattr(app.self_relay, "_register", flaky)
    assert await asyncio.wait_for(app.self_relay.auto_enable(stop), 5) is True
    assert calls["n"] == 3 and app.self_relay.status()["managed"]


async def test_rpc_enable_without_url_uses_suggested(client, app, relay):  # noqa: F811
    app.cfg.auto_login = False
    use(app, relay["url"])
    tok = await login(client, app)
    w, ok = await connect(client, tok["access_token"])
    on = await w.req("relay.enable", {})
    assert on["ok"] and on["result"]["relay_url"] == relay["url"], on
    await w.ws.close()


# ---------- 地址来源：只有 familiar.env（写了用、没写默认）；自建地址的校验与回退 ----------
async def test_url_is_file_or_default_and_process_env_is_ignored(app, monkeypatch):
    from pam.mesh.self_relay import resolve_url

    assert resolve_url(app) == (OFFICIAL, "default")
    monkeypatch.setenv("PAM_RELAY_URL", "https://env.example")  # 进程环境变量不是来源
    monkeypatch.setenv("HA_RELAY_URL", "https://ha-env.example")
    app.cfg.relay_url = ""
    assert resolve_url(app) == (OFFICIAL, "default")
    familiar_env.update(app.cfg.data_dir, {"PAM_RELAY_URL": "https://file.example/"})
    assert resolve_url(app) == ("https://file.example", "file")
    st = app.self_relay.status()
    assert st["suggested"] == "https://file.example" and st["source"] == "file" and st["custom"] == "https://file.example/" and st["error"] == ""
    assert "editable" not in st
    familiar_env.update(app.cfg.data_dir, {"PAM_RELAY_URL": ""})  # 写成空 = 当没写（配置表 blank=default），回到默认
    assert resolve_url(app) == (OFFICIAL, "default")


async def test_bad_url_in_file_is_reported_not_replaced_by_default(app):
    from pam.mesh.self_relay import resolve_url

    familiar_env.update(app.cfg.data_dir, {"PAM_RELAY_URL": "http://not-loopback.example"})
    with pytest.raises(RelayError) as e:
        resolve_url(app)
    assert e.value.code == "bad_request"
    st = app.self_relay.status()
    assert st["suggested"] == "" and st["error"] == "bad_request" and st["source"] == "file"  # 不悄悄改连官方地址
    import asyncio

    app.cfg.relay_auto = True
    assert await app.self_relay.auto_enable(asyncio.Event()) is False and app.cfg.relay_url == ""


def test_join_token_defaults_to_the_compat_token(app):
    from pam.mesh.self_relay import join_token

    compat = config_table.default("PAM_RELAY_JOIN_TOKEN")  # 上游（open）无默认 = 空；带官方默认的下游 = 兼容口令
    assert join_token(app) == compat
    familiar_env.update(app.cfg.data_dir, {"PAM_RELAY_JOIN_TOKEN": "from-file"})
    assert join_token(app) == "from-file"
    familiar_env.update(app.cfg.data_dir, {"PAM_RELAY_JOIN_TOKEN": ""})
    assert join_token(app) == compat, "写成空等于没写：取默认值（有默认时不会发出空口令）"


async def test_register_sends_compat_token_when_nothing_is_written(app):
    seen = []

    async def join(req):
        seen.append(req.headers.get("X-Platform-Token"))
        return web.json_response({"code": "J-0123abcd", "expires_in": 1800})

    async def register(req):
        return web.json_response({"relay_token": TOKEN})

    a = web.Application()
    a.router.add_post("/join", join)
    a.router.add_post("/register", register)
    srv = TestServer(a, host="127.0.0.1")
    await srv.start_server()
    try:
        familiar_env.update(app.cfg.data_dir, {"PAM_RELAY_URL": f"http://127.0.0.1:{srv.port}", "PAM_RELAY_JOIN_TOKEN": None})
        await app.self_relay.enable(f"http://127.0.0.1:{srv.port}")
    finally:
        await srv.close()
    assert seen and set(seen) == {config_table.default("PAM_RELAY_JOIN_TOKEN")}


async def test_register_sends_join_token_from_file(app, relay):
    use(app, key="my-own-key")  # 假中继校验的是 JOIN_KEY：写了别的口令就该被拒（403 → relay_refused）
    with pytest.raises(RelayError) as e:
        await app.self_relay.enable(relay["url"])
    assert e.value.code == "relay_refused" and relay["join"] == 0
    use(app, key=None)  # 没写口令：不带口令，同样被拒
    with pytest.raises(RelayError) as e:
        await app.self_relay.enable(relay["url"])
    assert e.value.code == "relay_refused"
    use(app, key=JOIN_KEY)
    assert (await app.self_relay.enable(relay["url"]))["managed"]


async def test_set_custom_writes_file_applies_now_and_clearing_returns_to_default(app, relay):
    st = await app.self_relay.set_custom(relay["url"] + "/")
    assert st["managed"] and st["relay_url"] == relay["url"] and st["source"] == "file" and st["custom"] == relay["url"]
    assert familiar_env.explicit("PAM_RELAY_URL", app.cfg.data_dir) == relay["url"] and relay["join"] == 1
    # 清空 = 删掉这一行：登记地址回到默认（官方），测试里不真去连它：用户关着开关时只保存
    await app.self_relay.disable()
    st = await app.self_relay.set_custom("")
    assert st["custom"] == "" and st["source"] == "default" and st["suggested"] == OFFICIAL
    assert familiar_env.explicit("PAM_RELAY_URL", app.cfg.data_dir) is None and relay["join"] == 1


async def test_set_custom_failure_restores_file_and_keeps_connection(app, relay):
    await app.self_relay.set_custom(relay["url"])
    before, cancels = app.self_relay.status(), []
    app.self_relay.cancel = lambda: cancels.append(1)  # 失败时不能先把原来的连接断掉
    for bad, code in (("http://relay.example.com", "bad_request"), ("http://127.0.0.1:9", "relay_unreachable")):
        with pytest.raises(RelayError) as e:
            await app.self_relay.set_custom(bad)
        assert e.value.code == code
        assert familiar_env.explicit("PAM_RELAY_URL", app.cfg.data_dir) == relay["url"]  # 文件还原
        assert app.self_relay.status()["relay_url"] == before["relay_url"] and cancels == []  # 原来的连接不动


async def test_set_custom_key_is_written_and_validated(app, relay):
    await app.self_relay.set_custom(relay["url"], JOIN_KEY)
    assert familiar_env.explicit("PAM_RELAY_JOIN_TOKEN", app.cfg.data_dir) == JOIN_KEY and app.self_relay.status()["custom_key"] is True
    for bad in ("has space", "引号\"x"):
        with pytest.raises(RelayError) as e:
            await app.self_relay.set_custom(relay["url"], bad)
        assert e.value.code == "bad_request"
    await app.self_relay.set_custom(relay["url"], "")  # 空串 = 删掉这一行
    assert familiar_env.explicit("PAM_RELAY_JOIN_TOKEN", app.cfg.data_dir) is None


async def test_set_custom_refused_when_config_owns_it(app, relay):
    app.cfg.relay_url, app.cfg.relay_token_file = "https://server-relay.example", "/tmp/x"
    with pytest.raises(RelayError) as e:
        await mk(app, SelfRelay).set_custom(relay["url"])
    assert e.value.code == "configured"


async def test_set_custom_only_saves_when_user_turned_it_off(app, relay):
    await app.self_relay.disable()
    st = await app.self_relay.set_custom(relay["url"])
    assert familiar_env.explicit("PAM_RELAY_URL", app.cfg.data_dir) == relay["url"] and st["relay_url"] == "" and relay["join"] == 0
    await app.self_relay.enable(st["suggested"])  # 用户再打开，用的就是刚写的自建地址
    assert app.cfg.relay_url == relay["url"]


async def test_editing_the_file_switches_an_already_registered_relay_on_restart(app, relay):
    import asyncio

    await app.self_relay.enable(relay["url"])  # 之前登记的是它
    assert app.cfg.relay_url == relay["url"]
    other = relay["url"].replace("127.0.0.1", "localhost")  # 另一个「中继」（同一台假中继的另一个名字）
    familiar_env.update(app.cfg.data_dir, {"PAM_RELAY_URL": other})  # 用户改了文件
    app.cfg.relay_auto = True
    await app.self_relay.auto_enable(asyncio.Event())  # 下次启动：换过去
    assert app.cfg.relay_url == other and relay["join"] == 2


async def test_relay_custom_set_rpc(client, app, relay):  # noqa: F811
    app.cfg.auto_login = False
    tok = await login(client, app)
    w, ok = await connect(client, tok["access_token"])
    bad = await w.req("relay.custom.set", {"url": "http://relay.example.com"})
    assert bad["error"]["code"] == "bad_request" and relay["join"] == 0
    wrong = await w.req("relay.custom.set", {"url": 5})
    assert wrong["error"]["code"] == "bad_request"
    on = await w.req("relay.custom.set", {"url": relay["url"], "key": JOIN_KEY})
    assert on["ok"] and on["result"]["custom"] == relay["url"] and on["result"]["managed"], on
    assert (await w.req("relay.disable", {}))["ok"]  # 用户关掉：清空地址只保存、不去连默认地址（测试里也连不到官方地址）
    off = await w.req("relay.custom.set", {"url": ""})
    assert off["ok"] and off["result"]["custom"] == ""
    await w.ws.close()


# ─── D2：Core 侧用本机 Ed25519 私钥对 `${code}|${host_id}|${ts}` 签名 ───────────────────
async def test_register_signs_the_one_time_code_with_local_ed25519_key(app, relay):
    """签名验得过；换一个码就验不过（签名绑死一次性 code，重放到别的码无效）；
    密钥是 <data_dir>/keys/relay_sign_ed25519.key，0600、32 字节，重复读回来还是同一把（中继换 secret 后照样认）。"""
    await app.self_relay.enable(relay["url"])
    code, body = relay["register"][0]
    verify_sig(body, code)
    with pytest.raises(Exception):
        verify_sig(body, "J-89abcdef")
    kf = app.cfg.data_dir / "keys" / "relay_sign_ed25519.key"
    assert kf.is_file() and len(kf.read_bytes()) == 32 and stat.S_IMODE(os.stat(kf).st_mode) == 0o600
    from pam.mesh.self_relay import SignKey

    assert SignKey(app.cfg.data_dir).pub_b64 == body["sig_pub"], "同一份密钥文件读回来还是那把"


# ─── D5：中继下发 v2. 前缀令牌（版本前缀 + 域分隔，可无停机轮换）────────────────────────
V2_TOKEN = "v2." + "ab" * 32


async def _register_with_token(app, token: str):
    """起一个只回 /join + /register 的假中继，让这台 Core 真登记一次，返回拿到的令牌文件内容。"""
    async def join(req):
        return web.json_response({"code": "J-0123abcd", "expires_in": 1800})

    async def register(req):
        await req.json()
        return web.json_response({"relay_token": token})

    a = web.Application()
    a.router.add_post("/join", join)
    a.router.add_post("/register", register)
    srv = TestServer(a, host="127.0.0.1")
    await srv.start_server()
    try:
        url = str(srv.make_url("")).rstrip("/")
        await app.self_relay.enable(url)
        return app.cfg.data_dir.joinpath("secrets", "relay.token").read_text(encoding="utf-8")
    finally:
        await srv.close()


async def test_register_accepts_v2_relay_token(app):
    """v2 令牌（`v2.` + 64 hex）照样收：写进 secrets/relay.token，连出时原样当 ?token= 用（relay_link 只读文件）。"""
    assert await _register_with_token(app, V2_TOKEN) == V2_TOKEN
    assert app.cfg.relay_token_file.endswith("relay.token")
    from pam.mesh.self_relay import TOKEN_RE

    assert TOKEN_RE.match(V2_TOKEN) and TOKEN_RE.match("ab" * 32) and not TOKEN_RE.match("v3." + "ab" * 32)


async def test_register_rejects_a_token_the_relay_did_not_give(app):
    """既不是裸 64 hex 也不是 v2. 前缀：当成"没给令牌"，别把半截东西写进令牌文件。"""
    with pytest.raises(RelayError) as e:
        await _register_with_token(app, "ab" * 16)
    assert e.value.code == "relay_refused"


async def test_register_bad_signature_response_points_at_the_clock(app):
    """/register 回 400 bad signature（本机时钟跑偏 / 密钥被换过）：给出能让人动手的提示，而不是一句 400。"""
    async def join(req):
        return web.json_response({"code": "J-0123abcd", "expires_in": 1800})

    async def register(req):
        return web.Response(status=400, text="bad signature")

    a = web.Application()
    a.router.add_post("/join", join)
    a.router.add_post("/register", register)
    srv = TestServer(a, host="127.0.0.1")
    await srv.start_server()
    try:
        with pytest.raises(RelayError) as e:
            await app.self_relay.enable(str(srv.make_url("")).rstrip("/"))
        assert e.value.code == "relay_refused" and "时钟" in str(e.value)
    finally:
        await srv.close()
