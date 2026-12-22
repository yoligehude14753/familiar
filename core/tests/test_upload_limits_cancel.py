# 拍板：上传同时会话数与空间预留、移除与写入同锁
import asyncio
import time
from pathlib import Path

import pytest

import pam.ingest.uploads as up
from pam.base import disk
from pam.conf import familiar_env
from pam.entry import goals_rpc
from pam.entry.rpc import Rpc
from pam.runtime import vars as v


def rpc(app):
    return Rpc(app, background=lambda c: asyncio.ensure_future(c))


def put(app, **kv):
    familiar_env.update(Path(app.cfg.data_dir), {k: str(x) for k, x in kv.items()})
    v.reset()


# ---------- 组 1：同时会话数 + 预留 ----------
async def test_append_over_limit_refused_until_writer_exits(app):
    put(app, PAM_UPLOAD_SESSIONS_MAX=1)
    u = app.uploads
    a, b = u.begin("a.bin", 10), u.begin("b.bin", 10)
    entered, release = asyncio.Event(), asyncio.Event()

    class Slow:
        async def read_chunk(self, n):
            entered.set()
            await release.wait()
            return b""

    work = asyncio.create_task(u.append(a["upload_id"], 0, Slow()))
    await entered.wait()
    assert u._active() == (1, 20)
    with pytest.raises(up.TooMany):
        await u.append(b["upload_id"], 0, Slow())
    work.cancel()
    await asyncio.gather(work, return_exceptions=True)
    assert u._active() == (0, 20)
    release.set()
    await u.append(b["upload_id"], 0, Slow())


async def test_idle_or_finished_sessions_do_not_hold_slots(app):
    import os
    put(app, PAM_UPLOAD_SESSIONS_MAX=1)
    u = app.uploads
    a = u.begin("a.bin", 10)
    t = time.time() - 601
    os.utime(u._sess_dir() / f"{a['upload_id']}.part", (t, t))  # 空闲会话不占名额，仍预留空间
    b = u.begin("b.bin", 3)
    class S:
        def __init__(self): self.d = [b"abc"]
        async def read_chunk(self, n): return self.d.pop() if self.d else b""
    await u.append(b["upload_id"], 0, S())  # 传满：名额还回来
    u.begin("c.bin", 10)
    assert u.status(a["upload_id"])["offset"] == 0  # 停下的会话照样能接着传，不受限


async def test_begin_reserves_space_of_open_sessions(app, monkeypatch):
    put(app, PAM_UPLOAD_SESSIONS_MAX=8)
    seen = []
    monkeypatch.setattr(disk, "need", lambda a, n, what: seen.append(n))
    u = app.uploads
    u.begin("a.bin", 1000)
    u.begin("b.bin", 500)
    assert seen == [1000, 500 + 1000]  # 第二个要扣第一个还没写的 1000


async def test_idle_session_keeps_space_reservation(app, monkeypatch):
    import os
    seen = []
    monkeypatch.setattr(disk, "need", lambda a, n, what: seen.append(n))
    u = app.uploads
    a = u.begin("a", 100)
    old = time.time() - 601
    os.utime(u._sess_dir() / f"{a['upload_id']}.part", (old, old))
    u.begin("b", 200)
    assert seen == [100, 300]


# ---------- 组 2：移除与写入同一把锁 ----------
async def test_cancel_waits_for_chunk_in_flight(app):
    u = app.uploads
    b = u.begin("a.bin", 8)
    uid = b["upload_id"]
    gate = asyncio.Event()

    class Slow:
        def __init__(self): self.n = 0
        async def read_chunk(self, n):
            self.n += 1
            if self.n == 1:
                return b"abcd"
            await gate.wait()
            return b""

    t = asyncio.ensure_future(u.append(uid, 0, Slow()))
    await asyncio.sleep(0.05)
    c = asyncio.ensure_future(u.cancel(uid))
    await asyncio.sleep(0.05)
    assert not c.done() and (u._sess_dir() / f"{uid}.part").exists()  # 这一块还在写：移除要等，不能先把文件删了
    gate.set()
    await t
    await c
    assert not (u._sess_dir() / f"{uid}.part").exists() and not (u._sess_dir() / f"{uid}.json").exists()
    with pytest.raises(KeyError):
        await u.append(uid, 4, Slow())  # 删完再来块：404 从头


async def test_cancel_unknown_and_idle_still_work(app):
    u = app.uploads
    with pytest.raises(KeyError):
        await u.cancel("ups_nope")
    b = u.begin("a.bin", 8)
    await u.cancel(b["upload_id"])  # 没有在写的块：立刻删
    with pytest.raises(KeyError):
        u.status(b["upload_id"])


