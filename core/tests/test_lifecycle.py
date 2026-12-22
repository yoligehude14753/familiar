# 启停登记表（X39）：顺序、有环 / 悬空报错、必需失败整体退出、可选失败只标不可用、停止并行且各有时限、命令行路径不起 serve 专属服务。全部假服务，不起网关。
from __future__ import annotations

import asyncio
import time

import pytest

from pam.base import lifecycle
from pam.base.lifecycle import Ctx, Lifecycle, LifecycleError, Service, StartFailed

INIT_ORDER = ["familiar_env.seed", "db.close", "gate.migrate", "workspace.init", "history_loop.recall", "proactive.init_cursor", "proactive_ledger.seed_default", "persona.check_identity", "skills.init", "connectors.init", "core.epoch", "session_store.main_session",
              "tasks.ensure_builtin", "memory.commit_recover", "memory.reindex", "memory.ops_close", "search.backfill", "intro.backfill_picks", "ideas.recover", "inspiration.recover", "inspiration.sync_start", "inspiration.directory",
              "workflows.recover", "turn.recover_turns", "proactive_work.recover", "proactive_work.attach", "hybrid.release_leases", "procs.proxy", "relay.adopt"]
SERVE_RECOVER = ["shutdown.reset", "boot.before_net"]
LISTEN = [("gateway.build", "gateway.wire"), ("gateway.build", "browser.attach"), ("gateway.wire", "gateway.runner"), ("browser.attach", "gateway.runner"), ("gateway.runner", "hybrid.start"),
          ("gateway.runner", "freeze.resume"), ("gateway.runner", "gateway.token_revalidate"), ("hybrid.start", "gateway.sites"), ("freeze.resume", "gateway.sites"),
          ("gateway.token_revalidate", "gateway.sites"), ("gateway.sites", "gateway.ready")]
OPTIONAL = {"history_loop.recall", "intro.backfill_picks", "boot.before_net", "boot.after_net", "browser.attach", "browser.autoinstall", "engines.attach", "mcp.register", "inspiration.catalog_check", "asr.probe"}


def names(**kw) -> list[str]:
    return [s.name for s in lifecycle.plan(lifecycle.collect(), **kw)]


def before(order: list[str], a: str, b: str) -> bool:
    return order.index(a) < order.index(b)


def test_init_steps_keep_their_old_order():
    assert names(serving=False, phases=("recover",)) == INIT_ORDER


def test_serve_order_matches_the_old_hand_written_sequence():
    o = names()
    assert o[: len(INIT_ORDER) + 2] == INIT_ORDER[:-3] + SERVE_RECOVER + INIT_ORDER[-3:]
    for a, b in LISTEN:
        assert before(o, a, b), (a, b)
    assert before(o, "gateway.ready", "scheduler") and before(o, "scheduler", "relay.attach") and before(o, "relay.attach", "relay.auto")
    assert before(o, "relay.auto", "boot.after_net") and before(o, "mcp.register", "boot.after_net")


def test_queued_messages_resume_only_after_hybrid_is_up():
    from pam.runtime import freeze
    from pam import hybrid

    svcs = [s for s in lifecycle.collect() if s.phase == "listen"]
    rev = [next(s for s in svcs if s.name == "freeze.resume")] + [s for s in svcs if s.name != "freeze.resume"]
    o = [s.name for s in lifecycle.ordered(rev, "listen")]
    assert before(o, "hybrid.start", "freeze.resume")
    assert freeze.services()[0].after and "hybrid.start" in [s.name for s in hybrid.services()]


def test_recover_off_drops_only_crash_leftovers_steps():
    assert set(names(serving=False, recover=True, phases=("recover",))) - set(names(serving=False, recover=False, phases=("recover",))) == {
        "intro.backfill_picks", "ideas.recover", "inspiration.recover", "workflows.recover", "turn.recover_turns", "proactive_work.recover"}


def test_cli_path_starts_nothing_that_needs_the_gateway():
    assert not [s for s in lifecycle.plan(lifecycle.collect(), serving=False) if s.needs_gateway]


def test_required_and_optional_table():
    got = {s.name for s in lifecycle.collect() if not s.required}
    assert got == OPTIONAL


def test_cycle_and_dangling_after_name_the_service():
    svc = lambda n, *a: Service(n, "T", "background", after=a)  # noqa: E731
    with pytest.raises(LifecycleError, match="x.*y|y.*x"):
        lifecycle.plan([svc("x", "y"), svc("y", "x")])
    with pytest.raises(LifecycleError, match="nope"):
        lifecycle.plan([svc("x", "nope")])
    with pytest.raises(LifecycleError, match="listen"):
        lifecycle.plan([Service("a", "T", "recover", after=("b",)), Service("b", "T", "listen")])


async def test_required_failure_stops_started_in_reverse_and_reports_structured_reason():
    log: list[str] = []

    def ok(n):
        return Service(n, "T", "recover", lambda app, ctx: log.append(f"start {n}"), stop=lambda app, ctx: log.append(f"stop {n}"))

    def boom(app, ctx):
        raise RuntimeError("坏了")

    lc = Lifecycle([ok("a"), ok("b"), Service("c", "U9", "listen", boom), Service("d", "T", "listen", lambda app, ctx: log.append("start d"))])
    with pytest.raises(StartFailed) as ei:
        await lc.start(None)
    assert ei.value.info == {"service": "c", "owner": "U9", "phase": "listen", "error": "RuntimeError", "detail": "坏了"}
    assert log[:2] == ["start a", "start b"] and set(log[2:]) == {"stop a", "stop b"}
    assert "start d" not in log


async def test_required_failure_stops_later_phase_first():
    log: list[str] = []
    a = Service("a", "T", "recover", lambda app, ctx: None, stop=lambda app, ctx: log.append("a"))
    b = Service("b", "T", "background", lambda app, ctx: None, stop=lambda app, ctx: log.append("b"))
    c = Service("c", "T", "resume", lambda app, ctx: 1 / 0)
    with pytest.raises(StartFailed):
        await Lifecycle([a, b, c]).start(None)
    assert log == ["b", "a"]


async def test_optional_failure_marks_unavailable_and_the_rest_start():
    ran: list[str] = []

    def boom(app, ctx):
        raise ValueError("没装")

    lc = Lifecycle([Service("a", "T", "background", boom, required=False), Service("b", "T", "background", lambda app, ctx: ran.append("b"), kind="loop")])
    await lc.start(None)
    st = {r["name"]: r for r in lc.status()}
    assert ran == ["b"] and st["a"]["state"] == "unavailable" and st["a"]["error"] == "ValueError" and st["b"]["state"] == "running"


async def test_stop_is_parallel_per_layer_and_a_stuck_service_does_not_hold_the_others():
    done: list[str] = []

    async def stuck(app, ctx):
        await asyncio.sleep(30)

    async def quick(app, ctx):
        done.append("quick")

    lc = Lifecycle([Service("stuck", "T", "background", stop=stuck, stop_timeout_s=0.3), Service("quick", "T", "background", stop=quick),
                    Service("last", "T", "listen", stop=lambda app, ctx: done.append("last"))])
    await lc.start(None)
    t0 = time.monotonic()
    await lc.stop(None)
    assert done == ["quick", "last"] and time.monotonic() - t0 < 1.5
    assert {r["name"]: r["state"] for r in lc.status()} == {"stuck": "stopped", "quick": "stopped", "last": "stopped"}


async def test_stop_order_follows_after_in_reverse():
    log: list[str] = []
    s1 = Service("first", "T", "background", stop=lambda app, ctx: log.append("first"))
    s2 = Service("second", "T", "background", after=("first",), stop=lambda app, ctx: log.append("second"))
    lc = Lifecycle([s1, s2])
    await lc.start(None)
    await lc.stop(None)
    assert log == ["second", "first"]


def test_run_starts_the_recover_phase_and_core_status_lists_services(app):
    st = {r["name"]: r for r in lifecycle.status(app)}
    assert st["workspace.init"]["state"] == "done" and st["core.epoch"]["state"] == "done"
    assert not any(n.startswith("gateway.") for n in st)


def test_a_second_init_runs_the_steps_again(app):
    lc = lifecycle.of(app)
    lc.state["skills.init"]["state"] = "pending"
    app.init(recover=False)
    assert lc.state["skills.init"]["state"] == "done"
    assert lc.ctx.serving is False and isinstance(lc.ctx, Ctx)


async def test_a_service_that_returns_a_running_task_does_not_hold_the_later_ones():
    ran: list[str] = []
    forever = asyncio.Event()

    def loop(app, ctx):
        return asyncio.ensure_future(forever.wait())

    lc = Lifecycle([Service("loop", "T", "background", loop, kind="loop"), Service("next", "T", "resume", lambda app, ctx: ran.append("next"))])
    await asyncio.wait_for(lc.start(None), 2)
    assert ran == ["next"] and {r["name"]: r["state"] for r in lc.status()} == {"loop": "running", "next": "done"}
    forever.set()


async def test_serve_phases_start_while_serving(app, tmp_path):
    from pam.entry import gateway

    stop = asyncio.Event()
    task = asyncio.ensure_future(gateway.serve(app, ["127.0.0.1"], 0, tmp_path, stop, scheduler=False))
    for _ in range(100):
        await asyncio.sleep(0.05)
        st = {r["name"]: r["state"] for r in lifecycle.status(app)}
        if st.get("asr.probe") in ("done", "unavailable"):
            break
    assert st["db_maint.loop"] == "running" and st["boot.after_net"] in ("done", "unavailable")
    stop.set()
    await asyncio.wait_for(task, 20)


async def test_closing_the_app_stops_the_workspace_git_thread(app):
    app.ws.flush()
    # 只看这个 app 自己那份线程池的线程：按名字前缀扫整个进程，会把同一 xdist worker 里别的用例没收尾的 ws-git 线程也算进来（并行跑偶发红，PR #591 修复分支 daheng 复跑撞到）
    # 记版本的线程池在版本库机器上（store/versioned_root.py 的 VersionedRoot，属 T-105 的委派）；Workspace 只把 _submit 转过去，自己不再持有 _pool
    before = list(app.ws._vroot._pool._threads)
    assert before
    await app.close()
    assert not [t for t in before if t.is_alive()]
    app.ws.flush()
    app.ws.close()
