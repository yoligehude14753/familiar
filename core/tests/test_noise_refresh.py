"""Noise WS 长期刷新令牌（总控文档 §三 契约 2）：出门超过 12 小时、HTTP /v1/auth/refresh 也够不着时，
客户端直接在 Noise 通道的首帧 hello 上带 refresh_token（不带 access_token）换一对新令牌；刷新令牌也过期了就自动
再用 device_secret 重连一次。两侧都只认 Noise 通道，明文 WS 不认这两种凭据。
规则（identity/trust.py parse_hello_credential + authenticate、entry/gateway.py session）：
- 凭据互斥：refresh_token / device_secret 不能和 access_token 或别的凭据同时出现（4401 unauthorized）；
- 换到的登录结果随既有 hello_ok.auth 回 {access_token, refresh_token, expires_in, device_secret?, roster, core_pub, host_id, node_id?}；
- bound 不是这台 Familiar → 4412 wrong_core 且不动凭据；被移除的设备 → 拒签，不回任何令牌。
运行：cd core && uv run pytest -q tests/test_noise_refresh.py
依赖：本机网关（aiohttp TestServer）+ 真实 Noise_XX 握手；FakeLLM，不连外网。
"""
import json
import secrets

import pytest

from pam.entry import gateway as gw_mod
from test_gateway import client, login  # noqa: F401  client 是夹具
from test_hello_handshake_matrix import noise_hello, plain_hello

# 聊天连接的读者声明（store/stream_v2.py）：刷新出来的会话是正常聊天连接，跟别的连接一样要声明
CHAT = {"stream_modes": ["v2"], "connection_role": "reader"}
OTHER_HOST_ID = "aaaaaaaabbbbbbbb"  # 另一台 Familiar 的 host_id 形状（identity/auth.py HOST_ID_RE）


def _hello(**fields) -> dict:
    return {"type": "hello", "node_id": "phone-road", "platform": "android", "display_name": "在外面的手机",
            "device_family": "phone", "last_seq": 0, **CHAT, **fields}


def _no_token_leak(first: dict) -> None:
    """被拒的握手一个令牌都不许带回来（含 auth 段）。"""
    assert "auth" not in first, first
    text = json.dumps(first)
    assert "pat_" not in text and "prt_" not in text and "pds_" not in text, text


async def test_noise_refresh_rotates_tokens(client, app):
    """带 refresh_token 的 Noise hello：回包里是全新的一对令牌，旧刷新令牌当场作废（旋转）。"""
    app.cfg.auto_login = False
    old = await login(client, app, node_id="phone-road", platform="android")
    first, close_code, _ = await noise_hello(client, _hello(refresh_token=old["refresh_token"], bound=app.keys.host_id))
    assert first["type"] == "hello_ok" and close_code is None, first
    auth = first["auth"]
    assert auth["access_token"].startswith("pat_") and auth["refresh_token"].startswith("prt_")
    assert auth["access_token"] != old["access_token"] and auth["refresh_token"] != old["refresh_token"]
    assert auth["expires_in"] == old["expires_in"] and auth["roster"] and auth["host_id"] == app.keys.host_id
    assert auth["core_pub"] == app.keys.pub_b64
    assert app.auth.check_access(auth["access_token"])["node_id"] == "phone-road"
    assert "access_token" not in {k: v for k, v in first.items() if k != "auth"}  # 令牌只在 hello_ok.auth 里回
    # 旋转：同一枚刷新令牌再用一次就过期（端上回包丢在路上时照契约 2 退到 device_secret）
    again, code, _ = await noise_hello(client, _hello(refresh_token=old["refresh_token"]))
    assert again["type"] == "error" and again["error"]["code"] == "unauthorized" and code == 4401, again
    _no_token_leak(again)


async def test_expired_refresh_falls_back_to_device_secret(client, app):
    """刷新令牌也过期：端按契约 2 再用 device_secret 重连一次，换回一对新令牌（旧的 access 已不能用了）。"""
    app.cfg.auto_login = False
    old = await login(client, app, node_id="phone-road", platform="android")
    first, code, _ = await noise_hello(client, _hello(refresh_token="prt_expired-on-the-road"))
    assert first["type"] == "error" and first["error"]["code"] == "unauthorized" and code == 4401, first
    _no_token_leak(first)
    # 重装后 node_id 丢了一半：device_secret 以凭据里记的 node_id 为准，回包让它改回来
    second, code2, _ = await noise_hello(client, _hello(device_secret=old["device_secret"], node_id="phone-road-reinstalled"))
    assert second["type"] == "hello_ok" and code2 is None, second
    auth = second["auth"]
    assert auth["node_id"] == "phone-road"
    assert auth["access_token"] != old["access_token"] and auth["refresh_token"] != old["refresh_token"]
    assert auth["device_secret"].startswith("pds_") and auth["device_secret"] != old["device_secret"]  # 凭据跟着换一张
    assert app.auth.check_access(auth["access_token"])["node_id"] == "phone-road"
    assert app.auth.check_access(old["access_token"])  # 旧 access 到期前照旧有效（换令牌不是吊销）
    third, code3, _ = await noise_hello(client, _hello(device_secret=auth["device_secret"]))  # 新凭据自己也能用
    assert third["type"] == "hello_ok" and code3 is None, third


@pytest.mark.parametrize("field", ["refresh_token", "device_secret"])
async def test_wrong_bound_replies_wrong_core_without_spending_credential(client, app, field):
    """bound 是另一台 Familiar：4412 wrong_core 并告诉端真正的 host_id；两种凭据都不消费、不签任何令牌。"""
    app.cfg.auto_login = False
    old = await login(client, app, node_id="phone-road", platform="android")
    first, code, _ = await noise_hello(client, _hello(**{field: old[field]}, bound=OTHER_HOST_ID))
    assert first["type"] == "error" and first["error"]["code"] == "wrong_core" and code == 4412, first
    assert first["error"]["host_id"] == app.keys.host_id
    _no_token_leak(first)
    retry, code2, _ = await noise_hello(client, _hello(**{field: old[field]}, bound=app.keys.host_id))
    assert retry["type"] == "hello_ok" and code2 is None, retry  # 凭据还在，回到这台就能换


@pytest.mark.parametrize("field,code", [("refresh_token", "device_removed"), ("device_secret", "unauthorized")])
async def test_removed_device_gets_no_tokens(client, app, field, code):
    """设备已被移除：刷新令牌按移除标记回 device_removed，设备凭据随移除一起废（不认）。
    两条路都不签令牌——移除过的设备只能重新走加入链接。"""
    app.cfg.auto_login = False
    old = await login(client, app, node_id="phone-road", platform="android")
    app.auth.remove_device("phone-road")
    first, close_code, _ = await noise_hello(client, _hello(**{field: old[field]}))
    assert first["type"] == "error" and first["error"]["code"] == code and close_code == 4401, first
    _no_token_leak(first)


@pytest.mark.parametrize("field", ["refresh_token", "device_secret"])
async def test_plain_ws_rejects_road_credentials(client, app, field):
    """明文 /v1/ws 不许用这两种凭据（它们等于长期通行证）：4401 unauthorized，且不消费——同一枚改走 Noise 照样能用。"""
    app.cfg.auto_login = False
    old = await login(client, app, node_id="phone-road", platform="android")
    first, close_code = await plain_hello(client, _hello(**{field: old[field]}))
    assert first["type"] == "error" and first["error"]["code"] == "unauthorized" and close_code == 4401, first
    assert "Noise" in first["error"]["message"]
    _no_token_leak(first)
    second, code2, _ = await noise_hello(client, _hello(**{field: old[field]}))
    assert second["type"] == "hello_ok" and code2 is None, second


@pytest.mark.parametrize("extra", [{"access_token": "pat_whatever"}, {"device_secret": "pds_whatever"}, {"claim": "whatever-claim"}])
async def test_credential_kinds_stay_exclusive(client, app, extra):
    """凭据互斥：refresh_token 不能和 access_token / device_secret / claim 同时出现，直接 4401，什么都不兑换。"""
    app.cfg.auto_login = False
    old = await login(client, app, node_id="phone-road", platform="android")
    first, close_code, _ = await noise_hello(client, _hello(refresh_token=old["refresh_token"], **extra))
    assert first["type"] == "error" and first["error"]["code"] == "unauthorized" and close_code == 4401, first
    assert first["error"]["message"] == "hello 只能带一种凭据"
    _no_token_leak(first)
    retry, code2, _ = await noise_hello(client, _hello(refresh_token=old["refresh_token"]))  # 没被消费
    assert retry["type"] == "hello_ok" and code2 is None, retry


class _RecordingSender:
    """中继虚拟连接的发送端（gateway_conn.Conn 只用到 send_str / closed / close）。"""

    def __init__(self):
        self.frames: list[dict] = []
        self.close_code: int | None = None
        self.closed = False

    async def send_str(self, text):
        self.frames.append(json.loads(text))

    async def close(self, code=1000):
        self.closed = True
        self.close_code = code


async def test_relay_route_does_not_hand_out_local_addresses(client, app):
    """经中继进来（D12 的真实场景）：来源不是这台电脑，回包名册里不带本机回环入口，令牌照发。"""
    app.cfg.auto_login = False
    app.cfg.public_url = "https://fam.example"  # 有一台真在外面的设备才用得上的入口
    old = await login(client, app, node_id="phone-road", platform="android")

    async def no_frames():
        return
        yield

    sender = _RecordingSender()
    await client.gw.session(sender, _hello(refresh_token=old["refresh_token"]), no_frames(), "127.0.0.1", True, "relay+noise",
                            noise_pub=secrets.token_bytes(32))
    first = sender.frames[0]
    assert first["type"] == "hello_ok", first
    roster = first["auth"]["roster"]
    assert {item["kind"] for item in roster} >= {"public"} and all(item["kind"] != "local" for item in roster), roster
    assert app.auth.check_access(first["auth"]["access_token"])["node_id"] == "phone-road"


# ---------- BUG-49（同文件顺手）：[gateway] web_dir 写 web 根还是写产物目录，都落到同一份前端 ----------
def test_resolve_web_dir_accepts_web_root_and_dist(app, tmp_path):
    src = tmp_path / "web"
    (src / "dist").mkdir(parents=True)
    (src / "index.html").write_text("<html>vite 源入口</html>")
    (src / "dist" / "index.html").write_text("<html>构建产物</html>")
    assert gw_mod.resolve_web_dir(app, str(src)) == src / "dist"  # 配置写 web 根：构建产物在 dist 就用 dist
    assert gw_mod.resolve_web_dir(app, str(src / "dist")) == src / "dist"  # 配置本来就写产物目录：原样
    (src / "dist" / "index.html").unlink()
    assert gw_mod.resolve_web_dir(app, str(src)) == src  # 还没构建：照旧指 web 根（网关回「还没构建」占位页）
