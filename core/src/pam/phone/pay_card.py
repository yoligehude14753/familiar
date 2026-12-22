# 付款卡的展示行（产品 11-11 MEITUAN-RUN-1824 第 6 条「移动端和桌面端卡片信息不一致」）：
# 端上要显示的每一行由 Core 在这里拼好（商品 / 金额 / 地址 / 时效，再加扣款、页面合计等），web 和 Android 只按 rows 排版，不各自挑字段。
# sentinel.view 每次出卡时调用，库里早先存的卡也会补上 rows。纯函数；契约样例 proto/fixtures/approval_cards/，测试 core/tests/test_pay_card.py。
from __future__ import annotations

import re

from ..jobs.approval_card import register_label_check, register_label_fallback, register_label_view, register_precheck, register_view

PARTIAL = "只读到这些，请在手机上核对全部商品"
NO_ITEMS = "商品没读到，请在手机上核对"
NO_ADDRESS = "地址没读到，请在手机上核对"
NO_ETA = "页面没写送达时间，请在手机上核对"
NO_AMOUNT = {"phone": "金额未读到，批准前请在手机上核对实付金额", "site": "金额未读到，批准前请在商户页面核对实付金额"}
ESTIMATED = "（估算）"
WARN_FIELDS = ("乘车人核对",)  # 卡上这些标签的行标红（approval_card 只带 label / value，不带 tone，所以按标签认）

# 行的 key → 默认标签（端上按 key 换成本地语言的标签，认不出的 key 显示这里的 label）
LABELS = {"items": "商品", "amount": "金额", "address": "地址", "eta": "时效", "charge": "扣款", "page_total": "页面合计", "shop": "店铺", "count": "数量"}
# 卡上 fields 的标签 → key；「金额」由 amount 行统一给，不重复列
_FIELD_KEY = {"地址": "address", "收货": "address", "时效": "eta", "扣款": "charge", "页面合计": "page_total", "店铺": "shop", "数量": "count", "金额": "amount"}
_ORDER = ["items", "amount", "address", "eta", "charge", "page_total", "shop", "count"]
_SYMBOL = {"CNY": "¥", "RMB": "¥", "USD": "$", "HKD": "HK$", "EUR": "€", "GBP": "£", "JPY": "¥"}
_ZERO_DIGITS = {"JPY", "KRW"}


def money(minor: int | None, currency: str, amount: float | None = None) -> str:
    """金额文字：有币种写符号（认不出的写代码），没币种只写数字，最多两位小数。"""
    cur = (currency or "").upper()
    digits = 0 if cur in _ZERO_DIGITS else 2
    if isinstance(minor, int) and not isinstance(minor, bool):
        v = minor / 10 ** digits
    elif isinstance(amount, (int, float)) and not isinstance(amount, bool):
        v = float(amount)
    else:
        return ""
    num = f"{v:,.{digits}f}"
    if not cur:
        return num.rstrip("0").rstrip(".") if "." in num else num
    sym = _SYMBOL.get(cur)
    return f"{sym}{num}" if sym else f"{num} {cur}"


def _line_text(x: dict) -> str:
    name = " ".join(filter(None, [str(x.get("name") or "").strip(), str(x.get("spec") or "").strip()]))
    return f"{name} ×{x['qty']}" if isinstance(x.get("qty"), int) else name


def review_on(card: dict) -> str:
    """在哪核对这一单：手机操作器出的卡（带 phone_run）在手机上，网页结账在商户页面。"""
    return "phone" if card.get("phone_run") or (not card.get("url") and not card.get("domain")) else "site"


def _trip_rows(card: dict, where: str) -> list[dict]:
    """出行票（order_kind=trip）：行程、日期、席别、乘车人在前，再金额、扣款；不列商品、地址、时效。"""
    out = []
    for f in card.get("fields") or []:
        if isinstance(f, dict) and f.get("value") and str(f.get("label") or "") not in _FIELD_KEY:
            v = str(f["value"])
            out.append({"key": "field", "label": str(f["label"])[:20], "value": v, **({"tone": "warn"} if "没读到" in v or str(f.get("label") or "") in WARN_FIELDS else {})})
    amount = money(card.get("amount_minor"), str(card.get("currency") or ""), card.get("amount"))
    out.append({"key": "amount", "label": LABELS["amount"], **({"value": amount} if amount and not card.get("amount_missing") else {"value": NO_AMOUNT[where], "tone": "warn"})})
    out += [{"key": "charge", "label": LABELS["charge"], "value": str(f["value"])} for f in card.get("fields") or []
            if isinstance(f, dict) and f.get("value") and _FIELD_KEY.get(str(f.get("label") or "")) == "charge"]
    return out


def rows(card: dict) -> list[dict]:
    where = review_on(card)
    phone = where == "phone"
    if card.get("order_kind") == "trip":
        return _trip_rows(card, where)
    out: dict[str, dict] = {}
    lines = [x for x in card.get("lines") or [] if isinstance(x, dict)]
    items = [str(x) for x in card.get("items") or [] if str(x).strip()]
    kept = [_line_text(x) for x in lines if x.get("keep") is not False]
    if kept or items:
        out["items"] = {"value": "；".join(kept) if lines else "，".join(items)}
        if card.get("items_partial"):
            out["items"]["note"] = PARTIAL
    elif phone:
        out["items"] = {"value": NO_ITEMS, "tone": "warn"}
    # 网页结账没读到商品、但有截图：截图里就是订单页，不列这一行（和原来一致）
    elif not card.get("screenshot_url"):
        out["items"] = {"value": NO_ITEMS.replace("在手机上", "在商户页面"), "tone": "warn"}
    amount = money(card.get("amount_minor"), str(card.get("currency") or ""), card.get("amount"))
    out["amount"] = {"value": amount} if amount and not card.get("amount_missing") else {"value": NO_AMOUNT[where], "tone": "warn"}
    extra: list[dict] = []
    for f in card.get("fields") or []:
        if not isinstance(f, dict) or not f.get("value"):
            continue
        label, value = str(f.get("label") or "").strip(), str(f["value"])
        key = _FIELD_KEY.get(label)
        if key == "amount":
            continue
        if key and key not in out:
            out[key] = {"value": value, **({"tone": "warn"} if value in (NO_ADDRESS, NO_ETA) else {})}
        elif not key:
            extra.append({"key": "field", "label": label[:20], "value": value, **({"tone": "warn"} if str(f.get("label") or "") in WARN_FIELDS else {})})
    if phone:
        out.setdefault("address", {"value": NO_ADDRESS, "tone": "warn"})
        out.setdefault("eta", {"value": NO_ETA, "tone": "warn"})
    return [{"key": k, "label": LABELS[k], **out[k]} for k in _ORDER if k in out] + extra


def display(card: dict) -> dict:
    """要并进付款卡的展示字段：rows（逐行，端上照排）、review_on（顶上那句提示在哪核对：phone / site）和 amount_text（带币种的金额文字，通知用，读不到为空串）。"""
    return {"rows": rows(card), "review_on": review_on(card), "amount_text": money(card.get("amount_minor"), str(card.get("currency") or ""), card.get("amount"))}


def has_amount(card: dict) -> bool:
    """付款卡上有没有读到的金额：读不到的卡不出、也不能批（原则 24：批的就是卡上写的那一笔）。"""
    if card.get("amount_missing"):
        return False
    m, a = card.get("amount_minor"), card.get("amount")
    return (isinstance(m, int) and not isinstance(m, bool)) or (isinstance(a, (int, float)) and not isinstance(a, bool))


def _no_amount(card: dict) -> str | None:
    """approval_card.register_precheck 的付款卡检查：网页结账金额读不到不出卡（gate 据此拒绝，不出付款卡、没有付）。
    手机付款卡（card_of 按付款类型设 amount_warn_only，2026-11-19 用户定：金额核对只提醒不强制）照出，卡上写「金额未读到」，用户批了才点。"""
    return None if has_amount(card) or card.get("amount_warn_only") else "读不到这笔付款的金额，不出付款卡、没有付：让用户在页面上自己核对金额并付款"


register_precheck("payment", _no_amount)
def short_amount(card: dict) -> str:
    """按钮 / 动作里用的金额：整数元不带 .00（¥64），读不到为空。"""
    if card.get("amount_missing"):
        return ""
    t = money(card.get("amount_minor"), str(card.get("currency") or ""), card.get("amount"))
    return t[:-3] if t.endswith(".00") else t


PAY_VERB = {"review": "进结算页核对（不下单、不付款）", "order": "下单并付款", "pay": "付款"}


def label_view(card: dict) -> dict:
    """给写按钮文字的模型看的两样：action_to_do（付款 / 下单 / 进结算页核对，加金额）和 order（订单真实内容：商品行 / 行程字段）。
    在哪台设备上付款只是位置，不在这里：同意那一项的宾语只能是这两样里的东西，不能写成「购买这台手机」。"""
    amt = short_amount(card)
    order = "；".join(f"{r['label']}：{r['value']}" if r["key"] == "field" else str(r["value"]) for r in rows(card) if r.get("key") in ("items", "field") and r.get("value"))
    return {k: v for k, v in {"action_to_do": f"{PAY_VERB.get(str(card.get('stage') or ''), '付款')} {amt}".strip(), "order": order[:400]}.items() if v}


# 付款卡按钮字仍由模型写（11-16 原则：选项文字只由模型出）；这里只做两件事：
# ① 校验：设备词当宾语、或明显与付款动作不符（「购买手机」）的不放行，带原因让模型重写一次；
# ② 重写后仍不合格 / 仍缺字时的最小兜底（只是兜底：宾语是动作 + 金额，不含设备词），保证卡不会没按钮。
_DEVICE = re.compile(r"这台(手机|电脑|设备)|这部手机|这个设备|该设备|此设备|本机|本设备|this (phone|device|computer|machine)|your (phone|device)", re.I)
_BUY_DEVICE = re.compile(r"(购买|购入|买|purchase|buy)\s*(这台|这部|此|该|本)?\s*(手机|电脑|设备|phone|device|computer)", re.I)


def label_problem(card: dict, slot_id: str, label: str) -> str | None:
    if m := _DEVICE.search(label):
        return f"「{label}」里的「{m.group(0)}」是在哪里付款，不是买的东西，不能放进按钮；宾语只能是动作和金额"
    if m := _BUY_DEVICE.search(label):
        return f"「{label}」写成了{m.group(0)}，但这一步是付款 / 下单，不是买设备；请按 action_to_do 的动作和金额写"
    return None


_FIXED = {"pay": ("同意付款", "不付款", "Approve payment", "Don't pay"), "order": ("同意下单", "不下单", "Approve order", "Don't order"),
          "review": ("同意进结算页核对", "不进结算页", "Approve checkout review", "Don't open checkout")}


def fallback_labels(card: dict, en: bool = False) -> dict[str, str]:
    """兜底文字（仅 allow_once / deny）：同意 = 动词 + 金额，不同意 = 不 + 同一个动词；没有 stage（网页结账）按付款，金额读不到不写金额。"""
    yes_zh, no_zh, yes_en, no_en = _FIXED.get(str(card.get("stage") or ""), _FIXED["pay"])
    return {"allow_once": f"{yes_en if en else yes_zh} {short_amount(card)}".strip(), "deny": no_en if en else no_zh}


register_label_check("payment", label_problem)
register_label_fallback("payment", fallback_labels)
register_label_view("payment", label_view)
register_view("payment", display)  # sentinel.view 出卡时并进 rows / review_on（两端照同一份排版）
