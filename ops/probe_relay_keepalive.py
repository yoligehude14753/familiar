# 干什么：用一个测试 host_id 以 Core 身份长连中继（/host/<id>），每 PING 秒发文本 "ping"、等中继自动回 "pong"，统计往返、最长无回音和掉线；
#   同时在几台机器上跑，分清中继长连接掉线怪中继 / DO（各处一起掉）还是怪线路（只有国内那台掉）。不碰正式 host_id，不影响线上中继。
# 怎么跑：python3 ops/probe_relay_keepalive.py --token <HMAC> [--host-id smoke...] [--minutes 60] [--ping 15] [--dead 45] [--ip 钉 IP] [--bind 出口 IP]
#   --socks host:port：经 SOCKS5 出口（如 ops/egress_tunnel.sh 的 127.0.0.1:18830）连中继，对比直连。
#   --thin：开 Linux TCP_THIN_LINEAR_TIMEOUTS（低流量连接丢包后按线性而不是指数退避重传），对比同一条线上卡住多久。
#   令牌：bash ops/relay_token.sh <host_id>（要 relay.secret）；只用标准库，可 scp 到任意机器跑。
# 需要：python3 ≥ 3.8。
import argparse
import os
import select
import socket
import ssl
import time
from urllib.parse import urlsplit


def frame(op: int, payload: bytes) -> bytes:  # 客户端帧（带掩码）
    mask = os.urandom(4)
    n = len(payload)
    head = bytes([0x80 | op]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + n.to_bytes(2, "big"))
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


class Conn:
    def __init__(self, url, ip, bind, timeout, thin=False, socks=""):
        u = urlsplit(url)
        t0 = time.monotonic()
        if socks:  # SOCKS5 CONNECT（远端解析域名），无认证
            sh, sp = socks.rsplit(":", 1)
            raw = socket.create_connection((sh, int(sp)), timeout=timeout)
            raw.sendall(b"\x05\x01\x00")
            if raw.recv(2) != b"\x05\x00":
                raise ConnectionError("SOCKS 不接受无认证")
            h = u.hostname.encode()
            raw.sendall(b"\x05\x01\x00\x03" + bytes([len(h)]) + h + (443).to_bytes(2, "big"))
            rep = raw.recv(10)
            if len(rep) < 2 or rep[1] != 0:
                raise ConnectionError(f"SOCKS CONNECT 失败 {rep[:2].hex()}")
        else:
            raw = socket.create_connection((ip or u.hostname, 443), timeout=timeout, source_address=(bind, 0) if bind else None)
        if thin:
            raw.setsockopt(socket.IPPROTO_TCP, getattr(socket, "TCP_THIN_LINEAR_TIMEOUTS", 16), 1)
        self.s = ssl.create_default_context().wrap_socket(raw, server_hostname=u.hostname)
        key = "dGhlIHNhbXBsZSBub25jZQ=="
        self.s.sendall((f"GET {u.path}?{u.query} HTTP/1.1\r\nHost: {u.hostname}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nUser-Agent: familiar-relay-probe\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            c = self.s.recv(4096)
            if not c:
                raise ConnectionError("升级前关闭")
            head += c
        status = head.split(b" ", 2)[1].decode()
        if status != "101":
            raise ConnectionError(f"升级返回 {status}")
        self.buf = head.split(b"\r\n\r\n", 1)[1]
        self.dial_s = time.monotonic() - t0
        self.s.setblocking(False)

    def frames(self):
        """非阻塞读出已到的完整帧 [(op, payload)]；对端关闭抛 ConnectionError。"""
        while True:
            try:
                c = self.s.recv(65536)
            except (ssl.SSLWantReadError, BlockingIOError):
                break
            if not c:
                raise ConnectionError("对端关闭")
            self.buf += c
        out = []
        while len(self.buf) >= 2:
            n, off = self.buf[1] & 0x7F, 2
            if n == 126:
                if len(self.buf) < 4:
                    break
                n, off = int.from_bytes(self.buf[2:4], "big"), 4
            elif n == 127:
                if len(self.buf) < 10:
                    break
                n, off = int.from_bytes(self.buf[2:10], "big"), 10
            if len(self.buf) < off + n:
                break
            out.append((self.buf[0] & 0x0F, self.buf[off:off + n]))
            self.buf = self.buf[off + n:]
        return out

    def send(self, op, payload):
        self.s.setblocking(True)
        try:
            self.s.sendall(frame(op, payload))
        finally:
            self.s.setblocking(False)

    def close(self):
        try:
            self.s.close()
        except OSError:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--relay", default=os.getenv("RELAY_URL") or "https://relay.yoliyoli.uk")  # 独立探针（可 scp 到任意机器，只用标准库）：默认值同配置表 PAM_RELAY_URL，不读 familiar.env
    ap.add_argument("--host-id", default=os.getenv("PROBE_HOST_ID", "smokeprobeaaaaaa"))
    ap.add_argument("--token", default=os.getenv("PROBE_TOKEN", ""))
    ap.add_argument("--minutes", type=float, default=60)
    ap.add_argument("--ping", type=float, default=15)
    ap.add_argument("--dead", type=float, default=45)
    ap.add_argument("--ip", default="")
    ap.add_argument("--bind", default="")
    ap.add_argument("--label", default=socket.gethostname())
    ap.add_argument("--thin", action="store_true")
    ap.add_argument("--socks", default="")
    a = ap.parse_args()
    url = f"{a.relay}/host/{a.host_id}?token={a.token}"
    end = time.monotonic() + a.minutes * 60
    drops, rtts, gaps, dials, dial_fail, outage = [], [], [], [], 0, []
    down_since = None  # 最后一次收到中继消息的时刻（掉线后到重新连上之间算不可用）
    log = lambda m: print(f"{time.strftime('%H:%M:%S')} [{a.label}] {m}", flush=True)  # noqa: E731
    while time.monotonic() < end:
        try:
            c = Conn(url, a.ip, a.bind, 20, a.thin, a.socks)
        except Exception as e:  # noqa: BLE001
            dial_fail += 1
            log(f"连不上：{type(e).__name__} {e}")
            time.sleep(1)
            continue
        dials.append(c.dial_s)
        if down_since is not None:
            outage.append(time.monotonic() - down_since)
            down_since = None
        log(f"已连上（{c.dial_s:.1f}s）")
        up = last_rx = time.monotonic()
        next_ping, sent_at, why = up, None, ""
        try:
            while time.monotonic() < end:
                now = time.monotonic()
                if now >= next_ping:
                    c.send(0x1, b"ping")
                    sent_at, next_ping = now, now + a.ping
                select.select([c.s], [], [], 0.25)
                for op, p in c.frames():
                    t = time.monotonic()
                    gaps.append(t - last_rx)
                    if t - last_rx > 10:
                        log(f"卡了 {t - last_rx:.1f}s 后恢复")
                    last_rx = t
                    if op == 0x1 and p == b"pong" and sent_at:
                        rtts.append(t - sent_at)
                        sent_at = None
                    elif op == 0x8:
                        raise ConnectionError(f"中继关闭 code={int.from_bytes(p[:2], 'big') if len(p) >= 2 else '-'}")
                    elif op == 0x9:
                        c.send(0xA, p)
                if time.monotonic() - last_rx > a.dead:
                    why = f"{a.dead:g}s 没有任何回音"
                    break
        except Exception as e:  # noqa: BLE001
            why = f"{type(e).__name__} {e}"
        c.close()
        if why:
            down_since = last_rx
            drops.append((time.strftime("%H:%M:%S"), round(time.monotonic() - up), why))
            log(f"掉线（连了 {time.monotonic() - up:.0f}s）：{why}")
    rtts.sort()
    pct = lambda q: f"{rtts[min(len(rtts) - 1, int(q * len(rtts)))] * 1000:.0f}" if rtts else "-"  # noqa: E731
    log(f"汇总 {a.minutes:g} 分钟：掉线 {len(drops)} 次，连不上 {dial_fail} 次，pong {len(rtts)} 个 p50 {pct(.5)}ms p99 {pct(.99)}ms max {pct(1)}ms，"
        f"最长无回音 {max(gaps or [0]):.1f}s，>10s 卡顿后恢复 {sum(1 for g in gaps if g > 10)} 次，不可用合计 {sum(outage):.0f}s（每次 {' '.join(f'{x:.0f}' for x in outage) or '-'}s），建连 p50 {sorted(dials)[len(dials) // 2] if dials else 0:.1f}s max {max(dials or [0]):.1f}s")
    for d in drops:
        log(f"  掉线 {d[0]} 连了 {d[1]}s：{d[2]}")


if __name__ == "__main__":
    main()
