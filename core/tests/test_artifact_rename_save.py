# 产物重命名（T-414，DEC-110）与保存失败不静默（T-415）：
# artifacts.rename 只改标题、文件名和下载名跟着变、内容不动；模型只给 title 也能改登记来的二进制文件；
# 记版本失败（版本库被锁、出错）时工具结果和 artifacts.revert 带 version_error；做网页遇到写盘错误不留半个目录；
# 网页数据存盘：超过上限 413、磁盘满 507，页面里的存储垫片当场抛 QuotaExceededError、存盘失败给提示。
# 跑：uv run pytest tests/test_artifact_rename_save.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio
import errno
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from pam.works import builders
from pam.works.builders import SITE_STORE_MAX, SITES_DIR, STORAGE_SHIM
from pam.entry.gateway import Gateway
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import ToolContext
from conftest import gw_tasks

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


@pytest.fixture
async def client(app, monkeypatch):
    monkeypatch.setattr("pam.identity.trust.bearer", lambda req, app, cookie=None: {"platform": "web"})
    gw = Gateway(app)
    async with TestClient(TestServer(gw.make_app())) as c:
        yield c
        for t in list(gw_tasks()):
            t.cancel()
        await asyncio.gather(*gw_tasks(), return_exceptions=True)


async def art(app, **a):
    out = await app.tool_executor.exec_tool("c", "artifact", a, ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    return json.loads(out["content"])


def rpc(app):
    return Rpc(app, background=lambda c: None)


async def test_rename_changes_title_and_download_name_only(app, client):
    aid = app.artifacts.create("周报", "# 周报\n内容", "markdown")["artifact_id"]
    path = app.artifacts._live(aid)["path"]
    events = []
    app.bus.observe(lambda ev: events.append((ev["event"], ev["payload"])))
    r = await rpc(app).call("artifacts.rename", {"artifact_id": aid, "title": "  第 46 周   周报 "})
    assert r["title"] == "第 46 周 周报" and r["file"]["name"] == r["file"]["download_name"] == "第 46 周 周报.md"
    got = await rpc(app).call("artifacts.get", {"artifact_id": aid})
    assert got["title"] == "第 46 周 周报" and got["content"] == "# 周报\n内容" and got["file"]["name"] == "第 46 周 周报.md"
    assert app.artifacts._live(aid)["path"] == path  # 盘上的文件不改名
    listed = next(a for a in (await rpc(app).call("artifacts.list", {}))["artifacts"] if a["artifact_id"] == aid)
    assert listed["title"] == "第 46 周 周报" and listed["name"] == "第 46 周 周报.md"
    assert any(ev == "artifacts.updated" and d.get("change") == "renamed" for ev, d in events)
    resp = await client.get(f"/v1/artifacts/{aid}/file")
    assert resp.status == 200 and "%E7%AC%AC%2046%20%E5%91%A8%20%E5%91%A8%E6%8A%A5.md" in resp.headers["Content-Disposition"]
    for bad in ("", "   ", "长" * 81):
        with pytest.raises(RpcError) as e:
            await rpc(app).call("artifacts.rename", {"artifact_id": aid, "title": bad})
        assert e.value.code == "bad_request"
    app.artifacts.remove(aid)
    with pytest.raises(RpcError) as e:
        await rpc(app).call("artifacts.rename", {"artifact_id": aid, "title": "x"})
    assert e.value.code == "not_found"


async def test_model_can_retitle_registered_binary(app):
    p = app.ws.path("outputs/shot.png")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(PNG)
    aid = app.artifacts.register("outputs/shot.png", title="shot")["artifact_id"]
    r = await art(app, action="edit", artifact_id=aid, title="首页截图")
    assert "error" not in r, r
    assert app.artifacts._live(aid)["title"] == "首页截图" and app.artifacts.file_info(app.artifacts._live(aid))["name"] == "首页截图.png"
    assert p.read_bytes() == PNG
    bad = await art(app, action="edit", artifact_id=aid, title="x", content="y")
    assert "error" in bad and "只给 title" in bad["error"]


def test_workspace_version_reports_failure_not_empty(app):
    ws = app.ws
    assert ws.version("nothing changed") is None
    ws.path("notes.md").write_text("a")
    assert ws.version("note") is None and ws.log(1)[0].endswith("note")
    ws.path("notes.md").write_text("b")
    lock = ws.git_dir / "index.lock"
    lock.write_text("")
    try:
        err = ws.version("locked")
    finally:
        lock.unlink()
    assert err and "没记进历史版本" in err


async def test_version_failure_is_reported_to_model_and_ui(app, monkeypatch):
    made = await art(app, action="create_file", format="markdown", title="清单", content="- a")
    assert "version_error" not in made
    aid = made["artifact_id"]
    edited = await art(app, action="edit", artifact_id=aid, content="- a\n- b")
    assert "version_error" not in edited
    async def afail(msg, paths=None):
        return "版本库出错，这一版没记进历史版本"

    monkeypatch.setattr(app.ws, "version", lambda msg, paths=None: "版本库出错，这一版没记进历史版本")
    monkeypatch.setattr(app.ws, "aversion", afail)  # 协程里记版本走 aversion（提交线程）
    bad = await art(app, action="edit", artifact_id=aid, content="- c")
    assert "没记进历史版本" in bad["version_error"] and "照实告诉用户" in bad["version_error"]
    created = app.artifacts.create("草稿", "x", "markdown")
    assert "没记进历史版本" in created["version_error"]
    rv = await rpc(app).call("artifacts.revert", {"artifact_id": aid, "version": 1})
    assert rv["version_error"] == "版本库出错，这一版没记进历史版本"
    assert app.ws.path(app.artifacts._live(aid)["path"]).read_text() == "- a"  # 内容照样换回去了


async def test_create_web_disk_error_leaves_no_half_site(app, monkeypatch):
    def full(*a, **k):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(builders, "write_site_files", full)
    before = set(app.ws.path(SITES_DIR).iterdir()) if app.ws.path(SITES_DIR).is_dir() else set()
    r = await art(app, action="create_web", title="页", files=[{"path": "index.html", "content": "<p>x</p>"}])
    assert "磁盘满了" in r["error"]
    after = set(app.ws.path(SITES_DIR).iterdir()) if app.ws.path(SITES_DIR).is_dir() else set()
    assert after == before
    assert not app.db.one("SELECT 1 AS x FROM artifacts WHERE title='页'")


async def test_site_storage_errors_are_visible(app, client, monkeypatch):
    made = await art(app, action="create_web", title="记账", files=[{"path": "index.html", "content": "<html><head></head><body>x</body></html>"}])
    key = made["site_url"].split("/")[3]
    url = f"/v1/sites/{key}/.storage"
    assert (await client.post(url, data='{"a":"1"}')).status == 204
    assert (await client.post(url, data="x" * (SITE_STORE_MAX + 10))).status == 413
    assert (await client.post(url, data="[1]")).status == 400

    def full(root, raw):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(builders, "site_store_write", full)
    assert (await client.post(url, data='{"a":"2"}')).status == 507
    page = await (await client.get(made["site_url"])).text()
    assert "QuotaExceededError" in page and "磁盘满了，这页的数据没存上" in page and '"a": "1"' in page
    assert "%" not in STORAGE_SHIM.replace("%s", "").replace("%%", "")
