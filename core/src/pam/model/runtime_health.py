"""进程内模型运行健康与失败分类的唯一入口。

配置是否存在（usable）、凭据能否读取、分享业务终态和一次请求当前能否尝试是四个不同事实。
这里只记录最后一种运行时事实：按后端（Provider）和路由（Provider + 模型）记冷却、原因、
观测时间、最近成功与单飞恢复资格。持久配置仍归 ModelSources，模型门并发退避仍归 ModelGate。
"""
from __future__ import annotations

import ipaddress
import inspect
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from .model_errors import share_code

NETWORK_COOL_S = 60.0
NETWORK_COOL_S_LOCAL = 30.0  # 本机 / 自有引擎恢复快：冷却短一半，尽快让单飞探测确认端口是否已就绪
DEFAULT_COOL_S = {"auth": 1800.0, "forbidden": 1800.0, "quota": 3600.0, "rate": 30.0}
PROBE_TIMEOUT_S = 2.0  # 与 conf.config.probe_timeout_s 默认一致；PROBE_TTL_S 按它推导，探测超时变长时租约跟着变长
PROBE_TTL_MIN_S = 30.0
TIMEOUT_KINDS = ("timeout", "read_timeout", "write_timeout", "pool_timeout")


def probe_ttl_s(probe_timeout_s: float | None = None) -> float:
    """探测租约至少 30 秒、且至少覆盖 3 次完整探测超时（避免慢网络下租约先过期被别的请求抢走）。"""
    timeout = PROBE_TIMEOUT_S if probe_timeout_s is None else float(probe_timeout_s)
    return max(PROBE_TTL_MIN_S, 3.0 * timeout)


PROBE_TTL_S = probe_ttl_s()
# 真实成功只解除本次确实证明可用的暂时故障；撤销 / 失效 / 额度限制不能被另一次成功顺带清掉。
HARD_REASONS = frozenset({"auth", "forbidden", "quota", "revoked", "kicked", "expired", "invalid_token",
                          "daily_limit", "device_daily_limit", "total_limit", "vision"})


def is_local_host(host: str) -> bool:
    """回环 / 私网 / 链路本地 / .local / 单段局域网主机名都算本机或自有局域网。"""
    h = str(host or "").strip().strip("[]").lower()
    if not h:
        return False
    if h in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
        return True
    try:
        ip = ipaddress.ip_address(h)
        return bool(ip.is_loopback or ip.is_private or ip.is_link_local)
    except ValueError:
        return h.endswith(".local") or "." not in h


def is_local_url(url: str) -> bool:
    try:
        host = (urlsplit(str(url or "")).hostname or "").lower()
    except ValueError:
        return False
    return is_local_host(host)


def is_local_provider(provider: Any) -> bool:
    """本机 / 自有局域网 / 引擎自报本机事实的 Provider；共享来源（sign）和非直连代理不算。"""
    if provider is None or getattr(provider, "sign", None):
        return False
    proxy = str(getattr(provider, "proxy", "") or "").strip().lower()
    if proxy not in ("", "direct"):
        return False
    if any(getattr(provider, attr, None) not in (None, "", 0, False)
           for attr in ("engine_ctx", "engine_gpus", "auto_concurrency", "engine_kind", "engine")):
        return True
    return is_local_url(str(getattr(provider, "base_url", "") or ""))


@dataclass(frozen=True)
class ProbeLease:
    """一次恢复探测的租约：只有持有者能释放，过期后视图与选路都按可重新领取处理。"""
    key: str
    generation: str
    owner: str
    expires_at: float
    seq: int = 0


@dataclass(frozen=True)
class FailureEffect:
    reason: str
    seconds: float | None
    scope: str = "backend"  # backend | route | source


def classify_failure(err: BaseException, *, provider: Any, model: str, has_alt: bool = False) -> FailureEffect | None:
    """把一次真实调用失败映射成健康影响；取消、连接池等待、内容/能力错误都不污染来源健康。"""
    kind = getattr(err, "kind", None) or ""
    status = getattr(err, "status", None)
    if err.__class__.__name__ == "CancelledError":
        return None
    network_cool = NETWORK_COOL_S_LOCAL if is_local_provider(provider) else NETWORK_COOL_S
    # 共享来源：冷却秒数来自中继错误（owner_offline / revoked / daily_limit / busy ...）。
    cool = getattr(err, "cool", None)
    if cool is not None and isinstance(cool, (int, float)) and cool > 0:
        code = share_code(str(err))
        if not code:
            raw_kind = kind[len("share_"):] if kind.startswith("share_") else ""
            code = {"relay_down": "relay_down", "offline": "owner_offline", "invalid": "invalid_token",
                    "owner_busy": "owner_limit", "owner_error": "owner_error"}.get(raw_kind, raw_kind or "share_error")
        return FailureEffect(str(code), float(cool), "source")
    if kind.startswith("share_"):
        # 共享业务错误即便没带 cool 字段（例如测试替身）也不能被当成普通 5xx 后标成网络离线。
        raw = kind[len("share_"):]
        code = {"offline": "owner_offline", "relay_down": "relay_down", "busy": "busy", "daily": "daily_limit",
                "total": "total_limit", "revoked": "revoked", "kicked": "kicked", "expired": "expired",
                "invalid": "invalid_token", "owner_busy": "owner_limit", "short": "owner_limit",
                "owner_error": "owner_error", "owner_no_model": "owner_error"}.get(raw, raw)
        if code in ("busy",):
            return FailureEffect(code, 5.0, "source")
        if code in ("owner_offline", "relay_down", "daily_limit", "total_limit", "owner_limit",
                    "revoked", "kicked", "expired", "invalid_token", "owner_error"):
            sec = {"owner_offline": 60.0, "relay_down": 60.0, "daily_limit": 60.0, "total_limit": 3600.0,
                   "owner_limit": 60.0, "owner_error": 60.0, "revoked": 0.0, "kicked": 0.0, "expired": 0.0,
                   "invalid_token": 60.0}.get(code, 60.0)
            return FailureEffect(code, sec if sec > 0 else None, "source") if sec > 0 else None
    # 普通超时 / 读超时 / 写超时只是慢或卡，不凭一次慢响应判死（连接超时 ConnectTimeout 是明确的连接失败，下面照常算网络）。
    if kind in TIMEOUT_KINDS:
        return None
    if isinstance(err, (TimeoutError, httpx.ReadTimeout, httpx.WriteTimeout)):
        return None
    if isinstance(err, httpx.PoolTimeout):
        return None
    if kind in ("auth", "forbidden", "quota"):
        return FailureEffect(kind, DEFAULT_COOL_S[kind], "backend")
    if kind == "rate":
        return FailureEffect("rate", DEFAULT_COOL_S["rate"], "route")
    if kind == "vision":
        return FailureEffect("vision", network_cool, "route")
    if kind == "image" or kind in ("context", "too_long", "model", "bad_request", "source_gone", "config", "region",
                                   "paid_fallback_needs_ok", "plain_http", "empty_reply", "unsupported"):
        return None
    # 普通超时、读超时、模型加载慢：不凭一次慢响应判死。明确的连接失败 / 连接中断才算。
    if kind in ("connect", "proxy", "network"):
        # 单一来源没有可切换的备选：瞬断不写后端级冷却，下次用户重试 / 下一轮直接再试已恢复的来源。
        return None if not has_alt else FailureEffect("network", network_cool, "backend")
    if isinstance(err, (httpx.ConnectError, httpx.ConnectTimeout, httpx.ProxyError, httpx.ReadError,
                        httpx.RemoteProtocolError, httpx.WriteError)):
        return None if not has_alt else FailureEffect("network", network_cool, "backend")
    if status in (502, 503):
        return FailureEffect("upstream", network_cool, "backend" if has_alt else "route")
    if status == 429:
        return FailureEffect("rate", DEFAULT_COOL_S["rate"], "route")
    if kind in ("upstream",) and status in (502, 503):
        return FailureEffect("upstream", network_cool, "backend")
    return None


class RuntimeHealth:
    """共享的冷却表（键与 LLMClient._down / down_why 共用）+ 元数据。"""

    def __init__(self, down: dict[str, float], why: dict[str, str], *, cfg: Any = None,
                 probe_timeout_s: float | None = None):
        self.down = down
        self.why = why
        # 探测租约要跟着实时 probe_timeout_s 走：显式传入 cfg / probe_timeout_s，或从 LLMClient 构造处捕获 cfg 引用
        #（LLMClient 把 self.health 建在这里时不带配置；租约每次领取都重新读 cfg.probe_timeout_s，运行中改配置也生效）。
        if cfg is None and probe_timeout_s is None:
            try:
                frame = inspect.currentframe()
                caller = frame.f_back if frame is not None else None
                owner = (caller.f_locals or {}).get("self") if caller is not None else None
                candidate = getattr(owner, "cfg", None) if owner is not None else None
                if candidate is not None and hasattr(candidate, "probe_timeout_s"):
                    cfg = candidate
                del frame, caller
            except (AttributeError, TypeError, ValueError, RuntimeError, NameError):
                pass
        self._cfg = cfg
        self.probe_timeout_s = probe_timeout_s
        self.meta: dict[str, dict[str, Any]] = {}

    def _live_probe_timeout_s(self, probe_timeout_s: float | None = None) -> float:
        value: Any = probe_timeout_s
        if value is None:
            value = self.probe_timeout_s
            if callable(value):
                value = value()
        if value is None and self._cfg is not None:
            value = getattr(self._cfg, "probe_timeout_s", None)
        if value is None:
            value = PROBE_TIMEOUT_S
        try:
            return float(value)
        except (TypeError, ValueError):
            return float(PROBE_TIMEOUT_S)

    def until(self, key: str) -> float:
        return float(self.down.get(key, 0.0) or 0.0)

    def reason(self, key: str, now: float | None = None) -> str | None:
        now = time.monotonic() if now is None else now
        return self.why.get(key) if self.until(key) > now else None

    def cool(self, keys: list[str], reason: str, seconds: float, *, generation: str = "") -> None:
        if seconds is None or seconds <= 0:
            return
        now = time.monotonic()
        until = now + float(seconds)
        for key in keys:
            self.down[key] = max(self.until(key), until)
            self.why[key] = reason
            rec = self.meta.setdefault(key, {})
            rec.update(state="cooling", reason=reason, observed_at=now, retry_at=self.down[key],
                       generation=generation, probe_inflight=False)
            rec.pop("lease_until", None)
            rec.pop("lease_owner", None)
            rec.pop("lease_generation", None)
            rec["consecutive_failures"] = int(rec.get("consecutive_failures") or 0) + 1

    def uncool(self, keys: list[str], *, healthy: bool = False, generation: str = "", keep_reason: bool = False) -> None:
        now = time.monotonic()
        for key in keys:
            self.down.pop(key, None)
            if not keep_reason:
                self.why.pop(key, None)
            rec = self.meta.setdefault(key, {})
            rec.update(state="healthy" if healthy else "unknown", reason=None if not keep_reason else rec.get("reason"),
                       observed_at=now, retry_at=0.0, generation=generation, probe_inflight=False)
            rec.pop("lease_until", None)
            rec.pop("lease_owner", None)
            rec.pop("lease_generation", None)
            if healthy:
                rec.update(last_success_at=now, consecutive_failures=0)

    def success(self, keys: list[str], *, generation: str = "") -> None:
        now = time.monotonic()
        for key in keys:
            # 仍有效的硬故障（额度 / 撤销 / 失效 / 认证）只记成功证据，不顺带解除冷却。
            if self.until(key) > now and self.why.get(key) in HARD_REASONS:
                rec = self.meta.setdefault(key, {})
                rec.update(last_success_at=now, observed_at=now)
                continue
            self.uncool([key], healthy=True, generation=generation)

    def probe_active(self, key: str, *, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        rec = self.meta.get(key) or {}
        return bool(rec.get("probe_inflight")) and float(rec.get("lease_until") or 0.0) > now

    def invalidate(self, names: set[str]) -> None:
        """按变化的来源 / Provider 路径失效对应记录，不动其他后端。"""
        if not names:
            return
        def hit(key: str) -> bool:
            return key in names or key.split("|", 1)[0] in names
        for store in (self.down, self.why, self.meta):
            for key in [k for k in list(store) if hit(k)]:
                store.pop(key, None)

    def state(self, keys: list[str], *, now: float | None = None, generation: str = "") -> dict[str, Any]:
        """把若干键聚合成一行摘要；全部冷却才 cooling，任一健康且无全局冷却可算 healthy。"""
        now = time.monotonic() if now is None else now
        active = [k for k in keys if self.until(k) > now]
        if active:
            reasons = [self.why.get(k) for k in active]
            reason = next((r for r in reasons if r), None)
            retry = max(self.until(k) for k in active)
            probing = any(self.probe_active(k, now=now) for k in keys)
            return {"state": "probing" if probing else "cooling", "reason": reason,
                    "retry_at": retry, "observed_at": max((self.meta.get(k, {}).get("observed_at") or 0.0) for k in active)}
        states = [self.meta.get(k) or {} for k in keys]
        if any(self.probe_active(k, now=now) for k in keys):
            return {"state": "probing", "reason": None, "retry_at": 0.0,
                    "observed_at": max((s.get("observed_at") or 0.0) for s in states)}
        if any(self.needs_probe(k, now=now) for k in keys):
            reason = next(((self.meta.get(k) or {}).get("reason") for k in keys if self.needs_probe(k, now=now)), None)
            return {"state": "unknown", "reason": reason, "retry_at": 0.0,
                    "observed_at": max((s.get("observed_at") or 0.0) for s in states)}
        if keys and any((s.get("state") == "healthy" or s.get("last_success_at")) for s in states):
            return {"state": "healthy", "reason": None, "retry_at": 0.0,
                    "observed_at": max((s.get("observed_at") or s.get("last_success_at") or 0.0) for s in states)}
        last = max((s.get("observed_at") or s.get("last_success_at") or 0.0 for s in states), default=0.0)
        reason = next((s.get("reason") for s in reversed(states) if s.get("reason")), None)
        return {"state": "unknown", "reason": reason, "retry_at": 0.0, "observed_at": last}

    def needs_probe(self, key: str, *, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        rec = self.meta.get(key) or {}
        return bool(rec.get("reason")) and self.until(key) <= now

    def acquire_probes(self, keys: list[str], generation: str, owner: str, ttl: float | None = None, *,
                       probe_timeout_s: float | None = None) -> list[ProbeLease] | None:
        """一次性领取一组键的租约：任一键被别的所有者占着就一个都不领，不留半份资格。
        ttl 未显式给出时按领取当时的实时 probe_timeout_s 推导（至少 3 个完整探测超时、且不低于 30s）。"""
        keys = list(dict.fromkeys(keys))
        if not keys:
            return []
        if not owner:
            return None
        live_ttl = probe_ttl_s(self._live_probe_timeout_s(probe_timeout_s))
        if ttl is None:
            ttl = live_ttl
        elif probe_timeout_s is not None:
            ttl = max(float(ttl), live_ttl)
        elif float(ttl) >= PROBE_TTL_S:
            # LLMClient.acquire_route 默认传 30s；实时 probe_timeout_s 变大时把租约抬到覆盖 3 次探测
            ttl = max(float(ttl), live_ttl)
        else:
            ttl = float(ttl)
        now = time.monotonic()
        expires = now + float(ttl)
        for key in keys:
            rec = self.meta.get(key) or {}
            if self.probe_active(key, now=now) and rec.get("lease_owner") != owner:
                return None
        leases: list[ProbeLease] = []
        for key in keys:
            rec = self.meta.setdefault(key, {})
            seq = int(rec.get("probe_seq") or 0) + 1
            rec.update(state="probing", probe_inflight=True, lease_until=expires, lease_owner=owner,
                       lease_generation=str(generation or ""), probe_seq=seq, observed_at=now)
            leases.append(ProbeLease(key=key, generation=str(generation or ""), owner=owner,
                                     expires_at=expires, seq=seq))
        return leases

    def lease_active(self, lease: ProbeLease | None, *, now: float | None = None) -> bool:
        if not isinstance(lease, ProbeLease):
            return False
        now = time.monotonic() if now is None else now
        if lease.expires_at <= now:
            return False
        rec = self.meta.get(lease.key) or {}
        return (bool(rec.get("probe_inflight")) and rec.get("lease_owner") == lease.owner
                and str(rec.get("lease_generation") or "") == lease.generation
                and int(rec.get("probe_seq") or 0) == lease.seq
                and abs(float(rec.get("lease_until") or 0.0) - lease.expires_at) < 1e-6)

    def lease_result_current(self, lease: ProbeLease | None) -> bool:
        """结果写入资格绑定领取时的单调租约序号：被后继请求接管过后永不恢复。"""
        if not isinstance(lease, ProbeLease):
            return False
        rec = self.meta.get(lease.key) or {}
        return int(rec.get("probe_seq") or 0) == lease.seq

    def release_probe(self, lease: ProbeLease | None) -> bool:
        if not isinstance(lease, ProbeLease):
            return False
        rec = self.meta.get(lease.key)
        if not rec or not self.lease_active(lease):
            return False
        rec["probe_inflight"] = False
        rec.pop("lease_until", None)
        rec.pop("lease_owner", None)
        rec.pop("lease_generation", None)
        if rec.get("state") == "probing":
            rec["state"] = "unknown"
        return True
