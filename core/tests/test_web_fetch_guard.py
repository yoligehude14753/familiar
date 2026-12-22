"""T-045：web_fetch 不抓本机、内网、云元数据地址；公网页面重定向到内网也拦。"""
import httpx
import pytest

from pam.tools.web import backend as web


@pytest.mark.parametrize("url", ["http://127.0.0.1:8080/", "http://localhost/", "http://169.254.169.254/latest/meta-data/",
                                 "http://metadata.google.internal/", "http://192.168.1.1/", "http://10.0.0.2/admin",
                                 "http://[::1]/", "http://nas.local/", "http://router/", "http://100.100.100.200/"])
async def test_blocked_targets(url):
    with pytest.raises(web.FetchBlocked):
        await web.web_fetch(url)


async def test_domain_resolving_to_private_blocked(monkeypatch):
    async def fake_getaddrinfo(self, host, *a, **k):
        return [(2, 1, 6, "", ("10.1.2.3" if host == "inner.example.org" else "93.184.216.34", 0))]

    monkeypatch.setattr(type(__import__("asyncio").get_running_loop()), "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(web.FetchBlocked):
        await web.check_public("https://inner.example.org/x")
    await web.check_public("https://pub.example.org/x")


async def test_redirect_to_private_blocked(monkeypatch):
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        return httpx.Response(302, headers={"location": "http://127.0.0.1:9/secret"})

    real = httpx.AsyncClient

    def client(**kw):
        return real(transport=httpx.MockTransport(handler), **kw)

    async def public(url, *a, **k):
        if "127.0.0.1" in url:
            raise web.FetchBlocked("blocked")

    monkeypatch.setattr(web.httpx, "AsyncClient", client)
    monkeypatch.setattr(web, "check_public", public)
    with pytest.raises(web.FetchBlocked):
        await web.web_fetch("https://pub.example.org/a")
    assert seen == ["https://pub.example.org/a"]  # 没有跟到内网那一跳
