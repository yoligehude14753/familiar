# 假中继（scripts/fake_relay_register.py）和真中继（relay/worker.js）一样会拒：接入码不存在 404、已用过 409、host_id 已登记过又没带对原令牌 409；
# 带对原令牌（prev_token）的同一台机器可以换码重新登记（T-124）。Core 自助开中继（self_relay）登记时带上本机原来的令牌。
import importlib.util
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from pam.conf import familiar_env

spec = importlib.util.spec_from_file_location("fake_relay", Path(__file__).resolve().parents[1] / "scripts" / "fake_relay_register.py")
fake = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fake)

HID = "abcdefghijklmnop"


async def test_fake_relay_rejects_like_real_and_allows_reclaim():
    c = TestClient(TestServer(fake.make_app("J-first001")))
    await c.start_server()
    try:
        r = await c.post("/register", params={"code": "J-nothere1"}, json={"host_id": HID})
        assert r.status == 404
        r = await c.post("/register", params={"code": "J-first001"}, json={"host_id": HID})
        assert r.status == 200
        tok = (await r.json())["relay_token"]
        r = await c.post("/register", params={"code": "J-first001"}, json={"host_id": HID})
        assert r.status == 409 and "code already used" in await r.text()
        code = (await (await c.post("/join", headers={"X-Platform-Token": "test-join-key"})).json())["code"]
        assert code != "J-first001"
        r = await c.post("/register", params={"code": code}, json={"host_id": HID})  # 同一个 host_id、拿不出原令牌
        assert r.status == 409 and "host_id already claimed" in await r.text()
        r = await c.post("/register", params={"code": code}, json={"host_id": HID, "prev_token": "0" * 64})
        assert r.status == 409
        code = (await (await c.post("/join", headers={"X-Platform-Token": "test-join-key"})).json())["code"]
        r = await c.post("/register", params={"code": code}, json={"host_id": HID, "prev_token": tok})  # 原机器换码重新登记
        assert r.status == 200 and (await r.json())["relay_token"] == tok
    finally:
        await c.close()


async def test_self_relay_register_sends_prev_token(app, monkeypatch, tmp_path):
    seen = []
    srv = fake.make_app("J-first001")

    @web.middleware
    async def spy(req, handler):
        if req.path == "/register":
            seen.append(await req.json())
        return await handler(req)
    srv.middlewares.append(spy)
    c = TestClient(TestServer(srv))
    await c.start_server()
    try:
        sr = app.self_relay
        familiar_env.update(app.cfg.data_dir, {"PAM_RELAY_JOIN_TOKEN": fake.JOIN_TOKEN})  # 登记口令写在 familiar.env 里（仓库里没有默认口令）
        monkeypatch.setattr("pam.mesh.self_relay.relay_routes", lambda cfg: [None])
        url = str(c.make_url("")).rstrip("/")
        tok = await sr._register(url)
        assert "prev_token" not in seen[-1]
        sr.token_file.parent.mkdir(parents=True, exist_ok=True)
        sr.token_file.write_text(tok)
        assert await sr._register(url) == tok  # 第二次换了码，带原令牌照样登记上
        assert seen[-1]["prev_token"] == tok
    finally:
        await c.close()
