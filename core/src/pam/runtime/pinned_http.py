# 出网钉住（C5-09）：netpolicy.pin_url 校验过的那一个地址，在真正建连时就用它，连接层不再按名字解析一次。
#
# 为什么要到 httpcore 这一层：httpx 0.28 的 AsyncHTTPTransport 只收 local_address（那是本端地址，不是对端），
# AsyncClient 也没有 socket_factory；能拿到「TCP 目标」的唯一公开缝是 httpcore 的 network_backend。
# httpcore 的 AsyncHTTPConnection 用 origin.host 做 TLS 的 server_hostname、httpx 用 URL 填 Host 头，
# 所以只改写 connect_tcp 的目标地址即可：连的是 IP，证书 / SNI / 虚拟主机仍然是名字。
#
# 一次传输只服务一个 Pin（一个名字 + 一个端口 + 一个地址）。名字对不上就抛 PinMismatch，不做「退回去解析名字」这种事：
# 重定向、连接池复用串了名字、调用方传了别的 Host，都该当场失败，而不是悄悄连到第二个地址上。
#
# 依赖：httpx（含 httpcore）。用到的 httpcore 私有件只有 AutoBackend（默认 anyio/trio 后端，别处重写一遍更容易错），
# 以及 httpx 公开的 create_ssl_context；httpcore 异常 → httpx 异常按 httpx 自己的映射来（调用方 catch 的是 httpx.TransportError）。
from __future__ import annotations

import contextlib
import ssl
from typing import Any, Iterable

import httpcore
import httpx
from httpx import create_ssl_context

from .netpolicy import DEFAULT_PORTS, Pin

try:  # httpx 自己也是这么把 httpcore 的 ConnectError / ReadTimeout 翻成 httpx.* 的
    from httpx._transports.default import map_httpcore_exceptions as _map_httpcore_exceptions
except ImportError:  # pragma: no cover
    _map_httpcore_exceptions = contextlib.nullcontext

try:
    from httpcore._backends.auto import AutoBackend as _AutoBackend
except ImportError:  # pragma: no cover
    from httpcore import AnyIOBackend as _AutoBackend  # type: ignore[assignment]


class PinMismatch(RuntimeError):
    """要连的名字 / 端口不是这个传输钉住的那一个：拒绝（这种情况只可能是调用方把传输用错了，或者有东西想把连接引到别处）。"""


class PinnedBackend(_AutoBackend):  # type: ignore[misc, valid-type]
    """只改写 connect_tcp 的目标地址；其余（unix socket、sleep、anyio/trio 选择）照 httpcore 默认后端的行为。
    connects 记下每次真正发起的连接 (名字, 端口, 实际连的地址)，给测试和排障用——这也是「连到的是校验过的 IP」的现场证据。"""

    def __init__(self, pin: Pin, *, record: list[tuple[str, int, str]] | None = None):
        super().__init__()
        self.pin = pin
        self.connects: list[tuple[str, int, str]] = record if record is not None else []

    def _target(self, host: str, port: int) -> str:
        if host != self.pin.host or int(port) != int(self.pin.port):
            raise PinMismatch(f"这个连接钉住的是 {self.pin.host}:{self.pin.port}（{self.pin.ip}），要连的却是 {host}:{port}")
        return self.pin.ip

    async def connect_tcp(self, host: str, port: int, timeout: float | None = None, local_address: str | None = None,
                          socket_options: Iterable[Any] | None = None) -> httpcore.AsyncNetworkStream:
        target = self._target(host, port)  # 先判再记：被拒的尝试不进 connects
        self.connects.append((host, int(port), target))
        return await super().connect_tcp(target, port, timeout=timeout, local_address=local_address, socket_options=socket_options)

    async def connect_unix_socket(self, path: str, timeout: float | None = None,
                                  socket_options: Iterable[Any] | None = None) -> httpcore.AsyncNetworkStream:
        raise PinMismatch(f"钉住的连接不走 unix socket（{path}）")


class _AsyncStream(httpx.AsyncByteStream):
    """httpcore 的响应流 → httpx 的字节流（同 httpx 自己 AsyncResponseStream 的语义：aclose 关底层连接）。"""

    def __init__(self, stream: Any):
        self._stream = stream

    async def __aiter__(self):
        async for chunk in self._stream:
            yield chunk

    async def aclose(self) -> None:
        await self._stream.aclose()


class PinnedTransport(httpx.AsyncBaseTransport):
    """httpx 传输层：连 pin.ip，Host / SNI 用 pin.host。与 httpx 自带的 AsyncHTTPTransport 同构，只多一个 network_backend。
    没有代理分支：钉住的连接一定是直连（经代理时由代理去解析，钉不住，调用方不该拿这个传输去连代理）。"""

    def __init__(self, pin: Pin, *, verify: ssl.SSLContext | str | bool = True, cert: Any = None, trust_env: bool = True,
                 limits: httpx.Limits | None = None, http1: bool = True, http2: bool = False, retries: int = 0,
                 backend: PinnedBackend | None = None):
        limits = limits or httpx.Limits()
        self.pin = pin
        self.backend = backend if backend is not None else PinnedBackend(pin)
        self.last_sni: str | None = None  # 最近一次 TLS 握手实际用的 SNI（取自 ssl 对象），测试与排障看它
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=create_ssl_context(verify=verify, cert=cert, trust_env=trust_env),
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
            http1=http1, http2=http2, retries=retries, network_backend=self.backend)

    def _check(self, request: httpx.Request) -> None:
        """连之前先确认这次请求要的就是钉住的那个名字 / 端口 / Host：不对就当场失败，别让它带着别的名字连上去。"""
        host = request.url.host
        port = request.url.port or DEFAULT_PORTS.get(request.url.scheme, 0)  # httpx 的默认端口是 None
        if host != self.pin.host or int(port) != int(self.pin.port):
            raise PinMismatch(f"这个传输钉住的是 {self.pin.host}:{self.pin.port}，请求要的是 {host}:{port}")
        sent = request.headers.get("host")
        if sent is not None and sent != self.pin.host_header:
            raise PinMismatch(f"Host 头是 {sent}，钉住的却是 {self.pin.host_header}")

    def _check_tls(self, response: httpcore.Response) -> None:
        """连之后确认 TLS 用的 SNI 是名字（不是被钉住的 IP）：拿不到 ssl 对象就不下结论（同 peer 检查的口径）。"""
        stream = (response.extensions or {}).get("network_stream")
        try:
            obj = stream.get_extra_info("ssl_object") if stream is not None else None
        except (AttributeError, TypeError):
            return
        sni = getattr(obj, "server_hostname", None) if obj is not None else None
        if not sni:
            return
        self.last_sni = sni
        if sni != self.pin.sni:
            raise PinMismatch(f"TLS SNI 是 {sni}，钉住的却是 {self.pin.sni}")

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        assert isinstance(request.stream, httpx.AsyncByteStream)
        self._check(request)
        req = httpcore.Request(
            method=request.method,
            url=httpcore.URL(scheme=request.url.raw_scheme, host=request.url.raw_host, port=request.url.port,
                             target=request.url.raw_path),
            headers=request.headers.raw, content=request.stream, extensions=request.extensions)
        with _map_httpcore_exceptions():
            resp = await self._pool.handle_async_request(req)
        self._check_tls(resp)
        return httpx.Response(status_code=resp.status, headers=resp.headers, stream=_AsyncStream(resp.stream),
                              extensions=resp.extensions)

    async def aclose(self) -> None:
        await self._pool.aclose()


def pinned_transport(pin: Pin, **kw: Any) -> PinnedTransport:
    """给 httpx.AsyncClient(transport=...) 用：连 pin.ip、Host / SNI 用 pin.host。kw 同 PinnedTransport。"""
    return PinnedTransport(pin, **kw)
