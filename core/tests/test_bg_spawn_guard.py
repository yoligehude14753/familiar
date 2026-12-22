# 后台任务收口第二部分（M55）：三条静态闸门（语法树，不用正则）+ 模块级 bg.spawn / bg.start_thread 的行为。
# 闸门白名单按文件写、每条带理由、只许变短（新增要先在这里说清理由，评审看得见）。
from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
import logging
import threading
import time
from pathlib import Path

import pytest

from pam.jobs import bg, policy
from pam.jobs.bg import Bg

REPO = Path(__file__).resolve().parents[2]
PKG = REPO / "core/src/pam"
SPAWNERS = {"create_task", "ensure_future"}

# ---------- 白名单（只许变短） ----------
# 起了任务不留返回值：文件（或目录前缀）→ 允许的处数、理由
DISCARD_ALLOW = {
    "groups/": (1, "会话协作单元暂缓（用户 11-17 14:56）：整体不治理"),
    "guard/subproc.py": (1, "detach 起的收尸短任务（_reap），归 M10 / N02 的进程收口，本包不碰 guard/subproc.py"),
}
# 直接 threading.Thread / threading.Timer：文件（或目录前缀）→ 理由
THREAD_ALLOW = {
    "runtime/loop_monitor.py": "看门狗：必须独立于事件循环，事件循环卡死时它才要报",
    "runtime/shutdown.py": "强退定时器：事件循环关不掉时到点硬退",
    "workflows/child.py": "工作流子进程的读管线程（阻塞读，不占事件循环）",
    "core_env.py": "环境探测 / 子进程读管：在事件循环起来之前就要跑",
    "browser/install.py": "Chromium 安装：下载 + 解压是长阻塞，独立线程且自带进度",
    "jobs/bg.py": "登记线程本身（start_thread 的实现）",
    "datalife/data_operations.py": "数据操作的真线程完成句柄（复核要求：超时/取消只 detach，线程要真跑完）",
    "bots/": "多 Bot 暂缓",
    "groups/": "会话协作单元暂缓",
    "comm.py": "跨会话通信暂缓",
}
# 「函数体就是 create_task + 往集合里加」的小函数：本包十来份已删；下面是清点时发现的、不在任务书 10 份之内的，各归原属包
SMALL_SPAWNER_ALLOW: dict[tuple[str, str], str] = {}  # N17 起空了：browser/install.kick、ingest/imports.consolidate_soon、browser/manager.close_for_sessions、procs._halt、tasks._spawn_resume 都改走 bg.spawn
SMALL_FN_STMTS = 8   # 函数里（含嵌套）语句数不超过这个、又同时有「起任务」和「完成回调里从集合拿掉」，就算小函数


def _allowed(rel: str, table) -> str | None:
    for k in table:
        if rel == k or (k.endswith("/") and rel.startswith(k)):
            return k
    return None


def _trees():
    for p in sorted(PKG.rglob("*.py")):
        yield p.relative_to(PKG).as_posix(), ast.parse(p.read_text(encoding="utf-8"))


def _callee(n: ast.Call) -> str:
    f = n.func
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def test_no_discarded_create_task():
    """create_task / ensure_future 的返回值被丢弃（表达式语句）：0 处，白名单除外。起了又在本函数里 await 的不是表达式语句，天然不算。"""
    found: dict[str, list[int]] = {}
    for rel, tree in _trees():
        for n in ast.walk(tree):
            if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call) and _callee(n.value) in SPAWNERS:
                found.setdefault(rel, []).append(n.lineno)
    bad = []
    for rel, lines in found.items():
        k = _allowed(rel, DISCARD_ALLOW)
        if k is None or len(lines) > DISCARD_ALLOW[k][0]:
            bad.append(f"{rel}:{lines}")
    assert not bad, "起了任务不留引用（改用 jobs.bg.spawn 登记，名字写清楚）：" + "，".join(bad)


def test_thread_creation_only_in_allowlist():
    bad = []
    for rel, tree in _trees():
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and ast.unparse(n.func) in ("threading.Thread", "threading.Timer", "Thread", "Timer"):
                if _allowed(rel, THREAD_ALLOW) is None:
                    bad.append(f"{rel}:{n.lineno}")
    assert not bad, "业务线程请走 jobs.bg.start_thread / thread（线程白名单见本文件 THREAD_ALLOW）：" + "，".join(bad)
    # 白名单里写的文件都得真的存在（删了文件要同步删条目，只许变短）
    for k in THREAD_ALLOW:
        assert (PKG / k).exists(), f"白名单条目已过期：{k}"


def test_no_small_spawn_helpers():
    """自己写的起任务小函数：0 处（白名单除外）。两种认法：
    1) 叫 _spawn / spawn / _later / background 的函数里起任务、又把任务往集合里加（.add）；
    2) 小函数（语句不多）里同时有「起任务」和 add_done_callback(…discard)——靠集合防回收的那种。"""
    bad = []
    seen: set[tuple[str, str]] = set()
    for rel, tree in _trees():
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)]
            spawns = any(_callee(c) in SPAWNERS for c in calls)
            keeps = any(_callee(c) == "add_done_callback" and c.args and "discard" in ast.unparse(c.args[0]) for c in calls)
            nstmt = sum(isinstance(x, ast.stmt) for x in ast.walk(fn)) - 1
            named = fn.name in ("_spawn", "spawn", "_later", "background") and any(_callee(c) == "add" for c in calls)
            if spawns and (named or (keeps and nstmt <= SMALL_FN_STMTS)):
                if _allowed(rel, {"bots/": 0, "groups/": 0, "comm.py": 0}) or (rel, fn.name) in SMALL_SPAWNER_ALLOW:
                    seen.add((rel, fn.name))
                    continue
                bad.append(f"{rel}:{fn.lineno} {fn.name}")
    assert not bad, "自己写的起任务小函数（改用 jobs.bg.spawn）：" + "，".join(bad)
    stale = [k for k in SMALL_SPAWNER_ALLOW if k not in seen]
    assert not stale, f"白名单条目已过期（函数没了，请删条目）：{stale}"


def test_serve_only_spawns_one_shot_tasks_every_loop_is_a_beat():
    """网关启动段（serve）里直接 jm.spawn 的只许是一次性任务（名字 hygiene / once:…）；长驻循环一律走 jm.loop 或各模块的 start（拍式）。
    另外 mode="external"（只登记、起停另有人管）不许再有人用：登记的东西都要能被 stop_all 统一停。"""
    tree = ast.parse((PKG / "entry/gateway.py").read_text(encoding="utf-8"))
    serve = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "serve")
    names = []
    for n in ast.walk(serve):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "spawn":
            kw = {k.arg: k.value for k in n.keywords}
            names.append(ast.literal_eval(kw["name"]) if "name" in kw else "?")
    bad = [x for x in names if not (x == "hygiene" or x.startswith("once:"))]
    assert not bad, f"serve 里直接 spawn 的长驻任务（改成拍式：jm.loop / 模块的 start）：{bad}"
    ext = []
    for rel, tr in _trees():
        if rel == "jobs/bg.py":
            continue
        for n in ast.walk(tr):
            if isinstance(n, ast.Call) and any(k.arg == "mode" and isinstance(k.value, ast.Constant) and k.value.value == "external" for k in n.keywords):
                ext.append(f"{rel}:{n.lineno}")
    assert not ext, "mode=external 的登记：" + "，".join(ext)


def test_to_thread_count_is_a_ratchet():
    """asyncio.to_thread 的处数只许减少：基线在 ops/ci/ratchet_misc_baseline.json 的 to_thread_calls（M05 的脚本数，M55 起往下收）。"""
    if not (REPO / "ops" / "ci" / "ratchet_misc.py").is_file():
        pytest.skip("ops/ci 棘轮与它的基线不在开源仓（私有覆盖层注入）")
    spec = importlib.util.spec_from_file_location("ratchet_misc", REPO / "ops/ci/ratchet_misc.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(mod)
    cur = mod.measure(REPO)["to_thread_calls"]["value"]
    base = json.loads((REPO / "ops/ci/ratchet_misc_baseline.json").read_text(encoding="utf-8"))["items"]["to_thread_calls"]["value"]
    assert cur <= base, f"asyncio.to_thread 变多了：基线 {base}，现在 {cur}。慢的活请按 jobs/bg.py 顶上三档规则走登记线程"


# ---------- 行为：模块级入口 ----------
@pytest.mark.asyncio
async def test_module_spawn_lands_on_the_apps_book_and_stop_all_ends_it(app):
    jm = app.job_manager
    jm.bg  # 建账：模块级入口从此落在这一本上
    names = ["loops.tick", "phone_use.stop", "task_done.phone", "engines.auto", "hybrid.send", "agent.handoff", "workflows.notify", "nodes.send_cancel"]
    tasks = [bg.spawn(asyncio.sleep(999), name=n) for n in names]
    assert set(names) <= set(jm.bg.names("task"))
    left = await jm.stop_all(1.0)
    assert left == [] and all(t.cancelled() for t in tasks)
    assert not set(names) & set(jm.bg.names())


@pytest.mark.asyncio
async def test_wait_mode_round_gets_its_stop_event_first(app):
    """loops.round：stop_all 先给它的收工信号，让它自己收尾（原来由 Loops.shutdown 管）。"""
    jm = app.job_manager
    jm.bg
    stop, log = asyncio.Event(), []

    async def rnd():
        await stop.wait()
        log.append("clean")

    t = bg.spawn(rnd(), name="loops.round", mode="wait", stop=stop, grace_s=2)
    await jm.stop_all(3.0)
    assert t.done() and not t.cancelled() and log == ["clean"]


@pytest.mark.asyncio
async def test_pending_by_prefix_and_cancel_prefix(app):
    app.job_manager.bg
    a = bg.spawn(asyncio.sleep(999), name="phone_use.stop")
    b = bg.spawn(asyncio.sleep(999), name="loops.round")
    assert bg.pending("phone_use.") == [a]
    assert bg.cancel_prefix("phone_use.") == 1
    await asyncio.gather(a, return_exceptions=True)
    assert a.cancelled() and not b.done() and bg.pending("phone_use.") == []
    b.cancel()
    await asyncio.gather(b, return_exceptions=True)


@pytest.mark.asyncio
async def test_failed_task_leaves_one_log_line(app, caplog):
    """原 coldstart._spawn / task_done._spawn 的行为：后台任务抛异常有一行日志，不影响别的。"""
    from pam.tasking import task_done

    app.job_manager.bg

    async def boom():
        raise RuntimeError("写回炸了")

    with caplog.at_level(logging.ERROR, logger="pam.jobs"):
        t = bg.spawn(boom(), name="coldstart.capture", quiet=True)
        task_done._record_bg(boom(), "phone")
        await asyncio.gather(t, return_exceptions=True)
        await asyncio.sleep(0.05)
    lines = [r.getMessage() for r in caplog.records if "后台任务失败" in r.getMessage()]
    assert any("coldstart.capture" in x and "写回炸了" in x for x in lines)
    assert any("task_done.phone" in x for x in lines)


def test_quiet_spawn_without_event_loop_closes_the_coroutine(recwarn):
    """同步路径（命令行、测试）没有事件循环：协程直接关掉、不报错、不留账，也没有「从未 await」的告警（原 halt / coldstart / nodes 的行为）。"""

    async def never():
        raise AssertionError("不该跑")

    assert bg.spawn(never(), name="halt.phone_stop", quiet=True) is None
    assert not [w for w in recwarn if "never awaited" in str(w.message)]
    assert bg.current().names() == []
    with pytest.raises(RuntimeError):
        bg.spawn(never(), name="x.y")


@pytest.mark.asyncio
async def test_adopt_moves_staged_tasks_to_the_new_book():
    """还没有 Jobs 时起的任务暂存着，Jobs 建好账之后并过去，之后 stop_all 看得见。"""
    old_cur, old_stage = bg._current, bg._staging
    try:
        bg._current, bg._staging = None, None
        t = bg.spawn(asyncio.sleep(999), name="gateway.early")
        assert bg.current().names() == ["gateway.early"]
        b = Bg(None)  # type: ignore[arg-type]
        bg.adopt(b)
        assert b.names() == ["gateway.early"] and bg.current() is b
        assert await b.stop_all(1.0) == [] and t.cancelled()
        assert b.names() == []
    finally:
        bg._current, bg._staging = old_cur, old_stage


# ---------- 行为：start_thread ----------
def _wait(pred, secs=3.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


def test_start_thread_registers_runs_and_drops_from_any_thread():
    b = Bg(None)  # type: ignore[arg-type]
    gate, ran = threading.Event(), []

    def work(x):
        ran.append(x)
        gate.wait(3)

    th = b.start_thread(work, 7, kind="inspiration", name="inspiration.directory")
    assert th.daemon and _wait(lambda: ran == [7])
    row = b.status()["threads"][0]
    assert row["name"] == "inspiration.directory" and row["thread_kind"] == "inspiration" and row["mode"] == "external"
    gate.set()
    th.join(3)
    assert _wait(lambda: b.count(kind="thread") == 0)
    # 在别的线程里也能起（不要求在事件循环线程）
    box = []
    t2 = threading.Thread(target=lambda: box.append(b.start_thread(ran.append, 8, kind="inspiration")))
    t2.start()
    t2.join(3)
    box[0].join(3)
    assert 8 in ran and _wait(lambda: b.count(kind="thread") == 0)


def test_start_thread_error_is_recorded_not_raised(caplog):
    b = Bg(None)  # type: ignore[arg-type]

    def bad():
        raise ValueError("目录没算出来")

    with caplog.at_level(logging.ERROR, logger="pam.jobs"):
        b.start_thread(bad, kind="inspiration", name="inspiration.index").join(3)
        assert _wait(lambda: b.summary()["failed"] == 1)
    assert b.failures[-1]["name"] == "inspiration.index" and "目录没算出来" in b.failures[-1]["error"]
    assert any("inspiration.index" in r.getMessage() for r in caplog.records)


def test_start_thread_respects_the_resource_capacity():
    policy.override_resource("inspiration", 1)
    try:
        b = Bg(None)  # type: ignore[arg-type]
        order, gate = [], threading.Event()

        def first():
            order.append("a-start")
            gate.wait(3)
            order.append("a-end")

        t1 = b.start_thread(first, kind="inspiration", name="a")
        assert _wait(lambda: order == ["a-start"])
        t2 = b.start_thread(lambda: order.append("b"), kind="inspiration", name="b")
        time.sleep(0.1)
        assert order == ["a-start"]  # 名额只有一个：b 排队
        gate.set()
        t1.join(3)
        t2.join(3)
        assert order == ["a-start", "a-end", "b"]
    finally:
        policy.reset()
