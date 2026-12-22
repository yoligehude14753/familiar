# 首屏「正在为你做的事」（first_screen.doing，home.first_screen 的 doing 字段）：主聊天还空着时后台就开始写今天的第一期动态。
# 写的时候报 working，写好报 done + 前几条标题；没有能用的模型 / 动态模块关着不显示；已有一期就不再开写；失败后不反复重试。
# 默认值（T-109，用户 11-12 12:09）：动态默认开，陪伴与成长默认关；关系阶段不再算（R-01），旧版留在 STATE 里的阶段键夜间清掉。
import asyncio

from conftest import finish, step_of
from pam.entry.rpc import Rpc


def responder(messages, role, tools):
    st = step_of(messages)
    if st == "feed/plan":
        return finish(beats=[{"beat": "AI", "query": "AI agent 新进展 本周"}])
    if st == "feed/write_edition":
        cid = next(t.split("]")[0][1:] for t in messages[0]["content"].split("\n") if t.startswith("[c"))
        return finish(title="今天", units=[{"beat": "AI", "kicker": "AI", "title": "主动提醒上线", "body_md": "个人助理 agent 发布了主动提醒功能。", "source_ids": [cid],
                                            "why_did_i_see_this": "你关注个人助理", "verify_hint": "无", "stake_type": "work", "act_by": "", "category": "ai"}])
    if st == "feed/judge":
        return finish(reviews=[{"index": 0, "grounded": True, "fresh": True, "verdict": "keep", "fix": ""}])
    return "好的。"


def rpc(app):
    tasks = []
    return Rpc(app, lambda c: tasks.append(asyncio.ensure_future(c))), tasks


def usable(monkeypatch, app, ok: bool) -> None:
    monkeypatch.setattr(app.model_sources, "view", lambda refresh=False: {"sources": [{"kind": "platform", "enabled": True, "providers": ["p"], "reachable": True}] if ok else []})


async def test_first_open_starts_feed_and_reports_working_then_done(app, fake_llm, monkeypatch):
    fake_llm.responder = responder
    usable(monkeypatch, app, True)
    r, tasks = rpc(app)
    out = await r.call("home.first_screen", {})
    assert out["doing"] == {"kind": "feed", "state": "working", "units": []} and len(tasks) == 1
    again = await r.call("home.first_screen", {})           # 写的时候再拉：还是 working，不会开第二期
    assert again["doing"]["state"] == "working" and len(tasks) == 1
    await asyncio.gather(*tasks)
    done = (await r.call("home.first_screen", {}))["doing"]
    assert done["state"] == "done" and done["kind"] == "feed" and done["edition_id"]
    assert [u["title"] for u in done["units"]] == ["主动提醒上线"] and done["units"][0]["unit_id"]
    assert len(tasks) == 1 and app.db.one("SELECT COUNT(*) AS n FROM editions")["n"] == 1


async def test_no_usable_model_or_feed_off_shows_nothing_and_starts_nothing(app, fake_llm, monkeypatch):
    fake_llm.responder = responder
    usable(monkeypatch, app, False)
    r, tasks = rpc(app)
    assert (await r.call("home.first_screen", {}))["doing"] is None and not tasks
    usable(monkeypatch, app, True)
    app.modules.set("feed", False)
    assert (await r.call("home.first_screen", {}))["doing"] is None and not tasks
    assert app.db.one("SELECT COUNT(*) AS n FROM workflow_runs WHERE workflow='feed'")["n"] == 0


async def test_failed_first_issue_does_not_retry_on_every_open(app, fake_llm, monkeypatch):
    fake_llm.responder = lambda m, role, t: (_ for _ in ()).throw(RuntimeError("upstream down"))
    usable(monkeypatch, app, True)
    r, tasks = rpc(app)
    assert (await r.call("home.first_screen", {}))["doing"]["state"] == "working"
    await asyncio.gather(*tasks)
    assert (await r.call("home.first_screen", {}))["doing"] is None   # 10 分钟内不再自动重试，卡片收起
    assert app.db.one("SELECT COUNT(*) AS n FROM workflow_runs WHERE workflow='feed'")["n"] == 1


async def test_failure_cleanup_leaves_other_apps_workflows_alone(app, fake_llm, monkeypatch):
    """进程级 ACTIVE 表里留着别的 app 的 feed 管线（上一个用例没收尾、库已关）：这次失败的收尾只收自己 app 的，不被那条的写库错误带断（整批并发下偶发的根因）。"""
    import sqlite3
    from types import SimpleNamespace
    from pam.jobs import pipeline

    class Closed:
        def write(self):
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")

    stale = pipeline.Workflow(app, "feed", "auto")
    stale.app = SimpleNamespace(db=Closed(), bus=app.bus)  # 模拟：属于已关闭的另一个 app
    stale.progress = None
    try:
        fake_llm.responder = lambda m, role, t: (_ for _ in ()).throw(RuntimeError("upstream down"))
        usable(monkeypatch, app, True)
        r, tasks = rpc(app)
        assert (await r.call("home.first_screen", {}))["doing"]["state"] == "working"
        await asyncio.gather(*tasks)
        assert (await r.call("home.first_screen", {}))["doing"] is None
        assert stale.run_id in pipeline.ACTIVE            # 别人的没碰
        assert app.db.one("SELECT status FROM workflow_runs WHERE workflow='feed' AND run_id!=?", (stale.run_id,))["status"] == "failed"
    finally:
        pipeline.ACTIVE.pop(stale.run_id, None)


async def test_done_lists_at_most_three_titles(app, fake_llm, monkeypatch):
    def many(messages, role, tools):
        if step_of(messages) == "feed/write_edition":
            cid = next(t.split("]")[0][1:] for t in messages[0]["content"].split("\n") if t.startswith("[c"))
            return finish(title="今天", units=[{"beat": "AI", "kicker": "AI", "title": f"第 {i} 条", "body_md": f"内容 {i}。", "source_ids": [cid], "why_did_i_see_this": "x",
                                                "verify_hint": "无", "stake_type": "work", "act_by": "", "category": "ai"} for i in range(1, 6)])
        if step_of(messages) == "feed/judge":
            return finish(reviews=[{"index": i, "grounded": True, "fresh": True, "verdict": "keep", "fix": ""} for i in range(5)])
        return responder(messages, role, tools)
    fake_llm.responder = many
    await app.feed.generate()
    r, tasks = rpc(app)
    done = (await r.call("home.first_screen", {}))["doing"]
    assert done["state"] == "done" and 1 <= len(done["units"]) <= 3 and not tasks


def test_feed_default_on_companion_default_off(app):
    specs = app.modules.specs
    assert specs["feed"].default is True and specs["companion"].default is False
    assert app.modules.enabled("feed") and not app.modules.enabled("companion")
