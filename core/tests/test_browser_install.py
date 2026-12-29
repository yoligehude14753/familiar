# 本机核后台装浏览器（pam/browser/install.py）：按测速选源、慢了换、断了接着下、下完不重下、没装好时叫浏览器给一句进度。
# 「源」是本机 http.server：路径 /<源名>/<文件>，每个源可以设成快、慢、中途变慢、连不上；不联网。
from __future__ import annotations

import asyncio
import http.server
import sys
import threading
import time

import pytest

from pam.browser import install as inst
from pam.browser import runtime as rtm
from pam.browser import selfcheck as chk

BLOB = bytes(range(256)) * 4096  # 1 MB
PATH = "builds/cft/1.2.3/win64/chrome-win64.zip"
POLICY = {"speed_probe_bytes": 16384, "probe_timeout_s": 2, "slow_window_s": 0.3, "slow_min_kbps": 1000, "http_timeout_s": 5}


class Mirrors:
    """源名 → {"rate": 每秒字节（None = 不限速）, "slow_after": 给到这么多字节以后降到 slow_rate}；没登记的源名 404。"""

    def __init__(self):
        self.cfg: dict[str, dict] = {}
        self.ranges: list[tuple[str, str]] = []
        me = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                name, _, rest = self.path.lstrip("/").partition("/")
                c = me.cfg.get(name)
                if c is None or rest != PATH:
                    self.send_error(404)
                    return
                rng = self.headers.get("Range") or ""
                me.ranges.append((name, rng))
                start, end = 0, len(BLOB) - 1
                if rng.startswith("bytes="):
                    a, _, b = rng[6:].partition("-")
                    start, end = int(a), int(b) if b else len(BLOB) - 1
                if start >= len(BLOB):
                    self.send_error(416)
                    return
                body = BLOB[start:end + 1]
                self.send_response(206 if rng else 200)
                self.send_header("Content-Length", str(len(body)))
                if rng:
                    self.send_header("Content-Range", f"bytes {start}-{start + len(body) - 1}/{len(BLOB)}")
                self.end_headers()
                sent = 0
                try:
                    for i in range(0, len(body), 8192):
                        rate = c.get("slow_rate") if c.get("slow_after") is not None and start + sent >= c["slow_after"] else c.get("rate")
                        if rate:
                            time.sleep(8192 / rate)
                        self.wfile.write(body[i:i + 8192])
                        sent += 8192
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def url(self, name: str) -> str:
        return f"http://127.0.0.1:{self.srv.server_address[1]}/{name}"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def mirrors(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    for k in ("PLAYWRIGHT_DOWNLOAD_HOST", "PLAYWRIGHT_CHROMIUM_DOWNLOAD_HOST", "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(k, raising=False)
    m = Mirrors()
    yield m
    m.close()


def test_fastest_reachable_mirror_is_used(mirrors, tmp_path):
    mirrors.cfg = {"slow": {"rate": 40_000}, "fast": {}}
    seen = []
    inst.fetch([PATH], tmp_path, [mirrors.url("dead"), mirrors.url("slow"), mirrors.url("fast")], POLICY, threading.Event(), log_=seen.append)
    assert (tmp_path / PATH).read_bytes() == BLOB
    assert not (tmp_path / f"{PATH}.part").exists()
    downloads = [n for n, r in mirrors.ranges if not r.startswith("bytes=0-") or r == "bytes=0-"]
    assert downloads == ["fast"], mirrors.ranges
    assert any("dead" in x and "连不上" in x for x in seen) and any("测速" in x for x in seen)


def test_download_resumes_from_what_is_already_on_disk_and_skips_finished_files(mirrors, tmp_path):
    mirrors.cfg = {"a": {}}
    part = tmp_path / f"{PATH}.part"
    part.parent.mkdir(parents=True)
    part.write_bytes(BLOB[:300_000])
    inst.fetch([PATH], tmp_path, [mirrors.url("a")], POLICY, threading.Event())
    assert (tmp_path / PATH).read_bytes() == BLOB
    assert ("a", "bytes=300000-") in mirrors.ranges, mirrors.ranges
    mirrors.ranges.clear()
    inst.fetch([PATH], tmp_path, [mirrors.url("a")], POLICY, threading.Event())
    assert mirrors.ranges == [], "already downloaded: nothing is fetched again"


def test_mirror_that_turns_slow_is_switched_and_the_next_one_continues_the_same_file(mirrors, tmp_path):
    mirrors.cfg = {"a": {"slow_after": 200_000, "slow_rate": 20_000}, "b": {"rate": 1_000_000}}
    seen = []
    inst.fetch([PATH], tmp_path, [mirrors.url("a"), mirrors.url("b")], POLICY, threading.Event(), log_=seen.append)
    assert (tmp_path / PATH).read_bytes() == BLOB
    resumed = [r for n, r in mirrors.ranges if n == "b" and r.startswith("bytes=") and not r.startswith("bytes=0-")]
    assert resumed and int(resumed[-1][6:].rstrip("-")) >= 200_000, mirrors.ranges
    assert any("太慢" in x for x in seen)


def test_last_mirror_is_not_stopped_for_being_slow(mirrors, tmp_path):
    mirrors.cfg = {"only": {"rate": 400_000}}
    inst.fetch([PATH], tmp_path, [mirrors.url("only")], POLICY, threading.Event())
    assert (tmp_path / PATH).read_bytes() == BLOB


def test_all_unreachable_fails_with_a_reason(mirrors, tmp_path):
    with pytest.raises(RuntimeError, match="连不上任何浏览器下载源"):
        inst.fetch([PATH], tmp_path, [mirrors.url("x"), mirrors.url("y")], POLICY, threading.Event())


def test_plan_reads_playwright_download_paths_and_skips_installed(tmp_path):
    done = tmp_path / "ffmpeg-1"
    done.mkdir()
    (done / "INSTALLATION_COMPLETE").write_text("")
    (tmp_path / "out.txt").write_text(
        f"Chrome for Testing 1.2.3\n  Install location:    {tmp_path / 'chromium-1'}\n  Download url:        {inst.MARK}/builds/cft/1.2.3/win64/c.zip\n\n"
        f"FFmpeg\n  Install location:    {done}\n  Download url:        {inst.MARK}/builds/ffmpeg/1/f.zip\n"
        f"  Download fallback 1: https://elsewhere.example/builds/ffmpeg/1/f.zip\n\n")
    py = tmp_path / "python"
    py.write_text(f'#!/bin/sh\n[ "$PLAYWRIGHT_DOWNLOAD_HOST" = "{inst.MARK}" ] && [ "$*" = "-m playwright install --dry-run chromium" ] && cat "{tmp_path}/out.txt"\n')
    py.chmod(0o755)
    assert inst.plan({"PATH": "/usr/bin:/bin"}, python=str(py)) == ["builds/cft/1.2.3/win64/c.zip"]
    py.write_text("#!/bin/sh\nexit 2\n")
    assert inst.plan({"PATH": "/usr/bin:/bin"}, python=str(py)) == [], "old Playwright without --dry-run: let it download by itself"


async def test_autoinstall_downloads_itself_then_lets_playwright_unpack_from_a_local_server(mirrors, monkeypatch, tmp_path):
    monkeypatch.setattr(rtm, "MODE", "cast")
    mirrors.cfg = {"cdn": {}}
    monkeypatch.setenv("PLAYWRIGHT_DOWNLOAD_HOST", mirrors.url("cdn"))
    calls = {"n": 0}

    async def present():
        calls["n"] += 1
        return calls["n"] > 1

    monkeypatch.setattr(inst, "_present", present)
    monkeypatch.setattr(inst, "plan", lambda env: [PATH])
    # 假的「playwright install」：从 PLAYWRIGHT_DOWNLOAD_HOST 取同一路径，内容要和源上一样
    fake = ("import os, sys, urllib.request\n"
            f"d = urllib.request.urlopen(os.environ['PLAYWRIGHT_DOWNLOAD_HOST'] + '/{PATH}', timeout=5).read()\n"
            f"sys.exit(0 if len(d) == {len(BLOB)} else 4)\n")
    assert await inst.autoinstall(tmp_path, argv=[sys.executable, "-c", fake]) == "done"
    assert (tmp_path / chk.STATUS_FILE).read_text().strip() == "done"
    assert not (tmp_path / inst.DL_DIR).exists(), "downloaded packages are removed once installed"
    assert [n for n, _ in mirrors.ranges].count("cdn") >= 2  # 测速 + 下载；Playwright 只从本机取
    assert inst.preparing() is None


@pytest.mark.parametrize("already_present", [True, False])
async def test_autoinstall_cleanup_yields_to_loop(monkeypatch, tmp_path, already_present):
    monkeypatch.setattr(rtm, "MODE", "cast")
    monkeypatch.setenv("PLAYWRIGHT_DOWNLOAD_HOST", "http://127.0.0.1")
    monkeypatch.setattr(inst, "plan", lambda env: [] if already_present else [PATH])
    package = tmp_path / inst.DL_DIR / PATH
    package.parent.mkdir(parents=True)
    package.write_bytes(BLOB)
    loop, owner = asyncio.get_running_loop(), threading.get_ident()
    removed = []
    rmtree = inst.oscompat.rmtree

    async def present():
        return True  # Chromium 在，但还可能有待安装的包

    def remove(path, ignore_errors=False):
        assert threading.get_ident() != owner
        beat = threading.Event()
        loop.call_soon_threadsafe(beat.set)
        assert beat.wait(2), "目录清理尚未结束时，事件循环应能处理回调"
        rmtree(path, ignore_errors=ignore_errors)
        removed.append(path)

    monkeypatch.setattr(inst, "_present", present)
    monkeypatch.setattr(inst.oscompat, "rmtree", remove)
    result = await inst.autoinstall(tmp_path, argv=[sys.executable, "-c", "pass"])
    assert result == ("present" if already_present else "done")
    assert removed == [tmp_path / inst.DL_DIR] and not package.exists()


async def test_cancel_as_installer_returns_still_stops_server(monkeypatch, tmp_path):
    monkeypatch.setattr(rtm, "MODE", "cast")
    monkeypatch.setenv("PLAYWRIGHT_DOWNLOAD_HOST", "http://127.0.0.1")
    monkeypatch.setattr(inst, "plan", lambda env: [PATH])
    package = tmp_path / inst.DL_DIR / PATH
    package.parent.mkdir(parents=True)
    package.write_bytes(BLOB)
    owner = threading.get_ident()
    stopped = []

    class Server:
        server_address = ("127.0.0.1", 12345)

        def shutdown(self):
            assert threading.get_ident() != owner
            stopped.append("shutdown")

        def server_close(self):
            assert threading.get_ident() != owner
            stopped.append("close")

    async def absent():
        return False

    async def cancel_on_return(data_dir, argv, env, timeout, root):
        asyncio.get_running_loop().call_soon(asyncio.current_task().cancel)
        return "failed"

    monkeypatch.setattr(inst, "_present", absent)
    monkeypatch.setattr(inst, "serve", lambda root: Server())
    monkeypatch.setattr(inst, "_run", cancel_on_return)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(inst.autoinstall(tmp_path))
    assert stopped == ["shutdown", "close"]
    assert package.exists()


async def test_interrupted_download_keeps_what_was_downloaded(mirrors, monkeypatch, tmp_path):
    monkeypatch.setattr(rtm, "MODE", "cast")
    mirrors.cfg = {"cdn": {"rate": 200_000}}
    monkeypatch.setenv("PLAYWRIGHT_DOWNLOAD_HOST", mirrors.url("cdn"))

    async def absent():
        return False

    monkeypatch.setattr(inst, "_present", absent)
    monkeypatch.setattr(inst, "plan", lambda env: [PATH])
    t = asyncio.ensure_future(inst.autoinstall(tmp_path, argv=[sys.executable, "-c", "pass"]))
    for _ in range(100):
        await asyncio.sleep(0.05)
        if inst._state["done"] > 100_000:
            break
    msg = inst.preparing()
    assert msg and msg.startswith("已下载") and "/ 1 MB" in msg, msg
    assert (tmp_path / chk.STATUS_FILE).read_text().startswith("installing:下载浏览器")
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    await asyncio.sleep(0.3)
    part = tmp_path / inst.DL_DIR / f"{PATH}.part"
    assert part.is_file() and part.stat().st_size > 100_000
    assert "接着下" in (tmp_path / chk.STATUS_FILE).read_text()
    assert inst.preparing() is None


async def test_browser_asked_for_while_preparing_says_so_instead_of_failing(monkeypatch):
    from types import SimpleNamespace

    from pam.browser.agent import failure_report
    from pam.browser.lease import LeaseError
    from pam.browser.manager import BrowserManager, _chromium_missing

    mgr = BrowserManager.__new__(BrowserManager)
    mgr.cfg = SimpleNamespace(language="zh", data_dir="/nonexistent")
    monkeypatch.setattr(inst, "_state", {"running": True, "done": 35 * 1048576, "total": 290 * 1048576})
    with pytest.raises(LeaseError) as ei:
        mgr._check_preparing()
    assert ei.value.code == "browser_preparing" and str(ei.value) == "已下载 35 / 290 MB"
    rep = failure_report(ei.value, "zh", started=False)
    assert rep["cause_code"] == "browser_preparing" and "已下载 35 / 290 MB" in rep["summary"] and "不是坏了" in rep["summary"]
    e = SimpleNamespace(task=SimpleNamespace(report=rep), runtime=None, target="cloud")
    u = mgr.unavailable(e)
    assert u["message"] == "正在准备浏览器" and u["cause"] == "已下载 35 / 290 MB" and "下好了再叫我" in u["hint"]
    assert u["kind"] == "preparing"  # 端上按它把状态标签写成「正在准备」，不写「失败」
    # 没在装、Playwright 报浏览器没装：这就开始装（已下的接着下），同样给进度
    kicked = []
    monkeypatch.setattr(inst, "_state", {"running": False, "done": 0, "total": 0})
    monkeypatch.setattr(inst, "kick", lambda d: (kicked.append(d), inst._state.update(running=True)))
    monkeypatch.setattr(rtm, "MODE", "cast")
    assert _chromium_missing(RuntimeError("BrowserType.launch: Executable doesn't exist at C:\\x\\chrome.exe"))
    with pytest.raises(LeaseError, match="刚开始下载"):
        mgr._check_preparing(missing=True)
    assert kicked == ["/nonexistent"]
