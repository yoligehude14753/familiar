# 补扫 核心3c（chat / entry）：上传会话清理与半截丢失
import asyncio
import os
import time

import pytest

import pam.ingest.uploads as up
from conftest import tool_call
from pam.base.rpc_base import RpcError
from pam.chat import user_input
from pam.entry.rpc import Rpc
from test_gateway import client, login  # noqa: F401  （client 是夹具）


def rpc(app):
    return Rpc(app, background=lambda c: asyncio.ensure_future(c))


# ---------- 组 2：上传会话 ----------
def _old(path, hours):
    t = time.time() - hours * 3600
    os.utime(path, (t, t))


async def test_sweep_keeps_session_whose_part_is_still_being_written(app):
    u = app.uploads
    b = u.begin("大.bin", 100)
    d = u._sess_dir()
    _old(d / f"{b['upload_id']}.json", 25)  # begin 时写的说明早过 24 小时，但半截文件刚收过字节
    other = u.begin("别的.bin", 10)
    for ext in ("json", "part"):
        _old(d / f"{other['upload_id']}.{ext}", 25)
    u._sweep()
    assert (d / f"{b['upload_id']}.json").exists() and (d / f"{b['upload_id']}.part").exists()  # 正在传的不能删
    assert not (d / f"{other['upload_id']}.json").exists() and not (d / f"{other['upload_id']}.part").exists()  # 真闲置的照删


async def test_sweep_tolerates_file_vanishing_midway(app, monkeypatch):
    u = app.uploads
    b = u.begin("x.bin", 1)
    from pathlib import Path
    real = Path.stat

    def flaky(self, *a, **k):
        if self.suffix == ".part":
            raise FileNotFoundError(self)
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "stat", flaky)
    u._sweep()  # 别的请求刚删掉文件：不能抛错把 begin 变成 500
    monkeypatch.undo()
    assert b["upload_id"]


async def test_missing_part_is_session_gone_not_500(app):
    u = app.uploads
    b = u.begin("x.bin", 4)
    (u._sess_dir() / f"{b['upload_id']}.part").unlink()  # 传满挪走后登记失败 / 被清理：说明还在，半截没了
    with pytest.raises(KeyError):
        u.status(b["upload_id"])
    class S:
        async def read_chunk(self, n):
            return b""
    with pytest.raises(KeyError):
        await u.append(b["upload_id"], 0, S())


async def test_http_missing_part_is_404_restart(client, app):  # noqa: F811
    tok = (await login(client, app))["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    b = await (await client.post("/v1/uploads", json={"name": "x.bin", "size": 4}, headers=h)).json()
    (app.uploads._sess_dir() / f"{b['upload_id']}.part").unlink()
    assert (await client.get(f"/v1/uploads/{b['upload_id']}", headers=h)).status == 404
    assert (await client.put(f"/v1/uploads/{b['upload_id']}?offset=0", data=b"abcd", headers=h)).status == 404


