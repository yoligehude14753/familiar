# 热配置的只读视图（docs/design/hotcfg.md §3）：现在生效的参数覆盖文件（<data_dir>/design/policies/*.toml）有哪些、改了哪些键、Core 吃没吃上。
# RPC config.overrides（登录后可用，开发者选项显示）给完整内容；/v1/health.design_overrides 只给每个文件的内容指纹和吃没吃上，
# 且只给本机回环直连的请求（gateway.h_health 按 trust.Origin.this_machine 判断）：ops/hotcfg.sh 写完在各台上走回环拿它核对「Core 读到的正是刚写的那份」。
# 用法：hotcfg.overrides() -> {design_dir, overrides: [...], features: [...], client_config: {...}}；hotcfg.fingerprints() -> {相对路径: {sha, applied}}
from __future__ import annotations

import hashlib
import tomllib
from pathlib import Path
from typing import Any

from ..base import design
from ..base.rpc_base import Route

POLICY_DIR = "policies"


def _files() -> list[tuple[str, Path]]:
    dd = design.design_dir()
    d = dd / POLICY_DIR if dd else None
    if d is None or not d.is_dir():
        return []
    return [(f"{POLICY_DIR}/{p.name}", p) for p in sorted(d.glob("*.toml")) if p.is_file() and not p.name.startswith(".")]


def _applied(rel: str, path: Path) -> tuple[bool, str | None]:
    """Core 合参数时有没有用上这份覆盖：领域名合法、包里有这个领域、单元可覆盖、能解析——design.policy 的来源里有它就是用上了。"""
    domain = Path(rel).stem
    try:
        pol = design.policy(domain)
    except ValueError as e:
        return False, str(e)
    if not (design.PROMPTS_DIR / rel).is_file():
        return False, "包里没有这个领域，没有代码读它，多半写错了文件名"
    if str(path) in pol.sources:
        return True, None
    try:
        tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        return False, f"读不了：{e}"
    return False, "这个单元是 editable = false"


def _keys(d: dict, prefix: str = "") -> list[str]:
    out = []
    for k, v in d.items():
        key = f"{prefix}.{k}" if prefix else str(k)
        out.extend(_keys(v, key) if isinstance(v, dict) and v else [key])
    return out


def overrides() -> dict[str, Any]:
    """开发者选项：每个参数覆盖文件改了哪些键、值是什么、Core 吃没吃上；后台功能总开关的现状；下发给端上的配置。"""
    from . import client_config, switches

    rows = []
    for rel, p in _files():
        ok, err = _applied(rel, p)
        try:
            values = tomllib.loads(p.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            values = {}
        rows.append({"domain": Path(rel).stem, "path": str(p), "applied": ok, "error": err, "keys": _keys(values), "values": values})
    dd = design.design_dir()
    return {"design_dir": str(dd) if dd else None, "overrides": rows,
            "features": switches.listing(), "client_config": client_config.snapshot()}


def fingerprints() -> dict[str, dict[str, Any]]:
    """/v1/health.design_overrides：{相对路径: {sha: 文件内容 sha1 前 12 位, applied}}，不带内容。"""
    out = {}
    for rel, p in _files():
        try:
            sha = hashlib.sha1(p.read_bytes()).hexdigest()[:12]
        except OSError:
            continue
        out[rel] = {"sha": sha, "applied": _applied(rel, p)[0]}
    return out


def routes(app) -> "list[Route]":
    async def config_overrides(p, conn):
        return overrides()

    return [Route("config.overrides", config_overrides, owner="U02-config-switch", kind="read")]
