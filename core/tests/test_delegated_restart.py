# 交出去的事（后台命令、工作流）在重启前后的去向（R3-17、R3-01、DEC-07，T-083）：都落库记着谁发起、做到哪；
# 关停时后台命令连进程组一起收掉，被硬杀留下的孤儿下次启动收掉，结果交回发起的对话；工作流能自动续的续，续不了、被关模块、确认超时的告诉发起的对话。
# 跑：cd core && uv run pytest -q tests/test_delegated_restart.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL

import asyncio
import json
import os
import subprocess
import sys

import pytest

from pam.runtime import shutdown
from pam.app import App
from pam.store.db import now
from pam.base.tool_api import ToolContext
from conftest import close_app

ON = pytest.mark.cfg(modules={"workflows": True})
POSIX = pytest.mark.skipif(sys.platform == "win32", reason="进程组只在 POSIX 上")


@pytest.fixture
def restart(app, fake_llm):
    opened = []

    def go() -> App:
        shutdown.reset()
        a = App(app.cfg, llm=fake_llm)
        a.init()
        opened.append(a)
        return a

    yield go
    for a in opened:
        close_app(a)


@pytest.fixture(autouse=True)
def plain_exec(monkeypatch):
    monkeypatch.setenv("PAM_EXEC_BWRAP", "0")
    monkeypatch.setenv("PAM_RESOURCE_LIMITS", "0")


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:  # 已退出没人收的僵尸也算没了
        st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.strip()
        return bool(st) and not st.startswith("Z")
    except (OSError, subprocess.SubprocessError):
        return True


async def gone(pid: int) -> bool:
    for _ in range(100):
        if not alive(pid):
            return True
        await asyncio.sleep(0.05)
    return False


def hidden(a: App, sid: str) -> str:
    return "\n".join(r["content"] for r in a.session_store.history(sid, limit=80) if r["role"] == "user")


# ---------- 后台命令 ----------
@POSIX
async def test_shutdown_reaps_background_command_and_restart_hands_it_back(app, fake_llm, restart):
    sid = app.session_store.new_session("side", title="打包")
    out = await app.procs.run(sid, "echo 开始打包; sleep 30", yield_ms=300)
    assert out["status"] == "running_in_background"
    pid, proc_id = out["pid"], out["proc_id"]
    assert app.db.one("SELECT status, session_id FROM bg_procs WHERE proc_id=?", (proc_id,)) == {"status": "running", "session_id": sid}
    shutdown.begin()
    assert app.procs.shutdown() == 1
    assert await gone(pid)  # 进程组收掉了，不留孤儿
    row = app.db.one("SELECT status, reason_code, delivered, result FROM bg_procs WHERE proc_id=?", (proc_id,))
    assert (row["status"], row.get("reason_code")) == ("failed", "interrupted") and row["delivered"] == 0 and "开始打包" in json.loads(row["result"])["output"]

    fake_llm.push("打包那条命令被重启打断了，要我重新跑吗？")
    a2 = restart()
    assert a2.procs.recover() == [sid]
    a2.agent.recovery.handoff_ready(sid)
    for _ in range(100):
        if a2.db.one("SELECT delivered FROM bg_procs WHERE proc_id=?", (proc_id,))["delivered"]:
            break
        await asyncio.sleep(0.05)
    assert a2.db.one("SELECT delivered FROM bg_procs WHERE proc_id=?", (proc_id,))["delivered"] == 1
    body = str(fake_llm.calls[-1]["messages"])
    assert "Familiar 重启时被结束了" in body and "没有自动重跑" in body and "开始打包" in body
    assert a2.procs.recover() == []  # 交回过的不再交


@POSIX
async def test_orphan_left_by_hard_kill_is_reaped_on_restart(app, restart, monkeypatch):
    """上个进程被硬杀（SIGKILL / 断电）：库里还标着 running，进程组还在。下次启动：recover 记 interrupted 并交回发起的对话，
    孤儿进程组由启动对账（runtime.reconcile，按登记 + 起来时间对得上）收掉——旧的 procs.reap 路径已删（M60）。"""
    from pam.runtime.registry import Registry, proc_entry

    orphan = subprocess.Popen(["/bin/sh", "-c", "sleep 30; true"], start_new_session=True)
    t0 = now()
    try:
        with app.db.write() as c:
            c.execute("INSERT INTO bg_procs(proc_id,session_id,command,cwd,pid,status,started_at) VALUES(?,?,?,?,?,?,?)",
                      ("proc_orphan", "main", "sleep 30; true", ".", orphan.pid, "running", t0))
        old = Registry(app, boot_id="boot_previous")  # 上个进程登记过它（后台命令转后台时落盘）
        old.register("cmd", "exec", [proc_entry(orphan.pid, "cmd", t0, pgid=orphan.pid)], owner="self", ref="proc_orphan")
        old.flush()
        a2 = restart()
        assert a2.procs.recover() == ["main"]
        assert orphan.poll() is None  # recover 不再自己收进程
        assert a2.db.one("SELECT status FROM bg_procs WHERE proc_id='proc_orphan'")["status"] == "failed"
        assert "Familiar 重启时被结束了" in a2.procs.handoff_text(a2.procs.undelivered("main")[0])
        rep = a2.runtime_env.boot()
        assert rep and [r["killed"] for r in rep["reaped"]] == [[orphan.pid]]
        orphan.wait(timeout=5)
        assert orphan.returncode is not None
    finally:
        if orphan.poll() is None:
            orphan.kill()


@POSIX
def test_killer_leaves_a_reused_pid_alone():
    """进程号被别的进程复用了（起来的时间对不上，不是那时候起的那个）：不杀；没记起来时间也不杀。"""
    from pam.runtime import reconcile

    other = subprocess.Popen(["/bin/sh", "-c", "sleep 30; true"], start_new_session=True)
    try:
        assert reconcile.default_killer({"pid": other.pid, "start": now() - 3600, "pgid": other.pid}, {}) is False
        assert other.poll() is None
        assert reconcile.default_killer({"pid": other.pid, "start": None, "pgid": other.pid}, {}) is False
        assert other.poll() is None
    finally:
        other.kill()
        other.wait()


@POSIX
async def test_finished_but_undelivered_command_is_handed_back_after_restart(app, fake_llm, restart):
    with app.db.write() as c:
        c.execute("INSERT INTO bg_procs(proc_id,session_id,command,cwd,pid,status,exit_code,result,delivered,started_at,finished_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  ("proc_done", "main", "make test", ".", 1, "finished", 0, json.dumps({"exit_code": 0, "cwd": ".", "output": "全部通过"}), 0, now() - 90, now() - 30))
    a2 = restart()
    assert a2.procs.recover() == ["main"]
    item = a2.procs.undelivered("main")[0]
    assert item["status"] == "succeeded" and "跑完了" in a2.procs.handoff_text(item) and "全部通过" in a2.procs.handoff_text(item)


async def test_handoff_ledger_of_old_process_reverts_commands_in_db(app, restart):
    """硬杀时交回回合的账里有后台命令：重启时退回未交回（这时 items 里还没有它，只有库里那一行）。"""
    with app.db.write() as c:
        c.execute("INSERT INTO bg_procs(proc_id,session_id,command,cwd,pid,status,result,delivered,started_at,finished_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  ("proc_h", "main", "du -sh .", ".", 1, "finished", json.dumps({"exit_code": 0, "output": "3G"}), 1, now() - 60, now() - 30))
    app.db.kv_set("bg_turn:main", json.dumps({"origin": "handoff", "t": now() - 5, "handed": {"proc": ["proc_h"]}}))
    a2 = restart()
    assert a2.db.one("SELECT delivered FROM bg_procs WHERE proc_id='proc_h'")["delivered"] == 0
    assert a2.procs.recover() == ["main"]


# ---------- 工作流 ----------
SCRIPT = '''
meta = {"name": "两步调研", "description": "先查再汇总", "phases": [{"title": "调研"}, {"title": "汇总"}]}
a = await agent("调研 A", label="A")
return await agent("汇总：" + a, label="汇总")
'''


def task_of(messages) -> str:
    for m in messages:
        c = m.get("content") or ""
        if isinstance(c, str) and "[子任务]\n" in c:
            return c.split("[子任务]\n", 1)[1]
    return ""


async def approve(app, rid: str) -> None:
    for _ in range(100):
        row = app.db.one("SELECT approval_id FROM wf_runs WHERE run_id=?", (rid,))
        if row["approval_id"]:
            app.sentinel.decide(row["approval_id"], "allow_once")
            return
        await asyncio.sleep(0.02)
    raise AssertionError("没出审批卡")


async def until(fn, timeout: float = 10.0):
    for _ in range(int(timeout / 0.05)):
        v = fn()
        if v:
            return v
        await asyncio.sleep(0.05)
    raise AssertionError("等不到")


def ctx(app) -> ToolContext:
    return ToolContext(session_id="main", origin="chat", turn_id="turn_t", turn={"message_id": None}, allow=ALLOW_ALL)


async def cut_mid_step(app, fake_llm) -> str:
    """跑到「汇总」那一步时 Familiar 关停。"""
    gate = asyncio.Event()

    async def hook(messages):
        if task_of(messages).startswith("汇总"):
            await gate.wait()

    fake_llm.hook = hook
    fake_llm.responder = lambda messages, role, tools: (f"结果<{task_of(messages)}>" if role == "subagent" and task_of(messages) else "好的。")
    rid = (await app.workflows.start("main", script=SCRIPT, ctx=ctx(app)))["run_id"]
    await approve(app, rid)
    await until(lambda: app.db.one("SELECT 1 AS x FROM wf_steps WHERE run_id=? AND label='汇总' AND status='running'", (rid,)))
    shutdown.begin()
    d = app.workflows.drivers[rid]
    d.cancel()
    await asyncio.gather(d, return_exceptions=True)
    fake_llm.hook = None
    return rid


@ON
async def test_workflow_cut_by_restart_is_told_and_not_resumed_without_a_new_request(app, fake_llm, restart):
    rid = await cut_mid_step(app, fake_llm)
    assert app.db.one("SELECT status FROM wf_runs WHERE run_id=?", (rid,))["status"] == "running"
    fake_llm.responder = lambda messages, role, tools: "工作流被重启打断了，要接着跑吗？"
    a2 = restart()
    assert a2.db.one("SELECT status, error FROM wf_runs WHERE run_id=?", (rid,)) == {"status": "cancelled", "error": "Familiar 重启，运行中断"}
    out = a2.workflows.after_restart()
    assert out == {"resumed": [], "told": [rid]}  # 原执行身份已结束：新运行要自己的请求许可，不隐式批准
    assert a2.db.one("SELECT COUNT(*) AS n FROM wf_runs WHERE resumed_from=?", (rid,))["n"] == 0
    text = await until(lambda: (h := hidden(a2, "main")) and "[工作流更新]" in h and h)
    assert "「两步调研」停下了：Familiar 重启了" in text and "resume_from" in text


@ON
async def test_workflow_cut_during_an_outward_action_is_told_not_resumed(app, fake_llm, restart):
    rid = await cut_mid_step(app, fake_llm)
    step = app.db.one("SELECT session_id FROM wf_steps WHERE run_id=? AND label='汇总'", (rid,))
    app.session_store.add_message(step["session_id"], "assistant", "", tool_calls=[{"id": "c1", "type": "function",
                                                                          "function": {"name": "file", "arguments": json.dumps({"action": "write", "path": "a.md", "content": "x"})}}])
    fake_llm.responder = lambda messages, role, tools: "工作流被重启打断了，要接着跑吗？"
    a2 = restart()
    out = a2.workflows.after_restart()
    assert out == {"resumed": [], "told": [rid]}
    text = await until(lambda: (h := hidden(a2, "main")) and "[工作流更新]" in h and h)
    assert "「两步调研」停下了：Familiar 重启了" in text and "1 个 agent 已做完" in text and "resume_from" in text


@ON
async def test_workflow_waiting_for_confirmation_at_restart_is_told(app, fake_llm, restart):
    rid = (await app.workflows.start("main", script=SCRIPT, ctx=ctx(app)))["run_id"]
    fake_llm.responder = lambda messages, role, tools: "好的。"
    a2 = restart()
    assert a2.workflows.after_restart() == {"resumed": [], "told": [rid]}
    await until(lambda: "停下了：Familiar 重启了" in hidden(a2, "main"))


@ON
async def test_workflow_turned_off_tells_the_chat(app, fake_llm):
    gate = asyncio.Event()

    async def hook(messages):
        if task_of(messages):
            await gate.wait()

    fake_llm.hook = hook
    rid = (await app.workflows.start("main", script=SCRIPT, ctx=ctx(app)))["run_id"]
    await approve(app, rid)
    await asyncio.sleep(0.2)
    app.modules.set("workflows", False)
    await until(lambda: app.db.one("SELECT status FROM wf_runs WHERE run_id=? AND status='cancelled'", (rid,)), timeout=5)
    fake_llm.hook = None
    text = await until(lambda: (h := hidden(app, "main")) and "[工作流更新]" in h and h)
    assert "工作流模块被关掉了" in text and "重新打开工作流模块" in text
    gate.set()


@ON
async def test_workflow_confirmation_timeout_tells_the_chat(app, fake_llm):
    rid = (await app.workflows.start("main", script=SCRIPT, ctx=ctx(app)))["run_id"]
    aid = await until(lambda: app.db.one("SELECT approval_id FROM wf_runs WHERE run_id=?", (rid,))["approval_id"])
    app.sentinel.decide(aid, "timed_out")
    text = await until(lambda: (h := hidden(app, "main")) and "[工作流更新]" in h and h)
    assert "确认卡一直没人批，超时了" in text


@ON
async def test_user_stop_still_says_nothing(app, fake_llm):
    rid = (await app.workflows.start("main", script=SCRIPT, ctx=ctx(app)))["run_id"]
    app.workflows.stop(rid)
    await asyncio.sleep(0.3)
    assert "[工作流更新]" not in hidden(app, "main")


# ---------- Mac 本机核 ----------
def test_mac_service_gives_core_time_to_wind_down(tmp_path):
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2] / "macos" / "scripts"))
    try:
        import install_core
    finally:
        sys.path.pop(0)
    rt = tmp_path / "rt"
    rt.mkdir()
    plist = install_core.service_plist(rt, tmp_path / "home")
    assert plist["ExitTimeOut"] > shutdown.LIMIT_S  # launchd 到点 SIGKILL 之前，Core 自己的强退线先到
