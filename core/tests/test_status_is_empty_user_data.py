# 契约 3「空白新库」的判据（S-ISEMPTY）：不只是 messages + memory_claims——清掉过消息的机器不是空白机。
# 换主机时的「自动带走」只在空白目标机上写包（core.status.is_empty → data.import 免验证），判窄了会整库覆盖目标机的
# 作品 / 目标 / 定时任务 / 待办 / 上传件。这里钉住三件事：每类数据单独存在时 is_empty 必须为 false；chat.clear 之后
# （消息清了、作品还在）仍为 false；真正的新装空白机为 true（主聊天那一行、内置心跳作业、模板文件都不算）。
# core.status 和 data.import 共用 user_data_probe。core.status 读完库后再检查上传包、记忆文件。
import asyncio
import shutil
import threading

import pytest

import pam.datalife.data_controls as dc
from pam.base.rpc_base import RpcError
from pam.conf import pre_rename_migration
from pam.entry import status_rpc
from pam.entry.rpc import Rpc
from pam.jobs import resources
from pam.store import tables as _tb
from pam.store.db import ControlReadBusy, READ_POOL
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）
from test_uploads import upload

pytestmark = pytest.mark.cfg(modules={"data_controls": True})  # 数据控制默认关


@pytest.fixture(autouse=True)
def _module_on(app):
    app.modules.set("data_controls", True)


async def rpc(client, app):  # noqa: F811
    tok = (await login(client, app))["access_token"]
    w, _ = await connect(client, tok)
    return tok, w


async def up(client, tok, data: bytes, name: str = "Familiar.zip") -> str:  # noqa: F811
    r = await upload(client, tok, (name, data, "application/zip"))
    return (await r.json())["files"][0]["file_id"]


async def req_while_busy(w, method, params):
    """数据操作的请求：服务端拿着数据锁就一直等（同 tests/test_data_controls.py 的同名工具）。"""
    w.n += 1
    rid = f"r{w.n}"
    await w.send({"type": "req", "id": rid, "method": method, "params": params})
    while True:
        try:
            return await w.until(lambda f: f.get("type") == "res" and f.get("id") == rid, 5.0)
        except (TimeoutError, AssertionError):
            if not dc._lock.locked():
                return await w.until(lambda f: f.get("type") == "res" and f.get("id") == rid, 30.0)


# ---- 判据清单本身：表真的在、登记表里算用户数据 ----
def test_probe_tables_exist_and_are_user_data(app):
    """清单里每张表都必须在库里真有（改名了要在这里失败，不是悄悄少判一类），并且在 store/tables.py 里登记为 data='user'。"""
    have = {r["name"] for r in app.db.all("SELECT name FROM sqlite_master WHERE type='table'")}
    reg = _tb.all_tables()
    missing = [t for t, _, _ in dc.USER_DATA_PROBES if t not in have]
    assert missing == [], f"USER_DATA_PROBES 里的表在库里没有：{missing}"
    not_user = [t for t, _, _ in dc.USER_DATA_PROBES if t in reg and reg[t].data != "user"]
    assert not_user == [], f"这些表在登记表里不是用户数据（data != 'user'）：{not_user}"


# ---- 新装空白机：true（主聊天行 / 内置心跳作业 / 模板文件都不算） ----
def test_fresh_machine_is_empty(app):
    assert app.db.one("SELECT 1 AS x FROM sessions WHERE session_id='main'")  # Core 自己建的主聊天那一行
    assert app.db.one("SELECT 1 AS x FROM tasks WHERE is_heartbeat=1")  # 内置后台作业
    assert dc.has_user_data(app) is None and dc.is_empty(app) is True


async def test_status_releases_the_last_reader_before_checking_uploads(app, monkeypatch):
    """普通读池已满，最后的回退连接也不能被 ZIP / 记忆文件检查占住。"""
    status_rpc.prime_relay(app)
    r = Rpc(app, background=lambda _: None)
    db = app.db
    with db.write() as c:
        c.execute("INSERT INTO uploads(file_id,name,mime,size,path,created_at) VALUES('upl','a.zip','application/zip',1,'uploads/a.zip',1)")
    app.modules._cache = app.modules._choice_epoch_cache = (0.0, {})
    app.modules._edition_seen = None
    loop = asyncio.get_running_loop()
    owner = threading.get_ident()
    checking, release = asyncio.Event(), threading.Event()
    reads = []
    read = db._read

    def track_reads(sql, args, one):
        reads.append(threading.get_ident())
        return read(sql, args, one)

    def check_package(app, row, ignore):
        assert threading.get_ident() != owner
        assert getattr(db._tl, "snap", None) is None and getattr(db._tl, "control", None) is None
        loop.call_soon_threadsafe(checking.set)
        assert release.wait(3)
        return True

    monkeypatch.setattr(db, "_read", track_reads)
    monkeypatch.setattr(dc, "_incoming_package", check_package)
    readers = [db._readers.get_nowait() for _ in range(READ_POOL)]
    task = asyncio.create_task(r.call("core.status", {}))
    try:
        await asyncio.wait_for(checking.wait(), 2)
        assert "core.status.files" in app.job_manager.bg.names("thread")
        epoch = await db.control_read(db.kv_get, "core.epoch")
        assert not task.done()
    finally:
        release.set()
        for reader in readers:
            db._readers.put_nowait(reader)
        result = await task
    assert result["is_empty"] is True and result["epoch"] == epoch
    assert reads and owner not in reads
    app.ws.write("MEMORY.md", "# MEMORY\n\n买水果。\n")
    assert (await r.call("core.status", {}))["is_empty"] is False


async def test_status_never_reuses_an_empty_result_when_the_database_is_busy(app, monkeypatch):
    status_rpc.prime_relay(app)
    r = Rpc(app, background=lambda _: None)
    assert (await r.call("core.status", {}))["is_empty"] is True

    async def busy(*args, **kwargs):
        raise ControlReadBusy("saturated")

    monkeypatch.setattr(app.db, "control_read", busy)
    with pytest.raises(RpcError) as err:
        await r.call("core.status", {})
    assert err.value.code == "busy"


async def test_status_file_queue_timeout_does_not_claim_an_empty_database(app, monkeypatch):
    status_rpc.prime_relay(app)
    await status_rpc.migration_notices(app)
    r = Rpc(app, background=lambda _: None)
    quota = resources.shared()
    tickets = [await quota.acquire("core_status", f"hold-{i}") for i in range(quota.usage("core_status").capacity)]
    monkeypatch.setattr(status_rpc, "CONTROL_READ_SECONDS", 0.1)
    try:
        with pytest.raises(RpcError) as err:
            await asyncio.wait_for(r.call("core.status", {}), 2)
        assert err.value.code == "busy" and quota.usage("core_status").waiting == 0
    finally:
        for ticket in tickets:
            quota.release(ticket)


async def test_slow_migration_notice_scan_is_shared_and_survives_one_cancelled_waiter(app, monkeypatch):
    loop = asyncio.get_running_loop()
    started, release = asyncio.Event(), threading.Event()
    scans = []
    notices = [{"kind": "sibling-data"}]

    def scan(data_dir):
        scans.append(data_dir)
        loop.call_soon_threadsafe(started.set)
        assert release.wait(3)
        return notices

    monkeypatch.setattr(pre_rename_migration, "startup_notices", scan)
    first = asyncio.create_task(status_rpc.migration_notices(app))
    try:
        await asyncio.wait_for(started.wait(), 1)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        monkeypatch.setattr(status_rpc, "CONTROL_READ_SECONDS", 0.1)
        assert await status_rpc.migration_notices(app) == []
    finally:
        release.set()
        await asyncio.wait_for(status_rpc._scanning[app], 2)
    assert await status_rpc.migration_notices(app) == notices
    assert scans == [app.cfg.data_dir]


def test_heartbeat_tasks_and_system_goals_do_not_count(app):
    """内置心跳作业（is_heartbeat=1）和 Familiar 自己的预设目标（source='system'）是 Core 建的：不算用户数据。"""
    with app.db.write() as c:
        c.execute("INSERT INTO goals(goal_id,title,source,preset,created_at,updated_at) VALUES('gol_sys','记忆整理','system','memory',1,1)")
    assert dc.is_empty(app) is True
    with app.db.write() as c:  # 用户自己建的目标才算
        c.execute("INSERT INTO goals(goal_id,title,created_at,updated_at) VALUES('gol_1','学吉他',1,1)")
    assert dc.has_user_data(app) == "目标" and dc.is_empty(app) is False


def test_only_internal_shadow_sessions_do_not_count(app):
    """Core 给后台活建的影子会话（task / subagent / workflow / group_member / remote）用户看不到：不算；用户的旁聊才算，归档的也算。"""
    app.session_store.new_session("task", title="主动核实", parent_id="job_1", seen=False)
    app.session_store.new_session("subagent", title="research", parent_id="main", seen=False)
    app.session_store.new_session("remote", title="", session_id="ses_shadow_remote", seen=False, notify=False)
    assert dc.is_empty(app) is True
    sid = app.session_store.new_session("side", title="另一个话题")
    assert dc.has_user_data(app) == "会话" and dc.is_empty(app) is False
    with app.db.write() as c:  # 归档（archived=1）照样算，但会话本身已被上一步判出来：换一台只留归档会话的机器再验一次
        c.execute("DELETE FROM sessions WHERE session_id=?", (sid,))
        c.execute("INSERT INTO sessions(session_id,kind,title,archived,created_at,updated_at) VALUES('ses_arch','side','旧话题',1,1,1)")
    assert dc.has_user_data(app) == "会话" and dc.is_empty(app) is False


# ---- 只有非聊天数据：每一类单独存在都必须判为非空（P1：这些以前都会被整库覆盖） ----
@pytest.mark.parametrize("label,sql", [
    ("作品", "INSERT INTO artifacts(artifact_id,title,kind,path,created_at) VALUES('art_1','报告','file','artifacts/a.md',1)"),
    ("目标", "INSERT INTO goals(goal_id,title,created_at,updated_at) VALUES('gol_1','学吉他',1,1)"),
    ("定时任务和提醒", "INSERT INTO tasks(job_id,title,kind,prompt,schedule_key,is_heartbeat,created_at,updated_at) VALUES('job_1','提醒我喝水','agent','','daily@09:00',0,1,1)"),
    ("待办清单", "INSERT INTO todos(session_id,items,updated_at) VALUES('main','[{\"text\":\"买牛奶\",\"done\":false}]',1)"),
    ("上传的文件", "INSERT INTO uploads(file_id,session_id,name,mime,size,path,created_at) VALUES('upl_1','main','a.pdf','application/pdf',10,'uploads/a.pdf',1)"),
    ("记忆", "INSERT INTO memory_claims(claim_id,kind,text,status,created_at) VALUES('clm_1','fact','他养了一只橘猫','kept',1)"),
    ("记忆", "INSERT INTO memory_items(item_id,text,created_at) VALUES('mit_1','他喜欢下雨天',1)"),
    ("聊天", "INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('msg_1','main','user','你好',1)"),
])
def test_each_data_class_alone_is_not_empty(app, label, sql):
    app.db.one("SELECT 1 AS x FROM sessions LIMIT 1")  # 确保主聊天行在（有些表按会话挂）
    with app.db.write() as c:
        c.execute(sql)
    assert dc.has_user_data(app) == label
    assert dc.is_empty(app) is False


def test_only_workspace_memory_is_not_empty(app):
    """消息、记忆表都空，但工作区 MEMORY.md 记下了东西（或 memory/ 下有日记）：不是空白机。模板不算。"""
    assert dc.is_empty(app) is True  # 新装 MEMORY.md 只有标题和空行
    app.ws.write("memory/2026-12-16.md", "今天聊了搬家。\n")
    assert dc.has_user_data(app) == "记忆文件" and dc.is_empty(app) is False
    shutil.rmtree(app.ws.root / "memory", ignore_errors=True)
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 近况\n\n他养了一只橘猫。\n")
    assert dc.has_user_data(app) == "记忆文件" and dc.is_empty(app) is False


# ---- chat.clear 之后：消息清了、作品还在 → 仍然不是空白机 ----
async def test_after_chat_clear_with_artifacts_is_not_empty(client, app):  # noqa: F811
    """清空对话（chat.clear 记分界点）+ 消息真的被清掉之后，机器上还留着作品 / 上传件：搬家不能当成空白机覆盖。"""
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('msg_old','main','user','帮我看看简历',1)")
        c.execute("INSERT INTO artifacts(artifact_id,title,kind,path,created_at) VALUES('art_1','简历','file','artifacts/cv.md',1)")
    assert dc.is_empty(app) is False
    await rpc(client, app)
    from pam.chat import chat_clear

    await chat_clear.clear(app, "main")  # 真正的清空对话（分界点写进 sessions.context，消息本身还在）
    assert dc.is_empty(app) is False
    with app.db.write() as c:  # 清掉之后消息被带走（删会话 / 遗忘 / 保留期清理后的形状）：作品还在
        c.execute("DELETE FROM messages WHERE session_id='main'")
    assert dc.has_user_data(app) == "作品"
    assert dc.is_empty(app) is False


# ---- data.import：非空目标必须被拦下，并且回可显示的码 / 文案 / 类目 ----
async def test_import_on_non_empty_target_says_what_would_be_overwritten(client, app):  # noqa: F811
    from pam.entry.status_rpc import prime_relay

    prime_relay(app, True)  # 不去探真的模型 provider
    tok, w = await rpc(client, app)
    assert (await w.req("core.status", {}))["result"]["is_empty"] is True
    data = (app.cfg.data_dir / "exports" / f"{dc.make_export(app)['export_id']}.zip").read_bytes()
    with app.db.write() as c:  # 只留作品、一条消息都没有：以前这里被当成空白机，导入会整库覆盖
        c.execute("INSERT INTO artifacts(artifact_id,title,kind,path,created_at) VALUES('art_keep','旧作品','file','artifacts/old.md',1)")
    assert (await w.req("core.status", {}))["result"]["is_empty"] is False
    fid = await up(client, tok, data)
    err = (await w.req("data.import", {"file_id": fid, "confirm": True}))["error"]
    assert err["code"] == "verify_required"  # 认这个码的端（ownMachine 的 verifyRequired）仍走「不覆盖」那一路
    assert err["reason"] == "target_not_empty" and err["op"] == "import" and err["what"] == "作品"
    assert "作品" in err["message"] and "覆盖" in err["message"]
    assert "Agent Computer" in err["message"]
    app.cfg.language = "en"
    err = (await w.req("data.import", {"file_id": fid, "confirm": True}))["error"]
    assert err["reason"] == "target_not_empty" and err["what"] == "files"
    assert "overwrite all data on the Agent Computer" in err["message"] and "files" in err["message"]
    assert app.db.one("SELECT 1 AS x FROM artifacts WHERE artifact_id='art_keep'")  # 一点数据都没动


async def test_uploaded_import_package_does_not_make_the_target_non_empty(client, app):  # noqa: F811
    """搬家第一步会把自己那个导出包传到新主机（不带会话，ownMachine 传的）：那是要写进来的东西，不是已有数据。
    不然空白机传完自己的包就成「非空」，重试那一路会被自己上传的包拦下。"""
    from pam.entry.status_rpc import prime_relay

    prime_relay(app, True)
    tok, w = await rpc(client, app)
    data = (app.cfg.data_dir / "exports" / f"{dc.make_export(app)['export_id']}.zip").read_bytes()
    fid = await up(client, tok, data)  # 不带 session_id：和 ownMachine 上传一样
    assert app.db.one("SELECT 1 AS x FROM uploads WHERE file_id=?", (fid,))
    assert dc.is_empty(app) is True and (await w.req("core.status", {}))["result"]["is_empty"] is True
    assert (await req_while_busy(w, "data.import", {"file_id": fid, "confirm": True}))["ok"]  # 空白库照旧免验证


async def test_chat_attachment_and_unknown_zip_are_user_data(client, app):  # noqa: F811
    """挂了会话的附件一定是用户数据；没挂会话但不是 Familiar 导出包的（认不出来）也算——只能判非空，不能悄悄当空白机。"""
    tok, _ = await rpc(client, app)
    r = await upload(client, tok, ("a.pdf", b"%PDF-1.4 hi", "application/pdf"), sid="main")
    assert (await r.json())["files"][0]["file_id"]
    assert dc.has_user_data(app) == "上传的文件" and dc.is_empty(app) is False
    with app.db.write() as c:  # 清掉，换一个案：随便一个 zip
        c.execute("DELETE FROM uploads")
    await up(client, tok, b"PK\x05\x06" + b"\x00" * 18, "随便一个.zip")  # 空 zip，没有 manifest.json / pam.db
    assert dc.has_user_data(app) == "上传的文件" and dc.is_empty(app) is False
