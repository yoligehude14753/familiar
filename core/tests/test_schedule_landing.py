# 调度落库这条链的验收（依据 6J 的 CORE-SCHEDULE-NOT-WRITTEN，V2-C03 / V2-C04 四行）：
#   6J 的失败断言是「schedule:goals / schedule:tasks 投影为空，且 pending_cards=0」。把四行原始行逐条回看后：
#   ① C03-ds 真落了 2 条任务 + 1 条目标、C03-qwen / C04-ds 各 1 条任务 + 1 条目标，回包都带真 job_id / goal_id
#      —— 这三行的 tasks/goals 投影并不空（失败在判据口径，不在产品落库）；
#   ② C04-qwen 是真没落库，而且不是「链断了」：模型走的是 Tier 2 的 `goal.loop_start`，产品按 G-04 存成提议、
#      出确认卡 —— 卡却固定发主聊天（`_surface` 写死 `main_session_id()`），他所在的会话里只剩一句「点开始」。
#      卡不在他眼前 → 点不到 → 提议永远 pending → tasks/goals 都是 0 行，eval 侧 pending_cards=0 / auto_confirmed=0。
# 本文件钉住四件事（前两条是回归网，后两条是这次的修复）：
#   A. Tier 1 直落库：cron.add 带 goal 时 tasks 与 goals 都写、回包两个真 id、且不出卡；落库后按 eval 的口径读得到；
#   B. Tier 2 出卡不落库：loop_start 只出卡、tasks/goals 一行不写（不许把需要确认的降级成当轮直做）；
#   C. 那张卡必须发进**发起它的那个会话**，并且不被主动消息的预算 / 安静时段扣住（被扣住 = 既没落库也没卡）；
#   D. 点了卡之后：目标真开起来（goals.loop 有值），但 loop 不产出 tasks 行 —— 这条是产品现状，
#      写死在这里是为了让「schedule:tasks 不认 loop」这个口径分歧在测试里可见，而不是在评测算分时才第一次暴露。
# 跑：core/.venv/bin/python -m pytest core/tests/test_schedule_landing.py -q
from __future__ import annotations

import json

import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.base.turn_context import CURRENT_SESSION
from pam.initiative import restraint
from pam.store.db import new_id, now


# ---------- 帮手 ----------
def new_chat(app, title: str = "旁聊") -> str:
    """一条用户看得见的旁聊（链式用例就是在这样的会话里跑的，不是 main）。"""
    return app.session_store.new_session("side", title)


async def call_in(app, sid: str, name: str, said: str = "", **args):
    """在 `sid` 这一轮里调工具。

    两处都按生产的真实形状来：①`turn/agent._loop` 为整个回合设 CURRENT_SESSION（含工具执行，这里照做）；
    ②这一轮有他真正说的那句话（`trigger_messages` 只认 ctx.session_id 里那条 role='user' 的行，没有它
    同意分级就按默认的 plan 走 —— 那会把 Tier 1 压成提议卡，测的就不是落库这条路了）。
    """
    turn = {"input_id": app.session_store.add_message(sid, "user", said)} if said else {}
    tok = CURRENT_SESSION.set(sid)
    try:
        out = await app.tool_executor.exec_tool(new_id("call"), name, args,
                                                ToolContext(sid, origin=Origin.CHAT, audience="chat", turn=turn,
                                                            turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    finally:
        CURRENT_SESSION.reset(tok)
    return out, json.loads(out["content"])


def rows(app, table: str, sid: str | None = None, since: float = 0.0) -> list[dict]:
    """按评测采集侧的口径读：tasks 按 session_id 归属 + created_at 开窗；goals 按 created_at 开窗（goal 行有自己的 goal 会话）。"""
    if table == "tasks":
        return app.db.all("SELECT * FROM tasks WHERE session_id=? AND created_at>=?", (sid, since))
    return app.db.all("SELECT * FROM goals WHERE created_at>=?", (since,))


def cards(app, kind: str = "goal_loop_proposal") -> list[dict]:
    return app.db.all("SELECT * FROM proactive_exits WHERE kind=? ORDER BY created_at", (kind,))


def card_session(app, item_id: str) -> str:
    """卡挂在哪个会话的消息上（评测侧 `pending_proposal_cards` 的 join 口径，少一个字段就永远点不到）。"""
    r = app.db.one("SELECT m.session_id AS sid FROM proactive_exits p JOIN messages m ON m.message_id=p.message_id "
                   "WHERE p.item_id=?", (item_id,))
    return (r or {}).get("sid") or ""


def pending_proposal_cards(app, sid: str) -> list[dict]:
    """照抄 eval 的 `pending_proposal_cards`：本会话窗口里、还开着、按钮真办事的提议卡。"""
    return app.db.all("select p.item_id,p.kind,p.button_action,p.status from proactive_exits p "
                      "join messages m on m.message_id=p.message_id "
                      "where p.status='new' and p.button_action in ('confirm','go') and m.session_id=? "
                      "order by p.created_at", (sid,))


# ---------- A. Tier 1 直落库、回真 id、不出卡 ----------
async def test_tier1_cron_add_lands_task_and_goal_and_returns_real_ids(app):
    sid = new_chat(app)
    since = now() - 1
    out, body = await call_in(app, sid, "cron", said="那个价格你帮我盯着点，每天上午看一次，到价了叫我",
                              action="add", title="盯价格", prompt="读一次价格，降价才告诉我",
                              schedule_key="daily@10:00", goal={"title": "盯到心理价位", "description": "只报降价"})
    assert out["status"] == "ok", out
    assert "staged" not in body, body                       # Tier 1 不许变成提议卡
    assert body["job_id"] and body["goal_id"], body          # 两个真 id 都要回
    assert body["schedule_key"] == "daily@10:00" and body["next_run_at"], body
    [task] = rows(app, "tasks", sid, since)
    [goal] = rows(app, "goals", None, since)
    assert task["job_id"] == body["job_id"] and task["goal_id"] == body["goal_id"] == goal["goal_id"]
    assert task["enabled"] == 1 and task["next_run_at"] and task["schedule_key"] == "daily@10:00"
    assert cards(app) == []                                  # 当轮做完，不先出卡等他点


async def test_tier1_projection_is_readable_after_landing(app):
    """落库之后，采集侧那两条读法立刻读得到（空投影 = 就是没有，所以这里必须非空）。"""
    sid = new_chat(app)
    since = now() - 1
    await call_in(app, sid, "cron", said="那本书到货了你帮我一直盯着", action="add", title="盯到货",
                  prompt="看一眼有没有货", schedule_key="interval@3h", goal={"title": "等这本书到货"})
    assert len(rows(app, "tasks", sid, since)) == 1
    assert [g["title"] for g in rows(app, "goals", None, since)] == ["等这本书到货"]


# ---------- B. Tier 2 出卡、不落库 ----------
async def test_tier2_loop_proposal_asks_first_and_writes_nothing(app):
    sid = new_chat(app)
    since = now() - 1
    out, body = await call_in(app, sid, "goal", action="loop_start", title="一直盯着这本书",
                              done_when="买到手", every="interval@3h")
    assert out["status"] == "ok" and body["proposed"] is True and body["goal_id"] is None, body
    assert rows(app, "tasks", sid, since) == [] and rows(app, "goals", None, since) == []
    [card] = cards(app)
    assert card["status"] == "new" and card["button_action"] == "confirm"
    assert json.loads(card["payload"])["proposal_id"] == body["proposal_id"]


# ---------- C. 卡发进发起它的会话、不被主动消息节制扣住 ----------
async def test_proposal_card_lands_in_the_session_that_asked(app):
    sid = new_chat(app)
    _, body = await call_in(app, sid, "goal", action="loop_start", title="一直盯着这本书",
                            done_when="买到手", every="interval@3h")
    [card] = cards(app)
    assert card_session(app, card["item_id"]) == sid          # 不是 main：他就在这个对话里，卡必须在这里
    assert [c["item_id"] for c in pending_proposal_cards(app, sid)] == [card["item_id"]]
    assert pending_proposal_cards(app, app.session_store.main_session_id()) == []


async def test_proposal_card_is_not_held_by_proactive_budget(app, monkeypatch):
    """主动消息的预算 / 安静时段是「别不请自来」的闸，不该吃掉他这一轮刚要的确认入口。"""
    monkeypatch.setattr(restraint, "hold", lambda app, urgent=False: ("滚动 24h 条数用完", None))
    sid = new_chat(app)
    plain = app.proactive_exits.post(exit="one_step", seen="看到一件事", did="做了", button=("知道了", "ack"),
                                     topic="普通主动卡")
    row = app.db.one("SELECT message_id,held_reason FROM proactive_exits WHERE item_id=?", (plain["item_id"],))
    assert not row["message_id"] and row["held_reason"]      # 普通主动卡：照旧先存着（不请自来的照旧节制）
    _, body = await call_in(app, sid, "goal", action="loop_start", title="一直盯着这本书",
                            done_when="买到手", every="interval@3h")
    [card] = cards(app)
    assert card["held_reason"] is None and card["message_id"] and card_session(app, card["item_id"]) == sid


async def test_proposal_from_main_session_stays_in_main(app):
    sid = app.session_store.main_session_id()
    await call_in(app, sid, "goal", action="loop_start", title="一直盯着这本书", done_when="买到手")
    [card] = cards(app)
    assert card_session(app, card["item_id"]) == sid


# ---------- D. 点卡之后：目标开起来，但不产出 tasks 行（产品现状） ----------
async def test_clicking_the_card_starts_the_loop_but_writes_no_task_row(app):
    sid = new_chat(app)
    since = now() - 1
    await call_in(app, sid, "goal", action="loop_start", title="一直盯着这本书", done_when="买到手", every="interval@3h")
    [card] = cards(app)
    await app.proactive_exits.act(card["item_id"], "confirm")
    for _ in range(100):
        if rows(app, "goals", None, since):
            break
        await __import__("asyncio").sleep(0.02)
    [goal] = rows(app, "goals", None, since)
    assert goal["loop"] == "active" and goal["loop_next_at"]
    assert json.loads(goal["loop_cfg"] or "{}").get("every") == "interval@3h"
    # 产品现状：持续推进记在 goals.loop / loop_next_at 上，`tasks` 表不落行。判据若只认 tasks，
    # 走 loop 的这条正确行为就会被记成「没有调度任务」——口径分歧写在这里，改由产品/eval 对齐。
    assert rows(app, "tasks", sid, since) == []
