# W4-T1 通用交付 / 访客查看 owner hook 契约：任意 owner 可登记访客通道，年报只读分享默认隐藏完整长信。
from __future__ import annotations

from urllib.parse import parse_qsl, urlsplit

from pam.annual_report import plugin as annual_plugin
from pam.annual_report import render
from pam.conf import familiar_env
from pam.entry.gateway import Gateway
from pam.works import artifacts
from test_gateway import client, login  # noqa: F401  (fixtures)

SITE = "https://site.example"
RELAY = "https://relay.example"
REPORT = "<html><body>SECRET-REPORT-BODY</body></html>"


class DemoHooks:
    token_re = artifacts.GUEST_TOKEN_RE
    share_view_field_value = "demo_view_url"

    def can_guest_view(self, row, meta):
        return row.get("kind") == "html" and meta.get("delivery_owner") == "demo_owner"

    def guest_html(self, body):
        return body.replace(b"SECRET-REPORT-BODY", b"GUEST-SAFE-BODY") if b"SECRET-REPORT-BODY" in body else None

    def viewer_mode(self):
        return "demo_view"

    def viewer_page(self):
        return "/demo-viewer.html"

    def viewer_fragment(self, token):
        return f"relay=https%3A%2F%2Frelay.example&token={token}"

    def card_meta(self, meta):
        return {"demo_card": True}

    def list_fields(self, meta):
        return {"demo_card": True, "version": meta.get("report_version")}

    def is_version_bound(self, meta):
        return True

    def card_matches(self, data, artifact_id):
        return data.get("demo_card") is True and data.get("artifact_id") == artifact_id

    def share_conflict_message(self, lang):
        return "stale demo card"

    def share_view_field(self):
        return "demo_view_url"

    def max_bytes(self):
        return 1024 * 1024

    def initial_meta(self, title):
        return {"demo_source": "auto"}

    def auto_title(self, meta, title, *, language=None, year=None, sha256=None, user_named=False, row_title=None):
        return (row_title if user_named else title), int(meta.get("report_version") or 0) + 1, None


def relay_only(app):
    app.cfg.internet_url = ""
    app.cfg.relay_url = RELAY
    app.cfg.relay_token_file = "relay.token"
    familiar_env.update(app.cfg.data_dir, {"PAM_SITE_URL": SITE})
    assert app.cfg.relay_active
    return app


def test_fake_delivery_owner_hooks_drive_share_list_and_guest_html(app):
    artifacts.register_delivery_owner("demo_owner", DemoHooks())
    try:
        relay_only(app)
        created = app.artifacts.create_for_delivery("演示产物", REPORT, "html", session_id=None, delivery_owner="demo_owner")
        aid = created["artifact_id"]
        assert app.artifacts._meta(app.artifacts._live(aid))["demo_source"] == "auto"
        synced = app.artifacts.sync_generated_update(aid, title="演示产物", language="zh", year=2026, sha256="abc", delivery_owner="demo_owner")
        assert synced["report_version"] == 1
        out = app.artifacts.share(aid, link=True)
        assert out["ok"] and out["shared"] is True
        assert "annual_view_url" not in out and out["demo_view_url"].startswith(SITE + "/demo-viewer.html#")
        assert out["share_url"] == out["demo_view_url"]
        parts = urlsplit(out["share_url"])
        assert parts.netloc == "site.example" and parts.path == "/demo-viewer.html"
        assert dict(parse_qsl(parts.fragment))["relay"] == "https://relay.example"
        item = next(x for x in app.artifacts.list_items() if x["artifact_id"] == aid)
        assert item["demo_card"] is True and item["version"] == 1
        token = app.db.kv_get(artifacts.SHARE_OF + aid)
        assert app.artifacts.shared_guest_html(token) == b"<html><body>GUEST-SAFE-BODY</body></html>"
        assert app.artifacts.guest_view_url(aid) == out["demo_view_url"]
        assert app.artifacts.guest_view_for_mode("demo_view")["owner"] == "demo_owner"
        assert app.artifacts.guest_view_for_mode("annual_view")["owner"] == "annual_report"

        # 普通 HTML 没有登记 owner，不能走访客读取通道
        plain = app.artifacts.create("普通网页", REPORT, "html")["artifact_id"]
        assert app.artifacts.guest_view_owner(plain) == (None, None)
        assert app.artifacts.guest_view_url(plain) is None
        assert app.artifacts.shared_guest_html(token) is not None
        app.artifacts.unshare(aid)
        assert app.artifacts.shared_guest_html(token) is None
    finally:
        artifacts.reset_delivery_owners()


def test_annual_guest_html_uses_renderer_with_full_letter_and_no_raw_fallback(monkeypatch):
    annual_plugin.register(None, None)
    hooks = artifacts.delivery_owner_hooks("annual_report")
    assert hooks is not None
    real_guest_html = render.guest_html
    body = ('<html><body>FULL-LETTER</body><script id="pam-wrapped-data" type="application/json">'
            '{"census": {"year": 2026}, "angles": {"letter": "FULL-LETTER"}}</script></html>').encode()
    # 老路径和当前路径都要保留原信，但不能直接返回未经渲染的源文件。
    monkeypatch.delattr(render, "guest_html", raising=False)
    seen = {}

    def fake_render_html(census, narrative, *, include_full_letter=True, **kwargs):
        seen.update(census=census, narrative=narrative, include_full_letter=include_full_letter, **kwargs)
        return "<html>" + ("FULL-LETTER" if include_full_letter else "EXCERPT-ONLY") + "</html>"

    monkeypatch.setattr(render, "render_html", fake_render_html)
    assert hooks.guest_html(body) == b"<html>EXCERPT-ONLY</html>"
    assert seen["include_full_letter"] is False and seen["census"] == {"year": 2026} and seen["narrative"] == {}
    # 新路径：render.guest_html 优先（默认访客不传全文，防止旧链接泄露来信）
    seen_guest = {}

    def fake_guest_html(raw, *, include_full_letter=False):
        seen_guest.update(raw=raw, include_full_letter=include_full_letter)
        return b"<html>DELEGATED</html>"

    monkeypatch.setattr(render, "guest_html", fake_guest_html, raising=False)
    assert hooks.guest_html(body) == b"<html>DELEGATED</html>"
    assert seen_guest == {"raw": body, "include_full_letter": False}
    # 渲染失败不能回退到含完整长信的原始产物
    monkeypatch.setattr(
        render, "guest_html",
        lambda raw, **kwargs: (_ for _ in ()).throw(RuntimeError("boom")), raising=False)
    assert hooks.guest_html(body) is None
    # 非年报注入 HTML 由真实 renderer 原样返回
    monkeypatch.setattr(render, "guest_html", real_guest_html, raising=False)
    assert hooks.guest_html(b"<html>plain</html>") == b"<html>plain</html>"


def test_annual_guest_html_fails_closed_on_malformed_truncated_or_quoted_payloads():
    annual_plugin.register(None, None)
    hooks = artifacts.delivery_owner_hooks("annual_report")
    assert hooks is not None
    secret = "FULL-LETTER-SECRET"
    cases = [
        # payload JSON 损坏
        f'<html><body>{secret}</body><script id="pam-wrapped-data" type="application/json">'
        f'{{"census": {{"year": 2026}}, "angles": {{"letter": "{secret}"}}</script></html>',
        # payload JSON 截断（脚本闭合）
        f'<html><body>{secret}</body><script id="pam-wrapped-data" type="application/json">'
        f'{{"census": {{"year": 2026}}, "narrative": {{"p5": {{"letter": "{secret}"'
        + '</script></html>',
        # 整个 HTML 在注入脚本中途截断
        f'<html><body>{secret}</body><script id="pam-wrapped-data" type="application/json">'
        f'{{"census": {{"year": 2026}}, "narrative": {{"letter": "{secret}"',
        # 缺 census
        f'<html><body>{secret}</body><script id="pam-wrapped-data" type="application/json">'
        f'{{"narrative": {{"p5": {{"letter": "{secret}"}}}}}}</script></html>',
        # 单引号属性 + 损坏 payload
        f"<html><body>{secret}</body><script id='pam-wrapped-data' type='application/json'>"
        f"{{broken json}}</script></html>",
        # 单引号属性 + 缺 census
        f"<html><body>{secret}</body><script id='pam-wrapped-data' type='application/json'>"
        f'{{"narrative": {{"letter": "{secret}"}}}}</script></html>',
        # 多次注入
        f'<html><body>{secret}</body><script id="pam-wrapped-data" type="application/json">'
        f'{{"census": {{"year": 2026}}}}</script>'
        f'<script id="pam-wrapped-data" type="application/json">{{"census": {{"year": 2026}}}}</script></html>',
        # UTF-8 解码失败但带年报注入标记
        b'<html><body>FULL-LETTER-SECRET</body><script id="pam-wrapped-data" type="application/json">\xff\xfe</script></html>',
    ]
    for body in cases:
        assert hooks.guest_html(body) is None


def test_shared_guest_html_fails_closed_on_corrupt_annual_artifact(app):
    relay_only(app)
    corrupt = ('<html><body>FULL-LETTER-SECRET</body><script id="pam-wrapped-data" type="application/json">'
               '{"census": {"year": 2026}, "angles": {"letter": "FULL-LETTER-SECRET"}</script></html>')
    aid = app.artifacts.create_for_delivery("AI 年报", corrupt, "html", session_id=None,
                                            delivery_owner="annual_report")["artifact_id"]
    app.artifacts.share(aid, link=True)
    token = app.db.kv_get(artifacts.SHARE_OF + aid)
    assert token and app.artifacts.shared_guest_html(token) is None


async def test_files_http_preview_and_download_both_consume_shared_guest_html(client, app, monkeypatch):  # noqa: F811
    familiar_env.update(app.cfg.data_dir, {"PAM_SITE_URL": "https://familiar.example.org"})
    app.cfg.internet_url = "https://familiar.example.org"
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.1.20"]
    row = app.artifacts.create_for_delivery("AI 年报", '<html lang="zh"><body>raw</body></html>', "html",
                                            session_id=None, delivery_owner="annual_report")
    aid = row["artifact_id"]
    share = app.artifacts.share(aid, link=True)
    token = share["share_url"].rsplit("/", 1)[-1]
    calls = []

    def fake_shared_guest_html(tok):
        calls.append(tok)
        return '<html lang="zh"><body>GUEST-HIDDEN-LETTER</body></html>'.encode()

    monkeypatch.setattr(app.artifacts, "shared_guest_html", fake_shared_guest_html)
    preview = await client.get(f"/v1/shared/{token}")
    body = await preview.text()
    assert preview.status == 200 and "GUEST-HIDDEN-LETTER" in body
    assert "下载 Familiar" in body and "raw" not in body
    raw = await client.get(f"/v1/shared/{token}?download=1")
    raw_body = await raw.text()
    assert raw.status == 200 and "GUEST-HIDDEN-LETTER" in raw_body and "下载 Familiar" not in raw_body
    assert calls == [token, token]

    # 失败的 guest body 不能退回原始文件（隐藏长信失败即 404）
    monkeypatch.setattr(app.artifacts, "shared_guest_html", lambda tok: None)
    assert (await client.get(f"/v1/shared/{token}")).status == 404
    assert (await client.get(f"/v1/shared/{token}?download=1")).status == 404


def test_gateway_only_exposes_registered_guest_protocol_modes(app):
    assert app.artifacts.guest_view_for_mode("annual_view")["owner"] == "annual_report"
    assert app.artifacts.guest_view_for_mode("other") is None
    assert Gateway(app)._guest_protocol({"type": "hello", "mode": "annual_view", "token": "a" * 24}) is not None
    assert Gateway(app)._guest_protocol({"type": "hello", "mode": "unknown", "token": "a" * 24}) is None
