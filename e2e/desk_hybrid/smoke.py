# 启用冒烟：起实验台 → desktop.status → Mac 上发一句带云端工具的话 → 两边库里看同一条会话。README.md 第 6 步的可执行版。
# 用法：cd core && .venv/bin/python ../e2e/desk_hybrid/smoke.py [--cloud daheng|sunny] [--keep]
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lab import Lab  # noqa: E402


async def main(cloud: str, keep: bool) -> int:
    lab = await Lab.up(cloud)
    rc = 1
    try:
        print("cloud", lab.cloud.home, lab.cloud.port, "| mac", lab.local.home, lab.local.port)
        print("status(before)", await lab.desktop("desktop.status"))
        mac = await lab.client(lab.local, "n07-macui", "macos")
        r = await mac.req("chat.stream", {"text": '#CALL test.cloud {"value":"smoke"}', "side": True})
        sid = r["session_id"]
        done = await mac.event("delta.turn_done", 60, 0, session_id=sid)
        print("turn_done", done["payload"].get("status"))
        await asyncio.sleep(4)  # 等 maintain 拍把会话日志推上云端
        print("status(after)", await lab.desktop("desktop.status"))
        a, b = lab.local.export("smoke", [sid]), lab.cloud.export("smoke", [sid])
        for name, d in (("mac", a), ("cloud", b)):
            print(name, {t: len(v) for t, v in d.items() if v}, [m["role"] for m in d.get("messages", [])])
        print("exec(cloud)", [(x["event"], x["tool"]) for x in lab.cloud.logs()["exec.jsonl"]], "exec(mac)", [(x["event"], x["tool"]) for x in lab.local.logs()["exec.jsonl"]])
        rc = 0
    finally:
        print("down", json.dumps(await lab.down(keep), ensure_ascii=False))
    return rc


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--cloud", default="daheng")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    raise SystemExit(asyncio.run(main(a.cloud, a.keep)))
