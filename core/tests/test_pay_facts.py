"""付款页面事实（M28）：金额 / 数量 / 收银台由 pay_facts 按固定格式取，手机和网页结账读同一段页面文字得到同一个金额；
店名、地址、商品只来自读页模型，pay_facts 只校验格式和一致性。"""
import pytest

from pam.phone import pay_facts as pf
from pam.phone import phone_pay


def test_amount_prefers_paid_over_subtotal_and_ignores_discount():
    assert pf.amount("小计 ¥120\n优惠 ¥20\n实付款 ¥100.00") == 10000
    assert pf.amount("共减¥7.5\n合计：¥ 1,288.5") == 128850
    assert pf.amount("合计 36元") == 3600


def test_no_keyword_no_amount():
    assert pf.amount("¥15.5\n¥99") is None
    f = pf.parse("确认订单\n提交订单")
    assert f.amount_minor is None and f.currency == ""


def test_quantity_and_cashier():
    f = pf.parse("水之源水站\n农夫山泉 550ml*24 ¥36 ×3\n共3件 合计 ¥108 去结算")
    assert f.quantity == 3 and f.page_amount_minor == 10800 and not f.cashier
    assert pf.quantity("结算(3)") == 3 and pf.quantity("结算 2 件商品") == 2
    assert pf.parse("交易剩余时间 14:54\n¥16.46").cashier and pf.parse("交易剩余时间 14:54\n¥16.46").page_amount_minor == 1646


# 0.3.9.5-r4 真机美团购物车 PhoneGuard.checkoutDetail 原文（节选）：「¥占」、朗读词、状态栏通知
REAL_MEITUAN = """6:10 Familiar 通知：暂时连不上 Familiar，正在重试。 Shell通知： 5G信号强度5格共5格 WLAN 信号满格。
购物车 示例小区一期 管理
示例小面馆（总店） 跳转商户详情 55 分钟达 领券
重庆小面（不可免辣）
商品勾选框 跳转商品详情
¥占17.8 预估到手价 ¥占17.42 /件 ×2
合计: ¥占200.19 明细 查看明细
全选 跳转商品详情 共优惠 ¥占22.41 结算10件商品 结算(10)"""

# 同一段页面文字：手机入口 parse(...).amount_minor、网页结账入口 check(card, text)，读出的金额（分）必须相等
PAGES = {
    "多金额页": ("小计 ¥120\n运费 ¥5\n优惠 ¥20\n实付款 ¥105.00\n提交订单", 10500),
    "千分位": ("订单\n合计：¥ 1,288.50\n去支付", 128850),
    "划线价": ("总价 ¥24\n已优惠 ¥7.5\n合计 ¥16.5\n去结算", 1650),
    "元写法": ("合计 36元", 3600),
    "无障碍文字": (REAL_MEITUAN, 20019),
}


@pytest.mark.parametrize("name", PAGES)
def test_phone_and_browser_read_the_same_amount(name):
    text, want = PAGES[name]
    assert pf.parse(text).page_amount_minor == want                           # 手机入口（没有模型时按格式读的校验线索）
    assert want in pf.amounts(text, "CNY")                                     # 网页入口读到的全部金额里有它
    assert pf.check({"amount_minor": want, "currency": "CNY"}, text)[0] == "ok"
    assert pf.check({"amount_minor": want + 1, "currency": "CNY"}, text)[0] == "mismatch"


def test_page_without_amount_is_unread_on_both_sides():
    text = "T 恤 ×1 数量 2 订单号 123456"
    assert pf.parse(text).amount_minor is None and pf.amounts(text) == set()
    assert pf.check({"amount_minor": 9900, "currency": "CNY"}, text)[0] == "unread"


def test_check_reads_amount_and_items_from_page():
    """网页结账出卡前 / 点提交前读页面：读不到金额、金额对不上、商品不见了都不算一致。"""
    page = "购物车\nT 恤 白色 ×1\n运费 ¥0.00\n实付 ¥99.00\n提交订单"
    card = {"amount_minor": 9900, "currency": "CNY"}
    assert pf.check(card, page)[0] == "ok"
    assert pf.check(card, page, ["T 恤 白色"])[0] == "ok"
    assert pf.check({"currency": "CNY"}, page)[0] == "unread"
    state, why = pf.check(card, page.replace("99.00", "129.00"))
    assert state == "mismatch" and "¥99.00" in why and "¥129.00" in why
    assert pf.check(card, page, ["卫衣"])[0] == "mismatch"
    assert pf.check({"amount_minor": 123450, "currency": "USD"}, "Total: $1,234.50")[0] == "ok"
    assert pf.check(card, "合计 99 元")[0] == "ok"
    assert pf.amounts("¥1,000 and USD 5", "JPY") == {1000, 5}


# ---------- 店名 / 地址 / 商品：只来自读页模型，pay_facts 只校验 ----------
PAGE = "示例好水送到家（示例站）\n景田18.9L ¥15.5 ×1\n合计 ¥16.5 共1件\n去结算"
MODEL = {"shop": "示例好水送到家（示例站）", "address": "某某小区2号楼", "items": [{"name": "景田18.9L", "qty": 1}], "total_minor": 1650}


def test_model_fields_are_taken_as_given():
    f = pf.parse(PAGE, MODEL)
    assert f.shop == MODEL["shop"] and f.address == MODEL["address"] and f.items == MODEL["items"]
    assert f.amount_minor == 1650 and f.issues == ()


def test_without_model_the_three_fields_stay_empty_with_a_reason():
    f = pf.parse(PAGE)
    assert f.shop is None and f.address is None and f.items == [] and f.issues == (pf.MODEL_MISSING,)
    assert f.amount_minor is None and f.page_amount_minor == 1650  # 规矩《付款确认》§11：没有模型时按格式读到的金额只作校验线索，不当判定


def test_model_amount_only_on_the_screenshot_is_adopted():
    """金额只在截图里（节点文字里没有这个数、也取不到别的金额）：采用读页模型的，不记问题、不要二次确认，店名 / 地址 / 商品照常采用。"""
    f = pf.parse("确认订单\n二等座 ¥61\n取消订单", {**MODEL, "total_minor": 7600})
    assert f.amount_minor == 7600 and f.issues == ()
    assert f.shop == MODEL["shop"] and f.items


def test_model_amount_not_in_text_but_text_has_another_amount_is_a_mismatch():
    f = pf.parse(PAGE, {**MODEL, "total_minor": 1280})  # 页面文字里按格式取到 ¥16.5，模型读到 12.8：两边不一致才提醒
    assert f.amount_minor == 1280 and f.page_amount_minor == 1650 and f.issues == (pf.AMOUNT_MISMATCH,)
    assert f.shop == MODEL["shop"]


def test_the_on_page_rule_is_gone():
    assert not hasattr(pf, "on_page") and not hasattr(pf, "AMOUNT_NOT_ON_PAGE")


def test_model_and_page_amount_disagree_uses_the_model_and_records_it():
    f = pf.parse(PAGE, {**MODEL, "total_minor": 1550})  # 页面上有 ¥15.5，但「合计」是 16.5
    assert f.amount_minor == 1550 and f.page_amount_minor == 1650 and pf.AMOUNT_MISMATCH in f.issues
    assert f.shop == MODEL["shop"]


def test_format_checks_drop_only_the_bad_field():
    f = pf.parse(PAGE, {**MODEL, "shop": "x" * 100, "address": 5, "items": [{"name": ""}]})
    assert f.shop is None and f.address is None and f.items == []
    assert {pf.SHOP_INVALID, pf.ADDRESS_INVALID, pf.ITEMS_INVALID} <= set(f.issues)
    assert pf.parse("合计 ¥16.5", {**MODEL, "items": ["景田", "怡宝"]}).items == ["景田", "怡宝"]


def test_more_items_than_the_page_count_are_not_adopted():
    f = pf.parse(PAGE, {**MODEL, "items": [{"name": "景田", "qty": 1}, {"name": "怡宝", "qty": 2}]})  # 页面写「共1件」
    assert f.items == [] and pf.QUANTITY_MISMATCH in f.issues and f.shop == MODEL["shop"]


def test_phone_regex_fallback_judges_nothing_and_only_hints():
    page = phone_pay.regex_page(PAGE)
    assert page["total_minor"] is None and page["regex_amount_minor"] == 1650 and page["quantity"] == 1
    assert page["kind"] is None and page["shop"] is None and page["address"] is None and page["items"] == []


def test_mask_phone():
    assert pf.mask_phone("张三 13812345678") == "张三 138****5678"


@pytest.mark.parametrize("label", ["注册", "立即注册", "同意协议并注册", "Sign up", "Create an account"])
def test_register_submit_on_a_pay_page_is_not_a_pay_point(label):
    """结账页里的注册表单：注册按钮是 type=submit，页面又写着合计，但模型标了 effect=register 且按钮文字不是付款语义，不当付款拦。"""
    info = {"button": True, "submit": True, "label": label}
    assert pf.pay_point(info, label, True, "register") is False
    assert pf.pay_point(info, label, True, None) is True  # 没标 effect 仍按页面事实拦


@pytest.mark.parametrize("label", ["注册并支付", "Sign up and pay", "", "确认订单"])
def test_register_effect_does_not_unblock_a_pay_button(label):
    """模型把按钮标成 register 也不能放行付款：文字是付款语义、或根本没有文字（纯图标）的仍拦。"""
    assert pf.pay_point({"button": True, "submit": True, "label": label}, label, True, "register") is True
