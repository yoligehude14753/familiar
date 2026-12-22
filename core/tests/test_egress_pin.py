# C5-09：校验过的 IP 在真正建连时钉住——「先解析校验 → 用这个 IP 连 → 核对 Host / TLS SNI」。
#
# 这里不起系统服务、不改网络：两个本机回环服务（一个明文 HTTP、一个自签名 TLS）只是**接收端**，
# 出站地址靠注入 resolver 给（pin_url 的 resolver / addr_ok 是测试缝，生产不传），所以不用碰真 DNS、也不联网。
# 断言三件事：
#   1) 连接确实落在解析出的那个 IP 上（PinnedBackend.connects 记录每次 TCP 目标）；
#   2) 解析只发生一次——之后没有第二次按名字解析（消除 DNS 重绑窗口）；
#   3) Host 头与 TLS SNI 仍是名字，不是被钉住的 IP。
# 外加：解析失败 / 私网 / 本机名字照样拒（fail-closed），web_fetch 走的就是这条钉住的路。
from __future__ import annotations

import asyncio
import datetime
import ssl
from pathlib import Path

import httpx
import pytest

from pam.runtime import netpolicy
from pam.runtime.netpolicy import Pin, PinRefused, ip_not_local, pin_url
from pam.runtime.pinned_http import PinnedBackend, PinMismatch, pinned_transport
from pam.tools.web import backend as web

HELLO = b"hello-pinned"


# ---------- 本机接收端：明文 + TLS ----------
class Seen:
    def __init__(self):
        self.host = ""
        self.request_line = ""
        self.sni = ""


async def _reply(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, seen: Seen, body: bytes,
                 ctype: bytes = b"text/plain"):
    head = await reader.readuntil(b"\r\n\r\n")
    text = head.decode("latin-1")
    seen.request_line = text.split("\r\n", 1)[0]
    for line in text.split("\r\n")[1:]:
        if line.lower().startswith("host:"):
            seen.host = line.split(":", 1)[1].strip()
    writer.write(b"HTTP/1.1 200 OK\r\ncontent-type: " + ctype + b"\r\ncontent-length: " + str(len(body)).encode()
                 + b"\r\nconnection: close\r\n\r\n" + body)
    await writer.drain()
    writer.close()


async def http_endpoint(seen: Seen, body: bytes = HELLO, ctype: bytes = b"text/plain"):
    """本机明文 HTTP 服务：返回 (server, port)。"""
    async def handle(r, w):
        await _reply(r, w, seen, body, ctype)

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]


@pytest.fixture(scope="module")
def tls_files(tmp_path_factory) -> tuple[str, str]:
    """自签名证书（CN / SAN = pin.test）：只为让握手真的发生，验证 SNI 用；客户端 verify=False。"""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    d = tmp_path_factory.mktemp("pinned-tls")
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "pin.test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("pin.test")]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = d / "c.pem", d / "k.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return str(cert_path), str(key_path)


async def tls_endpoint(seen: Seen, files: tuple[str, str]):
    """本机 TLS 服务：sni_callback 记下客户端实际送的 server_name。返回 (server, port)。"""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(files[0], files[1])

    def on_sni(_sslobj, server_name, _ctx):
        seen.sni = server_name or ""

    ctx.sni_callback = on_sni

    async def handle(r, w):
        await _reply(r, w, seen, HELLO)

    srv = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=ctx)
    return srv, srv.sockets[0].getsockname()[1]


async def close(srv) -> None:
    srv.close()
    await srv.wait_closed()


# ---------- 钉住目标本身 ----------
async def test_pin_url_gives_ip_host_header_and_sni():
    calls = []

    async def resolver(name):
        calls.append(name)
        return ["93.184.216.34", "2606:4700:4700::1111"]

    pin = await pin_url("https://Pub.Example.org/a?b=1", resolver=resolver)
    assert isinstance(pin, Pin)
    assert (pin.ip, pin.host, pin.port, pin.scheme) == ("93.184.216.34", "pub.example.org", 443, "https")
    assert pin.host_header == "pub.example.org" and pin.sni == "pub.example.org"  # 默认端口不带端口号
    assert calls == ["pub.example.org"]  # 校验只解析这一次

    pin2 = await pin_url("http://example.com:8080/", resolver=resolver)
    assert pin2.host_header == "example.com:8080" and pin2.port == 8080

    pin6 = await pin_url("https://[2606:4700:4700::1111]/", resolver=resolver)
    assert pin6.host_header == "[2606:4700:4700::1111]" and pin6.sni == "2606:4700:4700::1111"  # SNI 不带方括号


async def test_pin_url_uses_the_first_validated_address():
    async def resolver(_n):
        return ["93.184.216.34", "1.1.1.1"]

    assert (await pin_url("https://a.example.com/", resolver=resolver)).ip == "93.184.216.34"


@pytest.mark.parametrize("url,addrs,why", [
    ("http://10.0.0.1/x", None, "不是公网"),
    ("http://127.0.0.1/x", None, "不是公网"),
    ("http://[::1]/x", None, "不是公网"),
    ("http://169.254.169.254/latest/meta-data/", None, "不是公网"),
    ("http://localhost/x", None, "本机"),
    ("http://nas/x", None, "本机"),
    ("http://box.lan/x", None, "本机"),
    ("https://rebind.example.com/x", ["10.1.2.3"], "非公网地址"),
    ("https://mixed.example.com/x", ["93.184.216.34", "192.168.0.8"], "192.168.0.8"),
    ("https://mapped.example.com/x", ["::ffff:127.0.0.1"], "非公网地址"),
    ("https://empty.example.com/x", [], "没有解析出"),
])
async def test_pin_url_refuses_private_local_and_empty(url, addrs, why):
    async def resolver(_n):
        return list(addrs or [])

    with pytest.raises(PinRefused) as e:
        await pin_url(url, resolver=resolver)
    assert why in str(e.value)


async def test_pin_url_is_fail_closed_on_resolution_failure():
    async def boom(_n):
        raise OSError("no dns")

    with pytest.raises(PinRefused):
        await pin_url("https://x.example.com/", resolver=boom)

    async def slow(_n):
        await asyncio.sleep(5)

    with pytest.raises(PinRefused):
        await pin_url("https://x.example.com/", resolver=slow, timeout=0.05)

    # 只有显式 on_resolve_fail="allow"（有出口代理替它解析）才放行，且没有可钉的地址 → None，调用方必须按「经代理」处理
    assert await pin_url("https://x.example.com/", resolver=boom, on_resolve_fail="allow") is None


@pytest.mark.parametrize("url", ["ftp://example.com/x", "file:///etc/passwd", "https://", "http://example.com:notaport/"])
async def test_pin_url_rejects_non_http_and_broken_urls(url):
    with pytest.raises(PinRefused):
        await pin_url(url)


async def test_web_policy_keeps_fake_public_dns_answers_that_strict_policy_refuses():
    """本机 DNS 对被墙站点常回假地址（198.18/15 的 fake-ip）：网页抓取的口径放行，严格公网口径拒绝。"""
    async def fake_ip(_n):
        return ["198.18.0.129"]

    with pytest.raises(PinRefused):
        await pin_url("https://www.reddit.com/r/x", resolver=fake_ip)
    assert (await pin_url("https://www.reddit.com/r/x", resolver=fake_ip, addr_ok=ip_not_local)).ip == "198.18.0.129"


def test_web_policy_net_list_stays_in_step_with_the_standalone_relay_script():
    from pam.browser import egress_relay

    assert netpolicy.LOCAL_NETS == egress_relay.INTERNAL


# ---------- 真的连：只连钉住的 IP，Host / SNI 仍是名字 ----------
async def test_pinned_request_connects_to_the_validated_ip_and_never_resolves_again():
    seen, calls = Seen(), []
    srv, port = await http_endpoint(seen)

    async def resolver(name):
        calls.append(name)
        return ["127.0.0.1"]

    try:  # 127.0.0.1 是本机地址，只有注入了 addr_ok 才能钉（测试缝；生产走 ip_not_local / ip_public）
        pin = await pin_url(f"http://pin.test:{port}/x", resolver=resolver, addr_ok=lambda ip: True)
        backend = PinnedBackend(pin)
        transport = pinned_transport(pin, backend=backend)
        async with httpx.AsyncClient(transport=transport, timeout=5, trust_env=False) as c:
            r = await c.get(f"http://pin.test:{port}/x")
        assert r.status_code == 200 and r.text == HELLO.decode()
    finally:
        await close(srv)

    assert backend.connects == [("pin.test", port, "127.0.0.1")]  # 连的是校验过的 IP，不是名字
    assert calls == ["pin.test"]  # 解析只有一次：建连时没有再解析
    assert seen.host == f"pin.test:{port}"  # Host 头仍是名字
    assert seen.request_line == "GET /x HTTP/1.1"


async def test_pinned_tls_uses_the_name_as_sni_not_the_ip(tls_files):
    seen, calls = Seen(), []
    srv, port = await tls_endpoint(seen, tls_files)

    async def resolver(name):
        calls.append(name)
        return ["127.0.0.1"]

    try:
        pin = await pin_url(f"https://pin.test:{port}/x", resolver=resolver, addr_ok=lambda ip: True)
        backend = PinnedBackend(pin)
        transport = pinned_transport(pin, backend=backend, verify=False)
        async with httpx.AsyncClient(transport=transport, timeout=5, trust_env=False) as c:
            r = await c.get(f"https://pin.test:{port}/x")
        assert r.status_code == 200 and r.text == HELLO.decode()
    finally:
        await close(srv)

    assert backend.connects == [("pin.test", port, "127.0.0.1")]
    assert seen.sni == "pin.test"  # 服务端收到的 SNI 是名字
    assert transport.last_sni == "pin.test"  # 客户端也核对过：ssl 对象的 server_hostname
    assert seen.host == f"pin.test:{port}"


async def test_transport_refuses_a_request_for_another_host_or_port():
    pin = Pin(ip="93.184.216.34", host="pin.test", port=443, scheme="https")
    transport = pinned_transport(pin)
    async with httpx.AsyncClient(transport=transport, timeout=2, trust_env=False) as c:
        with pytest.raises(PinMismatch):
            await c.get("https://other.test/")
        with pytest.raises(PinMismatch):
            await c.get("https://pin.test:8443/")
    await transport.aclose()

    backend = PinnedBackend(pin)
    with pytest.raises(PinMismatch):
        await backend.connect_tcp("other.test", 443)
    assert backend.connects == []  # 被拒的尝试一个连接都没建


async def test_transport_refuses_a_foreign_host_header():
    pin = Pin(ip="93.184.216.34", host="pin.test", port=443, scheme="https")
    transport = pinned_transport(pin)
    async with httpx.AsyncClient(transport=transport, timeout=2, trust_env=False) as c:
        with pytest.raises(PinMismatch):
            await c.get("https://pin.test/", headers={"Host": "evil.test"})
    await transport.aclose()


async def test_connect_errors_still_look_like_httpx_transport_errors():
    """钉住用的是自己的 httpcore 池：httpcore 的异常要翻成 httpx.TransportError，否则 web_fetch 的代理兜底看不到。"""
    pin = Pin(ip="127.0.0.1", host="pin.test", port=9, scheme="http")  # 9/discard 上什么都没听
    transport = pinned_transport(pin)
    async with httpx.AsyncClient(transport=transport, timeout=2, trust_env=False) as c:
        with pytest.raises(httpx.TransportError):
            await c.get("http://pin.test:9/")
    await transport.aclose()


# ---------- 连上之后核对对端 ----------
def _resp(ip):
    from types import SimpleNamespace

    stream = SimpleNamespace(get_extra_info=lambda k: (ip, 443) if k == "server_addr" else None)
    return SimpleNamespace(extensions={"network_stream": stream})


@pytest.mark.parametrize("ip,expected", [("93.184.216.34", None), ("10.1.2.3", "不是校验过的")])
def test_peer_verdict_requires_exactly_the_pinned_ip(ip, expected):
    pin = Pin(ip="93.184.216.34", host="pin.test", port=443, scheme="https")
    why = web.peer_verdict(_resp(ip), pin)
    assert (why is None) if expected is None else (expected in why)


def test_peer_verdict_falls_back_to_the_public_check_without_a_pin():
    from types import SimpleNamespace

    pin = Pin(ip="93.184.216.34", host="pin.test", port=443, scheme="https")
    assert web.peer_verdict(SimpleNamespace(extensions={}), pin) is None  # 拿不到对端地址：不下结论
    assert "非公网" in web.peer_verdict(_resp("10.1.2.3"), None)


# ---------- 主路径：web_fetch 走钉住的连接 ----------
async def test_web_fetch_fetches_through_the_pinned_address(monkeypatch):
    seen = Seen()
    srv, port = await http_endpoint(seen, b"<html><title>pinned page</title><body>body</body></html>", b"text/html")

    async def fake_check(url, resolve_fail_ok=False):
        return Pin(ip="127.0.0.1", host="pin.test", port=port, scheme="http")

    monkeypatch.setattr(web, "check_public", fake_check)
    try:
        out = await web.web_fetch(f"http://pin.test:{port}/page")
    finally:
        await close(srv)

    assert out["status"] == 200 and out["title"] == "pinned page"  # 请求确实到了本机那个服务上（经钉住的 IP）
    assert seen.host == f"pin.test:{port}"  # 但对方看到的是名字：虚拟主机不会被换成 IP


async def test_web_fetch_pins_and_checks_every_redirect_hop(monkeypatch):
    seen = Seen()
    srv, port = await http_endpoint(seen)
    hops = []

    async def fake_check(url, resolve_fail_ok=False):
        hops.append(url)
        return Pin(ip="127.0.0.1", host="pin.test", port=port, scheme="http")

    monkeypatch.setattr(web, "check_public", fake_check)
    try:
        await web.web_fetch(f"http://pin.test:{port}/a")
        await web.web_fetch(f"http://pin.test:{port}/b")
    finally:
        await close(srv)
    assert hops == [f"http://pin.test:{port}/a", f"http://pin.test:{port}/b"]  # 每一跳都过 check_public（拿到钉住目标）


async def test_web_fetch_still_refuses_loopback_and_metadata_before_connecting():
    for url in ("http://127.0.0.1:8080/", "http://169.254.169.254/latest/meta-data/", "http://192.168.1.1/"):
        with pytest.raises(web.FetchBlocked):
            await web.web_fetch(url)


def test_pinned_module_is_pure_policy_plus_transport():
    """钉住层不碰文件系统以外的环境：只有 netpolicy（判地址）+ pinned_http（换 TCP 目标），没有别处再解析名字。"""
    src = Path(__file__).resolve().parents[1] / "src" / "pam"
    text = (src / "runtime" / "pinned_http.py").read_text(encoding="utf-8")
    assert "getaddrinfo" not in text and "socket." not in text
