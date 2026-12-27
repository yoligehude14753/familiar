# 客户端下发配置（docs/design/hotcfg.md §2）：policies/client.toml（叠覆盖文件）→ hello_ok.client_config = {values, rev}；
# 覆盖文件变了 avatar.PolicyWatch 发 config.updated {values, rev}，端上整份替换、缓存，缺的键用端上打包的默认值。
# 只下发登记过类型的键（SCHEMA）：类型不对、没登记的一律不发，端上不会因为一处手误拿到怪值；空字符串 / 0 是包内的「空」，不发、不报。
# 用法：client_config.snapshot() -> {"values": {...}, "rev": "..."}
from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from ..base import design
from ..mesh.tunnel import DENY

log = logging.getLogger("pam.client_config")
DOMAIN = "client"

# 段 -> 键 -> 类型；text.<语言> 下的键是端上登记的文案 id，值一律是字符串
SCHEMA: dict[str, dict[str, type | tuple[type, ...]]] = {
    "links": {"download": str},
    "route": {"switch_down_max_ratio": (int, float), "switch_down_max_cost_ms": (int, float)},
    # 产物 / 大文件下载与后台预取（docs/design/media-fetch.md）：只有 Android 认；web / Mac 由浏览器自己按 Range 取，不预取
    "media": {"prefetch_max_mb": (int, float), "prefetch_off": bool, "bulk_min_mb": (int, float), "bulk_parallel": int},
    # 隧道里哪些路径不走加密通道：值直接取 tunnel.DENY（Core 是三方一致的唯一来源），不读 client.toml；三个端不再各留一份名单
    "tunnel": {"deny": list},
    # 无限模式（pam.conf.edition）：值取 policies/edition.toml，不读 client.toml
    "edition": {"unrestricted": bool},
    # 跨设备 / 跨 Agent 自主编排：与 edition.unrestricted 是同一个「无限模式」开关，永远下发
    "orchestration": {"unlimited": bool},
}
TEXT_LANGS = ("zh", "en")
_warned: set[str] = set()


def _bad(key: str, why: str) -> None:
    if key not in _warned:
        _warned.add(key)
        log.warning("client.toml 的 %s 不下发：%s", key, why)


def _ok_link(v: str) -> bool:
    return v.startswith("https://") or v.startswith("http://")


def values() -> dict[str, Any]:
    """校验过的整份配置：只留写了值且类型对的键，空段不带。"""
    raw = design.policy(DOMAIN).as_dict()
    out: dict[str, Any] = {}
    for sec, keys in SCHEMA.items():
        if sec in ("tunnel", "edition", "orchestration"):
            continue  # 下面按 tunnel.DENY / policies/edition.toml 填，覆盖文件里写的不认
        got = raw.get(sec)
        if not isinstance(got, dict):
            continue
        keep = {}
        for k, v in got.items():
            want = keys.get(k)
            if v == "" or v is False or (v == 0 and not isinstance(v, bool)):
                continue  # 包内的「空」（空串、0、false）：用端上默认
            if want is None:
                _bad(f"{sec}.{k}", "没登记")
            elif (isinstance(v, bool) and want is not bool) or not isinstance(v, want):
                _bad(f"{sec}.{k}", f"类型不对（{type(v).__name__}）")
            elif sec == "links" and not _ok_link(v):
                _bad(f"{sec}.{k}", "不是 http(s) 链接")
            elif sec in ("route", "media") and not isinstance(v, bool) and v <= 0:
                _bad(f"{sec}.{k}", "要大于 0")
            else:
                keep[k] = v
        if keep:
            out[sec] = keep
    out["tunnel"] = {"deny": list(DENY)}
    # 无限模式：edition.unrestricted 与 orchestration.unlimited 取同一个开关（pam.conf.edition 是唯一来源），永远下发
    from . import edition

    out["edition"] = {"unrestricted": edition.unrestricted()}
    out["orchestration"] = {"unlimited": edition.orchestration_unlimited()}
    text = raw.get("text")
    if isinstance(text, dict):
        tx = {}
        for lang in TEXT_LANGS:
            m = text.get(lang)
            if isinstance(m, dict):
                good = {k: v for k, v in m.items() if isinstance(v, str) and v.strip()}
                for k in set(m) - set(good) - {k for k, v in m.items() if v == ""}:
                    _bad(f"text.{lang}.{k}", "要写非空字符串")
                if good:
                    tx[lang] = good
        if tx:
            out["text"] = tx
    return out


def rev_of(values: dict) -> str:
    return hashlib.sha1(json.dumps(values, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def snapshot() -> dict[str, Any]:
    v = values()
    # features：这一份构建带不带整组 Group（PAM_GROUP，conf/group_variant.py），与 /v1/health 的 features 同一份。
    # 不是用户能改的配置，所以不并进 values、也不算进 rev（rev 只跟 values 走：端上的「配置变了吗」不受构建变体影响）。
    from . import group_variant

    return {"values": v, "rev": rev_of(v), "features": group_variant.summary()}
