# 单会话 Participant 存储回归：邀请哈希 / 一次性兑换 / 凭据哈希 / 会话与 Core 隔离 / 撤销 / 并发 / 回滚。
# 全部使用 tmp_path 下的独立合成 SQLite（pam.store.db.DB），不接触真实用户数据。
from __future__ import annotations

import hashlib
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from pam.store.db import DB
from pam.team import participant
from pam.team.participant import (
    create_invite,
    ensure_schema,
    list_invites,
    list_participants,
    redeem,
    resolve,
    revoke_invite,
    revoke_invite_and_participant,
    revoke_participant,
)


@pytest.fixture
def db(tmp_path):
    d = DB(tmp_path / "participant.db")
    ensure_schema(d)
    yield d
    d.close()


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _all_rows_text(db: DB) -> str:
    tables = [r["name"] for r in db.all(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    chunks: list[str] = []
    for table in tables:
        for row in db.all(f'SELECT * FROM "{table}"'):
            chunks.append(repr(dict(row)))
    return "\n".join(chunks)


def _raw_files_text(db: DB) -> str:
    chunks: list[str] = []
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(db.path) + suffix)
        if path.exists():
            chunks.append(path.read_bytes().decode("latin-1"))
    return "\n".join(chunks)


def test_create_invite_defaults_and_raw_token_never_stored(db):
    now = 1_000.0
    out = create_invite(db, "sess-a", "core-a", created_by="owner-1", now=now)
    assert set(out) == {"invite_id", "token", "session_id", "owner_core", "expires_at"}
    token = out["token"]
    assert isinstance(token, str) and len(token) >= 32
    assert out["session_id"] == "sess-a" and out["owner_core"] == "core-a"
    assert out["expires_at"] == now + 1800
    row = db.one("SELECT * FROM participant_invites WHERE invite_id=?", (out["invite_id"],))
    assert row is not None
    assert row["token_sha"] == _sha(token)
    assert row["session_id"] == "sess-a" and row["owner_core"] == "core-a"
    assert row["created_by"] == "owner-1"
    assert row["expires_at"] == now + 1800
    assert token not in _all_rows_text(db)
    assert token not in _raw_files_text(db)

    # ensure_schema 可重复调用，不清已有数据。
    ensure_schema(db)
    assert db.one("SELECT COUNT(*) AS n FROM participant_invites")["n"] == 1


def test_redeem_one_time_and_resolve_updates_last_seen(db):
    invite = create_invite(db, "sess-a", "core-a", created_by="owner-1", now=2_000.0)
    got = redeem(db, invite["token"], "  Guest One  ", owner_core="core-a", now=2_010.0)
    assert set(got) == {"participant_id", "session_id", "owner_core", "display_name", "credential", "created_at"}
    assert got["session_id"] == "sess-a" and got["owner_core"] == "core-a"
    assert got["display_name"] == "Guest One" and got["created_at"] == 2_010.0
    credential = got["credential"]
    assert isinstance(credential, str) and len(credential) >= 32
    invite_row = db.one("SELECT * FROM participant_invites WHERE invite_id=?", (invite["invite_id"],))
    assert invite_row["used_at"] == 2_010.0
    prow = db.one("SELECT * FROM participants WHERE participant_id=?", (got["participant_id"],))
    assert prow["credential_sha"] == _sha(credential)
    assert prow["status"] == "active" and prow["last_seen_at"] is None
    assert credential not in _all_rows_text(db)
    assert credential not in _raw_files_text(db)

    with pytest.raises(ValueError):
        redeem(db, invite["token"], "Second", owner_core="core-a", now=2_011.0)
    assert db.one("SELECT COUNT(*) AS n FROM participants")["n"] == 1

    first = resolve(db, credential, owner_core="core-a", now=2_020.0)
    assert first is not None and first["participant_id"] == got["participant_id"]
    assert first["status"] == "active" and first["last_seen_at"] == 2_020.0
    assert "credential" not in first and "credential_sha" not in first

    # 错误 Core 不得更新 last_seen。
    assert resolve(db, credential, owner_core="core-b", now=2_030.0) is None
    prow = db.one("SELECT last_seen_at FROM participants WHERE participant_id=?", (got["participant_id"],))
    assert prow["last_seen_at"] == 2_020.0
    second = resolve(db, credential, owner_core="core-a", now=2_040.0)
    assert second is not None and second["last_seen_at"] == 2_040.0
    listed = list_participants(db, "sess-a", "core-a")
    assert len(listed) == 1 and listed[0]["participant_id"] == got["participant_id"]
    assert listed[0]["last_seen_at"] == 2_040.0
    assert "credential" not in listed[0] and "credential_sha" not in listed[0]


def test_expired_revoked_wrong_core_invite_rejected_without_consuming(db):
    # 过期（now >= expires_at）拒绝；行不被标成已用。
    exp = create_invite(db, "sess-a", "core-a", ttl_s=60, now=1_000.0)
    with pytest.raises(ValueError):
        redeem(db, exp["token"], "Late", owner_core="core-a", now=1_060.0)
    row = db.one("SELECT used_at, revoked_at FROM participant_invites WHERE invite_id=?", (exp["invite_id"],))
    assert row["used_at"] is None and row["revoked_at"] is None
    assert resolve(db, "nope", owner_core="core-a") is None

    # 错误 Core 拒绝，不消耗邀请；正确 Core 仍可兑换。
    inv = create_invite(db, "sess-a", "core-a", now=2_000.0)
    with pytest.raises(ValueError):
        redeem(db, inv["token"], "Wrong Core", owner_core="core-b", now=2_010.0)
    row = db.one("SELECT used_at FROM participant_invites WHERE invite_id=?", (inv["invite_id"],))
    assert row["used_at"] is None
    ok = redeem(db, inv["token"], "Right Core", owner_core="core-a", now=2_011.0)
    assert ok["display_name"] == "Right Core"

    # 错误 session / Core 撤销返回 False；正确撤销后不能再兑换。
    inv2 = create_invite(db, "sess-a", "core-a", now=3_000.0)
    assert revoke_invite(db, inv2["invite_id"], "sess-b", "core-a", now=3_001.0) is False
    assert revoke_invite(db, inv2["invite_id"], "sess-a", "core-b", now=3_002.0) is False
    assert revoke_invite(db, inv2["invite_id"], "sess-a", "core-a", now=3_003.0) is True
    assert revoke_invite(db, inv2["invite_id"], "sess-a", "core-a", now=3_004.0) is False
    with pytest.raises(ValueError):
        redeem(db, inv2["token"], "Revoked", owner_core="core-a", now=3_005.0)
    row = db.one("SELECT used_at, revoked_at FROM participant_invites WHERE invite_id=?", (inv2["invite_id"],))
    assert row["used_at"] is None and row["revoked_at"] == 3_003.0
    # 已兑换邀请不能再被 revoke_invite 撤销（避免把已发出的 participant 凭据一起抹掉）。
    assert revoke_invite(db, inv["invite_id"], "sess-a", "core-a", now=3_006.0) is False


def test_session_core_isolation_and_revoke_invalidates_old_credential(db):
    ia = create_invite(db, "sess-a", "core-a", now=10.0)
    ib = create_invite(db, "sess-b", "core-a", now=11.0)
    ic = create_invite(db, "sess-a", "core-b", now=12.0)
    pa = redeem(db, ia["token"], "A1", owner_core="core-a", now=20.0)
    pb = redeem(db, ib["token"], "B1", owner_core="core-a", now=21.0)
    pc = redeem(db, ic["token"], "A-other-core", owner_core="core-b", now=22.0)

    la = list_participants(db, "sess-a", "core-a")
    lb = list_participants(db, "sess-b", "core-a")
    assert [p["participant_id"] for p in la] == [pa["participant_id"]]
    assert [p["participant_id"] for p in lb] == [pb["participant_id"]]
    lc = list_participants(db, "sess-a", "core-b")
    assert len(lc) == 1 and lc[0]["participant_id"] == pc["participant_id"]
    assert lc[0]["owner_core"] == "core-b"

    assert resolve(db, pa["credential"], owner_core="core-a")["session_id"] == "sess-a"
    assert resolve(db, pb["credential"], owner_core="core-a")["session_id"] == "sess-b"
    assert resolve(db, pa["credential"], owner_core="core-b") is None
    assert resolve(db, pc["credential"], owner_core="core-b")["session_id"] == "sess-a"

    # 错误 session / Core 不能撤销 A 的 participant；A 的凭据仍可用。
    assert revoke_participant(db, pa["participant_id"], "sess-b", "core-a", now=30.0) is False
    assert revoke_participant(db, pa["participant_id"], "sess-a", "core-b", now=31.0) is False
    assert resolve(db, pa["credential"], owner_core="core-a", now=32.0) is not None
    assert revoke_participant(db, pa["participant_id"], "sess-a", "core-a", now=33.0) is True
    assert revoke_participant(db, pa["participant_id"], "sess-a", "core-a", now=34.0) is False
    assert resolve(db, pa["credential"], owner_core="core-a", now=35.0) is None
    # B 与另一 Core 的 participant 不受影响。
    assert resolve(db, pb["credential"], owner_core="core-a", now=35.0) is not None
    assert resolve(db, pc["credential"], owner_core="core-b", now=35.0) is not None
    # 列表保留公开状态（不含凭据哈希），撤销行状态为 revoked。
    la2 = list_participants(db, "sess-a", "core-a")
    assert len(la2) == 1 and la2[0]["participant_id"] == pa["participant_id"]
    assert la2[0]["status"] == "revoked" and la2[0]["revoked_at"] == 33.0
    assert "credential_sha" not in la2[0] and "credential" not in la2[0]


def test_owner_revoke_redeemed_invite_revokes_derived_credential(db):
    inv = create_invite(db, "sess-a", "core-a", created_by="owner-1", now=100.0)
    got = redeem(db, inv["token"], "Guest", owner_core="core-a", now=110.0)
    assert resolve(db, got["credential"], owner_core="core-a", now=111.0) is not None
    rows = list_invites(db, "sess-a", "core-a")
    assert len(rows) == 1
    assert rows[0]["invite_id"] == inv["invite_id"]
    assert rows[0]["participant_id"] == got["participant_id"]
    assert rows[0]["used_at"] == 110.0 and rows[0]["revoked_at"] is None
    assert "token_sha" not in rows[0] and "credential_sha" not in rows[0]
    assert revoke_invite_and_participant(db, inv["invite_id"], "sess-a", "core-a", now=120.0) is True
    assert resolve(db, got["credential"], owner_core="core-a", now=121.0) is None
    participant_row = list_participants(db, "sess-a", "core-a")[0]
    assert participant_row["status"] == "revoked" and participant_row["revoked_at"] == 120.0
    rows = list_invites(db, "sess-a", "core-a")
    assert rows[0]["revoked_at"] == 120.0 and rows[0]["participant_id"] == got["participant_id"]
    assert revoke_invite_and_participant(db, inv["invite_id"], "sess-a", "core-a", now=122.0) is False


def test_long_names_and_invalid_args_rejected(db):
    inv = create_invite(db, "sess-a", "core-a", now=100.0)
    for bad_name in ("", "   ", "x" * 65, "x" * 1000, None, 123):
        with pytest.raises(ValueError):
            redeem(db, inv["token"], bad_name, owner_core="core-a", now=101.0)
    row = db.one("SELECT used_at FROM participant_invites WHERE invite_id=?", (inv["invite_id"],))
    assert row["used_at"] is None
    for bad_token in ("", "   ", None, 123):
        with pytest.raises(ValueError):
            redeem(db, bad_token, "Guest", owner_core="core-a", now=101.0)
    for bad_core in ("", "   ", None, 123):
        with pytest.raises(ValueError):
            redeem(db, inv["token"], "Guest", owner_core=bad_core, now=101.0)
    assert db.one("SELECT COUNT(*) AS n FROM participants")["n"] == 0

    for kwargs in (
        dict(ttl_s=0), dict(ttl_s=-1), dict(ttl_s="30"), dict(ttl_s=True),
        dict(ttl_s=float("inf")), dict(ttl_s=float("nan")),
    ):
        with pytest.raises(ValueError):
            create_invite(db, "sess-a", "core-a", now=100.0, **kwargs)
    for bad in ("", "   ", None, 123):
        with pytest.raises(ValueError):
            create_invite(db, bad, "core-a")
        with pytest.raises(ValueError):
            create_invite(db, "sess-a", bad)
    with pytest.raises(ValueError):
        create_invite(db, "sess-a", "core-a", created_by=123)
    with pytest.raises(ValueError):
        create_invite(db, "sess-a", "core-a", now="bad")
    with pytest.raises(ValueError):
        create_invite(db, "sess-a", "core-a", now=True)

    # 合法兑换后，resolve/list/revoke 的参数校验与错误 Core 行为。
    got = redeem(db, inv["token"], "Guest", owner_core="core-a", now=102.0)
    for bad_cred in ("", "   ", None, 123):
        assert resolve(db, bad_cred, owner_core="core-a") is None
    for bad_core in ("", "   ", None, 123):
        with pytest.raises(ValueError):
            resolve(db, got["credential"], owner_core=bad_core)
        with pytest.raises(ValueError):
            list_participants(db, "sess-a", bad_core)
    with pytest.raises(ValueError):
        resolve(db, got["credential"], owner_core="core-a", now="bad")
    with pytest.raises(ValueError):
        list_participants(db, "", "core-a")
    with pytest.raises(ValueError):
        revoke_invite(db, "", "sess-a", "core-a")
    with pytest.raises(ValueError):
        revoke_participant(db, "", "sess-a", "core-a")
    with pytest.raises(ValueError):
        revoke_participant(db, got["participant_id"], "sess-a", "core-a", now="bad")
    assert resolve(db, got["credential"], owner_core="core-a", now=103.0) is not None


def test_racing_redemption_has_exactly_one_winner(db):
    inv = create_invite(db, "sess-race", "core-a", now=500.0)
    barrier = threading.Barrier(2)

    def attempt(name: str):
        barrier.wait()
        try:
            return redeem(db, inv["token"], name, owner_core="core-a", now=510.0)
        except ValueError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ("Winner-1", "Winner-2")))
    winners = [r for r in results if isinstance(r, dict)]
    errors = [r for r in results if isinstance(r, Exception)]
    assert len(winners) == 1 and len(errors) == 1
    assert db.one("SELECT COUNT(*) AS n FROM participants WHERE session_id=?", ("sess-race",))["n"] == 1
    row = db.one("SELECT used_at FROM participant_invites WHERE invite_id=?", (inv["invite_id"],))
    assert row["used_at"] == 510.0
    assert len(list_participants(db, "sess-race", "core-a")) == 1


def test_transaction_rollback_keeps_invite_unused(db):
    inv = create_invite(db, "sess-rb", "core-a", now=700.0)
    with db.write() as c:
        c.execute("CREATE TRIGGER test_fail_participant_insert BEFORE INSERT ON participants "
                  "BEGIN SELECT RAISE(ABORT, 'boom'); END")
    with pytest.raises(sqlite3.IntegrityError):
        redeem(db, inv["token"], "Rollback", owner_core="core-a", now=710.0)
    row = db.one("SELECT used_at, revoked_at FROM participant_invites WHERE invite_id=?", (inv["invite_id"],))
    assert row["used_at"] is None and row["revoked_at"] is None
    assert db.one("SELECT COUNT(*) AS n FROM participants")["n"] == 0
    with db.write() as c:
        c.execute("DROP TRIGGER test_fail_participant_insert")
    got = redeem(db, inv["token"], "Rollback", owner_core="core-a", now=711.0)
    assert got["session_id"] == "sess-rb"
    assert resolve(db, got["credential"], owner_core="core-a", now=712.0) is not None


def test_public_api_surface_names():
    for name in ("ensure_schema", "create_invite", "redeem", "resolve",
                 "revoke_invite", "revoke_invite_and_participant", "revoke_participant",
                 "list_invites", "list_participants"):
        assert callable(getattr(participant, name))


def test_session_deletion_removes_only_its_invites_and_members(app):
    from pam.mem import forget_run

    ensure_schema(app.db)
    host = str(app.keys.host_id)
    a = create_invite(app.db, 'shared-a', host)
    pending = create_invite(app.db, 'shared-a', host)
    b = create_invite(app.db, 'shared-b', host)
    guest_a = redeem(app.db, a['token'], '合成甲', owner_core=host)
    guest_b = redeem(app.db, b['token'], '合成乙', owner_core=host)
    reports = forget_run.run(app, forget_run.ForgetScope(sessions=('shared-a',)))
    assert not forget_run.failed(reports)
    assert list_participants(app.db, 'shared-a', host) == []
    assert list_invites(app.db, 'shared-a', host) == []
    assert resolve(app.db, guest_a['credential'], owner_core=host) is None
    with pytest.raises(participant.ParticipantError):
        redeem(app.db, pending['token'], '不再可用', owner_core=host)
    assert resolve(app.db, guest_b['credential'], owner_core=host)['session_id'] == 'shared-b'
