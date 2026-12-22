# 局域网地址探测（entry/lan_listener.py）与网关动态监听（gateway.LanSites）：
# 只留 RFC1918、排除回环 / 公网 / 169.254 / 100.64 / 虚拟网卡；默认路由那条排第一；地址出现 / 消失时 TCPSite 跟着启停，
# app.lan_hosts 与 network.updated 事件同步更新。全程不碰真实网卡：探测函数与命令输出都是注入的。
import asyncio
import socket
import types

import pytest
from aiohttp import web

from pam.entry import lan_listener as L
from pam.entry.gateway import LanSites, check_host


# ---------- 过滤规则：只留 RFC1918 ----------
@pytest.mark.parametrize("ip", ["192.168.1.5", "10.1.2.3", "172.16.0.9", "172.31.255.254", "10.255.255.254"])
def test_rfc1918_addresses_are_candidates(ip):
    assert L.is_lan_address(ip) is True


@pytest.mark.parametrize("ip", [
    "127.0.0.1", "::1", "0.0.0.0", "::",          # 回环与通配
    "8.8.8.8", "203.0.113.9", "198.18.0.1",       # 公网 / 文档网段 / 保留段
    "169.254.3.4", "169.254.0.1",                 # 链路本地（没拿到 DHCP 时的自分配地址）
    "100.101.102.103", "100.64.0.1",              # 100.64/10 tailnet / CGNAT
    "fd00::1", "fe80::1",                         # IPv6 ULA / 链路本地（这一版不监听 IPv6 私网）
    "172.32.0.1", "172.15.255.255",               # RFC1918 边界之外
    "", "nas.home", "not-an-ip", None,
])
def test_everything_else_is_rejected(ip):
    assert L.is_lan_address(ip) is False


def test_wildcard_addresses_never_come_out_of_detection():
    """0.0.0.0 / :: 连候选都进不来；check_host 还有第二道（网关拒绝通配地址那条约束没动）。"""
    assert L.candidates([("en0", "0.0.0.0"), ("en0", "::"), ("en0", "127.0.0.1")], "0.0.0.0") == []
    for wildcard in ("0.0.0.0", "::"):
        with pytest.raises(ValueError):
            check_host(wildcard)


# ---------- 网卡清单：Linux 走 /proc/net/route + ioctl，别的系统走主机名 ----------
ROUTE = """\
Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT
eth0\t00000000\t0101A8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0
eth0\t0001A8C0\t00000000\t0001\t0\t0\t100\t00FFFFFF\t0\t0\t0
"""


def test_linux_iface_addresses_without_proc(tmp_path):
    """没有 /proc（macOS / Windows）就不走 ioctl，交给主机名解析那条路；返回空而不是抛。"""
    assert L.linux_iface_addresses(str(tmp_path / "nope")) == []


def test_linux_iface_addresses_reads_route_names_and_ioctl(tmp_path, monkeypatch):
    r = tmp_path / "route"
    r.write_text(ROUTE, encoding="utf-8")
    calls = []

    class FakeFcntl:
        @staticmethod
        def ioctl(fd, req, arg):
            calls.append(arg)
            return arg[:20] + bytes([192, 168, 1, 23]) + arg[24:]

    class FakeSock:
        def fileno(self):
            return 3

        def close(self):
            pass

    import socket as _socket
    real_socket = _socket.socket

    def fake_socket(*args, **kwargs):
        return FakeSock()

    monkeypatch.setattr(L, "_fcntl", lambda: FakeFcntl)
    monkeypatch.setattr(_socket, "socket", fake_socket)
    assert L.linux_iface_addresses(str(r)) == [("eth0", "192.168.1.23")]
    assert calls and calls[0][:4] == b"eth0"
    monkeypatch.setattr(_socket, "socket", real_socket)


def test_candidates_drop_virtual_interfaces_and_keep_route_ip_first():
    """docker0 / veth / utun / bridge 这些地址不是「同一张 Wi-Fi 上的手机能连到」的地址：不进候选。
    默认路由出口地址排第一，其余按网卡顺序补在后面，去重保序。"""
    pairs = [("lo", "127.0.0.1"), ("eth0", "192.168.1.23"), ("docker0", "172.17.0.1"), ("wg0", "10.7.0.2"),
             ("lo0", "127.0.0.1"), ("en0", "192.168.1.5"), ("utun3", "10.8.0.6"), ("bridge100", "192.168.64.1")]
    out = L.candidates(pairs, route_ip="192.168.1.5")
    assert out == ["192.168.1.5", "192.168.1.23"], out
    assert "172.17.0.1" not in out and "10.8.0.6" not in out and "192.168.64.1" not in out and "127.0.0.1" not in out


def test_candidates_ignore_route_ip_outside_the_eligible_list():
    """默认路由走 utun（VPN 全域接管）时，出口地址不在合格清单里：直接丢掉，不绑隧道地址、也不凭它排序。"""
    pairs = [("utun3", "10.8.0.6"), ("en0", "192.168.1.5")]
    assert L.candidates(pairs, route_ip="10.8.0.6") == ["192.168.1.5"]


def test_candidates_dedupe_and_empty():
    assert L.candidates([("en0", "192.168.1.5"), ("en1", "192.168.1.5")], "192.168.1.5") == ["192.168.1.5"]
    assert L.candidates([], "") == []


# ---------- 默认路由出口地址：UDP connect 只让系统选网卡 ----------
class _FakeSock:
    def __init__(self, address="", fail=None):
        self.address, self.fail = address, fail

    def connect(self, target):
        if self.fail is not None:
            raise self.fail

    def getsockname(self):
        return (self.address, 12345)

    def close(self):
        pass


def test_default_route_ip_returns_first_young_address():
    assert L.default_route_ip(sock_factory=lambda *a: _FakeSock("192.168.1.5")) == "192.168.1.5"


def test_default_route_ip_falls_through_targets_and_tolerates_no_network():
    calls = []

    def factory(*_a):
        calls.append(1)
        return _FakeSock("", fail=OSError("ENETUNREACH"))

    assert L.default_route_ip(sock_factory=factory) == "" and len(calls) == len(L.PROBE_TARGETS)


def test_detect_uses_interfaces_and_route(monkeypatch):
    monkeypatch.setattr(L, "iface_addresses", lambda: [("lo0", "127.0.0.1"), ("en0", "192.168.1.5"), ("utun0", "10.8.0.6")])
    monkeypatch.setattr(L, "default_route_ip", lambda: "192.168.1.5")
    assert L.detect() == ["192.168.1.5"]


def test_detect_never_raises(monkeypatch):
    """探测抛异常只按空处理：少了私网地址不影响 127.0.0.1 那条监听。"""

    def boom(*_a, **_k):
        raise RuntimeError("ifconfig 崩了")

    monkeypatch.setattr(L, "iface_addresses", boom)
    assert L.detect() == []


# ---------- 网关动态监听：地址出现 / 消失，TCPSite 跟着启停 ----------
class _FakeApp:
    def __init__(self, lan_auto=True):
        self.cfg = types.SimpleNamespace(lan_auto=lan_auto)
        self.lan_hosts: list[str] = []
        self.events: list[tuple[str, dict]] = []
        self.bus = types.SimpleNamespace(emit=lambda name, payload: self.events.append((name, payload)))
        self.access = types.SimpleNamespace(mode=lambda: "public")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
async def runner():
    r = web.AppRunner(web.Application())
    await r.setup()
    yield r
    await r.cleanup()


async def test_lan_sites_start_and_stop_follow_detection(runner):
    app, port = _FakeApp(), _free_port()
    lan = LanSites(app)
    real = L.detect()  # 用这台机器真实存在的私网地址（回环地址按设计不许进 LanSites）
    if not real:
        pytest.skip("这台机器没有 RFC1918 私网地址：动态监听无处可绑")
    addr = real[0]
    seen = [addr]
    assert await lan.sync(runner, port, fixed=(), detect=lambda: seen) == [addr]
    assert app.lan_hosts == [addr] and addr in lan.sites
    assert app.events[-1][0] == "network.updated" and app.events[-1][1]["lan"] == [addr]
    # 再跑一拍、地址不变：不重复开、不再发事件
    before = len(app.events)
    assert await lan.sync(runner, port, fixed=(), detect=lambda: list(seen)) == [addr]
    assert len(app.events) == before
    # 地址消失（换 Wi-Fi / 拔网线）：site 关掉，名册跟着清空
    seen = []
    assert await lan.sync(runner, port, fixed=(), detect=lambda: list(seen)) == []
    assert app.lan_hosts == [] and lan.sites == {}
    assert app.events[-1][1]["lan"] == []
    await lan.close()
    assert app.lan_hosts == []


async def test_lan_sites_skip_hosts_already_configured(runner):
    """配置里写死的监听地址（ctx.hosts）已经绑过：动态监听不重复开同一个地址。"""
    app, port = _FakeApp(), _free_port()
    lan = LanSites(app)
    assert await lan.sync(runner, port, fixed=("127.0.0.1",), detect=lambda: ["127.0.0.1"]) == []
    assert lan.sites == {} and app.lan_hosts == []
    await lan.close()


async def test_lan_sites_do_nothing_when_lan_auto_is_off(runner):
    """lan_auto = false（除独立本机核以外的所有部署）：一个动态监听都不开，名册也不多出条目。"""
    app, port = _FakeApp(lan_auto=False), _free_port()
    lan = LanSites(app)
    assert await lan.sync(runner, port, fixed=(), detect=lambda: ["127.0.0.1"]) == []
    assert lan.sites == {} and app.lan_hosts == [] and app.events == []


# ---------- 独立本机核的配置渲染：lan_auto 打开、127.0.0.1 补进去、用户自己的地址不丢 ----------
def test_solo_profile_turns_on_lan_auto_and_merges_loopback():
    import tomllib

    from pam.conf.deploy_config import render_config

    fresh, _ = render_config("mac-solo", port=18820)
    gw = tomllib.loads(fresh)["gateway"]
    assert gw["lan_auto"] is True and gw["hosts"] == ["127.0.0.1"] and gw["core_id"] == "mac-solo"

    # 用户手改过 hosts（去掉回环、只留局域网地址）：渲染后回环补回来、用户地址留着、重复的收掉
    edited = fresh.replace('hosts = ["127.0.0.1"]', 'hosts = ["192.168.1.5", "192.168.1.5"]')
    out, _ = render_config("mac-solo", port=18820, existing=edited)
    assert tomllib.loads(out)["gateway"]["hosts"] == ["127.0.0.1", "192.168.1.5"]
    # 再渲染一次逐字不变（部署脚本可以反复跑）
    assert render_config("mac-solo", port=18820, existing=out)[0] == out
    # 非 Solo 节点不动 hosts（由部署脚本的 --host / 组配置决定）
    assert tomllib.loads(render_config("heyi", port=18810, existing=None)[0])["gateway"]["lan_auto"] is False


def test_posix_getifaddrs_lists_real_interfaces(monkeypatch):
    """macOS / BSD：ctypes getifaddrs 能拿到真实网卡名与地址（不依赖主机名解析）。其它平台跳过。"""
    if not L.sys.platform.startswith(("darwin", "freebsd", "openbsd", "netbsd")):
        pytest.skip("非 BSD 平台没有 getifaddrs 路径")
    pairs = L.posix_iface_addresses()
    if not pairs:
        pytest.skip("这台机器上 getifaddrs 没返回 IPv4（容器 / 精简系统）")
    names = {n for n, _ in pairs}
    assert "lo0" in names or "lo" in names
    assert all(L._ip(ip) is not None for _, ip in pairs)


async def test_lan_sites_do_not_rebind_after_close(runner):
    """关停之后 sync 再被调用：不许把新的监听点写回来（关停竞态的回归钉子）。"""
    app, port = _FakeApp(), _free_port()
    lan = LanSites(app)
    real = L.detect()
    if not real:
        pytest.skip("这台机器没有 RFC1918 私网地址")
    addr = real[0]
    assert await lan.sync(runner, port, fixed=(), detect=lambda: [addr]) == [addr]
    await lan.close()
    assert lan.sites == {} and app.lan_hosts == []
    assert await lan.sync(runner, port, fixed=(), detect=lambda: [addr]) == []
    assert lan.sites == {} and app.lan_hosts == []


# ---------- gateway.lan 服务：首拍同步做完，落在 gateway.ready 之前 ----------
async def test_gateway_lan_service_syncs_first_beat_before_ready(runner, monkeypatch):
    """起 gateway.lan 时第一拍是**同步做完**的（await），不是丢给 1 秒后才响的循环：
    ready 交出去之前 app.lan_hosts 里已经有局域网入口，冷启头一秒的 devices.pairing.create 不会短暂回
    no_reachable_entry。循环用 LAN_CHECK_S 当首次延迟（首拍刚做过，不紧接着再打一拍）；
    再打一拍也幂等：同一个地址不重复开 TCPSite、不重发 network.updated。"""
    from pam.base import lifecycle
    from pam.entry import gateway as G

    addr, port = "192.168.7.7", _free_port()
    monkeypatch.setattr(L, "detect", lambda: [addr])  # 不碰真实网卡

    class Site:  # 假监听点：不真绑端口（这台机器上本来也没有 192.168.7.7 这张网卡）
        async def stop(self):
            pass

    async def fake_start(_runner, _host, _port):
        return Site()

    monkeypatch.setattr(G, "_start_site", fake_start)
    services = {s.name: s for s in G.services()}
    order = [s.name for s in lifecycle.ordered(list(services.values()), "listen")]
    assert order.index("gateway.lan") < order.index("gateway.ready")  # 首拍一定在 ready 之前落定

    app, calls = _FakeApp(), []

    class JM:  # 只登记循环、不真转拍；探测照真 API 那样在「登记线程」里跑（同步调一下就返回同一个值）
        async def thread(self, fn, **_kw):
            return fn()

        def loop(self, name, tick, *, every_s, first_delay_s, stop):
            calls.append({"name": name, "tick": tick, "every_s": every_s, "first_delay_s": first_delay_s})

    app.job_manager = JM()
    lan = LanSites(app)
    ctx = types.SimpleNamespace(runner=runner, port=port, hosts=("127.0.0.1",), stop=asyncio.Event(),
                                gw=types.SimpleNamespace(lan=lan))
    await services["gateway.lan"].start(app, ctx)  # 这一句返回时首拍已经做完
    assert app.lan_hosts == [addr] and addr in lan.sites
    assert len(calls) == 1 and calls[0]["name"] == "lan_listener"
    assert calls[0]["first_delay_s"] == L.LAN_CHECK_S and calls[0]["every_s"] == L.LAN_CHECK_S
    before = len(app.events)
    assert await calls[0]["tick"]() == [addr]  # 循环的那一拍：地址没变 → 不重复开、不发事件
    assert list(lan.sites) == [addr] and len(app.events) == before
    await lan.close()
