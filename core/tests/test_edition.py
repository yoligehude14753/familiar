# 「无限模式」单一开关（pam.conf.edition，policies/edition.toml）：包内默认是正式版行为；edition.set 写覆盖文件后热生效，
# 人机验证分叉（browser/edition.py）、客户端下发（client_config 的 edition / orchestration 段）与跨设备编排跟着变；关回去 = 回到正式版行为。
from __future__ import annotations

import pytest

from pam.base import design
from pam.browser import edition as browser_edition
from pam.conf import client_config, edition

pytestmark = pytest.mark.real_edition


def test_package_default_is_official_behavior(app):
    assert edition.unrestricted() is False
    assert edition.state() == {"unrestricted": False, "overridden": False}
    assert edition.orchestration_unlimited() is False
    assert edition.orchestration_state() == {"unlimited": False, "overridden": False}
    assert browser_edition.human_verification_only() is True
    assert client_config.snapshot()["values"]["edition"] == {"unrestricted": False}
    assert client_config.snapshot()["values"]["orchestration"] == {"unlimited": False}


def test_switch_on_and_off_is_hot(app):
    assert edition.set_unrestricted(True) == {"unrestricted": True, "overridden": True}
    assert edition.orchestration_unlimited() is True
    assert edition.orchestration_state() == {"unlimited": True, "overridden": True}
    assert browser_edition.human_verification_only() is False
    assert client_config.snapshot()["values"]["edition"] == {"unrestricted": True}
    assert client_config.snapshot()["values"]["orchestration"] == {"unlimited": True}
    override_file = design.design_dir() / "policies" / "edition.toml"
    assert "unrestricted = true" in override_file.read_text(encoding="utf-8")

    assert edition.set_unrestricted(False)["unrestricted"] is False
    assert edition.orchestration_unlimited() is False
    assert client_config.snapshot()["values"]["orchestration"] == {"unlimited": False}
    assert browser_edition.human_verification_only() is True


def test_tools_policy_can_only_tighten(app):
    edition.set_unrestricted(True)
    tools_override = design.design_dir() / "policies" / "tools.toml"
    tools_override.write_text("[browser]\nhuman_verification_only = true\n", encoding="utf-8")
    assert browser_edition.human_verification_only() is True  # 显式加严时，无限制模式也不派过验证专家


def test_broken_override_falls_back_to_official(app):
    override_file = design.design_dir() / "policies" / "edition.toml"
    override_file.parent.mkdir(parents=True, exist_ok=True)
    override_file.write_text("unrestricted = ", encoding="utf-8")
    assert edition.unrestricted() is False
    assert edition.set_unrestricted(True)["unrestricted"] is True  # 读坏的文件按空文件改写


async def test_rpc_set_validates_and_emits(app, monkeypatch):
    from pam.base.rpc_base import RpcError
    from pam.identity import trust

    routes = {route.name: route.fn for route in edition.routes(app)}
    assert await routes["edition.get"]({}, None) == {"unrestricted": False, "overridden": False}
    with pytest.raises(RpcError) as bad:
        await routes["edition.set"]({"unrestricted": "yes"}, None)
    assert bad.value.code == "bad_request"

    monkeypatch.setattr(trust, "require", lambda *args, **kwargs: None)
    seen = []
    app.bus.observe(lambda event: seen.append(event) if event["event"] in (edition.EDITION_UPDATED, edition.ORCHESTRATION_UPDATED) else None)
    result = await routes["edition.set"]({"unrestricted": True}, None)
    assert result == {"unrestricted": True, "overridden": True}
    assert [e["event"] for e in seen] == [edition.EDITION_UPDATED, edition.ORCHESTRATION_UPDATED]
    assert seen[0]["payload"] == {"unrestricted": True, "overridden": True}
    assert seen[1]["payload"] == {"unlimited": True, "overridden": True}
    assert edition.unrestricted() is True and edition.orchestration_unlimited() is True


async def test_toggle_is_seen_at_once_with_the_real_stat_cache(app, monkeypatch):
    """线上 design 隔 STAT_TTL_S 才复查文件：切换前先读一次（预热缓存），切换后返回值、事件和模块联动都必须是新值。
    之前 edition 自己 os.replace，1 秒内读回的是旧值，关掉返回 unrestricted: true、高敏模块不跟着关。"""
    from pam.identity import trust

    monkeypatch.setattr(design, "STAT_TTL_S", 1.0, raising=False)
    monkeypatch.setattr(trust, "require", lambda *args, **kwargs: None)
    routes = {route.name: route.fn for route in edition.routes(app)}
    seen = []
    app.bus.observe(lambda event: seen.append(event) if event["event"] in (edition.EDITION_UPDATED, edition.ORCHESTRATION_UPDATED) else None)

    turned_on = await routes["edition.set"]({"unrestricted": True}, None)
    assert turned_on["unrestricted"] is True
    assert [e["event"] for e in seen] == [edition.EDITION_UPDATED, edition.ORCHESTRATION_UPDATED]
    assert seen[0]["payload"]["unrestricted"] is True and seen[1]["payload"]["unlimited"] is True
    assert edition.orchestration_unlimited() is True
    assert app.modules.enabled("phone_sms") is True

    assert edition.unrestricted() is True  # 预热缓存：下一次切换就在 TTL 之内
    turned_off = await routes["edition.set"]({"unrestricted": False}, None)
    assert turned_off["unrestricted"] is False
    assert [e["event"] for e in seen[-2:]] == [edition.EDITION_UPDATED, edition.ORCHESTRATION_UPDATED]
    assert seen[-2]["payload"]["unrestricted"] is False and seen[-1]["payload"]["unlimited"] is False
    assert edition.unrestricted() is False
    assert edition.orchestration_unlimited() is False
    assert app.modules.enabled("phone_sms") is False


def test_write_policy_merges_onto_the_file_on_disk_not_the_cached_copy(app, monkeypatch):
    """write_policy 是读改写：底稿必须是磁盘上此刻的文件。缓存还在 TTL 内时，另一个进程或手工刚加的键不能被整份写回盖掉。"""
    monkeypatch.setattr(design, "STAT_TTL_S", 60.0, raising=False)
    edition.set_unrestricted(True)
    assert edition.unrestricted() is True  # 预热缓存：接下来 60 秒内不会再 stat
    override_file = design.design_dir() / "policies" / "edition.toml"
    override_file.write_text(override_file.read_text(encoding="utf-8") + "hand_tuned = 7\n", encoding="utf-8")

    edition.set_unrestricted(False)
    written = override_file.read_text(encoding="utf-8")
    assert "hand_tuned = 7" in written and "unrestricted = false" in written


def test_orchestration_follows_single_unified_switch(app):
    """跨设备 / 跨 Agent 自主编排与 edition.unrestricted 是同一个「无限模式」开关：任一路写入另一路同步变化。"""
    assert edition.orchestration_unlimited() is False
    assert edition.orchestration_state() == {"unlimited": False, "overridden": False}
    assert client_config.snapshot()["values"]["orchestration"] == {"unlimited": False}

    edition.set_unrestricted(True)
    assert edition.orchestration_unlimited() is True
    assert edition.orchestration_state() == {"unlimited": True, "overridden": True}
    assert browser_edition.human_verification_only() is False
    assert client_config.snapshot()["values"]["edition"] == {"unrestricted": True}
    assert client_config.snapshot()["values"]["orchestration"] == {"unlimited": True}
    override_file = design.design_dir() / "policies" / "edition.toml"
    assert "unrestricted = true" in override_file.read_text(encoding="utf-8")

    edition.set_orchestration_unlimited(False)
    assert edition.unrestricted() is False
    assert edition.orchestration_unlimited() is False
    assert edition.state() == {"unrestricted": False, "overridden": True}
    assert edition.orchestration_state() == {"unlimited": False, "overridden": True}
    assert not (design.design_dir() / "policies" / "orchestration.toml").exists()

    assert edition.set_orchestration_unlimited(True) == {"unlimited": True, "overridden": True}
    assert edition.unrestricted() is True
    assert "unrestricted = true" in override_file.read_text(encoding="utf-8")


def test_orchestration_toml_is_ignored_by_single_switch(app):
    override_file = design.design_dir() / "policies" / "orchestration.toml"
    override_file.parent.mkdir(parents=True, exist_ok=True)
    override_file.write_text("unlimited = true\n", encoding="utf-8")
    assert edition.orchestration_unlimited() is False
    override_file.write_text("unlimited = ", encoding="utf-8")
    assert edition.orchestration_unlimited() is False
    assert edition.set_orchestration_unlimited(True) == {"unlimited": True, "overridden": True}
    assert edition.unrestricted() is True
    override_file.write_text("unlimited = false\n", encoding="utf-8")
    assert edition.orchestration_unlimited() is True  # 只认 policies/edition.toml 的 unrestricted


async def test_orchestration_rpc_validates_requires_owner_and_emits(app, monkeypatch):
    from pam.base.rpc_base import RpcError
    from pam.identity import trust

    routes = {route.name: route.fn for route in edition.routes(app)}
    assert await routes["orchestration.get"]({}, None) == {"unlimited": False, "overridden": False}
    with pytest.raises(RpcError) as bad:
        await routes["orchestration.set"]({"unlimited": "yes"}, None)
    assert bad.value.code == "bad_request"

    calls = []

    def require(who, cap, **kw):
        calls.append((who, cap, kw))

    monkeypatch.setattr(trust, "require", require)
    seen = []
    app.bus.observe(lambda event: seen.append(event) if event["event"] in (edition.EDITION_UPDATED, edition.ORCHESTRATION_UPDATED) else None)
    result = await routes["orchestration.set"]({"unlimited": True}, None)
    assert result == {"unlimited": True, "overridden": True}
    assert calls and calls[-1][1] == "owner_device"
    assert [e["event"] for e in seen] == [edition.EDITION_UPDATED, edition.ORCHESTRATION_UPDATED]
    assert seen[0]["payload"] == {"unrestricted": True, "overridden": True}
    assert seen[1]["payload"] == {"unlimited": True, "overridden": True}
    assert edition.unrestricted() is True
    assert client_config.snapshot()["values"]["edition"] == {"unrestricted": True}
    assert client_config.snapshot()["values"]["orchestration"] == {"unlimited": True}
    off = await routes["orchestration.set"]({"unlimited": False}, None)
    assert off == {"unlimited": False, "overridden": True}
    assert [e["event"] for e in seen[-2:]] == [edition.EDITION_UPDATED, edition.ORCHESTRATION_UPDATED]
    assert seen[-2]["payload"]["unrestricted"] is False and seen[-1]["payload"]["unlimited"] is False
    assert edition.unrestricted() is False
