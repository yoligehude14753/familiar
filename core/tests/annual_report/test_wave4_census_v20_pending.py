"""W4-T2: CENSUS_VERSION 24 与旧口径待交付记录无损保留。"""
from __future__ import annotations

import json
import time

import pytest
from pam.annual_report import census as census_mod
from pam.annual_report import rpc, runner
from pam.works.artifacts import file_sha256

HTML = "<!doctype html><html lang='zh'><body><h1>合成年报</h1></body></html>"
PENDING_PREFIX = "annual_report.pending:"
ACCEPTED_PREFIX = "annual_report.accepted:"


def _census(app, *, year: int, version: int | None = None) -> dict:
    ctx = rpc._familiar_ctx(app)
    census = {
        "schema": "pam.annual_report.census/1",
        "censused_with": census_mod.CENSUS_VERSION if version is None else version,
        "year": year,
        "timezone": "Asia/Shanghai",
        "language": "zh",
        "generated_at": "2026-12-20T10:00:00+08:00",
        "empty": False,
        "tokens": {"total": 10, "input_ratio": 0.9, "output_ratio": 0.1},
        "cost": {"usd": 0.1, "currency": "USD"},
        "sessions": {"human": 1, "spawned": 0, "total": 1},
        "projects": {
            "count": 0, "excluded": 0, "passersby": 0, "unnamed": 0,
            "identity_schema": getattr(census_mod, "PROJECT_IDENTITY_SCHEMA", 1),
            "top": [], "registry_fingerprint": "",
        },
        "activity": {"busiest_day": None, "latest_night": None},
        "prompt_pool": [],
        "scan": {
            "agents": [],
            "source_policy": {**census_mod._source_policy_meta(ctx), "_registry_review": {}},
            "remote_watermark": "rem:n=1,u=100.000,r=1,rev=0",
            "remote_read_failed": False,
        },
    }
    census["scan"]["privacy_fingerprint"] = census_mod.privacy_scope_fingerprint(ctx)
    census["projects"]["registry_fingerprint"] = census_mod.registry_fingerprint(ctx=ctx, cached=census)
    census["scan"]["source_policy"]["_registry_review"] = {
        "targets_fingerprint": census_mod.cwd_targets_fingerprint(ctx=ctx, cached=census),
    }
    return census


def _seed_pending(app, *, version: int):
    year = int(runner.clock.now_local().year)
    sid = app.session_store.new_session("side", title="旧口径待交付")
    art = app.artifacts.create_for_delivery("合成年报", HTML, "html", session_id=None,
                                            delivery_owner="annual_report")
    aid = art["artifact_id"]
    sha = file_sha256(app.ws.path(art["path"]))
    assert sha
    job_id = "arbg_2026_old_019"
    artifact_ref = {
        "artifact_id": aid,
        "presentation_id": "pres_file_old",
        "embed_token": "emb_file_old",
        "preview": {"presentation_id": "pres_preview_old", "embed_token": "emb_preview_old"},
    }
    rpc.save_state(app, {
        "year": year, "timezone": "Asia/Shanghai", "language": "zh",
        "generated_at": "2026-12-20T10:00:00+08:00",
        "remote_watermark": "rem:n=1,u=100.000,r=1,rev=0",
        "artifact": artifact_ref,
        "census": _census(app, year=year, version=version),
        "narrative": {}, "angles": {}, "themes": {}, "labels": [], "meta": {},
    })
    pending = {
        "job_id": job_id, "sid": sid, "year": year, "lang": "zh",
        "started_at": time.time() - 60, "artifact_id": aid, "sha256": sha,
        "presentation_id": "pres_file_old", "preview_presentation_id": "pres_preview_old",
    }
    accepted = {"job_id": job_id, "sid": sid, "year": year, "lang": "zh",
                "started_at": time.time() - 61}
    pending_key = runner._pending_key(job_id, sid)
    accepted_key = f"{ACCEPTED_PREFIX}{job_id}:{sid}"
    app.db.kv_set(pending_key, json.dumps(pending, ensure_ascii=False))
    app.db.kv_set(accepted_key, json.dumps(accepted, ensure_ascii=False))
    return sid, job_id, aid, sha, pending_key, accepted_key


def test_census_version_bumped_and_v19_through_v23_rejected(app):
    assert census_mod.CENSUS_VERSION == 24
    assert census_mod.SCHEMA == "pam.annual_report.census/1"
    assert rpc.STATE_SCHEMA == "pam.annual_report.state/2"
    v19 = {"censused_with": 19, "projects": {"identity_schema": census_mod.PROJECT_IDENTITY_SCHEMA}}
    v20 = {"censused_with": 20, "projects": {"identity_schema": census_mod.PROJECT_IDENTITY_SCHEMA}}
    assert census_mod.census_is_current(v19) is False
    assert census_mod.census_is_current(v20) is False
    assert census_mod.census_is_current({**v20, "censused_with": 21}) is False
    assert census_mod.census_is_current({**v20, "censused_with": 22}) is False
    assert census_mod.census_is_current({**v20, "censused_with": 23}) is False
    assert census_mod.census_is_current({**v20, "censused_with": 24}) is True
    assert census_mod.census_is_current(v19, version=20) is False
    assert census_mod.census_is_current(v20, version=20) is True


@pytest.mark.parametrize("version", [19, 20, 21, 22, 23])
def test_old_pending_is_preserved_with_needs_regeneration_marker(app, version):
    sid, job_id, aid, sha, pending_key, accepted_key = _seed_pending(app, version=version)
    state_before = rpc.state_path(app).read_bytes()
    runner.recover_pending(app)

    # 旧口径待交付：pending + accepted + artifact + state + raw record 全部保留，不自动交付 / 调模型。
    rows = app.db.kv_scan(PENDING_PREFIX)
    assert len(rows) == 1 and rows[0][0] == pending_key
    payload = json.loads(rows[0][1])
    assert payload["needs_regeneration"] is True
    assert payload["reason"] == "census_version"
    assert payload["artifact_id"] == aid and payload["sha256"] == sha
    assert payload["presentation_id"] == "pres_file_old"
    assert payload["preview_presentation_id"] == "pres_preview_old"
    accepted = app.db.kv_scan(ACCEPTED_PREFIX)
    assert len(accepted) == 1 and accepted[0][0] == accepted_key
    assert rpc.state_path(app).read_bytes() == state_before
    row = app.db.one("SELECT deleted, sha256 FROM artifacts WHERE artifact_id=?", (aid,))
    assert row and row["deleted"] == 0 and row["sha256"] == sha
    assert app.db.kv_get(runner._receipt_key(job_id, sid)) is None

    latest = rpc.latest(app)
    assert latest["needs_regeneration"] is True
    assert latest["regeneration_reason"] == "census_version"


def test_old_v19_pending_recovery_is_idempotent(app):
    _sid, _job_id, _aid, _sha, pending_key, accepted_key = _seed_pending(app, version=19)
    runner.recover_pending(app)
    first = app.db.kv_get(pending_key)
    runner.recover_pending(app)
    assert app.db.kv_get(pending_key) == first
    assert app.db.kv_get(accepted_key) is not None


def test_revoked_or_artifact_changed_pending_still_discarded(app):
    sid, job_id, aid, _sha, pending_key, _accepted = _seed_pending(app, version=census_mod.CENSUS_VERSION)
    # 产物内容变了（sha 不再匹配）→ 仍按既有行为丢弃旧待交付，不保留陈旧交付。
    row = app.db.one("SELECT path FROM artifacts WHERE artifact_id=?", (aid,))
    app.ws.write(row["path"], HTML.replace("合成年报", "改版年报"))
    new_sha = file_sha256(app.ws.path(row["path"]))
    assert new_sha
    app.artifacts.sync_generated_update(aid, title="2026 年度总结", language="zh",
                                        year=int(runner.clock.now_local().year), sha256=new_sha)
    runner.recover_pending(app)
    assert app.db.kv_scan(PENDING_PREFIX) == []
    assert app.db.kv_get(runner._receipt_key(job_id, sid)) is None


def test_successful_regeneration_clears_old_marker_after_publish(app):
    _sid, _job_id, _aid, _sha, pending_key, _accepted = _seed_pending(app, version=19)
    runner.recover_pending(app)
    assert app.db.kv_get(pending_key) is not None
    # 成功发布路径会调用 _clear_regeneration_pending；旧标记清掉、旧 receipt 不动。
    rpc._clear_regeneration_pending(app)
    assert app.db.kv_scan(PENDING_PREFIX) == []
    assert rpc.latest(app)["needs_regeneration"] is True  # 磁盘 state 仍是 v19，直到真正重生成替换


def test_regeneration_clears_matching_accepted_and_never_posts_false_interruption(app):
    sid, job_id, _aid, _sha, pending_key, accepted_key = _seed_pending(app, version=19)
    runner.recover_pending(app)
    assert app.db.kv_get(pending_key) is not None and app.db.kv_get(accepted_key) is not None
    state = rpc.load_state(app)
    state["census"] = _census(app, year=int(state["year"]), version=census_mod.CENSUS_VERSION)
    rpc.save_state(app, state)
    rpc._clear_regeneration_pending(app, year=int(state["year"]))
    assert app.db.kv_get(pending_key) is None
    assert app.db.kv_get(accepted_key) is None
    runner.recover_pending(app)
    msgs = app.db.all("SELECT content FROM messages WHERE session_id=?", (sid,))
    assert not any("中断" in (m["content"] or "") or "interrupted" in (m["content"] or "") for m in msgs)


def test_old_accepted_predating_current_state_does_not_post_interruption(app):
    year = int(runner.clock.now_local().year)
    sid = app.session_store.new_session("side", title="旧受理已被取代")
    art = app.artifacts.create_for_delivery("合成年报", HTML, "html", session_id=None,
                                            delivery_owner="annual_report")
    sha = file_sha256(app.ws.path(art["path"]))
    assert sha
    job_id = "arbg_2026_superseded"
    accepted_key = f"{ACCEPTED_PREFIX}{job_id}:{sid}"
    accepted = {"job_id": job_id, "sid": sid, "year": year, "lang": "zh",
                "started_at": 1_700_000_000.0}
    app.db.kv_set(accepted_key, json.dumps(accepted, ensure_ascii=False))
    rpc.save_state(app, {
        "year": year, "timezone": "Asia/Shanghai", "language": "zh",
        "generated_at": "2026-12-26T12:00:00+08:00",
        "artifact": {"artifact_id": art["artifact_id"], "presentation_id": "pres_new",
                     "embed_token": "emb_new", "preview": {"presentation_id": "pres_prev"}},
        "census": _census(app, year=year), "narrative": {}, "angles": {},
        "themes": {}, "labels": [], "meta": {},
    })
    runner.recover_pending(app)
    assert app.db.kv_get(accepted_key) is None
    assert app.db.all("SELECT 1 AS x FROM messages WHERE session_id=?", (sid,)) == []


def test_old_census_pending_is_preserved_even_when_year_or_artifact_changed(app):
    sid, job_id, _aid, _sha, pending_key, accepted_key = _seed_pending(app, version=19)
    state = rpc.load_state(app)
    state["year"] = int(state["year"]) - 1
    state["artifact"] = {**(state.get("artifact") or {}), "artifact_id": "art_changed"}
    rpc.save_state(app, state)
    runner.recover_pending(app)
    raw = app.db.kv_get(pending_key)
    assert raw is not None
    payload = json.loads(raw)
    assert payload["needs_regeneration"] is True and payload["reason"] == "census_version"
    assert app.db.kv_get(accepted_key) is not None
    msgs = app.db.all("SELECT content FROM messages WHERE session_id=?", (sid,))
    assert msgs == []
