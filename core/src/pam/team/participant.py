# 单会话 Participant 存储（docs/design/collab.md §6）：邀请链接与参与者凭据。
#
# 与 team/invite.py（团队级成员邀请）和 share_sync/links.py（只读分享链接）分开：
#   - participant_invites：只存邀请 token 的 sha256，绑定 owner_core + session_id，30 分钟默认 TTL、一次性兑换；
#   - participants：只存访问凭据的 sha256，绑定 owner_core + session_id + display_name/status/time，凭据持续有效到 Owner 撤销。
# 邀请明文只在 create_invite 返回值出现一次，credential 明文只在 redeem 返回值出现一次；库里没有明文列。
# 表登记在 store/tables.py（属主模块 team.participant）；建表与所有读写只在本模块，走 DB.ensure() / DB.write()。
from __future__ import annotations

import hashlib
import math
import secrets
from typing import Any

from ..group_core.errors import GroupError
from ..store.db import new_id, now as db_now

TTL_S = 1800  # 30 分钟默认有效期
TOKEN_BYTES = 32  # token_urlsafe(32) ≈ 43 个字符
MAX_DISPLAY_NAME = 64

_DDL = """
CREATE TABLE IF NOT EXISTS participant_invites (
  invite_id TEXT PRIMARY KEY,
  token_sha TEXT NOT NULL,
  session_id TEXT NOT NULL,
  owner_core TEXT NOT NULL,
  created_by TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  used_at REAL,
  revoked_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_participant_invites_token_sha ON participant_invites(token_sha);
CREATE INDEX IF NOT EXISTS ix_participant_invites_scope ON participant_invites(owner_core, session_id);
CREATE TABLE IF NOT EXISTS participants (
  participant_id TEXT PRIMARY KEY,
  invite_id TEXT NOT NULL,
  credential_sha TEXT NOT NULL,
  session_id TEXT NOT NULL,
  owner_core TEXT NOT NULL,
  display_name TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'active',
  created_at REAL NOT NULL,
  last_seen_at REAL,
  revoked_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_participants_credential_sha ON participants(credential_sha);
CREATE INDEX IF NOT EXISTS ix_participants_scope ON participants(owner_core, session_id, status);
"""


class ParticipantError(GroupError, ValueError):
    """单会话邀请/参与者错误：既有 Group 错误码，也同时继承 ValueError（域错误不静默）。"""

    __slots__ = ()

    def __setattr__(self, name: str, value: Any) -> None:
        # GroupError 是 frozen dataclass(slots=True)；Python 抛异常时还要写这几个
        # BaseException 内部属性，交给 BaseException 处理，其余仍走 frozen 校验。
        if name in ("__traceback__", "__cause__", "__context__", "__suppress_context__"):
            BaseException.__setattr__(self, name, value)
        else:
            GroupError.__setattr__(self, name, value)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _require_id(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 必须是非空字符串")
    return value


def _require_token(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 必须是非空字符串")
    return value


def _display_name(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("display_name 必须是字符串")
    name = value.strip()
    if not name:
        raise ValueError("display_name 不能为空")
    if len(name) > MAX_DISPLAY_NAME:
        raise ValueError(f"display_name 最长 {MAX_DISPLAY_NAME} 个字符")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise ValueError("display_name 不能包含控制字符")
    return name


def _created_by(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("created_by 必须是字符串")
    return value


def _timestamp(now: Any) -> float:
    value = db_now() if now is None else now
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("now 必须是有限数字")
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("now 必须是有限数字") from exc
    if not math.isfinite(out):
        raise ValueError("now 必须是有限数字")
    return out


def _ttl(ttl_s: Any) -> float:
    if isinstance(ttl_s, bool) or not isinstance(ttl_s, (int, float)):
        raise ValueError("ttl_s 必须是大于 0 的数字")
    out = float(ttl_s)
    if not math.isfinite(out) or out <= 0:
        raise ValueError("ttl_s 必须大于 0")
    return out


def _public(row: Any) -> dict[str, Any]:
    return {
        "participant_id": str(row["participant_id"]),
        "session_id": str(row["session_id"]),
        "owner_core": str(row["owner_core"]),
        "display_name": str(row["display_name"]),
        "status": str(row["status"]),
        "created_at": float(row["created_at"]),
        "last_seen_at": None if row["last_seen_at"] is None else float(row["last_seen_at"]),
        "revoked_at": None if row["revoked_at"] is None else float(row["revoked_at"]),
    }


def ensure_schema(db: Any) -> None:
    """建表 + 索引（幂等；走现有 DB.ensure()）。"""
    db.ensure(_DDL)


def create_invite(db: Any, session_id: str, owner_core: str, *, created_by: Any = "",
                  ttl_s: Any = TTL_S, now: Any = None) -> dict[str, Any]:
    """生成只绑定 session_id + owner_core 的一次性邀请；返回明文 token 仅此一次，库里只存 sha256。"""
    sid = _require_id(session_id, "session_id")
    core = _require_id(owner_core, "owner_core")
    by = _created_by(created_by)
    t = _timestamp(now)
    ttl = _ttl(ttl_s)
    expires_at = t + ttl
    if not math.isfinite(expires_at):
        raise ValueError("expires_at 不是有限数字")
    token = secrets.token_urlsafe(TOKEN_BYTES)
    invite_id = new_id("inv")
    with db.write() as c:
        c.execute(
            "INSERT INTO participant_invites(invite_id, token_sha, session_id, owner_core, created_by, "
            "created_at, expires_at, used_at, revoked_at) VALUES(?,?,?,?,?,?,?,NULL,NULL)",
            (invite_id, _digest(token), sid, core, by, t, expires_at),
        )
    return {"invite_id": invite_id, "token": token, "session_id": sid, "owner_core": core,
            "expires_at": expires_at}


def redeem(db: Any, token: str, display_name: str, *, owner_core: str,
           now: Any = None) -> dict[str, Any]:
    """在一个 DB.write() 事务内校验邀请并用 CAS 标记已用，随后生成 participant 与一次性返回的 credential。"""
    tok = _require_token(token, "token")
    name = _display_name(display_name)
    core = _require_id(owner_core, "owner_core")
    t = _timestamp(now)
    token_sha = _digest(tok)
    with db.write() as c:
        row = c.execute("SELECT * FROM participant_invites WHERE token_sha=?", (token_sha,)).fetchone()
        if row is None:
            raise ParticipantError("invite_expired", "邀请不存在或已过期")
        if str(row["owner_core"]) != core:
            raise ParticipantError("wrong_core", f"邀请属于 {row['owner_core']}，当前是 {core}")
        if row["used_at"] is not None:
            raise ParticipantError("invite_used", f"邀请 {row['invite_id']} 已经兑换过")
        if row["revoked_at"] is not None:
            raise ParticipantError("invite_expired", f"邀请 {row['invite_id']} 已被撤销")
        if float(row["expires_at"]) <= t:
            raise ParticipantError("invite_expired", f"邀请已于 {int(float(row['expires_at']))} 过期")
        changed = c.execute(
            "UPDATE participant_invites SET used_at=? WHERE invite_id=? AND token_sha=? AND session_id=? "
            "AND owner_core=? AND used_at IS NULL AND revoked_at IS NULL AND expires_at>?",
            (t, row["invite_id"], token_sha, row["session_id"], core, t),
        ).rowcount
        if changed != 1:
            current = c.execute(
                "SELECT used_at, revoked_at FROM participant_invites WHERE invite_id=?",
                (row["invite_id"],),
            ).fetchone()
            if current is not None and current["used_at"] is not None:
                raise ParticipantError("invite_used", f"邀请 {row['invite_id']} 已经兑换过")
            raise ParticipantError("invite_expired", f"邀请 {row['invite_id']} 已失效")
        credential = secrets.token_urlsafe(TOKEN_BYTES)
        participant_id = new_id("part")
        c.execute(
            "INSERT INTO participants(participant_id, invite_id, credential_sha, session_id, owner_core, display_name, "
            "status, created_at, last_seen_at, revoked_at) VALUES(?,?,?,?,?,?,?,?,NULL,NULL)",
            (participant_id, row["invite_id"], _digest(credential), row["session_id"], core, name, "active", t),
        )
    return {
        "participant_id": participant_id,
        "session_id": str(row["session_id"]),
        "owner_core": core,
        "display_name": name,
        "credential": credential,
        "created_at": t,
    }


def resolve(db: Any, credential: str, *, owner_core: str, now: Any = None) -> dict[str, Any] | None:
    """凭据 → 公开 active 行；先读现有状态，再在同一事务里按 CAS 条件只更新 last_seen_at。"""
    core = _require_id(owner_core, "owner_core")
    t = _timestamp(now)
    if not isinstance(credential, str) or not credential.strip():
        return None
    credential_sha = _digest(credential)
    with db.write() as c:
        row = c.execute("SELECT * FROM participants WHERE credential_sha=?", (credential_sha,)).fetchone()
        if row is None or str(row["owner_core"]) != core or str(row["status"]) != "active" \
                or row["revoked_at"] is not None:
            return None
        changed = c.execute(
            "UPDATE participants SET last_seen_at=? WHERE participant_id=? AND credential_sha=? "
            "AND owner_core=? AND status='active' AND revoked_at IS NULL",
            (t, row["participant_id"], credential_sha, core),
        ).rowcount
        if changed != 1:
            return None
        return _public({**dict(row), "last_seen_at": t})


def revoke_invite(db: Any, invite_id: str, session_id: str, owner_core: str, *,
                  now: Any = None) -> bool:
    """撤销尚未兑换的邀请；已兑换/已撤销/scope 不符返回 False（与邀请语义一致）。"""
    iid = _require_id(invite_id, "invite_id")
    sid = _require_id(session_id, "session_id")
    core = _require_id(owner_core, "owner_core")
    t = _timestamp(now)
    with db.write() as c:
        changed = c.execute(
            "UPDATE participant_invites SET revoked_at=? WHERE invite_id=? AND session_id=? "
            "AND owner_core=? AND used_at IS NULL AND revoked_at IS NULL",
            (t, iid, sid, core),
        ).rowcount
        return changed == 1


def revoke_invite_and_participant(db: Any, invite_id: str, session_id: str, owner_core: str, *,
                                  now: Any = None) -> bool:
    """Owner 明确撤销邀请及已由它兑换的 Participant，单事务完成。"""
    iid = _require_id(invite_id, "invite_id")
    sid = _require_id(session_id, "session_id")
    core = _require_id(owner_core, "owner_core")
    t = _timestamp(now)
    with db.write() as c:
        changed = c.execute(
            "UPDATE participant_invites SET revoked_at=? WHERE invite_id=? AND session_id=? "
            "AND owner_core=? AND revoked_at IS NULL",
            (t, iid, sid, core),
        ).rowcount
        if not changed:
            return False
        c.execute(
            "UPDATE participants SET status='revoked', revoked_at=? WHERE invite_id=? "
            "AND session_id=? AND owner_core=? AND status='active' AND revoked_at IS NULL",
            (t, iid, sid, core),
        )
        return True


def revoke_participant(db: Any, participant_id: str, session_id: str, owner_core: str, *,
                       now: Any = None) -> bool:
    """撤销某会话的 participant；旧 credential 立刻解析失败，重复/越界撤销返回 False。"""
    pid = _require_id(participant_id, "participant_id")
    sid = _require_id(session_id, "session_id")
    core = _require_id(owner_core, "owner_core")
    t = _timestamp(now)
    with db.write() as c:
        changed = c.execute(
            "UPDATE participants SET status='revoked', revoked_at=? WHERE participant_id=? AND session_id=? "
            "AND owner_core=? AND status='active' AND revoked_at IS NULL",
            (t, pid, sid, core),
        ).rowcount
        return changed == 1


def list_participants(db: Any, session_id: str, owner_core: str) -> list[dict[str, Any]]:
    """某会话 + Owner Core 的公开 participant 行（不含凭据哈希/明文），按创建顺序。"""
    sid = _require_id(session_id, "session_id")
    core = _require_id(owner_core, "owner_core")
    rows = db.all(
        "SELECT participant_id, session_id, owner_core, display_name, status, created_at, last_seen_at, revoked_at "
        "FROM participants WHERE session_id=? AND owner_core=? ORDER BY created_at ASC, participant_id ASC",
        (sid, core),
    )
    return [_public(r) for r in rows]


def list_invites(db: Any, session_id: str, owner_core: str) -> list[dict[str, Any]]:
    """Owner 可见的邀请状态，不返回邀请 token 或任何凭据哈希。"""
    sid = _require_id(session_id, "session_id")
    core = _require_id(owner_core, "owner_core")
    rows = db.all(
        "SELECT i.invite_id, i.session_id, i.owner_core, i.created_by, i.created_at, i.expires_at, "
        "i.used_at, i.revoked_at, p.participant_id "
        "FROM participant_invites AS i LEFT JOIN participants AS p ON p.invite_id=i.invite_id "
        "WHERE i.session_id=? AND i.owner_core=? ORDER BY i.created_at ASC, i.invite_id ASC",
        (sid, core),
    )
    return [
        {
            "invite_id": str(row["invite_id"]),
            "session_id": str(row["session_id"]),
            "owner_core": str(row["owner_core"]),
            "created_by": str(row["created_by"] or ""),
            "created_at": float(row["created_at"]),
            "expires_at": float(row["expires_at"]),
            "used_at": None if row["used_at"] is None else float(row["used_at"]),
            "revoked_at": None if row["revoked_at"] is None else float(row["revoked_at"]),
            "participant_id": None if row["participant_id"] is None else str(row["participant_id"]),
        }
        for row in rows
    ]


__all__ = [
    "MAX_DISPLAY_NAME", "ParticipantError", "TTL_S", "create_invite", "ensure_schema",
    "list_invites", "list_participants", "redeem", "resolve", "revoke_invite",
    "revoke_invite_and_participant", "revoke_participant",
]
