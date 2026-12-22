# 云电脑就绪自检（core/src/pam/browser/selfcheck.py，GET /v1/browser/selfcheck）：状态文件三态、缺二进制、--version 卡住、异常、非 Linux 无画面、接口鉴权
import asyncio
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from pam.browser import runtime as rtm
from pam.browser import selfcheck as sc
from pam.entry.gateway import Gateway
from conftest import gw_tasks



@pytest.fixture
def linux(monkeypatch, tmp_path):
    """装作 Linux、三个二进制都在、Chromium 是个能输出版本号的假脚本。"""
    monkeypatch.setattr(rtm, "MODE", "auto")
    monkeypatch.setattr(sc.sys, "platform", "linux")
    monkeypatch.setattr(sc.shutil, "which", lambda b: f"/usr/bin/{b}")
    exe = tmp_path / "chrome"
    exe.write_text("#!/bin/sh\necho 'Chromium 140.0.7339.16'\n")
    exe.chmod(0o755)

    async def path():
        return str(exe)

    monkeypatch.setattr(sc, "chromium_path", path)
    return exe


def status(tmp_path, text):
    (tmp_path / sc.STATUS_FILE).write_text(text)


async def test_installing(linux, tmp_path):
    status(tmp_path, "installing\n")
    r = await sc.selfcheck(tmp_path)
    assert r["status"] == "unverified" and r["reason"] == "正在安装云电脑依赖，可以先聊天"
    assert isinstance(r["checked_ms"], int)


async def test_installing_stage(linux, tmp_path):
    """install_browser_linux.sh 后台装时每阶段写 installing:<阶段>，就绪页能看到装到哪了。"""
    status(tmp_path, "installing:下载 Chromium（约 190 MB）\n")
    r = await sc.selfcheck(tmp_path)
    assert r["status"] == "unverified" and r["reason"] == "正在安装云电脑依赖（下载 Chromium（约 190 MB）），可以先聊天"


async def test_failed_reason(linux, tmp_path):
    status(tmp_path, "failed:apt-get 拿不到锁\n")
    assert await sc.selfcheck(tmp_path) == {"status": "failed", "reason": "apt-get 拿不到锁", "checked_ms": pytest.approx(0, abs=1000)}


async def test_done_all_present(linux, tmp_path):
    status(tmp_path, "done\n")
    r = await sc.selfcheck(tmp_path)
    assert r["status"] == "ok" and "140.0.7339.16" in r["reason"]


async def test_no_status_file_still_checks(linux, tmp_path):
    assert (await sc.selfcheck(tmp_path))["status"] == "ok"


async def test_done_but_missing_binary(linux, tmp_path, monkeypatch):
    status(tmp_path, "done")
    monkeypatch.setattr(sc.shutil, "which", lambda b: None if b == "x11vnc" else f"/usr/bin/{b}")
    assert await sc.selfcheck(tmp_path) == {"status": "failed", "reason": "缺少 x11vnc", "checked_ms": pytest.approx(0, abs=1000)}


async def test_missing_chromium(linux, tmp_path):
    linux.unlink()
    r = await sc.selfcheck(tmp_path)
    assert r["status"] == "failed" and r["reason"] == "缺少 Chromium"


async def test_version_without_number_is_failed(linux, tmp_path):
    linux.write_text("#!/bin/sh\necho oops\n")
    assert (await sc.selfcheck(tmp_path))["status"] == "failed"


async def test_version_nonzero_exit_is_failed(linux, tmp_path):
    linux.write_text("#!/bin/sh\necho 'Chromium 140.0.1.1'\nexit 1\n")
    assert (await sc.selfcheck(tmp_path))["status"] == "failed"


async def test_version_hangs_total_timeout(linux, tmp_path):
    """--version 卡住：总超时先到，回 unverified「检查超时」，进程被杀。"""
    linux.write_text("#!/bin/sh\nexec sleep 30\n")
    t0 = time.monotonic()
    r = await sc.selfcheck(tmp_path, total_s=0.5, version_s=5)
    assert r == {"status": "unverified", "reason": "检查超时", "checked_ms": pytest.approx(500, abs=400)}
    assert time.monotonic() - t0 < 2


async def test_version_hangs_version_timeout(linux, tmp_path):
    linux.write_text("#!/bin/sh\nexec sleep 30\n")
    r = await sc.selfcheck(tmp_path, total_s=5, version_s=0.3)
    assert r["status"] == "unverified" and "--version" in r["reason"]


async def test_default_budget_under_8s(linux, tmp_path, monkeypatch):
    """默认预算：driver 卡死也会在 8 秒内回 unverified（把 TOTAL_S 调小验证用的是同一条路径）。"""
    async def hang():
        await asyncio.sleep(60)

    monkeypatch.setattr(sc, "chromium_path", hang)
    monkeypatch.setattr(sc, "TOTAL_S", 0.3)
    r = await sc.selfcheck(tmp_path)
    assert r["status"] == "unverified" and r["reason"] == "检查超时"



def test_budget_constants():
    assert sc.TOTAL_S == 8 and sc.VERSION_S == 3


async def test_exception_is_unverified(linux, tmp_path, monkeypatch):
    async def boom():
        raise RuntimeError("driver 起不来")

    monkeypatch.setattr(sc, "chromium_path", boom)
    r = await sc.selfcheck(tmp_path)
    assert r["status"] == "unverified" and r["reason"].startswith("RuntimeError") and "driver 起不来" in r["reason"]


async def test_unreadable_status_is_unverified(linux, tmp_path):
    (tmp_path / sc.STATUS_FILE).mkdir()  # 是个目录：read_text 抛 IsADirectoryError
    r = await sc.selfcheck(tmp_path)
    assert r["status"] == "unverified" and r["reason"].startswith("IsADirectoryError")


async def test_not_linux_without_live_view(tmp_path, monkeypatch):
    """非 Linux 且不是 cast 模式（显式 headless）：没有实时画面，不检查；Mac / Windows 默认 cast 的检查见 test_browser_cast.py"""
    monkeypatch.setattr(rtm, "MODE", "headless")
    monkeypatch.setattr(sc.sys, "platform", "darwin")
    status(tmp_path, "done")
    r = await sc.selfcheck(tmp_path)
    assert r["status"] == "unverified" and r["reason"] == "当前是 headless 模式，没有实时画面，没检查"


async def test_http_requires_login(app, tmp_path, monkeypatch):
    monkeypatch.setattr(rtm, "MODE", "headless")
    monkeypatch.setattr(sc.sys, "platform", "darwin")
    gw = Gateway(app, tmp_path / "webdist")
    c = TestClient(TestServer(gw.make_app()))
    await c.start_server()
    try:
        r = await c.get("/v1/browser/selfcheck")
        assert r.status == 401
        # 本机免登录只认「回环直连 + core.json 里的本机口令（X-Pam-Local）」：测试里是 conftest.TEST_LOCAL_TOKEN
        login = await c.post("/v1/auth/login", json={"node_id": "mac1", "platform": "macos", "display_name": "Mac"},
                             headers={"X-Pam-Local": app.local_token})
        tok = (await login.json())["access_token"]
        r = await c.get("/v1/browser/selfcheck", headers={"Authorization": f"Bearer {tok}"})
        assert r.status == 200
        body = await r.json()
        assert body["status"] == "unverified" and body["reason"] == "当前是 headless 模式，没有实时画面，没检查" and isinstance(body["checked_ms"], int)
    finally:
        for t in list(gw_tasks()):
            t.cancel()
        await c.close()
