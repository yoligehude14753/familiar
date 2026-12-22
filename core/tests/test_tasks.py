# 定时任务：对话里建 daily 任务 → 手动运行 → 结果进主聊天；next_run 计算；调度器触发与重试
from task_run_helpers import run_task
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from conftest import schema_names, tool_call, mk
from pam.base import schedule as sch
from pam.initiative import proactive_settings as ps
from pam.tasking.tasks import Scheduler

TZ = ZoneInfo("Asia/Shanghai")


@pytest.fixture(autouse=True)
def _not_quiet(monkeypatch):
    """推送判定读本机真实钟点：23:00–08:00 跑时 asked 类被安静时段拦下、push 为 None。默认固定成不在安静时段，专测安静时段的用例自己再改。"""
    monkeypatch.setattr(ps, "in_quiet", lambda at: False)


def dt(*a):
    return datetime(*a, tzinfo=TZ)


@pytest.mark.parametrize("key,after,expect", [
    ("daily@09:00", dt(2026, 10, 27, 8, 0), dt(2026, 10, 27, 9, 0)),
    ("daily@09:00", dt(2026, 10, 27, 9, 0), dt(2026, 10, 28, 9, 0)),
    ("hourly@15", dt(2026, 10, 27, 8, 20), dt(2026, 10, 27, 9, 15)),
    ("interval@30m", dt(2026, 10, 27, 8, 0), dt(2026, 10, 27, 8, 30)),
    ("weekly@mon,wed-10:00", dt(2026, 10, 27, 12, 0), dt(2026, 10, 28, 10, 0)),  # 10-27 是周二
    ("weekly@mon-10:00", dt(2026, 10, 27, 12, 0), dt(2026, 11, 2, 10, 0)),
    ("monthly@1,15-08:00", dt(2026, 10, 27, 0, 0), dt(2026, 11, 1, 8, 0)),
    ("monthly@31-08:00", dt(2026, 11, 1, 0, 0), dt(2026, 12, 31, 8, 0)),  # 11 月没有 31 日
    ("yearly@2:29-07:00", dt(2026, 3, 1), dt(2028, 2, 29, 7, 0)),
    ("runonce@2026-11-01T09:00", dt(2026, 10, 27), dt(2026, 11, 1, 9, 0)),
])
def test_next_run(key, after, expect):
    assert sch.next_run(key, after, tz=TZ) == expect


def test_runonce_past_and_invalid():
    assert sch.next_run("runonce@2026-01-01T09:00", dt(2026, 10, 27), tz=TZ) is None
    for bad in ("daily@25:00", "weekly@xyz-10:00", "foo@1", "interval@0m", "daily"):
        with pytest.raises(sch.ScheduleError):
            sch.validate(bad)


async def test_create_daily_task_in_chat_and_run_posts_to_main(app, fake_llm):
    fake_llm.push(tool_call("cron.add", title="每日 AI 简报", prompt="搜索今天的 AI agent 新闻，写三条要点", schedule_key="daily@09:00"),
                  "已建好每日 9 点的任务。")
    r = await app.agent.run_turn("每天早上 9 点给我一份 AI agent 简报", session_id="main")
    job_id = r["tool_calls"][0]["content"].split('"job_id": "')[1].split('"')[0]
    tasks = app.tasks.list()
    assert [t["job_id"] for t in tasks] == [job_id]
    assert tasks[0]["next_run_at"] is not None

    fake_llm.push(tool_call("browser.search", query="AI agent news today"), "今日要点：1. 主动提醒 2. 定时任务 3. 开源")
    run = await run_task(app, job_id)
    assert run["status"] == "succeeded" and run["trigger"] == "manual"
    assert "今日要点" in run["result"]
    main_msgs = app.session_store.history("main")
    last = main_msgs[-1]
    assert last["role"] == "assistant" and last["content"] == "今日要点：1. 主动提醒 2. 定时任务 3. 开源"
    assert "task_title" not in json.loads(last["meta"])  # 任务名不跟着结果走（F02）
    assert app.db.one("SELECT title FROM sessions WHERE kind='task'")["title"] == "每日 AI 简报"  # 运行会话不带“任务：”前缀
    assert last["message_id"] == run["message_id"]
    # 运行用的是 task_run 提示：给触发方式、任务说明和这件事的来路（多久做一次用平常话，交代来路用），不给任务名、job_id、schedule_key（F02）
    run_msg = fake_llm.calls[-2]["messages"][-1]["content"]
    assert run_msg.split("\n", 1)[1].startswith("[定时任务运行] 这次是用户刚在界面上点了立即运行")and "搜索今天的 AI agent 新闻" in run_msg  # 第一行是时间标签（S-TM-1）
    assert "每日 AI 简报" not in run_msg and "- 多久做一次：每天 09:00" in run_msg and job_id not in run_msg and "daily@09:00" not in run_msg
    ev = [e for e in app.bus.since(0, 10000) if e["event"] == "tasks.updated"]
    assert ev[-1]["payload"]["change"] == "run_finished"
    assert app.tasks.runs(job_id)[0]["run_id"] == run["run_id"]
    # 目标页追踪区能看到全部任务（含心跳）
    tracked = {t["job_id"] for t in app.goals.tracking()}
    assert job_id in tracked and "heartbeat-ideas" in tracked
    app.tasks.delete(job_id)
    assert app.tasks.list() == []


async def test_task_created_in_side_chat_delivers_back_there_then_falls_back_to_main(app, fake_llm):
    """bugs-0.3.7 B3：旁聊里建的定时任务，结果发回那条旁聊（文件卡、bot_message 通知的 session_id 一致）；
    旁聊归档 → 发主聊天；取消归档 → 又回旁聊；旁聊删除 → 主聊天。界面建的（没记 session_id）照旧发主聊天。"""
    from pam.chat.sessions import set_archived

    side = app.session_store.new_session("side", title="旁聊")
    fake_llm.push(tool_call("cron.add", title="到点说一句", prompt="在对话里说：定时冒烟到点", schedule_key="daily@23:59"), "设好了，到时在这里说。")
    r = await app.agent.run_turn("建一个定时任务，到点在这个对话里说", session_id=side)
    out = json.loads(r["tool_calls"][0]["content"])
    job_id = out["job_id"]
    assert "这个对话" in out["delivers_to"]
    assert app.tasks.get(job_id)["session_id"] == side
    n_main, n_side = len(app.session_store.history("main")), len(app.session_store.history(side))

    fake_llm.push("定时冒烟到点")
    run = await run_task(app, job_id, trigger='scheduled')
    assert run["status"] == "succeeded" and run["message_id"]
    side_msgs = app.session_store.history(side)
    assert len(side_msgs) == n_side + 1 and side_msgs[-1]["message_id"] == run["message_id"] and side_msgs[-1]["content"] == "定时冒烟到点"
    assert len(app.session_store.history("main")) == n_main
    bm = [e for e in app.bus.since(0, 10000) if e["event"] == "bot_message" and e["payload"]["message_id"] == run["message_id"]]
    assert bm and bm[-1]["payload"]["session_id"] == side and bm[-1]["payload"]["source"] == "task"  # 端上通知点开落到旁聊

    set_archived(app, side, True)
    fake_llm.push("归档后发主聊天")
    run = await run_task(app, job_id, trigger='scheduled')
    main_msgs = app.session_store.history("main")
    assert len(main_msgs) == n_main + 1 and main_msgs[-1]["message_id"] == run["message_id"]
    assert len(app.session_store.history(side)) == n_side + 1

    set_archived(app, side, False)
    fake_llm.push("取消归档又回旁聊")
    run = await run_task(app, job_id, trigger='scheduled')
    assert app.session_store.history(side)[-1]["message_id"] == run["message_id"]

    app.session_store.delete_session(side)
    fake_llm.push("删除后发主聊天")
    run = await run_task(app, job_id, trigger='scheduled')
    assert app.session_store.history("main")[-1]["message_id"] == run["message_id"]

    # 界面 / CLI 建的任务没有 session_id：照旧主聊天；主聊天里 cron.add 的 delivers_to 写主聊天
    t = app.tasks.create("界面建的", "说你好", "daily@23:59")
    assert app.tasks.delivery_session(t) == "main"
    fake_llm.push(tool_call("cron.add", title="主聊天建的", prompt="说你好", schedule_key="daily@23:59"), "好。")
    r = await app.agent.run_turn("建个任务", session_id="main")
    assert json.loads(r["tool_calls"][0]["content"])["delivers_to"] == "主聊天"


async def test_scheduler_trigger_and_retry(app, fake_llm):
    t = app.tasks.create("测试", "说你好", "interval@1h")
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=1 WHERE job_id=?", (t["job_id"],))
    fake_llm.responder = lambda m, r, tl: (_ for _ in ()).throw(RuntimeError("relay down"))
    s = mk(app, Scheduler)
    import pam.turn.agent as agent_mod  # noqa: F401

    assert await s.tick() >= 1
    await __import__("asyncio").gather(*s.running)
    runs = app.tasks.runs(t["job_id"])
    assert runs[1]["trigger"] == "scheduled" and runs[1]["status"] == "failed"
    assert runs[0]["trigger"] == "failed" and runs[0]["status"] == "queued"
    row = app.tasks.get(t["job_id"])
    assert row["retry_count"] == 1 and app.db.one("SELECT 1 FROM task_runs WHERE job_id=? AND status='queued' AND continues_run_id IS NOT NULL", (t["job_id"],))
    # 重试到点
    fake_llm.responder = None
    with app.db.write() as c:
        c.execute("UPDATE task_runs SET ready_at=1 WHERE job_id=? AND status='queued'", (t["job_id"],))
    await s.tick()
    await __import__("asyncio").gather(*s.running)
    runs = app.tasks.runs(t["job_id"])
    assert runs[0]["trigger"] == "failed" and runs[0]["status"] == "succeeded"
    row = app.tasks.get(t["job_id"])
    assert row["retry_count"] == 0 and row["next_run_at"] > 1


async def test_heartbeat_tasks_hidden_and_feed_kind(app, fake_llm):
    assert all(not t["is_heartbeat"] for t in app.tasks.list())
    hb = {t["job_id"]: t for t in app.tasks.list(include_heartbeat=True)}
    assert {"heartbeat-feed-refresh", "heartbeat-ideas", "heartbeat-memory"} <= set(hb)
    assert not {"heartbeat-feed-morning", "heartbeat-feed-midday", "heartbeat-feed-evening"} & set(hb)  # 不再按固定时刻分早报 / 午报 / 晚报
    assert hb["heartbeat-ideas"]["schedule_key"] == "daily@07:30"
    assert hb["heartbeat-memory"]["schedule_key"] == "hourly@05" and hb["heartbeat-proactive"]["kind"] == "proactive"
    assert hb["heartbeat-check"]["schedule_key"] == "interval@30m" and hb["heartbeat-check"]["kind"] == "heartbeat"
    assert hb["heartbeat-feed-refresh"]["prompt"] == "refresh" and hb["heartbeat-feed-refresh"]["schedule_key"].startswith("interval@")


async def test_worker_nothing_to_do_stays_silent_and_last_result_injected(app, fake_llm):
    """盯梢类任务没变化：worker 调 pam.nothing_to_do，主聊天不出消息，运行记 nothing_to_do，result 只存 reason；
    下一次运行能看到上一次真正发出的结果（静默的运行不覆盖它）。"""
    t = app.tasks.create("耳机降价", "看 X 店耳机价格，没降就不用发", "interval@2h")
    fake_llm.push("现在 899 元，还没降。")
    first = await run_task(app, t['job_id'], trigger='manual')
    assert first["message_id"]
    n = len(app.session_store.history("main"))
    fake_llm.push(tool_call("nothing_to_do", reason="价格仍是 899"), "不该出现")
    run = await run_task(app, t['job_id'], trigger='scheduled')
    assert (run["status"], run["reason_code"]) == ("succeeded", "nothing_to_do") and run["message_id"] is None and run["result"] == "价格仍是 899"
    assert app.tasks.get(t["job_id"])["retry_count"] == 0
    assert len(app.session_store.history("main")) == n
    fake_llm.push("降到 799 了")
    await run_task(app, t['job_id'], trigger='scheduled')
    msg = fake_llm.calls[-1]["messages"][-1]["content"]
    assert "这次是按计划运行" in msg and "现在 899 元，还没降。" in msg


async def test_manual_run_now_always_posts_result_first_time(app, fake_llm):
    """冒烟 444565：「立即运行」第一次就要出结果并发进主聊天。手动运行这一轮不下发 nothing_to_do，模型硬调也被拒，
    接着写出的结果照常发；同一任务按计划运行时仍能静默。"""
    t = app.tasks.create("喝水提醒", "提醒我喝水", "daily@23:59")
    n = len(app.session_store.history("main"))
    rid = app.tasks.claim_run(t['job_id'], "manual")
    fake_llm.push(tool_call("nothing_to_do", reason="还没到点"), "该喝水了，起来倒一杯。")
    run = await app.tasks.run(rid)
    assert run["status"] == "succeeded" and run["trigger"] == "manual" and run["message_id"]
    assert "nothing_to_do" not in schema_names(fake_llm.calls[0]["tools"])
    assert "这次是用户刚在界面上点了立即运行" in fake_llm.calls[0]["messages"][-1]["content"]
    main = app.session_store.history("main")
    assert len(main) == n + 1 and main[-1]["message_id"] == run["message_id"] and "喝水" in main[-1]["content"]
    fake_llm.push(tool_call("nothing_to_do", reason="跟上次一样"), "不该出现")
    quiet = await run_task(app, t['job_id'], trigger='scheduled')
    assert (quiet["status"], quiet["reason_code"]) == ("succeeded", "nothing_to_do") and quiet["message_id"] is None
    assert len(app.session_store.history("main")) == n + 1


async def test_runonce_reminder_cannot_stay_silent(app, fake_llm):
    """安卓冒烟 450226：「两分钟后提醒我站起来」到点 worker 调了 nothing_to_do，提醒没发。一次性任务同手动运行：
    不下发 nothing_to_do，模型硬调也被拒，提醒照常发进主聊天。"""
    when = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
    t = app.tasks.create("提醒站起来活动一下", "一次性提醒：提醒用户站起来活动一下", f"runonce@{when}")
    n = len(app.session_store.history("main"))
    fake_llm.push(tool_call("nothing_to_do", reason=""), "该站起来活动一下了。")
    run = await run_task(app, t['job_id'], trigger='scheduled')
    assert run["status"] == "succeeded" and run["message_id"]
    assert "nothing_to_do" not in schema_names(fake_llm.calls[0]["tools"])
    main = app.session_store.history("main")
    assert len(main) == n + 1 and "站起来" in main[-1]["content"]


async def test_runonce_reminder_bot_message_is_a_reminder(app, fake_llm, monkeypatch):
    """bugs-0.3.9.1 N8：标了「先查再提醒」的一次性任务，bot_message 带 notify_kind=reminder，正文是提醒本身、不带时区 id；不进消息 meta。"""
    when = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
    from pam.initiative import push
    monkeypatch.setattr(push, "_quiet", lambda app: False)
    t = app.tasks.create("提醒 notif-0391", "一次性提醒：提醒用户 notif-0391", f"runonce@{when}", remind="check")
    fake_llm.push("提醒：notif-0391（现在 21:28，周二，Asia/Shanghai）。")
    run = await run_task(app, t['job_id'], trigger='scheduled')
    bm = [e["payload"] for e in app.bus.since(0, 10000) if e["event"] == "bot_message" and e["payload"]["message_id"] == run["message_id"]][-1]
    assert bm["notify_kind"] == "reminder" and bm["source"] == "task" and bm["push"]["cls"] == "asked"
    assert bm["notify_body"] == "notif-0391（现在 21:28，周二）。"
    assert "notify_kind" not in app.session_store.history("main")[-1].get("meta", {})


async def test_worker_step_limit_note_not_posted(app, fake_llm):
    """worker 跑到步数上限：主聊天里只有交付物，不带“已达到 N 步上限”。"""
    t = app.tasks.create("查资料", "查一下", "interval@1h")
    app.cfg.max_steps = 2
    fake_llm.push(tool_call("file.read", path="USER.md"), "查到的结论")
    run = await run_task(app, t['job_id'], trigger='manual')
    last = app.session_store.history("main")[-1]
    assert "步上限" not in run["result"] and "步上限" not in last["content"]


async def test_worker_without_deliverable_fails_and_posts_nothing(app, fake_llm):
    """worker 没写出交付物（空正文）：不往主聊天发东西，运行记 failed 走重试（GT-W09）。"""
    t = app.tasks.create("查资料", "查一下", "interval@1h")
    n = len(app.session_store.history("main"))
    fake_llm.push("")
    run = await run_task(app, t['job_id'], trigger='scheduled')
    assert run["status"] == "failed" and run["message_id"] is None and len(app.session_store.history("main")) == n
    assert app.db.one("SELECT 1 FROM task_runs WHERE job_id=? AND status='queued' AND continues_run_id IS NOT NULL", (t["job_id"],))


async def test_worker_goal_context_and_momentum_only(app, fake_llm):
    """任务属于目标：worker 输入带目标标题与进展（不带 id）；worker 只能改所属目标的 momentum，不能标完成（GT-W12、GT-G12）。"""
    g = app.goals.create("三个月跑完半马", momentum="本周跑了 2 次")
    other = app.goals.create("学日语")
    t = app.tasks.create("跑步周报", "看这周跑了几次", "weekly@sun-20:00", goal_id=g["goal_id"])
    fake_llm.push(tool_call("goal.update", status="completed"),
                  tool_call("goal.update", goal_id=other["goal_id"], momentum="这周跑满 3 次", momentum_status="on_track"),
                  "这周跑满 3 次了。")
    run = await run_task(app, t['job_id'], trigger='scheduled')
    msg = fake_llm.calls[0]["messages"][-1]["content"]
    assert "「三个月跑完半马」" in msg and "本周跑了 2 次" in msg and g["goal_id"] not in msg
    assert run["status"] == "succeeded"
    assert app.goals.get(g["goal_id"])["status"] == "active" and app.goals.get(g["goal_id"])["momentum"] == "这周跑满 3 次"
    assert app.goals.get(other["goal_id"])["momentum"] == ""
    # 主对话里 user_goal.update 不收 parent_id / source：子目标层数与追踪开关绕不过去
    child = app.goals.create("每周 3 次", parent_id=g["goal_id"])
    fake_llm.push(tool_call("goal.update", goal_id=other["goal_id"], parent_id=child["goal_id"], source="assistant_tracking"), "好")
    await app.agent.run_turn("把学日语挂到每周 3 次下面", session_id="main")
    o = app.goals.get(other["goal_id"])
    assert o["parent_id"] is None and o["source"] == "user_goal"
    with pytest.raises(ValueError, match="子目标最多 1 层"):
        app.goals.update(other["goal_id"], parent_id=child["goal_id"])


async def test_worker_run_log_kind_not_written_into_goal_momentum(app, fake_llm):
    """冒烟 444934 B2-4：目标列表副标题 = momentum，立即运行绑定任务后变成「已发出「巡检测试2」提醒（2026-11-06 手动运行）」。
    M48：是不是运行记录由模型在 goal.update 的 kind 里声明；kind=run_log 不写，副标题保持原来的进展；kind=progress（或不填）的真进展照常写。"""
    g = app.goals.create("体检复查", momentum="约在周五上午 9 点")
    t = app.tasks.create("复查提醒", "提醒用户复查", "daily@23:55", goal_id=g["goal_id"])
    fake_llm.push(tool_call("goal.update", momentum="已发出「复查」提醒（2026-11-06 手动运行）", kind="run_log"), "记得周五上午 9 点去复查。")
    run = await run_task(app, t['job_id'], trigger='manual')
    assert run["status"] == "succeeded"
    assert app.goals.get(g["goal_id"])["momentum"] == "约在周五上午 9 点"
    tool_msg = next(m for m in reversed(fake_llm.calls[-1]["messages"]) if m.get("role") == "tool")
    assert "run_log" in tool_msg["content"]
    prompt = fake_llm.calls[0]["messages"][-1]["content"]
    assert "目标本身的进展" in prompt and "run_log" in prompt
    job = app.goals.create("找工作")
    t2 = app.tasks.create("投递跟进", "看投递进展", "daily@10:00", goal_id=job["goal_id"])
    fake_llm.push(tool_call("goal.update", momentum="简历已发出，等 HR 回复", kind="progress"), "简历投出去了，等回复。")
    await run_task(app, t2['job_id'], trigger='scheduled')
    assert app.goals.get(job["goal_id"])["momentum"] == "简历已发出，等 HR 回复"
    fake_llm.push(tool_call("goal.update", momentum="面试约在周三"), "好。")
    await run_task(app, t2['job_id'], trigger='scheduled')
    assert app.goals.get(job["goal_id"])["momentum"] == "面试约在周三"


async def test_cron_update_title_cap_and_todo_desc_from_policy(app, fake_llm):
    t = app.tasks.create("早间新闻", "发三条新闻", "daily@08:00")
    fake_llm.push(tool_call("cron.update", job_id=t["job_id"], title="新" * 200), "好")
    r = await app.agent.run_turn("改个名", session_id="main")
    assert "标题最多" in r["tool_calls"][0]["content"] and app.tasks.get(t["job_id"])["title"] == "早间新闻"
    from pam.base import design

    cap = design.policy("goals").get("todo.max_items", 25)
    d = next(x["function"] for x in app.tools.openai_schemas(audience="chat") if "todo.write" in schema_names([x]))
    assert f"最多 {cap} 项" in d["description"]


async def test_cron_list_has_prompt_and_cron_runs(app, fake_llm):
    t = app.tasks.create("早间新闻", "每天早上发三条 AI 新闻，只要中文来源", "daily@08:00")
    fake_llm.push("今天三条：……")
    await run_task(app, t['job_id'], trigger='manual')
    fake_llm.push(tool_call("cron.list"), tool_call("cron.runs", job_id=t["job_id"]), "发了")
    r = await app.agent.run_turn("早上的新闻发了吗", session_id="main")
    listed = json.loads(r["tool_calls"][0]["content"])["tasks"][0]
    assert listed["prompt"] == "每天早上发三条 AI 新闻，只要中文来源"
    runs = json.loads(r["tool_calls"][1]["content"])["runs"]
    assert runs[0]["status"] == "succeeded" and runs[0]["delivered"] is True and runs[0]["trigger"] == "manual"


async def test_runonce_done_pause_kept_recover_and_auto_pause(app, fake_llm, monkeypatch):
    """一次性任务跑完不进列表；运行中被暂停的跑完保持暂停；启动恢复遗留 running；连续失败自动暂停（tasks-tracking A5/B5/F4/G2）。"""
    # 模拟此前已创建、现在刚到期的任务；新建过期任务应被拒绝。
    with monkeypatch.context() as clock:
        clock.setattr("pam.tasking.tasks.now", lambda: dt(2025, 12, 31).timestamp())
        once = app.tasks.create("交房租", "提醒交房租", "runonce@2026-01-01T09:00")
    fake_llm.push("记得交房租")
    await run_task(app, once['job_id'], trigger='scheduled')
    assert app.tasks.get(once["job_id"])["enabled"] == -1 and once["job_id"] not in [t["job_id"] for t in app.tasks.visible()]
    t = app.tasks.create("盯价格", "看价格", "interval@1h")
    app.tasks.set_enabled(t["job_id"], False)
    fake_llm.push("899")
    await run_task(app, t['job_id'], trigger='scheduled')
    assert app.tasks.get(t["job_id"])["enabled"] == 0
    await run_task(app, t['job_id'], trigger='manual')  # 暂停的也能手动跑，不改暂停状态
    assert app.tasks.get(t["job_id"])["enabled"] == 0
    app.tasks.set_enabled(t["job_id"], True)
    rid = app.tasks.claim_run(t["job_id"], "scheduled", due_at=app.tasks.get(t["job_id"])["next_run_at"])
    with app.db.write() as c:
        c.execute("UPDATE task_runs SET status='running' WHERE run_id=?", (rid,))
    assert app.tasks.recover() == 1
    assert app.db.one("SELECT status FROM task_runs WHERE run_id=?", (rid,))["status"] == "cancelled"
    child = app.db.one("SELECT * FROM task_runs WHERE continues_run_id=?", (rid,))
    assert child["status"] == "queued" and child["trigger"] == "interrupted"
    fake_llm.push("恢复好了")
    await run_task(app, t["job_id"], "retry")
    await _fail_scheduled(app, fake_llm, t["job_id"], 3)
    assert app.tasks.get(t["job_id"])["enabled"] == 0 and app.tasks.get(t["job_id"])["paused_reason"] == "failures"
    # 调度器不认领正在运行的任务（同一任务同时只跑一份）
    from pam.tasking.tasks import Scheduler
    app.tasks.set_enabled(t["job_id"], True)
    assert app.tasks.get(t["job_id"])["paused_reason"] is None
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=1 WHERE job_id=?", (t["job_id"],))
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,started_at) VALUES('run_live',?,'manual','running',2)", (t["job_id"],))
    assert t["job_id"] not in [app.db.one("SELECT job_id FROM task_runs WHERE run_id=?", (rid,))["job_id"] for rid in mk(app, Scheduler).claim()]
    assert app.tasks.get(t["job_id"])["next_run_at"] == 1


async def test_auto_paused_task_dependency_probe(app, fake_llm):
    """连续失败自动暂停后按 probe_interval_s 用 dependency_probe 试运行：失败再排、到 probe_max 停；成功就恢复；用户动过开关不再试（G2）。"""
    from pam.tasking.tasks import Scheduler
    t = app.tasks.create("盯汇率", "看汇率", "interval@1h")
    jid = t["job_id"]
    await _fail_scheduled(app, fake_llm, jid, 3)
    row = app.tasks.get(jid)
    assert row["enabled"] == 0 and row["paused_reason"] == "failures" and row["next_run_at"] is not None  # 下次试运行时间
    assert jid not in [x["job_id"] for x in app.tasks.due(at=9e12)]
    claimed = mk(app, Scheduler).claim(at=9e12)
    assert [app.db.one("SELECT trigger FROM task_runs WHERE run_id=?", (rid,))["trigger"] for rid in claimed if app.db.one("SELECT job_id FROM task_runs WHERE run_id=?", (rid,))["job_id"] == jid] == ["dependency_probe"]
    for i in range(4):  # 试运行失败：不重试、不恢复，第 4 次后停止
        fake_llm.push("")
        if i == 0:
            rid = next(rid for rid in claimed if app.db.one("SELECT job_id FROM task_runs WHERE run_id=?", (rid,))["job_id"] == jid)
            await app.tasks.run(rid)
        else:
            await run_task(app, jid, trigger='dependency_probe')
        row = app.tasks.get(jid)
        assert row["enabled"] == 0 and row["paused_reason"] == "failures" and row["retry_count"] == 0
        assert (row["next_run_at"] is None) == (i == 3)
    with app.db.write() as c:  # 再给一次机会，这次成功 → 恢复
        c.execute("UPDATE tasks SET next_run_at=1 WHERE job_id=?", (jid,))
    fake_llm.push("今天 7.1")
    await run_task(app, jid, trigger='dependency_probe')
    row = app.tasks.get(jid)
    assert row["enabled"] == 1 and row["paused_reason"] is None and row["next_run_at"] is not None
    assert app.db.one("SELECT trigger FROM task_runs WHERE job_id=? ORDER BY started_at DESC LIMIT 1", (jid,))["trigger"] == "dependency_probe"
    # 用户手动暂停后不再试运行
    with app.db.write() as c:
        c.execute("UPDATE tasks SET enabled=0, paused_reason='failures', next_run_at=1 WHERE job_id=?", (jid,))
    app.tasks.set_enabled(jid, False)
    assert jid not in [x["job_id"] for x in app.tasks.due_probes(at=9e12)]


async def _fail_scheduled(app, fake_llm, jid, n=1):
    for _ in range(n):
        fake_llm.push("")
        await run_task(app, jid, trigger="scheduled")
        while app.db.one("SELECT 1 FROM task_runs WHERE job_id=? AND status='queued' AND continues_run_id IS NOT NULL", (jid,)):
            fake_llm.push("")
            await run_task(app, jid, trigger="retry")


async def test_auto_pause_streak_resets_after_resume_and_probe_edges(app, fake_llm, monkeypatch):
    """G2 审查：恢复（试运行成功 / 手动打开）后连续失败重新计数；内置后台作业不自动暂停；试运行关掉时只能手动恢复；
    暂停期间手动运行不重置试运行次数；升级前就暂停的任务启动时按暂停时间重排，不立刻试运行。"""
    from pam.tasking import tasks as tasks_mod
    jid = app.tasks.create("盯汇率", "看汇率", "interval@1h")["job_id"]
    await _fail_scheduled(app, fake_llm, jid, 3)
    assert app.tasks.get(jid)["paused_reason"] == "failures"
    fake_llm.push("今天 7.1")
    await run_task(app, jid, trigger='dependency_probe')  # 试运行成功 → 恢复
    assert app.tasks.get(jid)["enabled"] == 1
    await _fail_scheduled(app, fake_llm, jid, 1)
    assert app.tasks.get(jid)["enabled"] == 1  # 恢复后只失败 1 次，不暂停
    await _fail_scheduled(app, fake_llm, jid, 2)
    assert app.tasks.get(jid)["paused_reason"] == "failures"  # 恢复后连续 3 次才暂停
    app.tasks.set_enabled(jid, True)  # 用户手动恢复
    await _fail_scheduled(app, fake_llm, jid, 1)
    assert app.tasks.get(jid)["enabled"] == 1
    await _fail_scheduled(app, fake_llm, jid, 2)
    assert app.tasks.get(jid)["paused_reason"] == "failures"
    # 暂停期间手动运行不重置试运行次数：试 2 次、手动 1 次、再试 2 次 → 停止
    for i in range(4):
        if i == 2:
            fake_llm.push("")
            await run_task(app, jid, trigger='manual')
        fake_llm.push("")
        await run_task(app, jid, trigger='dependency_probe')
    assert app.tasks.get(jid)["next_run_at"] is None
    # 升级前就暂停、next_run_at 还是过期计划时间的任务：启动时按最后一次运行 + probe_interval_s 重排
    app.tasks.set_enabled(jid, True)
    await _fail_scheduled(app, fake_llm, jid, 3)
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=1 WHERE job_id=?", (jid,))
    app.tasks.recover()
    assert app.tasks.get(jid)["next_run_at"] > tasks_mod.now() + 3600
    # 内置后台作业：连续失败不暂停；旧版本暂停过的启动时恢复
    bid = "heartbeat-memory"
    monkeypatch.setattr(app.memory, "consolidate", lambda **k: (_ for _ in ()).throw(RuntimeError("model down")))
    await _fail_scheduled(app, fake_llm, bid, 4)
    assert app.tasks.get(bid)["enabled"] == 1 and app.tasks.get(bid)["paused_reason"] is None
    with app.db.write() as c:
        c.execute("UPDATE tasks SET enabled=0, paused_reason='failures', next_run_at=NULL WHERE job_id=?", (bid,))
    app.tasks.recover()
    assert app.tasks.get(bid)["enabled"] == 1 and app.tasks.get(bid)["next_run_at"] is not None
    # probe_interval_s = 0：自动暂停后不试运行
    real = tasks_mod.design.policy

    class P:
        def __init__(self, base): self.base = base
        def get(self, k, d=None): return 0 if k == "tasks.probe_interval_s" else self.base.get(k, d)
    monkeypatch.setattr(tasks_mod.design, "policy", lambda dom: P(real(dom)) if dom == "goals" else real(dom))
    j2 = app.tasks.create("盯油价", "看油价", "interval@1h")["job_id"]
    await _fail_scheduled(app, fake_llm, j2, 3)
    row = app.tasks.get(j2)
    assert row["paused_reason"] == "failures" and row["next_run_at"] is None
    assert j2 not in [app.db.one("SELECT job_id FROM task_runs WHERE run_id=?", (rid,))["job_id"] for rid in mk(app, tasks_mod.Scheduler).claim(at=9e12)]


@pytest.mark.parametrize("prefix", ["runonce@", " RUNONCE @"])
@pytest.mark.parametrize("when", ["2026-10-26T09:00:00+08:00", "2026-10-27T09:00:00+08:00"])
def test_create_rejects_expired_runonce_without_side_effects(app, monkeypatch, prefix, when):
    monkeypatch.setattr("pam.tasking.tasks.now", lambda: dt(2026, 10, 27, 9).timestamp())
    before = app.db.one("SELECT count(*) AS n FROM tasks")["n"]
    with pytest.raises(ValueError, match="已过期"):
        app.tasks.create("过期提醒", "提醒", prefix + when)
    assert app.db.one("SELECT count(*) AS n FROM tasks")["n"] == before


def test_create_runonce_future_and_colon_syntax(app, monkeypatch):
    monkeypatch.setattr("pam.tasking.tasks.now", lambda: dt(2026, 10, 27, 9).timestamp())
    future = app.tasks.create("稍后提醒", "提醒", "runonce@2026-10-27T09:01:00+08:00")
    assert future["next_run_at"] == dt(2026, 10, 27, 9, 1).timestamp()
    with pytest.raises(sch.ScheduleError, match="缺少 @"):
        app.tasks.create("无效语法", "提醒", "runonce:2026-10-27T09:01:00+08:00")


async def test_pipeline_run_failed_when_model_raises_and_stale_running_swept(app, fake_llm, monkeypatch):
    """F92：模型连不上时主动扫描的任务运行不能记成功、workflow_runs 不能永远 running。
    任务层捕获异常后任务这次记 failed；Core 重启（recover）时把遗留的 running 一并收尾。（旧的 heartbeat 巡检会调模型，M34 起不再调，这里改用主动扫描。）"""
    from pam.model.llm import LLMError

    async def down(*a, **k):
        raise LLMError("ConnectError: 18099 refused")

    monkeypatch.setattr(app.proactive, "tick", down)
    run = await run_task(app, 'heartbeat-proactive', trigger='manual')
    assert run["status"] == "failed"
    assert not app.db.all("SELECT 1 AS x FROM workflow_runs WHERE status='running'")

    # 进程被杀时留下的 running（没经过任务层）：recover 收尾
    with app.db.write() as c:
        c.execute("INSERT INTO workflow_runs(run_id,workflow,trigger,status,started_at) VALUES('wf_stale','proactive','scheduled','running',1)")
    app.tasks.recover()
    row = app.db.one("SELECT status, summary, finished_at FROM workflow_runs WHERE run_id='wf_stale'")
    assert row["status"] == "failed" and row["summary"] == "interrupted" and row["finished_at"]


async def test_delete_task_purges_run_sessions_and_recover_reclaims_orphans(app, fake_llm, monkeypatch):
    """bugs-0.3.8 C6：删任务连同运行会话（kind=task，隐藏）一起清；正在跑的先停；已有的孤儿会话启动时回收。"""
    def hidden():
        return {s["session_id"]: s["parent_id"] for s in app.session_store.sessions(include_hidden=True) if s["kind"] == "task"}

    t = app.tasks.create("盯价格", "看价格", "interval@1h")
    fake_llm.push("899")
    run = await run_task(app, t['job_id'], trigger='manual')
    sids = app.tasks.run_sessions(t["job_id"])
    assert len(sids) == 1 and hidden() == {sids[0]: t["job_id"]}
    stopped: list = []
    wait = app.agent.stop_and_wait

    async def spy(ids, *a, **kw):
        stopped.append(list(ids))
        return await wait(ids, *a, **kw)
    monkeypatch.setattr(app.agent, "stop_and_wait", spy)
    await app.tasks.remove(t["job_id"])  # tasks.delete RPC / cron.remove 走这条
    assert stopped == [sids] and hidden() == {}
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE session_id=?", (sids[0],))
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (run["message_id"],))  # 已投递到主聊天的结果不动
    # 同步 delete（CLI）同样清运行会话
    t2 = app.tasks.create("盯库存", "看库存", "interval@1h")
    fake_llm.push("有货")
    await run_task(app, t2['job_id'], trigger='manual')
    app.tasks.delete(t2["job_id"])
    assert hidden() == {}
    # cron.remove 在任务自己的运行会话里调：那条会话留着（不能边跑边删），下次启动回收
    t3 = app.tasks.create("自删", "做完删掉自己", "interval@1h")
    fake_llm.push("好了")
    await run_task(app, t3['job_id'], trigger='manual')
    own = app.tasks.run_sessions(t3["job_id"])[0]
    await app.tasks.remove(t3["job_id"], keep_session=own)
    assert hidden() == {own: t3["job_id"]}
    # 启动回收：任务已不在的回收；任务还在的、事件触发（parent_id=hook_id）的不动
    live = app.tasks.create("还在", "x", "interval@1h")
    keep = app.session_store.new_session("task", title="还在", parent_id=live["job_id"])
    hook = app.session_store.new_session("task", title="事件触发：x", parent_id="hook_abc123")
    old = app.session_store.new_session("task", title="旧版本留下的", parent_id="job_gone")
    app.tasks.recover()
    assert hidden() == {keep: live["job_id"], hook: "hook_abc123"}
    assert app.tasks.purge_orphan_sessions() == 0
