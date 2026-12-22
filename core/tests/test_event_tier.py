# 主动消息链路按第 3 档（PROACTIVE = SCHEDULED）进模型门（用户 11-13「系统的或者说 app 主动发起的任务优先级都低，都低于用户的，在 3 以下」）：
# 消息引出的主动工单和它的判断那一步排在事件、他开的目标和闲时的活前面，当面和交办后面，永远不进 1、2 档。
# 材料、外部信息引出的照旧按闲时档。只用假模型。
from __future__ import annotations

from conftest import step_of
from test_proactive_dedup import WHO, cards, model, run, say, water
from test_proactive_dedup import phone  # noqa: F401
from test_proactive_event_chain import phone as _phone  # noqa: F401

from pam.model import model_gate as mg


def test_which_work_counts_as_event(app):
    pw = app.proactive_work
    assert all(pw.event_work({"trigger": {"kind": k}}) for k in ("event", "calendar", "reaction"))
    assert not any(pw.event_work({"trigger": {"kind": k}}) for k in ("material", "external", "background", "manual", ""))
    assert not pw.event_work({"trigger": {}}) and not pw.event_work({})


def test_proactive_tier_is_third_and_below_user_tiers():
    assert mg.PROACTIVE == mg.SCHEDULED == 2 and mg.TIERS[mg.PROACTIVE] == "scheduled"
    assert mg.USER < mg.DELEGATED < mg.PROACTIVE < mg.EVENT < mg.GOAL < mg.IDLE


async def test_worker_turn_tier_follows_the_work(app, fake_llm):
    tiers: list[int | None] = []

    async def hook(messages):
        tiers.append(mg.priority())

    fake_llm.hook = hook
    fake_llm.push("查完了。", "查完了。")
    pw = app.proactive_work
    await pw._worker_turn(app.session_store.new_session("task", title="主动核实：消息引出的"), "核实一下", limit=0, event=True)
    await pw._worker_turn(app.session_store.new_session("task", title="主动产出：材料引出的"), "整理一下", limit=0)
    assert tiers == [mg.PROACTIVE, mg.IDLE]


async def test_message_judge_check_and_offer_all_run_as_proactive_tier(phone, fake_llm):
    seen: list[tuple[str, int | None]] = []

    async def hook(messages):
        seen.append((step_of(messages), mg.priority()))

    fake_llm.hook = hook
    model(fake_llm, lambda sig, p: water(research="上次订的是哪一家、今天还送不送"))
    [r] = await run(phone, say(f"{WHO}问：家里水快喝完了，要不要订"))
    assert r["outcome"] == "enqueued" and len(cards(phone)) == 1
    steps = {s for s, _ in seen}
    assert {"proactive/judge", "proactive_work/offer", ""} <= steps  # 判断、只读核实的那一轮（没有管线步骤名）、写提议
    tiers = {t for s, t in seen if s in ("proactive/judge", "proactive_work/offer", "")}
    assert tiers == {mg.PROACTIVE}
    assert not tiers & {mg.USER, mg.DELEGATED}  # 系统发起的不进 1、2 档