# LLM 任务管理器 · 步 7 T2 契约：统一等待规则切执行权（docs/design/task-system.md，开关 jobs.wait.authoritative，默认关）。
# J10（执行那一半）：四种等待状态各自按表处理，起点是 wait_since 不是 created_at；J11：等算力到期 expired + 原因 + 释放、0 = 不过期、热改生效。
# 切了之后只剩一套：R-05 的 expire_waiting 是对统一规则的转调，闸门 72 小时降级不再生效（只记一条告警）；开关关着时旧路径一字不变。
# T3（删旧函数体 / 旧键）不在这里，旧路径仍在，测试里守着「关着等于现状」。
from __future__ import annotations

import time

import pytest

from jobs_contract_helpers import resync

from pam.model import concurrency
from pam.base import design
from pam.initiative import proactive_settings as ps
from pam.jobs import registry as R
from pam.jobs import wait

H = 3600.0


@pytest.fixture
def env(app, monkeypatch):
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    app.job_manager.gate.tickets.clear()
    return app


def policy_hours(h):
    p = design.design_dir() / "policies/runs.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"[jobs.wait]\ncompute_expire_hours = {h}\n")


def mk(app, key, created_h, reason="等算力：share_daily", compute_h=None):
    """一条触发：created_h 小时前进来；compute_h 不为 None 时在闸门里有一张等算力的票，compute_h 小时前开始等。"""
    tid = app.proactive.record("event", key, title="他发来的消息")
    with app.db.write() as c:
        c.execute("UPDATE proactive_triggers SET reason=?, created_at=? WHERE trigger_id=?", (reason, time.time() - created_h * H, tid))
    if compute_h is not None:
        g = app.job_manager.gate
        assert g.request("proactive_judge", f"trg:{tid}", "x", rank="proactive") is True
        g.mark_compute(f"trg:{tid}", "share_daily")
        g.tickets[f"trg:{tid}"].compute_since = time.time() - compute_h * H
        g._save()  # 直接改了票的字段：重新投影进登记表
    return tid


def row(app, tid):
    return app.db.one("SELECT status, reason FROM proactive_triggers WHERE trigger_id=?", (tid,))


def ended(app):
    out = []
    app.job_manager.registry.listeners.append(lambda j, old, to: out.append((j.job_id, old, to, j.outcome_reason)) if to in R.TERMINAL else None)
    return out


def test_j11_expires_with_reason_from_wait_since_and_job_ends_expired(env):
    app, tr = env, env.proactive
    done = ended(app)
    old = mk(app, "a", created_h=26, compute_h=25)
    resync(app)
    j = app.job_manager.registry.get("card_gen", f"trg:{old}")
    assert j is not None and j.state == R.WAITING_COMPUTE and abs(j.wait_since - (time.time() - 25 * H)) < 5  # 起点是这一段等待开始的时刻
    assert tr.expire_waiting() == 1
    r = row(app, old)
    assert r["status"] == "expired" and "等了 24 小时" in r["reason"] and "share_daily" in r["reason"] and r["reason"].startswith("[quiet] ")
    assert f"trg:{old}" not in app.job_manager.gate.tickets and app.job_manager.gate.in_flight() == 0  # 释放
    exp = [d for d in done if d[0] == f"card_gen:trg:{old}"]
    assert exp and exp[-1][2] == R.EXPIRED and "等了 24 小时" in exp[-1][3]  # expired + 写明原因
    assert tr.expire_waiting() == 0  # 幂等


def test_j10_start_is_wait_since_not_created_at(env):
    app, tr = env, env.proactive
    long_ago_but_just_began = mk(app, "b", created_h=30, compute_h=2)   # 进来 30 小时、等算力才 2 小时
    began_long_ago = mk(app, "c", created_h=30, compute_h=25)
    assert tr.expire_waiting() == 1
    assert row(app, long_ago_but_just_began)["status"] == "queued" and row(app, began_long_ago)["status"] == "expired"


def test_j10_without_any_wait_start_falls_back_to_created_at(env):
    app, tr = env, env.proactive
    old, fresh = mk(app, "d", created_h=25), mk(app, "e", created_h=3)  # 没在闸门里等过：只能用进来的时刻（和旧规则一样）
    assert tr.expire_waiting() == 1
    assert row(app, old)["status"] == "expired" and row(app, fresh)["status"] == "queued"


def test_j10_queued_and_paused_never_expire(env, monkeypatch):
    app, tr = env, env.proactive
    queued = mk(app, "q", created_h=100, reason=None)   # 没写「等算力」（闸门里排队 / 前台让路）
    snoozed = mk(app, "s", created_h=100, reason=None)
    monkeypatch.setattr(ps, "snoozed_until", lambda a: time.time() + H)  # 静音 = paused(snoozed)，不是等算力
    assert tr.expire_waiting() == 0
    assert row(app, queued)["status"] == "queued" and row(app, snoozed)["status"] == "queued"


def test_j11_zero_means_never_and_hot_change_applies(env):
    app, tr = env, env.proactive
    tid = mk(app, "f", created_h=5, compute_h=5)
    policy_hours(4)
    assert tr.expire_waiting() == 1 and "等了 4 小时" in row(app, tid)["reason"]
    tid2 = mk(app, "g", created_h=500, compute_h=500)
    policy_hours("0 # 关")
    assert wait.hours() == 0 and tr.expire_waiting() == 0 and row(app, tid2)["status"] == "queued"


def test_old_override_keys_are_migrated_once_and_removed(app):
    """用户覆盖文件里的旧键：proactive.toml 的 24h 值搬进 [jobs.wait]，runs.toml 的 72h 降级键只去掉；每个旧键一条告警；第二次什么都不做。"""
    dd = design.design_dir() / "policies"
    dd.mkdir(parents=True, exist_ok=True)
    (dd / "proactive.toml").write_text("[triggers]\ncompute_wait_expire_hours = 6\nenabled = true\n")
    (dd / "runs.toml").write_text("[admission]\ncompute_wait_reassess_hours = 48\ntotal_factor = 3\n")
    done = wait.migrate_old_keys()
    assert sorted(done) == ["proactive.triggers.compute_wait_expire_hours", "runs.admission.compute_wait_reassess_hours"]
    import tomllib

    runs = tomllib.loads((dd / "runs.toml").read_text())
    assert runs["jobs"]["wait"]["compute_expire_hours"] == 6 and runs["admission"] == {"total_factor": 3}
    pro = tomllib.loads((dd / "proactive.toml").read_text())
    assert pro["triggers"] == {"enabled": True}
    assert wait.migrate_old_keys() == []
