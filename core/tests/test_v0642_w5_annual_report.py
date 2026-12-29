"""v0.6.4.2 W5 年报回归：部分未拆分大库账单显示真实金额；发布落盘不长期占 db.write 锁。"""
from __future__ import annotations

import time
from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace

import pytest

import pam.annual_report as annual_report_pkg
from pam.annual_report import billing, census as census_mod, rpc, usage_parsers
from pam.annual_report.pricing import PriceBook
from pam.annual_report.types import Session, Usage, UsageEvidence

ALL_DIMS = ("input", "cached_input", "cache_write", "output")


def _session(model: str, sid: str, *, input: int = 0, cached_input: int = 0,
             cache_write: int = 0, output: int = 0) -> Session:
    ev = UsageEvidence(parser="fixture", reported=ALL_DIMS)
    s = Session("claude", "claude", sid, f"/tmp/{sid}.jsonl", 1.0, 2.0, model=model)
    s.push_slice(Usage(input=input, cached_input=cached_input, cache_write=cache_write,
                       output=output, evidence=ev), model=model)
    return s


def test_partial_unsplit_large_library_cost_display_is_real_amount_not_placeholder():
    book = PriceBook.load(with_override=False)
    priced = _session("gpt-6.3-astra", "priced", input=50_000_000, cached_input=20_000_000,
                      cache_write=5_000_000, output=2_000_000)
    unsplit_usage, _row = usage_parsers.familiar_usage({"prompt_tokens": 100_000, "completion_tokens": 5_000})
    unsplit = Session("claude", "claude", "unsplit", "/tmp/unsplit.jsonl", 1.0, 2.0, model="gpt-6-astra")
    unsplit.push_slice(unsplit_usage, model="gpt-6-astra")
    unknown = _session("mystery-model-9000", "unknown", input=1_000, output=200)

    tokens, cost = billing.build_billing([priced, unsplit, unknown], book)
    assert tokens["available"] is False  # 部分未拆分 / 未上报的大库
    assert cost["available"] is False and cost["usd"] > 0 and cost["by_model"]

    view = billing.present(tokens, cost, lang="zh", year=2026)
    cv = view["cost"]
    assert cv["available"] is True
    assert cv["display"] != "—"
    assert cv["display"] == cv["known_subtotal_display"]
    assert cv["amount"] == cv["known_subtotal"] and cv["amount"] > 0
    assert cv["status"] in ("partial", "unpriced")
    assert cv["cache_savings"]["display"] != "—" and cv["raw_cost"]["display"] != "—"
    assert cv["known_subtotal_display"] in view["accessible"]
    assert all(row["usd_display"] != "—" for row in view["by_model"])
    assert all(row["usd_display"] != "—" for row in cv["by_model"])


def test_by_model_placeholder_usd_display_is_replaced_with_real_money():
    book = PriceBook.load(with_override=False)
    tokens, _cost = billing.build_billing([_session("gpt-6.3-astra", "one", input=10_000_000, output=1_000_000)], book)
    legacy_cost = {
        "usd": 123.45, "available": False, "priced": False, "status": "partial",
        "has_priced_usage": True,
        "by_model": [{"model": "gpt-6.3-astra", "name": "GPT-6.3 Astra", "usd": 123.45,
                      "usd_display": "—"}],
    }
    view = billing.present(tokens, legacy_cost, lang="zh", year=2026)
    assert view["cost"]["display"] == "$123.45"
    assert view["cost"]["amount"] == 123.45 and view["cost"]["available"] is True
    assert view["by_model"][0]["usd_display"] == "$123.45"
    assert all(row["usd_display"] != "—" for row in view["by_model"])


CENSUS = {
    "schema": "pam.annual_report.census/1",
    "censused_with": census_mod.CENSUS_VERSION,
    "year": 2026, "timezone": "Asia/Shanghai", "language": "zh",
    "generated_at": "2026-12-20T12:00:00+08:00", "empty": False,
    "tokens": {"total": 1000, "available": True, "status": "reported"},
    "cost": {"usd": 1.0, "currency": "USD"},
    "sessions": {"human": 1, "spawned": 0, "total": 1},
    "projects": {"count": 0, "excluded": 0, "passersby": 0, "unnamed": 0,
                 "identity_schema": census_mod.PROJECT_IDENTITY_SCHEMA, "top": []},
    "activity": {"days_active": 1, "streak_days": 1, "busiest_day": None, "latest_night": None},
}
CTX = SimpleNamespace(kind="familiar_context", empty=False)


def _install_fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 12, 20, 12, 0, 0)
    monkeypatch.setattr(rpc, "clock", SimpleNamespace(now_local=lambda: now))
    monkeypatch.setattr(annual_report_pkg, "census", SimpleNamespace(
        scan=lambda **kw: CENSUS, CENSUS_VERSION=census_mod.CENSUS_VERSION,
        census_is_current=lambda c: True), raising=False)
    monkeypatch.setattr(annual_report_pkg, "semantics", SimpleNamespace(
        build=lambda c, call=None, context=None: {"projects": [], "busiest_day": {}, "latest_night": {}}), raising=False)
    monkeypatch.setattr(annual_report_pkg, "themes", SimpleNamespace(
        build=lambda c, call=None, semantic=None: {"themes": [], "prompts": []}), raising=False)
    monkeypatch.setattr(annual_report_pkg, "angles", SimpleNamespace(
        ANGLES=("diagnosis", "roast", "hype", "magazine"), match=lambda c: "magazine",
        build=lambda c, angle, call=None, semantic=None, context=None, themes=None, narrative=None, assistant_name=None: {
            "angle": angle, "angle_title": "t", "verdict_title": "v", "insights": [], "golden_quote": "q"}), raising=False)
    monkeypatch.setattr(annual_report_pkg, "narrative", SimpleNamespace(
        build=lambda c, *, angle=None, semantic=None, themes=None, call=None, lang="zh": {
            "engine": "offline", "headline": "h", "subtag": "", "lang": lang, "angle": angle}), raising=False)
    monkeypatch.setattr(annual_report_pkg, "render", SimpleNamespace(
        render_html=lambda c, narrative, **kw: "<!doctype html><html><head><title>2026</title></head><body>ok</body></html>"),
        raising=False)
    monkeypatch.setattr(annual_report_pkg, "privacy", SimpleNamespace(
        audit=lambda payload: {"leaks": [], "checked": 7}), raising=False)
    monkeypatch.setattr(annual_report_pkg, "llm", SimpleNamespace(
        available=lambda: False, overridden=lambda module=None: True, call=lambda *a, **k: None), raising=False)
    monkeypatch.setattr(annual_report_pkg, "badges", SimpleNamespace(labels=lambda c: []), raising=False)
    monkeypatch.setattr(annual_report_pkg, "persona_v3", SimpleNamespace(
        build_persona=lambda c, semantics=None, themes=None, call=None, lang="zh": {}), raising=False)
    monkeypatch.setattr(annual_report_pkg, "hardware_v3", SimpleNamespace(
        build_hardware=lambda c, semantics=None, themes=None, call=None, lang="zh": {}), raising=False)
    # 保留真实 familiar_context（用来模拟 host_context 大表扫描）；只把重心放在发布期不占写锁。


def test_generate_publication_never_holds_db_write_lock_across_render_files_and_state(app, monkeypatch):
    _install_fakes(monkeypatch)
    holds: list[float] = []
    slow_ops: list[str] = []

    orig_write = app.db.write

    @contextmanager
    def timed_write():
        started = time.perf_counter()
        try:
            with orig_write() as conn:
                yield conn
        finally:
            holds.append(time.perf_counter() - started)

    monkeypatch.setattr(app.db, "write", timed_write)

    orig_save_state = rpc.save_state

    def slow_save_state(app_, state):
        slow_ops.append("save_state")
        time.sleep(0.25)
        return orig_save_state(app_, state)

    monkeypatch.setattr(rpc, "save_state", slow_save_state)

    orig_ws_write = app.ws.write

    def slow_ws_write(rel, text, *args, **kwargs):
        if str(rel).startswith("artifacts/"):
            slow_ops.append("ws.write")
            time.sleep(0.25)
        return orig_ws_write(rel, text, *args, **kwargs)

    monkeypatch.setattr(app.ws, "write", slow_ws_write)

    orig_ws_version = app.ws.version

    def slow_ws_version(msg, paths=None):
        slow_ops.append("ws.version")
        time.sleep(0.2)
        return orig_ws_version(msg, paths=paths)

    monkeypatch.setattr(app.ws, "version", slow_ws_version)

    from pam.annual_report import familiar_context as fc

    orig_host_context = fc.host_context

    def slow_host_context(app_):
        slow_ops.append("host_context")
        time.sleep(0.2)
        return orig_host_context(app_)

    monkeypatch.setattr(fc, "host_context", slow_host_context)
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app=None: None)

    result = rpc.generate(app, force=True)
    assert result["ok"] is True
    assert "save_state" in slow_ops and "ws.write" in slow_ops
    assert holds, "generate 发布应至少发生一次短写事务"
    assert max(holds) < 0.15, f"发布期长持 db.write 锁：max={max(holds) * 1000:.1f}ms"


async def test_generate_via_async_route_writes_through_registered_db_thread(app, monkeypatch):
    import asyncio
    from pam.jobs import bg as jobs_bg

    _install_fakes(monkeypatch)
    monkeypatch.setattr(jobs_bg, "_current", app.job_manager.bg, raising=False)
    holds: list[tuple[float, str]] = []
    orig_write = app.db.write

    @contextmanager
    def timed_write():
        import threading
        started = time.perf_counter()
        try:
            with orig_write() as conn:
                yield conn
        finally:
            holds.append((time.perf_counter() - started, threading.current_thread().name))

    monkeypatch.setattr(app.db, "write", timed_write)
    orig_save_state = rpc.save_state

    def slow_save_state(app_, state):
        time.sleep(0.2)
        return orig_save_state(app_, state)

    monkeypatch.setattr(rpc, "save_state", slow_save_state)
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app=None: None)
    route = {x.name: x for x in rpc.routes(app)}["annual_report.generate"]
    result = await asyncio.wait_for(route.fn({"force": True}, None), timeout=30.0)
    assert result["ok"] is True
    assert holds and max(ms for ms, _name in holds) < 0.15
