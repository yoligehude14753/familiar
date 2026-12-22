# 付款页面事实：金额、数量、是否收银台页的确定性解析，以及读页模型给的店名 / 地址 / 商品的格式与一致性校验（治理包 M28）。
# 手机付款（phone_pay）和网页结账（browser/agent.CheckoutSpecialist）都从这里取数，同一段页面文字两边读出的金额一定相同。
# 金额是机器生成的固定格式（¥12.50 / 合计 36元），按格式取数属于确定性解析；店名、地址、商品不用版式解析，只来自读页模型，这里只校验。
# 页面文字：手机是 phone_pay.rows 拼的整页文字，网页是 runtime.view 的 text。纯函数；测试 core/tests/test_pay_facts.py。
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .pay_card import money

# 金额关键词按可信度排：实付最准，订单 / 交易金额（收银台）、合计 / 总计次之；「总价」（划线的原价）、「已优惠」「共减」「配送费」不在里面
AMOUNT_KEYS = ("实付款", "实付金额", "实付", "应付金额", "应付", "需付款", "需支付", "待支付", "订单金额", "交易金额", "支付金额", "合计", "总计", "共计",
               "到手价", "小计")
_NUM = r"(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)"  # 金额数字的唯一写法（千分位、最多两位小数）
_AMOUNT = re.compile(r"(%s)[：:\s]*(?:[^\n¥￥\d减省]{0,6})?(?:[¥￥]\s*%s|%s\s*元)" % ("|".join(AMOUNT_KEYS), _NUM, _NUM))
# 收银台：大字的金额单独一行、不带关键词（「交易剩余时间 14:54」下面一行「¥16.46」）。只在认得出是收银台时取，排在所有关键词后面
CASHIER_PAGE = re.compile(r"交易剩余时间|支付剩余时间|剩余支付时间|收银台|请在\s*\d+\s*分钟内(?:完成)?支付")  # 认得出是收银台（还没付）
_CASHIER = re.compile(CASHIER_PAGE.pattern + r"|选择支付方式|付款方式")
_BARE = re.compile(r"^[¥￥]\s*%s$" % _NUM)
_QTY = re.compile(r"(?:共|已选|合计|结算)\s*(\d{1,3})\s*(?:件|份|个|瓶|桶|箱)|结算\s*[（(](\d{1,3})[）)]")
# 美团等的无障碍文字：「¥占200.19」、按钮朗读词、状态栏通知；先去掉再找
_NOISE = re.compile(r"跳转商户详情|跳转商品详情|商品勾选框|查看明细|点按相应功能即可开始使用[：:]\s*\S+")
_YUAN_FILLER = re.compile(r"([¥￥])\s*占\s*")
_STATUS_LINE = re.compile(r"通知[：:]|信号强度|正在充电|WLAN")
# 页面上带币种记号的金额（网页结账比对用）：没有币种记号的裸数字不算（数量、编号、电话）
_PAGE_MONEY = re.compile(r"(?:US\$|HK\$|[¥￥$€£]|\b(?:RMB|CNY|USD|HKD|EUR|GBP|JPY)\b)\s?" + _NUM +
                         r"|(?<![\d.,])" + _NUM + r"\s?(?:元|块|\b(?:RMB|CNY|USD|HKD|EUR|GBP|JPY)\b)", re.I)
_ZERO_DIGITS = {"JPY", "KRW"}
_PHONE = re.compile(r"(?<!\d)(1\d{2})\d{4}(\d{4})(?!\d)")  # 手机号打码（脱敏，不是读页）

SHOP_MAX, ADDRESS_MAX, ITEM_MAX, ITEMS_MAX = 60, 80, 80, 20

# 校验没过的结构化原因（PageFacts.issues）
AMOUNT_MISMATCH = "amount_mismatch"        # 读页模型的金额和页面文字里按格式取到的金额对不上：采用模型的，只记录、卡上提醒
AMOUNT_IMAGE_ONLY = "amount_image_only"    # 页面文字为空，读页模型的金额只来自截图：没有文字可对照，卡上写「金额来自截图」
QUANTITY_MISMATCH = "quantity_mismatch"    # 读页模型列的商品件数比页面写的「共 N 件」还多：商品不采用
SHOP_INVALID, ADDRESS_INVALID, ITEMS_INVALID = "shop_invalid", "address_invalid", "items_invalid"
MODEL_MISSING = "model_missing"            # 没有读页模型的结果：店名 / 地址 / 商品留空，不回退到版式解析


@dataclass(frozen=True)
class PageFacts:
    amount_minor: int | None = None       # 实付金额（分）；读不到为 None
    page_amount_minor: int | None = None  # 页面文字里按固定格式取到的金额（和 amount_minor 不同说明两边读法不一致）
    currency: str = ""
    quantity: int | None = None           # 页面写的「共 N 件」
    cashier: bool = False                 # 认得出是收银台（还没付）
    shop: str | None = None               # 以下三项只来自读页模型
    address: str | None = None
    items: list = field(default_factory=list)
    issues: tuple[str, ...] = ()          # 校验没过的结构化原因


def minor_of(v: Any, currency: str = "CNY") -> int | None:
    """一个金额写法（"16.5" / "¥1,288.50" / 16.5）→ 最小单位整数；读不出为 None。"""
    m = re.search(r"\d+(?:\.\d+)?", str(v if v is not None else "").replace(",", ""))
    return int(round(float(m.group(0)) * (1 if (currency or "").upper() in _ZERO_DIGITS else 100))) if m else None


def norm(text: str | None) -> str:
    """比对用的写法：去掉全部空白、转小写。"""
    return re.sub(r"\s+", "", text or "").lower()


def clean(text: str | None) -> str:
    """去掉无障碍文字里的朗读词、「¥占」、状态栏通知，留下页面本身的行。"""
    raw = _YUAN_FILLER.sub(r"\1", _NOISE.sub(" ", str(text or "")))
    lines = [re.sub(r"\s{2,}", " ", ln).strip() for ln in raw.splitlines()]
    return "\n".join(ln for ln in lines if ln and not _STATUS_LINE.search(ln))


def mask_phone(s: str) -> str:
    return _PHONE.sub(r"\1****\2", s)


def amount(text: str | None) -> int | None:
    """实付金额（分）：同一屏有几个关键词时取最靠前（最可信）的那类；没有关键词的价格不算，收银台上单独一行的大字金额除外。"""
    text = text or ""
    best: tuple[int, int] | None = None
    for m in _AMOUNT.finditer(text):
        v = minor_of(m.group(2) or m.group(3))
        if v and v > 0 and (best is None or AMOUNT_KEYS.index(m.group(1)) < best[0]):
            best = (AMOUNT_KEYS.index(m.group(1)), v)
    if best is None and _CASHIER.search(text):
        bare = next((m for m in (_BARE.match(ln.strip()) for ln in text.splitlines()) if m), None)
        return (minor_of(bare.group(1)) or None) if bare else None
    return best[1] if best else None


def amounts(text: str | None, currency: str = "") -> set[int]:
    """页面上出现的全部带币种记号的金额（最小单位）。没有币种记号的裸数字不算。"""
    out = set()
    for m in _PAGE_MONEY.finditer(clean(text)):
        v = minor_of(m.group(1) or m.group(2), currency)
        if v is not None:
            out.add(v)
    return out


# 占座 / 待支付订单的支付倒计时（携程「支付剩余 07分23秒」、收银台「交易剩余时间 14:54」、「请在 20 分钟内完成支付」）：机器生成的固定格式，同金额一样按格式取
_COUNTDOWN = re.compile(r"(?:支付剩余(?:时间)?|交易剩余时间|剩余支付时间|剩余时间|还剩|请在)\s*[:：]?\s*(?:(\d{1,2})\s*分\s*(\d{1,2})\s*秒?|(\d{1,2}):(\d{2})(?::(\d{2}))?|(\d{1,3})\s*分钟)")


def countdown_s(text: str | None) -> int | None:
    """页面（或读页模型抄下的那句原文）里的支付倒计时 → 剩余秒数；没有倒计时字样为 None。mm:ss 与 hh:mm:ss 都认。"""
    m = _COUNTDOWN.search(text or "")
    if not m:
        return None
    if m.group(1) is not None:
        return int(m.group(1)) * 60 + int(m.group(2))
    if m.group(3) is not None:
        return (int(m.group(3)) * 3600 + int(m.group(4)) * 60 + int(m.group(5))) if m.group(5) is not None else int(m.group(3)) * 60 + int(m.group(4))
    return int(m.group(6)) * 60


def quantity(text: str | None) -> int | None:
    m = _QTY.search(text or "")
    n = int(m.group(1) or m.group(2)) if m else 0
    return n if n > 0 else None


def _items(model_items: Any) -> list | None:
    """商品列表的格式：每项要有名字（字符串，或带 name 的 dict），最多 ITEMS_MAX 项；格式不对为 None。"""
    if not isinstance(model_items, list):
        return None
    out = []
    for it in model_items:
        name = it.get("name") if isinstance(it, dict) else it
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > ITEM_MAX:
            return None
        out.append(it)
    return out if len(out) <= ITEMS_MAX else None


def _qty_total(items: list) -> int:
    return sum(it["qty"] if isinstance(it, dict) and isinstance(it.get("qty"), int) and it["qty"] > 0 else 1 for it in items)


def parse(text: str | None, model: dict | None = None) -> PageFacts:
    """整页文字 → 页面事实。金额、数量、是否收银台页按固定格式取；model（读页模型给的 shop / address / items / total_minor）经校验才采用：
    格式不对的字段留空，商品件数比页面写的多则商品不采用，都带结构化原因，不回退到版式解析。
    读页模型的金额来自截图加节点文字，截图是合法来源，不要求它出现在节点文字里（携程等页面的底栏根本不在节点树里）；
    只有节点文字里按格式也取到了另一个金额、和模型的对不上时，以读页模型的为准，记 AMOUNT_MISMATCH（只记录、卡上提醒）；页面文字为空时金额只来自截图，记 AMOUNT_IMAGE_ONLY。"""
    t = clean(text)
    det, qty, cashier = amount(t), quantity(t), bool(CASHIER_PAGE.search(t))
    if model is None:  # 没有读页模型的结果：按格式取到的金额只作校验线索（page_amount_minor），不当判定（amount_minor=None → 不出卡不点）
        return PageFacts(None, det, "", qty, cashier, issues=(MODEL_MISSING,))
    issues: list[str] = []
    m_total = model.get("total_minor")
    m_total = m_total if isinstance(m_total, int) and not isinstance(m_total, bool) else None
    total = m_total if m_total is not None else det
    if m_total is not None and det is not None and m_total != det:
        issues.append(AMOUNT_MISMATCH)
    if m_total is not None and not t:  # 页面没有任何可读文字：这个金额只来自截图，没有文字可对照；不拦，卡上写明（phone_pay.amount_warnings）
        issues.append(AMOUNT_IMAGE_ONLY)
    shop, addr, items = model.get("shop"), model.get("address"), model.get("items")
    shop = shop.strip() if isinstance(shop, str) and 0 < len(shop.strip()) <= SHOP_MAX else None
    if model.get("shop") and shop is None:
        issues.append(SHOP_INVALID)
    addr = addr.strip() if isinstance(addr, str) and 0 < len(addr.strip()) <= ADDRESS_MAX else None
    if model.get("address") and addr is None:
        issues.append(ADDRESS_INVALID)
    good = _items(items) if items else []
    if good is None:
        issues.append(ITEMS_INVALID)
        good = []
    elif qty is not None and good and _qty_total(good) > qty:
        issues.append(QUANTITY_MISMATCH)
        good = []
    return PageFacts(total, det, "CNY" if total is not None else "", qty, cashier, shop, addr, good, tuple(issues))


def check(card: dict, text: str | None, items: list | None = None) -> tuple[str, str]:
    """页面上能不能对上这张卡：("ok" | "unread" | "mismatch", 给模型的一句)。card 取 amount_minor、currency。
    unread：卡上没写金额，或页面上一个带币种的金额都读不到；mismatch：读到了但没有这个金额，或 items 里有的商品名页面上已经没有。"""
    want, cur = card.get("amount_minor"), str(card.get("currency") or "")
    if not isinstance(want, int) or isinstance(want, bool):
        return "unread", "没有记下这一单的实付金额"
    seen = amounts(text, cur)
    if not seen:
        return "unread", "页面上读不到金额"
    if want not in seen:
        return "mismatch", f"页面上没有 {money(want, cur)} 这个金额（读到的是 " + "、".join(money(x, cur) for x in sorted(seen)[:6]) + "）"
    body = norm(text)
    gone = [str(x) for x in items or [] if str(x).strip() and norm(str(x)) not in body]
    if gone:
        return "mismatch", "页面上找不到商品「" + "」「".join(gone[:3]) + "」"
    return "ok", ""


# ---------- 乘车人：任务要的 vs 页面读到的（出行票） ----------
PAX_OK, PAX_MISMATCH, PAX_UNREAD, PAX_UNASKED = "ok", "mismatch", "unread", "unasked"


def _pax_key(name: Any) -> str:
    return re.sub(r"[\s·.・（）()]", "", str(name or "")).lower()


def _pax_same(a: str, b: str) -> bool:
    """两个乘车人写法是不是同一个人：去空白和间隔号后相同；页面上的名字常被打码成「张*三」，同长度、非 * 的字都相同也算。"""
    ka, kb = _pax_key(a), _pax_key(b)
    return bool(ka) and (ka == kb or (len(ka) == len(kb) and "*" in ka + kb and all(x == y or "*" in (x, y) for x, y in zip(ka, kb))))


def passenger_check(wanted: list | None, seen: list | None) -> tuple[str, str]:
    """任务要的乘车人（phone.use 的 passengers）和页面读到的乘车人（读页模型 trip.people）对一对：(PAX_*, 给用户的一句)。
    unread：页面读不到乘车人（不论任务点没点名，都要用户核对）；unasked：任务没点名，不核对；
    mismatch：两边的人对不上（多选、少选、选错都算）；ok：一一对上。人名只放在这句话里（卡面 / 给模型的实情），不进日志。"""
    want = [str(x).strip() for x in wanted or [] if str(x).strip()]
    got = [str(x).strip() for x in seen or [] if str(x).strip()]
    if not got:
        return PAX_UNREAD, "乘车人未读到，请核对（任务要求的乘车人和手机页面上选的是否一致）"
    if not want:
        return PAX_UNASKED, ""
    extra = [g for g in got if not any(_pax_same(w, g) for w in want)]
    lack = [w for w in want if not any(_pax_same(w, g) for g in got)]
    if extra or lack:
        return PAX_MISMATCH, f"乘车人与任务不一致：任务要「{'、'.join(want)}」，页面是「{'、'.join(got)}」，请核对"
    return PAX_OK, ""


# ---------- 订单身份与付款点（手机、网页共用，判定只用 Core 自己读到的事实，不用模型点击时自报的标签） ----------

def order_identity(shop: Any, items: Any, amount_minor: int | None, source: str = "") -> str:
    """这一单的身份：商家 + 商品名（排序）+ 金额 + 来源任务，取散列。手机批准（phone_pay.order_identity）和网页结账用同一个写法。
    金额只作为身份的一部分，不单独当身份：同价的另一单商家、商品或来源任务不同就是另一单。"""
    import hashlib

    from ..base import textnorm

    names = sorted(textnorm.key(x.get("name") if isinstance(x, dict) else x) for x in items or [] if (x.get("name") if isinstance(x, dict) else x))
    raw = "|".join([textnorm.key(shop), ",".join(names), str(amount_minor), source])
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


# 付款类按钮的语义（只在「页面已经是付款页」时才用）：支付 / 付款 / 下单 / 提交订单 / 去结算 / Pay / Place order 这类
PAY_BUTTON = re.compile(r"支付|付款|付钱|下单|提交订单|确认订单|立即购买|马上购买|去结算|结算|买单|"
                        r"\b(?:pay|payment|place\s+(?:your\s+)?order|buy\s+now|purchase|complete\s+(?:order|purchase)|confirm\s+(?:order|purchase)|submit\s+order|checkout)\b", re.I)


def pay_surface(text: str | None, wanted: list[tuple[int, str]] | None = None) -> bool:
    """这一页是不是付款页：认得出是收银台、写着实付 / 合计这类带关键词的金额，或者页面上有任务里记下、还没付的那一单的金额（wanted：[(金额, 币种)]）。
    只看页面事实，和模型怎么标这一步无关。"""
    t = text or ""
    if CASHIER_PAGE.search(t) or amount(t) is not None:
        return True
    return any(v in amounts(t, cur) for v, cur in wanted or [])


def pay_point(info: dict | None, label: str, surface: bool, effect: str | None = None) -> bool:
    """付款页上落下的这一点会不会扣款：按元素本身判，不用模型自报的 effect。
    是按钮（或表单里的提交按钮）且满足其一：表单提交类（type=submit）、没有可读文字的图标按钮、文字是付款类语义。普通带文字的按钮（改地址、数量加减）不算。
    取不到元素信息按会扣款算（付款页上看不清点的是什么，宁可拦）。
    模型标了 effect=register（注册 / 创建账号，这类按钮在结账页的注册表单里也是 type=submit）：只有按钮文字本身是付款类语义才还按付款拦，
    其余不当付款（「注册」「Sign up」「Create an account」）；标 register 但写着「注册并支付」的仍拦。"""
    if not surface:
        return False
    if effect == "register" and info and (label or "").strip() and not PAY_BUTTON.search(label):
        return False
    if not info:
        return True
    if not (info.get("button") or info.get("submit")):
        return False
    return bool(info.get("submit") or not (label or "").strip() or PAY_BUTTON.search(label))



# ---------- 订单账（phone_pay 的 pay_orders）用的比对：这句任务说的是不是已经记下的那一单（只比结构化事实，不猜意图） ----------
_MD = re.compile(r"(?<!\d)(?:\d{4}\s*[-/年.]\s*)?(\d{1,2})\s*[-/月.]\s*(\d{1,2})\s*日?(?!\d)")


def dates_in(text: str | None) -> set[tuple[int, int]]:
    """文字里写的日期（11月21日 / 2026-11-21 / 11/21）→ {(月, 日)}；没写为空集。"""
    return {(int(m.group(1)), int(m.group(2))) for m in _MD.finditer(text or "") if 1 <= int(m.group(1)) <= 12 and 1 <= int(m.group(2)) <= 31}


def people_clash(a: Any, b: Any) -> bool:
    """两边都记了乘车人、而且一个重合的都没有：是同车次的另一位乘客的另一单。有一边没读到不算冲突。"""
    ka, kb = {_k(x) for x in a or [] if _k(x)}, {_k(x) for x in b or [] if _k(x)}
    return bool(ka and kb and not ka & kb)


def _k(x: Any) -> str:
    from ..base import textnorm

    return textnorm.key(x)


def mentions(facts: dict, goal: str | None, shop: str | None = None, items: list | None = None, status_pending: bool = False) -> bool:
    """一条任务（目标文字 + 主模型传的 shop / items）指的是不是这一单（facts 是 pay_orders.facts）：
    出行票：车次写在目标里，且目标里写了日期时日期要对得上；商品：任务点名的商品和这一单的商品互相包含（店名两边都有时也要对上），或这一单的商品名整个写在目标里；
    还没付的一单：目标里写着它的实付金额（带 ¥ / 元，如「付 ¥64」）也算。都是结构化事实的比对，不判断「这句话想干什么」。"""
    g = _k(goal)
    trip = facts.get("trip") if isinstance(facts.get("trip"), dict) else None
    if trip and trip.get("code"):
        if _k(trip["code"]) in g:
            want = dates_in(trip.get("date"))
            said = dates_in(goal)
            if not (want and said and not want & said):
                return True
    names = [_k(x.get("name") if isinstance(x, dict) else x) for x in facts.get("items") or []]
    names = [n for n in names if len(n) >= 2]
    if not trip and names:
        asked = [_k(x) for x in items or [] if _k(x)]
        shop_ok = not (shop and facts.get("shop")) or _k(shop) in _k(facts["shop"]) or _k(facts["shop"]) in _k(shop)
        if asked and shop_ok and any(a in n or n in a for a in asked for n in names):
            return True
        if any(n in g for n in names if len(n) >= 3):
            return True
    total = facts.get("total_minor")
    return bool(status_pending and isinstance(total, int) and total > 0 and total in amounts(goal))


MONTHLY_PAY = re.compile("月付")


def monthly_pay(labels: Any) -> bool:
    """这一屏的主按钮 / 付款控件里有没有月付按钮（「0元月付」「X元月付」「已减xx元月付交易」）：月付是先消费后还款、延后扣款，点了就发起支付，金额字样里的「0元」不是不扣款（2026-11-20 用户告知）。
    只在读页模型给的主按钮 / 付款按钮 / 付款控件的字里找，只升不降（把 charges_now 升成 true），不用它去放行任何东西。"""
    return any(MONTHLY_PAY.search(str(x)) for x in labels or [] if x)
