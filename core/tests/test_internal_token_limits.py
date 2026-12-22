# 内部令牌（internal 登录：联调脚本、云端浏览器接管页这类不进设备表的）权限收窄（T-364，原则 26 身份只认凭证）：
# 不能移除设备、批准新设备登录、改联网方式 / 中继；局域网、隧道、公网来的登录不能自带 internal（或内部节点名）就拿到这种令牌，要口令。
import asyncio
from types import SimpleNamespace
from unittest import mock

import pytest
from aiohttp.test_utils import make_mocked_request

from pam.identity.auth import AuthError
from pam.identity import trust
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError



def rpc(app):
    return Rpc(app, asyncio.ensure_future)


def conn(**who):
    return SimpleNamespace(who={"node_id": "n1", "platform": "web", **who}, node_ids=set(), public=False)


@pytest.mark.parametrize("method,params", [
    ("devices.remove", {"node_id": "pix"}),
    ("network.set", {"mode": "lan"}),
    ("relay.enable", {"relay_url": "https://relay.example"}),
    ("relay.disable", {}),
    ("relay.custom.set", {"url": "https://relay.example"}),
])
@pytest.mark.parametrize("who", [{"internal": True}, {"node_id": "vnc-viewer"}, {"node_id": "drv-chat"}])
async def test_internal_token_cannot_change_devices_or_networking(app, method, params, who):
    mode = app.access.mode()
    with pytest.raises(RpcError) as e:
        await rpc(app).call(method, params, conn(**who))
    assert e.value.code == "forbidden"
    assert app.access.mode() == mode


async def test_real_device_still_can(app):
    """对照：用户自己登录的设备照常能调（这里只看不是 forbidden）。"""
    with pytest.raises(RpcError) as e:
        await rpc(app).call("devices.remove", {"node_id": "nope"}, conn())
    assert e.value.code == "not_found"
    with pytest.raises(RpcError) as e:  # 6 位确认的审批方法已删除：报的是 unknown_method，不是 forbidden
        await rpc(app).call("login_requests.decide", {"request_id": "lr_x", "allow": True}, conn())
    assert e.value.code == "unknown_method"


def test_lan_login_cannot_claim_internal(app):
    """局域网来的登录不管自称什么都不是内部身份：口令删了，「带口令就认」的分支跟着消失，只剩本机发起这一条。"""
    app.cfg.auto_login = True
    for kw in ({"internal": True}, {}):
        node = "vnc-viewer" if not kw else "script-1"
        with pytest.raises(AuthError) as e:
            app.auth.login(node, "web", local=False, **kw)
        assert e.value.code == "unauthorized"
    assert app.auth.check_access(app.auth.login("script-2", "web", internal=True)["access_token"])["internal"] is True  # 本机
    plain = app.auth.login("phone-1", "android", local=False)  # 免登录的普通设备登录不受影响
    assert "internal" not in app.auth.check_access(plain["access_token"])
    assert app.auth.device("phone-1") and not app.auth.device("script-1")


def test_lan_internal_login_is_refused_even_with_a_bogus_passphrase(app):
    """旧端还可能带 passphrase 字段：Auth.login 已经没有这个参数，局域网来的 internal 登录照样 unauthorized。"""
    app.cfg.auto_login = True
    with pytest.raises(AuthError) as e:
        app.auth.login("script-1", "web", internal=True, local=False)
    assert e.value.code == "unauthorized"
    assert not app.auth.device("script-1")


def _req(peer: str, headers: dict | None = None, port: int = 8000):
    tr = mock.Mock()
    tr.get_extra_info.side_effect = lambda k, d=None: {"peername": (peer, 50000), "sockname": ("0.0.0.0", port)}.get(k, d)
    return make_mocked_request("POST", "/v1/auth/login", headers=headers or {}, transport=tr)


def test_from_this_machine(app):
    def local(req):
        return trust.origin_of(req, app).this_machine()

    assert local(_req("127.0.0.1"))
    assert local(_req("::1"))
    assert not local(_req("192.168.1.20"))
    assert not local(_req("127.0.0.1", {"X-Pam-Via": "noise"}))  # Noise 隧道转进来的（局域网 / 中继上的端）
    assert not local(_req("127.0.0.1", {"CF-Connecting-IP": "1.2.3.4"}))  # 公网反代
    app.cfg.internet_url, app.cfg.internet_port = "https://pub.example", 8443
    assert not local(_req("127.0.0.1", port=8443))
