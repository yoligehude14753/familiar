# 网关（proto/CONTRACT.md）：登录/刷新、hello、chat.stream 事件流、last_seq 续推、跨进程事件、invoke 往返、各方法 smoke、静态页、监听地址
from task_run_helpers import run_task
import asyncio
import os
import json
import time
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from conftest import gw_tasks, streamed_text, tool_call
from pam.app import App
from pam.entry import gateway as gw_mod
from pam.mesh import tunnel
from pam.entry.gateway import Gateway, check_host
from conftest import close_app


class WS:
    """测试用客户端：缓存收到的帧，按条件等待。"""

    def __init__(self, ws):
        self.ws, self.frames, self.n = ws, [], 0

    async def send(self, frame):
        await self.ws.send_str(json.dumps(frame))

    async def until(self, pred, timeout=5.0):
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while True:
            for f in self.frames:
                if pred(f):
                    return f
            left = end - loop.time()
            if left <= 0:
                raise AssertionError(f"等不到帧；已收到 {[f.get('event') or f.get('type') for f in self.frames][-20:]}")
            msg = await asyncio.wait_for(self.ws.receive(), left)
            if msg.data is None or not isinstance(msg.data, str):
                raise AssertionError(f"连接关闭：{msg.type} {msg.extra}")
            self.frames.append(json.loads(msg.data))

    async def req(self, method, params=None, timeout=5.0):
        self.n += 1
        rid = f"r{self.n}"
        await self.send({"type": "req", "id": rid, "method": method, "params": params or {}})
        return await self.until(lambda f: f.get("type") == "res" and f.get("id") == rid, timeout)


@pytest.fixture
async def client(app, tmp_path):
    web = tmp_path / "webdist"
    web.mkdir()
    (web / "index.html").write_text("<html>pam web</html>")
    gw = Gateway(app, web)
    # 每个请求默认带本机口令（真实世界里本机客户端从 core.json 读它）：免登录不再认“对端是回环”这件事本身，
    # 只认「带对的本机口令」和「同源的本机控制台页面」（blue-patches/0001）。远端（X-Test-Remote）照样不带。
    c = TestClient(TestServer(gw.make_app()), headers={"X-Pam-Local": app.local_token})
    await c.start_server()
    c.gw = gw
    yield c
    for t in list(gw_tasks()):
        t.cancel()
    await c.close()


async def login(client, app, node_id="mac1", platform="macos"):
    """本机免登录：POST /v1/auth/login 带本机口令（core.json 的那一枚，测试里是 conftest.TEST_LOCAL_TOKEN）。口令已物理删除。
    用例先把 auto_login 关掉、只为验别的行为时，这里临时打开再还原——helper 的语义始终是「拿一台已加入设备的令牌」。"""
    was = app.cfg.auto_login
    app.cfg.auto_login = True
    try:
        r = await client.post("/v1/auth/login", json={"node_id": node_id, "platform": platform, "display_name": "我的 Mac"},
                              headers={"X-Pam-Local": app.local_token})
        assert r.status == 200, await r.text()
        return await r.json()
    finally:
        app.cfg.auto_login = was


async def connect(client, token, last_seq=0, node_id="mac1"):
    w = WS(await client.ws_connect("/v1/ws"))
    await w.send({"type": "hello", "stream_modes": ["v2"], "access_token": token, "node_id": node_id, "platform": "macos", "last_seq": last_seq})
    ok = await w.until(lambda f: f.get("type") in ("hello_ok", "error"))
    return w, ok


@pytest.mark.cfg(auto_login=False)
async def test_login_refresh_and_errors(client, app, caplog):
    r = await client.post("/v1/auth/login", json={"node_id": "a", "platform": "web"})
    assert r.status == 401 and (await r.json())["error"]["code"] == "unauthorized"  # 本机免登录关着：没有口令这条路，只能走加入链接 / 设备凭据
    r = await client.post("/v1/auth/login", json={"passphrase": "nope", "node_id": "a", "platform": "web"})
    assert r.status == 400 and (await r.json())["error"]["code"] == "bad_request"  # 口令已删除：带口令一律拒绝
    r = await client.post("/v1/auth/login", json={"node_id": "a", "platform": "tv"})
    assert r.status == 400
    app.cfg.auto_login = True
    tok = await login(client, app, "a", "web")
    assert set(tok) == {"access_token", "refresh_token", "expires_in", "owner_id", "roster", "core_pub", "host_id", "device_secret"}
    assert tok["roster"][0]["core_id"] == "local" and tok["roster"][0]["url"].endswith(":18810")
    r = await client.post("/v1/auth/refresh", json={"refresh_token": tok["refresh_token"], "node_id": "a"})
    new = await r.json()
    assert r.status == 200 and new["access_token"] != tok["access_token"]
    r = await client.post("/v1/auth/refresh", json={"refresh_token": tok["refresh_token"], "node_id": "a"})
    assert r.status == 401  # refresh 用过即作废
    with caplog.at_level("INFO", logger="pam.auth"):  # 被拒要留下原因类别（不含令牌），排查「升级后卡在连不上」靠它
        r = await client.post("/v1/auth/refresh", json={"refresh_token": tok["refresh_token"], "node_id": "a"})
        assert r.status == 401
        r = await client.post("/v1/auth/refresh", json={"refresh_token": "prt_never-issued", "node_id": "a"})
        assert r.status == 401
        r = await client.post("/v1/auth/refresh", json={"refresh_token": new["refresh_token"], "node_id": "other"})
        assert r.status == 401
    logged = "\n".join(m for m in caplog.messages if "刷新令牌被拒" in m)
    assert "原因=revoked" in logged and "原因=unknown" in logged and "原因=node_mismatch" in logged
    assert tok["refresh_token"] not in logged and new["refresh_token"] not in logged and "prt_never-issued" not in logged
    r = await client.post("/v1/auth/refresh", json={"refresh_token": new["refresh_token"], "node_id": "other"})
    assert r.status == 401
    app.auth.remove_device("a")  # 移除设备：旧令牌作废（以前靠改口令吊销，那条路没有了）
    _, ok = await connect(client, new["access_token"], node_id="a")
    assert ok["type"] == "error" and ok["error"]["code"] == "unauthorized"


async def test_auto_login(client, app):
    assert app.cfg.auto_login is True  # 新装默认本机免登录（口令已删除，这是唯一不进门的门槛）
    h = await (await client.get("/v1/health")).json()
    assert h["auto_login"] is True and "owner_configured" not in h  # owner_configured 随口令一起删了
    for body in ({"node_id": "phone", "platform": "android"}, {"passphrase": "", "node_id": "phone", "platform": "android"}):
        r = await client.post("/v1/auth/login", json=body)
        assert r.status == 200
        tok = await r.json()
        assert set(tok) == {"access_token", "refresh_token", "expires_in", "owner_id", "roster", "core_pub", "host_id", "device_secret"} and tok["owner_id"] == app.auth.owner_id()
    r = await client.post("/v1/auth/login", json={"passphrase": "随便", "node_id": "web1", "platform": "web"})
    assert r.status == 400 and not app.auth.device("web1")  # 口令已删除：带了就不许进门，也不当「没带」处理
    r = await client.post("/v1/auth/login", json={"node_id": "x", "platform": "tv"})
    assert r.status == 400  # 参数照常校验
    _, ok = await connect(client, tok["access_token"], node_id="phone")
    assert ok["type"] == "hello_ok"
    r = await client.post("/v1/auth/refresh", json={"refresh_token": tok["refresh_token"], "node_id": "phone"})
    assert r.status == 200
    assert {d["node_id"] for d in app.auth.devices()} >= {"phone"}  # 照常登记 node


async def test_standalone_core_reports_primary(client, app, tmp_path):
    # F68：单核是唯一主核，health / hello_ok / core.status 都报 primary（报 local 客户端会显示「由这台 Mac 回答」）
    from pam.conf.config import load_config
    assert app.cfg.core_role == "primary"
    assert (await (await client.get("/v1/health")).json())["role"] == "primary"
    tok = await (await client.post("/v1/auth/login", json={"node_id": "web1", "platform": "web"})).json()
    w, ok = await connect(client, tok["access_token"], node_id="web1")
    assert ok["type"] == "hello_ok" and ok["role"] == "primary"
    await w.send({"type": "req", "id": "s1", "method": "core.status", "params": {}})
    res = await w.until(lambda f: f.get("type") == "res" and f.get("id") == "s1")
    assert res["result"]["role"] == "primary"
    # 新写出的默认配置是 primary；旧版默认写下的 role = "local" 单核也按 primary 读；standby 照原样
    fresh = load_config(tmp_path / "fresh")
    assert fresh.core_role == "primary" and 'role = "primary"' in (tmp_path / "fresh" / "config.toml").read_text()
    for written, want in (("local", "primary"), ("standby", "standby"), ("primary", "primary")):
        d = tmp_path / f"old-{written}"
        d.mkdir()
        (d / "config.toml").write_text(f'[gateway]\nrole = "{written}"\n')
        assert load_config(d).core_role == want


@pytest.mark.cfg(auto_login=False)
async def test_auto_login_off(client, app):
    """本机免登录关着：HTTP 登录一律 401（没有口令可以补一条路），设备只能拿加入链接或自己的凭据进门。"""
    h = await (await client.get("/v1/health")).json()
    assert h["auto_login"] is False
    for body in ({"node_id": "phone", "platform": "android"}, {"passphrase": "whatever", "node_id": "phone", "platform": "android"}):
        r = await client.post("/v1/auth/login", json=body)
        assert r.status in (400, 401) and not app.auth.device("phone")
    assert app.auth.pairing_pending() == 0


async def test_device_limit_is_16_per_host(client, app):
    """P0-3（设备铸造无上限）：这台 Familiar 上登录着的设备到 16 台就 403 code=device_limit，
    不自动挤掉别人的登录（那会让别的端毫无征兆地掉线）；已经在登录状态的老设备重登不受影响（它不是新铸一台）。"""
    for i in range(16):
        r = await client.post("/v1/auth/login", json={"node_id": f"d{i}", "platform": "android"},
                              headers={"X-Pam-Local": app.local_token})
        assert r.status == 200, (i, await r.text())
    assert app.auth.live_device_count() == 16
    r = await client.post("/v1/auth/login", json={"node_id": "d16", "platform": "android"}, headers={"X-Pam-Local": app.local_token})
    assert r.status == 403 and (await r.json())["error"]["code"] == "device_limit"
    assert app.auth.device("d16") is None  # 到上限时连设备行都不建
    r = await client.post("/v1/auth/login", json={"node_id": "d0", "platform": "android"}, headers={"X-Pam-Local": app.local_token})
    assert r.status == 200 and (await r.json())["access_token"]  # 老设备重登照常
    # 上限是可配的策略值（policies/gateway.toml [limits] devices_max_per_host），不是写死的 16
    from pam.base import design

    assert int(design.policy("gateway").get("limits.devices_max_per_host", 16)) == 16


async def test_android_apk(client, app):
    r = await client.get("/v1/app/android.apk")
    assert r.status == 404 and (await r.json())["error"]["code"] == "not_found"
    (app.cfg.data_dir / "dist").mkdir()
    (app.cfg.data_dir / "dist" / "app-cn-debug.apk").write_bytes(b"PK\x03\x04apk")
    r = await client.get("/v1/app/android.apk")  # auto_login：免鉴权
    assert r.status == 200 and await r.read() == b"PK\x03\x04apk"
    assert r.headers["Content-Type"] == "application/vnd.android.package-archive"
    app.cfg.auto_login = False
    assert (await client.get("/v1/app/android.apk")).status == 200  # 安装包不鉴权：公网也能直接装
    (app.cfg.data_dir / "dist" / "android-cn.apk").write_bytes(b"PK\x03\x04ota")  # OTA 发的中文版优先，旧名只做回落
    r = await client.get("/v1/app/android.apk")
    assert await r.read() == b"PK\x03\x04ota" and 'filename="android-cn.apk"' in r.headers["Content-Disposition"]


async def test_asr_models(client, app):
    """voice_input 端上识别模型：读 dist/asr/ 平铺文件，不存在 404，支持 Range 续传，不鉴权，模块关着 404 module_disabled。"""
    import hashlib
    import json

    app.modules.set("voice_input", True)
    assert (await client.get("/v1/app/asr-models/zh.json")).status == 404  # dist/asr 还没有
    d = app.cfg.data_dir / "dist" / "asr"
    d.mkdir(parents=True)
    body = bytes(range(256)) * 4
    (d / "zh-encoder.onnx").write_bytes(body)
    manifest = {"id": "zh", "version": "1", "kind": "transducer",
                "files": [{"role": "encoder", "name": "zh-encoder.onnx", "size": len(body), "sha256": hashlib.sha256(body).hexdigest()}]}
    (d / "zh.json").write_text(json.dumps(manifest))
    app.cfg.auto_login = False
    r = await client.get("/v1/app/asr-models/zh.json")  # 不鉴权：同安装包
    assert r.status == 200 and r.headers["Content-Type"].startswith("application/json") and await r.json() == manifest
    r = await client.get("/v1/app/asr-models/zh-encoder.onnx")
    assert r.status == 200 and hashlib.sha256(await r.read()).hexdigest() == manifest["files"][0]["sha256"]
    r = await client.get("/v1/app/asr-models/zh-encoder.onnx", headers={"Range": "bytes=1000-"})
    assert r.status == 206 and await r.read() == body[1000:]  # 断点续传
    assert (await client.get("/v1/app/asr-models/nope.onnx")).status == 404
    assert (await client.get("/v1/app/asr-models/.hidden")).status == 404  # 只放行字母数字开头的文件名
    assert (await client.get("/v1/app/asr-models/..%2Fota-manifest.json")).status == 404
    assert (await client.get("/v1/app/asr-models/sub/zh.json")).status == 404  # 只认 dist/asr/ 下一层
    app.modules.set("voice_input", False)
    r = await client.get("/v1/app/asr-models/zh.json")
    assert r.status == 404 and (await r.json())["error"]["code"] == "module_disabled"


async def test_ddi_files(client, app):
    """iPhone 操控版的开发者磁盘镜像备用源：只读 dist/ddi/<build>/ 这一层，支持 Range 续传，不鉴权，可长期缓存，穿越被拒。"""
    assert (await client.get("/v1/ddi/27B52/Image.dmg")).status == 404  # 还没放
    d = app.cfg.data_dir / "dist" / "ddi" / "27B52"
    d.mkdir(parents=True)
    body = bytes(range(256)) * 64
    (d / "Image.dmg").write_bytes(body)
    (d / "Image.dmg.root_hash").write_bytes(b"h" * 229)
    (app.cfg.data_dir / "dist" / "ota-manifest.json").write_text("{}")
    (app.cfg.data_dir / "dist" / "ddi" / "secret.txt").write_text("no")
    app.cfg.auto_login = False
    r = await client.get("/v1/ddi/27B52/Image.dmg")  # 不鉴权
    assert r.status == 200 and await r.read() == body
    assert r.headers["Content-Type"] == "application/octet-stream"
    assert "immutable" in r.headers["Cache-Control"] and "max-age=31536000" in r.headers["Cache-Control"]
    r = await client.get("/v1/ddi/27B52/Image.dmg", headers={"Range": "bytes=5000-"})
    assert r.status == 206 and await r.read() == body[5000:]  # 断点续传
    assert r.headers["Content-Range"] == f"bytes 5000-{len(body) - 1}/{len(body)}"
    r = await client.get("/v1/ddi/27B52/Image.dmg.root_hash")
    assert r.status == 200 and len(await r.read()) == 229
    assert (await client.get("/v1/ddi/27B52/nope.dmg")).status == 404
    assert (await client.get("/v1/ddi/27B53/Image.dmg")).status == 404
    # 穿越：编码过的 ../、build 里带点、隐藏文件、子目录、指向目录外的软链都不给
    for bad in ("/v1/ddi/27B52/..%2F..%2Fota-manifest.json", "/v1/ddi/..%2F27B52/Image.dmg", "/v1/ddi/../secret.txt",
                "/v1/ddi/27B52/..%2Fsecret.txt", "/v1/ddi/27B52/.hidden", "/v1/ddi/27B52/sub/Image.dmg",
                "/v1/ddi/27B52%2F..%2F..%2F/ota-manifest.json", "/v1/ddi/%2E%2E/secret.txt"):
        r = await client.get(bad)
        assert r.status == 404 and await r.read() not in (b"{}", b"no"), bad
    (d / "link.dmg").symlink_to(app.cfg.data_dir / "dist" / "ota-manifest.json")
    assert (await client.get("/v1/ddi/27B52/link.dmg")).status == 404


async def test_app_file_range_resume(client, app):
    """安装包支持 HTTP Range（客户端下载断了接着下，不从头）：直连和 Noise 隧道里都回 206 + Content-Range。"""
    import struct
    from types import SimpleNamespace

    from pam.mesh.tunnel import DATA, FIN, REQ, RES, Tunnel

    d = app.cfg.data_dir / "dist"
    d.mkdir()
    body = bytes(range(256)) * 40
    (d / "android-cn.apk").write_bytes(body)
    r = await client.get("/v1/app/android-cn.apk")
    assert r.status == 200 and r.headers["Accept-Ranges"] == "bytes" and await r.read() == body
    assert r.headers["Cache-Control"] == "no-store"  # 文件名每版不变：Cloudflare / 浏览器不能缓存
    r = await client.get("/v1/app/android-cn.apk", headers={"Range": "bytes=1000-"})
    assert r.status == 206 and r.headers["Content-Range"] == f"bytes 1000-{len(body) - 1}/{len(body)}"
    assert await r.read() == body[1000:]
    r = await client.get("/v1/app/android-cn.apk", headers={"Range": f"bytes={len(body)}-"})
    assert r.status == 416  # 续传位置超出文件：客户端据此丢掉半截重下
    (d / "app-cn-debug.apk").write_bytes(body)  # 旧地址 /v1/app/android.apk 同样支持
    r = await client.get("/v1/app/android.apk", headers={"Range": "bytes=10000-"})
    assert r.status == 206 and await r.read() == body[10000:]

    # Noise 隧道（手机走公网入口时安装包走这里）：Range 请求头和 Content-Range 回应头原样透传
    frames: list[tuple[int, int, bytes]] = []
    done = asyncio.Event()

    class Ch:
        async def send_stream(self, f: bytes) -> None:
            sid, kind = struct.unpack(">IB", f[:5])
            frames.append((sid, kind, f[5:]))
            if kind == FIN:
                done.set()

    gw = SimpleNamespace(app=SimpleNamespace(cfg=SimpleNamespace(internet_port=0, internet_url="", gw_port=client.server.port)))
    t = Tunnel(gw, Ch(), False)
    head = {"method": "GET", "path": "/v1/app/android-cn.apk", "headers": [["Range", "bytes=1000-"]], "body": False, "flow": True}
    await t.feed(struct.pack(">IB", 1, REQ) + json.dumps(head).encode())
    await asyncio.wait_for(done.wait(), 5)
    await t.close()
    res = json.loads(next(p for _, k, p in frames if k == RES))
    assert res["status"] == 206 and ["Content-Range", f"bytes 1000-{len(body) - 1}/{len(body)}"] in res["headers"]
    assert b"".join(p for _, k, p in frames if k == DATA) == body[1000:]


async def test_app_immutable_url(client, app):
    """manifest 的 sha256 和 dist 里的文件对得上时给内容寻址地址 /v1/app/i/<sha16>/<file>：长期缓存、支持续传；
    换版后旧地址回 404 且不许缓存，不会把新包记在旧地址下；对不上时退回旧地址（no-store）。"""
    import hashlib
    import json

    d = app.cfg.data_dir / "dist"
    d.mkdir()
    body = b"MZ" + bytes(range(256)) * 50
    sha = hashlib.sha256(body).hexdigest()
    (d / "windows-zh.exe").write_bytes(body)
    (d / "ota-manifest.json").write_text(json.dumps({"windows-zh": {"version": "0.1.0+7", "build": 7, "file": "windows-zh.exe",
                                                                    "sha256": sha.upper(), "size": len(body), "notes": ""}}))
    m = await (await client.get("/v1/app/manifest?platform=windows&channel=zh")).json()
    assert m["url"] == f"/v1/app/i/{sha[:16]}/windows-zh.exe" and m["url"].endswith(".exe")  # Windows 更新器要求以 .exe 结尾
    r = await client.get(m["url"])
    assert r.status == 200 and await r.read() == body
    assert r.headers["Cache-Control"] == "public, max-age=31536000, immutable" and r.headers["ETag"] == f'"{sha}"'
    assert r.headers["Accept-Ranges"] == "bytes" and 'filename="windows-zh.exe"' in r.headers["Content-Disposition"]
    r = await client.get(m["url"], headers={"Range": "bytes=1000-"})
    assert r.status == 206 and r.headers["Content-Range"] == f"bytes 1000-{len(body) - 1}/{len(body)}" and await r.read() == body[1000:]
    assert (await client.get(m["url"], headers={"Range": f"bytes={len(body)}-"})).status == 416
    assert (await client.head(m["url"])).headers["Content-Length"] == str(len(body))
    assert (await client.get(m["url"], headers={"If-None-Match": f'"{sha}"'})).status == 304

    new = body + b"v8"  # 发版：先传临时名再 mv，换 inode
    (d / "windows-zh.exe.tmp").write_bytes(new)
    (d / "windows-zh.exe.tmp").replace(d / "windows-zh.exe")
    r = await client.get(m["url"])
    assert r.status == 404 and r.headers["Cache-Control"] == "no-store"
    m2 = await (await client.get("/v1/app/manifest?platform=windows&channel=zh")).json()
    assert m2["url"] == "/v1/app/windows-zh.exe"  # manifest 还没跟上新包：退回不缓存的旧地址，下到的仍按 sha256 校验
    assert (await client.get(m2["url"])).headers["Cache-Control"] == "no-store"
    new_sha = hashlib.sha256(new).hexdigest()
    assert (await client.get(f"/v1/app/i/{new_sha[:16]}/windows-zh.exe")).status == 200

    for bad in (f"/v1/app/i/{sha[:15]}/windows-zh.exe", f"/v1/app/i/{new_sha[:16].upper()}/windows-zh.exe",
                f"/v1/app/i/{new_sha[:16]}/ota-manifest.json", f"/v1/app/i/{new_sha[:16]}/nope.exe"):
        r = await client.get(bad)
        assert r.status == 404 and r.headers["Cache-Control"] == "no-store", bad


async def test_app_manifest_mirror(client, app):
    """manifest 条目带国内镜像 mirror：只有文件 sha256 对得上、且 mirror 就是「某主机 + 同一内容寻址地址」时才给；否则不给。"""
    import hashlib
    import json

    d = app.cfg.data_dir / "dist"
    d.mkdir()
    body = b"PK" + bytes(range(256)) * 20
    sha = hashlib.sha256(body).hexdigest()
    (d / "android-cn.apk").write_bytes(body)
    path = f"/v1/app/i/{sha[:16]}/android-cn.apk"

    async def got(mirror, s=sha):
        (d / "ota-manifest.json").write_text(json.dumps({"android-cn": {"version": "0.1.0+7", "build": 7, "file": "android-cn.apk",
                                                                        "sha256": s, "size": len(body), "mirror": mirror}}))
        return await (await client.get("/v1/app/manifest?platform=android&channel=cn")).json()

    m = await got(f"http://59.110.42.197:28811{path}")
    assert m["url"] == path and m["mirror"] == f"http://59.110.42.197:28811{path}"
    cn_redirect = f"https://familiar.yoliyoli.uk/v1/app/cn/{sha[:16]}/android-cn.apk"
    assert (await got(cn_redirect))["mirror"] == cn_redirect
    ms_direct = "https://www.modelscope.cn/api/v1/datasets/yoligehude/familiar-releases/repo?Revision=master&FilePath=stable%2Fandroid-cn.apk"
    assert (await got(ms_direct))["mirror"] == ms_direct
    ms_seed_alias = "https://www.modelscope.cn/api/v1/datasets/yoligehude/familiar-releases/repo?Revision=master&FilePath=stable%2Ffamiliar-android.apk"
    assert (await got(ms_seed_alias))["mirror"] == ms_seed_alias
    for bad in (f"http://h:1/v1/app/i/{'0' * 16}/android-cn.apk", f"http://h:1/x{path}", f"ftp://h{path}",
                f"http://a@h{path}", "", None, 3, path,
                f"http://familiar.yoliyoli.uk/v1/app/cn/{sha[:16]}/android-cn.apk",
                f"https://familiar.yoliyoli.uk/v1/app/cn/{'0' * 16}/android-cn.apk",
                f"https://familiar.yoliyoli.uk/v1/app/cn/{sha[:16]}/windows-zh.exe",
                f"https://familiar.yoliyoli.uk/v1/app/cn/{sha[:16]}/android-cn.apk?x=1",
                "http://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fandroid-cn.apk",
                "https://www.modelscope.cn:bad/api/v1/datasets/a/b/repo?FilePath=stable%2Fandroid-cn.apk",
                "https://[::1/api/v1/datasets/a/b/repo?FilePath=stable%2Fandroid-cn.apk",
                f"http://h:bad{path}",
                "https://www.modelscope.cn:443/api/v1/datasets/a/b/repo?FilePath=stable%2Fandroid-cn.apk",
                "https://www.modelscope.cn/API/v1/datasets/a/b/repo?FilePath=stable%2Fandroid-cn.apk",
                "https://evil.example/api/v1/datasets/a/b/repo?FilePath=stable%2Fandroid-cn.apk",
                "https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fandroid-global.apk",
                "https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe",
                "https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fandroid-cn.apk&FilePath=stable%2Fandroid-cn.apk",
                "https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fandroid-cn.apk&auth_key=1",
                "https://www.modelscope.cn/api/v1/datasets/a/b/file/master/android-cn.apk",
                "https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=..%2Fandroid-cn.apk",
                "https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%5Candroid-cn.apk",
                "https://www.modelscope.cn/api/v1/datasets/a/b\\repo?FilePath=stable%2Fandroid-cn.apk",
                "https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=中文/android-cn.apk",
                "https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fandroid-cn.apk\x00",
                "https://www.modelscope.cn/api/v1/datasets/a/./repo?FilePath=stable%2Fandroid-cn.apk",
                "https://www.modelscope.cn/x/../api/v1/datasets/a/b/repo?FilePath=stable%2Fandroid-cn.apk",
                "https://@www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fandroid-cn.apk",
                "https:///www.modelscope.cn:443/api/v1/datasets/a/b/repo?FilePath=stable%2Fandroid-cn.apk",
                "https://www.modelscope.cn./api/v1/datasets/a/b/file/master/android-cn.apk",
                "https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fandroid-cn.apk#frag",
                "https://u@www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fandroid-cn.apk"):
        assert "mirror" not in await got(bad), bad
    assert "mirror" not in await got(f"http://h:1{path}", s="0" * 64)  # 文件和 manifest 对不上：连 url 都退回旧地址
    assert "mirror" not in await got(ms_direct, s="0" * 64)


async def test_app_cn_redirect(client, app):
    """Core 本地/Noise 隧道兜底路由 GET/HEAD /v1/app/cn/{sha}/{file}：核对本地包 sha256 与清单一致后 302 跳魔搭，否则 404 + no-store。"""
    import hashlib
    import json

    d = app.cfg.data_dir / "dist"
    d.mkdir()
    body = b"MZ" + bytes(range(256)) * 20
    sha = hashlib.sha256(body).hexdigest()
    (d / "windows-zh.exe").write_bytes(body)
    ms_url = "https://www.modelscope.cn/api/v1/datasets/yoligehude/familiar-releases/repo?Revision=master&FilePath=stable%2Fwindows-zh.exe"
    (d / "ota-manifest.json").write_text(json.dumps({
        "broken": {"version": "0.1.0+1", "build": 1, "file": "https://[::1/bad.exe", "sha256": sha, "size": 1, "cn_url": ms_url},
        "windows-zh": {
            "version": "0.6.4.3+522640", "build": 522640, "file": "windows-zh.exe",
            "sha256": sha, "size": len(body),
            "mirror": f"https://familiar.yoliyoli.uk/v1/app/cn/{sha[:16]}/windows-zh.exe",
            "cn_url": ms_url,
        },
    }))
    for method in ("GET", "HEAD"):
        r = await client.request(method, f"/v1/app/cn/{sha[:16]}/windows-zh.exe", allow_redirects=False)
        assert r.status == 302, method
        assert r.headers["Location"] == ms_url
        assert r.headers["Cache-Control"] == "no-store"
        assert r.headers["Referrer-Policy"] == "no-referrer"
        assert r.headers["X-Content-Type-Options"] == "nosniff"
    # 错 sha16 / 错文件名 / 非法扩展名 → 404 + no-store
    for bad in (
        f"/v1/app/cn/{'0' * 16}/windows-zh.exe",
        f"/v1/app/cn/{sha[:16]}/windows-en.exe",
        f"/v1/app/cn/{sha[:15]}/windows-zh.exe",
        f"/v1/app/cn/{sha[:16]}/ota-manifest.json",
    ):
        r = await client.get(bad, allow_redirects=False)
        assert r.status == 404 and r.headers["Cache-Control"] == "no-store", bad
    # 只配 mirror（无 cn_url）且是合法魔搭直链时也可 302
    (d / "ota-manifest.json").write_text(json.dumps({
        "windows-zh": {"version": "0.6.4.3+522640", "build": 522640, "file": "windows-zh.exe",
                       "sha256": sha, "size": len(body), "mirror": ms_url},
    }))
    r = await client.get(f"/v1/app/cn/{sha[:16]}/windows-zh.exe", allow_redirects=False)
    assert r.status == 302 and r.headers["Location"] == ms_url
    # 非魔搭 cn_url → 404（拒绝开放重定向）
    (d / "ota-manifest.json").write_text(json.dumps({
        "windows-zh": {"version": "0.6.4.3+522640", "build": 522640, "file": "windows-zh.exe",
                       "sha256": sha, "size": len(body), "cn_url": "https://evil.example/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe"},
    }))
    assert (await client.get(f"/v1/app/cn/{sha[:16]}/windows-zh.exe", allow_redirects=False)).status == 404
    # 本地文件已被换成新版（磁盘 sha256 对不上清单）→ 404
    (d / "ota-manifest.json").write_text(json.dumps({
        "windows-zh": {"version": "0.6.4.3+522640", "build": 522640, "file": "windows-zh.exe",
                       "sha256": sha, "size": len(body), "cn_url": ms_url},
    }))
    (d / "windows-zh.exe").write_bytes(body + b"changed")
    assert (await client.get(f"/v1/app/cn/{sha[:16]}/windows-zh.exe", allow_redirects=False)).status == 404


async def test_app_manifest_ios(client, app):
    """iPhone：标准版只给 TestFlight 的加入方式（没配公开链接 = 只有受邀的人能装）；
    操控版读 dist/ios-control.json，文件 sha256 对得上才给包地址和 itms-services 安装清单。"""
    import hashlib
    import json
    import plistlib

    m = await (await client.get("/v1/app/manifest?platform=ios&channel=testflight")).json()
    assert m["install"] == "testflight" and m["url"] == "" and m["invite_only"] is True
    assert (m["version"], m["build"]) == ("", 0)  # TestFlight 上传成功前不知道最新是哪一版
    (app.cfg.data_dir / "dist").mkdir()
    (app.cfg.data_dir / "dist" / "ios-testflight.json").write_text(json.dumps({"version": "0.3.9.67+454600", "build": 454600, "notes": "说明"}))
    m = await (await client.get("/v1/app/manifest?platform=ios&channel=testflight")).json()
    assert (m["version"], m["build"], m["notes"], m["install"]) == ("0.3.9.67+454600", 454600, "说明", "testflight")
    (app.cfg.data_dir / "dist" / "ios-testflight.json").unlink()
    (app.cfg.data_dir / "dist").rmdir()
    assert (await client.get("/v1/app/manifest?platform=ios&channel=control")).status == 404
    assert (await client.get("/v1/app/ios-control.plist")).status == 404
    assert (await client.get("/v1/app/manifest?platform=ios&channel=nope")).status == 404

    d = app.cfg.data_dir / "dist"
    d.mkdir()
    body = b"PK\x03\x04" + bytes(range(256)) * 10
    sha = hashlib.sha256(body).hexdigest()
    (d / "ios-control.ipa").write_bytes(body)
    (d / "ios-control.json").write_text(json.dumps({"version": "0.3.9.58", "build": 454426, "file": "ios-control.ipa",
                                                    "sha256": sha, "size": len(body), "notes": ""}))
    m = await (await client.get("/v1/app/manifest?platform=ios&channel=control")).json()
    assert m["url"] == f"/v1/app/i/{sha[:16]}/ios-control.ipa" and m["install"] == "itms-services" and m["build"] == 454426
    r = await client.get(m["url"])
    assert r.status == 200 and await r.read() == body
    r = await client.get(m["plist"], headers={"X-Forwarded-Proto": "https"})
    item = plistlib.loads(await r.read())["items"][0]
    assert item["metadata"]["bundle-identifier"] == "dev.yoli.pam.ios.control"
    assert item["assets"][0]["url"].startswith("https://") and item["assets"][0]["url"].endswith(m["url"])

    (d / "ios-control.ipa").write_bytes(body + b"x")  # 换了包、清单没跟上：不给
    assert (await client.get("/v1/app/manifest?platform=ios&channel=control")).status == 404


async def test_app_manifest_and_files(client, app):
    import hashlib
    import json

    r = await client.get("/v1/app/manifest?platform=android&channel=cn")
    assert r.status == 404
    d = app.cfg.data_dir / "dist"
    d.mkdir()
    (d / "muse-cn.apk").write_bytes(b"PK\x03\x04cn")
    (d / "ota-manifest.json").write_text(json.dumps({"android-cn": {"version": "0.1.0+7", "build": 7, "file": "muse-cn.apk",
                                                                    "sha256": "ab", "size": 6, "notes": ""}}))
    r = await client.get("/v1/app/manifest?platform=android&channel=cn")  # auto_login：免鉴权
    assert await r.json() == {"version": "0.1.0+7", "build": 7, "url": "/v1/app/muse-cn.apk", "sha256": "ab", "size": 6, "notes": ""}
    assert (await client.get("/v1/app/manifest?platform=macos&channel=en")).status == 404
    r = await client.get("/v1/app/muse-cn.apk")
    assert r.status == 200 and await r.read() == b"PK\x03\x04cn"
    assert (await client.get("/v1/app/ota-manifest.json")).status == 404  # 只放行 .apk/.zip/.exe
    assert (await client.get("/v1/app/nope.zip")).status == 404
    (d / "windows-zh.exe").write_bytes(b"MZ\x90\x00win")  # Windows 安装包（windows/scripts/build_win.mjs）
    m = json.loads((d / "ota-manifest.json").read_text())
    m["windows-zh"] = {"version": "0.1.0+7", "build": 7, "file": "windows-zh.exe", "sha256": "cd", "size": 7, "notes": ""}
    (d / "ota-manifest.json").write_text(json.dumps(m))
    assert (await (await client.get("/v1/app/manifest?platform=windows&channel=zh")).json())["url"] == "/v1/app/windows-zh.exe"
    r = await client.get("/v1/app/windows-zh.exe")
    assert r.status == 200 and await r.read() == b"MZ\x90\x00win"
    assert r.headers["Content-Type"] == "application/vnd.microsoft.portable-executable"
    assert 'filename="windows-zh.exe"' in r.headers["Content-Disposition"]
    app.cfg.auto_login = False
    assert (await client.get("/v1/app/manifest?platform=android&channel=cn")).status == 200  # 不鉴权
    r = await client.get("/")
    assert r.headers.get("Cache-Control") == "no-cache"
    h = (await (await client.get("/v1/health")).json())["web_build"]
    assert h == hashlib.sha256(b"<html>pam web</html>").hexdigest()[:12]
    # 服务版本：格式不变量（两个字符串字段），不写死具体版本号
    body = await (await client.get("/v1/health")).json()
    for k in ("core_version", "web_version"):
        assert set(body[k]) == {"version", "sha"} and all(isinstance(v, str) for v in body[k].values())


async def test_diaries_feature_off(client, app):
    assert not app.cfg.modules.get("diaries")
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    st = await w.req("core.status")
    assert st["result"]["features"] == {"diaries": False, "soul_state": True, "reactions": True}
    assert st["result"]["modules"]["diaries"]["enabled"] is False
    for m in ("diaries.list", "diaries.get", "diaries.generate"):
        assert (await w.req(m, {}))["error"]["code"] == "module_disabled"  # 功能模块关着（pam.modules）
    r = await client.get("/v1/diaries", headers={"Authorization": "Bearer " + tok["access_token"]})
    assert r.status == 404 and (await r.json())["error"]["code"] == "module_disabled"
    row = app.db.one("SELECT enabled FROM tasks WHERE job_id='heartbeat-diary'")
    assert row["enabled"] == 0 and not any(t["job_id"] == "heartbeat-diary" for t in app.tasks.due(at=9e12))  # 不调度
    app.cfg.modules = {**app.cfg.modules, "diaries": True}  # 打开后恢复调度，core.status 跟着变
    app.tasks.ensure_builtin()
    assert app.db.one("SELECT enabled FROM tasks WHERE job_id='heartbeat-diary'")["enabled"] == 1
    assert (await w.req("core.status"))["result"]["features"] == {"diaries": True, "soul_state": True, "reactions": True}


def test_config_defaults(tmp_path):
    from pam.conf.config import load_config

    cfg = load_config(tmp_path / "new")
    assert cfg.auto_login is False and not cfg.modules.get("diaries")
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "config.toml").write_text("[auth]\nauto_login = false\n[modules]\ndiaries = true\n")
    cfg = load_config(tmp_path / "old")
    assert cfg.auto_login is False and cfg.modules == {"diaries": True}


async def test_hello_ping_and_bad_frames(client, app):
    w = WS(await client.ws_connect("/v1/ws"))
    await w.send({"type": "req", "id": "x", "method": "core.status"})
    f = await w.until(lambda f: f.get("type") == "error")
    assert f["error"]["code"] == "bad_request"
    tok = await login(client, app)
    w, ok = await connect(client, tok["access_token"])
    soul = ok.pop("soul")
    assert ok.pop("status") == [{"session_id": "main", "activity": "idle", "background": 0}]  # A:chat-status 工作状态快照
    assert ok.pop("modules") == app.modules.public()  # 功能模块（docs/design/modules.md）
    voice = ok.pop("voice")
    server, vclient = voice.pop("server"), voice.pop("client")
    models = voice.pop("asr_models")
    assert voice == {}  # 握手里没有 dictation、asr_digests 键
    assert [m["id"] for m in models] == ["zh-multi-int8"] and all(f["urls"] for f in models[0]["files"])  # 清单常驻下发，Core 没模型时只有镜像地址
    assert server["available"] is False and server["reason"] in ("no_model", "no_engine")  # 没模型（或识别库没装上）：服务器识别不可用
    assert vclient["min_avail_mem_mb"] > 0 and vclient["slow_rtf"] > 0
    assert ok.pop("roster") == app.auth.roster("macos")  # 当前名册（conn-route，tests/test_hello_roster.py）
    assert ok.pop("disk")["level"] == "ok"  # 磁盘低水位档（docs/design/storage.md）
    assert ok.pop("deps") == {"ok": True, "missing": []}  # 本机核依赖装好了（docs/design/deps-mirror.md）
    assert ok.pop("credential_masking") is True  # 聊天打码开着：输入框提醒照说「发出去也会被隐去」
    assert ok.pop("naming_asked") is False  # 首次引导：这台 Core 还没问过称呼，端上握手时就知道要出那一屏
    assert isinstance(ok.pop("now_ms"), int)  # Core 的钟（G-C8-07，tests/test_clock_skew.py）
    assert isinstance(ok.pop("started_at"), int) and (ok.pop("proto"), ok.pop("min_proto")) == (gw_mod.PROTO, gw_mod.MIN_CLIENT_PROTO)  # 协议版本 / 启动时刻（tests/test_conn_protocol.py）
    assert ok.pop("client_config")["values"] == {"tunnel": {"deny": list(tunnel.DENY)}, "edition": {"unrestricted": True}, "media": {"bulk_min_mb": 8, "bulk_parallel": 2}, "orchestration": {"unlimited": True}}  # 客户端下发配置（docs/design/hotcfg.md §2）：隧道排除名单 + 无限制模式（夹具打开）+ 大文件直连阈值与并行数 + 编排无限制开关，其余端上用自己的默认
    assert ok.pop("host_id") == app.keys.host_id  # 这台 Familiar 的身份（docs/design/one-core-per-user.md）：端核对「是不是我加入的那台」
    assert ok.pop("active_streams") == []  # stream v2：本 Core 正在写的消息，这时没有回合在跑（proto/CONTRACT.md「临时消息流 v2」）
    assert ok == {"type": "hello_ok", "core_id": "local", "role": "primary", "epoch": app.epoch, "seq": app.bus.last_seq()}
    await w.req("naming.set", {})  # 跳过也算问过；下一台设备握手就不再问
    _, ok2 = await connect(client, (await login(client, app, node_id="mac2"))["access_token"], node_id="mac2")
    assert ok2["naming_asked"] is True
    assert (await (await client.get("/v1/health")).json())["naming_asked"] is True  # 健康检查带同一个字段：网页不用等握手
    assert soul["states"][0]["session_id"] == "main" and soul["typing_ping_ms"] == 3000
    assert app.epoch.startswith("ep_")
    await w.send({"type": "ping"})
    await w.until(lambda f: f.get("type") == "pong")
    r = await w.req("no.such")
    assert r["ok"] is False and r["error"]["code"] == "unknown_method"
    r = await w.req("chat.stream", {})
    assert r["error"]["code"] == "bad_request"
    r = await w.req("goals.get", {"goal_id": "goal_nope"})
    assert r["error"]["code"] == "not_found"


async def test_ping_probe_id_echoes_only_valid_integers(client, app):
    """N2：ping 携带合法 int probe_id 时原样回显；缺失/非法类型/越界回普通 pong，不关连接。"""
    tok = await login(client, app)
    w, ok = await connect(client, tok["access_token"])
    assert ok["type"] == "hello_ok"

    async def ping(payload):
        w.frames.clear()
        await w.send(payload)
        return await w.until(lambda f: f.get("type") == "pong")

    assert await ping({"type": "ping"}) == {"type": "pong"}
    assert await ping({"type": "ping", "probe_id": 1}) == {"type": "pong", "probe_id": 1}
    assert await ping({"type": "ping", "probe_id": 9_007_199_254_740_991}) == {"type": "pong", "probe_id": 9_007_199_254_740_991}
    for bad in (0, -1, 9_007_199_254_740_992, "3", True, False, 2.0, None, [3]):
        assert await ping({"type": "ping", "probe_id": bad}) == {"type": "pong"}
    r = await w.req("core.status")  # 非法编号不导致断开
    assert r["ok"]


@pytest.mark.cfg(modules={"feed": True})  # 测动态本身：feed 11-05 起默认关，这里显式打开
async def test_chat_stream_events_and_last_seq_resume(client, app, fake_llm, stream_frames):
    tok = await login(client, app)
    w, ok = await connect(client, tok["access_token"])
    fake_llm.push(tool_call("widget.options", prompt="选一个", options=["杭州", "苏州"]), "两地各有好处。[[widget:x]]")
    r = await w.req("chat.stream", {"text": "周末去哪"})
    assert r["ok"] and r["result"]["session_id"] == "main" and r["result"]["message_id"].startswith("msg_")
    done = await w.until(lambda f: f.get("event") == "delta.turn_done" and f["payload"]["session_id"] == "main")
    evs = [f for f in w.frames if f.get("type") == "event"]
    names = [f["event"] for f in evs]
    for n in ("delta.message_start", "delta.tool_started", "delta.tool_completed", "delta.presentation", "delta.message_done"):
        assert n in names, n
    assert "delta.text_append" not in names  # stream v2：正文只经消息流（stream.frame）推出，不进事件总线（proto/CONTRACT.md「临时消息流 v2」）
    assert all(set(f) == {"type", "event", "payload", "seq", "ts_ms"} for f in evs)
    assert [f["seq"] for f in evs] == sorted(f["seq"] for f in evs) and evs[0]["seq"] > ok["seq"]
    pres = next(f for f in evs if f["event"] == "delta.presentation")["payload"]
    assert pres["kind"] == "option" and [o["text"] for o in pres["data"]["options"]] == ["杭州", "苏州"]
    assert "两地各有好处" in streamed_text(stream_frames)
    # 历史：用户消息 id 就是 chat.stream 回的 message_id；卡片挂在回复上
    h = (await w.req("chat.history", {}))["result"]["messages"]
    assert h[0]["message_id"] == r["result"]["message_id"] and h[0]["role"] == "user"
    assert h[-1]["role"] == "assistant" and h[-1]["presentations"][0]["kind"] == "option"
    # 断线重连：从中间的 seq 续推，补上之后的全部事件、不重复
    mid_seq = evs[2]["seq"]
    await w.ws.close()
    w2, ok2 = await connect(client, tok["access_token"], last_seq=mid_seq)
    assert ok2["seq"] >= done["seq"]
    await w2.until(lambda f: f.get("seq") == done["seq"])
    replay = [f["seq"] for f in w2.frames if f.get("type") == "event"]
    assert replay[0] == mid_seq + 1 and len(replay) == len(set(replay)) and replay[-1] == done["seq"]
    # last_seq=0：不补推历史，只推之后的新事件
    w3, _ = await connect(client, tok["access_token"], last_seq=0)
    app.bus.emit("feed.updated", {"change": "x"})
    f = await w3.until(lambda f: f.get("type") == "event")
    assert f["event"] == "feed.updated"


async def test_events_from_other_process_are_pushed(client, app):
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    other = App(app.cfg, llm=app.llm)  # 同一个数据库，另一个“进程”（例如 CLI）
    try:
        other.bus.emit("tasks.updated", {"job_id": "job_x", "change": "from_cli"})
    finally:
        await other.close()
    f = await w.until(lambda f: f.get("event") == "tasks.updated", timeout=3)
    assert f["payload"]["change"] == "from_cli"


async def test_node_register_and_invoke_roundtrip(client, app, fake_llm):
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    r = await w.req("node.register", {"node_id": "mac1", "display_name": "我的 Mac", "platform": "macos",
                                      "commands": [{"name": "screen.snap", "description": "截屏", "params_schema": {}, "timeout_ms": 3000},
                                                   {"name": "system.run", "description": "跑命令", "timeout_ms": 3000}]})
    assert r["ok"]
    res = (await w.req("devices.list"))["result"]
    devs = res["devices"]
    assert res["this_node_id"] == "mac1"
    assert devs == [{"node_id": "mac1", "name": "我的 Mac", "device_family": "computer", "platform": "macos", "online": True,
                    "last_seen_at": devs[0]["last_seen_at"], "permissions": {}, "build": "unknown", "route": None, "seen_route": "local",
                    "connected_at": devs[0]["connected_at"], "behind": None, "latest_version": None, "approved": None,
                    "hardware": None, "agents": [], "running_tasks_count": 0, "queued_tasks_count": 0, "active_tasks": []}]
    fake_llm.push(tool_call("device.list"), tool_call("device.invoke", node_id="mac1", command="system.run", params={"cmd": "uptime"}), "跑完了")
    turn = asyncio.create_task(app.agent.run_turn("看下 Mac 开机多久", session_id="main"))
    inv = await w.until(lambda f: f.get("type") == "invoke")
    assert inv["command"] == "system.run" and inv["params"] == {"cmd": "uptime"} and inv["timeout_ms"] == 3000
    r = await w.req("client.invoke.result", {"invoke_id": inv["id"], "ok": True, "result": {"stdout": "up 3 days"}})
    assert r["ok"]
    res = await turn
    listed = json.loads(res["tool_calls"][0]["content"])["devices"]
    assert any(d["node_id"] == "mac1" and d["online"] for d in listed)
    body = res["tool_calls"][1]["content"]  # system.run 结果包外部内容标记（safety-diligence #215）
    assert body.startswith('<<<外部内容 id="') and "来源：设备" in body
    out = json.loads(body[body.index("{"):body.rindex("}") + 1])
    assert res["tool_calls"][1]["status"] == "ok" and out == {"ok": True, "result": {"stdout": "up 3 days"}}
    assert app.sentinel.list(None) == []  # 节点命令直接执行，不审批
    # 超时：客户端不回 → 工具报错；迟到的结果返回 not_found
    fake_llm.push(tool_call("device.invoke", node_id="mac1", command="screen.snap", params={}), "没截到")
    app.nodes._registered()["mac1"]["commands"]["screen.snap"]["timeout_ms"] = 200
    with app.db.write() as c:
        c.execute("UPDATE nodes SET commands=json_set(commands, '$.\"screen.snap\".timeout_ms', 200) WHERE node_id='mac1'")
    res = await app.agent.run_turn("截个屏", session_id="main")
    assert res["tool_calls"][0]["status"] == "error" and "超时" in res["tool_calls"][0]["content"]
    inv2 = [f for f in w.frames if f.get("type") == "invoke"][-1]
    r = await w.req("client.invoke.result", {"invoke_id": inv2["id"], "ok": True, "result": {}})
    assert r["error"]["code"] == "not_found"
    # 断开：节点离线，invoke 直接失败
    await w.ws.close()
    for _ in range(50):
        if not app.nodes.online("mac1"):
            break
        await asyncio.sleep(0.02)
    fake_llm.push(tool_call("device.invoke", node_id="mac1", command="system.run", params={"cmd": "ls"}), "离线")
    res = await app.agent.run_turn("再跑一次", session_id="main")
    assert "不在线" in res["tool_calls"][0]["content"]


async def test_devices_rename_remove_rejoin(client, app):
    """设备页（A4:settings-devices）：分组用 this_node_id；改名不被重连覆盖；移除吊销令牌、断开连接、login 403、rejoin 恢复；内部登录不进列表。"""
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    r = await client.post("/v1/auth/login", json={"node_id": "pix", "platform": "android", "display_name": "Pixel"})
    ptok = await r.json()
    p, _ = await connect(client, ptok["access_token"], node_id="pix")
    await client.post("/v1/auth/login", json={"node_id": "vnc-viewer", "platform": "web", "display_name": "云端浏览器", "internal": True})
    await w.until(lambda f: f.get("event") == "devices.updated" and f["payload"] == {"change": "connected", "node_id": "pix"})
    res = (await w.req("devices.list"))["result"]
    by = {d["node_id"]: d for d in res["devices"]}
    assert res["this_node_id"] == "mac1" and set(by) == {"mac1", "pix"}
    assert by["pix"]["device_family"] == "phone" and by["pix"]["online"] and by["mac1"]["device_family"] == "computer"
    assert (await w.req("devices.rename", {"node_id": "pix", "name": "  "}))["error"]["code"] == "bad_request"
    assert (await w.req("devices.rename", {"node_id": "nope", "name": "x"}))["error"]["code"] == "not_found"
    assert (await w.req("devices.rename", {"node_id": "pix", "name": " 我的手机 "}))["ok"]
    await p.req("node.register", {"node_id": "pix", "display_name": "Google Pixel 9", "platform": "android", "commands": []})
    await client.post("/v1/auth/login", json={"node_id": "pix", "platform": "android", "display_name": "Pixel"})
    by = {d["node_id"]: d for d in (await w.req("devices.list"))["result"]["devices"]}
    assert by["pix"]["name"] == "我的手机"
    assert (await w.req("devices.remove", {"node_id": "nope"}))["error"]["code"] == "not_found"
    assert (await w.req("devices.remove", {"node_id": "pix"}))["ok"]
    err = await p.until(lambda f: f.get("type") == "error")
    assert err["error"]["code"] == "device_removed"
    await w.until(lambda f: f.get("event") == "devices.updated" and f["payload"]["change"] == "removed")
    assert (await w.req("devices.remove", {"node_id": "pix"}))["ok"]  # 幂等
    assert [d["node_id"] for d in (await w.req("devices.list"))["result"]["devices"]] == ["mac1"]
    assert "pix" not in app.nodes._registered()
    _, ok = await connect(client, ptok["access_token"], node_id="pix")
    assert ok["type"] == "error" and ok["error"]["code"] == "unauthorized"
    r = await client.post("/v1/auth/refresh", json={"refresh_token": ptok["refresh_token"], "node_id": "pix"})
    assert r.status == 403 and (await r.json())["error"]["code"] == "device_removed"
    r = await client.post("/v1/auth/login", json={"node_id": "pix", "platform": "android", "display_name": "Pixel"})
    assert r.status == 403 and (await r.json())["error"]["code"] == "device_removed"
    r = await client.post("/v1/auth/login", json={"node_id": "pix", "platform": "android", "display_name": "Pixel", "rejoin": True})
    assert r.status == 200
    by = {d["node_id"]: d for d in (await w.req("devices.list"))["result"]["devices"]}
    assert by["pix"]["name"] == "Pixel"  # 移除时 custom_name 已清
    with app.db.write() as c:  # 设备表里没有本机（界面合成本设备行，§3.4）：改自己的名字时补登记
        c.execute("DELETE FROM devices WHERE node_id='mac1'")
    assert (await w.req("devices.rename", {"node_id": "mac1", "name": "工作电脑"}))["ok"]
    by = {d["node_id"]: d for d in (await w.req("devices.list"))["result"]["devices"]}
    assert by["mac1"]["name"] == "工作电脑" and by["mac1"]["device_family"] == "computer"


async def _closed_with(w: WS, code: int) -> None:
    """已收到 error 帧之后，下一条应是 CLOSE（close code 由服务端给）。"""
    msg = await asyncio.wait_for(w.ws.receive(), 5)
    assert msg.type == aiohttp.WSMsgType.CLOSE and msg.data == code, f"期望 CLOSE {code}，收到 {msg.type} {msg.data!r}"


async def test_devices_remove_contract(client, app):
    """CONTRACT `devices.remove` 逐条：该 node 的每一条 WS（这里两条）立即收到 error{device_removed} 并 4401 关闭；调用者自己的连接不受影响；
    该 node 等待中的 invoke 立即失败（不等超时）；改过的名字被清、rejoin 登录后重新出现在列表；
    devices.updated{removed} 广播给其他连接；删自己同样生效（Core 不区分）。"""
    from pam.identity.auth import AuthError  # noqa: F401
    from pam.mesh.nodes import NodeError

    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    ptok = await (await client.post("/v1/auth/login", json={"node_id": "pix", "platform": "android", "display_name": "Pixel"})).json()
    p1, ok1 = await connect(client, ptok["access_token"], node_id="pix")
    p2, ok2 = await connect(client, ptok["access_token"], node_id="pix")  # 同一台设备两条连接（比如 App 前后台各一条）
    assert ok1["type"] == "hello_ok" and ok2["type"] == "hello_ok"
    other_tok = await (await client.post("/v1/auth/login", json={"node_id": "web9", "platform": "web"})).json()
    o, _ = await connect(client, other_tok["access_token"], node_id="web9")  # 第三方连接：只看广播
    # p1 登记一条 10s 超时的命令，发一个 invoke 挂着
    assert (await p1.req("node.register", {"node_id": "pix", "display_name": "Pixel", "platform": "android",
                                           "commands": [{"name": "slow", "description": "慢", "timeout_ms": 10000}]}))["ok"]
    assert (await w.req("devices.rename", {"node_id": "pix", "name": "我的手机"}))["ok"]
    inv_task = asyncio.create_task(app.nodes.invoke("pix", "slow", {}))
    await p1.until(lambda f: f.get("type") == "invoke")
    for ws_ in (w, o):
        ws_.frames.clear()

    t0 = asyncio.get_running_loop().time()
    assert (await w.req("devices.remove", {"node_id": "pix"}))["ok"]
    # 1. 两条连接都立即收到 error{device_removed}，随后 4401 关闭
    for p in (p1, p2):
        err = await p.until(lambda f: f.get("type") == "error")
        assert err["error"]["code"] == "device_removed"
        await _closed_with(p, 4401)
    # 2. 等待中的 invoke 立即失败（远小于 10s 超时）
    with pytest.raises(NodeError, match="连接已断开"):
        await asyncio.wait_for(inv_task, 2)
    assert asyncio.get_running_loop().time() - t0 < 5
    assert not app.nodes.online("pix") and "pix" not in app.nodes._registered()
    # 5. devices.updated{removed, node_id} 广播给其他连接（调用者和第三方）
    for ws_ in (w, o):
        ev = await ws_.until(lambda f: f.get("event") == "devices.updated" and f["payload"].get("change") == "removed")
        assert ev["payload"]["node_id"] == "pix"
    # 调用者自己的连接不受影响（照常收 res）
    assert [d["node_id"] for d in (await w.req("devices.list"))["result"]["devices"]] == ["mac1", "web9"]
    # 令牌全部吊销：旧 access 连不上、refresh 403、login 403
    _, bad = await connect(client, ptok["access_token"], node_id="pix")
    assert bad["type"] == "error" and bad["error"]["code"] == "unauthorized"
    r = await client.post("/v1/auth/refresh", json={"refresh_token": ptok["refresh_token"], "node_id": "pix"})
    assert r.status == 403 and (await r.json())["error"]["code"] == "device_removed"
    r = await client.post("/v1/auth/login", json={"node_id": "pix", "platform": "android", "display_name": "Pixel"})
    assert r.status == 403
    # 3. rejoin 登录：名字被清（回到端上报的 Pixel）、重新出现在列表
    r = await client.post("/v1/auth/login", json={"node_id": "pix", "platform": "android", "display_name": "Pixel", "rejoin": True})
    assert r.status == 200
    by = {d["node_id"]: d for d in (await w.req("devices.list"))["result"]["devices"]}
    assert "pix" in by and by["pix"]["name"] == "Pixel" and by["pix"]["online"] is False
    # 删的就是自己：Core 不区分，自己这条连接同样收到 error 后 4401
    assert (await w.req("devices.remove", {"node_id": "mac1"}))["ok"]
    err = await w.until(lambda f: f.get("type") == "error")
    assert err["error"]["code"] == "device_removed"
    await _closed_with(w, 4401)
    ev = await o.until(lambda f: f.get("event") == "devices.updated" and f["payload"] == {"change": "removed", "node_id": "mac1"})
    assert ev
    assert [d["node_id"] for d in (await o.req("devices.list"))["result"]["devices"]] == ["pix", "web9"]


async def test_register_capabilities_alias(client, app):
    """Muse Android 的 client.register_capabilities 登记成节点（node.register 别名）。"""
    tok = await login(client, app, node_id="android-1", platform="android")
    w, _ = await connect(client, tok["access_token"], node_id="android-1")
    r = await w.req("client.register_capabilities", {
        "client_id": "android-1", "platform": "android", "version": "0.1.0", "display_name": "Google Pixel",
        "device_metadata": {"model_id": "Pixel"}, "enabled_permissions": [],
        "capabilities": {"device_commands": {
            "battery.get": {"description": "电量", "required": [], "optional": [], "timeout_ms": 0},
            "contacts.search": {"description": "搜通讯录", "required": ["query"], "optional": ["limit"], "permission_required": "contacts", "timeout_ms": 0},
            "location.get": {"description": "定位", "timeout_ms": 5000}}, "data_sources": {}}})
    assert r["ok"] and r["result"] == {}
    n = app.nodes._registered()["android-1"]
    assert n["display_name"] == "Google Pixel" and n["platform"] == "android"
    c = n["commands"]
    assert set(c) == {"battery.get", "contacts.search", "location.get"}
    assert c["battery.get"]["timeout_ms"] == 10000 and c["contacts.search"]["timeout_ms"] == 120000 and c["location.get"]["timeout_ms"] == 5000
    assert c["contacts.search"]["params_schema"] == {"type": "object", "properties": {"query": {}, "limit": {}}, "required": ["query"]}
    assert app.nodes.online("android-1")
    devs = (await w.req("devices.list"))["result"]["devices"]
    assert any(d["node_id"] == "android-1" and d["online"] for d in devs)
    r = await w.req("client.register_capabilities", {"platform": "android"})  # 缺省 client_id = 认证主体（报文不能另起一个身份）
    assert r["ok"] and r["result"] == {}
    r = await w.req("client.register_capabilities", {"client_id": "x", "capabilities": {"device_commands": "bad"}})
    assert r["error"]["code"] == "forbidden"  # 声明别的设备：第一个写入之前就拒
    r = await w.req("client.register_capabilities", {"capabilities": {"device_commands": "bad"}})
    assert r["error"]["code"] == "bad_request"  # 自己的身份、报文形状不对


@pytest.mark.cfg(modules={"ideas": True})  # 测点子本身：ideas 11-06 起默认关，这里显式打开
async def test_ideas_list_sections(client, app):
    """ideas.list：前 4 张（composite 最高）为 hero，其余按 domain 归区、分区顺序固定、组内 composite 降序；icon 兜底、labels、构建状态。"""
    app.modules.set("ideas", True)  # 点子模块 11-06 起默认关（35eb66c1）：这条用例测的是它开着时的行为
    rows = [("a", .9, "career", "🧳", "chat", "周六", "not_started"), ("b", .8, "shopping", "", "goal", "", "in_progress"),
            ("c", .7, None, "x", None, "", "failed"), ("d", .6, "finance", "", "web", "", "not_started"),
            ("e", .5, "entertainment", "", "feed", "", "not_started"), ("f", .4, "finance", "", "bogus", "", "complete"),
            ("g", .3, "career", "", "chat", "", "not_started"), ("h", .45, "shopping", "", "chat", "", "not_started")]
    with app.db.write() as c:
        for k, comp, dom, icon, src, dl, bs in rows:
            c.execute("INSERT INTO ideas(idea_id,title,summary,rationale,action,composite,dedup_key,expires_at,domain,icon,source,date_label,build_status,status,created_at)"
                      " VALUES(?,?,?,'r','a',?,?,9e12,?,?,?,?,?,'active',1)", (k, "T" + k, "S" + k, comp, k, dom, icon, src, dl, bs))
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    got = (await w.req("ideas.list"))["result"]["ideas"]
    assert [(x["idea_id"], x["section"]) for x in got] == [("a", "hero"), ("b", "hero"), ("c", "hero"), ("d", "hero"), ("h", "shopping"),
                                                             ("g", "productivity"), ("f", "finance"), ("e", "more")]
    by = {x["idea_id"]: x for x in got}
    assert by["a"]["icon"] == "🧳" and by["b"]["icon"] == "🛍️" and by["c"]["icon"] == "💡"
    assert by["a"]["labels"] == {"source": "chat", "date": "周六"} and by["f"]["labels"]["source"] is None and by["c"]["labels"]["source"] is None
    assert by["b"]["build_status"] == "in_progress" and by["c"]["build_status"] == "failed" and by["f"]["build_status"] == "complete"
    assert set(by["a"]) == {"idea_id", "icon", "title", "summary", "labels", "build_status", "section"}
    card = app.ideas.card("a")
    assert "lane" not in card and "cta" not in card and card["icon"] == "🧳" and card["source"] == "chat"


@pytest.mark.cfg(modules={"ideas": True})  # 测点子本身：ideas 11-06 起默认关，这里显式打开
async def test_ideas_generate_async(client, app, monkeypatch):
    """ideas.generate 立即返回 {job:started}，后台调 ideas.generate(force)，完成发 ideas.updated；失败也发 ideas.updated(change=failed)。"""
    app.modules.set("ideas", True)  # 点子模块 11-06 起默认关（35eb66c1）：这条用例测的是它开着时的行为
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    gate, calls = asyncio.Event(), []

    async def fake_generate(max_ideas=None, trigger="manual", force=False):
        calls.append((max_ideas, trigger, force))
        await gate.wait()
        app.bus.emit("ideas.updated", {"change": "generated", "created": ["idea_x"]})
        return {"created": ["idea_x"]}

    app.ideas.generate = fake_generate
    r = await w.req("ideas.generate", {"max_ideas": 2})
    assert r["ok"] and r["result"] == {"job": "started"}
    await asyncio.sleep(0.05)
    assert calls == [(2, "manual", True)] and not any(f.get("event") == "ideas.updated" for f in w.frames)  # 还在跑就已返回
    gate.set()
    f = await w.until(lambda f: f.get("event") == "ideas.updated")
    assert f["payload"]["change"] == "generated" and f["payload"]["created"] == ["idea_x"]

    async def boom(**kw):
        raise RuntimeError("模型挂了")

    monkeypatch.setattr(app.ideas, "generate", boom)
    r = await w.req("ideas.generate")
    assert r["ok"] and r["result"] == {"job": "started"}
    f = await w.until(lambda f: f.get("event") == "ideas.updated" and f["payload"].get("change") == "failed")
    assert f["payload"]["error"] == "generate_failed"  # 只给错误码，不带原始异常


@pytest.mark.cfg(modules={"ideas": True})  # 测点子本身：ideas 11-06 起默认关，这里显式打开
async def test_ideas_detail_execute_guard_feedback(client, app, fake_llm, monkeypatch):
    """ideas-detail：ideas.get 全字段且不下发内部字段；execute 守卫（进行中/已完成不重跑、失败同会话重试、忽略不可开始）；feedback none；忽略回写目标建议。"""
    app.modules.set("ideas", True)  # 点子模块 11-06 起默认关（35eb66c1）：这条用例测的是它开着时的行为
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    g = app.goals.create("学日语", "每天一小时")
    with app.db.write() as c:
        c.execute("INSERT INTO ideas(idea_id,title,summary,rationale,action,composite,dedup_key,expires_at,lane,contract,signal,goal_id,icon,category_label,"
                  "build_summary,items,data_connections,prerequisite_notes,status,created_at) VALUES('idea_d','做个背词提醒','每天九点提醒你背 20 个词','你说想坚持',"
                  "'runonce 内部指令',0.5,'kd',9e12,'explore','{\"outcome\":\"x\"}','原话',?,'📚','学习','先排时间','[{\"title\":\"建提醒\",\"summary\":\"每天九点\"}]',"
                  "'[{\"source\":\"目标\",\"why\":\"学日语\",\"status\":\"available\"}]','','active',1)", (g["goal_id"],))
        c.execute("INSERT INTO ideas(idea_id,title,dedup_key,expires_at,status,created_at) VALUES('idea_old','旧','ko',9e12,'dismissed',1)")
    sug = app.goals.add_suggestion(g["goal_id"], "idea_d")

    async def call(m, p=None):
        r = await w.req(m, p)
        assert r["ok"], r
        return r["result"]

    d = (await call("ideas.get", {"idea_id": "idea_d"}))["idea"]
    assert d["build_status"] == "not_started" and d["status"] == "active" and d["icon"] == "📚" and d["category_label"] == "学习"
    assert d["items"] == [{"title": "建提醒", "summary": "每天九点"}] and d["goal"] == {"goal_id": g["goal_id"], "title": "学日语"}
    assert d["data_connections"][0]["source"] == "目标" and d["outputs"] == {"session": None, "artifacts": [], "tasks": []}
    assert not {"action", "contract", "signal", "scores", "lane", "domain", "self_ratings", "craft"} & set(d)
    li = (await call("ideas.list"))["ideas"][0]
    assert li["summary"] == "每天九点提醒你背 20 个词" and li["build_status"] == "not_started" and "feedback" not in li
    await call("ideas.feedback", {"idea_id": "idea_d", "kind": "like"})
    assert (await call("ideas.get", {"idea_id": "idea_d"}))["idea"]["feedback"] == "up"
    await call("ideas.feedback", {"idea_id": "idea_d", "kind": "none"})
    assert (await call("ideas.get", {"idea_id": "idea_d"}))["idea"]["feedback"] is None
    # 不存在 / 已忽略
    r = await w.req("ideas.get", {"idea_id": "idea_nope"})
    assert r["error"]["code"] == "not_found" and "idea_nope" not in r["error"]["message"]
    assert (await w.req("ideas.execute", {"idea_id": "idea_old"}))["error"]["code"] == "idea_unavailable"
    # 执行：首次 accepted；进行中再点不重跑
    gate = asyncio.Event()
    real_run = app.agent.run_turn

    async def slow(*a, **kw):
        await gate.wait()
        return {"status": "max_steps"}

    monkeypatch.setattr(app.agent, "run_turn", slow)
    ex = await call("ideas.execute", {"idea_id": "idea_d"})
    assert ex["status"] == "accepted"
    again = await call("ideas.execute", {"idea_id": "idea_d"})
    assert again == {"session_id": ex["session_id"], "status": "in_progress"}
    assert app.db.one("SELECT state FROM goal_suggestions WHERE suggestion_id=?", (sug,))["state"] == "accepted"
    hist = app.db.all("SELECT content, meta FROM messages WHERE session_id=? AND role='user'", (ex["session_id"],))
    contents = [h["content"] for h in hist]
    assert len(contents) == 1 and contents[0].startswith("帮我做个背词提醒。") and "<<<外部内容" in contents[0]
    gate.set()
    await w.until(lambda f: f.get("event") == "ideas.updated" and "build_status" in f["payload"].get("change", "") and app.ideas.get("idea_d")["build_status"] == "failed")
    assert (await call("ideas.get", {"idea_id": "idea_d"}))["idea"]["status"] == "active"
    # 没做成 → 同一会话重试，成功后 complete，再点回 complete 不重跑
    app.agent.run_turn = real_run
    fake_llm.push("提醒建好了")
    re = await call("ideas.execute", {"idea_id": "idea_d"})
    assert re == {"session_id": ex["session_id"], "status": "accepted"}
    await w.until(lambda f: f.get("event") == "delta.turn_done" and f["payload"]["session_id"] == ex["session_id"])
    await w.until(lambda f: app.ideas.get("idea_d")["build_status"] == "complete" or False, timeout=3)
    d = (await call("ideas.get", {"idea_id": "idea_d"}))["idea"]
    assert d["build_status"] == "complete" and d["status"] == "done" and d["outputs"]["session"]["session_id"] == ex["session_id"]
    assert await call("ideas.execute", {"idea_id": "idea_d"}) == {"session_id": ex["session_id"], "status": "complete"}
    # 启动恢复：in_progress → failed
    with app.db.write() as c:
        c.execute("UPDATE ideas SET build_status='in_progress' WHERE idea_id='idea_old'")
    assert app.ideas.recover() == 1 and app.ideas.get("idea_old")["build_status"] == "failed"
    # 忽略回写目标建议
    with app.db.write() as c:
        c.execute("INSERT INTO ideas(idea_id,title,dedup_key,expires_at,status,created_at) VALUES('idea_e','另一个','ke',9e12,'active',1)")
    s2 = app.goals.add_suggestion(g["goal_id"], "idea_e")
    await call("ideas.feedback", {"idea_id": "idea_e", "kind": "dismiss"})
    assert app.db.one("SELECT state FROM goal_suggestions WHERE suggestion_id=?", (s2,))["state"] == "dismissed"
    assert app.ideas.card("idea_e")["show_do_it_button"] is False and "lane" not in app.ideas.card("idea_e")
    # 撤销期内另一端开始执行：到点的忽略不落库（D16）；旧卡没 icon 时详情和列表、聊天卡同样按 domain 兜底（D03）；来源/分类里的内部写法不上屏（D09）
    with app.db.write() as c:
        c.execute("INSERT INTO ideas(idea_id,title,dedup_key,expires_at,status,build_status,created_at,category_label,data_connections) "
                  "VALUES('idea_f','跑着的','kf',9e12,'active','in_progress',1,'goal_review',?)",
                  ('[{"source":"memory://notes","why":"x"},{"source":"聊天","why":"见 https://a.b"}]',))
    await call("ideas.feedback", {"idea_id": "idea_f", "kind": "dismiss"})
    f = (await call("ideas.get", {"idea_id": "idea_f"}))["idea"]
    assert f["status"] == "active" and f["build_status"] == "in_progress"
    assert f["icon"] == app.ideas.card("idea_f")["icon"] != "" and f["category_label"] == "" and f["data_connections"] == [{"source": "聊天", "why": "", "status": "not_connected"}]  # 缺 status 按没连上（C03、E07）
    # D07 旧卡只给 contract.outcome 一句；D08 “无。”“None needed.”不下发；C03 开会话出错退回原状态
    with app.db.write() as c:
        c.execute("INSERT INTO ideas(idea_id,title,dedup_key,expires_at,status,created_at,contract,prerequisite_notes) "
                  "VALUES('idea_g','旧卡','kg',9e12,'active',1,'{\"promised_outcome\":\"给你一份清单\",\"constraints\":[\"内部\"]}','None needed.')")
    gd = (await call("ideas.get", {"idea_id": "idea_g"}))["idea"]
    assert gd["outcome"] == "给你一份清单" and gd["prerequisite_notes"] == "" and "constraints" not in str(gd)
    assert d["outcome"] == ""
    real_open = app.ideas.open_session
    app.ideas.open_session = lambda _id: (_ for _ in ()).throw(RuntimeError("boom"))
    assert not (await w.req("ideas.execute", {"idea_id": "idea_g"}))["ok"]
    app.ideas.open_session = real_open
    assert app.ideas.get("idea_g")["build_status"] == "not_started"


def test_idea_anchor_and_session_title():
    from pam.feeds.ideas import anchor_text, session_title
    assert anchor_text("我发现你的护照快到期了", "zh") == "就这么办：我发现你的护照快到期了"
    assert anchor_text("I found an email about your refund", "en") == "Let's do it: I found an email about your refund"
    assert anchor_text("Want me to track your airline refund?", "en") == "Please track my airline refund."
    assert session_title("要不要我盯着你的航班退款？", "zh") == "盯着我的航班退款"
    assert session_title("I can follow up on your airline refund", "en") == "Follow up on my airline refund"
    assert session_title("I found an email about your refund", "en") == "I found an email about your refund"


@pytest.mark.cfg(modules={"feed": True, "ideas": True})  # 冒烟覆盖动态与点子：两者 11-05/11-06 起默认关，这里显式打开
async def test_methods_smoke(client, app, fake_llm):
    app.modules.set("ideas", True)  # 点子模块 11-06 起默认关（35eb66c1）：这条用例测的是它开着时的行为
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])

    async def call(m, p=None):
        r = await w.req(m, p, timeout=10)
        assert r["ok"], (m, r.get("error"))
        return r["result"]

    m0 = (await call("sessions.list"))["sessions"][0]
    assert {k: m0[k] for k in ("session_id", "title", "kind", "is_primary", "status", "background")} == {"session_id": "main", "title": "主要聊天", "kind": "main", "is_primary": True, "status": "idle", "background": 0}
    fake_llm.push("旁聊回复")
    side = await call("chat.stream", {"text": "旁聊一下", "side": True})
    assert side["session_id"] != "main"
    await w.until(lambda f: f.get("event") == "delta.turn_done" and f["payload"]["session_id"] == side["session_id"])
    # 块2：回执多了 stopped / turn_id（C1-04：停没停得下来由账本说，端上不再靠「返回了 = 停了」）；没有在跑的回合时 stopped=False、turn_id=None
    assert await call("chat.cancel", {"session_id": side["session_id"]}) == {"how": "user", "background": 0, "stopped": False, "turn_id": None}
    slash = await call("chat.stream", {"text": "/status"})
    assert slash["message_id"] is None and "条消息在上下文里" in slash["text"] and "main" not in slash["text"]
    # feed
    assert (await call("feed.prompt.update", {"prompt": "AI agent 新进展"}))["prompts"] == [{"name": "default", "prompt": "AI agent 新进展"}]
    assert (await call("feed.prompt.get"))["prompts"][0]["prompt"] == "AI agent 新进展"
    eid = app.db.one("SELECT prompt_id FROM feed_prompts")["prompt_id"]
    with app.db.write() as c:
        c.execute("INSERT INTO editions(edition_id,prompt_id,kind,day,generated_at) VALUES('ed_1',?,'adhoc','2026-10-27',1)", (eid,))
        c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,position,title,body_md,sources,why_did_i_see_this,beat,stake_type,created_at)"
                  " VALUES('unit_1','ed_1',?,0,'标题','正文','[{\"title\":\"t\",\"url\":\"https://e.com\"}]','因为','agent','time',1)", (eid,))
    eds = (await call("feed.list"))["editions"]
    u = eds[0]["units"][0]
    assert eds[0]["edition_id"] == "ed_1" and u["body"] == "正文" and u["beat"] == "agent" and u["sources"] == [{"title": "t", "url": "https://e.com"}]
    assert u["seen"] is False and u["reaction"] is None
    assert (await call("feed.list", {"day": "2000-01-01"}))["editions"] == []
    await call("feed.unit.reaction", {"unit_id": "unit_1", "reaction": "❤️"})
    await call("feed.units.seen", {"unit_ids": ["unit_1"], "dwell_ms": 1200})
    u = (await call("feed.list"))["editions"][0]["units"][0]
    assert u["reaction"] == "❤️" and u["seen"] is True  # 旧值 love 存成表情
    dsid = (await call("feed.unit.discuss", {"unit_id": "unit_1"}))["session_id"]
    assert dsid.startswith("ses_")
    kinds = {s["kind"] for s in (await call("sessions.list"))["sessions"]}
    assert {"main", "side"} <= kinds and "discuss" not in kinds  # 讨论会话还没有可见消息：不列（sidechat S-15）
    app.session_store.add_message(dsid, "assistant", "这条讲的是……")
    assert "discuss" in {s["kind"] for s in (await call("sessions.list"))["sessions"]}
    assert not (await call("sessions.get", {"session_id": dsid}))["title"].startswith("讨论")  # 只存帖子标题（sidechat S-17）
    # ideas
    with app.db.write() as c:
        c.execute("INSERT INTO ideas(idea_id,title,rationale,action,composite,dedup_key,expires_at,lane,self_ratings,status,created_at)"
                  " VALUES('idea_1','点子','因为','做','0.8','k',9e12,'explore','{\"feasibility\":4,\"personalization\":5,\"novelty\":3,\"value\":4}','active',1)")
    i = (await call("ideas.list"))["ideas"][0]
    assert i["icon"] == "💡" and i["labels"] == {"source": None, "date": ""} and i["section"] == "hero" and i["build_status"] == "not_started"
    assert not {"scores", "lane", "action", "rationale", "expires_at"} & set(i)
    await call("ideas.feedback", {"idea_id": "idea_1", "kind": "like"})
    fake_llm.push("点子做完了")
    ex = await call("ideas.execute", {"idea_id": "idea_1"})
    assert ex["status"] == "accepted"
    again = await call("ideas.execute", {"idea_id": "idea_1"})  # 已在做：回原会话，不重跑
    assert again["session_id"] == ex["session_id"] and again["status"] in ("in_progress", "complete")
    await w.until(lambda f: f.get("event") == "delta.turn_done" and f["payload"]["session_id"] == ex["session_id"])
    assert app.ideas.get("idea_1")["session_id"] == ex["session_id"]
    # goals / tasks
    g = app.goals.create("学日语", "每天一小时")
    job = app.tasks.create("日报", "写日报", "daily@09:00", goal_id=g["goal_id"])
    gl = (await call("goals.list"))["goals"][0]
    assert gl["goal_id"] == g["goal_id"] and gl["task_ids"] == [job["job_id"]]
    assert (await call("goals.get", {"goal_id": g["goal_id"]}))["goals"][0]["title"] == "学日语"
    assert gl["source"] == "user_goal" and gl["description"] == "" and gl["parent_id"] is None and gl["updated_at"] > 1e12
    g2 = app.goals.create("盯机票价格", source="assistant_tracking")
    assert [x["source"] for x in (await call("goals.list"))["goals"]] == ["user_goal", "assistant_tracking"]
    await call("goals.reorder", {"ids": [g2["goal_id"], g["goal_id"]]})
    assert [x["goal_id"] for x in (await call("goals.list"))["goals"]] == [g2["goal_id"], g["goal_id"]]
    g3 = app.goals.create("读完一本书")  # 手动排序之后新建：排在最后，不和第一项并列（goals-list E23）
    assert [x["goal_id"] for x in (await call("goals.list"))["goals"]] == [g2["goal_id"], g["goal_id"], g3["goal_id"]]
    app.goals.delete(g3["goal_id"])
    done = (await call("goals.update", {"goal_id": g2["goal_id"], "status": "completed"}))["goals"][0]
    assert done["status"] == "completed" and done["completed_at"] > 1e12
    await call("goals.update", {"goal_id": g2["goal_id"], "title": "盯机票价格 "})  # 完成后改名：完成时间不变（goals-list E22）
    assert (await call("goals.get", {"goal_id": g2["goal_id"]}))["goals"][0]["completed_at"] == done["completed_at"]
    assert [x["goal_id"] for x in (await call("goals.list", {"status": "completed"}))["goals"]] == [g2["goal_id"]]
    assert [x["goal_id"] for x in (await call("goals.list"))["goals"]] == [g["goal_id"]]
    await call("goals.update", {"goal_id": g2["goal_id"], "status": "active", "title": " 盯机票 "})
    assert app.goals.get(g2["goal_id"])["title"] == "盯机票" and app.goals.get(g2["goal_id"])["status"] == "active"
    assert app.goals.get(g2["goal_id"])["completed_at"] is None
    for bad in ({"goal_id": g["goal_id"], "status": "bogus"}, {"goal_id": g["goal_id"], "title": " "}):
        r = await w.req("goals.update", bad)
        assert r["error"]["code"] == "bad_request"
    assert (await w.req("goals.reorder", {"ids": ["goal_nope"]}))["error"]["code"] == "not_found"
    app.goals.update(g2["goal_id"], status="completed")
    t = (await call("tasks.list"))["tasks"][0]
    assert t["job_id"] == job["job_id"] and t["name"] == "日报" and t["last_run"] is None and t["next_run_at"] > 1e12
    fake_llm.push("日报内容")
    rid = (await call("tasks.run", {"job_id": job["job_id"]}))["run_id"]
    bm = await w.until(lambda f: f.get("event") == "bot_message" and f["payload"].get("source") == "task")  # 前面点子那轮的回复也发过 bot_message{origin:chat}
    assert bm["payload"]["session_id"] == "main" and bm["payload"]["title"] == app.persona.identity()["name"] and "日报内容" in bm["payload"]["preview"]
    assert bm["payload"]["job_id"] == job["job_id"] and bm["payload"]["run_id"] == rid and bm["payload"]["message_id"].startswith("msg_")
    await w.until(lambda f: f.get("event") == "tasks.updated" and f["payload"].get("change") == "run_finished")
    runs = (await call("tasks.runs", {"job_id": job["job_id"]}))["runs"]
    assert runs[0]["run_id"] == rid and runs[0]["status"] == "succeeded"
    assert all(s["kind"] != "task" for s in (await call("sessions.list"))["sessions"])  # 任务运行会话不进侧边栏（F02）
    assert runs[0]["job_id"] == job["job_id"] and runs[0]["session_id"] == "main" and runs[0]["message_id"] == bm["payload"]["message_id"]
    assert (await call("tasks.list"))["tasks"][0]["last_run"]["run_id"] == rid
    assert await call("tasks.delete", {"job_id": job["job_id"]}) == {}
    # artifacts
    art = app.artifacts.create("清单", "# 清单\n- a")
    al = (await call("artifacts.list"))["artifacts"]
    assert al[0]["artifact_id"] == art["artifact_id"] and al[0]["preview"].startswith("# 清单")
    assert (await call("artifacts.get", {"artifact_id": art["artifact_id"]}))["content"] == "# 清单\n- a"
    raw = await client.get(f"/v1/artifacts/{art['artifact_id']}/raw")
    assert raw.status == 401
    raw = await client.get(f"/v1/artifacts/{art['artifact_id']}/raw", headers={"Authorization": f"Bearer {tok['access_token']}"})
    assert raw.status == 200 and (await raw.text()) == "# 清单\n- a"
    # approvals：message.use 发送仍要审批，经网关决定。邮件渠道跟「发邮件」模块走（默认关）
    app.modules.set("mail_send", True)
    fake_llm.push(tool_call("message.use", action="send", to="a@b.com", subject="s", body="原文"))
    turn = asyncio.create_task(app.agent.run_turn("发邮件", session_id="main"))
    ap = await w.until(lambda f: f.get("event") == "approval.requested")
    pend = (await call("approvals.list"))["approvals"]
    assert pend[0]["approval_id"] == ap["payload"]["approval_id"] and pend[0]["tool"] == "message.use" and pend[0]["payment"] is False  # 旧名按别名记成现名
    from approval_helpers import decide_script, label_card, idle

    label_card(app, pend[0]["approval_id"])  # 点卡 = 一条消息，主模型那一轮调 approval.decide（M65）；之后模型重新调原来的工具
    decide_script(fake_llm, {"approval_id": pend[0]["approval_id"], "decision": "allow_once"}, after=[tool_call("message.use", action="send", to="a@b.com", subject="s", body="原文"), "发了"])
    await call("approval.decide", {"approval_id": pend[0]["approval_id"], "decision": "allow_once", "body": "改写"})
    await turn
    await idle(app)
    ob = app.db.one("SELECT body FROM outbox")
    assert ob is not None and ob["body"] == "改写"  # 测试环境没有邮箱配置，outbox 记录可能是 failed，但改写后的正文写入了
    # memory files
    await call("memory.files.put", {"name": "USER", "content": "# USER\n住上海"})
    assert (await call("memory.files.get", {"name": "USER"}))["content"] == "# USER\n住上海"
    r = await w.req("memory.files.get", {"name": "SECRETS"})
    assert r["error"]["code"] == "bad_request"
    # status / browser
    st = await call("core.status")
    assert st["core_id"] == "local" and st["role"] == "primary" and "chat" in st["models"] and isinstance(st["relay_ok"], bool)
    assert (await call("browser.sessions")) == {"sessions": []}
    r = await w.req("browser_task.stop", {"browser_task_id": "bt_1"})
    assert r["error"]["code"] == "not_found"
    r = await w.req("browser_task.set_files", {"browser_task_id": "bt_1", "file_ids": "upl_x"})
    assert r["error"]["code"] == "bad_request"  # file_ids 必须是数组
    r = await w.req("browser_task.set_files", {"browser_task_id": "bt_1", "file_ids": []})
    assert r["error"]["code"] == "not_found"


NOVNC = Path(__file__).resolve().parents[1] / "src" / "pam" / "browser" / "novnc" / "core" / "rfb.js"


@pytest.mark.skipif(not NOVNC.exists(), reason=f"noVNC 静态文件不在（{NOVNC}），跳过查看器页检查")
async def test_static_and_placeholders(client, app, tmp_path):
    r = await client.get("/")
    assert r.status == 200 and "pam web" in await r.text()
    r = await client.get("/some/spa/route")
    assert "pam web" in await r.text()
    from pam.browser.http import NOVNC_VER

    r = await client.get("/v1/browser/vnc?task=x")
    page = await r.text()
    # 页面里的 noVNC import 带内容指纹：脚本随 Core 升级一起换新，不会被 WebView 缓存成旧版（A7）
    assert r.status == 200 and "浏览器" in page and f"/v1/browser/novnc/{NOVNC_VER}/core/rfb.js" in page and "/v1/browser/novnc/core/" not in page
    assert len(NOVNC_VER) == 10
    r = await client.get(f"/v1/browser/novnc/{NOVNC_VER}/core/rfb.js")
    assert r.status == 200 and "export default class RFB" in await r.text() and "immutable" in r.headers["Cache-Control"]
    r = await client.get("/v1/browser/novnc/core/rfb.js")  # 不带指纹的老路径照常可用，但每次回源校验
    assert r.status == 200 and "export default class RFB" in await r.text() and r.headers["Cache-Control"] == "no-cache"
    assert (await client.get("/v1/browser/novnc/../../store/db.py")).status == 404
    assert (await client.get(f"/v1/browser/novnc/{NOVNC_VER}/../../store/db.py")).status == 404
    r = await client.get("/v1/health")
    assert (await r.json())["ok"] is True
    r = await client.get("/v1/nope")
    assert r.status == 404
    client.gw.web_dir = tmp_path / "missing"
    r = await client.get("/")
    assert r.status == 200 and "Familiar 界面还没准备好。请刷新页面，或重新安装 Familiar。" in await r.text()


def test_listen_hosts():
    check_host("127.0.0.1")
    check_host("100.101.102.103")
    for bad in ("0.0.0.0", "::", "localhost"):
        with pytest.raises(ValueError):
            check_host(bad)


async def test_missing_interface_address_is_skipped_not_fatal():
    """tailnet 地址不在本机网卡上（Tailscale 掉登录）：跳过并告警（回 None，动态局域网监听据此不记账），回环照常监听；
    端口被占仍然失败。成功时返回 TCPSite 本身——地址消失时 LanSites 要能停掉它。"""
    runner = web.AppRunner(web.Application())
    await runner.setup()
    try:
        with socket_on_free_port() as (occupied_port, _):
            assert await gw_mod._start_site(runner, "192.0.2.1", occupied_port + 1) is None  # TEST-NET-1，不会在任何网卡上
            with pytest.raises(OSError):
                await gw_mod._start_site(runner, "127.0.0.1", occupied_port)
        free_port = _free_port()
        site = await gw_mod._start_site(runner, "127.0.0.1", free_port)
        assert isinstance(site, web.TCPSite)
        await site.stop()
    finally:
        await runner.cleanup()


async def test_open_sites_records_only_the_hosts_actually_listening(app):
    """配置里写着、但这台机器网卡上没有的地址（tailnet 掉登录 / 换网后网卡没了）绑不上：_open_sites 把它剔除，
    并把实际在监听的那批挂到 app.gw_live_hosts；auth.roster 优先读它——照 cfg.gw_hosts 念的话，换网后名册里
    会永久留一条连不上的入口，手机挨个试到它必失败。"""
    from pam.base import lifecycle

    port = _free_port()
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1", "192.0.2.1"], port  # 192.0.2.1 = TEST-NET-1，不会在任何网卡上
    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    app.cfg.internet_url, app.cfg.cn_url = "", ""
    assert [r["url"] for r in app.auth.roster()] == [f"http://192.0.2.1:{port}"]  # 前提：还没起监听时照配置念，那条死地址在名册里
    runner = web.AppRunner(web.Application())
    await runner.setup()
    try:
        await gw_mod._open_sites(app, lifecycle.Ctx(runner=runner, hosts=("127.0.0.1", "192.0.2.1"), port=port))
        assert app.gw_live_hosts == ("127.0.0.1",)
        assert [r["url"] for r in app.auth.roster()] == [f"http://127.0.0.1:{port}"]  # 死地址不再出现在名册里
        assert "192.0.2.1" not in json.dumps(app.auth.roster(), ensure_ascii=False)
        # 只剩回环（这条死地址不是入口）：纯回环核的配对名册就是那条回环（FIX-BUILD-META；有别的入口时照旧剔掉它）
        assert [r["url"] for r in app.auth.pairing_roster()] == [f"http://127.0.0.1:{port}"]
        assert app.cfg.gw_hosts == ["127.0.0.1", "192.0.2.1"]  # 只改名册读的那份，配置本身不动
    finally:
        await runner.cleanup()


def _free_port() -> int:
    import socket
    with socket.socket() as probe_socket:
        probe_socket.bind(("127.0.0.1", 0))
        return probe_socket.getsockname()[1]


class socket_on_free_port:
    """占住 127.0.0.1 的一个端口，用来验证「端口被占」不会被当成「地址不在网卡上」吞掉。"""

    def __enter__(self):
        import socket
        self.listening_socket = socket.socket()
        self.listening_socket.bind(("127.0.0.1", 0))
        self.listening_socket.listen()
        return self.listening_socket.getsockname()[1], self.listening_socket

    def __exit__(self, *exc_info):
        self.listening_socket.close()


async def test_option_select_and_history_tools_presentations(client, app, fake_llm):
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    fake_llm.push(tool_call("memory.search", queries=["周末"]), tool_call("widget.options", prompt="选一个", options=["杭州", "苏州"]),
                  "都不错。")
    r = await w.req("chat.stream", {"text": "周末去哪"})
    await w.until(lambda f: f.get("event") == "delta.turn_done")
    pres = next(f for f in w.frames if f.get("event") == "delta.presentation")["payload"]
    assert pres["update"] is False and pres["state"] == {}
    opts = pres["data"]["options"]
    assert [o["option_id"] for o in opts] == [f"{pres['presentation_id']}:1", f"{pres['presentation_id']}:2"]
    # 刷新后：历史里工具调用和卡片都在
    h = (await w.req("chat.history", {}))["result"]["messages"]
    assert [m["role"] for m in h] == ["user", "assistant"]
    reply = h[-1]
    assert [t["name"] for t in reply["tools"]] == ["memory.search", "widget.options"]
    assert all(t["status"] == "ok" and t["summary"] for t in reply["tools"])
    assert reply["presentations"][0]["id"] == pres["presentation_id"] and reply["presentations"][0]["kind"] == "option"
    assert reply["presentations"][0]["state"] == {}
    # 选择（按 option_id）：状态持久化、发更新事件、把选项文字作为用户消息发进会话
    fake_llm.push("好，就苏州。")
    n0 = len(w.frames)
    sel = await w.req("chat.option.select", {"session_id": "main", "option_id": opts[1]["option_id"]})
    assert sel["ok"] and sel["result"]["text"] == "苏州" and sel["result"]["session_id"] == "main"
    assert sel["result"]["state"]["selectedIndex"] == 2 and sel["result"]["state"]["selectedOptionId"] == opts[1]["option_id"]
    upd = await w.until(lambda f: f.get("event") == "delta.presentation" and f["payload"].get("update"))
    assert upd["payload"]["presentation_id"] == pres["presentation_id"] and upd["payload"]["state"]["selectedText"] == "苏州"
    await w.until(lambda f: w.frames.index(f) >= n0 and f.get("event") == "delta.turn_done")
    h = (await w.req("chat.history", {}))["result"]["messages"]
    assert h[2]["role"] == "user" and h[2]["text"] == "苏州" and h[2]["message_id"] == sel["result"]["message_id"]
    assert h[1]["presentations"][0]["state"]["selectedText"] == "苏州"  # 刷新后选中状态还在
    # 再选：拒绝；按 presentation_id + index 的写法也支持；错 id → not_found
    again = await w.req("chat.option.select", {"presentation_id": pres["presentation_id"], "index": 1})
    assert again["error"]["code"] == "already_selected"
    miss = await w.req("chat.option.select", {"presentation_id": "wgt_000000000000", "index": 1})
    assert miss["error"]["code"] == "not_found"
    p2 = app.presentations.create("option", {"prompt": "", "options": [{"text": "A"}, {"text": "B"}]}, "main")
    fake_llm.push("A 好")
    r = await w.req("chat.option.select", {"presentation_id": p2["presentation_id"], "index": 1})
    assert r["ok"] and r["result"]["text"] == "A"


async def test_hello_epoch_change_and_seq_rollback_reset(client, app):
    tok = await login(client, app)
    for _ in range(3):
        app.bus.emit("feed.updated", {"change": "x"})
    cur = app.bus.last_seq()
    w, ok = await connect(client, tok["access_token"], last_seq=1)
    assert "reset" not in ok
    await w.until(lambda f: f.get("seq") == cur)  # 同 epoch：正常补推
    # 客户端记的 epoch 不同（数据重建过）：reset，不补推
    w2 = WS(await client.ws_connect("/v1/ws"))
    await w2.send({"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"], "node_id": "mac1", "platform": "macos", "last_seq": 1, "epoch": "ep_old"})
    ok2 = await w2.until(lambda f: f.get("type") == "hello_ok")
    assert ok2["reset"] is True and ok2["epoch"] == app.epoch
    # seq 回退（客户端 last_seq 比 Core 大）：reset，之后的新事件照常推
    w3, ok3 = await connect(client, tok["access_token"], last_seq=cur + 1000)
    assert ok3["reset"] is True
    before = app.bus.last_seq()  # 第一条连接上线会发 devices.updated（settings-devices），seq 已比 cur 大
    app.bus.emit("tasks.updated", {"change": "new"})
    f = await w3.until(lambda f: f.get("event") == "tasks.updated")
    assert f["seq"] == before + 1
    for ws in (w2, w3):
        assert not [x for x in ws.frames if x.get("type") == "event" and x["seq"] <= cur]
    h = await (await client.get("/v1/health")).json()
    assert h["epoch"] == app.epoch


def test_epoch_new_per_database(tmp_path, fake_llm):
    from pam.conf.config import load_config

    a = App(load_config(tmp_path / "a"), llm=fake_llm)
    a.init()
    e1 = a.epoch
    a.init()
    assert a.epoch == e1  # 幂等
    close_app(a)
    (tmp_path / "a" / "pam.db").unlink()  # 数据重建
    b = App(load_config(tmp_path / "a"), llm=fake_llm)
    b.init()
    assert b.epoch and b.epoch != e1
    close_app(b)


def test_tracking_preview_prioritizes_enabled_checklist(app):
    app.ws.write("HEARTBEAT.md", "- 看看快递到哪了\n- 明天的会\n")
    paused = app.tasks.create("核实文件名", "核实文件名", "daily@20:00")
    app.tasks.set_enabled(paused["job_id"], False)
    for title in ("跟进订单", "跟进接入状态"):
        task = app.tasks.create(title, title, "daily@10:00", created_by="assistant")
        assert app.tasks.finish_done(task["job_id"], "已办妥")
    tasks = app.tasks.visible()
    assert [t["state"] for t in tasks] == ["active", "paused", "done", "done"]
    assert tasks[0]["job_id"] == "heartbeat-check" and tasks[0]["checklist_count"] == 2


async def test_tasks_tracking_rpc(client, app, fake_llm, monkeypatch):
    """tasks-tracking：tasks.list 只给可见任务（内置作业不露、留意清单按清单显示），tasks.update 开关，
    tasks.runs 带 task 摘要与 attempt/scheduled_for，tasks.run 防重复，内置任务不能删，chat.history 带 task_title/run_id。"""
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])

    async def call(m, p=None):
        r = await w.req(m, p, timeout=10)
        assert r["ok"], (m, r.get("error"))
        return r["result"]

    app.ws.write("HEARTBEAT.md", "# 留意\n")
    a = app.tasks.create("早间新闻", "发三条新闻", "daily@08:00")
    b = app.tasks.create("周报", "写周报", "weekly@sun-20:00")
    ids = [t["job_id"] for t in (await call("tasks.list"))["tasks"]]
    assert set(ids) == {a["job_id"], b["job_id"]}  # 没有 Feed / 点子等内置作业，清单空时没有留意清单
    app.ws.write("HEARTBEAT.md", "- 看看快递到哪了\n- 明天的会\n")
    ts = (await call("tasks.list"))["tasks"]
    assert ts[-1]["is_heartbeat"] and ts[-1]["checklist_count"] == 2 and ts[0]["state"] == "active" and ts[0]["enabled"] is True
    # 暂停 / 恢复：暂停的排到启用的后面；恢复从现在重算
    paused = (await call("tasks.update", {"job_id": a["job_id"], "enabled": False}))["task"]
    assert paused["enabled"] is False and paused["state"] == "paused"
    assert [t["job_id"] for t in (await call("tasks.list"))["tasks"]] == [b["job_id"], "heartbeat-check", a["job_id"]]
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=1 WHERE job_id=?", (a["job_id"],))
    resumed = (await call("tasks.update", {"job_id": a["job_id"], "enabled": True}))["task"]
    assert resumed["enabled"] is True and resumed["next_run_at"] > 1e12
    assert (await w.req("tasks.update", {"job_id": a["job_id"], "enabled": "no"}))["error"]["code"] == "bad_request"
    assert (await w.req("tasks.update", {"job_id": "heartbeat-feed-refresh", "enabled": False}))["error"]["code"] == "not_found"
    # 立即运行 → chat.history 带任务字段；runs 带 task 摘要
    fake_llm.push("今天三条：……")
    rid = (await call("tasks.run", {"job_id": a["job_id"]}))["run_id"]
    await w.until(lambda f: f.get("event") == "tasks.updated" and f["payload"].get("change") == "run_finished")
    r = await call("tasks.runs", {"job_id": a["job_id"], "limit": 5})
    assert r["task"]["name"] == "早间新闻" and r["task"]["is_heartbeat"] is False
    assert r["runs"][0]["run_id"] == rid and r["runs"][0]["attempt"] == 1 and r["runs"][0]["scheduled_for"] is None
    msg = [m for m in (await call("chat.history"))["messages"] if m.get("task_id")][-1]
    assert msg["task_title"] == "早间新闻" and msg["run_id"] == rid
    assert (await call("tasks.runs", {"job_id": "heartbeat-check"}))["task"]["checklist"] == ["看看快递到哪了", "明天的会"]
    # 正在运行时再点 → busy
    with app.db.write() as c:
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,started_at) VALUES('run_x',?,'scheduled','running',2)", (b["job_id"],))
    assert (await w.req("tasks.run", {"job_id": b["job_id"]}))["error"]["code"] == "busy"
    assert [t for t in (await call("tasks.list"))["tasks"] if t["job_id"] == b["job_id"]][0]["state"] == "running"
    # 内置后台作业不能从界面触发（A3）
    assert (await w.req("tasks.run", {"job_id": "heartbeat-feed-refresh"}))["error"]["code"] == "not_found"
    # 跑完的一次性任务：不进列表，但结果消息仍能打开运行记录（A5）
    # 历史已创建的任务如今到期；不能用新建过期任务代替这个状态。
    with monkeypatch.context() as clock:
        clock.setattr("pam.tasking.tasks.now", lambda: 0)
        once = app.tasks.create("交房租", "提醒交房租", "runonce@2026-01-01T09:00")
    fake_llm.push("记得交房租")
    await run_task(app, once['job_id'], trigger='scheduled')
    assert once["job_id"] not in [t["job_id"] for t in (await call("tasks.list"))["tasks"]]
    r = await call("tasks.runs", {"job_id": once["job_id"]})
    assert r["task"]["state"] == "done" and r["task"]["enabled"] is False and len(r["runs"]) == 1 and r["grants"] == []
    assert (await w.req("tasks.run", {"job_id": once["job_id"]}))["error"]["code"] == "bad_request"  # 跑完的一次性任务不再运行
    # 两端几乎同时点「立即运行」：查重和插入在同一个写事务里，只跑一份
    assert app.tasks.claim_run(a['job_id'], "manual") and app.tasks.claim_run(a['job_id'], "manual") is None
    with app.db.write() as c:
        c.execute("UPDATE task_runs SET status='cancelled' WHERE job_id=? AND status='running'", (a["job_id"],))
    # 只对这个定时任务记下的放行 / 拒绝（C11）
    with app.db.write() as c:
        c.execute("INSERT INTO grants(grant_id,tool,effect,scope_kind,scope_value,lifetime,created_at,scope_type,scope_id)"
                  " VALUES('g1','message.use','allow','recipient','妈妈','durable',3,'schedule',?)", (a["job_id"],))
    assert [g["grant_id"] for g in (await call("tasks.runs", {"job_id": a["job_id"]}))["grants"]] == ["g1"]
    assert (await call("tasks.runs", {"job_id": "heartbeat-check"}))["task"]["name"] == "留意清单"  # 不用中英混写的内部名
    # 连续失败自动暂停带 paused_reason；用户恢复后清掉
    with app.db.write() as c:
        c.execute("UPDATE tasks SET enabled=0, paused_reason='failures' WHERE job_id=?", (a["job_id"],))
    assert [t for t in (await call("tasks.list"))["tasks"] if t["job_id"] == a["job_id"]][0]["paused_reason"] == "failures"
    assert (await call("tasks.update", {"job_id": a["job_id"], "enabled": True}))["task"]["paused_reason"] is None
    # 内置任务不能删；删除后 history 的 task_title 为 null，runs → not_found
    assert (await w.req("tasks.delete", {"job_id": "heartbeat-check"}))["error"]["code"] == "bad_request"
    await call("tasks.delete", {"job_id": a["job_id"]})
    assert (await w.req("tasks.delete", {"job_id": a["job_id"]}))["error"]["code"] == "not_found"
    assert (await w.req("tasks.runs", {"job_id": a["job_id"]}))["error"]["code"] == "not_found"
    assert [m for m in (await call("chat.history"))["messages"] if m.get("task_id") == a["job_id"]][-1]["task_title"] is None


async def test_public_entry_never_auto_login(client, app, tmp_path):
    """公网入口（CF-Connecting-IP 头 / internet_port）：auto_login 开着也要令牌；局域网照旧免登录；名册带上公网地址。"""
    app.cfg.gw_hosts, app.cfg.internet_url = ["127.0.0.1", "100.87.251.9", "10.10.11.198"], "https://familiar.example.com,https://familiar.edge.example:8443"
    pub = {"CF-Connecting-IP": "203.0.113.9"}
    assert (await (await client.get("/v1/health", headers=pub)).json())["auto_login"] is False
    assert (await (await client.get("/v1/health")).json())["auto_login"] is True
    r = await client.post("/v1/auth/login", json={"node_id": "phone", "platform": "android"}, headers=pub)
    assert r.status == 401  # 公网入口不免登录：没有口令这条路，只能拿加入链接 / 设备凭据
    tok = await (await client.post("/v1/auth/login", json={"node_id": "phone", "platform": "android"})).json()  # 局域网免登录
    assert [e["url"] for e in tok["roster"]] == ["http://10.10.11.198:18810", "http://100.87.251.9:18810", "https://familiar.example.com",
                                            "https://familiar.edge.example:8443"]
    assert [e["kind"] for e in tok["roster"]] == ["lan", "tailscale", "public", "public"]  # 名册 kind：监听地址按网段、公网入口 public
    r = await client.post("/v1/auth/refresh", json={"refresh_token": tok["refresh_token"], "node_id": "phone"}, headers=pub)
    assert r.status == 200  # 已登录的设备从公网续期
    tok = await r.json()
    _, ok = await connect(client, tok["access_token"], node_id="phone")
    assert ok["type"] == "hello_ok"
    (app.cfg.data_dir / "dist").mkdir(exist_ok=True)
    (app.cfg.data_dir / "dist" / "app-cn-debug.apk").write_bytes(b"apk")
    assert (await client.get("/v1/app/android.apk", headers=pub)).status == 200  # 安装包公网直接下
    assert (await client.get("/v1/ha/status", headers=pub)).status == 404
    # 公网来的新设备：没有口令这条捷径，只有加入链接（Noise）或已经拿到手的设备凭据
    assert (await client.post("/v1/auth/login", json={"node_id": "p2", "platform": "android"}, headers=pub)).status == 401
    assert not app.auth.device("p2")


async def test_six_digit_approval_routes_are_gone(client, app):
    """6 位跨设备确认整体物理删除：三条 HTTP 路由 404、旧 WS 方法 unknown_method、登录记录不再带 guard 字段；
    公网 /v1/health 仍告诉端上新设备要加入链接。"""
    app.cfg.internet_url = "https://familiar.example.com"
    pub = {"CF-Connecting-IP": "203.0.113.9"}
    tok = await (await client.post("/v1/auth/login", json={"node_id": "mac1", "platform": "macos"})).json()
    ws, _ = await connect(client, tok["access_token"], node_id="mac1")
    for path in ("/v1/auth/recover", "/v1/auth/login_request", "/v1/auth/login_poll"):
        r = await client.post(path, json={"node_id": "phone2", "platform": "android"}, headers=pub)
        assert r.status in (404, 405), (path, r.status)  # 路由已删：POST 落到静态兜底（405）或直接 404
    for method, params in (("login_requests.list", {}), ("login_requests.decide", {"request_id": "x", "allow": True, "code": "000000"}),
                           ("auth.guard.release", {}), ("auth.recovery.get", {}), ("auth.recovery.generate", {}),
                           ("auth.recovery.ack", {}), ("auth.passphrase.get", {}), ("auth.passphrase.set", {"passphrase": "xxxxxxxx"})):
        res = await ws.req(method, params)
        assert res["error"]["code"] == "unknown_method", (method, res)
    ev = (await ws.req("auth.events.list"))["result"]
    assert "guard" not in ev and isinstance(ev["events"], list) and ev["this_node_id"] == "mac1"
    assert (await (await client.get("/v1/health", headers=pub)).json())["new_device"] == "invite"
    assert "new_device" not in await (await client.get("/v1/health")).json()
    assert (await ws.req("auth.logout"))["ok"] is True  # 保留的四条会话 RPC 照旧
    await ws.ws.close()


async def test_network_mode_lan_only(client, app):
    """只局域网：公网入口一律 403 lan_only、公网连着的 WS 被断开；名册照样完整（D28：由 Core 拒绝公网连接，不删条目）；切回 public 恢复。"""
    app.cfg.gw_hosts, app.cfg.internet_url = ["127.0.0.1", "10.10.11.198"], "https://familiar.example.com"
    pub = {"CF-Connecting-IP": "203.0.113.9"}
    tok = await (await client.post("/v1/auth/login", json={"node_id": "mac1", "platform": "macos"})).json()
    lan_ws, _ = await connect(client, tok["access_token"], node_id="mac1")
    r = await client.post("/v1/auth/refresh", json={"refresh_token": tok["refresh_token"], "node_id": "mac1"}, headers=pub)
    tok = await r.json()
    pws = WS(await client.ws_connect("/v1/ws", headers=pub))
    await pws.send({"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"], "node_id": "mac1", "last_seq": 0})
    await pws.until(lambda f: f.get("type") == "hello_ok")
    assert (await pws.req("network.get"))["result"] == {"mode": "public", "public_available": True, "via_public": True}
    assert (await lan_ws.req("network.set", {"mode": "lan"}))["result"] == {"mode": "lan"}
    await pws.until(lambda f: f.get("type") == "error" and f["error"]["code"] == "lan_only")
    assert (await client.get("/v1/health", headers=pub)).status == 403
    assert (await client.post("/v1/auth/refresh", json={"refresh_token": tok["refresh_token"], "node_id": "mac1"}, headers=pub)).status == 403
    tok = await (await client.post("/v1/auth/refresh", json={"refresh_token": tok["refresh_token"], "node_id": "mac1"})).json()
    assert [e["url"] for e in tok["roster"]] == ["http://10.10.11.198:18810", "https://familiar.example.com"]
    assert (await lan_ws.req("network.set", {"mode": "x"}))["error"]["code"] == "bad_request"
    await lan_ws.req("network.set", {"mode": "public"})
    assert (await client.get("/v1/health", headers=pub)).status == 200


async def test_resumable_upload(client, app):
    """分块续传：begin → 两块 PUT（中间断一次：offset 错回 409 带正确 offset，status 查进度）→ 传满登记成附件，能下载、能进消息。"""
    tok = await (await client.post("/v1/auth/login", json={"node_id": "phone", "platform": "android"})).json()
    h = {"Authorization": "Bearer " + tok["access_token"]}
    data = bytes(range(256)) * 4096  # 1 MiB
    assert (await client.post("/v1/uploads", json={"name": "a.bin", "size": len(data)})).status == 401
    b = await (await client.post("/v1/uploads", json={"name": "../大文件.bin", "size": len(data)}, headers=h)).json()
    uid = b["upload_id"]
    r = await client.put(f"/v1/uploads/{uid}?offset=0", data=data[:600_000], headers=h)
    assert (await r.json())["offset"] == 600_000
    r = await client.put(f"/v1/uploads/{uid}?offset=0", data=data[:10], headers=h)
    assert r.status == 409 and (await r.json())["offset"] == 600_000
    assert (await (await client.get(f"/v1/uploads/{uid}", headers=h)).json())["offset"] == 600_000
    r = await client.put(f"/v1/uploads/{uid}?offset=600000", data=data[600_000:] + b"x", headers=h)
    assert r.status == 413  # 超出声明的大小：这块作废
    assert (await (await client.get(f"/v1/uploads/{uid}", headers=h)).json())["offset"] == 600_000
    done = await (await client.put(f"/v1/uploads/{uid}?offset=600000", data=data[600_000:], headers=h)).json()
    f = done["file"]
    assert f["size"] == len(data) and f["name"] == "_大文件.bin" and f["url"] == f"/v1/files/{f['file_id']}"
    assert await (await client.get(f["url"], headers=h)).read() == data
    import hashlib
    assert done["sha256"] == hashlib.sha256(data).hexdigest()
    # 最后一块写完、响应丢了：status 能查回同一个附件，重发最后一块也回同一个，不会多登记一份
    st = await (await client.get(f"/v1/uploads/{uid}", headers=h)).json()
    assert st["file"]["file_id"] == f["file_id"] and st["offset"] == len(data)
    again = await (await client.put(f"/v1/uploads/{uid}?offset=600000", data=data[600_000:], headers=h)).json()
    assert again["file"]["file_id"] == f["file_id"]
    assert app.db.one("SELECT COUNT(*) n FROM uploads WHERE name='_大文件.bin'")["n"] == 1
    assert app.uploads.resolve([f["file_id"]])[0]["size"] == len(data)
    assert (await client.post("/v1/uploads", json={"name": "x", "size": 5 * 1024 ** 3}, headers=h)).status == 413


async def test_resumable_upload_checksums(client, app):
    """内容校验：块带 X-Chunk-Sha256 对不上 → 422 chunk_corrupt，这块作废、offset 不变；开始时给的整文件 sha256 对不上 → 422 checksum_mismatch，从 0 重来；对得上才登记。"""
    import hashlib

    tok = await (await client.post("/v1/auth/login", json={"node_id": "phone", "platform": "android"})).json()
    h = {"Authorization": "Bearer " + tok["access_token"]}
    data = b"abcdefgh" * 1000
    assert (await client.post("/v1/uploads", json={"name": "c.bin", "size": len(data), "sha256": "xyz"}, headers=h)).status == 413
    uid = (await (await client.post("/v1/uploads", json={"name": "c.bin", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()},
                                     headers=h)).json())["upload_id"]
    good = {**h, "X-Chunk-Sha256": hashlib.sha256(data[:3000]).hexdigest()}
    r = await client.put(f"/v1/uploads/{uid}?offset=0", data=data[:2999] + b"Z", headers=good)
    assert r.status == 422 and (b := await r.json())["error"]["code"] == "chunk_corrupt" and b["offset"] == 0
    assert (await (await client.get(f"/v1/uploads/{uid}", headers=h)).json())["offset"] == 0
    assert (await (await client.put(f"/v1/uploads/{uid}?offset=0", data=data[:3000], headers=good)).json())["offset"] == 3000
    r = await client.put(f"/v1/uploads/{uid}?offset=3000", data=b"Q" + data[3001:], headers=h)  # 没带块摘要的坏块，到传满时被整文件摘要拦下
    assert r.status == 422 and (b := await r.json())["error"]["code"] == "checksum_mismatch" and b["offset"] == 0
    assert (await (await client.get(f"/v1/uploads/{uid}", headers=h)).json())["offset"] == 0
    assert app.db.one("SELECT COUNT(*) n FROM uploads WHERE name='c.bin'")["n"] == 0
    assert (await (await client.put(f"/v1/uploads/{uid}?offset=0", data=data[:3000], headers=h)).json())["offset"] == 3000
    app.uploads._digest.clear()  # 像 Core 重启过：按已收到的字节补算
    done = await (await client.put(f"/v1/uploads/{uid}?offset=3000", data=data[3000:], headers=h)).json()
    assert await (await client.get(done["file"]["url"], headers=h)).read() == data


async def test_resumable_upload_same_offset_concurrent(app):
    """同一会话同一 offset 两块同时到：只收先到的那块，后到的回 Mismatch（带已收到的字节数），文件里不多出一段。"""
    import asyncio

    from pam.ingest.uploads import Mismatch

    class Slow:
        def __init__(self, data):
            self.parts = [data[i:i + 100] for i in range(0, len(data), 100)]

        async def read_chunk(self, _n):
            await asyncio.sleep(0.001)
            return self.parts.pop(0) if self.parts else b""

    uid = app.uploads.begin("dup.bin", 1500)["upload_id"]
    r1, r2 = await asyncio.gather(app.uploads.append(uid, 0, Slow(b"a" * 1000)), app.uploads.append(uid, 0, Slow(b"b" * 1000)),
                                  return_exceptions=True)
    ok = [r for r in (r1, r2) if isinstance(r, dict)]
    bad = [r for r in (r1, r2) if isinstance(r, Mismatch)]
    assert len(ok) == 1 and len(bad) == 1 and bad[0].args[0] == 1000 and ok[0]["offset"] == 1000
    done = await app.uploads.append(uid, 1000, Slow(b"c" * 500))
    p = app.ws.path(app.uploads.get(done["file"]["file_id"])["path"])
    body = p.read_bytes()
    assert len(body) == 1500 and body[1000:] == b"c" * 500 and body[:1000] in (b"a" * 1000, b"b" * 1000)


async def test_resumable_upload_cancel(client, app):
    """上传中移除：begin → PUT 一块 → DELETE 删掉 .json/.part，再 PUT / GET / DELETE 都 404；没令牌 401；已传完的会话已不存在，DELETE 404 且附件不动。"""
    tok = await (await client.post("/v1/auth/login", json={"node_id": "phone", "platform": "android"})).json()
    h = {"Authorization": "Bearer " + tok["access_token"]}
    uid = (await (await client.post("/v1/uploads", json={"name": "big.bin", "size": 1000}, headers=h)).json())["upload_id"]
    assert (await (await client.put(f"/v1/uploads/{uid}?offset=0", data=b"x" * 400, headers=h)).json())["offset"] == 400
    d = app.cfg.data_dir / "upload-sessions"
    assert (d / f"{uid}.part").is_file() and (d / f"{uid}.json").is_file()
    assert (await client.delete(f"/v1/uploads/{uid}")).status == 401
    r = await client.delete(f"/v1/uploads/{uid}", headers=h)
    assert r.status == 200 and await r.json() == {"ok": True}
    assert not (d / f"{uid}.part").exists() and not (d / f"{uid}.json").exists()
    assert (await client.put(f"/v1/uploads/{uid}?offset=400", data=b"y" * 600, headers=h)).status == 404
    assert (await client.get(f"/v1/uploads/{uid}", headers=h)).status == 404
    assert (await client.delete(f"/v1/uploads/{uid}", headers=h)).status == 404
    assert (await client.delete("/v1/uploads/ups_x%2E%2E", headers=h)).status == 404
    uid2 = (await (await client.post("/v1/uploads", json={"name": "s.bin", "size": 3}, headers=h)).json())["upload_id"]
    f = (await (await client.put(f"/v1/uploads/{uid2}?offset=0", data=b"abc", headers=h)).json())["file"]
    assert (await client.delete(f"/v1/uploads/{uid2}", headers=h)).status == 404
    assert await (await client.get(f["url"], headers=h)).read() == b"abc"


async def test_uploads_cors_preflight_from_move_page(client, app):
    """P1（S-CORS-UPLOADS）换主机「搬数据」：页面开在 A 的源上（局域网 / tailnet 地址，或名册里的 edge1），
    暂存包要 POST /v1/uploads 传到 B（另一个 Core），再从 B 读回 /v1/files/{id}。
    旧口径 /v1/uploads、/v1/files 是 origins="entry"（只认 B 自己的名册入口）：A 页面上的预检直接被拒，
    浏览器里搬家整段走不通（FIX-WEB-HANDOFF 的 e2e 就卡在这一步）。现在走单独立的一档 origins="move"：
    判定仍是 trust.origin_ok 那一条线（本机 / 局域网 / tailnet / 配置里的入口名 / 壳内包页），**不开 `*`**、
    **不回 Access-Control-Allow-Credentials** —— 凭据在 Authorization 头里（trust.bearer），不吃 cookie，
    所以「跨源能读响应」只等于「页面读得到它自己那次带令牌请求的结果」。"""
    app.cfg.internet_url = "https://familiar.example.com,https://edge.example:8443"
    page = {"Origin": "http://192.168.1.5:8000", "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type"}
    r = await client.options("/v1/uploads", headers=page)
    assert r.status == 204, await r.text()
    assert r.headers["Access-Control-Allow-Origin"] == page["Origin"]  # 逐字回来源
    assert r.headers["Access-Control-Allow-Origin"] != "*"
    assert "Access-Control-Allow-Credentials" not in r.headers  # 跨源页面带不上本站 cookie：只放行读响应
    assert r.headers["Vary"] == "Origin" and r.headers["Access-Control-Max-Age"] == "600"
    # 预检要的方法和头都得覆盖：上传是 POST / PUT / GET（查进度）/ DELETE（上传中移除）
    assert {"POST", "PUT", "GET", "DELETE"} <= {m.strip() for m in r.headers["Access-Control-Allow-Methods"].split(",")}
    allow = {h.strip().lower() for h in r.headers["Access-Control-Allow-Headers"].split(",")}
    assert {"authorization", "content-type"} <= allow, r.headers["Access-Control-Allow-Headers"]
    assert {"x-chunk-sha256", "x-pam-bulk"} <= allow  # 分块摘要 / bulk 标记照旧
    # 续传那几条子路径（/v1/uploads/ups_x 的 PUT / GET / DELETE）同一档
    for method in ("PUT", "GET", "DELETE"):
        r = await client.options("/v1/uploads/ups_x", headers={**page, "Access-Control-Request-Method": method})
        assert r.status == 204 and r.headers["Access-Control-Allow-Origin"] == page["Origin"], method
    # 名册里的入口地址照旧放行（旧口径里正确的那一半没被改坏）
    roster_url = app.auth.roster()[0]["url"]
    r = await client.options("/v1/uploads", headers={**page, "Origin": roster_url})
    assert r.status == 204 and r.headers["Access-Control-Allow-Origin"] == roster_url
    # 真那一下：跨源上传整条走通（预检只是半步，页面得读得到 upload_id / offset / file.url）
    tok = await login(client, app, node_id="phone", platform="android")
    data = b"move-me" * 300
    h = {"Origin": page["Origin"], "Authorization": "Bearer " + tok["access_token"]}
    r = await client.post("/v1/uploads", json={"name": "搬过去.bin", "size": len(data)}, headers=h)
    assert r.status == 200 and r.headers["Access-Control-Allow-Origin"] == page["Origin"], await r.text()
    uid = (await r.json())["upload_id"]
    r = await client.put(f"/v1/uploads/{uid}?offset=0", data=data, headers=h)
    assert r.status == 200 and r.headers["Access-Control-Allow-Origin"] == page["Origin"]
    done = await r.json()
    assert done["offset"] == len(data) and done["file"]["url"] == f"/v1/files/{done['file']['file_id']}"
    r = await client.get(done["file"]["url"], headers=h)
    assert r.status == 200 and r.headers["Access-Control-Allow-Origin"] == page["Origin"]
    assert await r.read() == data  # 跨源读回附件：内容一字不差
    # 没令牌的跨源请求照样 401，响应带头只是让页面读得到状态码 / 错误码
    r = await client.post("/v1/uploads", json={"name": "a", "size": 1}, headers={"Origin": page["Origin"]})
    assert r.status == 401 and r.headers["Access-Control-Allow-Origin"] == page["Origin"]


async def test_files_cors_preflight_from_move_page(client, app):
    """搬家的另一半：页面在 A 上要从 B 读回附件（GET /v1/files/{id}，带 Authorization 和 Range，
    浏览器必发预检）。和上传同属 move 档；拒绝公网来源见 test_uploads_cors_rejects_public_origin。"""
    app.cfg.internet_url = "https://familiar.example.com"
    page = {"Origin": "http://192.168.1.5:8000", "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization,range"}
    r = await client.options("/v1/files/f1", headers=page)
    assert r.status == 204, await r.text()
    assert r.headers["Access-Control-Allow-Origin"] == page["Origin"]
    assert "Access-Control-Allow-Credentials" not in r.headers
    assert "GET" in r.headers["Access-Control-Allow-Methods"]
    allow = {h.strip().lower() for h in r.headers["Access-Control-Allow-Headers"].split(",")}
    assert {"authorization", "range", "if-range"} <= allow, r.headers["Access-Control-Allow-Headers"]
    # 真那一下：跨源读取真实附件（错误响应也要带头，页面才读得到 404 / 401）
    tok = await login(client, app, node_id="phone", platform="android")
    auth = {"Authorization": "Bearer " + tok["access_token"], "Origin": page["Origin"]}
    data = b"attachment-body"
    uid = (await (await client.post("/v1/uploads", json={"name": "f.bin", "size": len(data)}, headers=auth)).json())["upload_id"]
    fid = (await (await client.put(f"/v1/uploads/{uid}?offset=0", data=data, headers=auth)).json())["file"]["file_id"]
    r = await client.get(f"/v1/files/{fid}", headers=auth)
    assert r.status == 200 and r.headers["Access-Control-Allow-Origin"] == page["Origin"]
    assert await r.read() == data
    r = await client.get("/v1/files/file_nope", headers=auth)
    assert r.status == 404 and r.headers["Access-Control-Allow-Origin"] == page["Origin"]
    r = await client.get(f"/v1/files/{fid}", headers={"Origin": page["Origin"]})
    assert r.status == 401 and r.headers["Access-Control-Allow-Origin"] == page["Origin"]  # 没令牌还是 401


async def test_uploads_cors_rejects_public_origin(client, app):
    """拒绝路径没被改坏：公网上的任意网页预检 403 且一个 CORS 头都不带；普通请求由 _admit 403 bad_origin；
    不带 Origin 的 OPTIONS 不是预检；不透明来源（Origin: null）、公网 IP 字面量、非 http(s) 的扩展页都不放行。"""
    app.cfg.internet_url = "https://familiar.example.com"
    tok = await login(client, app, node_id="phone", platform="android")
    auth = {"Authorization": "Bearer " + tok["access_token"]}
    bad = {"Origin": "https://evil.example", "Access-Control-Request-Method": "POST",
           "Access-Control-Request-Headers": "authorization,content-type"}
    for path in ("/v1/uploads", "/v1/uploads/ups_x", "/v1/files/f1"):
        r = await client.options(path, headers=bad)
        assert r.status == 403, path
        assert "Access-Control-Allow-Origin" not in r.headers, path
        assert "Access-Control-Allow-Methods" not in r.headers and "Access-Control-Allow-Headers" not in r.headers, path
        assert "Access-Control-Max-Age" not in r.headers, path
    r = await client.post("/v1/uploads", json={"name": "a", "size": 1}, headers={**auth, "Origin": "https://evil.example"})
    assert r.status == 403 and (await r.json())["error"]["code"] == "bad_origin"
    assert "Access-Control-Allow-Origin" not in r.headers
    r = await client.get("/v1/files/f1", headers={**auth, "Origin": "https://evil.example"})
    assert r.status == 403 and "Access-Control-Allow-Origin" not in r.headers
    r = await client.options("/v1/uploads", headers={"Access-Control-Request-Method": "POST"})  # 不带 Origin 不是预检
    assert r.status == 403 and "Access-Control-Allow-Origin" not in r.headers
    for origin in ("null", "http://8.8.8.8:8000", "chrome-extension://abcdefghijkl"):
        r = await client.options("/v1/uploads", headers={**bad, "Origin": origin})
        assert r.status == 403 and "Access-Control-Allow-Origin" not in r.headers, origin


async def test_login_cors_preflight_from_admitted_page(client, app):
    """P1：浏览器里「贴地址接上另一台机器」——页面还开在原来那台 Familiar 上（局域网地址），
    要能预检新主机的 /v1/auth/login。修前 OPTIONS /v1/auth/login 直接 405（Allow: GET,HEAD,POST），
    浏览器判预检失败，页面只看到 fetch 抛错（「没能切到新主机…出了点问题，再试一次」）。"""
    page = {"Origin": "http://192.168.1.5:8000", "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type"}
    r = await client.options("/v1/auth/login", headers=page)
    assert r.status == 204, await r.text()
    assert r.headers["Access-Control-Allow-Origin"] == page["Origin"]
    assert "POST" in r.headers["Access-Control-Allow-Methods"]
    assert "Content-Type" in r.headers["Access-Control-Allow-Headers"]
    assert r.headers["Vary"] == "Origin"
    assert "Access-Control-Allow-Credentials" not in r.headers  # 跨源页面带不上本站 cookie：只放行读响应
    assert "Access-Control-Allow-Origin" != "*"
    # 真正那一下 POST 也要带头：成功能读到令牌，失败也得读得到状态码 / 错误码
    was = app.cfg.auto_login
    app.cfg.auto_login = True
    try:
        r = await client.post("/v1/auth/login", json={"node_id": "mac2", "platform": "web"},
                              headers={"Origin": page["Origin"]})
        assert r.status == 200 and r.headers["Access-Control-Allow-Origin"] == page["Origin"]
        assert (await r.json())["access_token"]
    finally:
        app.cfg.auto_login = was
    # 加入 / 会话续期的另外两条走同一套规则（名册入口的页面也一样放行）
    for path in ("/v1/auth/device", "/v1/auth/refresh"):
        r = await client.options(path, headers=page)
        assert r.status == 204 and r.headers["Access-Control-Allow-Origin"] == page["Origin"]
    roster_url = app.auth.roster()[0]["url"]
    r = await client.options("/v1/auth/login", headers={**page, "Origin": roster_url})
    assert r.status == 204 and r.headers["Access-Control-Allow-Origin"] == roster_url


async def test_login_cors_rejects_unknown_origin(client, app):
    """拒绝路径没被改坏：公网上的任意网页预检 403 且不带任何 CORS 头，普通请求由 _admit 403 bad_origin；
    不带 Origin 的 OPTIONS 不是预检，不放行。"""
    bad = {"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"}
    r = await client.options("/v1/auth/login", headers=bad)
    assert r.status == 403 and "Access-Control-Allow-Origin" not in r.headers
    r = await client.post("/v1/auth/login", json={"node_id": "x", "platform": "web"},
                          headers={"Origin": "https://evil.example"})
    assert r.status == 403 and (await r.json())["error"]["code"] == "bad_origin"
    assert "Access-Control-Allow-Origin" not in r.headers
    r = await client.options("/v1/auth/login", headers={"Access-Control-Request-Method": "POST"})
    assert r.status == 403 and "Access-Control-Allow-Origin" not in r.headers


async def test_cors_tiers_entry_still_roster_only_and_unknown_fails_closed(client, app, monkeypatch):
    """真源从「origins 写死一个 if」收成 ORIGIN_TIERS 登记表之后：
    ① /v1/uploads、/v1/files 换到 move 档（局域网页面能跨源上传，见 test_uploads_cors_preflight_from_move_page）——
       这条**语义确实变了**，旧断言 `OPTIONS /v1/uploads/ups_x`（局域网来源 → 403）钉住的正是要修的那个 bug：
       搬家时页面在 A 上、上传打到 B，B 的名册里永远不会出现 A 的源，旧口径等于把功能锁死；
    ② 「只认名册入口」那一档本身没被带松：entry 档还是只认名册，局域网页面照样 403；
    ③ 档位名写错（拼错 / 新增档位忘了登记）一律不放行，不会兜底落回更宽的那一档。"""
    from pam.entry import gateway_edge as ge

    app.cfg.internet_url = "https://familiar.example.com,https://edge.example:8443"
    lan = {"Origin": "http://192.168.1.5:8000", "Access-Control-Request-Method": "GET"}
    roster_url = app.auth.roster()[0]["url"]
    probe = (
        ge.CorsRule(("/v1/__probe_entry",), "GET, OPTIONS", "Authorization", "entry"),
        ge.CorsRule(("/v1/__probe_typo",), "GET, OPTIONS", "Authorization", "admit"),  # 故意漏写 d
    )
    monkeypatch.setattr(ge, "CORS_RULES", ge.CORS_RULES + probe)
    # ① move 档：局域网页面 / 名册入口都放行
    for origin in (lan["Origin"], roster_url, "https://edge.example:8443"):
        r = await client.options("/v1/uploads/ups_x", headers={**lan, "Origin": origin})
        assert r.status == 204 and r.headers["Access-Control-Allow-Origin"] == origin, origin
        assert "Access-Control-Allow-Credentials" not in r.headers
    # ② entry 档：只认名册入口，局域网页面不放行（这一档的语义一个字没变）
    r = await client.options("/v1/__probe_entry", headers=lan)
    assert r.status == 403 and "Access-Control-Allow-Origin" not in r.headers
    r = await client.options("/v1/__probe_entry", headers={**lan, "Origin": roster_url})
    assert r.status == 204 and r.headers["Access-Control-Allow-Origin"] == roster_url
    # ③ 档位名没登记：fail closed（名册入口也不放行），不悄悄退回 admitted
    r = await client.options("/v1/__probe_typo", headers={**lan, "Origin": roster_url})
    assert r.status == 403 and "Access-Control-Allow-Origin" not in r.headers
    # 跨域仍然只开这几条路径：别的路径不给头
    r = await client.get("/v1/diaries", headers={**lan, "Origin": roster_url})
    assert "Access-Control-Allow-Origin" not in r.headers


async def test_health_cors_preflight_from_admitted_page(client, app):
    """P1-b：浏览器里「贴地址接上另一台机器」，接上之前要先能读新主机的 /v1/health 判「那台机器是不是 Familiar」。
    以前 /v1/health 不在 CORS_RULES 里，页面只有 no-cors 降级探路（不透明响应，判不出是谁）；修后 GET + 预检都认，
    来源仍按准入那一套（本机 / 局域网 / tailnet / 配置里的入口），**不开 `*`**、**不回 Allow-Credentials**，
    且跨源读到的字段不多于匿名 curl（entry_parts.HEALTH_PUBLIC_KEYS）。"""
    from pam.entry.entry_parts import HEALTH_PUBLIC_KEYS

    page = {"Origin": "http://192.168.1.5:8000", "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization"}
    r = await client.options("/v1/health", headers=page)
    assert r.status == 204, await r.text()
    assert r.headers["Access-Control-Allow-Origin"] == page["Origin"]  # 逐字回来源
    assert "GET" in r.headers["Access-Control-Allow-Methods"]
    assert "Access-Control-Allow-Credentials" not in r.headers
    assert "Access-Control-Allow-Origin" != "*"
    assert r.headers["Vary"] == "Origin"
    # 真那一下 GET 也带头，页面才读得到 body；**跨源不多给字段**：同一台机器、同一份身份下，带 Origin 读到的键集
    # 和不带 Origin（curl 那种）完全一致（值里有活计数器，不比数值）—— CORS 只是让浏览器肯把已经算好的响应交出来，
    # 不改响应内容。
    r = await client.get("/v1/health", headers={"Origin": page["Origin"]})
    assert r.status == 200 and r.headers["Access-Control-Allow-Origin"] == page["Origin"]
    cross = await r.json()
    same = await (await client.get("/v1/health")).json()
    assert set(cross) == set(same), f"跨源多给了键：{sorted(set(cross) ^ set(same))}"  # 值有活计数器，只比键集
    assert cross["ok"] is True and cross["core_id"]
    # 「只回状态与最少信息」的口径锁在 entry_parts.HEALTH_PUBLIC_KEYS：名册 / 配置警告 / 磁盘 / 依赖 / 调度器心跳 /
    # 事件循环与库锁度量都不在公开名单里（这些键只在带令牌或本机回环时才出）。
    for secret in ("roster", "config_warnings", "disk", "deps", "loop_lag_count", "db_lock_wait_count", "limits", "started_at"):
        assert secret not in HEALTH_PUBLIC_KEYS, f"{secret} 不该在不带令牌的跨源响应里"
    # 名册里的入口地址一样放行（同 auth 那三条的口径）
    roster_url = app.auth.roster()[0]["url"]
    r = await client.options("/v1/health", headers={**page, "Origin": roster_url})
    assert r.status == 204 and r.headers["Access-Control-Allow-Origin"] == roster_url


async def test_health_cors_rejects_unknown_origin(client, app):
    """拒绝路径没被改坏：公网上的任意网页预检 403 且不带任何 CORS 头，普通请求由 _admit 403 bad_origin；
    不透明来源（沙箱 iframe 的 Origin: null）admit 认，但跨源读响应照样不放行（否则 ACAO: null 等于 `*`）；
    不带 Origin 的 OPTIONS 不是预检，不放行。"""
    bad = {"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"}
    r = await client.options("/v1/health", headers=bad)
    assert r.status == 403 and "Access-Control-Allow-Origin" not in r.headers
    r = await client.get("/v1/health", headers={"Origin": "https://evil.example"})
    assert r.status == 403 and (await r.json())["error"]["code"] == "bad_origin"
    assert "Access-Control-Allow-Origin" not in r.headers
    r = await client.options("/v1/health", headers={"Origin": "null", "Access-Control-Request-Method": "GET"})
    assert r.status == 403 and "Access-Control-Allow-Origin" not in r.headers
    r = await client.get("/v1/health", headers={"Origin": "null"})  # admit 放行（不是认证路径），但没有 ACAO，页面读不到
    assert r.status == 200 and "Access-Control-Allow-Origin" not in r.headers
    r = await client.options("/v1/health", headers={"Access-Control-Request-Method": "GET"})
    assert r.status == 403 and "Access-Control-Allow-Origin" not in r.headers


async def test_noise_ws_end_to_end(client, app):
    """/v1/noise：登录拿 core_pub → Noise_XX 握手（钉公钥，msg3 带 hello）→ hello_ok → RPC；明文帧被拒；公钥不对不发 msg3。"""
    import base64

    from pam.identity.noise import Handshake, NoiseChannel, NoiseError

    tok = await (await client.post("/v1/auth/login", json={"node_id": "phone", "platform": "android"})).json()
    pin = base64.urlsafe_b64decode(tok["core_pub"] + "==")
    assert pin == app.keys.noise_pub and len(tok["host_id"]) == 16

    class T:
        def __init__(self, ws):
            self.ws = ws

        async def recv(self):
            m = await self.ws.receive()
            return m.data if m.type.name == "BINARY" else None

        async def send(self, b):
            await self.ws.send_bytes(b)

        async def close(self, code=1000):
            await self.ws.close(code=code)

    async def open_noise(want_pin):
        t = T(await client.ws_connect("/v1/noise"))
        hs = Handshake(True, bytes(range(32)))
        await t.send(hs.write())
        info = json.loads(hs.read(await t.recv()))
        if hs.rs != want_pin:
            await t.close()
            raise NoiseError("pin mismatch")
        await t.send(hs.write(json.dumps({"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"], "node_id": "phone", "last_seq": 0}).encode()))
        tx, rx = hs.split()
        return NoiseChannel(t, tx, rx, hs.rs), info

    ch, info = await open_noise(pin)
    assert info["host_id"] == app.keys.host_id
    kind, ok = await ch.recv()
    assert json.loads(ok)["type"] == "hello_ok"
    await ch.send_text(json.dumps({"type": "req", "id": "r1", "method": "core.status", "params": {}}))
    while True:
        f = json.loads((await ch.recv())[1])
        if f.get("id") == "r1":
            break
    assert f["ok"] and f["result"]["core_id"] == app.cfg.core_id
    with pytest.raises(NoiseError):
        await open_noise(b"\x00" * 32)
    raw = await client.ws_connect("/v1/noise")  # 明文 hello 直接发到 Noise 端点：不进会话
    await raw.send_str(json.dumps({"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"]}))
    m = await raw.receive()
    assert m.type.name in ("CLOSE", "CLOSED", "CLOSING")


async def test_http_over_noise_tunnel(client, app):
    """Noise 通道里的 HTTP：上传附件（multipart，分 BODY 块）→ 下载（Range 206）→ 两条流并发 → 禁走的地址 RESET → 对端 RESET 取消。"""
    import base64
    import struct

    from pam.identity.noise import Handshake, NoiseChannel

    app.cfg.gw_port = client.server.port  # 隧道转给本机 127.0.0.1:<网关端口>
    tok = await (await client.post("/v1/auth/login", json={"node_id": "phone", "platform": "android"})).json()
    ws = await client.ws_connect("/v1/noise")

    class T:
        async def recv(self):
            m = await ws.receive()
            return m.data if m.type.name == "BINARY" else None

        async def send(self, b):
            await ws.send_bytes(b)

        async def close(self, code=1000):
            await ws.close(code=code)

    t = T()
    hs = Handshake(True, bytes(range(32)))
    await t.send(hs.write())
    hs.read(await t.recv())
    assert hs.rs == base64.urlsafe_b64decode(tok["core_pub"] + "==")
    await t.send(hs.write(json.dumps({"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"], "node_id": "phone", "last_seq": 0}).encode()))
    tx, rx = hs.split()
    ch = NoiseChannel(t, tx, rx, hs.rs)
    assert json.loads((await ch.recv())[1])["type"] == "hello_ok"
    auth = ["Authorization", "Bearer " + tok["access_token"]]

    async def req(sid, method, path, headers=(), body=None):
        await ch.send_stream(struct.pack(">IB", sid, 1) + json.dumps({"method": method, "path": path, "headers": [auth, *headers], "body": body is not None}).encode())
        if body is not None:
            for i in range(0, len(body), 30000):
                await ch.send_stream(struct.pack(">IB", sid, 2) + body[i:i + 30000])
            await ch.send_stream(struct.pack(">IB", sid, 3))

    async def collect(sids):
        out = {s: {"body": b""} for s in sids}
        while any("fin" not in v and "reset" not in v for v in out.values()):
            kind, data = await ch.recv()
            if kind != "stream":
                continue
            sid, k = struct.unpack(">IB", data[:5])
            v, p = out[sid], data[5:]
            if k == 4:
                v.update(json.loads(p))
            elif k == 5:
                v["body"] += p
            elif k == 6:
                v["fin"] = True
            elif k == 7:
                v["reset"] = json.loads(p)
        return out

    payload = bytes(range(256)) * 1000  # 256 KB，分多块
    js = [["Content-Type", "application/json"]]
    await req(1, "POST", "/v1/uploads", js, json.dumps({"name": "t.bin", "size": len(payload)}).encode())
    begin = (await collect([1]))[1]
    assert begin["status"] == 200, begin
    await req(21, "PUT", f"/v1/uploads/{json.loads(begin['body'])['upload_id']}?offset=0", [["Content-Type", "application/octet-stream"]], payload)
    up = (await collect([21]))[21]
    assert up["status"] == 200, up
    url = json.loads(up["body"])["file"]["url"]
    await req(3, "GET", url, [["Range", "bytes=1000-"]])
    got = await collect([3])
    assert got[3]["status"] == 206 and got[3]["body"] == payload[1000:]
    assert got[3]["length"] == len(payload) - 1000  # 回应头帧带长度（M54），头里不再转 content-length
    assert not [k for k, _ in got[3]["headers"] if k.lower() == "content-length"]
    await req(7, "GET", "/v1/auth/login")  # 登录、实时通道不走隧道
    await req(9, "GET", "/etc/passwd")
    await req(13, "GET", "/v1/health")  # 选路探测：Core 拒（端上按下发的 tunnel.deny 本来就不会发进来）
    bad = await collect([7, 9, 13])
    assert all(bad[i]["reset"]["code"] == "refused_stream" for i in (7, 9, 13))
    await req(11, "GET", "/v1/files/none", [])
    await ch.send_stream(struct.pack(">IB", 11, 7) + b"{}")  # 对端取消：不炸，通道照常可用
    await ch.send_text(json.dumps({"type": "req", "id": "r1", "method": "core.status", "params": {}}))
    while True:
        kind, data = await ch.recv()
        if kind == "text" and json.loads(data).get("id") == "r1":
            break
    await ws.close()


async def test_http_over_noise_flow_control(client, app):
    """REQ 带 flow:true：Core 发够一个窗口（1 MB）就停，收到 ACK 再接着发；不带 flow 的照旧一口气发完。"""
    import base64
    import struct

    from pam.identity.noise import Handshake, NoiseChannel
    from pam.mesh.tunnel import WINDOW

    app.cfg.gw_port = client.server.port
    tok = await (await client.post("/v1/auth/login", json={"node_id": "phone", "platform": "android"})).json()
    h = {"Authorization": "Bearer " + tok["access_token"]}
    data = os.urandom(3 * WINDOW)
    begun = await (await client.post("/v1/uploads", json={"name": "flow.bin", "size": len(data)}, headers=h)).json()
    for i in range(0, len(data), 1 << 20):  # 一块 ≤16 MB，这里 1 MB 一块
        r = await client.put(f"/v1/uploads/{begun['upload_id']}?offset={i}", data=data[i:i + (1 << 20)], headers=h)
        assert r.status == 200
    fid = (await r.json())["file"]["file_id"]
    ws = await client.ws_connect("/v1/noise")

    class T:
        async def recv(self):
            m = await ws.receive()
            return m.data if m.type.name == "BINARY" else None

        async def send(self, b):
            await ws.send_bytes(b)

        async def close(self, code=1000):
            await ws.close(code=code)

    t = T()
    hs = Handshake(True, bytes(range(32)))
    await t.send(hs.write())
    hs.read(await t.recv())
    assert hs.rs == base64.urlsafe_b64decode(tok["core_pub"] + "==")
    await t.send(hs.write(json.dumps({"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"], "node_id": "phone", "last_seq": 0}).encode()))
    tx, rx = hs.split()
    ch = NoiseChannel(t, tx, rx, hs.rs)
    await ch.recv()  # hello_ok
    await ch.send_stream(struct.pack(">IB", 1, 1) + json.dumps({"method": "GET", "path": f"/v1/files/{fid}", "headers": [["Authorization", h["Authorization"]]], "body": False, "flow": True}).encode())
    got = bytearray()

    async def drain(timeout):
        while True:
            try:
                kind, f = await asyncio.wait_for(ch.recv(), timeout)
            except asyncio.TimeoutError:
                return False
            if kind != "stream":
                continue
            k = f[4]
            if k == 5:
                got.extend(f[5:])
            elif k == 6:
                return True

    assert not await drain(1.0)  # 窗口用完就停
    assert len(got) <= WINDOW
    while True:
        await ch.send_stream(struct.pack(">IBI", 1, 8, len(got)))
        before = len(got)
        if await drain(1.0):
            break
        assert len(got) > before
    assert bytes(got) == data
    await ws.close()


async def test_ws_over_noise_tunnel(client, app):
    """Noise 隧道里的 WS 流（只连着中继的端看云电脑画面）：websockify 经隧道收发二进制、分块拼回整条消息、端 END 关闭；
    没有画面时回网关的 409；不在 WS_PATHS 的地址 RESET。"""
    import base64
    import struct

    from pam.browser import manager as bm
    from pam.identity.noise import Handshake, NoiseChannel

    app.cfg.gw_port = client.server.port
    up_app = web.Application()  # 假 websockify：回声，二进制原样回、文本加前缀

    async def echo(req):
        w = web.WebSocketResponse(protocols=("binary",))
        await w.prepare(req)
        async for m in w:
            if m.type == aiohttp.WSMsgType.BINARY:
                await w.send_bytes(m.data)
            elif m.type == aiohttp.WSMsgType.TEXT:
                await w.send_str("echo:" + m.data)
        return w
    up_app.router.add_get("/", echo)
    up = TestServer(up_app)
    await up.start_server()
    mgr = bm.get_manager(app)
    live = {"on": True}
    mgr.attach = lambda tid: {"available": live["on"], "reason": "没有画面", "upstream": f"ws://127.0.0.1:{up.port}/"}

    tok = await (await client.post("/v1/auth/login", json={"node_id": "phone", "platform": "android"})).json()
    ws = await client.ws_connect("/v1/noise")

    class T:
        async def recv(self):
            m = await ws.receive()
            return m.data if m.type.name == "BINARY" else None

        async def send(self, b):
            await ws.send_bytes(b)

        async def close(self, code=1000):
            await ws.close(code=code)

    t = T()
    hs = Handshake(True, bytes(range(32)))
    await t.send(hs.write())
    hs.read(await t.recv())
    await t.send(hs.write(json.dumps({"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"], "node_id": "phone", "last_seq": 0}).encode()))
    tx, rx = hs.split()
    ch = NoiseChannel(t, tx, rx, hs.rs)
    await ch.recv()  # hello_ok

    async def frame(sid, timeout=5):
        while True:
            kind, f = await asyncio.wait_for(ch.recv(), timeout)
            if kind == "stream" and struct.unpack(">I", f[:4])[0] == sid:
                return f[4], f[5:]

    async def open_ws(sid, path):
        await ch.send_stream(struct.pack(">IB", sid, 1) + json.dumps({"method": "GET", "path": path, "headers": [], "body": True, "flow": True,
                                                                       "ws": True, "protocols": ["binary"]}).encode())

    def path_of(task: str) -> str:  # 不要在整条地址上 replace("t1", "t2")：随机令牌里碰巧有 "t1" 就连令牌一起改坏，网关回 401 而不是 409（整批并发下偶发的根因）
        return f"/v1/browser/websockify?task={task}&access_token={tok['access_token']}"

    await open_ws(1, path_of("t1"))
    k, p = await frame(1)
    assert k == 4 and json.loads(p) == {"status": 101, "headers": [["Sec-WebSocket-Protocol", "binary"]]}
    big = os.urandom(150_000)  # 端发一条大消息，分三块 BODY；回来的 DATA 也是分块的
    parts = [big[:60000], big[60000:120000], big[120000:]]
    for i, part in enumerate(parts):
        await ch.send_stream(struct.pack(">IBB", 1, 2, 0x02 | (0x80 if i == 2 else 0)) + part)
    got = bytearray()
    while True:
        k, p = await frame(1)
        assert k == 5
        got += p[1:]
        await ch.send_stream(struct.pack(">IBI", 1, 8, len(p)))
        if p[0] & 0x80:
            break
    assert bytes(got) == big
    await ch.send_stream(struct.pack(">IBB", 1, 2, 0x81) + b"hi")
    k, p = await frame(1)
    assert k == 5 and p == bytes([0x81]) + b"echo:hi"
    await ch.send_stream(struct.pack(">IB", 1, 3))  # 端关闭
    k, _ = await frame(1)
    assert k == 6

    live["on"] = False  # 没有画面：网关回 409，原样告诉端
    await open_ws(3, path_of("t2"))
    k, p = await frame(3)
    assert k == 4 and json.loads(p)["status"] == 409
    assert (await frame(3))[0] == 6
    live["on"] = True
    await open_ws(5, f"/v1/browser/websockify?task=t1")  # 没带令牌：401
    k, p = await frame(5)
    assert k == 4 and json.loads(p)["status"] == 401
    await frame(5)
    await ws.close()
    await up.close()


async def test_missing_asset_is_404_not_index(client, app):
    """重建后旧懒加载 chunk 不存在：/assets/* 回 404（不能回 index.html，否则动态 import 拿到 HTML 整页崩），其他路由照旧 SPA 回退"""
    assets = client.gw.web_dir / "assets"
    assets.mkdir()
    (assets / "app-abc123.js").write_text("export const x = 1")
    r = await client.get("/assets/app-abc123.js")
    assert r.status == 200 and "export const x" in await r.text()
    r = await client.get("/assets/Settings-old999.js")
    assert r.status == 404 and "pam web" not in await r.text()
    for p in ("/en/assets/Settings-old999.js", "/sw-old.js", "/assets/index-old.css"):  # 前缀目录下的 assets、根下的脚本/样式同样 404
        r = await client.get(p)
        assert r.status == 404, p
    r = await client.get("/settings")
    assert r.status == 200 and "pam web" in await r.text()


async def test_well_known_assetlinks_served_as_json(client, app):
    """web/public/.well-known/assetlinks.json 随 dist 托管：Android App Links 校验要拿到 application/json，不能落到 SPA 的 index.html"""
    wk = client.gw.web_dir / ".well-known"
    wk.mkdir()
    (wk / "assetlinks.json").write_text('[{"relation":["delegate_permission/common.handle_all_urls"]}]')
    r = await client.get("/.well-known/assetlinks.json")
    assert r.status == 200 and r.headers["Content-Type"] == "application/json"
    assert (await r.json())[0]["relation"] == ["delegate_permission/common.handle_all_urls"]


async def test_devices_list_marks_behind(client, app):
    """devices.list 的 behind / latest_version：比 dist 清单里同一平台的最新 build 旧就标出来；没有清单、没报 build、别的平台都不比；换版后重读。"""
    from pam.datalife import app_latest
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    hello = {"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"], "node_id": "mac1", "platform": "macos", "last_seq": 0, "build": "454426"}
    w2 = WS(await client.ws_connect("/v1/ws"))
    await w2.send(hello)
    assert (await w2.until(lambda f: f.get("type") in ("hello_ok", "error")))["type"] == "hello_ok"
    mac = lambda r: {x["node_id"]: x for x in r["result"]["devices"]}["mac1"]  # noqa: E731
    d = mac(await w.req("devices.list"))
    assert (d["behind"], d["latest_version"]) == (None, None)  # 没有清单：不比
    dist = app.cfg.data_dir / "dist"
    dist.mkdir()
    m = {"macos-zh": {"version": "0.3.9.60+454513", "build": 454513, "file": "macos-zh.zip"},
         "macos-en": {"version": "0.3.9.59+454474", "build": 454474, "file": "macos-en.zip"},
         "android-cn": {"version": "0.3.9.58+454426", "build": 454426, "file": "android-cn.apk"}}
    (dist / "ota-manifest.json").write_text(json.dumps(m))
    d = mac(await w.req("devices.list"))
    assert (d["behind"], d["latest_version"]) == (True, "0.3.9.60")  # 同平台各渠道取最新的
    m["macos-zh"]["build"] = m["macos-en"]["build"] = 454426
    (dist / "ota-manifest.json").write_text(json.dumps(m) + " ")
    d = mac(await w.req("devices.list"))
    assert (d["behind"], d["latest_version"]) == (False, None)
    assert app_latest.behind(None, "android", app_latest.latest(app.cfg.data_dir)) == (None, None)
    assert app_latest.behind("454400", "android", app_latest.latest(app.cfg.data_dir)) == (True, "0.3.9.58")
    assert app_latest.behind("454426", "web", app_latest.latest(app.cfg.data_dir)) == (None, None)
    # iPhone 标准版：TestFlight 传成功后才记最新版，记了才比
    assert app_latest.behind("454400", "ios", app_latest.latest(app.cfg.data_dir)) == (None, None)
    (dist / "ios-testflight.json").write_text(json.dumps({"version": "0.3.9.60+454513", "build": 454513}))
    assert app_latest.behind("454400", "ios", app_latest.latest(app.cfg.data_dir)) == (True, "0.3.9.60")
    assert app_latest.behind("454513", "ios", app_latest.latest(app.cfg.data_dir)) == (False, None)
    (dist / "ios-testflight.json").write_text("{坏的")
    assert app_latest.behind("454400", "ios", app_latest.latest(app.cfg.data_dir)) == (None, None)


async def test_hello_build_route_stored(client, app, caplog):
    """hello.build / route（proto/CONTRACT.md「WebSocket 帧」）：存进设备记录、devices.list 返回端上报的原值；
    端没报（老客户端 / 纯浏览器）显式存 unknown（不是 null、也不拿 Core 自己的版本顶替）；非法 route 当没带；和 Core 看到的不一致记日志。"""
    from pam.identity.auth import url_kind
    from pam.entry.gateway import hello_meta
    from pam.identity.trust import seen_route
    tok = await login(client, app)
    w, ok = await connect(client, tok["access_token"])  # 老客户端：不带 build / route
    assert ok["type"] == "hello_ok"
    d = {x["node_id"]: x for x in (await w.req("devices.list"))["result"]["devices"]}["mac1"]
    assert d["build"] == "unknown" and d["route"] is None and d["seen_route"] == "local" and d["connected_at"]
    assert app.auth.device("mac1")["build"] == "unknown"  # 落库的值就是 unknown，界面显示的数字能追到这一行 hello
    caplog.set_level("INFO", logger="pam.entry.gateway")
    w2 = WS(await client.ws_connect("/v1/ws"))
    await w2.send({"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"], "node_id": "mac1", "platform": "macos", "last_seq": 0,
                   "build": "520301", "route": "public"})
    assert (await w2.until(lambda f: f.get("type") in ("hello_ok", "error")))["type"] == "hello_ok"
    d = {x["node_id"]: x for x in (await w.req("devices.list"))["result"]["devices"]}["mac1"]
    assert (d["build"], d["route"], d["seen_route"]) == ("520301", "public", "local")
    assert any("build=520301 route=public seen=local" in r.message for r in caplog.records)
    assert any("路线不一致" in r.message for r in caplog.records)
    w3 = WS(await client.ws_connect("/v1/ws"))
    await w3.send({"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"], "node_id": "mac1", "platform": "macos", "last_seq": 0,
                   "build": 7, "route": "cf"})  # 旧取值 / 非法值当没带
    assert (await w3.until(lambda f: f.get("type") in ("hello_ok", "error")))["type"] == "hello_ok"
    d = {x["node_id"]: x for x in (await w.req("devices.list"))["result"]["devices"]}["mac1"]
    assert (d["build"], d["route"]) == ("7", None)
    assert hello_meta({"build": True, "route": "lan"}) == ("", "lan") and hello_meta({"build": "x" * 99})[0] == "x" * 64
    # 服务端路线：只按中继 / 公网入口 / 对端网段，不认具体主机
    assert seen_route("relay+noise", "203.0.113.4") == "relay" and seen_route("cloudflare+noise", "127.0.0.1") == "public"
    assert seen_route("edge+noise", "127.0.0.1") == "public" and seen_route("lan", "100.101.5.6") == "tailscale"
    assert seen_route("lan+noise", "10.1.2.5") == "lan" and seen_route("lan", "192.168.1.9") == "lan"
    assert seen_route("lan", "::ffff:192.168.1.9") == "lan" and seen_route("lan", "8.8.8.8") == "" and seen_route("lan", None) == ""
    # 名册 kind：中继路径 relay；IP 按网段；域名按来源默认 public
    assert url_kind("https://relay.example.org/h/abcdefghijklmnop") == "relay" and url_kind("http://172.20.1.2:18810") == "lan"
    assert url_kind("http://100.70.0.1:18810") == "tailscale" and url_kind("http://127.0.0.1:18810") == "local"
    assert url_kind("https://core.example.org") == "public" and url_kind("http://nas.home:18810", "lan") == "lan"
    app.cfg.public_url, app.cfg.public_url_kind = "http://nas.home:18810", "lan"
    assert app.auth.roster()[0] == {"core_id": "local", "url": "http://nas.home:18810", "priority": 0, "kind": "lan"}


async def test_health_and_hello_tell_when_this_versions_dependencies_are_missing(client, app, tmp_path, monkeypatch):
    # 本机核新依赖没装上、用上一版的环境起（core_env.py 写 deps-status.json）：health / hello_ok 的 deps.ok=false，端上提示一句；health 的 deps 要带登录令牌才给（U-08）
    monkeypatch.delenv("PAM_DEPS_STATUS", raising=False)
    tok = await (await client.post("/v1/auth/login", json={"node_id": "web1", "platform": "web"})).json()
    bearer = {"Authorization": "Bearer " + tok["access_token"]}
    assert (await (await client.get("/v1/health", headers=bearer)).json())["deps"] == {"ok": True, "missing": []}
    f = tmp_path / "deps-status.json"
    f.write_text(json.dumps({"ok": False, "env": "venv", "missing": ["mcp==1.2.0"]}))
    monkeypatch.setenv("PAM_DEPS_STATUS", str(f))
    assert (await (await client.get("/v1/health", headers=bearer)).json())["deps"] == {"ok": False, "missing": ["mcp==1.2.0"]}
    w, ok = await connect(client, tok["access_token"], node_id="web1")
    assert ok["type"] == "hello_ok" and ok["deps"] == {"ok": False, "missing": ["mcp==1.2.0"]}


async def test_health_anonymous_only_says_alive_and_version(client, app):
    """U-08：没登录的 /v1/health 只回「活着 + 版本」和选路 / 首次打开要用的几项；名册、配置警告、磁盘档位、依赖状态要带登录令牌才给。"""
    anon = await (await client.get("/v1/health")).json()
    assert anon["ok"] is True and anon["core_version"] and anon["host_id"] and "role" in anon and "draining" in anon
    for k in ("roster", "config_warnings", "disk", "deps"):
        assert k not in anon, k
    bad = await (await client.get("/v1/health", headers={"Authorization": "Bearer nope"})).json()
    assert all(k not in bad for k in ("roster", "config_warnings", "disk", "deps"))
    tok = await (await client.post("/v1/auth/login", json={"node_id": "web1", "platform": "web"})).json()
    full = await (await client.get("/v1/health", headers={"Authorization": "Bearer " + tok["access_token"]})).json()
    assert all(k in full for k in ("roster", "config_warnings", "disk", "deps"))


async def test_mcp_catalog_route_is_public_and_matches_the_catalog(client, app):
    """GET /v1/mcp/catalog：不鉴权，给别的 Core 联网同步用；内容就是 mcp_catalog.parse 认得的清单，不含密钥和个人数据。"""
    from pam.tools.mcp import mcp_catalog

    r = await client.get("/v1/mcp/catalog")
    assert r.status == 200 and "max-age" in r.headers["Cache-Control"]
    doc = await r.json()
    ids = {e["id"] for e in mcp_catalog.parse(json.dumps(doc))}
    assert {"fetch", "time"} <= ids and doc["version"] == 1
    app.modules.set("connectors", False)
    assert (await client.get("/v1/mcp/catalog")).status == 404  # 连接器模块关着不提供


async def test_esp32_route_and_method_are_gone(client, app):
    assert (await client.get("/v1/esp32")).status == 404
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    r = await w.req("devices.issue_device_token", {"display_name": "x"})
    assert r["ok"] is False and r["error"]["code"] == "unknown_method"


# ---------- 设备凭据（docs/design/device-secret.md）----------
async def test_device_secret_cookie_and_device_endpoint(client, app):
    """登录回一张只给一次的 pds_ 凭据，同时种 HttpOnly cookie pam_device（一年、SameSite=Lax、http 入口不带 Secure）；
    只带 cookie、body 不带 secret 也能换一对新令牌，node_id 以凭据里记的为准并回传；不认的 401，登出一起作废，每台只留最近 5 张。"""
    r = await client.post("/v1/auth/login", json={"node_id": "phone1", "platform": "android", "display_name": "手机"})
    assert r.status == 200
    tok = await r.json()
    secret = tok["device_secret"]
    assert secret.startswith("pds_") and len(secret) > 40  # 256 bit 随机：猜不出来，所以不做连错限速
    jar = [c for c in r.headers.getall("Set-Cookie", []) if c.startswith("pam_device=")]
    assert len(jar) == 1
    jar = jar[0]
    assert jar.split(";")[0] == "pam_device=" + secret
    assert "HttpOnly" in jar and "SameSite=Lax" in jar and f"Max-Age={365 * 24 * 3600}" in jar
    assert "Secure" not in jar  # 这次请求是明文 http：种 Secure 浏览器直接不收
    # 只带 cookie（body 里没有 secret）：照样换一对新令牌
    r = await client.post("/v1/auth/device", json={"node_id": "phone1", "platform": "android"})
    assert r.status == 200
    back = await r.json()
    assert back["node_id"] == "phone1" and back["access_token"] != tok["access_token"]
    assert set(back) == {"access_token", "refresh_token", "expires_in", "owner_id", "roster", "core_pub", "host_id", "device_secret", "node_id"}
    # 端上的 node_id 丢了 / 重新生成了：凭据说了算，回包里带回来让端改回去
    r = await client.post("/v1/auth/device", json={"secret": back["device_secret"], "node_id": "web-regen", "platform": "web"})
    assert r.status == 200 and (await r.json())["node_id"] == "phone1"
    # 不认的凭据：401（端上据此删掉，不反复试）
    r = await client.post("/v1/auth/device", json={"secret": "pds_nope", "node_id": "phone1", "platform": "android"})
    assert r.status == 401 and (await r.json())["error"]["code"] == "unauthorized"
    # 每台设备只留最近 5 张：多登录几次，最早的记不住了
    olds = [secret]
    for _ in range(6):
        olds.append((await (await client.post("/v1/auth/login", json={"node_id": "phone1", "platform": "android"})).json())["device_secret"])
    assert app.auth.device_secret_owner(olds[-1]) == "phone1" and app.auth.device_secret_owner(olds[-5]) == "phone1"
    assert app.auth.device_secret_owner(olds[0]) is None and app.auth.device_secret_owner(olds[-6]) is None
    # 登出：这台设备的全部凭据一起作废（凭据能换令牌，留着就等于没登出）
    keep = olds[-1]
    app.auth.logout("phone1")
    assert app.auth.device_secret_owner(keep) is None
    assert (await client.post("/v1/auth/device", json={"secret": keep, "node_id": "phone1", "platform": "android"})).status == 401
    # 被判 internal 的登录不签发凭据（云端浏览器接管页 / 联调脚本不该拿到能自己回来的长期凭据）
    i = await (await client.post("/v1/auth/login", json={"node_id": "vnc-viewer", "platform": "web", "internal": True})).json()
    assert "device_secret" not in i


async def test_cancel_full_connection_discards_result_even_if_handler_returns(client, app, monkeypatch):
    from pam.base.rpc_base import Route
    from test_rpc_limits import set_limits

    set_limits(monkeypatch, conn_max_inflight=1)
    started, finished = asyncio.Event(), asyncio.Event()

    async def slow(params, conn):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            finished.set()
            return {"stale": True}

    client.gw.rpc.register([Route("demo.return_on_cancel", slow, owner="test", kind="read")])
    ws, _ = await connect(client, (await login(client, app))["access_token"])
    try:
        await ws.send({"type": "req", "id": 27, "method": "demo.return_on_cancel"})
        await asyncio.wait_for(started.wait(), 5)
        assert (await ws.req("demo.return_on_cancel"))["error"]["code"] == "overloaded"
        assert (await ws.req("client.cancel", {"id": 27}))["result"]["cancelled"] is True
        await asyncio.wait_for(finished.wait(), 5)
        assert (await ws.req("client.cancel", {"id": 27}))["result"]["cancelled"] is False
        assert not any(f.get("id") == 27 for f in ws.frames)
        assert all(not c.requests and not c.inflight for c in client.gw.conns)
    finally:
        await ws.ws.close()
