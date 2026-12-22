"""feed 机器状态素材：没配中继（没有带平台来源的 provider）时不取（不是错），不再 IndexError 让整期 feed 失败。"""
import asyncio

from unittest.mock import AsyncMock

from pam.conf import profile_seed
from pam.conf.config import load_config


async def test_open_defaults_skip_machine_status_collection(app, tmp_path, monkeypatch):
    monkeypatch.setenv(profile_seed.SEED_ENV, str(tmp_path / "missing-build-info.json"))
    monkeypatch.delenv("PAM__FEED__AHA_RADAR_URL", raising=False)
    monkeypatch.delenv("PAM__FEED__INCLUDE_MACHINE_STATUS", raising=False)
    monkeypatch.setattr(app.feed, "cfg", load_config(tmp_path / "new-core"))
    machine_status = AsyncMock(return_value=[])
    monkeypatch.setattr(app.feed, "_machine_status", machine_status)

    assert await app.feed.collect([]) == []
    machine_status.assert_not_awaited()


def test_machine_status_without_relay_is_empty(app):
    app.cfg.providers = []
    assert app.cfg.relay_urls == []
    assert asyncio.run(app.feed._machine_status()) == []


def test_machine_status_candidates_survive_without_relay(app, monkeypatch):
    """候选素材整条路径（include_machine_status 打开）在没中继时不抛。"""
    app.cfg.providers = []
    app.cfg.include_machine_status = True
    app.cfg.search_backends = []

    async def none():
        return []
    monkeypatch.setattr(app.feed, "_aha_radar", none)
    cands = asyncio.run(app.feed.collect([]))
    assert all(c.get("type") != "status" for c in cands)
