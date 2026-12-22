# Tier 1 的定时 / 盯盘真的落库（依据 familiar-eval/docs/CORE-EVIDENCE-CONFIRM-CARD-6H.md 的 V2-C03 / V2-C04 两行）：
#   病灶一：`cron.add` 只落 tasks、不落 goals（C03-ds 任务 2 条、goals 投影空）→ 给 `cron.add` 加可选 `goal`，
#          这一轮把任务和它跟的那件事一起写，回来两个 id 都有；
#   病灶二：多轮里同一件事被拆成几轮说完，第二轮只是补型号 / 补节奏 / 补界限，字面上没有「要办」的词 →
#          被同意分级压成 plan，本来当轮该落库的 Tier 1 变成一张等他点的提议卡（C03 第 2 轮、C04 第 3、4 轮）。
#          `turn/consent.py` 的 `_carry_over` 只在这种「同一件事的补充句」上借用前一句的级别。
# 四条验收（对应用例里的 ①②③④）：
#   ① 调 cron.add 带 goal → tasks 与 goals 都落库，且两边互相可查；
#   ② 不带 goal → 只落 task（向后兼容，不替他建目标）；
#   ③ Tier 1 的说明写清「任务和目标一起写、不要先出选项卡等他点」，且同一句话在工具说明与分级表里都在；
#   ④ 这些说明里没有用例关键词（不写死某一类商品、某个书名、某个平台）。
# 跑：core/.venv/bin/python -m pytest core/tests/test_tier1_schedule.py -q
from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import tool_call

from pam import prompts
from pam.base.tool_api import ALLOW_ALL, NO_TURN, ToolContext
from pam.store.db import new_id
from pam.turn import consent

PAM = Path(__file__).resolve().parents[1] / "src" / "pam"


# ---------- 帮手 ----------
def ctx(app, said=None, *, origin="chat", audience="chat"):
    """一轮的 ctx：said 给定时是一条真的用户消息（trigger_messages / carry_over 只认库里的 role='user' 行）。"""
    turn = {"input_id": app.session_store.add_message("main", "user", said)} if said is not None else {}
    return ToolContext("main", origin=origin, audience=audience, turn=turn, turn_id=NO_TURN, allow=ALLOW_ALL)


async def call(app, c, name, **args):
    out = await app.tool_executor.exec_tool(new_id("call"), name, args, c, "m")
    return out, json.loads(out["content"])


def goals(app, source: str = "user_goal") -> list[dict]:
    return app.db.all("SELECT * FROM goals WHERE COALESCE(source,'user_goal')=?", (source,))


def pending_cards(app) -> int:
    return len(app.intents.pending())


# ---------- ① 带 goal：任务和目标一起落库，互相可查 ----------
async def test_cron_add_with_goal_writes_task_and_goal(app):
    app.session_store.main_session_id()
    before_goals = len(goals(app))
    c = ctx(app, "那个价格你帮我盯着点，每天上午看一次，到价了叫我")
    out, body = await call(app, c, "cron", action="add", title="价格盯盘", prompt="读一次价格，降价才告诉我",
                           schedule_key="daily@10:00", goal={"title": "盯到心理价位再买",
                                                             "description": "只报降价和到价，不替他下单"})
    assert out["status"] == "ok", out
    assert "staged" not in body and body["job_id"], body
    job_id, goal_id = body["job_id"], body["goal_id"]
    assert goal_id and body["goal"]["goal_id"] == goal_id  # 回来的两个 id 都在
    # 落库：任务行挂着这个目标，目标行是用户的（目标页里能看到、他能自己改）
    t = app.tasks.get(job_id)
    assert t["goal_id"] == goal_id and t["schedule_key"] == "daily@10:00"
    assert len(goals(app)) == before_goals + 1
    g = app.goals.get(goal_id)
    assert g["title"] == "盯到心理价位再买" and g["source"] == "user_goal"
    # 互相可查：从目标读得到挂着的任务，从任务读得到目标
    _, got = await call(app, c, "goal", action="get", goal_id=goal_id)
    assert [x["job_id"] for x in got["tasks"]] == [job_id]
    _, view = await call(app, c, "cron", action="view", job_id=job_id)
    assert view["goal_id"] == goal_id


async def test_cron_add_goal_accepts_a_plain_title(app):
    """也允许只给标题字符串：模型少写一层对象也照样建。"""
    app.session_store.main_session_id()
    _, body = await call(app, ctx(app, "那本书到货了你帮我盯着"), "cron", action="add", title="到货盯守",
                         prompt="看一眼有没有货", schedule_key="interval@2h", object_key="book-stock",
                         done_when="已经买到或他说不用盯了", goal="盯这本书的到货")
    assert body["goal_id"] and body["goal"]["title"] == "盯这本书的到货"
    assert app.tasks.get(body["job_id"])["goal_id"] == body["goal_id"]


async def test_cron_add_prefers_an_existing_goal_over_a_new_one(app):
    """给了 goal_id（挂到现成的目标上）就不再新建：同一件事不该多出一条重复的目标。"""
    app.session_store.main_session_id()
    c = ctx(app, "还是那件事，改成晚上九点看一眼")
    _, g = await call(app, c, "goal", action="create", title="盯那个型号的价格")
    before = len(goals(app))
    _, body = await call(app, c, "cron", action="add", title="价格盯盘", prompt="读一次价格", schedule_key="daily@21:00",
                         goal_id=g["goal_id"], goal={"title": "另一个目标"})
    assert body["goal_id"] == g["goal_id"] and "goal" not in body
    assert len(goals(app)) == before


# ---------- ② 不带 goal：只落 task（向后兼容） ----------
async def test_cron_add_without_goal_writes_only_task(app):
    app.session_store.main_session_id()
    before = (len(goals(app)), len(app.tasks.list()))
    _, body = await call(app, ctx(app, "每天早上八点提醒我吃药"), "cron", action="add", title="早上吃药",
                         prompt="提醒他吃药", schedule_key="daily@08:00", reminder="plain")
    assert body["job_id"] and body.get("goal_id") is None and "goal" not in body
    assert len(app.tasks.list()) == before[1] + 1
    assert len(goals(app)) == before[0]  # 没有多出一条没人跟的目标


async def test_goal_is_rolled_back_when_task_cannot_be_created(app):
    """目标先建、任务建不成：这次的目标一起撤掉，不留半截（否则目标页里多一条空目标）。"""
    app.session_store.main_session_id()
    before = (len(goals(app)), len(app.tasks.list()))
    out, body = await call(app, ctx(app, "帮我盯着这个，到价叫我"), "cron", action="add", title="价格盯盘",
                           prompt="读一次价格", schedule_key="daily@10:00", until="2020-01-01",  # 截止时间已经过了
                           goal={"title": "盯到心理价位"})
    assert out["status"] != "ok" or body.get("error"), out
    assert (len(goals(app)), len(app.tasks.list())) == before


# ---------- ③ Tier 1 的说明：任务和目标一起写，不要先出选项卡 ----------
def test_tier1_descriptions_say_write_both_and_no_option_card(app):
    add = app.tools.get("cron", {"action": "add"}).description
    create = app.tools.get("goal", {"action": "create"}).description
    options = app.tools.get("widget", {"action": "options"}).description
    for d in (add, create):
        assert "不要先出" in d and "选项卡" in d, d
    assert "任务和目标一起写" in add and "goal" in add  # 一次写两样的写法就在说明里
    assert "Tier 1" in add and "直接" in add  # 和分级表同一口径（既有断言继续成立）
    assert "Tier 1" in options and "不要拿选项卡问" in options  # 选项卡这条入口自己也拦住
    # 分级表（拼进系统提示的那一份）同一句话也在
    tier1 = prompts.load("blocks/shared/action_policy").split("## Tier 1")[1].split("## Tier 2")[0]
    assert "任务和目标一起写" in tier1 and "不要先出选项卡" in tier1


# ---------- ④ 反补丁红线：说明里没有用例关键词 ----------
CASE_WORDS = ("6000D", "PRO 6000", "控制论", "京东", "多抓鱼", "显卡", "RTX")


def test_tier1_texts_carry_no_case_words():
    """说明只写通用词：不点名某类商品、某个书名、某个平台（对着答案改卷的红线）。"""
    for rel in ("tools/cron/__init__.py", "tools/goal/__init__.py", "prompts/blocks/shared/action_policy.md"):
        body = (PAM / rel).read_text(encoding="utf-8")
        for w in CASE_WORDS:
            assert w not in body, (rel, w)


# ---------- 多轮：补充句不重新降级成提议（C03 第 2 轮 / C04 第 3、4 轮） ----------
async def test_follow_up_turn_still_commits(app):
    """第一轮明确派活，第二轮只补细节：这一轮建任务还是要真落库，不出提议卡。"""
    app.session_store.main_session_id()
    consent_ctx = ctx(app, "那个价格你帮我盯着点，合适了就叫我")
    assert consent.Consent.of(app, consent_ctx).level == consent.COMMIT
    # 第二轮：补的是「跟的是哪一个」，字面上没有一个「要办」的词
    c = ctx(app, "就是之前做对比那个便宜的型号")
    assert consent.Consent.of(app, c).level == consent.COMMIT, consent.Consent.of(app, c).as_dict()
    _, body = await call(app, c, "cron", action="add", title="价格盯盘", prompt="读一次价格", schedule_key="daily@10:00",
                         goal={"title": "盯那个型号的价格"})
    assert "staged" not in body and body["job_id"] and body["goal_id"], body
    assert pending_cards(app) == 0


async def test_plain_plan_turn_is_not_upgraded_by_carry_over(app):
    """反向：他要方案的那一轮之后，这一句只说「嗯」，不许借上上句的意思把 Tier 1 做成 —— 仍然只提议。"""
    app.session_store.main_session_id()
    assert consent.Consent.of(app, ctx(app, "帮我出个方案，看看这事怎么安排")).level == consent.PLAN
    assert consent.Consent.of(app, ctx(app, "嗯，那你看着办")).level == consent.PLAN
    # 这一句自己说了不要了：也不借前一句的意思
    ctx(app, "你帮我盯着点，到价叫我")
    assert consent.Consent.of(app, ctx(app, "不用了，别建")).level == consent.PLAN


async def test_carry_over_stops_after_a_plan_turn(app):
    """前一句是要方案：中间隔了那句就不往前找，避免把「方案」当派活。"""
    app.session_store.main_session_id()
    ctx(app, "帮我盯着点，到价叫我")
    ctx(app, "不过这事先给我个方案吧")
    c = ctx(app, "便宜的那个型号就行")
    assert consent.Consent.of(app, c).level == consent.PLAN


async def test_carry_over_window_expires(app, monkeypatch):
    """太久了不算同一件事：往回找的那句超出窗口就不借。"""
    app.session_store.main_session_id()
    first = ctx(app, "你帮我盯着点，到价叫我")
    assert consent.Consent.of(app, first).level == consent.COMMIT
    with app.db.write() as c:  # 把上一句挪到两小时前
        c.execute("UPDATE messages SET created_at=created_at-7200 WHERE role='user'")
    c = ctx(app, "就是那个便宜点的")
    assert consent.Consent.of(app, c).level == consent.PLAN
