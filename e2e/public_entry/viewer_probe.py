# 云电脑查看器公网实测：经 Core 机器的本机回环以 internal 身份登录、browser.lease 开一个手动窗口（不耗模型），再逐个入口测查看器要用的每条路：
#   vnc 页 / noVNC 静态 / 截图（HTTP）、页内 RPC（/v1/ws）、实时画面（/v1/browser/websockify 完成 RFB 握手并收一帧）；中继入口走 Noise WS，
#   在隧道里测 HTTP 流（截图、vnc 页）和 WS 流（ws:true，新 Core 才有）。测完 end_and_release 关窗。
# 跑：cd core && .venv/bin/python ../e2e/public_entry/viewer_probe.py --ssh <Core 机器> [--port 18810] [--proxy http://127.0.0.1:18899] [--only cf,edge1,relay]
#     在 Core 机器上跑时不加 --ssh、用 --url http://127.0.0.1:<端口>（局域网地址登录会 401，见 ops/core_tunnel.py）。
#     --proxy：edge1 走 en0_proxy.py（本机 Clash 把 sslip.io 解析成 198.18.x）；需要：core/.venv（aiohttp、cryptography）
import argparse, asyncio, base64, json, struct, sys, time
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "core" / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))
from core_tunnel import core_url  # noqa: E402
from pam.identity.noise import Handshake, NoiseChannel  # noqa: E402

NODE = "smoke-cloudpc-viewer"
REQ, BODY, END, RES, DATA, FIN, RESET, ACK = 1, 2, 3, 4, 5, 6, 7, 8
WS_TEXT, WS_BIN, WS_FINAL = 1, 2, 0x80


def vnc_auth(password: str, challenge: bytes) -> bytes:
    """RFB VNC 认证（type 2）：口令前 8 字节、每字节位序反转当 DES 密钥，ECB 加密 16 字节挑战（同 noVNC des.js）。"""
    from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
    from cryptography.hazmat.primitives.ciphers import Cipher, modes
    key = bytes(int(f"{b:08b}"[::-1], 2) for b in password.encode()[:8].ljust(8, b"\0"))
    e = Cipher(TripleDES(key * 3), modes.ECB()).encryptor()
    return e.update(challenge) + e.finalize()


async def rfb_over(recv, send, password: str = "") -> str:
    """noVNC 同款 RFB 3.8 握手（None 或 VNC 口令认证）+ 一次全屏 FramebufferUpdate（Raw）；recv() 给字节流的下一块，send(b) 发一条二进制消息。"""
    buf = bytearray()

    async def read(n):
        while len(buf) < n:
            buf.extend(await recv())
        out = bytes(buf[:n]); del buf[:n]; return out

    ver = await read(12)
    assert ver.startswith(b"RFB 003."), ver
    await send(b"RFB 003.008\n")
    nt = (await read(1))[0]
    assert nt, "服务端拒绝"
    types = await read(nt)
    if 1 in types:
        await send(b"\x01")
    else:
        assert 2 in types, types
        await send(b"\x02")
        await send(vnc_auth(password, await read(16)))
    assert struct.unpack(">I", await read(4))[0] == 0, "认证失败"
    await send(b"\x01")
    w, h = struct.unpack(">HH", await read(4))
    pf = await read(16)
    await read(struct.unpack(">I", await read(4))[0])
    await send(struct.pack(">BBH", 2, 0, 1) + struct.pack(">i", 0))
    await send(struct.pack(">BBHHHH", 3, 0, 0, 0, w, h))
    while True:
        t = (await read(1))[0]
        if t == 0:
            _, nrect = struct.unpack(">BH", await read(3))
            px = 0
            for _ in range(nrect):
                _, _, rw, rh, _ = struct.unpack(">HHHHi", await read(12))
                await read(rw * rh * (pf[0] // 8)); px += rw * rh
            return f"RFB {w}x{h} 收到 {px} 像素"
        if t == 2:
            continue
        if t == 3:
            await read(3); await read(struct.unpack(">I", await read(4))[0]); continue
        raise RuntimeError(f"意外消息 {t}")


async def direct(s: aiohttp.ClientSession, base: str, tok: str, tid: str, proxy: str | None) -> dict:
    out = {}
    kw = {"proxy": proxy} if proxy else {}
    to = aiohttp.ClientTimeout(total=30)

    async def get(name, path):
        t0 = time.time()
        try:
            async with s.get(base + path, timeout=to, **kw) as r:
                b = await r.read()
                out[name] = f"{r.status} {len(b)}B {time.time()-t0:.1f}s"
        except Exception as e:  # noqa: BLE001
            out[name] = f"失败 {type(e).__name__} {e}"[:120]

    await get("vnc页", f"/v1/browser/vnc?task={tid}&embed=1")
    await get("noVNC静态", "/v1/browser/novnc/core/rfb.js")
    await get("截图", f"/v1/browser/screenshot?task={tid}&action=latest&access_token={tok}")
    wsb = base.replace("http", "ws", 1)
    t0 = time.time()
    try:
        async with s.ws_connect(wsb + "/v1/ws", timeout=aiohttp.ClientWSTimeout(ws_receive=20), **kw) as ws:
            await ws.send_json({"type": "hello", "connection_role": "control", "access_token": tok, "last_seq": -1})
            while (f := json.loads((await ws.receive(timeout=20)).data))["type"] != "hello_ok":
                pass
            await ws.send_json({"type": "req", "id": "a", "method": "browser_stream.attach", "params": {"browser_task_id": tid}})
            while not ((f := json.loads((await ws.receive(timeout=20)).data)).get("type") == "res" and f.get("id") == "a"):
                pass
            out["页内RPC"] = f"ok attach.available={f['result'].get('available')} {time.time()-t0:.1f}s"
            ws_path, pw = f["result"]["ws_path"], f["result"].get("vnc_password") or ""
    except Exception as e:  # noqa: BLE001
        out["页内RPC"] = f"失败 {type(e).__name__} {e}"[:120]
        return out
    t0 = time.time()
    try:
        async with s.ws_connect(f"{wsb}{ws_path}&access_token={tok}", protocols=("binary",), max_msg_size=64 << 20, **kw) as ws:
            async def recv():
                m = await ws.receive(timeout=20)
                if m.type != aiohttp.WSMsgType.BINARY:
                    raise RuntimeError(f"{m.type} {m.data}")
                return m.data
            out["实时画面"] = await rfb_over(recv, ws.send_bytes, pw) + f" {time.time()-t0:.1f}s"
    except Exception as e:  # noqa: BLE001
        out["实时画面"] = f"失败 {type(e).__name__} {e}"[:120]
    return out


async def relay(s: aiohttp.ClientSession, rurl: str, tok: str, pin: bytes, tid: str, proxy: str | None, pw: str = "") -> dict:
    out = {}
    kw = {"proxy": proxy} if proxy else {}
    t0 = time.time()
    ws = await s.ws_connect(rurl.replace("http", "ws", 1) + "/v1/noise", max_msg_size=4 << 20, timeout=aiohttp.ClientWSTimeout(ws_receive=None), **kw)
    out["WS"] = f"已连 {time.time()-t0:.1f}s"

    class T:
        async def recv(self):
            m = await ws.receive()
            return m.data if m.type == aiohttp.WSMsgType.BINARY else None
        async def send(self, b): await ws.send_bytes(b)
        async def close(self, code=1000): await ws.close(code=code)

    hs = Handshake(True, bytes(range(32)))
    await ws.send_bytes(hs.write())
    hs.read((await ws.receive(timeout=20)).data)
    assert hs.rs == pin, "公钥不符"
    await ws.send_bytes(hs.write(json.dumps({"type": "hello", "connection_role": "control", "access_token": tok, "node_id": NODE, "last_seq": -1}).encode()))
    tx, rx = hs.split()
    ch = NoiseChannel(T(), tx, rx, hs.rs)
    streams: dict[int, asyncio.Queue] = {}

    async def pump():
        while (f := await ch.recv()) is not None:
            k, body = f
            if k == "stream":
                sid = struct.unpack(">I", body[:4])[0]
                if sid in streams:
                    streams[sid].put_nowait((body[4], body[5:]))
            elif k == "text" and json.loads(body).get("type") == "hello_ok":
                out["Noise连接"] = f"hello_ok {time.time()-t0:.1f}s"
    pt = asyncio.ensure_future(pump())
    for _ in range(200):
        if "Noise连接" in out:
            break
        await asyncio.sleep(0.1)
    nxt = [1]

    async def open_(path, ws_mode=False):
        sid = nxt[0]; nxt[0] += 2
        q = streams[sid] = asyncio.Queue()
        head = {"method": "GET", "path": path, "headers": [], "body": ws_mode, "flow": True}
        if ws_mode:
            head["ws"] = True; head["protocols"] = ["binary"]
        await ch.send_stream(struct.pack(">IB", sid, REQ) + json.dumps(head).encode())
        return sid, q

    async def http(name, path):
        t1 = time.time()
        sid, q = await open_(path)
        n, st = 0, None
        while True:
            k, p = await asyncio.wait_for(q.get(), 30)
            if k == RES: st = json.loads(p)["status"]
            elif k == DATA: n += len(p)
            elif k == FIN: break
            elif k == RESET: out[name] = f"RESET {p.decode()}"; return
        out[name] = f"{st} {n}B {time.time()-t1:.1f}s"

    try:
        await http("截图(隧道)", f"/v1/browser/screenshot?task={tid}&action=latest&access_token={tok}")
        await http("vnc页(隧道)", f"/v1/browser/vnc?task={tid}&embed=1")
        await http("noVNC静态(隧道)", "/v1/browser/novnc/core/rfb.js")
        t1 = time.time()
        sid, q = await open_(f"/v1/browser/websockify?task={tid}&access_token={tok}", ws_mode=True)
        k, p = await asyncio.wait_for(q.get(), 30)
        if k == RESET:
            out["实时画面(隧道WS)"] = f"RESET {p.decode()}"
        else:
            assert k == RES and json.loads(p)["status"] == 101, (k, p)
            got = [0]

            async def recv():
                while True:
                    k, p = await asyncio.wait_for(q.get(), 20)
                    if k == DATA:
                        got[0] += len(p)
                        await ch.send_stream(struct.pack(">IBI", sid, ACK, len(p)))
                        return p[1:]
                    if k in (FIN, RESET):
                        raise RuntimeError(f"流结束 {k} {p!r}")

            async def send(b):
                await ch.send_stream(struct.pack(">IBB", sid, BODY, WS_BIN | WS_FINAL) + b)
            out["实时画面(隧道WS)"] = await rfb_over(recv, send, pw) + f" {time.time()-t1:.1f}s"
            await ch.send_stream(struct.pack(">IB", sid, END))
    except Exception as e:  # noqa: BLE001
        out.setdefault("实时画面(隧道WS)", f"失败 {type(e).__name__} {e}"[:120])
        out["卡在"] = [k for k in ("截图(隧道)", "vnc页(隧道)", "noVNC静态(隧道)") if k not in out][:1]
    finally:
        pt.cancel()
        await ws.close()
    return out


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:18810", help="在 Core 机器上跑时的本机地址")
    ap.add_argument("--ssh", default="", help="不在 Core 机器上跑时：经 ssh 隧道走这台机器的回环")
    ap.add_argument("--port", type=int, default=18810, help="--ssh 时 Core 在那台机器上的端口")
    ap.add_argument("--proxy", default=None, help="edge1 用的 CONNECT 代理（en0_proxy.py）")
    ap.add_argument("--proxy-all", action="store_true", help="CF / 中继也走 --proxy")
    ap.add_argument("--only", default="cf,edge1,relay")
    a = ap.parse_args()
    with core_url(a.url, ssh=a.ssh, port=a.port) as a.lan:
        return await probe(a)


async def probe(a) -> int:
    async with aiohttp.ClientSession() as s:
        lg = await (await s.post(a.lan + "/v1/auth/login", json={"node_id": NODE, "platform": "web", "internal": True,
                                                                  "display_name": "云电脑查看器公网实测"})).json()
        tok, pin = lg["access_token"], base64.urlsafe_b64decode(lg["core_pub"] + "==")
        roster = (await (await s.get(a.lan + "/v1/health", headers={"Authorization": "Bearer " + tok})).json())["roster"]
        ws = await s.ws_connect(a.lan.replace("http", "ws", 1) + "/v1/ws")
        await ws.send_json({"type": "hello", "connection_role": "control", "access_token": tok, "node_id": NODE, "last_seq": -1})
        while (await ws.receive_json())["type"] != "hello_ok":
            pass

        waits: dict[str, asyncio.Future] = {}

        async def reader():  # 一直读：aiohttp 只在 receive 时回 Core 的心跳 ping，不读的话测公网的几分钟里控制连接会被 Core 关掉
            async for m in ws:
                if m.type == aiohttp.WSMsgType.TEXT and (f := json.loads(m.data)).get("type") == "res" and f.get("id") in waits:
                    waits.pop(f["id"]).set_result(f)
        rt = asyncio.ensure_future(reader())

        async def call(m, p):
            rid = f"c{time.time_ns()}"
            waits[rid] = asyncio.get_running_loop().create_future()
            await ws.send_json({"type": "req", "id": rid, "method": m, "params": p})
            return await asyncio.wait_for(waits[rid], 120)

        f = await call("browser.lease", {"title": "smoke 公网查看器实测"})
        if not f["ok"]:
            print("browser.lease 失败", f); return 1
        tid = f["result"]["browser_task_id"]
        print("窗口", tid, "vnc_available", f["result"].get("vnc_available"))
        await asyncio.sleep(3)
        pw = ((await call("browser_stream.attach", {"browser_task_id": tid})).get("result") or {}).get("vnc_password") or ""  # 新 Core 才有
        res = {}
        try:
            for r in roster:
                u = r["url"].rstrip("/")
                kind = "relay" if "/h/" in u else ("cf" if "yoliyoli.uk" in u else "edge1" if "sslip.io" in u else None)
                if kind not in a.only.split(","):
                    continue
                px = a.proxy if (kind == "edge1" or a.proxy_all) else None
                try:
                    res[kind] = await (relay(s, u, tok, pin, tid, px, pw) if kind == "relay" else direct(s, u, tok, tid, px))
                except Exception as e:  # noqa: BLE001
                    res[kind] = {"错误": f"{type(e).__name__} {e}"[:160]}
                print(kind, json.dumps(res[kind], ensure_ascii=False, indent=1), flush=True)
        finally:
            print("end_and_release", (await call("browser_task.end_and_release", {"browser_task_id": tid}))["ok"])
            rt.cancel()
            await ws.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
