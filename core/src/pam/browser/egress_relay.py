# 云浏览器走出口代理（[browser] via_egress = true）：沙箱（bwrap --unshare-net + slirp4netns --disable-host-loopback）里够不到宿主 127.0.0.1 上的代理，
# 也不该直接够到——出口机那一侧的内网 / 回环同样要挡。所以分两段：
# - 宿主：ProxyGate 在 unix socket 上当 SOCKS5 服务端，逐个 CONNECT 查目标（IP 字面量必须是公网地址；域名不能是 localhost / .local 等，
#   本机解析出的地址里有内网 / 回环就拒），放行的再经 [llm] egress_proxy（socks5/socks5h/http）连出去；
# - 沙箱里：netns_forward 在沙箱自己的 127.0.0.1:NETNS_PORT 收 Chromium 的连接，原样转到那个 unix socket（bwrap 绑了整个 /，路径两边一样）。
# 残余风险：域名在本机解析是公网、在出口机那边解析成内网（分裂 DNS）挡不住。
# 只依赖标准库：netns_forward 由 runtime._BWRAP_INNER 以 `python -P egress_relay.py <sock> <port>` 在沙箱里启动（-P：不把本目录的 http.py 等放上 sys.path）。
from __future__ import annotations

import asyncio
import base64
import ipaddress
import logging
import os
import socket
import struct
from urllib.parse import unquote, urlsplit

log = logging.getLogger("pam.browser")

NETNS_PORT = 1080
LOCAL_SUFFIXES = (".localhost", ".local", ".lan", ".internal", ".home.arpa", ".ts.net", ".intranet", ".corp")
# 国内站点不绕出口代理（Chromium --proxy-bypass-list）；egress.DOMESTIC 和 [llm] egress_direct 另外追加
BYPASS = ("cn", "baidu.com", "qq.com", "taobao.com", "tmall.com", "jd.com", "bilibili.com", "zhihu.com", "weibo.com", "douyin.com",
          "xiaohongshu.com", "163.com", "126.com", "alipay.com", "aliyun.com", "alicdn.com", "mi.com", "csdn.net", "douban.com",
          "meituan.com", "ctrip.com", "pinduoduo.com", "bdstatic.com", "gtimg.com", "qpic.cn", "sohu.com", "ifeng.com", "toutiao.com")


def bypass_list(extra=()) -> str:
    sufs = dict.fromkeys(s.lower().strip().lstrip(".*") for s in (*BYPASS, *extra) if s and s.strip())
    return ";".join(r for s in sufs if s for r in ((f"*.{s}",) if "." not in s else (s, f"*.{s}")))


# 本机解析结果里出现这些才拒：国内 DNS 对被墙域名会回 2001::1、随机公网 IP 之类的假地址，不能按 is_global 一刀切
INTERNAL = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16", "224.0.0.0/3",
    "::/128", "::1/128", "fc00::/7", "fe80::/10", "ff00::/8"))


def _unmap(ip):
    return ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped else ip


def _ip_ok(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    ip = _unmap(ip)
    return ip.is_global and not ip.is_multicast


def _internal(ip) -> bool:
    ip = _unmap(ip)
    return any(ip.version == n.version and ip in n for n in INTERNAL)


async def target_allowed(host: str, resolve_timeout: float = 3.0, resolve_fail_ok: bool = True) -> tuple[bool, str]:
    """(放行, 原因)。IP 字面量要是公网；域名先看名字，再看本机解析结果里有没有内网 / 本机地址；
    本机解析不出来放行（出口机那边解析，被墙的域名本机常常解析不对）；resolve_fail_ok=False（直连、没有出口代理替它解析时）改为拒绝。
    本文件会被 bwrap 当脚本跑（netns_forward），不能 import pam：这份名单自成一份，与 runtime.netpolicy 的对照由测试守着。"""
    h = host.strip().rstrip(".").lower()
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        ip = None
    if ip is not None:
        return (True, "") if _ip_ok(ip) else (False, f"{h} 不是公网地址")
    if not h or "." not in h or h == "localhost" or h.endswith(LOCAL_SUFFIXES):
        return False, f"{h or '空主机名'} 是本机 / 内网名字"
    try:
        infos = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(h, None, type=socket.SOCK_STREAM), resolve_timeout)
    except (OSError, asyncio.TimeoutError):
        return (True, "") if resolve_fail_ok else (False, f"{h} 解析不出来")
    for info in infos:
        try:
            a = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        except ValueError:
            continue
        if _internal(a):
            return False, f"{h} 解析到内网 / 本机地址 {a}"
    return True, ""


async def _read_target(r: asyncio.StreamReader) -> tuple[int, bytes, str, int]:
    """读 SOCKS5 请求（版本 + 方法协商已完成）：返回 (cmd, 原始地址段, 主机, 端口)。"""
    ver, cmd, _, atyp = await r.readexactly(4)
    if ver != 5:
        raise ValueError("不是 SOCKS5")
    if atyp == 1:
        raw = await r.readexactly(4)
        host = socket.inet_ntop(socket.AF_INET, raw)
    elif atyp == 4:
        raw = await r.readexactly(16)
        host = socket.inet_ntop(socket.AF_INET6, raw)
    elif atyp == 3:
        n = (await r.readexactly(1))[0]
        name = await r.readexactly(n)
        raw, host = bytes([n]) + name, name.decode("ascii", "replace")  # Chromium 发的是 punycode
    else:
        raise ValueError(f"未知地址类型 {atyp}")
    port_b = await r.readexactly(2)
    return cmd, bytes([atyp]) + raw + port_b, host, struct.unpack("!H", port_b)[0]


def _reply(code: int) -> bytes:
    return bytes([5, code, 0, 1, 0, 0, 0, 0, 0, 0])


async def _pipe(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    try:
        while data := await r.read(65536):
            w.write(data)
            await w.drain()
    except (ConnectionError, asyncio.IncompleteReadError, OSError):
        pass
    finally:
        try:
            w.close()
        except Exception:  # noqa: BLE001
            pass


class ProxyGate:
    """宿主侧 SOCKS5 闸门：unix socket 进，查目标，经上游出口代理出去。"""

    def __init__(self, path: str, upstream: str, connect_timeout: float = 20.0):
        p = urlsplit(upstream)
        if p.scheme not in ("socks5", "socks5h", "http") or not p.hostname or not p.port:
            raise ValueError(f"云浏览器出口代理只支持 socks5:// socks5h:// http://，收到 {p.scheme or upstream!r}")
        self.path, self.scheme, self.host, self.port = path, p.scheme, p.hostname, p.port
        self.user, self.password = unquote(p.username or ""), unquote(p.password or "")
        self.connect_timeout = connect_timeout
        self.server: asyncio.AbstractServer | None = None

    @classmethod
    async def start(cls, path: str, upstream: str) -> "ProxyGate":
        g = cls(path, upstream)
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        g.server = await asyncio.start_unix_server(g._handle, path=path)
        os.chmod(path, 0o600)
        return g

    async def close(self) -> None:
        if self.server:
            self.server.close()
            try:
                await asyncio.wait_for(self.server.wait_closed(), 5)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                pass
            self.server = None
        try:
            os.unlink(self.path)
        except OSError:
            pass

    async def _upstream(self, addr: bytes, host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, bytes]:
        ur, uw = await asyncio.open_connection(self.host, self.port)
        try:
            if self.scheme == "http":
                hp = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
                auth = f"Proxy-Authorization: Basic {base64.b64encode(f'{self.user}:{self.password}'.encode()).decode()}\r\n" if self.user else ""
                uw.write(f"CONNECT {hp} HTTP/1.1\r\nHost: {hp}\r\n{auth}\r\n".encode())
                await uw.drain()
                head = await ur.readuntil(b"\r\n\r\n")
                first = head.split(b"\r\n", 1)[0]
                if first.split(b" ", 2)[1:2] != [b"200"]:
                    raise ConnectionError("上游 CONNECT " + first.decode("latin-1"))
                return ur, uw, _reply(0)
            uw.write(b"\x05\x02\x00\x02" if self.user else b"\x05\x01\x00")
            await uw.drain()
            ver, method = await ur.readexactly(2)
            if method == 2:
                u, pw = self.user.encode(), self.password.encode()
                uw.write(bytes([1, len(u)]) + u + bytes([len(pw)]) + pw)
                await uw.drain()
                if (await ur.readexactly(2))[1] != 0:
                    raise ConnectionError("上游 SOCKS5 认证失败")
            elif method != 0:
                raise ConnectionError(f"上游 SOCKS5 不接受认证方式（{method}）")
            uw.write(b"\x05\x01\x00" + addr)
            await uw.drain()
            head = await ur.readexactly(4)
            atyp = head[3]
            await ur.readexactly(4 + 2 if atyp == 1 else 16 + 2 if atyp == 4 else (await ur.readexactly(1))[0] + 2)
            if head[1] != 0:
                raise ConnectionError(f"上游 SOCKS5 拒绝（{head[1]}）")
            return ur, uw, _reply(0)
        except BaseException:
            uw.close()
            raise

    async def _handle(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            ver, n = await r.readexactly(2)
            methods = await r.readexactly(n)
            if ver != 5 or 0 not in methods:
                w.write(b"\x05\xff")
                return
            w.write(b"\x05\x00")
            cmd, addr, host, port = await _read_target(r)
            if cmd != 1:
                w.write(_reply(7))
                return
            ok, why = await target_allowed(host)
            if not ok:
                log.info("云浏览器出口代理拒绝 %s:%s（%s）", host, port, why)
                w.write(_reply(2))
                return
            try:
                ur, uw, rep = await asyncio.wait_for(self._upstream(addr, host, port), self.connect_timeout)
            except (OSError, ConnectionError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as e:
                log.info("云浏览器出口代理连 %s:%s 失败：%s: %s", host, port, type(e).__name__, e)
                w.write(_reply(1))
                return
            w.write(rep)
            await w.drain()
            await asyncio.gather(_pipe(r, uw), _pipe(ur, w))
        except (asyncio.IncompleteReadError, ConnectionError, ValueError, OSError):
            pass
        finally:
            try:
                w.close()
            except Exception:  # noqa: BLE001
                pass


async def _forward(sock_path: str, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    try:
        ur, uw = await asyncio.open_unix_connection(sock_path)
    except OSError:
        w.close()
        return
    await asyncio.gather(_pipe(r, uw), _pipe(ur, w))


async def _netns_main(sock_path: str, port: int) -> None:
    parent = os.getppid()
    server = await asyncio.start_server(lambda r, w: _forward(sock_path, r, w), "127.0.0.1", port)
    async with server:
        while os.getppid() == parent:  # 父进程（exec 成 Chromium 的那个 sh）没了就退，不留在沙箱 netns 里
            await asyncio.sleep(1)


def netns_forward(sock_path: str, port: int = NETNS_PORT) -> int:
    try:
        asyncio.run(_netns_main(sock_path, port))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(netns_forward(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else NETNS_PORT))
