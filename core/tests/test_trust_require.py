# trust.require（M36）：「只给本人设备」9 处和改权限状态的 7 个接口，分别用本人设备、内部登录、Familiar 身份、进程内调用去调，结论一致：
# 本人设备放行；内部登录、Familiar 身份拒；进程内放行（改通道、登出等原来就拒进程内的除外）。批审批卡另有一个例外：本机回环的内部登录放行。
import asyncio
from types import SimpleNamespace

import pytest

from pam.identity import trust
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

import trust_table_cases as T


def rpc(app):
    return Rpc(app, asyncio.ensure_future)


def conn(who, origin=None):
    return SimpleNamespace(who=who, platform=who.get("platform") or "", node_ids=set(), public=False, origin=origin)


LOOPBACK = trust.conn_origin("127.0.0.1", False, "lan")
LAN = trust.conn_origin("192.168.1.9", False, "lan")
PUBLIC = trust.conn_origin("127.0.0.1", True, "edge")  # 反代转进来的回环：不算本机

OWNER = {"node_id": "mac-1", "platform": "macos", "display_name": "mac"}
INTERNAL = {"node_id": "script-1", "platform": "web", "internal": True}
VNC = {"node_id": "vnc-viewer", "platform": "web"}
CORE = {"node_id": "core-1", "platform": "core"}

# C 表（devices.remove 等四个接口原来就只给本人设备，一并列上）；login_requests.decide / auth.passphrase.set 随口令一起删了，不再列
C_SITES = [
    ("devices.remove", {"node_id": "pix"}),
    ("network.set", {"mode": "public"}),
    ("relay.disable", {}),
    ("devices.pairing.create", {}),
    ("modules.set", {"id": "nope", "enabled": True}),
    ("modules.reset", {}),
    ("modules.undo", {"presentation_id": "x"}),
    ("models.engine_progress", {}),
    ("models.engine_start", {"kind": "vllm"}),
    ("proactive.card.inject", {"seen": "a", "did": "b"}),
    ("proactive.replay", {}),
    ("machine.uninstall", {}),
    ("data.backups.download", {"backup_id": "bak_none"}),
]
# D：7 个改权限状态的接口
D_SITES = [
    ("approval.decide", {"approval_id": "apr_none", "decision": "allow_once"}),
    ("approvals.delete", {"approval_id": "apr_none"}),
    ("grants.revoke", {"grant_id": "g_none"}),
    ("models.bg_paid.set", {"on": True}),
    ("share.revoke", {"share_id": "s_none"}),
    ("share.kick", {"share_id": "s_none", "member_id": "m"}),
]
ALL = C_SITES + D_SITES


@pytest.fixture(autouse=True)
def _no_engine_probe(monkeypatch):
    """C 表里的 models.engine_start 会真去探端口、跑 detect_engines.sh：这些用例只看身份检查，探测结果给空的（走到「没有停着的引擎」）。"""
    from pam.model import engines

    async def discover(app, lan=False):
        return {"engines": [], "machine": {}, "scanned_lan": bool(lan), "ms": 0}

    monkeypatch.setattr(engines, "discover", discover)


async def outcome(app, method, params, c):
    try:
        await rpc(app).call(method, params, c)
    except RpcError as e:
        return e.code
    except Exception as e:  # 通过了身份检查之后各接口自己的失败（参数、不存在）都算放行
        return type(e).__name__
    return "ok"


@pytest.mark.parametrize("method,params", [m for m in ALL if m[0] != "devices.pairing.create"])  # 加入码另要这台设备在库里登记过
async def test_owner_device_passes_the_identity_check(app, method, params):
    assert await outcome(app, method, params, conn(OWNER, LAN)) != "forbidden"


@pytest.mark.parametrize("method,params", ALL)
@pytest.mark.parametrize("who", [INTERNAL, VNC], ids=["internal", "vnc"])
async def test_internal_login_is_refused_except_local_ops_approving(app, method, params, who):
    for origin in (LAN, PUBLIC, None):
        assert await outcome(app, method, params, conn(who, origin)) == "forbidden", (method, origin)
    local = await outcome(app, method, params, conn(who, LOOPBACK))
    if method == "approval.decide":
        assert local != "forbidden"  # 本机回环的内部登录保留批卡能力（运维 / 调试入口）
    else:
        assert local == "forbidden"  # 其余 6 个接口和 C 表各处不放宽


@pytest.mark.parametrize("method,params", ALL)
async def test_core_peer_is_refused(app, method, params):
    assert await outcome(app, method, params, conn(CORE, LAN)) in ("forbidden", "denied")


@pytest.mark.parametrize("method,params", [m for m in ALL if m[0] not in ("devices.pairing.create", "relay.disable")])
async def test_in_process_call_passes(app, method, params):
    """进程内调用（命令行、工具层，conn 为 None）照旧放行；改通道、生成加入码这两处原来就拒进程内，另测。"""
    assert await outcome(app, method, params, None) != "forbidden"


async def test_relay_and_pairing_keep_refusing_in_process_calls(app):
    for method, params in (("relay.enable", {"relay_url": "https://relay.example"}), ("devices.pairing.create", {})):
        assert await outcome(app, method, params, None) == "forbidden"


def test_roles_unit():
    assert trust.allows(None, "owner_device") and trust.allows(OWNER, "owner_device") and not trust.allows(INTERNAL, "owner_device")
    assert not trust.allows(VNC, "owner_device") and not trust.allows(CORE, "owner_device") and trust.allows(CORE, "core_peer")
    assert trust.allows(INTERNAL, "owner_device_or_local_ops", origin=LOOPBACK)
    assert not trust.allows(INTERNAL, "owner_device_or_local_ops", origin=PUBLIC)
    assert not trust.allows(CORE, "owner_device_or_local_ops", origin=LOOPBACK)
    with pytest.raises(ValueError):
        trust.allows(OWNER, "nope")
    with pytest.raises(RpcError):
        trust.require(INTERNAL, "owner_device")


def test_origin_is_the_only_reader_of_forwarding_headers(app):
    """回环的内部登录要「来自本机」才算运维入口：带转发头 / 隧道头 / 落在公网口上的回环都不算。"""
    for extra, port, want in (({}, 8000, True), ({"X-Pam-Via": "noise"}, 8000, False), ({"X-Forwarded-For": "1.1.1.1"}, 8000, False), ({}, 8443, False)):
        app.cfg.internet_url, app.cfg.internet_port = "https://pub.example", 8443
        o = trust.origin_of(T.make_req("127.0.0.1", T.hdrs(extra, "127.0.0.1:1"), port), app)
        assert trust.allows(INTERNAL, "owner_device_or_local_ops", origin=o) is want, (extra, port)
