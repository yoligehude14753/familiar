# 全量扫描·核心1（tasking / jobs / guard / runtime）的根治回归：
#   G1 命令里的数字写法主机（2130706433、0x7f000001、127.1、0）要按内网 / 本机处理，不能因为「纯数字不是主机」漏过；
#   G2 登记表落盘：排队 / 等算力的全存，在办的接续信息超上限时记告警，不能让在办的把排队的挤掉；
#   G3 定时任务认领后没走到开跑（等位被取消 / 出错）：认领不动下次时间，那一拍原样留着、排队的那次照常跑，不重复领。
# 运行：cd core && uv run pytest tests/test_scan1_tasking_jobs.py -q
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin
from pam.jobs.registry import MIRRORED, NO_DELEGATION, NO_PARENT, NO_SESSION, OWNER_FAMILIAR, SYSTEM_ORIGIN

import asyncio
import logging

import pytest

from conftest import mk
from pam.jobs import registry as R
from pam.store.db import now
from pam.tasking import lan_guard
from pam.tasking.tasks import Scheduler


# ---------- G1 ----------
@pytest.mark.parametrize("cmd", [
    "curl http://2130706433/", "curl http://0x7f000001/x", "curl 0177.0.0.1", "curl http://127.1/", "curl http://0/", "wget http://3232235777/",
])
def test_numeric_host_forms_are_local(cmd):
    assert asyncio.run(lan_guard.local_targets(cmd)), cmd
    assert lan_guard.local_only("exec.run", {"command": cmd})


@pytest.mark.parametrize("cmd", ["curl http://8.8.8.8/", "curl http://134744072/", "curl https://example.com:8443/x", "docker run -p 8080:80 x", "echo 12:30"])
def test_public_or_non_host_numbers_not_flagged(cmd):
    assert asyncio.run(lan_guard.local_targets(cmd)) == [], cmd


# ---------- G2 ----------
def test_persisted_keeps_every_queued_job_even_past_cap(monkeypatch):
    monkeypatch.setattr(R, "SAVE_CAP", 3)
    reg = R.Registry(None, now)
    for i in range(5):  # 先进来 5 个在办的，把「上限」占满
        reg.begin("loop_round", f"run{i}", state=R.RUNNING, counts=False, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    for i in range(4):
        reg.begin("loop_round", f"wait{i}", state=R.QUEUED, counts=False, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    out = reg.persisted()
    assert {f"loop_round:wait{i}" for i in range(4)} <= set(out)  # 排着的一个都不能丢
    assert sum(1 for v in out.values() if v.get("state") == R.RUNNING) == 3


def test_persisted_warns_when_continuation_truncated(monkeypatch, caplog):
    monkeypatch.setattr(R, "SAVE_CAP", 1)
    reg = R.Registry(None, now)
    for i in range(3):
        reg.begin("loop_round", f"run{i}", state=R.RUNNING, counts=False, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    with caplog.at_level(logging.WARNING, logger="pam.jobs"):
        reg.persisted()
    assert any("接续信息" in r.getMessage() for r in caplog.records)


# ---------- G3 ----------
@pytest.mark.asyncio
async def test_claimed_task_cancelled_before_start_keeps_its_slot(app, monkeypatch):
    t = now()
    jid = "heartbeat-trash-purge"
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=? WHERE job_id=?", (t, jid))
    sched = mk(app, Scheduler)
    rid = next(rid for rid in sched.claim(at=t) if app.db.one("SELECT job_id FROM task_runs WHERE run_id=?", (rid,))["job_id"] == jid)
    assert app.tasks.get(jid)["next_run_at"] == t  # 领取只领这一拍，下一周期等收尾再排

    async def boom(*a, **k):
        raise asyncio.CancelledError

    monkeypatch.setattr(app.background, "wait_clear", boom)
    monkeypatch.setattr(Scheduler, "yields", staticmethod(lambda t: True))
    with pytest.raises(asyncio.CancelledError):
        await sched._run(rid)
    assert app.tasks.get(jid)["next_run_at"] == t  # 还没开跑就被取消：这一拍原样留着，排队的那次照常跑
    assert app.db.one("SELECT status FROM task_runs WHERE run_id=?", (rid,))["status"] == "queued"
    sched.claim(at=t + 1)
    assert app.db.one("SELECT COUNT(*) AS n FROM task_runs WHERE job_id=?", (jid,))["n"] == 1  # 过期的这一拍不会再领出第二份


@pytest.mark.asyncio
async def test_started_task_not_unclaimed(app):
    t = now()
    jid = "heartbeat-trash-purge"
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=? WHERE job_id=?", (t, jid))
    sched = mk(app, Scheduler)
    rid = next(rid for rid in sched.claim(at=t) if app.db.one("SELECT job_id FROM task_runs WHERE run_id=?", (rid,))["job_id"] == jid)
    await sched._run(rid)
    assert app.tasks.get(jid)["next_run_at"] > t  # 跑完由 tasks.run 排了下一次，没被改回过期时间


# ---------- G4 ----------
def _tool_grant(app, scope_type, scope_id):
    from pam.store.db import new_id

    with app.db.write() as c:
        c.execute("INSERT INTO grants(grant_id,tool,effect,scope_kind,scope_value,lifetime,session_id,source_approval,created_at,scope_type,scope_id)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?)", (new_id("grt"), "message.use", "allow", "tool", "", "session", None, None, now(), scope_type, scope_id))


def test_task_scoped_grant_without_id_never_matches_everything(app):
    from pam.base.tool_api import Tool, ToolContext

    tool = Tool("message.use", "x", {"type": "object"}, None, approval="ask")
    _tool_grant(app, "turn", None)  # 只对「某一件事」的授权，却没有记下是哪一件
    _tool_grant(app, "weird", None)  # 不认识的范围
    ctx = ToolContext(app=app, turn_id=None, session_id=None, origin=Origin.CHAT, allow=ALLOW_ALL) if "app" in ToolContext.__dataclass_fields__ else ToolContext(session_id=None, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    assert app.sentinel.match_grant(tool, {}, None, ctx) is None
    assert app.sentinel.match_grant(tool, {}, None, None) is None
