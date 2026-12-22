# T-417：产物的高风险路径——分享链接看不到旧版、同一个产物同时改两次都不丢、生成到一半被停下不留文件、
# 回收站关着时删除就是彻底删、目标一圈圈推进时改过的文件跟着进展消息走。（Windows 壳走浏览器下载见 web/test/windowsShell.test.ts）
# 跑：uv run pytest tests/test_artifact_risky_paths.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio
import json
import threading

import pytest

import pam.works.builders as b
from pam.store.db import now
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import ToolContext

from test_gateway import client  # noqa: F401  （client 是夹具）

# 分享链接是发给别人的：access.open_base 默认不给局域网 / tailnet 地址（http://192.168.x.x 只有同一张 Wi-Fi 里打得开），
# 所以要有一个对外入口（https 公网）；局域网地址照旧配着，用来证明它不会被拼进分享链接。
# 没有对外入口时按契约回 no_public_base、不给 /#/artifacts?a=… 和 /v1/shared/<tok> 这种裸路径。
@pytest.fixture(autouse=True)
def _lan_base(app):
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.1.20"]
    app.cfg.internet_url = "https://familiar.example.org"  # 分享链接要一个对外入口：局域网地址不再当作分享地址（open_base 默认跳过 lan）

INDEX = '<!doctype html><html><head></head><body>第一版</body></html>'


def rpc(app):
    return Rpc(app, background=lambda c: None)


async def art(app, session_id="main", **a):
    out = await app.tool_executor.exec_tool("c", "artifact", a, ToolContext(session_id=session_id, origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    return json.loads(out["content"])


def gated(monkeypatch, fmt="docx"):
    """把 fmt 的生成换成等闸门开了再生成；entered 是进了生成，done 是写完了。"""
    gate, entered, done = threading.Event(), threading.Event(), threading.Event()
    orig = b.BUILD[fmt]

    def slow(app, spec, out):
        entered.set()
        gate.wait(10)
        try:
            return orig(app, spec, out)
        finally:
            done.set()

    monkeypatch.setitem(b.BUILD, fmt, slow)
    return gate, entered, done


async def test_share_link_only_shows_current_version(app, client):  # noqa: F811
    site = await art(app, action="create_app", title="记账", files=[{"path": "index.html", "content": INDEX}])
    await art(app, action="edit", artifact_id=site["artifact_id"], file="index.html", old_string="第一版", new_string="第二版")
    share = (await rpc(app).call("artifacts.share", {"artifact_id": site["artifact_id"], "link": True}))["share_path"]
    page = await client.get(share + "/")
    assert page.status == 200 and "第二版" in await page.text()
    old = await client.get(share + "/@1/index.html")
    assert old.status == 404 and "第一版" not in await old.text()

    doc = app.artifacts.create("周报", "旧的一句", "markdown", session_id="main")
    share = (await rpc(app).call("artifacts.share", {"artifact_id": doc["artifact_id"], "link": True}))["share_path"]
    await art(app, action="edit", artifact_id=doc["artifact_id"], old_string="旧的一句", new_string="新的一句")
    assert "新的一句" in await (await client.get(share)).text()
    assert (await client.get(share + "/versions/1/file")).status == 404


async def test_two_edits_at_once_both_land(app, monkeypatch):
    made = await art(app, action="create_file", format="docx", title="计划", content="# 计划\n周一做甲。\n周二做乙。\n")
    aid = made["artifact_id"]
    gate, entered, _ = gated(monkeypatch)
    one = asyncio.create_task(art(app, action="edit", artifact_id=aid, old_string="做甲", new_string="做丙"))
    two = asyncio.create_task(art(app, action="edit", artifact_id=aid, old_string="做乙", new_string="做丁"))
    await asyncio.to_thread(entered.wait, 10)
    for _ in range(20):
        await asyncio.sleep(0)
    assert b._EDIT_LOCKS[aid][1] == 2  # 第二次在排队，没跟第一次一起读旧的 spec
    gate.set()
    r1, r2 = await asyncio.gather(one, two)
    assert "error" not in r1 and "error" not in r2
    content = b.load_spec(app, aid)["content"]
    assert "做丙" in content and "做丁" in content
    vs = (await rpc(app).call("artifacts.versions", {"artifact_id": aid}))["versions"]
    assert vs[0]["version"] == 3 and aid not in b._EDIT_LOCKS
    assert not list(app.ws.path("outputs").glob(".*.part"))


async def test_stop_while_generating_leaves_nothing(app, monkeypatch):
    gate, entered, done = gated(monkeypatch)
    task = asyncio.create_task(art(app, action="create_file", format="docx", title="停下的报告", content="# 报告\n正文。\n"))
    await asyncio.to_thread(entered.wait, 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gate.set()  # 线程里的生成停不住：等它写完
    await asyncio.to_thread(done.wait, 10)
    for _ in range(20):
        await asyncio.sleep(0)
    assert not list(app.ws.path("outputs").glob("停下的报告*")) and not app.db.all("SELECT 1 FROM artifacts WHERE title='停下的报告'")
    again = await art(app, action="create_file", format="docx", title="停下的报告", content="# 报告\n正文。\n")
    assert app.artifacts._live(again["artifact_id"])["path"] == "outputs/停下的报告.docx"  # 没变成「(2)」

    made = await art(app, action="create_file", format="docx", title="改到一半", content="# 改\n原文。\n")
    gate, entered, done = gated(monkeypatch)
    task = asyncio.create_task(art(app, action="edit", artifact_id=made["artifact_id"], old_string="原文", new_string="新文"))
    await asyncio.to_thread(entered.wait, 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gate.set()
    await asyncio.to_thread(done.wait, 10)
    for _ in range(20):
        await asyncio.sleep(0)
    assert "原文" in b.load_spec(app, made["artifact_id"])["content"] and not list(app.ws.path("outputs").glob(".*.part"))
    assert made["artifact_id"] not in b._EDIT_LOCKS


async def test_delete_with_trash_off_is_permanent(app, client):  # noqa: F811
    app.modules.set("trash", False)
    made = await art(app, action="create_file", format="docx", title="要删的", content="# 删\n")
    aid = made["artifact_id"]
    path = app.artifacts._live(aid)["path"]
    share = (await rpc(app).call("artifacts.share", {"artifact_id": aid, "link": True}))["share_path"]
    with pytest.raises(RpcError) as e:
        await rpc(app).call("artifacts.trash", {"artifact_id": aid})
    assert e.value.code == "module_disabled" and app.artifacts._live(aid)  # 端上退回确认框，产物还在
    assert await rpc(app).call("artifacts.remove", {"artifact_id": aid}) == {}
    assert app.db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (aid,))["deleted"] == 1
    assert not app.ws.path(path).exists() and b.load_spec(app, aid) is None
    assert (await client.get(share)).status == 404
    assert aid not in [x["artifact_id"] for x in (await rpc(app).call("artifacts.list", {}))["artifacts"]]
    with pytest.raises(RpcError) as e:
        await rpc(app).call("trash.restore", {"artifact_id": aid})
    assert e.value.code in ("module_disabled", "not_found")


def test_goal_artifact_keeps_goal_and_rides_progress_when_edited(app, monkeypatch):
    import pam.initiative.proactive_settings as ps

    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: False)
    g = app.goals.create("写完毕业论文")
    gid = g["goal_id"]
    app.loops.start(gid, every="interval@1h", done_when="定稿")
    g = app.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,))
    r1 = app.session_store.new_session("task", title="第一圈", parent_id=gid, context={"goal_id": gid, "loop_run": "r1"})
    aid = app.artifacts.create("论文草稿", "# 第一章", "markdown", session_id=r1)["artifact_id"]
    t = now()

    def cards_of_last():
        m = app.db.one("SELECT message_id FROM messages WHERE meta LIKE '%goal_loop%' ORDER BY created_at DESC, rowid DESC LIMIT 1")
        return [json.loads(r["data"])["artifact_id"] for r in app.db.all("SELECT data FROM presentations WHERE message_id=? AND kind='file'", (m["message_id"],))]

    assert app.loops._deliver(g, "第一章写好了", t) and cards_of_last() == [aid]
    app.session_store.delete_session(r1)  # 每圈的内部会话会被清掉
    r2 = app.session_store.new_session("task", title="第二圈", parent_id=gid, context={"goal_id": gid, "loop_run": "r2"})
    monkeypatch.setattr(b, "now", lambda: t + 600)
    out = asyncio.run(art(app, session_id=r2, action="edit", artifact_id=aid, old_string="# 第一章", new_string="# 第一章\n# 第二章"))
    assert out["artifact_id"] == aid and "error" not in out
    assert app.loops._deliver(g, "第二章也写好了", t + 1801) and cards_of_last() == [aid]  # 改过的文件跟着这一句
    assert app.loops._deliver(g, "在校对", t + 3602) and cards_of_last() == []  # 没再动：不重复带
    got = asyncio.run(rpc(app).call("artifacts.get", {"artifact_id": aid}))
    assert got["source"] == {"kind": "goal", "goal_id": gid, "title": "写完毕业论文", "gone": False}
    made = asyncio.run(rpc(app).call("goals.get", {"goal_id": gid}))["goals"][0]["artifacts"]
    assert [x["artifact_id"] for x in made] == [aid]
