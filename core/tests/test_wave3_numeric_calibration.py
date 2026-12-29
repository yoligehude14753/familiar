"""Wave 3 / W3-T6: 数字常量与公式的定向校准回归（runtime_health / kind_call / context_fit / recovery / engines）。

出处：/tmp/familiar_next_specs/num_audit1_context_budget.md 与 num_audit2_timeouts_retries.md
（DSH 0.3.0-rc.5 retry 5/500ms/10s/0.1 jitter、stream idle 300s；DSH compaction-basic retain 0.16；
tool-result-pruner 8192/4096/1024 字符；pi-ai 0.125 safety reserve + 16384 at 128K）。
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from types import SimpleNamespace

import httpx
import pytest

from pam.model import context_fit, engines, kind_call, recovery, runtime_health
from pam.model.llm import LLMError
from pam.model.llm_kinds import CallRetry, KindCfg, Params
from pam.model.runtime_health import FailureEffect, RuntimeHealth, classify_failure
from pam.model.tokens import estimate_budget


def _provider(base_url: str, **kw):
    p = SimpleNamespace(base_url=base_url, sign=None, proxy="", user=False,
                        engine_ctx=None, engine_gpus=None, auto_concurrency=None,
                        engine_kind=None, engine=None)
    for k, v in kw.items():
        setattr(p, k, v)
    return p


# ---------- runtime_health: 本地/远端网络冷却 + 探测租约 + 超时不判死 ----------

def test_runtime_health_local_and_remote_network_cooldowns():
    assert runtime_health.NETWORK_COOL_S == 60.0
    assert runtime_health.NETWORK_COOL_S_LOCAL == 30.0
    assert runtime_health.PROBE_TTL_S == runtime_health.probe_ttl_s(runtime_health.PROBE_TIMEOUT_S)
    assert runtime_health.PROBE_TTL_S == 30.0
    assert runtime_health.probe_ttl_s(2.0) == 30.0
    assert runtime_health.probe_ttl_s(15.0) == 45.0
    assert runtime_health.probe_ttl_s(25.0) == 75.0

    local = _provider("http://127.0.0.1:18099/v1")
    lan = _provider("http://192.168.1.20:8080/v1")
    remote = _provider("https://api.example.com/v1")
    engine_fact = _provider("https://tunnel.example.com/v1", engine_ctx=32768)

    err = httpx.ConnectError("boom")
    for prov in (local, lan, engine_fact):
        eff = classify_failure(err, provider=prov, model="m", has_alt=True)
        assert eff == FailureEffect("network", 30.0, "backend")
    eff = classify_failure(err, provider=remote, model="m", has_alt=True)
    assert eff == FailureEffect("network", 60.0, "backend")
    # 502/503 上游错误同样按本地/远端区分冷却秒数
    eff = classify_failure(LLMError("busy", 503, "upstream"), provider=local, model="m", has_alt=True)
    assert eff == FailureEffect("upstream", 30.0, "backend")
    eff = classify_failure(LLMError("busy", 503, "upstream"), provider=remote, model="m", has_alt=True)
    assert eff == FailureEffect("upstream", 60.0, "backend")


def test_runtime_health_timeouts_never_trigger_network_cooldown():
    local = _provider("http://127.0.0.1:8000/v1")
    remote = _provider("https://api.example.com/v1")
    errors = [
        TimeoutError("slow prefill"),
        asyncio.TimeoutError("slow prefill"),
        httpx.ReadTimeout("no chunks"),
        LLMError("slow", None, "timeout"),
        LLMError("slow", None, "read_timeout"),
    ]
    for prov in (local, remote):
        for err in errors:
            assert classify_failure(err, provider=prov, model="m", has_alt=True) is None
    # 连接中断（非超时）仍算明确的网络失败
    eff = classify_failure(httpx.ReadError("reset"), provider=local, model="m", has_alt=True)
    assert eff == FailureEffect("network", 30.0, "backend")


def test_runtime_health_probe_lease_default_ttl_is_derived():
    health = RuntimeHealth({}, {})
    leases = health.acquire_probes(["p"], "gen", "owner")
    assert leases and len(leases) == 1
    assert 25.0 < leases[0].expires_at - time.monotonic() <= runtime_health.PROBE_TTL_S + 1.0


def test_runtime_health_acquire_probes_reads_live_probe_timeout(monkeypatch):
    health = RuntimeHealth({}, {}, probe_timeout_s=25.0)
    leases = health.acquire_probes(["p"], "gen", "owner")
    assert leases and 70.0 < leases[0].expires_at - time.monotonic() <= 76.0

    cfg = SimpleNamespace(probe_timeout_s=25.0)
    live = RuntimeHealth({}, {}, cfg=cfg)
    first = live.acquire_probes(["p"], "gen", "owner", ttl=30.0)
    assert first and 70.0 < first[0].expires_at - time.monotonic() <= 76.0
    cfg.probe_timeout_s = 5.0
    assert live.release_probe(first[0]) is True
    second = live.acquire_probes(["p"], "gen", "owner", ttl=30.0)
    assert second and 25.0 < second[0].expires_at - time.monotonic() <= 31.0

    monkeypatch.setattr(runtime_health, "PROBE_TIMEOUT_S", 15.0)
    fresh = RuntimeHealth({}, {})
    third = fresh.acquire_probes(["p"], "gen", "owner")
    assert third and 40.0 < third[0].expires_at - time.monotonic() <= 46.0


# ---------- kind_call: 最多 10 次重试（共 11 次尝试）、10s 退避封顶、有界抖动、本地 timeout 不翻倍重试 ----------

def test_kind_call_backoff_cap_and_bounded_jitter():
    assert kind_call.MAX_RETRIES == 10
    assert kind_call.MAX_ATTEMPTS == 11
    assert kind_call.BACKOFF_MAX_S == 10.0
    assert kind_call.BACKOFF_JITTER_RATIO == 0.1
    # <2s 的退避保持确定性（既有假时钟回归依赖精确序列）
    assert kind_call.backoff_delay(0.5, 0) == 0.5
    assert kind_call.backoff_delay(0.5, 1) == 1.0
    assert kind_call.backoff_delay(0.0, 3) == 0.0
    # 4s * 2^0 = 4s，±10% 抖动
    assert kind_call.backoff_delay(4.0, 0, rng=lambda: 0.0) == pytest.approx(3.6)
    assert kind_call.backoff_delay(4.0, 0, rng=lambda: 0.5) == pytest.approx(4.0)
    assert kind_call.backoff_delay(4.0, 0, rng=lambda: 1.0) == pytest.approx(4.4)
    # 指数增长封顶 10s；加抖动后也不超过 10s
    assert kind_call.backoff_delay(6.0, 1, rng=lambda: 0.0) == pytest.approx(9.0)
    assert kind_call.backoff_delay(6.0, 1, rng=lambda: 1.0) == pytest.approx(10.0)
    assert kind_call.backoff_delay(6.0, 4, rng=lambda: 0.0) == pytest.approx(9.0)
    assert kind_call.backoff_delay(6.0, 4, rng=lambda: 1.0) == pytest.approx(10.0)


@pytest.mark.parametrize(("configured", "attempts"), [(5, 6), (9, 10), (10, 11), (11, 11)])
async def test_kind_call_honors_config_and_caps_retries_at_ten(monkeypatch, configured, attempts):
    slept: list[float] = []
    real_sleep = asyncio.sleep

    async def fake_sleep(s, *a):
        slept.append(s)
        await real_sleep(0)

    monkeypatch.setattr(kind_call.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(kind_call.random, "random", lambda: 0.5)  # 零抖动，方便精确断言
    cfg = KindCfg(kind="demo.cap", call_retry=CallRetry(configured, ("upstream",), 4.0))
    n = 0

    async def call():
        nonlocal n
        n += 1
        raise LLMError("boom", 500, "upstream")

    with pytest.raises(LLMError):
        await kind_call.attempts(cfg, call)
    assert n == attempts
    assert slept == [4.0, 8.0] + [10.0] * (attempts - 3)
    assert all(s <= kind_call.BACKOFF_MAX_S for s in slept)


async def test_kind_call_local_timeout_not_retried_remote_timeout_retried(monkeypatch):
    monkeypatch.setattr(kind_call.random, "random", lambda: 0.5)
    cfg = KindCfg(kind="demo.timeout", call_retry=CallRetry(2, ("timeout",), 0.0))
    local_calls = 0

    async def local_fail():
        nonlocal local_calls
        local_calls += 1
        raise LLMError("slow", None, "timeout", "127.0.0.1")

    with pytest.raises(LLMError):
        await kind_call.attempts(cfg, local_fail)
    assert local_calls == 1  # 本机 timeout 已等满一次预填充，不整次翻倍重试
    assert kind_call.retryable(cfg, LLMError("slow", None, "timeout", "127.0.0.1"), local=True) is False

    remote_calls = 0

    async def remote_fail():
        nonlocal remote_calls
        remote_calls += 1
        raise LLMError("slow", None, "timeout", "api.example.com")

    with pytest.raises(LLMError):
        await kind_call.attempts(cfg, remote_fail)
    assert remote_calls == 3  # 远端 timeout 保留原重试行为

    explicit_local_calls = 0

    async def explicit_local_fail():
        nonlocal explicit_local_calls
        explicit_local_calls += 1
        raise LLMError("slow", None, "timeout")

    with pytest.raises(LLMError):
        await kind_call.attempts(cfg, explicit_local_fail, local=True)
    assert explicit_local_calls == 1


async def test_kind_call_chat_skips_timeout_retry_for_local_route():
    class _Cfg:
        def __init__(self, provs):
            self._provs = provs

        def providers_for(self, model):
            return self._provs

        def chain_for(self, role):
            return ["local-model"]

    class _LLM:
        def __init__(self, provs):
            self.cfg = _Cfg(provs)
            self.calls = 0

        async def chat(self, messages, *, role="chat", **kw):
            self.calls += 1
            raise LLMError("slow", None, "timeout", "127.0.0.1")

    cfg = KindCfg(kind="demo.chat", role="chat", call_retry=CallRetry(2, ("timeout",), 0.0))
    local_llm = _LLM([_provider("http://127.0.0.1:8000/v1")])
    with pytest.raises(LLMError):
        await kind_call.chat(local_llm, cfg, [], role="chat")
    assert local_llm.calls == 1

    remote_llm = _LLM([_provider("https://api.example.com/v1")])
    with pytest.raises(LLMError):
        await kind_call.chat(remote_llm, cfg, [], role="chat")
    assert remote_llm.calls == 3


async def test_kind_call_mixed_route_with_timeout_and_read_timeout(monkeypatch):
    monkeypatch.setattr(kind_call.random, "random", lambda: 0.5)

    class _Cfg:
        def __init__(self, provs):
            self._provs = provs

        def providers_for(self, model):
            return self._provs

        def chain_for(self, role):
            return ["local-model"]

    class _LLM:
        def __init__(self, provs, err=None, sleep=0.0):
            self.cfg = _Cfg(provs)
            self.calls = 0
            self.err = err
            self.sleep = sleep

        async def chat(self, messages, *, role="chat", **kw):
            self.calls += 1
            if self.sleep:
                await asyncio.sleep(self.sleep)
            raise self.err if self.err is not None else LLMError("slow", None, "timeout", "127.0.0.1")

    local = _provider("http://127.0.0.1:8000/v1")
    remote = _provider("https://api.example.com/v1")
    cfg = KindCfg(kind="demo.mixed", call_retry=CallRetry(2, ("timeout", "read_timeout"), 0.0))

    # 混合路由：实际失败的是本机 provider（host 本机）→ 不翻倍重试
    mixed_local = _LLM([local, remote], LLMError("slow", None, "timeout", "127.0.0.1"))
    with pytest.raises(LLMError):
        await kind_call.chat(mixed_local, cfg, [], role="chat")
    assert mixed_local.calls == 1

    # 混合路由：实际失败的是远端 provider（host 远端）→ 仍按远端重试
    mixed_remote = _LLM([local, remote], LLMError("slow", None, "timeout", "api.example.com"))
    with pytest.raises(LLMError):
        await kind_call.chat(mixed_remote, cfg, [], role="chat")
    assert mixed_remote.calls == 3

    # read_timeout 等超时类型同样受本地抑制
    read_local = _LLM([local], LLMError("slow", None, "read_timeout", "127.0.0.1"))
    with pytest.raises(LLMError):
        await kind_call.chat(read_local, cfg, [], role="chat")
    assert read_local.calls == 1
    read_remote = _LLM([remote], LLMError("slow", None, "read_timeout", "api.example.com"))
    with pytest.raises(LLMError):
        await kind_call.chat(read_remote, cfg, [], role="chat")
    assert read_remote.calls == 3

    # with_timeout 合成的 timeout_error 也要带路由归属：混合路由保守不重试，纯远端照旧重试
    tcfg = KindCfg(kind="demo.timeout", params=Params(timeout_s=0.02), call_retry=CallRetry(2, ("timeout",), 0.0))
    assert kind_call.retryable(tcfg, kind_call.timeout_error(tcfg, local=True)) is False
    mixed_slow = _LLM([local, remote], None, sleep=0.1)
    with pytest.raises(LLMError):
        await kind_call.chat(mixed_slow, tcfg, [], role="chat")
    assert mixed_slow.calls == 1
    remote_slow = _LLM([remote], None, sleep=0.1)
    with pytest.raises(LLMError):
        await kind_call.chat(remote_slow, tcfg, [], role="chat")
    assert remote_slow.calls == 3


# ---------- context_fit: 32K 小窗口比例配额、工具结果裁剪、fit 诊断 ----------

def test_context_fit_ratio_constants_and_32k_profile():
    assert context_fit.KEEP_RECENT_RATIO == 0.16
    assert context_fit.RESERVE_WINDOW_RATIO == 0.125
    assert context_fit.TRIGGER_RATIO == 0.8
    assert context_fit.TOOL_RESULT_WINDOW_RATIO == 0.05
    assert context_fit.TOOL_RESULT_MAX_TOKENS == 2048
    assert context_fit.TOOL_RESULT_MIN_TOKENS == 256
    assert context_fit.TOOL_RESULT_HEAD_RATIO / context_fit.TOOL_RESULT_TAIL_RATIO == 4.0
    assert context_fit.tool_result_limit(32768) == 1638
    assert context_fit.tool_result_limit(65536) == 2048
    assert context_fit.tool_result_limit(8192) == 409
    assert context_fit.tool_result_limit(1024) == 256

    p = context_fit.small_window_profile(32768)
    assert p == {
        "window": 32768,
        "reserve": 4096,
        "hard": 28672,
        "trigger": 26214,
        "keep_recent": 4587,
        "summary_reserve": 2621,
        "fixed": 0,
        "fixed_cap": 19006,
        "fixed_overflow": False,
        "system_budget": 10453,
        "tools_budget": 8553,
        "tool_result_limit": 1638,
    }
    assert context_fit.small_window_profile(1048576)["reserve"] == 16384  # context.toml reserve_tokens 生效


def test_context_fit_prune_tool_results_small_window():
    rows = [
        {"message_id": "u", "role": "user", "content": "问题"},
        {"message_id": "a", "role": "assistant", "content": "", "tool_calls": json.dumps(
            [{"id": "c1", "type": "function", "function": {"name": "exec", "arguments": "{}"}}])},
        {"message_id": "t", "role": "tool", "content": "A" * 20000, "tool_call_id": "c1"},
        {"message_id": "t2", "role": "tool", "content": "short", "tool_call_id": "c2"},
    ]
    original = rows[2]["content"]
    limit = context_fit.tool_result_limit(32768)
    out, pruned = context_fit.prune_tool_results(rows, 32768)
    assert pruned == 1 and len(out) == len(rows)
    assert rows[2]["content"] == original  # 只改副本
    assert out[0] is rows[0] and out[3] is rows[3]
    clipped = out[2]["content"]
    assert clipped.startswith("A" * 100) and "省略" in clipped
    assert len(clipped) < len(original)
    assert estimate_budget([{"role": "tool", "content": clipped}]) <= limit


def test_context_fit_prune_tool_results_json_and_content_parts():
    limit = context_fit.tool_result_limit(32768)
    json_obj = json.dumps({"items": ["A" * 1000 for _ in range(30)]}, ensure_ascii=False)
    json_arr = json.dumps(["B" * 3000 for _ in range(10)], ensure_ascii=False)
    parts = [{"type": "text", "text": "C" * 12000}, {"type": "text", "text": "D" * 12000}]
    parts_json = json.dumps([{"type": "text", "text": "E" * 20000}], ensure_ascii=False)
    rows = [
        {"message_id": "j1", "role": "tool", "content": json_obj, "tool_call_id": "c1"},
        {"message_id": "j2", "role": "tool", "content": json_arr, "tool_call_id": "c2"},
        {"message_id": "p1", "role": "tool", "content": parts, "tool_call_id": "c3"},
        {"message_id": "p2", "role": "tool", "content": parts_json, "tool_call_id": "c4"},
        {"message_id": "short", "role": "tool", "content": json.dumps({"ok": True}), "tool_call_id": "c5"},
    ]
    out, pruned = context_fit.prune_tool_results(rows, 32768)
    assert pruned == 4 and len(out) == len(rows)
    assert rows[0]["content"] == json_obj and rows[2]["content"] == parts  # 只改副本
    for idx in range(4):
        assert out[idx]["content"] != rows[idx]["content"]
        assert context_fit._row_tokens(out[idx]) <= limit
    assert "省略" in out[0]["content"]
    assert "省略" in out[1]["content"]
    assert isinstance(out[2]["content"], list)
    assert all("省略" in part["text"] for part in out[2]["content"])
    assert isinstance(out[3]["content"], str) and "省略" in out[3]["content"]
    assert out[4] is rows[4]


def test_context_fit_fit_window_degrades_tool_output_before_dropping_history():
    rows = [
        {"message_id": "old", "role": "user", "content": "旧" * 100},
        {"message_id": "a", "role": "assistant", "content": "", "tool_calls": json.dumps(
            [{"id": "c1", "type": "function", "function": {"name": "exec", "arguments": "{}"}}])},
        {"message_id": "t", "role": "tool", "content": "B" * 30000, "tool_call_id": "c1"},
        {"message_id": "u", "role": "user", "content": "本轮"},
    ]
    profile = context_fit.small_window_profile(32768)
    fixed = 26922
    kept, dropped, over = context_fit.fit_window(rows, 32768, fixed=fixed, pinned={"u"})
    assert over == 0
    kept_ids = [r["message_id"] for r in kept]
    assert "u" in kept_ids and "t" in kept_ids  # 工具结果被裁短后仍保留，只删最旧的非钉住组
    assert [r["message_id"] for r in dropped] == ["old"]
    tool_row = next(r for r in kept if r["message_id"] == "t")
    assert "省略" in tool_row["content"]
    assert context_fit.size(kept) + fixed <= profile["hard"]


def test_context_fit_32k_real_fixed_overflow_is_flagged():
    fixed = 37926
    profile = context_fit.small_window_profile(32768, fixed=fixed)
    assert profile["fixed"] == fixed
    assert profile["keep_recent"] == 0
    assert profile["fixed_overflow"] is True
    assert profile["fixed_cap"] == profile["trigger"] - profile["summary_reserve"]

    rows = [
        {"message_id": "u", "role": "user", "content": "本轮"},
        {"message_id": "a", "role": "assistant", "content": "", "tool_calls": json.dumps(
            [{"id": "c1", "type": "function", "function": {"name": "exec", "arguments": "{}"}}])},
        {"message_id": "t", "role": "tool", "content": "F" * 30000, "tool_call_id": "c1"},
    ]
    result = context_fit.fit_window(rows, 32768, fixed=fixed, pinned={"u"})
    assert result.fixed_overflow is True and result.status == "fixed_overflow"
    assert result.over >= fixed - profile["hard"] and result.over > 0
    kept, dropped, over = result  # 仍兼容三元组解包
    assert over == result.over and kept and "省略" in kept[-1]["content"]
    diag = context_fit.fit_window_diagnostics(rows, 32768, fixed=fixed, pinned={"u"})
    assert diag["fixed_overflow"] is True and diag["status"] == "fixed_overflow" and diag["fits"] is False

    # 固定开销超过 trigger - summary_reserve 但仍在 hard 内：即使 rows 放得下也必须标记 fixed_overflow
    near = context_fit.fit_window([{"message_id": "u", "role": "user", "content": "本轮"}], 32768,
                                  fixed=25000, pinned={"u"})
    assert near.over == 0
    assert near.fixed_overflow is True and near.status == "fixed_overflow"
    near_diag = context_fit.fit_diagnostics([{"message_id": "u", "role": "user", "content": "本轮"}],
                                            profile["hard"], fixed=25000, pinned={"u"}, window=32768)
    assert near_diag["fixed_overflow"] is True and near_diag["status"] == "fixed_overflow"


def test_context_fit_diagnostics_distinguish_fixed_and_rows_overflow():
    rows = [{"message_id": "old", "role": "user", "content": "旧" * 100},
            {"message_id": "u", "role": "user", "content": "本轮"}]
    profile = context_fit.small_window_profile(32768)
    diag = context_fit.fit_diagnostics(rows, profile["hard"], fixed=37926, pinned={"u"}, window=32768)
    assert diag["fits"] is False and diag["status"] == "fixed_overflow"
    assert diag["fixed_overflow"] is True
    assert diag["fixed_over"] == 37926 - profile["hard"]
    assert diag["window"] == 32768 and diag["profile"] == context_fit.small_window_profile(32768, fixed=37926)
    diag2 = context_fit.fit_diagnostics(rows, 10, fixed=0, pinned={"u"})
    assert diag2["fits"] is False and diag2["status"] in ("rows_overflow", "fixed_overflow")


# ---------- recovery / engines: 本地冷加载恢复预算、自动接入退避、三振不数加载瞬态、LAN 并发 ----------

def test_recovery_budget_aligned_with_rpc_route_timeout():
    assert recovery.RECOVER_BUDGET_S == 300.0
    routes = {r.name: r for r in engines.routes(None)}
    assert routes["models.recover"].timeout_s == 360.0
    assert routes["models.recover"].timeout_s >= recovery.RECOVER_BUDGET_S + 60.0


async def test_wait_for_op_result_polls_at_150ms_and_times_out(monkeypatch):
    app = SimpleNamespace()
    now = [0.0]
    monkeypatch.setattr(recovery.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(recovery, "_revision", lambda app: 0)
    monkeypatch.setattr(recovery, "_current_op", lambda app: {"operation_id": "op", "state": "running"})
    slept: list[float] = []

    async def fake_sleep(s):
        slept.append(s)
        now[0] += s

    monkeypatch.setattr(recovery.asyncio, "sleep", fake_sleep)
    result = await recovery._wait_for_op_result(app, "op")
    assert slept and set(slept) == {recovery.OP_WAIT_POLL_S} == {0.15}
    assert result["reason_code"] == "verify_timeout"


def test_engines_constants_lan_parallel_kick_backoff_start_watch():
    assert engines.LAN_PARALLEL == 64
    assert engines.FAIL_STREAK_MAX == 3
    assert engines.KICK_EVERY == 30.0
    assert engines.KICK_MAX_EVERY == 300.0
    assert [engines.kick_interval(n) for n in range(6)] == [30.0, 60.0, 120.0, 300.0, 300.0, 300.0]
    if os.environ.get("ENGINE_START_WATCH_S") is None:
        assert engines.START_WATCH_S == 600.0
    if os.environ.get("ENGINE_START_LOADING_MAX_S") is None:
        assert engines.START_LOADING_MAX_S >= 1800.0
    assert engines.is_transient_loading({"where": "local", "state": "starting"}) is True
    assert engines.is_transient_loading({"where": "local", "state": "installing"}) is True
    assert engines.is_transient_loading({"where": "local", "state": "running"}) is False
    assert engines.is_transient_loading({"where": "lan", "state": "starting"}) is False


async def test_autosetup_transient_loading_does_not_count_toward_fail_streak(monkeypatch):
    app = SimpleNamespace(
        cfg=SimpleNamespace(engine_autosetup=True, language="zh"),
        model_sources=SimpleNamespace(view=lambda refresh=False: {"chat_state": "unavailable"}),
        bus=SimpleNamespace(emit=lambda *a, **k: None),
    )
    monkeypatch.setattr(engines, "install_failed", lambda app: False)
    loading = {"engines": [{"where": "local", "state": "starting", "kind": "strata", "name": "Strata",
                            "base_url": "http://127.0.0.1:18099/v1", "engine_id": "e:strata",
                            "model": None, "models": [], "loaded": [], "registered": False}]}

    async def disc_loading(*a, **kw):
        return loading

    monkeypatch.setattr(engines, "discover", disc_loading)
    for _ in range(4):
        r = await engines.autosetup(app, auto=True)
        assert r["status"] in ("none", "failed")
    assert engines._state(app)["fail_streak"] == 0  # 加载中不累计三振
    assert engines._state(app)["loading_streak"] == 3  # 但推进退避阶梯（封顶 300s）

    running = {"engines": [{"where": "local", "state": "running", "kind": "vllm", "name": "vLLM",
                            "base_url": "http://127.0.0.1:9/v1", "engine_id": "e:vllm",
                            "model": "m", "models": ["m"], "loaded": [], "registered": False}]}

    async def disc_running(*a, **kw):
        return running

    async def adopt_fail(*a, **kw):
        return {"saved": False, "error": "check failed"}

    monkeypatch.setattr(engines, "discover", disc_running)
    monkeypatch.setattr(engines, "_adopt_impl", adopt_fail)
    r2 = await engines.autosetup(app, auto=True)
    assert r2["status"] == "failed"
    assert engines._state(app)["fail_streak"] == 1
    assert engines._state(app)["loading_streak"] == 0


async def test_kick_uses_backoff_interval_from_streak(monkeypatch):
    app = SimpleNamespace(cfg=SimpleNamespace(engine_autosetup=True), bus=SimpleNamespace(emit=lambda *a, **k: None))
    monkeypatch.setattr(engines, "install_failed", lambda app: False)
    spawned = []

    def fake_spawn(coro, **kw):
        spawned.append(1)
        coro.close()

    monkeypatch.setattr(engines.bg, "spawn", fake_spawn)
    st = engines._state(app)
    st["auto"] = True
    st["kicked"] = time.monotonic() - (engines.KICK_EVERY + 1)
    st["fail_streak"] = 2  # 退避到 120s
    assert engines.kick(app) is False and not spawned
    st["kicked"] -= engines.kick_interval(2)
    assert engines.kick(app) is True and spawned == [1]


async def test_kick_force_resets_streaks_after_fail_streak_max(monkeypatch):
    app = SimpleNamespace(cfg=SimpleNamespace(engine_autosetup=True), bus=SimpleNamespace(emit=lambda *a, **k: None))
    monkeypatch.setattr(engines, "install_failed", lambda app: False)
    spawned = []

    def fake_spawn(coro, **kw):
        spawned.append(1)
        coro.close()

    monkeypatch.setattr(engines.bg, "spawn", fake_spawn)
    st = engines._state(app)
    st["auto"] = True
    st["fail_streak"] = engines.FAIL_STREAK_MAX
    st["loading_streak"] = 3
    st["streak_logged"] = True
    st["kicked"] = time.monotonic()
    assert engines.kick(app) is False and not spawned
    assert engines.kick(app, force=True) is True and spawned == [1]
    assert st["fail_streak"] == 0 and st["loading_streak"] == 0 and st["streak_logged"] is False


async def test_autosetup_early_ready_resets_all_streak_counters(monkeypatch):
    app = SimpleNamespace(
        cfg=SimpleNamespace(engine_autosetup=True, language="zh"),
        model_sources=SimpleNamespace(view=lambda refresh=False: {"chat_state": "ready"}),
        bus=SimpleNamespace(emit=lambda *a, **k: None),
    )
    monkeypatch.setattr(engines, "install_failed", lambda app: False)
    st = engines._state(app)
    st["fail_streak"] = 2
    st["loading_streak"] = 3
    st["streak_logged"] = True
    result = await engines.autosetup(app, auto=True)
    assert result["status"] == "already"
    assert st["fail_streak"] == 0 and st["loading_streak"] == 0 and st["streak_logged"] is False


def test_engines_runtime_start_detaches_and_watcher_extends_while_loading(tmp_path, monkeypatch):
    marker = {"strata_bin": "/x/strata", "preset": "familiar-engine", "service": {"kind": "runtime"}}
    cmds = engines.control_cmds("start", marker)
    assert cmds and cmds[0][cmds[0].index("--wait") + 1] == "0"


async def test_watch_start_extends_deadline_while_container_alive_loading(tmp_path, monkeypatch):
    app = SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path, language="zh", engine_autosetup=True),
                          bus=SimpleNamespace(emit=lambda *a, **k: None))
    monkeypatch.setattr(engines, "START_WATCH_S", 10.0)
    monkeypatch.setattr(engines, "START_LOADING_MAX_S", 40.0)
    now = [0.0]
    monkeypatch.setattr(engines.time, "monotonic", lambda: now[0])

    async def fake_sleep(delay, *a, **kw):
        now[0] += float(delay)

    async def fake_ports(name):
        return []

    async def fake_state(name):
        return ("running", 0, "")

    async def fake_logs(name):
        return ""

    async def fake_ready(kind, extra=None, *, port=None):
        return now[0] >= 12.0

    monkeypatch.setattr(engines.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(engines, "_container_ports", fake_ports)
    monkeypatch.setattr(engines, "_docker_state", fake_state)
    monkeypatch.setattr(engines, "_docker_logs", fake_logs)
    monkeypatch.setattr(engines, "_port_ready", fake_ready)
    await engines._watch_start(app, "vllm", "vLLM", "vllm-c", None, False, engine_id="e:vllm:1", port=18000)
    rec = engines._last_start(app)
    assert rec and rec["state"] == "running"
