# 导出与换库的操作生命周期（repair-data-operations 的验收）：每条都先证明「半修复仍会出事」的那条路径现在不会发生，再证明原来的能力还在。
#   unit 1 导出：新包构建 → 原子发布 → 成功后才清旧；空间不够 / 构建失败时上一份完整包一个字节不动。
#   unit 2 换库：操作拥有锁 / 冻结 / 输入暂存与真实线程完成；请求超时 / 取消只 detach；关闭同资源新提交并排空在途写；committed 落盘后才放行新代。
#   unit 3 旧残留：没有格式版本的 data-op.json 证明不了方向 —— 不回退、不清理、不放行写入口。
# 全部在临时目录（app 夹具）、假模型，不碰 ~/.pam。
import asyncio
import json
import threading
import zipfile
from collections import namedtuple

import pytest

import pam.datalife.data_controls as dc
from pam.app import App
from pam.base.rpc_base import RpcError
from pam.datalife import data_operations
from pam.mem import memory_commit as mc
from pam.store import admission
from conftest import close_app
from test_data_controls import rpc, seed, up  # noqa: F401  （rpc / up 是这些用例要走的真实入口）
from rpc_util import fns
from test_gateway import client, login  # noqa: F401  （client 是夹具）

pytestmark = pytest.mark.cfg(modules={"data_controls": True})


@pytest.fixture(autouse=True)
def _module_on(app):
    app.modules.set("data_controls", True)


@pytest.fixture(autouse=True)
def _clean_gate():
    admission.GATE.reset()
    yield
    admission.GATE.reset()


def exports(app) -> list:
    return sorted((p for p in (app.cfg.data_dir / "exports").glob("exp_*.zip")), key=lambda p: p.stat().st_mtime)


def record(app) -> dict | None:
    try:
        return json.loads((app.cfg.data_dir / dc.MARK).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


async def call(a, method: str, params: dict) -> dict:
    """重启后的 App 没有网关：直接走这个域的 routes(app)（数据库锁 / 闸门都是真实的，只是没有 WebSocket）。"""
    return await fns(dc.routes(a))[method](params, None)


async def until(pred, n: int = 300):
    for _ in range(n):
        if pred():
            return True
        await asyncio.sleep(0.02)
    return pred()


# ---------- unit 1：导出先建后清 ----------

def test_export_space_check_failure_keeps_previous_zip(app):
    """反例：把 unlink 留在 ensure_space 之前，空间不够时上一份完整导出也没了。"""
    seed(app)
    first = dc.make_export(app)
    old = app.cfg.data_dir / "exports" / f"{first['export_id']}.zip"
    before = old.read_bytes()
    du = namedtuple("du", "total used free")
    original = dc.shutil.disk_usage
    dc.shutil.disk_usage = lambda _: du(10, 10, 1024)
    try:
        with pytest.raises(dc.NoSpace):
            dc.make_export(app)
    finally:
        dc.shutil.disk_usage = original
    assert old.read_bytes() == before  # 上一份完整包一个字节没动
    assert dc.export_path(app, first["export_id"]) is not None  # 仍然可下载
    assert [p.name for p in exports(app)] == [old.name]
    assert not list((app.cfg.data_dir / "exports").glob("*.part"))


def test_export_build_failure_keeps_previous_zip_and_leaves_no_fake_zip(app, monkeypatch):
    """反例：构建到一半失败（盘满 / 第 k 个条目读不出来）也不能让旧包消失或留下伪完整 zip。"""
    seed(app)
    first = dc.make_export(app)
    old = app.cfg.data_dir / "exports" / f"{first['export_id']}.zip"
    before = old.read_bytes()

    def boom(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(dc, "_write_raw", boom)
    with pytest.raises(OSError):
        dc.make_export(app)
    assert old.read_bytes() == before
    assert [p.name for p in exports(app)] == [old.name]  # 没有第二份（更没有一个半截的）
    assert not list((app.cfg.data_dir / "exports").glob("*.part"))
    assert dc.export_path(app, first["export_id"]) is not None


def test_export_publishes_new_package_then_prunes_old(app):
    """正常路径：发布新的、完整、带 manifest，然后才删旧的；只留最新一份的语义不变。"""
    seed(app)
    first = dc.make_export(app)
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('msg_new','main','user','导出之后说的',2)")
    second = dc.make_export(app)
    assert [p.name for p in exports(app)] == [f"{second['export_id']}.zip"]
    assert dc.export_path(app, first["export_id"]) is None and dc.export_path(app, second["export_id"]) is not None
    with zipfile.ZipFile(app.cfg.data_dir / "exports" / f"{second['export_id']}.zip") as z:
        assert json.loads(z.read("manifest.json"))["format"] == dc.FORMAT
        assert z.testzip() is None
        # 包里的库要真的含导出前的消息：拆出来用 sqlite3 查，而不是在字节里找字符串（后者恒真）
        import sqlite3
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".db") as tmp:
            tmp.write(z.read("pam.db"))
            tmp.flush()
            con = sqlite3.connect(tmp.name)
            try:
                got = [r[0] for r in con.execute("SELECT content FROM messages WHERE message_id='msg_new'")]
            finally:
                con.close()
        assert got == ["导出之后说的"]


def test_startup_sweep_keeps_newest_complete_export_only(app):
    """验收 2：发布完成后、清旧前退出 —— 启动只清旧完整包，新包保持可读。"""
    seed(app)
    ex = dc.make_export(app)
    d = app.cfg.data_dir / "exports"
    body = (d / f"{ex['export_id']}.zip").read_bytes()
    for eid in ("exp_000000000001", "exp_000000000002"):
        (d / f"{eid}.zip").write_bytes(body)  # 遗留的完整包（上次没来得及清）
    (d / "exp_000000000003.part").write_bytes(b"half")
    dc.clean_partials(app)
    left = exports(app)
    assert len(left) == 1 and left[0].stat().st_size == len(body)
    assert not list(d.glob("*.part"))
    assert dc.export_path(app, left[0].stem) is not None  # 剩下的那份能下载


async def test_cancelled_export_request_keeps_ownership(client, app, monkeypatch):  # noqa: F811
    """验收 3：取消正在构建的导出请求后，导出资源仍归那个活着的操作，第二次导出不得并行清旧。"""
    seed(app)
    started, release = threading.Event(), threading.Event()
    real = dc.build_archive

    def slow(a, out, formats=True):
        started.set()
        release.wait(10)
        return real(a, out, formats)

    monkeypatch.setattr(dc, "build_archive", slow)
    rpc_ = client.gw.rpc
    task = asyncio.ensure_future(rpc_.call("data.export", {}, None))
    assert await asyncio.to_thread(started.wait, 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert dc._lock.locked()  # 归属还在活的操作上：取消只撤销等待关系
    with pytest.raises(RpcError) as ei:
        await rpc_.call("data.export", {}, None)
    assert ei.value.code == "busy"
    release.set()
    assert await until(lambda: not dc._lock.locked())
    assert len(exports(app)) == 1  # 被取消等待的那次仍然构建并发布了新包
    assert not data_operations.of(app).ops or all(not o.running() for o in data_operations.of(app).ops.values())


# ---------- unit 2：换库的生命周期 ----------

async def test_cancelled_import_request_keeps_lock_freeze_and_input(client, app, monkeypatch):  # noqa: F811
    """反例（验收 1 / 2）：请求被取消后不能放锁、解冻、删输入，也不能开始回滚。"""
    seed(app)
    tok, _w = await rpc(client, app)
    ex = dc.make_export(app)
    data = (app.cfg.data_dir / "exports" / f"{ex['export_id']}.zip").read_bytes()
    fid = await up(client, tok, data)
    started, release = threading.Event(), threading.Event()
    real = dc._rebuild_ws

    def slow(a, msg):
        started.set()
        release.wait(10)
        return real(a, msg)

    monkeypatch.setattr(dc, "_rebuild_ws", slow)
    task = asyncio.ensure_future(client.gw.rpc.call("data.import", {"file_id": fid, "confirm": True}, None))
    assert await asyncio.to_thread(started.wait, 10)  # 数据已经换过，正在重建工作区
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    op = data_operations.of(app).current
    assert op is not None and op.running() and op.phase == data_operations.PHASE_APPLYING
    assert dc._lock.locked() and app.freeze.on()  # 锁与冻结归操作，不跟请求走
    assert op.stage is not None and op.stage.is_dir()  # 输入暂存还在（回退、重试都还要它）
    rec = record(app)
    assert rec and rec["format"] == data_operations.FORMAT and rec["phase"] == data_operations.PHASE_APPLYING
    with pytest.raises(RpcError) as ei:  # 第二个破坏性操作进不来
        await client.gw.rpc.call("data.reset", {"confirm_name": dc.agent_name(app)}, None)
    assert ei.value.code == "busy"
    assert not (app.cfg.data_dir / "backups").glob("bak_*") is None
    release.set()
    assert await until(lambda: not op.running())
    assert op.error is None and op.phase == data_operations.PHASE_COMMITTED
    assert not (app.cfg.data_dir / dc.MARK).exists() and not app.freeze.on() and not dc._lock.locked()
    assert "小明" in app.ws.read("USER.md")  # 换库真的完成到目标态，没有被取消带偏成回滚


async def test_maintenance_waits_for_inflight_memory_commit(client, app):  # noqa: F811
    """验收 5：先让用户保存进入最终提交段，换库必须等它结束才取得一致状态（关门与排空是同一个原语）。"""
    started, release = threading.Event(), threading.Event()

    def slow_commit():
        with admission.writer(admission.WORKSPACE, None):
            started.set()
            release.wait(10)

    t = threading.Thread(target=slow_commit, daemon=True)
    t.start()
    assert await asyncio.to_thread(started.wait, 10)
    got: dict = {}

    async def maintain():
        await admission.GATE.acquire_async((admission.WORKSPACE,), "dop_test", timeout_s=5)
        got["at"] = "acquired"

    task = asyncio.ensure_future(maintain())
    await asyncio.sleep(0.1)
    assert "at" not in got  # 在途提交没结束：维护方不往下走
    release.set()
    t.join(2)
    await asyncio.wait_for(task, 5)
    assert got["at"] == "acquired"
    admission.GATE.release((admission.WORKSPACE,), "dop_test")


async def test_memory_put_is_rejected_while_memory_is_replaced(client, app):  # noqa: F811
    """反例：freeze 已生效、换库在 await 重建时，memory.files.put 仍能从记忆线程写工作区。现在它在属主处就被拒。"""
    before = app.ws.read("USER.md")
    admission.GATE.acquire((admission.MEMORY, admission.WORKSPACE), "dop_test")
    try:
        with pytest.raises(RpcError) as ei:
            await client.gw.rpc.call("memory.files.put", {"name": "USER", "content": "称呼：换库时保存的\n"}, None)
        assert ei.value.code == "busy"
        assert app.ws.read("USER.md") == before  # 一个字节没落
        with pytest.raises(admission.MaintenanceBusy):  # 工作区属主也一样：不排队、直接拒
            app.ws.write("USER.md", "称呼：换库时保存的\n")
    finally:
        admission.GATE.release((admission.MEMORY, admission.WORKSPACE), "dop_test")
    # 正常路径：开门之后同一份保存照常完成
    r = await client.gw.rpc.call("memory.files.put", {"name": "USER", "content": "称呼：换库后保存的\n"}, None)
    assert r["hash"] and "换库后保存的" in app.ws.read("USER.md")


async def test_queued_memory_intent_from_before_replacement_is_refused(app):
    """反例：旧代（换之前算的）排队意图在提交门处必须拒绝，不能把旧快照写进新数据。"""
    old_epoch = admission.token(admission.MEMORY)
    admission.GATE.acquire((admission.MEMORY,), "dop_test")
    admission.GATE.release((admission.MEMORY,), "dop_test", bump=True)  # 换过一代
    assert admission.token(admission.MEMORY) == old_epoch + 1
    before = app.ws.read("USER.md")
    res = mc.commit(app, mc.Change(why="stale put", files=[mc.FileIntent("USER.md", after="称呼：旧快照\n")], epoch=old_epoch))
    assert not res.ok and res.outcome == "replaced" and res.detail.get("stale_epoch")
    assert app.ws.read("USER.md") == before  # 旧快照没落盘
    # 换完重新发起、基于当前代的明确保存照常完成
    fresh = mc.commit(app, mc.Change(why="fresh put", files=[mc.FileIntent("USER.md", after="称呼：新代保存的\n")],
                                     epoch=admission.token(admission.MEMORY)))
    assert fresh.ok and "新代保存的" in app.ws.read("USER.md")


def test_interrupted_new_record_rolls_back_to_pre_state(app):
    """验收 3 前半：prepared / applying 阶段被杀 = 从未放行新写者，按记录回退到完整前态，并留下明确结论。"""
    seed(app)
    bak = dc.make_backup(app, "import")
    (app.cfg.data_dir / dc.MARK).write_text(json.dumps({
        "format": data_operations.FORMAT, "version": data_operations.VERSION, "op_id": "dop_killed", "op": "import", "kind": "import",
        "phase": "applying", "backup_id": bak["backup_id"], "resources": list(admission.ALL), "params": {}, "stage": None,
        "epochs": {}, "epoch": app.epoch, "started_at": 1, "updated_at": 1}, ensure_ascii=False), encoding="utf-8")
    with app.db.write() as c:  # 换到一半：消息已被整份换掉
        c.execute("DELETE FROM messages")
    data_dir = app.cfg.data_dir
    close_app(app)
    a2 = App.open(data_dir, llm=app.llm, recover=True)
    try:
        assert a2.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")  # 回到前态
        assert not (data_dir / dc.MARK).exists()
        assert data_operations.of(a2).pending is None
        assert not admission.GATE.busy(admission.WORKSPACE)  # 写入口重新放行
    finally:
        close_app(a2)


def test_committed_record_only_finishes_forward(app):
    """验收 3 后半：committed 已落盘但没清理时被杀，只前向收尾，绝不从备份回退。"""
    seed(app)
    bak = dc.make_backup(app, "reset")
    stage = app.cfg.data_dir / dc.TMP / "op-committed"
    stage.mkdir(parents=True)
    (stage / "left.zip").write_bytes(b"x")
    (app.cfg.data_dir / dc.MARK).write_text(json.dumps({
        "format": data_operations.FORMAT, "version": data_operations.VERSION, "op_id": "dop_done", "op": "reset", "kind": "reset",
        "phase": "committed", "backup_id": bak["backup_id"], "resources": list(admission.ALL),
        "params": {"sources": "reread", "delete_backups": False}, "stage": str(stage), "epochs": {}, "epoch": app.epoch,
        "started_at": 1, "updated_at": 1}, ensure_ascii=False), encoding="utf-8")
    with app.db.write() as c:  # 提交之后用户又说了一句：这一句不能被旧备份盖掉
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('msg_after','main','user','重置之后说的',2)")
    data_dir = app.cfg.data_dir
    close_app(app)
    a2 = App.open(data_dir, llm=app.llm, recover=True)
    try:
        assert a2.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_after'")
        assert not (data_dir / dc.MARK).exists() and not stage.exists()  # 记录与临时件都收干净
        assert (data_dir / "backups" / f"{bak['backup_id']}.zip").is_file()  # 备份按 reset 的选择保留（delete_backups=False）
    finally:
        close_app(a2)


def test_unreadable_recovery_material_keeps_record_and_blocks_writes(app):
    """验收 4：恢复材料不可读 —— 保留当前状态与记录、不放行相关写入，不删标记继续。"""
    seed(app)
    (app.cfg.data_dir / dc.MARK).write_text(json.dumps({
        "format": data_operations.FORMAT, "version": data_operations.VERSION, "op_id": "dop_ghost", "op": "import", "kind": "import",
        "phase": "prepared", "backup_id": "bak_000000000000", "resources": [admission.WORKSPACE, admission.MEMORY], "params": {},
        "stage": None, "epochs": {}, "epoch": app.epoch, "started_at": 1, "updated_at": 1}, ensure_ascii=False), encoding="utf-8")
    data_dir = app.cfg.data_dir
    close_app(app)
    a2 = App.open(data_dir, llm=app.llm, recover=True)
    try:
        assert a2.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")  # 当前数据原样保留
        assert (data_dir / dc.MARK).exists()  # 记录与线索不丢
        pending = data_operations.of(a2).pending
        assert pending and pending["why"] == "rollback_failed" and pending["backup_id"] == "bak_000000000000"
        assert admission.GATE.busy(admission.WORKSPACE) == "recover:dop_ghost"
        with pytest.raises(admission.MaintenanceBusy):
            a2.ws.write("USER.md", "称呼：不该落盘\n")
    finally:
        close_app(a2)


def test_legacy_mark_never_rolls_back_or_discards_new_data(app):
    """unit 3：旧格式残留既不能自动回退（丢掉备份之后的变化），也不能当成功（放行半改写状态）。"""
    seed(app)
    bak = dc.make_backup(app, "import")
    (app.cfg.data_dir / dc.MARK).write_text(json.dumps({"op": "import", "backup_id": bak["backup_id"], "started_at": 1}), encoding="utf-8")
    with app.db.write() as c:
        c.execute("DELETE FROM messages")
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('msg_after','main','user','取消之后说的',2)")
    data_dir = app.cfg.data_dir
    close_app(app)
    a2 = App.open(data_dir, llm=app.llm, recover=True)
    try:
        assert a2.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_after'")  # 新消息没被旧备份盖掉
        assert not a2.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")  # 也没擅自回退
        assert (data_dir / dc.MARK).exists()  # 线索与材料留着，等操作者选
        assert (data_dir / "backups" / f"{bak['backup_id']}.zip").is_file()
        assert data_operations.of(a2).pending["legacy"] is True
        assert admission.GATE.busy(admission.MEMORY) == "recover:legacy"
    finally:
        close_app(a2)


# ---------- 正常路径：导入 / 恢复仍然照旧工作 ----------

async def test_import_replaces_data_and_records_commit(client, app):  # noqa: F811
    seed(app)
    tok, _w = await rpc(client, app)
    ex = dc.make_export(app)
    data = (app.cfg.data_dir / "exports" / f"{ex['export_id']}.zip").read_bytes()
    with app.db.write() as c:  # 导出之后说的话：导入应当把它换掉（恢复 = 整份换成包里那份）
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('msg_after','main','user','导出之后说的',2)")
    fid = await up(client, tok, data)
    r = await client.gw.rpc.call("data.import", {"file_id": fid, "confirm": True}, None)
    assert r["backup"]["backup_id"].startswith("bak_") and r["epoch"] == app.epoch
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_after'")
    assert not (app.cfg.data_dir / dc.MARK).exists() and not app.freeze.on() and not dc._lock.locked()
    assert not admission.GATE.held()
    assert not list((app.cfg.data_dir / dc.TMP).glob("pam-import-*"))  # 暂存由操作自己收干净


def _legacy_mark(app, bak) -> None:
    (app.cfg.data_dir / dc.MARK).write_text(json.dumps({"op": "import", "backup_id": bak["backup_id"], "started_at": 1}), encoding="utf-8")


async def test_pending_recovery_keep_current_keeps_data_and_unblocks(app):
    """unit 3 的选择之一：保留当前数据、只做一致性收尾；备份不动，写入口重新放行。"""
    seed(app)
    bak = dc.make_backup(app, "import")
    _legacy_mark(app, bak)
    with app.db.write() as c:  # 换到一半 + 取消之后又收下的新消息
        c.execute("DELETE FROM messages")
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('msg_after','main','user','取消之后说的',2)")
    data_dir = app.cfg.data_dir
    await app.close()
    a2 = App.open(data_dir, llm=app.llm, recover=True)
    try:
        st = await call(a2, "data.recovery.status", {})
        assert st["pending"]["legacy"] is True and st["backup"]["backup_id"] == bak["backup_id"]
        r = await call(a2, "data.recovery.decide", {"confirm": True, "choice": "keep_current"})
        assert r["choice"] == "keep_current"
        assert not (data_dir / dc.MARK).exists() and data_operations.of(a2).pending is None
        assert a2.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_after'")  # 当前数据一行没丢
        assert not a2.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")  # 也没擅自回退
        assert (data_dir / "backups" / f"{bak['backup_id']}.zip").is_file()  # 原备份留着
        assert not admission.GATE.held()
        a2.ws.write("USER.md", "称呼：选择保留之后写的\n")  # 写入口真的放开了
        assert "选择保留之后写的" in a2.ws.read("USER.md")
    finally:
        await a2.close()


async def test_pending_recovery_restore_backup_runs_new_operation(app):
    """unit 3 的选择之二：明确用旧备份覆盖（会舍弃备份之后的变化），作为一条新格式的恢复操作执行并留存结论。"""
    seed(app)
    bak = dc.make_backup(app, "import")
    _legacy_mark(app, bak)
    with app.db.write() as c:
        c.execute("DELETE FROM messages")
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('msg_after','main','user','取消之后说的',2)")
    app.ws.write("USER.md", "称呼：后来改的\n")
    data_dir = app.cfg.data_dir
    await app.close()
    a2 = App.open(data_dir, llm=app.llm, recover=True)
    try:
        r = await call(a2, "data.recovery.decide", {"confirm": True, "choice": "restore_backup"})
        assert r["choice"] == "restore_backup" and r["backup"]["backup_id"].startswith("bak_")
        assert r["backup"]["backup_id"] != bak["backup_id"]  # 覆盖前又自动备份了一份（现在的状态）
        assert a2.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")
        assert not a2.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_after'")
        assert "小明" in a2.ws.read("USER.md")
        assert not (data_dir / dc.MARK).exists() and not admission.GATE.held()
    finally:
        await a2.close()


# ---------- unit 4：登录口令这一层删掉之后的红线 ----------

async def test_reset_info_only_offers_confirm_and_recovery_status_survives(app):
    """恢复 / 重置前的确认只剩 confirm 一条路（没有任何口令分支）；
    同一个文件里的 data.recovery.status / data.recovery.decide 是**数据备份恢复状态**（不是口令恢复码），一个都不许跟着删。"""
    out = await call(app, "data.reset_info", {})
    assert out["verify"] == "confirm", "没有口令这一层了：恒为 confirm"
    assert out["name"] and "sources" in out  # 确认框要用的字段照旧

    names = [r.name for r in dc.routes(app)]
    assert "data.recovery.status" in names and "data.recovery.decide" in names, "红线：数据备份恢复状态还在"
    assert not any("passphrase" in n for n in names), "口令相关的 RPC 一个都不在这个域里"
