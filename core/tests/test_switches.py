# 后台功能总开关（pam.switches，policies/features.toml，docs/design/hotcfg.md）：关了就什么都不做，不用重启。
# 测：登记表和 features.toml 对得上、每个内置作业 / 预设目标工作段 / gateway 常驻循环都归某个开关（漏登记就失败）；
# 每个开关关掉后确实停：到点不认领且顺延、手动运行也不跑、跑到一半在下一步前停、在途的后台模型调用撤掉、loop 的圈不开、
# 「跟上你在做的事」连项目记录都不写、主动 / 巡检 / 手机读未读 / 采集 / 读图 / 摘要 / 记忆整理 / 来源自愈都不动；用户的回合不受影响。假模型，不依赖钟点。
from __future__ import annotations
from task_run_helpers import run_task

import asyncio
import inspect
import json
import re
import tomllib

import pytest

from conftest import mk
from pam.tasking import background
from pam.base import design
from pam.ingest import source_health
from pam.conf import switches
from pam.store.db import now
from pam.tasking.tasks import QUIET, Scheduler
from test_voice_server import client  # noqa: F401  （服务器语音识别用例的夹具：假识别引擎）



def tested(*fids: str) -> None:
    """标明这个用例测的是哪些开关「关了确实停」（test_every_feature_has_a_stop_test 扫本文件核对：新加的开关没写停的用例就失败）。"""


def write(app, **vals) -> None:
    """改覆盖文件 <data_dir>/design/policies/features.toml（和 ops/hotcfg.sh 写的是同一个文件），下一次读就生效。"""
    p = design.design_dir() / "policies" / "features.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(f"{k} = {'true' if v else 'false'}\n" for k, v in vals.items()), encoding="utf-8")
    design._cache.pop(p, None)


def off(app, *fids) -> None:
    write(app, **{f: False for f in fids})


def builtin(app) -> list[dict]:
    """内置作业；它们所在的功能模块都打开（默认关着的日记、点子也要能证明「总开关关了确实停」）。"""
    app.tasks.ensure_builtin()
    rows = app.db.all("SELECT * FROM tasks WHERE job_id LIKE 'heartbeat-%'")
    for r in rows:
        if (mid := app.modules.owner_of_job(r["kind"], r["job_id"])) and not app.modules.enabled(mid):
            app.modules.set(mid, True)
    return rows


# ---------- 登记表 ----------
def test_policy_keys_match_registry_and_default_on():
    pkg = tomllib.loads((design.PROMPTS_DIR / "policies" / "features.toml").read_text("utf-8"))
    assert set(pkg) == set(switches.BY_ID), "features.toml 的键和 switches.FEATURES 要一一对应"
    assert all(v is True for v in pkg.values()), "总开关默认全开：加开关不能改变现有行为"
    assert len(switches.BY_ID) == len(switches.FEATURES)


def test_every_builtin_job_has_a_switch(app):
    rows = builtin(app)
    assert rows
    missing = [r["job_id"] for r in rows if switches.job_feature(r["job_id"], r["kind"], r["created_by"]) is None]
    assert not missing, f"这些内置作业没有总开关，去 switches.FEATURES 登记：{missing}"


def test_every_preset_segment_has_a_switch(app):
    from pam.mem import history_loop, portrait_loop
    from pam.tasking.loops import PRESETS

    app.loops.segments.clear()
    portrait_loop.install(app)
    history_loop.install(app)
    names = [(p, n) for p, segs in app.loops.segments.items() for n in segs]
    assert {p for p, _ in names} == set(PRESETS)
    missing = [f"{p}:{n}" for p, n in names if switches.segment_feature(p, n) is None]
    assert not missing, f"这些预设目标工作段没有总开关：{missing}"


def test_every_gateway_background_runner_has_a_switch():
    import importlib

    from pam.base import lifecycle

    src = "\n".join(inspect.getsource(importlib.import_module(f"pam.{m}").services) for m in lifecycle.MODULES)
    # 常驻循环都经 jm.loop 登记（M42），登记名就是这张表里的名字；一次性任务叫 "once:xxx"（不算常驻循环）
    runners = set(re.findall(r'jm\.loop\("(\w+)"', src))
    assert {"health_loop", "soul_loop", "mcp_catalog_sync"} <= runners  # sched / agent_ingest 的登记名在各自的 start() 里（N17 拍式），test_jobs_bg 的 LOOPS 对账它们
    owned = {r for f in switches.FEATURES for r in f.runners}
    missing = runners - owned - set(switches.INFRA_RUNNERS)
    assert not missing, f"启停登记表里新起的常驻循环要么在 FEATURES.runners 登记总开关，要么写进 INFRA_RUNNERS 说明为什么不算后台功能：{missing}"


def test_origins_and_user_tasks():
    assert switches.origin_feature("agent_history") == "history"
    assert switches.job_feature("j1", "agent", "assistant") == "tracking"
    assert switches.job_feature("j2", "agent", "user") is None  # 他自己建的定时任务和提醒不归任何开关
    assert switches.job_feature("heartbeat-feed-morning", "feed") == "feed"
    assert switches.goal_feature({"source": "user_goal"}, None) == "goal_loops"
    assert switches.goal_feature({"source": "user_goal"}, "agent_history") == "history"
    assert switches.goal_feature({"source": "system"}, None) is None


def test_listing_shows_overrides(app):
    assert all(x["enabled"] and not x["overridden"] for x in switches.listing())
    off(app, "feed")
    rows = {x["id"]: x for x in switches.listing()}
    assert rows["feed"] == {"id": "feed", "name": "动态", "enabled": False, "overridden": True}
    assert rows["ideas"]["enabled"] and not rows["ideas"]["overridden"]
    write(app, feed=True)
    assert switches.on("feed")  # 改回来热生效


# ---------- 内置作业：到点不认领并顺延、手动运行也不跑 ----------
JOB_FEATURES = sorted({f.id for f in switches.FEATURES if f.jobs})
WORKERS = [("feed", "generate"), ("ideas", "generate"), ("memory", "consolidate"), ("memory_review", "run"), ("proactive", "run"),
           ("heartbeat", "run"), ("relationships", "run"), ("alignment", "run"), ("studying", "run"), ("skill_audit", "run"),
           ("diary", "run"), ("quiet_moment", "run"), ("goals_bookkeeping", "run"), ("portrait", "run"), ("ingest", "run")]


@pytest.fixture
def no_work(app, monkeypatch):
    """所有内置作业真正干活的入口换成记账的替身：关着的功能一次都不该进来。"""
    calls: list[str] = []

    def boom(name):
        async def f(*a, **kw):
            calls.append(name)
            return {}
        return f

    for attr, meth in WORKERS:
        obj = getattr(app, attr, None)
        if obj is not None and hasattr(obj, meth):
            monkeypatch.setattr(obj, meth, boom(attr))
    monkeypatch.setattr(app.artifacts, "purge_expired", lambda: calls.append("trash_purge") or 0)
    monkeypatch.setattr(app.quiet_moment, "due", lambda: (True, ""))
    return calls


@pytest.mark.parametrize("fid", JOB_FEATURES)
async def test_switched_off_job_is_not_run(app, no_work, fid):
    tested(fid)
    jobs = [r for r in builtin(app) if switches.job_feature(r["job_id"], r["kind"], r["created_by"]) == fid]
    assert jobs, f"{fid} 登记的作业一个都没建出来"
    t0 = now()
    with app.db.write() as c:
        c.execute("UPDATE tasks SET enabled=1, next_run_at=? WHERE job_id LIKE 'heartbeat-%'", (t0 - 60,))
    off(app, fid)
    due = {r["job_id"] for r in app.tasks.due(t0)}
    assert not due & {j["job_id"] for j in jobs}  # 到点了也不认领
    assert due  # 别的功能照常
    for j in jobs:
        r = await run_task(app, j['job_id'], trigger='manual')  # 「立即运行」也不跑
        assert (r["status"], r["reason_code"]) == ("succeeded", QUIET) and f"features.{fid} = false" in r["result"]
    assert not no_work, f"{fid} 关着却进了干活的入口：{no_work}"

    with app.db.write() as c:
        c.execute("UPDATE tasks SET enabled=1, next_run_at=? WHERE job_id LIKE 'heartbeat-%'", (t0 - 60,))
    before = app.db.one("SELECT COUNT(*) AS n FROM task_runs")["n"]
    for j in jobs:
        app.tasks.skip_switched(t0)
        row = app.tasks.get(j["job_id"])
        assert row["next_run_at"] > t0  # 顺延到下一次，不补跑关着期间错过的
    assert app.db.one("SELECT COUNT(*) AS n FROM task_runs")["n"] == before  # 顺延不记运行

    write(app)  # 开回来：照常认领
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=? WHERE job_id=?", (t0 - 60, jobs[0]["job_id"]))
    assert jobs[0]["job_id"] in {r["job_id"] for r in app.tasks.due(t0)}


async def test_scheduler_tick_claims_nothing_when_everything_off(app, no_work, monkeypatch):
    builtin(app)
    t0 = now()
    with app.db.write() as c:
        c.execute("UPDATE tasks SET enabled=1, next_run_at=? WHERE job_id LIKE 'heartbeat-%'", (t0 - 60,))
    off(app, *switches.BY_ID)
    assert await mk(app, Scheduler).tick(t0) == 0
    assert not no_work
    left = app.db.all("SELECT job_id FROM tasks WHERE job_id LIKE 'heartbeat-%' AND enabled=1 AND next_run_at<=?", (t0,))
    assert not left


async def test_job_stops_mid_run_before_next_step(app, monkeypatch):
    """跑到一半关掉：下一步（让路口）之前停，记「没事可做」，不算失败。"""
    builtin(app)
    steps = []

    async def generate(**kw):
        for i in range(10):
            await app.background.step_yield()
            steps.append(i)
            if i == 2:
                off(app, "ideas")
        return {"ok": True}

    monkeypatch.setattr(app.ideas, "generate", generate)
    r = await run_task(app, 'heartbeat-ideas', trigger='manual')
    assert steps == [0, 1, 2]
    assert (r["status"], r["reason_code"]) == ("succeeded", QUIET) and "features.ideas = false" in r["result"] and not r["error"]


async def test_in_flight_background_model_call_is_withdrawn(app, monkeypatch):
    """在途的后台模型调用：总开关一关当场撤掉（不等它跑完）。"""
    monkeypatch.setattr(background, "pol", lambda k, d=None: 0.01 if k == "preempt_poll_s" else d)
    started, cancelled = asyncio.Event(), []

    async def call():
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(1)
            raise

    async def flip():
        await started.wait()
        off(app, "feed")

    with switches.scope("feed"):
        flipper = asyncio.create_task(flip())
        with pytest.raises(switches.SwitchedOff):
            await asyncio.wait_for(app.background.model_call(call), 5)
    await flipper
    assert cancelled == [1]


async def test_llm_chat_refuses_under_switched_off_scope(app):
    """每次模型调用（llm.chat）前问一次：关了的后台功能一个 token 都不花。"""
    from pam.model.llm import LLMClient

    off(app, "memory")
    client = LLMClient(app.cfg)
    with switches.scope("memory"), pytest.raises(switches.SwitchedOff):
        await client.chat([{"role": "user", "content": "hi"}])


async def test_user_turn_is_not_governed(app, fake_llm):
    """他在等的回合不归任何后台开关：哪怕是后台作业里顺手起的、开关全关着。"""
    off(app, *switches.BY_ID)
    fake_llm.push("好的。")
    with switches.scope("feed"):
        r = await app.agent.run_turn("你好", session_id="main")
    assert r["text"] == "好的。"


def test_event_observers_do_not_inherit_switch(app):
    seen = []
    app.bus.observe(lambda ev: seen.append(switches.CURRENT.get()))
    with switches.scope("feed"):
        app.bus.emit("test.ping", {})
    assert seen and seen[-1] is None


# ---------- tracking：Familiar 自己建的跟进任务 ----------
async def test_tracking_tasks_held_but_not_lost(app, fake_llm):
    tested("tracking")
    j = app.tasks.create("每天看看快递", "查快递", "interval@1d", created_by="assistant")
    mine = app.tasks.create("每天提醒我喝水", "提醒喝水", "interval@1d", created_by="user")
    t0 = now()
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=? WHERE job_id IN (?,?)", (t0 - 60, j["job_id"], mine["job_id"]))
    off(app, "tracking")
    due = {r["job_id"] for r in app.tasks.due(t0)}
    assert j["job_id"] not in due and mine["job_id"] in due  # 他自己建的不归这里
    app.tasks.skip_switched(t0)
    assert app.tasks.get(j["job_id"])["next_run_at"] == pytest.approx(t0 - 60)  # 跟进任务不顺延：开回来补一次，一次性的不丢
    n = len(fake_llm.calls)
    r = await run_task(app, j['job_id'], trigger='manual')
    assert (r["status"], r["reason_code"]) == ("succeeded", QUIET) and len(fake_llm.calls) == n


# ---------- loop：用户目标、拉来的目标、预设目标工作段 ----------
@pytest.fixture
def idle(app, monkeypatch):
    import pam.initiative.proactive_settings as ps

    app.loops.segments.clear()
    with app.db.write() as c:
        c.execute("DELETE FROM goals WHERE source='system'")
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: False)
    return app


async def spin(app, at=None) -> int:
    n = await app.loops.tick(at)
    while ts := [t for t in app.loops.running if not t.done()]:  # 只等还没结束的：刚结束还没拿掉的再 gather 会当场返回、原地空转
        await asyncio.gather(*ts, return_exceptions=True)
    return n


async def test_goal_loops_off_starts_no_round_and_stops_running_one(idle, monkeypatch):
    tested("goal_loops")
    app = idle
    gid = app.goals.create("盯快递到签收")["goal_id"]
    app.loops.start(gid, done_when="签收")
    calls = []

    async def turn(text, **kw):
        calls.append(text)
        off(app, "goal_loops")
        await app.background.step_yield()  # 下一步之前：关了就停
        calls.append("后面的步骤")
        return {"status": "ok", "text": ""}

    monkeypatch.setattr(app.agent, "run_turn", turn)
    off(app, "goal_loops")
    assert await spin(app) == 0 and not calls  # 关着：不开圈
    write(app)
    assert await spin(app) == 1
    assert len(calls) == 1  # 圈里那一步之后停了
    run = app.loops.runs(gid)[0]
    assert (run["status"], run["reason_code"]) == ("succeeded", "partial") and run["error"] == "switched_off"
    g = app.db.one("SELECT loop FROM goals WHERE goal_id=?", (gid,))
    assert g["loop"] == "active"  # 不算结束：开回来接着


async def test_history_off_writes_nothing(idle, fake_llm):
    """history 关着：不读会话、不记项目、不补开目标、拉来的目标不推进——比 goals.toml history.pull=false 管得全。"""
    tested("history")
    from pam.mem.history_loop import ORIGIN, PRESET, install, refill
    from test_history_loop import add_session

    app = idle
    install(app)
    t0 = now()
    add_session(app, "/h/.claude/projects/app/s1.jsonl", "s1", "/p/app", t0 - 86400, "改登录页按钮", "下一步：补测试。")
    app.loops.ensure_presets()
    g = app.db.one("SELECT * FROM goals WHERE preset=?", (PRESET,))
    pulled = app.goals.create("接过来的事")["goal_id"]
    app.loops.start(pulled, done_when="做完", origin=ORIGIN)
    with app.db.write() as c:
        c.execute("INSERT INTO history_candidates(cand_id, project, path, items, status, last_at, created_at, updated_at)"
                  " VALUES('c1','/p/app','/p/app',?,'queued',?,?,?)", (json.dumps([{"title": "补测试", "still_cares": True}]), t0 - 86400 * 3, t0, t0))
    off(app, "history")
    assert await spin(app, t0 + 61) == 0
    assert not fake_llm.calls
    assert not app.loops.runs(g["goal_id"]) and not app.loops.runs(pulled)
    assert not (app.loops.segment_state(PRESET, "agent_sessions") or {}).get("cursor")  # 会话一条没读
    assert not app.db.all("SELECT 1 FROM history_projects")  # 项目现状一条没记
    assert refill(app) == []  # 候选不补开成目标
    assert app.db.one("SELECT status FROM history_candidates WHERE cand_id='c1'")["status"] == "queued"


async def test_work_graph_off_asks_nothing_writes_nothing_and_reads_empty(idle, fake_llm):
    """work_graph 关着：理会话时不多问那一项、闲时不补归类、读出来是空（界面和消息回到没有这一层的样子）；表里已有的不动，开回来接着用。"""
    tested("work_graph")
    from pam.mem import history_loop, work_graph
    from pam.mem.history_loop import PRESET, install
    from test_history_loop import add_session

    app = idle
    install(app)
    t0 = now()
    nid = work_graph.add_node(app, "记账应用")
    gid = app.goals.create("补上导出功能")["goal_id"]
    work_graph.link(app, "goal", gid, [nid])
    with app.db.write() as c:
        for i in range(3):
            c.execute("INSERT INTO history_projects(project,name,last_at,updated_at) VALUES(?,?,?,?)", (f"/p/x{i}", f"x{i}", t0, t0))
    add_session(app, "/h/.tool/projects/app/s1.jsonl", "s1", "/p/app", t0 - 3 * 86400, "改登录页按钮", "下一步：补测试。")
    fake_llm.responder = lambda m, r, t: json.dumps({"project": {"name": "app"}, "todos": [], "new": [{"ref": "n", "name": "登录页", "name_from": "1"}],
                                                     "items": [{"item": "1", "belongs_to": ["n"]}], "belongs": {"to": [nid]}}, ensure_ascii=False)
    app.loops.ensure_presets()
    off(app, "work_graph")
    before = app.db.all("SELECT * FROM work_links")
    assert await spin(app, t0 + 61) == 1  # 读会话那一段照常跑
    preset = app.db.one("SELECT goal_id FROM goals WHERE preset=?", (PRESET,))["goal_id"]
    app.loops.run_now(preset)
    await spin(app, t0 + 62)  # 再来一圈：没有会话可读了，也不去补归类
    asked = [c["messages"][-1]["content"] for c in fake_llm.calls]
    assert len(asked) == 1 and "属于哪件更大的事" not in asked[0] and "整理用户手上的事" not in asked[0]  # 没多问，也没有补归类的那次调用
    assert app.db.all("SELECT * FROM work_links") == before
    assert "belong_next_at" not in ((app.loops.segment_state(PRESET, "agent_sessions") or {}).get("cursor") or {})
    assert work_graph.under(app, goal_id=gid) == {} and work_graph.groups(app) == [] and work_graph.round_lines(app, app.goals.get(gid)) == ""
    assert history_loop.work_graph.ask_dir(app, "", "/p/x0", []) is None

    write(app)  # 开回来：原来的还在，闲时接着补
    assert [n["name"] for n in work_graph.under(app, goal_id=gid)["under"]] == ["记账应用"]
    app.loops.run_now(preset)
    await spin(app, t0 + 63)
    assert any("整理用户手上的事" in c["messages"][-1]["content"] for c in fake_llm.calls)
    assert work_graph.snap(app).parents("dir", "/p/x0")


async def test_read_images_off_skips_image_segment_and_sources(idle):
    tested("read_images", "memory_review")
    from pam.mem import portrait_loop

    app = idle
    ran = []

    async def seg(name):
        async def f(app_, rnd):
            ran.append(name)
            return ""
        return f

    app.loops.register_segment("portrait", "images", await seg("images"))
    app.loops.register_segment("portrait", "review", await seg("review"))
    app.loops.ensure_presets()
    g = app.db.one("SELECT * FROM goals WHERE preset=?", (portrait_loop.PRESET,))
    off(app, "read_images")
    await spin(app, now() + 61)
    assert ran == ["review"]  # 读图这一段不跑，复核照常
    off(app, "read_images", "memory_review")
    with app.db.write() as c:
        c.execute("UPDATE goals SET loop_next_at=? WHERE goal_id=?", (now() - 1, g["goal_id"]))
    ran.clear()
    assert await spin(app, now() + 3600) == 0 and ran == []  # 每一段都关：这个预设目标不开圈


async def test_read_images_off_summary_skips_image_sources(app):
    from pam.ingest import images

    SHOT = "android.screenshots"
    app.ingest.register_source(SHOT, platform="android", origin_kind="image")
    app.ingest.put_observations(SHOT, [{"kind": "image", "text": "截图里的字", "observed_at": now(), "dedup_key": "image:a"}])
    seen = []

    async def summ(batch):
        seen.append(len(batch))
        return []

    app.ingest.summarizers.clear()
    app.ingest.register_summarizer(summ)
    off(app, "read_images")
    assert images.is_source(SHOT)
    out = await app.ingest.observations_to_items()
    assert SHOT in out["skipped_sources"] and not seen
    assert app.db.one("SELECT COUNT(*) AS n FROM observations WHERE source=? AND summarized_at IS NULL", (SHOT,))["n"] == 1  # 留着，开回来接着读


# ---------- 主动、巡检、手机读未读 ----------
async def test_proactive_off(app):
    tested("proactive")
    import pam.initiative.proactive_settings as ps
    from pam.initiative import proactive_ledger as ledger

    assert ps.enabled()
    off(app, "proactive")
    assert not ps.enabled() and ps.patrol_paused(app)
    assert not app.proactive_work.enabled()  # 主动产出的工单不开新的
    assert (await ledger.heartbeat(app))["outcome"] == "disabled"  # 巡检也不跑
    assert app.proactive._switch_off() == "主动消息已关闭"  # 来了新消息也不判


def test_im_patrol_and_im_read_off(app):
    tested("im_patrol", "im_read")
    assert app.im_patrol.on() and app.im_patrol.plan()["enabled"]
    off(app, "im_read")
    assert app.im_patrol.plan() == {"enabled": False} and app.im_patrol.on()  # 只停手机读，巡检照常
    off(app, "im_patrol")
    assert not app.im_patrol.on() and app.im_patrol.patrol() == {"skipped": "off"}


# ---------- 采集、摘要、记忆、来源自愈 ----------
def test_ingest_off_stores_nothing_but_imports(app):
    tested("ingest")
    src = "android.notes_test"
    app.ingest.register_source(src, platform="android", origin_kind="app")
    app.ingest.register_source("import.chatgpt", platform="core", origin_kind="import")
    off(app, "ingest")
    assert app.ingest.put_observations(src, [{"kind": "note", "text": "一条笔记", "dedup_key": "n1"}], cursor={"o": 1}) == 0
    assert not app.db.all("SELECT 1 FROM observations WHERE source=?", (src,))
    assert app.ingest.get_cursor(src) in (None, {})  # 水位不动：端上开回来接着报
    assert app.ingest.put_observations("import.chatgpt", [{"kind": "chat", "text": "他自己导入的", "dedup_key": "i1"}]) == 1


async def test_agent_ingest_off(app, monkeypatch):
    tested("agent_ingest")
    ai = app.agent_ingest
    monkeypatch.setattr(ai, "on", lambda: True)
    monkeypatch.setattr(ai, "local", lambda: True)
    monkeypatch.setattr(ai, "agent_on", lambda a: True)

    def boom(*a, **kw):
        raise AssertionError("关着不该读")

    monkeypatch.setattr(ai.scanner, "session_end", boom)
    off(app, "agent_ingest")
    assert await ai.on_hook("claude", "session_end", {"session_id": "s1"}) == {"observations": 0}
    off(app, "ingest")  # 采集总开关关着也不读
    assert not ai.switched_on()
    monkeypatch.setattr(ai, "local", lambda: False)
    plan = ai.remote.plan({"home": "/Users/x", "platform": "macos"}, "node1")  # 别的电脑来问读什么：不读
    assert plan["on"] is False and plan["reason"] == "switched_off" and plan["sources"] == []
    assert ai.remote.push({"files": [{"path": "/Users/x/.claude/projects/a/s.jsonl"}]}, "node1")["files"] == []


async def test_ingest_summarize_off(app, monkeypatch):
    tested("ingest_summarize")

    async def boom(*a, **kw):
        raise AssertionError("关着不该摘")

    monkeypatch.setattr(app.ingest, "observations_to_items", boom)
    off(app, "ingest_summarize")
    assert await app.ingest_summarizer.run_now() == {}


async def test_memory_off_skips_side_consolidation(app, monkeypatch):
    tested("memory")
    off(app, "memory")
    for trig in ("import", "quiet_moment", "schedule"):
        assert await app.memory.consolidate(trigger=trig) == {"skipped": "features.memory = false"}


async def test_source_health_off(app, monkeypatch):
    tested("source_health")
    monkeypatch.setattr(source_health, "FIRST_CHECK_S", 0)
    monkeypatch.setattr(source_health, "CHECK_EVERY_S", 0.01)
    n = []

    async def check():
        n.append(1)

    monkeypatch.setattr(source_health.get(app), "check", check)
    off(app, "source_health")
    stop = asyncio.Event()
    t = app.job_manager.loop("health_loop", lambda: source_health.beat(app), every_s=source_health.CHECK_EVERY_S,
                             first_delay_s=source_health.FIRST_CHECK_S, stop=stop)
    for _ in range(20):
        await asyncio.sleep(0.01)
    assert not n
    write(app)
    for _ in range(100):
        if n:
            break
        await asyncio.sleep(0.01)
    stop.set()
    await t
    assert n  # 开回来下一轮就查


async def test_voice_server_off(client, app):
    """服务器语音识别：关了新的不收、进行中的下一块音频停下、模型卸掉；开回来照收（voice.toml [server] enabled 不动）。"""
    from pam.voice.stream_asr import get_stream_asr
    from test_voice_server import RATE, pcm_frame, stage_fake_model, tone, ws_for

    tested("voice_server")
    stage_fake_model(app.cfg.data_dir)
    w, _ = await ws_for(client, app)
    d = (await w.req("voice.dictation.start", {"sample_rate_hz": RATE}))["result"]
    await w.ws.send_bytes(pcm_frame(d["stream_no"], tone(100)))
    await w.until(lambda f: f.get("type") == "voice.transcript" and f["text"] == "喵")
    off(app, "voice_server")
    await w.ws.send_bytes(pcm_frame(d["stream_no"], tone(100)))
    err = await w.until(lambda f: f.get("type") == "voice.error" and f["id"] == d["dictation_id"])
    assert err["error"]["code"] == "not_available"
    assert (await w.req("voice.dictation.finish", {"dictation_id": d["dictation_id"]}))["error"]["code"] == "not_available"
    assert (await w.req("voice.dictation.start", {"sample_rate_hz": RATE}))["error"]["code"] == "not_available"
    _, ok = await ws_for(client, app)
    assert ok["voice"]["server"]["available"] is False and ok["voice"]["server"]["reason"] == "off"
    assert get_stream_asr(app)._engine is None
    write(app)
    assert (await w.req("voice.dictation.start", {"sample_rate_hz": RATE}))["ok"] is True


def test_every_feature_has_a_stop_test():
    """每个开关都有「关了确实停」的用例：内置作业的走上面的参数化用例，其余的在用例里 tested(...) 标明。"""
    src = inspect.getsource(inspect.getmodule(test_every_feature_has_a_stop_test))
    marked = {f for call in re.findall(r"^\s+tested\(([^)]*)\)", src, re.M) for f in re.findall(r'"(\w+)"', call)}
    missing = set(switches.BY_ID) - set(JOB_FEATURES) - marked
    assert not missing, f"这些总开关没有「关了确实停」的用例：{sorted(missing)}"


async def test_people_graph_off_counts_nothing_asks_nothing_rewrites_nothing(app, fake_llm, monkeypatch):
    """people_graph 关着：定时那一次不数来往、不排存量、不重写现有的页；写手拿不到「程序查到的」、它拿不准的一对不记；名单读出来没有计数。表里已有的不动。"""
    tested("people_graph")
    import pam.mem.memory_guard as mg
    from pam.mem import people_graph as pg
    from test_people_graph import obs, person, who

    monkeypatch.setattr(mg, "busy_ahead", lambda a: None)
    rs = app.relationships
    person(app, "li-ming", "李明")
    person(app, "lao-li", "老李头")
    obs(app, "call", who("李明"), now())
    pg.count_obs(app, 100)
    assert pg.stats(app, [r for r in rs.roster() if r["kind"] == "person"], {})["li-ming"]["call"] == 1
    off(app, "people_graph")
    obs(app, "call", who("李明"), now())
    seen_before, cur = app.db.all("SELECT * FROM people_seen"), app.db.kv_get(pg.KV_OBS)
    out = await rs.run(trigger="schedule")
    assert out["people_graph"] == {"counted": 0, "rewritten": 0} and not fake_llm.calls
    assert app.db.all("SELECT * FROM people_seen") == seen_before and app.db.kv_get(pg.KV_OBS) == cur and app.db.kv_get(pg.KV_REDO) is None
    assert pg.stats(app, [r for r in rs.roster() if r["kind"] == "person"], {}) == {} and pg.facts_text(rs, rs.roster()) == ""
    assert pg.ask(rs, "lao-li", "li-ming") is False and not app.db.all("SELECT 1 FROM people_same")
    assert [r["slug"] for r in pg.page(rs, "loose")["rows"]] == ["li-ming", "lao-li"]  # 没有计数：按页上的日期、亲近度、名字排
