# 年度报告包门面：只做惰性导出，不放实现（扫描贵，import 不该触发扫盘）。
# 口径与接口见 CONTRACT-v4.2.md：§4（三个原生 LLM kind）+ §6（各模块的对外形状）
from __future__ import annotations

from .types import Session, Usage, human_tokens, human_usd, pct, to_json

__all__ = ["Session", "Usage", "human_tokens", "human_usd", "pct", "to_json", "scan", "generate"]


def scan(*args, **kwargs):
    """扫盘出 Census（转发 census.scan；延迟 import，避免 import pam 时拉起解析层）。"""
    from .census import scan as _scan

    return _scan(*args, **kwargs)


def generate(*args, **kwargs):
    """一次生成一份年终总结（转发 census + narrative + render 的编排入口）。"""
    from .rpc import generate as _generate

    return _generate(*args, **kwargs)
