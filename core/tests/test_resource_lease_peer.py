from __future__ import annotations

import asyncio
import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from multidict import CIMultiDict

from pam.conf.config import QWEN, ModelResourceLease, ModelResource, Provider, _resource_lease_configs, load_config
from pam.model.llm import LLMClient, LLMError
from pam.model.model_gate import ModelGate, USER
from pam.model.resource_lease_peer import (
    ResourceLeaseGrant,
    ResourceLeaseLostUnknown,
    ResourceLeaseConfig,
    ResourceLeaseCoordinator,
    ResourceLeaseUnavailable,
    _b64,
    core_id_for_public_key,
)


def _sse_reply() -> bytes:
    return b'data: {"choices":[{"index":0,"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n' \
        b"data: [DONE]\n\n"


def _identity() -> tuple[bytes, bytes, str]:
    private = X25519PrivateKey.generate().private_bytes_raw()
    public = X25519PrivateKey.from_private_bytes(private).public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return private, public, core_id_for_public_key(public)


class _Request:
    def __init__(self, method: str, path: str, headers: dict[str, str], body: bytes):
        self.method, self.path, self.headers, self._body = method, path, CIMultiDict(headers), body

    async def read(self) -> bytes:
        return self._body


class _AuthorityTransport(httpx.AsyncBaseTransport):
    def __init__(self, authority: ResourceLeaseCoordinator, *, fail: bool = False):
        self.authority, self.fail = authority, fail
        self.last_request: tuple[str, str, dict[str, str], bytes] | None = None
        self.replay_next = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self.fail:
            raise httpx.ConnectError("test authority is unavailable", request=request)
        body = await request.aread()
        captured = (request.method, request.url.path, dict(request.headers), body)
        method, path, headers, payload = self.last_request if self.replay_next and self.last_request else captured
        self.replay_next = False
        self.last_request = captured
        response = await self.authority.handle_http(_Request(method, path, headers, payload))
        return httpx.Response(
            response.status,
            headers=dict(response.headers),
            content=response.body,
            request=request,
        )


def _pair(tmp_path, *, capacity: int = 1, fail: bool = False):
    authority_private, authority_public, authority_id = _identity()
    member_private, member_public, member_id = _identity()
    authority = ResourceLeaseCoordinator(
        tmp_path / "authority",
        core_id=authority_id,
        private_key=authority_private,
        configs={
            "shared": ResourceLeaseConfig(
                "shared", capacity, "authority", "", peers={member_id: _b64(member_public)}
            )
        },
    )
    transport = _AuthorityTransport(authority, fail=fail)
    member = ResourceLeaseCoordinator(
        tmp_path / "member",
        core_id=member_id,
        private_key=member_private,
        configs={
            "shared": ResourceLeaseConfig(
                "shared", capacity, "member", authority_id,
                authority_url="https://authority.example",
                authority_public_key=_b64(authority_public),
            )
        },
        transport=transport,
    )
    return authority, member, transport, authority_id, member_id


@pytest.mark.asyncio
async def test_two_cores_share_authority_capacity_and_release(tmp_path):
    authority, member, _, authority_id, _ = _pair(tmp_path, capacity=1)
    local = await authority.acquire("shared", "local-request", 1)
    remote = await member.acquire("shared", "remote-request", 1)
    assert local is not None and local.owner_core == authority_id
    assert remote is None
    assert await authority.release(local)
    remote = await member.acquire("shared", "remote-request", 1)
    assert remote is not None and remote.remote
    assert await member.renew(remote)
    assert await member.release(remote)
    assert authority.store.active_count("shared") == 0


@pytest.mark.asyncio
async def test_authenticated_peer_request_replay_is_rejected(tmp_path):
    _, member, transport, _, _ = _pair(tmp_path, capacity=2)
    grant = await member.acquire("shared", "request-a", 1)
    assert grant is not None and transport.last_request is not None
    method, path, headers, body = transport.last_request
    replay = await transport.authority.handle_http(_Request(method, path, headers, body))
    assert replay.status == 409
    assert await member.release(grant)


@pytest.mark.asyncio
async def test_model_gate_waits_for_shared_slot_before_call(tmp_path):
    authority, member, _, _, _ = _pair(tmp_path, capacity=1)
    held = await authority.acquire("shared", "held", 1)
    assert held is not None

    class ProviderStub:
        name = "remote"
        resource = ModelResource("shared", 1)
        concurrency = 1
        rpm = tpm = 0

    gate = ModelGate()
    gate.resource_leases = member
    called = asyncio.Event()

    async def call():
        called.set()
        return "done"

    task = asyncio.create_task(gate.run(ProviderStub(), call, prio=USER))
    await asyncio.sleep(0.1)
    assert not called.is_set()
    await authority.release(held)
    assert await asyncio.wait_for(task, 2) == "done"
    assert called.is_set()
    assert authority.store.active_count("shared") == 0


@pytest.mark.asyncio
async def test_model_gate_fails_closed_when_authority_is_unreachable(tmp_path):
    _, member, _, _, _ = _pair(tmp_path, fail=True)

    class ProviderStub:
        name = "remote"
        resource = ModelResource("shared", 1)
        concurrency = 1
        rpm = tpm = 0

    gate = ModelGate()
    gate.resource_leases = member
    called = False

    async def call():
        nonlocal called
        called = True
        return "must not run"

    with pytest.raises(ResourceLeaseUnavailable, match="unreachable"):
        await gate.run(ProviderStub(), call, prio=USER)
    assert not called


@pytest.mark.asyncio
async def test_lost_lease_after_provider_start_reports_unknown_outcome():
    class LeaseManager:
        def manages(self, _resource_id):
            return True

        async def acquire(self, resource_id, owner_task, attempt):
            return ResourceLeaseGrant(resource_id, "lease_x", "core_a", owner_task, attempt, 1.0, True)

        async def renew(self, _grant):
            return False

        async def release(self, _grant):
            return False

    class ProviderStub:
        name = "remote"
        resource = ModelResource("shared", 1)
        concurrency = 1
        rpm = tpm = 0

    gate = ModelGate()
    gate.resource_leases = LeaseManager()
    called = asyncio.Event()

    async def call():
        called.set()
        await asyncio.sleep(10)
        return "unknown"

    with pytest.raises(ResourceLeaseLostUnknown) as raised:
        await asyncio.wait_for(gate.run(ProviderStub(), call, prio=USER), 3)
    assert raised.value.result_unknown
    assert called.is_set()


@pytest.mark.asyncio
async def test_unexpected_renewal_error_cancels_provider_and_reports_unknown_outcome():
    class LeaseManager:
        def manages(self, _resource_id):
            return True

        async def acquire(self, resource_id, owner_task, attempt):
            return ResourceLeaseGrant(resource_id, "lease_x", "core_a", owner_task, attempt, 1.0, True)

        async def renew(self, _grant):
            raise RuntimeError("unexpected renewal failure")

        async def release(self, _grant):
            return False

    class ProviderStub:
        name = "remote"
        resource = ModelResource("shared", 1)
        concurrency = 1
        rpm = tpm = 0

    gate = ModelGate()
    gate.resource_leases = LeaseManager()
    called = asyncio.Event()
    cancelled = asyncio.Event()

    async def call():
        called.set()
        try:
            await asyncio.sleep(10)
        finally:
            cancelled.set()

    with pytest.raises(ResourceLeaseLostUnknown, match="renewal failed") as raised:
        await asyncio.wait_for(gate.run(ProviderStub(), call, prio=USER), 3)
    assert raised.value.result_unknown
    assert called.is_set()
    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_provider_completion_after_lease_deadline_is_unknown_while_renewal_is_pending():
    class LeaseManager:
        def manages(self, _resource_id):
            return True

        async def acquire(self, resource_id, owner_task, attempt):
            return ResourceLeaseGrant(resource_id, "lease_x", "core_a", owner_task, attempt, 1.0, True)

        async def renew(self, _grant):
            await asyncio.sleep(1.0)
            raise RuntimeError("renewal response arrived after lease expiry")

        async def release(self, _grant):
            return False

    class ProviderStub:
        name = "remote"
        resource = ModelResource("shared", 1)
        concurrency = 1
        rpm = tpm = 0

    gate = ModelGate()
    gate.resource_leases = LeaseManager()
    called = asyncio.Event()
    cancelled = asyncio.Event()

    async def call():
        called.set()
        try:
            await asyncio.sleep(1.1)
            return "must-not-be-accepted"
        finally:
            cancelled.set()

    with pytest.raises(ResourceLeaseLostUnknown) as raised:
        await asyncio.wait_for(gate.run(ProviderStub(), call, prio=USER), 3)
    assert raised.value.result_unknown
    assert called.is_set()
    assert cancelled.is_set()


def test_config_resource_lease_requires_provider_capacity_and_pins(tmp_path):
    authority_private, authority_public, authority_id = _identity()
    member_private, member_public, member_id = _identity()
    provider = Provider(
        "test", "https://model.example/v1", resource=ModelResource("shared", 3)
    )
    authority = _resource_lease_configs({
        "resources": [{
            "resource_id": "shared",
            "role": "authority",
            "peers": {member_id: _b64(member_public)},
        }]
    }, [provider])
    assert authority["shared"] == ModelResourceLease(
        "shared", 3, "authority", "", peers={member_id: _b64(member_public)}
    )
    member = _resource_lease_configs({
        "resources": [{
            "resource_id": "shared",
            "role": "member",
            "authority_url": "https://authority.example",
            "authority_core_id": authority_id,
            "authority_public_key": _b64(authority_public),
        }]
    }, [provider])
    assert member["shared"].capacity == 3
    with pytest.raises(ValueError, match="必须同时出现在"):
        _resource_lease_configs({"resources": [{"resource_id": "other", "role": "authority"}]}, [provider])
    with pytest.raises(ValueError, match="HTTPS URL"):
        _resource_lease_configs({
            "resources": [{
                "resource_id": "shared",
                "role": "member",
                "authority_url": "http://authority.example",
                "authority_core_id": authority_id,
                "authority_public_key": _b64(authority_public),
            }]
        }, [provider])


@pytest.mark.asyncio
async def test_resource_unavailable_skips_same_resource_but_allows_other_resource_fallback(tmp_path, monkeypatch):
    cfg = load_config(tmp_path)
    cfg.providers = [
        Provider("same-a", "https://same-a.example/v1", None, [QWEN],
                 resource=ModelResource("shared", 1)),
        Provider("same-b", "https://same-b.example/v1", None, [QWEN],
                 resource=ModelResource("shared", 1)),
        Provider("other", "https://other.example/v1", None, [QWEN],
                 resource=ModelResource("different", 1)),
    ]
    cfg.probe_ttl_s = 0

    class LeaseManager:
        def manages(self, resource_id):
            return resource_id == "shared"

        async def acquire(self, _resource_id, _owner_task, _attempt):
            raise ResourceLeaseUnavailable("authority is offline")

    seen = []
    llm = LLMClient(cfg, transport=httpx.MockTransport(
        lambda req: seen.append(req.url.host) or httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=_sse_reply()
        )
    ))
    llm.gate.resource_leases = LeaseManager()

    async def rank(providers):
        return providers

    monkeypatch.setattr(llm, "rank", rank)
    result = await llm.chat([{"role": "user", "content": "hello"}])
    assert result.text == "ok"
    assert seen == ["other.example"]


@pytest.mark.asyncio
async def test_unknown_provider_outcome_stops_candidate_chain_without_fallback(tmp_path, monkeypatch):
    cfg = load_config(tmp_path)
    cfg.providers = [
        Provider("first", "https://first.example/v1", None, [QWEN],
                 resource=ModelResource("shared", 1)),
        Provider("backup", "https://backup.example/v1", None, [QWEN],
                 resource=ModelResource("different", 1)),
    ]
    cfg.probe_ttl_s = 0
    seen = []

    class LostGate:
        async def run(self, _provider, _call, **_kwargs):
            raise ResourceLeaseLostUnknown("request outcome is unknown")

    llm = LLMClient(cfg, transport=httpx.MockTransport(
        lambda req: seen.append(req.url.host) or httpx.Response(500)
    ), gate=LostGate())

    async def rank(providers):
        return providers

    monkeypatch.setattr(llm, "rank", rank)
    with pytest.raises(LLMError) as raised:
        await llm.chat([{"role": "user", "content": "hello"}])
    assert raised.value.kind == "resource_lease_unknown"
    assert raised.value.result_unknown is True
    assert seen == []
