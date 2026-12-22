# 干什么：验收 Familiar 公网入口：公网不免登录；局域网登录拿到的令牌能从公网刷新、WS hello 通、发一条 core.status；
#   新设备从公网 login_request → 局域网设备允许 → login_poll 拿令牌连上（CHECK_APPROVAL=1，默认开）；跑完删掉测试设备的令牌。
# 怎么跑：cd core && uv run python ../ops/check_public_entry.py（本机要能到局域网 LAN；公网经 en0 直出时设 PUB_IP=<CF 边缘 IP> 绕开本机代理）
# 需要：aiohttp（core 依赖里有）、ssh 组里的主核（HA_ADMIN_HOST，默认 HA_SERVERS 第一台；清理测试令牌）
import asyncio
import json
import os
import socket
import subprocess
import time

import aiohttp

import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from group_env import admin_host, need  # noqa: E402

LAN = os.getenv("LAN") or need("HA_LAN_URL")
PUB = os.getenv("PUB") or need("HA_PUBLIC_URLS").split()[0]
PUB_IP = os.getenv("PUB_IP", "")  # 设了就把 PUB 的域名钉到这个 IP（本机 Clash fake-ip 时用）
NODE = f"probe-public-{int(time.time())}"
NODES = [NODE]


class Pin(aiohttp.abc.AbstractResolver):
    async def resolve(self, host, port=0, family=socket.AF_INET):
        ip = PUB_IP if PUB_IP and host in PUB else (await aiohttp.DefaultResolver().resolve(host, port, family))[0]["host"]
        return [{"hostname": host, "host": ip, "port": port, "family": socket.AF_INET, "proto": 0, "flags": 0}]

    async def close(self):
        pass


async def main() -> None:
    conn = aiohttp.TCPConnector(resolver=Pin(), local_addr=(os.getenv("BIND", ""), 0) if os.getenv("BIND") else None)
    async with aiohttp.ClientSession(connector=conn, timeout=aiohttp.ClientTimeout(total=30)) as s:
        t = time.time()
        h = await (await s.get(PUB + "/v1/health")).json()
        print(f"公网 health {time.time() - t:.2f}s auto_login={h['auto_login']}")
        assert h["auto_login"] is False
        r = await s.post(PUB + "/v1/auth/login", json={"node_id": NODE, "platform": "web"})
        print("公网免口令登录 →", r.status)
        assert r.status in (401, 503)
        tok = await (await s.post(LAN + "/v1/auth/login", json={"node_id": NODE, "platform": "web", "display_name": "公网验收"})).json()
        print("局域网登录名册：", [e["url"] for e in tok["roster"]])
        t = time.time()
        r = await s.post(PUB + "/v1/auth/refresh", json={"refresh_token": tok["refresh_token"], "node_id": NODE})
        print(f"公网刷新 → {r.status} {time.time() - t:.2f}s")
        assert r.status == 200
        tok = await r.json()
        t = time.time()
        async with s.ws_connect(PUB.replace("https://", "wss://") + "/v1/ws") as ws:
            await ws.send_json({"type": "hello", "access_token": tok["access_token"], "node_id": NODE, "platform": "web", "connection_role": "control", "last_seq": 10**12})
            while (f := json.loads((await ws.receive()).data))["type"] != "hello_ok":
                pass
            print(f"公网 WS hello_ok {time.time() - t:.2f}s")
            for i in range(3):
                t = time.time()
                await ws.send_json({"type": "req", "id": f"s{i}", "method": "core.status", "params": {}})
                while not ((f := json.loads((await ws.receive()).data)).get("type") == "res" and f.get("id") == f"s{i}"):
                    pass
                print(f"公网 core.status 往返 {(time.time() - t) * 1000:.0f} ms ok={f.get('ok', 'error' not in f)}")
        if os.getenv("CHECK_APPROVAL", "1") == "1":
            new = NODE + "-new"
            lr = await (await s.post(PUB + "/v1/auth/login_request", json={"node_id": new, "platform": "web", "display_name": "公网验收新设备"})).json()
            async with s.ws_connect(LAN.replace("http://", "ws://") + "/v1/ws") as lw:
                await lw.send_json({"type": "hello", "access_token": tok["access_token"], "node_id": NODE, "platform": "web", "connection_role": "control", "last_seq": 10**12})
                while json.loads((await lw.receive()).data)["type"] != "hello_ok":
                    pass
                await lw.send_json({"type": "req", "id": "d", "method": "login_requests.decide", "params": {"request_id": lr["request_id"], "allow": True, "code": lr["code"]}})
                while not ((f := json.loads((await lw.receive()).data)).get("type") == "res" and f.get("id") == "d"):
                    pass
            got = await (await s.post(PUB + "/v1/auth/login_poll", json={"request_id": lr["request_id"], "secret": lr["secret"]})).json()
            print(f"新设备公网登录：码 {lr['code']} → 允许 → {got['status']}")
            assert got["status"] == "approved"
            NODES.append(new)
    clean = f"import sqlite3; c = sqlite3.connect('/home/ai/.pam/pam.db'); [c.execute(q, (n,)) for n in {NODES!r} for q in ('DELETE FROM auth_tokens WHERE node_id=?', 'DELETE FROM nodes WHERE node_id=?', 'DELETE FROM devices WHERE node_id=?')]; c.commit()"
    subprocess.run(["ssh", admin_host(), f'python3 -c "{clean}"'], check=True)
    print("已清理测试设备", NODES)


def cleanup(nodes, ssh="heyi-lan"):
    """删测试设备的令牌、节点、设备登记（smoke_entries.py 复用）。"""
    clean = f"import sqlite3; c = sqlite3.connect('/home/ai/.pam/pam.db'); [c.execute(q, (n,)) for n in {list(nodes)!r} for q in ('DELETE FROM auth_tokens WHERE node_id=?', 'DELETE FROM nodes WHERE node_id=?', 'DELETE FROM devices WHERE node_id=?')]; c.commit()"
    subprocess.run(["ssh", ssh, f'python3 -c "{clean}"'], check=True)


if __name__ == "__main__":
    asyncio.run(main())
