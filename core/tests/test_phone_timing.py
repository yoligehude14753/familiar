# 手机任务每步耗时进任务记录（phone_timing，docs/design/phone-speed.md「每步耗时进任务记录」）：
#   - phone.task.progress 带上来的 timings（手机 trace 那几行，带 t 分段）追加到数据目录 phone-runs/<run_id>/steps.jsonl，脏数据丢掉、有上限；
#   - 结果里没带完的 timings 也收下，trace.json 带 timing 汇总（模型 / 上传和线路 / 采集 / 等待 / 动作 / 审批），给模型的结果里不带 timings；
#   - 等画面落定的阈值（[phone_settle]）和没人看时每步传不传画面（[phone_frames]）在 policy 里，随 phone.task 下发，越界 / 认不出的用默认。
# 跑：uv run pytest tests/test_phone_timing.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import json

import pytest

from pam.datalife import cascade
from pam.base import design
from pam.phone import llm_proxy, phone_tasks, phone_timing, phone_use
from pam.entry.rpc import Rpc
from pam.base.tool_api import ToolContext


class Conn:
    def __init__(self, node_ids):
        self.node_ids = set(node_ids)
        self.who = {}


class Job:
    def done(self):
        return False


@pytest.fixture
def on(app):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    return app


def mk():
    run = phone_use.Run(token="t1", run_id="prun_time", node_id="phone-1", goal="查一下车次", ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    run.job = Job()
    phone_use.RUNS["t1"] = run
    llm_proxy.GRANTS["t1"] = llm_proxy.Grant("phone-1", "main", "phone.task", expires=9e12)
    return run


def row(step, action="点「预订」", **t):
    return {"engine": "s1", "step": step, "ts_ms": 1000 * step, "action": action, "result": "sent", "ms": sum(t.values()), "t": t}


def test_rows_are_cleaned_and_capped(on):
    assert phone_timing.add(on, "prun_x", [row(1, read=10), {"no": "step"}, "junk", {"step": True}, row(2, read=5)]) == 2
    got = phone_timing.rows(on, "prun_x")
    assert [r["step"] for r in got] == [1, 2] and got[0]["t"] == {"read": 10}
    assert phone_timing.add(on, "prun_x", None) == 0 and phone_timing.add(on, "prun_x", []) == 0
    phone_timing.add(on, "prun_y", [row(i, read=1) for i in range(phone_timing.MAX_FILE_ROWS + 50)])
    phone_timing.add(on, "prun_y", [row(1, read=1)])
    assert len(phone_timing.rows(on, "prun_y")) == min(phone_timing.MAX_ROWS, phone_timing.MAX_FILE_ROWS) + 1


def test_summary_splits_model_link_wait():
    s = phone_timing.summary([
        row(1, read=300, model=5000, core_model_ms=4200, act=200, settle=700),
        row(2, action="等 1 秒", read=100, model=0, settle=3000, wait=3000),
        row(3, read=100, model=2000, core_model_ms=1500, reask=1),
        {"step": 4, "action": "旧行没有分段"},
    ])
    assert s["steps"] == 3 and s["model_ms"] == 5700 and s["roundtrip_ms"] == 7000 and s["link_ms"] == 1300
    assert s["read_ms"] == 500 and s["wait_ms"] == 3700 and s["act_ms"] == 200 and s["waits"] == 1 and s["reasks"] == 1
    line = phone_timing.line(s)
    assert line.startswith("3 步") and "模型 5.7 s" in line and "上传和线路 1.3 s" in line and "等待 3.7 s" in line


async def test_progress_and_result_timings_land_in_trace(on, monkeypatch):
    run = mk()
    phone_tasks.record(on, run.run_id, "phone-1", "main", "chat", run.goal, None)  # 手机任务账先有这一件（记账找不到行时报错，方案03）
    monkeypatch.setattr(on.bus, "emit_ephemeral", lambda t, p: None)
    await Rpc(on, background=lambda c: None).call(
        "phone.task.progress", {"run_token": "t1", "step": 1, "text": "点「预订」", "timings": [row(1, read=200, model=3000, core_model_ms=2500)]}, Conn({"phone-1"}))
    out = phone_use._save(on, run, {"outcome": "done", "answer": "G1 有票", "steps": 2, "steps_log": ["1. 点「预订」"],
                                    "timings": [row(2, read=100, model=1000, core_model_ms=900, settle=400)]})
    assert "timings" not in out and "trace_file" not in out
    trace = json.loads((cascade.phone_run_dir(on, "prun_time") / "trace.json").read_text(encoding="utf-8"))
    assert trace["timing"]["steps"] == 2 and trace["timing"]["model_ms"] == 3400 and trace["timing"]["wait_ms"] == 400
    assert [r["step"] for r in phone_timing.rows(on, "prun_time")] == [1, 2]


def test_settle_and_frames_come_from_policy(monkeypatch):
    assert phone_use.settle_policy() == {"poll_ms": 350, "stable_cap_ms": 2500, "load_cap_ms": 8000, "quiet_ms": 700}
    assert phone_use.frames_policy() == {"unmetered": "every_step", "metered": "key_steps"}
    over = {"phone_settle.poll_ms": 500, "phone_settle.load_cap_ms": 99999, "phone_frames.metered": "none", "phone_frames.unmetered": "sometimes"}
    orig = design.Policy.get
    monkeypatch.setattr(design.Policy, "get", lambda p, k, d=None: over[k] if p.domain == "tools" and k in over else orig(p, k, d))
    s = phone_use.settle_policy()
    assert s["poll_ms"] == 500 and s["load_cap_ms"] == 8000  # 越界的用默认
    assert phone_use.frames_policy() == {"unmetered": "every_step", "metered": "none"}


def test_settle_signal_and_capture_costs_survive_trace_normalization():
    r = row(1, settle=450, tree_ms=25, shot_ms=120)
    r["t"]["settle_by"] = "tree"
    got = phone_timing._row(r)
    assert got["t"]["settle_by"] == "tree"
    assert got["t"]["tree_ms"] == 25 and got["t"]["shot_ms"] == 120
