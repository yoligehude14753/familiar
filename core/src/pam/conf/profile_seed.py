# 新数据目录的默认值种子：配置档（profiles/<档>.toml 的 [defaults]）编译出 seed，随包放在 core/BUILD_INFO.json 的 "seed"；
# Core 在「新建 config.toml」那一刻把它叠到 DEFAULT_TOML 上，并把策略类默认写成 <数据目录>/design/policies/<领域>.toml（只含与包内默认不同的键）。
# 只管新数据目录：已有 config.toml 的老用户一个字都不动（旧配置缺键读成旧行为，见 config.py 的 Config 默认值）。包里没有 seed（开发树、测试）= 用 DEFAULT_TOML 本身（即 open 档的值）。
# 值的唯一来源是 profiles/*.toml；core/tests/test_profile_seed.py 核对 DEFAULT_TOML 与 open 档的 seed 一致、各档的键都真实存在。
# 依赖：标准库 + pam.base.design（序列化）。
from __future__ import annotations

import json
import os
from pathlib import Path

from ..base import respath
from .familiar_env import write_file
from .tomledit import set_table_value

SEED_ENV = "PAM_PROFILE_SEED"  # 测试 / 调试：指向一份 BUILD_INFO 形状的 JSON，覆盖随包那份
HEADER = ("# 新数据目录按配置档写入的默认值（只含与包内默认不同的键）。改这个文件、设置页或 ops/hotcfg 的写入都叠在包内默认之上；\n"
          "# 老数据目录不会被重写。来源：profiles/<档>.toml 的 [defaults]，说明见 profiles/schema.md。\n")


def build_info(path: Path | None = None) -> dict:
    p = path or (Path(os.environ[SEED_ENV]) if os.environ.get(SEED_ENV) else respath.core_dir() / "BUILD_INFO.json")
    try:
        v = json.loads(p.read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def packaged_seed(path: Path | None = None) -> dict:
    """{"config": {表: {键: 值}}, "policies": {领域: {表: {键: 值}}}}；没有 seed 返回 {}。"""
    s = build_info(path).get("seed")
    return s if isinstance(s, dict) else {}


def profile_id(path: Path | None = None) -> str:
    """本包的配置档 id（open / official-cn / official-global / internal）；没写 = 空串（开发树）。"""
    v = build_info(path).get("profile_id")
    return v if isinstance(v, str) else ""


def seed_config_text(text: str, seed: dict | None = None) -> str:
    """把 seed["config"] 逐键叠到 config.toml 文本上；seed 缺省取随包的。"""
    cfg = (packaged_seed() if seed is None else seed).get("config") or {}
    for table, kv in cfg.items():
        for key, value in kv.items():
            text = set_table_value(text, table, key, value)
    return text


def write_policy_seed(data_dir: Path, seed: dict | None = None) -> list[str]:
    """把 seed["policies"] 写成 <数据目录>/design/policies/<领域>.toml；文件已存在不动（返回写了哪几个）。"""
    from ..base import design

    pols = (packaged_seed() if seed is None else seed).get("policies") or {}
    wrote: list[str] = []
    for domain, doc in pols.items():
        p = data_dir / "design" / "policies" / f"{domain}.toml"
        if p.exists() or not isinstance(doc, dict) or not doc:
            continue
        write_file(p, design.dump_toml(doc, HEADER))
        wrote.append(domain)
    return wrote


def write_config(path: Path, text: str, *, new: bool) -> None:
    """Write both halves of first-run configuration, or only update an existing config."""
    if new:
        # config.toml is the first-run marker. Leave it absent if policy seeding fails.
        write_policy_seed(path.parent)
    mode = 0o600 if new else path.stat().st_mode & 0o777
    write_file(path, text, mode=mode)
