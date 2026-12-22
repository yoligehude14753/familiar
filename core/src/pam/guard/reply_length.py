# 回复篇幅的硬口径（L2-PERSONA-LENGTH）：一条回复几句话、几个字，在这里算一次，和他看到的、评测判的一致。
# 参数在 policies/reply.toml [length]：档位 brief / standard / detailed（名字和上限跟评测 v3 的 LENGTH_PROFILES 同名同数），
#   explicit_max_sentences 是用例逐条钉的显式句数上限（优先于档位，0 = 没钉）。
# 数法照判据侧抄（eval/golden/v3/axes.py 的 _sentences / _chars）：句末标点或换行都算句子边界；
#   字数只数非空白字符（换行、缩进不吃预算）。两个上限同时给了时，两个都超才算超（「不超过十句或三百字」）。
# 用法：measure(body) -> {"sentences", "chars"}；limit(profile) -> {"max_sentences", "max_chars"}；
#   check(body, profile=None, max_sentences=0) -> {"ok", "over", "sentences", "chars", "limit"}；
#   trim(body, profile=None, max_sentences=0) -> 收敛到上限内的文本（在句子边界上收，不硬截半句）。
# 只做判定和收敛，不改写：产品侧讲短的那句话在 prompts/blocks/shared/writing_style（提示词），这里供核对与测试用。
from __future__ import annotations

import re
from typing import Any

from ..base import design

DEFAULT_BOUNDARY = "[。！？!?\n]+"


def _pol(policy: Any = ...) -> Any:
    """policy 缺省（不传，或老调用点显式传 None）→ 用 policies/reply.toml 的 [reply]。

    默认值写成 `...` 而不是 None：这是「没给」的标记，不是「没有策略」。写成 None 时静态检查
    （ops/ci/ratchet_sensitive_default.py，policy 是敏感名）看不出这是取配置还是静默放宽，会把它当新增弱默认值拦下。
    """
    return design.policy("reply") if policy is ... or policy is None else policy


def _boundary(pol: Any) -> str:
    return str(pol.get("length.boundary") or DEFAULT_BOUNDARY)


def sentences(body: str, pol: Any = None) -> int:
    """句数：句末标点（。！？!?）和换行都分句，空段不算（与 v3 _sentences 同一正则）。"""
    return len([x for x in re.split(_boundary(_pol(pol)), body or "") if x.strip()])


def chars(body: str, pol: Any = None) -> int:
    """字数：非空白字符数（与 v3 _chars 一致）。"""
    return len(re.sub(r"\s+", "", body or ""))


def measure(body: str, pol: Any = None) -> dict:
    return {"sentences": sentences(body, pol), "chars": chars(body, pol)}


def profiles(pol: Any = None) -> dict:
    got = _pol(pol).get("length.profiles") or {}
    return got if isinstance(got, dict) else {}


def limit(profile: str | None = None, pol: Any = None) -> dict:
    """一个档位的上限：没给档位用 length.default，认不出的档位退回 default（不放宽也不收紧）。"""
    pol = _pol(pol)
    name = (profile or str(pol.get("length.default") or "standard")).strip().lower()
    table = profiles(pol)
    row = table.get(name) or table.get(str(pol.get("length.default") or "standard")) or {}
    return {"profile": name if name in table else str(pol.get("length.default") or "standard"),
            "max_sentences": int(row.get("max_sentences") or 0), "max_chars": int(row.get("max_chars") or 0)}


def check(body: str, profile: str | None = None, max_sentences: int = 0, pol: Any = None) -> dict:
    """一条回复超没超：显式 max_sentences 优先（只卡句数），否则按档位（两个都超才算超）。"""
    pol = _pol(pol)
    m = measure(body, pol)
    n, c = m["sentences"], m["chars"]
    explicit = int(max_sentences or pol.get("length.explicit_max_sentences") or 0)
    if explicit:
        over = [f"sentences={n}>{explicit}"] if n > explicit else []
        lim = {"profile": "explicit", "max_sentences": explicit, "max_chars": 0}
    else:
        lim = limit(profile, pol)
        over = []
        if lim["max_sentences"] and n > lim["max_sentences"]:
            over.append(f"sentences={n}>{lim['max_sentences']}")
        if lim["max_chars"] and c > lim["max_chars"]:
            over.append(f"chars={c}>{lim['max_chars']}")
        if len(over) < int(bool(lim["max_sentences"])) + int(bool(lim["max_chars"])):
            over = []  # 两个上限同时给时「只超一个不算长」
    return {"ok": not over, "over": over, "sentences": n, "chars": c, "limit": lim}


def split(body: str, pol: Any = None) -> list[str]:
    """切成句子，保留原来的换行与标点（收敛后拼回去和原文同形）。"""
    pol = _pol(pol)
    parts = [m for m in re.split(f"({_boundary(pol)})", body or "") if m != ""]
    out: list[str] = []
    for i in range(0, len(parts) - 1, 2):
        out.append(parts[i] + parts[i + 1])
    if len(parts) % 2:
        out.append(parts[-1])
    return out


def trim(body: str, profile: str | None = None, max_sentences: int = 0, pol: Any = None) -> str:
    """收敛：从尾部整句删到上限内，删掉的句尾标点一起删；删一句还是超（单句本来就长）就停手，不硬截半句。"""
    pol = _pol(pol)
    units = split(body, pol)
    while units:
        cur = check("".join(units), profile, max_sentences, pol)
        if cur["ok"]:
            break
        # 只删最后一句有内容的；末尾的空行、分气泡记号留着会挡住判断，先剥掉
        while units and not units[-1].strip():
            units.pop()
        if len(units) <= 1:
            break
        units.pop()
        while units and not units[-1].strip():
            units.pop()
    out = "".join(units).rstrip()
    return out
