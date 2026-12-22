# /v1/health 公开口收敛（M21）：不带令牌、不是本机回环时只回公开名单里的键（一个不多一个不少）；
# 带有效令牌或本机回环直连才多出运行细节（epoch / seq / started_at / scheduler / 事件循环度量 / 库锁计数）；名册、磁盘、依赖、配置警告只给带令牌的；
# design_overrides 只给本机回环直连。伪造 / 篡改的令牌等同没带。对端地址用 X-Test-Remote 改写，不依赖钟点、不调模型。
from __future__ import annotations

from pam.entry.entry_parts import HEALTH_PUBLIC_KEYS
from test_lan_login import LAN, RELAYED, client  # noqa: F401  （client 是夹具）

PUBLIC = {"ok", "core_id", "role", "host_id", "auto_login", "claim_pending", "draining", "restarting", "primary",
          "proto", "min_proto", "naming_asked", "web_build", "core_version", "web_version",
          "features"}  # new_device 只在公网入口出现，另测；features = 这一份构建带不带 Group（PAM_GROUP），登录前就要知道
DETAIL = {"epoch", "seq", "started_at", "scheduler", "bg", "loop_lag_count", "loop_lag_max_ms", "loop_stall_stacks", "loop_p95_ms", "under_pressure",
          "stall_in_db", "stall_other", "stall_net", "stall_disk", "stall_idle", "db_lock_wait_count", "db_lock_wait_count_loop", "db_lock_wait_count_other", "db_lock_wait_max_ms",
          "db_write_hold_max_ms", "db_tx_count", "db_tx_slow_count", "db_tx_by_site", "db_reader_wait_count", "db_reader_wait_max_ms", "db_loop_reads", "db_loop_slow_reads", "bg", "limits"}
AUTHED_ONLY = {"roster", "disk", "deps", "config_warnings"}


async def health(client, remote=None, headers=None):
    h = {**({"X-Test-Remote": remote} if remote else {}), **(headers or {})}
    r = await client.get("/v1/health", headers=h)
    assert r.status == 200
    return await r.json()


async def token(client, app) -> str:
    r = await client.post("/v1/auth/login", json={"node_id": "mac1", "platform": "macos", "display_name": "我的 Mac"},
                          headers={"X-Pam-Local": app.local_token})
    assert r.status == 200
    return (await r.json())["access_token"]


def test_public_list_is_the_entry_parts_constant():
    assert HEALTH_PUBLIC_KEYS == PUBLIC | {"new_device"}


async def test_anonymous_remote_gets_exactly_public_keys(client, app):
    h = await health(client, LAN)
    assert set(h) == PUBLIC
    assert not (set(h) & (DETAIL | AUTHED_ONLY | {"design_overrides"}))
    # 公网入口多一个 new_device，仍在名单内
    pub = await health(client, LAN, {"CF-Connecting-IP": "203.0.113.9"})
    assert set(pub) == PUBLIC | {"new_device"} and pub["new_device"] == "invite"
    assert set(pub) <= HEALTH_PUBLIC_KEYS
    # 经反代 / 隧道转进来的回环也不算本机
    for hdr in RELAYED:
        assert set(await health(client, None, hdr)) <= HEALTH_PUBLIC_KEYS


async def test_valid_token_sees_details(client, app):
    tok = await token(client, app)
    h = await health(client, LAN, {"Authorization": "Bearer " + tok})
    assert (PUBLIC | DETAIL | AUTHED_ONLY) <= set(h)
    assert "design_overrides" not in h
    assert set(h) <= HEALTH_PUBLIC_KEYS | DETAIL | AUTHED_ONLY


async def test_direct_loopback_sees_details_and_overrides_but_not_roster(client, app):
    h = await health(client)
    assert (PUBLIC | DETAIL | {"design_overrides"}) <= set(h)
    assert not (set(h) & AUTHED_ONLY)


async def test_forged_or_tampered_token_is_anonymous(client, app):
    tok = await token(client, app)
    for bad in ("forged.token.value", tok[:-2] + ("aa" if not tok.endswith("aa") else "bb"), ""):
        h = await health(client, LAN, {"Authorization": "Bearer " + bad})
        assert set(h) == PUBLIC, bad
