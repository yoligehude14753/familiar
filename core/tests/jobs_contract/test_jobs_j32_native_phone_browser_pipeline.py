# M44-e：手机任务、浏览器任务、整理管线三个 owner 的原生登记用例（M44-d 报告里「手机和浏览器两个 owner 没有单独登记用例」的缺口）。
# 手机 / 浏览器用最小桥：只造登记函数读的那几个字段（SimpleNamespace），不起 phone_use.Run、不起 BrowserManager、不起浏览器；
# 验：登记（状态词、名额、资源、交办与否）→ 状态跟着变 → 到头收工 → owner 探针（对账用）说得对；以及运行中心 jobs_ui 读到的就是登记表里这一件。
from __future__ import annotations

import time
from types import SimpleNamespace

from pam.phone import phone_use
from pam.jobs import run_center
from pam.browser.manager import BrowserManager
from pam.jobs import native, outcome, ui
from pam.jobs import registry as R
from pam.phone.phone_center import ENDED, INTERRUPTED, PAUSED, QUEUED, RUNNING, WAITING_USER


def _run(**kw):
    """手机任务登记函数（phone_use._book）读的字段，不是整个 Run。"""
    base = dict(run_id="ph1", node_id="phone-1", app=None, goal="订明天的车票", session_id="s1", started=time.time(), gate_tier=None,
                phase=RUNNING, held="", yielded=False, waiting=False)
    base.update(kw)
    return SimpleNamespace(**base)


def _ui(app, kind, key):
    u = ui.payload(app)
    return next((r for r in u["rows"] if r["kind"] == kind and r["key"] == key), None)


def test_phone_task_registers_follows_phase_and_settles(app):
    reg = app.job_manager.registry
    phone_use._book(app, _run(phase=QUEUED))
    j = reg.get("phone_task", "ph1")
    assert j is not None and j.state == R.QUEUED and j.label == "订明天的车票" and j.session_id == "s1" and j.delegated
    phone_use._book(app, _run(phase=RUNNING, app="美团"))
    j = reg.get("phone_task", "ph1")
    assert j.state == R.RUNNING and ("jobs", 1) in j.claims
    assert {"kind": "phone", "name": "phone-1"} in j.resources and {"kind": "phone_app", "name": "美团"} in j.resources
    phone_use._book(app, _run(phase=WAITING_USER, waiting=True))
    assert reg.get("phone_task", "ph1").state == R.PARKED
    phone_use._book(app, _run(phase=RUNNING, held="后台已暂停"))
    assert reg.get("phone_task", "ph1").state == R.PAUSED
    phone_use._book(app, _run(phase=PAUSED))
    assert reg.get("phone_task", "ph1").state == R.PAUSED
    row = next(r for r in run_center.delegated_rows(app) if r["key"] == "ph1")  # 运行中心读到的就是登记表里这一件
    assert row["kind"] == "phone" and row["title"] == "订明天的车票" and row["state"] == "paused"
    assert _ui(app, "phone_task", "ph1")["state"] == R.PAUSED
    phone_use._book(app, _run(phase=ENDED))
    assert reg.get("phone_task", "ph1") is None and not [r for r in run_center.delegated_rows(app) if r["key"] == "ph1"]


def test_phone_task_interrupted_also_settles_and_second_book_does_not_duplicate(app):
    reg = app.job_manager.registry
    phone_use._book(app, _run(run_id="ph2"))
    phone_use._book(app, _run(run_id="ph2"))  # 同一件重复登记：还是一件
    assert len([j for j in reg.jobs.values() if j.kind == "phone_task" and j.key == "ph2" and j.live]) == 1
    phone_use._book(app, _run(run_id="ph2", phase=INTERRUPTED))
    assert reg.get("phone_task", "ph2") is None


def test_phone_task_alive_probe_is_the_owners_not_the_registrys(app, monkeypatch):
    """对账问 owner「这一件还在不在」：手机代操自己登记的探针（register_callbacks）答；owner 说没了，登记表里留着的就按 owner 的表收工。"""
    phone_use._book(app, _run(run_id="ph3"))
    j = app.job_manager.registry.get("phone_task", "ph3")
    native.reset_alive()
    assert outcome.alive(app, j) is None  # 没登记探针：问不了，不当它没了
    live = {"ph3": True}
    native.register_alive("phone_task", lambda a, rid: live.get(rid, False))
    try:
        assert outcome.alive(app, j) is True
        live["ph3"] = False
        assert outcome.alive(app, j) is False
    finally:
        native.reset_alive()


def _entry(task_id="bt1", status="running", owner="agent", title="看购物车", **kw):
    t = SimpleNamespace(task_id=task_id, status=status, control_owner=owner, title=title, created_at=time.time())
    return SimpleNamespace(task=t, parent_session_id="s1", origin="chat", agent_id=kw.get("agent_id", "ag1"), closing=kw.get("closing", False))


def _book_browser(app, e):
    BrowserManager._book(SimpleNamespace(app=app), e)  # 登记函数只用 self.app：不起 BrowserManager


def test_browser_task_registers_follows_status_and_settles(app):
    reg = app.job_manager.registry
    _book_browser(app, _entry(status="queued"))
    j = reg.get("browser_task", "bt1")
    assert j is not None and j.state == R.QUEUED and j.label == "看购物车" and j.session_id == "s1"
    _book_browser(app, _entry(status="running"))
    j = reg.get("browser_task", "bt1")
    assert j.state == R.RUNNING and ("subagent", 1) in j.claims  # 模型部分占一个子任务名额；窗口归运行环境，不算
    assert {"kind": "browser_window", "name": "bt1"} in j.resources
    _book_browser(app, _entry(status="user_controlled", owner="user"))
    j = reg.get("browser_task", "bt1")
    assert j.state == R.PARKED and {"kind": "takeover", "name": "bt1"} in j.resources
    row = next(r for r in run_center.delegated_rows(app) if r["key"] == "bt1")
    assert row["kind"] == "browser" and row["state"] == "needs_user"
    assert _ui(app, "browser_task", "bt1")["state"] == R.PARKED
    _book_browser(app, _entry(status="succeeded"))
    assert reg.get("browser_task", "bt1") is None and not [r for r in run_center.delegated_rows(app) if r["key"] == "bt1"]


def test_browser_task_keeps_its_booking_until_the_close_is_confirmed(app):
    """任务已结束但窗口关闭未确认：登记保留、标「停止中」；确认关闭后才收工。"""
    reg = app.job_manager.registry
    _book_browser(app, _entry(task_id="bt4", status="running"))
    _book_browser(app, _entry(task_id="bt4", status="succeeded", closing=True))
    j = reg.get("browser_task", "bt4")
    assert j is not None and j.reason_code == "stopping"
    _book_browser(app, _entry(task_id="bt4", status="succeeded", closing=False))
    assert reg.get("browser_task", "bt4") is None

def test_browser_task_without_a_model_slot_does_not_claim_one(app):
    """只有窗口、没有模型部分（没有子任务 agent）的浏览器任务不占子任务名额。"""
    _book_browser(app, _entry(task_id="bt2", agent_id=None))
    j = app.job_manager.registry.get("browser_task", "bt2")
    assert j is not None and ("subagent", 1) not in j.claims


def test_browser_task_alive_probe_reads_the_managers_entries(app, monkeypatch):
    _book_browser(app, _entry(task_id="bt3"))
    j = app.job_manager.registry.get("browser_task", "bt3")
    e = _entry(task_id="bt3")
    monkeypatch.setattr(app, "_browser_manager", SimpleNamespace(entries={"bt3": e}), raising=False)
    assert outcome.alive(app, j) is True
    e.task.status = "succeeded"  # owner 那边已经收了、登记表还留着：对账会据此收工
    assert outcome.alive(app, j) is False
    monkeypatch.setattr(app, "_browser_manager", SimpleNamespace(entries={}), raising=False)
    assert outcome.alive(app, j) is False


def test_pipeline_run_registers_on_start_and_settles_on_end_or_fail(app):
    from pam.jobs.pipeline import Workflow

    wf = Workflow(app, "memory_review", "manual")
    j = app.job_manager.registry.get("pipeline_step", f"wf:{wf.run_id}")
    assert j is not None and j.state == R.RUNNING and j.stage == "memory_review" and j.claims == []  # 整次只展示，不占名额（占名额的是调模型那一步的票）
    row = _ui(app, "pipeline_step", f"wf:{wf.run_id}")
    assert row["kind_label"] == "后台整理" and row["stage_label"] == "核对记下的事"  # 人话由 Core 写，端上不再翻译流程名
    assert outcome.alive(app, j) is True
    wf.end("ok", "好了")
    assert app.job_manager.registry.get("pipeline_step", f"wf:{wf.run_id}") is None
    wf2 = Workflow(app, "feed", "manual")
    wf2.fail("boom")
    assert app.job_manager.registry.get("pipeline_step", f"wf:{wf2.run_id}") is None


def test_pipeline_job_left_behind_by_a_restart_is_closed_by_its_owner_table(app):
    """重启后登记表里留着的整理管线：进程里没有它了（ACTIVE 空）→ owner 说没了；结局问 workflow_runs。"""
    rid = "wfx1"
    with app.db.write() as c:
        c.execute("INSERT INTO workflow_runs(run_id,workflow,trigger,status,summary,started_at) VALUES(?,?,?,?,?,?)", (rid, "ideas", "manual", "failed", "断了", time.time()))
    j = native.put(app, "pipeline_step", f"wf:{rid}", label="ideas", claims=[], owner="familiar", stage="ideas")
    assert outcome.alive(app, j) is False
    assert outcome.of(app, j)[0] == R.FAILED


def test_run_center_status_has_only_the_registry_rows(app, monkeypatch):
    """runs.status 里没有旧的 runs 列表；行只有 jobs_ui，读登记表（登记了什么就列什么，没有登记的 owner 表不会被另拼一行）。"""
    monkeypatch.setattr(app.llm, "gate", SimpleNamespace(status=lambda: {}), raising=False)  # 假模型没有模型门
    phone_use._book(app, _run(run_id="ph9"))
    st = run_center.status(app)
    assert "runs" not in st
    assert [r["key"] for r in st["jobs_ui"]["rows"] if r["kind"] == "phone_task"] == ["ph9"]
    assert [j.key for j in run_center.live(app) if j.kind == "phone_task"] == ["ph9"]


def test_run_center_source_does_not_read_owner_tables():
    """run_center 不再直接读各 owner 的表 / 对象（回合、后台位、task_runs、子任务名额队列、管线表）：语法树里没有对 db / turns / subagents / background.active 的访问。"""
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(run_center))
    used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not ({"db", "turns", "subagents", "active", "waiting"} & used), used
