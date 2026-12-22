# M01 敏感默认值治理：LLM 执行文件显式目标、探测租约归属、图片外发授权边界与 token_file 缺失路径。
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from pam.conf.config import QWEN, Provider, load_config
from pam.model.llm import LLMClient, LLMError

IMG = {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}
MSGS_IMG = [{"role": "user", "content": [{"type": "text", "text": "看图"}, IMG]}]
MSGS = [{"role": "user", "content": "hi"}]


def _sse() -> httpx.Response:
    payload = {"model": "m", "choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": "stop"}]}
    body = ": ping\n\ndata: " + json.dumps(payload) + "\n\ndata: [DONE]\n\n"
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())


def _ok_handler(seen: list | None = None):
    def h(req: httpx.Request):
        if seen is not None:
            seen.append(req)
        return _sse()
    return h


def _cfg(tmp_path, providers):
    c = load_config(tmp_path)
    c.providers = providers
    c.max_retries = 0
    c.fallback = []
    c.probe_ttl_s = 0
    return c


def test_source_health_dead_method_removed():
    assert not hasattr(LLMClient, "source_health")


def test_provider_health_requires_explicit_model(tmp_path):
    tok = tmp_path / "tok"
    tok.write_text("secret")
    llm = LLMClient(_cfg(tmp_path, [Provider("p", "http://127.0.0.1:9/v1", tok, ["*"])]))
    with pytest.raises(TypeError):
        llm.provider_health("p")  # type: ignore[call-arg]
    assert llm.provider_health("p", None)["state"] == "unknown"
    assert llm.provider_health("p", QWEN)["state"] == "unknown"


async def test_route_block_is_read_only_and_acquire_requires_owner_generation(tmp_path):
    tok = tmp_path / "tok"
    tok.write_text("secret")
    prov = Provider("p", "http://127.0.0.1:9/v1", tok, ["*"])
    llm = LLMClient(_cfg(tmp_path, [prov]))
    mdl = QWEN
    keys = [prov.name, f"{prov.name}|{mdl}"]

    async def recoverable():
        llm.health.cool(keys, "upstream", 0.01, generation=llm._generation)
        await asyncio.sleep(0.03)
        assert all(llm.health.needs_probe(k) for k in keys)

    await recoverable()
    assert llm.route_block(prov, mdl)[0] == "eligible"
    assert not any(llm.health.probe_active(k) for k in keys)  # 只读：不领取租约
    assert not any((llm.health.meta.get(k) or {}).get("probe_inflight") for k in keys)

    # owner / generation 必填；空 owner 不得领取租约
    with pytest.raises(TypeError):
        llm.acquire_route(prov, mdl)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        llm.acquire_route(prov, mdl, owner="o", generation="g", bogus=True)  # type: ignore[call-arg]
    st, _why, _retry, leases = llm.acquire_route(prov, mdl, owner="", generation=llm._generation)
    assert st == "probing" and leases == []
    assert not any(llm.health.probe_active(k) for k in keys)

    await recoverable()
    st, _why, _retry, leases = llm.acquire_route(prov, mdl, owner="owner-a", generation=llm._generation)
    assert st == "eligible" and leases and all(lease.owner == "owner-a" for lease in leases)
    assert all(llm.health.probe_active(k) for k in keys)
    assert all(llm.health.release_probe(lease) for lease in leases)


async def test_request_plan_requires_explicit_model_and_cloud_permission(tmp_path):
    tok = tmp_path / "tok"
    tok.write_text("secret")
    local = Provider("local", "http://127.0.0.1:9/v1", tok, ["*"])
    paid = Provider("cloud", "https://api.example.com/v1", tok, ["*"], user=True)
    llm = LLMClient(_cfg(tmp_path, [local]))
    with pytest.raises(TypeError):
        llm.request_plan("chat")  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        llm.request_plan("chat", None, has_images=False)  # type: ignore[call-arg, arg-type]

    # 无图调用：显式 None 不受图片授权影响，付费来源照常可执行
    paid_llm = LLMClient(_cfg(tmp_path, [paid]))
    plan = paid_llm.request_plan("chat", None, allow_cloud_images=None, has_images=False)
    assert plan["by_model"].get(QWEN) and plan["by_model"][QWEN][0]["eligible"] is True

    # 有图 + None：非 OWN 付费来源按拒绝/不可用处理；显式授权回调才放行
    plan = paid_llm.request_plan("chat", None, allow_cloud_images=None, has_images=True)
    assert not plan["by_model"].get(QWEN)
    blocked = [p for p in plan["paths"] if p.get("provider") == "cloud"]
    assert blocked and all(p["blocked_reason"] == "image_denied" and p["blocked_kind"] == "image" for p in blocked)
    plan = paid_llm.request_plan("chat", None, allow_cloud_images=lambda: True, has_images=True)
    assert plan["by_model"].get(QWEN) and plan["by_model"][QWEN][0]["eligible"] is True
    plan = paid_llm.request_plan("chat", None, allow_cloud_images=lambda: False, has_images=True)
    assert not plan["by_model"].get(QWEN)

    # OWN 本地来源即使没有回调也允许收图
    plan = llm.request_plan("chat", None, allow_cloud_images=None, has_images=True)
    assert plan["by_model"].get(QWEN) and plan["by_model"][QWEN][0]["eligible"] is True


async def test_chat_image_owner_local_allowed_but_paid_requires_permission(tmp_path):
    tok = tmp_path / "tok"
    tok.write_text("secret")
    local = Provider("local", "http://127.0.0.1:9/v1", tok, ["*"])
    paid = Provider("cloud", "https://api.example.com/v1", tok, ["*"], user=True)

    seen: list[httpx.Request] = []
    llm = LLMClient(_cfg(tmp_path, [local]), transport=httpx.MockTransport(_ok_handler(seen)))
    r = await llm.chat(MSGS_IMG, role="chat")
    assert r.text == "ok" and len(seen) == 1
    assert "data:image/png;base64," in json.loads(seen[0].content)["messages"][0]["content"][1]["image_url"]["url"]

    # 付费来源：没有授权回调时拒绝图片，且一个请求都不发
    seen.clear()
    paid_llm = LLMClient(_cfg(tmp_path, [paid]), transport=httpx.MockTransport(_ok_handler(seen)))
    with pytest.raises(LLMError) as ei:
        await paid_llm.chat(MSGS_IMG, role="chat")
    assert ei.value.kind == "image" and not seen
    # 显式授权后才发送
    r = await paid_llm.chat(MSGS_IMG, role="chat", allow_cloud_images=lambda: True)
    assert r.text == "ok" and len(seen) == 1


async def test_token_now_requires_explicit_model(tmp_path):
    tok = tmp_path / "tok"
    tok.write_text("secret")
    prov = Provider("p", "http://127.0.0.1:9/v1", tok, ["*"])
    llm = LLMClient(_cfg(tmp_path, [prov]))
    gen = llm._maybe_generation()
    with pytest.raises(TypeError):
        llm._token_now(prov, generation=gen)  # type: ignore[call-arg]
    with pytest.raises(ValueError):
        llm._token_now(prov, None, generation=gen)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        llm._token_now(prov, "", generation=gen)
    assert llm._token_now(prov, QWEN, generation=gen) == "secret"


async def test_missing_token_file_fails_with_llm_error_not_unbound_local(tmp_path):
    missing = tmp_path / "missing.token"
    prov = Provider("missing", "https://api.example.com/v1", missing, ["*"])
    llm = LLMClient(_cfg(tmp_path, [prov]))
    # diagnostic 跳过资格过滤，走到 per-provider 的 token 文件存在性检查（W16 的 af 先用后定义路径）
    with pytest.raises(LLMError, match="token 文件不存在"):
        await llm.chat(MSGS, role="diagnostic")
