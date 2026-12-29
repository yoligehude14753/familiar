# 让路和总闸（gate 包第 2 块）：只在名额满时撤后台档、撤下的排回原位且有重做上限（T-232）；当面受总闸管、朋友的分享不超额发过去、
# 等连接池超时不冷却路线（T-233）；子 agent / 后台命令 / 分享方合计的上限在 runs.toml（T-234）；搜索冷却按档分开、后台搜索有并发上限（T-226）。
# 只用假后端（协程里等事件）和 MockTransport，不连任何真实模型服务或搜索服务。
# 跑：uv run pytest tests/test_gate_yield.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio

import httpx
import pytest
from test_model_gate import Fake, prov, settle

from pam.model import model_gate as mg
from pam.tools.web import backend as web
from pam.conf.config import Config, Provider
from pam.model.llm import LLMClient, LLMError

VALS = {"poll_s": 0.02, "age_promote_s": 0, "total_max": 24, "max_redo": 3}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    vals = dict(VALS)
    monkeypatch.setattr(mg, "pol", lambda k, d: vals.get(k, d))
    return vals


# ---------- T-232：只在名额满时撤后台档，撤下的排回原位，有重做上限 ----------
async def test_user_does_not_preempt_when_backend_has_room():
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=2)
    bg = asyncio.create_task(g.run(p, f.call("bg"), prio=mg.IDLE))
    await settle()
    user = asyncio.create_task(g.run(p, f.call("user"), prio=mg.USER))
    await settle()
    assert "start user" in f.log and "cancel bg" not in f.log and g.preempted == 0  # 名额没满：不撤，不白算
    f.release("user"), f.release("bg")
    assert await user == "user" and await bg == "bg"


async def test_preempted_call_goes_back_to_its_old_place():
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    bg1 = asyncio.create_task(g.run(p, f.call("bg1"), prio=mg.IDLE))
    await settle()
    bg2 = asyncio.create_task(g.run(p, f.call("bg2"), prio=mg.IDLE))  # 比 bg1 晚来，同档
    await settle()
    user = asyncio.create_task(g.run(p, f.call("user"), prio=mg.USER))
    await settle()
    assert "cancel bg1" in f.log
    f.release("user")
    await settle()
    starts = [x for x in f.log if x.startswith("start")]
    assert starts == ["start bg1", "start user", "start bg1"]  # 撤下的 bg1 排回原位，仍在后来的 bg2 前面
    f.release("bg1")
    await settle()
    f.release("bg2")
    assert await bg1 == "bg1" and await bg2 == "bg2" and await user == "user"


async def test_redo_is_capped(fast):
    fast["max_redo"] = 1
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    bg = asyncio.create_task(g.run(p, f.call("bg"), prio=mg.IDLE))
    await settle()
    u1 = asyncio.create_task(g.run(p, f.call("u1"), prio=mg.USER))
    await settle()
    f.release("u1")
    await settle()
    assert f.log.count("cancel bg") == 1 and f.log.count("start bg") == 2
    u2 = asyncio.create_task(g.run(p, f.call("u2"), prio=mg.USER))  # 用户又开口：bg 已经重做过 1 次，不再撤
    await settle()
    assert f.log.count("cancel bg") == 1 and "start u2" not in f.log and g.status()["queued"]["user"] == 1
    f.release("bg")
    await settle()
    assert f.log.count("cancel bg") == 1 and "start u2" in f.log
    assert f.log.index("end bg") < f.log.index("start u2")
    f.release("u2")
    assert await bg == "bg" and await u1 == "u1" and await u2 == "u2" and g.preempted == 1


async def test_streaming_scheduled_loop_call_is_never_preempted():
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    loop = asyncio.create_task(g.run(p, f.call("loop"), prio=mg.SCHEDULED, preemptible=lambda: False))
    await settle()
    user = asyncio.create_task(g.run(p, f.call("user"), prio=mg.USER))
    await settle()
    assert f.log == ["start loop"] and g.status()["queued"]["user"] == 1
    f.release("loop")
    await settle()
    assert "cancel loop" not in f.log and "start user" in f.log
    assert f.log.index("end loop") < f.log.index("start user")
    f.release("user")
    assert await loop == "loop" and await user == "user"


async def test_background_model_call_only_yields_before_starting(app, monkeypatch):
    """用户忙时由模型门决定让路，后台总暂停仍拦住尚未开始的调用。"""
    busy = {"on": False}
    monkeypatch.setattr(app.background, "user_busy", lambda: busy["on"])
    ev, log = asyncio.Event(), []

    async def call():
        log.append("start")
        await ev.wait()
        log.append("end")
        return "ok"

    job = asyncio.create_task(app.background.model_call(call))
    await settle()
    busy["on"] = True
    await settle()
    assert log == ["start"] and not job.done()
    ev.set()
    assert await job == "ok" and log == ["start", "end"]
    from pam.conf.switches import Yielded
    from pam.tasking.background import Halted

    with app.background.own("feed"):
        assert await app.background.model_call(call, wait=False) == "ok"
        assert app.background.set_paused(True)
        with pytest.raises(Yielded) as exc:
            await app.background.model_call(call, wait=False)
        assert isinstance(exc.value, Halted)
    assert log == ["start", "end", "start", "end"]


# ---------- T-233：总闸、朋友的分享不超额、连接池超时不冷却 ----------
async def test_user_waits_at_head_on_full_friend_share():
    g, f, p = mg.ModelGate(), Fake(), prov("share:x#1", concurrency=1, sign=True)
    d1 = asyncio.create_task(g.run(p, f.call("d1"), prio=mg.DELEGATED))
    await settle()
    d2 = asyncio.create_task(g.run(p, f.call("d2"), prio=mg.DELEGATED))
    await settle()
    user = asyncio.create_task(g.run(p, f.call("user"), prio=mg.USER))
    await settle()
    assert "start user" not in f.log  # 朋友只给 1 个：不发过去被拒，在本机排着
    assert g.status()["queued"]["user"] == 1
    f.release("d1")
    await settle()
    assert [x for x in f.log if x.startswith("start")] == ["start d1", "start user"]  # 当面排最前，先于早到的交办
    f.release("user"), f.release("d2")
    await settle()
    assert await user == "user" and await d2 == "d2"


async def test_user_preempts_background_on_friend_share_then_goes():
    g, f, p = mg.ModelGate(), Fake(), prov("share:x#1", concurrency=1, sign=True)
    bg = asyncio.create_task(g.run(p, f.call("bg"), prio=mg.IDLE))
    await settle()
    user = asyncio.create_task(g.run(p, f.call("user"), prio=mg.USER))
    await settle()
    assert "cancel bg" in f.log and "start user" in f.log
    assert g.busy(g.lane(p)) == 1  # 朋友那边同时只有一个
    f.release("user")
    await settle()
    f.release("bg")
    assert await user == "user" and await bg == "bg"


async def test_total_cap_holds_user_too(fast):
    fast["total_max"] = 2
    g, f = mg.ModelGate(), Fake()
    a, b = prov("a", concurrency=2), prov("b", concurrency=2)
    a1 = asyncio.create_task(g.run(a, f.call("a1"), prio=mg.DELEGATED))
    a2 = asyncio.create_task(g.run(a, f.call("a2"), prio=mg.DELEGATED))
    await settle()
    user = asyncio.create_task(g.run(b, f.call("user"), prio=mg.USER))
    bg = asyncio.create_task(g.run(b, f.call("bg"), prio=mg.IDLE))
    await settle()
    assert "start user" not in f.log and "start bg" not in f.log and g.status()["total"] == 2  # 所有后端合计到顶：谁都等
    f.release("a1")
    await settle()
    assert "start user" in f.log and "start bg" not in f.log  # 别的后端放出的名额，先给当面
    f.release("user"), f.release("a2")
    await settle()
    f.release("bg")
    assert await user == "user" and await bg == "bg" and await a1 == "a1" and await a2 == "a2"


async def test_user_preempts_scheduled_call_without_exceeding_capacity():
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    sched = asyncio.create_task(g.run(p, f.call("sched"), prio=mg.SCHEDULED))
    await settle()
    user = asyncio.create_task(g.run(p, f.call("user"), prio=mg.USER))
    await settle()
    assert "start user" in f.log
    assert f.log == ["start sched", "cancel sched", "start user"] and g.busy(g.lane(p)) == 1
    f.release("user")
    await settle()
    assert f.log.count("start sched") == 2 and g.preempted == 1
    f.release("sched")
    assert await user == "user" and await sched == "sched"


async def test_pool_timeout_does_not_cool_the_route(tmp_path):
    hits: list[str] = []

    def boom(req):
        hits.append(req.url.host)
        raise httpx.PoolTimeout("no free connection", request=req)

    c = Config(data_dir=tmp_path, max_retries=0, probe_ttl_s=0,
               providers=[Provider(name="a", base_url="http://a.local/v1", models=["m"]), Provider(name="b", base_url="http://b.local/v1", models=["m"])])
    llm = LLMClient(c, transport=httpx.MockTransport(boom))
    try:
        with pytest.raises(LLMError):
            await llm.chat([{"role": "user", "content": "hi"}], model="m", fallback=False)
    finally:
        await llm.aclose()
    assert set(hits) == {"a.local", "b.local"}
    assert not llm._down  # 本机连接池满不算哪条路故障：不冷却 60 秒
    assert all(llm.gate.cooling(p) == 0 for p in c.providers)  # 也不让整个后端退避


# ---------- T-234：上限都在 runs.toml ----------
def test_limits_live_in_runs_toml():
    from pam.base import design

    runs = design.policy("runs")
    for key in ("model.total_max", "model.http_pool", "model.max_redo", "runs.subagents_per_session", "runs.subagents",
                "runs.bg_commands", "runs.background_search", "runs.share_host"):
        assert runs.get(key, None) is not None, key
    assert int(runs.get("model.total_max", 0)) < int(runs.get("model.http_pool", 0))
    assert design.policy("subagent").get("max_children", None) is None  # 不再两处各写一份


async def test_subagent_global_cap(app, monkeypatch):
    from pam.jobs import run_center
    from pam.base.tool_api import ToolContext

    lim = {"runs.subagents_per_session": 5, "runs.subagents": 2}
    orig = run_center.limit
    monkeypatch.setattr(run_center, "limit", lambda k, d: lim.get(k, orig(k, d)))
    with app.db.write() as c:
        for i, sid in enumerate(("s1", "s2")):
            c.execute("INSERT INTO subagents(agent_id,parent_session_id,session_id,depth,title,task,status,model,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                      (f"a{i}", sid, f"x{i}", 1, "t", "t", "running", "m", 0))
    err = app.subagents._cap("s3", None)
    assert "整个 Familiar 已经有 2 个子 agent 在跑" in err
    out = await app.subagents.spawn(ToolContext(session_id="s3", depth=0, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "再来一个", target_node_id=None)
    assert "最多 2 个" in out["error"]


async def test_background_command_cap_only_blocks_going_background(app, monkeypatch):
    """后台命令到顶（gate 第 4 块）：前台的新命令照起、跑完照常交回；只是跑不完时转不了后台，停下并交回已有输出。"""
    from pam.jobs import run_center

    orig = run_center.limit
    monkeypatch.setattr(run_center, "limit", lambda k, d: 1 if k == "runs.bg_commands" else orig(k, d))
    monkeypatch.setattr(app.cfg, "exec_timeout_s", 5.0)
    app.procs.items["proc_x"] = {"status": "running", "session_id": "main", "delivered": False}  # 与真实条目同形（_evict 读 delivered）
    try:
        out = await app.procs.run("main", "sleep 0.3; echo hi", yield_ms=0)  # yield_ms=0 本该马上转后台：后台满了就在前台等它跑完
        assert out.get("exit_code") == 0 and "hi" in out["output"] and "error" not in out
        # 前台等多久 = exec_timeout_s：这条要在「停下之前」把 echo started 收进来，0.3 s 里还要算上起 bash 的时间，
        # 14 路并行（全量跑）时实测收不到（输出是空串，报错却已经是「转不了后台」）。给到 1.5 s：bash 启动 +
        # echo 够了，sleep 30 照样在工具时限前被停下，仍能验「转不了后台就停下并交回已有输出」这件事。
        monkeypatch.setattr(app.cfg, "exec_timeout_s", 1.5)
        out = await app.procs.run("main", "echo started; sleep 30", yield_ms=0)
        assert out["exit_code"] is None and "转不了后台" in out["error"] and "started" in out["output"]
        assert [k for k, i in app.procs.items.items() if i["status"] == "running"] == ["proc_x"]  # 没多出一个后台命令
        app.procs.items["proc_x"]["status"] = "finished"
        out = await app.procs.run("main", "sleep 30", yield_ms=50)  # 有空位：照旧转后台
        assert out["status"] == "running_in_background"
        app.procs.kill("main", out["proc_id"])
    finally:
        app.procs.items.pop("proc_x", None)


# ---------- gate 第 4 块：首屏生成（runs.toml model.preempt_on_user）用户一开口就撤、等他说完重做，其余后台按 T-232 ----------
async def test_first_screen_generation_preempted_on_user_and_redone_later(fast):
    fast["preempt_on_user"] = ["feed"]
    t = {"now": 1000.0}
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=4)  # 名额远没满
    g.clock = lambda: t["now"]
    talking = {"on": False}
    g.user_active = lambda: talking["on"]

    async def feed():
        with mg.job("feed"):
            return await g.run(p, f.call("feed"), prio=mg.IDLE)

    async def memory():
        with mg.job("memory"):
            return await g.run(p, f.call("memory"), prio=mg.IDLE)

    fd, mem = asyncio.create_task(feed()), asyncio.create_task(memory())
    await settle()
    talking["on"] = True
    user = asyncio.create_task(g.run(p, f.call("user"), prio=mg.USER))
    await settle()
    assert "cancel feed" in f.log and "cancel memory" not in f.log  # 首屏写动态撤下，别的后台名额没满不撤
    assert "start user" in f.log
    f.release("user")
    assert await user == "user"
    await settle()
    assert f.log.count("start feed") == 1  # 他这一轮还没说完：不重做
    talking["on"] = False
    await settle()
    assert f.log.count("start feed") == 2  # 说完了：从头重做
    f.release("feed"), f.release("memory")
    assert await fd == "feed" and await mem == "memory" and g.preempted == 1


async def test_first_screen_wait_is_capped_by_fake_clock(fast):
    fast["preempt_on_user"] = ["first_screen"]
    fast["eager_wait_max_s"] = 600
    t = {"now": 0.0}
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=4)
    g.clock = lambda: t["now"]
    g.user_active = lambda: True  # 他一直在聊

    async def fs():
        with mg.job("first_screen"):
            return await g.run(p, f.call("fs"), prio=mg.IDLE)

    task = asyncio.create_task(fs())
    await settle()
    assert "start fs" not in f.log  # 他在说话：先不开工
    t["now"] = 601.0  # 等满 eager_wait_max_s：不把首屏饿死
    await settle()
    assert "start fs" in f.log
    f.release("fs")
    assert await task == "fs"


async def test_user_clicked_feed_is_not_preempted(fast):
    """用户自己点的（交办档）不在例外里：他开口不撤。"""
    fast["preempt_on_user"] = ["feed"]
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=4)

    async def feed():
        with mg.job("feed"):
            return await g.run(p, f.call("feed"), prio=mg.DELEGATED)

    fd = asyncio.create_task(feed())
    await settle()
    user = asyncio.create_task(g.run(p, f.call("user"), prio=mg.USER))
    await settle()
    assert "cancel feed" not in f.log and "start user" in f.log
    f.release("user"), f.release("feed")
    assert await user == "user" and await fd == "feed"


def test_preempt_on_user_list_lives_in_runs_toml():
    from pam.base import design

    assert design.policy("runs").get("model.preempt_on_user", None) == ["feed", "first_screen"]
    assert design.policy("runs").get("model.own_default", None) == 2


async def test_pipeline_tags_model_calls_with_workflow(app, monkeypatch):
    from pam.jobs.pipeline import Workflow

    seen = []

    async def attempt(*a, **k):
        seen.append(mg.job_name())
        return {"x": "y"}, [], "m"

    wf = Workflow(app, "feed", "daily", polite=True)
    monkeypatch.setattr(wf, "_attempt", attempt)
    await wf.model("s", role="feed_writer", task="t", schema={"type": "object"})
    assert seen == ["feed"] and mg.job_name() is None


def test_share_host_total_reads_runs_toml(app):
    svc = app.compute_share
    svc.shared_cap = None
    f = app.cfg.data_dir / "design" / "policies" / "runs.toml"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("[runs]\nshare_host = 5\n")  # 运行时覆盖写了就照它，不按这台机器的模型推（pam.concurrency）
    assert svc.max_shared_concurrency() == 5
    svc.shared_cap = 1  # config.toml 按机器写了就照它
    assert svc.max_shared_concurrency() == 1
    svc.shared_cap = 0
    assert svc.max_shared_concurrency() is None  # 0 = 不限


# ---------- T-226：搜索冷却按档分开，后台搜索有并发上限 ----------
def test_background_search_failure_does_not_cool_user(tmp_path):
    cfg = Config(data_dir=tmp_path)
    cfg.search_cooldown_s, cfg.search_cooldown_max_s, cfg.search_rate_limit_cooldown_s = 60, 900, 1800
    with mg.level(mg.IDLE):
        web._mark_fail(cfg, "grok", rate_limited=True)  # 后台撞到 429
        assert web.cooling_left(cfg, "grok") > 1700
    assert web.cooling_left(cfg, "grok") == 0  # 当面这一轮照样用 grok
    assert web.cooling_left(cfg, "grok", mg.DELEGATED) == 0
    web._mark_fail(cfg, "bing")  # 当面撞上的：大家一起避开
    assert web.cooling_left(cfg, "bing") > 0 and web.cooling_left(cfg, "bing", mg.IDLE) > 0
    with mg.level(mg.IDLE):
        web._mark_ok(cfg, "bing")  # 后台成功一次不清当面的冷却
    assert web.cooling_left(cfg, "bing") > 0
    web._mark_ok(cfg, "grok")  # 当面成功：后台那份也清
    assert web.cooling_left(cfg, "grok", mg.IDLE) == 0


async def test_background_searches_are_capped(tmp_path, monkeypatch):
    from pam.jobs import run_center

    orig = run_center.limit
    monkeypatch.setattr(run_center, "limit", lambda k, d: 2 if k == "runs.background_search" else orig(k, d))
    cfg = Config(data_dir=tmp_path)
    live, peak, ev = {"n": 0}, {"n": 0}, asyncio.Event()

    async def fake(cfg_, q, n):
        live["n"] += 1
        peak["n"] = max(peak["n"], live["n"])
        await ev.wait()
        live["n"] -= 1
        return {"query": q}

    monkeypatch.setattr(web, "_search", fake)

    async def bg(q):
        with mg.level(mg.IDLE):
            return await web.web_search(cfg, q)

    jobs = [asyncio.create_task(bg(f"b{i}")) for i in range(3)]
    await asyncio.sleep(0.1)
    assert live["n"] == 2  # 后台第三个在等
    user = asyncio.create_task(web.web_search(cfg, "u"))  # 当面的不受限
    await asyncio.sleep(0.05)
    assert live["n"] == 3
    ev.set()
    await asyncio.gather(user, *jobs)
    assert peak["n"] == 3 and cfg.__dict__["_bg_search"]["n"] == 0
