# core.status：从 rpc.py 搬来（N18）。rpc.py 只做分发，不 import 领域模块；这个方法要看沙箱开关（procs）、模型服务连通（httpx）、界面策略（design），属于入口外壳的域模块。
# 行为与返回结构不变。

from __future__ import annotations

import asyncio
import logging
import time
import weakref
from collections.abc import Callable

import httpx

from ..base import design, lifecycle
from ..runtime import procs
from ..conf.config import ROLES, core_version
from ..base.rpc_base import Route, RpcError, Schema
from ..store.db import CONTROL_READ_SECONDS, ControlReadBusy
from .entry_parts import _apply_modules_prefetch, _modules_prefetch, web_build, web_version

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
_scanning: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()  # app -> 正在读取的迁移提示


async def _probe(app) -> bool:
    ok = False
    for pv in app.cfg.providers:
        async with asyncio.timeout(CONTROL_READ_SECONDS):
            tok = await app.job_manager.thread(pv.read_token, kind="core_status", name="core.status.provider")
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
        t = _probing[app] = app.job_manager.spawn(_probe(app), name="core.status.relay")
    return await asyncio.shield(t)


async def _scan_notices(app) -> list[dict]:
    try:
        from ..conf.pre_rename_migration import startup_notices

        found = await app.job_manager.thread(startup_notices, app.cfg.data_dir, kind="migration", name="core.status.migration")
    except Exception as err:  # noqa: BLE001 —— 这只是提示，读不出来就当没有（状态查询不许被它拖死）
        log.warning("改名迁移提示读不出来：%s", err)
        found = []
    _notices[app] = (time.monotonic(), found)
    return found


async def migration_notices(app) -> list[dict]:
    """迁移探测会检查历史目录和数据库。缓存和在途请求只在循环内更新，取消一个轮询不影响其他等待者。"""
    at, got = _notices.get(app, (0.0, None))
    if got is not None and time.monotonic() - at < NOTICE_TTL_S:
        return got
    task = _scanning.get(app)
    if task is None or task.done():
        task = _scanning[app] = app.job_manager.spawn(_scan_notices(app), name="core.status.migration")
    try:
        async with asyncio.timeout(CONTROL_READ_SECONDS):
            return await asyncio.shield(task)
    except TimeoutError:
        # 迁移线程正忙时先省略提示，保留在途扫描，后续轮询能拿到真实结果。
        return []


def web_version_out(gateway) -> dict:
    """设置 › 关于里的「界面版本」：version · sha 来自 web 产物的 version.json，build 是产物构建 hash（index.html 的 sha256 前 12 位，
    和 /v1/health 的 web_build 同一份算法）。sha 相同、只是重新构建过时，靠 build 分清用户手上是哪一份产物；没有 web 产物时三项都是空串。"""
    if not gateway:
        return {"version": "", "sha": "", "build": ""}
    return {**web_version(gateway.web_dir), "build": web_build(gateway.web_dir)}


def _status_files(app, gateway, probe: Callable[[], str | None]) -> dict:
    from ..datalife.data_controls import is_empty

    return {"core_version": core_version() if gateway else {"version": "", "sha": ""},
            "web_version": web_version_out(gateway), "reactions": reactions_status(),
            "is_empty": is_empty(app, probe=probe)}


def _status_data(app) -> tuple[str, Callable[[], str | None], dict]:
    from ..datalife.data_controls import user_data_probe

    # epoch 和空库判据取同一份快照，文件在归还连接后查。导入仍由 data.import 重新校验。
    with app.db.snapshot():
        return app.epoch, user_data_probe(app), _modules_prefetch(app)


def routes(app, gateway) -> "list[Route]":
    async def core_status(p: dict, conn) -> dict:
        cfg = app.cfg
        try:
            relay = await relay_ok(app)
            notices = await migration_notices(app)
            epoch, probe, prefetch = await app.db.control_read(_status_data, app)
            _apply_modules_prefetch(app, prefetch)
            # 模式切换结算和模块缓存仍归事件循环；先读完，避免验包耗时让缓存再次过期。
            features = {"diaries": app.modules.enabled("diaries"), "soul_state": app.modules.enabled("soul"), "reactions": True}
            modules = app.modules.public()
            async with asyncio.timeout(CONTROL_READ_SECONDS):
                files = await app.job_manager.thread(_status_files, app, gateway, probe, kind="core_status", name="core.status.files")
        except (ControlReadBusy, TimeoutError) as exc:
            raise RpcError("busy", "暂时无法确认数据状态，请稍后再试") from exc
        return {"core_id": cfg.core_id, "role": cfg.core_role, "epoch": epoch, "host_id": app.keys.host_id, "models": {r: cfg.model_for(r) for r in ROLES},
                "fallback": cfg.fallback, "relay_ok": relay, "peers": [],
                "is_empty": files["is_empty"],
                "features": features,
                "modules": modules,
                "core_version": files["core_version"],
                "web_version": files["web_version"],
                "reactions": files["reactions"],
                "sandbox_off": procs.sandbox_off(),  # 开发者选项据此写「沙箱已关」
                "migration_notices": notices,
                "services": lifecycle.status(app)}  # 启停登记表各服务的状态（排查用，端上不显示）

    return [Route("core.status", core_status, owner="U25-entry-shell", kind="read",
                  params_schema=Schema())]  # 无参数：端上多带的键是写错了（拼错的键不再被静默忽略）
