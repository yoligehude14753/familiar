"""v0.6.4.2 年报红线回归：P1 无免责长文、Top 3 全有估算费用、P6 完整来信、动态落款、模型名规范。"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest

from pam.annual_report import angles, billing, census, narrative, pricing, render, runner
from pam.annual_report.pricing import PriceBook
from pam.annual_report.types import Session, Usage, UsageEvidence

TEMPLATE = render.TEMPLATE_PATH
BANNED_DISCLAIMERS = (
    "部分分项未上报", "用量账单未完整上报", "金额不当作完整账单", "有未计价模型",
    "正文估算不计入", "按 API 价格估算", "实际支付金额以账单为准",
)


def _complete_session(model: str, tokens: int = 1_000_000) -> Session:
    evidence = UsageEvidence(parser="fixture", reported=("input", "cached_input", "cache_write", "output"))
    session = Session("claude", "claude", f"s-{model}", "/tmp/x.jsonl", 1.0, 2.0, model=model)
    session.push_slice(Usage(input=tokens, evidence=evidence), model=model)
    return session


def test_p1_billing_has_no_defensive_disclaimer_copy_and_template_drops_hardcoded_copy():
    book = PriceBook.load(with_override=False)
    partial = Session("claude", "claude", "partial", "/tmp/p.jsonl", 1.0, 2.0, model="claude-sonnet-4-5")
    partial.push_slice(Usage(input=5, cached_input=0, output=3,
                             evidence=UsageEvidence(parser="fixture",
                                                    reported=("input", "cached_input", "output"))),
                       model="claude-sonnet-4-5")
    unknown = Session("claude", "claude", "unknown", "/tmp/u.jsonl", 1.0, 2.0, model="mystery-model-9000")
    unknown.push_slice(Usage(input=5000, output=1000,
                             evidence=UsageEvidence(parser="fixture",
                                                    reported=("input", "cached_input", "cache_write", "output"))),
                       model="mystery-model-9000")
    for sessions in ([partial], [partial, unknown]):
        tokens, cost = billing.build_billing(sessions, book)
        view = billing.present(tokens, cost, "zh", 2026)
        assert view["note"] == "" and view["cost"]["note"] == "" and view["receipt"]["note"] == ""
        blob = json.dumps(view, ensure_ascii=False)
        for phrase in BANNED_DISCLAIMERS:
            assert phrase not in blob
    template = TEMPLATE.read_text(encoding="utf-8")
    for phrase in (*BANNED_DISCLAIMERS, "完整来信仅本地私密阅读"):
        assert phrase not in template
    for retired in ("letter-private", "letter_export_default_hidden", "_strip_full_letter"):
        assert retired not in template


def test_top3_models_all_get_positive_estimated_dollars_and_clean_names():
    book = PriceBook.load(with_override=False)
    for model, expected_name in (
        ("gpt-6.3-astra", "GPT-6.3 Astra"),
        ("qwen3.8-flash-next-gyro-gyro-s", "Qwen3.8-Flash"),
        ("deepseek-v4.1-flash", "DeepSeek V4.1 Flash"),
        ("claude-opus-5.5", "Claude Opus 5.5"),
        ("gpt-7-sol", "GPT-7 Sol"),
    ):
        assert book.is_priced(model), model
        canonical, price = book.resolve(model)
        assert (price.input + price.output + price.cached_input + price.cache_write) > 0
        displayed = book.display_name(model)
        assert displayed == expected_name, (model, displayed)
        assert "Gyro Gyro" not in displayed and displayed.count("Gyro") <= 1
    assert book.display_name("qwen3.8-flash-next-gyro-gyro-s") == "Qwen3.8-Flash"
    assert book.display_name("gpt-6.3-astra") == "GPT-6.3 Astra"
    assert angles._clean_name("qwen3.8-flash-next-gyro-gyro-s", strip_digits=False)

    # Token Top 3 不在 USD Top 5 时也由 by_model 带上价格；每行都有正数美元。
    sessions = [_complete_session(f"claude-opus-4-{i + 5}", 1000) for i in range(5)]
    sessions.append(_complete_session("gpt-6.3-astra", 5_000_000))
    tokens, cost = billing.build_billing(sessions, book)
    assert cost["by_model"] and all(row["usd"] > 0 for row in cost["by_model"])
    assert any(row["model"] == "gpt-6.3-astra" for row in cost["by_model"])
    assert all(row["name"] and "Gyro Gyro" not in row["name"] for row in cost["by_model"])
    total_tokens = tokens["total"]
    assert total_tokens > 0


def test_product_model_display_is_clean_for_known_and_long_tail_models():
    for model, expected in (
        ("deepseek-v4.1-flash", "DeepSeek V4.1 Flash"),
        ("claude-opus-5.5", "Claude Opus 5.5"),
        ("gpt-6.3-astra", "GPT-6.3 Astra"),
        ("gpt-6-astra", "GPT-6 Astra"),
        ("qwen3.8-flash-next-gyro-gyro-s", "Qwen3.8-Flash"),
        ("hy4-flash-free", "Hy4 Flash"),
    ):
        shown = pricing.product_model_display(model)
        assert shown == expected, (model, shown)
        assert "Gpt" not in shown and "Gyro Gyro" not in shown


def test_free_preview_latest_suffix_models_are_estimated_positive_not_unpriced():
    book = PriceBook.load(with_override=False)
    for model in ("hy4-flash-free", "hy4-flash-preview", "hy4-flash-latest"):
        canonical, price = book.resolve(model)
        assert canonical == "hy4-flash"
        assert price.input > 0 and price.output > 0
        assert book.is_priced(model) and book.price_basis(model) != "unpriced"
        session = _complete_session(model, 1_000_000)
        priced = book.price_session(session)
        assert priced.usd > 0 and priced.unknown_models == ()
        assert all(row.usd > 0 and row.unpriced_tokens == 0 for row in priced.by_slice)
        bill = book.bill(model, Usage(input=1_000_000, output=100_000))
        assert bill.priced is True and bill.cost is not None and bill.cost > 0
    # 占位 / 乱名仍保持未计价边界，不拿通用参考价乱编。
    assert book.price_session(_complete_session("mystery-model-9000")).usd == 0.0


def test_local_p6_keeps_full_letter_and_removes_private_lock():
    census_doc = {
        "year": 2026, "language": "zh", "empty": False,
        "tokens": {"total": 1000}, "cost": {"usd": 1.0},
        "sessions": {"total": 1}, "agents": [], "models": [], "projects": {"count": 0, "top": []},
        "activity": {"days_active": 1, "streak_days": 1},
    }
    letter = "第一段真实来信。\n\n第二段也不能被隐藏。"
    angles_doc = {"letter": letter, "letter_preview": "第一段真实来信。"}
    html = render.render_html(census_doc, {"p5": {"letter": letter}}, angles=angles_doc,
                              lang="zh")
    payload = json.loads(re.search(
        r'<script id="pam-wrapped-data" type="application/json">(.*?)</script>', html, re.S).group(1))
    assert payload["angles"]["letter"] == letter
    assert payload["angles"]["letter_full_included"] is True
    assert "letter_export_default_hidden" not in payload["angles"]
    assert "第一段真实来信。" in html
    assert "第二段也不能被隐藏。" in html
    assert 'id="letter-open"' in html
    assert "完整来信仅本地私密阅读" not in html


def test_letter_signoff_and_date_follow_real_assistant_and_report_date():
    data = {
        "year": 2026, "language": "zh", "empty": False,
        "generated_at": "2025-12-26T12:00:00+08:00",
        "tokens": {"total": 3_000_000_000}, "cost": {"usd": 1234.0},
        "sessions": {"total": 900, "human": 600, "spawned": 300},
        "agents": [{"id": "claude-code", "name": "Claude Code", "sessions": 500, "human": 120}],
        "models": [{"id": "claude-opus-4-5", "name": "Claude Opus 4.5", "sessions": 400, "share": 0.6}],
        "projects": {"count": 1, "top": [{"name": "Familiar", "sessions": 300}]},
        "activity": {"days_active": 140, "streak_days": 38, "night_share": 0.0, "latest_night": None},
    }
    built = angles.build(data, "magazine", assistant_name="小满")
    assert built["letter_signoff"] == "小满\n2025年12月"
    assert built["letter_date_label"] == "2025 年 12 月 26 日"
    assert "Mili" not in built["letter_signoff"] and "2026" not in built["letter_signoff"]
    assert built["letter_salutation"] == "见字好，"
    assert "letter_export_default_hidden" not in built

    en = dict(data, language="en")
    built_en = angles.build(en, "magazine", assistant_name="Mili")
    assert built_en["letter_signoff"] == "Mili\nDecember 2025"
    assert built_en["letter_date_label"] == "Dec 26, 2025"


def test_letter_allows_cheer_and_question_and_preserves_quoted_session_word():
    data = {
        "year": 2026, "language": "zh", "empty": False,
        "tokens": {"total": 100}, "cost": {}, "sessions": {"total": 1},
        "models": [], "agents": [], "projects": {}, "prompt_pool": ["我们在会话里聊过"],
        "activity": {"days_active": 140, "streak_days": 38, "night_share": 0.0, "latest_night": None},
    }
    for text in (
        "这一年辛苦了，明年继续加油。\n\n这一年有记录 140 天，最长连着 38 天。",
        "这一年你还好吗？要不要继续加油？\n\n这一年有记录 140 天，最长连着 38 天。",
        "你有没有发现，这一年过得好快？\n\n这一年有记录 140 天，最长连着 38 天。",
        "你原话「我们在会话里聊过」，我记着。\n\n这一年有记录 140 天，最长连着 38 天。",
    ):
        assert angles._letter_ok(text, "zh", census=data), text
    kept = angles._clean_letter("你原话「我们在会话里聊过」。")
    assert "会话" in kept and "对话" not in kept
    assert narrative._normalize_copy("引号「会话」保留，外面会话改对话") == "引号「会话」保留，外面对话改对话"


def test_incomplete_bill_hides_model_share_in_angle_pages():
    partial = {
        "year": 2026, "language": "zh",
        "tokens": {"total": 1000, "available": False, "status": "partial"},
        "cost": {"usd": 1.0, "available": False, "priced": False, "status": "partial"},
        "sessions": {"total": 2}, "activity": {"days_active": 2},
        "models": [{"id": "m", "name": "M", "tokens": 1000, "sessions": 2, "share": 0.6}],
    }
    rows = angles._model_rows(partial, 3)
    assert rows and "share" not in rows[0]
    complete = {
        "year": 2026, "language": "zh",
        "tokens": {
            "available": True, "status": "reported", "total": 1000,
            "dimensions": {
                "input": {"value": 1000, "available": True, "reported": True, "status": "reported",
                          "known_sum": 1000, "records": 1, "has_known": True},
                "cached_input": {"value": 0, "available": True, "reported": True, "status": "reported",
                                 "known_sum": 0, "records": 1, "has_known": True},
                "cache_write": {"value": 0, "available": True, "reported": True, "status": "reported",
                                "known_sum": 0, "records": 1, "has_known": True},
                "output": {"value": 0, "available": True, "reported": True, "status": "reported",
                           "known_sum": 0, "records": 1, "has_known": True},
                "total": {"value": 1000, "available": True, "reported": False, "derived": True,
                          "status": "derived", "known_sum": 1000, "records": 1, "has_known": True},
            },
        },
        "cost": {"available": True, "priced": True, "status": "priced", "unpriced_tokens": 0,
                 "unpriced_models": [], "usd": 1.0, "has_priced_usage": True},
        "sessions": {"total": 2}, "activity": {"days_active": 2},
        "models": [{"id": "m", "name": "M", "tokens": 1000, "sessions": 2, "share": 0.6}],
    }
    rows = angles._model_rows(complete, 3)
    assert rows and rows[0].get("share")


def test_blocked_origin_turn_does_not_delay_background_delivery():
    class Turns:
        def holder(self, sid):
            return type("H", (), {"turn_id": "turn_origin"})()

    class Sentinel:
        def waiting(self, sid, turn_id):
            return True

    app = type("App", (), {"agent": type("Agent", (), {"turns": Turns()})(), "sentinel": Sentinel()})()
    job = runner._ReportJob(job_id="j", key=(), year=2026, lang="zh", started_at=0, wall_started_at=0,
                            token=census._RequestToken())
    job.origin_turns["sid"] = "turn_origin"

    async def scenario():
        await asyncio.wait_for(runner._wait_origin_turn(app, "sid", job), timeout=1.0)

    asyncio.run(scenario())


async def test_artifacts_card_dedup_sync_version_and_zip_thread(app, monkeypatch):
    from pam.works import artifacts as artifacts_module

    art = app.artifacts.create_for_delivery("图集", "hello", "txt", session_id=None,
                                            delivery_owner="test_owner")
    aid = art["artifact_id"]
    sid = app.session_store.new_session("side", title="图集测试")
    app.presentations.create("image", {"images": [{"artifact_id": aid, "url": f"/v1/artifacts/{aid}/file"}]}, sid)
    assert app.artifacts._carded(aid, sid, 0.0) is True

    class Hook:
        def auto_title(self, meta, title, **kwargs):
            return title, 7, {}

    monkeypatch.setattr(artifacts_module, "delivery_owner_hooks", lambda owner: Hook())
    synced = app.artifacts.sync_generated_update(aid, title="图集 v2", language="zh", year=2026,
                                                 sha256="abc", delivery_owner="test_owner")
    assert synced is not None and synced["report_version"] == 7
    assert app.artifacts._meta(app.artifacts._live(aid))["report_version"] == 7

    calls = []

    async def fake_to_thread(fn, *args, **kwargs):
        calls.append(getattr(fn, "__name__", ""))
        return fn(*args, **kwargs)

    monkeypatch.setattr(artifacts_module.asyncio, "to_thread", fake_to_thread)
    exported = await app.artifacts.export(aid, "zip")
    assert exported["format"] == "zip" and calls
