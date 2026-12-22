"""T-171：这一单之前在卡上批过、新任务又走到付款这条路。2026-11-29 起一次批准只属于一个请求：
新任务不借用旧批准，照当前这一屏重新出卡；多出来的商品由卡上默认不勾选、注明（见 test_phone_pay 第 3 块）。
聊天里说的「付吧」不算批准。假手机节点、假模型同 test_phone_pay。"""
import asyncio

import pytest

from test_phone_pay import CONFIRM, Driver, _waits_for_result, approved_on_card, cards, confirm_with, no_recard, on, shown_then_said  # noqa: F401

pytestmark = pytest.mark.asyncio

EXTRA = "0娃哈哈 饮用纯净水 5.5l*4瓶/箱"


def audits(app, run_id):
    return app.db.all("SELECT * FROM approvals WHERE audit=1 AND turn_id=?", (run_id,))


async def test_earlier_approval_does_not_carry_to_a_new_task_with_extra_item(on):
    """一次批准只属于一个请求（用户 11-29 定）：上一件任务在卡上批过 ¥16.5 这一单，新任务走到付款按钮、购物车多了一箱，
    不借用旧批准直接点，也不按旧金额自己改单：照这一屏重新出卡，卡上如实写两样和 ¥36.5，用户拒绝就不点。"""
    await approved_on_card(on)
    d = await Driver(on).start()
    task = asyncio.ensure_future(d.tap(confirm_with("¥36.5", EXTRA), "@e14", "极速支付"))
    for _ in range(300):
        if cards(on, d.run_id):
            break
        await asyncio.sleep(0.01)
    (row,) = cards(on, d.run_id)
    shown = str(on.sentinel.view(row)["card"])
    assert not task.done() and "娃哈哈" in shown and "¥36.5" in shown
    on.sentinel.decide(row["approval_id"], "deny")
    out = await asyncio.wait_for(task, 3)
    assert out["allowed"] is False and audits(on, d.run_id) == []  # 没点
    res = await d.end({"ok": True, "outcome": "stopped", "message": "停下了"})
    assert "你没有批准" in str(res.get("question"))




async def test_said_pay_without_having_seen_the_order_still_gets_a_card(on):
    """他说「直接付」时还没看过这一单（助手没把金额告诉过他）：不算批准，照样出一张卡。"""
    from test_phone_pay import say
    say(on, "main", "user", "直接帮我付款吧")
    d = await Driver(on).start()
    import asyncio
    task = asyncio.ensure_future(d.tap(CONFIRM, "@e14", "极速支付"))
    for _ in range(300):
        if cards(on, d.run_id):
            break
        await asyncio.sleep(0.01)
    assert len(cards(on, d.run_id)) == 1
    task.cancel()
