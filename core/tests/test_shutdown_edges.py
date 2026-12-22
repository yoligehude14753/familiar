# 关停 / 重启的边角（T-086、T-087）：Core 在跑时用命令行、工具超时、压缩失败；停着期间到点的提醒与定时任务。
# 正常关停时回合 / 子代理 / 手机任务在途的用例在 test_shutdown_restart.py、test_delegated_restart.py。
from task_run_helpers import run_task
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

from conftest import finish, step_of, tool_call, mk
from pam import cli
from pam.tasking import tasks as tasks_mod
from pam.store.events import DELTA_MESSAGE_START, DELTA_TURN_DONE
from pam.tasking.tasks import Scheduler
from pam.base.tool_api import Tool
from conftest import close_app

TZ = ZoneInfo("Asia/Shanghai")


def at(*a) -> float:
    return datetime(*a, tzinfo=TZ).timestamp()


def clock(monkeypatch, ts: float) -> None:
    monkeypatch.setattr(tasks_mod, "now", lambda: ts)
    monkeypatch.setattr("time.time", lambda: ts)


def done_events(app, sid):
    return [e for e in app.bus.since(0, limit=10000) if e["event"] == DELTA_TURN_DONE and e["payload"].get("session_id") == sid]


# ---- 命令行：Core 在跑时不收拾在途的（G-C7-12）----

def test_cli_does_not_recover_live_core_state(app, monkeypatch, capsys):
    """Core 正在跑一轮回复、一个工作流时，在终端跑 `pam tasks list`：不补发 turn_done、不把工作流记停止。"""
    sid = app.session_store.main_session_id()
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "m_live"})
    with app.db.write() as c:
        c.execute("INSERT INTO wf_runs(run_id, session_id, name, script_sha, script_path, status, created_at, started_at)"
                  " VALUES('wf_live', ?, 'demo', 'x', 'x.py', 'running', 1, 1)", (sid,))
    assert cli.main(["--data-dir", str(app.cfg.data_dir), "tasks", "list"]) == 0
    assert not done_events(app, sid)
    assert app.db.one("SELECT status FROM wf_runs WHERE run_id='wf_live'")["status"] == "running"
    # 服务进程（pam serve）照常收拾：上个进程留下的半截在 init 里补发、记停止
    from pam.app import App
    other = App.open(app.cfg.data_dir, llm=app.llm)
    try:
        assert [e["payload"]["status"] for e in done_events(other, sid)] == ["interrupted"]
        assert other.db.one("SELECT status FROM wf_runs WHERE run_id='wf_live'")["status"] == "cancelled"
    finally:
        close_app(other)


def test_cli_only_serve_recovers(monkeypatch, tmp_path):
    monkeypatch.setenv("PAM_HOME", str(tmp_path))  # 不碰真数据目录：那里有在跑的 Core 时，命令行会经回环交给它，测不到这里
    seen = []

    class Stop(Exception):
        pass

    def fake_open(data_dir=None, llm=None, recover=True):
        seen.append(recover)
        raise Stop

    monkeypatch.setattr(cli.App, "open", staticmethod(fake_open))
    for argv in (["tasks", "list"], ["serve"], ["daemon"]):
        try:
            cli.main(argv)
        except Stop:
            pass
    # daemon 和 serve 一样要先拿数据目录锁（core_lock.py），拿到时没有别的 Core 在跑，所以也收拾
    assert seen == [False, True, True]


# ---- Core 这边的工具超时 ----

async def test_tool_timeout_turn_continues(app, fake_llm):
    """工具超过自己的 timeout_s：结果是「工具超时」交给模型，回合接着答完；工具本身被取消，不在后台接着跑。"""
    state = {"cancelled": False}

    async def slow(*_):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            state["cancelled"] = True
            raise
        return {"ok": True}

    app.tools.register(Tool("demo.slow", "慢工具", {"type": "object", "properties": {}}, slow, timeout_s=0.1, approval="never"))
    fake_llm.push(tool_call("demo.slow"))
    fake_llm.push("那个工具超时了，我换个办法")
    out = await app.agent.run_turn("跑一下慢工具", session_id="main")
    assert "换个办法" in out["text"]
    tool_msgs = [m for m in fake_llm.calls[-1]["messages"] if m.get("role") == "tool"]
    assert tool_msgs and "工具超时" in tool_msgs[-1]["content"]
    assert state["cancelled"]
    assert done_events(app, "main")[-1]["payload"]["status"] == "done"


# ---- 压缩失败（G-D31-23）----

async def _long_history(app, fake_llm, monkeypatch):
    from compaction_fakes import set_budget

    for i in range(6):
        fake_llm.push("回答" * 60)
        await app.agent.run_turn(f"第{i}个问题 " + "x" * 50, session_id="main")
    fake_llm.queue.clear()
    set_budget(monkeypatch, trigger=500)


async def test_compaction_failure_turn_still_answers(app, fake_llm, monkeypatch):
    """压缩时模型出错 / 给空摘要：这一轮照常回答，历史一条不丢、不记压缩，端上的「整理中」收起；/compact 如实说没整理成。"""
    await _long_history(app, fake_llm, monkeypatch)
    for bad in ("raise", ""):
        def responder(m, role, t, bad=bad):
            if role == "compaction":
                if bad == "raise":
                    raise RuntimeError("model down")
                return bad
            if step_of(m) == "memory_flush/flush":
                return finish(entries=[])
            return "照常回答"

        fake_llm.responder = responder
        out = await app.agent.run_turn("新问题", session_id="main")
        assert out["text"] == "照常回答"
        assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE compacted=1")["n"] == 0
        assert app.db.one("SELECT COUNT(*) AS n FROM compactions")["n"] == 0
        done = [e["payload"] for e in app.bus.since(0, limit=10000) if e["event"] == "delta.compaction_done"]
        assert done and done[-1]["failed"] and done[-1]["compacted"] == 0
    out = await app.agent.run_turn("/compact", session_id="main")
    assert "没整理成" in out["text"]


# ---- 停着期间到点的（T-087）----

async def test_paused_task_catches_up_once_on_resume(app, fake_llm, monkeypatch):
    """暂停期间错过了好几次的定时任务：恢复后补跑一次，按错过的最后一个时间点记「本该几点」；之后照常按排程。"""
    clock(monkeypatch, at(2026, 11, 2, 8, 0))
    t = app.tasks.create("晨报", "写晨报", "daily@09:00")
    app.tasks.set_enabled(t["job_id"], False)
    clock(monkeypatch, at(2026, 11, 5, 12, 0))  # 停了三天，错过 3、4、5 号三次
    app.tasks.set_enabled(t["job_id"], True)
    assert app.tasks.get(t["job_id"])["next_run_at"] == at(2026, 11, 5, 9, 0)
    claimed = mk(app, Scheduler).claim()
    assert [app.db.one("SELECT job_id FROM task_runs WHERE run_id=?", (rid,))["job_id"] for rid in claimed] == [t["job_id"]]
    fake_llm.push("晨报内容")
    await app.tasks.run(claimed[0])
    assert app.db.one("SELECT scheduled_for FROM task_runs WHERE job_id=?", (t["job_id"],))["scheduled_for"] == at(2026, 11, 5, 9, 0)
    assert app.tasks.get(t["job_id"])["next_run_at"] == at(2026, 11, 6, 9, 0)
    assert not mk(app, Scheduler).claim()  # 只补这一次


async def test_paused_one_off_fires_instead_of_done(app, monkeypatch):
    """暂停期间过了时间的一次性提醒：恢复后补一次，不再直接记成跑完；没到点的照常等。"""
    clock(monkeypatch, at(2026, 11, 2, 8, 0))
    once = app.tasks.create("交电费", "提醒交电费", "runonce@2026-11-02T10:00")
    later = app.tasks.create("取快递", "提醒取快递", "runonce@2026-11-09T10:00")
    for t in (once, later):
        app.tasks.set_enabled(t["job_id"], False)
    clock(monkeypatch, at(2026, 11, 3, 8, 0))
    for t in (once, later):
        app.tasks.set_enabled(t["job_id"], True)
    assert app.tasks.get(once["job_id"])["enabled"] == 1 and app.tasks.get(once["job_id"])["next_run_at"] == at(2026, 11, 2, 10, 0)
    assert app.tasks.get(later["job_id"])["next_run_at"] == at(2026, 11, 9, 10, 0)
    assert [app.db.one("SELECT job_id FROM task_runs WHERE run_id=?", (rid,))["job_id"] for rid in mk(app, Scheduler).claim()] == [once["job_id"]]


async def test_due_while_core_down_or_module_off_fires_once(app, monkeypatch):
    """Core 停着 / 重启中、定时任务模块关着时到点的：起来（打开）后各认领一次，scheduled_for 是本该的时间；不按错过的次数连跑。"""
    clock(monkeypatch, at(2026, 11, 2, 8, 0))
    t = app.tasks.create("晨报", "写晨报", "daily@09:00")
    once = app.tasks.create("开会", "提醒开会", "runonce@2026-11-02T09:30")
    clock(monkeypatch, at(2026, 11, 4, 12, 0))  # 停了两天多
    app.tasks.recover()  # Core 起来：停机期间到点的原样留着，认领一次，本该的时间就是停下时排着的那次
    assert {x["job_id"]: x["next_run_at"] for x in app.tasks.due()} == {t["job_id"]: at(2026, 11, 2, 9, 0), once["job_id"]: at(2026, 11, 2, 9, 30)}
    app.modules.set("cron", False)  # 定时任务模块关着：不认领
    assert not app.tasks.due()
    app.modules.set("cron", True)  # 打开：周期任务排到错过的最后一次，一次性提醒补那一次，不再丢掉
    claimed = {r["job_id"]: r["scheduled_for"] for rid in mk(app, Scheduler).claim() for r in [app.db.one("SELECT * FROM task_runs WHERE run_id=?", (rid,))]}
    assert claimed == {t["job_id"]: at(2026, 11, 4, 9, 0), once["job_id"]: at(2026, 11, 2, 9, 30)}
    assert all(app.db.one("SELECT status FROM task_runs WHERE run_id=?", (rid,))["status"] == "queued" for rid in mk(app, Scheduler).claim())
