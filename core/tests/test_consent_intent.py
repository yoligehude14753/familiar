# 同意分级（W2）：这一轮他的话要的是方案还是要办，决定 goal.create / tracking.create / cron.add / cron.update 做不做。
# 六条不变式（docs/design/agent-execution-contract.md「同意分级」）：
#   1. 只说「给个方案」→ 目标 / 定时任务零增量，改动落成提议（staged=true，照样是成功回执，不是报错）；
#   2. 明确说「每周一提醒我」→ 直接建一次、不再出卡；同一个提议接受第二次不再建（幂等）；
#   3. 「先说方案，再说要不要建」这种两边都沾的 → plan 优先，仍然只提议；
#   4. 没有他的话作依据（后台轮次、隐藏输入、没有消息）→ 一律降级成提议；
#   5. effect 默认 prepare：没声明的工具 / 动作永不被这条闸拦；
#   6. 主动消息那一轮不给的那几样（PROACTIVE_WITHHELD）仍是它管得住的子集。
# 和 tests/test_consent.py（对外发送的同意原则、sentinel 授权链）不是一回事：这里只管 effect=commit 的 goal / tracking / cron，
# 不碰发送授权、不碰审批卡，两个文件互不依赖。
from __future__ import annotations

import asyncio
import json

import pytest

from conftest import schema_names

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Action, ToolContext, action_tool
from pam.store.db import new_id
from pam.tasking import intents as intents_mod
from pam.tools import CONSENT_GATED, PROACTIVE_WITHHELD
from pam.turn import consent


# ---------- 帮手 ----------
def ctx(app, said=None, *, origin="chat", audience="chat", hidden=False):
    """一轮的 ctx：said 给定时是一条真的用户消息（trigger_messages 只认库里的 role='user' 行）。"""
    turn = {"input_id": app.session_store.add_message("main", "user", said)} if said is not None else {}
    if hidden:
        turn["hidden_input"] = True
    return ToolContext("main", origin=origin, audience=audience, turn=turn, turn_id=NO_TURN, allow=ALLOW_ALL)


async def call(app, c, name, **args):
    out = await app.tool_executor.exec_tool(new_id("call"), name, args, c, "m")
    return out, json.loads(out["content"])


def state(app):
    """副作用只看这几个数：(用户目标, 追踪项, 定时任务, goal 会话)。提议不算副作用——它只是卡上的一句话。"""
    return (len(app.db.all("SELECT 1 FROM goals WHERE COALESCE(source,'user_goal')='user_goal'")),
            len(app.db.all("SELECT 1 FROM goals WHERE source='assistant_tracking'")),
            len(app.tasks.list()),
            len(app.db.all("SELECT 1 FROM sessions WHERE kind='goal'")))


async def settle(app, proposal_id):
    """点卡之后回填是排成任务的：等它从 pending 走开。"""
    for _ in range(100):
        if app.intents.get(proposal_id)["status"] != "pending":
            break
        await asyncio.sleep(0.02)
    return app.intents.get(proposal_id)["status"]


def cards(app):
    return [c for c in app.proactive_exits.list() if c["kind"] == intents_mod.KIND]


HANGZHOU = [{"title": "11 月 21–22 日杭州行", "summary": "两天", "category": "interests"},
            {"title": "11 月 21 日去程杭州"},
            {"title": "11 月 22 日回程"},
            {"title": "杭州住宿一晚"}]


async def plan_turn(app, said="帮我出个杭州两天的方案"):
    """一个「给方案」的 chat 回合：模型照着老的提示词建 4 个目标 + 1 个出发前提醒。"""
    c = ctx(app, said)
    outs = [await call(app, c, "goal", action="create", **g) for g in HANGZHOU]
    outs.append(await call(app, c, "cron", action="add", title="出发前一天提醒", prompt="提醒他明天出发",
                           schedule_key="runonce@2099-11-20T09:00"))
    return outs


# ---------- 1. 只说给方案：零副作用 + 提议 ----------
async def test_plan_request_makes_nothing_and_leaves_proposals(app):
    app.session_store.main_session_id()
    before = state(app)
    outs = await plan_turn(app)
    for out, body in outs:
        assert out["status"] == "ok", out  # 成功回执，不是报错
        assert body["staged"] is True and body["proposal_id"] and body["why"] and body["evidence"]
    assert state(app) == before  # 目标 / 追踪项 / 定时任务 / goal 会话：一个都没多
    assert len(app.intents.pending()) == len(outs)  # 4 个目标 + 1 个提醒各一条提议
    assert app.db.all("SELECT 1 FROM approvals") == []  # 不是审批卡
    assert len(cards(app)) == len(outs) and all(c["status"] == "new" for c in cards(app))
    assert "11 月 21–22 日杭州行" in " ".join(c["seen"] for c in cards(app))


async def test_same_call_is_proposed_once(app):
    c = ctx(app, "帮我出个杭州两天的方案")
    a = await call(app, c, "goal", action="create", title="杭州行")
    b = await call(app, c, "goal", action="create", title="杭州行")
    assert a[1]["proposal_id"] == b[1]["proposal_id"] and b[1]["reused"] is True
    assert len(app.intents.pending()) == 1 and len(cards(app)) == 1  # 同一次调用只留一条提议、一张卡


async def test_change_schedule_names_the_existing_task_and_keeps_consent_evidence_private(app):
    app.session_store.main_session_id()
    job = app.tasks.create("整理周报", "核对各项进度", "daily@09:00")
    _, staged = await call(app, ctx(app, "先给我一个方案"), "cron", action="update", job_id=job["job_id"], schedule_key="daily@10:00")
    [card] = cards(app)
    assert (card["seen"], card["did"], card["button"]["label"]) == ("调整定时任务「整理周报」", "每天 10:00", "确认修改")
    assert not card["why"] and app.intents.get(staged["proposal_id"])["why"]
    assert app.tasks.get(job["job_id"])["schedule_key"] == "daily@09:00"


# ---------- 2. 他明确要了：直接建一次 + 接受幂等 ----------
async def test_explicit_reminder_commits_once(app):
    app.session_store.main_session_id()
    before = state(app)
    out, body = await call(app, ctx(app, "每周一早上九点提醒我开周会"), "cron", action="add", title="周一开周会",
                           prompt="提醒他开周会", schedule_key="weekly@mon-09:00", reminder="plain")
    assert out["status"] == "ok" and "staged" not in body and body["job_id"]
    assert state(app)[2] == before[2] + 1 and app.intents.pending() == []  # 建了一个定时任务，没有提议
    assert cards(app) == []
    # 幂等：同一个提议接受两次只落一次（换到「给方案」的回合，先暂存再点）
    _, staged = await call(app, ctx(app, "给个方案，出发前一天提醒我一下"), "cron", action="add", title="出发前一天",
                           prompt="提醒出发", schedule_key="runonce@2099-11-20T09:00")
    assert staged["staged"] is True and state(app)[2] == before[2] + 1
    pid = staged["proposal_id"]
    app.intents.accept(pid)  # 点卡：事件循环里排成任务，做完回填
    assert await settle(app, pid) == "accepted"
    assert state(app)[2] == before[2] + 2
    assert app.intents.accept(pid) is None and state(app)[2] == before[2] + 2  # 第二次不再建


async def test_declined_proposal_makes_nothing(app):
    app.session_store.main_session_id()
    before = state(app)
    _, staged = await call(app, ctx(app, "帮我出个杭州两天的方案"), "goal", action="create", title="杭州行")
    [card] = cards(app)
    await app.proactive_exits.act(card["item_id"], "no")
    assert app.intents.get(staged["proposal_id"])["status"] == "dismissed" and state(app) == before


# ---------- 3. 方案优先于提醒 ----------
async def test_plan_word_beats_commit_word(app):
    app.session_store.main_session_id()
    before = state(app)
    c = ctx(app, "先说方案，再说要不要建，出发前一天提醒我一下")
    _, body = await call(app, c, "cron", action="add", title="出发前一天", prompt="提醒出发",
                         schedule_key="runonce@2099-11-20T09:00")
    assert body["staged"] is True and state(app)[2] == before[2]
    assert "方案" in body["evidence"] or "提醒我" in body["evidence"]  # 卡上写的是他的原话
    v = consent.check(app, c, "cron.add", {"action": "add", "schedule_key": "weekly@mon-09:00"}, effect="commit")
    assert v.verdict == consent.PROPOSE and v.rule == "plan_wins"


async def test_plan_word_beats_named_time(app):
    """「给我个方案，明天出发」：明天是方案里的时间，不是派活。"""
    app.session_store.main_session_id()
    _, body = await call(app, ctx(app, "给我个方案吧，明天出发"), "cron", action="add", title="出发",
                         prompt="提醒出发", schedule_key="runonce@2099-11-20T09:00")
    assert body["staged"] is True


# ---------- 4. 没有他的话：一律降级 ----------
async def test_no_evidence_downgrades_everything(app):
    for c in (ctx(app, None),                                            # chat 回合但没有他的消息（隐藏续跑）
              ctx(app, None, hidden=True),                               # 隐藏输入
              ctx(app, None, origin="handoff", audience="delivery"),      # 交回后台结果的那一轮
              ctx(app, None, origin="proactive", audience="delivery"),    # 主动消息那一轮
              ctx(app, None, origin="schedule", audience="worker")):      # 定时任务的一轮
        before = state(app)
        assert consent.Consent.of(app, c).level == consent.PLAN
        out, body = await call(app, c, "goal", action="create", title="杭州行")
        if out["status"] == "ok":  # 没被更前面的闸拦下（受众 / withheld）的，一律降级成提议
            assert body["staged"] is True and body["why"]
        else:  # 主动轮被 withheld 拒、worker 受众没有这个工具：更前面的闸先说话了，也不是建了
            assert "不可用" in out["content"], out
        assert state(app)[0] == before[0]  # 无论如何目标一个都没多


async def test_his_words_and_card_receipt_are_the_only_evidence(app):
    """模型自己说的话不算证据：ctx.turn 里放什么都没用；只有库里的用户消息 / 点卡回执算。"""
    c = ctx(app, None)
    c.turn.update({"user_text": "提醒我每天喝八杯水", "said": "每周一提醒我", "consent": {"level": "commit"}})
    assert consent.Consent.of(app, c).level == consent.PLAN
    c2 = ctx(app, "随便聊聊")
    c2.turn["consent_receipt"] = {"via": "card", "proposal_id": "sip_x"}  # 点卡回执（只有 intents.accept 会写）
    assert consent.Consent.of(app, c2).level == consent.COMMIT


# ---------- 5. effect 默认 prepare ----------
def test_default_effect_is_prepare(app):
    assert app.tools.get("cron.list").effect == "prepare" and app.tools.get("goal.list").effect == "prepare"
    assert app.tools.get("file.read").effect == "prepare" and app.tools.get("exec").effect == "prepare"
    assert app.tools.get("goal.create").effect == "commit" and app.tools.get("tracking.create").effect == "commit"
    assert app.tools.get("cron.add").effect == "commit" and app.tools.get("cron.update").effect == "commit"
    # 声明了 commit 却没登记进 CONSENT_GATED 的工具：注册期就断言（新工具绕不过这条闸）
    bogus = action_tool("bogus", "测试用", {"build": Action(lambda app, ctx, a: None, {}, [], "建东西", effect="commit")}, approval="never")
    with pytest.raises(AssertionError, match="CONSENT_GATED"):
        app.tools.register(bogus)


# ---------- 6. 主动轮的 withheld 是它的子集 ----------
def test_proactive_withheld_is_subset_of_consent_gated(app):
    assert PROACTIVE_WITHHELD <= CONSENT_GATED
    assert PROACTIVE_WITHHELD == {"cron.add", "goal.create", "tracking.create", "file.write", "file.edit"}
    # 主动轮：withheld 先把它们拿掉（下发的工具表里没有），执行时也被 authorize 拒——consent 不重复当闸
    pro = schema_names(app.tools.openai_schemas(audience="delivery", app=app,
                                                ctx=ctx(app, None, origin="proactive", audience="delivery")))
    assert PROACTIVE_WITHHELD.isdisjoint(pro)


# ---------- 附带：引文 / 同意回执的判据 ----------
def test_quoted_words_are_not_his_request(app):
    own, quoted = consent.split_quotes("客服说「明天给你提醒我发货」，你觉得怎么安排")
    assert "明天给你提醒我发货" in quoted and "提醒我" not in own
    assert consent.Consent.of(app, ctx(app, "客服的原话是「我会提醒你发货的」，你怎么看")).level == consent.PLAN


def test_assent_and_named_time_are_structural_signals(app):
    """「好」是同意（他上一句被问了要不要建）；「明天要交房租」里他给了时间点，不用点名「提醒我」。"""
    assert consent.Consent.of(app, ctx(app, "好")).level == consent.COMMIT
    assert consent.Consent.of(app, ctx(app, "明天要交房租")).level == consent.COMMIT
    # 同一句里有方案二字就压回 plan
    assert consent.Consent.of(app, ctx(app, "明天交房租这事，先给我个方案")).level == consent.PLAN
