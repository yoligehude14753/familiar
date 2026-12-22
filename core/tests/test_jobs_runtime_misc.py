# 缺口补扫 G1：jobs / runtime 里前几轮没精读的几处（每组一条触发、一条不误伤）。
import asyncio
import types

import pytest
from pam.jobs import pipeline
from pam.jobs.pipeline import Workflow, coerce_shape, validate
from pam.runtime import nesting


# ---- G1 联合类型含 null：非空值也被放过 ----
def test_union_with_null_rejects_wrong_type():
    sch = {"type": ["string", "null"]}
    assert validate(5, sch)
    assert validate({"a": 1}, sch)
    assert validate(5, {"type": "null"})


def test_union_with_null_still_accepts_valid():
    sch = {"type": ["string", "null"]}
    assert validate(None, sch) == [] and validate("x", sch) == []
    assert validate(None, {"type": "null"}) == []


# ---- G2 模型把整数字段交成 "NaN" / "inf"：coerce_shape 抛异常整步崩 ----
@pytest.mark.parametrize("bad", ["NaN", "nan", "inf", "-Infinity"])
def test_coerce_nonfinite_string_is_left_for_validate(bad):
    out = coerce_shape(bad, {"type": "integer"})
    assert out == bad
    assert validate(out, {"type": "integer"})


def test_coerce_numeric_strings_still_work():
    assert coerce_shape("3", {"type": "integer"}) == 3
    assert coerce_shape(" 2.5 ", {"type": "number"}) == 2.5


# ---- G3 超时回收后晚到的 end() 不能把失败改回成功 ----
async def test_late_end_does_not_overwrite_reaped_run(app):
    wf = Workflow(app, "memory_review", "manual")
    wf.fail("超时：回收", reason="timeout")
    res = wf.end("ok", "做完了")
    row = app.db.one("SELECT status, reason_code FROM workflow_runs WHERE run_id=?", (wf.run_id,))
    assert row["status"] == "failed" and row["reason_code"] == "timeout"
    assert res.get("late") is True


async def test_normal_end_still_records_success(app):
    wf = Workflow(app, "memory_review", "manual")
    res = wf.end("ok", "好了")
    row = app.db.one("SELECT status FROM workflow_runs WHERE run_id=?", (wf.run_id,))
    assert row["status"] == "succeeded" and not res.get("late")
    assert wf.run_id not in pipeline.ACTIVE


# ---- G4 「忘掉」卡停在 forgetting（进程被杀）：没按钮也删不掉 ----
def _forget_card(app, state):
    p = app.presentations.create("forget", {"plan_id": "pl_x", "status": "pending", "categories": [], "expires_at": 1}, None)
    app.presentations._update_state(app.presentations.get(p["presentation_id"]), state)
    return p["presentation_id"]


def test_recover_puts_stuck_forgetting_card_back_to_failed(app):
    from pam.tasking import forget_card

    stuck = _forget_card(app, {"status": "forgetting"})
    assert forget_card.recover(app, app.db) == 1
    assert app.presentations.get(stuck)["state"]["status"] == "failed"
    assert forget_card.recover(app, app.db) == 0


def test_recover_leaves_other_cards_alone(app):
    from pam.tasking import forget_card

    done = _forget_card(app, {"status": "forgotten"})
    pend = _forget_card(app, {})
    assert forget_card.recover(app, app.db) == 0
    assert app.presentations.get(done)["state"]["status"] == "forgotten"
    assert app.presentations.get(pend)["state"].get("status") in (None, "")


# ---- G5 限额里 cpu_quota 写成 nan / 0 / 负数 ----
@pytest.mark.parametrize("v", ["nan", "0", "-5", "0%", "inf"])
def test_cpu_quota_nonsense_means_unlimited(v):
    assert nesting.parse_limits({"cpu_quota": v})["cpu_quota"] is None


def test_cpu_quota_sane_values_kept():
    assert nesting.parse_limits({"cpu_quota": "150%"})["cpu_quota"] == 150.0
    assert nesting.parse_limits({"cpu_quota": "50"})["cpu_quota"] == 50.0


# ---- G7 Windows 写法的凭证路径（反斜杠）：以前一个也认不出 ----
@pytest.fixture
def as_windows(monkeypatch):
    import ntpath
    import types

    from pam.guard import credpaths

    monkeypatch.setattr(credpaths, "os", types.SimpleNamespace(path=ntpath))
    return credpaths


@pytest.mark.parametrize("p", [r"C:\Users\a\.ssh\id_rsa", r"C:\Users\a\.aws\credentials", "C:/Users/a/.ssh/id_rsa",
                               r"C:\Users\a\AppData\Local\Google\Chrome\User Data\Default\Login Data",
                               r"C:\Users\a\Documents\1Password\vault.txt"])
def test_windows_style_credential_paths_denied(as_windows, p):
    assert as_windows.denied(p, r"C:\Users\a")


@pytest.mark.parametrize("p", [r"C:\Users\a\notes.txt", r"C:\Users\a\Documents\plan.docx", r"C:\Users\a\.sshfake\readme.txt"])
def test_windows_style_normal_paths_not_denied(as_windows, p):
    assert not as_windows.denied(p, r"C:\Users\a")


# ---- G8 等位的任务被取消：排队票不能留成幽灵 ----
async def test_cancelled_waiter_leaves_no_ticket(app):
    from pam.jobs import admission

    gate = app.job_manager.gate
    key = "gap:waiter"

    def fake(kind, k, label, rank, sid):  # 总是排队
        gate.tickets[k] = admission.Ticket(kind, k, label, admission.IDLE, admission.WAITING, 0.0)
        return False

    gate._request = fake
    t = asyncio.ensure_future(gate.admit("ingest", key, "x"))
    await asyncio.sleep(0.05)
    assert key in gate.tickets
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert key not in gate.tickets


async def test_cancel_does_not_touch_other_or_running_tickets(app):
    from pam.jobs import admission

    gate = app.job_manager.gate
    gate.tickets["gap:held"] = admission.Ticket("ingest", "gap:held", "h", admission.IDLE, admission.HELD, 0.0)
    gate._request = lambda kind, k, label, rank, sid: (gate.tickets.__setitem__(k, admission.Ticket(kind, k, label, admission.IDLE, admission.WAITING, 0.0)), False)[1]
    t = asyncio.ensure_future(gate.admit("ingest", "gap:w2", "x"))
    await asyncio.sleep(0.05)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert "gap:held" in gate.tickets and "gap:w2" not in gate.tickets


# ---- G9 运行中心某一块读不出来：不静默，但每分钟最多写一次 ----
def test_run_center_block_failure_is_logged_once_per_minute(app, monkeypatch, caplog):
    from pam.jobs import run_center

    run_center._warned.clear()
    monkeypatch.setattr(app.llm, "gate", types.SimpleNamespace(status=lambda: {}), raising=False)
    monkeypatch.setattr(app.job_manager.gate, "status", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    with caplog.at_level("WARNING", logger="pam.jobs"):
        run_center.status(app)
        run_center.status(app)
    assert sum("读闸门状态出错" in r.getMessage() for r in caplog.records) == 1


def test_run_center_status_normal_has_no_warning(app, monkeypatch, caplog):
    from pam.jobs import run_center

    run_center._warned.clear()
    monkeypatch.setattr(app.llm, "gate", types.SimpleNamespace(status=lambda: {}), raising=False)
    with caplog.at_level("WARNING", logger="pam.jobs"):
        out = run_center.status(app)
    assert "gate" in out and not any("运行中心" in r.getMessage() for r in caplog.records)


# ---- G10 后台命令登记表只增不减 ----
def _fake_item(i, status="succeeded", delivered=True):
    return {"proc_id": f"p{i}", "status": status, "delivered": delivered, "finished_at": float(i), "started_at": float(i)}


def test_finished_delivered_items_are_evicted_beyond_cap(app):
    from pam.runtime import procs

    p = app.procs
    p.items.clear()
    for i in range(procs.FINISHED_KEEP + 30):
        p.items[f"p{i}"] = _fake_item(i)
    p.items["run"] = _fake_item(9999, "running", False)
    p.items["undelivered"] = _fake_item(0, "succeeded", False)
    assert p._evict() == 30
    assert "p0" not in p.items and f"p{procs.FINISHED_KEEP + 29}" in p.items
    assert "run" in p.items and "undelivered" in p.items


def test_evict_noop_under_cap(app):
    p = app.procs
    p.items.clear()
    for i in range(5):
        p.items[f"p{i}"] = _fake_item(i)
    assert p._evict() == 0 and len(p.items) == 5


def test_boot_table_has_forget_cards_step_and_it_reaches_recover(app, monkeypatch):
    from pam.jobs import boot

    called = []
    monkeypatch.setattr(app.forget, "recover_cards", lambda: called.append(1) or 0)
    boot._forget_cards(types.SimpleNamespace(app=app))
    assert called == [1]
    boot._forget_cards(types.SimpleNamespace(app=types.SimpleNamespace()))  # 没有 forget 服务时不炸
