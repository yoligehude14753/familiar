# 拍板：媒体 meta 边读边限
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
from test_gateway import client, login  # noqa: F401  （client 是夹具）


def rpc(app):
    return Rpc(app, background=lambda c: asyncio.ensure_future(c))


def put(app, **kv):
    familiar_env.update(Path(app.cfg.data_dir), {k: str(x) for k, x in kv.items()})
    v.reset()


# ---------- 组 4（A 类）：media meta 边读边限 ----------
async def test_media_meta_oversize_413_without_reading_all(client, app, monkeypatch):  # noqa: F811
    import aiohttp
    from pam.ingest import media_text
    tok = (await login(client, app))["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    big = aiohttp.FormData()
    big.add_field("meta", b" " * (media_text.META_MAX * 4), filename="m.json")
    r = await client.post("/v1/ingest/media?source=x&name=y", data=big, headers=h)
    assert r.status == 413


async def test_media_meta_small_still_parsed(client, app, monkeypatch):  # noqa: F811
    import aiohttp
    from pam.ingest import media_text
    got = {}
    monkeypatch.setattr(media_text, "save", lambda app, s, n, meta, pcm, dev: got.update(meta=meta))
    tok = (await login(client, app))["access_token"]
    fd = aiohttp.FormData()
    fd.add_field("meta", b'{"kind":"audio"}', filename="m.json")
    r = await client.post("/v1/ingest/media?source=x&name=y", data=fd, headers={"Authorization": f"Bearer {tok}"})
    assert r.status == 200 and got["meta"] == {"kind": "audio"}


async def test_media_upload_dropped_midway_is_499_not_500(client, app, monkeypatch):  # noqa: F811
    """手机上传到一半断线：读 multipart 抛 ConnectionResetError，不能冒泡成 500（daheng 11-23 一天 44 条 500 全是这个），
    回 499，也不能把半截的包交给 media_text.save。"""
    import aiohttp
    from aiohttp import web
    from pam.ingest import media_text

    saved = []
    monkeypatch.setattr(media_text, "save", lambda *a, **k: saved.append(a))

    async def dropped(self):
        raise ConnectionResetError("Connection lost")

    monkeypatch.setattr(web.BaseRequest, "multipart", dropped)
    tok = (await login(client, app))["access_token"]
    fd = aiohttp.FormData()
    fd.add_field("meta", b'{"kind":"audio"}', filename="m.json")
    r = await client.post("/v1/ingest/media?source=x&name=y", data=fd, headers={"Authorization": f"Bearer {tok}"})
    assert r.status == 499
    assert (await r.json())["error"]["code"] == "client_closed"
    assert not saved
