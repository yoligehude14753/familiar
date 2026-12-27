"""Synthetic history-shape probe for Familiar 0.6.4.

Uses only a temporary production-schema DB and the real recent-read branch of
``history_loop.session_text``.  The 270,406 metadata rows mirror the offline
backup shape (251,972 pending, 147,992 agent.transcript observations); only the
three committed hit-session slices and the paused writer's uncommitted slice
materialize bodies, so the test never creates gigabyte-scale body data or reads
a live database.
"""
from __future__ import annotations

import json
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pam.agent_ingest import source_id
from pam.mem import history_loop
from pam.store.db import READ_POOL

TOTAL_OBSERVATIONS = 270_406
PENDING_OBSERVATIONS = 251_972
TRANSCRIPT_OBSERVATIONS = 147_992
NON_TRANSCRIPTS = TOTAL_OBSERVATIONS - TRANSCRIPT_OBSERVATIONS
SUMMARIZED = TOTAL_OBSERVATIONS - PENDING_OBSERVATIONS
TRANSCRIPT_SUMMARIZED = 12_000
OTHER_SUMMARIZED = SUMMARIZED - TRANSCRIPT_SUMMARIZED

BODY_P50 = 24_070
BODY_P95 = 40_875
BODY_P99 = 47_747
BODY_MAX = 78_041

BATCH_SIZE = 5_000
SPACE_LIMIT = 500 * 1024 * 1024
POLLUTION_ROWS = 40
HIT_SLICE_COUNT = 3
BULK_TRANSCRIPTS = TRANSCRIPT_OBSERVATIONS - HIT_SLICE_COUNT - POLLUTION_ROWS

HIT_DEVICE = "mac1"
HIT_OTHER_DEVICE = "mac2"
HIT_AGENT = "claude"
HIT_SID = "synth-hit-064"
HIT_CWD = "/synthetic/history_064/project"
HIT_PATH = "node:mac1:/synthetic/history_064/project/session.jsonl"
HIT_REF = "file:///synthetic/history_064/project/session.jsonl"
HIT_TS = 1_700_000_000.0
HIT_HEADER = "SyntheticAgent /synthetic/history_064/project session synth-hit-064"
HIT_IDS = tuple(f"hit-064-{i}" for i in range(HIT_SLICE_COUNT))
HIT_SIZES = (BODY_P50, BODY_P95, BODY_P99)
HIT_MARKERS = tuple(f"SYNTHETIC_HIT_SLICE_{i}" for i in range(HIT_SLICE_COUNT))
UNCOMMITTED_ID = "hit-064-uncommitted"

HANDSHAKE_TIMEOUT_S = 5.0
WRITER_HOLD_S = 10.0
READ_TIMEOUT_S = 8.0
READ_CHARS = 200_000


def _session_entities(device: str) -> str:
    return json.dumps(
        [{"type": "privacy_session", "value": HIT_SID, "agent": HIT_AGENT, "sid": HIT_SID,
          "cwd": HIT_CWD, "device_id": device, "session_file": HIT_REF, "files": []}],
        ensure_ascii=True, separators=(",", ":"),
    )


def _make_body(total_bytes: int, marker: str) -> str:
    prefix = f"[synthetic] {marker} "
    filler = total_bytes - len(HIT_HEADER) - 2 - len(prefix)
    assert filler >= 0
    body = f"{HIT_HEADER}\n\n{prefix}" + ("S" * filler)
    assert len(body.encode("utf-8")) == total_bytes
    return body


def _hit_bodies() -> list[tuple[str, str]]:
    return [(obs_id, _make_body(size, marker)) for obs_id, size, marker in zip(HIT_IDS, HIT_SIZES, HIT_MARKERS)]


def _observation_rows():
    hit_source = source_id(f"agent:{HIT_AGENT}")
    hit_entities = _session_entities(HIT_DEVICE)
    other_entities = _session_entities(HIT_OTHER_DEVICE)

    # 3 committed hit-session slices on the local expected device.
    for i, obs_id in enumerate(HIT_IDS):
        ts = HIT_TS + i
        yield (obs_id, hit_source, "agent.transcript", ts, hit_entities,
               f"{HIT_REF}#seg{i}.0", HIT_DEVICE, f"ch-hit-{i}", ts, None, None)

    # Newer same-ref/same-sid metadata from another device: must never be chosen
    # or fed into body fetches, and is metadata-only (no body materialized).
    for i in range(POLLUTION_ROWS):
        ts = HIT_TS + 1_000 + i
        yield (f"wrong-device-{i}", hit_source, "agent.transcript", ts, other_entities,
               f"{HIT_REF}#wrong{i:03d}.0", HIT_OTHER_DEVICE, f"ch-wrong-{i}", ts, None, None)

    transcript_sources = (hit_source, "agent.codex", "agent.cursor")
    for j in range(BULK_TRANSCRIPTS):
        src = transcript_sources[j % len(transcript_sources)]
        ts = HIT_TS - 10 - j
        summarized = 1_000_000.0 if j < TRANSCRIPT_SUMMARIZED else None
        yield (f"tr-{j}", src, "agent.transcript", ts, "[]",
               f"file:///synthetic/history_064/bulk/{src.replace('.', '_')}/{j}.jsonl#seg0.0",
               None, f"ch-tr-{j}", ts, None, summarized)

    shapes = (
        ("browser.chrome", "browser.visit"),
        ("android.sms", "android.sms"),
        ("ios.health", "ios.health"),
        ("desktop.files", "file"),
        ("agent.codex", "agent.intent"),
        ("agent.claude_code", "agent.project"),
    )
    for j in range(NON_TRANSCRIPTS):
        src, kind = shapes[j % len(shapes)]
        ts = HIT_TS - 1_000_000 - j
        summarized = 900_000.0 if j < OTHER_SUMMARIZED else None
        raw_ref = f"https://example.invalid/history_064/{j}" if j % 5 == 0 else None
        yield (f"nt-{j}", src, kind, ts, "[]", raw_ref, None, f"ch-nt-{j}", ts, None, summarized)


def _seed_observations(db) -> dict:
    insert_sql = (
        "INSERT INTO observations(id,source,kind,observed_at,entities,raw_ref,device_id,"
        "content_hash,created_at,ttl_until,summarized_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)"
    )
    batches = max_batch = rows = 0
    with db.write() as conn:
        batch: list[tuple] = []
        for row in _observation_rows():
            batch.append(row)
            if len(batch) == BATCH_SIZE:
                conn.executemany(insert_sql, batch)
                batches += 1
                max_batch = max(max_batch, len(batch))
                rows += len(batch)
                batch = []
        if batch:
            conn.executemany(insert_sql, batch)
            batches += 1
            max_batch = max(max_batch, len(batch))
            rows += len(batch)
        conn.executemany("INSERT INTO observation_bodies(obs_id,text) VALUES(?,?)", _hit_bodies())
        state = json.dumps({"sid": HIT_SID, "cwd": HIT_CWD, "title": "Synthetic recent read 064",
                            "turns": 2, "last_ts": HIT_TS + HIT_SLICE_COUNT - 1, "files": []})
        conn.execute(
            "INSERT INTO agent_ingest_files(path,source_id,agent,size,mtime,offset,state,closed,observations,seen_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (HIT_PATH, HIT_AGENT, HIT_AGENT, 0, HIT_TS + HIT_SLICE_COUNT - 1, 0, state, 1, HIT_SLICE_COUNT,
             HIT_TS, HIT_TS + HIT_SLICE_COUNT - 1),
        )
    return {"batches": batches, "max_batch": max_batch, "rows": rows}


def _planned_body_sizes() -> list[int]:
    # Nondecreasing synthetic length plan whose nearest-rank and linear-interpolated
    # percentiles all match the offline backup shape exactly.  Lengths are planned
    # in memory only; other observations get no observation_bodies rows.
    sizes = ([BODY_P50] * 73_997 + [BODY_P95] * 66_596
             + [BODY_P99] * 7_398 + [BODY_MAX])
    assert len(sizes) == TRANSCRIPT_OBSERVATIONS
    return sizes


def _nearest_rank(values: list[int], q: float) -> int:
    return values[max(1, math.ceil(q * len(values))) - 1]


def _linear_rank(values: list[int], q: float) -> float:
    pos = q * (len(values) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return values[lo]
    return values[lo] + (values[hi] - values[lo]) * (pos - lo)


def _db_footprint_bytes(path: Path) -> int:
    return sum(Path(str(path) + suffix).stat().st_size for suffix in ("", "-wal", "-shm")
               if Path(str(path) + suffix).exists())


def test_history_shape_recent_read_during_paused_writer(app, monkeypatch, capsys):
    db = app.db
    assert db.one("PRAGMA journal_mode")["journal_mode"] == "wal"
    assert 0 < OTHER_SUMMARIZED < NON_TRANSCRIPTS
    assert BULK_TRANSCRIPTS > 0

    started = time.perf_counter()
    seed_stats = _seed_observations(db)
    seed_s = time.perf_counter() - started
    assert seed_stats["rows"] == TOTAL_OBSERVATIONS
    assert seed_stats["max_batch"] <= BATCH_SIZE
    assert seed_stats["batches"] == math.ceil(TOTAL_OBSERVATIONS / BATCH_SIZE)

    counts = {
        "total": db.one("SELECT COUNT(*) AS n FROM observations")["n"],
        "pending": db.one("SELECT COUNT(*) AS n FROM observations WHERE summarized_at IS NULL")["n"],
        "transcript": db.one("SELECT COUNT(*) AS n FROM observations WHERE kind='agent.transcript'")["n"],
        "bodies": db.one("SELECT COUNT(*) AS n FROM observation_bodies")["n"],
        "body_bytes": db.one("SELECT COALESCE(SUM(length(CAST(text AS BLOB))), 0) AS n FROM observation_bodies")["n"],
    }
    assert counts["total"] == TOTAL_OBSERVATIONS
    assert counts["pending"] == PENDING_OBSERVATIONS
    assert counts["transcript"] == TRANSCRIPT_OBSERVATIONS
    assert counts["bodies"] == HIT_SLICE_COUNT
    assert counts["body_bytes"] == sum(HIT_SIZES)

    planned = _planned_body_sizes()
    assert _nearest_rank(planned, 0.50) == _linear_rank(planned, 0.50) == BODY_P50
    assert _nearest_rank(planned, 0.95) == _linear_rank(planned, 0.95) == BODY_P95
    assert _nearest_rank(planned, 0.99) == _linear_rank(planned, 0.99) == BODY_P99
    assert max(planned) == BODY_MAX

    footprint = _db_footprint_bytes(db.path)
    assert footprint <= SPACE_LIMIT

    sessions = history_loop.sessions(app, project=(HIT_DEVICE, HIT_CWD))
    assert len(sessions) == 1
    session = sessions[0]
    assert (session["agent"], session["sid"], session["device"], session["ref"]) == (
        HIT_AGENT, HIT_SID, HIT_DEVICE, HIT_REF)

    ready, release = threading.Event(), threading.Event()
    writer_state: dict[str, object] = {}
    edit_body = f"{HIT_HEADER}\n\nUNCOMMITTED_EDIT_SLICE_1"
    new_body = _make_body(BODY_MAX, "UNCOMMITTED_NEW_SLICE")
    new_entities = _session_entities(HIT_DEVICE)
    hit_source = source_id(f"agent:{HIT_AGENT}")

    def writer():
        try:
            with db.write() as conn:
                conn.execute("UPDATE observation_bodies SET text=? WHERE obs_id=?", (edit_body, HIT_IDS[1]))
                conn.execute("DELETE FROM observation_bodies WHERE obs_id=?", (HIT_IDS[0],))
                conn.execute("DELETE FROM observations WHERE id=?", (HIT_IDS[0],))
                new_ts = HIT_TS + 100
                conn.execute(
                    "INSERT INTO observations(id,source,kind,observed_at,entities,raw_ref,device_id,"
                    "content_hash,created_at,ttl_until,summarized_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (UNCOMMITTED_ID, hit_source, "agent.transcript", new_ts, new_entities,
                     f"{HIT_REF}#uncommitted.0", HIT_DEVICE, "ch-hit-uncommitted", new_ts, None, None),
                )
                conn.execute("INSERT INTO observation_bodies(obs_id,text) VALUES(?,?)", (UNCOMMITTED_ID, new_body))
                ready.set()
                if not release.wait(WRITER_HOLD_S):
                    raise RuntimeError("paused writer watchdog fired")
            writer_state["committed"] = True
            return True
        except BaseException as exc:  # surfaced to the main test thread
            writer_state["error"] = exc
            ready.set()
            raise

    calls: list[tuple[str, str, tuple]] = []
    real_all, real_one = db.all, db.one

    def spy_all(sql, args=()):
        calls.append(("all", sql, tuple(args)))
        return real_all(sql, args)

    def spy_one(sql, args=()):
        calls.append(("one", sql, tuple(args)))
        return real_one(sql, args)

    monkeypatch.setattr(db, "all", spy_all)
    monkeypatch.setattr(db, "one", spy_one)

    with ThreadPoolExecutor(2) as pool:
        writer_future = pool.submit(writer)
        try:
            assert ready.wait(HANDSHAKE_TIMEOUT_S), "writer did not reach paused transaction"
            assert not writer_future.done(), "writer transaction was not held open"
            read_started = time.perf_counter()
            read_future = pool.submit(history_loop.session_text, app, session, READ_CHARS)
            text = read_future.result(timeout=READ_TIMEOUT_S)
            read_s = time.perf_counter() - read_started
            assert not writer_future.done(), "writer committed before hot read completed"
        finally:
            release.set()
        assert writer_future.result(timeout=HANDSHAKE_TIMEOUT_S) is True

    expected = "\n\n".join(body.split("\n\n", 1)[-1] for _obs_id, body in _hit_bodies())
    assert text == expected
    assert [marker for marker in HIT_MARKERS if marker in text] == list(HIT_MARKERS)
    assert "UNCOMMITTED" not in text
    assert "WRONG_DEVICE" not in text

    scan_calls = [call for call in calls if call[0] == "all" and "FROM observations o" in call[1]]
    assert scan_calls and all("JOIN observation_bodies" not in sql for _kind, sql, _args in scan_calls)
    body_calls = [call for call in calls if call[0] == "all" and "FROM observation_bodies WHERE obs_id IN" in call[1]]
    assert len(body_calls) == 1
    assert set(body_calls[0][2]) == set(HIT_IDS)

    # The writer did commit its changes only after the hot read finished.
    assert db.one("SELECT COUNT(*) AS n FROM observations WHERE id=?", (HIT_IDS[0],))["n"] == 0
    assert "UNCOMMITTED_EDIT_SLICE_1" in db.one("SELECT text FROM observation_bodies WHERE obs_id=?", (HIT_IDS[1],))["text"]
    assert db.one("SELECT COUNT(*) AS n FROM observations WHERE id=?", (UNCOMMITTED_ID,))["n"] == 1
    assert writer_state == {"committed": True}
    assert db._readers.qsize() == READ_POOL
    assert _db_footprint_bytes(db.path) <= SPACE_LIMIT

    with capsys.disabled():
        print(
            "[history_shape_064] "
            f"observations total={counts['total']} pending={counts['pending']} "
            f"transcript={counts['transcript']} bodies={counts['bodies']} body_bytes={counts['body_bytes']} "
            f"planned_p50={_nearest_rank(planned, 0.50)} planned_p95={_nearest_rank(planned, 0.95)} "
            f"planned_p99={_nearest_rank(planned, 0.99)} planned_max={max(planned)} "
            f"batches={seed_stats['batches']} max_batch={seed_stats['max_batch']} "
            f"db_mb={footprint / (1024 * 1024):.1f} limit_mb={SPACE_LIMIT // (1024 * 1024)} "
            f"seed_s={seed_s:.2f} read_s={read_s:.3f}",
            flush=True,
        )
