# 部署后自检：用 Core 自己的代码路径各起一次 ① 云浏览器（BrowserRuntime：Linux 上 Xvfb + x11vnc + websockify + 有头 Chromium，打开页面并截图）
# ② 无头 Chromium（office_preview.render_png：产物缩略图 / 导出 PDF 用的 chromium_headless_shell）。每项打印 OK / FAIL + 第一行错误，有 FAIL 退出码 1。
# 用法：cd core && .venv/bin/python scripts/browser_selfcheck.py   （deploy_core.sh 部署后按 pam-core 服务的 PATH / LD_LIBRARY_PATH 调用）
from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

PAGE = "data:text/html;charset=utf-8,<title>selfcheck</title><h1>Familiar 自检</h1>"


async def cloud_browser(tmp: Path) -> str:
    from pam.browser.runtime import BrowserRuntime, resolve_mode

    rt = await BrowserRuntime.start("browser-task:selfcheck", tmp / "bt", None)
    try:
        await rt.page(None).goto(PAGE)  # 不出网：自检只看浏览器本身，不受出口网络影响
        shot = await rt.screenshot()
        size = Path(shot["path"]).stat().st_size
        vnc = f"，VNC 端口 {rt.vnc_ws_port}" if rt.vnc_ws_port else ""
        return f"模式 {resolve_mode()}，截图 {size} B{vnc}"
    finally:
        await rt.close()


async def headless(tmp: Path) -> str:
    from pam.works.office_preview import render_png

    out = tmp / "thumb.png"
    await render_png("<section class='slide'><h1>Familiar 自检</h1></section>", out, 640, 360, "section.slide")
    return f"缩略图 {out.stat().st_size} B"


async def main() -> int:
    bad = 0
    with tempfile.TemporaryDirectory(prefix="pam-selfcheck-") as d:
        tmp = Path(d)
        for name, fn in (("云浏览器", cloud_browser), ("无头 Chromium", headless)):
            try:
                print(f"OK   {name}：{await asyncio.wait_for(fn(tmp), 60)}")
            except Exception as e:  # noqa: BLE001  自检要把第一行真实错误打出来
                bad += 1
                first = (str(e).strip().splitlines() or [""])[0][:300]
                print(f"FAIL {name}：{type(e).__name__}: {first}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
