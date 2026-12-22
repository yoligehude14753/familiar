"""付款优先免密 / 默认支付方式（用户 11-20 决定）：批准之后选支付方式优先免密、默认，不为了「安全」绕开免密。
不放开付款闸门：批准前什么都不点。这里测三件事——规则写进了手机操作器与主聊天的提示词；付款卡如实写「用哪种支付方式、免不免密」；
免密点完没人接手，所以只有结束页读到付成功才报已付，读不到报「未确认」。"""
import re
from pathlib import Path

from pam import prompts
from pam.phone import phone_pay

SRC = Path(phone_pay.__file__).resolve().parents[1]
BASE = {"kind": "pay", "shop": "美团外卖", "total_minor": 2580, "items": [{"name": "拿铁", "spec": None, "qty": 1, "subtotal_minor": 2580, "checked": True, "wanted": True}],
        "address": "某地址", "recipient": "张", "eta": {"text": "预计 18:30", "estimated": False}, "charges_now": True}
TRIP = {"code": "G1063", "date": "11-21", "from": "北京南 09:28", "to": "天津南 10:02", "seat": "二等座", "people": ["张三"]}


def _fields(page: dict) -> dict:
    return {f["label"]: f["value"] for f in phone_pay.card_args("美团", "免密交易", page)["fields"]}


# ---------- 规则：稳定规则写在提示词里，不绑某个 App 的坐标 ----------
def test_operator_rules_prefer_nopass_default_but_never_before_approval():
    t = prompts.render("blocks/runtime/phone_payment")
    # 一次批准只属于一个请求：每个需批准的付款动作前都要先有付款卡（比旧的「每一单第一次」更严）
    for must in ("优先用 App 默认的", "不用输密码", "月付", "不要为了「更安全」", "批准前什么付款控件都不点", "每个需批准的付款动作前仍然必须先有付款卡的批准", "不猜", "没确认", "火车票支付一律要输密码，不找免密", "500 元以上"):
        assert must in t, must
    assert not re.search(r"\d{3,4}\s*[,，]\s*\d{3,4}", t.split("## 选支付方式")[1])  # 规则里没有写死的坐标


def test_chat_side_ready_prompt_says_prefer_default_nopass():
    t = (SRC / "prompts/blocks/venue/phone_ready.md").read_text(encoding="utf-8")
    line = next(x for x in t.split("\n") if x.startswith("  - 支付方式："))
    assert "优先 App 默认的、免密的那种" in line and "批准前什么都不点" in line
    assert "火车票支付一律要输密码" in line and "这两种不写「优先免密」" in line


# ---------- 付款卡如实写支付方式 ----------
def test_card_says_nopass_when_page_says_nopass():
    f = _fields({**BASE, "pay_method_text": "美团月付", "nopass": True})
    assert f["支付方式"] == "将用美团月付，免密扣款 ¥25.8"


def test_card_for_enum_nopass_methods_without_text():
    assert _fields({**BASE, "pay_method": "express"})["支付方式"] == "将用极速支付，免密扣款 ¥25.8"


def test_card_does_not_claim_nopass_when_page_does_not_say():
    v = _fields({**BASE, "pay_method": "wechat"})["支付方式"]
    assert v == "将用微信支付（是否免密以 App 为准）" and "免密扣款" not in v


def test_card_says_password_needed_when_page_says_so():
    v = _fields({**BASE, "pay_method_text": "银行卡 尾号1234", "nopass": False})["支付方式"]
    assert "要你自己输密码" in v and "免密扣款" not in v


def test_card_falls_back_to_app_default_when_unreadable():
    for p in (BASE, {**BASE, "pay_method": "other"}):
        assert _fields(p)["支付方式"] == "支付方式以 App 默认为准"


def test_trip_card_and_review_stage():
    page = {**BASE, "trip": TRIP, "charges_now": False, "kind": "checkout", "pay_method_text": "美团月付", "nopass": True}
    a = phone_pay.card_args("美团", "提交订单", page)
    v = {f["label"]: f["value"] for f in a["fields"]}["支付方式"]
    assert v == "将用美团月付，火车票支付要你自己输密码，不免密" and "免密扣款" not in v  # 火车票一律要密码：卡上不写免密、不写「优先免密」
    cart = phone_pay.card_args("美团", "去结算", {**BASE, "kind": "cart", "charges_now": None})
    assert cart["stage"] == "review" and "支付方式" not in [f["label"] for f in cart["fields"]]


def test_read_page_carries_method_text_and_nopass_only_when_typed():
    p = phone_pay._norm_page({"kind": "pay", "total": "25.8", "pay_method_text": "美团月付", "nopass": True})
    assert p["pay_method_text"] == "美团月付" and p["nopass"] is True
    q = phone_pay._norm_page({"kind": "pay", "total": "25.8", "nopass": "true"})  # 不是真布尔 = 没读到，不当免密
    assert q["nopass"] is None and q["pay_method_text"] is None
    assert "nopass" in phone_pay._public(p)


# ---------- 免密点完没人接手：只有读到付成功才算已付 ----------
def test_after_tap_only_a_paid_end_page_counts_as_paid():
    assert phone_pay.pay_end(True, {"paid": True, "kind": "other"}) == "paid"
    assert phone_pay.pay_end(True, None) == "unconfirmed"  # 读不到结束页
    assert phone_pay.pay_end(True, {"kind": "other", "paid": None}) == "unconfirmed"  # 免密点完页面跳走、没看到成功标志
    assert phone_pay.pay_end(False, None) is None


def test_unconfirmed_result_is_not_reported_as_paid_and_forbids_retap():
    out = phone_pay.apply_end({"ok": True, "outcome": "done"}, "unconfirmed", "免密交易")
    assert out["ok"] is False and out["outcome"] == "unconfirmed" and "没有确认已付" in out["message"]
    assert "不要告诉用户已付" in out["next"] and "不要重新点付款" in out["next"]


def test_card_does_not_claim_nopass_over_the_nopass_limit():
    v = _fields({**BASE, "total_minor": 60000, "pay_method_text": "美团月付", "nopass": True})["支付方式"]
    assert "超过免密额度" in v and "要你自己输密码" in v and "免密扣款" not in v
    assert "免密扣款" in _fields({**BASE, "total_minor": 49900, "pay_method_text": "美团月付", "nopass": True})["支付方式"]
