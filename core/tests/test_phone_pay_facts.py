# R2 手机任务里的付款判断改走结构化事实（UNIFY-SPEC）：确定性单测，不调模型、不碰手机。
#   · 页面要点（page.kind / 金额 / 商家）→ 是否需要授权：判定表，不看按钮文字、不看 goal；
#   · 授权按「商家 + 金额」匹配，只比数字，不比商品 / 规格描述文字；
#   · 只读 / 意图靠建任务时模型传的 readonly / intent 字段，不在 goal / constraints 里搜词；
#   · 撤销授权是主模型调的工具（pay.revoke_consent），要看来源；
#   · 旧的正则和按文字判断的函数都已删除。
# 跑：uv run pytest tests/test_phone_pay_facts.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio

import pytest

from pam.phone import phone_pay, phone_risk, phone_use, phone_vision
from pam.base.tool_api import ToolContext
from test_phone_pay import CONFIRM, Driver, approved_on_card, cards, on  # noqa: F401  on 是 fixture


# ---------- 页面事实 → 要不要授权（判定表） ----------
@pytest.mark.parametrize("page,need", [
    ({"kind": "checkout"}, True), ({"kind": "pay"}, True),                       # 确认订单页、收银台：点主按钮要授权
    ({"kind": "cart"}, False), ({"kind": "other"}, False),                       # 购物车去结算、商品页、订单列表：点了不扣款
    ({"kind": None}, True), ({}, True), ({"kind": "unknown-kind"}, True),         # 读不出页面类型：拿不准按要授权
    ({"kind": "cart", "charges_now": True}, True),                               # 模型标了点了立即扣款：只升不降
    ({"kind": "other", "charges_now": True}, True),
    ({"kind": "cart", "charges_now": False}, False), ({"kind": "other", "charges_now": None}, False),
    ({"kind": "checkout", "charges_now": False}, False),                         # 提交订单只生成待支付订单、还没扣款：不是付款步骤，到收银台再出卡（2026-11-19）
    ({"kind": "checkout", "charges_now": None}, True), ({"kind": "checkout", "charges_now": True}, True),  # 读不出 / 会扣款：仍要授权
    ({"kind": "pay", "charges_now": False}, True),                               # 收银台页面类型不因 charges_now=false 降级
])
def test_page_facts_decide_whether_authorization_is_needed(page, need):
    assert phone_pay.needs_authorization(page) is need


@pytest.mark.parametrize("button", ["确定", "支付", "极速支付", "去结算", "提交订单", "好的", ""])
def test_button_text_never_changes_the_decision(button):
    """同一页事实，按钮上写什么字结论都一样（旧版按按钮文字猜是不是付款）。"""
    assert phone_pay.needs_authorization({"kind": "checkout", "pay_button": button}) is True
    assert phone_pay.needs_authorization({"kind": "cart", "pay_button": button}) is False


# ---------- 授权按「商家 + 金额」匹配 ----------
SEEN = {"total_minor": 1650, "shop": "示例好水送到家（示例站）", "items": [{"name": "景田饮用水18.9L/桶装水", "spec": "单桶空桶需要押金", "qty": 1}]}


@pytest.mark.parametrize("now,same", [
    ({"total_minor": 1650, "shop": "示例好水送到家（示例站）", "items": []}, True),                                   # 商品行读不到不影响
    ({"total_minor": 1650, "shop": "示例好水送到家（示例站）", "items": [{"name": "完全不同的描述文字", "spec": "红色 L码", "qty": 3}]}, True),  # 描述文字不参与匹配
    ({"total_minor": 1650, "shop": None, "items": []}, True),                                                          # 商家读不到不拦
    ({"total_minor": 1646, "shop": "示例好水送到家（示例站）"}, False),                                                   # 收银台立减几分：金额不等，重新出卡（没有容差）
    ({"total_minor": 1850, "shop": "示例好水送到家（示例站）"}, False),                                                  # 金额变了
    ({"total_minor": None, "shop": "示例好水送到家（示例站）"}, False),                                                  # 批的有金额、现在读不到：不是同一单，重新出卡（2026-11-20）
    ({"total_minor": 1650, "shop": "百果园（望京店）"}, False),                                                          # 明确是另一家
])
def test_authorization_matches_by_merchant_and_amount_only(now, same):
    assert phone_pay.same_order(SEEN, now) is same


def test_same_order_ignores_description_text_even_when_amount_matches():
    """卡上批的规格文字和页面上写的逐字对不上（11-16 老问题）：金额、商家一致就是同一单。"""
    seen = {**SEEN, "items": [{"name": "景田饮用水18.9L/桶装水", "spec": "规格: 18.9L 19点后下单次日优先派送", "qty": 1}]}
    now = {"total_minor": 1650, "shop": SEEN["shop"], "items": [{"name": "景田饮用水 18.9升", "spec": "单桶空桶需要押金", "qty": 1}]}
    assert phone_pay.same_order(seen, now) is True


def test_user_trimmed_card_still_matches_when_page_total_is_not_more():
    """用户在卡上去掉几样后批的（total_at_most）：现在这一屏的金额不超过批的，就是同一单。"""
    seen = {**SEEN, "total_at_most": True}
    assert phone_pay.same_order(seen, {"total_minor": 1200, "shop": SEEN["shop"]}) is True
    assert phone_pay.same_order(seen, {"total_minor": 2600, "shop": SEEN["shop"]}) is False




async def test_cart_never_needs_a_card_but_checkout_does_even_if_button_says_confirm(on):
    """同一个按钮名「确定」：页面是购物车就放行，页面是确认订单就出卡。"""
    from test_phone_pay import CART

    d = await Driver(on).start()
    out = await d.tap(CART, "@e6", "确定")
    assert out["allowed"] is True and out["decision"] == "not_payment" and cards(on, d.run_id) == []
    task = asyncio.ensure_future(d.tap(CONFIRM, "@e14", "确定"))
    for _ in range(300):
        if cards(on, d.run_id):
            break
        await asyncio.sleep(0.01)
    assert len(cards(on, d.run_id)) == 1
    task.cancel()


# ---------- readonly / intent 字段 ----------
class _R:
    def __init__(self, params):
        self.goal, self.params = "只读，别买，不下单", params


def test_readonly_field_is_effective_and_text_is_not_searched():
    assert phone_pay.readonly(_R({"readonly": True})) is True
    assert phone_pay.readonly(_R({"constraints": ["只读", "别下单", "不要买"]})) is False
    assert phone_pay.readonly(_R({})) is False


async def test_readonly_field_reaches_the_run_params(on):
    d = await Driver(on).start("看一下", readonly=True, intent="browse")
    p = phone_use._by_id(d.run_id).params
    assert p["readonly"] is True and p["intent"] == "browse"
    out = await on.tools.get("phone.use").handler(on, ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "只读，别买，不下单", "app_hint": "美团"})
    p2 = phone_use._by_id(out["run_id"]).params
    assert "readonly" not in p2 and "intent" not in p2  # 文字里写了什么都不记成字段


async def test_phone_use_schema_exposes_the_fields(on):
    props = on.tools.get("phone.use").parameters["properties"]
    assert props["readonly"]["type"] == "boolean" and set(props["intent"]["enum"]) == {"buy", "browse", "other"}


# ---------- 聊天文字不撤销付款记录 ----------


async def test_chat_words_alone_do_not_revoke_anything(on):
    """旧版在用户的话里搜「别付 / 算了」去撤授权；现在只有模型调工具才撤。"""
    from test_phone_pay import say

    await approved_on_card(on)
    say(on, "main", "user", "算了，先别付了，不买了")
    assert [r["source"] for r in on.db.all("SELECT source FROM pay_consents WHERE session_id='main' AND revoked_at IS NULL")] == ["card"]


# ---------- 旧的正则和按文字判断的函数都已删除 ----------
@pytest.mark.parametrize("mod,names", [
    (phone_pay, ("button_kind", "_kind", "STEP_BUTTONS", "STEP_PATTERNS", "READONLY_WORDS", "READONLY_GOAL_WORDS", "_NEG", "_NEG_BEFORE", "said_stop",
                 "_SPEND", "_BUY_GOAL", "_EXPECT_CARD", "_STOPPED_BEFORE_PAY", "_pay_buttons", "_at_pay_stage")),
    (phone_risk, ("scrub", "scrub_args", "claims_consent", "tell", "_NEG", "_SENTENCE")),
])
def test_old_text_rules_are_gone(mod, names):
    left = [n for n in names if hasattr(mod, n)]
    assert left == []


def test_vision_risk_words_are_gone():
    """M62：Core 的按钮风险词表删了，风险只来自模型报的字段（缺字段手机端一律审批，见 test_phone_risk_fields.py）。"""
    assert [n for n in ("_RISK_WORDS", "classify", "stricter") if hasattr(phone_vision, n)] == []
