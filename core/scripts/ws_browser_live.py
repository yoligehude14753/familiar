# 云电脑实时画面 + 接管冒烟：开一个运行中的云端浏览器窗口 → browser_stream.attach → 连 /v1/browser/websockify 完成 RFB 握手并收一帧
# FramebufferUpdate → takeover → heartbeat → release → end_and_release（结束必关窗，可重跑）。
# 用法：PAM_URL=http://<服务器局域网 IP>:18810 PAM_PASS= [PAM_LIVE_MODE=lease|task] uv run python scripts/ws_browser_live.py   需要：Core 为 xvfb 模式
import asyncio
import json
import os
import struct
import sys

import aiohttp

URL = os.environ.get("PAM_URL", "http://127.0.0.1:18811")
PASS = os.environ.get("PAM_PASS", "")
MODE = os.environ.get("PAM_LIVE_MODE", "lease")  # lease：browser.lease 开用户窗口（不耗模型）；task：chat.stream 派一个慢任务
PROMPT = os.environ.get("PAM_PROMPT", "请用云端浏览器（browser.browse 开新窗口）打开 https://example.com ，等待 60 秒后再告诉我页面标题")


async def rfb_check(s: aiohttp.ClientSession, url: str) -> dict:
    """noVNC 同款：WS 子协议 binary，RFB 3.8，无认证，ClientInit shared，请求一次全屏 FramebufferUpdate。"""
    async with s.ws_connect(url, protocols=("binary",), max_msg_size=64 * 1024 * 1024) as ws:
        buf = bytearray()

        async def read(n: int) -> bytes:
            while len(buf) < n:
                m = await ws.receive(timeout=15)
                if m.type != aiohttp.WSMsgType.BINARY:
                    raise RuntimeError(f"WS 收到非二进制帧：{m.type} {m.data!r}")
                buf.extend(m.data)
            out = bytes(buf[:n])
            del buf[:n]
            return out

        ver = await read(12)
        assert ver.startswith(b"RFB 003."), ver
        await ws.send_bytes(b"RFB 003.008\n")
        nt = (await read(1))[0]
        if nt == 0:
            raise RuntimeError("服务端拒绝：" + (await read(struct.unpack(">I", await read(4))[0])).decode(errors="replace"))
        types = list(await read(nt))
        if 1 not in types:
            raise RuntimeError(f"服务端要求认证类型 {types}，脚本只支持 None")
        await ws.send_bytes(b"\x01")
        if struct.unpack(">I", await read(4))[0] != 0:
            raise RuntimeError("SecurityResult 失败")
        await ws.send_bytes(b"\x01")  # ClientInit shared
        w, h = struct.unpack(">HH", await read(4))
        pf = await read(16)
        name = (await read(struct.unpack(">I", await read(4))[0])).decode(errors="replace")
        bpp = pf[0] // 8
        await ws.send_bytes(struct.pack(">BBH", 2, 0, 1) + struct.pack(">i", 0))  # SetEncodings: Raw
        await ws.send_bytes(struct.pack(">BBHHHH", 3, 0, 0, 0, w, h))  # FramebufferUpdateRequest 非增量
        while True:
            t = (await read(1))[0]
            if t == 0:
                _, nrect = struct.unpack(">BH", await read(3))
                px = 0
                for _ in range(nrect):
                    _, _, rw, rh, enc = struct.unpack(">HHHHi", await read(12))
                    if enc != 0:
                        raise RuntimeError(f"意外编码 {enc}")
                    await read(rw * rh * bpp)
                    px += rw * rh
                return {"version": ver.decode().strip(), "security_types": types, "size": f"{w}x{h}", "bpp": pf[0], "name": name,
                        "fbu_rects": nrect, "fbu_pixels": px}
            if t == 2:  # Bell
                continue
            if t == 3:  # ServerCutText
                await read(3)
                await read(struct.unpack(">I", await read(4))[0])
                continue
            raise RuntimeError(f"意外的服务端消息类型 {t}")


async def main() -> int:
    async with aiohttp.ClientSession() as s:
        r = await s.post(f"{URL}/v1/auth/login", json={"passphrase": PASS, "node_id": "smoke-browser-live", "platform": "web"})
        tok = (await r.json())["access_token"]
        ws = await s.ws_connect(f"{URL.replace('http', 'ws', 1)}/v1/ws")
        await ws.send_json({"type": "hello", "access_token": tok, "last_seq": -1})
        frames, n, tid, ok = [], 0, None, False

        async def until(pred, timeout):
            end = asyncio.get_running_loop().time() + timeout
            while True:
                for f in frames:
                    if pred(f):
                        return f
                m = await ws.receive(timeout=max(0.1, end - asyncio.get_running_loop().time()))
                frames.append(json.loads(m.data))

        async def call(method, params=None):
            nonlocal n
            n += 1
            rid = f"r{n}"
            await ws.send_json({"type": "req", "id": rid, "method": method, "params": params or {}})
            f = await until(lambda x: x.get("type") == "res" and x.get("id") == rid, 60)
            print(f"\n## {method} ok={f['ok']}\n" + json.dumps(f.get("result") or f.get("error"), ensure_ascii=False)[:500])
            if not f["ok"]:
                raise RuntimeError(f"{method} 失败：{f.get('error')}")
            return f.get("result") or {}

        await until(lambda f: f.get("type") == "hello_ok", 10)
        try:
            if MODE == "lease":
                tid = (await call("browser.lease", {"title": "live 冒烟"}))["browser_task_id"]
            else:
                await call("chat.stream", {"text": PROMPT})
                card = await until(lambda f: f.get("event") == "delta.presentation" and f["payload"].get("kind") == "browser_task", 240)
                tid = card["payload"]["data"]["browserTask"]["browser_task_id"]
                await asyncio.sleep(5)  # 等窗口起来（任务仍在 60 秒等待中）
            await call("browser_task.lease_info", {"browser_task_id": tid})
            a = await call("browser_stream.attach", {"browser_task_id": tid})
            if not a.get("available"):
                raise RuntimeError(f"画面流不可用：{a.get('reason')}")
            rfb = await rfb_check(s, f"{URL.replace('http', 'ws', 1)}{a['ws_path']}&access_token={tok}")
            print("\n## RFB 握手 " + json.dumps(rfb, ensure_ascii=False))
            t = await call("browser_task.takeover", {"browser_task_id": tid})
            assert t["lease"]["takeover_id"], t
            await call("browser_task.heartbeat", {"browser_task_id": tid})
            await call("browser_task.release", {"browser_task_id": tid, "takeover_id": t["lease"]["takeover_id"]})
            r = await s.get(f"{URL}/v1/browser/vnc?task={tid}")
            print(f"## vnc page status={r.status}")
            ok = True
        finally:
            if tid:
                await call("browser_task.end_and_release", {"browser_task_id": tid})
            await ws.close()
        print("\n## 结果 " + ("PASS" if ok else "FAIL"))
        return 0 if ok else 1


sys.exit(asyncio.run(main()))
