"""Core peer transport and local ModelGate adapter for resource leases.

Uses each Core's pinned X25519 Noise identity for static ECDH. No shared bearer
secret is created. Authority peers are explicitly pinned by Core id and public
key, and every request and response is authenticated with an HKDF-derived key.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any, Mapping
from urllib.parse import urlsplit

import httpx
from aiohttp import web
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from .resource_lease_store import LeaseStatus, ResourceLeaseStore

_PATH = "/v1/model/resource-lease"
_CORE_ID = re.compile(r"[a-z2-7]{16}")
_NONCE = re.compile(r"[A-Za-z0-9_-]{24,64}")
_MAX_BODY = 64 * 1024
_MAX_CLOCK_SKEW_S = 120
_LEASE_TTL_S = 60.0
_AUTHORITY_INFO = b"Familiar Core resource lease peer v1"


class ResourceLeaseUnavailable(RuntimeError):
    """A configured shared authority could not authorize a model call."""


class ResourceLeaseLostUnknown(ResourceLeaseUnavailable):
    """A lease was lost after the provider call started, so its remote outcome is unknown."""

    result_unknown = True


@dataclass(frozen=True)
class ResourceLeaseConfig:
    resource_id: str
    capacity: int
    role: str
    authority_core_id: str
    authority_url: str = ""
    authority_public_key: str = ""
    peers: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ResourceLeaseGrant:
    resource_id: str
    lease_id: str
    owner_core: str
    owner_task: str
    attempt: int
    ttl_s: float
    remote: bool


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    if not isinstance(text, str):
        raise ValueError("public key must be base64url text")
    raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if len(raw) != 32:
        raise ValueError("public key must contain 32 bytes")
    return raw


def core_id_for_public_key(public_key: bytes) -> str:
    return base64.b32encode(hashlib.sha256(public_key).digest()[:10]).decode("ascii").lower()


def _derived_key(private_key: bytes, client_public: bytes, authority_public: bytes) -> bytes:
    try:
        local_private = X25519PrivateKey.from_private_bytes(private_key)
        local_public = _public_key(private_key)
        if local_public == client_public:
            peer_public = authority_public
        elif local_public == authority_public:
            peer_public = client_public
        else:
            raise ValueError("local host public key does not match either peer pin")
        shared = local_private.exchange(X25519PublicKey.from_public_bytes(peer_public))
    except ValueError as exc:
        raise ResourceLeaseUnavailable("peer public key is invalid") from exc
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=_AUTHORITY_INFO + client_public + authority_public,
    ).derive(shared)


def _public_key(private_key: bytes) -> bytes:
    return X25519PrivateKey.from_private_bytes(private_key).public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def _mac_input(direction: str, sender: str, receiver: str, method: str, path: str,
               timestamp: str, nonce: str, status: str, body: bytes) -> bytes:
    digest = hashlib.sha256(body).hexdigest()
    return "\n".join((direction, sender, receiver, method, path, timestamp, nonce, status, digest)).encode("utf-8")


def _signature(key: bytes, *args: Any) -> str:
    return hmac.new(key, _mac_input(*args), hashlib.sha256).hexdigest()


def _canonical(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _grant_payload(result) -> dict:
    return {
        "status": str(result.status),
        "resource_id": result.resource_id,
        "lease_id": result.lease_id,
        "owner_task": result.owner_task,
        "attempt": result.attempt,
        "expires_at": result.expires_at,
        "capacity": result.capacity,
        "active_count": result.active_count,
    }


class _RemoteLeaseClient:
    def __init__(self, *, private_key: bytes, core_id: str, config: ResourceLeaseConfig,
                 transport: httpx.AsyncBaseTransport | None = None):
        parts = urlsplit(config.authority_url)
        if (parts.scheme != "https" or not parts.netloc or parts.path not in ("", "/")
                or parts.query or parts.fragment or parts.username or parts.password):
            raise ValueError(f"resource {config.resource_id}: authority_url must be an HTTPS origin")
        if not _CORE_ID.fullmatch(config.authority_core_id):
            raise ValueError(f"resource {config.resource_id}: authority_core_id is invalid")
        try:
            public_key = _unb64(config.authority_public_key)
        except ValueError as exc:
            raise ValueError(f"resource {config.resource_id}: authority_public_key is invalid") from exc
        if core_id_for_public_key(public_key) != config.authority_core_id:
            raise ValueError(f"resource {config.resource_id}: authority id does not match its pinned public key")
        self.private_key, self.core_id = private_key, core_id
        self.authority_core_id = config.authority_core_id
        self.authority_public_key = public_key
        self.url = config.authority_url.rstrip("/") + _PATH
        self.transport = transport

    async def call(self, payload: dict) -> dict:
        body = _canonical(payload)
        nonce = _b64(secrets.token_bytes(18))
        timestamp = str(int(time.time()))
        client_pub = _public_key(self.private_key)
        key = _derived_key(self.private_key, client_pub, self.authority_public_key)
        path = _PATH
        headers = {
            "Content-Type": "application/json",
            "X-Familiar-Core-Id": self.core_id,
            "X-Familiar-Core-Pub": _b64(client_pub),
            "X-Familiar-Core-Timestamp": timestamp,
            "X-Familiar-Core-Nonce": nonce,
            "X-Familiar-Core-Signature": _signature(
                key, "request", self.core_id, self.authority_core_id, "POST", path, timestamp, nonce, "-", body
            ),
        }
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=4.0, trust_env=False,
                                         follow_redirects=False) as client:
                response = await client.post(self.url, content=body, headers=headers)
        except httpx.HTTPError as exc:
            raise ResourceLeaseUnavailable("resource authority is unreachable") from exc
        raw = response.content
        if len(raw) > _MAX_BODY:
            raise ResourceLeaseUnavailable("resource authority response is too large")
        response_ts = response.headers.get("X-Familiar-Core-Timestamp", "")
        response_nonce = response.headers.get("X-Familiar-Core-Nonce", "")
        response_sig = response.headers.get("X-Familiar-Core-Signature", "")
        if (not response_ts.isdigit() or abs(time.time() - int(response_ts)) > _MAX_CLOCK_SKEW_S
                or response_nonce != nonce or not hmac.compare_digest(
                    _signature(key, "response", self.authority_core_id, self.core_id, "POST", path,
                               response_ts, response_nonce, str(response.status_code), raw),
                    response_sig,
                )):
            raise ResourceLeaseUnavailable("resource authority response authentication failed")
        if response.status_code != 200:
            raise ResourceLeaseUnavailable(f"resource authority rejected request ({response.status_code})")
        try:
            result = json.loads(raw)
        except (ValueError, TypeError) as exc:
            raise ResourceLeaseUnavailable("resource authority returned invalid JSON") from exc
        if not isinstance(result, dict):
            raise ResourceLeaseUnavailable("resource authority returned an invalid result")
        return result


class ResourceLeaseCoordinator:
    """Routes configured resource leases to their fixed authority Core."""

    def __init__(self, data_dir, *, core_id: str, private_key: bytes,
                 configs: Mapping[str, ResourceLeaseConfig],
                 transport: httpx.AsyncBaseTransport | None = None):
        self.core_id, self.private_key = core_id, private_key
        self.configs = dict(configs)
        self.store: ResourceLeaseStore | None = None
        self.clients: dict[str, _RemoteLeaseClient] = {}
        authorities = {rid: cfg for rid, cfg in self.configs.items() if cfg.role == "authority"}
        for rid, cfg in self.configs.items():
            if cfg.role not in ("authority", "member"):
                raise ValueError(f"resource {rid}: role must be authority or member")
            if cfg.role == "member":
                self.clients[rid] = _RemoteLeaseClient(
                    private_key=private_key, core_id=core_id, config=cfg, transport=transport
                )
        if authorities:
            self.store = ResourceLeaseStore(data_dir / "resource-leases.sqlite3")
            for rid, cfg in authorities.items():
                self.store.configure(rid, cfg.capacity)
        for rid, cfg in self.configs.items():
            if cfg.role == "authority":
                if not isinstance(cfg.peers, Mapping):
                    raise ValueError(f"resource {rid}: peers must be a map of peer id to pinned public key")
                for peer_id, key in cfg.peers.items():
                    raw = _unb64(key)
                    if not _CORE_ID.fullmatch(peer_id) or core_id_for_public_key(raw) != peer_id:
                        raise ValueError(f"resource {rid}: peer id does not match its pinned public key")

    def manages(self, resource_id: str) -> bool:
        return resource_id in self.configs

    @staticmethod
    async def _store_call(method, *args):
        """Run the blocking SQLite lease operation away from the Core event loop."""
        return await asyncio.to_thread(method, *args)

    def _authority(self, resource_id: str) -> tuple[ResourceLeaseStore, ResourceLeaseConfig]:
        config = self.configs.get(resource_id)
        if self.store is None or config is None or config.role != "authority":
            raise ResourceLeaseUnavailable("resource is not locally authoritative")
        return self.store, config

    async def acquire(self, resource_id: str, owner_task: str, attempt: int,
                      ttl_s: float = _LEASE_TTL_S) -> ResourceLeaseGrant | None:
        config = self.configs.get(resource_id)
        if config is None:
            return None
        if config.role == "authority":
            store, _ = self._authority(resource_id)
            try:
                result = await self._store_call(store.acquire, resource_id, self.core_id, owner_task, attempt, ttl_s)
            except (sqlite3.Error, OSError, ValueError) as exc:
                raise ResourceLeaseUnavailable("local resource authority failed to acquire a lease") from exc
        else:
            result = await self.clients[resource_id].call({
                "action": "acquire", "resource_id": resource_id, "owner_task": owner_task,
                "attempt": attempt, "ttl_s": ttl_s,
            })
        status = result.status.value if hasattr(result, "status") else str(result.get("status") or "")
        if status == LeaseStatus.CAPACITY_UNAVAILABLE.value:
            return None
        lease_id = result.lease_id if hasattr(result, "lease_id") else result.get("lease_id")
        if status != LeaseStatus.GRANTED.value or not isinstance(lease_id, str) or not lease_id:
            raise ResourceLeaseUnavailable(f"resource authority did not grant a lease ({status or 'invalid response'})")
        return ResourceLeaseGrant(resource_id, lease_id, self.core_id, owner_task, attempt, ttl_s,
                                  config.role == "member")

    async def renew(self, grant: ResourceLeaseGrant) -> bool:
        config = self.configs.get(grant.resource_id)
        if config is None:
            raise ResourceLeaseUnavailable("resource lease configuration changed")
        if config.role == "authority":
            assert self.store is not None
            try:
                result = await self._store_call(self.store.renew, grant.lease_id, self.core_id, grant.ttl_s)
            except (sqlite3.Error, OSError, ValueError) as exc:
                raise ResourceLeaseUnavailable("local resource authority failed to renew a lease") from exc
            return result.status is LeaseStatus.GRANTED
        result = await self.clients[grant.resource_id].call({
            "action": "renew", "resource_id": grant.resource_id, "lease_id": grant.lease_id,
            "ttl_s": grant.ttl_s,
        })
        return result.get("status") == LeaseStatus.GRANTED.value

    async def release(self, grant: ResourceLeaseGrant) -> bool:
        config = self.configs.get(grant.resource_id)
        if config is None:
            return False
        if config.role == "authority":
            assert self.store is not None
            try:
                result = await self._store_call(self.store.release, grant.lease_id, self.core_id)
            except (sqlite3.Error, OSError, ValueError) as exc:
                raise ResourceLeaseUnavailable("local resource authority failed to release a lease") from exc
            return result.status is LeaseStatus.RELEASED
        result = await self.clients[grant.resource_id].call({
            "action": "release", "resource_id": grant.resource_id, "lease_id": grant.lease_id,
        })
        return result.get("status") == LeaseStatus.RELEASED.value

    async def handle_http(self, req: web.Request) -> web.Response:
        """Authenticated endpoint for lease acquire/renew/release only."""
        if req.method != "POST" or req.path != _PATH:
            return web.json_response({"error": "not_found"}, status=404)
        try:
            raw = await req.read()
            if len(raw) > _MAX_BODY:
                return web.json_response({"error": "too_large"}, status=413)
            peer_id = req.headers.get("X-Familiar-Core-Id", "")
            peer_public = _unb64(req.headers.get("X-Familiar-Core-Pub", ""))
            timestamp = req.headers.get("X-Familiar-Core-Timestamp", "")
            nonce = req.headers.get("X-Familiar-Core-Nonce", "")
            signature = req.headers.get("X-Familiar-Core-Signature", "")
            if (not _CORE_ID.fullmatch(peer_id) or core_id_for_public_key(peer_public) != peer_id
                    or not timestamp.isdigit() or abs(time.time() - int(timestamp)) > _MAX_CLOCK_SKEW_S
                    or not _NONCE.fullmatch(nonce)):
                return web.json_response({"error": "unauthorized"}, status=401)
            if self.store is None:
                return web.json_response({"error": "authority_unconfigured"}, status=503)
            try:
                key = _derived_key(self.private_key, peer_public, _public_key(self.private_key))
            except ResourceLeaseUnavailable:
                return web.json_response({"error": "unauthorized"}, status=401)
            expected = _signature(
                key, "request", peer_id, self.core_id, "POST", _PATH, timestamp, nonce, "-", raw
            )
            if not hmac.compare_digest(expected, signature):
                return web.json_response({"error": "unauthorized"}, status=401)
            try:
                payload = json.loads(raw)
            except (ValueError, TypeError):
                return web.json_response({"error": "bad_request"}, status=400)
            if not isinstance(payload, dict):
                return web.json_response({"error": "bad_request"}, status=400)
            action = payload.get("action")
            rid = payload.get("resource_id")
            cfg = self.configs.get(rid) if isinstance(rid, str) else None
            if cfg is None or cfg.role != "authority":
                return self._signed_response(key, peer_id, {"error": "resource_not_found"}, 404, nonce)
            pinned = cfg.peers.get(peer_id)
            if not pinned or not hmac.compare_digest(_unb64(pinned), peer_public):
                return web.json_response({"error": "unauthorized"}, status=401)
            if not await self._store_call(self.store.remember_peer_nonce, peer_id, nonce):
                return self._signed_response(key, peer_id, {"error": "replayed_request"}, 409, nonce)
            if action == "acquire":
                if set(payload) != {"action", "resource_id", "owner_task", "attempt", "ttl_s"}:
                    return self._signed_response(key, peer_id, {"error": "bad_request"}, 400, nonce)
                result = await self._store_call(
                    self.store.acquire, rid, peer_id, payload.get("owner_task"), payload.get("attempt"), payload.get("ttl_s")
                )
            elif action in ("renew", "release"):
                required = {"action", "resource_id", "lease_id"} | ({"ttl_s"} if action == "renew" else set())
                if set(payload) != required:
                    return self._signed_response(key, peer_id, {"error": "bad_request"}, 400, nonce)
                method = self.store.renew if action == "renew" else self.store.release
                args = (payload.get("lease_id"), peer_id, payload.get("ttl_s")) if action == "renew" \
                    else (payload.get("lease_id"), peer_id)
                result = await self._store_call(method, *args)
            else:
                return self._signed_response(key, peer_id, {"error": "bad_request"}, 400, nonce)
            return self._signed_response(key, peer_id, _grant_payload(result), 200, nonce)
        except (ValueError, TypeError, KeyError):
            return web.json_response({"error": "bad_request"}, status=400)

    def _signed_response(self, key: bytes, peer_id: str, payload: dict, status: int, nonce: str) -> web.Response:
        raw = _canonical(payload)
        timestamp = str(int(time.time()))
        signature = _signature(
            key, "response", self.core_id, peer_id, "POST", _PATH, timestamp, nonce, str(status), raw
        )
        return web.Response(
            body=raw, status=status, content_type="application/json",
            headers={
                "X-Familiar-Core-Timestamp": timestamp,
                "X-Familiar-Core-Nonce": nonce,
                "X-Familiar-Core-Signature": signature,
                "Cache-Control": "no-store",
            },
        )
