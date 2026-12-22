# 替他跟一件事、有结果告诉他（track-prompts）：这条路上模型要的输入都在，按看到的情况自己定下次什么时候看、什么时候说。
# - worker 的输入带不改的话下次什么时候跑、什么时候开始跟的、看过几次、最近几次各看到了什么；值不值得再跟由它判断（F-04，不按天数收）
# - 运行中 cron.update 不填 job_id 就是改自己（worker 的输入里不给 job_id），有最密间隔
# - 结果已经出来但想晚一点说：把下次运行改到那个时间、这次不发，到时再说并结束，全用现有的 cron.update / nothing_to_do / cron.finish
# - 答应过的事记下很久后到点：能查到结果的先查再说，要动手的才问（中英文）
# 跑：cd core && uv run pytest tests/test_track_prompts.py -q
from __future__ import annotations
from task_run_helpers import run_task

from pam.base.tool_api import ALLOW_ALL, Origin

import json
import time
from datetime import datetime, timedelta

from conftest import tool_call

from pam import prompts
from pam.tasking.tasks import CHECK_ONLY, DONE
from pam.base.tool_api import ToolContext

LEDGER = "proactive.commitments"


def follow(app, schedule="interval@4h", **kw) -> str:
    return app.tasks.track("跟进耳机快递", "去购物 App 的订单页看耳机的物流；他说到了在回家路上告诉他", schedule,
                           done_when="物流显示已签收", object_key="耳机", **kw)["job_id"]


def worker_input(fake_llm) -> str:
    return fake_llm.calls[-1]["messages"][-1]["content"]


async def run_and_read(app, fake_llm, jid: str, *reply) -> tuple[dict, str]:
    """跑一次，返回这次运行和 worker 第一次调模型时收到的输入。"""
    n = len(fake_llm.calls)
    fake_llm.push(*reply)
    run = await run_task(app, jid, trigger='scheduled')
    return run, fake_llm.calls[n]["messages"][-1]["content"]


async def test_worker_input_has_schedule_next_run_and_purpose(app, fake_llm):
    jid = follow(app)
    _, msg = await run_and_read(app, fake_llm, jid, "还在路上，预计明天到。")
    assert "不改的话下次再看是" in msg and "interval@4h" not in msg  # 给下次的时间，不给这个任务的 schedule_key（F02）
    assert "他等的是结果" in msg and "结束条件：物流显示已签收" in msg and "没有截止时间" in msg  # 没给截止就没有，不默认 14 天（F-05）
    for word in ("cron.update", "cron.finish", "nothing_to_do", "先判断现在适不适合告诉他", "应该在…", "最可能在哪", "interval@Nh", "改了不用告诉他", "不出卡片"):
        assert word in msg, word
    assert "到了在回家路上告诉他" in msg  # 他对什么时候说提过的要求在任务说明里，原样给到
    assert CHECK_ONLY.format(key="耳机").strip() in msg and "{{" not in msg
    assert "没发消息" not in msg  # 第一次运行没有之前的记录
    assert "开始跟的，之前看过 0 次" in msg  # 跟了多久、看过几次是给它的事实，值不值得再跟由它判断（F-04）
    assert "不值得再跟了，就用 cron.update 停掉它（enabled=false）" in msg


async def test_plain_and_until_only_tasks_do_not_get_the_follow_block(app, fake_llm):
    plain = app.tasks.create("每日简报", "写今天的简报", "daily@08:00")["job_id"]
    _, msg = await run_and_read(app, fake_llm, plain, "今天的简报。")
    assert "不改的话下次" not in msg and "结束条件" not in msg and "截止时间" not in msg  # 普通任务的输入照旧
    # 只有截止时间、没有结束条件（「每天汇报到月底」）：不是在跟一件事，只写截止时间
    dated = app.tasks.create("每天汇报到月底", "汇报进度", "daily@08:00", until_at=time.time() + 5 * 86400)["job_id"]
    _, msg = await run_and_read(app, fake_llm, dated, "今天的进度。")
    assert "这个任务的截止时间：" in msg and "到了系统自动停" in msg and "还剩 5 天" in msg
    assert "他等的是结果" not in msg and "结束条件" not in msg
    # 只看一次的跟进：没有下一次
    when = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
    once = follow(app, f"runonce@{when}")
    _, msg = await run_and_read(app, fake_llm, once, "还没到。")
    assert "这是一次性的，这次跑完就结束" in msg and "不改的话下次" not in msg


async def test_quiet_note_is_carried_to_next_run_until_something_is_sent(app, fake_llm):
    jid = follow(app)
    run, _ = await run_and_read(app, fake_llm, jid, tool_call("nothing_to_do", reason="物流显示运输中，预计明天送达"))
    assert (run["status"], run["reason_code"]) == ("succeeded", "nothing_to_do") and run["message_id"] is None
    _, msg = await run_and_read(app, fake_llm, jid, "到本市了，今天派送。")
    assert "最近几次运行（新的在前）：" in msg and "：没发消息，记下的是：物流显示运输中，预计明天送达" in msg and "之前看过 1 次" in msg
    # 最近几次（新的在前）都带上：发了消息的带开头一段
    _, msg = await run_and_read(app, fake_llm, jid, "派送中。")
    sent, quiet = msg.index("：发了消息：到本市了，今天派送。"), msg.index("：没发消息，记下的是：物流显示运输中")
    assert sent < quiet and "之前看过 2 次" in msg
    # 最近三次都发了消息：不带这一段（最新那条在「上次发给用户的结果」里）
    for said in ("派送中 2。", "派送中 3。"):
        await run_and_read(app, fake_llm, jid, said)
    _, msg = await run_and_read(app, fake_llm, jid, "派送中 4。")
    assert "最近几次运行" not in msg and "派送中 3。" in msg


async def test_worker_can_stop_following_by_pausing_itself(app, fake_llm):
    """F-04：一直没动静、不值得再跟，由 worker 自己停掉并说一句；任务是暂停（他能恢复），不是「已完成」。"""
    jid = follow(app)
    n = len(app.session_store.history("main"))
    run, _ = await run_and_read(app, fake_llm, jid, tool_call("cron.update", enabled=False), "耳机这单一直没有新的物流，我先不跟了，想接着跟说一声。")
    t = app.tasks.get(jid)
    assert run["status"] == "succeeded" and run["message_id"] and len(app.session_store.history("main")) == n + 1
    assert t["enabled"] == 0 and not t["finished_reason"]
    assert jid not in [x["job_id"] for x in app.tasks.due(time.time() + 30 * 86400)]
    app.tasks.update(jid, enabled=1)  # 他说接着跟：恢复后照排程再看
    assert app.tasks.get(jid)["enabled"] == 1 and app.tasks.get(jid)["next_run_at"]


async def test_running_worker_can_only_change_pace_or_pause_itself(app):
    """运行中的任务读过外来内容：能改下次什么时候看、能把自己停掉；改指令 / 完成条件 / 期限 / 启用都不行。"""
    from pam.tools.cron import cron_update as fn

    jid = follow(app)
    me = ToolContext(session_id="s", turn_id="t", audience="worker", origin="schedule", job_id=jid, allow=ALLOW_ALL)
    for bad in ({"title": "别的"}, {"prompt": "改写成别的事"}, {"done_when": "随便"}, {"until": "2099-01-01"}, {"enabled": True}):
        assert "运行中只能" in (await fn(app, me, bad))["error"], bad
    assert app.tasks.get(jid)["enabled"] == 1
    assert "error" not in await fn(app, me, {"enabled": False})
    assert app.tasks.get(jid)["enabled"] == 0


async def test_skipped_marker_is_not_a_note(app, fake_llm):
    jid = follow(app)
    with app.db.write() as c:
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,attempt,scheduled_for,started_at,finished_at,result) VALUES(?,?,'scheduled','succeeded',1,?,?,?,?)",
                  ("run_skip", jid, time.time() - 60, time.time() - 60, time.time() - 50, json.dumps({"skipped": "modules.cron = false"})))
    assert app.tasks._note_brief(jid) == ""


async def test_worker_update_without_job_id_changes_itself(app, fake_llm):
    jid = follow(app)
    other = app.tasks.create("每日简报", "写简报", "daily@08:00")["job_id"]
    await run_and_read(app, fake_llm, jid, tool_call("cron.update", schedule_key="interval@8h"), "还在路上，晚点再看。")
    assert app.tasks.get(jid)["schedule_key"] == "interval@8h" and app.tasks.get(other)["schedule_key"] == "daily@08:00"
    nxt = app.tasks.get(jid)["next_run_at"]
    assert 7.9 * 3600 < nxt - time.time() < 8.1 * 3600  # 改完按新的排程排下一次
    # 太密的不收，排程不变
    await run_and_read(app, fake_llm, jid, tool_call("cron.update", schedule_key="interval@2m"), "快到了。")
    assert app.tasks.get(jid)["schedule_key"] == "interval@8h"
    # 聊天里不填 job_id 还是报错（要改哪个得说清）
    from pam.tools.cron import cron_update as fn

    out = await fn(app, ToolContext(session_id="main", turn_id="t", audience="chat", origin=Origin.CHAT, allow=ALLOW_ALL), {"schedule_key": "daily@09:00"})
    assert "job_id" in out["error"]
    me = ToolContext(session_id="s", turn_id="t", audience="worker", origin="schedule", job_id=jid, allow=ALLOW_ALL)
    assert "最密" in (await fn(app, me, {"schedule_key": "interval@2m"}))["error"]
    # 还在跟的事不能改成一次性的（跑完任务就结束，没了下文）：报错里写明该怎么写
    when = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
    out = await fn(app, me, {"schedule_key": f"once@{when}"})
    assert "interval@Nh" in out["error"] and app.tasks.get(jid)["schedule_key"] == "interval@8h"
    # 推不推到手机是建任务时定的，运行中改不了
    await fn(app, me, {"schedule_key": "interval@6h", "reminder": "check"})
    assert app.tasks.get(jid)["schedule_key"] == "interval@6h" and not app.tasks.get(jid)["remind"]


async def test_tell_later_then_finish_uses_existing_actions(app, fake_llm):
    """夜里看到已经签收：把下次运行改到早上、这次不发并记下；早上那次核实后说一句并结束。"""
    jid = follow(app)
    n = len(app.session_store.history("main"))
    run, _ = await run_and_read(app, fake_llm, jid, tool_call("cron.update", schedule_key="daily@08:00"),
                                tool_call("nothing_to_do", reason="凌晨看到已签收、放在家门口，他在睡觉，早上 8 点告诉他"))
    t = app.tasks.get(jid)
    assert (run["status"], run["reason_code"]) == ("succeeded", "nothing_to_do") and len(app.session_store.history("main")) == n
    assert t["enabled"] == 1 and t["schedule_key"] == "daily@08:00"
    assert datetime.fromtimestamp(t["next_run_at"], tz=app.tasks.tz).strftime("%H:%M") == "08:00"
    run, msg = await run_and_read(app, fake_llm, jid, tool_call("cron.finish", reason="订单页显示已签收"), "耳机到了，应该放在家门口。这单我不再跟了。")
    assert "他在睡觉，早上 8 点告诉他" in msg
    main = app.session_store.history("main")
    assert run["message_id"] and len(main) == n + 1 and "耳机到了" in main[-1]["content"]
    t = app.tasks.get(jid)
    assert t["enabled"] == DONE and t["finished_reason"] == "condition_met"








def test_prompt_files_say_it_once_and_generically():
    until = prompts.render("task_run_until", done_when="X", now="2026-11-12 10:00", deadline="没有截止时间", since="S", next_run="N")
    assert "{{" not in until and "结束条件：X。S。现在是 2026-11-12 10:00，没有截止时间。N。" in until
    for word in ("快递", "签收", "驿站"):  # 做法是通用的，不写哪一类事的专用规则
        assert word not in until, word
    note = prompts.render("task_run_note", runs="- 2 小时前：没发消息，记下的是：还在路上")
    assert "2 小时前" in note and "还在路上" in note
    ends = prompts.render("blocks/scheduler_worker/how_this_run_ends")
    assert "结尾不用许诺" in ends and "自称「我」" in ends and "先用半句交代来路，再说结论" in ends
    assert "不提任务名" not in ends  # 以前要它别提是哪件事，方向反了：现在开头先交代来路，只是不用内部叫法


# ---------- 发进聊天的结果先交代来路（用户 11-12 18:36：主动找他的话要先说在哪看到的、是哪件事带出来的） ----------
def test_cadence_in_plain_words():
    from pam.tasking.tasks import cadence

    assert cadence("daily@09:00") == "每天 09:00" and cadence("interval@4h") == "每 4 小时" and cadence("interval@30m") == "每 30 分钟"
    assert cadence("weekly@mon,wed-08:30") == "每周一、三 08:30" and cadence("monthly@1,15-10:00") == "每月 1、15 号 10:00"
    assert cadence("yearly@3:8-09:00") == "每年 3 月 8 日 09:00" and cadence("hourly@15") == "每小时"
    assert cadence("runonce@2099-01-01T09:00:00+08:00") == "只做这一次" and cadence("whatever") == ""  # 认不出的不把原样给出去


async def test_his_own_task_carries_when_and_how_he_asked(app, fake_llm):
    """他在聊天里建的：worker 拿到创建时间、用户原话与周期，任务名及内部 ID 不给（F02）。"""
    fake_llm.push(tool_call("cron.add", title="每天看汇率", prompt="查今天美元兑人民币的汇率，有大变化告诉他", schedule_key="daily@09:00"), "设好了，明早 9 点第一次看。")
    await app.agent.run_turn("以后每天早上 9 点帮我看一眼美元汇率", session_id="main")
    jid = app.tasks.list()[0]["job_id"]
    n = len(fake_llm.calls)
    fake_llm.push("我照你说的每天早上看了一眼汇率：今天 7.10，和昨天差不多。")
    await run_task(app, jid, trigger='scheduled')
    msgs = fake_llm.calls[n]["messages"]
    from pam.tasking.tasks import cadence

    msg = str(msgs[-1]["content"])
    task = app.tasks.get(jid)
    assert task["created_by"] == "user" and task["created_at"]
    assert app.tasks._ago(task["created_at"]) in msg
    assert "以后每天早上 9 点帮我看一眼美元汇率" in msg
    assert task["title"] not in msg and cadence(task["schedule_key"]) in msg
    assert jid not in msg and task["schedule_key"] not in msg


async def test_task_made_in_app_has_no_quote_and_own_follow_says_when_it_started(app, fake_llm):
    made = app.tasks.create("每周看房价", "看一眼这个小区这周的挂牌价", "weekly@mon-09:00")["job_id"]  # 在定时任务页建的：没有对话里那句话
    _, msg = await run_and_read(app, fake_llm, made, "这周挂牌价没变。")
    assert "这件事怎么来的：他自己建的。" in msg and "他当时说的" not in msg and "- 多久做一次：每周一 09:00" in msg
    own = follow(app)
    _, msg = await run_and_read(app, fake_llm, own, "还在路上。")
    assert "这件事怎么来的：你自己建的跟进，他没交代过。" in msg and "- 什么时候开始跟的：" in msg and "- 多久做一次：每 4 小时" in msg
    assert "他当时说的" not in msg and "什么时候建的" not in msg


async def test_old_keys_left_in_override_files_are_ignored(app, fake_llm):
    """线上覆盖文件里还留着被删的键：不报错、不生效（HARD-RULES-PLAN 第七条）。"""
    from pam.base import design

    d = app.cfg.data_dir / "design" / "policies"
    d.mkdir(parents=True, exist_ok=True)
    (d / "goals.toml").write_text("[tasks]\nbackground_idle_days = 1\nbackground_default_days = 1\n", encoding="utf-8")
    (d / "restraint.toml").write_text('[promise]\ncheck = true\npatterns = ["提醒你"]\ncovered_overlap = 0.3\n', encoding="utf-8")
    assert design.check() == []
    first = follow(app)
    second = app.tasks.track("跟进摇号结果", "去官网看这期摇号结果", "daily@10:00", done_when="结果公布", object_key="摇号")
    assert second["created"] and app.tasks.get(first)["until_at"] is None  # 天数、默认到期都不再生效（background_active_max 已由 D-PRO-09 恢复为现行键，上限 5，有自己的测试，不在「旧键」之列）
    fake_llm.push("好，明天早上我提醒你。")
    await app.agent.run_turn("明天要交房租", session_id="main")
    assert len(fake_llm.calls) == 1 and not app.db.all("SELECT 1 FROM messages WHERE meta LIKE '%promise_check%'")  # 旧词表不再触发补步
