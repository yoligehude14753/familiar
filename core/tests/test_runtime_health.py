"""runtime_health：本地/远端网络冷却区分、探测租约公式、超时不触发网络冷却。"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import httpx

from pam.model import runtime_health
from pam.model.llm import LLMError
from pam.model.runtime_health import FailureEffect, RuntimeHealth, classify_failure


def _provider(base_url: str, **kw):
    p = SimpleNamespace(base_url=base_url, sign=None, proxy="", user=False,
                        engine_ctx=None, engine_gpus=None, auto_concurrency=None,
                        engine_kind=None, engine=None)
    for k, v in kw.items():
        setattr(p, k, v)
    return p


def test_local_provider_network_cooldown_is_30s_remote_60s():
    assert runtime_health.NETWORK_COOL_S_LOCAL == 30.0
    assert runtime_health.NETWORK_COOL_S == 60.0
    err = httpx.ConnectError("boom")
    local = _provider("http://127.0.0.1:18099/v1")
    lan = _provider("http://192.168.1.20:8080/v1")
    remote = _provider("https://api.example.com/v1")
    assert classify_failure(err, provider=local, model="m", has_alt=True) == FailureEffect("network", 30.0, "backend")
    assert classify_failure(err, provider=lan, model="m", has_alt=True) == FailureEffect("network", 30.0, "backend")
    assert classify_failure(err, provider=remote, model="m", has_alt=True) == FailureEffect("network", 60.0, "backend")
    assert classify_failure(LLMError("busy", 503, "upstream"), provider=local, model="m", has_alt=True) == FailureEffect("upstream", 30.0, "backend")
    assert classify_failure(LLMError("busy", 503, "upstream"), provider=remote, model="m", has_alt=True) == FailureEffect("upstream", 60.0, "backend")


def test_timeout_and_read_timeout_do_not_cool_network():
    for prov in (_provider("http://127.0.0.1:8000/v1"), _provider("https://api.example.com/v1")):
        for err in (TimeoutError("slow"), asyncio.TimeoutError("slow"), httpx.ReadTimeout("silent"),
                    LLMError("slow", None, "timeout"), LLMError("slow", None, "read_timeout")):
            assert classify_failure(err, provider=prov, model="m", has_alt=True) is None


def test_sole_source_transient_network_has_no_backend_cooldown():
    local = _provider("http://127.0.0.1:18099/v1")
    remote = _provider("https://api.example.com/v1")
    reset = httpx.RemoteProtocolError("peer reset")
    for prov in (local, remote):
        assert classify_failure(reset, provider=prov, model="m", has_alt=False) is None
        assert classify_failure(httpx.ConnectError("boom"), provider=prov, model="m", has_alt=False) is None
        assert classify_failure(LLMError("drop", None, "network"), provider=prov, model="m", has_alt=False) is None
    assert classify_failure(reset, provider=local, model="m", has_alt=True) == FailureEffect("network", 30.0, "backend")
    assert classify_failure(LLMError("drop", None, "network"), provider=local, model="m", has_alt=True) == FailureEffect("network", 30.0, "backend")
    # 单一来源也不放松硬冷却
    assert classify_failure(LLMError("auth", 401, "auth"), provider=local, model="m", has_alt=False) == FailureEffect("auth", 1800.0, "backend")
    assert classify_failure(LLMError("forbidden", 403, "forbidden"), provider=local, model="m", has_alt=False) == FailureEffect("forbidden", 1800.0, "backend")
    assert classify_failure(LLMError("quota", 402, "quota"), provider=local, model="m", has_alt=False) == FailureEffect("quota", 3600.0, "backend")
    assert classify_failure(LLMError("rate", 429, "rate"), provider=local, model="m", has_alt=False) == FailureEffect("rate", 30.0, "route")
    assert classify_failure(LLMError("limited", 429, "upstream"), provider=local, model="m", has_alt=False) == FailureEffect("rate", 30.0, "route")


def test_probe_ttl_derived_from_probe_timeout():
    assert runtime_health.probe_ttl_s(2.0) == 30.0
    assert runtime_health.probe_ttl_s(15.0) == 45.0
    assert runtime_health.probe_ttl_s(25.0) == 75.0
    assert runtime_health.PROBE_TTL_S == runtime_health.probe_ttl_s(runtime_health.PROBE_TIMEOUT_S)
    health = RuntimeHealth({}, {})
    leases = health.acquire_probes(["p"], "gen", "owner")
    assert leases and 25.0 < leases[0].expires_at - time.monotonic() <= runtime_health.PROBE_TTL_S + 1.0
