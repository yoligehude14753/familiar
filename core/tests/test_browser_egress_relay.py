# 云浏览器走出口代理（pam.browser.egress_relay）：宿主闸门挡内网 / 回环 / 本机名字和解析到内网的域名，放行的经上游 SOCKS5 / HTTP CONNECT 出去、
# 数据双向透传；沙箱内转发 TCP → unix socket；国内站点进 bypass 列表；runtime 只在配了代理时给 Chromium 加 --proxy-server，沙箱 sh 里起转发。
# 全部本机回环上的假上游，不连外网。跑：uv run pytest tests/test_browser_egress_relay.py
import asyncio
import os
import shutil
import socket
import struct
import tempfile

import pytest

from pam.browser import egress_relay as er
from pam.browser import runtime


@pytest.fixture
def sockdir():
    d = tempfile.mkdtemp(prefix="pamgw", dir="/tmp")  # unix socket 路径有长度上限，不用 pytest 的长 tmp_path
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.mark.parametrize("host,ok", [
    ("127.0.0.1", False), ("10.1.2.3", False), ("192.168.199.118", False), ("172.16.0.5", False), ("100.118.107.41", False),
    ("169.254.169.254", False), ("::1", False), ("[::1]", False), ("::ffff:127.0.0.1", False), ("fd00::1", False), ("0.0.0.0", False),
    ("localhost", False), ("foo.localhost", False), ("nas.local", False), ("router.lan", False), ("intranet", False), ("x.internal", False),
    ("8.8.8.8", True), ("2606:4700:4700::1111", True),
])
async def test_target_allowed_literals_and_names(host, ok):
    assert (await er.target_allowed(host))[0] is ok


async def test_target_allowed_checks_local_resolution(monkeypatch):
    answers = {"rebind.example": "127.0.0.1", "lan.example": "192.168.1.9", "public.example": "93.184.216.34",
               "poisoned.example": "2001::1", "v6lan.example": "fd12::5"}

    async def fake_getaddrinfo(self, host, port, **kw):
        if host not in answers:
            raise socket.gaierror("no such host")
        fam = socket.AF_INET6 if ":" in answers[host] else socket.AF_INET
        return [(fam, socket.SOCK_STREAM, 6, "", (answers[host], 0))]

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", fake_getaddrinfo)
    assert await er.target_allowed("rebind.example") == (False, "rebind.example 解析到内网 / 本机地址 127.0.0.1")
    assert (await er.target_allowed("lan.example"))[0] is False and (await er.target_allowed("v6lan.example"))[0] is False
    assert await er.target_allowed("poisoned.example") == (True, "")  # daheng 实测：国内 DNS 给 www.google.com 回 2001::1，不能因此拒
    assert await er.target_allowed("public.example") == (True, "")
    assert await er.target_allowed("www.reddit.com") == (True, "")  # 本机解析不出来（被墙常见）放行，交给出口机解析


class FakeSocks:
    """假上游 SOCKS5：记下 CONNECT 目标，回成功后把收到的字节加前缀回写。"""

    def __init__(self, auth=None):
        self.targets, self.auth = [], auth

    async def handle(self, r, w):
        ver, n = await r.readexactly(2)
        methods = await r.readexactly(n)
        if self.auth:
            assert 2 in methods
            w.write(b"\x05\x02")
            await r.readexactly(1)
            u = await r.readexactly((await r.readexactly(1))[0])
            p = await r.readexactly((await r.readexactly(1))[0])
            ok = (u.decode(), p.decode()) == self.auth
            w.write(b"\x01\x00" if ok else b"\x01\x01")
            if not ok:
                w.close()
                return
        else:
            w.write(b"\x05\x00")
        _, cmd, _, atyp = await r.readexactly(4)
        if atyp == 3:
            host = (await r.readexactly((await r.readexactly(1))[0])).decode()
        else:
            host = socket.inet_ntop(socket.AF_INET if atyp == 1 else socket.AF_INET6, await r.readexactly(4 if atyp == 1 else 16))
        port = struct.unpack("!H", await r.readexactly(2))[0]
        self.targets.append((host, port))
        w.write(b"\x05\x00\x00\x01\x01\x02\x03\x04\x00\x50")
        while data := await r.read(1024):
            w.write(b"echo:" + data)
            await w.drain()
        w.close()


async def _serve(handler):
    srv = await asyncio.start_server(handler, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]


async def _client(path, host: str, port: int, payload: bytes = b"ping"):
    r, w = await asyncio.open_unix_connection(path)
    w.write(b"\x05\x01\x00")
    assert await r.readexactly(2) == b"\x05\x00"
    name = host.encode()
    w.write(b"\x05\x01\x00\x03" + bytes([len(name)]) + name + struct.pack("!H", port))
    rep = await r.readexactly(10)
    if rep[1] != 0:
        w.close()
        return rep[1], b""
    w.write(payload)
    await w.drain()
    data = await asyncio.wait_for(r.read(1024), 5)
    w.close()
    return 0, data


async def test_gate_relays_public_and_blocks_private(sockdir, monkeypatch):
    async def no_dns(self, host, port, **kw):
        raise socket.gaierror("offline")

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", no_dns)
    up = FakeSocks()
    srv, port = await _serve(up.handle)
    path = os.path.join(sockdir, "g.sock")
    gate = await er.ProxyGate.start(path, f"socks5h://127.0.0.1:{port}")
    try:
        assert oct(os.stat(path).st_mode & 0o777) == "0o600"
        assert await _client(path, "www.reddit.com", 443) == (0, b"echo:ping")
        assert await _client(path, "127.0.0.1", 18810) == (2, b"")
        assert await _client(path, "192.168.199.118", 80) == (2, b"")
        assert await _client(path, "localhost", 80) == (2, b"")
        assert up.targets == [("www.reddit.com", 443)]  # 被拒的根本没到上游
    finally:
        await gate.close()
        srv.close()
    assert not os.path.exists(path)


async def test_gate_upstream_auth_and_failure(sockdir, monkeypatch):
    async def no_dns(self, host, port, **kw):
        raise socket.gaierror("offline")

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", no_dns)
    up = FakeSocks(auth=("u", "p@ss"))
    srv, port = await _serve(up.handle)
    path = os.path.join(sockdir, "a.sock")
    gate = await er.ProxyGate.start(path, f"socks5://u:p%40ss@127.0.0.1:{port}")
    try:
        assert await _client(path, "example.com", 80) == (0, b"echo:ping")
    finally:
        await gate.close()
    gate = await er.ProxyGate.start(path, f"socks5://u:wrong@127.0.0.1:{port}")
    try:
        assert (await _client(path, "example.com", 80))[0] == 1
    finally:
        await gate.close()
        srv.close()
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    dead = s.getsockname()[1]
    s.close()
    gate = await er.ProxyGate.start(path, f"socks5h://127.0.0.1:{dead}")
    try:
        assert (await _client(path, "example.com", 80))[0] == 1  # 上游连不上：general failure
    finally:
        await gate.close()


async def test_gate_http_connect_upstream(sockdir, monkeypatch):
    async def no_dns(self, host, port, **kw):
        raise socket.gaierror("offline")

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", no_dns)
    lines = []

    async def http_proxy(r, w):
        head = await r.readuntil(b"\r\n\r\n")
        lines.append(head.split(b"\r\n", 1)[0].decode())
        w.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        while data := await r.read(1024):
            w.write(b"echo:" + data)
            await w.drain()
        w.close()

    srv, port = await _serve(http_proxy)
    path = os.path.join(sockdir, "h.sock")
    gate = await er.ProxyGate.start(path, f"http://127.0.0.1:{port}")
    try:
        assert await _client(path, "www.google.com", 443) == (0, b"echo:ping")
        assert lines == ["CONNECT www.google.com:443 HTTP/1.1"]
    finally:
        await gate.close()
        srv.close()


def test_gate_rejects_unsupported_upstream():
    with pytest.raises(ValueError, match="socks5"):
        er.ProxyGate("/tmp/x.sock", "https://proxy.example:443")
    with pytest.raises(ValueError):
        er.ProxyGate("/tmp/x.sock", "socks5h://127.0.0.1")


async def test_netns_forward_tcp_to_unix(sockdir):
    path = os.path.join(sockdir, "f.sock")

    async def echo(r, w):
        w.write(b"unix:" + await r.read(100))
        await w.drain()
        w.close()

    usrv = await asyncio.start_unix_server(echo, path=path)
    tsrv = await asyncio.start_server(lambda r, w: er._forward(path, r, w), "127.0.0.1", 0)
    try:
        r, w = await asyncio.open_connection("127.0.0.1", tsrv.sockets[0].getsockname()[1])
        w.write(b"hi")
        await w.drain()
        assert await asyncio.wait_for(r.read(100), 5) == b"unix:hi"
        w.close()
    finally:
        tsrv.close()
        usrv.close()


def test_bypass_list_keeps_domestic_direct():
    b = er.bypass_list(("deepseek.com", ".corp.example", "  "))
    rules = b.split(";")
    assert "*.cn" in rules and "baidu.com" in rules and "*.baidu.com" in rules and "*.deepseek.com" in rules
    assert "corp.example" in rules and "*.corp.example" in rules and "" not in rules
    assert len(rules) == len(set(rules)) and "reddit" not in b


async def test_runtime_start_gate_sets_env_and_chromium_args(sockdir, monkeypatch):
    monkeypatch.setattr(runtime, "EGRESS_PROXY", "socks5h://127.0.0.1:18830")
    monkeypatch.setattr(runtime, "EGRESS_DIRECT", ("example.org",))
    monkeypatch.setattr(runtime, "_bwrap_dir", lambda: __import__("pathlib").Path(sockdir))
    rt = runtime.BrowserRuntime("t1", __import__("pathlib").Path(sockdir))
    env = {}
    args = await rt._start_gate(env)
    try:
        assert args[0] == f"--proxy-server=socks5://127.0.0.1:{er.NETNS_PORT}"
        assert args[1].startswith("--proxy-bypass-list=") and "*.example.org" in args[1] and "*.cn" in args[1]
        assert os.path.exists(env["PAM_EGRESS_SOCK"]) and env["PAM_EGRESS_SOCK"].startswith(sockdir)
        assert env["PAM_EGRESS_PORT"] == str(er.NETNS_PORT) and env["PAM_EGRESS_RELAY"].endswith("egress_relay.py")
    finally:
        await rt.gate.close()
    monkeypatch.setattr(runtime, "EGRESS_PROXY", "ftp://nope")
    rt2 = runtime.BrowserRuntime("t2", __import__("pathlib").Path(sockdir))
    env2 = {}
    assert await rt2._start_gate(env2) == [] and env2 == {} and rt2.gate is None  # 配错了照旧直连，不让浏览器起不来


def test_bwrap_inner_starts_relay_only_when_asked_and_after_prohibit_routes():
    s = runtime._BWRAP_INNER
    assert s.index("ip route add prohibit") < s.index("PAM_EGRESS_SOCK") < s.index("exec setpriv")
    assert '-P "$PAM_EGRESS_RELAY"' in s and "--inh-caps=-all" in s.split("PAM_EGRESS_SOCK", 1)[1].split("\n")[1]
    assert set(runtime.PRIVATE_NETS) >= {"10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16"}


def test_browser_egress_config(tmp_path):
    from pam.conf.config import load_config

    assert load_config(tmp_path / "a").browser_via_egress is False
    d = tmp_path / "b"
    d.mkdir()
    (d / "config.toml").write_text('[browser]\nvia_egress = true\n')
    assert load_config(d).browser_via_egress is True
    (d / "config.toml").write_text('[browser]\nvia_egress = "yes"\n')  # 和其它开关同一规则：yes/on/1 算开
    assert load_config(d).browser_via_egress is True
    (d / "config.toml").write_text('[browser]\nvia_egress = "maybe"\n')
    with pytest.raises(ValueError, match="via_egress"):
        load_config(d)


def test_browser_egress_env_override(tmp_path, monkeypatch):
    # 环境变量写 yes / no 解析不成 TOML，按字符串交给同一个开关规则（T-016）
    from pam.conf.config import load_config

    for v, want in (("yes", True), ("on", True), ("true", True), ("no", False), ("0", False)):
        monkeypatch.setenv("PAM__BROWSER__VIA_EGRESS", v)
        assert load_config(tmp_path / v).browser_via_egress is want, v
    monkeypatch.setenv("PAM__BROWSER__VIA_EGRESS", "maybe")
    with pytest.raises(ValueError, match="via_egress"):
        load_config(tmp_path / "bad")
