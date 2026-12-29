"""M03 / M04 默认值显式化回归：精确引擎实例、精确启动归因、恢复操作归属与平台健康精确目标。"""
from __future__ import annotations

import inspect
import time
from types import SimpleNamespace

import pytest

from pam.model import engines, recovery
from pam.model.model_sources import SourceError
from test_engines import _rpc, app, fleet  # noqa: F401
from test_model_recovery_unified import make_app


def _empty(param: inspect.Parameter) -> bool:
    return param.default is inspect.Parameter.empty


def test_m03_m04_signatures_require_explicit_identity():
    for fn, names in (
        (engines._refs_for, ("model", "wire_model")),
        (engines._adopt_impl, ("model", "engine_id")),
        (engines.adopt, ("model", "engine_id")),
        (engines.install_plan, ("model",)),
        (engines._install_plan, ("model",)),
        (engines._start_error_for, ("engine_id", "port")),
        (engines._watch_start, ("engine_id", "port")),
        (engines.start, ("engine_id",)),
        (recovery._context_snapshot, ("sid",)),
        (recovery._engine_target_fields, ("model",)),
        (recovery._mark_verified_health, ("provider_name", "alias")),
        (recovery._verify_and_use, ("engine_id",)),
        (recovery.complete_engine_use, ("engine_id", "model", "operation_id")),
        (recovery.complete_install_use, ("operation_id",)),
    ):
        params = inspect.signature(fn).parameters
        for name in names:
            assert name in params and _empty(params[name]), (fn.__name__, name)
    verify_params = inspect.signature(recovery._verify_and_use).parameters
    assert "operation_id" not in verify_params
    begin_params = inspect.signature(recovery.begin_operation).parameters
    assert "operation_id" not in begin_params
    assert "model" not in inspect.signature(recovery.complete_install_use).parameters
    assert not hasattr(recovery, "fail_operation")
    # 必填参数缺少时在调用边界就报错，而不是悄悄用危险默认。
    with pytest.raises(TypeError):
        recovery._context_snapshot(None)
    with pytest.raises(TypeError):
        recovery._engine_target_fields(None, {})
    with pytest.raises(TypeError):
        engines.install_plan()
    with pytest.raises(TypeError):
        engines.start(None, "vllm")
    with pytest.raises(TypeError):
        engines._start_error_for(None, "vllm")


def test_refs_for_requires_wire_model_and_never_guesses():
    refs = [{"id": "a", "kind": "user", "key": engines._key("http://127.0.0.1:8080/proxy-a/v1"), "provider": None,
             "provider_name": "user:A#a", "aliases": ["src:a"], "upstream": {"src:a": "m-a"}, "wire_model": "m-a"}]
    url = "http://127.0.0.1:8080/proxy-a/v1"
    assert [r["id"] for r in engines._refs_for(refs, url, "m-a", "m-a")] == ["a"]
    assert engines._refs_for(refs, url, "m-a", None) == []
    assert [r["id"] for r in engines._refs_for(refs, url, None, None)] == ["a"]


def test_start_error_only_attributes_exact_engine_and_port():
    last = {"kind": "vllm", "state": "failed", "engine_id": "e:vllm:127.0.0.1:8000", "port": 8000,
            "at": time.time(), "error": "boom"}
    assert engines._start_error_for(last, "vllm", engine_id="e:vllm:127.0.0.1:8000", port=8000)["text"] == "引擎启动失败，请检查 Agent Computer 上的引擎。"
    assert engines._start_error_for(last, "vllm", engine_id="e:vllm:127.0.0.1:8001", port=8000) is None
    assert engines._start_error_for(last, "vllm", engine_id="e:vllm:127.0.0.1:8000", port=8001) is None
    assert engines._start_error_for(last, "vllm", engine_id="e:vllm:127.0.0.1:8000", port=None) is None
    old_record = {k: v for k, v in last.items() if k != "engine_id"}
    assert engines._start_error_for(old_record, "vllm", engine_id="e:vllm:127.0.0.1:8000", port=8000) is None


async def test_adopt_boundary_refuses_same_address_instance_substitution(app, monkeypatch):
    url = "http://127.0.0.1:18099/v1"
    rows = [
        {"engine_id": "e:strata:managed:failed", "kind": "strata", "name": "Strata", "base_url": url, "where": "local",
         "state": "failed", "models": [], "loaded": [], "model": None, "note": "安装记录不完整", "_installation": "managed"},
        {"engine_id": "e:openai:127.0.0.1:18099", "kind": "openai", "name": "OpenAI 兼容服务", "base_url": url, "where": "local",
         "state": "running", "models": ["m1"], "loaded": [], "model": "m1", "note": ""},
    ]

    async def fake_discover(app_, lan=False):
        return {"engines": [dict(x) for x in rows], "machine": {}}

    monkeypatch.setattr(engines, "discover", fake_discover)
    # 不带 engine_id：同地址两个实例无法唯一判定，拒绝而不是偷选正常实例顶替失败实例。
    r = await app.rpc_call("models.adopt", {"base_url": url})
    assert r["saved"] is False and r.get("reason_code") == "ambiguous_target"
    # 显式指定失败实例：明确拒绝，不探测同地址另一台正常实例来替代。
    bad = await app.rpc_call("models.adopt", {"base_url": url, "engine_id": "e:strata:managed:failed"})
    assert bad["saved"] is False and bad["engine_id"] == "e:strata:managed:failed" and bad.get("reason_code") == "engine_not_found"
    assert not app.model_sources._load()["items"]


async def test_start_boundary_requires_unique_engine_and_internal_has_no_kind_fallback(app, monkeypatch):
    rows = [
        {"engine_id": "e:vllm:127.0.0.1:18001", "kind": "vllm", "name": "vLLM", "base_url": "http://127.0.0.1:18001/v1",
         "where": "local", "state": "stopped", "port": 18001, "models": [], "loaded": [], "model": None, "note": "",
         "start_cmd": "systemctl --user start a.service"},
        {"engine_id": "e:vllm:127.0.0.1:18002", "kind": "vllm", "name": "vLLM", "base_url": "http://127.0.0.1:18002/v1",
         "where": "local", "state": "stopped", "port": 18002, "models": [], "loaded": [], "model": None, "note": "",
         "start_cmd": "systemctl --user start b.service"},
    ]

    async def fake_discover(app_, lan=False):
        return {"engines": [dict(x) for x in rows], "machine": {}}

    monkeypatch.setattr(engines, "discover", fake_discover)
    r = await app.rpc_call("models.engine_start", {"kind": "vllm"})
    assert r["ok"] is False and r["started"] is False and "多个" in r["auto_start_reason"]
    # 内部 start 必须给 engine_id；给了不存在的 id 也不能退回按 kind 找停着的实例。
    missing = await engines.start(app, "vllm", engine_id="e:vllm:missing")
    assert missing["ok"] is False and missing["started"] is False and "没有找到" in missing["auto_start_reason"]
    assert not engines._state(app).get("starting")


async def test_begin_operation_uniform_generation_rejects_caller_operation_id(tmp_path):
    app = make_app(tmp_path / "pam")
    try:
        with pytest.raises(SourceError):
            recovery.begin_operation(app, "verify_and_use", stage="verifying", operation_id="op-fixed")
        assert recovery._current_op(app) is None
        op, existing = recovery.begin_operation(app, "verify_and_use", stage="verifying")
        assert not existing and op["operation_id"].startswith("op") and op["operation_id"] != "op-fixed"
    finally:
        await app.llm.aclose()
        await app.close()


async def test_complete_engine_use_requires_exact_engine_and_operation(tmp_path):
    app = make_app(tmp_path / "pam")
    try:
        op, _ = recovery.begin_operation(app, "start_and_use", stage="verifying", engine_id="e:strata:127.0.0.1:18099",
                                         target={"engine_id": "e:strata:127.0.0.1:18099"}, mode="use")
        op_id = op["operation_id"]
        # operation_id 为空或不属于当前操作：拒绝且不改操作状态。
        assert await recovery.complete_engine_use(app, engine_id="e:strata:127.0.0.1:18099", port=None,
                                                  operation_id="", model=None) is False
        assert await recovery.complete_engine_use(app, engine_id="e:strata:127.0.0.1:18099", port=None,
                                                  operation_id="op-other", model=None) is False
        assert recovery._current_op(app)["state"] == "running"
        # engine_id 与 expected_target.engine_id 不一致：明确失败，不按端口或 op 字段猜实例。
        ok = await recovery.complete_engine_use(app, engine_id="e:strata:127.0.0.1:18098", port=None,
                                                operation_id=op_id, model=None)
        assert ok is False
        rec = recovery._current_op(app)
        assert rec["operation_id"] == op_id and rec["state"] == "failed" and rec["reason_code"] == "config_changed"

        op2, _ = recovery.begin_operation(app, "start_and_use", stage="verifying", engine_id="e:strata:127.0.0.1:18099",
                                          target={"engine_id": "e:strata:127.0.0.1:18099"}, mode="use")
        ok2 = await recovery.complete_engine_use(app, engine_id="", port=None,
                                                 operation_id=op2["operation_id"], model=None)
        assert ok2 is False
        rec2 = recovery._current_op(app)
        assert rec2["state"] == "failed" and rec2["reason_code"] == "engine_not_found"
    finally:
        await app.llm.aclose()
        await app.close()


def test_platform_health_requires_precise_provider_and_alias():
    class Health:
        def __init__(self):
            self.keys: list[list[str]] = []

        def success(self, keys, generation=""):
            self.keys.append(list(keys))

    class LLM:
        health = Health()
        _generation = "g"

        def _maybe_generation(self):
            return None

    app = SimpleNamespace(llm=LLM(), model_sources=SimpleNamespace(_providers_for_sid=lambda sid: []))
    recovery._mark_verified_health(app, "platform", provider_name=None, alias=None)
    recovery._mark_verified_health(app, "platform", provider_name="pa", alias=None)
    recovery._mark_verified_health(app, "platform", provider_name="", alias="chat")
    assert app.llm.health.keys == []
    recovery._mark_verified_health(app, "platform", provider_name="pa", alias="chat")
    assert app.llm.health.keys == [["pa", "pa|chat"]]
