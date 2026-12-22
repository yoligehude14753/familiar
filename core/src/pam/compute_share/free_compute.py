# 官方免费算力入口（MVP A1）：和口令兑换同一条路——开关开着时，「一键使用」拿 Core 配置里的官方口令到官方中继兑换，
# 成为一条 official 的共享来源（model_sources type=share）排到使用顺序第一位；不要账号。
# 开关关着（默认）时客户端完全不展示这个入口（用户 11-10 定：本阶段不开放、不展示）：models.list 不带 free_compute，get 只回 {state:"off"}，use 什么都不改。
# 开关和口令在 <data_dir>/config.toml [free_compute]（每次读，改了不用重启）：
#   enabled = true / false；code = "FAMILIAR-XXXX-XXXX-XXXX-XXXX"（官方口令，不下发给客户端）；（通道地址不在这里：familiar.env 的 PAM_FREE_COMPUTE_RELAY_URL，配置表默认是官方分享通道）；name（来源显示名）
# 环境变量 PAM_FREE_COMPUTE=0 / 1 覆盖 enabled（运维临时关）。
# 用法：state(model_sources) -> 开着 {state:"on", name, id, in_order}、关着 {state:"off"}；await use(model_sources) -> 同 models.share_redeem(add=True) 的结果。
from __future__ import annotations

import os
from typing import TYPE_CHECKING

from ..conf import familiar_env
from ..model import share_relay
from ..conf.config_check import read_section
from ..model.share_receive import norm_code

if TYPE_CHECKING:
    from ..model.model_sources import ModelSources

NAME = "官方免费算力"
NAME_EN = "Official free compute"
ENV = "PAM_FREE_COMPUTE"
KEY_RELAY = "PAM_FREE_COMPUTE_RELAY_URL"  # familiar.env 里的变量名（配置表）


def settings(ms: "ModelSources") -> dict:
    raw = read_section(ms.app.cfg.data_dir, "free_compute")
    on = bool(raw.get("enabled", False))
    env = os.environ.get(ENV, "").strip().lower()
    if env in ("0", "1", "true", "false", "on", "off"):
        on = env in ("1", "true", "on")
    code = str(raw.get("code") or "")
    relay = (familiar_env.get(KEY_RELAY, ms.app.cfg.data_dir).split() or [share_relay.default_url()])[0].rstrip("/")
    return {"enabled": on and bool(norm_code(code)), "code": code, "relay": relay, "name": str(raw.get("name") or "")[:40]}


def _name(ms: "ModelSources", s: dict) -> str:
    if s["name"]:
        return s["name"]
    from ..base import locale

    return NAME_EN if locale.effective(ms.app) == "en" else NAME


def state(ms: "ModelSources") -> dict:
    """给客户端：开关开着 on（可一键使用），已经加过的带 id，in_order = 这条来源开着；关着只回 off（客户端不展示，名字也不给）。"""
    s = settings(ms)
    if not s["enabled"]:
        return {"state": "off"}
    d = ms._load()
    it = next((x for x in d["items"] if x.get("type") == "share" and x.get("official")), None)
    return {"state": "on", "name": _name(ms, s), "id": it["id"] if it else None,
            "in_order": bool(it) and it["id"] not in d["disabled"] and it.get("state") not in ("invalid_token", "revoked", "kicked", "expired")}


async def use(ms: "ModelSources") -> dict:
    s = settings(ms)
    if not s["enabled"]:
        return {"ok": False, "code": "off", "error": "这个入口没有开放"}
    return await ms.share_redeem(s["code"], None, add=True, relay=s["relay"], official=_name(ms, s))


def routes(app) -> list:
    """models.free_compute.get / use：官方免费算力入口（原在 model_sources.routes，搬来让模型来源不向上依赖本模块）。"""
    from ..base.rpc_base import Route

    async def free_get(p, conn):
        return state(app.model_sources)

    async def free_use(p, conn):
        return await use(app.model_sources)

    return [
        Route("models.free_compute.get", free_get, owner="U05-llm", kind="read", audience="internal"),
        Route("models.free_compute.use", free_use, owner="U05-llm", kind="write"),
    ]
