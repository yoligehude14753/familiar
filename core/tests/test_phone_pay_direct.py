# 付款前至少弹一次确认（2026-11-20 用户更正：美团机票真机跑通但整个流程没提出付款确认；取代当天先记的「没弹密码就直接付」）：
#   1. 每一单第一次点付款类按钮（含月付 / 免密 / 默认支付）之前必须出一张付款卡，批了才点；批后同一单后续点按不再出卡；
#   2. 「0元月付」「X元月付」「已减xx元月付交易」一律是付款按钮：读页模型读成 charges_now=false（11-19「只在真正扣款那一刻出卡」会因此放行）时 Core 只升不降地改成 true；
#   3. 卡上写明火车票 / 大额订单付款时要输密码；弹出密码硬交接，火车票的交接话是「火车票支付需要你输入密码」；
#   4. 机械保护照旧：只读不点、没人在场不点、发起支付后不再点、同一单一个任务。金额 / 乘车人不一致不强拦。
# 去掉修复（pay_facts.monthly_pay 在 _norm_page 里的升级），第一个用例变红。跑：uv run pytest tests/test_phone_pay_direct.py
import asyncio
import json

from pam import prompts
from pam.phone import pay_facts, phone_pay, phone_use, phone_vision
from test_phone_pay import PKG, TICKET_HEAD, Driver, cards, on, reader  # noqa: F401  on 是 fixture
from test_phone_pay_one_order import CASHIER, tap

# 美团提交订单后弹出的收银台：底部是「0元月付」按钮（月付先消费后还款，立减后显示 0 元）
MONTHLY = [("@e1", "Text", "订单", 500, 30), ("@e2", "Text", "交易剩余时间 14:54", 500, 70), ("@e4", "Text", "¥16.5", 500, 110),
           ("@e21", "Text", "美团月付 (先消费后还款) 已设优先", 300, 270), ("@e55", "Button", "0元月付", 500, 955)]
# 读页模型的「错读」：把「0元月付」当成不扣款的提交订单（11-19 规则下放行的原因）
MISREAD = {"kind": "checkout", "shop": "示例好水送到家（示例站）", "total": "16.5", "address": "示例小区一期-1号楼 101 放门口", "recipient": "张先生", "pay_button": "提交订单", "charges_now": False,
           "primary_action": {"kind": "pay", "ref": "@e56", "label": "提交订单"},
           "pay_controls": [{"ref": "@e55", "label": "0元月付"}],
           "items": [{"name": "景田饮用水18.9L/桶装水", "spec": "18.9L", "qty": 1, "subtotal": "15.5", "checked": True, "wanted": True}]}


async def wait_card(on, d):
    for _ in range(300):
        if rows := cards(on, d.run_id):
            return rows
        await asyncio.sleep(0.01)
    return []


def test_monthly_pay_button_is_a_pay_button_even_if_read_as_not_charging():
    """读页模型把「0元月付」读成 charges_now=false：Core 升成 true（只升不降）；别的提交订单页（没有月付字样）不受影响。"""
    page = phone_pay._norm_page(MISREAD)
    assert page["charges_now"] is True and phone_pay.needs_authorization(page) is True
    for label in ("0元月付", "已减2元月付交易", "16.5元月付"):
        assert pay_facts.monthly_pay([None, label]) is True
    plain = phone_pay._norm_page({**MISREAD, "pay_button": "提交订单", "primary_action": {"kind": "submit_order", "ref": None, "label": "提交订单"}, "pay_controls": []})
    assert plain["charges_now"] is False and phone_pay.needs_authorization(plain) is False  # 11-19：普通提交订单（只生成待支付订单）仍不出卡




async def test_card_says_password_is_needed_for_train_tickets_and_big_orders(on):
    """卡上提醒付款时要输密码：火车票一律（不管金额），其他单不小于免密额度（500 元）；小额非火车票不写。"""
    train = {"code": "G1063", "date": "11月21日 周六", "from": "北京南 09:28", "to": "天津南 10:02", "seat": "二等", "people": ["示例乘客"]}
    base = {"kind": "pay", "shop": None, "items": [], "total_minor": 6400, "address": None, "recipient": None, "eta": None, "charges_now": True,
            "paid": None, "unsure": [], "trip": None}
    def row(page):
        args = phone_pay.card_args("美团", "普通支付", page)
        return next((f["value"] for f in args["fields"] if f["label"] == "输入密码"), None)
    assert "火车票支付一定要输入密码" in row({**base, "trip": train, "total_minor": 6400})
    assert "超过免密额度" in row({**base, "total_minor": 128000, "items": [{"name": "机票", "spec": None, "qty": 1, "subtotal_minor": 128000, "checked": True, "wanted": True}]})
    assert row({**base, "total_minor": 1650, "items": [{"name": "水", "spec": None, "qty": 1, "subtotal_minor": 1650, "checked": True, "wanted": True}]}) is None


async def test_password_page_is_a_hard_handover_with_the_train_wording(on):
    """弹出密码页：硬交接（phone_vision.guard 的 _SECRET）；火车票的交接话是「火车票支付需要你输入密码」。"""
    for label in ("支付密码", "请输入验证码", "短信校验码"):
        a = phone_vision.guard({"action": "type", "text": "123456", "label": label, "thought": ""}, PKG)
        assert a["action"] == "hand_to_user" and a["reason"] == phone_vision.SECRET_REASON
    d = await Driver(on).start("在美团买火车票")
    run = phone_use._by_id(d.run_id)
    assert phone_pay.secret_reason(on, run) == phone_vision.SECRET_REASON  # 没读到行程：通用说法
    trip = {"code": "G1063", "date": "11月21日", "from": "北京南 09:28", "to": "天津南 10:02", "seat": "二等", "people": ["示例乘客"]}
    page = {"kind": "pay", "shop": None, "items": [{"name": "G1063 二等", "spec": None, "qty": 1, "subtotal_minor": 6400, "checked": None, "wanted": None}],
            "trip": trip, "total_minor": 6400, "paid": None, "pay_left_s": None, "read_by": "model", "unsure": []}
    phone_pay._upsert_order(on, run, PKG, page)
    phone_pay.bind(on, run)
    assert "火车票支付需要你输入密码" in phone_pay.secret_reason(on, run)


def test_prompts_carry_the_final_rule():
    """提示词：付款前一定先有付款卡（含月付）、火车票一律要密码且不找「优先免密」、大额话术。"""
    text = prompts.render("blocks/runtime/phone_payment")
    assert "0元月付" in text and "一定先有用户批准的付款卡" in text and "火车票支付需要你输入密码" in text and "这单超过免密额度，需要你输入密码" in text


async def test_readonly_never_pays(on):
    """只读不点（没人在场的 HELD 由 test_phone_pay_chain_v3 覆盖）。"""
    d = await Driver(on).start("在美团只看这一单，不要买", readonly=True)
    out = await tap(d, CASHIER, "@e55", "免密交易")
    assert out["allowed"] is False and "只读" in out["feedback"] and cards(on) == []
    # 没人在场（schedule / proactive / proactive_work / hook）撞上批准不点：test_phone_pay_chain_v3.py::test_unattended_origin_hitting_a_consent_is_held_not_tapped
