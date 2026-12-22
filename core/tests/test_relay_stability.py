"""中继稳定性（docs/relay-stability.md）：重连等待带抖动（摊开同一时刻的重连）、名册里的备用中继入口。"""
from __future__ import annotations

from pam.mesh.relay_link import jittered


def test_jitter_never_exceeds_nominal_and_stays_in_band():
    for nominal in (0.5, 1.0, 2.0, 30.0):
        assert jittered(nominal, rnd=lambda: 0.0) == nominal
        assert jittered(nominal, rnd=lambda: 1.0) == nominal * 0.75
        for r in (0.1, 0.5, 0.9):
            got = jittered(nominal, rnd=lambda r=r: r)
            assert nominal * 0.75 <= got <= nominal


def test_jitter_leaves_immediate_reconnect_alone():
    # 连上过的断了，第一次是 0 s 立即重连：不抖
    assert jittered(0.0, rnd=lambda: 1.0) == 0.0


def test_jitter_clamps_a_bad_random_source():
    assert jittered(10.0, rnd=lambda: 5.0) == 7.5
    assert jittered(10.0, rnd=lambda: -3.0) == 10.0


# ---------- 备用中继域名：名册多几条同档入口，本机服务只开主地址那一条连接 ----------
def _relay_urls(app):
    return [r["url"] for r in app.auth.roster() if r["kind"] == "relay"]


def _only_relay(app, backups: str | None):
    from pam.conf import familiar_env

    cfg = app.cfg
    cfg.relay_url, cfg.relay_token_file, cfg.internet_url = "https://relay.example.org", "/tmp/relay.token", ""
    familiar_env.update(cfg.data_dir, {"PAM_RELAY_BACKUP_URLS": backups})
    return f"/h/{app.keys.host_id}"


def test_backup_urls_listed_after_main_relay(app):
    h = _only_relay(app, "https://r2.example.org https://r3.example.net")
    assert _relay_urls(app) == [f"https://relay.example.org{h}", f"https://r2.example.org{h}", f"https://r3.example.net{h}"]
    assert app.auth.roster()[-1]["kind"] == "relay"


def test_backup_urls_comma_separated_and_bad_or_duplicate_skipped(app):
    h = _only_relay(app, "https://r2.example.org,not a url, http://r4.example.org ,https://r2.example.org https://relay.example.org/ https://x.example.org/path")
    assert _relay_urls(app) == [f"https://relay.example.org{h}", f"https://r2.example.org{h}"]


def test_no_backup_keeps_single_relay_entry(app):
    h = _only_relay(app, None)
    assert _relay_urls(app) == [f"https://relay.example.org{h}"]


def test_backups_not_listed_when_relay_inactive(app):
    from pam.conf import familiar_env

    cfg = app.cfg
    familiar_env.update(cfg.data_dir, {"PAM_RELAY_BACKUP_URLS": "https://r2.example.org"})
    cfg.relay_url, cfg.relay_token_file, cfg.internet_url = "https://relay.example.org", "/tmp/relay.token", "https://core.example.org"
    assert not cfg.relay_active
    assert _relay_urls(app) == []


def test_backup_urls_do_not_change_the_single_link_target(app):
    """本机服务只对主地址开一条长连接：备用域名进的是同一个 Worker 的同一个房间，再开一条会把主连接顶掉（worker.js 里新 host 连接替换旧的）。"""
    from pam.mesh.relay_link import RelayLink
    from unittest.mock import MagicMock

    _only_relay(app, "https://r2.example.org")
    app.cfg.relay_token_file = str(app.cfg.data_dir / "t")
    (app.cfg.data_dir / "t").write_text("tok")
    gw = MagicMock(); gw.app = app
    assert RelayLink(gw).url.startswith("wss://relay.example.org/host/")
