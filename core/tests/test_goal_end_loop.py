# 目标结束和持续推进的寿命（T-072 / T-073 / T-074）：目标完成或放弃时挂着的持续推进、定时任务、子目标一起结束并列出来，重新打开不自动续；
# 「一直做」的 loop 没有自带的寿命（G-04：开了多久、他最近一次提到它交给每一圈判断），他定的截止时间到了停下后能重开；恢复只对停下的有效、能开几个不设上限（G-03）；目标页修改只改传了的项。
# 不依赖真实钟点：开始时间按 loop_cfg.started_at 往回挪，tick 的 at 用同一个 now()。
import asyncio
import json
from datetime import datetime

import pytest

from conftest import tool_call
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）
from pam.store.db import dumps, now
from pam.tasking.tasks import DONE


@pytest.fixture(autouse=True)
def no_presets(app):
    app.loops.segments.clear()
    with app.db.write() as c:
        c.execute("DELETE FROM goals WHERE source='system'")
    return app


@pytest.fixture
def idle(app, monkeypatch):
    import pam.initiative.proactive_settings as ps
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: False)
    return app


async def spin(app, at=None) -> int:
    n = await app.loops.tick(at)
    while ts := [t for t in app.loops.running if not t.done()]:  # 只等还没结束的：刚结束还没拿掉的再 gather 会当场返回、原地空转
        await asyncio.gather(*ts, return_exceptions=True)
    return n


def round_input(fake_llm) -> str:
    """最近一次模型调用里这一圈的输入。"""
    for c in reversed(fake_llm.calls):
        users = [m for m in c["messages"] if m["role"] == "user" and "[目标推进]" in str(m["content"])]
        if users:
            return str(users[-1]["content"])
    return ""


def row(app, gid):
    return app.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,))


def age(app, gid, days):
    """把这个 loop 的开始时间往回挪 days 天。"""
    g = row(app, gid)
    cfg = {**json.loads(g["loop_cfg"]), "started_at": now() - days * 86400}
    with app.db.write() as c:
        c.execute("UPDATE goals SET loop_cfg=? WHERE goal_id=?", (dumps(cfg), gid))


def bind_task(app, gid, title):
    return app.tasks.create(title, "看一眼", "daily@09:00", goal_id=gid)["job_id"]


async def test_complete_goal_ends_loop_tasks_and_sub_goals_and_reopen_does_not_resume(idle):
    app = idle
    p = app.goals.create("搬家", "月底前")
    kid = app.goals.create("找房", parent_id=p["goal_id"])
    done_kid = app.goals.create("列预算", parent_id=p["goal_id"])
    app.goals.update(done_kid["goal_id"], status="completed")
    app.loops.start(p["goal_id"], done_when="签好合同")
    app.loops.start(kid["goal_id"], done_when="看完三套")
    job = bind_task(app, p["goal_id"], "每天看房源")
    kid_job = bind_task(app, kid["goal_id"], "问中介")

    g = app.goals.update(p["goal_id"], status="completed")
    ended = g["ended"]
    assert ended["loop"] is True and {t["title"] for t in ended["tasks"]} == {"每天看房源", "问中介"}
    assert [s["title"] for s in ended["sub_goals"]] == ["找房"]  # 已完成的子目标不再列
    assert row(app, p["goal_id"])["loop"] == "finished" and row(app, p["goal_id"])["loop_reason"] == "goal_done"
    assert row(app, kid["goal_id"])["status"] == "completed" and row(app, kid["goal_id"])["loop"] == "finished"
    for j in (job, kid_job):
        t = app.db.one("SELECT enabled, finished_reason FROM tasks WHERE job_id=?", (j,))
        assert t["enabled"] == DONE and t["finished_reason"] == "goal_done"
    assert app.loops.list() == []

    # 重新打开：不自动续，loop 还是结束；恢复走不通，要重新开始
    g = app.goals.update(p["goal_id"], status="active")
    assert "ended" not in g and row(app, p["goal_id"])["loop"] == "finished"
    with pytest.raises(ValueError):
        app.loops.resume(p["goal_id"])
    assert await app.loops.tick(now() + 3600) == 0


def test_retire_tracking_ends_its_tasks(app):
    t = app.goals.create("等房东回话", source="assistant_tracking")
    j = bind_task(app, t["goal_id"], "问房东")
    g = app.goals.update(t["goal_id"], status="retired")
    assert [x["job_id"] for x in g["ended"]["tasks"]] == [j]
    assert "ended" not in app.goals.update(app.goals.create("空目标")["goal_id"], status="completed")  # 什么都没挂不列


async def test_chat_status_change_reports_what_ended(idle, fake_llm):
    app = idle
    g = app.goals.create("学吉他")
    app.loops.start(g["goal_id"], done_when="")
    fake_llm.push(tool_call("goal.set_status", goal_id=g["goal_id"], status="completed"), "好，收了。")
    r = await app.agent.run_turn("学吉他这件事算完成了", session_id="main")
    out = json.loads(r["tool_calls"][0]["content"])
    assert out["status"] == "completed" and out["ended"]["loop"] is True


async def test_forever_loop_has_no_built_in_lifetime_and_round_sees_how_long_and_last_mention(idle, fake_llm):
    """G-04：没写截止时间的「一直做」不再开满 30 天停下要他续——开了多久、他最近一次提到它写进每一圈的输入，由那一圈判断；旧端 / 旧卡的「再续」不报错。"""
    app = idle
    g = app.goals.create("每周整理读书笔记")
    gid = g["goal_id"]
    app.loops.start(gid, done_when="", first="7d")
    v = app.loops.view(row(app, gid))
    assert v["expires_at"] is None and v["renew_due"] is False

    age(app, gid, 45)  # 开了 45 天：不提醒、不停
    await app.loops.tick(now())
    assert row(app, gid)["loop"] == "active"
    assert app.db.all("SELECT * FROM proactive_exits WHERE goal_id=? AND kind='loop_renew'", (gid,)) == []
    assert not [m for m in app.session_store.history("main") if m["role"] == "assistant"]
    assert app.loops.renew(gid)["status"] == "active"  # 旧入口：只回当前状态
    assert json.loads(row(app, gid)["loop_cfg"])["started_at"] < now() - 44 * 86400

    # 这一圈的输入里有它哪天开的、他最近一次提到它（没提过就写没有记录）
    fmt = lambda ts: datetime.fromtimestamp(ts, tz=app.tasks.tz).strftime("%Y-%m-%d %H:%M")  # noqa: E731
    fake_llm.push(tool_call("nothing_to_do", reason="这周没有新笔记"))
    app.loops.run_now(gid)
    await spin(app)
    text = round_input(fake_llm)
    assert f"开始于 {fmt(now() - 45 * 86400)[:10]}" in text and "他上次提到它：（没有记录）" in text
    said = now() - 3 * 86400
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,meta,created_at) VALUES('m_said','main','user','每周整理读书笔记这件事先照旧','{}',?)", (said,))
    fake_llm.push(tool_call("nothing_to_do", reason="这周没有新笔记"))
    app.loops.run_now(gid)
    await spin(app)
    assert f"他上次提到它：{fmt(said)}" in round_input(fake_llm)

    # 他定了截止时间的照旧到期停下说一次；停了的「再续」照旧报错，重新开始照常
    app.loops.start(gid, until_at=now() + 7200, first="7d")
    app.loops._swept = 0
    await app.loops.tick(now() + 7300)
    assert row(app, gid)["loop"] == "finished" and row(app, gid)["loop_reason"] == "deadline"
    with pytest.raises(ValueError):
        app.loops.renew(gid)
    app.loops.start(gid, done_when="", first="7d")
    assert row(app, gid)["loop"] == "active" and json.loads(row(app, gid)["loop_cfg"])["started_at"] > now() - 60


async def test_paused_loop_past_deadline_stops_without_waiting_for_its_turn(idle):
    app = idle
    g = app.goals.create("等报价")
    app.loops.start(g["goal_id"], done_when="三家报价到齐", until_at=now() + 3600, first="7d")
    app.loops.pause(g["goal_id"])
    await app.loops.tick(now() + 7200)
    assert row(app, g["goal_id"])["loop"] == "finished" and row(app, g["goal_id"])["loop_reason"] == "deadline"


def test_resume_only_for_stopped_loops_and_no_cap_on_how_many(idle):
    """G-03：他能开几个持续推进不设上限（同时跑几圈由后台并发位和排队管）；恢复只对停下的有效。"""
    app = idle
    a = app.goals.create("一")
    b = app.goals.create("二")
    c = app.goals.create("三")
    app.loops.start(a["goal_id"], done_when="x")
    app.loops.start(b["goal_id"], done_when="x")
    app.loops.pause(a["goal_id"])
    assert app.loops.resume(a["goal_id"])["status"] == "active"
    app.loops.stop(b["goal_id"])
    with pytest.raises(ValueError):
        app.loops.resume(b["goal_id"])  # 已结束的不能恢复
    app.loops.start(c["goal_id"], done_when="x")
    assert app.loops.start(b["goal_id"], done_when="x")["status"] == "active"  # 重新开始照常
    for i in range(8):  # 再开多少个都行
        app.loops.start(app.goals.create(f"第 {i} 件")["goal_id"], done_when="x", first="7d")
    assert len(app.loops.list(system=False)) == 11
    app.goals.update(a["goal_id"], status="completed")
    with pytest.raises(ValueError):
        app.loops.resume(a["goal_id"])  # 目标已结束


async def test_page_edit_keeps_wake_on_new_and_deadline_set_in_chat(client, app, fake_llm):  # noqa: F811
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])

    async def call(m, p=None):
        r = await w.req(m, p, timeout=10)
        assert r["ok"], (m, r.get("error"))
        return r["result"]

    g = app.goals.create("盯快递到签收")
    gid = g["goal_id"]
    until = now() + 5 * 86400
    app.loops.start(gid, done_when="已签收", on_new=["android.sms"], until_at=until, every="interval@2h")
    d = (await call("goals.loop.update", {"goal_id": gid, "op": "start", "done_when": "已签收并拍照", "every": "daily@09:00"}))["goals"][0]["loop"]
    assert d["done_when"] == "已签收并拍照" and d["every"] == "daily@09:00"
    assert "android.sms" in d["on_new"] and abs(d["until_at"] / 1000 - until) < 2
    d = (await call("goals.loop.update", {"goal_id": gid, "op": "start", "every": None}))["goals"][0]["loop"]
    assert d["every"] is None and d["done_when"] == "已签收并拍照"  # 传了 null = 清掉；没传的不动

    # 完成目标：响应里带 ended；重开后「接着推进」= 不带设置再 start，沿用原来的
    r = await call("goals.update", {"goal_id": gid, "status": "completed"})
    assert r["ended"]["loop"] is True and r["goals"][0]["loop"]["reason"] == "goal_done"
    await call("goals.update", {"goal_id": gid, "status": "active"})
    assert (await w.req("goals.loop.update", {"goal_id": gid, "op": "resume"}))["error"]["code"] == "bad_request"
    d = (await call("goals.loop.update", {"goal_id": gid, "op": "start"}))["goals"][0]["loop"]
    assert d["status"] == "active" and d["done_when"] == "已签收并拍照" and "android.sms" in d["on_new"]
    assert (await w.req("goals.loop.update", {"goal_id": gid, "op": "renew"}))["ok"] is True  # 旧端的「再续」：不报错，什么都不改
    assert d["expires_at"] is None

    f = app.goals.create("一直盯着降价")
    app.loops.start(f["goal_id"], done_when="")
    d = (await call("goals.get", {"goal_id": f["goal_id"]}))["goals"][0]["loop"]
    assert d["expires_at"] is None and d["renew_due"] is False  # 旧字段还在，一直是空：没写截止时间的不再有自带的期限
