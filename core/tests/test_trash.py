# 产物回收站（ART-05）：trash / trashed / restore / purge_expired 以及 RPC trash.list / trash.restore
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin
from task_run_helpers import run_task

import asyncio
import json
from datetime import datetime

import pytest

from conftest import mk

from pam.works.artifacts import TRASH_DAYS, TRASHED_AT
from pam.works.builders import SPEC_DIR, tool_create_file, tool_create_web_static
from pam.store.db import now
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.tasking.tasks import INTERNAL_KINDS, Scheduler
from pam.base.tool_api import ToolContext

# 分享链接是发给别人的：access.open_base 默认不给局域网 / tailnet 地址（http://192.168.x.x 只有同一张 Wi-Fi 里打得开），
# 所以要有一个对外入口（https 公网）；局域网地址照旧配着，用来证明它不会被拼进分享链接。
# 没有对外入口时按契约回 no_public_base、不给 /#/artifacts?a=… 和 /v1/shared/<tok> 这种裸路径。
@pytest.fixture(autouse=True)
def _lan_base(app):
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.1.20"]
    app.cfg.internet_url = "https://familiar.example.org"  # 分享链接要一个对外入口：局域网地址不再当作分享地址（open_base 默认跳过 lan）


async def _create_artifact(app):
    """在 app 里造一个真实产物，用 artifacts.create。"""
    a = app.artifacts.create("测试文档", "# hello", kind="markdown", session_id="main")
    return a


async def call(app, method, **params):
    rpc = Rpc(app, asyncio.create_task)
    return await rpc.call(method, params)


@pytest.mark.asyncio
async def test_trash_restore_rpc(app):
    """移进回收站 → RPC list 能看到 → RPC restore 恢复 → list 变空。"""
    app.modules.set("trash", True)
    a = await _create_artifact(app)
    aid = a["artifact_id"]

    # 移进回收站
    r = await call(app, "artifacts.trash", artifact_id=aid)
    assert r["artifact_id"] == aid and r["title"] == a["title"]
    assert r["trashed_at"] > 1e12
    assert r["purge_after"] - r["trashed_at"] == TRASH_DAYS * 86400 * 1000
    assert app.ws.path(a["path"]).is_file()
    assert aid not in [x["artifact_id"] for x in (await call(app, "artifacts.list"))["artifacts"]]

    # RPC list
    lst = await call(app, "trash.list")
    ids = [x["artifact_id"] for x in lst["items"]]
    assert aid in ids
    item = next(x for x in lst["items"] if x["artifact_id"] == aid)
    assert item["purge_after"] > item["trashed_at"]
    assert lst["retention_days"] == TRASH_DAYS  # 前端说明文字的天数从这里取

    # RPC restore
    res = await call(app, "trash.restore", artifact_id=aid)
    assert res["restored"] is True
    assert app.db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (aid,))["deleted"] == 0
    assert app.db.kv_get(TRASHED_AT + aid) is None

    # list 变空
    lst2 = await call(app, "trash.list")
    assert aid not in [x["artifact_id"] for x in lst2["items"]]


@pytest.mark.asyncio
async def test_trash_purge_expired(app):
    """超过 30 天的产物被 purge_expired 清掉。"""
    import time
    from pam.works.artifacts import TRASHED_AT

    a = await _create_artifact(app)
    aid = a["artifact_id"]

    app.artifacts.trash(aid)
    # 假装移进时间是 31 天前
    old_ts = time.time() - (TRASH_DAYS + 1) * 86400
    app.db.kv_set(TRASHED_AT + aid, str(old_ts))

    n = app.artifacts.purge_expired()
    assert n == 1

    # 产物应已彻底删除（deleted=1）
    row = app.db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (aid,))
    assert row["deleted"] == 1


@pytest.mark.asyncio
async def test_trash_restore_missing_file(app):
    """文件被删后恢复失败返回 gone 错误。"""
    app.modules.set("trash", True)
    a = await _create_artifact(app)
    aid = a["artifact_id"]
    app.artifacts.trash(aid)

    # 把文件删掉
    app.ws.path(a["path"]).unlink()

    from pam.base.rpc_base import RpcError
    with pytest.raises(RpcError) as ei:
        await call(app, "trash.restore", artifact_id=aid)
    assert ei.value.code == "gone"


async def test_trash_on_by_default(app):
    """没动过开关的 Core：删除产物直接进回收站、能恢复，每天的过期清理也已排上。"""
    assert app.modules.enabled("trash")
    a = await _create_artifact(app)
    aid = a["artifact_id"]
    await call(app, "artifacts.trash", artifact_id=aid)
    assert [x["artifact_id"] for x in (await call(app, "trash.list"))["items"]] == [aid]
    assert (await call(app, "trash.restore", artifact_id=aid))["restored"] is True
    assert app.tasks.get("heartbeat-trash-purge")["next_run_at"] > now()


@pytest.mark.parametrize("method", ["artifacts.trash", "trash.list", "trash.restore"])
async def test_trash_rpc_registration_and_module_gate(app, method):
    assert Rpc(app, asyncio.create_task).has(method)
    assert app.modules.owner_of_rpc(method) == "trash"
    assert app.modules.specs["trash"].default is True  # 删除产物默认进回收站（可恢复的操作不先确认）
    app.modules.set("trash", False)
    a = await _create_artifact(app)
    app.artifacts.trash(a["artifact_id"])
    app.db.kv_set(TRASHED_AT + a["artifact_id"], str(now() - (TRASH_DAYS + 1) * 86400))
    with pytest.raises(RpcError) as exc:
        await call(app, method, artifact_id=a["artifact_id"])
    assert exc.value.code == "module_disabled"
    assert app.db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (a["artifact_id"],))["deleted"] == 2
    assert app.ws.path(a["path"]).is_file()


@pytest.mark.parametrize("method", ["artifacts.trash", "artifacts.remove"])
async def test_trash_rpc_missing_artifact(app, method):
    app.modules.set("trash", True)
    with pytest.raises(RpcError) as exc:
        await call(app, method, artifact_id="missing")
    assert exc.value.code == "not_found"
    with pytest.raises(RpcError) as exc:
        await call(app, method)
    assert exc.value.code == "bad_request"


async def test_trashed_artifact_stays_unreadable(app):
    app.modules.set("trash", True)
    a = await _create_artifact(app)
    aid = a["artifact_id"]
    token = app.artifacts.share(aid, link=True)["share_path"].rsplit("/", 1)[1]
    await call(app, "artifacts.trash", artifact_id=aid)
    for method in ("artifacts.get", "artifacts.pin", "artifacts.share", "files.archive", "artifacts.trash"):
        with pytest.raises(RpcError) as exc:
            await call(app, method, artifact_id=aid)
        assert exc.value.code == "not_found"
    with pytest.raises(KeyError):
        await app.artifacts.export(aid, "original")
    assert app.artifacts.shared(token) is None
    await call(app, "trash.restore", artifact_id=aid)
    assert (await call(app, "artifacts.get", artifact_id=aid))["content"] == "# hello"
    assert app.artifacts.shared(token) is None  # 恢复后旧分享链接不复活（T-144）


@pytest.mark.parametrize("trashed", [False, True])
async def test_permanent_remove_generated_artifact(app, trashed):
    a = await tool_create_file(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
                               {"format": "docx", "title": "永久删除", "content": "# hello"})
    aid = a["artifact_id"]
    path = app.ws.path(app.artifacts._live(aid)["path"])
    spec = app.ws.path(f"{SPEC_DIR}/{aid}.json")
    assert path.is_file() and spec.is_file()
    if trashed:
        app.modules.set("trash", True)
        await call(app, "artifacts.trash", artifact_id=aid)
        app.modules.set("trash", False)
    assert await call(app, "artifacts.remove", artifact_id=aid) == {}
    assert app.db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (aid,))["deleted"] == 1
    assert app.db.kv_get(TRASHED_AT + aid) is None
    assert not path.exists() and not spec.exists()
    with pytest.raises(RpcError) as exc:
        await call(app, "artifacts.remove", artifact_id=aid)
    assert exc.value.code == "not_found"


@pytest.mark.parametrize("cleanup", ["artifacts.remove", "scheduled"])
@pytest.mark.parametrize("retained_deleted", [0, 2])
@pytest.mark.parametrize("resource", ["file", "site"])
async def test_cleanup_keeps_shared_retained_file(app, cleanup, retained_deleted, resource):
    app.modules.set("trash", True)
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    if resource == "site":
        a = await tool_create_web_static(app, ctx, {"title": "共享网页", "files": [
            {"path": "index.html", "content": "<h1>home</h1>"},
            {"path": "retained.html", "content": "<h1>retained</h1>"}]})
    else:
        a = await tool_create_file(app, ctx, {"format": "docx", "title": "共享文件", "content": "# retained"})
    aid = a["artifact_id"]
    path = app.artifacts._live(aid)["path"]
    app.artifacts.trash(aid)
    if resource == "site":
        path = path.rsplit("/", 1)[0] + "/retained.html"
    retained = app.artifacts.register(path)
    if retained_deleted == 2:
        app.artifacts.trash(retained["artifact_id"])
    app.db.kv_set(TRASHED_AT + aid, str(now() - (TRASH_DAYS + 1) * 86400))
    if cleanup == "scheduled":
        run = await run_task(app, 'heartbeat-trash-purge', trigger='scheduled')
        assert run["status"] == "succeeded" and json.loads(run["result"]) == {"purged": 1}
    else:
        await call(app, cleanup, artifact_id=aid)
    assert app.db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (aid,))["deleted"] == 1
    assert app.db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (retained["artifact_id"],))["deleted"] == retained_deleted
    assert app.ws.path(path).is_file()
    if retained_deleted == 2:
        app.artifacts.restore(retained["artifact_id"])
    assert (await app.artifacts.export(retained["artifact_id"], "original"))["path"] == path


async def test_trash_purge_builtin_and_module_switch(app, fake_llm):
    jid = "heartbeat-trash-purge"
    app.modules.set("trash", False)
    job = app.tasks.get(jid)
    assert job["kind"] == "trash_purge" and job["is_heartbeat"]
    assert job["schedule_key"] == "daily@03:00"
    assert job["kind"] in INTERNAL_KINDS
    assert app.modules.owner_of_job(job["kind"], jid) == "trash"
    assert jid not in {t["job_id"] for t in app.tasks.visible()}
    app.tasks.ensure_builtin()
    assert app.db.one("SELECT COUNT(*) AS n FROM tasks WHERE kind='trash_purge'")["n"] == 1
    at = datetime(2026, 11, 9, 2, 59, tzinfo=app.tasks.tz).timestamp()
    nxt = app.tasks.compute_next(job["schedule_key"], at)
    assert datetime.fromtimestamp(nxt, tz=app.tasks.tz).isoformat() == datetime(2026, 11, 9, 3, tzinfo=app.tasks.tz).isoformat()
    a = await _create_artifact(app)
    aid = a["artifact_id"]
    app.artifacts.trash(aid)
    app.db.kv_set(TRASHED_AT + aid, str(now() - (TRASH_DAYS + 1) * 86400))
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=1 WHERE job_id=?", (jid,))
    assert jid not in {t["job_id"] for t in app.tasks.due()}
    run = await run_task(app, jid, trigger='manual')
    assert json.loads(run["result"]) == {"skipped": "modules.trash = false"}
    assert app.db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (aid,))["deleted"] == 2
    app.modules.set("trash", True)
    assert app.tasks.get(jid)["next_run_at"] > now()
    assert jid not in {t["job_id"] for t in app.tasks.due()}
    app.modules.set("trash", False)
    assert app.ws.path(a["path"]).is_file()
    assert not fake_llm.calls


async def test_scheduled_trash_purge_only_expired(app, monkeypatch, fake_llm):
    app.modules.set("trash", True)
    t = now()
    monkeypatch.setattr("pam.works.artifacts.now", lambda: t)
    generated = await tool_create_file(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
                                       {"format": "docx", "title": "到期清理", "content": "# expired"})
    expired = app.artifacts._live(generated["artifact_id"])
    retained = await _create_artifact(app)
    active = await _create_artifact(app)
    app.artifacts.trash(expired["artifact_id"])
    app.artifacts.trash(retained["artifact_id"])
    cutoff = t - TRASH_DAYS * 86400
    app.db.kv_set(TRASHED_AT + expired["artifact_id"], str(cutoff))
    app.db.kv_set(TRASHED_AT + retained["artifact_id"], str(cutoff + 1))
    app.db.kv_set(TRASHED_AT + active["artifact_id"], str(cutoff - 1))
    jid = "heartbeat-trash-purge"
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=? WHERE job_id=?", (t, jid))
    scheduler = mk(app, Scheduler)
    claimed = scheduler.claim(at=t)
    rid = next(rid for rid in claimed if app.db.one("SELECT job_id FROM task_runs WHERE run_id=?", (rid,))["job_id"] == jid)
    await scheduler._run(rid)
    run = app.tasks.runs(jid)[0]
    assert run["status"] == "succeeded" and run["trigger"] == "scheduled"
    assert json.loads(run["result"]) == {"purged": 1}
    assert run["message_id"] is None and not fake_llm.calls
    assert app.tasks.get(jid)["next_run_at"] > t
    assert app.db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (expired["artifact_id"],))["deleted"] == 1
    assert app.db.kv_get(TRASHED_AT + expired["artifact_id"]) is None
    assert not app.ws.path(expired["path"]).exists()
    assert not app.ws.path(f"{SPEC_DIR}/{expired['artifact_id']}.json").exists()
    for a, deleted in ((retained, 2), (active, 0)):
        assert app.db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (a["artifact_id"],))["deleted"] == deleted
        assert app.ws.path(a["path"]).is_file()
    assert app.artifacts.purge_expired() == 0



@pytest.mark.asyncio
async def test_trashed_file_not_reregistered_by_collect(app):
    """bugs-0.3.9.2 N12：回收站里的文件还在 artifacts/ 下；下一轮回复结束的 collect 碰到它，不能再登记成一条新产物（标题还露 art id）。"""
    a = await _create_artifact(app)
    aid, rel = a["artifact_id"], a["path"]
    since = now() - 5
    app.artifacts.trash(aid)
    app.ws.path(rel).touch()
    assert app.artifacts.collect("main", since, written={rel}) == []
    assert [r["artifact_id"] for r in app.db.all("SELECT * FROM artifacts WHERE path=?", (rel,))] == [aid]
    assert (await call(app, "artifacts.list"))["artifacts"] == []
    app.artifacts.restore(aid)
    assert [x["artifact_id"] for x in (await call(app, "artifacts.list"))["artifacts"]] == [aid]
