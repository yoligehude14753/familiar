# 分享出去的东西看得到、撤得掉（T-144，DEC-30 / DEC-111）：artifacts.share link=true 直接给只读链接、列表和预览带 shared / share_url、
# artifacts.shares 列全部、artifacts.unshare 停止分享（回收站里的也能撤）；进回收站撤销、恢复后旧链接不复活；
# 托管网页能改数据的地址可以 projects.rekey 换掉：旧地址打不开、存档跟着新地址，只读分享链接不受影响、也写不了存档。
# 跑：uv run pytest tests/test_artifact_shares.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import json

import pytest

from pam.works import workplace
from pam.entry.rpc import Rpc
from pam.base.tool_api import ToolContext

from test_gateway import client  # noqa: F401  （client 是夹具）

# 分享链接是发给别人的：access.open_base 默认不给局域网 / tailnet 地址（http://192.168.x.x 只有同一张 Wi-Fi 里打得开），
# 所以要有一个对外入口（https 公网）；局域网地址照旧配着，用来证明它不会被拼进分享链接。
# 没有对外入口时按契约回 no_public_base、不给 /#/artifacts?a=… 和 /v1/shared/<tok> 这种裸路径。
@pytest.fixture(autouse=True)
def _lan_base(app):
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.1.20"]
    app.cfg.internet_url = "https://familiar.example.org"  # 分享链接要一个对外入口：局域网地址不再当作分享地址（open_base 默认跳过 lan）

INDEX = '<!doctype html><html><head></head><body>hi</body></html>'


def rpc(app):
    return Rpc(app, background=lambda c: None)


async def make_site(app):
    out = await app.tool_executor.exec_tool("c", "artifact", {"action": "create_app", "title": "记账", "files": [{"path": "index.html", "content": INDEX}]},
                                    ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    return json.loads(out["content"])


async def test_forward_list_stop_and_trash(app, monkeypatch):
    monkeypatch.setattr(workplace.sys, "platform", "linux")
    app.cfg.internet_url = "https://familiar.example.org"
    r = rpc(app)
    a = app.artifacts.create("周报", "# 周报", "markdown")["artifact_id"]
    b = app.artifacts.create("草稿", "x", "markdown")["artifact_id"]

    plain = await r.call("artifacts.share", {"artifact_id": a})
    assert plain["shared"] is False and "share_url" not in plain  # 复制链接不会顺手开分享
    assert await r.call("artifacts.shares", {}) == {"shares": []}

    fw = await r.call("artifacts.share", {"artifact_id": a, "link": True})
    assert fw["shared"] is True and fw["share_url"].startswith("https://familiar.example.org/v1/shared/")  # 给别人：公网入口优先
    assert (await r.call("artifacts.share", {"artifact_id": a, "link": True}))["share_url"] == fw["share_url"]  # 再转发是同一个
    assert (await r.call("artifacts.share", {"artifact_id": a}))["share_url"] == fw["share_url"]  # 菜单据此显示「已分享」
    by = {x["artifact_id"]: x for x in (await r.call("artifacts.list", {}))["artifacts"]}
    assert by[a]["shared"] is True and by[a]["share_url"] == fw["share_url"] and by[b]["shared"] is False
    got = await r.call("artifacts.get", {"artifact_id": a})
    assert got["shared"] is True and got["share_url"] == fw["share_url"]
    shares = (await r.call("artifacts.shares", {}))["shares"]
    assert [(s["artifact_id"], s["title"], s["share_url"]) for s in shares] == [(a, "周报", fw["share_url"])] and shares[0]["shared_at"] > 0

    tok = fw["share_url"].rsplit("/", 1)[1]
    assert (await r.call("artifacts.unshare", {"artifact_id": a}))["revoked"] is True
    assert app.artifacts.shared(tok) is None and (await r.call("artifacts.shares", {}))["shares"] == []
    assert (await r.call("artifacts.get", {"artifact_id": a}))["shared"] is False

    # 进回收站就撤；恢复后旧链接不复活
    tok = (await r.call("artifacts.share", {"artifact_id": b, "link": True}))["share_url"].rsplit("/", 1)[1]
    await r.call("artifacts.trash", {"artifact_id": b})
    assert app.artifacts.shared(tok) is None and (await r.call("artifacts.shares", {}))["shares"] == []
    await r.call("trash.restore", {"artifact_id": b})
    assert app.artifacts.shared(tok) is None
    assert (await r.call("artifacts.get", {"artifact_id": b}))["shared"] is False

    # 旧数据：进回收站时没撤的，回收站里能撤，恢复时也会撤
    tok = (await r.call("artifacts.share", {"artifact_id": b, "link": True}))["share_url"].rsplit("/", 1)[1]
    with app.db.write() as c:
        c.execute("UPDATE artifacts SET deleted=2 WHERE artifact_id=?", (b,))
    assert (await r.call("artifacts.unshare", {"artifact_id": b}))["revoked"] is True
    app.db.kv_set("artifacts.share:" + b, "legacytoken123456789012")
    app.db.kv_set("artifacts.share_token:legacytoken123456789012", b)
    await r.call("trash.restore", {"artifact_id": b})
    assert app.artifacts.shared("legacytoken123456789012") is None

    # 彻底删除也撤
    tok = (await r.call("artifacts.share", {"artifact_id": b, "link": True}))["share_url"].rsplit("/", 1)[1]
    await r.call("artifacts.remove", {"artifact_id": b})
    assert app.artifacts.shared(tok) is None and app.db.kv_get("artifacts.share:" + b) is None


async def test_model_list_marks_shared(app):
    a = app.artifacts.create("周报", "# 周报", "markdown")["artifact_id"]
    app.artifacts.share(a, link=True)
    out = await app.tool_executor.exec_tool("c", "artifact", {"action": "list"}, ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    items = json.loads(out["content"])["artifacts"]
    assert [x.get("shared") for x in items if x["artifact_id"] == a] == [True]


async def test_site_rekey_and_readonly_forward(client, app, monkeypatch):  # noqa: F811
    monkeypatch.setattr(workplace.sys, "platform", "linux")
    r = rpc(app)
    made = await make_site(app)
    aid, old = made["artifact_id"], made["site_url"].split("/")[3]
    old_root = f"/v1/sites/{old}"
    assert (await client.post(old_root + "/.storage", data='{"n":"1"}', headers={"Content-Type": "text/plain"})).status == 204

    # 转发给别人的是只读链接：能看、不带主人的存档、写不进存档
    share = (await r.call("artifacts.share", {"artifact_id": aid, "link": True}))["share_path"]
    page = await (await client.get(share + "/")).text()
    assert "hi" in page and '"n"' not in page and ".storage" not in page

    # 换地址：旧地址打不开也写不了，新地址带着原来的存档
    got = await r.call("projects.rekey", {"id": f"site:{aid}"})
    new = got["url"].split("/")[3]
    assert new != old and got["url"] == f"/v1/sites/{new}/index.html"
    assert (await client.get(old_root + "/index.html")).status == 404
    assert (await client.post(old_root + "/.storage", data='{"n":"2"}', headers={"Content-Type": "text/plain"})).status == 404
    assert '"n": "1"' in await (await client.get(f"/v1/sites/{new}/index.html")).text()
    assert (await client.post(f"/v1/sites/{new}/.storage", data='{"n":"3"}', headers={"Content-Type": "text/plain"})).status == 204
    # 应用里的卡片、列表、项目页都换成新地址；只读分享链接照常
    assert f"/v1/sites/{new}/" in app.artifacts.file_info(app.artifacts._live(aid))["site_url"]
    site = {p["id"]: p for p in (await r.call("projects.list", {}))["projects"]}[f"site:{aid}"]
    assert site["url"] == f"/v1/sites/{new}/index.html"
    vs = (await r.call("projects.versions", {"id": f"site:{aid}"}))["versions"]
    assert all(f"/v1/sites/{new}/@" in v["url"] for v in vs)
    assert (await client.get(share + "/")).status == 200
    # 再换一次，上一次的新地址也失效
    again = (await r.call("projects.rekey", {"id": f"site:{aid}"}))["url"].split("/")[3]
    assert (await client.get(f"/v1/sites/{new}/index.html")).status == 404
    assert (await client.get(f"/v1/sites/{again}/index.html")).status == 200
