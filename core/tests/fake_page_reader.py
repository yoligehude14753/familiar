"""测试用的假读页模型（M28）：生产里店名 / 地址 / 商品只来自读页模型，不再按版式正则读；这些回放用例的屏幕是固定文本，
这里按这些固定文本的写法（旧 checkout_facts 的读法，只留在测试里）替模型给出读页结果，让用例继续覆盖付款闸门。
读页模型真接上的用例（reader(...)）不走这里：先调真正的 _model_read，它没给结果才用这个。"""
from __future__ import annotations

import re

from pam.phone import pay_facts as pf
from pam.phone import phone_pay

_PHONE = pf._PHONE
_SPEC_LINE = re.compile(r"^规格\s*[：:]\s*(.+)$")
_TIMES = re.compile(r"[×xX]\s*(\d{1,3})(?!\d)")
_SUFFIX = r"(?:旗舰店|专营店|专卖店|便利店|超市|水站|药房|药店|商行|门店|店|站)"
_BASE = r"[^\s¥￥|·>（）()]"
# 「示例好水送到家（示例站）」店名本身不带后缀、括号里才有；「百果园（望京店）」「水之源水站」两种都认
_SHOP = re.compile(r"(%s{2,28}[（(][^）)\s]{0,12}%s[）)]|%s{2,28}?%s(?:[（(][^）)\s]{1,14}[）)])?)" % (_BASE, _SUFFIX, _BASE, _SUFFIX))
_SHOP_NOT = {"进店", "店铺", "全部店铺", "去店铺", "到店", "到店自取", "门店", "本店", "商店", "逛店", "关注店铺", "进入店铺", "车站", "网站"}
_ADDR_KEY = re.compile(r"(收货地址|收货人|送至|配送至|送货至|收件人|地址)[：:\s]*")
_ADDR = re.compile(r"[\u4e00-\u9fa5]{2,}(?:省|市|区|县|镇|路|街|道|巷|村|小区|花园|苑|大厦|栋|幢|单元|号楼|号院)[\u4e00-\u9fa5\w\-（）()]*\d")
_PHONE = re.compile(r"(?<!\d)(1\d{2})\d{4}(\d{4})(?!\d)")
_SPEC = re.compile(r"\d+(?:\.\d+)?\s*(?:L|升|ml|mL|ML|kg|KG|g|斤|克|片|粒|瓶|桶|箱|袋|盒|包|支|枚|只|罐|听)|[*×xX]\s*\d+")
_PRICE = re.compile(r"[¥￥]\s*\d[\d,]*(?:\.\d{1,2})?")
_ITEM_NOT = re.compile(r"(%s|总价|优惠|共减|配送费|打包费|运费|满\d|券|红包|起送|起购|地址|收货|送至|无理由|退货|退换|运费险|假一赔|发票|备注|共\s*\d+\s*件|\d\*{3,}\d|先生|女士)"
                       % "|".join(pf.AMOUNT_KEYS))
# 收货一栏只放地址：带钱数、优惠、支付字样的那行不是地址（收银台「月付省钱0.04 元，含优惠立减等」）
_NOT_ADDR = re.compile(r"[¥￥]|\d\s*元|优惠|立减|省钱|红包|券|月付|支付|付款|折扣")
_FRAGMENT = re.compile(r"(?:^|\s)[.,]\d{1,2}(?=\s|$)")  # 去掉价格后剩下的「.5」这类残片
# 推荐区 / 失效区的分区标题：从这一行往下不是这一单的商品（购物车里这些区在已选商品下面）
_ZONE = re.compile(r"^(?:为你推荐|猜你喜欢|推荐商品|店铺推荐|店内推荐|热销推荐|人气推荐|热卖|大家都在买|看了又看|买了又买|凑单|去凑单|顺手买|换购|加价购|"
                   r"失效商品|失效宝贝|已失效|下架商品|无货商品|售罄商品|以下商品无法购买|不可购买)")
_GONE = re.compile(r"已失效|失效|已下架|售罄|无货|不可购买")




def shop(lines: list[str]) -> str | None:
    for ln in lines:
        for m in _SHOP.finditer(ln):
            s = m.group(1).strip()
            if _ITEM_NOT.search(ln[:m.start()]) or _SPEC_LINE.match(ln):
                break
            if s not in _SHOP_NOT and not s.startswith(("进", "去", "到")) and len(s) >= 4:
                return s
    return None


def address(lines: list[str]) -> str | None:
    """收货信息一行：有关键词的那行优先，否则像地址的一行；手机号打码，最多 60 字"""
    lines = [ln for ln in lines if not _NOT_ADDR.search(ln)]
    hit = next((ln for ln in lines if _ADDR_KEY.search(ln) and (_ADDR.search(ln) or len(_ADDR_KEY.sub("", ln).strip()) >= 4)), None) \
        or next((ln for ln in lines if _ADDR.search(ln)), None)
    if not hit:
        return None
    s = _PHONE.sub(r"\1****\2", _ADDR_KEY.sub("", hit, count=1).strip())
    return s[:60] or None


def items(lines: list[str], skip: set[str]) -> list[str]:
    """商品：「规格:」行的上一行是品名（带上规格和后面两行内的 ×N）；没有规格行时取带规格字样（18.9L、550ml*24、×3）的行。
    金额 / 优惠 / 地址 / 店铺那行不算；推荐区、失效区标题往下的不算，带失效 / 售罄字样的不算；去掉价格，最多 5 条"""
    out: list[str] = []
    used: set[int] = set()
    cut = next((i for i, ln in enumerate(lines) if len(ln) <= 20 and _ZONE.match(ln)), len(lines))
    lines = [("" if _GONE.search(ln) else ln) for ln in lines[:cut]]

    def add(s: str) -> None:
        s = re.sub(r"\s{2,}", " ", _FRAGMENT.sub(" ", _PRICE.sub("", s))).strip(" ·|")
        if 2 <= len(s) <= 60 and re.search(r"[\u4e00-\u9fa5A-Za-z]", s) and s not in out:
            out.append(s)

    for i, ln in enumerate(lines):
        m = _SPEC_LINE.match(ln)
        if not m or i == 0 or not lines[i - 1] or lines[i - 1] in skip or _ITEM_NOT.search(lines[i - 1]):
            continue
        n = next((t.group(1) for t in (_TIMES.search(x) for x in lines[i + 1:i + 3]) if t), None)
        add(f"{lines[i - 1]}（{m.group(1).strip()}）" + (f" ×{n}" if n else ""))
        used.update((i - 1, i))
    for i, ln in enumerate(lines):
        if i in used or ln in skip or _SPEC_LINE.match(ln) or not _SPEC.search(ln) or _ITEM_NOT.search(ln):
            continue
        add(ln)
    return out[:5]




def _item(s: str) -> dict:
    m = re.match(r"^(.*?)(?:[（(]([^）)]*)[）)])?\s*(?:×\s*(\d+))?$", s.strip())
    name, spec, qty = (m.group(1), m.group(2), m.group(3)) if m else (s, None, None)
    return {"name": (name or s).strip(), "spec": (spec or "").strip() or None, "qty": int(qty) if qty else None}


# 付款相关的三个页面事实（paid / primary_action / pay_method）：生产里由读页模型给；这里按固定屏幕文本的写法替它给（旧的按字判断只留在测试里）
_PAID_TEXT = re.compile(r"交易成功|支付成功|付款成功|已支付成功|订单已提交|下单成功|payment (?:successful|complete)|paid successfully", re.I)
_PAY_BTN = re.compile(r"支付|付款|提交订单|确认下单|立即下单|买单|\bpay\b|place order", re.I)
_SUBMIT_BTN = re.compile(r"提交订单|确认下单|立即下单|place order", re.I)
_METHOD_WORDS = {"极速支付": "express", "普通支付": "normal", "免密支付": "password_free", "微信支付": "wechat", "支付宝": "alipay"}


def primary_of(obs: str) -> dict | None:
    """这一屏底部主按钮：靠最下面（底栏高度以下）、名字像付款 / 提交的，同一排取最右边那个。"""
    from pam.phone.phone_risk import TAB_BAR_Y

    cands = [e for e in phone_pay.elements(obs) if e[3] >= TAB_BAR_Y and len(e[1]) <= phone_pay.BUTTON_MAX and _PAY_BTN.search(e[1])]
    if not cands:
        return None
    low = max(e[3] for e in cands)
    ref, label, _, _ = max((e for e in cands if low - e[3] < phone_pay.ROW), key=lambda e: e[2])
    return {"kind": "submit_order" if _SUBMIT_BTN.search(label) else "pay", "ref": ref, "label": label}


def fake_read(obs: str) -> dict:
    """读页模型的回复（JSON 对象的 dict 形式）：金额和件数用 pay_facts 取，店名 / 地址 / 商品照旧版式读。"""
    text = phone_pay.rows(obs) if phone_pay.elements(obs) else obs
    lines = [re.sub(r"\s{2,}", " ", ln).strip() for ln in pf.clean(text).splitlines()]
    lines = [ln for ln in lines if ln]
    sh, addr = shop(lines), address(lines)
    skip = {ln for ln in lines if (sh and (ln.startswith(sh) or (sh in ln and not _SPEC.search(ln)))) or (addr and _PHONE.sub(r"\1****\2", ln).find(addr[:10]) >= 0)}
    its = [_item(x) for x in items(lines, skip)]
    qty = pf.quantity(text)
    if qty:
        n = 0
        for i, it in enumerate(its):
            n += it["qty"] or 1
            if n >= qty:
                its = its[:i + 1]
                break
    amt = pf.amount(text)
    t = text or ""
    kind = ("cart" if "去结算" in t else "checkout" if re.search(r"提交订单|确认订单|极速支付|找人付|确认支付|立即支付", t)
            else "pay" if pf.CASHIER_PAGE.search(t) or re.search(r"付款方式|选择支付方式|免密交易", t) else "other")
    prim = primary_of(obs)
    method = next((v for k, v in _METHOD_WORDS.items() if prim and prim["label"].startswith(k)), None)
    return {"kind": kind, "shop": sh, "address": addr, "items": its, "total": f"{amt / 100:.2f}" if amt is not None else None,
            "primary_action": prim, "pay_method": method, "paid": True if _PAID_TEXT.search(t) else None}


def install(monkeypatch) -> None:
    """读页模型没接上的用例：把 phone_pay._model_read 换成假读页（页面类型、店名、地址、商品照固定文本的写法给出）。"""
    async def read(app, run, text, image):
        return fake_read(text) if text else None

    monkeypatch.setattr(phone_pay, "_model_read", read)
