# 年报分享地址：没有 https 公网入口、只有中继时，Core 要能拼出网页版查看地址（fragment 四个键，relay 只放 origin）；
# 有公网入口时用普通只读分享链接；撤销 / 删除 / 过期 / 不是年报 → 一个地址都不给。
# 在 core 目录执行 pytest tests/test_annual_report_relay_share.py。
from urllib.parse import parse_qsl, urlsplit

import pytest

from pam.conf import familiar_env
from pam.works.artifacts import SHARE_EXPIRES, SHARE_OF, relay_origin

ANNUAL_VIEWER_PAGE = "/annual-report-viewer.html"

SITE = "https://site.example"
RELAY = "https://relay.example"
PUBLIC = "https://core.example.org"
REPORT = "<html><body>" + "年度回顾" * 7000 + "</body></html>"


def relay_only(app, *, relay_url=RELAY, site=SITE):
    """一台没有 https 公网入口、只有中继的电脑（relay_active 只看 relay_url / relay_token_file 配没配）。"""
    app.cfg.internet_url = ""
    app.cfg.relay_url = relay_url
    app.cfg.relay_token_file = "relay.token"
    familiar_env.update(app.cfg.data_dir, {"PAM_SITE_URL": site})
    assert app.cfg.relay_active
    return app


def annual(app):
    return app.artifacts.create_for_delivery("AI 年报", REPORT, "html", session_id=None, delivery_owner="annual_report")["artifact_id"]


def fragment(url: str) -> tuple[str, dict[str, str]]:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}", dict(parse_qsl(parts.fragment, keep_blank_values=True))


def test_relay_only_share_url_is_viewer_fragment(app):
    relay_only(app)
    aid = annual(app)
    out = app.artifacts.share(aid, link=True)
    assert out["shared"] is True
    assert "url" not in out and "path" not in out  # 没有应用内入口：不拼 /#/artifacts?a= 这种裸路径
    base, frag = fragment(out["share_url"])
    assert base == SITE + ANNUAL_VIEWER_PAGE
    assert list(frag) == ["relay", "host_id", "core_pub", "token"]
    assert frag["relay"] == RELAY  # 只有 origin：不带 path、不带尾斜杠
    assert frag["host_id"] == app.keys.host_id
    assert frag["core_pub"] == app.keys.pub_b64
    assert frag["token"] == app.db.kv_get(SHARE_OF + aid)
    assert out["annual_view_url"] == out["share_url"] == app.artifacts.guest_view_url(aid)


def test_relay_only_share_is_listed_in_settings(app):
    relay_only(app)
    aid = annual(app)
    url = app.artifacts.share(aid, link=True)["share_url"]
    tok = app.db.kv_get(SHARE_OF + aid)
    assert [s["share_url"] for s in app.artifacts.shares()] == [url]
    assert app.artifacts.share_url(tok) == url  # artifacts.get 经 share_url 拿到同一条访客地址
    item = next(x for x in app.artifacts.list_items() if x["artifact_id"] == aid)
    assert item["shared"] is True


def test_already_shared_relay_viewer_url_returned_without_link(app):
    relay_only(app)
    aid = annual(app)
    out = app.artifacts.share(aid, link=True)
    again = app.artifacts.share(aid)  # 不带 link：不新建令牌，已分享的照样回同一个网页地址
    assert again["shared"] is True
    assert again["share_url"] == out["share_url"] == again["annual_view_url"]
    assert "url" not in again and "path" not in again and "share_path" not in again


def test_actual_url_strips_relay_path_query_and_trailing_slash(app):
    relay_only(app, relay_url="wss://relay.example/some/path?x=1")
    aid = annual(app)
    out = app.artifacts.share(aid, link=True)
    base, frag = fragment(out["share_url"])
    assert base == SITE + ANNUAL_VIEWER_PAGE
    assert frag["relay"] == "https://relay.example"


def test_site_url_must_be_https_and_trailing_slash_is_trimmed(app):
    relay_only(app, site="http://site.example")
    aid = annual(app)
    assert app.artifacts.share(aid, link=True)["error"] == "no_public_base"
    assert not app.db.kv_get(SHARE_OF + aid)
    familiar_env.update(app.cfg.data_dir, {"PAM_SITE_URL": SITE + "/"})
    out = app.artifacts.share(aid, link=True)
    base, _ = fragment(out["share_url"])
    assert base == SITE + ANNUAL_VIEWER_PAGE


def test_relay_url_without_token_file_is_not_active(app):
    app.cfg.internet_url = ""
    app.cfg.relay_url = RELAY
    app.cfg.relay_token_file = ""
    assert not app.cfg.relay_active
    aid = annual(app)
    assert app.artifacts.guest_view_url(aid) is None
    assert app.artifacts.share(aid, link=True)["error"] == "no_public_base"


def test_annual_owner_with_non_html_kind_is_not_viewable(app):
    relay_only(app)
    aid = app.artifacts.create_for_delivery("年报文本", REPORT, "markdown", session_id=None, delivery_owner="annual_report")["artifact_id"]
    assert app.artifacts.guest_view_url(aid) is None
    assert app.artifacts.share(aid, link=True)["error"] == "no_public_base"


def test_public_entry_prefers_share_link(app):
    app.cfg.internet_url = PUBLIC
    app.cfg.relay_url = RELAY
    app.cfg.relay_token_file = "relay.token"
    assert not app.cfg.relay_active  # 有 https 公网入口就不连中继
    aid = annual(app)
    out = app.artifacts.share(aid, link=True)
    tok = app.db.kv_get(SHARE_OF + aid)
    assert out["share_url"] == f"{PUBLIC}/v1/shared/{tok}"
    assert out["share_path"] == f"/v1/shared/{tok}"
    assert out["url"] == f"{PUBLIC}/#/artifacts?a={aid}"
    assert out["annual_view_url"] == out["share_url"]
    assert "#relay=" not in out["share_url"]


@pytest.mark.parametrize("raw,want", [
    ("https://relay.example", "https://relay.example"),
    ("https://relay.example/", "https://relay.example"),
    ("https://relay.example/h/abcdefghijklmnop", "https://relay.example"),
    ("wss://relay.example/ws?x=1", "https://relay.example"),
    ("https://relay.example:8443/h/x", "https://relay.example:8443"),
    ("https://relay.example:443", "https://relay.example"),
    ("http://relay.example:80", ""),
    ("", ""),
    ("relay.example", ""),
    ("https://user:pw@relay.example", ""),
    ("ftp://relay.example", ""),
])
def test_relay_origin_only(raw, want):
    assert relay_origin(raw) == want


def test_no_entry_and_no_relay_means_no_url(app):
    app.cfg.internet_url = ""
    app.cfg.relay_url = ""
    app.cfg.relay_token_file = ""
    assert not app.cfg.relay_active
    aid = annual(app)
    assert app.artifacts.share(aid, link=True) == {"ok": False, "error": "no_public_base", "message": app.artifacts.NO_PUBLIC_BASE,
                                                  "artifact_id": aid, "shared": False,
                                                  "available": False, "copyable": False, "visitor_url": None,
                                                  "app_url_available": False, "unavailable": "no_public_base"}
    assert app.artifacts.guest_view_url(aid) is None
    assert app.artifacts.shares() == []


def test_relay_never_used_for_ordinary_artifacts(app):
    relay_only(app)
    aid = app.artifacts.create("普通网页", REPORT, "html")["artifact_id"]
    assert app.artifacts.share(aid, link=True)["error"] == "no_public_base"
    assert app.artifacts.guest_view_url(aid) is None


@pytest.mark.parametrize("reason", ["revoked", "expired", "trash", "removed"])
def test_revoked_deleted_or_expired_token_has_no_url(app, reason):
    relay_only(app)
    aid = annual(app)
    old_url = app.artifacts.share(aid, link=True)["share_url"]
    if reason == "revoked":
        app.artifacts.unshare(aid)
    elif reason == "expired":
        app.db.kv_set(SHARE_EXPIRES + aid, "1")
    elif reason == "trash":
        app.artifacts.trash(aid)
    else:
        app.artifacts.remove(aid)
    assert app.artifacts.guest_view_url(aid) is None
    assert app.artifacts.shares() == []
    if reason in ("trash", "removed"):
        with pytest.raises(KeyError):
            app.artifacts.share(aid, link=True)
    else:
        assert app.artifacts.share(aid, link=True)["share_url"] != old_url


@pytest.mark.parametrize("deleted", [1, 2])
def test_deleted_status_alone_blocks_url_and_read_even_if_token_mapping_remains(app, deleted):
    """deleted=1（彻底删）/ deleted=2（回收站）本身就要拦住，不依赖撤销逻辑有没有来得及写。"""
    relay_only(app)
    aid = annual(app)
    url = app.artifacts.share(aid, link=True)["share_url"]
    tok = app.db.kv_get(SHARE_OF + aid)
    assert url and app.artifacts.shared_guest_html(tok) is not None
    with app.db.write() as c:  # 模拟旧数据 / 崩溃窗口：deleted 置位了，令牌映射还留着
        c.execute("UPDATE artifacts SET deleted=? WHERE artifact_id=?", (deleted, aid))
    assert app.artifacts.guest_view_url(aid) is None
    assert app.artifacts.shared_guest_html(tok) is None
    assert app.artifacts.share_url(tok) is None
    assert app.artifacts.shares() == []


def test_public_entry_does_not_hand_out_url_for_expired_deleted_or_unknown_token(app):
    app.cfg.internet_url = PUBLIC
    app.cfg.relay_url = ""
    app.cfg.relay_token_file = ""
    aid = annual(app)
    app.artifacts.share(aid, link=True)
    tok = app.db.kv_get(SHARE_OF + aid)
    assert app.artifacts.share_url(tok) == f"{PUBLIC}/v1/shared/{tok}"
    assert app.artifacts.share_url("x" * 24) is None
    app.db.kv_set(SHARE_EXPIRES + aid, "1")
    assert app.artifacts.share_url(tok) is None
    assert app.artifacts.guest_view_url(aid) is None
    item = next(x for x in app.artifacts.list_items() if x["artifact_id"] == aid)
    assert item["shared"] is False and "share_url" not in item

    other = annual(app)
    app.artifacts.share(other, link=True)
    tok2 = app.db.kv_get(SHARE_OF + other)
    with app.db.write() as c:
        c.execute("UPDATE artifacts SET deleted=2 WHERE artifact_id=?", (other,))
    assert app.artifacts.share_url(tok2) is None
    assert app.artifacts.shared_guest_html(tok2) is None


def test_lan_only_does_not_issue_guest_token(app):
    relay_only(app)
    app.access.set_mode("lan")
    assert app.access.mode() == "lan"
    aid = annual(app)
    assert app.artifacts.share(aid, link=True)["error"] == "no_public_base"
    assert not app.db.kv_get(SHARE_OF + aid)


def test_trashed_artifact_can_be_listed_and_restored_without_old_url(app):
    relay_only(app)
    aid = annual(app)
    app.artifacts.share(aid, link=True)
    app.artifacts.trash(aid)
    assert app.artifacts.guest_view_url(aid) is None
    app.artifacts.restore(aid)
    assert app.artifacts.guest_view_url(aid) is None  # 恢复后旧链接不复活，要再分享一次
    assert app.artifacts.share(aid, link=True)["share_url"].startswith(SITE + ANNUAL_VIEWER_PAGE + "#relay=")
