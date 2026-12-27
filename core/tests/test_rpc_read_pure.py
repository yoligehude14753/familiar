# 读方法（kind=read）只读：用假 App 逐个调，调用前后库内容、磁盘、事件、后台任务都不能变（基线 0）。
# 端上对 read 自动重试一次，读方法带写副作用，重试就会重复写。种子数据里带「旧数据」形状（缺线程的目标、没指纹的产物、过期的备份……），免得只测空库。
# 怎么跑：REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_rpc_read_pure.py" bash ops/release/tools/remote_test.sh core
from __future__ import annotations

import asyncio
import builtins
import hashlib
import io
import json
import os
import traceback
from contextlib import contextmanager
from pathlib import Path

from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

SKIP: dict[str, str] = {}


def db_digest(app) -> dict[str, str]:
    out = {}
    for (t,) in app.db.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
        rows = sorted(json.dumps(list(r), default=str, ensure_ascii=False) for r in app.db.conn.execute(f'SELECT * FROM "{t}"').fetchall())
        out[t] = hashlib.sha1("\n".join(rows).encode()).hexdigest()
    return out


def disk_digest(app) -> dict[str, int]:
    out = {}
    for dp, dn, fn in os.walk(app.cfg.data_dir):
        dn[:] = [d for d in dn if d not in (".git", "__pycache__")]
        for name in [*fn, *dn]:
            if name.endswith(("-wal", "-shm")) or name.startswith("pam.db"):
                continue
            p = os.path.join(dp, name)
            try:
                out[p] = os.stat(p).st_mtime_ns if name in fn else 0
            except OSError:
                pass
    return out


@contextmanager
def watch_writes(app, hits: list[str]):
    """记下读方法调用期间谁在写（库写事务、事件、开文件写、建目录、起任务）：断言信息里带调用栈，一眼看到是哪一行。"""
    def where(what: str) -> None:
        frames = [f for f in traceback.extract_stack()[:-2] if "/pam/" in f.filename and "/tests/" not in f.filename][-5:]
        hits.append(what + " <- " + " > ".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in frames))

    db, bus = app.db, app.bus
    w0, e0, o0, m0, v0 = type(db).write, bus.emit, builtins.open, Path.mkdir, os.open

    def write(self):
        where("db.write")
        return w0(self)

    def emit(*a, **k):
        where("bus.emit " + str(a[0] if a else ""))
        return e0(*a, **k)

    def opn(f, mode="r", *a, **k):
        if isinstance(mode, str) and any(c in mode for c in "wax+") and "/pam" in str(f):
            where(f"open {mode} {f}")
        return o0(f, mode, *a, **k)

    def osopen(path, flags, *a, **k):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT) and "/pam" in str(path):
            where(f"os.open {path}")
        return v0(path, flags, *a, **k)

    def mkdir(self, *a, **k):
        if not self.exists():
            where(f"mkdir {self}")
        return m0(self, *a, **k)

    type(db).write, bus.emit, builtins.open, io.open, Path.mkdir, os.open = write, emit, opn, opn, mkdir, osopen
    try:
        yield
    finally:
        type(db).write, bus.emit, builtins.open, io.open, Path.mkdir, os.open = w0, e0, o0, o0, m0, v0


def read_methods(rpc) -> list[str]:
    return sorted(r.name for r in rpc._table.routes() if r.kind == "read")


async def probe(app, rpc, name: str, param_sets: list[dict]) -> dict:
    seen = {}
    for params in param_sets:
        db0, disk0, hits = db_digest(app), disk_digest(app), []
        before = set(asyncio.all_tasks())
        with watch_writes(app, hits):
            try:
                await asyncio.wait_for(rpc.call(name, dict(params), None), timeout=30)
            except Exception:  # noqa: BLE001  方法自己报错（缺参数、没权限）不是这里要查的
                pass
        await asyncio.sleep(0.05)
        new_tasks = [t for t in asyncio.all_tasks() - before if not t.done()]
        db1, disk1 = db_digest(app), disk_digest(app)
        d = {k: v for k, v in {
            "tables": sorted(t for t in db1 if db1[t] != db0.get(t)),
            "files": sorted(p for p in disk1.keys() | disk0.keys() if disk1.get(p) != disk0.get(p))[:5],
            "tasks": sorted({getattr(t.get_coro(), "__qualname__", "?") for t in new_tasks}),
        }.items() if v}
        for t in new_tasks:
            t.cancel()
        if d:
            seen[json.dumps(params, ensure_ascii=False)] = {**d, "writes": hits[:6]}
    return seen


def seed(app) -> dict:
    """种子：主会话有对话，一个缺讨论线程的目标，一个没指纹的产物，一份过期备份，没有主 Bot 那一行，没有可用模型来源。"""
    from pam.model import engines

    st = app.session_store
    sid = st.main_session_id()
    for i in range(3):
        st.add_message(sid, "user", f"测试 第{i}句")
        st.add_message(sid, "assistant", f"回复 {i}")
    g = app.goals.create("读方法体检的目标")
    with app.db.write() as c:
        c.execute("UPDATE goals SET thread_session_id=NULL WHERE goal_id=?", (g["goal_id"],))
        c.execute("DELETE FROM bots")
    app.ws.write("outputs/seed.txt", "hello", commit_msg="seed")
    art = app.artifacts.register("outputs/seed.txt")
    with app.db.write() as c:
        c.execute("UPDATE artifacts SET sha256=NULL WHERE artifact_id=?", (art["artifact_id"],))
    bdir = app.cfg.data_dir / "backups"
    bdir.mkdir(parents=True, exist_ok=True)
    (bdir / "bak_0123456789ab.zip").write_bytes(b"PK")
    (bdir / "bak_0123456789ab.json").write_text(json.dumps({"backup_id": "bak_0123456789ab", "created_at": 1, "expires_at": 1}), encoding="utf-8")
    app.ws.flush()
    app.cfg.providers = []
    engines._state(app)["auto"] = True
    return {"session_id": sid, "goal_id": g["goal_id"], "artifact_id": art["artifact_id"], "query": "测试", "q": "测试", "id": "x"}


async def test_read_methods_leave_no_trace(app, monkeypatch, tmp_path):
    monkeypatch.setenv("PAM_AGENT_HOME", str(tmp_path / "agent_home"))
    rpc = Rpc(app, background=lambda c: None)
    ids = seed(app)
    assert not app.model_sources.view(refresh=False)["usable"]  # models.list 只在没有可用来源时才有「找引擎」的路径，种子要走到它
    param_sets = [{}, ids, {"day": "2026-01-01", "limit": 5}]
    bad = {}
    for name in read_methods(rpc):
        if name in SKIP:
            continue
        r = await probe(app, rpc, name, param_sets)
        if r:
            bad[name] = r
    assert not bad, "读方法改了库 / 磁盘 / 起了后台任务（基线 0）：\n" + json.dumps(bad, ensure_ascii=False, indent=1)


async def test_probe_catches_a_read_that_writes(app):
    """探针自检：读方法里写库 / 建文件 / 起任务，探针一定报出来。"""
    from pam.base.rpc_base import Route

    async def dirty(p, conn):
        app.db.kv_set("probe.x", "1")
        (app.cfg.data_dir / "probe_dir").mkdir()
        asyncio.ensure_future(asyncio.sleep(5))
        return {}

    rpc = Rpc(app, background=lambda c: None)
    rpc.register([Route("probe.dirty", dirty, owner="U25-entry-shell", kind="read")])
    r = await probe(app, rpc, "probe.dirty", [{}])
    assert r["{}"]["tables"] == ["kv"] and r["{}"]["files"] and r["{}"]["tasks"]
