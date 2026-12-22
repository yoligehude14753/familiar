# 干什么：分段测入口的 WS 握手时延：TCP 连接 / TLS / WS 101 升级 / Noise 第一来回（发 32 字节 e，等 Core 回 e,ee,s,es），以及 GET /v1/health；定位慢在网络、CF 边缘、cloudflared 还是 Core。
# 怎么跑：python3 ops/probe_ws_phases.py <入口 URL>... [-n 次数] [--ip 钉的 IP] [--bind 本机出口 IP] [--timeout 秒]；只用标准库，可 scp 到任意机器跑。
# 需要：python3 ≥ 3.8。不登录、不建设备：Noise 只走到第一来回就断开（Core 记一条握手失败日志），不留数据。
import argparse
import base64
import os
import socket
import ssl
import statistics
import time
from urllib.parse import urlsplit


def ws_frame(payload: bytes) -> bytes:  # 客户端二进制帧（必须掩码）
    mask = os.urandom(4)
    n = len(payload)
    head = bytes([0x82]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + n.to_bytes(2, "big"))
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


def read_exact(s, n):
    buf = b""
    while len(buf) < n:
        c = s.recv(n - len(buf))
        if not c:
            raise ConnectionError("对端关闭")
        buf += c
    return buf


def read_frame(s):
    b0, b1 = read_exact(s, 2)
    n = b1 & 0x7F
    if n == 126:
        n = int.from_bytes(read_exact(s, 2), "big")
    elif n == 127:
        n = int.from_bytes(read_exact(s, 8), "big")
    return b0 & 0x0F, read_exact(s, n)


def connect(u, ip, bind, timeout):
    port = u.port or (443 if u.scheme == "https" else 80)
    t = {}
    t0 = time.monotonic()
    raw = socket.create_connection((ip or u.hostname, port), timeout=timeout, source_address=(bind, 0) if bind else None)
    t["tcp"] = time.monotonic() - t0
    s = raw
    if u.scheme == "https":
        t1 = time.monotonic()
        s = ssl.create_default_context().wrap_socket(raw, server_hostname=u.hostname)
        t["tls"] = time.monotonic() - t1
    return s, t


def one(url, ip, bind, timeout, noise=True):
    u = urlsplit(url)
    path = (u.path.rstrip("/") or "") + ("/v1/noise" if noise else "/v1/health")
    host = u.netloc
    s, t = connect(u, ip, bind, timeout)
    try:
        t2 = time.monotonic()
        if noise:
            key = base64.b64encode(os.urandom(16)).decode()
            s.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                       f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nUser-Agent: familiar-probe\r\n\r\n").encode())
        else:
            s.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\nUser-Agent: familiar-probe\r\n\r\n".encode())
        head = b""
        while b"\r\n\r\n" not in head:
            c = s.recv(4096)
            if not c:
                raise ConnectionError("响应头前关闭")
            head += c
        status = head.split(b" ", 2)[1].decode()
        t["http" if not noise else "upgrade"] = time.monotonic() - t2
        if noise:
            if status != "101":
                raise ConnectionError(f"升级返回 {status}")
            t3 = time.monotonic()
            s.sendall(ws_frame(os.urandom(32)))  # Noise XX 第一条：-> e
            while True:
                op, data = read_frame(s)
                if op == 0x2:
                    break
                if op == 0x8:
                    raise ConnectionError("Core 关闭")
            t["noise_rt"] = time.monotonic() - t3
            if len(data) < 96:
                raise ConnectionError(f"msg2 长度 {len(data)} 不像 Noise")
        elif status != "200":
            raise ConnectionError(f"health {status}")
    finally:
        s.close()
    return t


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("urls", nargs="+")
    ap.add_argument("-n", type=int, default=10)
    ap.add_argument("--ip", default="")
    ap.add_argument("--bind", default="")
    ap.add_argument("--timeout", type=float, default=25)
    ap.add_argument("--health", action="store_true", help="同时测 GET /v1/health")
    a = ap.parse_args()
    for url in a.urls:
        for noise in ([True, False] if a.health else [True]):
            rows, bad = [], []
            for i in range(a.n):
                t0 = time.monotonic()
                try:
                    t = one(url, a.ip, a.bind, a.timeout, noise)
                    t["total"] = time.monotonic() - t0
                    rows.append(t)
                    print(f"  {i + 1:2d} " + "  ".join(f"{k} {v * 1000:6.0f}ms" for k, v in t.items()), flush=True)
                except Exception as e:  # noqa: BLE001
                    bad.append(f"{type(e).__name__}:{e}"[:80])
                    print(f"  {i + 1:2d} 失败 {time.monotonic() - t0:5.1f}s {bad[-1]}", flush=True)
            keys = rows[0].keys() if rows else []
            summ = "  ".join(f"{k} p50 {statistics.median([r[k] for r in rows]) * 1000:.0f} max {max(r[k] for r in rows) * 1000:.0f}" for k in keys)
            print(f"== {url} {'noise' if noise else 'health'}：成功 {len(rows)}/{a.n}  {summ}", flush=True)


if __name__ == "__main__":
    main()
