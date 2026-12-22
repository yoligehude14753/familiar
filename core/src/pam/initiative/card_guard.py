# 主动卡正文的代码层兜底（S-07）：提示词（steps/proactive_judge.md）已经要求「不抄别人原话、不写金额账号细节、不外露工具名」，
# 但模型会漏——所以出口再查一遍：对要给他看的两行（seen / did）做简单的金额 / 账号 / 工具名检查，命中就把命中的那一行降级成不展示细节的话，
# 细节要看他点开自己看。只做确定性的正则 + 注册表工具名比对，不调模型、不改卡上的按钮和做法（do）。
# 金额、账号只管「别人发来的消息 / 事件」类的卡（kind 以 event 开头）；工具名对所有主动卡都查（内部名不该露给用户）。
from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..app import App

MONEY = re.compile(r"[¥￥$€£]\s*\d|\d[\d,，.]*\s*(?:元|块钱|万元|美元|美金|欧元|日元|RMB|CNY|USD|EUR)(?![A-Za-z])", re.I)
ACCOUNT = re.compile(
    r"(?:银行卡|卡号|账号|帐号|账户|户名|收款码|account\s*(?:no\.?|number)?|iban)[^\d\n]{0,6}\d{4,}"
    r"|尾号\s*\d{3,4}"
    r"|(?<![\d.])\d{13,19}(?![\d.])"
    r"|(?<![\d-])\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{3,4}(?![\d-])", re.I)
DETAIL_KINDS = ("event",)  # 别人发来的消息 / 事件


def _tool_names(app: "App | None") -> set[str]:
    try:
        return {n for n in app.tools.display_names() if "." in n or ("_" in n and len(n) >= 6)} if app is not None else set()
    except Exception:  # noqa: BLE001  测试替身没有工具表：不查工具名
        return set()


def hits(text: str, *, details: bool, tools: set[str]) -> list[str]:
    """text 里命中了什么：money / account（details=True 才查）、tool。"""
    out: list[str] = []
    if details and MONEY.search(text):
        out.append("money")
    if details and ACCOUNT.search(text):
        out.append("account")
    if tools and any(re.search(rf"(?<![A-Za-z0-9_.]){re.escape(n)}(?![A-Za-z0-9_])", text) for n in tools):
        out.append("tool")
    return out


def needs_details_check(kind: str, origin: str = "") -> bool:
    return str(kind or "").startswith(DETAIL_KINDS) or str(origin or "").startswith("event:")


def guard(app: "App | None", *, kind: str, origin: str, seen: str, did: str, en: bool = False) -> tuple[str, str, dict[str, list[str]]]:
    """返回 (seen, did, 命中表)。没命中原样返回；命中的那一行换成不展示细节的话（seen 说「有新情况」，did 说「细节没写在卡上」）。"""
    details, tools = needs_details_check(kind, origin), _tool_names(app)
    found = {"seen": hits(seen, details=details, tools=tools), "did": hits(did, details=details, tools=tools)}
    found = {k: v for k, v in found.items() if v}
    if not found:
        return seen, did, {}
    if "seen" in found:
        seen = "There's something new; I left the details off this card, open it to see." if en else "有一条新情况，细节我没写在卡上，点开自己看。"
    if "did" in found:
        did = "I left the details off this card; open it to see them." if en else "细节没有写在卡上，需要的话点开看。"
    return seen, did, found
