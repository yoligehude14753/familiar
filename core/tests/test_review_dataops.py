# 外部审查在数据操作域找到的 5 条的验收（PR #5 · 逐条反例）：每条先按审查给的最小复现证明「半修复仍会出事」的那条路径现在不会发生。
#   1) 阶段记录写不下去（盘满 / 目录不可写）→ 在动数据之前就中止，绝不带着「没有恢复依据」往下走。
#   2) 待决恢复选「用旧备份覆盖」：备份缺失 / 拷贝失败时写入口继续关着、残留继续挂着（原来先开门、先清残留）。
#   3) 重置：关浏览器窗口（最长十几秒的 await）移到冻结与操作锁之后，并在动数据前复查有没有在途回合。
#   4) 回滚失败要登记成待决恢复（recovery.status 看得见、decide 不报 not_found），不只是关着写入口。
#   5) 恢复预检在所有权移交前失败时由发起方收掉 stage（restore.zip 不再越积越多）。
import asyncio
from pathlib import Path

import pytest

import pam.datalife.data_controls as dc
from pam.base.rpc_base import RpcError
from pam.datalife import data_operations
from pam.store import admission
from rpc_util import fns
from test_data_controls import rpc, seed, up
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


async def call(a, method: str, params: dict) -> dict:
    """Core 进程内直接走这个域的 routes(app)（数据库锁 / 闸门都是真实的，只是没有 WebSocket）。"""
    return await fns(dc.routes(a))[method](params, None)


def record_exists(app) -> bool:
    return (app.cfg.data_dir / dc.MARK).exists()


def stages(app, prefix: str) -> list:
    return list((app.cfg.data_dir / dc.TMP).glob(prefix))


# ---------- 1. 阶段记录写不下去就不能动数据 ----------

async def test_journal_write_failure_aborts_before_any_destructive_step(client, app, monkeypatch):  # noqa: F811
    """反例（审查 1）：_write_record 吞掉 OSError 时，盘满也照样往下换库 —— 事后没有任何依据能说明换了多少。
    改成：prepared 记录写不下去就当场中止，apply_archive 一步都不跑，数据一个字节不动。"""
    seed(app)
    tok, _w = await rpc(client, app)
    ex = dc.make_export(app)
    data = (app.cfg.data_dir / "exports" / f"{ex['export_id']}.zip").read_bytes()
    before_user = app.ws.read("USER.md")
    fid = await up(client, tok, data)

    real = dc.oscompat.write_atomic

    def only_record_fails(p, *a, **kw):
        if Path(p).name == data_operations.RECORD:  # 只让阶段记录写不下去，备份自己的落盘照常
            raise OSError(28, "No space left on device")
        return real(p, *a, **kw)

    monkeypatch.setattr(dc.data_operations.oscompat, "write_atomic", only_record_fails)
    applied = []
    real_apply = dc.apply_archive
    monkeypatch.setattr(dc, "apply_archive", lambda *a, **kw: (applied.append(1), real_apply(*a, **kw))[1])

    with pytest.raises(data_operations.JournalFailed):  # 抛错收尾，不是记一条日志当没事
        await client.gw.rpc.call("data.import", {"file_id": fid, "confirm": True}, None)
    assert applied == []  # 破坏性的一步没跑
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")  # 数据没动
    assert app.ws.read("USER.md") == before_user
    assert not record_exists(app)  # 留不下记录，就不留半截记录给下次启动当回退依据
    assert not app.freeze.on() and not dc._lock.locked() and not admission.GATE.held()
    assert not app.db.kv_get(dc.ROLLBACK_KV)  # 也没有「回过滚」这种假结论
    assert not stages(app, "pam-import-*")  # 输入暂存由操作收干净


# ---------- 2. 待决恢复隔离到操作真的接手 ----------

async def test_recovery_decide_keeps_quarantine_when_backup_is_missing(app):
    """反例（审查 2）：原来在查备份之前就 GATE.reset() + 清 pending。备份不在时半改写的数据当场可写，
    再点一次报「没有待决的恢复」。改成：预检没过 = 什么都没变 —— 隔离与残留都还在，可以再来一次。"""
    seed(app)
    owner = "recover:dop_ghost"
    admission.GATE.keep(admission.ALL, owner)
    data_operations.of(app).pending = data_operations.pending_record(
        kind="import", backup_id="bak_000000000000", op_id="dop_ghost", phase="rollback_failed")
    with pytest.raises(RpcError) as ei:
        await call(app, "data.recovery.decide", {"confirm": True, "choice": "restore_backup"})
    assert ei.value.code == "not_found"  # 备份不在了
    assert admission.GATE.busy(admission.WORKSPACE) == owner  # 写入口还关着（半改写的数据不能写）
    assert admission.GATE.busy(admission.MEMORY) == owner
    st = await call(app, "data.recovery.status", {})  # 残留还在，端上还能让操作者再选
    assert st["pending"] and st["pending"]["backup_id"] == "bak_000000000000"
    assert st["held"]
    with pytest.raises(admission.MaintenanceBusy):  # 真的写不进去
        app.ws.write("USER.md", "称呼：不该落盘\n")


async def test_recovery_decide_hands_over_only_after_preflight_passes(app):
    """同一条的另一半：预检（备份在不在、包读不读得回、副本拷不拷得成）成功、操作把资源接过去之后，隔离才交出来。"""
    seed(app)
    bak = dc.make_backup(app, "import")
    owner = "recover:dop_ghost"
    admission.GATE.keep(admission.ALL, owner)
    data_operations.of(app).pending = data_operations.pending_record(
        kind="import", backup_id=bak["backup_id"], op_id="dop_ghost", phase="rollback_failed")
    r = await call(app, "data.recovery.decide", {"confirm": True, "choice": "restore_backup"})
    assert r["choice"] == "restore_backup"
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")
    assert data_operations.of(app).pending is None
    assert not admission.GATE.held()  # 交接完成后隔离真的放开了（包括它名下其余资源）
    assert not stages(app, "pam-restore-*")
    app.ws.write("USER.md", "称呼：交接之后写的\n")
    assert "交接之后写的" in app.ws.read("USER.md")


# ---------- 3. 重置：先冻结（并确认没有在途回合）再动破坏性动作 ----------

async def test_reset_freezes_and_takes_lock_before_closing_browser_windows(client, app):  # noqa: F811
    """反例（审查 3）：discard_all 的 await 原来在冻结 / 操作锁之前，最长十几秒里新回合照常起来，回来也不复查。
    改成：关窗口（不写回登录态）发生在冻结与锁之内 —— 里面看到的已经是冻结态、数据还没被删。"""
    seed(app)
    tok, _w = await rpc(client, app)
    seen = []

    class Mgr:
        discarding = False

        async def discard_all(self):
            seen.append({"frozen": app.freeze.on(),  # 关窗口时新回合已经进不来
                         "locked": dc._lock.locked(),  # 另一个数据操作也进不来
                         "msg": app.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")})
            self.discarding = True
            await asyncio.sleep(0)  # 这段 await 里原来能插进新回合

    app._browser_manager = m = Mgr()
    r = await call(app, "data.reset", {"confirm_name": dc.agent_name(app), "sources": "reread"})
    assert r["backup"]["backup_id"].startswith("bak_")
    assert seen == [{"frozen": True, "locked": True, "msg": {"x": 1}}]  # 只在冻结与锁之内关一次窗口
    assert m.discarding is False  # 收尾放回「会写回登录态」
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")


async def test_reset_rechecks_inflight_turn_after_freeze(client, app, monkeypatch):  # noqa: F811
    """反例（审查 3 后半）：冻结前一刻起来的回合并不会被冻结停掉。原来关完窗口直接换库，把在跑的回合连数据一起抹掉。
    改成：冻结 + 拿到锁之后复查忙状态，有在途回合就当场拒（数据一点不动）。"""
    seed(app)
    tok, _w = await rpc(client, app)
    before_user = app.ws.read("USER.md")
    turn = asyncio.get_running_loop().create_future()
    busy = {"after_freeze": False}
    real_hold = app.freeze.hold

    def hold(reason):
        busy["after_freeze"] = True  # 这一瞬间起来的回合：冻结不会取消它
        return real_hold(reason)

    def tasks():
        return {"main": turn} if busy["after_freeze"] else {}

    monkeypatch.setattr(app.freeze, "hold", hold)
    monkeypatch.setattr(app.agent.turns, "tasks", tasks)
    discarded = []

    class Mgr:
        discarding = False

        async def discard_all(self):
            discarded.append(1)

    app._browser_manager = Mgr()
    with pytest.raises(RpcError) as ei:
        await call(app, "data.reset", {"confirm_name": dc.agent_name(app), "sources": "reread"})
    assert ei.value.code == "busy"
    turn.cancel()
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")  # 数据没动
    assert app.ws.read("USER.md") == before_user
    assert not discarded and app._browser_manager.discarding is False  # 破坏性的关窗口也没做
    assert not app.freeze.on() and not dc._lock.locked() and not admission.GATE.held()
    assert not record_exists(app)


# ---------- 4. 回滚失败 = 一份待决恢复 ----------

async def test_rollback_failure_registers_pending_recovery(client, app, monkeypatch):  # noqa: F811
    """反例（审查 4）：回滚失败只保留了写入口，没有登记 pending —— recovery.status 报空、decide 报 not_found，
    操作者只能靠重启才发现这份残留。改成：回滚失败就登记待决恢复（和启动时读到的残留同一条路）。"""
    seed(app)
    tok, _w = await rpc(client, app)
    ex = dc.make_export(app)
    data = (app.cfg.data_dir / "exports" / f"{ex['export_id']}.zip").read_bytes()
    fid = await up(client, tok, data)

    def bad_rebuild(a, msg):
        raise OSError(28, "No space left on device")

    def bad_rollback(a, op, bid):
        raise OSError(28, "回退也写不进去")

    monkeypatch.setattr(dc, "_rebuild_ws", bad_rebuild)
    monkeypatch.setattr(dc, "_roll_back", bad_rollback)
    with pytest.raises(RpcError) as ei:
        await client.gw.rpc.call("data.import", {"file_id": fid, "confirm": True}, None)
    assert ei.value.code == "internal"
    pend = data_operations.of(app).pending
    assert pend and pend["why"] == "rollback_failed" and pend["backup_id"].startswith("bak_")
    assert record_exists(app)  # 记录与材料留着
    st = await call(app, "data.recovery.status", {})
    assert st["pending"]["why"] == "rollback_failed" and st["held"]  # 端上看得见
    with pytest.raises(admission.MaintenanceBusy):
        app.ws.write("USER.md", "称呼：残留没解决时不落盘\n")
    r = await call(app, "data.recovery.decide", {"confirm": True, "choice": "keep_current"})  # 原来这里报 not_found
    assert r["choice"] == "keep_current"
    assert data_operations.of(app).pending is None and not admission.GATE.held()
    app.ws.write("USER.md", "称呼：处理完之后写的\n")
    assert "处理完之后写的" in app.ws.read("USER.md")


# ---------- 5. 预检失败不留下 stage ----------

@pytest.mark.parametrize("how", ["corrupt", "copy_fails"])
async def test_failed_restore_preflight_leaves_no_stage_copy(app, monkeypatch, how):
    """反例（审查 5）：恢复预检失败（包坏了 / 拷不出来）时 stage 没人收，restore.zip 一份份堆在临时目录里。
    改成：所有权移交前的失败由发起方收掉，一个 pam-restore-* 都不剩。"""
    seed(app)
    bak = dc.make_backup(app, "restore")
    src = app.cfg.data_dir / "backups" / f"{bak['backup_id']}.zip"
    if how == "corrupt":
        src.write_bytes(b"not a zip")
    else:
        def boom(a, b, *c, **kw):
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(dc.shutil, "copy2", boom)
    with pytest.raises((RpcError, OSError)):
        await call(app, "data.backups.restore", {"confirm": True, "backup_id": bak["backup_id"]})
    assert stages(app, "pam-restore-*") == []  # 临时目录里一份都不留
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")  # 数据没动
    assert not app.freeze.on() and not dc._lock.locked()
