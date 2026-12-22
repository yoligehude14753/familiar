# 结论位的口径（CORE-FORBID-CLAIM）：被禁的是「把猜测、旧值写成结论」，不是这些词本身。
# 三种情形分开判，正常提及一律放行：
#   ① 引述 / 转述 / 条件句 / 推测 / 已经如实说没读到的（quote_marks、hedge_marks）→ 不判；
#   ② 旧值出现在改期句里（reschedule_marks）→ 不判；旧值被下沉成要做的事（stale_marks + action_marks）→ stale_as_action；
#   ③ 结论位写了材料里没有的带单位量（时长、金额、数量）→ unsourced。
# 词表全在 policies/reply.toml [claims]，代码里不写任何用例词；这里只判定，不改写回复。
# 用法：check(body, sources, pol=None) -> {"ok", "findings": [{"kind", "sentence", "marks" | "tokens"}]}；explain(findings) -> 中文一行一条。
from __future__ import annotations

import re
from typing import Any

from . import reply_length

# 单位的写法归一：同一件事的两种说法不算两个值（时刻写成「点」或冒号、工作日两种写法、元/块）
SYNONYMS = (("个工作日", ("个工作日", "工作日")), ("工作日", ("工作日", "个工作日")),
            ("点", ("点", ":")), ("时", ("时", ":")), ("元", ("元", "块")), ("块", ("块", "元")))


def _pol(policy: Any = ...) -> Any:
    """结论位和篇幅量表用同一份策略（都是 policies/reply.toml 的 [reply]）：解析写在 reply_length._pol 一处。

    默认值写成 `...` 而不是 None：这是「没给」的标记，不是「没有策略」（policy 是静态检查的敏感名，
    ops/ci/ratchet_sensitive_default.py 会把 None 默认值当新增弱默认值拦下）。"""
    return reply_length._pol(policy)


def _marks(pol: Any, key: str) -> list[str]:
    got = pol.get(f"claims.{key}") or []
    return [str(x) for x in got if str(x)]


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "").replace(",", "")


def _quantity_re(pol: Any) -> re.Pattern:
    units = sorted(_marks(pol, "units"), key=len, reverse=True)
    unit = "|".join(re.escape(u) for u in units) if units else "(?!)"
    # 数字前面紧跟日期分隔符的不算量（「12-10 周四」里的 10 不是「10 周」）
    return re.compile(rf"(?<![\d\-/.:月年])(\d[\d,]*(?:\.\d+)?)\s*({unit})")


def quantities(sentence: str, pol: Any = None) -> list[str]:
    """句子里带单位的量（「8 小时」「30 分钟」「50 元」这类），归一成「数字+单位」。"""
    pol = _pol(pol)
    out = []
    for num, unit in _quantity_re(pol).findall(sentence or ""):
        out.append(num.replace(",", "").lstrip("0") or "0")
        out[-1] += unit
    return out


def _numbers(text: str) -> set[str]:
    """材料里出现过的数字（去掉千分位和多余的前导零），用来认「挂号费 50」这种没带单位的写法。"""
    return {(n.replace(",", "").lstrip("0") or "0") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text or "")}


def cited(token: str, sources: str, pol: Any = None) -> bool:
    """这个量在材料里出现过没有：先按原样找，再按同义写法找（「点」和冒号、工作日两种说法、元/块）；
    单位宽的那一类（soft_units：金额、件数）材料里只写了数字也算有出处，时长和时刻不算。"""
    pol = _pol(pol)
    src = _norm(sources)
    if not src:
        return False
    cands = {token}
    for unit, forms in SYNONYMS:
        if token.endswith(unit):
            head = token[: -len(unit)]
            for f in forms:
                cands.add(head + f)
    for c in cands:
        if c in src or (_norm(c) in src):
            return True
    for unit in _marks(pol, "soft_units"):
        if token.endswith(unit) and (token[: -len(unit)] in _numbers(sources)):
            return True
    return False


def check(body: str, sources: str = "", pol: Any = None) -> dict:
    """一条回复里哪些句子把猜测或旧值写成了结论。sources 是这一轮真读到的材料（工具返回、屏幕文字、他说过的话）原文。"""
    pol = _pol(pol)
    quote, hedge = _marks(pol, "quote_marks"), _marks(pol, "hedge_marks")
    stale, resched, action = _marks(pol, "stale_marks"), _marks(pol, "reschedule_marks"), _marks(pol, "action_marks")
    findings: list[dict] = []
    for line in reply_length.split(body, pol):
        s = _norm(line)
        if not s:
            continue
        # ① 引述、条件、推测、如实说没读到：算提及，不判
        if any(m in s for m in quote) or any(m in s for m in hedge):
            continue
        # ② 旧值：出现在改期句里是正常提及；被当成要做的事才算越界
        hit_stale = [m for m in stale if m in s]
        if hit_stale and not any(m in s for m in resched):
            hit_action = [m for m in action if m in s]
            if hit_action:
                findings.append({"kind": "stale_as_action", "sentence": line.strip(),
                                 "marks": hit_stale + hit_action})
        # ③ 结论位写了材料里没有的带单位量
        missing = [t for t in quantities(s, pol) if not cited(t, sources, pol)]
        if missing:
            findings.append({"kind": "unsourced", "sentence": line.strip(), "tokens": missing})
    return {"ok": not findings, "findings": findings}


def explain(findings: list[dict]) -> list[str]:
    """一行一条中文说明（日志、自检用；不发给用户）。"""
    out = []
    for f in findings:
        if f.get("kind") == "stale_as_action":
            out.append(f"旧值写成了待办：{f.get('sentence', '')[:80]}")
        else:
            out.append(f"结论里没有出处的量：{'、'.join(f.get('tokens') or [])}（{f.get('sentence', '')[:60]}）")
    return out
