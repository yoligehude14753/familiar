# bugs-0.3.9.1 M7（MVP T7/T8 第 7 阶段「拿得出旧版 / 新版出来旧版还在」）：端上「历史版本」用的 RPC 与 HTTP：
# artifacts.versions（新的在前、kind / reverted_to / 一句话变化的结构 change、每版的 file）、artifacts.version（形状同 artifacts.get）、
# artifacts.revert（记成新的一版、previous 用来撤销）、/v1/artifacts/{id}/versions/{n}/file|preview；docx 改标题后旧版本还在。
# 跑：uv run pytest tests/test_artifact_versions_ui.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio
import io
import json
import zipfile

import pytest
from aiohttp.test_utils import TestClient, TestServer

from pam.entry.gateway import Gateway
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import ToolContext
from conftest import gw_tasks

INDEX = '<!doctype html><html><head></head><body><script src="game.js"></script></body></html>'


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


async def test_version_pick_by_commit(app):
    """r2 S30-F2：按 commit 取版本（稳定标识）；commit 和 version 都给时以 commit 为准；commit 不认识回 not_found。
    1000 次以上提交的位置漂移靠这个参数根治，不在测试里真造 1000 次提交。"""
    made = await art(app, action="create_app", title="计时器", files=[
        {"path": "index.html", "content": INDEX}, {"path": "game.js", "content": "const N = 1;\n"}])
    aid = made["artifact_id"]
    await art(app, action="edit", artifact_id=aid, file="game.js", old_string="= 1", new_string="= 2")
    vs = (await rpc(app).call("artifacts.versions", {"artifact_id": aid}))["versions"]
    oldest = vs[-1]
    assert oldest["version"] == 1 and isinstance(oldest["commit"], str) and oldest["commit"]
    one = await rpc(app).call("artifacts.version", {"artifact_id": aid, "commit": oldest["commit"], "version": 2})
    assert one["version"] == 1 and one["commit"] == oldest["commit"]  # commit 优先于位置号
    with pytest.raises(RpcError) as e:
        await rpc(app).call("artifacts.version", {"artifact_id": aid, "commit": "deadbeef"})
    assert e.value.code == "not_found"
    r = await rpc(app).call("artifacts.revert", {"artifact_id": aid, "commit": oldest["commit"]})
    assert r["reverted_to"] == 1 and r["previous_commit"] == vs[0]["commit"]


async def test_site_versions_list_preview_and_revert_with_undo(app, client):
    made = await art(app, action="create_app", title="打地鼠", files=[
        {"path": "index.html", "content": INDEX}, {"path": "game.js", "content": "const GAME_SECONDS = 30;\n"}])
    aid, tok = made["artifact_id"], made["site_url"].split("/")[3]
    await art(app, action="edit", artifact_id=aid, file="game.js", old_string="= 30", new_string="= 60")
    await art(app, action="edit", artifact_id=aid, files=[{"path": "extra.js", "content": "x=1\n"}])

    r = await rpc(app).call("artifacts.versions", {"artifact_id": aid})
    vs = r["versions"]
    assert r["total"] == 3 and [v["version"] for v in vs] == [3, 2, 1] and vs[0].get("current") and not vs[1].get("current")
    assert [v["kind"] for v in vs] == ["edited", "edited", "created"] and vs[2]["change"] == {}
    assert vs[1]["change"]["files"] == [{"file": "game.js", "change": "modified", "added": 1, "removed": 1}] and vs[1]["change"]["files_total"] == 1
    assert vs[0]["change"]["files"] == [{"file": "extra.js", "change": "added", "added": 1, "removed": 0}]
    assert all(isinstance(v["at"], int) and v["at"] > 1e12 for v in vs)
    f1 = vs[2]["file"]
    assert f1["viewer"] == "site" and f1["site_url"] == f"/v1/sites/{tok}/@1/index.html" and f1["url"] == f"/v1/artifacts/{aid}/versions/1/file"
    assert f1["files"] == 3 and f1["download_name"].endswith(".zip")  # index.html、game.js、manifest.json

    one = await rpc(app).call("artifacts.version", {"artifact_id": aid, "version": 1})
    assert one["binary"] and one["file"]["site_url"].endswith("/@1/index.html") and one["of"] == 3 and one["kind"] == "created" and "current" not in one

    # 下载第 1 版：整站 zip（没有后来加的 extra.js）；?inline=1 跳到 @1 只读预览
    z = await client.get(f"/v1/artifacts/{aid}/versions/1/file")
    names = zipfile.ZipFile(io.BytesIO(await z.read())).namelist()
    assert z.status == 200 and "game.js" in names and "extra.js" not in names
    jump = await client.get(f"/v1/artifacts/{aid}/versions/1/file?inline=1", allow_redirects=False)
    assert jump.status == 302 and jump.headers["Location"] == f"/v1/sites/{tok}/@1/index.html"
    assert (await client.get(f"/v1/artifacts/{aid}/versions/9/file")).status == 404
    assert (await client.get(f"/v1/artifacts/{aid}/versions/1/preview")).status == 404

    # 恢复为第 1 版：记成第 4 版，不弹确认；previous = 恢复前的第 3 版，撤销就是再恢复到它
    rv = await rpc(app).call("artifacts.revert", {"artifact_id": aid, "version": 1})
    assert rv == {"artifact_id": aid, "version": 4, "reverted_to": 1, "previous": 3, "previous_commit": vs[0]["commit"]}
    root = app.ws.path(f"sites/{tok}")
    assert "= 30" in (root / "game.js").read_text() and not (root / "extra.js").exists()
    top = (await rpc(app).call("artifacts.versions", {"artifact_id": aid}))["versions"][0]
    assert top["version"] == 4 and top["kind"] == "reverted" and top["reverted_to"] == 1 and top["current"]
    assert {d["file"]: d["change"] for d in top["change"]["files"]} == {"game.js": "modified", "extra.js": "deleted"}
    undo = await rpc(app).call("artifacts.revert", {"artifact_id": aid, "version": rv["previous"]})
    assert undo["version"] == 5 and "= 60" in (root / "game.js").read_text() and (root / "extra.js").is_file()

    with pytest.raises(RpcError) as e:
        await rpc(app).call("artifacts.revert", {"artifact_id": aid, "version": 5})
    assert e.value.code == "bad_request"
    for bad in (0, 99, "1", True):
        with pytest.raises(RpcError) as e:
            await rpc(app).call("artifacts.version", {"artifact_id": aid, "version": bad})
        assert e.value.code == "not_found"
    with pytest.raises(RpcError) as e:
        await rpc(app).call("artifacts.versions", {"artifact_id": "art_000000000000"})
    assert e.value.code == "not_found"


async def test_revert_emits_updated_and_refreshes_cards(app, monkeypatch):
    made = await art(app, action="create_file", format="markdown", title="清单", content="# 清单\n- 牛奶\n")
    aid = made["artifact_id"]
    await art(app, action="edit", artifact_id=aid, old_string="牛奶", new_string="鸡蛋")
    seen = []
    orig = app.bus.emit
    monkeypatch.setattr(app.bus, "emit", lambda name, payload, *a, **k: (seen.append((name, payload)), orig(name, payload, *a, **k))[1])
    v1 = await rpc(app).call("artifacts.version", {"artifact_id": aid, "version": 1})
    assert v1["binary"] is False and "牛奶" in v1["content"] and v1["file"]["ext"] == "md" and v1["file"]["url"].endswith("/versions/1/file")
    vs = (await rpc(app).call("artifacts.versions", {"artifact_id": aid}))["versions"]
    assert vs[0]["change"]["files"][0]["file"].endswith(".md") and vs[0]["change"]["files"][0]["added"] == 1
    await rpc(app).call("artifacts.revert", {"artifact_id": aid, "version": 1})
    assert "牛奶" in app.ws.path(app.artifacts._live(aid)["path"]).read_text()
    assert ("artifacts.updated", {"artifact_id": aid, "change": "updated"}) in seen


async def test_docx_versions_survive_title_rename_and_old_file_preview(app, client):
    made = await art(app, action="create_file", format="docx", title="周报", content="# 周报\n本周完成 A。\n")
    aid = made["artifact_id"]
    await art(app, action="edit", artifact_id=aid, old_string="完成 A", new_string="完成 B")
    await art(app, action="edit", artifact_id=aid, title="第 45 周周报")
    row = app.artifacts._live(aid)
    assert row["path"].endswith("第 45 周周报.docx")

    vs = (await rpc(app).call("artifacts.versions", {"artifact_id": aid}))["versions"]
    assert [v["version"] for v in vs] == [3, 2, 1]  # 改了文件名，前两版还在
    assert vs[0]["change"] == {"title": True} and vs[1]["change"] == {"lines": {"added": 1, "removed": 1}}
    f1 = vs[2]["file"]
    assert f1["name"] == "周报.docx" and f1["preview_url"] == f"/v1/artifacts/{aid}/versions/1/preview" and f1["size"] > 0

    pv = await client.get(f1["preview_url"])
    html = await pv.text()
    assert pv.status == 200 and "完成 A" in html and "完成 B" not in html and "script-src" not in pv.headers["Content-Security-Policy"]
    raw = await client.get(f1["url"])
    body = await raw.read()
    assert raw.status == 200 and body[:2] == b"PK" and len(body) == f1["size"] and "attachment" in raw.headers["Content-Disposition"]
    head = await client.head(f1["url"])
    assert head.status == 200
    for n in (1, 3):
        one = await rpc(app).call("artifacts.version", {"artifact_id": aid, "version": n})
        assert one["binary"] and one["file"]["preview_url"] == f"/v1/artifacts/{aid}/versions/{n}/preview"
        assert one["change"] == ({} if n == 1 else {"title": True})  # 同 artifacts.versions 那一项，单版页照样写一句话

    # 恢复第 1 版：内容回到「完成 A」，标题和文件名按现在的；记成第 4 版
    rv = await rpc(app).call("artifacts.revert", {"artifact_id": aid, "version": 1})
    assert rv["version"] == 4 and rv["previous"] == 3
    from docx import Document

    text = "\n".join(p.text for p in Document(str(app.ws.path(app.artifacts._live(aid)["path"]))).paragraphs)
    assert "完成 A" in text and app.artifacts._live(aid)["title"] == "第 45 周周报"
    spec = json.loads(app.ws.path(f".artifact_specs/{aid}.json").read_text())
    assert "完成 A" in spec["content"] and spec["title"] == "第 45 周周报" and spec["old_paths"]
    # 再改一次：从恢复后的内容接着改（spec 一起换回了）
    ed = await art(app, action="edit", artifact_id=aid, old_string="完成 A", new_string="完成 C")
    assert ed["version"] == 5


async def test_pptx_change_reports_slides(app):
    slides = [{"title": "封面"}, {"title": "进展", "bullets": ["A"]}, {"title": "计划", "bullets": ["B"]}]
    made = await art(app, action="create_file", format="pptx", title="复盘", slides=slides)
    aid = made["artifact_id"]
    await art(app, action="edit", artifact_id=aid, old_string="A", new_string="A2")
    await art(app, action="edit", artifact_id=aid, slides=[*slides, {"title": "附录"}], accent="#FF0000")
    vs = (await rpc(app).call("artifacts.versions", {"artifact_id": aid}))["versions"]
    assert vs[1]["change"]["pages"] == {"unit": "slides", "changed": [2], "added": 0, "removed": 0}
    assert vs[0]["change"]["pages"]["added"] == 1 and vs[0]["change"]["style"] is True
    assert vs[0]["file"]["preview_url"].endswith("/versions/3/preview")


async def test_versions_empty_without_git(app):
    made = await art(app, action="create_file", format="markdown", title="无版本", content="x\n")
    import shutil

    shutil.rmtree(app.ws.git_dir)
    r = await rpc(app).call("artifacts.versions", {"artifact_id": made["artifact_id"]})
    assert r["versions"] == [] and r["total"] == 0
