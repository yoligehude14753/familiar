# S1 T16/T17：artifact、widget 两个 action 工具的注册（懒加载 / 常驻、动作表、旧名别名）、create_file 文本格式、create_app、
# 回收站 delete / restore、share / unshare、export、widget.html / image_picker（选择回调）/ state。
# HTTP 分享与站点资源、RPC 图片选择也走真实注册入口；HTML / image_picker 客户端渲染不在本文件验证范围。
# 跑：uv run pytest tests/test_s1_artifact_widget.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer
from yarl import URL

from pam.works.builders import SITE_STORE, site_store_write
from pam.entry.files_http import SITE_CSP
from pam.entry.gateway import Gateway
from pam.chat.presentations import AlreadySelected
from pam.base.rpc_base import RpcError
from pam.base.tool_api import ToolContext
from conftest import gw_tasks

# 分享链接是发给别人的：access.open_base 默认不给局域网 / tailnet 地址（http://192.168.x.x 只有同一张 Wi-Fi 里打得开），
# 所以要有一个对外入口（https 公网）；局域网地址照旧配着，用来证明它不会被拼进分享链接。
# 没有对外入口时按契约回 no_public_base、不给 /#/artifacts?a=… 和 /v1/shared/<tok> 这种裸路径。
@pytest.fixture(autouse=True)
def _lan_base(app):
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.1.20"]
    app.cfg.internet_url = "https://familiar.example.org"  # 分享链接要一个对外入口：局域网地址不再当作分享地址（open_base 默认跳过 lan）

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


@pytest.fixture
async def gateway_client(app):
    gateway = Gateway(app)
    async with TestClient(TestServer(gateway.make_app())) as client:
        yield client, gateway
        tasks = list(gw_tasks())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def call(app, name, sid="main", origin="chat", said=None, **args):
    """said：用户这一轮的原话（有它才算用户本人的消息触发；删不删由模型判断、带 confirmed）。"""
    turn = {"input_id": app.session_store.add_message(sid, "user", said)} if said is not None else {}
    out = await app.tool_executor.exec_tool("c", name, args, ToolContext(session_id=sid, origin=origin, turn=turn, turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    return json.loads(out["content"])


def test_registered_shape(app):
    art, wid = app.tools.get("artifact"), app.tools.get("widget")
    assert not art.resident and art.summary and wid.resident
    assert list(art.actions) == ["create_file", "create_web", "create_app", "edit", "versions", "version", "revert", "inspect", "list", "actions", "invoke", "publish",
                                 "share", "unshare", "export", "status", "delete", "restore"]
    assert list(wid.actions) == ["result", "options", "list", "link", "image", "map", "letter", "html", "image_picker", "state"]
    assert app.tools.get("artifact.delete").audiences == frozenset({"chat", "side"})
    assert app.tools.get("widget.options").audiences == frozenset({"chat", "side", "delivery"})
    # 旧名对照表已删（M56）：旧写法不再被解析成新动作
    for old in ("artifact.create", "artifact.create_web_static", "artifact.list_actions", "pam.create_options"):
        assert app.tools.get(old) is None, old
    wires = {s["function"]["name"] for s in app.tools.openai_schemas(audience="chat")}
    assert "artifact" in wires and "widget" in wires and not any(w.startswith("artifact__") for w in wires)


async def test_create_file_text_and_legacy_create(app):
    r = await call(app, "artifact", action="create_file", format="markdown", title="笔记", content="# 笔记\n内容")
    assert r["path"].endswith(".md") and r["embed_token"]
    c = await call(app, "artifact", action="create_file", format="code", title="脚本", content="print(1)", ext="python")
    assert c["path"].endswith(".py")
    old = await call(app, "artifact.create_file", title="旧名", content="x", kind="csv")  # 旧名只给 kind
    assert old["path"].endswith(".csv")
    bad = await call(app, "artifact", action="create_file", format="key", title="x")
    assert "format 只能是" in bad["error"]


async def test_create_app_manifest_and_kind(app):
    r = await call(app, "artifact", action="create_app", title="记账",
                   files=[{"path": "index.html", "content": "<html><head><title>记账</title></head><body><script>localStorage.n=1</script></body></html>"}])
    assert r["kind"] == "web_app" and r["site_url"].startswith("/v1/sites/")
    row = app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (r["artifact_id"],))
    root = app.ws.path(row["path"]).parent
    mf = json.loads((root / "manifest.json").read_text())
    assert row["kind"] == "web_app" and mf["display"] == "standalone" and mf["name"] == "记账"
    assert 'rel="manifest"' in (root / "index.html").read_text()
    e = await call(app, "artifact", action="create_app", title="x", files=[{"path": "a.html", "content": "x"}], entry="a.html")
    assert "index.html" in e["error"]


async def test_trash_restore_share_unshare(app):
    r = await call(app, "artifact", action="create_file", format="markdown", title="要删", content="# 要删")
    aid = r["artifact_id"]
    sh = await call(app, "artifact", action="share", artifact_id=aid)
    assert sh["share_path"].startswith("/v1/shared/") and app.artifacts.shared(sh["share_path"].rsplit("/", 1)[1])["artifact_id"] == aid
    assert (await call(app, "artifact", action="share", artifact_id=aid))["share_path"] == sh["share_path"]  # 重复分享同一个 token
    assert (await call(app, "artifact", action="unshare", artifact_id=aid))["revoked"] is True
    assert app.artifacts.shared(sh["share_path"].rsplit("/", 1)[1]) is None
    # 是不是要删由模型判断（UNIFY-SPEC）：没带 confirmed 先问；工具只守来源：后台轮次、没有用户消息的轮次、读过外来内容的轮次，带了 confirmed 也不删
    assert (await call(app, "artifact", action="delete", artifact_id=aid, said="看看这个文件"))["needs_confirmation"]
    assert "只能在用户的对话里" in (await call(app, "artifact", action="delete", artifact_id=aid, origin="schedule", said="删掉", confirmed=True))["error"]
    assert "没有他的消息" in (await call(app, "artifact", action="delete", artifact_id=aid, confirmed=True))["error"]
    assert app.artifacts.list() and aid in [x["artifact_id"] for x in app.artifacts.list()]
    d = await call(app, "artifact", action="delete", artifact_id=aid, said="好", confirmed=True)
    assert d["trashed"] and app.ws.path(r["path"]).is_file()  # 软删：文件还在
    assert aid not in [x["artifact_id"] for x in app.artifacts.list()]
    t = app.artifacts.trashed()
    assert t[0]["artifact_id"] == aid and t[0]["purge_after"] - t[0]["trashed_at"] == 30 * 86400
    assert (await call(app, "artifact", action="restore", artifact_id=aid))["restored"]
    assert aid in [x["artifact_id"] for x in app.artifacts.list()] and not app.artifacts.trashed()
    assert "回收站里没有" in (await call(app, "artifact", action="restore", artifact_id=aid))["error"]


async def test_export_zip_and_original(app):
    r = await call(app, "artifact", action="create_web", title="页面", files=[{"path": "index.html", "content": "<h1>hi</h1>"},
                                                                              {"path": "a.css", "content": "h1{}"}])
    z = await call(app, "artifact", action="export", artifact_id=r["artifact_id"], to="zip")
    assert z["format"] == "zip" and z["name"].endswith(".zip") and z["embed_token"]
    md = await call(app, "artifact", action="create_file", format="markdown", title="原样", content="x")
    o = await call(app, "artifact", action="export", artifact_id=md["artifact_id"])
    assert o["format"] == "md" and o["artifact_id"] == md["artifact_id"]
    assert "不能导出 PDF" in (await call(app, "artifact", action="export", artifact_id=r["artifact_id"], to="pdf"))["error"]


async def test_widget_html_and_state(app):
    r = await call(app, "widget", action="html", html="<div id=x>1</div><script>x.textContent=2</script>", title="计数", height=200)
    p = app.presentations.get(r["presentation_id"])
    assert p["kind"] == "html_widget" and p["data"]["height"] == 200 and "connect-src 'none'" in p["data"]["html"]
    assert p["data"]["artifact_id"] == r["artifact_id"]
    assert "给一个" in (await call(app, "widget", action="html"))["error"]
    s = await call(app, "widget", action="state", embed_token=r["embed_token"], state={"count": 2})
    assert s["state"] == {"count": 2}
    assert (await call(app, "widget", action="state", presentation_id=r["presentation_id"]))["state"] == {"count": 2}
    assert "不能改" in (await call(app, "widget", action="state", presentation_id=r["presentation_id"], state={"selectedText": "x"}))["error"]


async def test_image_picker_select(app):
    for n in ("a", "b", "c"):
        app.ws.path(f"outputs/{n}.png").parent.mkdir(parents=True, exist_ok=True)
        app.ws.path(f"outputs/{n}.png").write_bytes(PNG)
    assert "需要" in (await call(app, "widget", action="image_picker", paths=["outputs/a.png"]))["error"]
    r = await call(app, "widget", action="image_picker", prompt="选一张封面", paths=["outputs/a.png", "outputs/b.png", "outputs/c.png"], labels=["红", "绿", "蓝"])
    pid = r["presentation_id"]
    assert app.presentations.get(pid)["data"]["multiple"] is False
    with pytest.raises(ValueError):
        app.presentations.select_images(pid, [1, 2])  # 单选卡不能选两张
    assert app.presentations.select_images(pid, [2]) == "选这张：绿"
    st = app.presentations.get(pid)["state"]
    assert st["selectedIndexes"] == [2] and st["selectedArtifactIds"][0].startswith("art_")
    with pytest.raises(AlreadySelected):
        app.presentations.select_images(pid, [1])
    m = await call(app, "widget", action="image_picker", paths=["outputs/a.png", "outputs/b.png", "outputs/c.png"], multiple=True, max_select=2)
    assert app.presentations.select_images(m["presentation_id"], [1, 3]).startswith("选了：")


async def test_shared_file_http_lifecycle(app, gateway_client):
    client, _ = gateway_client
    login = await client.post("/v1/auth/login", json={"node_id": "s1-web", "platform": "web"},
                              headers={"X-Pam-Local": app.local_token})  # 本机回环 + core.json 口令才是本机客户端
    assert login.status == 200
    headers = {"Authorization": f"Bearer {(await login.json())['access_token']}"}
    made = await call(app, "artifact", action="create_file", format="markdown", title="共享文件", content="# share\nbody")
    aid, file_url = made["artifact_id"], f"/v1/artifacts/{made['artifact_id']}/file"
    assert (await client.get(file_url)).status == 401
    shared = await call(app, "artifact", action="share", artifact_id=aid)
    path = shared["share_path"]
    response = await client.get(path)
    assert response.status == 200 and await response.text() == "# share\nbody"
    assert response.headers["Content-Disposition"].startswith("inline;")
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer" and response.headers["X-Robots-Tag"] == "noindex"
    etag = response.headers["ETag"]
    ranged = await client.get(path, headers={"Range": "bytes=0-2"})
    assert ranged.status == 206 and await ranged.read() == b"# s"
    head = await client.head(path)
    assert head.status == 200 and await head.read() == b"" and head.content_length == len(b"# share\nbody")
    assert (await client.get(path + "/other.txt")).status == 404  # 单文件能力不能取同目录其他文件
    assert (await client.get("/v1/shared/unknown-token")).status == 404
    assert (await call(app, "artifact", action="share", artifact_id=aid))["share_path"] == path
    await call(app, "artifact", action="unshare", artifact_id=aid)
    revoked = await client.get(path, headers={"If-None-Match": etag})
    assert revoked.status == 404 and revoked.headers["Cache-Control"] == "no-store"
    assert (await client.head(path)).status == 404
    current = (await call(app, "artifact", action="share", artifact_id=aid))["share_path"]
    assert current != path and (await client.get(path)).status == 404
    await call(app, "artifact", action="delete", artifact_id=aid, confirmed=True, said="删掉它")
    assert app.ws.path(made["path"]).is_file()
    assert (await client.get(current)).status == 404
    assert (await client.get(file_url, headers=headers)).status == 404
    await call(app, "artifact", action="restore", artifact_id=aid)
    assert (await client.get(current)).status == 404  # 进回收站已撤销分享，恢复后旧链接不复活（T-144）
    assert (await client.get(file_url, headers=headers)).status == 200
    current = (await call(app, "artifact", action="share", artifact_id=aid))["share_path"]
    assert (await client.get(current)).status == 200
    app.artifacts.remove(aid)
    assert (await client.get(current)).status == 404
    assert "回收站里没有" in (await call(app, "artifact", action="restore", artifact_id=aid))["error"]


@pytest.mark.parametrize("ext,body", [("html", "<html><script>window.x=1</script></html>"),
                                     ("svg", '<svg xmlns="http://www.w3.org/2000/svg"><script>window.x=1</script></svg>'),
                                     ("xml", "<root />")])
async def test_shared_active_content_has_file_sandbox(app, gateway_client, ext, body):
    client, _ = gateway_client
    source = app.ws.path(f"outputs/shared.{ext}")
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(body)
    artifact = app.artifacts.register(f"outputs/shared.{ext}")
    shared = app.artifacts.share(artifact["artifact_id"], link=True)
    response = await client.get(shared["share_path"])
    assert response.status == 200 and await response.text() == body
    csp = response.headers["Content-Security-Policy"]
    assert csp.startswith("sandbox allow-scripts") and "allow-same-origin" not in csp
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    source.unlink()
    assert (await client.get(shared["share_path"])).status == 404


@pytest.mark.parametrize("action", ["create_web", "create_app"])
async def test_shared_site_http_resources_storage_and_restore(app, gateway_client, action):
    client, _ = gateway_client
    made = await call(app, "artifact", action=action, title="只读页面", files=[
        {"path": "index.html", "content": '<html><head><link rel="stylesheet" href="css/app.css"></head><body>shared<script src="app.js"></script></body></html>'},
        {"path": "css/app.css", "content": "body{color:red}"}, {"path": "app.js", "content": "window.ready=true"},
        {"path": "data.json", "content": '{"public":true}'}, {"path": "pages/view.html", "content": "<p>nested</p>"}])
    aid = made["artifact_id"]
    row = app.artifacts._live(aid)
    root, site_tok = app.ws.path(row["path"]).parent, row["path"].split("/")[1]
    store = {"private": "s1-owner-storage"}
    assert site_store_write(root, json.dumps(store).encode())
    owner = await client.get(made["site_url"])
    assert owner.status == 200 and "s1-owner-storage" in await owner.text()  # create_app 也必须实际可托管
    shared = await call(app, "artifact", action="share", artifact_id=aid)
    path = shared["share_path"]
    redirect = await client.get(path, allow_redirects=False)
    assert redirect.status == 302 and redirect.headers["Location"] == path + "/"
    assert site_tok not in redirect.headers["Location"] and redirect.headers["Cache-Control"] == "no-store"
    response = await client.get(path)
    body = await response.text()
    assert response.status == 200 and "shared" in body
    assert "s1-owner-storage" not in body and site_tok not in body and "defineProperty(window,'localStorage'" not in body
    assert response.headers["Content-Security-Policy"] == SITE_CSP and "allow-same-origin" not in SITE_CSP
    assert response.headers["Referrer-Policy"] == "no-referrer" and response.headers["Cache-Control"] == "no-store"
    for tail, expected in (("css/app.css", "body{color:red}"), ("app.js", "window.ready=true"),
                           ("data.json", '{"public":true}'), ("pages/view.html", "<p>nested</p>")):
        resource = await client.get(path + "/" + tail)
        assert resource.status == 200 and await resource.text() == expected
        assert resource.headers["Cache-Control"] == "no-store"
    # 分享链接加 @n：不能翻旧版，更不能带出主人存在网页里的数据；主人自己的地址照常能看第 1 版
    for tail in ("@1/", "@1/index.html", "@1/data.json", "@2/"):
        r = await client.get(path + "/" + tail)
        assert r.status == 404 and "s1-owner-storage" not in await r.text(), tail
    assert (await client.get(f"/v1/sites/{site_tok}/@1/")).status == 200
    app.ws.path("USER.md").write_text("s1-other-file")
    (root / "leak.txt").symlink_to(app.ws.path("USER.md"))
    (root / "alias.json").symlink_to(root / SITE_STORE)
    (root / "escaped").mkdir()
    (root / "escaped" / "index.html").symlink_to(app.ws.path("USER.md"))
    for tail in (".storage", SITE_STORE, "alias.json", "leak.txt", "escaped/", "%2e%2e/%2e%2e/USER.md"):
        assert (await client.get(URL(path + "/" + tail, encoded=True))).status == 404
    assert (await client.post(path + "/.storage", data='{"private":"changed"}')).status in (404, 405)
    assert json.loads((root / SITE_STORE).read_text()) == store
    await call(app, "artifact", action="unshare", artifact_id=aid)
    for tail in ("", "/", "/index.html", "/css/app.css", "/app.js"):
        assert (await client.get(path + tail)).status == 404
    assert (await client.get(made["site_url"])).status == 200  # 原站点入口仍属于创建者
    new_path = (await call(app, "artifact", action="share", artifact_id=aid))["share_path"]
    await call(app, "artifact", action="delete", artifact_id=aid, confirmed=True, said="删掉它")
    assert root.is_dir() and (await client.get(new_path + "/css/app.css")).status == 404
    assert (await client.get(made["site_url"])).status == 404
    await call(app, "artifact", action="restore", artifact_id=aid)
    assert (await client.get(new_path + "/css/app.css")).status == 404  # 恢复后旧的只读链接不复活（T-144）
    assert (await client.get(made["site_url"])).status == 200
    assert (await client.get(path + "/css/app.css")).status == 404  # restore 不能复活已撤销的 token


async def test_image_picker_rpc_sends_user_message_and_state(app, fake_llm, gateway_client):
    _, gateway = gateway_client
    for name in ("red", "green"):
        source = app.ws.path(f"outputs/{name}.png")
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(PNG)
    made = await call(app, "widget", action="image_picker", paths=["outputs/red.png", "outputs/green.png"], labels=["红", "绿"])
    pid = made["presentation_id"]
    fake_llm.push("用绿图。")
    result = await gateway.rpc.call("chat.image_picker.select", {"presentation_id": pid, "indices": [2], "client_tz": "Asia/Shanghai"})
    await asyncio.gather(*list(gw_tasks()))
    assert result["text"] == "选这张：绿" and result["session_id"] == "main"
    state = app.presentations.get(pid)["state"]
    assert state == result["state"] and state["selectedIndexes"] == [2]
    assert state["selectedArtifactIds"] == [app.presentations.get(pid)["data"]["images"][1]["artifact_id"]]
    message = app.db.one("SELECT * FROM messages WHERE message_id=?", (result["message_id"],))
    assert message["role"] == "user" and message["content"] == "选这张：绿"
    assert json.loads(message["meta"])["input"]["via"] == "click" and json.loads(message["meta"])["input"]["ref"]["card"] == pid and json.loads(message["meta"])["client_tz"] == "Asia/Shanghai"
    events = [e["payload"] for e in app.bus.since(0, 100000) if e["event"] == "delta.presentation"]
    assert any(e["kind"] == "image_picker" and e["update"] and e["state"] == state for e in events)
    with pytest.raises(RpcError) as err:
        await gateway.rpc.call("chat.image_picker.select", {"presentation_id": pid, "indices": [1]})
    assert err.value.code == "already_selected"
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE role='user'")["n"] == 1
    pushed = [e["payload"] for e in app.bus.since(0, 100000) if e["event"] == "delta.presentation"]
    assert pushed[-1]["state"] == state and pushed[-1]["update"]


async def test_image_picker_rpc_errors_and_multiple(app, gateway_client, monkeypatch):
    _, gateway = gateway_client
    images = [{"artifact_id": f"art_{i:012x}", "label": str(i)} for i in range(1, 4)]
    made = app.presentations.create("image_picker", {"images": images, "multiple": False, "max_select": 1}, "main")
    pid = made["presentation_id"]
    option = app.presentations.create("option", {"options": [{"text": "A"}]}, "main")
    for params, code in (({}, "bad_request"), ({"presentation_id": pid}, "bad_request"),
                         ({"presentation_id": "wgt_000000000000", "indices": [1]}, "not_found"),
                         ({"presentation_id": option["presentation_id"], "indices": [1]}, "bad_request"),
                         ({"presentation_id": pid, "session_id": "other", "indices": [1]}, "bad_request")):
        with pytest.raises(RpcError) as err:
            await gateway.rpc.call("chat.image_picker.select", params)
        assert err.value.code == code
    for indices in ([], [0], [4], [1, 2], [True], [1.5], ["1"], 1, {"1": True}):
        with pytest.raises(RpcError) as err:
            await gateway.rpc.call("chat.image_picker.select", {"presentation_id": pid, "indices": indices})
        assert err.value.code == "bad_request" and app.presentations.get(pid)["state"] == {}
    with monkeypatch.context() as patch:
        patch.setattr(app.agent, "busy", lambda sid: True)  # 回复中点选：和普通消息一样排在这一轮后面，不回 busy
        queued = await gateway.rpc.call("chat.image_picker.select", {"presentation_id": pid, "indices": [1]})
        assert queued["queued"] and queued["state"]["selectedIndexes"] == [1]
        assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (queued["message_id"],))["status"] == "queued"
    multi = app.presentations.create("image_picker", {"images": images, "multiple": True, "max_select": 2}, "main")
    with pytest.raises(RpcError) as err:
        await gateway.rpc.call("chat.image_picker.select", {"presentation_id": multi["presentation_id"], "indices": [1, 2, 3]})
    assert err.value.code == "bad_request"
    result = await gateway.rpc.call("chat.image_picker.select", {"presentation_id": multi["presentation_id"], "indices": [3, 1, 3]})
    await asyncio.gather(*list(gw_tasks()))
    assert result["state"]["selectedIndexes"] == [1, 3] and result["text"] == "选了：1、3"
