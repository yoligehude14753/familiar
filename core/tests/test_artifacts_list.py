# 产物列表的 Core 接口（artifacts-list）：artifacts.list 的 type/pinned/updated_at 与排序、artifacts.pin、artifacts.share（不带令牌）、
# 删除后 share 与 /file 为 not_found 且消息不带 id、文件名兜底标题去连字符。
# 跑：uv run pytest tests/test_artifacts_list.py
import json

import pytest

from test_gateway import WS, client, connect, login  # noqa: F401  （client 是夹具）

# 分享链接是发给别人的：access.open_base 默认不给局域网 / tailnet 地址（http://192.168.x.x 只有同一张 Wi-Fi 里打得开），
# 所以要有一个对外入口（https 公网）；局域网地址照旧配着，用来证明它不会被拼进分享链接。
@pytest.fixture(autouse=True)
def _public_base(app):
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.1.20"]
    app.cfg.internet_url = "https://familiar.example.org"


def _put(app, rel: str, data: bytes) -> dict:
    p = app.ws.path(rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return app.artifacts.register(rel)


async def test_list_type_pin_share_remove(client, app):  # noqa: F811
    tok = (await login(client, app))["access_token"]
    w, _ = await connect(client, tok)

    md = app.artifacts.create("笔记", "# 笔记", "markdown")
    code = app.artifacts.create("脚本", "print(1)", "code")  # 写成 .txt，type 仍是 code
    files = {
        "outputs/周报-2026_10.pptx": b"PK",
        "outputs/page.html": b"<html><body>hi</body></html>",
        "outputs/landing.html": b"<main><section>a</section><section>b</section><section>c</section></main>",  # 普通网页多个 section 不算幻灯片
        "outputs/deck2.html": b"<div class='slide title'>1</div><div class=\"slide\">2</div><div class='slideshow'>x</div>",
        "outputs/reveal.html": b"<div class='reveal'><div class='slides'><section>1</section><section>2</section></div></div>",
        "outputs/r.docx": b"PK",
        "outputs/n.txt": b"hi",
        "outputs/t.csv": b"a,b\n1,2\n",
        "outputs/s.py": b"print(1)\n",
        "outputs/i.png": b"\x89PNG",
        "outputs/r.pdf": b"%PDF-1.4",
        "outputs/z.zip": b"PK",
    }
    reg = {rel: _put(app, rel, b) for rel, b in files.items()}
    assert reg["outputs/周报-2026_10.pptx"]["title"] == "周报 2026 10"

    items = (await w.req("artifacts.list"))["result"]["artifacts"]
    by = {x["artifact_id"]: x for x in items}
    want = {"outputs/周报-2026_10.pptx": "slides", "outputs/deck2.html": "slides", "outputs/reveal.html": "slides", "outputs/page.html": "web",
            "outputs/landing.html": "web", "outputs/r.docx": "doc", "outputs/n.txt": "doc", "outputs/t.csv": "sheet",
            "outputs/s.py": "code", "outputs/i.png": "image", "outputs/r.pdf": "pdf", "outputs/z.zip": "archive"}
    for rel, ty in want.items():
        assert by[reg[rel]["artifact_id"]]["type"] == ty, rel
    assert by[md["artifact_id"]]["type"] == "doc"
    assert by[code["artifact_id"]]["type"] == "code"
    # 网格卡缩略图：pptx / docx 带 thumb_url，图片用 url 原图
    assert by[reg["outputs/周报-2026_10.pptx"]["artifact_id"]]["thumb_url"].endswith("/thumb")
    assert by[reg["outputs/r.docx"]["artifact_id"]]["thumb_url"].endswith("/thumb")
    assert "thumb_url" not in by[reg["outputs/i.png"]["artifact_id"]] and by[reg["outputs/i.png"]["artifact_id"]]["url"].endswith("/file")
    # create_web_static 的网站入口：即使写成 slide 结构也是网页
    sp = app.ws.path("sites/s1/index.html")
    sp.parent.mkdir(parents=True, exist_ok=True)
    sp.write_bytes(b"<div class='slide'>1</div><div class='slide'>2</div>")
    site = app.artifacts.register("sites/s1/index.html", kind="web_static")
    items = (await w.req("artifacts.list"))["result"]["artifacts"]
    assert {x["artifact_id"]: x for x in items}[site["artifact_id"]]["type"] == "web"
    assert all(x["pinned"] is False and x["updated_at"] for x in items)

    # 置顶：排第一；取消后不再在最前（按 updated_at）
    last = items[-1]["artifact_id"]
    r = await w.req("artifacts.pin", {"artifact_id": last, "pinned": True})
    assert r["result"] == {"artifact_id": last, "pinned": True}
    ev = await w.until(lambda f: f.get("event") == "artifacts.updated" and f["payload"].get("change") == "pinned")
    assert ev["payload"]["artifact_id"] == last
    items = (await w.req("artifacts.list"))["result"]["artifacts"]
    assert items[0]["artifact_id"] == last and items[0]["pinned"] is True
    assert (await w.req("artifacts.pin", {"artifact_id": last, "pinned": "yes"}))["error"]["code"] == "bad_request"
    before = [x["artifact_id"] for x in items[1:]]
    await w.req("artifacts.pin", {"artifact_id": last, "pinned": False})
    items = (await w.req("artifacts.list"))["result"]["artifacts"]
    assert not any(x["pinned"] for x in items)
    order = [x["artifact_id"] for x in items]
    assert [i for i in order if i != last] == before  # 其余顺序不变
    ts = [x["updated_at"] for x in items]
    assert ts == sorted(ts, reverse=True)  # 取消置顶后回到按 updated_at 的位置

    # 复制链接：应用内路由，不带访问令牌
    sh = (await w.req("artifacts.share", {"artifact_id": md["artifact_id"]}))["result"]
    assert sh["path"] == f"/#/artifacts?a={md['artifact_id']}" and sh["url"].endswith(sh["path"])
    assert "access_token" not in sh["url"] and tok not in sh["url"]

    # 删除后：list 不返回；share / pin / /file 为 not_found，消息不带 id
    await w.req("artifacts.remove", {"artifact_id": md["artifact_id"]})
    assert md["artifact_id"] not in [x["artifact_id"] for x in (await w.req("artifacts.list"))["result"]["artifacts"]]
    for m in ("artifacts.share", "artifacts.pin"):
        e = (await w.req(m, {"artifact_id": md["artifact_id"]}))["error"]
        assert e["code"] == "not_found" and "art_" not in e["message"]
    for m in ("artifacts.share", "artifacts.pin"):
        e = (await w.req(m, {"artifact_id": "art_000000000000"}))["error"]
        assert e["code"] == "not_found" and "art_" not in e["message"]
    e = (await w.req("artifacts.get", {"artifact_id": md["artifact_id"]}))["error"]
    assert e["code"] == "not_found" and "art_" not in e["message"]
    for kind in ("file", "raw"):
        resp = await client.get(f"/v1/artifacts/{md['artifact_id']}/{kind}", headers={"Authorization": f"Bearer {tok}"})
        assert resp.status == 404, kind


async def test_share_uses_the_public_entry_not_the_lan_address(client, app):  # noqa: F811
    """复制出的链接用公网 https 入口：局域网的 http://192.168.x.x 只在同一张 Wi-Fi 里通，绝不能拼进分享链接
    （旧行为把 lan_auto 探测到的内网地址当对外地址，发出去别人打不开）。"""
    tok = (await login(client, app))["access_token"]
    w, _ = await connect(client, tok)
    md = app.artifacts.create("链接", "x", "markdown")
    sh = (await w.req("artifacts.share", {"artifact_id": md["artifact_id"]}))["result"]
    assert sh["url"] == f"https://familiar.example.org/#/artifacts?a={md['artifact_id']}"
    assert "192.168.1.20" not in sh["url"] and "127.0.0.1" not in sh["url"]
    # 动态局域网地址（lan_auto 探测到的私网 IP）排在名册最前：分享地址仍只取对外入口
    app.lan_hosts = ["192.168.9.9"]
    sh = (await w.req("artifacts.share", {"artifact_id": md["artifact_id"]}))["result"]
    assert sh["url"] == f"https://familiar.example.org/#/artifacts?a={md['artifact_id']}"


async def test_share_without_a_public_entry_gives_no_link(client, app):  # noqa: F811
    """只有局域网地址 / 回环时按契约回 no_public_base：不拼 http://192.168.x.x，也不建分享 token。"""
    app.cfg.internet_url, app.cfg.public_url = "", ""
    tok = (await login(client, app))["access_token"]
    w, _ = await connect(client, tok)
    md = app.artifacts.create("链接", "x", "markdown")
    e = (await w.req("artifacts.share", {"artifact_id": md["artifact_id"], "link": True}))["error"]
    assert e["code"] == "no_public_base" and e["message"] == "Agent Computer 还没有对外地址，请在 设置 › 设备 里打开「在外面也能连回电脑」。"
    assert e["message"] and "192.168" not in json.dumps(e, ensure_ascii=False)
    assert app.artifacts.is_shared(md["artifact_id"]) is False


async def test_share_uses_public_entry_when_connected_from_it(client, app):  # noqa: F811
    """冒烟 M5：从公网入口（CF-Connecting-IP）连进来复制公网入口地址，离开家里网络也能打开；
    局域网连进来也一样（局域网地址不给外人）。没配公网入口时按契约不给链接。"""
    app.cfg.gw_hosts, app.cfg.internet_url = ["127.0.0.1", "10.10.11.198"], "https://familiar.example.com,https://edge.example:8443"
    aid = app.artifacts.create("链接", "x", "markdown")["artifact_id"]
    tok = (await (await client.post("/v1/auth/login", json={"node_id": "mac1", "platform": "macos"})).json())["access_token"]
    w, _ = await connect(client, tok)
    assert (await w.req("artifacts.share", {"artifact_id": aid}))["result"]["url"] == f"https://familiar.example.com/#/artifacts?a={aid}"
    pw = WS(await client.ws_connect("/v1/ws", headers={"CF-Connecting-IP": "203.0.113.9"}))
    await pw.send({"type": "hello", "stream_modes": ["v2"], "access_token": tok, "node_id": "mac1", "platform": "macos", "last_seq": 0})
    assert (await pw.until(lambda f: f.get("type") in ("hello_ok", "error")))["type"] == "hello_ok"
    assert (await pw.req("artifacts.share", {"artifact_id": aid}))["result"]["url"] == f"https://familiar.example.com/#/artifacts?a={aid}"
    # 没配公网入口：只剩局域网地址，按契约不给链接（也给不出 http://10.10.11.198）
    app.cfg.internet_url = ""
    e = (await pw.req("artifacts.share", {"artifact_id": aid}))["error"]
    assert e["code"] == "no_public_base"
