# artifacts 大文件版本快照的清理归复制任务自己所有：取消 / 超时 / OSError / 晚到完成都不能泄漏
# 临时快照，也不能另起等待线程占用有限资源池造成互等。覆盖成功传输、复制中取消、复制前（排队等票）取消、
# 复制超时、快照校验失败、复制线程晚到完成与临时文件无残留。
from __future__ import annotations

import asyncio
import hashlib
import json
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from pam.entry import files_http
from pam.jobs import policy, resources
from pam.jobs.bg import Bg

LARGE_SIZE = 4 * 1024 * 1024 + 1
LARGE_BYTES = b"\0" * LARGE_SIZE
LARGE_SHA = hashlib.sha256(LARGE_BYTES).hexdigest()


class _DB:
    def __init__(self, row: dict):
        self.row = row

    def one(self, sql: str, params=()):
        return self.row


class _WS:
    def __init__(self, root: Path):
        self._root = root

    def path(self, rel: str) -> Path:
        return self._root / rel


class _Artifacts:
    def file_info(self, a: dict) -> dict:
        return {"download_name": "blob.bin"}


def _setup(tmp_path: Path, *, write_large: bool = False):
    d = tmp_path / "artifacts"
    d.mkdir(exist_ok=True)
    p = d / "blob.bin"
    if write_large:
        p.write_bytes(LARGE_BYTES)
    else:
        with p.open("wb") as f:
            f.truncate(LARGE_SIZE)  # 稀疏大文件：只让 handler 走大文件快照分支，内容由替身复制线程负责
    row = {"artifact_id": "art_1", "path": "artifacts/blob.bin", "deleted": 0}
    app = SimpleNamespace(db=_DB(row), ws=_WS(tmp_path), artifacts=_Artifacts(), cfg=SimpleNamespace())
    return files_http.FilesHttp(app), row, p


def _req(sha: str):
    return SimpleNamespace(query={"sha256": sha}, headers={}, method="GET")


def _snaps(tmp_path: Path, monkeypatch) -> Path:
    snaps = tmp_path / "snaps"
    snaps.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(snaps))
    return snaps


def _bind_bg(monkeypatch) -> Bg:
    book = Bg(None)  # type: ignore[arg-type]
    monkeypatch.setattr(files_http.bg, "current", lambda: book)
    return book


def _no_reaper_thread() -> bool:
    return not any(t.name == "artifact-snapshot-reap" for t in threading.enumerate())


async def _wait_until(pred, timeout_s: float = 5.0) -> None:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if pred():
            return
        await asyncio.sleep(0.01)
    assert pred()


@asynccontextmanager
async def _serve(h: files_http.FilesHttp, monkeypatch):
    monkeypatch.setattr(files_http.trust, "bearer", lambda *a, **k: None)
    wa = web.Application()
    wa.router.add_get("/v1/artifacts/{id}/file", h.h_artifact_file)
    client = TestClient(TestServer(wa))
    await client.start_server()
    try:
        yield client
    finally:
        await client.close()


async def test_large_versioned_download_success_and_no_snapshot_left(tmp_path, monkeypatch):
    """成功传输：大文件按 sha256 走临时快照，正文完整，响应结束后快照被清掉。"""
    snaps = _snaps(tmp_path, monkeypatch)
    _bind_bg(monkeypatch)
    h, _, _ = _setup(tmp_path, write_large=True)
    real = files_http._snapshot_verified_artifact
    created: list[str] = []

    def tracking(path, expected_sha):
        out = real(path, expected_sha)
        if out:
            created.append(out)
        return out

    monkeypatch.setattr(files_http, "_snapshot_verified_artifact", tracking)
    async with _serve(h, monkeypatch) as c:
        r = await c.get(f"/v1/artifacts/art_1/file?sha256={LARGE_SHA}")
        assert r.status == 200
        body = await r.read()
    assert len(body) == LARGE_SIZE and hashlib.sha256(body).hexdigest() == LARGE_SHA
    assert created and len(created) == 1
    assert not Path(created[0]).exists()
    assert list(snaps.iterdir()) == []


async def test_snapshot_is_not_deleted_before_response_takes_it(tmp_path, monkeypatch):
    """复制完成后所有权交给响应对象前，快照仍完整可用；响应丢弃时才删除。"""
    snaps = _snaps(tmp_path, monkeypatch)
    _bind_bg(monkeypatch)
    h, row, _ = _setup(tmp_path)

    def fake_copy(path, expected_sha):
        out = snaps / "owned-snapshot.bin"
        out.write_bytes(b"snapshot-body")
        return str(out)

    monkeypatch.setattr(files_http, "_snapshot_verified_artifact", fake_copy)
    resp = await h._artifact_file(row, req=_req("0" * 64))
    assert isinstance(resp, files_http._SnapshotFileResponse)
    snap = Path(resp._cleanup_path)
    assert snap.exists() and snap.read_bytes() == b"snapshot-body"
    resp._drop_snapshot()
    assert not snap.exists() and list(snaps.iterdir()) == []


async def test_cancel_during_copy_late_worker_deletes_snapshot(tmp_path, monkeypatch):
    """复制中取消：handler 立即退出、不再起等线程；复制线程晚到完成时自己删除快照。"""
    snaps = _snaps(tmp_path, monkeypatch)
    _bind_bg(monkeypatch)
    h, row, _ = _setup(tmp_path)
    started, release = threading.Event(), threading.Event()
    produced: list[Path] = []

    def fake_copy(path, expected_sha):
        started.set()
        assert release.wait(5)
        out = snaps / "late-snapshot.bin"
        out.write_bytes(b"late")
        produced.append(out)
        return str(out)

    monkeypatch.setattr(files_http, "_snapshot_verified_artifact", fake_copy)
    task = asyncio.create_task(h._artifact_file(row, req=_req("0" * 64)))
    await _wait_until(started.is_set)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _no_reaper_thread()
    assert not produced and list(snaps.iterdir()) == []
    release.set()
    await _wait_until(lambda: bool(produced) and not produced[0].exists())
    assert list(snaps.iterdir()) == []


async def test_cancel_before_copy_acquires_pool_does_not_deadlock(tmp_path, monkeypatch):
    """复制前（还在等 data_controls 票）取消：取消不阻塞、不占票等待；释放名额后晚到的复制仍安全清理。"""
    snaps = _snaps(tmp_path, monkeypatch)
    book = _bind_bg(monkeypatch)
    h, row, _ = _setup(tmp_path)
    policy.override_resource("data_controls", 1)
    quota = resources.shared()
    holder = await quota.acquire("data_controls", "test-holder")
    started, release = threading.Event(), threading.Event()
    produced: list[Path] = []

    def fake_copy(path, expected_sha):
        started.set()
        assert release.wait(5)
        out = snaps / "queued-late-snapshot.bin"
        out.write_bytes(b"queued-late")
        produced.append(out)
        return str(out)

    monkeypatch.setattr(files_http, "_snapshot_verified_artifact", fake_copy)
    task = asyncio.create_task(h._artifact_file(row, req=_req("0" * 64)))
    await _wait_until(lambda: quota.usage("data_controls").waiting == 1)
    assert not started.is_set()
    task.cancel()
    try:
        await asyncio.wait_for(task, timeout=1.0)
    except asyncio.CancelledError:
        pass
    assert _no_reaper_thread()
    assert list(snaps.iterdir()) == []
    quota.release(holder)
    await _wait_until(started.is_set)
    release.set()
    await _wait_until(lambda: bool(produced) and not produced[0].exists())
    await _wait_until(lambda: book.count(kind="thread") == 0)
    assert list(snaps.iterdir()) == []


async def test_copy_timeout_returns_503_and_late_snapshot_is_removed(tmp_path, monkeypatch):
    """复制超时：返回 503；线程仍在跑，晚到产出的快照由复制线程删除，不留等线程。"""
    snaps = _snaps(tmp_path, monkeypatch)
    _bind_bg(monkeypatch)
    h, row, _ = _setup(tmp_path)
    policy.override("data_controls", timeout_s=0.05)
    started, release = threading.Event(), threading.Event()
    produced: list[Path] = []

    def fake_copy(path, expected_sha):
        started.set()
        assert release.wait(5)
        out = snaps / "timeout-late-snapshot.bin"
        out.write_bytes(b"timeout-late")
        produced.append(out)
        return str(out)

    monkeypatch.setattr(files_http, "_snapshot_verified_artifact", fake_copy)
    task = asyncio.create_task(h._artifact_file(row, req=_req("0" * 64)))
    await _wait_until(started.is_set)
    resp = await asyncio.wait_for(task, timeout=2.0)
    assert resp.status == 503
    assert json.loads(resp.body)["error"]["code"] == "timeout"
    assert _no_reaper_thread()
    assert not produced and list(snaps.iterdir()) == []
    release.set()
    await _wait_until(lambda: bool(produced) and not produced[0].exists())
    assert list(snaps.iterdir()) == []


async def test_copy_oserror_returns_404_and_cleans_up(tmp_path, monkeypatch):
    """复制线程报 OSError：返回 404，不遗留快照，也不起等线程。"""
    snaps = _snaps(tmp_path, monkeypatch)
    _bind_bg(monkeypatch)
    h, row, _ = _setup(tmp_path)

    def fake_copy(path, expected_sha):
        raise OSError("read failed")

    monkeypatch.setattr(files_http, "_snapshot_verified_artifact", fake_copy)
    resp = await h._artifact_file(row, req=_req("0" * 64))
    assert resp.status == 404
    assert json.loads(resp.body)["error"]["code"] == "not_found"
    assert _no_reaper_thread()
    assert list(snaps.iterdir()) == []


async def test_snapshot_checksum_mismatch_returns_409_and_no_temp_left(tmp_path, monkeypatch):
    """快照校验失败：返回 409 stale；_snapshot_verified_artifact 自己清理临时文件。"""
    snaps = _snaps(tmp_path, monkeypatch)
    _bind_bg(monkeypatch)
    h, row, p = _setup(tmp_path, write_large=True)
    wrong_sha = "0" * 64
    assert wrong_sha != hashlib.sha256(p.read_bytes()).hexdigest()
    resp = await h._artifact_file(row, req=_req(wrong_sha))
    assert resp.status == 409
    assert json.loads(resp.body)["error"]["code"] == "stale"
    assert list(snaps.iterdir()) == []
