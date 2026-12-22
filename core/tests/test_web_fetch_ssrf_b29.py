# C14-03 / C14-04：web_fetch 的出站检查——解析不出来默认拒绝（有出口代理才放行）；连上之后再看实际对端地址（DNS 重绑窗口）。
import asyncio
from types import SimpleNamespace

import pytest

from pam.tools.web import backend
from pam.tools.web.backend import FetchBlocked, check_public, peer_blocked


@pytest.fixture
async def no_dns(monkeypatch):
    async def fail(*a, **k):
        raise OSError("no dns")

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", fail, raising=False)


async def test_unresolvable_host_is_refused_by_default(no_dns):
    with pytest.raises(FetchBlocked):
        await check_public("https://x.example.com/a")


async def test_unresolvable_host_passes_when_egress_proxy_configured(no_dns):
    await check_public("https://x.example.com/a", resolve_fail_ok=True)


async def test_literal_private_still_refused_even_with_proxy():
    with pytest.raises(FetchBlocked):
        await check_public("http://10.0.0.1/a", resolve_fail_ok=True)


def resp(ip):
    stream = SimpleNamespace(get_extra_info=lambda k: (ip, 443) if k == "server_addr" else None)
    return SimpleNamespace(extensions={"network_stream": stream})


@pytest.mark.parametrize("ip,blocked", [("127.0.0.1", True), ("10.1.2.3", True), ("169.254.169.254", True), ("::1", True), ("8.8.8.8", False)])
def test_peer_address_is_checked_after_connect(ip, blocked):
    assert bool(peer_blocked(resp(ip))) is blocked


def test_peer_missing_means_no_verdict():
    assert peer_blocked(SimpleNamespace(extensions={})) is None
