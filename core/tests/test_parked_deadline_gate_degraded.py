# B 类拍板·批次 1 的回归：
#   B1 停在等人的任务（parked / awaiting_user / paused）统一盖截止、到点由一个入口收成过期并同步 owner；
#   B3 准入闸门自己出错放行时，置可见的「降级中」状态（放行行为不变）；
#   B3' RPC 内部错误只回统一人话 + 编号，异常类名 / 原文只进日志。
# 运行：cd core && PYTHONPATH=src:../diary/src uv run pytest tests/test_parked_deadline_gate_degraded.py -q
from __future__ import annotations

from pam.jobs.registry import MIRRORED, NO_DELEGATION, NO_PARENT, NO_SESSION, OWNER_FAMILIAR, SYSTEM_ORIGIN

import logging
from types import SimpleNamespace

import pytest

from pam.base.rpc_base import Route, RpcError
from pam.jobs import expiry
from pam.jobs import registry as R
from pam.jobs.admission import Admission
from test_gateway import client, connect, login  # noqa: F401  client 是 fixture


class Clock:
    def __init__(self, t: float = 2_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def jm(app):
    clock = Clock()
    m = app.job_manager
    m.clock = clock
    m.registry.clock = clock
    return m


# ---------- B1：统一截止 ----------
def test_parked_job_gets_deadline_and_expires_through_one_entry(app, jm, monkeypatch):
    reg = jm.registry
    j = reg.begin("loop_round", "w1", state=R.RUNNING, counts=False, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    assert j.deadline_at == 0.0
    reg.transition(j, R.PARKED, "", "needs_user")
    assert j.deadline_at == pytest.approx(jm.clock() + 7 * 86400)  # 默认 7 天
    seen = []
    monkeypatch.setitem(expiry._closers, "loop_round", lambda a, job, why: seen.append((job.job_id, why)))
    jm.clock.t += 7 * 86400 - 1
    assert expiry.sweep(app, app.job_manager) == 0 and j.live  # 没到点：不动
    jm.clock.t += 2
    assert expiry.sweep(app, app.job_manager) == 1
    assert j.state == R.EXPIRED and j.outcome == R.EXPIRED and j.outcome_reason
    assert j.job_id not in reg.jobs
    assert seen and seen[0][0] == "loop_round:w1" and "7" in seen[0][1]  # owner 的收尾被叫到，原因里写了天数
    assert expiry.sweep(app, app.job_manager) == 0  # 终态不会再收一次，owner 也不会再被叫


@pytest.mark.parametrize("state", [R.AWAITING_USER, R.PAUSED])
def test_every_waiting_state_shares_the_same_deadline(app, jm, state):
    reg = jm.registry
    j = reg.begin("loop_round", f"s-{state}", state=R.RUNNING, counts=False, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.transition(j, state)
    assert j.deadline_at > jm.clock()
    jm.clock.t += 8 * 86400
    assert expiry.sweep(app, app.job_manager) == 1 and j.state == R.EXPIRED


def test_running_queued_jobs_never_expire_and_leaving_wait_clears_deadline(app, jm):
    reg = jm.registry
    run = reg.begin("loop_round", "run", state=R.RUNNING, counts=False, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    que = reg.begin("loop_round", "que", state=R.QUEUED, counts=False, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    park = reg.begin("loop_round", "park", state=R.RUNNING, counts=False, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.transition(park, R.PARKED)
    reg.transition(park, R.RUNNING)  # 他回话了：接着做，截止清掉
    assert run.deadline_at == que.deadline_at == park.deadline_at == 0.0
    jm.clock.t += 365 * 86400
    assert expiry.sweep(app, app.job_manager) == 0
    assert all(x.live for x in (run, que, park))


def test_expire_disabled_when_configured_zero(app, jm, monkeypatch):
    monkeypatch.setattr(R, "wait_expire_s", lambda: 0.0)
    j = jm.registry.begin("loop_round", "z", state=R.PARKED, counts=False, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    assert j.deadline_at == 0.0
    jm.clock.t += 365 * 86400
    assert expiry.sweep(app, app.job_manager) == 0 and j.live


def test_expired_delegated_root_marks_its_card_failed_with_reason(app, jm, monkeypatch):
    calls = []
    monkeypatch.setattr(app, "proactive_exits", SimpleNamespace(_set_run=lambda iid, st, note=None, refs=None: calls.append((iid, st, note))), raising=False)
    j = jm.registry.begin("delegated", "cf:item1", state=R.PARKED, counts=False, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    jm.clock.t += 8 * 86400
    assert expiry.sweep(app, app.job_manager) == 1
    assert calls == [("item1", "failed", j.outcome_reason)] and j.state == R.EXPIRED


def test_owner_closer_failure_does_not_leave_job_alive(app, jm, monkeypatch, caplog):
    def boom(a, job, why):
        raise RuntimeError("owner 坏了")

    monkeypatch.setitem(expiry._closers, "loop_round", boom)
    j = jm.registry.begin("loop_round", "bad", state=R.PARKED, counts=False, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    jm.clock.t += 8 * 86400
    with caplog.at_level(logging.WARNING, logger="pam.jobs"):
        assert expiry.sweep(app, app.job_manager) == 1
    assert j.state == R.EXPIRED and "收尾出错" in caplog.text


def test_wait_expire_config_is_registered():
    from pam.conf import config_table

    v = config_table.var("PAM_JOB_WAIT_EXPIRE_S")
    assert v and v["default"] == "7d" and config_table.typed("PAM_JOB_WAIT_EXPIRE_S", v["default"]) == 7 * 86400


# ---------- B3：闸门降级可见 ----------
@pytest.fixture
def gate(app):
    clock = Clock()
    g = app.job_manager.gate
    g.clock = clock
    g.tickets.clear()
    return g


def test_gate_fault_sets_visible_degraded_state_and_still_admits(gate, app, monkeypatch, caplog):
    def boom(self):
        raise RuntimeError("坏了")

    assert gate.status()["degraded"] is None  # 平时看不到
    monkeypatch.setattr(Admission, "capacity", boom)
    with caplog.at_level(logging.WARNING, logger="pam.task_gate"):
        assert all(gate.request("loop", f"x{i}", "x") is True for i in range(12))  # 放行行为不变
    monkeypatch.undo()
    d = gate.degraded()
    assert d and d["count"] == 12 and d["text"]
    assert "降级中第 12 次" in caplog.text
    assert gate.status()["degraded"]["count"] == 12  # runs.status.gate 里可见
    from pam.jobs import ui as jobs_ui

    n = jobs_ui.payload(app)["notice"]  # 运行中心的行里也有一条
    assert n["kind"] == "gate_degraded" and n["count"] == 12 and n["text"] == d["text"]


def test_gate_degraded_text_is_user_language_both_ways_without_internal_words(gate, app):
    from pam.base import locale as i18n

    for lang in ("zh", "en"):
        text = i18n.t("gate.degraded", lang)
        assert text and "Core" not in text and "gate" not in text.lower()
    assert i18n.t("gate.degraded", "zh") != i18n.t("gate.degraded", "en")


def test_healthy_request_clears_degraded_and_it_times_out(gate, monkeypatch):
    real = Admission._request
    monkeypatch.setattr(Admission, "_request", lambda self, *a: (_ for _ in ()).throw(RuntimeError("x")))
    gate.request("loop", "a", "a")
    assert gate.degraded() is not None
    monkeypatch.setattr(Admission, "_request", real)
    gate.request("loop", "b", "b")  # 问询走通了：闸门是好的
    assert gate.degraded() is None
    monkeypatch.setattr(Admission, "_request", lambda self, *a: (_ for _ in ()).throw(RuntimeError("x")))
    gate.request("loop", "c", "c")
    assert gate.degraded() is not None
    gate.clock.t += 601  # 之后一直没人问：不能永远挂着「降级中」
    assert gate.degraded() is None


def test_no_degraded_notice_when_gate_is_fine(gate, app):
    from pam.jobs import ui as jobs_ui

    gate.request("loop", "ok", "ok")
    assert "notice" not in jobs_ui.payload(app)
    assert gate.status()["degraded"] is None


# ---------- B3'：RPC 内部错误不带异常原文 ----------
async def test_internal_error_returns_plain_text_and_logs_details(client, app, caplog):
    async def boom(p, conn):
        raise RuntimeError("secret_table_xyz is missing")

    client.gw.rpc.register([Route("test.boom", boom, owner="U25-entry-shell", kind="read")])
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    with caplog.at_level(logging.ERROR):
        res = await w.req("test.boom")
    e = res["error"]
    assert res["ok"] is False and e["code"] == "internal"
    assert "RuntimeError" not in e["message"] and "secret_table_xyz" not in e["message"] and "Error" not in e["message"]
    assert e["message"] and e["ref"]
    assert any("secret_table_xyz" in r.getMessage() or "secret_table_xyz" in str(r.exc_info) for r in caplog.records)
    assert any(e["ref"] in r.getMessage() for r in caplog.records)  # 日志里按编号对得上


async def test_expected_rpc_errors_keep_their_own_message(client, app):
    async def nope(p, conn):
        raise RpcError("not_found", "没有这个会话")

    client.gw.rpc.register([Route("test.nope", nope, owner="U25-entry-shell", kind="read")])
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    res = await w.req("test.nope")
    assert res["error"] == {"code": "not_found", "message": "没有这个会话"}


async def test_builtin_exceptions_mapped_to_codes_do_not_leak_english_text(client, app, caplog):
    async def key(p, conn):
        return {"x": {}["session_secret_id"]}

    async def typ(p, conn):
        return 1 + "a"

    async def human(p, conn):
        raise ValueError("要 job_id，或 kind + key")

    client.gw.rpc.register([Route(n, f, owner="U25-entry-shell", kind="read") for n, f in (("test.key", key), ("test.typ", typ), ("test.human", human))])
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    with caplog.at_level(logging.INFO):
        k, t, h = (await w.req("test.key"))["error"], (await w.req("test.typ"))["error"], (await w.req("test.human"))["error"]
    assert k["code"] == "not_found" and "session_secret_id" not in k["message"]
    # 不带中文原话的 TypeError：C6-02 起统一回 bad_request（不再冒充 internal），但只给中文泛化说明、不回原文
    assert t["code"] == "bad_request" and "unsupported operand" not in t["message"] and "str" not in t["message"]
    assert h == {"code": "bad_request", "message": "要 job_id，或 kind + key"}  # 处理函数故意写给用户的中文原话照回
    assert "session_secret_id" in caplog.text and "unsupported operand" in caplog.text  # 原文只在日志里


def test_wait_expire_reads_the_configured_value_after_wiring(app, jm, monkeypatch):
    """装配把配置表 PAM_JOB_WAIT_EXPIRE_S 接给登记表：写 2d 就是 2 天，不是默认 7 天。"""
    from pam.runtime import vars as runtime_vars

    assert R.wait_expire_s() == 7 * 86400  # 没写：默认 7 天
    monkeypatch.setattr(runtime_vars, "resolve", lambda name, legacy_env=None, app=None: 2 * 86400.0)
    j = jm.registry.begin("loop_round", "cfg", state=R.PARKED, counts=False, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    assert j.deadline_at == pytest.approx(jm.clock() + 2 * 86400)
