# 年报后台交付原子性回归：失败不落库/不发事件，成功按 job_id 幂等且会话间隔离。
# 在 core 下运行 python -m pytest -n0 tests/annual_report/test_delivery_atomic_064.py。
# 使用真实 app 和临时 SQLite，成品和卡片均为测试现场生成。
from __future__ import annotations

import json
import time

import pytest

from pam.annual_report import runner
from pam.annual_report.census import _RequestToken

HTML = "<!doctype html><html lang='zh'><body><h1>合成年报</h1></body></html>"
FORBIDDEN = {"delta.message_start", "delta.message_done", "delta.presentation", "bot_message", "delta.turn_done", "sessions.updated"}


def _messages(app):
    return app.db.all("SELECT message_id, session_id, role, content, meta FROM messages ORDER BY rowid")


def _cards(app):
    return app.db.all("SELECT presentation_id, kind, data, session_id, message_id FROM presentations ORDER BY rowid")


def _event_count(app):
    return app.db.one("SELECT COUNT(*) AS n FROM events")["n"]


def _setup(app, *, archived=False, card="ok", preview=True):
    sid = app.session_store.new_session("side", title="合成会话", archived=1 if archived else 0)
    aid = app.artifacts.create("合成年报", HTML, kind="html")["artifact_id"]
    if card == "missing":
        file_pid, file_tok = "wgt_missing_064", "[[card:wgt_missing_064]]"
    else:
        data = {"artifact_id": "art_other_064" if card == "mismatch" else aid, "title": "合成年报"}
        made = app.presentations.create("file", data, None)
        file_pid, file_tok = made["presentation_id"], made["embed_token"]
    result = {"ok": True, "year": 2026, "language": "zh", "title": "2026 年度总结",
              "artifact_id": aid, "presentation_id": file_pid, "embed_token": file_tok}
    if preview:
        wgt = app.presentations.create("html_widget", {"artifact_id": aid, "html": HTML, "annual_report": True}, None)
        result["preview"] = {"presentation_id": wgt["presentation_id"], "embed_token": wgt["embed_token"]}
    job = runner._ReportJob(
        job_id="arbg_2026_delivery_064", key=("synthetic", 2026, "zh", False, ("", ""), ""),
        year=2026, lang="zh", started_at=time.monotonic(), wall_started_at=time.time(),
        token=_RequestToken(), result=result)
    return sid, job


@pytest.mark.parametrize("failure", ["empty_attach", "raise_after_attach", "receipt"])
def test_delivery_failure_is_atomic_then_retry_and_isolated(app, monkeypatch, failure):
    sid1, job = _setup(app)
    sid2 = app.session_store.new_session("side", title="第二会话")
    receipt_key = runner._receipt_key(job.job_id, sid1)
    seen = []
    app.bus.observe(lambda ev: seen.append(ev["event"]))
    msgs0, cards0, ev0 = _messages(app), _cards(app), _event_count(app)
    original_attach = app.presentations.attach_ids

    with monkeypatch.context() as patch:
        if failure == "empty_attach":
            patch.setattr(app.presentations, "attach_ids", lambda *a, **k: [])
        elif failure == "receipt":
            original_set = app.db.kv_set_tx

            def reject_receipt(c, key, value):
                original_set(c, key, value)
                if key == receipt_key:
                    raise RuntimeError("receipt failed")

            patch.setattr(app.db, "kv_set_tx", reject_receipt)
        else:
            def flaky(*a, **k):
                original_attach(*a, **k)
                raise RuntimeError("attach failed after bind")
            patch.setattr(app.presentations, "attach_ids", flaky)

        with pytest.raises(RuntimeError):
            runner._deliver_to_session(app, sid1, job)
    assert app.db.kv_get(receipt_key) is None
    assert _messages(app) == msgs0
    assert _event_count(app) == ev0
    assert _cards(app) == cards0
    assert not (set(seen) & FORBIDDEN), seen

    seen.clear()
    assert runner._deliver_to_session(app, sid1, job) is True
    m1 = [m for m in _messages(app) if m["session_id"] == sid1]
    assert len(m1) == 1
    assert app.db.kv_get(receipt_key) == m1[0]["message_id"]
    assert seen.count("bot_message") == seen.count("delta.presentation") == 1
    assert json.loads(m1[0]["meta"])["annual_report_job_id"] == job.job_id
    c1 = [c for c in _cards(app) if c["session_id"] == sid1]
    assert len(c1) == 1 and c1[0]["kind"] == "html_widget"
    assert c1[0]["message_id"] == m1[0]["message_id"]
    first_card = (c1[0]["presentation_id"], sid1, m1[0]["message_id"])

    snap = (_messages(app), _cards(app), _event_count(app))
    job.delivered_sessions.clear()
    assert runner._deliver_to_session(app, sid1, job) is True
    assert seen.count("bot_message") == seen.count("delta.presentation") == 1
    assert (_messages(app), _cards(app), _event_count(app)) == snap

    assert runner._deliver_to_session(app, sid2, job) is True
    m2 = [m for m in _messages(app) if m["session_id"] == sid2]
    c2 = [c for c in _cards(app) if c["session_id"] == sid2]
    assert len(m2) == 1 and len(c2) == 1 and c2[0]["message_id"] == m2[0]["message_id"]
    assert len([m for m in _messages(app) if m["session_id"] == sid1]) == 1
    row = app.db.one("SELECT session_id, message_id FROM presentations WHERE presentation_id=?", (first_card[0],))
    assert (row["session_id"], row["message_id"]) == (first_card[1], first_card[2])

    # 即使已有回执误指向另一会话，也不能据此认定已送达或盲发第二份。
    app.db.kv_set(receipt_key, m2[0]["message_id"])
    snap = (_messages(app), _cards(app), _event_count(app))
    with pytest.raises(RuntimeError, match="回执"):
        runner._deliver_to_session(app, sid1, job)
    assert (_messages(app), _cards(app), _event_count(app)) == snap


def test_delivery_archived_session_is_noop(app):
    sid, job = _setup(app, archived=True)
    seen = []
    app.bus.observe(lambda ev: seen.append(ev["event"]))
    snap = (_messages(app), _cards(app), _event_count(app))
    assert runner._deliver_to_session(app, sid, job) is False
    assert (_messages(app), _cards(app), _event_count(app)) == snap
    assert [m for m in _messages(app) if m["session_id"] == sid] == []
    assert not (set(seen) & FORBIDDEN), seen


@pytest.mark.parametrize("card", ["missing", "mismatch"])
def test_delivery_rejects_missing_or_mismatched_file_card(app, card):
    sid, job = _setup(app, card=card, preview=False)
    seen = []
    app.bus.observe(lambda ev: seen.append(ev["event"]))
    snap = (_messages(app), _cards(app), _event_count(app))
    with pytest.raises(RuntimeError):
        runner._deliver_to_session(app, sid, job)
    assert (_messages(app), _cards(app), _event_count(app)) == snap
    assert [m for m in _messages(app) if m["session_id"] == sid] == []
    assert not (set(seen) & FORBIDDEN), seen
