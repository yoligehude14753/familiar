# 手机点按的风险复核（11-19 线上 0.4.0：携程点日期、点车站被模型报成 outbound，每一下都弹「对外发送」审批卡）。
# 根因：风险只来自操作器模型自报的 risk，而提示词写着「outbound（发送、发布、提交）…拿不准报更严的」，Core 对 outbound / destructive 一律出卡、不核实。
# 修法（产品级，与 App 无关）：Core 对 outbound 再核一次「这一下点下去到底会发生什么」（phone_risk.harmless_tap，模型读屏判）——
#   只有判成「纯选择 / 翻页 / 展开」才放行；付款（读页硬判）、删除、判不出、模型没接上、没文字依据，一律照旧出卡。
# 硬线：付款相关的点击不能被这条放行，就算模型把它说成「无害」。
# 跑：uv run pytest tests/test_phone_tap_risk.py
import asyncio

import pytest

from pam.phone import phone_risk
from test_phone_pay import CONFIRM, cards, on  # noqa: F401  on 是 fixture
from test_phone_risk import Op

PKG = "ctrip.android.view"
DATE_PICKER = [("@e1", "TextView", "选择日期", 500, 40), ("@e2", "TextView", "2026年11月", 300, 120), ("@e3", "TextView", "25", 300, 200),
               ("@e4", "TextView", "26 感恩节 十八", 400, 200), ("@e5", "TextView", "27", 500, 200), ("@e6", "TextView", "2026年12月", 300, 600)]
STATIONS = [("@e1", "EditText", "请输入目的城市/车站名", 500, 60), ("@e2", "TextView", "天津", 200, 300), ("@e3", "TextView", "天津南站", 300, 360),
            ("@e4", "TextView", "天津西站", 300, 420), ("@e5", "TextView", "上海虹桥站", 300, 480)]


def says(monkeypatch, effect, calls=None):
    """替「这一下点下去会发生什么」的读屏模型：照给定的 effect 答（真模型由 TAP_EFFECT_PROMPT 约束）。"""
    async def fake(app, run, p):
        if calls is not None:
            calls.append(p.get("label"))
        return {"effect": effect, "why": "选日期 / 选车站"} if effect else None

    monkeypatch.setattr(phone_risk, "_model_effect", fake, raising=False)


async def ask(op, on, label, els, ref, risk="outbound"):
    await op.see(PKG, els, {"action": "tap", "ref": ref, "label": label, "risk": risk})
    task = asyncio.ensure_future(op.approve(label, risk))
    try:
        return await asyncio.wait_for(asyncio.shield(task), 0.6), task
    except asyncio.TimeoutError:
        return None, task  # 出了卡在等人批


@pytest.mark.parametrize("label,els,ref", [("26 感恩节 十八", DATE_PICKER, "@e4"), ("天津南站", STATIONS, "@e3"), ("上海虹桥站", STATIONS, "@e5")])
async def test_choosing_taps_labelled_outbound_do_not_card(on, monkeypatch, label, els, ref):
    """日期选择器里的日期、车站列表里的车站：模型报了 outbound，Core 核实是纯选择 → 直接放行、不出卡，留一条审批历史（auto_allow）。"""
    says(monkeypatch, "none")
    op = await Op(on).start("在携程订一张北京南到天津南的火车票，走到付款前停下", "携程旅行")
    out, task = await ask(op, on, label, els, ref)
    assert out is not None and out["allowed"] is True and out["decision"] == "harmless_tap", out
    assert cards(on) == []
    audit = on.db.one("SELECT reason, decision FROM approvals WHERE audit=1 AND turn_id=?", (op.run_id,))
    assert audit["decision"] == "auto_allow" and label in audit["reason"]
    on.nodes.finish(op.run_id, {"ok": True, "outcome": "done", "answer": "好了"})


@pytest.mark.parametrize("effect", ["send", "delete", "unsure", "", "banana"])
async def test_anything_but_plain_choice_still_cards(on, monkeypatch, effect):
    """核实成发送 / 删除 / 付款，或判不出、模型没接上（None）、给了不认识的话：照旧出卡。"""
    says(monkeypatch, effect)
    op = await Op(on).start("在携程订一张火车票", "携程旅行")
    out, task = await ask(op, on, "26 感恩节 十八", DATE_PICKER, "@e4")
    assert out is None and len(cards(on)) == 1
    task.cancel()
    on.nodes.finish(op.run_id, {"ok": True, "outcome": "done", "answer": "好了"})


async def test_model_error_keeps_the_card(on, monkeypatch):
    async def boom(app, run, p):
        raise RuntimeError("model down")

    monkeypatch.setattr(phone_risk, "_model_effect", boom, raising=False)
    op = await Op(on).start("在携程订一张火车票", "携程旅行")
    out, task = await ask(op, on, "天津南站", STATIONS, "@e3")
    assert out is None and len(cards(on)) == 1
    task.cancel()
    on.nodes.finish(op.run_id, {"ok": True, "outcome": "done", "answer": "好了"})


async def test_payment_confirm_is_never_waved_through(on, monkeypatch):
    """硬线：确认订单页上的「极速支付」，模型把它报成 outbound、核实模型还说「无害」，也不能放行：按付款走，出付款卡，核实模型说「无害」也被付款硬判否决。"""
    calls = []
    says(monkeypatch, "none", calls)
    op = await Op(on).start("在美团买一桶水，走到付款前停下", "美团")
    await op.see("com.sankuai.meituan", CONFIRM, {"action": "tap", "ref": "@e14", "label": "极速支付", "risk": "outbound"})
    task = asyncio.ensure_future(op.approve("极速支付", "outbound"))
    for _ in range(100):
        if cards(on):
            break
        await asyncio.sleep(0.02)
    rows = cards(on)
    assert len(rows) == 1 and calls == ["极速支付"], (rows, calls)  # 核实模型被问了、说「无害」，付款硬判否决
    assert rows[0]["tool"] != "phone.task.tap"  # 付款卡，不是「对外发送」卡
    task.cancel()
    on.nodes.finish(op.run_id, {"ok": True, "outcome": "done", "answer": "好了"})


async def test_destructive_is_not_rechecked(on, monkeypatch):
    """删除类不降级：模型报 destructive 就出卡，核实模型不参与（「清除历史」这类宁可多问）。"""
    calls = []
    says(monkeypatch, "none", calls)
    op = await Op(on).start("在携程订一张火车票", "携程旅行")
    out, task = await ask(op, on, "清除", STATIONS, "@e4", risk="destructive")
    assert out is None and len(cards(on)) == 1 and calls == []
    task.cancel()
    on.nodes.finish(op.run_id, {"ok": True, "outcome": "done", "answer": "好了"})


async def test_blank_label_is_not_rechecked(on, monkeypatch):
    """手机说点的元素在元素表里没有文字（unlabeled）：没有文字依据判断，出卡。"""
    calls = []
    says(monkeypatch, "none", calls)
    op = await Op(on).start("在携程订一张火车票", "携程旅行")
    await op.see(PKG, DATE_PICKER, {"action": "tap", "x": 400, "y": 200, "risk": "outbound"})
    task = asyncio.ensure_future(op.r.call("phone.task.approve", {"run_token": op.run.token, "risk": "outbound", "label": "", "app": "x",
                                                                 "unlabeled": True, "approve_key": "kb"}, op.c))
    for _ in range(100):
        if cards(on):
            break
        await asyncio.sleep(0.02)
    assert len(cards(on)) == 1 and calls == []
    task.cancel()
    on.nodes.finish(op.run_id, {"ok": True, "outcome": "done", "answer": "好了"})


async def test_model_calling_it_a_payment_goes_the_payment_way(on, monkeypatch):
    """核实模型说这一下是付款：不当「对外发送」出卡，按付款走（phone_pay.judge 判要不要出付款卡）。"""
    says(monkeypatch, "pay")
    op = await Op(on).start("在美团买一桶水，走到付款前停下", "美团")
    await op.see("com.sankuai.meituan", CONFIRM, {"action": "tap", "ref": "@e14", "label": "极速支付", "risk": "outbound"})
    task = asyncio.ensure_future(op.approve("极速支付", "outbound"))
    for _ in range(100):
        if cards(on):
            break
        await asyncio.sleep(0.02)
    rows = cards(on)
    assert len(rows) == 1 and rows[0]["tool"] != "phone.task.tap"
    task.cancel()
    on.nodes.finish(op.run_id, {"ok": True, "outcome": "done", "answer": "好了"})
