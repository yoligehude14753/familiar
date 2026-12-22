# 干什么：线上验收 Noise 里的 HTTP：经 HA_PUBLIC_URLS 的每个公网入口和中继，在加密连接里上传附件、下载校验、Range、安装包 manifest；
#   主核日志里应只有「隧道 …」行、没有直连的 /v1/files 请求；跑完删测试文件和设备。
# 怎么跑：cd core && uv run python ../ops/check_noise_http.py（LAN 拿令牌，不在局域网时 LAN=http://127.0.0.1:<ssh -L 转发口>；BIND=<本机网卡 IP> 绕开 VPN；SIZE_MB 默认 4）
# 需要：ssh 组里的主核（HA_ADMIN_HOST，默认 HA_SERVERS 第一台；清理）
import asyncio
import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import time

import aiohttp

import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from group_env import admin_host, need, public_paths  # noqa: E402

from pam.identity.noise import Handshake, NoiseChannel

LAN = os.getenv("LAN") or need("HA_LAN_URL")
SIZE = int(float(os.getenv("SIZE_MB", "4")) * 1024 * 1024)
PATHS = public_paths()
NODE = f"probe-nhttp-{int(time.time())}"
FIDS: list[str] = []


class Pin(aiohttp.abc.AbstractResolver):
    def __init__(self, ip):
        self.ip = ip

    async def resolve(self, host, port=0, family=socket.AF_INET):
        return [{"hostname": host, "host": self.ip, "port": port, "family": socket.AF_INET, "proto": 0, "flags": 0}]

    async def close(self):
        pass


class Client:
    def __init__(self, ch):
        self.ch, self.next, self.wait = ch, 1, {}
        self.reader = asyncio.ensure_future(self._read())

    async def _read(self):
        while (f := await self.ch.recv()) is not None:
            if f[0] != "stream":
                continue
            sid, k = struct.unpack(">IB", f[1][:5])
            if sid in self.wait:
                await self.wait[sid].put((k, f[1][5:]))

    async def http(self, method, path, headers, body=None):
        sid, self.next = self.next, self.next + 2
        q = self.wait[sid] = asyncio.Queue()
        await self.ch.send_stream(struct.pack(">IB", sid, 1) + json.dumps({"method": method, "path": path, "headers": headers, "body": body is not None, "flow": True}).encode())
        if body is not None:
            for i in range(0, len(body), 60000):
                await self.ch.send_stream(struct.pack(">IB", sid, 2) + body[i:i + 60000])
            await self.ch.send_stream(struct.pack(">IB", sid, 3))
        status, out, unacked = None, bytearray(), 0
        while True:
            k, p = await q.get()
            if k == 4:
                status = json.loads(p)["status"]
            elif k == 5:
                out += p
                unacked += len(p)
                if unacked >= 256 * 1024:  # 流控：每收 256 KB 回 ACK（tunnel.py WINDOW 1 MB）
                    await self.ch.send_stream(struct.pack(">IBI", sid, 8, unacked))
                    unacked = 0
            elif k == 6:
                return status, bytes(out)
            elif k == 7:
                raise RuntimeError(f"RESET {p!r}")


async def one(name, base, ip, tok, pin, data):
    bind = os.getenv("BIND")
    conn = aiohttp.TCPConnector(resolver=Pin(ip), local_addr=(bind, 0) if bind else None)
    async with aiohttp.ClientSession(connector=conn, timeout=aiohttp.ClientTimeout(total=600)) as s:
        ws = await s.ws_connect(base.replace("https://", "wss://") + "/v1/noise", max_msg_size=1 << 20)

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
        hs.read(await t.recv())
        assert hs.rs == pin, "公钥对不上"
        await t.send(hs.write(json.dumps({"type": "hello", "access_token": tok, "node_id": NODE, "platform": "web", "connection_role": "control", "last_seq": 10 ** 12}).encode()))
        tx, rx = hs.split()
        c = Client(NoiseChannel(t, tx, rx, hs.rs))
        auth = ["Authorization", "Bearer " + tok]
        bd = "pam-" + os.urandom(6).hex()
        mp = (f"--{bd}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"nhttp.bin\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode() + data + f"\r\n--{bd}--\r\n".encode()
        t0 = time.time()
        st, b = await c.http("POST", "/v1/files", [auth, ["Content-Type", f"multipart/form-data; boundary={bd}"]], mp)
        up = time.time() - t0
        assert st == 200, (st, b[:200])
        f = json.loads(b)["files"][0]
        FIDS.append(f["file_id"])
        t0 = time.time()
        st, got = await c.http("GET", f["url"], [auth])
        dn = time.time() - t0
        st2, part = await c.http("GET", f["url"], [auth, ["Range", "bytes=100-199"]])
        st3, man = await c.http("GET", "/v1/app/manifest?platform=android&channel=cn", [])
        mb = len(data) / 1048576
        print(f"{name:10s} 上传 {mb:.0f} MB {mb / up:.2f} MB/s  下载 {mb / dn:.2f} MB/s 校验{'一致' if hashlib.sha256(got).digest() == hashlib.sha256(data).digest() else '不一致'}"
              f"  Range {st2} {'对' if part == data[100:200] else '错'}  manifest {st3} {json.loads(man).get('version', '?')}")
        c.reader.cancel()
        await ws.close()


async def main():
    data = os.urandom(SIZE)
    async with aiohttp.ClientSession() as s:
        tok = await (await s.post(LAN + "/v1/auth/login", json={"node_id": NODE, "platform": "web"})).json()
    pin = base64.urlsafe_b64decode(tok["core_pub"] + "==")
    for name, base, ip in PATHS:
        try:
            await one(name, base.format(host=tok["host_id"]), ip, tok["access_token"], pin, data)
        except Exception as e:  # noqa: BLE001
            print(f"{name:10s} 失败：{e!r}")
    ids = json.dumps(FIDS)
    clean = (f"import sqlite3, pathlib, json; ids = json.loads('{ids}'); "
             f"[f.unlink() for i in ids for f in pathlib.Path.home().joinpath('.pam/workspace/uploads').rglob(i + '-*')]; "
             f"c = sqlite3.connect('/home/ai/.pam/pam.db'); [c.execute('DELETE FROM uploads WHERE file_id=?', (i,)) for i in ids]; "
             f"[c.execute(q, ('{NODE}',)) for q in ('DELETE FROM auth_tokens WHERE node_id=?', 'DELETE FROM devices WHERE node_id=?', 'DELETE FROM nodes WHERE node_id=?')]; c.commit()")
    subprocess.run(["ssh", admin_host(), f'python3 -c "{clean}"'], check=True)
    print("已清理", NODE, len(FIDS), "个文件")


asyncio.run(main())
