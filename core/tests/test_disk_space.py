# 磁盘快满（D35 §2.4，docs/design/disk-space.md）：量的是数据目录那块盘；线用 diskspace 的三档（这里钉成服务器那套 20 / 5 / 2 GB）：
# low 停后台大写入，critical 推一次；上传查 readonly 那条保底线；导出 / 备份按 data_controls 的估算拦；读过的旧图按上限删。
from __future__ import annotations

import os
import types
from collections import namedtuple

import pytest

from pam.base import disk, diskspace
from pam.runtime import procs
from pam.ingest import history, images
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）
from test_uploads import upload

GB = disk.GB
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 200
SHOT = "android.screenshots"
Usage = namedtuple("Usage", "total used free")


@pytest.fixture
def free(app, monkeypatch):
    """把剩余空间钉成 box[0] 字节；记下量的是哪条路径。测试默认关着护栏（PAM_MIN_DISK_GB=0、PAM_DISK_TIERS=0），这里打开。"""
    app.cfg.min_disk_gb = 20
    box, asked = [100 * GB], []

    def fake(path):
        asked.append(str(path))
        return Usage(1000 * GB, 0, box[0])

    def fake_vfs(path):
        asked.append(str(path))
        return types.SimpleNamespace(f_bavail=box[0] // 4096, f_frsize=4096)

    monkeypatch.setattr(procs.shutil, "disk_usage", fake)  # procs、data_controls 用 shutil.disk_usage（同一个模块）
    monkeypatch.setattr(diskspace, "statvfs", fake_vfs)
    monkeypatch.setattr(diskspace, "profile", lambda: "server")
    monkeypatch.setattr(diskspace, "_state", {})
    monkeypatch.setenv("PAM_DISK_TIERS", "1")
    yield box, asked


def set_free(box, n):
    box[0] = n - n % 4096
    diskspace._state.clear()


def test_tiers_come_from_diskspace(app, free):
    box, _ = free
    assert diskspace.thresholds() == {"low": 20 * GB, "critical": 5 * GB, "readonly": 2 * GB}
    for n, lvl in ((30 * GB, "ok"), (10 * GB, "low"), (4 * GB, "critical"), (1 * GB, "readonly")):
        set_free(box, n)
        assert disk.storage(app)["level"] == lvl


def test_measures_data_dir_and_disk_low_checks_it(app, free):
    box, asked = free
    diskspace.state(app, fresh=True)
    assert asked[-1] == str(app.cfg.data_dir)
    set_free(box, 1 * GB)
    msg = procs.disk_low(20, "/", str(app.cfg.data_dir))
    assert "只剩 1.0G" in msg
    set_free(box, 30 * GB)
    assert procs.disk_low(20, "/", str(app.cfg.data_dir)) == "" and asked[-2:] == ["/", str(app.cfg.data_dir)]


def test_almost_full_pauses_background_and_notifies_once(app, free):
    box, _ = free
    sid = app.session_store.main_session_id()
    assert history.advice(app)["yield"] is False
    set_free(box, int(4 * GB))
    a = history.advice(app)
    assert a["yield"] is True and a["wait_ms"] >= 60_000
    history.advice(app)
    rows = app.db.all("SELECT content FROM messages WHERE session_id=? AND content LIKE ?", (sid, "Familiar 那台机器空间快满了%"))
    assert len(rows) == 1 and "只剩 4.0 GB" in rows[0]["content"] and "点开看看哪些占地方" in rows[0]["content"]
    set_free(box, int(5.5 * GB))  # 回到 critical 线上但不到 rearm：不解除、不再推
    history.advice(app)
    assert app.db.kv_get(disk.KV_NOTIFIED) == "1"
    set_free(box, 7 * GB)  # 过了 rearm 就解除；还在 low 一档，大批读取照样让路
    assert history.advice(app)["yield"] is True and app.db.kv_get(disk.KV_NOTIFIED) is None
    set_free(box, 30 * GB)
    assert history.advice(app)["yield"] is False
    set_free(box, 3 * GB)
    history.advice(app)
    assert len(app.db.all("SELECT 1 FROM messages WHERE session_id=? AND content LIKE ?", (sid, "Familiar 那台机器空间快满了%"))) == 2


async def test_image_put_refused_when_almost_full(client, app, free):  # noqa: F811
    box, _ = free
    tok = (await login(client, app))["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    app.ingest.register_source(SHOT, platform="android", origin_kind="image")
    set_free(box, 1 * GB)
    r = await client.post(f"/v1/ingest/image?source={SHOT}&name=a1", data=JPEG, headers=h)
    assert r.status == 507 and (await r.json())["error"]["code"] == "disk_full"
    assert not (app.ingest.raw_root() / SHOT / "a1.jpg").exists()
    set_free(box, 50 * GB)
    assert (await client.post(f"/v1/ingest/image?source={SHOT}&name=a1", data=JPEG, headers=h)).status == 200


async def test_upload_needs_size_plus_floor(client, app, free):  # noqa: F811
    box, _ = free
    tok = (await login(client, app))["access_token"]
    set_free(box, int(1.5 * GB))
    r = await upload(client, tok, ("a.txt", b"hello", "text/plain"))
    assert r.status == 507 and (await r.json())["error"]["message"] == "Familiar 那台机器空间不够，存不下这个文件"
    set_free(box, 3 * GB)
    h = {"Authorization": f"Bearer {tok}"}
    assert (await client.post("/v1/uploads", json={"name": "big.mov", "size": 2 * GB}, headers=h)).status == 507
    assert (await client.post("/v1/uploads", json={"name": "ok.mov", "size": 100}, headers=h)).status == 200
    assert (await upload(client, tok, ("a.txt", b"hello", "text/plain"))).status == 200


@pytest.mark.cfg(modules={"data_controls": True})
async def test_export_and_backup_refused_without_room(client, app, free):  # noqa: F811
    box, _ = free
    app.modules.set("data_controls", True)
    tok = (await login(client, app))["access_token"]
    w, _ = await connect(client, tok)
    set_free(box, 100 << 20)  # 导出 / 备份按 data_controls.archive_need + SPACE_MARGIN 拦
    r = await w.req("data.export", {})
    assert r["error"]["code"] == "disk_full" and "磁盘空间不够导出：大约要" in r["error"]["message"]
    assert not list((app.cfg.data_dir / "exports").glob("*"))
    from pam.datalife.data_controls import agent_name

    r = await w.req("data.reset", {"verify": {"device": True}, "confirm_name": agent_name(app)})
    assert r["error"]["code"] == "disk_full"
    assert app.session_store.main_session_id()  # 没动数据
    set_free(box, 50 * GB)
    assert "result" in await w.req("data.export", {})


def test_backup_sweeps_leftover_parts_and_failed_write(app, free, monkeypatch):
    import pam.datalife.data_controls as dc

    d = app.cfg.data_dir / "backups"
    d.mkdir(parents=True, exist_ok=True)
    (d / "bak_old.part").write_bytes(b"x" * 10)
    dc.make_backup(app, "reset")
    assert not (d / "bak_old.part").exists() and len(list(d.glob("bak_*.zip"))) == 1

    def boom(app_, out, **_kw):
        out.with_suffix(".part").write_bytes(b"half")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(dc, "build_archive", boom)
    with pytest.raises(OSError):
        dc.make_backup(app, "reset")
    assert not list(d.glob("*.part"))


def test_raw_images_over_cap_drop_oldest_read_only(app):
    ing = app.ingest
    ing.register_source(SHOT, platform="android", origin_kind="image")
    refs = [images.save(ing, SHOT, f"p{i}", JPEG) for i in range(4)]
    for i, ref in enumerate(refs):
        p = ing.raw_root() / SHOT / f"p{i}.jpg"
        os.utime(p, (1000 + i, 1000 + i))
    ents = ['[{"type": "image_type", "value": "chat"}]', "[]", '[{"type": "image_skip", "value": "otp"}]', '[{"type": "image_type", "value": "doc"}]']
    with app.db.write() as c:
        for i, ref in enumerate(refs):
            c.execute("INSERT INTO observations(id, source, kind, observed_at, entities, raw_ref, content_hash, created_at) VALUES(?,?,?,?,?,?,?,?)",
                      (f"obs_{i}", SHOT, "image", 1, ents[i], ref, f"h{i}", 1))
            c.execute("INSERT INTO observation_bodies(obs_id, text) VALUES(?,?)", (f"obs_{i}", "t"))
    n = images.prune(ing, cap=len(JPEG) * 2)  # 留两张：最旧的 p0（读过）、p2（没读成，也算读过）删；p1 没读不删
    left = sorted(p.name for p in (ing.raw_root() / SHOT).glob("*.jpg"))
    assert n == 2 and left == ["p1.jpg", "p3.jpg"]


def test_storage_row(app, free):
    box, _ = free
    set_free(box, int(3 * GB))
    s = disk.storage(app)
    assert s["level"] == "critical" and s["free"] == 3 * GB and s["text"].startswith("Familiar 占用 ") and s["text"].endswith("这台机器还剩 3.0 GB")
    assert {p["key"] for p in s["parts"]} == {"db", "workspace", "raw", "backups", "exports"}
    assert s["used"] == sum(p["bytes"] for p in s["parts"]) > 0
