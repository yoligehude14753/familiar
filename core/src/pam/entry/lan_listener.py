# 局域网地址探测（entry 层，只给 gateway 的动态监听用）：这台机器现在有哪些「别的设备能连上」的私网地址。
# 目的：独立本机核（core_id 是 mac-solo / win-solo）默认只听 127.0.0.1，同 Wi-Fi 的手机只能被迫绕中继；
# 这里探测本机私网出口地址，交给 gateway 动态开 TCPSite（`[gateway] lan_auto = true`），名册随之多一条 kind:"lan"。
# 硬规则（安全约束在 gateway.check_host，这里只负责「候选地址」本身干净）：
#   ① 只留 RFC1918（10/8、172.16/12、192.168/16），且 ip_kind(ip) == "lan"；
#   ② 排除回环、公网 IP、169.254/16 链路本地（自己给自己的临时地址）、100.64/10 tailnet；
#   ③ 排除虚拟网卡（docker0 / veth / br-* / vmnet / utun / tun / tap / awdl / llw …），只认真的 Wi-Fi / 以太网；
#   ④ 默认路由出口地址排第一（UDP connect 只让系统选网卡，不发包），其余按网卡顺序补在后面。
# 绝不产出 0.0.0.0 / ::：通配地址由 gateway.check_host 直接拒绝，这里连候选都不给。
from __future__ import annotations

import ctypes
import ctypes.util
import ipaddress
import logging
import os
import re
import socket
import struct
import importlib
import sys

from ..base.outcome import best_effort
from ..runtime.netpolicy import is_public, unmap
from ..identity.auth import ip_kind

log = logging.getLogger("pam.entry.lan_listener")

LAN_CHECK_S = 15.0  # gateway 里的探测间隔（DSH 之外的热点切换也在一拍内跟上）
PROC_ROUTE = "/proc/net/route"  # Linux 的路由表：给网卡名用（地址靠 ioctl SIOCGIFADDR 取）
SIOCGIFADDR = 0x8915
# RFC1918 只看前缀（不建网段对象：公网 / 私网判断统一走 pam.runtime.netpolicy）
LAN_PREFIXES = ("10.", "192.168.")

# 虚拟 / 隧道网卡：这些地址不是「同一张 Wi-Fi 上的手机能连到」的地址，绑上去只会占端口、写进名册后让手机连不通
VIRTUAL_IFACE = re.compile(r"^(?:(?:lo|gif|stf|awdl|llw|utun|tun|tap|ppp|ipsec|docker|virbr|vmnet|vboxnet|bridge|tailscale|wg)\d*|"
                           r"veth\d*|br-.*|zt.*|tailscale\d*)$")
# UDP connect 的目标只用来让内核按路由表选出口网卡（DATAGRAM connect 不发包）；用 TEST-NET 地址，不怕撞到真实服务
PROBE_TARGETS = (("192.0.2.1", 9), ("203.0.113.1", 9), ("198.51.100.1", 9))



def _ip(value: str | None):
    try:
        addr = ipaddress.ip_address((value or "").strip().strip("[]").split("%")[0])
    except ValueError:
        return None
    return unmap(addr)  # IPv4 映射的 IPv6 解开（与网络策略同一处实现）


def is_lan_address(host: str | None) -> bool:
    """能不能作为局域网监听候选：ip_kind 判 lan，并且真的落在 RFC1918 三段里。
    ip_kind 的 lan 还包含 169.254/16（链路本地）和 IPv6 ULA，这些一律不算——前者是没拿到 DHCP 时的自分配地址，
    后者这一版不做 IPv6 监听，两者写进名册都只会让手机多等一次连接超时。"""
    addr = _ip(host)
    if addr is None or addr.version != 4:
        return False
    text = str(addr)
    if ip_kind(text) != "lan" or is_public(text):
        return False
    if text.startswith(LAN_PREFIXES):
        return True
    if text.startswith("172."):
        try:
            return 16 <= int(text.split(".")[1]) <= 31
        except (IndexError, ValueError):
            return False
    return False


def _fcntl():
    """只有 POSIX 有 fcntl（Windows 走主机名解析）：运行时按需取，模块导入不在 Windows 上炸。"""
    try:
        return importlib.import_module("fcntl")
    except ImportError:  # pragma: no cover - Windows
        return None


def linux_iface_addresses(route_file: str = PROC_ROUTE) -> "list[tuple[str, str]]":
    """Linux 的 (网卡, IPv4)：/proc/net/route 给网卡名，fcntl.ioctl(SIOCGIFADDR) 取地址。
    不起子进程（`ip`/`ifconfig` 依赖 PATH、要管超时、还会在 ratchet 里多记一个 subprocess 文件）；没有 /proc 或没有 fcntl 就返回空。"""
    fcntl = _fcntl()
    if fcntl is None or not os.path.exists(route_file):
        return []
    names: "list[str]" = []
    try:
        with open(route_file, encoding="utf-8") as fh:  # 路由表是纯 ASCII；显式编码，不受 locale 影响
            next(fh, None)
            for line in fh:
                name = line.split(None, 1)[0] if line.strip() else ""
                if name and name not in names:
                    names.append(name)
    except OSError:
        return []
    out: "list[tuple[str, str]]" = []
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    except OSError:
        return []
    try:
        for name in names:
            try:
                packed = struct.pack("256s", name.encode("utf-8")[:15])
                res = fcntl.ioctl(sock.fileno(), SIOCGIFADDR, packed)
            except OSError:  # 网卡已经消失 / 没开 IPv4：跳过这一个
                continue
            out.append((name, socket.inet_ntoa(res[20:24])))
    finally:
        sock.close()
    return out


class _SockaddrIn(ctypes.Structure):
    # BSD / macOS 的 sockaddr 是 sa_len(1) + sa_family(1)，不是 Linux 的 sa_family(2)
    _fields_ = [("sin_len", ctypes.c_ubyte), ("sin_family", ctypes.c_ubyte), ("sin_port", ctypes.c_ushort),
                ("sin_addr", ctypes.c_ubyte * 4), ("sin_zero", ctypes.c_ubyte * 8)]


class _IfAddrs(ctypes.Structure):
    pass


_IfAddrs._fields_ = [("ifa_next", ctypes.POINTER(_IfAddrs)), ("ifa_name", ctypes.c_char_p),
                     ("ifa_flags", ctypes.c_uint), ("ifa_addr", ctypes.POINTER(_SockaddrIn)),
                     ("ifa_netmask", ctypes.c_void_p), ("ifa_dstaddr", ctypes.c_void_p), ("ifa_data", ctypes.c_void_p)]


def posix_iface_addresses() -> "list[tuple[str, str]]":
    """macOS / BSD 的 (网卡, IPv4)：ctypes 调 getifaddrs（Windows 没有这个符号，先按平台挡掉）。
    比 `getaddrinfo(hostname)` 可靠：主机名常只解析到 127.0.0.1，而且拿不到真实网卡名（utun / bridge 就过滤不掉）。"""
    if not sys.platform.startswith(("darwin", "freebsd", "openbsd", "netbsd")):
        return []
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.dylib", use_errno=True)
        getifaddrs = libc.getifaddrs
        freeifaddrs = libc.freeifaddrs
    except (OSError, AttributeError):
        return []
    head = ctypes.POINTER(_IfAddrs)()
    if getifaddrs(ctypes.byref(head)) != 0:
        return []
    out: "list[tuple[str, str]]" = []
    try:
        node = head
        while node:
            ifa = node.contents
            addr = ifa.ifa_addr
            if addr and addr.contents.sin_family == socket.AF_INET:
                raw = bytes(addr.contents.sin_addr)
                if raw != b"\x00\x00\x00\x00":
                    out.append(((ifa.ifa_name or b"").decode("utf-8", "replace"), socket.inet_ntoa(raw)))
            node = ifa.ifa_next
    finally:
        freeifaddrs(head)
    return out


def iface_addresses() -> "list[tuple[str, str]]":
    """本机 (网卡, IPv4) 清单：Linux 读 /proc + ioctl，macOS / BSD 走 getifaddrs；都没有（Windows / 精简容器）才退回主机名解析。"""
    return linux_iface_addresses() or posix_iface_addresses() or _hostname_addresses()


def _hostname_addresses() -> "list[tuple[str, str]]":
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        return []
    out = []
    for info in infos:
        addr = info[4][0]
        if addr and (not out or addr not in [a for _, a in out]):
            out.append((socket.gethostname(), addr))
    return out


def default_route_ip(targets=PROBE_TARGETS, sock_factory=None) -> str:
    """默认路由出口的本机地址（主 Wi-Fi / 以太网的地址）。UDP connect 只让内核选网卡，不发一个包。"""
    make = sock_factory or socket.socket
    for host, port in targets:
        try:
            probe = make(socket.AF_INET, socket.SOCK_DGRAM)
        except OSError:
            return ""
        try:
            probe.connect((host, port))
            addr = probe.getsockname()[0]
        except OSError:
            continue
        finally:
            probe.close()
        if addr and addr != "0.0.0.0":
            return addr
    return ""  # 完全没网（airplane / 没起任何网卡）：没有候选，由 gateway 当作空列表


def candidates(pairs: "list[tuple[str, str]]", route_ip: str = "") -> "list[str]":
    """(网卡, IP) 清单 + 默认路由地址 → 可监听的私网地址：只留 RFC1918、排掉虚拟网卡，默认路由那条排第一，去重保序。
    默认路由地址只在这一份清单里出现才算数：路由走的是 utun（VPN 全域接管）时它不在合格清单里，直接丢掉，别绑到隧道地址上。"""
    eligible = [ip for name, ip in pairs if not VIRTUAL_IFACE.match((name or "").strip()) and is_lan_address(ip)]
    out: list[str] = []
    if route_ip and route_ip in eligible:
        out.append(route_ip)
    for ip in eligible:
        if ip not in out:
            out.append(ip)
    return out


def detect() -> "list[str]":
    """现在应该监听哪些私网地址（gateway 每 LAN_CHECK_S 调一次）。探测本身出错只记一行、按空处理：监听地址少了不影响 127.0.0.1。"""
    with best_effort("局域网地址探测失败时这一拍按没有私网地址处理，不影响 127.0.0.1 那条监听", log):
        return candidates(iface_addresses(), default_route_ip())
    return []
