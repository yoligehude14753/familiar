# 中继只给没有 https 公网入口的机器（config.Config.relay_active）：有 https 入口时不连中继、名册不列中继（11-11 I1）。
from __future__ import annotations


def _kinds(app) -> list[str]:
    return [r["kind"] for r in app.auth.roster()]


def test_relay_listed_only_without_https_entry(app):
    cfg = app.cfg
    cfg.relay_url, cfg.relay_token_file, cfg.internet_url = "https://relay.example.org", "/tmp/relay.token", ""
    assert cfg.relay_active
    assert _kinds(app)[-1] == "relay"
    assert app.auth.roster()[-1]["url"] == f"https://relay.example.org/h/{app.keys.host_id}"

    cfg.internet_url = "https://core.example.org,https://core.1-2-3-4.sslip.io:8443"
    assert not cfg.relay_active
    assert "relay" not in _kinds(app)
    assert [r["url"] for r in app.auth.roster() if r["kind"] == "public"] == [
        "https://core.example.org", "https://core.1-2-3-4.sslip.io:8443"]


def test_relay_needs_token_and_plain_http_entry_keeps_it(app):
    cfg = app.cfg
    cfg.relay_url, cfg.relay_token_file, cfg.internet_url = "https://relay.example.org", "", ""
    assert not cfg.relay_active and "relay" not in _kinds(app)
    # 只有明文 http 的「公网」入口（客户端出于令牌安全不会用）：仍要中继兜底
    cfg.relay_token_file, cfg.internet_url = "/tmp/relay.token", "http://203.0.113.9:18811"
    assert cfg.relay_active and _kinds(app)[-1] == "relay"


def test_lan_only_mode_keeps_relay_listed(app):
    """名册始终完整（D28）：只局域网时中继照样列着，经中继进来的连接算公网、由 Core 拒绝（relay_link → gateway lan_only）。"""
    cfg = app.cfg
    cfg.relay_url, cfg.relay_token_file, cfg.internet_url = "https://relay.example.org", "/tmp/relay.token", ""
    app.access.set_mode("lan")
    assert _kinds(app)[-1] == "relay"
    # 外链不给中继；这台只剩回环入口（P1-4：open_base 跳过 kind=local）时按契约回空串，由下游各自回退
    assert app.access.open_base() == "" and "relay.example.org" not in app.access.open_base()
