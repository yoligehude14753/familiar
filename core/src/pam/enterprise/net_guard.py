# 监听地址硬校验（WP-09 / 契约 D）：管理面只许落在回环与 Tailnet 上。
# 允许：127.0.0.0/8（含 127.0.0.1）、::1、100.64.0.0/10、fd7a:115c:a1e0::/48；其余一律拒绝。
# 拒绝的写法（0.0.0.0、::、任意公网地址）不是「警告」而是「拒绝启动」：抛 SystemExit(78)，
# 78 是 sysexits.h 的 EX_CONFIG —— 配置不对，进程不该起。
#
# 本模块纯计算：不读文件、不开 socket、不注册方法。import 它没有任何副作用。
from __future__ import annotations

import ipaddress
import sys
from typing import Union

# sysexits.h 的 EX_CONFIG：配置错，起不来。
EXIT_REFUSED_BIND = 78

TAILNET_V4 = ipaddress.ip_network("100.64.0.0/10")
TAILNET_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
# 名字叫 localhost 的只解析到回环，按回环处理。
LOOPBACK_NAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost"})

Address = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]


def _clean(host: object) -> str:
    """去掉方括号（[::1]）、空白、IPv6 的 %zone 后缀，统一小写。非字符串按空串处理。"""
    if not isinstance(host, str):
        return ""
    text = host.strip().strip("[]").strip()
    if "%" in text:
        text = text.split("%", 1)[0]
    return text.lower()


def _parse(host: object) -> Address | None:
    text = _clean(host)
    if not text:
        return None
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def is_loopback(host: object) -> bool:
    text = _clean(host)
    if text in LOOPBACK_NAMES:
        return True
    parsed = _parse(text)
    return bool(parsed is not None and parsed.is_loopback)


def is_tailnet(host: object) -> bool:
    parsed = _parse(host)
    if parsed is None:
        return False
    network = TAILNET_V4 if parsed.version == 4 else TAILNET_V6
    return parsed in network


def is_bind_allowed(host: object) -> bool:
    """这个地址能不能当管理面监听地址。"""
    if is_loopback(host) or is_tailnet(host):
        return True
    return False


def bind_rejection_reason(host: object) -> str | None:
    """为什么不让绑。允许时返回 None（调用方据此决定要不要拒绝启动）。"""
    if is_bind_allowed(host):
        return None
    text = _clean(host)
    if not text:
        return "没给监听地址"
    parsed = _parse(text)
    if parsed is None:
        return f"{text!r} 不是 IP 地址（只接受 127.0.0.1、::1 或 Tailnet 段内的地址）"
    if parsed.is_unspecified:
        return f"{text} 会监听所有网卡，管理面只许绑回环或 Tailnet 地址"
    if parsed.is_multicast:
        return f"{text} 是组播地址"
    return f"{text} 不在允许的网段（127.0.0.0/8、::1、100.64.0.0/10、fd7a:115c:a1e0::/48）"


def assert_bind_allowed(host: object) -> None:
    """校验监听地址；不合法就 SystemExit(78)，进程当场起不来。

    用 print 写 stderr：这行是给运维读的命令行输出，不是界面文案。
    """
    reason = bind_rejection_reason(host)
    if reason is None:
        return
    print(f"familiar-admin 拒绝启动：{reason}（exit {EXIT_REFUSED_BIND}）", file=sys.stderr)
    raise SystemExit(EXIT_REFUSED_BIND)
