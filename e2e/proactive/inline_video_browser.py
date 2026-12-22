#!/usr/bin/env python3
# 视频成果原地播放的真浏览器验收（daheng 上跑，docs/design/inline-video.md）：临时 Core（独立数据目录 + 空闲端口，TempCore）里种一张「卡点成片 24 秒」主动卡、
# 一条带一串文件卡的 15 秒成片消息、没有成片的对照消息，Playwright 的完整 Chromium 在 1200x800 / 1024x680 / 390x844 下断言：
# 卡片内出现 <video>、点播放后 currentTime 前进、页面没有跳转 / 没开新页 / 没有下载、视频请求是 Range → 206（没有整文件 200）、成片内嵌 + 过程文件折叠、比例居中不出界
# （web/mock/inline-video-shot.mjs）。
# 用法（在 daheng 的仓库目录里）：python e2e/proactive/inline_video_browser.py <mp4 路径> [输出目录] [素材目录]
#   环境变量：PE_PYTHON（装好 core 依赖的 python，默认当前解释器）、NODE、PW（playwright-core 目录）、CHROME（浏览器可执行文件）；web/dist 要已经构建。
#   IV_EXPECT=old：对「改前」的构建只截图、不要求通过（拍前后对比用，退出码恒 0）。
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


async def main(mp4: str, out: str, media: str) -> int:
    c = TempCore("http://127.0.0.1:1", python=os.environ.get("PE_PYTHON") or None)  # 不调模型：假地址
    try:
        c.init()
        seed = subprocess.run([c.py, str(Path(__file__).with_name("seed_inline_video.py")), str(c.dir), mp4, media], env=c.env(), cwd=ROOT / "core", capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
        if seed.returncode:
            print(seed.stdout[-2000:], seed.stderr[-3000:])
            return 2
        seeded = json.loads(seed.stdout.strip().splitlines()[-1])
        await c.start()
        env = {**os.environ, "IV_URL": c.url, "IV_PASS": c.password, "IV_SEED": json.dumps(seeded, ensure_ascii=False), "IV_MP4": mp4, "OUT": out}
        r = subprocess.run([os.environ.get("NODE", "node"), str(ROOT / "web" / "mock" / "inline-video-shot.mjs")], env=env, cwd=ROOT / "web")
        if r.returncode:
            print(c.tail(40))
        return r.returncode
    finally:
        await c.stop()
        c.cleanup()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "/tmp/inline-video-out", sys.argv[3] if len(sys.argv) > 3 else "/tmp/inline-video-media")))
