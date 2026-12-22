"""S5 扫码接入（J4）端到端：电脑上的 Core（只听回环，模拟 Mac 本机核）设备页「添加手机」→ 二维码链接 familiar://join#… → 手机扫码经中继登录。
电脑一侧：本机登录 → relay.enable（经中继登记）→ devices.pairing.create 拿 link；手机一侧：解 link → 按 roster 里的中继地址、钉 k 做 Noise 握手，
hello 带 pairing_token → hello_ok.auth；同一个码再用被拒；电脑 devices.list 里出现这台手机。
用法（core/ 下，PYTHONPATH 带 src）：python ../e2e/own_machine/scan_join.py --core http://127.0.0.1:<端口> [--relay https://relay.yoliyoli.uk] [--out x.json]
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sys
import time
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from client import _open_noise  # noqa: E402


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--core", required=True)
    ap.add_argument("--relay", default="https://relay.yoliyoli.uk")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    res: dict = {"fails": []}
    t0 = time.monotonic()
    lap = lambda: round(time.monotonic() - t0, 1)  # noqa: E731
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as s:
        async with s.post(f"{a.core}/v1/auth/login", json={"node_id": "mac-e2e", "platform": "macos", "display_name": "e2e Mac"}) as r:
            tok = (await r.json()).get("access_token")
        ws = await s.ws_connect(f"{a.core.replace('http', 'ws', 1)}/v1/ws")
        await ws.send_json({"type": "hello", "connection_role": "control", "access_token": tok, "node_id": "mac-e2e", "platform": "macos", "last_seq": 0})
        n = 0

        async def call(m: str, p: dict | None = None) -> dict:
            nonlocal n
            n += 1
            await ws.send_json({"type": "req", "id": str(n), "method": m, "params": p or {}})
            async for msg in ws:
                d = json.loads(msg.data)
                if d.get("type") == "res" and d.get("id") == str(n):
                    if not d.get("ok"):
                        raise RuntimeError(f"{m}: {d.get('error')}")
                    return d.get("result") or {}
            raise RuntimeError("ws closed")

        res["relay_get"] = {k: v for k, v in (await call("relay.get")).items() if k != "token"}
        en = await call("relay.enable", {"relay_url": a.relay})
        res["relay_enable"] = {k: v for k, v in en.items() if k != "token"}
        for _ in range(30):  # 登记后中继长连接要一会儿才起
            st = await call("relay.get")
            if st.get("connected"):
                break
            await asyncio.sleep(1)
        res["relay_connected"] = st.get("connected")
        pr = await call("devices.pairing.create")
        link = pr["link"]
        res["link_prefix"], res["expires_in"] = link.split("#")[0] + "#", pr.get("expires_in")
        payload = json.loads(base64.urlsafe_b64decode(link.split("#", 1)[1] + "=="))
        res["roster_kinds"] = [x["kind"] for x in payload["r"]]
        relay_entry = next((x["url"] for x in payload["r"] if x["kind"] == "relay"), None)
        if not relay_entry:
            res["fails"].append("二维码 roster 里没有中继地址：手机在外网连不进只听回环的电脑")
            return finish(res, a.out)
        pub = base64.urlsafe_b64decode(payload["k"] + "==")
        wsr = relay_entry.split("/h/")[0].replace("https://", "wss://", 1)
        res["qr_s"] = lap()
        hello = {"type": "hello", "connection_role": "control", "pairing_token": payload["t"], "node_id": "android-e2e-scan", "platform": "android",
                 "display_name": "e2e 手机", "device_family": "phone", "last_seq": 0}
        w2, ch, first = await _open_noise(s, wsr, payload["h"], pub, hello)
        await w2.close()
        ok = bool(first and first.get("type") == "hello_ok" and (first.get("auth") or {}).get("access_token"))
        res["phone_login"] = ok
        res["login_s"] = lap()
        if not ok:
            res["fails"].append(f"扫码登录失败：{(first or {}).get('error') or first}")
        w3, ch3, again = await _open_noise(s, wsr, payload["h"], pub, {**hello, "node_id": "android-e2e-scan-2"})
        await w3.close()
        res["reuse_rejected"] = not (again and again.get("type") == "hello_ok")
        if not res["reuse_rejected"]:
            res["fails"].append("同一个配对码第二次也登录成功了")
        devs = await call("devices.list")
        rows = devs.get("devices", devs if isinstance(devs, list) else [])
        res["phone_in_devices"] = any(d.get("node_id") == "android-e2e-scan" for d in rows)
        if not res["phone_in_devices"]:
            res["fails"].append("devices.list 里没有这台手机")
        await call("relay.disable")
        await ws.close()
    res["total_s"] = lap()
    return finish(res, a.out)


def finish(res: dict, out: str) -> int:
    txt = json.dumps(res, ensure_ascii=False, indent=1)
    print(txt)
    if out:
        Path(out).write_text(txt, encoding="utf-8")
    return 1 if res["fails"] else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
