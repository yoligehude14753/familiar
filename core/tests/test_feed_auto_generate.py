# 动态不用点「生成一期」：feed.list 发现 24 h 内没有一期就后台自动写；同一时间只写一期（自动/手动/定时共用）；失败后 10 分钟内不反复重试
import asyncio

from conftest import finish, step_of
from pam.entry.rpc import Rpc


def responder(calls: dict, delay: float = 0.0):
    async def slow(messages):
        if delay:
            await asyncio.sleep(delay)

    def r(messages, role, tools):
        st = step_of(messages)
        calls[st] = calls.get(st, 0) + 1
        sysmsg = messages[0]["content"]
        if st == "feed/plan":
            return finish(beats=[{"beat": "AI", "query": "AI agent 新进展 本周"}])
        if st == "feed/write_edition":
            cid = next(t.split("]")[0][1:] for t in sysmsg.split("\n") if t.startswith("[c"))
            return finish(title="今天", units=[{"beat": "AI", "kicker": "AI", "title": "主动提醒上线", "body_md": "个人助理 agent 发布了主动提醒功能。", "source_ids": [cid],
                                                "why_did_i_see_this": "你关注个人助理", "verify_hint": "无", "stake_type": "work", "act_by": "", "category": "ai"}])
        if st == "feed/judge":
            return finish(reviews=[{"index": 0, "grounded": True, "fresh": True, "verdict": "keep", "fix": ""}])
        return "好的。"
    return r, slow


def rpc(app):
    tasks = []
    return Rpc(app, lambda c: tasks.append(asyncio.ensure_future(c))), tasks


async def tick(app, tasks):
    await app.feed.beat(lambda c: tasks.append(asyncio.ensure_future(c)), app.modules.enabled, app.model_sources.has_model)


async def test_feed_list_auto_starts_when_empty(app, fake_llm):
    calls = {}
    fake_llm.responder, fake_llm.hook = responder(calls)
    r, tasks = rpc(app)
    assert (await r.call("feed.list", {}, None))["generating"] is False and not tasks  # 读接口不开写
    await tick(app, tasks)
    out = await r.call("feed.list", {}, None)
    assert out["generating"] is True and out["editions"] == []
    await asyncio.gather(*tasks)
    out2 = await r.call("feed.list", {}, None)
    assert out2["generating"] is False and out2["editions"][0]["units"][0]["title"] == "主动提醒上线"
    assert app.db.one("SELECT trigger FROM workflow_runs WHERE workflow='feed'")["trigger"] == "auto"


async def test_only_one_issue_at_a_time(app, fake_llm):
    calls = {}
    fake_llm.responder, fake_llm.hook = responder(calls, delay=0.05)
    r, tasks = rpc(app)
    await tick(app, tasks)                                    # 自动开写
    manual = asyncio.ensure_future(r.call("feed.regenerate", {}, None))  # 同时用户点 ↻
    again = await r.call("feed.list", {}, None)
    assert again["generating"] is True
    res = await manual
    await asyncio.gather(*tasks)
    assert calls.get("feed/write_edition") == 1       # 只写了一期
    assert res["edition_id"] == app.db.one("SELECT edition_id FROM editions")["edition_id"]


async def test_failed_auto_does_not_retry_storm(app, fake_llm):
    fake_llm.responder = lambda m, role, t: (_ for _ in ()).throw(RuntimeError("upstream down"))
    r, tasks = rpc(app)
    await tick(app, tasks)
    assert (await r.call("feed.list", {}, None))["generating"] is True
    await asyncio.gather(*tasks)
    await tick(app, tasks)
    assert (await r.call("feed.list", {}, None))["generating"] is False   # 10 分钟内不再自动重试
    assert app.db.one("SELECT COUNT(*) AS n FROM workflow_runs WHERE workflow='feed'")["n"] == 1


async def test_fresh_issue_no_auto(app, fake_llm):
    calls = {}
    fake_llm.responder, fake_llm.hook = responder(calls)
    await app.feed.generate()
    r, tasks = rpc(app)
    assert (await r.call("feed.list", {}, None))["generating"] is False and not tasks
