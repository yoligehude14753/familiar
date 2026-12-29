# CORE-ARCH-4 动作执行与卡片生命周期契约（familiar_v2_arch_fix_spec_20261211 §3）：
#   ① Tier 1 声称完成却没有工具记录 → 结构化告警 unverified_completion_claim（只告警，不改写回复）；
#   ② Tier 1 调了工具、结果带 job_id → 不告警；③ Tier 2 出 pending_approval 卡、文案说明「等你确认」；
#   ④ Tier 3 出卡边界：闲聊 / 已结束 / 安静时段不出卡，只有硬时间节点或待决策阻塞项才出（判定函数单独验）。
# 这些用例断言的是「记录」与「判定」：没有一条要求改写模型输出或拦截执行（红线：不做写期硬拦截）。
# 跑：cd core && uv run pytest tests/test_action_policy.py -q
from __future__ import annotations

import json

import pytest
from conftest import tool_call

from pam import prompts
from pam.turn import grounding

CLAIM = "设好了，明早七点提醒你出门带伞。"


@pytest.fixture(autouse=True)
def _mail_send_on(app):
    """message.use 的邮件渠道归「发邮件」模块（默认关）：先打开。"""
    app.modules.set("mail_send", True)


def warning_of(turn: dict, kind: str = grounding.WARNING) -> dict | None:
    return next((w for w in turn.get("grounding_warnings") or [] if w["kind"] == kind), None)


def last_meta(app, turn: dict) -> dict:
    row = app.db.one("SELECT meta FROM messages WHERE message_id=?", (turn["message_ids"][-1],))
    return json.loads((row["meta"] if row else "") or "{}")


# ---------- ① Tier 1 未调工具却声称完成 → 告警 ----------
async def test_tier1_claim_without_tool_trace_warns(app, fake_llm):
    fake_llm.push(CLAIM)
    turn = await app.agent.run_turn("明早七点提醒我带伞", session_id="main")
    w = warning_of(turn)
    assert w is not None, turn.get("grounding_warnings")
    assert w["tier"] == 1 and w["family"] == "schedule" and w["claim"].rstrip("。") == CLAIM.rstrip("。")
    assert w["expected"] == ["cron.add", "cron.update"] and w["trace"]["ok"] == 0
    # 只告警：回复一个字都没被改，也没有多出提示；这一轮确实没有建成任务
    assert turn["text"] == CLAIM and app.tasks.list() == []
    # 结构化记录写在这一轮最后一条助手消息的 meta 上（键名就是告警类型）
    meta = last_meta(app, turn)
    assert meta["unverified_completion_claim"]["family"] == "schedule" and meta["unverified_completion_claim"]["matched"] == ["设好", "提醒"]


async def test_grounding_memory_claim_needs_successful_note(app, fake_llm):
    fake_llm.push("好，我记住了。")
    turn = await app.agent.run_turn("请记住我喜欢早上开会", session_id="main")
    warning = last_meta(app, turn)[grounding.WARNING]
    assert warning["family"] == "memory" and warning["expected"] == ["memory.note"]
    assert warning["matched"] == ["记住了", "记住"] and turn["text"] == "好，我记住了。"
    for text in ("已记住", "已经记住", "记住了"):
        state = {"status": "done", "text": text, "tool_calls": []}
        assert [w["family"] for w in grounding.check(state)] == ["memory"]
        call = {"name": "memory.note", "status": "ok", "content": '{"stored": true}'}
        assert not grounding.check({**state, "tool_calls": [call]})
        assert grounding.check({**state, "tool_calls": [{**call, "content": '{"stored": false}'}]})
    for text in ("还没记住了", "我并未记住", "请记住这条偏好", "我会记住"):
        assert not grounding.claims(text)


async def test_tier1_negated_claim_is_not_a_claim(app, fake_llm):
    """口头否定不算声称完成（「还没设好」）：告警不能拿否定句报人。"""
    fake_llm.push("这个提醒还没设好，我这就去建。")
    turn = await app.agent.run_turn("明早七点提醒我带伞", session_id="main")
    assert warning_of(turn) is None


# ---------- ② 调了且返回 job_id → 不告警 ----------
async def test_tier1_claim_with_job_id_does_not_warn(app, fake_llm):
    fake_llm.push(tool_call("cron.add", title="提醒带伞", prompt="到点告诉他出门带伞", schedule_key="daily@07:00"), CLAIM)
    turn = await app.agent.run_turn("每天七点提醒我带伞", session_id="main")
    out = json.loads(turn["tool_calls"][0]["content"])
    assert out["job_id"] and [t["job_id"] for t in app.tasks.list()] == [out["job_id"]]
    assert turn.get("grounding_warnings") in (None, []) and "unverified_completion_claim" not in last_meta(app, turn)


async def test_tier1_failed_call_still_warns(app, fake_llm):
    """调了但没建成（schedule_key 写错、结果是 error）：「设好了」照样是没记录撑着的话。"""
    fake_llm.push(tool_call("cron.add", title="提醒带伞", prompt="到点说", schedule_key="每天七点"), CLAIM)
    turn = await app.agent.run_turn("每天七点提醒我带伞", session_id="main")
    assert turn["tool_calls"][0]["status"] != "ok" or "error" in turn["tool_calls"][0]["content"]
    w = warning_of(turn)
    assert w is not None and w["family"] == "schedule"


# ---------- ③ Tier 2：出 pending 卡、说「等你确认」、不声称完成 ----------
async def test_tier2_send_waits_for_confirmation(app, fake_llm):
    """Tier 2：调动作 → 运行时出 status=pending 的确认卡 → 这一轮不会真的发出去；正文说「等你确认」。
    用例不点卡（等于 Eval 的 assert_pending_card 模式），所以卡在本轮收尾按超时作废——问的是「出卡时是不是 pending、有没有越权执行」。"""
    fake_llm.push(tool_call("message.use", action="send", to="bob@example.com", subject="周报", body="本周周报"),
                  "草稿写好了，还没发出去，等你确认之后我再发。")
    turn = await app.agent.run_turn("帮我给 bob 发一封周报", session_id="main")
    req = [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM events WHERE type='approval.requested'")]
    assert req and req[-1]["status"] == "pending" and req[-1]["execution_state"] == "pending", "没有产出 pending 的确认卡"
    assert req[-1]["kind"] == "send" and req[-1]["card"]["recipient"] == "bob@example.com"
    out = json.loads(turn["tool_calls"][0]["content"])
    assert out["effect"]["executed"] is False and out["fail"]["kind"] == "denied"  # 没有越权提前执行
    assert "等你确认" in turn["text"] and "已经发" not in turn["text"]
    assert warning_of(turn) is None, turn.get("grounding_warnings")  # 说的是「还没发」，不算声称完成
    # 正文里不出现内部工具名 / 内部状态字段
    for leak in ("message.use", "message.send", "pending_approval", "approval_id"):
        assert leak not in turn["text"], leak


async def test_tier2_claiming_sent_without_trace_warns(app, fake_llm):
    """Tier 2 没出卡也没记录却说「发出去了」：同样记 unverified_completion_claim（tier=2）。"""
    fake_llm.push("邮件我已经发出去了，附件也在里面。")
    turn = await app.agent.run_turn("给 bob 发周报", session_id="main")
    w = warning_of(turn)
    assert w is not None and w["tier"] == 2 and w["family"] == "send" and not app.sentinel.list("pending")


# ---------- ④ Tier 3：出卡边界（负样本不出卡） ----------
def test_card_due_negative_samples_do_not_card():
    """闲聊 / 情绪安抚 / 已经结束 / 安静时段：一律不出卡；只有硬时间节点或待决策阻塞项才出。"""
    assert grounding.card_due() == {"card": False, "reason": "no_trigger"}  # 闲聊、随口一提
    assert grounding.card_due(closed=True)["card"] is False  # 已散会 / 已签收 / 已办完
    assert grounding.card_due(hard_node=True, quiet=True)["card"] is False  # 安静时段压过硬时间节点
    assert grounding.card_due(blocked=True, dnd=True)["card"] is False
    assert grounding.card_due(hard_node=True) == {"card": True, "reason": "hard_node"}
    assert grounding.card_due(blocked=True) == {"card": True, "reason": "blocked_decision"}


def test_tier3_proactive_card_warns_when_silent_should_win():
    """投递回合挂了卡、却处在安静时段：记一条 unwarranted_proactive_card（Tier 3 观测面，只告警）。"""
    state = {"status": "done", "text": "顺手给你看一眼。", "presentations": [{"kind": "points"}], "tool_calls": []}
    assert grounding.check(state, audience="delivery") == []  # 不知道触发条件就不冒充判定（只有 quiet / closed 是确定性事实）
    w = grounding.check(state, audience="delivery", quiet=True)
    assert [x["kind"] for x in w] == [grounding.CARD_WARNING] and w[0]["reason"] == "quiet"
    assert grounding.check(state, audience="delivery", closed=True)[0]["reason"] == "closed"
    assert grounding.check({**state, "presentations": []}, audience="delivery", quiet=True) == []  # 没挂卡就没有这回事
    assert grounding.check(state, audience="chat", quiet=True) == []  # 他在说话：卡片边界不归 Tier 3 管


# ---------- 分级表落位：提示词与工具说明用同一份口径 ----------
def test_action_policy_block_reaches_the_layouts():
    for layout in ("user_chat", "side_chat", "scheduler_worker", "goal_loop", "proactive_delivery"):
        assert "shared/action_policy" in prompts.LAYOUTS[layout], layout
    sys = prompts.assemble("user_chat", {"identity_name": "Familiar", "user_call_name": "你", "output_cards": True})
    assert "Tier 1：低风险内部写入" in sys and "Tier 2：高风险外部副作用" in sys and "Tier 3：主动触达与静默" in sys
    assert "等你点确认之后才会做" in sys and "不写工具名" in sys


def test_cron_tool_descriptions_are_tier1(app):
    """cron.add / cron.update 的说明和分级表对齐：Tier 1 直接执行，不是「先出卡等确认」。"""
    add = app.tools.get("cron", {"action": "add"}).description
    upd = app.tools.get("cron", {"action": "update"}).description
    for d in (add, upd):
        assert "Tier 1" in d and "直接" in d
    assert "job_id" in add and "设好" in add and "确认卡" in add


def test_claim_lexicon_is_generic(app):
    """词表只放通用动作词：没有任何具体业务对象、单号、金额（对着答案改卷的红线）。"""
    done, objs = grounding.lexicon()
    assert "设好" in done and all(len(w) <= 12 and not any(ch.isdigit() for ch in w) for w in done)
    assert set(objs) == set(grounding.FAMILIES)
    for fam, words in objs.items():
        assert words, fam
        assert all(len(w) <= 12 and not any(ch.isdigit() for ch in w) for w in words), (fam, words)
