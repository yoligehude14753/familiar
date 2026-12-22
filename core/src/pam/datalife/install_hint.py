# 互装建议（proto/CONTRACT.md「装完首屏」home.install_hint）：电脑端在设备表里没有手机时、手机端没有电脑时，首屏放一张可以关掉的建议卡。
# 只数装好的 App：浏览器临时登录（platform=web）不算，除非它其实是 Windows 版（壳里的网页也报 web，但它登记过 agents.ingest.plan）；
# 内部节点（vnc-viewer 等）、已移除的设备本来就不在设备表里。关掉记在 db.kv，跨设备一致，按 want 各记各的。
from __future__ import annotations

import json
from typing import TYPE_CHECKING

from ..identity.auth import default_family
from ..chat.first_screen import HOME_UPDATED
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App

WANTS = ("phone", "computer")
KV_DISMISSED = "install_hint.dismissed.{}"
AGENT_DEVICES = "agent_ingest.devices"  # agent_ingest/remote.py DEVICES_KEY：桌面 App 登记的设备（含 Windows 版）


def _desktop_apps(app: "App") -> set[str]:
    try:
        return set(json.loads(app.db.kv_get(AGENT_DEVICES) or "{}"))
    except (ValueError, TypeError):
        return set()


def installed(app: "App") -> dict:
    """设备表里装了 App 的手机 / 电脑各有没有。"""
    apps = _desktop_apps(app)
    has = {"phone": False, "computer": False}
    for d in app.auth.devices():
        fam = d.get("device_family") or default_family(d.get("platform") or "")
        if fam in has and (d.get("platform") != "web" or d["node_id"] in apps):
            has[fam] = True
    return has


def state(app: "App", want: str) -> dict:
    has = installed(app)[want]
    dismissed = app.db.kv_get(KV_DISMISSED.format(want)) == "1"
    return {"want": want, "has": has, "dismissed": dismissed, "show": not has and not dismissed}


def _want(p: dict) -> str:
    from ..base.rpc_base import RpcError

    w = p.get("want")
    if w not in WANTS:
        raise RpcError("bad_request", "want 取 phone / computer")
    return w


def routes(app) -> "list[Route]":

    async def get(p, conn):
        return state(app, _want(p))

    async def dismiss(p, conn):
        w = _want(p)
        app.db.kv_set(KV_DISMISSED.format(w), "1")
        app.bus.emit(HOME_UPDATED, {"change": "install_hint"})
        return state(app, w)

    return [
        Route("home.install_hint", get, owner="U01-util", kind="read"),
        Route("home.install_hint.dismiss", dismiss, owner="U01-util", kind="write")]
