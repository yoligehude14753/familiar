"""年报并发合并/重入与脱敏回归（只用 tmp_path 合成数据，不读真实记录、不联网、不调模型）。

守的事：
- 同授权、同年度、同语言、同一请求意图的真重叠在途工作只跑一次；等待者不拿着报告锁/全局登记锁；
- 完成后立刻摘掉不缓存旧结果；较新状态、不同可见范围、删除/恢复/权限变化都不复用旧结果；
- 失败清理干净，新请求可重试；旧报告只读查看不被阻塞；
- 合并后的结果仍按各自范围做过遗忘词脱敏。
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import pam.annual_report as annual_report_pkg
from pam.annual_report import census as census_mod
from pam.annual_report import rpc
from pam.annual_report.familiar_context import FamiliarContext
from pam.jobs import bg as jobs_bg

from .test_rpc_jobs_v5 import fake_app as jobs_fake_app
from .test_rpc_v33 import CENSUS, fake_app, install

YEAR = 2026


def _wait(event: threading.Event, timeout: float = 5.0) -> None:
    assert event.wait(timeout), "同步点超时（并发路径可能挂死或错误地占着锁）"


def _claim_watch(monkeypatch, module, follower_event: threading.Event, prefix: str = "_flight_claim"):
    original = getattr(module, prefix)

    def wrapped(key, *args, **kwargs):
        result = original(key, *args, **kwargs)
        if result[0] == "follower":
            follower_event.set()
        return result

    monkeypatch.setattr(module, prefix, wrapped)
    return original


def _run_many(targets):
    results: list[object] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def runner(fn):
        try:
            value = fn()
        except BaseException as exc:  # noqa: BLE001 - 测试要把异常收上来断言
            with lock:
                errors.append(exc)
        else:
            with lock:
                results.append(value)

    threads = [threading.Thread(target=runner, args=(fn,)) for fn in targets]
    for thread in threads:
        thread.start()
    return threads, results, errors


def _join(threads):
    for thread in threads:
        thread.join(5.0)
        assert not thread.is_alive(), "工作线程超时未结束"


# ---------------------------------------------------------------- RPC 合并

def test_generate_same_intent_concurrent_coalesces_without_holding_other_locks(tmp_path, monkeypatch):
    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=False)
    started = threading.Event()
    release = threading.Event()
    follower = threading.Event()
    real_scan = annual_report_pkg.census.scan

    def blocking_scan(**kw):
        started.set()
        _wait(release)
        return real_scan(**kw)

    monkeypatch.setattr(annual_report_pkg.census, "scan", blocking_scan)
    _claim_watch(monkeypatch, rpc, follower)

    threads, results, errors = _run_many([
        lambda: rpc.generate(app, force=True),
        lambda: rpc.generate(app, force=True),
    ])
    _wait(started)
    _wait(follower)
    # 等待者在 Event 上等，不拿登记锁；只读 latest 也不被阻塞。
    assert rpc._FLIGHT_LOCK.acquire(timeout=0.5)
    rpc._FLIGHT_LOCK.release()
    assert results == [], "两个请求都应还在等领头的扫描完成"
    assert rpc.latest(app)["empty"] is True

    release.set()
    _join(threads)
    assert errors == []
    assert len(results) == 2
    assert results[0]["ok"] and results[1]["ok"]
    assert results[0]["artifact_id"] == results[1]["artifact_id"] == "art_1"
    assert len(seen.scan) == 1, "同意图并发只能扫一次盘"
    assert len(seen.render) == 1, "同意图并发只能渲染一次"
    assert len(app.artifacts.creates) == 1
    assert rpc._FLIGHTS == {}, "完成后要立刻清理在途登记"


def test_reangle_same_angle_concurrent_coalesces(tmp_path, monkeypatch):
    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=False)
    assert rpc.generate(app)["ok"]
    base_angles = len(seen.angles_build)
    base_render = len(seen.render)
    base_bumps = len(app.artifacts.bumps)
    started = threading.Event()
    release = threading.Event()
    follower = threading.Event()
    real_angles = annual_report_pkg.angles.build

    def blocking_angles(c, angle, **kw):
        started.set()
        _wait(release)
        return real_angles(c, angle, **kw)

    monkeypatch.setattr(annual_report_pkg.angles, "build", blocking_angles)
    _claim_watch(monkeypatch, rpc, follower)

    threads, results, errors = _run_many([
        lambda: rpc.reangle(app, angle="roast"),
        lambda: rpc.reangle(app, angle="roast"),
    ])
    _wait(started)
    _wait(follower)
    release.set()
    _join(threads)
    assert errors == []
    assert len(results) == 2 and all(r["ok"] and r["angle"] == "roast" for r in results)
    assert results[0]["artifact_id"] == results[1]["artifact_id"] == "art_1"
    assert len(seen.angles_build) == base_angles + 1, "同视角并发只重算一次"
    assert len(seen.render) == base_render + 1
    assert len(app.artifacts.bumps) == base_bumps + 1
    assert rpc._FLIGHTS == {}


def test_usage_same_scope_concurrent_coalesces_but_different_scope_does_not(tmp_path, monkeypatch):
    app = fake_app(tmp_path)
    scope = SimpleNamespace(blocked_dirs=(), forgotten=(), kind="scope")
    other_scope = SimpleNamespace(blocked_dirs=("/tmp/blocked-other",), forgotten=(), kind="scope")
    current = {"scope": scope}
    calls: list[int] = []
    started = threading.Event()
    release = threading.Event()
    follower = threading.Event()
    block = {"on": True}
    real_claim = rpc._flight_claim

    def claim(key):
        role, flight = real_claim(key)
        if role == "follower":
            follower.set()
        return role, flight

    def slow_scan_usage(ctx):
        calls.append(1)
        if block["on"]:
            started.set()
            _wait(release)
        return {"ok": True, "empty": False, "year": YEAR, "timezone": "UTC", "scanned_at": "2026-12-20T00:00:00+00:00",
                "sessions": 1, "tokens_total": 2, "measured_tokens": 2, "estimated_tokens": 0,
                "unmetered_sessions": 0, "unpriced_tokens": 0, "long_context_sessions": 0, "cost_usd": 0.0,
                "agents": [], "coverage": {"included": [], "no_records": [], "disabled": []},
                "note": "synthetic"}

    monkeypatch.setattr(rpc, "_flight_claim", claim)
    monkeypatch.setattr(rpc, "clock", SimpleNamespace(now_local=lambda: __import__("datetime").datetime(2026, 12, 20, 0, 0, 0)))
    monkeypatch.setattr(annual_report_pkg, "census",
                        SimpleNamespace(scan_usage=slow_scan_usage), raising=False)
    monkeypatch.setattr(annual_report_pkg, "familiar_context",
                        SimpleNamespace(scan_scope=lambda app: current["scope"]), raising=False)

    threads, results, errors = _run_many([lambda: rpc.usage(app), lambda: rpc.usage(app)])
    _wait(started)
    _wait(follower)
    release.set()
    _join(threads)
    assert errors == []
    assert len(calls) == 1 and len(results) == 2 and results[0] == results[1]

    # 不同可见范围不合并：各自重扫，结果不共用。
    block["on"] = False
    current["scope"] = other_scope
    calls.clear()
    both = rpc.usage(app)
    repeated = rpc.usage(app)
    assert len(calls) == 2
    assert both == repeated


def test_generate_follower_scope_change_reruns_and_redacts(tmp_path, monkeypatch):
    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=False)
    secret = "redapricot"
    fresh = json.loads(json.dumps(CENSUS))
    fresh["prompt_pool"] = [f"Please document {secret} deployment."]
    fresh["projects"] = {**fresh.get("projects", {}), "count": 1,
                         "identity_schema": fresh.get("projects", {}).get("identity_schema", 1),
                         "top": [{"name": "Synthetic", "cwd": "/tmp/synthetic", "sessions": 1}]}
    monkeypatch.setattr(annual_report_pkg.census, "scan", lambda **kw: json.loads(json.dumps(fresh)), raising=False)

    ctx_a = FamiliarContext()
    ctx_b = FamiliarContext(forgotten=(secret,))
    current = {"ctx": ctx_a}
    monkeypatch.setattr(rpc, "_familiar_ctx", lambda app: current["ctx"])

    started = threading.Event()
    release = threading.Event()
    follower = threading.Event()
    scans: list[object] = []
    real_scan = annual_report_pkg.census.scan

    def blocking_scan(**kw):
        scans.append(kw.get("ctx"))
        if len(scans) == 1:
            started.set()
            _wait(release)
        return real_scan(**kw)

    monkeypatch.setattr(annual_report_pkg.census, "scan", blocking_scan)
    _claim_watch(monkeypatch, rpc, follower)

    threads, results, errors = _run_many([
        lambda: rpc.generate(app, force=True),
        lambda: rpc.generate(app, force=True),
    ])
    _wait(started)
    _wait(follower)
    current["ctx"] = ctx_b  # 排队期间权限/遗忘范围收紧
    release.set()
    _join(threads)
    assert errors == []
    assert len(scans) == 2, "范围变了，等待者必须按新范围重跑，不能复用旧范围结果"
    assert scans[0] is ctx_a and scans[1] is ctx_b
    assert len(results) == 2 and all(r["ok"] for r in results)
    assert all(secret not in json.dumps(r, ensure_ascii=False) for r in results), "旧范围结果不得交付"
    assert len(seen.semantics) == 1, "权限收紧后旧范围的素材不得进入模型阶段"
    assert secret not in json.dumps(seen.semantics[0]["census"], ensure_ascii=False), "新范围结果必须脱敏"
    assert rpc._FLIGHTS == {}


def test_generate_follower_sees_deletion_and_does_not_reuse_old_success(tmp_path, monkeypatch):
    app = jobs_fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=False)
    assert rpc.generate(app)["ok"]
    before = rpc.state_path(app).read_bytes()
    started = threading.Event()
    release = threading.Event()
    follower = threading.Event()
    real_scan = annual_report_pkg.census.scan

    def blocking_scan(**kw):
        started.set()
        _wait(release)
        return real_scan(**kw)

    monkeypatch.setattr(annual_report_pkg.census, "scan", blocking_scan)
    _claim_watch(monkeypatch, rpc, follower)

    threads, results, errors = _run_many([
        lambda: rpc.generate(app, force=True),
        lambda: rpc.generate(app, force=True),
    ])
    _wait(started)
    _wait(follower)
    app.db.rows["art_1"]["deleted"] = 1  # 在途期间用户永久删除
    release.set()
    _join(threads)
    assert errors == []
    assert all(not r["ok"] and r["reason"] == "artifact" for r in results), "删除后旧请求不得返回成功旧结果"
    assert rpc.state_path(app).read_bytes() == before, "删除优先，不能被旧请求覆盖"
    assert rpc.latest(app)["empty"] is True
    assert rpc._FLIGHTS == {}


def test_generate_failure_cleans_flight_and_next_request_retries(tmp_path, monkeypatch):
    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=False)
    real_build = annual_report_pkg.semantics.build
    fail = {"on": True}

    def flaky(c, call=None, context=None):
        if fail["on"]:
            raise RuntimeError("synthetic semantics failure")
        return real_build(c, call=call, context=context)

    monkeypatch.setattr(annual_report_pkg.semantics, "build", flaky)
    with pytest.raises(RuntimeError):
        rpc.generate(app, force=True)
    assert rpc._FLIGHTS == {}, "失败后必须清理在途登记"
    fail["on"] = False
    result = rpc.generate(app)
    assert result["ok"] and result["artifact_id"] == "art_1"
    assert len(seen.scan) == 2 and len(seen.render) == 1


# ---------------------------------------------------------------- census 层合并与脱敏

def _claude_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    folder = home / ".claude" / "projects" / "synthetic"
    folder.mkdir(parents=True)
    rows = [
        {"type": "user", "timestamp": "2026-12-20T10:00:00.000Z", "cwd": "/tmp/synthetic",
         "sessionId": "sess-synthetic", "isSidechain": False,
         "message": {"role": "user", "content": "今天继续 alpha 项目的整理"}},
        {"type": "assistant", "timestamp": "2026-12-20T10:00:01.000Z", "cwd": "/tmp/synthetic",
         "sessionId": "sess-synthetic", "isSidechain": False,
         "message": {"id": "msg-1", "role": "assistant", "model": "claude-sonnet-4-5",
                     "content": [{"type": "text", "text": "完成。"}],
                     "usage": {"input_tokens": 10, "output_tokens": 2, "cache_read_input_tokens": 0,
                               "cache_creation_input_tokens": 0}}},
        {"type": "user", "timestamp": "2026-12-20T10:01:00.000Z", "cwd": "/tmp/synthetic",
         "sessionId": "sess-synthetic", "isSidechain": False,
         "message": {"role": "user", "content": "今晚整理 beta 方案"}},
        {"type": "assistant", "timestamp": "2026-12-20T10:01:01.000Z", "cwd": "/tmp/synthetic",
         "sessionId": "sess-synthetic", "isSidechain": False,
         "message": {"id": "msg-2", "role": "assistant", "model": "claude-sonnet-4-5",
                     "content": [{"type": "text", "text": "完成。"}],
                     "usage": {"input_tokens": 20, "output_tokens": 3, "cache_read_input_tokens": 0,
                               "cache_creation_input_tokens": 0}}},
    ]
    (folder / "synthetic.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                                             encoding="utf-8")
    return home


def test_census_same_scope_concurrent_coalesces_and_different_scope_is_separate_and_redacted(tmp_path, monkeypatch):
    home = _claude_home(tmp_path)
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    ctx_a = FamiliarContext(forgotten=("alpha",))
    ctx_b = FamiliarContext(forgotten=("beta",))
    calls: list[int] = []
    started = threading.Event()
    release = threading.Event()
    follower = threading.Event()
    block = {"on": True}
    real_collect = census_mod._collect

    def blocking_collect(*args, **kwargs):
        calls.append(1)
        if block["on"]:
            started.set()
            _wait(release)
        return real_collect(*args, **kwargs)

    monkeypatch.setattr(census_mod, "_collect", blocking_collect)
    _claim_watch(monkeypatch, census_mod, follower, "_scan_flight_claim")

    def scan_once(ctx):
        return census_mod.scan(home=home, year=YEAR, tz="UTC", workers=1, cache=False, ctx=ctx)

    threads, results, errors = _run_many([lambda: scan_once(ctx_a), lambda: scan_once(ctx_a)])
    _wait(started)
    _wait(follower)
    release.set()
    _join(threads)
    assert errors == []
    assert len(calls) == 1, "同范围并发扫描只跑一次"
    assert len(results) == 2 and results[0]["tokens"]["total"] == results[1]["tokens"]["total"] == 35
    assert all("alpha" not in json.dumps(r["prompt_pool"], ensure_ascii=False) for r in results)
    assert all("beta" in json.dumps(r["prompt_pool"], ensure_ascii=False) for r in results)
    assert results[0] is not results[1], "等待者拿到独立副本，不能共享可变容器"
    assert census_mod._SCAN_FLIGHTS == {}

    # 不同遗忘范围：不能复用另一范围的结果；各自只看得到自己范围允许的句子。
    block["on"] = False
    calls.clear()
    other = scan_once(ctx_b)
    assert "beta" not in json.dumps(other["prompt_pool"], ensure_ascii=False)
    assert "alpha" in json.dumps(other["prompt_pool"], ensure_ascii=False)
    assert len(calls) == 1


def test_census_scope_change_during_wait_does_not_reuse_old_scope(tmp_path, monkeypatch):
    home = _claude_home(tmp_path)
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    started = threading.Event()
    release = threading.Event()
    follower = threading.Event()
    real_collect = census_mod._collect
    calls: list[int] = []

    def blocking_collect(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            started.set()
            _wait(release)
        return real_collect(*args, **kwargs)

    monkeypatch.setattr(census_mod, "_collect", blocking_collect)
    _claim_watch(monkeypatch, census_mod, follower, "_scan_flight_claim")

    # 同一对象、同一 key 进入在途；等待期间把上下文属性换成更严的遗忘范围（alpha+beta）。
    mutable = SimpleNamespace(
        blocked_dirs=(), sources_disabled=(), sources_enabled=(), ingest_all_off=False,
        forgotten=("alpha",), forgotten_excludes=(), forgotten_released=(),
        source_policy_unresolved=(), source_policy_blocked=(),
        scrub=lambda text: FamiliarContext(forgotten=tuple(mutable.forgotten)).scrub(text),
    )

    def scan_once():
        return census_mod.scan(home=home, year=YEAR, tz="UTC", workers=1, cache=False, ctx=mutable)

    threads, results, errors = _run_many([scan_once, scan_once])
    _wait(started)
    _wait(follower)
    mutable.forgotten = ("alpha", "beta")
    release.set()
    _join(threads)
    assert errors == []
    assert len(calls) == 2, "可见范围变了，等待者必须按新范围重跑"
    texts = [json.dumps(r["prompt_pool"], ensure_ascii=False) for r in results]
    assert all("alpha" not in t and "beta" not in t for t in texts)
    assert census_mod._SCAN_FLIGHTS == {}


def test_census_scan_usage_same_scope_concurrent_coalesces_and_failure_retries(tmp_path, monkeypatch):
    monkeypatch.setenv("PAM_AGENT_HOME", str(tmp_path / "empty-home"))
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    ctx = FamiliarContext()
    started = threading.Event()
    release = threading.Event()
    follower = threading.Event()
    body_calls: list[int] = []
    real_body = census_mod._scan_usage_body

    def blocking_body(*args, **kwargs):
        body_calls.append(1)
        if len(body_calls) == 1:
            started.set()
            _wait(release)
        return real_body(*args, **kwargs)

    monkeypatch.setattr(census_mod, "_scan_usage_body", blocking_body)
    _claim_watch(monkeypatch, census_mod, follower, "_scan_flight_claim")

    threads, results, errors = _run_many([lambda: census_mod.scan_usage(ctx), lambda: census_mod.scan_usage(ctx)])
    _wait(started)
    _wait(follower)
    release.set()
    _join(threads)
    assert errors == []
    assert len(body_calls) == 1 and len(results) == 2 and results[0] == results[1]
    assert census_mod._SCAN_FLIGHTS == {}

    fail = {"on": True}
    real_collect = census_mod._collect

    def failing_collect(*args, **kwargs):
        if fail["on"]:
            raise OSError("synthetic disk error")
        return real_collect(*args, **kwargs)

    monkeypatch.setattr(census_mod, "_collect", failing_collect)
    with pytest.raises(OSError):
        census_mod.scan_usage(ctx)
    assert census_mod._SCAN_FLIGHTS == {}
    fail["on"] = False
    assert census_mod.scan_usage(ctx)["ok"] is True

# ---------------------------------------------------------------- 时间范围 / 环境 / 发现锁 / force / 失败重试

def test_usage_follower_rekeys_when_year_rolls_over(tmp_path, monkeypatch):
    """等待期间跨年：等待者不能拿旧年的在途结果，必须按新年度重跑。"""
    app = fake_app(tmp_path)
    scope = SimpleNamespace(blocked_dirs=(), forgotten=(), kind="scope")
    now = {"dt": datetime(2026, 12, 31, 23, 59, 59)}
    monkeypatch.setattr(rpc, "clock", SimpleNamespace(now_local=lambda: now["dt"]))
    started = threading.Event()
    release = threading.Event()
    follower = threading.Event()
    calls: list[int] = []

    def scan_usage(ctx):
        year = now["dt"].year
        calls.append(year)
        if len(calls) == 1:
            started.set()
            _wait(release)
        return {"ok": True, "year": year, "timezone": "UTC", "scanned_at": "2027-01-01T00:00:00+00:00",
                "empty": False, "sessions": 1, "tokens_total": 2, "measured_tokens": 2, "estimated_tokens": 0,
                "unmetered_sessions": 0, "unpriced_tokens": 0, "long_context_sessions": 0, "cost_usd": 0.0,
                "agents": [], "coverage": {"included": [], "no_records": [], "disabled": []},
                "note": "synthetic"}

    monkeypatch.setattr(annual_report_pkg, "census", SimpleNamespace(scan_usage=scan_usage), raising=False)
    monkeypatch.setattr(annual_report_pkg, "familiar_context",
                        SimpleNamespace(scan_scope=lambda app: scope), raising=False)
    _claim_watch(monkeypatch, rpc, follower)

    threads, results, errors = _run_many([lambda: rpc.usage(app), lambda: rpc.usage(app)])
    _wait(started)
    _wait(follower)
    now["dt"] = datetime(2027, 1, 1, 0, 0, 1)
    release.set()
    _join(threads)
    assert errors == []
    assert calls == [2026, 2027], "跨年后等待者必须按 2027 重取，不能复用 2026 的结果"
    assert sorted(row["year"] for row in results) == [2026, 2027]
    assert rpc._FLIGHTS == {}


def test_census_scan_follower_rekeys_when_year_rolls_over(tmp_path, monkeypatch):
    """年度扫描同样不能在跨年等待后复用旧年结果。"""
    home = _claude_home(tmp_path)
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    now = {"dt": datetime(2026, 12, 31, 23, 59, 59, tzinfo=__import__("datetime").timezone.utc)}
    monkeypatch.setattr(census_mod, "clock", SimpleNamespace(now_local=lambda zone=None: now["dt"]))
    started = threading.Event()
    release = threading.Event()
    follower = threading.Event()
    calls: list[int] = []
    real_collect = census_mod._collect

    def blocking_collect(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            started.set()
            _wait(release)
        return real_collect(*args, **kwargs)

    monkeypatch.setattr(census_mod, "_collect", blocking_collect)
    _claim_watch(monkeypatch, census_mod, follower, "_scan_flight_claim")

    def scan_once():
        return census_mod.scan(home=home, tz="UTC", workers=1, cache=False, ctx=None)

    threads, results, errors = _run_many([scan_once, scan_once])
    _wait(started)
    _wait(follower)
    now["dt"] = datetime(2027, 1, 1, 0, 0, 1, tzinfo=__import__("datetime").timezone.utc)
    release.set()
    _join(threads)
    assert errors == []
    assert calls == [1, 1], "等待者按 2027 重新扫描了一次"
    assert sorted(row["year"] for row in results) == [2026, 2027]
    assert census_mod._SCAN_FLIGHTS == {}


def test_census_discovery_block_does_not_hold_a_directory_lock_for_waiters(tmp_path, monkeypatch):
    """领头扫描卡在发现目录时，同范围等待者必须先登记为等待者，不能卡在目录锁上。"""
    home = _claude_home(tmp_path)
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    started = threading.Event()
    release = threading.Event()
    follower = threading.Event()
    iter_calls: list[int] = []
    real_iter = census_mod.iter_files

    def blocking_iter(*args, **kwargs):
        iter_calls.append(1)
        if len(iter_calls) == 1:
            started.set()
            _wait(release)
        return real_iter(*args, **kwargs)

    monkeypatch.setattr(census_mod, "iter_files", blocking_iter)
    _claim_watch(monkeypatch, census_mod, follower, "_scan_flight_claim")
    ctx = FamiliarContext()

    threads, results, errors = _run_many([
        lambda: census_mod.scan(home=home, year=YEAR, tz="UTC", workers=1, cache=False, ctx=ctx),
        lambda: census_mod.scan(home=home, year=YEAR, tz="UTC", workers=1, cache=False, ctx=ctx),
    ])
    _wait(started)
    _wait(follower)
    assert results == [], "等待者应已登记在途并等结果，而不是绕过合并重扫"
    release.set()
    _join(threads)
    assert errors == []
    assert len(iter_calls) == 1 and len(results) == 2
    assert results[0]["tokens"]["total"] == results[1]["tokens"]["total"] == 35
    assert census_mod._SCAN_FLIGHTS == {}


def test_generate_follower_rekeys_when_year_rolls_over(tmp_path, monkeypatch):
    """生成请求跨年等待时，等待者按新年度重跑，不返回旧年的在途结果。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=False)
    now = {"dt": datetime(2026, 12, 31, 23, 59, 59)}
    monkeypatch.setattr(rpc, "clock", SimpleNamespace(now_local=lambda: now["dt"]))
    started = threading.Event()
    release = threading.Event()
    follower = threading.Event()
    real_scan = annual_report_pkg.census.scan

    def blocking_scan(**kw):
        if len(seen.scan) == 0:
            started.set()
            _wait(release)
        data = real_scan(**kw)
        if kw.get("year") and kw["year"] != data["year"]:
            data = json.loads(json.dumps(data, ensure_ascii=False))
            data["year"] = kw["year"]
            data["generated_at"] = f"{kw['year']}-12-16T12:00:00+08:00"
        return data

    monkeypatch.setattr(annual_report_pkg.census, "scan", blocking_scan)
    _claim_watch(monkeypatch, rpc, follower)

    threads, results, errors = _run_many([
        lambda: rpc.generate(app, force=True),
        lambda: rpc.generate(app, force=True),
    ])
    _wait(started)
    _wait(follower)
    now["dt"] = datetime(2027, 1, 1, 0, 0, 1)
    release.set()
    _join(threads)
    assert errors == []
    assert [row["year"] for row in seen.scan] == [2026, 2027], "跨年后等待者必须按 2027 重扫"
    assert sorted(row["year"] for row in results if row["ok"]) == [2026, 2027]
    assert rpc._FLIGHTS == {}


def test_generate_follower_env_change_does_not_reuse_other_home(tmp_path, monkeypatch):
    """在途期间家目录环境变了：后续请求不能复用旧目录的结果。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=False)
    home_a = str(tmp_path / "home-a")
    home_b = str(tmp_path / "home-b")
    monkeypatch.setenv("PAM_AGENT_HOME", home_a)
    started = threading.Event()
    release = threading.Event()
    follower = threading.Event()
    homes: list[str | None] = []
    real_scan = annual_report_pkg.census.scan

    def blocking_scan(**kw):
        homes.append(__import__("os").environ.get("PAM_AGENT_HOME"))
        if len(homes) == 1:
            started.set()
            _wait(release)
        return real_scan(**kw)

    monkeypatch.setattr(annual_report_pkg.census, "scan", blocking_scan)
    _claim_watch(monkeypatch, rpc, follower)

    threads, results, errors = _run_many([
        lambda: rpc.generate(app, force=True),
        lambda: rpc.generate(app, force=True),
    ])
    _wait(started)
    _wait(follower)
    monkeypatch.setenv("PAM_AGENT_HOME", home_b)
    release.set()
    _join(threads)
    assert errors == []
    assert homes == [home_a, home_b], "家目录变化后等待者必须按新目录重扫"
    assert len(results) == 2 and all(r["ok"] for r in results)
    assert seen.render, "两个请求都能完成渲染"
    assert rpc._FLIGHTS == {}


def test_generate_force_and_reuse_do_not_coalesce_or_swallow_force(tmp_path, monkeypatch):
    """force=True 的强制重扫不能被同期的 force=False 复用请求吞掉。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=False)
    assert rpc.generate(app)["ok"]
    seen.scan.clear()
    started = threading.Event()
    release = threading.Event()
    force_claimed = threading.Event()
    real_render = annual_report_pkg.render.render_html
    renders: list[int] = []

    def blocking_render(*args, **kwargs):
        renders.append(1)
        if len(renders) == 1:
            started.set()
            _wait(release)
        return real_render(*args, **kwargs)

    monkeypatch.setattr(annual_report_pkg.render, "render_html", blocking_render)
    real_claim = rpc._flight_claim

    def claim(key):
        role, flight = real_claim(key)
        if key[0] == "generate" and key[4] is True and role == "leader":
            force_claimed.set()
        return role, flight

    monkeypatch.setattr(rpc, "_flight_claim", claim)

    threads, results, errors = _run_many([
        lambda: rpc.generate(app, force=False),
        lambda: rpc.generate(app, force=True),
    ])
    _wait(started)
    _wait(force_claimed)
    release.set()
    _join(threads)
    assert errors == []
    assert len(results) == 2 and all(r["ok"] for r in results)
    assert len(seen.scan) == 1, "force=False 复用缓存，force=True 必须真的重扫一次"
    assert rpc._FLIGHTS == {}


def test_reangle_failure_cleans_flight_and_next_request_retries(tmp_path, monkeypatch):
    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=False)
    assert rpc.generate(app)["ok"]
    real_angles = annual_report_pkg.angles.build
    fail = {"on": True}

    def flaky(c, angle, **kw):
        if fail["on"]:
            raise RuntimeError("synthetic angles failure")
        return real_angles(c, angle, **kw)

    monkeypatch.setattr(annual_report_pkg.angles, "build", flaky)
    with pytest.raises(RuntimeError):
        rpc.reangle(app, angle="roast")
    assert rpc._FLIGHTS == {}, "失败后必须清理在途登记"
    fail["on"] = False
    result = rpc.reangle(app, angle="roast")
    assert result["ok"] and result["angle"] == "roast"
    assert len(seen.angles_build) >= 1


# ---------------------------------------------------------------- 取消 / 超时 / 发布前权限复核

def test_generate_leader_rechecks_scope_before_publish(tmp_path, monkeypatch):
    """领头请求在模型/渲染期间遇到权限收紧：旧范围结果不得发布或落盘，按新范围重做。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=False)
    secret = "redapricot"
    fresh = json.loads(json.dumps(CENSUS))
    fresh["prompt_pool"] = [f"Please document {secret} deployment."]
    fresh["projects"] = {**fresh.get("projects", {}), "count": 1,
                         "identity_schema": fresh.get("projects", {}).get("identity_schema", 1),
                         "top": [{"name": "Synthetic", "cwd": "/tmp/synthetic", "sessions": 1}]}
    monkeypatch.setattr(annual_report_pkg.census, "scan",
                        lambda **kw: json.loads(json.dumps(fresh)), raising=False)
    ctx_a = FamiliarContext()
    ctx_b = FamiliarContext(forgotten=(secret,))
    current = {"ctx": ctx_a}
    monkeypatch.setattr(rpc, "_familiar_ctx", lambda app: current["ctx"])
    started = threading.Event()
    release = threading.Event()
    real_render = annual_report_pkg.render.render_html

    def blocking_render(*args, **kwargs):
        if not started.is_set():
            started.set()
            _wait(release)
        return real_render(*args, **kwargs)

    monkeypatch.setattr(annual_report_pkg.render, "render_html", blocking_render)

    threads, results, errors = _run_many([lambda: rpc.generate(app, force=True)])
    _wait(started)
    current["ctx"] = ctx_b
    release.set()
    _join(threads)
    assert errors == []
    assert len(results) == 1 and results[0]["ok"]
    assert secret not in json.dumps(results[0], ensure_ascii=False)
    assert secret not in rpc.state_path(app).read_text(encoding="utf-8")
    assert secret not in json.dumps(seen.render[-1]["census"], ensure_ascii=False)
    assert rpc._FLIGHTS == {}


@pytest.mark.parametrize("error", [asyncio.CancelledError, TimeoutError])
def test_generate_cancelled_leader_cleans_flight_and_follower_retries(tmp_path, monkeypatch, error):
    """领头请求被取消 / 超时只结束它自己；等待者不能复用旧结果，应重试并完成。"""
    app = fake_app(tmp_path)
    install(monkeypatch, llm_on=False)
    real_build = annual_report_pkg.semantics.build
    started = threading.Event()
    follower = threading.Event()
    state = {"cancel": True, "calls": 0}

    def cancel_once(c, call=None, context=None):
        state["calls"] += 1
        if state["cancel"]:
            started.set()
            _wait(follower)
            state["cancel"] = False
            raise error()
        return real_build(c, call=call, context=context)

    monkeypatch.setattr(annual_report_pkg.semantics, "build", cancel_once, raising=False)
    _claim_watch(monkeypatch, rpc, follower)
    threads, results, errors = _run_many([
        lambda: rpc.generate(app, force=True),
        lambda: rpc.generate(app, force=True),
    ])
    _wait(started)
    _wait(follower)
    _join(threads)
    assert len(errors) == 1 and isinstance(errors[0], error)
    assert len(results) == 1 and results[0]["ok"] and results[0]["artifact_id"] == "art_1"
    assert state["calls"] >= 2, "等待者必须重新执行，不能复用被取消的领头结果"
    assert rpc._FLIGHTS == {}
    assert rpc.generate(app)["ok"]


def test_census_scan_cancellation_cleans_flight_and_next_scan_retries(tmp_path, monkeypatch):
    home = _claude_home(tmp_path)
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    real_collect = census_mod._collect
    fail = {"on": True}

    def cancel_once(*args, **kwargs):
        if fail["on"]:
            fail["on"] = False
            raise asyncio.CancelledError()
        return real_collect(*args, **kwargs)

    monkeypatch.setattr(census_mod, "_collect", cancel_once)
    ctx = FamiliarContext()
    with pytest.raises(asyncio.CancelledError):
        census_mod.scan(home=home, year=YEAR, tz="UTC", workers=1, cache=False, ctx=ctx)
    assert census_mod._SCAN_FLIGHTS == {}
    out = census_mod.scan(home=home, year=YEAR, tz="UTC", workers=1, cache=False, ctx=ctx)
    assert out["year"] == YEAR and out["tokens"]["total"] == 35
    assert census_mod._SCAN_FLIGHTS == {}


def test_kind_caller_timeout_cancels_abandoned_coroutine(monkeypatch):
    """模型调用超时后取消不再等的那条协程，不让超时旧任务继续占着循环 / 稍后回包。"""
    loop = asyncio.new_event_loop()
    started = threading.Event()
    cancelled = threading.Event()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()

    async def slow():
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr("pam.mem.heavy_workers.off_loop", lambda app: loop)
    try:
        with pytest.raises(TimeoutError):
            rpc._run_in_loop(SimpleNamespace(), slow(), timeout=0.3)
        _wait(started)
        _wait(cancelled)
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5.0)
        loop.close()


def test_route_cancel_or_timeout_abandons_old_flight_for_retry(tmp_path, monkeypatch):
    """RPC 调用方取消 / 超时后，旧工作线程继续收尾，但新请求不能再复用它或等它的结果。

    旧工作一直卡在扫描里（不靠等待超时放行）：新请求必须在旧工作释放前独立完成扫描与发布。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=False)
    bg = jobs_bg.Bg(None)
    monkeypatch.setattr(jobs_bg, "_current", bg, raising=False)
    started = threading.Event()
    release = threading.Event()
    scans: list[object] = []
    real_scan = annual_report_pkg.census.scan

    def blocking_scan(**kw):
        scans.append(kw.get("ctx"))
        if len(scans) == 1:
            started.set()
            release.wait(20)
        return real_scan(**kw)

    monkeypatch.setattr(annual_report_pkg.census, "scan", blocking_scan)
    routes = {x.name: x for x in rpc.routes(app)}

    async def scenario():
        first = asyncio.create_task(routes["annual_report.generate"].fn({"force": True}, None))
        for _ in range(500):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        assert started.is_set(), "第一条工作线程应进入扫描"
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert rpc._FLIGHTS == {}, "取消后立刻摘掉旧在途登记，不能留给后来请求复用"
        assert census_mod._SCAN_FLIGHTS == {}

        second = asyncio.create_task(routes["annual_report.generate"].fn({"force": True}, None))
        try:
            for _ in range(200):
                if len(scans) >= 2:
                    break
                await asyncio.sleep(0.01)
            assert len(scans) == 2, "旧工作还卡在扫描里时，新请求必须能独立开始扫描"
            assert not release.is_set(), "旧工作此时仍被测试阻塞，不能靠超时放行"
            result = await asyncio.wait_for(second, 5.0)
            assert result["ok"] and result["artifact_id"] == "art_1"
            assert not release.is_set(), "旧工作仍被阻塞时，新请求已经独立完成发布"
        finally:
            release.set()
        for _ in range(500):
            if bg.count(kind="thread") == 0:
                break
            await asyncio.sleep(0.01)
        assert bg.count(kind="thread") == 0, "旧工作线程也要收尾出账"
        assert len(seen.render) == 1 and len(app.artifacts.creates) == 1, "被取消的旧工作不得再次发布"

    asyncio.run(scenario())
    assert rpc._FLIGHTS == {}
    assert census_mod._SCAN_FLIGHTS == {}
    assert rpc.latest(app)["artifact_id"] == "art_1"
    assert rpc.state_path(app).is_file()


@pytest.mark.parametrize("cancel_mode", ["cancel", "timeout"])
def test_route_cancel_follower_releases_waiter_thread_without_cancelling_leader(tmp_path, monkeypatch, cancel_mode):
    """只取消等待者：它的工作线程要立刻出账，领头扫描与 token 不受影响；最后只产出一份成品。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=False)
    bg = jobs_bg.Bg(None)
    monkeypatch.setattr(jobs_bg, "_current", bg, raising=False)
    started = threading.Event()
    release = threading.Event()
    follower = threading.Event()
    scans: list[int] = []
    real_scan = annual_report_pkg.census.scan

    def blocking_scan(**kw):
        scans.append(1)
        if len(scans) == 1:
            started.set()
            release.wait(20)
        return real_scan(**kw)

    monkeypatch.setattr(annual_report_pkg.census, "scan", blocking_scan)
    _claim_watch(monkeypatch, rpc, follower)
    first_route = {x.name: x for x in rpc.routes(app)}["annual_report.generate"]
    second_route = {x.name: x for x in rpc.routes(app)}["annual_report.generate"]

    async def scenario():
        first = asyncio.create_task(first_route.fn({"force": True}, None))
        second = None
        try:
            for _ in range(500):
                if started.is_set():
                    break
                await asyncio.sleep(0.01)
            assert started.is_set(), "第一位工作线程应进入扫描"
            second = asyncio.create_task(second_route.fn({"force": True}, None))
            for _ in range(500):
                if follower.is_set():
                    break
                await asyncio.sleep(0.01)
            assert follower.is_set(), "第二位应挂为 follower"
            assert bg.count(kind="thread") == 2, "领头的扫描线程与等待者线程都应在账"
            flight_key = next(iter(rpc._FLIGHTS))
            flight = rpc._FLIGHTS[flight_key]
            token = flight.token
            assert token is not None and not token.cancelled, "第一位 token 初始应有效"

            if cancel_mode == "cancel":
                second.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await second
            else:
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(second, 0.05)

            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and bg.count(kind="thread") != 1:
                await asyncio.sleep(0.01)
            assert bg.count(kind="thread") == 1, "等待者取消后其线程应在 1 秒内出账"
            assert len(scans) == 1, "取消等待者不得增加扫描尝试"
            assert not release.is_set() and not first.done(), "第一位仍应暂停不释放"
            assert rpc._FLIGHTS.get(flight_key) is flight, "第一位的在途登记应保留"
            assert not token.cancelled, "取消第二位不得吊销第一位 token"
        finally:
            release.set()
            if second is not None and not second.done():
                second.cancel()
                try:
                    await asyncio.wait_for(second, 1.0)
                except (asyncio.CancelledError, TimeoutError):
                    pass
            result = await asyncio.wait_for(first, 5.0)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and bg.count(kind="thread") > 0:
                await asyncio.sleep(0.01)
        return result

    result = asyncio.run(scenario())
    assert result["ok"] and result["artifact_id"] == "art_1"
    assert len(scans) == 1, "整个过程只应有领头一次扫描尝试"
    assert len(seen.render) == 1 and len(app.artifacts.creates) == 1, "只应产出一份成品"
    assert bg.count(kind="thread") == 0, "所有线程都应出账"
    assert rpc._FLIGHTS == {}
    assert census_mod._SCAN_FLIGHTS == {}


def test_tool_cancel_shares_real_cancellation_and_reentry_rescans_independently(tmp_path, monkeypatch):
    """chat tool 入口也绑定真实取消标记：取消后的旧工作不得发布，同意图再入自行重扫而不是挂旧在途。"""
    from pam.tools import annual_report as tool_mod

    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=False)
    bg = jobs_bg.Bg(None)
    monkeypatch.setattr(jobs_bg, "_current", bg, raising=False)
    monkeypatch.setattr(tool_mod, "_deliver_report", lambda app_, ctx_, result: result)
    started = threading.Event()
    release = threading.Event()
    scans: list[int] = []
    real_scan = annual_report_pkg.census.scan

    def blocking_scan(**kw):
        scans.append(1)
        if len(scans) == 1:
            started.set()
            release.wait(20)
        return real_scan(**kw)

    monkeypatch.setattr(annual_report_pkg.census, "scan", blocking_scan)
    ctx = SimpleNamespace(session_id="", turn={})

    async def scenario():
        first = asyncio.create_task(tool_mod.annual_generate(app, ctx, {"force": True}))
        for _ in range(500):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        assert started.is_set()
        flight = next(iter(rpc._FLIGHTS.values()))
        assert flight.token is not None and not flight.token.cancelled, "tool 路径必须绑定取消标记"
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert rpc._FLIGHTS == {}, "取消后立刻摘掉旧在途登记"
        assert census_mod._SCAN_FLIGHTS == {}

        second = asyncio.create_task(tool_mod.annual_generate(app, ctx, {"force": True}))
        try:
            for _ in range(200):
                if len(scans) >= 2:
                    break
                await asyncio.sleep(0.01)
            assert len(scans) == 2, "同意图再入必须自己重扫，不能被旧在途合并"
            result = await asyncio.wait_for(second, 5.0)
            assert result["ok"] and result["artifact_id"] == "art_1"
            assert not release.is_set(), "旧工作仍被阻塞时新请求已独立完成"
        finally:
            release.set()
        for _ in range(500):
            if bg.count(kind="thread") == 0:
                break
            await asyncio.sleep(0.01)
        assert bg.count(kind="thread") == 0
        assert len(seen.render) == 1 and len(app.artifacts.creates) == 1, "被取消的旧工作不得再次发布或写回"
        assert rpc.state_path(app).is_file()

    asyncio.run(scenario())
    assert rpc._FLIGHTS == {}
    assert census_mod._SCAN_FLIGHTS == {}


def _install_secret_scope_scenario(tmp_path, monkeypatch):
    app = fake_app(tmp_path)
    install(monkeypatch, llm_on=False)
    secret = "redapricot"
    ctx_a = FamiliarContext()
    ctx_b = FamiliarContext(forgotten=(secret,))
    current = {"ctx": ctx_a}
    monkeypatch.setattr(rpc, "_familiar_ctx", lambda app_: current["ctx"])
    fresh = json.loads(json.dumps(CENSUS))
    fresh["prompt_pool"] = [f"Please document {secret} deployment."]
    monkeypatch.setattr(annual_report_pkg.census, "scan", lambda **kw: json.loads(json.dumps(fresh)))
    monkeypatch.setattr(
        annual_report_pkg.semantics, "build",
        lambda c, call=None, context=None: {
            "projects": [{"cwd": "/tmp/synthetic", "name": f"Project {secret}", "sessions": 1}],
            "busiest_day": {}})

    def render_secret(c, narrative, *, semantic=None, themes=None, angles=None, lang="zh", theme="auto"):
        return "<html>" + json.dumps({"prompt_pool": c.get("prompt_pool") or [],
                                      "projects": (semantic or {}).get("projects")}, ensure_ascii=False) + "</html>"

    monkeypatch.setattr(annual_report_pkg.render, "render_html", render_secret)
    return app, secret, ctx_a, ctx_b, current, render_secret


def test_reangle_early_branch_rechecks_scope_when_report_created_concurrently(tmp_path, monkeypatch):
    """入口还没有报告 → 计算期间别的请求创建了报告且权限收紧：早出分支也不能跳过权限复核泄露旧范围。"""
    app, secret, ctx_a, ctx_b, current, render_secret = _install_secret_scope_scenario(tmp_path, monkeypatch)
    assert rpc.generate(app, force=True)["ok"]
    assert secret in app.ws.written["artifacts/art_1.html"]
    assert secret in rpc.state_path(app).read_text(encoding="utf-8")

    started = threading.Event()
    release = threading.Event()
    renders: list[int] = []

    def blocking_render(c, narrative, **kw):
        renders.append(1)
        if len(renders) == 1:
            started.set()
            release.wait(10)
        return render_secret(c, narrative, **kw)

    monkeypatch.setattr(annual_report_pkg.render, "render_html", blocking_render)
    orig_load = rpc.load_state
    calls = {"n": 0}

    def load_racing(app_):
        calls["n"] += 1
        if calls["n"] == 1:
            return {}
        return orig_load(app_)

    monkeypatch.setattr(rpc, "load_state", load_racing)
    box: dict[str, dict] = {}
    try:
        t = threading.Thread(target=lambda: box.__setitem__("r", rpc.reangle(app, angle="roast")))
        t.start()
        _wait(started)
        current["ctx"] = ctx_b
        release.set()
        t.join(10)
        assert not t.is_alive()
    finally:
        release.set()
        monkeypatch.setattr(rpc, "load_state", orig_load)
    result = box["r"]
    assert result["ok"]
    assert secret not in app.ws.written["artifacts/art_1.html"]
    assert secret not in rpc.state_path(app).read_text(encoding="utf-8")


def test_generate_rechecks_scope_inside_publication_transaction(tmp_path, monkeypatch):
    """最后一次复核通过后、事务提交前权限收紧：事务内复核失效，不提交旧范围产物与状态。"""
    import contextlib

    app, secret, ctx_a, ctx_b, current, _render_secret = _install_secret_scope_scenario(tmp_path, monkeypatch)
    started = threading.Event()
    release = threading.Event()
    orig_tx = rpc._publication_transaction

    @contextlib.contextmanager
    def blocking_tx(app_):
        if not started.is_set():
            started.set()
            release.wait(10)
        with orig_tx(app_) as conn:
            yield conn

    monkeypatch.setattr(rpc, "_publication_transaction", blocking_tx)
    box: dict[str, dict] = {}
    t = threading.Thread(target=lambda: box.__setitem__("r", rpc.generate(app, force=True)))
    try:
        t.start()
        _wait(started)
        current["ctx"] = ctx_b
        release.set()
        t.join(10)
        assert not t.is_alive()
    finally:
        release.set()
        monkeypatch.setattr(rpc, "_publication_transaction", orig_tx)
    result = box["r"]
    assert result["ok"]
    assert secret not in app.ws.written["artifacts/art_1.html"]
    assert secret not in rpc.state_path(app).read_text(encoding="utf-8")


def test_generate_deletion_during_publication_wait_is_not_overwritten(tmp_path, monkeypatch):
    """等待进入发布事务期间用户删除产物：复核删除边界后不得写回旧结果或覆盖状态。"""
    import contextlib

    app = fake_app(tmp_path)
    install(monkeypatch, llm_on=False)
    assert rpc.generate(app, force=True)["ok"]
    before = rpc.state_path(app).read_bytes()
    before_html = app.ws.written["artifacts/art_1.html"]
    started = threading.Event()
    release = threading.Event()
    orig_tx = rpc._publication_transaction

    @contextlib.contextmanager
    def blocking_tx(app_):
        if not started.is_set():
            started.set()
            release.wait(10)
        with orig_tx(app_) as conn:
            yield conn

    monkeypatch.setattr(rpc, "_publication_transaction", blocking_tx)
    box: dict[str, dict] = {}
    t = threading.Thread(target=lambda: box.__setitem__("r", rpc.generate(app, force=True)))
    try:
        t.start()
        _wait(started)
        app.db.rows["art_1"]["deleted"] = 1
        release.set()
        t.join(10)
        assert not t.is_alive()
    finally:
        release.set()
        monkeypatch.setattr(rpc, "_publication_transaction", orig_tx)
    result = box["r"]
    assert not result["ok"] and result["reason"] == "artifact"
    assert rpc.state_path(app).read_bytes() == before
    assert app.ws.written["artifacts/art_1.html"] == before_html
    assert len(app.artifacts.creates) == 1
