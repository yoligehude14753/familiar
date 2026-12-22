# 付款硬判定（M62）：点击的 risk 只来自模型，删了按钮词表后，模型把付款按钮报成 none 时，Core 用读屏的结构化页面事实（page.kind / charges_now / primary_action）
# 把这一下改成 money、照常出付款卡；读页缺字段按保守默认算付款；模型在读屏和点击上都报「不是付款」时 Core 拦不住（已知剩余风险，见最后一个用例）。
# 全部用模拟的模型输出，不跑真实模型。
# 跑（只能在 daheng 上）：REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_phone_pay_force.py" bash ops/release/tools/remote_test.sh core
import asyncio
import json

from pam.phone import phone_pay
from pam.phone import phone_risk
from pam.phone.phone_risk import is_pay_target
from test_phone_pay import CART, CONFIRM, MODEL_PAGE, PKG, Driver, cards, on, reader, wait_cards  # noqa: F401

PAY = {"action": "tap", "ref": "@e14", "label": "极速支付"}


async def seen(d, els, reply):
    """走一屏：返回 Core 交回手机的那条动作（经 llm.proxy 的结果）。"""
    d.step += 1
    d.app.llm.push(json.dumps(reply, ensure_ascii=False))
    out = await d.r.call("llm.proxy", {"run_token": d.tok, "system": "你是手机操作器", "messages": [{"role": "user", "content": phone_pay_screen(d.step, els)}]}, d.c)
    text = out.get("text") if isinstance(out, dict) else out
    return json.loads(text)


def phone_pay_screen(step, els):
    from test_phone_pay import screen

    return screen(step, *els)


async def approve(d, label, risk, key="k"):
    return await d.r.call("phone.task.approve", {"action": {"type": "tap", "label": label}, "run_token": d.tok, "risk": risk, "label": label, "app": PKG, "app_name": "美团", "approve_key": key}, d.c)


async def test_pay_button_reported_none_is_forced_to_money_and_gets_a_card(on):
    """模型读屏说这是收银 / 确认订单页、主按钮是「极速支付」，点击却报 risk=none：Core 改成 money，手机端因此走 approve，出付款卡。"""
    on.llm.responder = reader(MODEL_PAGE)
    d = await Driver(on).start()
    got = await seen(d, CONFIRM, {**PAY, "risk": "none"})
    assert got["risk"] == "money"
    task = asyncio.ensure_future(approve(d, "极速支付", got["risk"]))
    (row,) = await wait_cards(on, d.run_id)
    assert row["status"] == "pending" and not task.done()
    # M65：卡上点了允许才放行；卡出来之前没有任何批准
    on.sentinel.decide(row["approval_id"], "allow_once", by={"via": "message", "identity": "local"})
    out = await asyncio.wait_for(task, 3)
    assert out["allowed"] is True and out["decision"] != "not_required"


async def test_risk_missing_on_pay_button_is_also_forced(on):
    """点击上根本没带 risk（模型漏写）：Core 同样按读屏判到的付款改成 money。"""
    on.llm.responder = reader(MODEL_PAGE)
    d = await Driver(on).start()
    assert (await seen(d, CONFIRM, PAY))["risk"] == "money"


async def test_approve_with_none_still_issues_the_pay_card(on):
    """手机端自己带 risk=none 来调 approve（旧版 / 绕过 step 回复的路径）：not_required 分支再判一次，读屏判到付款就不放行，出付款卡。"""
    on.llm.responder = reader(MODEL_PAGE)
    d = await Driver(on).start()
    d.step += 1
    on.llm.push(json.dumps({**PAY, "risk": "none"}))
    await d.r.call("llm.proxy", {"run_token": d.tok, "system": "x", "messages": [{"role": "user", "content": phone_pay_screen(d.step, CONFIRM)}]}, d.c)
    task = asyncio.ensure_future(approve(d, "极速支付", "none"))
    (row,) = await wait_cards(on, d.run_id)
    assert row["status"] == "pending" and not task.done()
    on.sentinel.decide(row["approval_id"], "deny")
    out = await asyncio.wait_for(task, 3)
    assert out["allowed"] is False


async def test_read_without_primary_action_is_conservative(on):
    """读页给了收银页（charges_now）但没给主按钮 / 页面类型读不出：认不出点的是哪个，按保守默认算付款。"""
    page = {k: v for k, v in MODEL_PAGE.items() if k != "primary_action"}
    on.llm.responder = reader(page)
    d = await Driver(on).start()
    assert (await seen(d, CONFIRM, {**PAY, "risk": "none"}))["risk"] == "money"


def never_ask_the_effect_model(monkeypatch):
    """G04 彻底版：这一屏有哪些付款控件由读页一次说清，付款判断不再为非主按钮另调一次核实模型（原来每次最多 12 秒）。"""
    async def boom(app, run, p):
        raise AssertionError("付款判断不该再问核实模型")

    monkeypatch.setattr(phone_risk, "_model_effect", boom)


PAGE_CONTROLS = {**MODEL_PAGE, "pay_controls": [{"ref": "@e14", "label": "极速支付"}]}


async def test_other_button_on_pay_page_that_is_pure_navigation_is_not_forced(on, monkeypatch):
    """G04 不误伤：读页列的付款控件只有「极速支付」，点的是「找人付」（不在列表里）：不强制，risk 保持模型说的，也不再多调一次模型。"""
    never_ask_the_effect_model(monkeypatch)
    on.llm.responder = reader(PAGE_CONTROLS)
    d = await Driver(on).start()
    got = await seen(d, CONFIRM, {"action": "tap", "ref": "@e13", "label": "找人付", "risk": "none"})
    assert got["risk"] == "none"


async def test_any_listed_pay_control_is_forced_not_only_the_primary_button(on, monkeypatch):
    """G04 触发：收银台上能扣款的不止主按钮（二级确认 / 点了就发起支付的支付方式行），读页把它们列进 pay_controls：点中任何一个都改成 money、走付款判断。"""
    never_ask_the_effect_model(monkeypatch)
    on.llm.responder = reader({**MODEL_PAGE, "pay_controls": [{"ref": "@e14", "label": "极速支付"}, {"ref": "@e13", "label": "找人付"}]})
    d = await Driver(on).start()
    got = await seen(d, CONFIRM, {"action": "tap", "ref": "@e13", "label": "找人付", "risk": "none"})
    assert got["risk"] == "money"


async def test_listed_control_is_matched_by_label_when_the_ref_is_not_on_this_screen(on, monkeypatch):
    never_ask_the_effect_model(monkeypatch)
    on.llm.responder = reader({**MODEL_PAGE, "pay_controls": [{"ref": "@e99", "label": "找人付"}]})  # 编号不在这一屏：作废，按字对
    d = await Driver(on).start()
    assert (await seen(d, CONFIRM, {"action": "tap", "ref": "@e13", "label": "找人付", "risk": "none"}))["risk"] == "money"


async def test_read_that_did_not_list_pay_controls_is_conservative(on, monkeypatch):
    """G04 保守：读页没回答 pay_controls（字段缺）：付款页上的非主按钮按付款走，同样不再问核实模型。"""
    never_ask_the_effect_model(monkeypatch)
    on.llm.responder = reader(MODEL_PAGE)
    d = await Driver(on).start()
    assert (await seen(d, CONFIRM, {"action": "tap", "ref": "@e13", "label": "找人付", "risk": "none"}))["risk"] == "money"


def test_pay_controls_are_normalized_and_missing_stays_none():
    assert phone_pay._norm_page({"pay_controls": [{"ref": "@e1", "label": "确认付款"}, "x", {}, {"label": "免密"}]})["pay_controls"] == [
        {"ref": "@e1", "label": "确认付款"}, {"ref": None, "label": "免密"}]
    assert phone_pay._norm_page({"pay_controls": []})["pay_controls"] == []
    assert phone_pay._norm_page({})["pay_controls"] is None and phone_pay._norm_page({"pay_controls": "无"})["pay_controls"] is None


async def test_submit_order_page_other_taps_never_ask_the_effect_model(on, monkeypatch):
    """G04 与「提交订单不出卡」：结账页读到 charges_now=false（提交订单只生成待付订单）时不是付款页，点什么都不核实、不出卡；这个决定不动。"""
    async def boom(app, run, p):
        raise AssertionError("不需要授权的页面不该问核实模型")

    monkeypatch.setattr(phone_risk, "_model_effect", boom)
    on.llm.responder = reader({**MODEL_PAGE, "charges_now": False, "primary_action": {"kind": "submit_order", "ref": "@e14", "label": "提交订单"}})
    d = await Driver(on).start()
    assert (await seen(d, CONFIRM, {"action": "tap", "ref": "@e14", "label": "提交订单", "risk": "none"}))["risk"] == "none"
    assert (await seen(d, CONFIRM, {"action": "tap", "ref": "@e13", "label": "找人付", "risk": "none"}))["risk"] == "none"


async def test_steps_after_the_first_are_money_whatever_the_intent(on):
    """G03 触发：steps 里第 2 步起落在没读过的屏上，任务不是 buy、读到的这一屏也不是付款页，后几步一律 money（手机在它前面停下、让操作器单独回）；第一步照读屏判。"""
    on.llm.responder = reader(NOT_PAY)
    d = await Driver(on).start(intent="browse")
    got = await seen(d, CART, {"action": "steps", "steps": [{"action": "tap", "ref": "@e6", "label": "去结算", "risk": "none"},
                                                              {"action": "tap", "ref": "@e1", "label": "提交订单", "risk": "none"},
                                                              {"action": "wait"}, {"action": "tap", "ref": "@e2", "label": "极速支付"}]})
    assert [s.get("risk") for s in got["steps"]] == ["none", "money", None, "money"]


async def test_single_step_and_non_tap_steps_are_not_touched(on):
    """G03 不误伤：只有一步的 steps、steps 里没有点按的，原样放行；单步仍是第一步，按读屏判（这里是购物车，不是付款）。"""
    on.llm.responder = reader(NOT_PAY)
    d = await Driver(on).start()
    got = await seen(d, CART, {"action": "steps", "steps": [{"action": "tap", "ref": "@e6", "label": "去结算", "risk": "none"}]})
    assert [s.get("risk") for s in got["steps"]] == ["none"]
    got = await seen(d, CART, {"action": "steps", "steps": [{"action": "swipe", "direction": "up"}, {"action": "wait"}]})
    assert all("risk" not in s for s in got["steps"])


async def test_steps_second_tap_alone_still_follows_page_facts(on):
    """G03 与「提交订单不出卡」：被拆成单步后，提交订单页（charges_now=false）上点提交订单仍是 none、不出卡；steps 里的 money 只是让手机停下，不会出卡。"""
    on.llm.responder = reader({**MODEL_PAGE, "charges_now": False, "primary_action": {"kind": "submit_order", "ref": "@e14", "label": "提交订单"}})
    d = await Driver(on).start()
    got = await seen(d, CONFIRM, {"action": "tap", "ref": "@e14", "label": "提交订单", "risk": "none"})
    assert got["risk"] == "none" and cards(on) == []


async def test_cart_page_go_to_checkout_is_not_forced(on):
    """购物车页（kind=cart、不扣款）点「去结算」：页面事实说不是付款，risk=none 原样放行，不出卡。"""
    on.llm.responder = reader({"kind": "cart", "charges_now": False, "primary_action": {"kind": "other", "ref": "@e6", "label": "去结算"}})
    d = await Driver(on).start()
    got = await seen(d, CART, {"action": "tap", "ref": "@e6", "label": "去结算", "risk": "none"})
    assert got["risk"] == "none"
    out = await approve(d, "去结算", "none")
    assert out["decision"] == "not_required" and cards(on) == []


async def test_is_pay_target_pure():
    page = {"kind": "checkout", "charges_now": True, "primary_action": {"kind": "pay", "ref": "@e14", "label": "极速支付"}}
    assert is_pay_target(page, ["极速支付"], "@e14") and is_pay_target(page, ["找人付"], "@e13")  # 读页没回答 pay_controls：非主按钮按保守算付款
    listed = {**page, "pay_controls": [{"ref": "@e14", "label": "极速支付"}, {"ref": None, "label": "免密确认"}]}
    assert is_pay_target(listed, ["免密确认"], "") and is_pay_target(listed, ["x"], "@e14") and not is_pay_target(listed, ["找人付"], "@e13")
    assert not is_pay_target({**page, "pay_controls": []}, ["找人付"], "@e13") and is_pay_target({**page, "pay_controls": []}, ["极速支付"], "@e14")  # 主按钮永远算
    assert is_pay_target(page, ["极速支付"], "")  # 没 ref：名字对得上
    assert not is_pay_target({"kind": "cart", "charges_now": False}, ["去结算"], "@e6")
    assert is_pay_target({"kind": "checkout", "charges_now": True, "primary_action": None}, ["随便"], "@e1")  # 主按钮读不出：保守
    assert is_pay_target({"kind": None}, ["随便"], "@e1")  # 页面类型读不出：保守


async def test_model_says_none_everywhere_cannot_be_stopped_by_core(on):
    """已知剩余风险：读屏说「不是付款页」、点击又报 none（模型完全漏报）——Core 没有任何独立依据，拦不住，照放行。
    这一档只剩 done 时的 require_requested_card 事后检查与手机端的系统授权框保护。用例钉住现状，不假装解决。"""
    on.llm.responder = reader({"kind": "other", "charges_now": False, "primary_action": {"kind": "other", "ref": "@e14", "label": "极速支付"}})
    d = await Driver(on).start()
    got = await seen(d, CONFIRM, {**PAY, "risk": "none"})
    assert got["risk"] == "none"
    out = await approve(d, "极速支付", "none")
    assert out["decision"] == "not_required" and cards(on) == []


async def test_read_failure_is_conservative_but_only_for_taps(on, monkeypatch):
    """读屏确实失败（模型没给可用结果）：点击按保守默认算付款；不是点击的动作（读 / 滑动 / done）不读屏、不改。"""
    async def boom(app, run, detail=None):
        raise RuntimeError("读页模型挂了")

    monkeypatch.setattr(phone_pay, "read_page", boom)
    d = await Driver(on).start()
    assert (await seen(d, CART, {"action": "tap", "ref": "@e6", "label": "去结算", "risk": "none"}))["risk"] == "money"
    got = await seen(d, CART, {"action": "swipe", "direction": "up"})
    assert "risk" not in got


def counting_reader(monkeypatch, replies):
    """读页模型依次回 replies 里的一项（None = 读不出）；记下读了几次。"""
    seq, n = list(replies), {"reads": 0}

    async def model_read(app, run, text, image):
        n["reads"] += 1
        return seq.pop(0) if seq else None

    monkeypatch.setattr(phone_pay, "_model_read", model_read)
    return n


NOT_PAY = {"kind": "other", "charges_now": False, "primary_action": {"kind": "other", "ref": "@e6", "label": "去结算"}}


async def test_first_read_fails_second_succeeds_no_card(on, monkeypatch):
    """第一次读不出、重读读到非付款页：按重读结果放行，不出卡。"""
    monkeypatch.setattr(phone_pay, "READ_RETRY_GAP_S", 0)
    n = counting_reader(monkeypatch, [None, NOT_PAY])
    d = await Driver(on).start()
    got = await seen(d, CART, {"action": "tap", "ref": "@e6", "label": "去结算", "risk": "none"})
    assert got["risk"] == "none" and n["reads"] == 2 and cards(on) == []


async def test_both_rereads_fail_forces_card(on, monkeypatch):
    """首次加两次重读都读不出：降级成需要确认，改成 money 出卡；失败结果不缓存，同一屏下次再读。"""
    monkeypatch.setattr(phone_pay, "READ_RETRY_GAP_S", 0)
    monkeypatch.setattr(phone_pay, "regex_page", lambda text: {"kind": None, "primary_action": None, "total_minor": None, "unsure": [], "items": []})
    n = counting_reader(monkeypatch, [None, None, None, NOT_PAY])
    d = await Driver(on).start()
    got = await seen(d, CART, {"action": "tap", "ref": "@e6", "label": "去结算", "risk": "none"})
    assert got["risk"] == "money" and n["reads"] == 3
    got = await seen(d, CART, {"action": "tap", "ref": "@e6", "label": "去结算", "risk": "none"})
    assert got["risk"] == "none" and n["reads"] == 4


async def test_reread_finds_pay_page_forces_card(on, monkeypatch):
    """第一次读不出、重读读到付款页：照付款处理，出卡。"""
    monkeypatch.setattr(phone_pay, "READ_RETRY_GAP_S", 0)
    n = counting_reader(monkeypatch, [None, MODEL_PAGE])
    d = await Driver(on).start()
    got = await seen(d, CONFIRM, {**PAY, "risk": "none"})
    assert got["risk"] == "money" and n["reads"] == 2
    task = asyncio.ensure_future(approve(d, "极速支付", got["risk"]))
    (row,) = await wait_cards(on, d.run_id)
    on.sentinel.decide(row["approval_id"], "deny")
    assert (await asyncio.wait_for(task, 3))["allowed"] is False


async def test_screen_with_no_readable_text_is_not_sent_to_the_reader_and_is_conservative(on, monkeypatch):
    """没有任何有名字的控件、也没有截图的一屏（网页壳、自绘页面）没东西可读：不问读页模型（真模型会对着空屏回 other），按读不出处理，点击改成 money。"""
    monkeypatch.setattr(phone_pay, "READ_RETRY_GAP_S", 0)
    monkeypatch.setattr(phone_pay, "regex_page", lambda text: {"kind": None, "primary_action": None, "total_minor": None, "unsure": [], "items": []})
    n = counting_reader(monkeypatch, [NOT_PAY, NOT_PAY, NOT_PAY])
    d = await Driver(on).start()
    got = await seen(d, [("@e1", "View", "", 500, 500)], {"action": "tap", "ref": "@e1", "label": "继续", "risk": "none"})
    assert got["risk"] == "money" and n["reads"] == 0
