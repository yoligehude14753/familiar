# 「是不是公网」只由这一处判（docs/design/runtime-environment.md §7、§9 步 1）：目的地址是公网才算公网，其余一律不是。
# 出口私网判断只有这一份（M29 转正、M60 删掉各处旧判断与对照）：egress.is_local、model_sources.is_paid、bg_guard._lan、lan_guard.literal_local 都直接调 is_public。
# browser/egress_relay.py 是沙箱里独立跑的脚本（不能 import pam），自带一份名单，靠 test_runtime_netpolicy 的用例对照两份一致。
#
# 规则（W1～W3）：
# - IP 字面量：先把 IPv4 映射的 IPv6 解开再判；回环、链路本地、共享地址空间（tailnet 那一段）、私网、多播、保留 / 文档网段、未指定地址都不是公网。
#   标准库的 is_global 把多播当成全局，所以要再单独排除多播（旧代码里有的地方写了、有的地方漏了）。
# - 名字：没有点的单段名、localhost 和本机 / 内网常见后缀（LOCAL_SUFFIXES）不是公网；其余名字「按名字看不出非公网」，要连接前解析、对解析结果再判（public_target）。
# - 解析结果里有一个不是公网就整个拒绝；解析不出来 / 超时 / 空地址集 / 全是不可解析的字符串一律拒绝（**默认 fail-closed**，C5-10）。
#   旧的默认放行等于「DNS 挂掉或被投毒就白名单失效」，也等于空集全称量词放行；要临时放行必须显式写 on_resolve_fail="allow"。
# 不并入的判断（目的相反或不是出站拦截）：auth.ip_kind（给来源分信任等级）、engines.LAN_NETS（在局域网里主动找推理引擎）、gateway._local_ip（Host 头信任）——见 core/tests/test_runtime_netpolicy.py 的清单。
# 钉住（C5-09）：校验和连接不能各解析一次 DNS（中间那一下就是重绑窗口）。pin_url() 把「校验通过的地址 + 名字 + 端口」
# 一次定下来交给连接层：连接层只连那个地址，Host 头与 TLS SNI 仍用名字。本文件只算这份东西，不建立连接（运输层在 runtime/pinned_http.py）。
# 硬约束：绝不创建 / 路由 / 使用被禁止的那个网段（docs/design/decisions-log.md #34）：本文件只判断地址，不创建任何网络对象。
from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from typing import Awaitable, Callable
from urllib.parse import urlsplit

# 本机 / 内网常见名字后缀；与 browser/egress_relay.LOCAL_SUFFIXES 同一份内容（那个文件要当独立脚本在沙箱里跑，不能互相导入，测试里对照两份一致）
LOCAL_SUFFIXES = (".localhost", ".local", ".lan", ".internal", ".home.arpa", ".ts.net", ".intranet", ".corp")

IP = ipaddress.IPv4Address | ipaddress.IPv6Address
Resolver = Callable[[str], Awaitable[list[str]]]

# 「本机 / 内网 / 链路本地 / 保留 / 多播」这一段：只排这些，其余（包括本机 DNS 给被墙域名回的假公网地址，如 2001::1、
# 198.18.0.0/15 的 fake-ip）放行。网页抓取用的是这一口径（ip_not_local）：它没有凭据、失败还有出口代理兜底，
# 而国内 DNS 对打不开的站点常回这类假地址，按 is_public 一刀切会把能连的站点也判死（browser/egress_relay 的文件头写了同样的理由）。
# 与 browser/egress_relay.INTERNAL 是同一份内容：那个文件要在沙箱里当独立脚本跑、import 不到 pam，一致性由 test_runtime_netpolicy 的用例守。
LOCAL_NETS = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16", "224.0.0.0/3",
    "::/128", "::1/128", "fc00::/7", "fe80::/10", "ff00::/8"))


def unmap(ip: IP) -> IP:
    """IPv4 映射的 IPv6 地址（::ffff:a.b.c.d）解开成 IPv4：映射的内网也要拒。"""
    return ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped else ip


def ip_public(ip: IP) -> bool:
    ip = unmap(ip)
    return bool(ip.is_global and not ip.is_multicast)


def _literal(host: str) -> IP | None:
    h = host.strip().strip("[]").split("%", 1)[0]
    try:
        return ipaddress.ip_address(h)
    except ValueError:
        return None


def _name(host: str) -> str:
    h = host.strip().rstrip(".").lower()
    return h[1:-1] if h.startswith("[") and h.endswith("]") else h


def ip_not_local(ip: IP) -> bool:
    """只排本机 / 内网 / 链路本地 / 保留 / 多播（LOCAL_NETS），其余地址放行：网页抓取（试连、无凭据、有代理兜底）用的口径。
    比 ip_public 宽：本机 DNS 回的假公网地址（被墙站点的 2001::1、198.18/15 之类）在这里算可连。"""
    ip = unmap(ip)
    return not any(ip.version == n.version and ip in n for n in LOCAL_NETS)


def local_name(name: str) -> bool:
    """按名字就能定的本机 / 内网名。"""
    return not name or "." not in name or name == "localhost" or name.endswith(LOCAL_SUFFIXES)


def is_public(host: str | IP) -> bool:
    """host 是 IP 字面量：按地址判。是名字：只看名字（本机 / 内网名 → False，其余 True=「按名字看不出非公网」）；要连接就用 public_target() 再对解析结果判。"""
    if not isinstance(host, str):
        return ip_public(host)
    ip = _literal(host)
    if ip is not None:
        return ip_public(ip)
    return not local_name(_name(host))


async def _resolve(host: str, timeout: float) -> list[str]:
    infos = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM), timeout)
    return [i[4][0].split("%", 1)[0] for i in infos]


async def resolve_public(host: str, *, resolver: "Resolver | None" = None, timeout: float = 3.0,
                        on_resolve_fail: str = "deny", addr_ok: Callable[[IP], bool] = ip_public) -> tuple[bool, str, list[str]]:
    """(放行, 原因, 校验通过的地址)：IP 字面量按地址；名字先看名字，再解析、对每个解析结果再判，有一个不是公网就拒绝（W3）。
    **fail-closed**：解析不出来 / 超时 / 返回空集 / 全是无法解析的字符串都算拒绝（on_resolve_fail 默认 "deny"，只能显式要 "allow"）。
    返回的地址就是校验通过的那一组：连接层应当**钉住这些地址**再去连（消除「校验一次、连接时再解析一次」的窗口，C5-09）——
    调用方要保证连的就是这一组，而不是重新按名字解析。resolver / addr_ok 供测试注入（生产不传：默认 resolver=None 走真 DNS、addr_ok=ip_public）。"""
    name = _name(host)
    ip = _literal(name)
    if ip is not None:
        return (True, "", [str(ip)]) if addr_ok(ip) else (False, f"{name} 不是公网地址", [])
    if local_name(name):
        return False, f"{name or '空主机名'} 是本机 / 内网名字", []
    try:
        addrs = list(await (asyncio.wait_for(resolver(name), timeout) if resolver else _resolve(name, timeout)))
    except (OSError, asyncio.TimeoutError):
        why = f"{name} 解析不出来"
        return (False, why, []) if on_resolve_fail != "allow" else (True, why, [])
    got: list[str] = []
    for a in addrs:
        try:
            addr = ipaddress.ip_address(str(a))
        except ValueError:
            return False, f"{name} 的解析结果里有无法解析的地址 {a!r}", []  # 无效地址 = 这次解析不可信，整次拒
        if not addr_ok(addr):
            return False, f"{name} 解析到非公网地址 {a}", []
        got.append(str(addr))
    if not got:  # 空解析 / 全是不可解析的字符串：没有一个是校验通过的公网地址 → 拒
        return False, f"{name} 没有解析出可用的公网地址", []
    return True, "", got


async def public_target(host: str, *, resolver: "Resolver | None" = None, timeout: float = 3.0,
                        on_resolve_fail: str = "deny") -> tuple[bool, str]:
    """(放行, 原因)：resolve_public 的两元组版（老的调用方继续用这个）。默认 fail-closed，见上。"""
    ok, why, _ = await resolve_public(host, resolver=resolver, timeout=timeout, on_resolve_fail=on_resolve_fail)
    return ok, why


# ---------- 钉住：一次校验 → 连接层只用这一个地址（C5-09） ----------
DEFAULT_PORTS = {"http": 80, "https": 443}


class PinRefused(ValueError):
    """这个 URL 不能钉住：不是 http/https、没有主机名、端口不合法、目标是本机 / 内网 / 解析不出来。
    调用方据此拒绝对外请求（fail-closed）；本异常**不是** httpx / httpcore 的传输层错误，别混进那些分支。"""


@dataclass(frozen=True, slots=True)
class Pin:
    """一次出网站点解析校验后钉住的目标：ip 是 TCP 要连的地址，host / port / scheme 决定 Host 头与 TLS SNI。
    host / port 保持 URL 里的名字与端口（**不是** ip）：证书校验、SNI、HTTP 虚拟主机都按名字走，只有 TCP 目标被换成 ip。"""
    ip: str  # 校验通过的地址（IPv4 / IPv6 都是一个字符串）；IPv6 不带方括号
    host: str  # URL 里的主机名（IPv6 字面量时是 ::1 这种不带括号的形态），同时就是 SNI
    port: int
    scheme: str  # http / https

    @property
    def sni(self) -> str:
        """TLS 的 server_hostname：永远是名字（或 IP 字面量本身），绝不是被钉住的另一个地址。"""
        return self.host

    @property
    def host_header(self) -> str:
        """Host 头：IPv6 要加方括号；非默认端口要带端口（和 httpx 自己按 URL 生成的一致）。"""
        h = f"[{self.host}]" if ":" in self.host else self.host
        return h if self.port == DEFAULT_PORTS.get(self.scheme) else f"{h}:{self.port}"

    def same_as(self, ip: str) -> bool:
        """连上的对端是不是钉住的那个地址（IPv4 映射的 IPv6 也算）。"""
        try:
            got, want = ipaddress.ip_address(str(ip).strip("[]").split("%", 1)[0]), ipaddress.ip_address(self.ip)
        except ValueError:
            return False
        return unmap(got) == unmap(want)


async def pin_url(url: str, *, resolver: "Resolver | None" = None, timeout: float = 3.0,
                  on_resolve_fail: str = "deny", addr_ok: Callable[[IP], bool] = ip_public) -> "Pin | None":
    """URL → (ip, host_header, sni) 的钉住目标：`Pin.ip` 拿去建连，`Pin.host_header` 是 Host，`Pin.sni` 是 TLS SNI。
    校验就一次（resolve_public）：名字在这里解析、对结果逐个判；**之后连接层不许再按名字解析**，否则等于把 C5-09 的窗口又开回来。
    拒绝时抛 PinRefused（带原因，fail-closed）；只有 on_resolve_fail="allow" 且解析不出来时返回 None——那是「本机解析不出来、
    交给出口代理去解析」的情形，没有可钉的地址，调用方必须明确按「经代理」处理，不能当成直连放行。"""
    try:
        u = urlsplit(url)
        scheme = (u.scheme or "").lower()
        host = u.hostname or ""
        port = u.port
    except ValueError as e:  # 端口写成非数字等
        raise PinRefused(f"{url!r} 不是能解析的 URL：{e}") from None
    if scheme not in DEFAULT_PORTS:
        raise PinRefused(f"{url!r} 不是 http / https 目标")
    if not host:
        raise PinRefused(f"{url!r} 没有主机名")
    port = port or DEFAULT_PORTS[scheme]
    ok, why, addrs = await resolve_public(host, resolver=resolver, timeout=timeout, on_resolve_fail=on_resolve_fail, addr_ok=addr_ok)
    if not ok:
        raise PinRefused(why)
    if not addrs:  # 只有 on_resolve_fail="allow" 且解析不出来会走到这里
        return None
    return Pin(ip=addrs[0], host=host, port=port, scheme=scheme)
