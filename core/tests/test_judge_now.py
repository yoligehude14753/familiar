# 事件判断什么时候让路（主动链路第 3 档 + 任务闸门的用户优先）：别人发来的消息不给定时任务、目标 loop、Familiar 自己的投递回合让路；
# 用户**当面**的回合在跑时后台一件也不开（runs.toml [admission] user_priority，11-15 实测后台抢带宽把回合拖到 449 s）——
# 强信号不丢，留在 queued；那一轮说完闸门立刻叫醒排队的主人，事件按第 3 档接着判、弱信号跟在后面，不等下一条消息或整点。假模型。
from __future__ import annotations

import asyncio

from test_proactive_event_chain import chain, notif, phone, publish  # noqa: F401
from test_proactive_pipeline import _companion_defaults, _restore_design_state  # noqa: F401
from test_proactive_triggers import claim, upload

from pam.model import model_gate
from pam.store.events import DELTA_TURN_DONE


def hold_turn(app, sid: str, visible: bool) -> asyncio.Future:
    from conftest import hold_turn as hold_registered_turn

    fut = asyncio.get_running_loop().create_future()
    hold_registered_turn(app.agent, sid, fut, visible=visible)
    return fut


def end_turn(app, sid: str, fut: asyncio.Future, origin: str = "chat") -> None:
    fut.set_result(None)
    app.agent.turns.finish(app.agent.turns.holder(sid), "done")
    app.bus.emit(DELTA_TURN_DONE, {"session_id": sid, "status": "done", "origin": origin})


def status(app, kind: str) -> str:
    return app.db.one("SELECT status FROM proactive_triggers WHERE kind=?", (kind,))["status"]


async def test_goal_loop_and_own_delivery_do_not_hold_message_judge(phone, fake_llm):
    app, seen = phone, {}
    fake_llm.responder = chain(seen, worth=False)
    loop_sid = app.session_store.new_session("task", title="目标的一圈")
    hold_turn(app, loop_sid, visible=False)
    hold_turn(app, app.session_store.main_session_id(), visible=False)  # Familiar 自己在主聊天里的投递回合
    await publish(app, notif())
    r = await app.proactive.tick()
    assert [x["outcome"] for x in r["results"]] == ["quiet"] and len(seen["event"]) == 1
    assert status(app, "event") == "cancelled"


async def test_user_turn_holds_judge_then_resumes_weak_right_after(phone, fake_llm, monkeypatch):
    app, seen = phone, {}
    fake_llm.responder = chain(seen, worth=False)
    tiers: list[int] = []
    real = app.llm.chat

    async def spy(*a, **kw):
        tiers.append(model_gate.priority())
        return await real(*a, **kw)
    monkeypatch.setattr(app.llm, "chat", spy)
    claim(app, "clm_jn", "他在研究量化交易策略")
    upload(app, "file_jn", "量化交易回测.pdf")
    await publish(app, notif())
    sid = app.session_store.main_session_id()
    fut = hold_turn(app, sid, visible=True)
    r = await app.proactive.tick()
    # 用户当面的回合在跑：任务闸门按 user_priority 把后台压到 0——一条都不判、一个模型调用都不发，但两条都没丢（仍在 queued）
    assert r["results"] == [] and tiers == [] and r["pending"] == 2
    assert status(app, "event") == "queued" and status(app, "material") == "queued" and not seen
    end_turn(app, sid, fut)
    for _ in range(100):
        if status(app, "material") != "queued":
            break
        await asyncio.sleep(0.02)
    # 回合结束立刻恢复：强信号按第 3 档（PROACTIVE）先判成 quiet，弱信号跟在后面按闲时档（IDLE）
    assert status(app, "event") == "cancelled" and tiers[0] == model_gate.PROACTIVE and len(seen["event"]) == 1
    assert status(app, "material") == "cancelled" and tiers[-1] == model_gate.IDLE and len(seen.get("other") or []) == 1
