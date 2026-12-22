# 干什么：线上验收 Noise 加密通道：经 HA_PUBLIC_URLS 的每个公网入口和中继各做一次 Noise 握手（钉 core_pub）、hello_ok、3 次 RPC，报时延；跑完删测试设备。
# 怎么跑：cd core && uv run python ../ops/check_noise_paths.py（LAN 拿令牌，不在局域网时 LAN=http://127.0.0.1:<ssh -L 转发口>；BIND=<本机网卡 IP> 绕开 VPN）
# 需要：ssh 组里的主核（HA_ADMIN_HOST，默认 HA_SERVERS 第一台；清理）
import asyncio
import base64
import json
import os
import socket
import subprocess
import time

import aiohttp

import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from group_env import admin_host, need, public_paths  # noqa: E402

from pam.identity.noise import Handshake, NoiseChannel

NODE = f"probe-noise-{int(time.time())}"


class Pin(aiohttp.abc.AbstractResolver):
    def __init__(self, ip):
        self.ip = ip

    async def resolve(self, host, port=0, family=socket.AF_INET):
        return [{"hostname": host, "host": self.ip, "port": port, "family": socket.AF_INET, "proto": 0, "flags": 0}]

    async def close(self):
        pass


async def msg2(ws) -> bytes:
    """握手应答（Noise msg2）：对端断开 / 回文本 / 回空帧时报真实原因，别把 None 交给 Noise（len(None) 的 TypeError，11-06 入口监控误报）。"""
    m = await ws.receive()
    if m.type == aiohttp.WSMsgType.BINARY and m.data:
        return m.data
    if m.type == aiohttp.WSMsgType.BINARY:
        why = "空帧"
    elif m.type == aiohttp.WSMsgType.TEXT:
        why = f"文本 {m.data[:80]!r}"
    elif m.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED):
        why = f"连接关闭 close_code={ws.close_code if ws.close_code is not None else m.data}"
    else:
        why = f"{m.type.name} {ws.exception()!r}"
    raise ConnectionError(f"握手没收到 Noise 应答：{why}")


async def noise_open(s, base, tok, pin, node):
    """在 aiohttp 会话 s 上对 base 做 Noise 握手（钉 core_pub）+ hello，等到 hello_ok；返回 (ws, ch)。smoke_entries.py 复用。"""
    ws = await s.ws_connect(base.replace("https://", "wss://").replace("http://", "ws://") + "/v1/noise")

    class T:
        async def recv(self):
            m = await ws.receive()
            return m.data if m.type == aiohttp.WSMsgType.BINARY else None

        async def send(self, b):
            await ws.send_bytes(b)

        async def close(self, code=1000):
            await ws.close(code=code)

    t = T()
    hs = Handshake(True, os.urandom(32))
    await t.send(hs.write())
    hs.read(await msg2(ws))
    assert hs.rs == pin, "公钥对不上"
    await t.send(hs.write(json.dumps({"type": "hello", "access_token": tok, "node_id": node, "platform": "web", "connection_role": "control", "last_seq": 10 ** 12}).encode()))
    tx, rx = hs.split()
    ch = NoiseChannel(t, tx, rx, hs.rs)
    while True:
        f = await ch.recv()
        if f is None:
            raise ConnectionError("hello 前连接关闭")
        m = json.loads(f[1])
        if m.get("type") == "error":
            raise ConnectionError(f"hello 被拒：{m.get('error')}")
        if m.get("type") == "hello_ok":
            return ws, ch


async def one(name, base, ip, tok, pin):
    bind = os.getenv("BIND")
    conn = aiohttp.TCPConnector(resolver=Pin(ip), local_addr=(bind, 0) if bind else None)
    async with aiohttp.ClientSession(connector=conn, timeout=aiohttp.ClientTimeout(total=40)) as s:
        t0 = time.time()
        ws, ch = await noise_open(s, base, tok, pin, NODE)
        hello_ms = (time.time() - t0) * 1000
        rtts = []
        for i in range(3):
            t1 = time.time()
            await ch.send_text(json.dumps({"type": "req", "id": f"r{i}", "method": "core.status", "params": {}}))
            while json.loads((await ch.recv())[1]).get("id") != f"r{i}":
                pass
            rtts.append((time.time() - t1) * 1000)
        await ws.close()
        print(f"{name:10s} Noise 握手+hello_ok {hello_ms:5.0f} ms  RPC 往返 {' / '.join(f'{x:.0f}' for x in rtts)} ms")


async def main():
    # 组配置在这里才读：smoke_entries.py 只 import noise_open / Pin，没有 HA_LAN_URL 也要能用
    LAN = os.getenv("LAN") or need("HA_LAN_URL")
    PATHS = public_paths()
    async with aiohttp.ClientSession() as s:
        tok = await (await s.post(LAN + "/v1/auth/login", json={"node_id": NODE, "platform": "web"})).json()
    pin = base64.urlsafe_b64decode(tok["core_pub"] + "==")
    print("名册：", [r["url"] for r in tok["roster"]])
    for name, base, ip in PATHS:
        try:
            await one(name, base.format(host=tok["host_id"]), ip, tok["access_token"], pin)
        except Exception as e:  # noqa: BLE001
            print(f"{name:10s} 失败：{e!r}")
    clean = (f"import sqlite3; c = sqlite3.connect('/home/ai/.pam/pam.db'); [c.execute(q, ('{NODE}',)) for q in "
             f"('DELETE FROM auth_tokens WHERE node_id=?', 'DELETE FROM devices WHERE node_id=?', 'DELETE FROM nodes WHERE node_id=?')]; c.commit()")
    subprocess.run(["ssh", admin_host(), f'python3 -c "{clean}"'], check=True)
    print("已清理", NODE)


if __name__ == "__main__":
    asyncio.run(main())
