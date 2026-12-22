#!/usr/bin/env python3
# 主动卡〔打开〕的真浏览器验收（daheng 上跑）：临时 Core（独立数据目录 + 空闲端口，TempCore）里种「文档」「视频」两张做完的卡，
# Playwright 的完整 Chromium 逐张点〔打开〕，断言进了预览页并真的显示 / 能播放（web/mock/card-open-shot.mjs）。
# 用法（在 daheng 的仓库目录里）：python e2e/proactive/card_open_browser.py <mp4 路径> [输出目录]
#   环境变量：NODE（node 路径）、PW（playwright-core 目录）、CHROME（浏览器可执行文件）；web/dist 要已经构建。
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


async def main(mp4: str, out: str) -> int:
    c = TempCore("http://127.0.0.1:1")  # 不调模型：假地址
    try:
        c.init()
        seed = subprocess.run([c.py, str(Path(__file__).with_name("seed_open_cards.py")), str(c.dir), mp4], env=c.env(), cwd=ROOT / "core", capture_output=True, text=True, timeout=180, encoding="utf-8", errors="replace")
        if seed.returncode:
            print(seed.stdout[-2000:], seed.stderr[-3000:])
            return 2
        cards = json.loads(seed.stdout.strip().splitlines()[-1])
        await c.start()
        print("主聊天里的卡：", [(x["item"]["item_id"], x["item"]["exit"], x["item"]["status"], bool(x["item"].get("file"))) for x in await c.cards()])
        # 「这一项已经不在了」：卡还在聊天里（消息里存着它的数据），Core 里这一项的记录没了——点〔打开〕act 回 not_found，文件照样得打开
        import sqlite3

        db = sqlite3.connect(c.dir / "pam.db", timeout=30)
        db.execute("DELETE FROM proactive_exits WHERE item_id=?", (cards["orphan"]["item_id"],))
        db.commit()
        db.close()
        env = {**os.environ, "CARD_URL": c.url, "CARD_PASS": c.password, "CARDS": json.dumps(cards), "OUT": out}
        r = subprocess.run([os.environ.get("NODE", "node"), str(ROOT / "web" / "mock" / "card-open-shot.mjs")], env=env, cwd=ROOT / "web")
        if r.returncode:
            print(c.tail(40))
        return r.returncode
    finally:
        await c.stop()
        c.cleanup()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "/tmp/card-open-out")))
