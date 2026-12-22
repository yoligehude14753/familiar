"""RC6 第三轮发布/分享回归（R2-16 / R2-24～R2-28 / R2-33）。

全部使用临时 App、离线合成盘面与本地 SQLite/工作区，不读取真实用户记录，不访问网络。
"""
from __future__ import annotations

import copy
import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.annual_report import billing, census, familiar_context, rpc
from pam.annual_report.pricing import PriceBook
from pam.annual_report.types import Session, Usage, UsageEvidence
from pam.base import clock
from pam.entry.rpc import Rpc
from pam.works.artifacts import file_sha256

FIXTURE = Path(__file__).with_name("fixtures") / "census_real_2026.json"
PUBLIC = "https://core.example.org"
YEAR = 2026
EVIDENCE = UsageEvidence(parser="fixture", reported=("input", "cached_input", "cache_write", "output"))
STARTED = datetime(YEAR, 3, 4, 10, tzinfo=timezone.utc).timestamp()


def _base_census() -> dict:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["year"] = clock.now_local().year
    data["censused_with"] = census.CENSUS_VERSION
    projects = data.setdefault("projects", {})
    projects["identity_schema"] = getattr(census, "PROJECT_IDENTITY_SCHEMA", 1)
    scan = data.setdefault("scan", {})
    scan.setdefault("source_policy", {"complete": True, "unresolved": [], "blocked": [], "disabled": []})
    return data


def install_offline_pipeline(monkeypatch) -> dict:
    state = {"privacy": "r3-privacy", "registry": "r3-registry"}
    monkeypatch.setattr(census, "privacy_scope_fingerprint", lambda _ctx: state["privacy"], raising=False)
    monkeypatch.setattr(census, "registry_fingerprint", lambda *a, **k: state["registry"], raising=False)

    def scan(**kw):
        data = copy.deepcopy(_base_census())
        data["language"] = kw.get("language", "zh")
        data["scan"]["privacy_fingerprint"] = state["privacy"]
        data["projects"]["registry_fingerprint"] = state["registry"]
        return data

    monkeypatch.setattr(census, "scan", scan)
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app=None: None)
    monkeypatch.setattr(rpc, "_audit", lambda *a, **k: {"checked": 1, "leaks": 0, "audited": True})
    monkeypatch.setattr(rpc, "_familiar_ctx", lambda app: familiar_context.FamiliarContext())
    return state


def make_rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def configure_public(app) -> None:
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.1.20"]
    app.cfg.internet_url = PUBLIC
    app.cfg.public_url = PUBLIC


def artifact_rows(app) -> list[dict]:
    return app.db.all("SELECT * FROM artifacts ORDER BY created_at, rowid")


def observe_artifacts(app) -> list[tuple[str, dict]]:
    seen: list[tuple[str, dict]] = []
    app.bus.observe(lambda ev: seen.append((str(ev.get("event")), copy.deepcopy(ev.get("payload") or {}))))
    return seen


def _session(model: str, *, session_id: str = "r3-billing", usage_missing: int = 0) -> Session:
    return Session(
        source="claude",
        agent="claude",
        session_id=session_id,
        path=f"/tmp/{session_id}.jsonl",
        started_at=STARTED,
        ended_at=STARTED + 60,
        cwd="/tmp/r3-publish",
        model=model,
        turns=1,
        usage_missing=usage_missing,
    )


def _census_with_bill(tokens: dict, cost: dict) -> dict:
    return {
        "schema": "pam.annual_report.census/1",
        "year": YEAR,
        "timezone": "UTC",
        "language": "zh",
        "empty": False,
        "tokens": tokens,
        "cost": cost,
        "sessions": {"human": 2, "spawned": 0, "total": 2},
        "projects": {"count": 1, "top": [{"name": "项目", "sessions": 2}]},
        "agents": [],
        "activity": {"first_day": "2026-03-04", "last_day": "2026-03-04"},
    }


def _payload_of(census_data: dict) -> dict:
    return rpc._payload(
        art={},
        census=census_data,
        narrative={},
        angles={},
        themes={},
        labels=[],
        audit={"checked": 1, "leaks": 0},
        llm="offline",
        timings={"semantics_ms": 0, "themes_ms": 0, "angles_ms": 0},
        title="2026 年终总结",
        generated_at="",
        lang="zh",
    )


def _latest_for(tmp_path: Path, census_data: dict) -> dict:
    app = SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path / "latest-data", language="zh"))
    rpc.save_state(app, {
        "year": YEAR,
        "timezone": "UTC",
        "language": "zh",
        "generated_at": "2026-12-19T00:00:00+00:00",
        "artifact": {"artifact_id": "art_1", "presentation_id": "wgt_1", "embed_token": "emb_1"},
        "census": census_data,
        "narrative": {},
        "angles": {},
        "themes": {},
        "labels": [],
        "meta": {"llm": "offline"},
    })
    return rpc.latest(app)


# ───────────────────────── R2-16：结构化账单事实贯穿 payload / digest / latest ─────────────────────────
def test_r3_16_payload_digest_and_latest_preserve_partial_and_unpriced_facts(tmp_path: Path) -> None:
    book = PriceBook.load(with_override=False)
    partial = _session("claude-sonnet-4-5", session_id="partial", usage_missing=1)
    partial.push_slice(Usage(input=110_000, evidence=EVIDENCE), model="claude-sonnet-4-5")
    tokens, cost = billing.build_billing([partial], book)
    data = _census_with_bill(tokens, cost)
    view = billing.present(tokens, cost, lang="zh", year=YEAR)
    assert view["total"]["available"] is False and view["total"]["known_sum"] == 110_000
    assert view["cost"]["available"] is False and view["cost"]["amount"] is None
    assert view["cost"]["known_subtotal"] == pytest.approx(0.33)

    payload = _payload_of(data)
    latest = _latest_for(tmp_path, data)
    assert payload["billing"] == latest["billing"] == view
    for out in (payload, latest):
        assert out["tokens_total"] is None, "不完整 Token 小计不能作为 tokens_total 完整总额"
        assert out["cost_usd"] is None, "不完整账单的已知费用小计不能作为 cost_usd"
        assert out["census_digest"]["tokens_total"] is None
        assert "已知小计" in out["billing"]["total"]["label"]
        assert "已计价小计" in out["billing"]["cost"]["subtotal_label"]

    unknown = _session("mystery-model-9000", session_id="unknown")
    unknown.push_slice(Usage(input=6_000, evidence=EVIDENCE), model="mystery-model-9000")
    u_tokens, u_cost = billing.build_billing([unknown], book)
    u_data = _census_with_bill(u_tokens, u_cost)
    u_view = billing.present(u_tokens, u_cost, lang="zh", year=YEAR)
    assert u_view["total"]["available"] is True and u_view["total"]["value"] == 6_000
    assert u_view["cost"]["available"] is False and u_view["cost"]["amount"] is None
    assert u_view["cost"]["known_subtotal"] is None

    u_payload = _payload_of(u_data)
    u_latest = _latest_for(tmp_path / "unknown", u_data)
    assert u_payload["billing"] == u_latest["billing"] == u_view
    for out in (u_payload, u_latest):
        assert out["tokens_total"] == 6_000
        assert out["census_digest"]["tokens_total"] == 6_000
        assert out["cost_usd"] is None, "只有未计价模型时不得把未知费用报成 0.0"
        assert out["billing"]["cost"]["known_subtotal"] is None
        assert out["billing"]["cost"]["known_subtotal_display"] == "—"


# ───────────────────────── R2-24：save_state 失败后完整回滚旧发布，重试成功 ─────────────────────────
def test_r3_24_save_state_failure_rolls_back_html_db_state_and_generation_then_retries(app, monkeypatch):
    install_offline_pipeline(monkeypatch)
    first = rpc.generate(app)
    aid = first["artifact_id"]
    path = app.ws.path(app.artifacts._live(aid)["path"])
    old_html = path.read_bytes()
    old_state = rpc.state_path(app).read_bytes()
    old_row = app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (aid,))
    old_gen = app.artifacts.generation(aid)
    old_preview = first["preview"]["presentation_id"]
    old_latest = rpc.latest(app)
    old_html_widgets = app.db.all("SELECT presentation_id, data FROM presentations WHERE kind='html_widget' ORDER BY rowid")

    app.cfg.language = "en"
    original_save = rpc.save_state
    failed = {"n": 0}

    def fail_save(app_obj, state):
        failed["n"] += 1
        raise sqlite3.OperationalError("simulated state commit failure")

    monkeypatch.setattr(rpc, "save_state", fail_save)
    with pytest.raises(sqlite3.OperationalError):
        rpc.generate(app)
    assert failed["n"] == 1
    assert path.read_bytes() == old_html
    assert rpc.state_path(app).read_bytes() == old_state
    row = app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (aid,))
    assert row == old_row
    assert app.artifacts.generation(aid) == old_gen
    assert app.db.all("SELECT presentation_id, data FROM presentations WHERE kind='html_widget' ORDER BY rowid") == old_html_widgets
    assert rpc.latest(app) == old_latest
    assert rpc.load_state(app)["language"] == "zh"

    monkeypatch.setattr(rpc, "save_state", original_save)
    retry = rpc.generate(app)
    assert retry["ok"] is True and retry["language"] == "en" and retry["artifact_id"] == aid
    assert retry["preview"]["presentation_id"] != old_preview
    new_html = path.read_bytes()
    assert new_html != old_html
    row = app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (aid,))
    assert row["sha256"] == file_sha256(path)
    assert rpc.load_state(app)["language"] == "en"
    latest = rpc.latest(app)
    assert latest["ok"] is True and latest["language"] == "en"
    assert latest["preview"]["presentation_id"] == retry["preview"]["presentation_id"]
    assert app.artifacts.generation(aid) == old_gen + 1


# ───────────────────────── R2-25：永久删除优先，随后新请求 fresh 创建 ─────────────────────────
def test_r3_25_permanent_delete_blocks_inflight_request_and_allows_fresh_generate(app, monkeypatch):
    install_offline_pipeline(monkeypatch)
    first = rpc.generate(app)
    aid = first["artifact_id"]
    old_state = rpc.state_path(app).read_bytes()
    entered, release = threading.Event(), threading.Event()
    orig = rpc._semantics_of

    def blocking_semantics(census_data, call, ctx=None):
        entered.set()
        assert release.wait(10), "测试同步点超时"
        return orig(census_data, call, ctx=ctx)

    monkeypatch.setattr(rpc, "_semantics_of", blocking_semantics)
    out: dict = {}
    errors: list[BaseException] = []

    def worker():
        try:
            out.update(rpc.generate(app, force=True))
        except (AssertionError, OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:  # pragma: no cover
            errors.append(exc)

    t = threading.Thread(target=worker, name="r3-delete-during-generate")
    t.start()
    try:
        assert entered.wait(10), "生成未进入阻塞模型点"
        app.artifacts.remove(aid)
        release.set()
    finally:
        release.set()
    t.join(10)
    assert not t.is_alive() and not errors, errors
    rows = artifact_rows(app)
    assert len(rows) == 1 and rows[0]["artifact_id"] == aid and rows[0]["deleted"] == 1
    assert rpc.state_path(app).read_bytes() == old_state
    assert out.get("ok") is False and out.get("artifact_id") is None
    assert rpc.latest(app)["artifact_id"] is None

    monkeypatch.setattr(rpc, "_semantics_of", orig)
    forced_fresh = rpc.generate(app, force=True)
    assert forced_fresh["ok"] is True and forced_fresh["artifact_id"] != aid
    second = forced_fresh["artifact_id"]
    assert app.db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (second,))["deleted"] == 0
    assert rpc.load_state(app)["artifact"]["artifact_id"] == second

    app.artifacts.remove(second)
    normal_fresh = rpc.generate(app)
    assert normal_fresh["ok"] is True and normal_fresh["artifact_id"] not in (aid, second)
    third = normal_fresh["artifact_id"]
    active = [r for r in artifact_rows(app) if r["deleted"] == 0]
    assert [r["artifact_id"] for r in active] == [third]
    assert rpc.latest(app)["artifact_id"] == third


# ───────────────────────── R2-26：预览建卡与版本登记原子/失败清理 ─────────────────────────
def test_r3_26_preview_version_patch_failure_leaves_only_file_card_and_retry_recovers(app, monkeypatch):
    install_offline_pipeline(monkeypatch)
    original_patch = app.presentations.patch
    failures = {"n": 0}

    def fail_preview_patch(pid, *args, **kwargs):
        row = app.db.one("SELECT kind FROM presentations WHERE presentation_id=?", (pid,))
        if row and row["kind"] == "html_widget":
            failures["n"] += 1
            raise sqlite3.OperationalError("database is locked")
        return original_patch(pid, *args, **kwargs)

    monkeypatch.setattr(app.presentations, "patch", fail_preview_patch)
    out = rpc.generate(app)
    assert failures["n"] == 1
    assert out["ok"] is True and out["artifact_id"] and out["presentation_id"]
    assert out["preview"] is None
    assert app.db.all("SELECT * FROM presentations WHERE kind='html_widget'") == []
    cards = app.db.all("SELECT * FROM presentations ORDER BY rowid")
    assert len(cards) == 1 and cards[0]["kind"] == "file"
    assert cards[0]["presentation_id"] == out["presentation_id"]
    assert rpc.load_state(app)["artifact"]["presentation_id"] == out["presentation_id"]
    assert rpc.latest(app)["preview"] is None

    monkeypatch.setattr(app.presentations, "patch", original_patch)
    again = rpc.generate(app)
    assert again["ok"] is True and again["artifact_id"] == out["artifact_id"]
    previews = app.db.all("SELECT * FROM presentations WHERE kind='html_widget' ORDER BY rowid")
    assert len(previews) == 1
    preview = again["preview"]
    assert preview and preview["presentation_id"] == previews[0]["presentation_id"]
    data = json.loads(previews[0]["data"])
    assert data["artifact_id"] == out["artifact_id"]
    assert data["artifact_sha256"] == file_sha256(app.ws.path(app.artifacts._live(out["artifact_id"])["path"]))
    assert isinstance(data.get("artifact_version"), int) and data["artifact_version"] >= 1
    assert rpc.latest(app)["preview"]["presentation_id"] == preview["presentation_id"]


# ───────────────────────── R2-27：可见版本、get、事件与分享 stale 绑定 ─────────────────────────
async def test_r3_27_get_version_event_and_annual_share_binding(app, monkeypatch):
    install_offline_pipeline(monkeypatch)
    configure_public(app)
    events = observe_artifacts(app)
    first = rpc.generate(app)
    aid = first["artifact_id"]
    client = make_rpc(app)
    path = app.ws.path(app.artifacts._live(aid)["path"])
    sha_a = file_sha256(path)
    old_pid = first["preview"]["presentation_id"]

    got_a = await client.call("artifacts.get", {"artifact_id": aid})
    assert got_a["sha256"] == sha_a
    assert got_a["version"] == app.presentations.get(old_pid)["data"]["artifact_version"] == 1

    # 缺版本参数、错误哈希都必须 stale，且不得签出 token。
    missing = await client.call("artifacts.share", {"artifact_id": aid, "link": True})
    assert missing["ok"] is False and missing["error"] == "stale" and missing["stale"] is True
    assert missing["available"] is False and missing["copyable"] is False and missing["visitor_url"] is None
    assert all(k not in missing for k in ("share_url", "annual_view_url", "url", "path", "share_path"))
    wrong = await client.call("artifacts.share", {"artifact_id": aid, "link": True, "expected_sha256": "0" * 64})
    assert wrong["error"] == "stale" and app.artifacts._share_tokens() == {}

    app.cfg.language = "en"
    second = rpc.generate(app)
    assert second["ok"] is True and second["artifact_id"] == aid
    sha_b = file_sha256(path)
    new_pid = second["preview"]["presentation_id"]
    assert sha_b != sha_a and new_pid != old_pid
    got_b = await client.call("artifacts.get", {"artifact_id": aid})
    assert got_b["sha256"] == sha_b and got_b["version"] == 2
    updates = [p for n, p in events if n == "artifacts.updated"
               and p.get("artifact_id") == aid and p.get("change") == "updated"]
    assert updates, "年报更新必须广播 artifacts.updated"
    assert updates[-1]["sha256"] == sha_b and updates[-1]["version"] == 2

    # 旧卡、旧哈希、混合新旧、缺省；已有 token 时也不能把当前链接交给旧请求。
    for params in (
        {"artifact_id": aid, "link": True, "presentation_id": old_pid, "expected_sha256": sha_a},
        {"artifact_id": aid, "link": True, "expected_sha256": sha_a},
        {"artifact_id": aid, "link": True, "presentation_id": new_pid, "expected_sha256": sha_a},
        {"artifact_id": aid, "link": True, "presentation_id": old_pid, "expected_sha256": sha_b},
        {"artifact_id": aid, "link": True},
    ):
        stale = await client.call("artifacts.share", params)
        assert stale["ok"] is False and stale["error"] == "stale" and stale["stale"] is True
        assert stale["available"] is False and stale["copyable"] is False and stale["visitor_url"] is None
        assert all(k not in stale for k in ("share_url", "annual_view_url", "url", "path", "share_path"))
    assert app.artifacts._share_tokens() == {}

    good = await client.call("artifacts.share", {
        "artifact_id": aid, "link": True, "presentation_id": new_pid, "expected_sha256": sha_b,
    })
    assert good["ok"] is True and good["shared"] is True and good["share_url"]
    token = good["share_path"].rsplit("/", 1)[1]
    assert app.artifacts.shared_annual_html(token) == path.read_bytes()
    before = dict(app.artifacts._share_tokens())
    stale_again = await client.call("artifacts.share", {"artifact_id": aid, "link": True})
    assert stale_again["error"] == "stale" and app.artifacts._share_tokens() == before

    # 普通产物/旧调用不带版本绑定仍可正常分享。
    plain = app.artifacts.create("普通文档", "# 普通文档\n正文", "markdown")["artifact_id"]
    ordinary = await client.call("artifacts.share", {"artifact_id": plain, "link": True})
    assert ordinary["ok"] is True and ordinary["shared"] is True and ordinary["share_url"]
    ordinary_card = app.presentations.create("html_widget", {
        "artifact_id": plain, "title": "普通网页卡", "html": "<p>普通内容</p>",
    }, None)
    compatible = await client.call("artifacts.share", {
        "artifact_id": plain, "link": True, "presentation_id": ordinary_card["presentation_id"],
    })
    assert compatible["ok"] is True and compatible["shared"] is True


# ───────────────────────── R2-28：unshare / 更新事件都让已打开面板有失效依据 ─────────────────────────
async def test_r3_28_unshare_and_update_events_invalidate_open_share_panel(app, monkeypatch):
    install_offline_pipeline(monkeypatch)
    configure_public(app)
    events = observe_artifacts(app)
    first = rpc.generate(app)
    aid = first["artifact_id"]
    pid_a = first["preview"]["presentation_id"]
    path = app.ws.path(app.artifacts._live(aid)["path"])
    sha_a = file_sha256(path)
    client = make_rpc(app)
    made = await client.call("artifacts.share", {
        "artifact_id": aid, "link": True, "presentation_id": pid_a, "expected_sha256": sha_a,
    })
    assert made["ok"] is True
    tok = made["share_path"].rsplit("/", 1)[1]

    events.clear()
    stopped = await client.call("artifacts.unshare", {"artifact_id": aid})
    assert stopped["revoked"] is True and stopped["shared"] is False
    assert app.artifacts.shared_annual_html(tok) is None and app.artifacts._share_tokens() == {}
    unshared = [p for n, p in events if n == "artifacts.updated"
                and p.get("artifact_id") == aid and p.get("change") == "unshared"]
    assert unshared, "停止分享必须广播 artifacts.updated{change:'unshared'}"

    made_again = await client.call("artifacts.share", {
        "artifact_id": aid, "link": True, "presentation_id": pid_a, "expected_sha256": sha_a,
    })
    assert made_again["ok"] is True
    events.clear()
    app.cfg.language = "en"
    second = rpc.generate(app)
    assert second["ok"] is True
    sha_b = file_sha256(path)
    updated = [p for n, p in events if n == "artifacts.updated"
               and p.get("artifact_id") == aid and p.get("change") == "updated"]
    assert updated and updated[-1]["sha256"] == sha_b and updated[-1]["version"] == 2

    # 面板仍绑定 A 时，重做后每次复核都 stale；刷新到 B 才能拿当前链接。
    old_view = await client.call("artifacts.share", {
        "artifact_id": aid, "link": True, "presentation_id": pid_a, "expected_sha256": sha_a,
    })
    assert old_view["error"] == "stale" and old_view["visitor_url"] is None
    pid_b = second["preview"]["presentation_id"]
    new_view = await client.call("artifacts.share", {
        "artifact_id": aid, "link": True, "presentation_id": pid_b, "expected_sha256": sha_b,
    })
    assert new_view["ok"] is True and new_view["share_url"]


# ───────────────────────── R2-33：发布/预览/分享/账单的跨接口契约对齐 ─────────────────────────
async def test_r3_33_publish_preview_get_event_and_share_contract_alignment(app, monkeypatch):
    install_offline_pipeline(monkeypatch)
    configure_public(app)
    events = observe_artifacts(app)
    first = rpc.generate(app)
    aid = first["artifact_id"]
    pid_a = first["preview"]["presentation_id"]
    path = app.ws.path(app.artifacts._live(aid)["path"])
    sha_a = file_sha256(path)
    card_a = app.presentations.get(pid_a)["data"]
    client = make_rpc(app)
    got_a = await client.call("artifacts.get", {"artifact_id": aid})
    assert got_a["sha256"] == card_a["artifact_sha256"] == sha_a
    assert got_a["version"] == card_a["artifact_version"] == 1
    row_a = app.artifacts._live(aid)
    meta_a = app.artifacts._meta(row_a)
    assert meta_a["report_sha256"] == sha_a and meta_a["report_version"] == 1

    app.cfg.language = "en"
    second = rpc.generate(app)
    sha_b = file_sha256(path)
    pid_b = second["preview"]["presentation_id"]
    card_b = app.presentations.get(pid_b)["data"]
    got_b = await client.call("artifacts.get", {"artifact_id": aid})
    row_b = app.artifacts._live(aid)
    meta_b = app.artifacts._meta(row_b)
    assert got_b["sha256"] == card_b["artifact_sha256"] == meta_b["report_sha256"] == row_b["sha256"] == sha_b
    assert got_b["version"] == card_b["artifact_version"] == meta_b["report_version"] == 2
    update = next(p for n, p in reversed(events) if n == "artifacts.updated"
                  and p.get("artifact_id") == aid and p.get("change") == "updated")
    assert update["sha256"] == sha_b and update["version"] == 2
    stale = await client.call("artifacts.share", {"artifact_id": aid, "link": True, "presentation_id": pid_a,
                                                  "expected_sha256": sha_a})
    assert stale["ok"] is False and stale["error"] == "stale" and stale["code"] == "stale"
    assert stale["stale"] is True and stale["conflict"] is True and stale["available"] is False
    assert stale["copyable"] is False and stale["visitor_url"] is None
    assert stale["expected_sha256"] == sha_a and stale["artifact_sha256"] == sha_b
    assert all(k not in stale for k in ("share_url", "annual_view_url", "url", "path", "share_path"))
    good = await client.call("artifacts.share", {"artifact_id": aid, "link": True, "presentation_id": pid_b,
                                                  "expected_sha256": sha_b})
    assert good["ok"] is True and good["visitor_url"] == good["share_url"]

    # 账单摘要与最新报告返回同源：billing 块、digest、顶层完整值都来自同一份结构化事实。
    structured = first["billing"]
    assert structured["schema"] == billing.VIEW_SCHEMA
    assert first["census_digest"]["tokens_total"] == first["tokens_total"] == structured["total"]["value"]
    assert first["cost_usd"] == structured["cost"]["amount"]
