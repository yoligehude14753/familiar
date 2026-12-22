#!/usr/bin/env python3
# 产物预览页布局的真浏览器验收（daheng 上跑）：临时 Core（独立数据目录 + 空闲端口，TempCore）里种各类产物（竖 / 横视频、各种比例图片、长文本、markdown、代码、网页、PDF），
# Playwright 的完整 Chromium 在 1024x680 / 1440x900 / 手机窄屏下逐个打开预览页，断言内容在可用区域内居中、等比适配、不用滚动就能看全主体
# （web/mock/preview-layout-shot.mjs）；「控制云电脑」查看器页的外壳布局一并测（vnc 页换成固定夹具）。
# 用法（在 daheng 的仓库目录里）：python e2e/proactive/preview_layout_browser.py [输出目录] [素材目录]
#   环境变量：PE_PYTHON（装好 core 依赖的 python，默认当前解释器）、NODE（node 路径）、PW（playwright-core 目录）、CHROME（浏览器可执行文件）；web/dist 要已经构建。
#   PL_THEME=light|dark（默认 dark，同 card-open-shot）。
# 只用临时 Core 和它自己的库，用完删；不碰线上 Core。
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from core_proc import ROOT, TempCore  # noqa: E402


async def main(out: str, media: str) -> int:
    c = TempCore("http://127.0.0.1:1", python=os.environ.get("PE_PYTHON") or None)  # 不调模型：假地址
    try:
        c.init()
        seed = subprocess.run([c.py, str(Path(__file__).with_name("seed_preview_layout.py")), str(c.dir), media], env=c.env(), cwd=ROOT / "core", capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
        if seed.returncode:
            print(seed.stdout[-2000:], seed.stderr[-3000:])
            return 2
        arts = json.loads(seed.stdout.strip().splitlines()[-1])
        await c.start()
        env = {**os.environ, "PL_URL": c.url, "PL_PASS": c.password, "PL_ARTS": json.dumps(arts, ensure_ascii=False), "OUT": out}
        r = subprocess.run([os.environ.get("NODE", "node"), str(ROOT / "web" / "mock" / "preview-layout-shot.mjs")], env=env, cwd=ROOT / "web")
        if r.returncode:
            print(c.tail(40))
        return r.returncode
    finally:
        await c.stop()
        c.cleanup()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/preview-layout-out", sys.argv[2] if len(sys.argv) > 2 else "/tmp/preview-layout-media")))
