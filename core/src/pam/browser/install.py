# 本机核（Mac / Windows，cast 模式）缺 Playwright Chromium 时在后台装：App 内的 Core 安装包不带 Chromium（约 150 MB），
# pam serve 起来后调一次（这时首次装依赖早就装完了：本机核是装好依赖才起的），没装好时用户叫浏览器也会再调一次；
# 进度写 <data_dir>/browser-install.status（installing:<已下载多少> / done / failed:<原因>），就绪页的 selfcheck 读它。
# 下载自己做、解压交给 Playwright（docs/design/deps-mirror.md「浏览器」）：
#   1. `playwright install --dry-run chromium` 问出要下哪几个包（Playwright 自己的路径 builds/...），装过的跳过；
#   2. 每个包同时向 policy deps.toml browser_mirrors 的每个源取前几百 KB 测速，从最快的下，每 slow_window_s 秒不到 slow_min_kbps 换下一个
#      （最后一个不因慢被停）；下到 <data_dir>/runtime/browser-dl/<路径>.part，断了 / 重开 Familiar 从已下的字节接着下（Range），下完的不重下；
#   3. 本机起一个只听 127.0.0.1 的小文件服务，PLAYWRIGHT_DOWNLOAD_HOST 指过去跑 `playwright install chromium`，它照常校验、解压、写标记；装好删掉下载目录。
# 用户设了 PLAYWRIGHT_DOWNLOAD_HOST 就只用它。PAM_BROWSER_AUTOINSTALL=0 关掉。Linux 服务器走 core/scripts/install_browser_linux.sh，这里跳过。
# 用法：gw.background(autoinstall(cfg.data_dir))；没装好时的提示：preparing()
from __future__ import annotations

import asyncio
import http.server
import logging
import os
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable

from .. import core_env
from ..base import oscompat
from ..guard import subproc
from .selfcheck import STATUS_FILE, chromium_path
from ..jobs import bg

log = logging.getLogger("pam.browser.install")
TIMEOUT_S = 30 * 60  # 只管 Playwright 解压安装这一步（包已经在本机了）；下载按「慢了换源」走，不设总时限
DL_DIR = Path("runtime") / "browser-dl"
MARK = "http://pam-browser-mirror.invalid"  # dry-run 时把下载地址换成它，好认出 Playwright 自己的路径
_lock = asyncio.Lock()
_state = {"running": False, "done": 0, "total": 0}


def _write(data_dir: Path, text: str) -> None:
    f = Path(data_dir) / STATUS_FILE
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(text + "\n", encoding="utf-8")
    os.replace(tmp, f)


async def _present() -> bool:
    exe = await chromium_path()
    return bool(exe) and os.path.isfile(exe)


def _mb(n: int) -> str:
    return f"{n / 1048576:.0f}"


def progress_text(lang: str = "zh") -> str:
    done, total = _state["done"], _state["total"]
    if lang == "en":
        return f"{_mb(done)} / {_mb(total)} MB downloaded" if total else f"{_mb(done)} MB downloaded" if done else "just started downloading"
    return f"已下载 {_mb(done)} / {_mb(total)} MB" if total else f"已下载 {_mb(done)} MB" if done else "刚开始下载"


def preparing(lang: str = "zh") -> str | None:
    """正在后台准备浏览器时返回进度（「已下载 X / Y MB」），否则 None。"""
    return progress_text(lang) if _state["running"] else None


def kick(data_dir: Path) -> None:
    """用户要用浏览器时发现还没装：没在装就在后台开始装（已下的接着下）。"""
    if _state["running"]:
        return
    _state.update(running=True, done=0, total=0)  # 先占上，preparing() 立刻有话说
    bg.spawn(autoinstall(data_dir), name="browser.autoinstall")


def plan(env: dict[str, str], python: str = sys.executable) -> list[str]:
    """还要下的包（Playwright 的下载路径，如 builds/cft/<版本>/win64/chrome-win64.zip）；装过的（目录里有 INSTALLATION_COMPLETE）不列。
    问不出来（没装 / 起不来 / 超时 / 输出认不出）返回空，照旧让 Playwright 自己下。"""
    try:
        p = subproc.run_sync([python, "-m", "playwright", "install", "--dry-run", "chromium"], env={**env, "PLAYWRIGHT_DOWNLOAD_HOST": MARK},
                             timeout=60, text=True, **oscompat.no_window_kwargs())
    except (OSError, subproc.TimeoutExpired):
        return []
    if p.returncode != 0:
        return []
    out, where = [], ""
    for line in p.stdout.splitlines():
        k, _, v = line.strip().partition(":")
        v = v.strip()
        if k == "Install location":
            where = v
        elif k == "Download url" and v.startswith(MARK + "/"):
            if not (where and where != "<system>" and (Path(where) / "INSTALLATION_COMPLETE").is_file()):
                out.append(v[len(MARK) + 1:])
    return out


def _size(url: str, timeout: float) -> int:
    """包有多大（Range 0-0 的 Content-Range 总长）；问不出 0。"""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Range": "bytes=0-0", "User-Agent": "familiar-browser"}), timeout=timeout) as r:
            cr = r.headers.get("Content-Range") or ""
            return int(cr.rsplit("/", 1)[1]) if "/" in cr and cr.rsplit("/", 1)[1].isdigit() else int(r.headers.get("Content-Length") or 0)
    except Exception:  # noqa: BLE001
        return 0


def rank(mirrors: list[str], path: str, policy: dict, probe: core_env.Probe, log_: Callable[[str], None]) -> list[str]:
    """同时向每个源取这个包的前 speed_probe_bytes 字节，按速度从快到慢；不通的不返回。一样快按 policy 顺序。"""
    nbytes, timeout = int(policy.get("speed_probe_bytes", 262144)), float(policy.get("probe_timeout_s", 5))
    res: list[tuple[float, str]] = [(0.0, "没测")] * len(mirrors)

    def one(i: int) -> None:
        res[i] = probe(f"{mirrors[i].rstrip('/')}/{path}", nbytes, timeout)

    ts = [threading.Thread(target=one, args=(i,), daemon=True) for i in range(len(mirrors))]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout + 5)
    ok = []
    for i, m in enumerate(mirrors):
        speed, why = res[i]
        log_(f"浏览器下载源 {m}：" + (f"连不上（{why}）" if why else f"测速 {speed / 1024:.0f} KB/s"))
        if not why:
            ok.append((-speed, i, m))
    return [m for _, _, m in sorted(ok)]


class Slow(Exception):
    pass


def _download(url: str, part: Path, total: int, policy: dict, guard: bool, stop: threading.Event, on_bytes: Callable[[int], None]) -> None:
    """从 part 已有的字节接着下到 total；guard 时每 slow_window_s 秒不到 slow_min_kbps 抛 Slow。"""
    window, need = float(policy.get("slow_window_s", 60)), int(policy.get("slow_min_kbps", 30)) * 1024 * float(policy.get("slow_window_s", 60))
    have = part.stat().st_size if part.exists() else 0
    if total and have >= total:  # 上次下完了还没来得及改名
        return
    req = urllib.request.Request(url, headers={"User-Agent": "familiar-browser", **({"Range": f"bytes={have}-"} if have else {})})
    with urllib.request.urlopen(req, timeout=float(policy.get("http_timeout_s", 60))) as r:
        if have and r.status != 206:  # 源不支持续传：从头来，进度跟着退
            on_bytes(-have)
            have = 0
        with part.open("ab" if have else "wb") as f:
            t0, mark = time.monotonic(), have
            while not stop.is_set():
                chunk = r.read(65536)
                if not chunk:
                    break
                f.write(chunk)
                have += len(chunk)
                on_bytes(len(chunk))
                if guard and time.monotonic() - t0 >= window:
                    if have - mark < need:
                        raise Slow()
                    t0, mark = time.monotonic(), have
    if stop.is_set():
        raise InterruptedError("停了")
    if total and have < total:
        raise OSError(f"只下到 {_mb(have)} / {_mb(total)} MB")


def fetch(paths: list[str], root: Path, mirrors: list[str], policy: dict, stop: threading.Event, *,
          probe: core_env.Probe = core_env._probe, log_: Callable[[str], None] = log.info) -> None:
    """把 paths 都下到 root/<路径>（见文件头）；下不完抛 RuntimeError(给人看的原因)，已下的留着下次接着下。
    各源是同一棵目录树，拿第一个要下的包测一次速，所有包按这个顺序用。"""
    todo = [p for p in paths if not (root / p).is_file()]
    if not todo:
        return
    order = rank(mirrors, todo[0], policy, probe, log_)
    if not order:
        raise RuntimeError("连不上任何浏览器下载源")
    timeout = float(policy.get("probe_timeout_s", 5)) * 2
    sizes = {p: _size(f"{order[0].rstrip('/')}/{p}", timeout) for p in todo}
    have = sum((root / p).stat().st_size for p in paths if (root / p).is_file())
    _state["total"] = have + sum(sizes.values()) if all(sizes.values()) else 0
    _state["done"] = have + sum((root / f"{p}.part").stat().st_size for p in todo if (root / f"{p}.part").is_file())

    def on_bytes(n: int) -> None:
        _state["done"] += n

    for p in todo:
        dest, part = root / p, root / f"{p}.part"
        dest.parent.mkdir(parents=True, exist_ok=True)
        if part.is_file():
            log_(f"浏览器包 {p.rsplit('/', 1)[-1]} 接着下：已有 {_mb(part.stat().st_size)} MB")
        why = ""
        for i, m in enumerate(order):
            try:
                _download(f"{m.rstrip('/')}/{p}", part, sizes[p], policy, i < len(order) - 1, stop, on_bytes)
            except Slow:
                log_(f"浏览器从 {m} 下载太慢，换下一个（已下的接着用）")
                why = "下载太慢"
                continue
            except Exception as e:
                if stop.is_set():
                    raise RuntimeError("下载被中断") from e
                log_(f"浏览器从 {m} 下载失败（{str(e)[:120]}），换下一个")
                why = str(e)[:120]
                continue
            oscompat.replace(part, dest)
            break
        else:
            raise RuntimeError(f"下载浏览器没成（{why}）")


class _Files(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a) -> None:
        pass


def serve(root: Path) -> http.server.ThreadingHTTPServer:
    """只听 127.0.0.1、只给 root 下的文件；Playwright 从这里取刚下好的包。用完 shutdown()。"""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), lambda *a, **k: _Files(*a, directory=str(root), **k))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _stop_server(srv: http.server.ThreadingHTTPServer) -> None:
    srv.shutdown()  # 等 serve_forever 退出，不能占住事件循环
    srv.server_close()


async def _clear_downloads(root: Path) -> None:
    # 清理结束再释放安装锁，避免取消后旧线程删掉下一轮的下载。
    await bg.current().thread(lambda: oscompat.rmtree(root, ignore_errors=True), kind="browser_start", name="browser.cleanup", settle=True)


def _mirrors(policy: dict) -> list[str]:
    own = os.environ.get("PLAYWRIGHT_CHROMIUM_DOWNLOAD_HOST") or os.environ.get("PLAYWRIGHT_DOWNLOAD_HOST")
    return [own] if own else [str(m) for m in policy.get("browser_mirrors") or [] if m]


def autoinstall_wanted() -> bool:
    """要不要自动下载浏览器：配置表 PAM_BROWSER_AUTOINSTALL（familiar.env）> 旧环境变量（还没迁过）> 默认开。"""
    from ..runtime import vars as v

    return bool(v.resolve("PAM_BROWSER_AUTOINSTALL", "PAM_BROWSER_AUTOINSTALL"))


async def autoinstall(data_dir: Path, argv: list[str] | None = None, timeout: float = TIMEOUT_S) -> str:
    """返回 skipped / present / done / failed。argv 测试可替换（默认 python -m playwright install chromium）。"""
    from .runtime import resolve_mode

    if not autoinstall_wanted() or resolve_mode() != "cast":
        _state["running"] = False
        return "skipped"
    async with _lock:
        try:
            return await _install(Path(data_dir), argv, timeout)
        finally:
            _state["running"] = False


async def _install(data_dir: Path, argv: list[str] | None, timeout: float) -> str:
    status = data_dir / STATUS_FILE
    env = dict(os.environ)
    root = data_dir / DL_DIR
    policy = core_env.load_policy(data_dir / "design" / "policies" / "deps.toml")
    mirrors = _mirrors(policy)
    try:
        have = await _present()
    except ImportError:
        _write(data_dir, "failed:缺少 playwright")
        return "failed"
    # 还要下的包；Chromium 在、但有包没装完（上次解压到一半被停）也算没装好，用已下的包再装一次
    paths = await bg.current().thread(plan, env, kind="browser_start", name="browser.plan") if mirrors else []
    if have and not paths:
        if status.exists() and status.read_text(encoding="utf-8").strip() != "done":
            _write(data_dir, "done")  # 上次失败 / 中断后用户自己装好了
        await _clear_downloads(root)
        return "present"
    _state.update(running=True, done=0, total=0)
    _write(data_dir, "installing")
    srv = None
    if paths:
        stop = threading.Event()
        tick = asyncio.create_task(_report(data_dir))
        try:
            # 下载自身按连接和速度换源，不套用 browser_start 的 120 秒总时限。
            await bg.current().thread(fetch, paths, root, mirrors, policy, stop, kind="browser_start", name="browser.fetch", timeout_s=float("inf"))
        except RuntimeError as e:
            _write(data_dir, f"failed:{e}，已下的 {_mb(_state['done'])} MB 留着，重开 Familiar 或再叫浏览器时接着下")
            log.warning("本机核云电脑：Chromium 下载没成：%s", e)
            return "failed"
        except BaseException:
            stop.set()
            _write(data_dir, "failed:Chromium 下载被中断，重开 Familiar 会接着下")
            raise
        finally:
            tick.cancel()
        srv = serve(root)
        no_proxy = ",".join(x for x in (env.get("NO_PROXY") or env.get("no_proxy"), "127.0.0.1", "localhost") if x)
        env.update(PLAYWRIGHT_DOWNLOAD_HOST=f"http://127.0.0.1:{srv.server_address[1]}", NO_PROXY=no_proxy, no_proxy=no_proxy)
        env.pop("PLAYWRIGHT_CHROMIUM_DOWNLOAD_HOST", None)
    _write(data_dir, "installing:" + ("解压浏览器" if paths else "下载浏览器"))
    try:
        return await _run(data_dir, argv or [sys.executable, "-m", "playwright", "install", "chromium"], env, timeout, root if paths else None)
    finally:
        if srv:
            # 即使取消恰好赶在线程取件前，也必须关掉已监听的端口再放开安装锁。
            closing = asyncio.create_task(bg.current().thread(_stop_server, srv, kind="browser_start", name="browser.stop_server", settle=True))
            try:
                await asyncio.shield(closing)
            except asyncio.CancelledError:
                await closing
                raise


async def _report(data_dir: Path) -> None:
    while True:
        _write(data_dir, "installing:下载浏览器，" + progress_text())
        await asyncio.sleep(3)


async def _run(data_dir: Path, argv: list[str], env: dict[str, str], timeout: float, root: Path | None) -> str:
    log.info("本机核云电脑：开始安装 Chromium（%s）", " ".join(argv[1:]))
    try:
        rc, out, _, _ = await subproc.run(argv, timeout, env=env, **oscompat.low_priority_kwargs())  # 超时 / 被取消整组结束
    except asyncio.TimeoutError:  # Python 3.11+ 里它就是 OSError 的子类：必须排在 OSError 前面
        _write(data_dir, f"failed:安装 Chromium 超过 {int(timeout // 60)} 分钟，检查网络后重启 Familiar 再试")
        return "failed"
    except OSError as e:
        _write(data_dir, f"failed:装不了 Chromium（{type(e).__name__}）")
        return "failed"
    except BaseException:
        _write(data_dir, "failed:Chromium 安装被中断，重启 Familiar 会再试")
        raise
    tail = [ln.strip() for ln in out.decode(errors="replace").splitlines() if ln.strip()][-1:] or [""]
    try:
        ok = rc == 0 and await _present()
    except Exception:  # noqa: BLE001
        ok = False
    if ok:
        _write(data_dir, "done")
        log.info("本机核云电脑：Chromium 装好了")
        if root:
            await _clear_downloads(root)
        return "done"
    _write(data_dir, f"failed:下载 Chromium 失败（{tail[0][:160] or f'退出码 {rc}'}），检查网络后重启 Familiar 再试")
    log.warning("本机核云电脑：Chromium 安装失败 rc=%s %s", rc, tail[0][:300])
    return "failed"
