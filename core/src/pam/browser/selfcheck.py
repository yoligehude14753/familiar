# 云电脑就绪自检（GET /v1/browser/selfcheck，App 就绪页用）：很轻，不起浏览器会话、不占显示号，总预算 8 s。
# 顺序：<data_dir>/browser-install.status（installing / done / failed:<原因>，没有就往下查）→ Xvfb / x11vnc / websockify 在 PATH
# → Playwright Chromium（和 runtime 里 pw.chromium.launch 用的同一份）存在 → `<chromium> --version` 3 s 内输出版本号 → ok。
# Mac / Windows 本机核（runtime.resolve_mode() == cast，CDP 画面流）不要 Xvfb 三件套，其余照查；Windows 的 chrome.exe --version 不输出，读同目录的版本号目录。
# 结果 {status: ok|failed|unverified, reason, checked_ms}；超时、异常一律 unverified，绝不在没确认时报 ok。
# 用法：await selfcheck(cfg.data_dir)
from __future__ import annotations

import asyncio
import os
import re
import shutil
import sys
import time
from pathlib import Path

from ..guard import subproc

TOTAL_S = 8.0
VERSION_S = 3.0
STATUS_FILE = "browser-install.status"
BINS = ("Xvfb", "x11vnc", "websockify")
_VER = re.compile(r"\d+\.\d+\.\d+")


async def chromium_path() -> str:
    """Playwright 默认 Chromium 的路径：和 BrowserRuntime.start 里不带 executable_path 的 launch 用的是同一份（尊重 PLAYWRIGHT_BROWSERS_PATH）。
    要起一下 Playwright 的 node 驱动（不起浏览器）。驱动由 Playwright 自己在「当前事件循环」里 create_subprocess_exec 起；Windows 上那一下 CreateProcess
    （node.exe 被杀软扫描）同步占着调用线程，11-17 sunny 实测把 Core 事件循环卡住 1.3 秒（loop_monitor 栈停在 playwright _transport.connect）。
    所以整段放到工作线程里、在线程自己的事件循环里跑，主循环不沾。"""
    from .pw import load_api

    async def probe() -> str:
        async with (await load_api()).async_playwright() as pw:  # 第一次 import playwright 很慢，放线程里做（browser/pw.py）
            return pw.chromium.executable_path

    return await asyncio.to_thread(asyncio.run, probe())


def _version_dir(exe: str) -> str:
    """Windows 版 Chromium：chrome.exe 旁边有一个以版本号命名的目录（156.0.8078.4/）。"""
    d = Path(exe).parent
    vs = sorted((p.name for p in d.iterdir() if p.is_dir() and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", p.name)), reverse=True)
    return f"Chromium {vs[0]}" if vs else ""


async def _version(exe: str, timeout: float) -> str:
    if sys.platform == "win32":
        return _version_dir(exe)
    rc, out, _, _ = await subproc.run([exe, "--version"], timeout, stderr=asyncio.subprocess.DEVNULL)  # 超时 / 被取消整组结束
    return out.decode(errors="replace").strip() if rc == 0 else ""


async def _check(data_dir: Path, version_s: float, bins: tuple[str, ...] = BINS) -> tuple[str, str]:
    f = Path(data_dir) / STATUS_FILE
    if f.exists():
        st = f.read_text(encoding="utf-8").strip()
        if st.startswith("installing"):
            stage = st.partition(":")[2].strip()
            return "unverified", f"正在安装云电脑依赖（{stage}），可以先聊天" if stage else "正在安装云电脑依赖，可以先聊天"
        if st.startswith("failed"):
            return "failed", st.partition(":")[2].strip() or "云电脑依赖安装失败"
    miss = [b for b in bins if not shutil.which(b)]
    if miss:
        return "failed", f"缺少 {', '.join(miss)}"
    try:
        exe = await chromium_path()
    except ImportError:
        return "failed", "缺少 playwright"
    if not exe or not os.path.isfile(exe):
        return "failed", "缺少 Chromium"
    try:
        out = await _version(exe, version_s)
    except asyncio.TimeoutError:
        return "unverified", f"Chromium --version 超过 {version_s:g} 秒没响应"
    if not _VER.search(out):
        return "failed", "Chromium 跑不起来（--version 没输出版本号）"
    return "ok", out


async def selfcheck(data_dir: Path, total_s: float | None = None, version_s: float | None = None) -> dict:
    t0 = time.monotonic()
    total_s, version_s = total_s or TOTAL_S, version_s or VERSION_S
    from .runtime import resolve_mode

    cast = resolve_mode() == "cast"
    if not cast and not sys.platform.startswith("linux"):
        status, reason = "unverified", f"当前是 {resolve_mode()} 模式，没有实时画面，没检查"
    else:
        try:
            status, reason = await asyncio.wait_for(_check(data_dir, version_s, () if cast else BINS), total_s)
            if cast and status == "ok":
                reason = f"本机画面流（CDP）：{reason}"
        except asyncio.TimeoutError:
            status, reason = "unverified", "检查超时"
        except Exception as e:  # noqa: BLE001 — 任何异常都不能报 ok
            status, reason = "unverified", f"{type(e).__name__}：自检出错 {e}".rstrip()
    return {"status": status, "reason": reason, "checked_ms": int((time.monotonic() - t0) * 1000)}
