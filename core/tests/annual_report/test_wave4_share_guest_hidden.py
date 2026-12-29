"""W4-T2: 原版保留完整长信，分享 / 导出 / 直连 / 中继访客统一隐藏完整长信。"""
from __future__ import annotations

import io
import json
import zipfile

import pytest
from pam.annual_report import render
from pam.works import builders

from test_gateway import client  # noqa: F401  (pytest fixture)

LETTER = (
    "今年你把很多个夜晚留给了同一张桌面。\n\n"
    "那些改到一半又推开重来的窗口，最后都变成了可以交付的东西。\n\n"
    "【PRIVATE-TAIL-2026】新的一年，愿你少一点返工，多一点笃定。"
)
PREVIEW = "今年你把很多个夜晚留给了同一张桌面。"
SECRET = "【PRIVATE-TAIL-2026】"


def _report_case() -> dict:
    census = {
        "schema": "pam.annual_report.census/1", "censused_with": 20,
        "year": 2026, "timezone": "Asia/Shanghai", "language": "zh",
        "generated_at": "2026-12-26T12:00:00+08:00", "empty": False,
        "tokens": {"input": 1000, "cached_input": 500, "cache_write": 100, "output": 200, "total": 1800},
        "cost": {"usd": 1.25, "currency": "USD", "available": True, "priced": True, "status": "priced"},
        "sessions": {"human": 2, "spawned": 0, "total": 2},
        "agents": [{"id": "claude", "name": "Claude Code", "sessions": 2, "human": 2,
                    "tokens": 1800, "usd": 1.25, "share": 1.0, "brand_id": "claude_code"}],
        "models": [{"id": "claude-sonnet-4-5", "name": "Claude Sonnet 4.5", "sessions": 2,
                    "tokens": 1800, "usd": 1.25, "share": 1.0, "brand_id": "anthropic"}],
        "projects": {"count": 1, "excluded": 0, "passersby": 0, "unnamed": 0,
                     "identity_schema": 1, "top": []},
        "channels": [], "keywords": {"top": [], "phrases": []},
        "activity": {"days_active": 1, "streak_days": 1, "first_day": "2026-12-01",
                     "last_day": "2026-12-01", "longest_session_minutes": 30,
                     "night_share": 0.0, "busiest_day": None, "latest_night": None,
                     "hourly": [0] * 24, "heatmap": []},
        "prompt_pool": [],
    }
    narrative = {
        "lang": "zh", "engine": "offline",
        "p1": {"headline": "2026 年你一共用了 1.8K Token", "input_line": "", "output_line": "", "bill_note": ""},
        "p2": {"headline": "Claude Code", "agent_note": "", "model_note": ""},
        "p3": {"headline": "", "busiest_note": "", "late_note": ""},
        "p4": {"headline": "", "labels_note": ""},
        "p5": {"angle": "magazine", "angle_title": "年度回望", "verdict_title": "稳稳当当",
               "insights": [], "golden_quote": "", "golden_quote_source": "",
               "letter": LETTER, "letter_preview": PREVIEW},
    }
    angles = {
        "angle": "magazine", "angle_title": "年度回望", "verdict_title": "稳稳当当",
        "insights": [], "golden_quote": "", "golden_quote_source": "",
        "letter": LETTER, "letter_preview": PREVIEW,
        "letter_salutation": "见字好，", "letter_signoff": "小满\n2026年12月",
        "letter_date_label": "2026 年 12 月 26 日",
    }
    return census, narrative, angles


def _full_and_share() -> tuple[str, str]:
    census, narrative, angles = _report_case()
    common = dict(semantic={}, themes={"themes": [], "prompts": []}, angles=angles, lang="zh", theme="auto")
    full = render.render_html(census, narrative, include_full_letter=True, **common)
    share = render.render_html(census, narrative, include_full_letter=False, **common)
    return full, share


def _payload(text: str) -> dict:
    marker = '<script id="pam-wrapped-data" type="application/json">'
    start = text.index(marker) + len(marker)
    end = text.index("</script>", start)
    return json.loads(text[start:end])


def test_full_render_keeps_letter_and_guest_html_hides_it_identically():
    full, share = _full_and_share()
    full_payload = _payload(full)
    assert SECRET in full
    assert full_payload["angles"]["letter"] == LETTER
    assert full_payload["angles"]["letter_full_included"] is True

    guest = render.guest_html(full.encode("utf-8"))
    assert guest is not None
    guest_text = guest.decode("utf-8")
    assert guest_text == share
    assert SECRET not in guest_text and LETTER not in guest_text
    payload = _payload(guest_text)
    assert "letter" not in payload["angles"]
    assert "letter" not in payload["narrative"]["p5"]
    assert payload["angles"]["letter_full_included"] is False
    assert payload["angles"]["letter_export_default_hidden"] is True
    assert payload["angles"]["letter_preview"] == PREVIEW
    assert "letter_export_default_hidden" not in full_payload["angles"]
    assert PREVIEW in guest_text
    assert 'id="letter-open"' in guest_text and 'id="p6-preview"' in guest_text
    assert 'id="letter-private"' not in guest_text
    assert "完整来信仅本地私密阅读" not in guest_text


def test_guest_html_never_raw_fallbacks_recognized_annual_failures(monkeypatch):
    # 损坏的年度注入 payload / 重渲染异常：必须 None，不能回退成带完整长信的原始 HTML。
    corrupt = (b'<html><body><script id="pam-wrapped-data" type="application/json">'
               b'{broken json}</script></body></html>')
    assert render.guest_html(corrupt) is None
    no_census = ('<html><body><script id="pam-wrapped-data" type="application/json">'
                 + json.dumps({"narrative": {"p5": {"letter": LETTER}}}, ensure_ascii=False)
                 + "</script></body></html>").encode("utf-8")
    assert render.guest_html(no_census) is None
    full, _share = _full_and_share()
    monkeypatch.setattr(render, "render_html", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert render.guest_html(full.encode("utf-8")) is None


def test_guest_html_leaves_ordinary_non_annual_html_untouched():
    raw = b"<!doctype html><html><body><h1>ordinary</h1></body></html>"
    assert render.guest_html(raw) == raw


def test_guest_html_explicit_include_full_letter_opt_in():
    full, _share = _full_and_share()
    kept = render.guest_html(full.encode("utf-8"), include_full_letter=True)
    assert kept is not None
    text = kept.decode("utf-8")
    assert SECRET in text
    payload = _payload(text)
    assert payload["angles"]["letter"] == LETTER
    assert "letter" not in payload["narrative"]["p5"]
    assert text.count(SECRET) == 1
    assert payload["angles"]["letter_full_included"] is True


async def test_artifact_export_zip_and_pdf_hide_full_letter_by_default(app, monkeypatch):
    full, _share = _full_and_share()
    aid = app.artifacts.create_for_delivery("AI 年报", full, "html", session_id=None,
                                            delivery_owner="annual_report")["artifact_id"]

    def _zip_text(rel: str) -> str:
        data = app.ws.path(rel).read_bytes()
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = z.namelist()
            assert len(names) == 1
            return z.read(names[0]).decode("utf-8")

    hidden_zip = await app.artifacts.export(aid, "zip")
    hidden_text = _zip_text(hidden_zip["path"])
    assert hidden_zip["new"] is True and hidden_zip["format"] == "zip"
    assert SECRET not in hidden_text and LETTER not in hidden_text
    assert PREVIEW in hidden_text
    assert _payload(hidden_text)["angles"]["letter_full_included"] is False

    full_zip = await app.artifacts.export(aid, "zip", include_full_letter=True)
    full_text = _zip_text(full_zip["path"])
    assert SECRET in full_text
    assert _payload(full_text)["angles"]["letter"] == LETTER

    captured: list[str] = []

    async def fake_print_pdf(app_, html, out, *a, **k):
        captured.append(html)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"%PDF-fake")

    monkeypatch.setattr(builders, "print_pdf", fake_print_pdf)
    monkeypatch.setattr(builders, "_clean_pdf", lambda *a, **k: None)
    hidden_pdf = await app.artifacts.export(aid, "pdf")
    assert hidden_pdf["new"] is True and hidden_pdf["format"] == "pdf"
    assert SECRET not in captured[-1] and LETTER not in captured[-1]
    assert PREVIEW in captured[-1]
    assert _payload(captured[-1])["angles"]["letter_full_included"] is False

    full_pdf = await app.artifacts.export(aid, "pdf", include_full_letter=True)
    assert full_pdf["new"] is True and full_pdf["format"] == "pdf"
    assert SECRET in captured[-1]
    assert _payload(captured[-1])["angles"]["letter"] == LETTER


async def test_exported_zip_shared_as_ordinary_artifact_has_no_full_letter(app, monkeypatch):
    full, _share = _full_and_share()
    app.cfg.internet_url = "https://familiar.example.org"
    aid = app.artifacts.create_for_delivery("AI 年报", full, "html", session_id=None,
                                            delivery_owner="annual_report")["artifact_id"]
    exported = await app.artifacts.export(aid, "zip")
    sid = app.session_store.new_session("side", title="导出分享")
    published = app.artifacts.publish(exported["path"], sid, title="AI 年报导出")
    derived = published["artifact_id"]
    assert app.artifacts.share(derived, link=True)["shared"] is True
    token = app.db.kv_get("artifacts.share:" + derived)
    assert token
    data = app.ws.path(exported["path"]).read_bytes()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        content = z.read(z.namelist()[0]).decode("utf-8")
    assert SECRET not in content and LETTER not in content
    assert app.artifacts.shared_guest_html(token) is None


def test_relay_owner_hook_serves_hidden_guest_body(app):
    app.cfg.internet_url = "https://familiar.example.org"
    full, share = _full_and_share()
    aid = app.artifacts.create_for_delivery("AI 年报", full, "html", session_id=None,
                                            delivery_owner="annual_report")["artifact_id"]
    assert app.artifacts.share(aid, link=True)["shared"] is True
    token = app.db.kv_get("artifacts.share:" + aid)
    reader = getattr(app.artifacts, "shared_guest_html", None) or app.artifacts.shared_annual_html
    body = reader(token)
    assert body is not None
    text = body.decode("utf-8")
    assert SECRET not in text and LETTER not in text
    assert PREVIEW in text
    guest_payload = _payload(text)
    assert guest_payload["angles"]["letter_full_included"] is False
    assert "letter" not in guest_payload["angles"]
    assert text == share


async def test_direct_share_preview_and_download_both_hide_full_letter(client, app):  # noqa: F811
    app.cfg.internet_url = "https://familiar.example.org"
    full, share = _full_and_share()
    aid = app.artifacts.create_for_delivery("AI 年报", full, "html", session_id=None,
                                            delivery_owner="annual_report")["artifact_id"]
    out = app.artifacts.share(aid, link=True)
    token = app.db.kv_get("artifacts.share:" + aid)
    assert out.get("shared") is True and token

    preview = await client.get(f"/v1/shared/{token}")
    assert preview.status == 200
    preview_text = await preview.text()
    assert SECRET not in preview_text and LETTER not in preview_text
    assert PREVIEW in preview_text
    preview_payload = _payload(preview_text)
    assert preview_payload["angles"]["letter_full_included"] is False
    assert "letter" not in preview_payload["angles"]

    download = await client.get(f"/v1/shared/{token}?download=1")
    assert download.status == 200
    download_text = await download.text()
    assert SECRET not in download_text and LETTER not in download_text
    assert PREVIEW in download_text
    download_payload = _payload(download_text)
    assert download_payload["angles"]["letter_full_included"] is False
    assert "letter" not in download_payload["angles"]


async def test_existing_excerpt_link_revisited_after_upgrade(client, app):  # noqa: F811
    """旧链接只存 token、产物与有效期，没有全文授权。重访不调用 share 重新发链。"""
    import time
    from pam.works.artifacts import SHARE_OF, SHARE_TOKEN, SHARED_AT, SHARE_EXPIRES

    full, _ = _full_and_share()
    aid = app.artifacts.create_for_delivery("AI 年报", full, "html", session_id=None,
                                            delivery_owner="annual_report")["artifact_id"]
    token = "old_excerpt_link_2026_01"
    app.db.kv_set(SHARE_OF + aid, token)
    app.db.kv_set(SHARE_TOKEN + token, aid)
    app.db.kv_set(SHARED_AT + aid, str(time.time() - 86400))
    app.db.kv_set(SHARE_EXPIRES + aid, str(time.time() + 86400))
    for query in ("", "?download=1", "?download=1&include_full_letter=true"):
        response = await client.get(f"/v1/shared/{token}{query}")
        assert response.status == 200
        text = await response.text()
        assert PREVIEW in text and SECRET not in text and LETTER not in text
        payload = _payload(text)
        assert payload["angles"]["letter_full_included"] is False
        assert "letter" not in payload["angles"] and "letter" not in payload["narrative"]["p5"]
    row = app.artifacts.shared(token)
    assert app.ws.path(row["path"]).read_text() == full
    assert SECRET not in app.artifacts.export_bytes(row, include_full_letter=False).decode()
    assert SECRET in app.artifacts.export_bytes(row, include_full_letter=True).decode()
    exported = await app.artifacts.export(aid, "original", include_full_letter=False)
    assert exported["new"] is True and exported["path"] != row["path"]
    html = app.ws.path(exported["path"]).read_text()
    assert PREVIEW in html and SECRET not in html
    assert _payload(html)["angles"]["letter_full_included"] is False
    original = await app.artifacts.export(aid, "original", include_full_letter=True)
    assert original["path"] == row["path"] and app.ws.path(row["path"]).read_text() == full


@pytest.mark.parametrize("preview", ["", "Opening.\n\nPrivate tail."])
def test_short_legacy_letter_cannot_be_its_own_excerpt(preview):
    letter = "Opening.\n\nPrivate tail."
    p5 = {"letter": letter, "letter_preview": preview}
    html = render.render_html({"year": 2026}, {"p5": p5}, angles=dict(p5), lang="en",
                              include_full_letter=False)
    assert "Opening." in html and "Private tail." not in html
    assert p5["letter"] == letter
    assert render.guest_html(html[:html.index("pam-wrapped-data") + 18].encode()) is None


@pytest.mark.parametrize(("lang", "opening", "tail"), [
    ("zh", "你写了一封信给未来的自己。", "最后那段话我一直记得,只想留在你的书桌上。"),
    ("zh", "你写了一封信给未来的自己。", "最后那段话我一直记得，只想留在你的书桌上。"),
    ("en", "You gave it another look.", " The private ending is here."),
])
def test_short_single_paragraph_guest_keeps_only_opening(lang, opening, tail):
    letter = opening + tail
    full = render.render_html({"year": 2026}, {"p5": {"letter": letter}}, angles={"letter": letter}, lang=lang)
    guest = render.guest_html(full.encode()).decode()
    assert _payload(guest)["angles"]["letter_preview"] == opening
    assert tail.strip().replace(",", "，") not in guest and tail.strip() not in guest
