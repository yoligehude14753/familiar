# 0.3.9.1：同一天两期晚报（15:05 补跑、19:01 定时）出了两张标题一字不差的卡——第二期搜索全失败，退回记忆当材料，模型照着上一期重写了同题。
# 生成端：和给模型看的那份「最近已写过的标题」一模一样的（去空白标点、不分大小写）不再入库，同一期里重复的也只留一张。
# 不按天数：同一件事有没有新进展、要不要再写由选题和写作判断（HARD-RULES D-02）。
import asyncio
import threading

import pytest

from conftest import finish, step_of
from pam.feeds.feed import FeedUnavailable, title_key

DUP = "AI 生成的测试代码可能掩盖真实缺陷，覆盖率有误导"  # 在标题上限内（policies/feed.toml [card] title_max_chars），入库不会被收短


def _responder(titles: list[str]):
    def r(messages, role, tools):
        st = step_of(messages)
        if st == "feed/plan":
            return finish(beats=[{"beat": "AI", "query": "AI 测试 本周"}])
        if st == "feed/write_edition":
            cid = next(t.split("]")[0][1:] for t in messages[0]["content"].split("\n") if t.startswith("[c"))
            return finish(title="晚报", units=[{"beat": "AI", "kicker": "测试", "title": t, "body_md": f"{t} 的正文。", "source_ids": [cid],
                                               "why_did_i_see_this": "你关注测试", "verify_hint": "", "stake_type": "work", "act_by": "", "category": "ai"} for t in titles])
        if st == "feed/judge":
            return finish(reviews=[{"index": i, "grounded": True, "fresh": True, "verdict": "keep", "fix": ""} for i in range(len(titles))])
        return "好的。"
    return r


def test_title_key_ignores_spacing_punct_case():
    assert title_key(DUP) == title_key("AI生成的测试代码可能掩盖真实缺陷 覆盖率有误导。")
    assert title_key("OpenAI Ships GPT") == title_key("openai ships gpt!")
    assert title_key("应用安全成为趋势") != title_key(DUP)
    assert title_key(None) == ""


@pytest.mark.cfg(modules={"feed": True})
async def test_second_edition_drops_titles_seen_recently(app, fake_llm):
    app.feed.set_prompt("AI 测试")
    fake_llm.responder = _responder([DUP, "应用安全成为 2026 年显著技术趋势"])
    await app.feed.generate(kind="evening")
    fake_llm.responder = _responder([DUP + "。", "轻量模型发布", "轻量模型发布"])
    r = await app.feed.generate(kind="evening")
    assert r["editions"][0]["units"] == 1
    titles = [u["title"] for u in app.db.all("SELECT title FROM units ORDER BY created_at, position")]
    assert titles.count(DUP) == 1 and titles.count("轻量模型发布") == 1 and len(titles) == 3


@pytest.mark.cfg(modules={"feed": True})
async def test_dedupe_only_against_the_titles_the_model_saw(app, fake_llm, monkeypatch):
    app.feed.set_prompt("AI 测试")
    fake_llm.responder = _responder([DUP])
    await app.feed.generate(kind="morning")
    with app.db.write() as c:
        c.execute("UPDATE units SET created_at=created_at-4*86400")  # 四天前写的：还在最近标题里，一模一样的照样不入库
    with pytest.raises(FeedUnavailable):  # 整期都是写过的：不出空的一期
        await app.feed.generate(kind="evening")
    assert app.db.one("SELECT COUNT(*) AS n FROM units WHERE title=?", (DUP,))["n"] == 1
    fake_llm.responder = _responder(["轻量模型发布"])
    await app.feed.generate(kind="evening")
    monkeypatch.setattr("pam.feeds.feed.RECENT_TITLES", 1)  # 那份标题里已经没有它了：模型没被告知写过，程序也不拦
    seen = []
    inner = _responder([DUP])

    def r(messages, role, tools):
        if step_of(messages) == "feed/plan":
            seen.append(messages[0]["content"])
        return inner(messages, role, tools)
    fake_llm.responder = r
    await app.feed.generate(kind="evening")
    assert app.db.one("SELECT COUNT(*) AS n FROM units WHERE title=?", (DUP,))["n"] == 2
    assert "- 轻量模型发布" in seen[0] and DUP not in seen[0]


async def _threads_empty(app):
    for _ in range(200):
        if not app.job_manager.bg.count(kind="thread"):
            return
        await asyncio.sleep(0.01)
    pytest.fail("feed 的登记线程没有出账")


def _slow_wrappers(app, monkeypatch, steps):
    """把同轮准备里的几步读库 / 读文件换成「进了就通知主循环、等测试放行」的慢读：
    在事件循环线程里跑会卡住主循环（进不到 waiting 状态）并超时失败；挪进登记线程才拿得到放行。"""
    loop = asyncio.get_running_loop()
    entered = {k: asyncio.Event() for k in steps}
    release = {k: threading.Event() for k in steps}
    seen, workers = [], {}

    def wrap(key, fn):
        def slow(*a, **kw):
            seen.append(key)
            workers[key] = threading.get_ident()
            loop.call_soon_threadsafe(entered[key].set)
            assert release[key].wait(2), f"{key} 的慢读留在事件循环线程里，把主循环卡住了"
            return fn(*a, **kw)
        return slow

    real_read = app.ws.read
    read_threads = []

    def read(rel):
        if rel != "USER.md":
            return real_read(rel)
        read_threads.append(threading.get_ident())
        # 记忆检索与算「今天」都会经 tasks.tz 读一次 USER.md（同样在登记线程里）；只拦 _context_prep 自己在目标之后读的那次，核对同轮四步顺序
        if "goals" in seen and "user" not in seen:
            return wrap("user", real_read)(rel)
        return real_read(rel)

    monkeypatch.setattr(app.memory, "search", wrap("memory", app.memory.search))
    monkeypatch.setattr(app.goals, "own", wrap("goals", app.goals.own))
    monkeypatch.setattr(app.feed, "_recent_titles", wrap("titles", app.feed._recent_titles))
    monkeypatch.setattr(app.ws, "read", read)
    return entered, release, seen, workers, read_threads


@pytest.mark.cfg(modules={"feed": True})
async def test_context_prep_reads_run_on_registered_goal_read_thread(app, fake_llm, monkeypatch):
    """11:32 主循环长卡：记忆 / 目标 / USER.md / 最近标题的同轮准备都在事件循环里同步读。
    慢读反例：每一步都卡住主循环 2 秒等放行，只有整批挪进登记线程（复用 goal_read 聚合读资源）才通过；顺序不变，标题去重仍生效。"""
    app.feed.set_prompt("动态信息流")
    app.goals.create("做完 Familiar 动态信息流")
    app.memory.append("用户在做 Familiar 的动态信息流", source="agent")
    app.ws.write("USER.md", "# USER\n在做开源机器鸭和 ESP32 语音硬件\n")
    plan_seen = []
    inner = _responder(["轻量模型发布"])

    def responder(messages, role, tools):
        if step_of(messages) == "feed/plan":
            plan_seen.append(messages[0]["content"])
        return inner(messages, role, tools)

    fake_llm.responder = responder
    steps = ("memory", "goals", "user", "titles")
    entered, release, seen, workers, read_threads = _slow_wrappers(app, monkeypatch, steps)
    main = threading.get_ident()
    task = asyncio.create_task(app.feed.generate(kind="evening"))
    try:
        for key in steps:
            await asyncio.wait_for(entered[key].wait(), 3)
            await asyncio.sleep(0.01)  # 卡住的是登记线程，主循环照样转
            rows = [r for r in app.job_manager.bg.status()["threads"] if r["name"] == "feed.context"]
            assert [(r["thread_kind"], r["state"]) for r in rows] == [("goal_read", "running")]
            assert workers[key] != main
            release[key].set()
        r = await asyncio.wait_for(task, 10)
    finally:
        for event in release.values():
            event.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    await _threads_empty(app)
    assert r["editions"][0]["units"] == 1
    assert seen[:4] == list(steps)  # 记忆 → 目标 → USER.md → 最近标题，顺序不变
    assert len({workers[k] for k in steps}) == 1 and workers["memory"] != main  # 同一批聚合读
    assert read_threads and main not in read_threads  # USER.md 的读取（含时区）都不在事件循环线程里
    plan = plan_seen[0]
    ctx = plan.split("相关记忆与目标：\n", 1)[1].split("\n\n最近已写过的标题", 1)[0]
    assert ctx.index("USER.md：") < ctx.index("\n记忆：\n") < ctx.index("\n目标：\n")
    assert "开源机器鸭" in ctx and "做完 Familiar 动态信息流" in ctx and "用户在做 Familiar 的动态信息流" in ctx
    recent = plan.split("最近已写过的标题（同一件事有新进展才再写）：\n", 1)[1].split("\n\n", 1)[0]
    assert recent == "（无）" or recent.startswith("- ")  # 最近标题照旧给模型看
    # 最近标题照旧给模型看，也照旧参与入库去重
    fake_llm.responder = _responder(["轻量模型发布"])
    with pytest.raises(FeedUnavailable):
        await app.feed.generate(kind="evening")
    assert app.db.one("SELECT COUNT(*) AS n FROM units WHERE title='轻量模型发布'")["n"] == 1


@pytest.mark.cfg(modules={"feed": True})
async def test_personal_material_fallback_runs_on_registered_goal_read_thread(app, fake_llm, monkeypatch):
    """搜索全挂退回记忆 / 目标 / 最近聊天时，同一批资料准备也走 goal_read 登记线程，不卡主循环。"""
    app.feed.set_prompt("动态信息流")
    app.cfg.search_script = app.cfg.search_script.with_name("missing.py")
    app.memory.append("用户在做 Familiar 的动态信息流", source="agent")
    app.goals.create("做完 Familiar 动态信息流")
    fake_llm.responder = _responder(["轻量模型发布"])
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    workers = []
    real = app.feed.personal_material

    def slow(query):
        workers.append(threading.get_ident())
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(2), "personal_material 的慢读留在事件循环线程里，把主循环卡住了"
        return real(query)

    monkeypatch.setattr(app.feed, "personal_material", slow)
    main = threading.get_ident()
    task = asyncio.create_task(app.feed.generate(kind="evening"))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        await asyncio.sleep(0.01)
        rows = [r for r in app.job_manager.bg.status()["threads"] if r["name"] == "feed.personal_material"]
        assert [(r["thread_kind"], r["state"]) for r in rows] == [("goal_read", "running")]
        assert workers and workers[0] != main
        release.set()
        r = await asyncio.wait_for(task, 10)
    finally:
        release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    await _threads_empty(app)
    assert r["editions"][0]["units"] == 1
    assert workers[0] != main


@pytest.mark.cfg(modules={"feed": True})
async def test_cancelling_context_prep_abandons_thread_and_frees_quota(app, fake_llm, monkeypatch):
    """关掉动态 / 取消写作时，正在等慢读的同轮准备立即收手：不调模型、不写这一期，登记线程标 abandoned，放行后名额归还。"""
    from pam.jobs import resources

    app.feed.set_prompt("动态信息流")
    fake_llm.responder = _responder(["轻量模型发布"])
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    called = []

    def slow_search(*a, **kw):
        called.append(threading.get_ident())
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(3)
        return []

    monkeypatch.setattr(app.memory, "search", slow_search)
    task = asyncio.ensure_future(app.feed.generate(kind="evening"))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        assert app.feed.halt("因功能关闭停止") is True
        res = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 5)
        assert isinstance(res[0], FeedUnavailable)
        rows = app.job_manager.bg.status()["threads"]
        assert [(r["thread_kind"], r["name"], r["state"]) for r in rows if r["name"] == "feed.context"] == [("goal_read", "feed.context", "abandoned")]
        assert called  # 慢读刚开始就被取消，没进到选题 / 写作模型
        assert app.feed._inflight.done()
        assert app.db.one("SELECT COUNT(*) AS n FROM editions")["n"] == 0
    finally:
        release.set()
        await _threads_empty(app)
    usage = resources.shared().usage("goal_read")
    assert usage.occupied == 0 and usage.waiting == 0


@pytest.mark.parametrize("entry", ["auto_start", "start", "generate"])
@pytest.mark.cfg(modules={"feed": True})
async def test_stop_all_stops_inflight_feed_generation(app, fake_llm, entry):
    """关停 stop_all 必须收掉三种入口起的动态生成：它们常驻在 feed/plan 模型调用里，
    只登记外层任务或只收 bg 已登记任务时，shutdown 在 db.close 之后还会被 _inflight 迟到写库。"""
    from pam.jobs import pipeline

    app.feed.set_prompt("AI 测试")
    entered, release = asyncio.Event(), asyncio.Event()

    async def hook(messages):
        if step_of(messages) == "feed/plan":
            entered.set()
            await release.wait()

    fake_llm.hook = hook
    fake_llm.responder = _responder(["轻量模型发布"])
    own = []

    def background(coro):
        task = app.job_manager.spawn(coro, name="feed.auto")
        own.append(task)
        return task

    caller = None
    try:
        if entry == "auto_start":
            assert app.feed.auto_start(background) is True
        elif entry == "start":
            assert app.feed.start(kind="adhoc", trigger="manual") is True
        else:
            caller = asyncio.create_task(app.feed.generate(kind="adhoc", trigger="manual"))
            own.append(caller)
        await asyncio.wait_for(entered.wait(), 5)  # 已进模型（不靠固定睡眠）
        inflight = app.feed._inflight
        assert inflight is not None and not inflight.done()
        own.append(inflight)
        assert app.db.one("SELECT COUNT(*) AS n FROM workflow_runs WHERE workflow='feed' AND status='running'")["n"] == 1

        left = await app.job_manager.stop_all(2.0)

        assert left == []
        assert app.feed._inflight is inflight and inflight.done()
        assert not [w for w in pipeline.ACTIVE.values() if w.app is app and w.workflow == "feed"]
        assert not app.db.all("SELECT run_id FROM workflow_runs WHERE workflow='feed' AND status='running'")
        assert not [t for t in app.job_manager.bg.pending() if t in own or t is inflight]
        assert not app.job_manager.bg.pending("feed")
        assert not [j for j in app.job_manager.registry.jobs.values()
                    if j.live and (j.label == "feed" or str(j.label).startswith("feed/"))]
        assert not [t for t in app.job_manager.gate.tickets.values() if str(t.label).startswith("feed/")]
        assert not app.db.all("SELECT 1 AS x FROM editions")
        assert not app.db.all("SELECT 1 AS x FROM units")
        assert app.db.one("SELECT 1 AS x")["x"] == 1  # DB 仍可查，且取消没留下迟到写入
        outcome = (await asyncio.gather(inflight, return_exceptions=True))[0]
        assert isinstance(outcome, FeedUnavailable)  # 原 FeedUnavailable 协议不变
        if caller is not None:
            (call_outcome,) = await asyncio.wait_for(asyncio.gather(caller, return_exceptions=True), 2.0)
            assert isinstance(call_outcome, FeedUnavailable)
    finally:
        release.set()
        fake_llm.hook = None
        live = list({id(t): t for t in [*own, *app.job_manager.bg.pending("feed")]
                     if t is not None and not t.done()}.values())
        for task in live:
            task.cancel()
        if live:
            await asyncio.gather(*live, return_exceptions=True)
    assert not app.db.all("SELECT 1 AS x FROM editions")
    assert not app.db.all("SELECT 1 AS x FROM units")
    assert app.db.one("SELECT 1 AS x")["x"] == 1
