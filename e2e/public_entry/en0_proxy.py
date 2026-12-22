# 本机测公网入口用的 HTTP CONNECT 代理：出站连接固定走 en0，不经 Clash TUN（Clash 会把 edge1 的域名解析成 198.18.x 假地址、TLS 被重置）。
# 只给测试用：Android 模拟器 `adb shell settings put global http_proxy 10.0.2.2:<port>`，测完 `settings put global http_proxy :0`。
# 域名解析：先用 HOSTS 里写死的真实地址（familiar / relay 是 Cloudflare 任播、edge1 是 sslip 地址本身），其他走 DoH 1.1.1.1（同样绑 en0）。
# 跑：python3 e2e/public_entry/en0_proxy.py [--port 18899] [--iface en0]；不改 Clash、不改系统代理。
import argparse, asyncio, json, re, socket, ssl, subprocess

HOSTS = {"familiar.yoliyoli.uk": "104.21.61.190", "relay.yoliyoli.uk": "104.21.61.190"}
SSLIP = re.compile(r"(?:^|\.)(\d{1,3})-(\d{1,3})-(\d{1,3})-(\d{1,3})\.sslip\.io$")


def iface_ip(name: str) -> str:
    out = subprocess.run(["ipconfig", "getifaddr", name], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip()
    if not out:
        raise SystemExit(f"{name} 没有 IPv4 地址")
    return out


IP_BOUND_IF = 25  # macOS <netinet/in.h>：出站固定走这块网卡（同 curl --interface），只绑源地址时路由仍可能选 utun


async def dial(ip: str, port: int, ifindex: int):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.IPPROTO_IP, IP_BOUND_IF, ifindex)
    s.setblocking(False)
    await asyncio.get_running_loop().sock_connect(s, (ip, port))
    return s


async def resolve(host: str, src: int) -> str:
    if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", host):
        return host
    if m := SSLIP.search(host):
        return ".".join(m.groups())
    if host in HOSTS:
        return HOSTS[host]
    ctx = ssl.create_default_context()
    r, w = await asyncio.open_connection(ssl=ctx, server_hostname="cloudflare-dns.com", sock=await asyncio.wait_for(dial("1.1.1.1", 443, src), 10))
    w.write(f"GET /dns-query?name={host}&type=A HTTP/1.1\r\nHost: cloudflare-dns.com\r\nAccept: application/dns-json\r\nConnection: close\r\n\r\n".encode())
    body = (await r.read()).split(b"\r\n\r\n", 1)[1]
    w.close()
    ans = [a["data"] for a in json.loads(body).get("Answer", []) if a.get("type") == 1]
    if not ans:
        raise OSError(f"DoH 没解析出 {host}")
    return ans[0]


async def pipe(r, w):
    try:
        while d := await r.read(65536):
            w.write(d)
            await w.drain()
    except Exception:
        pass
    finally:
        w.close()


async def handle(cr, cw, src):
    try:
        head = await cr.readuntil(b"\r\n\r\n")
        line = head.split(b"\r\n", 1)[0].decode()
        method, target, _ = line.split(" ", 2)
        if method != "CONNECT":
            cw.write(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
            return cw.close()
        host, port = target.rsplit(":", 1)
        ip = await resolve(host, src)
        ur, uw = await asyncio.open_connection(sock=await asyncio.wait_for(dial(ip, int(port), src), 15))
        print(f"CONNECT {host}:{port} → {ip}", flush=True)
        cw.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await cw.drain()
        await asyncio.gather(pipe(cr, uw), pipe(ur, cw))
    except Exception as e:
        print("代理出错：", repr(e), flush=True)
        try:
            cw.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            cw.close()
        except Exception:
            pass


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18899)
    ap.add_argument("--iface", default="en0")
    a = ap.parse_args()
    iface_ip(a.iface)  # 没地址就退出
    idx = socket.if_nametoindex(a.iface)
    srv = await asyncio.start_server(lambda r, w: handle(r, w, idx), "0.0.0.0", a.port)
    print(f"en0 代理 0.0.0.0:{a.port}，出站固定走 {a.iface}（index {idx}）", flush=True)
    async with srv:
        await srv.serve_forever()


asyncio.run(main())
