# 目标的 loop（pam.loops）：对话里开 loop、每圈接着上一圈的状态、自己定下一次、步数用完不算失败、来了新东西就醒、
# 重启后接着做、几圈没变写进输入由它自己定（程序只留防打转的保险）、暂停 / 停止 / 总暂停、系统预设目标的工作段、前台让路；定时任务不受影响。
from task_run_helpers import run_task
import asyncio
import json

import pytest

from conftest import schema_names, tool_call, mk
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）
from pam.store.db import now
from pam.tasking.loops import HELD_KV, Round, fingerprint, parse_wake
from pam.tasking.tasks import Scheduler


@pytest.fixture(autouse=True)
def no_presets(app):
    """装好的系统预设目标（画像的复核段一直用得上）会跟着一起跑圈：这里的用例只数自己建的目标，要预设的自己登记。"""
    app.loops.segments.clear()
    with app.db.write() as c:
        c.execute("DELETE FROM goals WHERE source='system'")
    return app


@pytest.fixture
def idle(app, monkeypatch):
    """测试里刚发过话不算前台（真实环境 60 秒内发过话不开新的一圈）；安静时段按墙钟算，夜里跑会把消息全存着，这里关掉。"""
    import pam.initiative.proactive_settings as ps
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: False)
    return app


async def spin(app, at=None) -> int:
    n = await app.loops.tick(at)
    while ts := [t for t in app.loops.running if not t.done()]:  # 只等还没结束的：刚结束还没拿掉的再 gather 会当场返回、原地空转
        await asyncio.gather(*ts, return_exceptions=True)
    return n


def goal_row(app, gid):
    return app.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,))


def last_input(fake_llm) -> str:
    """最近一次模型调用里的最后一条 user 消息（这一圈的输入）。"""
    for c in reversed(fake_llm.calls):
        users = [m for m in c["messages"] if m["role"] == "user" and "[目标推进]" in str(m["content"])]
        if users:
            return str(users[-1]["content"])
    return ""


def start(app, title="盯快递到签收", **kw):
    g = app.goals.create(title, "猫抓板那单")
    kw.setdefault("done_when", "物流显示已签收")
    app.loops.start(g["goal_id"], **kw)
    return g["goal_id"]


def test_parse_wake_and_fingerprint(app):
    tz, t = app.tasks.tz, 1_800_000_000.0
    assert parse_wake("now", t, tz) == ("now", t)
    assert parse_wake("new_data", t, tz) == ("new", None)
    assert parse_wake("30m", t, tz) == ("at", t + 1800)
    assert parse_wake("2 小时后", t, tz) == ("at", t + 7200)
    assert parse_wake("interval@1d", t, tz) == ("at", t + 86400)
    assert parse_wake("2030-01-01T09:00", t, tz)[0] == "at"
    with pytest.raises(ValueError):
        parse_wake("回头再说", t, tz)
    a = {"progress": "读到第 3 张", "cursor": {"i": 3}, "round": 1, "updated_at": 1}
    assert fingerprint(a) == fingerprint({**a, "round": 9, "updated_at": 99})
    assert fingerprint(a) != fingerprint({**a, "cursor": {"i": 4}})


async def test_chat_starts_loop_and_rounds_carry_state(idle, fake_llm):
    app = idle
    fake_llm.push(tool_call("goal.loop_start", title="盯快递到签收", done_when="物流显示已签收", every="interval@2h"), "好，我一直跟到签收，不想跟了说一声。")
    r = await app.agent.run_turn("帮我一直盯着猫抓板这单，直到签收", session_id="main")
    chat_tools = schema_names(fake_llm.calls[0]["tools"])
    assert {"goal.loop_start", "goal.loop_stop", "goal.loop_pause", "cron.add"} <= chat_tools  # 两样都在手边
    assert not {"goal.loop_save", "goal.loop_wake", "goal.loop_finish", "goal.loop_tell"} & chat_tools  # 圈内动作对话里没有：对话只管开、看、停
    out = json.loads(r["tool_calls"][0]["content"])
    # G-04：模型调 loop_start 只是提议，他在确认卡上点「开始」才真开
    assert out["proposed"] is True and not out.get("goal_id") and "现在还没开" in out["note"]
    assert not [g for g in app.goals.list("active", source="user_goal") if g["title"] == "盯快递到签收"]  # 还没建目标、没开 loop
    [card] = [c for c in app.proactive_exits.list() if c["kind"] == "goal_loop_proposal"]
    assert card["exit"] == "one_step" and "盯快递到签收" in card["did"] and "物流显示已签收" in card["did"] and card["status"] == "new"
    await app.proactive_exits.act(card["item_id"], "confirm")
    for _ in range(100):
        if [g for g in app.goals.list("active", source="user_goal") if g["title"] == "盯快递到签收"]:
            break
        await asyncio.sleep(0.02)
    [g0] = [g for g in app.goals.list("active", source="user_goal") if g["title"] == "盯快递到签收"]
    gid = g0["goal_id"]
    g = goal_row(app, gid)
    assert g["loop"] == "active" and g["source"] == "user_goal" and g["loop_next_at"] <= now()
    assert app.tasks.list() == []  # 定时任务页没有多出东西：叫醒不靠建任务

    fake_llm.push(tool_call("goal.loop_save", progress="已发货，现在在广州分拨中心", next="两小时后再查物流", cursor={"last": "广州分拨中心"}),
                  tool_call("goal.loop_wake", when="2h"), "查了一次物流，还在路上。")
    main_before = len(app.session_store.history("main"))
    assert await spin(app) == 1
    text = last_input(fake_llm)
    assert "第 1 圈" in text and "物流显示已签收" in text and "第一圈，还没有记录" in text
    worker_tools = schema_names(fake_llm.calls[-1]["tools"])
    assert {"goal.loop_save", "goal.loop_wake", "goal.loop_finish", "goal.loop_tell"} <= worker_tools and not {"goal.loop_start", "goal.loop_stop"} & worker_tools
    g = goal_row(app, gid)
    assert 7100 < g["loop_next_at"] - now() < 7300  # 它自己定的两小时
    run = app.loops.runs(gid)[0]
    assert run["status"] == "succeeded" and "广州" in run["note"] and run["session_id"]
    assert len(app.session_store.history("main")) == main_before  # 平时不出声

    # 第二圈：输入里带着上一圈的状态，不从头再来
    fake_llm.push(tool_call("goal.loop_finish", result="猫抓板到了：今天 14:02 已签收，放在丰巢。"), "签收了。")
    assert await spin(app, at=now() + 7300) == 1
    text = last_input(fake_llm)
    assert "第 2 圈" in text and "已发货，现在在广州分拨中心" in text and "两小时后再查物流" in text and "广州分拨中心" in text
    g = goal_row(app, gid)
    assert g["loop"] == "finished" and g["loop_reason"] == "done" and g["status"] == "active"  # 目标完不完成等用户确认
    last = app.session_store.history("main")[-1]
    assert last["role"] == "assistant" and "已签收" in last["content"]
    assert await spin(app, at=now() + 86400) == 0  # 结束后不再醒


async def test_steps_used_up_is_partial_and_next_round_continues(idle, fake_llm):
    app = idle
    gid = start(app, steps=3)
    fake_llm.push(tool_call("goal.loop_save", progress="整理了前 20 张", next="从第 21 张接着整理", cursor={"i": 20}),
                  tool_call("goal.loop_state"), "这一圈整理到第 20 张，下一圈从第 21 张开始。")
    assert await spin(app) == 1
    run = app.loops.runs(gid)[0]
    assert (run["status"], run["reason_code"]) == ("succeeded", "partial") and run["error"] is None
    g = goal_row(app, gid)
    assert g["loop"] == "active" and g["loop_fails"] == 0 and g["loop_next_at"] - now() < 30  # 不算失败，马上接着做
    budget_note = [str(m["content"]) for m in fake_llm.calls[-1]["messages"] if "[步数]" in str(m["content"])]
    assert budget_note and "最后一步" in budget_note[-1] and "不会发给用户" in budget_note[-1]
    fake_llm.push(tool_call("goal.loop_save", progress="整理了前 40 张", next="从第 41 张接着整理", cursor={"i": 40}), tool_call("goal.loop_wake", when="now"), "接着整理了 20 张。")
    assert await spin(app, at=now() + 30) == 1
    assert "从第 21 张接着整理" in last_input(fake_llm)
    assert app.loops.state(gid)["cursor"] == {"i": 40} and app.loops.runs(gid)[0]["trigger"] == "continue"


async def test_round_that_dispatched_a_phone_task_ends_and_the_result_starts_the_next_round(idle, fake_llm, monkeypatch):
    """T-034：这一圈派了手机任务 → 先结束（不算没进展、下一圈只排兜底时间）；结果回来提前起下一圈，输入里带着结果。"""
    from pam.phone import phone_use

    app = idle
    gid = start(app)
    waiting, back = {"on": True}, []
    monkeypatch.setattr(phone_use, "pending", lambda sid: ["prun_1"] if waiting["on"] else [])
    monkeypatch.setattr(phone_use.HANDOFF, "undelivered", lambda sid: list(back))
    monkeypatch.setattr(phone_use.HANDOFF, "handoff_text", lambda item: item["text"])
    monkeypatch.setattr(phone_use.HANDOFF, "mark_delivered", lambda item_id, delivered=True: back.clear())
    fake_llm.push(tool_call("goal.loop_save", progress="派手机去淘宝查物流", next="看手机查回来的物流"), "派给手机去查了。")
    assert await spin(app) == 1
    run = app.loops.runs(gid)[0]
    g = goal_row(app, gid)
    assert run["status"] == "succeeded" and g["loop_stall"] == 0
    assert 7100 < g["loop_next_at"] - now() < 7300 and g["loop_wake_at"] is None

    waiting["on"] = False
    back.append({"id": "prun_1#3", "text": "[手机任务 prun_1] 做完了：猫抓板已签收，放在丰巢"})
    app.agent.recovery.handoff_ready(run["session_id"])
    g = goal_row(app, gid)
    assert g["loop_wake_why"] == "phone" and g["loop_wake_at"] is not None and back == []
    fake_llm.push(tool_call("goal.loop_finish", result="猫抓板已签收，放在丰巢。"), "签收了。")
    assert await spin(app) == 1
    text = last_input(fake_llm)
    assert "猫抓板已签收" in text and "上一圈派给手机的事有结果了" in text
    assert goal_row(app, gid)["loop"] == "finished" and app.loops.phone_sids == {}


async def test_round_without_save_gets_one_nudge(idle, fake_llm):
    app = idle
    gid = start(app)
    fake_llm.push("查了一下，包裹还在路上。", tool_call("goal.loop_save", progress="包裹在路上", next="明天再查"), "存好了。")
    await spin(app)
    assert app.loops.state(gid)["progress"] == "包裹在路上"
    assert any("还没存状态" in str(m["content"]) for m in fake_llm.calls[-1]["messages"])


async def test_new_data_wakes_and_no_data_no_run(idle, fake_llm):
    app = idle
    gid = start(app, title="持续整理相册", done_when="", on_new=["android.photos"], first="new_data")
    assert goal_row(app, gid)["loop_next_at"] is None
    assert await spin(app, at=now() + 7 * 86400) == 0  # 没有新数据不空跑
    app.bus.emit("ingest.updated", {"source": "android.photos", "added": 0, "change": "sync"})
    assert await spin(app) == 0  # added=0 不算
    app.bus.emit("ingest.updated", {"source": "mac.files", "added": 5, "change": "sync"})
    assert await spin(app) == 0  # 别的来源不算
    app.bus.emit("ingest.updated", {"source": "android.photos", "added": 3, "change": "sync"})
    await app.loops._flush_wakes()
    g = goal_row(app, gid)
    assert g["loop_wake_at"] and g["loop_wake_why"] == "new_data:android.photos"
    fake_llm.push(tool_call("goal.loop_save", progress="新来的 3 张归了类", next="等新照片"), tool_call("goal.loop_wake", when="new_data"), "归好了。")
    assert await spin(app) == 1
    assert "等的东西来了" in last_input(fake_llm) and "android.photos" in last_input(fake_llm)
    g = goal_row(app, gid)
    assert g["loop_next_at"] is None and g["loop_wake_at"] is None and app.loops.view(g)["waiting_for"] == "new_data"
    assert app.loops.runs(gid)[0]["trigger"] == "wake"


async def test_new_data_poll_catches_missed_event(idle, fake_llm, monkeypatch):
    app = idle
    gid = start(app, done_when="", on_new=["android.photos"], first="new_data")
    with app.db.write() as c:  # 事件没送到（Core 当时没在跑）：库里有比上次开工更新的观察
        c.execute("INSERT INTO observations(id,source,kind,observed_at,content_hash,created_at) VALUES('o1','android.photos','photo',?,?,?)",
                  (now(), "h1", now() + 5))
        c.execute("INSERT INTO observation_bodies(obs_id, text) VALUES('o1','截图')")
    fake_llm.push(tool_call("goal.loop_wake", when="new_data"), tool_call("nothing_to_do", reason="看过了，没有要整理的"))
    assert await spin(app, at=now() + 120) == 1
    assert (app.loops.runs(gid)[0]["status"], app.loops.runs(gid)[0]["reason_code"]) == ("succeeded", "quiet")


async def test_restart_resumes_from_saved_state(idle, fake_llm):
    app = idle
    gid = start(app)
    app.loops.save_state(gid, {"progress": "读到第 7 封", "next": "读第 8 封", "cursor": {"n": 7}})
    with app.db.write() as c:  # 上次进程在一圈中途被杀：运行记录停在 running，下次时间已被认领清空
        c.execute("INSERT INTO goal_loop_runs(run_id,goal_id,trigger,status,started_at) VALUES('lrun_x',?,?,?,?)", (gid, "schedule", "running", now() - 60))
        c.execute("UPDATE goals SET loop_next_at=NULL WHERE goal_id=?", (gid,))
    assert app.loops.recover() == 1
    g = goal_row(app, gid)
    assert app.db.one("SELECT status, error FROM goal_loop_runs WHERE run_id='lrun_x'") == {"status": "cancelled", "error": "interrupted"}
    assert 0 < g["loop_next_at"] - now() <= 31
    fake_llm.push(tool_call("goal.loop_save", progress="读到第 9 封", next="读第 10 封", cursor={"n": 9}), "接着读了两封。")
    assert await spin(app, at=now() + 40) == 1
    text = last_input(fake_llm)
    assert "被重启打断" in text and "读到第 7 封" in text and "读第 8 封" in text
    assert app.loops.runs(gid)[0]["trigger"] == "resume"


def few_stalls(monkeypatch, n=4):
    """防打转的保险默认很高（平时停不停由每一圈自己定）：要看它起作用的用例把它调低。"""
    import pam.tasking.loops as L

    monkeypatch.setattr(L, "lpol", lambda k, d, _old=L.lpol: n if k == "stall_stop" else _old(k, d))


async def test_unchanged_rounds_are_told_to_the_round_which_decides(idle, fake_llm):
    """G-01：「做到哪」连着几圈没变不由程序判卡住——几圈没变写进下一圈的输入，等、换做法、问他还是收尾由它定；等外面的事的目标不会被停掉。"""
    app = idle
    gid = start(app, title="约到周六的号")
    t = now()
    for i in range(7):  # 第一圈写下状态，之后六圈存下的一模一样
        fake_llm.push(tool_call("goal.loop_save", progress="还是没号", next="明早放号时再刷"), tool_call("goal.loop_wake", when="2h"), "刷了一次，没号。")
        assert await spin(app, at=t + 7300 * (i + 1)) == 1
        assert (f"已经连续 {i - 1} 圈没变" in last_input(fake_llm)) == (i >= 2)
        assert "不要再重复" not in last_input(fake_llm) and "系统会把它停下来" not in last_input(fake_llm)
    g = goal_row(app, gid)
    assert g["loop"] == "active" and g["loop_stall"] == 6 and g["loop_next_at"]
    assert all(m["role"] != "assistant" for m in app.session_store.history("main"))


async def test_no_progress_safety_net_stops_and_tells_once(idle, fake_llm, monkeypatch):
    app = idle
    few_stalls(monkeypatch)
    gid = start(app, title="约到周六的号")
    t = now()
    for i in range(5):  # 第一圈写下状态，之后四圈存下的一模一样
        fake_llm.push(tool_call("goal.loop_save", progress="还是没号", next="再刷一次"), tool_call("goal.loop_wake", when="now"), "刷了一次，没号。")
        assert await spin(app, at=t + 60 * (i + 1)) == 1
    g = goal_row(app, gid)
    assert g["loop"] == "stalled" and g["loop_reason"] == "no_progress" and g["loop_next_at"] is None
    told = [m for m in app.session_store.history("main") if m["role"] == "assistant" and "约到周六的号" in m["content"]]
    assert len(told) == 1 and "没推动" in told[0]["content"] and "还是没号" in told[0]["content"]
    assert await spin(app, at=t + 86400) == 0 and len([m for m in app.session_store.history("main") if "约到周六的号" in m["content"]]) == 1  # 停下后不再跑、不再说
    app.loops.resume(gid)
    assert goal_row(app, gid)["loop"] == "active" and goal_row(app, gid)["loop_stall"] == 0


async def test_blocked_rounds_count_as_no_progress_even_when_reworded(idle, fake_llm, monkeypatch):
    """真模型每圈会换个说法写「做到哪」、往 tried 里加东西：自己说 blocked 的圈照样算没进展；真往前走了一步（游标变了、没说卡住）就清零。"""
    app = idle
    few_stalls(monkeypatch)
    gid = start(app, title="约到周六的号")
    t = now()
    words = ["官网没放号", "还是没有周六的号", "周六号源仍为空", "刷了第四遍依旧没号"]
    for i, w in enumerate(words[:2]):
        fake_llm.push(tool_call("goal.loop_save", progress=w, tried=[f"办法{i}"], blocked="官网周六一直没放号"), tool_call("goal.loop_wake", when="now"), "没号。")
        await spin(app, at=t + 60 * (i + 1))
    assert goal_row(app, gid)["loop_stall"] == 2 and app.loops.state(gid)["blocked"] == "官网周六一直没放号"
    fake_llm.push(tool_call("goal.loop_save", progress="换到小程序，周日有号", cursor={"channel": "小程序"}), tool_call("goal.loop_wake", when="now"), "换了渠道。")
    await spin(app, at=t + 200)
    assert "上一圈卡在：官网周六一直没放号" in last_input(fake_llm)
    assert goal_row(app, gid)["loop_stall"] == 0 and "blocked" not in app.loops.state(gid)
    for i, w in enumerate(words):
        fake_llm.push(tool_call("goal.loop_save", progress=w, tried=[f"再试{i}"], blocked="两个渠道周六都没号"), tool_call("goal.loop_wake", when="now"), "没号。")
        await spin(app, at=t + 300 + 60 * i)
    g = goal_row(app, gid)
    assert g["loop"] == "stalled" and len(app.loops.state(gid)["tried"]) == 6
    told = [m for m in app.session_store.history("main") if m["role"] == "assistant" and "约到周六的号" in m["content"]]
    assert len(told) == 1 and "两个渠道周六都没号" in told[0]["content"]


async def test_blocked_and_telling_stops_right_there_with_one_message(idle, fake_llm):
    """真模型：卡住两圈后换办法也不行，就告诉用户「等你起服务」，下一圈又说一遍，停下时代码再说一遍——一共三条。
    卡住了、要告诉他的那一圈就停下：再试也是一样，这条就是唯一的一条。"""
    app = idle
    gid = start(app, title="下载 data.csv")
    t = now()
    for i in range(2):
        fake_llm.push(tool_call("goal.loop_save", progress=f"第 {i + 1} 次下载失败", blocked="连接被拒"), tool_call("goal.loop_wake", when="now"), "没下下来。")
        await spin(app, at=t + 60 * (i + 1))
    assert goal_row(app, gid)["loop"] == "active" and goal_row(app, gid)["loop_stall"] == 2
    fake_llm.push(tool_call("goal.loop_save", progress="换了地址也连不上", blocked="那台机器上没有服务"),
                  tool_call("goal.loop_tell", text="data.csv 下不下来：那台机器上没有服务。你把服务起起来或者给我个新地址，我再接着。"), "说了。")
    await spin(app, at=t + 200)
    g = goal_row(app, gid)
    assert g["loop"] == "stalled" and g["loop_reason"] == "no_progress" and g["loop_next_at"] is None
    told = [m for m in app.session_store.history("main") if m["role"] == "assistant"]
    assert [m["content"] for m in told] == ["data.csv 下不下来：那台机器上没有服务。你把服务起起来或者给我个新地址，我再接着。"]
    assert await spin(app, at=t + 86400) == 0 and len([m for m in app.session_store.history("main") if m["role"] == "assistant"]) == 1


async def test_no_progress_same_news_told_once(idle, fake_llm):
    """没进展、也没说卡住（状态一模一样）：同一个情况说过一次就不再说。"""
    app = idle
    gid = start(app, title="约到周六的号")
    t = now()
    for i in range(3):
        fake_llm.push(tool_call("goal.loop_save", progress="还是没号"), tool_call("goal.loop_tell", text=f"周六还是没号（第 {i + 1} 次）"),
                      tool_call("goal.loop_wake", when="now"), "没号。")
        await spin(app, at=t + 60 * (i + 1))
    told = lambda: [m["content"] for m in app.session_store.history("main") if m["role"] == "assistant"]  # noqa: E731
    assert told() == ["周六还是没号（第 1 次）", "周六还是没号（第 2 次）"]  # 第一圈有了进展照常说；第二圈起没变，只说一次（两条之间不设间隔）
    assert goal_row(app, gid)["loop"] == "active"


async def test_user_cadence_is_the_latest_next_round(idle, fake_llm):
    """真模型：他说「每 3 分钟看一次」，它见新行全是重复就自己定了 30 分钟后——节奏是他定的，可以提前、不能往后推。"""
    app = idle
    gid = start(app, title="整理收件箱", every="interval@3m")
    fake_llm.push(tool_call("goal.loop_save", progress="整理到 #76"), tool_call("goal.loop_wake", when="30m"), "整理了。")
    await spin(app)
    assert goal_row(app, gid)["loop_next_at"] - now() <= 181
    fake_llm.push(tool_call("goal.loop_save", progress="整理到 #80"), tool_call("goal.loop_wake", when="now"), "还有。")
    await spin(app, at=now() + 200)
    assert goal_row(app, gid)["loop_next_at"] - now() <= 10  # 提前照常


async def test_wake_far_ahead_is_kept_as_the_round_set_it(idle, fake_llm):
    """G-05：下一次多久以后由它按这件事多久会变来定，程序不再压到 7 天以内；只留下限。"""
    app = idle
    gid = start(app, title="等下个月的摇号结果")
    fake_llm.push(tool_call("goal.loop_save", progress="本期没中，下一期 30 天后出结果"), tool_call("goal.loop_wake", when="30d"), "等下一期。")
    await spin(app)
    assert 30 * 86400 - 60 < goal_row(app, gid)["loop_next_at"] - now() <= 30 * 86400
    fake_llm.push(tool_call("goal.loop_save", progress="结果页打不开，稍后再看"), tool_call("goal.loop_wake", when="5s"), "稍后再看。")
    await spin(app, at=now() + 31 * 86400)
    assert goal_row(app, gid)["loop_next_at"] - now() >= 59  # 下限照旧


async def test_quiet_rounds_are_not_stall(idle, fake_llm):
    app = idle
    gid = start(app, every="interval@2h")
    t = now()
    for i in range(6):  # 盯一件事：查了没变是正常的等待
        fake_llm.push(tool_call("nothing_to_do", reason="物流没更新"))
        assert await spin(app, at=t + 7300 * i + 1) == 1
    g = goal_row(app, gid)
    assert g["loop"] == "active" and g["loop_stall"] == 0 and [(r["status"], r["reason_code"]) for r in app.loops.runs(gid)] == [("succeeded", "quiet")] * 6
    assert all(m["role"] != "assistant" for m in app.session_store.history("main"))


async def test_errors_back_off_then_stop(idle, fake_llm, monkeypatch):
    app = idle
    gid = start(app)

    async def boom(*a, **kw):
        raise RuntimeError("模型连不上")

    monkeypatch.setattr(app.agent, "run_turn", boom)
    t = now()
    await spin(app, at=t)
    g = goal_row(app, gid)
    assert g["loop"] == "active" and g["loop_fails"] == 1 and 50 < g["loop_next_at"] - now() < 70
    await spin(app, at=now() + 100)
    await spin(app, at=now() + 400)
    g = goal_row(app, gid)
    assert g["loop"] == "active" and g["loop_wake_why"] == "retry" and [r["status"] for r in app.loops.runs(gid)] == ["failed"] * 3
    assert not any("没跑成" in m["content"] for m in app.session_store.history("main"))  # 先歇一阵自动再试（T-068），再失败才停，见 test_bg_watermarks


async def test_tell_reaches_user_once_per_round(idle, fake_llm):
    app = idle
    gid = start(app)
    fake_llm.push(tool_call("goal.loop_tell", text="你的猫抓板到驿站了，取件码 6-2-1024。"), tool_call("goal.loop_tell", text="再说一遍"),
                  tool_call("goal.loop_save", progress="到驿站了", next="等他取件"), "到驿站了。")
    await spin(app)
    msgs = [m for m in app.session_store.history("main") if m["role"] == "assistant"]
    assert [m["content"] for m in msgs] == ["你的猫抓板到驿站了，取件码 6-2-1024。"]
    assert json.loads(msgs[0]["meta"])["source"] == "goal_loop"


async def test_pause_resume_stop_and_global_pause(idle, fake_llm):
    app = idle
    gid = start(app)
    app.loops.pause(gid)
    assert await spin(app, at=now() + 3600) == 0 and goal_row(app, gid)["loop"] == "paused"
    app.loops.resume(gid)
    pid = app.goals.create("跟进报销进度", "Familiar 自己建的跟进", source="assistant_tracking")["goal_id"]
    app.loops.start(pid, done_when="报销到账")
    app.background.set_paused(True)
    fake_llm.push(tool_call("goal.loop_save", progress="查了", next="再查"), "查了。")
    assert await spin(app, at=now() + 3600) == 1  # 总暂停（R3-15）：用户自己的目标照常推进，Familiar 自己建的跟进到期也不跑、留着
    assert goal_row(app, pid)["loop_next_at"] is not None and app.loops.runs(pid) == []
    assert app.loops.view(goal_row(app, pid))["bg_paused"] is True and app.loops.view(goal_row(app, gid))["bg_paused"] is False
    app.background.set_paused(False)
    fake_llm.push(tool_call("goal.loop_save", progress="查了", next="再查"), "查了。", tool_call("goal.loop_save", progress="查了", next="再查"), "查了。")
    await spin(app, at=now() + 3600)
    assert len(app.loops.runs(pid)) == 1  # 恢复后接着做
    app.loops.stop(pid)
    app.loops.stop(gid)
    assert goal_row(app, gid)["loop"] == "finished" and await spin(app, at=now() + 86400) == 0


async def test_foreground_turn_holds_new_rounds_and_mid_round_steps(app, fake_llm, monkeypatch):
    gid = start(app)
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: True)  # 刚发过话：不开新的一圈
    assert await spin(app) == 0 and goal_row(app, gid)["loop_next_at"] is not None
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    busy = {"on": False}
    monkeypatch.setattr(app.background, "user_busy", lambda: busy["on"])
    seen = []

    async def hook(messages):  # 第一步返回前前台来了回合：第二步不再按全局 user_busy 阻塞
        seen.append(now())
        if len(seen) == 1:
            busy["on"] = True
            asyncio.get_running_loop().call_later(0.8, lambda: busy.update(on=False))

    fake_llm.hook = hook
    fake_llm.push(tool_call("goal.loop_save", progress="查了", next="再查"), "查了。")
    assert await spin(app) == 1
    # W2-T3：前台在忙只拦新开的一圈；步间的全局 user_busy 让路已移除，已开的一圈继续走模型门（step_yield 不再阻塞）。
    assert len(seen) == 2 and app.background.yields == 0 and app.background.yielded_s == 0


async def test_foreground_turn_does_not_cancel_inflight_loop_model_call(idle, fake_llm, monkeypatch):
    """T-232：目标 loop 是定时档，他开口时在途的那次调用不撤（撤不撤只由模型门按名额定，只撤后台档）；步间不再按全局 user_busy 阻塞。"""
    app = idle
    gid = start(app)
    busy = {"on": False}
    monkeypatch.setattr(app.background, "user_busy", lambda: busy["on"])
    seen, cancelled = [], []

    async def hook(messages):  # 第一次调用还在路上时前台来了回合：这次调用接着算完，不白算
        seen.append(now())
        if len(seen) == 1:
            busy["on"] = True
            asyncio.get_running_loop().call_later(0.8, lambda: busy.update(on=False))
            try:
                await asyncio.sleep(0.3)
            except asyncio.CancelledError:
                cancelled.append(now())
                raise

    fake_llm.hook = hook
    fake_llm.push(tool_call("goal.loop_save", progress="查了", next="再查"), "查了。")
    assert await spin(app) == 1
    assert not cancelled and len(seen) == 2  # 没撤、没重做：两步各调一次
    assert app.background.yields == 0 and app.background.yielded_s == 0  # W2-T3：步间不再按全局 user_busy 等前台
    assert app.background.preempted == 0 and app.background.overview()["preempted"] == 0
    assert app.loops.runs(gid)[0]["status"] == "succeeded" and app.loops.state(gid)["progress"] == "查了"


async def test_concurrency_cap(idle, fake_llm, monkeypatch):
    app = idle
    ids = [start(app, title=f"事 {i}") for i in range(5)]
    gate = asyncio.Event()

    async def slow(text, **kw):
        await gate.wait()
        return {"status": "nothing_to_do", "text": "", "reason": "没变"}

    monkeypatch.setattr(app.agent, "run_turn", slow)
    # W2-T3：runs.background 由模型容量派生（M = 本机默认后端 own_default = 2），不再是 runs.toml 的静态回落值 3。
    assert await app.loops.tick() == 2
    assert await app.loops.tick() == 0 and len(app.background.active) == 2
    gate.set()
    await asyncio.gather(*list(app.loops.running))
    assert not app.background.active
    assert sum(1 for i in ids if app.loops.runs(i)) == 2


async def test_own_or_shared_compute_has_no_daily_cap(idle, fake_llm, monkeypatch):
    """本机 / 自己的服务器 / 朋友分享的算力：圈数和 token 都不设上限，用得再多也照常接着做。"""
    app = idle
    assert app.loops.billing() == "own"  # 测试里的模型在本机地址：和看图那套是同一个判断
    gid = start(app, every="interval@1m")
    t = now()
    for i in range(3):
        fake_llm.push(tool_call("goal.loop_save", progress=f"查了第 {i + 1} 次", next="再查", cursor={"i": i}), "查过了。")
        assert await spin(app, at=t + 90 * i) == 1
        with app.db.write() as c:
            c.execute("UPDATE goal_loop_runs SET tokens=50000000 WHERE goal_id=?", (gid,))
    monkeypatch.setattr(app.loops, "billing", lambda: "shared")
    assert app.loops.view(goal_row(app, gid))["held"] is None
    fake_llm.push(tool_call("goal.loop_save", progress="查了第 4 次", next="再查", cursor={"i": 4}), "查过了。")
    assert await spin(app, at=t + 400) == 1


async def test_cloud_key_spend_cap_user_can_change_or_turn_off(idle, fake_llm, monkeypatch):
    """按量计费的云端 key：所有后台一天合计到默认上限就不开新的一圈（不停、不改下次时间）；他调高或关掉马上接着做；「立即跑一圈」不受限。
    用量按 pam.bg_paid 记的后台付费用量算（T-066）。"""
    app = idle
    import pam.tasking.loops as L
    real = L.lpol
    monkeypatch.setattr(L, "lpol", lambda k, d: 500 if k == "cloud_daily_tokens" else real(k, d))
    monkeypatch.setattr(app.loops, "billing", lambda: "cloud")
    gid = start(app, every="interval@1m")
    t = now()
    assert app.loops.view(goal_row(app, gid))["held"] is None and app.loops.spend()["bg_paid"]["held"] == "off"
    app.bg_paid.set(on=True)
    fake_llm.push(tool_call("goal.loop_save", progress="查了一次", next="再查", cursor={"i": 1}), "查过了。")
    assert await spin(app, at=t) == 1
    app.bg_paid.record("src_paid", "paid", "deepseek-chat", {"prompt_tokens": 500, "completion_tokens": 100}, bg=True)  # 这一圈用了 600 token
    assert app.loops.view(goal_row(app, gid))["held"] == "spend"
    sp = app.loops.spend()
    assert {k: sp[k] for k in ("billing", "cloud_daily_tokens", "cloud_default", "tokens_today")} == {"billing": "cloud", "cloud_daily_tokens": 500, "cloud_default": 500, "tokens_today": 600}
    assert sp["bg_paid"]["on"] and sp["bg_paid"]["held"] == "cap"
    nxt = goal_row(app, gid)["loop_next_at"]
    assert await spin(app, at=t + 200) == 0
    g = goal_row(app, gid)
    assert g["loop"] == "active" and g["loop_next_at"] == nxt  # 没停，下次时间不动
    app.loops.run_now(gid)  # 界面「立即跑一圈」不受限
    fake_llm.push(tool_call("goal.loop_save", progress="手动又查了一次", next="再查", cursor={"i": 2}), "查过了。")
    assert await spin(app, at=t + 210) == 1
    assert app.loops.set_cloud_cap(5000) == 5000 and app.loops.view(goal_row(app, gid))["held"] is None
    assert app.loops.set_cloud_cap(0) == 0 and app.loops.spend()["cloud_daily_tokens"] == 0  # 关掉 = 不限
    app.bg_paid.record("src_paid", "paid", "deepseek-chat", {"prompt_tokens": 900000000}, bg=True)
    assert app.loops.view(goal_row(app, gid))["held"] is None
    fake_llm.push(tool_call("goal.loop_save", progress="又查了一次", next="再查", cursor={"i": 3}), "查过了。")
    assert await spin(app, at=t + 400) == 1
    assert app.loops.set_cloud_cap(None) == 500  # 回到默认
    with pytest.raises(ValueError):
        app.loops.set_cloud_cap(-1)


async def test_tells_have_no_gap_same_news_once_and_budget_holds_the_extras(idle, monkeypatch):
    """给用户的消息没有两条之间的间隔（G-02）：一字不差的不再说；量走软预算（用户 Q12）：安静时段 / 超额的进展先存着、放开后合成一条发，不丢；收尾 / 出事的放行。
    上一条是什么时候、说了什么放进每圈的输入。"""
    app = idle
    import pam.initiative.proactive_settings as ps
    quiet = {"on": False}
    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: quiet["on"])
    ps.update(app, {"budget": "many"})
    gid = start(app, every="interval@1h")
    g = goal_row(app, gid)
    t = now()
    sent = lambda: [r["content"] for r in app.db.all("SELECT content FROM messages WHERE meta LIKE '%goal_loop%' ORDER BY created_at, rowid")]  # noqa: E731
    line = lambda: app.loops._round_text(g, Round(app.loops, gid, "r_x", "schedule"))  # noqa: E731
    assert "上一条发给他的消息（要不要再发一条，对着它定）：（还没发过）" in line()
    assert app.loops._deliver(g, "发现一：A 店周五打折", t)
    assert app.loops._deliver(g, "发现一：A 店周五打折", t + 5) is False  # 同一件事只说一次
    assert app.loops._deliver(g, "发现二：B 店到货了", t + 60)  # 一分钟后又一条：照发，不按时间压
    assert sent() == ["发现一：A 店周五打折", "发现二：B 店到货了"]
    assert "：发现二：B 店到货了" in line() and "还没发出去" not in line()
    quiet["on"] = True
    assert app.loops._deliver(g, "发现三：C 店关门了", t + 120) and app.loops._deliver(g, "发现四：D 店搬走了", t + 180)
    assert sent() == ["发现一：A 店周五打折", "发现二：B 店到货了"]  # 安静时段：进展先存着，不进对话
    assert len(json.loads(app.db.kv_get(HELD_KV))) == 2
    assert app.loops._deliver(g, "发现五：E 店换地址了", t + 190, state="done") and sent()[-1] == "发现五：E 店换地址了"  # 收尾的放行
    app.loops._flush_tells(t + 200)
    assert len(json.loads(app.db.kv_get(HELD_KV))) == 2  # 还在安静时段：接着存
    quiet["on"] = False
    app.loops._flush_tells(t + 300)
    assert app.db.kv_get(HELD_KV) in (None, "[]") and sent()[-1] == "发现三：C 店关门了\n\n发现四：D 店搬走了"  # 时段结束合成一条发出，不丢
    ps.update(app, {"budget": "few"})
    n0 = len(sent())
    posted = [app.loops._deliver(g, f"新发现 {i}", t + 701 + i) for i in range(6)]
    assert all(posted) and len(sent()) < n0 + 6 and len(json.loads(app.db.kv_get(HELD_KV))) >= 1  # 「少」档：超出的存着，不丢


async def test_system_preset_goal_runs_segments(idle, fake_llm):
    app = idle
    calls = []

    async def read_batch(app_, rnd):
        cur = rnd.state.get("cursor") or {}
        n = int(cur.get("n") or 0)
        calls.append((n, rnd.woke_by))
        if n >= 4:
            rnd.wake("new_data")
            return ""  # 读完了：没事可做
        assert await rnd.pause_point()
        rnd.save(progress=f"读到第 {n + 2} 张，共 4 张", next="接着读", cursor={"n": n + 2})
        rnd.tokens += 100
        rnd.wake("now")
        return f"读了 2 张（到第 {n + 2} 张）"

    app.loops.register_segment("portrait", "images", read_batch, sources=["android.photos"])
    app.loops.ensure_presets()
    app.loops.ensure_presets()  # 幂等
    sysgoals = app.goals.list("active", source="system")
    assert len(sysgoals) == 1 and sysgoals[0]["preset"] == "portrait" and sysgoals[0]["thread_session_id"] is None
    gid = sysgoals[0]["goal_id"]
    assert app.goals.list("active") == [] and app.goals.list("active", source="user_goal") == []  # 不混进用户的目标
    with pytest.raises(ValueError):
        app.goals.delete(gid)
    t = now() + 61
    assert await spin(app, at=t) == 1 and await spin(app, at=t + 10) == 1 and await spin(app, at=t + 20) == 1  # 说了马上接着做：闲着就接着，程序不另设间隔
    assert [c[0] for c in calls] == [0, 2, 4]
    runs = app.loops.runs(gid)
    assert [(r["status"], r["reason_code"] or "") for r in runs] == [("succeeded", "quiet"), ("succeeded", ""), ("succeeded", "")] and runs[1]["tokens"] == 100
    assert app.loops.segment_state("portrait", "images")["cursor"] == {"n": 4}
    g = goal_row(app, gid)
    assert g["loop_next_at"] is None and app.loops.view(g)["on_new"] == ["android.photos"]
    assert await spin(app, at=t + 86400) == 0  # 读完了，没有新图不空跑
    app.bus.emit("ingest.updated", {"source": "android.photos.screenshots", "added": 2, "change": "sync"})
    await asyncio.sleep(0)
    assert await spin(app) == 1 and calls[-1][1].startswith("new_data:android.photos")
    assert not [m for m in app.session_store.history("main") if m["role"] == "assistant"]  # 系统预设目标不往对话里发
    assert app.loops.view(g)["tokens_total"] == 200


async def test_scheduler_drives_loops_and_tasks_untouched(idle, fake_llm):
    app = idle
    job = app.tasks.create("每日 AI 简报", "搜今天的 AI 新闻，写三条", "daily@09:00")
    gid = start(app)
    fake_llm.push(tool_call("goal.loop_save", progress="查了", next="再查"), "查了。")
    sched = mk(app, Scheduler)
    await sched.tick()
    while ts := [t for t in app.loops.running if not t.done()]:  # 只等还没结束的：刚结束还没拿掉的再 gather 会当场返回、原地空转
        await asyncio.gather(*ts)
    assert app.loops.runs(gid)[0]["status"] == "succeeded"
    assert [t["job_id"] for t in app.tasks.list()] == [job["job_id"]] and app.tasks.runs(job["job_id"]) == []  # 定时任务没被动过
    assert app.db.one("SELECT COUNT(*) AS n FROM sessions WHERE kind='task' AND parent_id=?", (gid,))["n"] == 1
    assert app.tasks.purge_orphan_sessions() == 0  # loop 的会话不被当成孤儿回收
    app.goals.delete(gid)
    assert app.loops.runs(gid) == [] and app.tasks.purge_orphan_sessions() == 1


async def test_cron_worker_does_not_see_loop_actions(app, fake_llm):
    g = app.goals.create("学西班牙语")
    job = app.tasks.create("每周小测", "出五道题", "weekly@mon-09:00", goal_id=g["goal_id"])
    fake_llm.push("这周的五道题：……")
    await run_task(app, job['job_id'])
    names = schema_names(fake_llm.calls[-1]["tools"])
    assert "goal.update" in names and not {n for n in names if n.startswith("goal.loop_")}


async def test_loop_rpc_and_background_overview(client, app, fake_llm, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])

    async def call(m, p=None):
        r = await w.req(m, p, timeout=10)
        assert r["ok"], (m, r.get("error"))
        return r["result"]

    g = app.goals.create("盯快递到签收", "猫抓板那单")
    gid = g["goal_id"]
    assert (await call("goals.get", {"goal_id": gid}))["goals"][0]["loop"] is None
    d = (await call("goals.loop.update", {"goal_id": gid, "op": "start", "done_when": "物流显示已签收", "every": "interval@2h"}))["goals"][0]
    assert d["loop"]["status"] == "active" and d["loop"]["done_when"] == "物流显示已签收" and d["loop"]["every"] == "interval@2h" and d["preset"] is None
    assert d["loop"]["next_run_at"] > 1e12 and d["loop"]["rounds"] == 0  # 毫秒

    fake_llm.push(tool_call("goal.loop_save", progress="在广州分拨中心", next="晚点再查"), "查了一次。")
    await spin(app)
    d = (await call("goals.list"))["goals"][0]
    assert d["goal_id"] == gid and d["loop"]["progress"] == "在广州分拨中心" and d["loop"]["rounds"] == 1 and d["loop"]["last_run"]["status"] == "succeeded"
    runs = (await call("goals.loop.runs", {"goal_id": gid}))["runs"]
    assert [r["trigger"] for r in runs] == ["start"] and runs[0]["note"] and runs[0]["finished_at"] > 1e12

    d = (await call("goals.loop.update", {"goal_id": gid, "op": "pause"}))["goals"][0]
    assert d["loop"]["status"] == "paused" and d["loop"]["reason"] == "user" and d["loop"]["next_run_at"] is None
    assert (await w.req("goals.loop.update", {"goal_id": gid, "op": "run"}))["error"]["code"] == "bad_request"  # 暂停着不能跑
    d = (await call("goals.loop.update", {"goal_id": gid, "op": "resume"}))["goals"][0]
    assert d["loop"]["status"] == "active"
    d = (await call("goals.loop.update", {"goal_id": gid, "op": "stop"}))["goals"][0]
    assert d["loop"]["status"] == "finished" and d["status"] == "active"  # 停的是 loop，目标还在
    assert (await w.req("goals.loop.update", {"goal_id": gid, "op": "炸"}))["error"]["code"] == "bad_request"
    assert (await w.req("goals.loop.update", {"goal_id": "goal_nope", "op": "pause"}))["error"]["code"] == "not_found"

    # 系统预设目标：单独取，不混在用户目标里；不能删
    app.loops.ensure_presets()
    assert (await call("goals.list", {"source": "system"}))["goals"] == [] and app.db.one("SELECT 1 AS x FROM goals WHERE source='system'") is None  # 工作段没装上：不建、不列

    async def seg(app_, rnd):
        return ""

    app.loops.register_segment("portrait", "images", seg, sources=["android.photos"])
    app.loops.ensure_presets()
    assert all(x["source"] != "system" for x in (await call("goals.list"))["goals"])
    sysg = (await call("goals.list", {"source": "system"}))["goals"]
    assert [x["preset"] for x in sysg] == ["portrait"] and sysg[0]["session_id"] is None and sysg[0]["loop"]["status"] == "active"
    assert (await w.req("goals.delete", {"goal_id": sysg[0]["goal_id"]}))["error"]["code"] == "bad_request"
    assert (await w.req("goals.update", {"goal_id": sysg[0]["goal_id"], "status": "completed"}))["error"]["code"] == "bad_request"
    app.loops.segments.clear()  # 这一版没带这段功能（降级、模块没装）：留着的行不列、不跑
    assert (await call("goals.list", {"source": "system"}))["goals"] == [] and app.loops.due(now() + 9e9) == [] and app.loops.recover() == 0
    app.loops.register_segment("portrait", "images", seg, sources=["android.photos"])

    # 后台总览与总暂停
    app.tasks.ensure_builtin()
    assert [x["goal_id"] for x in (await call("background.status"))["loops"]] == [sysg[0]["goal_id"]]  # 停掉的不列
    await call("goals.loop.update", {"goal_id": gid, "op": "start", "done_when": "物流显示已签收", "first": "2h"})
    st = await call("background.status")
    assert st["paused"] is False and st["capacity"] == 2 and st["running"] == []  # W2-T3：runs.background = M（测试默认后端 M=2）
    assert {x["goal_id"] for x in st["loops"]} == {gid, sysg[0]["goal_id"]} and [x["system"] for x in st["loops"] if x["goal_id"] == gid] == [False]
    assert st["jobs"] and all(j["kind"] not in ("agent", "heartbeat") for j in st["jobs"]) and {"job_id", "name", "next_run_at", "enabled", "running"} <= set(st["jobs"][0])
    assert (await call("background.pause", {"paused": True})) == {"paused": True} and (await call("background.status"))["paused"] is True
    assert (await w.req("background.pause", {"paused": "yes"}))["error"]["code"] == "bad_request"
    assert (await call("background.pause", {"paused": False})) == {"paused": False}
    b = (await call("background.status"))["budget"]  # 云端 key 的每日上限：可改、可关（0）、null 回到默认
    assert b["billing"] == "own" and b["cloud_daily_tokens"] == b["cloud_default"] > 0
    assert (await call("background.budget", {"cloud_daily_tokens": 0}))["budget"]["cloud_daily_tokens"] == 0
    assert (await call("background.budget", {"cloud_daily_tokens": None}))["budget"]["cloud_daily_tokens"] == b["cloud_default"]
    assert (await w.req("background.budget", {"cloud_daily_tokens": -5}))["error"]["code"] == "bad_request"
    assert (await w.req("background.budget", {}))["error"]["code"] == "bad_request"


async def test_global_pause_and_foreground_gate_builtin_jobs_not_user_tasks(app, fake_llm, monkeypatch):
    """总暂停：内置后台作业不认领，用户建的定时任务照常；恢复后内置作业照常认领。内置作业到点时前台在忙先等、过了上限照跑。"""
    app.tasks.ensure_builtin()
    user = app.tasks.create("每天搜集", "搜集 AI 新闻", "daily@09:00")
    builtin = app.db.one("SELECT job_id, kind FROM tasks WHERE kind NOT IN ('agent','heartbeat') ORDER BY kind LIMIT 1")
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=?, enabled=1 WHERE job_id IN (?,?)", (now() - 5, user["job_id"], builtin["job_id"]))
        c.execute("UPDATE tasks SET enabled=0 WHERE job_id NOT IN (?,?)", (user["job_id"], builtin["job_id"]))
    monkeypatch.setattr(app.modules, "enabled", lambda *a, **k: True)
    sch = mk(app, Scheduler)
    assert sch.yields(app.tasks.get(builtin["job_id"])) and not sch.yields(app.tasks.get(user["job_id"]))
    app.background.set_paused(True)
    got = sch.claim()
    assert [app.db.one("SELECT job_id FROM task_runs WHERE run_id=?", (rid,))["job_id"] for rid in got] == [user["job_id"]]
    app.background.set_paused(False)
    assert [app.db.one("SELECT job_id FROM task_runs WHERE run_id=?", (rid,))["job_id"] for rid in sch.claim()] == [builtin["job_id"]]

    waited = []

    async def fake_wait(*a, **k):
        waited.append(1)
        return True

    async def fake_exec(*args):
        return "ok", None

    monkeypatch.setattr(app.background, "wait_clear", fake_wait)
    monkeypatch.setattr(app.tasks, "_execute", fake_exec)
    user_run = got[0]
    await sch._run(user_run)
    assert waited == []
    builtin_run = app.db.one("SELECT run_id FROM task_runs WHERE job_id=? AND status='queued'", (builtin["job_id"],))["run_id"]
    await sch._run(builtin_run)
    assert waited == [1]


async def test_one_gate_for_proactive_work_summarize_and_memory(app, monkeypatch):
    """主动产出、观察摘要、记忆整理看的是同一个前台判断；主动产出和 loop 共用并发位。"""
    from pam.initiative import proactive_work as pw

    front = {"on": False}
    monkeypatch.setattr(app.background, "user_busy", lambda: front["on"])
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    assert not app.proactive_work.foreground() and not app.ingest_summarizer.user_busy() and not app.memory._foreground_busy()
    front["on"] = True
    assert app.proactive_work.foreground() and app.ingest_summarizer.user_busy() and app.memory._foreground_busy()
    front["on"] = False
    monkeypatch.setattr(pw.ProactiveWork, "enabled", lambda self: True)
    app.background.set_paused(True)
    assert app.proactive_work.blocked() == "后台已全部暂停"
    app.background.set_paused(False)
    assert app.background.free() == 2  # W2-T3：runs.background 按模型容量派生（测试默认后端 M=2）
    app.background.enter("loop", "goal_x", "盯快递")
    assert app.background.free() == 1 and app.background.overview()["running"][0]["kind"] == "loop"
    app.background.leave("goal_x")
    assert app.background.free() == 2


async def test_chat_updates_running_loop_and_stops_it(idle, fake_llm):
    """对话里对已经开着的 loop：再 loop_start = 改设置并马上接着做（没写的沿用），loop_stop = 停掉；目标还在。"""
    app = idle
    gid = start(app, every="interval@2h", first="2h")
    assert goal_row(app, gid)["loop_next_at"] > now() + 3600
    fake_llm.push(tool_call("goal.loop_start", goal_id=gid, first="now"), "好，我这就接着查。")
    r = await app.agent.run_turn("单号是 SF123，你现在就查一下", session_id="main")
    out = json.loads(r["tool_calls"][0]["content"])
    assert "error" not in out and "不要再调" in out["note"]
    cfg = app.loops.cfg(goal_row(app, gid))
    assert cfg["done_when"] == "物流显示已签收" and cfg["every"] == "interval@2h" and goal_row(app, gid)["loop_next_at"] <= now()
    fake_llm.push(tool_call("goal.loop_stop", goal_id=gid), "好，不跟了。")
    await app.agent.run_turn("这单不用跟了", session_id="main")
    g = goal_row(app, gid)
    assert g["loop"] == "finished" and g["status"] == "active" and await spin(app, at=now() + 86400) == 0
    fake_llm.push(tool_call("goal.loop_start", title="新的一件事"), "要先说清什么算做完。")
    r = await app.agent.run_turn("帮我跟一件事", session_id="main")
    assert "done_when" in json.loads(r["tool_calls"][0]["content"])["error"]  # 新开的必须写结束条件或 forever


async def test_portrait_preset_reads_queued_images_and_waits_for_new(idle, fake_llm, monkeypatch):
    """「持续完善用户画像」的读图段：积压的图闲时一批一批接着读（不等摘要的去抖），各来源读到哪记在目标的工作状态里，读完了等新图。"""
    from test_ingest_images import put

    app = idle
    for i in range(5):
        put(app, f"s{i}.jpg", f"订单详情 第 {i} 张", at=now() - 100 + i)
    reads = []

    async def run_now():  # 摘要一次读两张（真实的一批是 summarize.image_batch）
        ids = [r["id"] for r in app.db.all("SELECT id FROM observations WHERE summarized_at IS NULL ORDER BY observed_at DESC LIMIT 2")]
        reads.append(len(ids))
        with app.db.write() as c:
            c.executemany("UPDATE observations SET summarized_at=? WHERE id=?", [(now(), i) for i in ids])
        return {}

    monkeypatch.setattr(app.ingest_summarizer, "run_now", run_now)
    from pam.mem.portrait_loop import install

    install(app)
    assert "review" in app.loops.segments["portrait"]  # 复核装上了就是第二段；这里只看读图
    app.loops.segments["portrait"].pop("review")
    app.loops.ensure_presets()
    g = app.goals.list("active", source="system")[0]
    gid = g["goal_id"]
    assert g["preset"] == "portrait" and "android.screenshots" in app.loops.view(goal_row(app, gid))["on_new"]
    t = now() + 61
    for k in range(4):
        await spin(app, at=t + 10 * k)
    assert reads == [2, 2, 1]  # 读完就不再调
    st = app.loops.segment_state("portrait", "images")
    assert st["cursor"]["sources"]["android.screenshots"] == {"got": 5, "read": 5, "skipped": 0, "pending": 0}
    assert "读了 5 张" in st["progress"] and goal_row(app, gid)["loop"] == "active"
    assert [r["status"] for r in app.loops.runs(gid)] == ["succeeded"] * 3  # 读完就停在等新图，不空跑
    assert goal_row(app, gid)["loop_next_at"] is None and app.loops.view(goal_row(app, gid))["waiting_for"] == "new_data"
    put(app, "s9.jpg", "新的一张")  # 新图传上来：约定时间内醒、接着读
    await asyncio.sleep(0)
    assert await spin(app) == 1 and reads[-1] == 1
    assert app.loops.runs(gid)[0]["trigger"] == "wake"


async def test_preset_segment_replaces_builtin_job(idle):
    app = idle
    app.tasks.ensure_builtin()
    assert app.db.one("SELECT enabled FROM tasks WHERE job_id='heartbeat-memory-review'")["enabled"] == 1

    async def review(app_, rnd):
        return ""

    app.loops.register_segment("portrait", "review", review, replaces=["heartbeat-memory-review"])
    app.loops.ensure_presets()
    assert app.db.one("SELECT enabled FROM tasks WHERE job_id='heartbeat-memory-review'")["enabled"] == 0  # 同一件事不两边各跑一遍


async def test_image_batch_not_held_by_summarize_debounce(idle, monkeypatch):
    """摘要的去抖是为了等一批文字到齐；图一张一次调用，loop 叫它读时不用等。文字照旧等。"""
    from pam.ingest import images
    from pam.ingest.summarize import Deferred
    from test_ingest_images import put

    app = idle
    summ = app.ingest_summarizer
    summ.first_pending = summ.last_update = now()  # 刚来了新东西：去抖中
    assert not summ.ready()
    put(app, "d1.jpg", "订单详情")
    obs = app.db.all("SELECT * FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE kind='image'")
    for o in obs:
        o["entities"] = json.loads(o["entities"] or "[]")

    async def read(s, wf, g, tz, scope):
        return []

    monkeypatch.setattr(images, "read", read)
    assert await summ.summarize(app, obs) == []
    with pytest.raises(Deferred):
        await summ.summarize(app, [{**obs[0], "kind": "notification", "text": "一条通知"}])
