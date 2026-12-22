# LLM 任务管理器 · 步 7 契约：等算力（docs/design/task-system.md；开关 jobs.card.compute_probe / jobs.card.merge_waiting，默认关）。
# J17：算力类错误 → waiting_compute、失败次数不加、只占 jobs；探针期间每个退避窗口至多一次尝试；恢复后按队列顺序放行；fp 相同才合并，不同 fp 不并。
from __future__ import annotations

import json
import time

import pytest
from jobs_contract_helpers import set_flags, resync

from pam.model import concurrency
from pam.jobs import card, consts, probe
from pam.jobs import registry as R
from pam.model.llm import LLMError

H = 3600.0


@pytest.fixture
def env(app, monkeypatch):
    set_flags(monkeypatch, observe=True, card__one_job=True, card__compute_probe=True, card__merge_waiting=True)
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    app.job_manager.gate.tickets.clear()
    app.clock_now = NOW = [time.time()]
    monkeypatch.setattr(probe, "clock", lambda: NOW[0])
    return app


def rec(app, key, ago=0.0, title=None, detail="", refs=None):
    tid = app.proactive.record("event", key, title=title or f"他发来的{key}", detail=detail, refs=refs or [])
    with app.db.write() as c:
        c.execute("UPDATE proactive_triggers SET created_at=? WHERE trigger_id=?", (time.time() - ago, tid))
    return tid


def fake_judge(monkeypatch, tr, down: dict, calls: list):
    """判断：down['on'] 时报「朋友额度用完」这类算力错误（和真 judge 一样写「等算力：…」、不加失败次数）；否则判成「不出声」。"""
    async def judge(self, t, replay=None):
        calls.append(t["trigger_id"])
        if down["on"]:
            with self.db.write() as c:
                c.execute("UPDATE proactive_triggers SET reason=? WHERE trigger_id=?", (f"{consts.WAIT_COMPUTE}share_daily", t["trigger_id"]))
            return {"trigger_id": t["trigger_id"], "outcome": "wait", "reason": "share_daily"}
        return self._quiet(t, "没什么要说的")

    monkeypatch.setattr(type(tr), "judge", judge)


def state(app, tid):
    resync(app)
    j = app.job_manager.registry.get("card_gen", f"trg:{tid}")
    return j


async def test_compute_error_is_waiting_compute_not_a_failure_and_holds_only_jobs(app, fake_llm, monkeypatch):
    set_flags(monkeypatch, observe=True, card__one_job=True)
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.job_manager.gate.tickets.clear()
    tr = app.proactive
    tid = rec(app, "a")
    fake_llm.responder = lambda m, role, tools: (_ for _ in ()).throw(LLMError("share_daily", None, "share_daily"))
    for _ in range(3):
        app.db.kv_set("jobs.card.probe", "{}")  # 算力探针一直开着：这里要的是「每一遍真的试了」，所以每遍前清掉退避窗口
        assert (await tr.process())["results"][0]["outcome"] == "wait"
    r = app.db.one("SELECT status, attempts, reason FROM proactive_triggers WHERE trigger_id=?", (tid,))
    assert r["status"] == "queued" and not r["attempts"] and r["reason"].startswith("等算力")  # 失败次数不加
    j = state(app, tid)
    assert j.state == R.WAITING_COMPUTE and set(app.job_manager.registry.holds(j)) <= {"jobs"}  # 只占 jobs，不占模型 / 后台位


async def test_probe_one_try_per_backoff_window_then_resume_in_queue_order(env, monkeypatch):
    app, tr, calls, down = env, env.proactive, [], {"on": True}
    fake_judge(monkeypatch, tr, down, calls)
    ids = [rec(app, f"p{i}", ago=100 - i) for i in range(4)]  # 按进来的先后：p0 最早
    await tr.process()
    assert calls == [ids[0]]  # 队首探路，一次
    st = json.loads(app.db.kv_get(probe.KV))
    assert st["interval"] == 60
    parked = app.db.all("SELECT trigger_id, reason FROM proactive_triggers WHERE status='queued' AND work_id IS NULL")
    assert len(parked) == 4 and all(p["reason"].startswith("等算力") for p in parked)  # 其余的记成等算力，不是悄悄挂着
    await tr.process()
    app.clock_now[0] += 30
    await tr.process()
    assert calls == [ids[0]]  # 窗口里一次都不再试
    app.clock_now[0] += 31  # 窗口到了：又只探一次，退避翻倍
    await tr.process()
    assert calls == [ids[0], ids[0]] and json.loads(app.db.kv_get(probe.KV))["interval"] == 120
    for _ in range(8):  # 一直不恢复：封顶 probe_max_s
        app.clock_now[0] += 3600
        await tr.process()
    assert json.loads(app.db.kv_get(probe.KV))["interval"] == 1800
    down["on"] = False  # 恢复
    app.clock_now[0] += 3600
    calls.clear()
    await tr.process()
    assert calls == ids and probe.state(app) == {}  # 探针判成了，剩下的按队列顺序接着判，退避清掉
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_triggers WHERE status='queued' AND work_id IS NULL")["n"] == 0


async def test_probe_does_not_apply_to_manual_limited_run(env, monkeypatch):
    app, tr, calls, down = env, env.proactive, [], {"on": True}
    fake_judge(monkeypatch, tr, down, calls)
    rec(app, "m0")
    await tr.process()
    n = len(calls)
    await tr.process(limit=1)  # 他手动点「立即运行」：不受窗口拦
    assert len(calls) == n + 1



async def test_merge_only_when_content_is_identical_and_counts_on_the_earliest(env, monkeypatch):
    app, tr = env, env.proactive
    a = rec(app, "k1", ago=50, title="他发来：明天开会", detail="十点", refs=["m:1"])
    b = rec(app, "k2", ago=40, title="他发来：明天开会", detail="十点", refs=["m:1"])      # 完全一样（key 不同）
    c = rec(app, "k3", ago=30, title="他发来：明天开会", detail="十一点", refs=["m:1"])   # 详情不同：不并
    d = rec(app, "k4", ago=20, title="他发来：明天开会", detail="十点", refs=["m:2"])     # 引用不同：不并
    e = rec(app, "k5", ago=10, title="他发来：明天开会", detail="十点", refs=["m:1"])     # 又一条一样的
    with app.db.write() as cx:
        cx.execute("UPDATE proactive_triggers SET reason='等算力：share_daily'")
    resync(app)
    ends = []
    app.job_manager.registry.listeners.append(lambda j, old, to: ends.append((j.job_id, to, j.merged_into, j.outcome_reason)) if to in R.TERMINAL else None)
    from pam.jobs import wait

    assert wait.merge_waiting(tr) == 2
    st = {t: app.db.one("SELECT status, reason FROM proactive_triggers WHERE trigger_id=?", (t,)) for t in (a, b, c, d, e)}
    assert [st[t]["status"] for t in (a, c, d)] == ["queued"] * 3 and st[b]["status"] == st[e]["status"] == "merged"
    assert card.MERGED_PREFIX in st[b]["reason"] and f"trg:{a}" in st[b]["reason"]
    assert {(x[0], x[1], x[2]) for x in ends} == {(f"card_gen:trg:{b}", R.MERGED, f"card_gen:trg:{a}"), (f"card_gen:trg:{e}", R.MERGED, f"card_gen:trg:{a}")}
    assert app.job_manager.registry.get("card_gen", f"trg:{a}").merged_n == 2  # 计数 +1 +1
    assert wait.merge_waiting(tr) == 0  # 幂等
