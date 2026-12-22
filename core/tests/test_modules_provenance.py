# 模块开关的来源分层（docs/design/modules.md「来源分层」）：用户选择 > 无限制模式派生层 > config.toml > 注册表默认。
# 派生层不写 kv：config.toml 关掉的高敏模块开关一次无限制模式后回到关（表现 A）；重发 edition.set true 不把用户在无限制下关掉的重新打开（表现 B）；
# 直接改 / 删 policies/edition.toml 后下一次开关查询补一次结算（表现 C）；旧版 kv 条目当用户选择。
# 跑：uv run pytest tests/test_modules_provenance.py
from __future__ import annotations

import json

import pytest

from pam.base import design
from pam.conf import edition
from pam.modules import EDITION_MARK_KEY, EPOCHS_KEY, KV_KEY

pytestmark = pytest.mark.real_edition

SENSITIVE = ("phone_sms", "phone_calls", "phone_calendar_write", "phone_geofence", "phone_notifications", "phone_usage", "phone_health", "phone_control")


@pytest.fixture
def edition_set(app, monkeypatch):
    from pam.identity import trust

    monkeypatch.setattr(trust, "require", lambda *args, **kwargs: None)
    routes = {route.name: route.fn for route in edition.routes(app)}

    async def call(unrestricted: bool) -> dict:
        return await routes["edition.set"]({"unrestricted": unrestricted}, None)

    return call


@pytest.fixture
def module_updates(app) -> list[dict]:
    updates: list[dict] = []
    app.bus.observe(lambda event: updates.append(event["payload"]) if event["event"] == "modules.updated" else None)
    return updates


def stored_user_choices(app) -> dict:
    return json.loads(app.db.kv_get(KV_KEY) or "{}")


# ---------- 表现 A：config.toml 关掉的不会因为开过一次无限制模式就永久变开 ----------
@pytest.mark.cfg(modules={"phone_sms": False, "phone": False})
async def test_config_off_comes_back_after_unrestricted_round_trip(app, edition_set):
    assert not app.modules.enabled("phone_sms") and not app.modules.enabled("phone")
    await edition_set(True)
    assert app.modules.enabled("phone_sms") and app.modules.enabled("phone")  # 一次开全，依赖的 phone 也由派生层打开
    assert stored_user_choices(app) == {}  # 派生层不落 kv
    await edition_set(False)
    assert not app.modules.enabled("phone_sms") and not app.modules.enabled("phone")
    assert stored_user_choices(app) == {}


# ---------- 表现 B：已是无限制模式时重发 set true 是空操作 ----------
async def test_repeated_set_true_keeps_user_choice_made_under_unrestricted(app, edition_set, module_updates):
    await edition_set(True)
    app.modules.set("phone_sms", False)
    assert not app.modules.enabled("phone_sms")
    module_updates.clear()
    result = await edition_set(True)  # 重试 / 另一台设备
    assert result["unrestricted"] is True
    assert not app.modules.enabled("phone_sms")
    assert module_updates == []


async def test_repeated_set_true_changes_nothing(app, edition_set, module_updates):
    await edition_set(True)
    flags_before = app.modules.flags()
    kv_before = (app.db.kv_get(KV_KEY), app.db.kv_get(EPOCHS_KEY), app.db.kv_get(EDITION_MARK_KEY))
    module_updates.clear()
    await edition_set(True)
    await edition_set(True)
    assert app.modules.flags() == flags_before
    assert (app.db.kv_get(KV_KEY), app.db.kv_get(EPOCHS_KEY), app.db.kv_get(EDITION_MARK_KEY)) == kv_before
    assert module_updates == []


# ---------- 表现 C：直接改文件也结算，只结算一次 ----------
async def test_editing_edition_file_settles_once(app, module_updates, monkeypatch):
    halted: list[list[str]] = []
    synced: list[list[str]] = []
    real_sync = app.tasks.sync_modules
    monkeypatch.setattr(app.modules, "_halt", lambda off: halted.append(sorted(off)) or {})
    monkeypatch.setattr(app.tasks, "sync_modules", lambda changed=None: synced.append(sorted(changed or [])) or real_sync(changed))
    assert not app.modules.enabled("phone_control")

    edition.set_unrestricted(True)  # 不经 edition.set RPC：热改覆盖文件
    assert app.modules.enabled("phone_control")
    assert len(module_updates) == 1 and set(SENSITIVE) <= set(module_updates[0]["changed"])
    assert synced and set(SENSITIVE) <= set(synced[-1])
    app.modules.flags()
    app.modules.enabled("phone_sms")
    assert len(module_updates) == 1  # 同一次切换不重复结算

    override_file = design.design_dir() / "policies" / "edition.toml"
    override_file.unlink()  # 删文件 = 回到包内默认（关）
    assert not app.modules.enabled("phone_control")
    assert len(module_updates) == 2 and set(SENSITIVE) <= set(module_updates[1]["changed"])
    assert halted and set(SENSITIVE) <= set(halted[-1])  # 变成关着的：停掉 phone_control 在跑的任务等


# ---------- 用户在无限制模式下单独打开的，关掉无限制模式后仍开 ----------
async def test_user_choice_under_unrestricted_survives_turning_it_off(app, edition_set):
    await edition_set(True)
    app.modules.set("phone_health", True)  # 无限制模式下用户自己点了「开」
    await edition_set(False)
    on = {mid for mid in SENSITIVE if app.modules.enabled(mid)}
    assert on == {"phone_health"}
    assert app.modules.enabled("phone")


@pytest.mark.cfg(modules={"phone_health": False})
async def test_user_choice_beats_config_off_after_round_trip(app, edition_set):
    await edition_set(True)
    app.modules.set("phone_health", True)
    await edition_set(False)
    assert app.modules.enabled("phone_health")
    assert not app.modules.enabled("phone_sms")


# ---------- 一次开全：打开无限制模式之前的「关」在它开着期间被盖住，关掉后回来 ----------
async def test_choice_before_unrestricted_is_covered_then_restored(app, edition_set):
    app.modules.set("phone_sms", True)
    app.modules.set("phone_sms", False)  # 正式版下明确选了关
    await edition_set(True)
    assert app.modules.enabled("phone_sms")
    await edition_set(False)
    assert not app.modules.enabled("phone_sms")
    assert stored_user_choices(app).get("phone_sms") is False  # 选择原样保留


# ---------- 兼容：旧 kv 条目（没有代次）一律当用户选择 ----------
async def test_legacy_kv_entries_count_as_user_choices(app, edition_set):
    app.db.kv_set(KV_KEY, json.dumps({"phone_calls": True, "feed": False}))
    app.db.kv_set(EPOCHS_KEY, None)
    app.modules._cache = (0.0, {})
    app.modules._choice_epoch_cache = (0.0, {})
    assert app.modules.enabled("phone_calls") and not app.modules.enabled("feed")
    await edition_set(True)
    await edition_set(False)
    assert app.modules.enabled("phone_calls") and not app.modules.enabled("feed")
