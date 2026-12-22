# 干什么：线上验收分块续传：经公网入口传一个超过 100 MB 的文件，传到一半故意断开（丢掉一块的连接），从 Core 报的 offset 接着传，最后下载校验 sha256；跑完删测试文件和设备。
# 怎么跑：cd core && uv run python ../ops/check_resumable_upload.py（SIZE_MB 默认 120；PUB 默认 Cloudflare 入口；PUB_IP 钉边缘 IP；BIND 绑本机网卡地址绕开 VPN）
# 需要：本机能到主核局域网拿令牌（HA_LAN_URL）、ssh 组里的主核（HA_ADMIN_HOST，默认 HA_SERVERS 第一台；清理）
import asyncio
import hashlib
import os
import socket
import subprocess
import time

import aiohttp

import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from group_env import CF_EDGE_IP, admin_host, need  # noqa: E402

LAN = os.getenv("LAN") or need("HA_LAN_URL")
PUB = os.getenv("PUB") or need("HA_PUBLIC_URLS").split()[0]
PUB_IP = os.getenv("PUB_IP", CF_EDGE_IP)
SIZE = int(os.getenv("SIZE_MB", "120")) * 1024 * 1024
NODE = f"probe-resume-{int(time.time())}"


class Pin(aiohttp.abc.AbstractResolver):
    async def resolve(self, host, port=0, family=socket.AF_INET):
        ip = PUB_IP if PUB_IP and host in PUB else (await aiohttp.DefaultResolver().resolve(host, port, family))[0]["host"]
        return [{"hostname": host, "host": ip, "port": port, "family": socket.AF_INET, "proto": 0, "flags": 0}]

    async def close(self):
        pass


async def main() -> None:
    data = os.urandom(SIZE)
    want = hashlib.sha256(data).hexdigest()
    async with aiohttp.ClientSession() as lan:
        tok = (await (await lan.post(LAN + "/v1/auth/login", json={"node_id": NODE, "platform": "web"})).json())["access_token"]
    h = {"Authorization": "Bearer " + tok}
    bind = os.getenv("BIND")
    conn = aiohttp.TCPConnector(resolver=Pin(), local_addr=(bind, 0) if bind else None, force_close=True)
    fid = None
    async with aiohttp.ClientSession(connector=conn, timeout=aiohttp.ClientTimeout(total=900)) as s:
        b = await (await s.post(PUB + "/v1/uploads", json={"name": "resume-test.bin", "size": SIZE}, headers=h)).json()
        uid, chunk, off = b["upload_id"], b["chunk_size"], 0
        t0, cut = time.time(), False
        while off < SIZE:
            if not cut and off >= SIZE // 2:  # 故意断一次：发半块就把连接掐掉
                cut = True
                try:
                    await asyncio.wait_for(s.put(f"{PUB}/v1/uploads/{uid}?offset={off}", data=data[off:off + chunk], headers={**h, "Content-Length": str(len(data[off:off + chunk]))}), 0.8)
                except (asyncio.TimeoutError, aiohttp.ClientError):
                    pass
                await asyncio.sleep(2)
                st = await (await s.get(f"{PUB}/v1/uploads/{uid}", headers=h)).json()
                print(f"断开后 Core 已收到 {st['offset'] / 1048576:.1f} MB（断前 {off / 1048576:.1f} MB），接着传")
                off = st["offset"]
                continue
            r = await s.put(f"{PUB}/v1/uploads/{uid}?offset={off}", data=data[off:off + chunk], headers={**h, "Content-Length": str(len(data[off:off + chunk]))})
            o = await r.json()
            if r.status == 409:
                off = o["offset"]
                continue
            assert r.status == 200, (r.status, o)
            off = o["offset"]
            if o.get("file"):
                fid = o["file"]["file_id"]
        dt = time.time() - t0
        print(f"上传 {SIZE / 1048576:.0f} MB 完成 {dt:.0f}s（{SIZE / 1048576 / dt:.2f} MB/s），file_id={fid}")
        got = hashlib.sha256(await (await s.get(f"{PUB}/v1/files/{fid}", headers=h)).read()).hexdigest()
        print("下载校验", "一致" if got == want else "不一致")
    clean = (f"import sqlite3, pathlib; [f.unlink() for f in pathlib.Path.home().joinpath('.pam/workspace/uploads').rglob('{fid}-*')]; "
             f"c = sqlite3.connect('/home/ai/.pam/pam.db'); [c.execute(q, ('{NODE}',)) for q in ('DELETE FROM auth_tokens WHERE node_id=?', "
             f"'DELETE FROM devices WHERE node_id=?', 'DELETE FROM nodes WHERE node_id=?')]; c.execute('DELETE FROM uploads WHERE file_id=?', ('{fid}',)); c.commit()")
    subprocess.run(["ssh", admin_host(), f'python3 -c "{clean}"'], check=True)
    print("已清理", NODE, fid)


asyncio.run(main())
