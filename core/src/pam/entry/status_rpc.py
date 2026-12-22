# core.status：从 rpc.py 搬来（N18）。rpc.py 只做分发，不 import 领域模块；这个方法要看沙箱开关（procs）、模型服务连通（httpx）、界面策略（design），属于入口外壳的域模块。
# 行为与返回结构不变。

from __future__ import annotations

import asyncio
import logging
import time
import weakref

import httpx

from ..base import design, lifecycle
from ..runtime import procs
from ..conf.config import ROLES, core_version
from ..base.rpc_base import Route, Schema
from .entry_parts import web_build, web_version

log = logging.getLogger(__name__)

RELAY_TTL_S = 30
NOTICE_TTL_S = 60  # 改名迁移的提示扫一次盘要读几个库：一分钟内复用同一份结论，端上每次问 core.status 都不重新探
_relay: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()  # app -> (上次探测的 monotonic 时间, 结果)
_notices: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()  # app -> (上次扫盘的 monotonic 时间, 结论)


def reactions_status() -> dict:
    """core.status.reactions：tray = 长按托盘里的表情（按 policy 下发）；tones = 托盘里每个表情的落地动画色组（red / yellow / blue / accent），
    端上点托盘表情时当场用它做动画，不再自己判断表情；完整选择器里的其他表情等 messages.react 的返回（reaction_summary / reactions[].tone）。"""
    from ..turn.reactions import tone

    tray = [str(e) for e in design.policy("reactions").get("user.tray", ["👍", "❤️", "😂", "😮", "😢", "🙏"])]
    return {"tray": tray, "tones": {e: tone(e) for e in tray}}


def prime_relay(app, ok: bool = True) -> None:
    """把「模型服务可达」的探测结果预先填好（测试不去探真的模型 provider）。"""
    _relay[app] = (time.monotonic(), ok)


_probing: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()  # app -> 正在进行的那一次探测（同一时刻只探一次）


async def _probe(app) -> bool:
    ok = False
    for pv in app.cfg.providers:
        tok = pv.read_token()
        try:
            async with httpx.AsyncClient(timeout=3, trust_env=False) as c:
                r = await c.get(pv.base_url + "/models", headers={"Authorization": f"Bearer {tok}"} if tok else {})
            if r.status_code < 400:
                ok = True
                break
        except httpx.HTTPError:
            continue
    _relay[app] = (time.monotonic(), ok)
    return ok


async def relay_ok(app) -> bool:
    """模型服务可达吗（缓存 RELAY_TTL_S）。缓存过期时几个端同时问 core.status 共用同一次探测，不各探一遍（不通时每个 provider 要等满 3 s）。"""
    at, ok = _relay.get(app, (0.0, False))
    if time.monotonic() - at < RELAY_TTL_S:
        return ok
    t = _probing.get(app)
    if t is None or t.done():
        t = _probing[app] = asyncio.ensure_future(_probe(app))
    return await asyncio.shield(t)


def migration_notices(app) -> list[dict]:
    """改名迁移留下的历史提示（旧包 duplicate/renamed、同机含数据但没被接管的历史数据目录）。
    只读、纯附加：读不出来就是空列表，绝不影响 core.status 本身。结论缓存 NOTICE_TTL_S，端上轮询不重新扫盘。"""
    at, got = _notices.get(app, (0.0, None))
    if got is not None and time.monotonic() - at < NOTICE_TTL_S:
        return got
    try:
        from ..conf.pre_rename_migration import startup_notices

        found: list[dict] = startup_notices(app.cfg.data_dir)
    except Exception as err:  # noqa: BLE001 —— 这只是提示，读不出来就当没有（状态查询不许被它拖死）
        log.warning("改名迁移提示读不出来：%s", err)
        found = []
    _notices[app] = (time.monotonic(), found)
    return found


def web_version_out(gateway) -> dict:
    """设置 › 关于里的「界面版本」：version · sha 来自 web 产物的 version.json，build 是产物构建 hash（index.html 的 sha256 前 12 位，
    和 /v1/health 的 web_build 同一份算法）。sha 相同、只是重新构建过时，靠 build 分清用户手上是哪一份产物；没有 web 产物时三项都是空串。"""
    if not gateway:
        return {"version": "", "sha": "", "build": ""}
    return {**web_version(gateway.web_dir), "build": web_build(gateway.web_dir)}


def routes(app, gateway) -> "list[Route]":
    async def core_status(p: dict, conn) -> dict:
        from ..datalife.data_controls import is_empty  # 空白新库探测归数据生命周期（契约 3），入口外壳只透出

        cfg = app.cfg
        return {"core_id": cfg.core_id, "role": cfg.core_role, "epoch": app.epoch, "host_id": app.keys.host_id, "models": {r: cfg.model_for(r) for r in ROLES},
                "fallback": cfg.fallback, "relay_ok": await relay_ok(app), "peers": [],
                "is_empty": is_empty(app),  # 契约 3：没聊过也没记下任何事；端上据此决定要不要走免校验导入（只读）
                "features": {"diaries": app.modules.enabled("diaries"), "soul_state": app.modules.enabled("soul"), "reactions": True},
                "modules": app.modules.public(),
                # 服务版本（设置 → 关于）：只改了 core / web 时 App 版本不变，靠这两项让用户看到服务端已更新
                "core_version": core_version() if gateway else {"version": "", "sha": ""},
                # web_version 多一个 build（web_build）：老 Core 没有这个字段，端上照旧只显示 version · sha
                "web_version": web_version_out(gateway),
                "reactions": reactions_status(),  # RC-POL-3
                "sandbox_off": procs.sandbox_off(),  # 开发者选项据此写「沙箱已关」
                "migration_notices": migration_notices(app),  # 只读：改名迁移留下的旧包 / 历史数据目录提示（P0-1）
                "services": lifecycle.status(app)}  # 启停登记表各服务的状态（排查用，端上不显示）

    return [Route("core.status", core_status, owner="U25-entry-shell", kind="read",
                  params_schema=Schema())]  # 无参数：端上多带的键是写错了（拼错的键不再被静默忽略）
