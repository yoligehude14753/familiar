# B28（C10-03/04/06/07/08）：这些接口原来没有「只给本人设备」的校验，内部登录（VNC 查看器、联调脚本，含本机回环）、
# 混合模式对端都能调。这里只验「身份检查先于任何动作」：非本人设备一律 forbidden；本人设备和进程内调用不被身份检查拦。
import asyncio
from types import SimpleNamespace

import pytest

from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc
from pam.identity import trust

LOOPBACK = trust.conn_origin("127.0.0.1", False, "lan")
LAN = trust.conn_origin("192.168.1.9", False, "lan")
OWNER = {"node_id": "mac-1", "platform": "macos", "display_name": "mac"}
INTERNAL = {"node_id": "script-1", "platform": "web", "internal": True}
VNC = {"node_id": "vnc-viewer", "platform": "web"}
CORE = {"node_id": "core-1", "platform": "core"}

SITES = [
    ("proactive.work.list", {}),
    ("proactive.work.get", {"work_id": "pwk_x"}),
    ("proactive.work.feedback", {"work_id": "pwk_x", "action": "thumbs_up"}),
    ("proactive.work.reopen", {"kind": "nope"}),
    ("proactive.triggers.run_now", {}),
    ("models.discover", {}),
    ("models.adopt", {"base_url": "http://127.0.0.1:1/v1"}),
    ("models.autosetup", {}),
    ("models.test", {"base_url": "http://127.0.0.1:1/v1", "model": "m"}),
    ("models.upstream_models", {"base_url": "http://127.0.0.1:1/v1"}),
    ("models.set", {}),
    ("models.remove", {"id": "x"}),
    ("data.backups.list", {}),
    ("data.backups.delete", {"backup_id": "bak_none"}),
    ("data.imports.delete", {"import_id": "imp_none"}),
    ("devices.purge_data", {"node_id": "pix"}),
    ("background.budget", {"cloud_daily_tokens": 0}),
]


def conn(who, origin=None):
    return SimpleNamespace(who=who, platform=who.get("platform") or "", node_ids=set(), public=False, origin=origin)


async def outcome(app, method, params, c):
    try:
        await Rpc(app, asyncio.ensure_future).call(method, params, c)
    except RpcError as e:
        return e.code
    except Exception as e:
        return type(e).__name__
    return "ok"


@pytest.mark.parametrize("method,params", SITES)
@pytest.mark.parametrize("who", [INTERNAL, VNC, CORE], ids=["internal", "vnc", "core"])
async def test_non_owner_is_refused(app, method, params, who):
    for origin in (LAN, LOOPBACK, None):
        assert await outcome(app, method, params, conn(who, origin)) in ("forbidden", "denied"), (method, origin)


@pytest.mark.parametrize("method,params", [s for s in SITES if s[0] in ("proactive.work.list", "data.backups.list", "proactive.work.reopen", "data.backups.delete", "data.imports.delete", "devices.purge_data", "models.remove")])
async def test_owner_and_in_process_pass_identity_check(app, method, params):
    assert await outcome(app, method, params, conn(OWNER, LAN)) != "forbidden"
    assert await outcome(app, method, params, None) != "forbidden"
