# LLM 任务管理器 · 步 8 契约 J22：「交回」是交办的最后一步，不是另一件交办（docs/design/task-system.md）。
# 同一件交办只有一个根 job：排着 → 在办 →（前台这一轮和它派出去的事都收尾了）→ 收口；收口时 delivered_at 才有值，
# 没做完（还有派出去的事在做、或停在等他回话）根不收口；没做成 / 被停 / 重启打断都带原因收口；收口之后不再有这件交办的任何 job。
from __future__ import annotations
from card_click import click, retry_click  # noqa: F401

import pytest
from jobs_contract_helpers import set_flags
from test_proactive_card_run import card, click_the_card, progress, run_of, send  # noqa: F401
from _switches import mail_send_on  # noqa: F401  send 走 message.use 发邮件，归「发邮件」模块（默认关）
from test_proactive_exits import daytime  # noqa: F401  白天：卡直接进主聊天
from test_sentinel import wait_pending

from pam.jobs import delegation
from pam.jobs import registry as R


def roots(app):
    reg = app.job_manager.peek()
    return [j for j in (reg.jobs.values() if reg else ()) if j.kind == "delegated"]


@pytest.fixture(autouse=True)
def on(monkeypatch):
    set_flags(monkeypatch, delegated__root=True)


async def test_a_finished_go_ahead_closes_its_one_root_with_delivered_at_last(app, fake_llm):
    it = card(app)
    held: dict = {}

    async def hook(messages):
        [j] = roots(app)
        held["job"], held["during"] = j, (j.state, j.delivered_at)

    fake_llm.hook = hook
    fake_llm.push(send("收到，明天三点见"))
    await click(app.proactive_exits, it["item_id"], "confirm")
    await click_the_card(app, fake_llm, send("收到，明天三点见"), "发好了。")
    await run_of(app, it["item_id"])
    j = held["job"]
    assert held["during"] == (R.RUNNING, 0.0)                               # 做的过程中：在办，还没交回
    assert j.state == R.SUCCEEDED and j.delivered_at > 0 and j.outcome == R.SUCCEEDED   # 做完：收口，交回在最后
    assert roots(app) == []                                                 # 不留第二件
    assert progress(app, it["item_id"])["state"] == "done"


async def test_the_root_waits_for_what_the_turn_dispatched_before_it_closes(app):
    it = card(app)
    ex = app.proactive_exits
    ex._set_run(it["item_id"], "queued", refs={})                          # 点了「好，去办」，主聊天正忙：先排着
    [j] = roots(app)
    assert j.key == f"cf:{it['item_id']}"
    ex.turn_started(it["item_id"], ex.get(it["item_id"])["active_attempt_id"])                                          # 轮到了
    assert j.state == R.RUNNING and ("jobs", 1) in j.claims
    ex.attach_run(it["item_id"], "prun_1", "phone")                         # 这一轮派出去一件手机任务
    ex.turn_ended(it["item_id"], "done", None, "派出去了。")
    assert j.live and j.delivered_at == 0                                   # 前台这一轮收尾了，手机那件还在做：根不收口
    ex.run_ended(it["item_id"], "prun_1", "done")                           # 手机那件做完，结果交回
    assert j.state == R.SUCCEEDED and j.delivered_at > 0 and roots(app) == []


async def test_a_failed_go_ahead_closes_with_the_reason_and_is_still_one_job(app):
    it = card(app)
    ex = app.proactive_exits
    ex._set_run(it["item_id"], "queued", refs={})
    [j] = roots(app)
    ex.turn_started(it["item_id"], ex.get(it["item_id"])["active_attempt_id"])
    ex.turn_ended(it["item_id"], "error", None, "")
    assert j.state == R.FAILED and j.reason and j.delivered_at > 0          # 没做成也要交回（告诉你没做成和原因）
    ex._set_run(it["item_id"], "queued", refs={})                          # 没办成可以再点：这是新的一次交办，不是旧那件复活
    [j2] = roots(app)
    assert j2 is not j and j2.live and j2.delivered_at == 0


async def test_a_stop_closes_the_root_as_cancelled(app):
    it = card(app)
    ex = app.proactive_exits
    ex._set_run(it["item_id"], "queued", refs={})
    [j] = roots(app)
    ex.turn_started(it["item_id"], ex.get(it["item_id"])["active_attempt_id"])
    ex.turn_ended(it["item_id"], "cancelled", None, "")
    assert j.state == R.CANCELLED and "停" in j.reason


async def test_an_unapproved_payment_style_denial_closes_as_failed(app, fake_llm):
    it = card(app)
    fake_llm.push(send("顺便问下周末要不要一起吃饭"), "没发。")
    await click(app.proactive_exits, it["item_id"], "confirm")
    [j] = roots(app) or [None]
    rows = await wait_pending(app)
    assert j is not None and j.live                                         # 等批准的过程中：整件不释放
    app.sentinel.decide(rows[0]["approval_id"], "deny")
    await run_of(app, it["item_id"])
    assert j.state == R.FAILED and "没批准" in j.reason and j.delivered_at > 0


async def test_closing_an_already_closed_or_unknown_root_is_a_no_op(app):
    assert delegation.end_root(app, "cf:nope") is None
    it = card(app)
    ex = app.proactive_exits
    ex._set_run(it["item_id"], "queued", refs={})
    ex.turn_started(it["item_id"], ex.get(it["item_id"])["active_attempt_id"])
    ex.turn_ended(it["item_id"], "done", None, "好了")
    assert roots(app) == [] and delegation.end_root(app, f"cf:{it['item_id']}") is None


async def test_switch_off_nothing_is_ever_registered(app, monkeypatch):
    set_flags(monkeypatch)
    it = card(app)
    ex = app.proactive_exits
    ex._set_run(it["item_id"], "queued", refs={})
    ex.turn_started(it["item_id"], ex.get(it["item_id"])["active_attempt_id"])
    ex.turn_ended(it["item_id"], "done", None, "好了")
    assert roots(app) == []
