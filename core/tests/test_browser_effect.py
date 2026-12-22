# M35：浏览器每一步由模型标出后果（effect）。假运行时、假模型回的动作，不调真模型、不碰真网站。
# 钉住：pay → 不执行改走 checkout.submit；submit / send → 不执行改走 browser.submit；register → 直接做并记下；none → 直接做；
# 缺字段或取值不认识 → 按 submit 送审；一串里有一步 pay 整串不执行；登录专家不受限；页面结构的两条保护与 effect 取更严。
# 跑：uv run pytest tests/test_browser_effect.py
import pytest

from pam.base import design
from pam.browser import agent as ba
from pam.browser.agent import BrowserWorker, CheckoutSpecialist, LoginSpecialist
from test_browser_own_fields import SignupRuntime, _entry, mgr  # noqa: F401  mgr 是 fixture


class PlainRuntime(SignupRuntime):
    """普通按钮：不在表单里、不在评论框里。"""
    label = "继续"
    info: dict = {"button": True, "submit": False, "in_form": False, "composer": False, "composer_box": False}

    async def submit_probe(self, tab, step, pointer=None):
        return {**self.info, "label": self.label}


async def _setup(mgr, runtime=PlainRuntime, label="确认", text="欢迎，请登录或注册"):
    mgr.runtime_factory = runtime.start
    e = _entry(mgr)
    rt = await mgr.runtime(e)
    rt.label = label
    rt.texts = [text]  # 默认不是付款页：付款页上会扣款的按钮另有判定，见 test_browser_checkout_gate.py
    calls = []
    real = rt.act

    async def counted(a):
        calls.append(a)
        return await real(a)

    rt.act = counted
    return e, rt, calls


def _act(*steps):
    return {"tab": "t1", "intent": "操作页面", "actions": list(steps)}


def _click(effect="__missing__", **kw):
    step = {"kind": "click", "ref": "e9", **kw}
    if effect != "__missing__":
        step["effect"] = effect
    return step


async def test_none_runs_even_when_the_button_says_confirm(mgr):
    e, _, calls = await _setup(mgr, label="确认")
    out = await BrowserWorker(mgr, e).t_browser_act(_act(_click("none")))
    assert "error" not in out and len(calls) == 1


async def test_register_runs_and_is_recorded(mgr):
    e, _, calls = await _setup(mgr, SignupRuntime, label="继续")
    out = await BrowserWorker(mgr, e).t_browser_act(_act(_click("register")))
    assert "error" not in out and len(calls) == 1
    assert e.registrations == [{"site": "shop.example", "account": "138****5678", "told": False}]


async def test_pay_is_refused_and_pointed_at_checkout(mgr):
    e, _, calls = await _setup(mgr, label="继续")
    out = await BrowserWorker(mgr, e).t_browser_act(_act(_click("pay")))
    assert out["error"] == "needs_approval" and "browser.pay" in out["detail"] and calls == []
    out = await CheckoutSpecialist(mgr, e, {"instruction": "买一件测试商品"}).t_browser_act(_act(_click("pay")))
    assert out["error"] == "needs_approval" and "checkout.submit" in out["detail"] and calls == []


@pytest.mark.parametrize("effect", ["submit", "send"])
async def test_submit_and_send_are_refused_and_pointed_at_browser_submit(mgr, effect):
    e, _, calls = await _setup(mgr, label="继续")
    out = await BrowserWorker(mgr, e).t_browser_act(_act(_click(effect)))
    assert out["error"] == "needs_approval" and "browser.submit" in out["detail"] and calls == []


@pytest.mark.parametrize("effect", ["__missing__", None, "", "确认", "PAY", 3, "refund"])
async def test_missing_or_unknown_effect_goes_to_review(mgr, effect):
    e, _, calls = await _setup(mgr, label="继续")
    out = await BrowserWorker(mgr, e).t_browser_act(_act(_click(effect)))
    assert out["error"] == "needs_approval" and "没有标 effect" in out["detail"] and "browser.submit" in out["detail"] and calls == []
    out = await CheckoutSpecialist(mgr, e, {"instruction": "买一件测试商品"}).t_browser_act(_act(_click(effect)))  # 结账专家同样不放宽
    assert out["error"] == "needs_approval" and "checkout.submit" in out["detail"] and calls == []


async def test_one_pay_among_many_blocks_the_whole_string(mgr):
    e, _, calls = await _setup(mgr, label="继续")
    steps = [_click("none"), {"kind": "fill", "ref": "e3", "text": "x"}, _click("submit"), _click("pay"), _click("none")]
    out = await BrowserWorker(mgr, e).t_browser_act(_act(*steps))
    assert out["error"] == "needs_approval" and "browser.pay" in out["detail"] and calls == []  # pay 排在 submit 后面也按 pay 拦


async def test_steps_without_consequence_need_no_effect(mgr):
    e, _, calls = await _setup(mgr)
    out = await BrowserWorker(mgr, e).t_browser_act(_act({"kind": "scroll", "direction": "down"}, {"kind": "fill", "ref": "e3", "text": "x"},
                                                           {"kind": "navigate", "url": "https://shop.example/"}))
    assert "error" not in out and len(calls) == 1


async def test_login_specialist_is_not_limited(mgr):
    e, _, calls = await _setup(mgr, label="提交")
    sp = LoginSpecialist(mgr, e, {"instruction": "登录"})
    for step in (_click("submit"), _click("pay"), _click()):
        out = await sp.t_browser_act(_act(step))
        assert "error" not in out, out
    assert len(calls) == 3


async def test_none_with_form_submit_button_still_goes_to_review(mgr):
    """模型标了 none，但是填了字的表单里的 type=submit 按钮：页面结构保护仍然送审（取更严）。"""
    e, _, calls = await _setup(mgr, SignupRuntime, label="继续")
    out = await BrowserWorker(mgr, e).t_browser_act(_act(_click("none")))
    assert out["error"] == "needs_approval" and "browser.submit" in out["detail"] and calls == []
    design.policy("tools")  # 开关只管结构保护这一条
    assert design.policy("tools").get("browser.submit_form_buttons") is True


async def test_none_with_icon_only_button_in_composer_still_goes_to_review(mgr):
    class Icon(PlainRuntime):
        info = {"button": True, "submit": False, "in_form": False, "composer": True, "composer_box": True}

    e, rt, calls = await _setup(mgr, Icon, label="")  # 没有任何可见文字的纯图标按钮
    out = await BrowserWorker(mgr, e).t_browser_act(_act(_click("none", look="发送图标")))
    assert out["error"] == "needs_approval" and calls == []
    rt.label = "继续"  # 有文字的普通按钮：只看 effect
    assert "error" not in await BrowserWorker(mgr, e).t_browser_act(_act(_click("none")))


async def test_register_is_not_stopped_by_the_form_guard(mgr):
    e, _, calls = await _setup(mgr, SignupRuntime, label="继续")
    out = await BrowserWorker(mgr, e).t_browser_act(_act(_click("register")))
    assert "error" not in out and len(calls) == 1


async def test_browser_submit_refuses_a_pay_target(mgr):
    e, _, _ = await _setup(mgr)
    out = await BrowserWorker(mgr, e).t_browser_submit({"tab": "t1", "intent": "下单", "submit_ref": "e9", "submit_effect": "pay", "fields": []})
    assert out["error"] == "needs_payment_approval" and out["outcome"] == "not_submitted"


def test_schema_declares_effect_and_policy_regex_keys_are_gone():
    assert ba.ACT_ITEM["properties"]["effect"]["enum"] == ["pay", "submit", "send", "register", "none"]
    assert ba.SUBMIT["properties"]["submit_effect"]["enum"] == ba.CHECKOUT_SUBMIT["properties"]["submit_effect"]["enum"]
    pol = design.policy("tools")
    left = [k for k in (pol.data.get("browser") or {}) if any(w in k for w in ("patterns", "label_max", "form_allow"))]
    assert left == [], left  # 按钮文字的正则键全删，只留 submit_form_buttons（页面结构保护的开关）
    for name in ("_res", "_pays", "_registers", "_submit_step"):
        assert not hasattr(ba.Loop, name), name
