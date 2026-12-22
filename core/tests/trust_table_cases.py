# 信任判定表（M36）的格子枚举与跑法：(来源路由 × 联网方式 × 凭据种类 × 路径) → 放行 / 拒绝 / 错误码。
# 期望值（data/trust_table.json）是改之前用旧函数（gateway.req_route / from_this_machine / is_public / auto_ok / _origin_gate / _public_gate / session）生成的；
# 改完后 test_trust_table.py 用 trust.py 的新写法逐格比对。这里只放格子和「怎么喂一格」，旧 / 新写法各自一个 adapter。
from __future__ import annotations

import itertools
import asyncio
import json
from unittest import mock

from aiohttp.test_utils import make_mocked_request


REMOTES = ("127.0.0.1", "::1", "::ffff:127.0.0.1", "192.168.1.9", "172.21.0.5", "100.70.1.2", "8.8.8.8", "fe80::1")
HEADER_SETS = (
    {},
    {"X-Pam-Via": "noise"},
    {"CF-Connecting-IP": "1.2.3.4"},
    {"X-Forwarded-For": "1.2.3.4"},
    {"Forwarded": "for=1.2.3.4"},
    {"X-Real-IP": "1.2.3.4"},
    {"Origin": "https://evil.example"},
)
PORTS = (8000, 8443)  # 8443 = internet_port

HOSTS = ("", "127.0.0.1:18810", "evil.example", "mac.local", "box.tail1234.ts.net", "nas", "172.21.0.5", "100.70.1.2", "core.example.org", "8.8.8.8", "[::1]:5", "localhost:5173")
ORIGINS = (None, "null", "app://familiar", "file://x", "SAME", "http://192.168.1.9:1", "http://172.21.0.5", "http://100.70.1.2", "https://evil.example", "http://8.8.8.8",
           "http://x.local", "chrome-extension://a", "http://core.example.org", "http://localhost:5173")
GATE_PATHS = ("/v1/ws", "/v1/health", "/v1/auth/login")

SESSION_PEERS = ("127.0.0.1", "192.168.1.9", "100.70.1.2", "172.21.0.5", "8.8.8.8")
SESSION_VIAS = ("lan", "edge", "cloudflare", "lan+noise", "edge+noise", "relay+noise")
HELLOS = ("device", "internal", "garbage", "core_auth", "claim", "pairing", "not_hello")


def hdrs(extra: dict, host: str | None = None) -> dict:
    h = dict(extra)
    if host is not None:
        h["Host"] = host
    return h


def make_req(remote: str, headers: dict, port: int, path: str = "/v1/auth/login"):
    tr = mock.Mock()
    tr.get_extra_info.side_effect = lambda k, d=None: {"peername": (remote, 50000), "sockname": ("0.0.0.0", port)}.get(k, d)
    return make_mocked_request("POST", path, headers=headers, transport=tr)


def http_cells():
    for remote, extra, port in itertools.product(REMOTES, HEADER_SETS, PORTS):
        yield remote, extra, port


def gate_cells():
    for host, origin, path, pub, mode in itertools.product(HOSTS, ORIGINS, GATE_PATHS, (False, True), ("public", "lan")):
        yield host, origin, path, pub, mode


def session_cells():
    for peer, via, hello, mode in itertools.product(SESSION_PEERS, SESSION_VIAS, HELLOS, ("public", "lan")):
        yield peer, via, hello, mode


def setup_app(app, *, owned: bool):
    app.cfg.auto_login = True
    app.cfg.internet_url, app.cfg.internet_port = "https://pub.example", 8443
    app.cfg.public_url = "https://core.example.org"
    if owned:
        app.auth.upsert_device("owner-device", "macos", "我的 Mac")  # 有主人 = 登记过设备（口令已删除）


class FakeWs:
    def __init__(self):
        self.frames: list[dict] = []
        self.closed: int | None = None

    async def send_json(self, f, **kw):
        self.frames.append(f)

    async def send_str(self, s, **kw):
        self.frames.append(json.loads(s))

    async def close(self, code=1000, **kw):
        self.closed = code


def hello_of(kind: str, tokens: dict) -> dict:
    base = {"type": "hello", "stream_modes": ["v2"], "node_id": "n9", "platform": "macos", "last_seq": 0, "proto": 99999}
    if kind == "device":
        return {**base, "access_token": tokens["device"]}
    if kind == "internal":
        return {**base, "access_token": tokens["internal"], "node_id": "vnc-viewer", "platform": "web"}
    if kind == "garbage":
        return {**base, "access_token": "pat_nope"}
    if kind == "core_auth":
        return {**base, "core_auth": {"x": 1}}
    if kind == "claim":
        return {**base, "claim": "nope"}
    if kind == "pairing":
        return {**base, "pairing_token": "nope"}
    return {"type": "ping"}


def summarize_frames(ws: FakeWs) -> str:
    f = ws.frames[0] if ws.frames else {}
    if f.get("type") == "error":
        return f"error:{f['error']['code']}:{ws.closed}"
    if f.get("type") == "hello_ok":
        roster = [r.get("url") for r in f.get("roster", [])]
        return f"hello_ok:{len(roster)}:{hash_roster(roster)}"
    return f"other:{f.get('type')}:{ws.closed}"


def hash_roster(roster: list) -> str:
    import hashlib

    return hashlib.sha1(json.dumps(roster).encode()).hexdigest()[:8]


def same_origin(origin: str | None, host: str) -> str | None:
    return f"http://{host}" if origin == "SAME" else origin


async def drive(adapter, gw, app, out: dict) -> None:
    """跑完全部格子：adapter 负责「这一格交给旧 / 新写法，返回什么」。out 里按格子名记结果。"""
    for owned in (False, True):
        setup_app(app, owned=owned)
        for remote, extra, port in http_cells():
            req = make_req(remote, hdrs(extra, "127.0.0.1:18810"), port)
            out[f"http|owned={owned}|{remote}|{sorted(extra)}|{port}"] = adapter.http(gw, req)
    setup_app(app, owned=True)
    for host, origin, path, pub, mode in gate_cells():
        app.access.set_mode(mode)
        extra = {"CF-Connecting-IP": "1.2.3.4"} if pub else {}
        h = hdrs(extra, host)
        if (o := same_origin(origin, host)) is not None:
            h["Origin"] = o
        req = make_req("127.0.0.1", h, 8000, path)
        out[f"gate|{host}|{origin}|{path}|pub={pub}|{mode}"] = await adapter.gate(gw, req)
    app.access.set_mode("public")
    tokens = {"device": app.auth.login("n1", "macos")["access_token"], "internal": app.auth.login("vnc-viewer", "web", internal=True)["access_token"]}
    for peer, via, hello, mode in session_cells():
        app.access.set_mode(mode)
        ws = FakeWs()

        async def frames():
            await asyncio.sleep(0.05)  # M58 起 hello_ok 经单写者队列发出：给写出一帧的时间，会话结束前别把写任务取消
            return
            yield  # noqa: B901

        noise = b"\x01" * 32 if via.endswith("+noise") else None
        await adapter.session(gw, ws, hello_of(hello, tokens), frames(), peer, via, noise)
        out[f"session|{peer}|{via}|{hello}|{mode}"] = summarize_frames(ws)
    app.access.set_mode("public")
    for c in list(gw.conns):
        gw.conns.discard(c)
