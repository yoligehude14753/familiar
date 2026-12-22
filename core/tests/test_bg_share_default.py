# H-02 / D-PRO-22：朋友分享的算力后台默认不用；官方免费算力、自己的来源不受影响；用户在设置里按来源允许后才用。
from __future__ import annotations

import pytest

from pam.conf.config import Provider, load_config
from pam.model.compute_kind import share_blocked_for_bg
from pam.model.llm import BG_NO_SHARE, LLMClient, LLMError


def _client(tmp_path, providers: list[Provider], pref: dict | None = None) -> LLMClient:
    cfg = load_config(tmp_path / "pam")
    cfg.providers = providers
    cfg.bg_share_pref = pref or {}
    return LLMClient(cfg)


def _p(name: str, alias: str, **kw) -> Provider:
    return Provider(name=name, base_url="http://127.0.0.1:1/v1", models=[alias], **kw)


def test_friend_share_blocked_for_bg_by_default(tmp_path):
    c = _client(tmp_path, [_p("share:老王#a", "src:a", friend=True, sign=lambda *a: {})])
    assert share_blocked_for_bg(c.cfg, "src:a")
    assert c._bg_share_filter("proactive_writer", ["src:a", "src:nobody"]) == ["src:nobody"]  # 没人服务的候选不动
    with pytest.raises(LLMError) as e:
        c._bg_share_filter("proactive_writer", ["src:a"])
    assert e.value.kind == "share_reserved" and str(e.value) == BG_NO_SHARE


def test_user_can_allow_per_source(tmp_path):
    c = _client(tmp_path, [_p("share:老王#a", "src:a", friend=True, sign=lambda *a: {})], {"src:a": True})
    assert not share_blocked_for_bg(c.cfg, "src:a") and c._bg_share_filter("x", ["src:a"]) == ["src:a"]


def test_official_and_own_sources_are_not_affected(tmp_path):
    c = _client(tmp_path, [_p("share:官方#o", "src:o", friend=False, sign=lambda *a: {}), _p("user:本机#l", "src:l", user=True)])
    assert not share_blocked_for_bg(c.cfg, "src:o") and not share_blocked_for_bg(c.cfg, "src:l")
    assert c._bg_share_filter("x", ["src:o", "src:l"]) == ["src:o", "src:l"]


@pytest.mark.parametrize("official", [False, True])
def test_provider_flag_comes_from_official_marker(app, monkeypatch, official):
    """共享来源转 Provider 时，只有非官方来源标为朋友。"""
    ms = app.model_sources
    monkeypatch.setattr(ms, "_open", lambda sid, value: "fixture-token")
    item = {"id": "fixture", "name": "测试分享", "relay": "https://share.example", "official": official}
    assert ms._apply_share(item, "src:fixture", True)
    provider = next(p for p in app.cfg.providers if "src:fixture" in p.models)
    assert provider.friend is (not official)
    assert share_blocked_for_bg(app.cfg, "src:fixture") is (not official)
