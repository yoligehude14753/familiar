# bugs-0.3.9.1 A10–A12（MVP T7「从手机发起开发」）：
# A10 网页产物地址带内容指纹（~<tag>/），改过文件地址就变；旧地址的网页 302 到新指纹，HTML 带 ETag 可 304；
# A11 产物版本（工作区 git）：versions / version / revert，@<n>/ 只读预览旧版，edit 返回这次实际的 diff，要的版本不存在时报错文字让模型照实说；
# A12 窗口等用户登录时用户没接管过就续派：browse 返回 user_took_over=false，派给浏览器的指令里注明登录未核实。
# 跑：uv run pytest tests/test_dev_task_versions.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json
import re

import pytest
from aiohttp.test_utils import TestClient, TestServer

from conftest import gw_tasks, tool_call

from test_browser import FakeRuntime, worker_of
from pam.browser import get_manager
from pam.works.builders import site_store_write
from pam.entry.gateway import Gateway
from pam.base.tool_api import ToolContext

# 分享链接是发给别人的：access.open_base 默认不给局域网 / tailnet 地址（http://192.168.x.x 只有同一张 Wi-Fi 里打得开），
# 所以要有一个对外入口（https 公网）；局域网地址照旧配着，用来证明它不会被拼进分享链接。
# 没有对外入口时按契约回 no_public_base、不给 /#/artifacts?a=… 和 /v1/shared/<tok> 这种裸路径。
@pytest.fixture(autouse=True)
def _lan_base(app):
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.1.20"]
    app.cfg.internet_url = "https://familiar.example.org"  # 分享链接要一个对外入口：局域网地址不再当作分享地址（open_base 默认跳过 lan）

INDEX = '<!doctype html><html><head><link rel="stylesheet" href="style.css"></head><body><div id="t"></div><script src="game.js"></script></body></html>'


@pytest.fixture
async def client(app):
    gw = Gateway(app)
    async with TestClient(TestServer(gw.make_app())) as c:
        yield c
        for t in list(gw_tasks()):
            t.cancel()
        await asyncio.gather(*gw_tasks(), return_exceptions=True)


async def art(app, **a):
    out = await app.tool_executor.exec_tool("c", "artifact", a, ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    return json.loads(out["content"])


async def make_game(app):
    return await art(app, action="create_app", title="打地鼠", files=[
        {"path": "index.html", "content": INDEX}, {"path": "style.css", "content": ".paw{font-size:32px}"},
        {"path": "game.js", "content": "const GAME_SECONDS = 30;\nconst STAY = [900, 1100];\n"}])


def tag_of(url: str) -> str:
    m = re.match(r"^/v1/sites/[^/]+/~([0-9a-f]+)/index\.html$", url)
    assert m, url
    return m.group(1)


# ---------- A10 ----------
async def test_site_url_changes_with_content_and_legacy_html_redirects(app, client):
    made = await make_game(app)
    url1 = made["site_url"]
    tok = url1.split("/")[3]
    r = await client.get(url1.replace("index.html", "game.js"))
    assert r.status == 200 and "GAME_SECONDS = 30" in await r.text() and r.headers["Cache-Control"] == "no-cache"
    # 旧地址（不带指纹）打开网页：302 到现在的指纹；不是网页的文件照常给
    legacy = await client.get(f"/v1/sites/{tok}/index.html?x=1", allow_redirects=False)
    assert legacy.status == 302 and legacy.headers["Location"] == url1 + "?x=1" and legacy.headers["Cache-Control"] == "no-cache"
    root_redirect = await client.get(f"/v1/sites/{tok}/", allow_redirects=False)
    assert root_redirect.status == 302 and root_redirect.headers["Location"] == f"/v1/sites/{tok}/~{tag_of(url1)}/"
    assert (await client.get(f"/v1/sites/{tok}/game.js", allow_redirects=False)).status == 200
    # HTML：ETag + If-None-Match → 304
    page = await client.get(url1)
    etag = page.headers["ETag"]
    assert page.status == 200 and page.headers["Cache-Control"] == "no-cache" and "defineProperty(window,'localStorage'" in await page.text()
    again = await client.get(url1, headers={"If-None-Match": etag})
    assert again.status == 304
    # 改 js：卡片地址换新指纹，聊天里已挂出的卡也换；新地址下拿到的是新 js
    ed = await art(app, action="edit", artifact_id=made["artifact_id"], file="game.js", old_string="GAME_SECONDS = 30", new_string="GAME_SECONDS = 60")
    url2 = ed["site_url"]
    assert tag_of(url2) != tag_of(url1)
    js = await client.get(url2.replace("index.html", "game.js"))
    assert "GAME_SECONDS = 60" in await js.text()
    assert app.artifacts.card(app.artifacts._live(made["artifact_id"]))["site_url"] == url2
    # 页面数据变了，HTML 的 ETag 也跟着变（注入的 localStorage 初值不同）
    assert site_store_write(app.ws.path(f"sites/{tok}"), b'{"best":"4"}')
    assert (await client.get(url2, headers={"If-None-Match": etag})).status == 200


async def test_inline_file_and_raw_redirect_to_tagged_url(app, client, monkeypatch):
    made = await make_game(app)
    monkeypatch.setattr("pam.identity.trust.bearer", lambda req, app, cookie=None: {"platform": "web"})
    for p in (f"/v1/artifacts/{made['artifact_id']}/file?inline=1", f"/v1/artifacts/{made['artifact_id']}/raw"):
        r = await client.get(p, allow_redirects=False)
        assert r.status == 302 and r.headers["Location"] == made["site_url"], p


async def test_shared_site_html_redirect_keeps_share_headers(app, client):
    made = await make_game(app)
    shared = await art(app, action="share", artifact_id=made["artifact_id"])
    r = await client.get(shared["share_path"] + "/", allow_redirects=False)
    assert r.status == 302 and r.headers["Location"].startswith(shared["share_path"] + "/~") and r.headers["Cache-Control"] == "no-store"
    page = await client.get(shared["share_path"] + "/")
    assert page.status == 200 and "game.js" in await page.text() and page.headers["Cache-Control"] == "no-store"


# ---------- A11 ----------
async def test_versions_diff_preview_and_revert(app, client):
    made = await make_game(app)
    aid, tok = made["artifact_id"], made["site_url"].split("/")[3]
    ed = await art(app, action="edit", artifact_id=aid, file="game.js", old_string="GAME_SECONDS = 30", new_string="GAME_SECONDS = 60")
    assert ed["version"] == 2 and ed["changed_files"] == [{"file": "game.js", "change": "modified", "added": 1, "removed": 1}]
    assert "-const GAME_SECONDS = 30;" in ed["diff"] and "+const GAME_SECONDS = 60;" in ed["diff"] and "-const STAY" not in ed["diff"]
    assert "只照 diff" in ed["note"]
    # 只是页面数据（.storage.json）变了，不算一版
    assert site_store_write(app.ws.path(f"sites/{tok}"), b'{"best":"4"}')
    app.ws.commit("storage").result()
    ed3 = await art(app, action="edit", artifact_id=aid, file="game.js", old_string="[900, 1100]", new_string="[1200, 1400]")
    assert ed3["version"] == 3 and "+const STAY = [1200, 1400];" in ed3["diff"] and "+const GAME_SECONDS" not in ed3["diff"]

    vs = await art(app, action="versions", artifact_id=aid)
    assert vs["total"] == 3 and [v["version"] for v in vs["versions"]] == [1, 2, 3] and vs["versions"][-1].get("current")
    assert vs["versions"][0]["url"] == f"/v1/sites/{tok}/@1/index.html" and "没有这样的版本" in vs["note"]
    v1 = await art(app, action="version", artifact_id=aid, version=1, file="game.js")
    assert "GAME_SECONDS = 30" in v1["content"] and {f["path"] for f in v1["files"]} == {"index.html", "style.css", "game.js", "manifest.json"}
    v2 = await art(app, action="version", artifact_id=aid, version=2)
    assert "+const GAME_SECONDS = 60;" in v2["diff_from_previous"]
    missing = await art(app, action="version", artifact_id=aid, version=9)
    assert "没有第 9 版" in missing["error"] and "照实说" in missing["error"]

    # @1/ 只读预览第一版：拿到旧 js；网页的页面数据只读（不写回）
    old_js = await client.get(f"/v1/sites/{tok}/@1/game.js")
    assert old_js.status == 200 and "GAME_SECONDS = 30" in await old_js.text() and old_js.headers["Content-Type"].startswith("text/javascript")
    old_page = await client.get(f"/v1/sites/{tok}/@1/index.html")
    body = await old_page.text()
    assert old_page.status == 200 and '"best": "4"' in body and 'U="",' in body
    assert (await client.get(f"/v1/sites/{tok}/@1/.storage.json")).status == 404
    assert (await client.get(f"/v1/sites/{tok}/@1/../../USER.md")).status in (404, 400)
    assert (await client.get(f"/v1/sites/{tok}/@7/index.html")).status == 404
    assert (await client.get(f"/v1/sites/{tok}/@1", allow_redirects=False)).headers["Location"] == f"/v1/sites/{tok}/@1/"

    # revert 到第 1 版：记成第 4 版，旧版本都还在，页面数据不丢
    rv = await art(app, action="revert", artifact_id=aid, version=1)
    assert rv["reverted_to"] == 1 and rv["version"] == 4 and "GAME_SECONDS = 30" in app.ws.path(f"sites/{tok}/game.js").read_text()
    assert "[900, 1100]" in app.ws.path(f"sites/{tok}/game.js").read_text() and app.ws.path(f"sites/{tok}/.storage.json").is_file()
    assert (await art(app, action="versions", artifact_id=aid))["total"] == 4
    assert "现在的样子" in (await art(app, action="revert", artifact_id=aid, version=4))["error"]


async def test_revert_removes_files_added_later(app):
    made = await make_game(app)
    aid, tok = made["artifact_id"], made["site_url"].split("/")[3]
    await art(app, action="edit", artifact_id=aid, files=[{"path": "extra.js", "content": "x=1"}])
    assert app.ws.path(f"sites/{tok}/extra.js").is_file()
    rv = await art(app, action="revert", artifact_id=aid, version=1)
    assert not app.ws.path(f"sites/{tok}/extra.js").exists() and {"file": "extra.js", "change": "deleted", "added": 0, "removed": 1} in rv["changed_files"]


async def test_text_artifact_versions_and_revert(app):
    made = await art(app, action="create_file", format="markdown", title="清单", content="# 清单\n- 牛奶\n")
    aid = made["artifact_id"]
    ed = await art(app, action="edit", artifact_id=aid, old_string="牛奶", new_string="鸡蛋")
    assert ed["version"] == 2 and "+- 鸡蛋" in ed["diff"]
    rv = await art(app, action="revert", artifact_id=aid, version=1)
    assert rv["version"] == 3 and "牛奶" in app.ws.path(app.artifacts._live(aid)["path"]).read_text()


async def test_docx_edit_reports_source_diff(app):
    made = await art(app, action="create_file", format="docx", title="周报", content="# 周报\n本周完成 A。\n")
    ed = await art(app, action="edit", artifact_id=made["artifact_id"], old_string="完成 A", new_string="完成 B")
    assert ed["changed_files"][0]["file"] == "source.json" and "完成 B" in ed["diff"] and ed["version"] == 2


# ---------- A12 ----------
@pytest.fixture
async def mgr(app, fake_llm):
    m = get_manager(app)
    m.interactive = True
    m.runtime_factory = FakeRuntime.start
    fake_llm.responder = lambda msgs, role, tools: (tool_call("browser__report", status="needs_input", reason="sign_in", summary="要登录")
                                                    if worker_of(tools) else "好的")
    yield m
    await m.shutdown()


async def _wait(mgr, tid):
    await asyncio.wait_for(mgr.entries[tid].run, 10)


def _last_task(app, mgr, tid):
    return app.db.one("SELECT task FROM subagents WHERE agent_id=?", (mgr.entries[tid].agent_id,))["task"]


async def test_continue_without_takeover_is_flagged_unverified(app, mgr):
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    out = await mgr.browse(ctx, {"task_id": "new", "task": "领好评返现", "title": "拼多多"})
    tid = out["task_id"]
    await _wait(mgr, tid)
    assert mgr.entries[tid].task.status == "needs_user" and "user_took_over" not in out
    # 用户问了别的问题，主 agent 把它当成「登录好了」续派
    again = await mgr.browse(ctx, {"task_id": tid, "task": "用户刚登录了，继续领返现"})
    assert again["accepted"] and again["user_took_over"] is False and "不要说他已经登录好了" in again["note"]
    assert _last_task(app, mgr, tid).startswith("[Familiar 记录：你停下等用户之后，他没有操作过这个窗口")
    await _wait(mgr, tid)
    # 这次用户真的在卡片上接管过（再交还），续派就不加这条
    await mgr.takeover(tid)
    await mgr.release(tid, mgr.entries[tid].task.takeover_id)
    third = await mgr.browse(ctx, {"task_id": tid, "task": "继续"})
    assert "user_took_over" not in third and "Core 记录" not in _last_task(app, mgr, tid)
    await _wait(mgr, tid)
