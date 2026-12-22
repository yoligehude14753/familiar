# ops/approvals_hide_to_delete.py（线上收尾：把 11-16 临时隐藏的审批卡改成真删除）：在隔离的 Core 数据目录里复现「被 hide_ended_approvals.py 藏过（audit=1）」的卡，
# 验证：dry-run 只读、只删已结束的、待批 / 手机任务还在跑 / 点名保留的不动、删完 approvals.list 和补推都不再带、失败的卡恢复成原来的隐藏、rollback 能退回、
# 老 Core（没有 approvals.delete）时什么都不改、发版在跑时拒绝碰线上。
from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import sqlite3
import sys
from argparse import Namespace
from pathlib import Path

import pytest

from pam.store.db import dumps, now
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

OPS = Path(__file__).resolve().parents[2] / "ops"

# ops/approvals_hide_to_delete.py 是线上收尾脚本，不进开源仓；它和它依赖的 hide_ended_approvals.py 缺席时
# 整份文件没有被测对象，整模块跳过（私有树里两个文件都在，照原样跑全部断言）。
if not (OPS / "approvals_hide_to_delete.py").is_file():
    pytest.skip("ops 私有运维脚本不在开源仓（私有覆盖层注入）", allow_module_level=True)


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, OPS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


hide = load("hide_ended_approvals")
tool = load("approvals_hide_to_delete")

PAY = {"kind": "payment", "merchant": "美团 · 示例水到家", "amount_minor": 1650, "currency": "CNY", "items": ["x"], "summary": "付款", "stage": "pay"}


def card(app, aid, status="pending", sid="main", origin="chat", turn=None, age_min=60):
    t = now() - age_min * 60
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,created_at,card,turn_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (aid, "phone.pay", "{}", "{}", origin, sid, "pending", t, dumps(PAY), turn))
    if status == "voided":
        app.sentinel.void(aid, "stopped")
    elif status != "pending":
        app.sentinel.decide(aid, {"approved": "allow_once", "denied": "deny"}[status])
    with app.db.write() as c:
        c.execute("UPDATE approvals SET decided_at=? WHERE approval_id=? AND decided_at IS NOT NULL", (t + 5, aid))
    return aid


def hide_ids(app, tmp_path, ids):
    """用线上同一个脚本把这些卡藏起来（audit=1、删补推事件、写清单），和 11-16 的状态一致。"""
    a = Namespace(db=str(app.db.path), backup_dir=str(tmp_path / "bak"), ids=ids, statuses="timed_out,denied", min_age_min=10, apply=True, dry_run=False, restore=None)
    c = hide.connect(a.db, rw=False)
    try:
        rows, _ = hide.candidates(c, a)
    finally:
        c.close()
    hide.apply(a, rows)
    return sorted((tmp_path / "bak").glob("*.json"))


class Wire:
    """把进程内 Rpc 包成线上 RPC 客户端的样子：错误变成 RuntimeError("方法: code message")，和 inject_proactive_card.Rpc 一致。"""

    def __init__(self, app, methods=None):
        self.rpc, self.methods = Rpc(app, lambda coro: asyncio.ensure_future(coro)), methods

    async def call(self, method, params):
        if self.methods is not None and method not in self.methods:
            raise RuntimeError(f"{method}: unknown_method 没有这个方法")
        try:
            return await self.rpc.call(method, params)
        except RpcError as e:
            raise RuntimeError(f"{method}: {e.code} {e}") from e


def factory(app, methods=None, fail=()):
    wire = Wire(app, methods)
    if fail:
        real = wire.call

        async def call(method, params):
            if method == "approvals.delete" and params.get("approval_id") in fail:
                raise RuntimeError("approvals.delete: internal 模拟失败")
            return await real(method, params)

        wire.call = call

    @contextlib.asynccontextmanager
    async def f(_a):
        yield wire

    return f


def ns(app, tmp_path, manifest=None, **kw):
    base = dict(ids=None, exclude=None, ssh="daheng", remote_db="", db=str(app.db.path), backup_dir=str(tmp_path / "bak"), core_url=None, core_port=18810, token_file=None,
                manifest=str(manifest or tmp_path / "man.json"), visible=False, force_during_release=False, dry_run=False, apply=False, rollback=False, remote_op=None)
    base.update(kw)
    return Namespace(**base)


def row(app, aid):
    return app.db.one("SELECT audit, deleted_at, status FROM approvals WHERE approval_id=?", (aid,))


async def listed(app, sid="main"):
    return [x["approval_id"] for x in (await Rpc(app, lambda coro: asyncio.ensure_future(coro)).call("approvals.list", {"session_id": sid}))["approvals"]]


async def test_dry_run_is_read_only_and_apply_deletes_only_ended(app, tmp_path):
    app.session_store.main_session_id()
    with app.db.write() as c:
        c.execute("INSERT INTO phone_runs(run_id,node_id,session_id,goal,status,started_at,updated_at) VALUES('run_live','n','main','g','running',?,?)", (now(), now()))
    void, deny, sched = card(app, "apr_void", "voided"), card(app, "apr_deny", "denied"), card(app, "apr_sched", "voided", sid="s_run", origin="schedule")
    shown = card(app, "apr_shown", "approved")  # 已批准、一直露着（没被藏）
    keep = card(app, "apr_keep", "voided")  # 点名保留
    live = card(app, "apr_live", "voided", turn="run_live")  # 手机任务还在跑：藏了也不能删
    wait = card(app, "apr_wait")  # 待批：不可能被藏（hide 脚本不碰），这里手工藏一张来验证删除脚本也不动它
    out: list[str] = []

    mans = hide_ids(app, tmp_path, [void, deny, sched, keep, live])  # hide 脚本自己不碰手机任务还在跑的 live
    assert len(mans) == 1
    with app.db.write() as c:  # 手工把 live、wait 也藏上（模拟线上「藏的时候已结束、现在任务又在跑」之类的极端情况），验证删除脚本同样不动它们
        c.execute("UPDATE approvals SET audit=1 WHERE approval_id IN (?,?)", (live, wait))
    ids = [void, deny, sched, shown, keep, live, wait, "apr_nope"]
    assert set(await listed(app)) == {shown}  # 藏了的不在列表里，没藏的在

    # dry-run：只读，不连 Core（core_factory 一旦被调就失败）
    def boom(_a):
        raise AssertionError("dry-run 不该连 Core")

    a = ns(app, tmp_path, ids=ids, exclude=[keep])
    assert await tool.run(a, db=tool.LocalDb(a.db), core_factory=boom, out=out.append) == 0
    text = "\n".join(out)
    assert "计划：删 4；保留 3；已删 0；不存在 1" in text and "dry-run" in text
    assert row(app, void)["audit"] == 1 and row(app, void)["deleted_at"] is None  # 一个字没动

    # apply
    out.clear()
    a = ns(app, tmp_path, ids=ids, exclude=[keep], apply=True)
    assert await tool.run(a, db=tool.LocalDb(a.db), core_factory=factory(app), out=out.append) == 0
    for i in (void, deny, sched, shown):
        r = row(app, i)
        assert r["deleted_at"] and r["audit"] == 0 and r["status"] != "pending", i  # 软删除：行、状态留着
    assert set(await listed(app)) == set()  # 删掉的不再出现（点名保留的、手机任务在跑的、待批的 wait 仍是 audit=1，不列）
    assert row(app, keep)["audit"] == 1 and row(app, keep)["deleted_at"] is None  # 点名保留的仍是临时隐藏
    assert row(app, live)["audit"] == 1 and row(app, live)["deleted_at"] is None
    assert row(app, wait)["audit"] == 1 and row(app, wait)["status"] == "pending"
    assert not [e for e in app.bus.since(0, 10000) if e["payload"].get("approval_id") in (void, deny, sched, shown) and e["event"] in ("approval.requested", "approval.decided")]
    assert any(e["event"] == "approval.deleted" and e["payload"]["approval_id"] == void for e in app.bus.since(0, 10000))
    man = json.loads((tmp_path / "man.json").read_text())
    assert {i for i, r in man["results"].items() if r["result"] == "deleted" and r["verified"]} == {void, deny, sched, shown}
    assert man["before"][void]["audit"] == 1 and man["before"][shown]["audit"] == 0

    # 再跑一遍：幂等，没有要处理的
    out.clear()
    assert await tool.run(a, db=tool.LocalDb(a.db), core_factory=factory(app), out=out.append) == 0
    assert "没有要处理的" in "\n".join(out)

    # rollback：dry-run 只列；--apply 退回临时隐藏（audit=1、deleted_at 清掉）；--visible 则卡重新出现
    out.clear()
    r = ns(app, tmp_path, rollback=True)
    assert await tool.run(r, db=tool.LocalDb(r.db), out=out.append) == 0 and row(app, void)["deleted_at"]
    r = ns(app, tmp_path, rollback=True, apply=True)
    assert await tool.run(r, db=tool.LocalDb(r.db), out=out.append) == 0
    for i in (void, deny, sched, shown):
        assert row(app, i)["deleted_at"] is None and row(app, i)["audit"] == 1, i
    assert row(app, keep)["audit"] == 1  # 没删过的不碰


async def test_visible_rollback_brings_cards_back(app, tmp_path):
    app.session_store.main_session_id()
    a1, a2 = card(app, "apr_a", "voided"), card(app, "apr_b", "denied")
    hide_ids(app, tmp_path, [a1, a2])
    a = ns(app, tmp_path, ids=[a1, a2], apply=True)
    assert await tool.run(a, db=tool.LocalDb(a.db), core_factory=factory(app), out=lambda *_: None) == 0
    assert set(await listed(app)) == set()
    r = ns(app, tmp_path, rollback=True, apply=True, visible=True)
    assert await tool.run(r, db=tool.LocalDb(r.db), out=lambda *_: None) == 0
    assert set(await listed(app)) == {a1, a2}


async def test_failed_delete_restores_hidden_state(app, tmp_path):
    app.session_store.main_session_id()
    ok, bad = card(app, "apr_ok", "voided"), card(app, "apr_bad", "voided")
    hide_ids(app, tmp_path, [ok, bad])
    out: list[str] = []
    a = ns(app, tmp_path, ids=[ok, bad], apply=True)
    code = await tool.run(a, db=tool.LocalDb(a.db), core_factory=factory(app, fail=(bad,)), out=out.append)
    assert code == 1 and "已恢复成临时隐藏" in "\n".join(out)
    assert row(app, bad)["audit"] == 1 and row(app, bad)["deleted_at"] is None  # 失败的这张没有被留成露出来的状态
    assert row(app, ok)["deleted_at"] and set(await listed(app)) == set()


async def test_old_core_without_approvals_delete_changes_nothing(app, tmp_path):
    app.session_store.main_session_id()
    c1 = card(app, "apr_old", "voided")
    hide_ids(app, tmp_path, [c1])
    out: list[str] = []
    a = ns(app, tmp_path, ids=[c1], apply=True)
    assert await tool.run(a, db=tool.LocalDb(a.db), core_factory=factory(app, methods={"approvals.list"}), out=out.append) == 3
    assert "unknown_method" in "\n".join(out) and row(app, c1)["audit"] == 1 and not (tmp_path / "man.json").exists()  # 探测在改库之前


async def test_schema_without_deleted_at_refuses(app, tmp_path):
    db = tmp_path / "old.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE approvals(approval_id TEXT PRIMARY KEY, status TEXT, origin TEXT, session_id TEXT, audit INTEGER, created_at REAL, decided_at REAL, turn_id TEXT, card TEXT, decided_by TEXT, tool TEXT)")
    c.execute("CREATE TABLE phone_runs(run_id TEXT, status TEXT, ended_at REAL)")
    c.execute("CREATE TABLE events(type TEXT, payload TEXT)")
    c.commit()
    c.close()
    out: list[str] = []
    a = ns(app, tmp_path, ids=["apr_x"], db=str(db))
    assert await tool.run(a, db=tool.LocalDb(str(db)), out=out.append) == 3
    assert "没有 approvals.deleted_at 列" in "\n".join(out)


async def test_default_ids_come_from_hide_manifests(app, tmp_path):
    app.session_store.main_session_id()
    one, two = card(app, "apr_one", "voided"), card(app, "apr_two", "denied")
    hide_ids(app, tmp_path, [one])
    import time

    time.sleep(1.1)  # 清单文件名带秒
    hide_ids(app, tmp_path, [two])
    assert len(list((tmp_path / "bak").glob("*.json"))) == 2
    out: list[str] = []
    a = ns(app, tmp_path)  # 不给 --ids：并集
    assert await tool.run(a, db=tool.LocalDb(a.db), out=out.append) == 0
    assert "目标 2 张（来自 2 份隐藏清单" in "\n".join(out) and "计划：删 2" in "\n".join(out)


async def test_refuses_live_access_during_release(app, tmp_path, monkeypatch):
    monkeypatch.setattr(tool, "release_running", lambda: ["123 bash release_now.sh"])
    out: list[str] = []
    a = ns(app, tmp_path, db=None, ssh="daheng")
    assert await tool.run(a, db=object(), out=out.append) == 4  # 没碰 db（给的是 object()）
    assert "不碰线上" in "\n".join(out)
    # 本机隔离库（--db）不受限
    a = ns(app, tmp_path, ids=["apr_nope"])
    assert await tool.run(a, db=tool.LocalDb(a.db), out=lambda *_: None) == 0


def test_remote_op_entry_roundtrip(app, tmp_path, capsys):
    """经 ssh 在 Core 机器上跑的入口（python3 - --remote-op <b64>）：返回一行 JSON。"""
    import base64

    app.session_store.main_session_id()
    cid = card(app, "apr_r", "voided")
    payload = base64.b64encode(json.dumps({"op": "inspect", "ids": [cid, "apr_zz"], "kw": {}, "db": str(app.db.path)}).encode()).decode()
    assert tool.main(["--remote-op", payload]) == 0
    res = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert res["has_deleted_at"] and res["cards"][cid]["status"] == "timed_out" and res["cards"]["apr_zz"] == {"found": False}


@pytest.mark.parametrize("flag", ["--dry-run", "--apply"])
def test_dry_run_and_apply_are_exclusive(flag):
    with pytest.raises(SystemExit):
        tool.parser().parse_args(["--dry-run", "--apply"])
    assert getattr(tool.parser().parse_args([flag]), flag.lstrip("-").replace("-", "_")) is True
