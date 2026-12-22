# 干什么：从当前机器反复测中继（或任一同形入口）的「手机怎么连上」这条路：DNS → TCP → TLS → 客户端 WS 升级（/h/<host_id>/v1/noise），
#   并让一条 Core 侧长连接（/host/<host_id>）一直挂着做 ping/pong 保活统计。分段记耗时，失败记在哪一段、什么错，汇总成功率和 p50/p90/max。
#   测试用 host_id，不碰正式的；令牌 = HMAC-SHA256(relay.secret, host_id)，只从环境变量 PROBE_TOKEN 读，不打印。
# 怎么跑：PROBE_TOKEN=$(bash ops/relay_token.sh stabprobemac2222) python3 ops/probe_relay_connect.py --host-id stabprobemac2222 \
#           [--relay <中继 https 地址，也可用环境变量 RELAY_URL>] [--n 30] [--gap 2] [--hold 120] [--ip 104.21.61.190] [--bind 10.10.100.x] [--label mac]
#   --ip 钉 IP（绕开被代理劫持的 DNS；SNI 和 Host 仍是原主机名）；--bind 绑出口网卡 IP（绕开 TUN）；--hold 0 不测长连接。
#   --no-host 只测客户端路径（host 不在线时 /h/.../noise 回 503，只能测到 TLS 和 503）。
# 需要：python3 ≥ 3.8，只用标准库（可 scp 到任意机器）。输出每行一条 JSON-ish 文本，最后一行 SUMMARY。
import argparse
import base64
import os
import select
import socket
import ssl
import statistics
import threading
import time
from urllib.parse import urlsplit


def ws_frame(op: int, payload: bytes) -> bytes:  # 客户端帧（带掩码）
    mask = os.urandom(4)
    n = len(payload)
    head = bytes([0x80 | op]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + n.to_bytes(2, "big"))
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


def parse_frames(buf: bytearray):
    out = []
    while len(buf) >= 2:
        n, off = buf[1] & 0x7F, 2
        if n == 126:
            if len(buf) < 4:
                break
            n, off = int.from_bytes(buf[2:4], "big"), 4
        elif n == 127:
            if len(buf) < 10:
                break
            n, off = int.from_bytes(buf[2:10], "big"), 10
        if len(buf) < off + n:
            break
        out.append((buf[0] & 0x0F, bytes(buf[off:off + n])))
        del buf[:off + n]
    return out


class Step(Exception):
    def __init__(self, step, err):
        super().__init__(f"{step}: {err}")
        self.step, self.err = step, err


def dial(url: str, ip: str, bind: str, timeout: float, headers: str = ""):
    """TCP → TLS → WS 升级。返回 (sock, 各段耗时 dict)；失败抛 Step(段名, 原因)。"""
    u = urlsplit(url)
    host, port = u.hostname, u.port or 443
    t = {}
    t0 = time.monotonic()
    try:
        infos = socket.getaddrinfo(ip or host, port, type=socket.SOCK_STREAM)
    except OSError as e:
        raise Step("dns", repr(e))
    t["dns"] = time.monotonic() - t0
    t["ips"] = sorted({i[4][0] for i in infos})
    # 逐个地址试（和浏览器 / OkHttp 一样先 v4 在前，失败换下一个）；记下实际用了哪个
    infos.sort(key=lambda i: 0 if i[0] == socket.AF_INET else 1)
    raw, last = None, None
    t1 = time.monotonic()
    for fam, typ, proto, _, addr in infos:
        try:
            s = socket.socket(fam, typ, proto)
            s.settimeout(timeout)
            if bind and fam == socket.AF_INET:
                s.bind((bind, 0))
            s.connect(addr)
            raw, t["peer"] = s, addr[0]
            break
        except OSError as e:
            last = e
            try:
                s.close()
            except OSError:
                pass
    if raw is None:
        raise Step("tcp", repr(last))
    t["tcp"] = time.monotonic() - t1
    t2 = time.monotonic()
    try:
        ctx = ssl.create_default_context()
        s = ctx.wrap_socket(raw, server_hostname=host)
    except (OSError, ssl.SSLError) as e:
        raw.close()
        raise Step("tls", repr(e))
    t["tls"] = time.monotonic() - t2
    t3 = time.monotonic()
    try:
        key = base64.b64encode(os.urandom(16)).decode()
        path = u.path + ("?" + u.query if u.query else "")
        s.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nUser-Agent: familiar-relay-probe\r\n{headers}\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            c = s.recv(4096)
            if not c:
                raise ConnectionError("升级前对端关闭")
            head += c
            if len(head) > 16384:
                raise ConnectionError("响应头过大")
    except (OSError, ssl.SSLError) as e:
        s.close()
        raise Step("upgrade", repr(e))
    status = head.split(b" ", 2)[1].decode(errors="replace")
    t["upgrade"] = time.monotonic() - t3
    t["status"] = status
    if status != "101":
        s.close()
        raise Step("upgrade", f"HTTP {status}")
    t["rest"] = head.split(b"\r\n\r\n", 1)[1]
    t["total"] = time.monotonic() - t0
    return s, t


def http_get(url: str, ip: str, bind: str, timeout: float):
    """普通 GET，返回 (状态码, 耗时 dict)。"""
    u = urlsplit(url)
    host, port = u.hostname, u.port or 443
    t = {}
    t0 = time.monotonic()
    try:
        infos = socket.getaddrinfo(ip or host, port, type=socket.SOCK_STREAM)
    except OSError as e:
        raise Step("dns", repr(e))
    t["dns"] = time.monotonic() - t0
    infos.sort(key=lambda i: 0 if i[0] == socket.AF_INET else 1)
    raw, last = None, None
    t1 = time.monotonic()
    for fam, typ, proto, _, addr in infos:
        try:
            s = socket.socket(fam, typ, proto)
            s.settimeout(timeout)
            if bind and fam == socket.AF_INET:
                s.bind((bind, 0))
            s.connect(addr)
            raw = s
            break
        except OSError as e:
            last = e
            s.close()
    if raw is None:
        raise Step("tcp", repr(last))
    t["tcp"] = time.monotonic() - t1
    t2 = time.monotonic()
    try:
        s = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
    except (OSError, ssl.SSLError) as e:
        raw.close()
        raise Step("tls", repr(e))
    t["tls"] = time.monotonic() - t2
    t3 = time.monotonic()
    try:
        path = u.path + ("?" + u.query if u.query else "")
        s.sendall(f"GET {path or '/'} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\nUser-Agent: familiar-relay-probe\r\n\r\n".encode())
        data = b""
        while b"\r\n\r\n" not in data:
            c = s.recv(4096)
            if not c:
                break
            data += c
    except (OSError, ssl.SSLError) as e:
        s.close()
        raise Step("http", repr(e))
    s.close()
    t["http"] = time.monotonic() - t3
    t["total"] = time.monotonic() - t0
    parts = data.split(b" ", 2)
    return (parts[1].decode(errors="replace") if len(parts) > 1 else "-"), t


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else float("nan")


def stats(name, xs):
    if not xs:
        return f"{name}: -"
    return f"{name}: p50 {pct(xs, .5) * 1000:.0f} p90 {pct(xs, .9) * 1000:.0f} max {max(xs) * 1000:.0f} ms"


def host_keepalive(a, token, stop, out):
    """Core 侧长连接：每 --ping 秒发 "ping" 等 "pong"，记掉线 / 最长无回音 / pong 往返。"""
    url = f"{a.relay}/host/{a.host_id}?token={token}"
    rtts, gaps, drops, dials, fails = [], [], [], [], []
    started = time.monotonic()
    out["host_started"] = started
    while not stop.is_set():
        try:
            s, t = dial(url, a.ip, a.bind, a.timeout)
        except Step as e:
            fails.append((round(time.monotonic() - started), e.step, e.err[:80]))
            stop.wait(1)
            continue
        dials.append(t["total"])
        out["connected"] = True
        buf = bytearray(t["rest"])
        s.setblocking(False)
        up = last_rx = time.monotonic()
        next_ping, sent = up, None
        why = ""
        try:
            while not stop.is_set():
                now = time.monotonic()
                if now >= next_ping:
                    s.setblocking(True)
                    s.sendall(ws_frame(0x1, b"ping"))
                    s.setblocking(False)
                    sent, next_ping = now, now + a.ping
                select.select([s], [], [], 0.25)
                try:
                    c = s.recv(65536)
                    if not c:
                        raise ConnectionError("对端关闭")
                    buf += c
                except (ssl.SSLWantReadError, BlockingIOError):
                    pass
                for op, p in parse_frames(buf):
                    t_rx = time.monotonic()
                    gaps.append(t_rx - last_rx)
                    last_rx = t_rx
                    if op == 0x1 and p == b"pong" and sent:
                        rtts.append(t_rx - sent)
                        sent = None
                    elif op == 0x8:
                        raise ConnectionError(f"关闭帧 code={int.from_bytes(p[:2], 'big') if len(p) >= 2 else '-'}")
                    elif op == 0x9:
                        s.setblocking(True)
                        s.sendall(ws_frame(0xA, p))
                        s.setblocking(False)
                if time.monotonic() - last_rx > a.dead:
                    why = f"{a.dead:g}s 没有任何回音"
                    break
        except Exception as e:  # noqa: BLE001
            why = repr(e)[:100]
        try:
            s.close()
        except OSError:
            pass
        if why:
            drops.append((round(time.monotonic() - started), round(time.monotonic() - up), why))
    out.update(rtts=rtts, gaps=gaps, drops=drops, dials=dials, fails=fails, ended=time.monotonic())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--relay", default=os.getenv("RELAY_URL", ""), help="中继 https 地址（必填，或环境变量 RELAY_URL）；不写死任何官方地址")
    ap.add_argument("--host-id", required=True)
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--gap", type=float, default=2.0)
    ap.add_argument("--hold", type=float, default=120, help="Core 侧长连接保持秒数（0 = 不测）；客户端 30 次是在这条长连接在线时做的")
    ap.add_argument("--ping", type=float, default=10)
    ap.add_argument("--dead", type=float, default=25)
    ap.add_argument("--timeout", type=float, default=20)
    ap.add_argument("--ip", default="")
    ap.add_argument("--bind", default="")
    ap.add_argument("--label", default=socket.gethostname())
    ap.add_argument("--no-host", action="store_true")
    a = ap.parse_args()
    a.relay = a.relay.rstrip("/")
    if not a.relay:
        raise SystemExit("缺 --relay（或环境变量 RELAY_URL）")
    token = os.getenv("PROBE_TOKEN", "")
    log = lambda m: print(f"{time.strftime('%H:%M:%S')} [{a.label}] {m}", flush=True)  # noqa: E731
    stop, hout = threading.Event(), {}
    th = None
    if not a.no_host and a.hold > 0:
        if not token:
            raise SystemExit("缺 PROBE_TOKEN（bash ops/relay_token.sh <host_id>）")
        th = threading.Thread(target=host_keepalive, args=(a, token, stop, hout), daemon=True)
        th.start()
        for _ in range(100):
            if hout.get("connected"):
                break
            time.sleep(0.2)
        log(f"Core 侧长连接 {'已连上' if hout.get('connected') else '未连上'}")
    t_begin = time.monotonic()
    ok_h, ok_w, rows = 0, 0, []
    fail_steps = {}
    health_total, ws_total = [], []
    dns_l, tcp_l, tls_l, up_l = [], [], [], []
    ips_seen = set()
    for i in range(a.n):
        row = {}
        try:  # ① health（普通 HTTPS GET，经 Worker 到 DO）
            code, t = http_get(f"{a.relay}/h/{a.host_id}/v1/health", a.ip, a.bind, a.timeout)
            row["health"] = f"{code} {t['total'] * 1000:.0f}ms"
            if code == "200":
                ok_h += 1
            health_total.append(t["total"])
        except Step as e:
            row["health"] = f"FAIL {e.step} {e.err[:60]}"
            fail_steps["health:" + e.step] = fail_steps.get("health:" + e.step, 0) + 1
        try:  # ② 客户端 WS 升级
            s, t = dial(f"{a.relay}/h/{a.host_id}/v1/noise", a.ip, a.bind, a.timeout)
            row["ws"] = f"dns {t['dns'] * 1000:.0f} tcp {t['tcp'] * 1000:.0f} tls {t['tls'] * 1000:.0f} up {t['upgrade'] * 1000:.0f} total {t['total'] * 1000:.0f}ms via {t['peer']}"
            ips_seen.update(t["ips"])
            ok_w += 1
            ws_total.append(t["total"])
            dns_l.append(t["dns"]); tcp_l.append(t["tcp"]); tls_l.append(t["tls"]); up_l.append(t["upgrade"])
            s.close()
        except Step as e:
            row["ws"] = f"FAIL {e.step} {e.err[:80]}"
            fail_steps["ws:" + e.step] = fail_steps.get("ws:" + e.step, 0) + 1
        log(f"#{i + 1:02d} health {row.get('health')} | ws {row.get('ws')}")
        time.sleep(a.gap)
    # 等 hold 时间到
    if th:
        left = a.hold - (time.monotonic() - t_begin)
        if left > 0:
            log(f"客户端 {a.n} 次完成，再等 {left:.0f}s 凑够长连接 {a.hold:g}s")
            time.sleep(left)
        stop.set()
        th.join(10)
    log(f"SUMMARY relay={a.relay} ips={sorted(ips_seen)}")
    log(f"SUMMARY health 成功 {ok_h}/{a.n}；{stats('health 总耗时', health_total)}")
    log(f"SUMMARY ws 升级成功 {ok_w}/{a.n}；{stats('ws 总耗时', ws_total)}；{stats('dns', dns_l)}；{stats('tcp', tcp_l)}；{stats('tls', tls_l)}；{stats('upgrade', up_l)}")
    if fail_steps:
        log(f"SUMMARY 失败分段 {fail_steps}")
    if th:
        r, g = hout.get("rtts", []), hout.get("gaps", [])
        dur = (hout.get("ended", time.monotonic()) - hout.get("host_started", time.monotonic()))
        log(f"SUMMARY Core 长连接 {dur:.0f}s：掉线 {len(hout.get('drops', []))} 次，建连失败 {len(hout.get('fails', []))} 次，pong {len(r)} 个 {stats('rtt', r)}；最长无回音 {max(g or [0]):.1f}s；建连 {stats('dial', hout.get('dials', []))}")
        for d in hout.get("drops", []):
            log(f"SUMMARY   掉线 @{d[0]}s 连了 {d[1]}s：{d[2]}")
        for d in hout.get("fails", []):
            log(f"SUMMARY   建连失败 @{d[0]}s {d[1]} {d[2]}")


if __name__ == "__main__":
    main()
