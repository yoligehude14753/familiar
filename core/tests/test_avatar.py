# 对照 mili 动作清单、客户端图集与默认配置，并检查设计策略的热更新。
# 在 core 目录运行 uv run pytest tests/test_avatar.py。
# 需要 Web、Android 和 Core 在同一个源码树中。
from __future__ import annotations

import json
import os
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.chat import avatar
from pam.base import design
from pam.store.events import DESIGN_UPDATED, WARDROBE_UPDATED
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _restore_design_state():
    saved = dict(design._state)
    yield
    design._state.update(saved)


def _later(p: Path) -> None:
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))


def test_policy_has_all_moods_and_actions():
    pol = avatar.package_defaults()
    soul = avatar.package_defaults("soul")
    mili = pol["mili"]
    assert set(mili["moods"]) == set(soul["moods"])
    assert mili["cues"] == {"waiting": "06-remind", "done": "04-done"}
    actions = set(pol["action"]["ms"]) | set(pol["action"]["loops"])
    assert set(soul["actions"]) <= actions == set(mili["gestures"])
    assert set(pol["action"]["loops"]) == {"type", "sleep"}
    assert all(ms > 0 for ms in pol["action"]["ms"].values())
    assert set(mili["moods"].values()) | set(mili["cues"].values()) == set(mili["states"])
    assert set(mili["gestures"].values()) <= set(mili["states"])
    assert pol["events"]["overlay_ttl_min_ms"] < pol["events"]["overlay_ttl_max_ms"]
    bubble = pol["bubble"]
    assert bubble["hold_min_ms"] <= bubble["hold_default_ms"] <= bubble["hold_max_ms"]


def test_mili_matches_motion_manifest_and_sprite_sheets():
    assets = REPO / "web/public/mili"
    manifest = json.loads((assets / "motion.json").read_bytes())
    mili = avatar.package_defaults()["mili"]
    assert {key: mili[key] for key in manifest} == manifest
    assert (mili["width"], mili["height"]) == (336, 428)
    assert len(mili["outfits"]) == 13 and len(mili["states"]) == 10
    assert mili["states"].keys() == mili["stills"].keys()
    for key, state in mili["states"].items():
        assert set(state["frames"]) == set(range(5))
        assert len(state["msByFrame"]) == 5 and min(state["msByFrame"]) > 0
        assert mili["stills"][key] in state["frames"]
    for outfit in mili["outfits"]:
        assert (assets / "swatch" / f"{outfit}.webp").stat().st_size > 0
        for key in mili["states"]:
            atlas = assets / outfit / f"{key}.webp"
            with atlas.open("rb") as f:
                header = f.read(30)
            # VP8X 的透明位和两项 24 位画布尺寸。五张图共用透明画布，单帧不裁边。
            assert header[8:16] == b"WEBPVP8X" and header[20] & 0x10, atlas
            assert int.from_bytes(header[24:27], "little") + 1 == mili["width"] * 5, atlas
            assert int.from_bytes(header[27:30], "little") + 1 == mili["height"], atlas


def test_previous_drawing_override_does_not_replace_mili(app):
    override = app.cfg.data_dir / "design" / "policies" / "avatar.toml"
    override.parent.mkdir(parents=True, exist_ok=True)
    override.write_text('[head]\noutline = "legacy"\n[face.idle]\neyes = []\n[idle]\nblink_ms = 200\n')
    _later(override)
    want = avatar.package_defaults()
    assert {"head", "face", "cue", "motion", "idle"}.isdisjoint(want)
    assert avatar.client_policy("avatar")["values"]["mili"] == want["mili"]


def test_bundled_defaults_match_toml():
    want = avatar.package_defaults()
    for rel in ("web/src/components/soul/defaults.json", "android/app/src/main/assets/soul_avatar.json"):
        got = json.loads((REPO / rel).read_text())
        assert got == want, f"{rel} 和 policies/avatar.toml 不一致：跑 uv run python -m pam.chat.avatar > ../{rel}"


def test_registry_units():
    assert design.check() == []
    by = {u["id"]: u for u in design.registry()}
    for uid in ("mili", "moods", "actions", "tap", "bubble", "events", "playback"):
        u = by[f"avatar.{uid}"]
        assert u["path"] == "policies/avatar.toml" and u["source"] not in ("", "unknown") and u["kind"] == "policy"
    assert by["avatar.doc"]["path"] == "docs/design/avatar.md"


@pytest.fixture
def wardrobe(app, monkeypatch):
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-21T11:00:00Z")
    return Rpc(app, background=lambda c: None)


async def test_wardrobe_manual_choice_persists_across_clients_and_emits_once(app, wardrobe):
    params = {"date": "2026-12-21"}
    app.soul.turn_started("main", "chat")
    start = app.bus.last_seq()
    auto = await wardrobe.call("wardrobe.get", params)
    assert auto["mood"] == "thinking" and auto["outfit"] in ("04-gingham", "08-monochrome")
    assert auto["rev"] == 1 and not auto["manual"]
    app.bus.emit("delta.turn_done", {"session_id": "main", "status": "done"})
    assert await wardrobe.call("wardrobe.get", params) == auto
    # 手选自动选中的同款也算手选，再选同款不额外推进版本。
    manual = await wardrobe.call("wardrobe.wear", {**params, "outfit": auto["outfit"]})
    assert manual == {**auto, "manual": True, "rev": 2}
    bare = await wardrobe.call("wardrobe.wear", {**params, "outfit": "01-bare"})
    assert bare == {**manual, "outfit": "01-bare", "rev": 3}
    other = Rpc(app, background=lambda c: None)
    assert await other.call("wardrobe.wear", {**params, "outfit": "01-bare"}) == bare
    assert await other.call("wardrobe.get", params) == bare
    assert json.loads(app.db.kv_get(avatar.WARDROBE_KV))[params["date"]] == bare
    updates = [e["payload"] for e in app.bus.since(start) if e["event"] == WARDROBE_UPDATED]
    assert updates == [auto, manual, bare]


async def test_wardrobe_local_dates_do_not_overwrite_each_other(app, wardrobe, monkeypatch):
    tomorrow = {"date": "2026-12-22"}
    today = {"date": "2026-12-21"}
    manual = await wardrobe.call("wardrobe.wear", {**today, "outfit": "01-bare"})
    auto = await wardrobe.call("wardrobe.get", tomorrow)
    assert auto["rev"] == 1 and not auto["manual"] and auto["outfit"] != manual["outfit"]
    await wardrobe.call("wardrobe.wear", {"date": "2026-12-20", "outfit": "00-white"})
    assert await wardrobe.call("wardrobe.get", tomorrow) == auto
    assert await wardrobe.call("wardrobe.get", today) == manual
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-22T11:00:00Z")
    await wardrobe.call("wardrobe.get", {"date": "2026-12-23"})
    assert set(json.loads(app.db.kv_get(avatar.WARDROBE_KV))) == {"2026-12-21", "2026-12-22", "2026-12-23"}


async def test_wardrobe_rejects_invalid_requests_without_writing(app, wardrobe):
    today = {"date": "2026-12-21"}
    for p in ({}, {"date": "20261221"}, {"date": "2026-02-29"}, {"date": "2026-12-19"},
              {"date": "2026-12-23"}, {**today, "bot_id": "other"}):
        with pytest.raises(RpcError) as e:
            await wardrobe.call("wardrobe.get", p)
        assert e.value.code == "bad_request"
    for item in ("", None, "13-unknown", [], "00-white.webp"):
        with pytest.raises(RpcError) as e:
            await wardrobe.call("wardrobe.wear", {**today, "outfit": item})
        assert e.value.code == "bad_request" and e.value.extra["param"] == "outfit"
    internal = SimpleNamespace(who={"platform": "web", "internal": True})
    for method, params in (("wardrobe.get", today), ("wardrobe.wear", {**today, "outfit": "01-bare"})):
        with pytest.raises(RpcError) as e:
            await wardrobe.call(method, params, internal)
        assert e.value.code == "forbidden"
    assert app.db.kv_get(avatar.WARDROBE_KV) is None


async def test_wardrobe_repairs_only_the_invalid_day(app, wardrobe):
    today, tomorrow = "2026-12-21", "2026-12-22"
    selected = await wardrobe.call("wardrobe.wear", {"date": today, "outfit": "01-bare"})
    for invalid in (selected, {**selected, "date": tomorrow, "outfit": "unknown"},
                    {**selected, "date": tomorrow, "rev": 2**53}):
        app.db.kv_set(avatar.WARDROBE_KV, json.dumps({today: selected, tomorrow: invalid}))
        auto = await wardrobe.call("wardrobe.get", {"date": tomorrow})
        assert not auto["manual"] and auto["rev"] == 1 and auto["date"] == tomorrow
        assert await wardrobe.call("wardrobe.get", {"date": today}) == selected


def test_mili_calendar_and_mood_choices_match_bundled_outfits():
    choose = avatar._daily_outfit
    assert choose(date(2026, 12, 24), "idle", None) == ("excited", "11-christmas")
    assert choose(date(2026, 12, 25), "idle", None) == ("excited", "11-christmas")
    assert choose(date(2027, 1, 1), "idle", None) == ("excited", "12-new-year")
    catalog = avatar.package_defaults()["mili"]
    assert set(avatar._BY_MOOD) == set(catalog["moods"]) - {"idle"}
    for mood in catalog["moods"]:
        for offset in range(10):
            day = date(2026, 12, 1) + timedelta(days=offset)
            chosen, first = choose(day, mood, None)
            assert chosen in catalog["moods"] and first in catalog["outfits"]
            assert mood == "idle" or chosen == mood
            assert choose(day, mood, first)[1] != first


async def test_rpc_policy_get_override_and_updated(app):
    rpc = Rpc(app, background=lambda c: None)
    r = await rpc.call("design.policy.get", {"domain": "avatar"})
    assert r["source"] == "package" and r["values"]["events"]["stale_ms"] == 2000 and len(r["rev"]) == 12
    with pytest.raises(RpcError) as e:
        await rpc.call("design.policy.get", {"domain": "soul"})  # 只开放客户端领域
    assert e.value.code == "not_found"

    w = avatar.PolicyWatch(app)
    assert w.check() == []  # 第一次只记下 rev
    o = app.cfg.data_dir / "design" / "policies" / "avatar.toml"
    o.parent.mkdir(parents=True, exist_ok=True)
    o.write_text("[events]\nstale_ms = 2500\n")
    _later(o)
    after = max([e["seq"] for e in app.bus.since(0, limit=5000)] or [0])
    assert w.check() == ["avatar"]
    evs = [e for e in app.bus.since(after, limit=100) if e["event"] == DESIGN_UPDATED]
    r2 = await rpc.call("design.policy.get", {"domain": "avatar"})
    assert r2["source"] == "override" and r2["values"]["events"]["stale_ms"] == 2500
    assert r2["values"]["mili"] == r["values"]["mili"]
    assert evs and evs[-1]["payload"] == {"domain": "avatar", "rev": r2["rev"]} and r2["rev"] != r["rev"]
    assert w.check() == []  # 没变不重发
