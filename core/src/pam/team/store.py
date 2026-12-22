# 团队核存储底座（Group 计划 §4.2 T-110 / T-111 / T-112）：teams / members / audit_events 三张表的建表、索引、
# 0.6.1 迁移 M1 / M2，以及成员的增查改和审计写入。表结构登记在 store/tables.py（属主模块 team.store，data=user）；
# 建表处与写入口都只在本文件，别的模块（project / review / RPC）一律调这里的函数，不直接写这三张表。
#
# 迁移（都在 ensure_schema 里跑，供 Core 启动时调一次；全程幂等，跑多少次结果都一样）：
#   M1 把 0.6.1 的单用户 owner 升成团队成员：默认团队行 + mem_owner 成员行（role=owner、status=active）。
#      幂等靠 INSERT ... ON CONFLICT(主键) DO NOTHING：已经有了就不动（用户后来改过名字 / 挂起过也不被覆盖）。
#   M2 把 0.6.1 已有的设备绑到这个成员：devices.member_id 还是空的设备才写（WHERE member_id IS NULL），
#      所以重复调用不会把用户后来改绑的设备拉回来。devices 的属主是 identity.auth，写入口只在那里（bind_devices_member）。
#
# 单用户核零变化：这些表在没有团队操作时只有 M1 造出来的那一行，Principal 依旧是 OwnerPrincipal(mem_owner)，
# 下游代码不写 if team_enabled / if member_id（红线 R-01）。
# 用法：
#   ensure_schema(db)                       # Core 启动时
#   m = get_member(db, "mem_owner")         # Membership | None
#   upsert_member(db, display_name="小李")   # 新建或改已有成员
#   audit(db, "member.suspend", member_id="mem_x", device_id="dev_1")
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from ..group_core.errors import GroupError  # noqa: F401  错误码由调用方抛（invite.py 与 RPC 层用同一套）
from ..group_core.principal import ProjectRole, tier_of
from ..store.db import new_id, now
from ..identity.auth import bind_devices_member

DEFAULT_TEAM_ID = "tm_local"  # Phase 1 单团队（D-03）：一台 Core 一个团队，team_id 单值只为将来留外键位
OWNER_MEMBER_ID = "mem_owner"  # 0.6.1 的单用户 owner 升上来的那个成员：Principal.owner() 的 member_id 也就是它
ROLES = ("read", "write")  # 与 group_core.principal.ProjectRole 同源（两档；6 角色矩阵已在 WP-02 下线）
STATUSES = ("invited", "active", "suspended", "left", "revoked")  # invited = 邀请还没兑换；revoked = 邀请被撤销
AUDIT_OK = "ok"

# teams / members / audit_events（规格 §3.3 的 team 行）：本文件建表，索引按登记表写。
_TEAM_DDL = """
CREATE TABLE IF NOT EXISTS teams (
  team_id TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'local',
  created_at REAL NOT NULL, updated_at REAL, meta_json TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS members (
  member_id TEXT PRIMARY KEY, team_id TEXT NOT NULL, display_name TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL DEFAULT 'write', status TEXT NOT NULL DEFAULT 'active',
  passphrase_hash TEXT, recovery_sha TEXT,
  invite_sha TEXT, invite_expires_at REAL, invite_used_at REAL, invite_revoked_at REAL, invited_by TEXT,
  created_at REAL NOT NULL, updated_at REAL, left_at REAL, meta_json TEXT NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS ix_members_team_status ON members(team_id, status);
CREATE UNIQUE INDEX IF NOT EXISTS ux_members_invite_sha ON members(invite_sha) WHERE invite_sha IS NOT NULL;
CREATE TABLE IF NOT EXISTS audit_events (
  audit_id TEXT PRIMARY KEY, team_id TEXT NOT NULL, at REAL NOT NULL, action TEXT NOT NULL,
  member_id TEXT, device_id TEXT, target TEXT, result TEXT NOT NULL DEFAULT 'ok',
  meta_json TEXT NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS ix_audit_events_team_at ON audit_events(team_id, at);
"""

# Group 其余四个域面的表（project / iteration / review / share_sync）：属主模块还没落地，DDL 先集中在这里建，
# 因为登记制要求「登记了的表必须有人建」（store/tables.py 的 created_in 也写的是 team.store）。
# 例外：projects / project_members 的 DDL 已经在 project/service.py（project 模块的属主），
# ensure_schema 直接调它的 PROJECT_DDL 一起确保存在，不在这里抄第二份（同一张表两处建表就是「重复建表」）。
# 本文件不写这些表的业务行，只建空表；各模块实现后把建表语句搬进自己的 store 模块，这里删掉，
# 同时把 tables.py 里对应行的 created_in / module 改成新模块即可。
# 列的取名对齐 group_core.schemas（project / iteration / review / bundle）的字段名，投影时不用再改名。
_GROUP_DDL = """
CREATE TABLE IF NOT EXISTS iterations (
  it_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, op TEXT NOT NULL DEFAULT 'add', version TEXT,
  parent TEXT, at REAL NOT NULL, by_member TEXT, session_id TEXT, summary TEXT,
  visibility TEXT NOT NULL DEFAULT 'team', flags_json TEXT NOT NULL DEFAULT '[]',
  checkpoint_json TEXT NOT NULL DEFAULT '{}', changes_json TEXT NOT NULL DEFAULT '[]',
  review_json TEXT, target_it_id TEXT, confidence TEXT, origin_kind TEXT);
CREATE INDEX IF NOT EXISTS ix_iterations_project_at ON iterations(project_id, at);
CREATE TABLE IF NOT EXISTS checkpoints (
  it_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, prompt TEXT, inputs_json TEXT NOT NULL DEFAULT '[]',
  model TEXT, tools_allowed_json TEXT NOT NULL DEFAULT '[]',
  external_actions_json TEXT NOT NULL DEFAULT '[]', created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS it_sessions (
  it_id TEXT NOT NULL, session_id TEXT NOT NULL, visibility TEXT NOT NULL DEFAULT 'team',
  archived_path TEXT, bytes INTEGER, part TEXT, PRIMARY KEY (it_id, session_id));
CREATE INDEX IF NOT EXISTS ix_it_sessions_session ON it_sessions(session_id);
CREATE TABLE IF NOT EXISTS reviews (
  review_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, it_id TEXT NOT NULL, profile TEXT, model TEXT,
  scope_json TEXT NOT NULL DEFAULT '{}', verdict TEXT NOT NULL DEFAULT 'suspect', score REAL,
  cost_json TEXT NOT NULL DEFAULT '{}', limits_json TEXT NOT NULL DEFAULT '{}',
  state TEXT NOT NULL DEFAULT 'queued', rules_only INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, updated_at REAL, finished_at REAL);
CREATE INDEX IF NOT EXISTS ix_reviews_project_it ON reviews(project_id, it_id);
CREATE TABLE IF NOT EXISTS review_findings (
  finding_id TEXT PRIMARY KEY, review_id TEXT NOT NULL, axis TEXT, severity TEXT NOT NULL DEFAULT 'minor',
  title TEXT, evidence_json TEXT NOT NULL DEFAULT '[]', suggestion TEXT, root_cause_json TEXT,
  at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_review_findings_review ON review_findings(review_id);
CREATE TABLE IF NOT EXISTS review_feedback (
  feedback_id TEXT PRIMARY KEY, review_id TEXT NOT NULL, member_id TEXT, verdict TEXT, note TEXT,
  at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS bundles (
  bundle_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, team_id TEXT, built_at REAL NOT NULL, built_by TEXT,
  ledger_upto TEXT, ledger_rows_sha TEXT, signature TEXT,
  objects_json TEXT NOT NULL DEFAULT '[]', excluded_json TEXT NOT NULL DEFAULT '[]',
  bytes INTEGER, state TEXT NOT NULL DEFAULT 'ready');
CREATE TABLE IF NOT EXISTS sync_jobs (
  job_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'queued', mode TEXT,
  offset INTEGER NOT NULL DEFAULT 0, total INTEGER, error TEXT, created_at REAL NOT NULL, updated_at REAL);
CREATE INDEX IF NOT EXISTS ix_sync_jobs_project_state ON sync_jobs(project_id, state);
CREATE TABLE IF NOT EXISTS share_links (
  link_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, token_sha TEXT NOT NULL,
  scope_json TEXT NOT NULL DEFAULT '{}', created_by TEXT, created_at REAL NOT NULL,
  expires_at REAL, revoked_at REAL, last_seen_at REAL);
CREATE INDEX IF NOT EXISTS ix_share_links_project_revoked ON share_links(project_id, revoked_at);
"""

_MEMBER_COLS = ("member_id", "team_id", "display_name", "role", "status", "passphrase_hash", "recovery_sha",
                "invite_sha", "invite_expires_at", "invite_used_at", "invite_revoked_at", "invited_by",
                "created_at", "updated_at", "left_at", "meta_json")


@dataclass(frozen=True)
class Membership:
    """members 表的一行（成员身份）。meta 是调度用的键值（绑定的 core 主机、邀请备注等），不含会话正文。"""

    member_id: str
    team_id: str = DEFAULT_TEAM_ID
    display_name: str = ""
    role: str = "write"
    status: str = "active"
    passphrase_hash: str | None = None
    recovery_sha: str | None = None
    invite_sha: str | None = None
    invite_expires_at: float | None = None
    invite_used_at: float | None = None
    invite_revoked_at: float | None = None
    invited_by: str | None = None
    created_at: float = 0.0
    updated_at: float | None = None
    left_at: float | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def is_active(self) -> bool:
        return self.status == "active"

    @property
    def tier(self) -> ProjectRole:
        """成员的档位（read | write）：旧库里写着 owner/admin/editor/reviewer/viewer/guest 的按迁移表归一。"""
        return tier_of(self.role) or ProjectRole.READ

    @classmethod
    def from_row(cls, row: sqlite3.Row | dict) -> Membership:
        raw = dict(row)
        meta = _loads(raw.get("meta_json"))
        return cls(member_id=str(raw["member_id"]), team_id=str(raw.get("team_id") or DEFAULT_TEAM_ID),
                   display_name=str(raw.get("display_name") or ""),
                   role=(tier_of(raw.get("role")) or ProjectRole.READ).value,
                   status=str(raw.get("status") or "active"), passphrase_hash=raw.get("passphrase_hash"),
                   recovery_sha=raw.get("recovery_sha"), invite_sha=raw.get("invite_sha"),
                   invite_expires_at=raw.get("invite_expires_at"), invite_used_at=raw.get("invite_used_at"),
                   invite_revoked_at=raw.get("invite_revoked_at"), invited_by=raw.get("invited_by"),
                   created_at=float(raw.get("created_at") or 0.0), updated_at=raw.get("updated_at"),
                   left_at=raw.get("left_at"), meta=meta if isinstance(meta, dict) else {})


def _loads(raw: Any) -> Any:
    if isinstance(raw, (dict, list)) or raw is None:
        return raw if raw is not None else {}
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return {}


def _dumps(value: Any) -> str:
    return json.dumps(value or {}, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


# ---------------------------------------------------------------- 建表与迁移

def ensure_schema(db, *, at: float | None = None) -> None:
    """建表 + 建索引 + 迁移 M1 / M2（Core 启动时调一次，随时可以重复调）。
    幂等：DDL 全是 IF NOT EXISTS；补列走 db.ensure 的 columns（已有的列不动）；M1 / M2 的写入条件都带「已经有了就不写」。"""
    t = now() if at is None else at
    db.ensure(_TEAM_DDL, {"devices": {"member_id": "TEXT"}})  # 旧库补 devices.member_id（可空，0.6.1 语义不变）
    db.ensure(_GROUP_DDL)
    from ..project.service import PROJECT_DDL  # 项目三张表的 DDL 属主是 project 模块，这里只替它确保存在（它自己启动时也会 ensure）

    db.ensure(PROJECT_DDL)
    _migrate_owner(db, t)  # M1
    bind_devices_member_in(db, OWNER_MEMBER_ID)  # M2


def _migrate_owner(db, at: float) -> None:
    """M1：默认团队行 + mem_owner 成员行。已经在的不动（不覆盖用户改过的名字 / 角色 / 状态）。"""
    with db.write() as c:
        c.execute("INSERT INTO teams(team_id, name, kind, created_at, updated_at) VALUES(?,?,?,?,?) "
                  "ON CONFLICT(team_id) DO NOTHING", (DEFAULT_TEAM_ID, "我的团队", "local", at, at))
        c.execute("INSERT INTO members(member_id, team_id, display_name, role, status, created_at, updated_at) "
                  "VALUES(?,?,?,?,?,?,?) ON CONFLICT(member_id) DO NOTHING",
                  (OWNER_MEMBER_ID, DEFAULT_TEAM_ID, "我", "owner", "active", at, at))


def bind_devices_member_in(db, member_id: str = OWNER_MEMBER_ID) -> int:
    """M2：把还没有成员的旧设备绑给 member_id（devices 的属主是 identity.auth，写入口只在那里）。返回绑了几台。"""
    with db.write() as c:
        return bind_devices_member(c, member_id)


# ---------------------------------------------------------------- 成员

def get_member(db, member_id: str) -> Membership | None:
    """按编号取成员；没有返回 None（RPC 层转 not_found）。"""
    row = db.one("SELECT * FROM members WHERE member_id=?", (member_id or "",))
    return Membership.from_row(row) if row else None


def list_members(db, *, team_id: str | None = None, status: str | None = None) -> list[Membership]:
    """列成员（默认全团队、全状态）：按档位（write 在前）、再按创建时间排。"""
    where, args = [], []
    if team_id:
        where.append("team_id=?")
        args.append(team_id)
    if status:
        where.append("status=?")
        args.append(status)
    sql = "SELECT * FROM members" + (" WHERE " + " AND ".join(where) if where else "")
    rows = db.all(sql, tuple(args))
    out = [Membership.from_row(r) for r in rows]
    from ..group_core.principal import TIER_RANK

    return sorted(out, key=lambda m: (-TIER_RANK.get(m.tier, 0), m.created_at, m.member_id))


def upsert_member(db, *, member_id: str | None = None, team_id: str = DEFAULT_TEAM_ID,  # default-ok: 缺省=新建成员时自动生成 mem_xxx
                  display_name: str | None = None, role: str | None = None, status: str | None = None,  # default-ok: 更新时 None=不动该字段；新建落 editor 是邀请的既定默认（改这里要连邀请流程一起改）
                  passphrase_hash: str | None = None, recovery_sha: str | None = None,
                  invite_sha: str | None = None, invite_expires_at: float | None = None,
                  invite_used_at: float | None = None, invite_revoked_at: float | None = None,
                  invited_by: str | None = None, meta: dict[str, Any] | None = None,
                  at: float | None = None) -> Membership:
    """新建或改一个成员。只写给了的字段（None = 不动这个字段），所以调用方不用先读一遍再写回。
    新成员的 member_id 自动生成（mem_xxx）。未知角色 / 状态抛 ValueError（RPC 层转 bad_request）。"""
    t = now() if at is None else at
    if role is not None:
        tier = tier_of(role)  # 旧 6 角色按迁移表归一（owner/editor→write，viewer→read）；认不出来就拒
        if tier is None:
            raise ValueError(f"未知角色：{role}（只能是 {'/'.join(ROLES)}）")
        role = tier.value
    if status is not None and status not in STATUSES:
        raise ValueError(f"未知成员状态：{status}（只能是 {'/'.join(STATUSES)}）")
    mid = member_id or new_id("mem")
    cols = {"team_id": team_id, "display_name": display_name, "role": role, "status": status,
            "passphrase_hash": passphrase_hash, "recovery_sha": recovery_sha, "invite_sha": invite_sha,
            "invite_expires_at": invite_expires_at, "invite_used_at": invite_used_at,
            "invite_revoked_at": invite_revoked_at, "invited_by": invited_by,
            "meta_json": _dumps(meta) if meta is not None else None}
    with db.write() as c:
        have = c.execute("SELECT member_id FROM members WHERE member_id=?", (mid,)).fetchone()
        if not have:
            row = {"member_id": mid, "team_id": team_id, "display_name": display_name or "",
                   "role": role or "write", "status": status or "active", "created_at": t,
                   "updated_at": t, "meta_json": _dumps(meta)}
            for col, value in cols.items():  # 邀请哈希、口令哈希这些首插就要带上的字段
                if value is not None and col not in row:
                    row[col] = value
            keys = [k for k in _MEMBER_COLS if row.get(k) is not None]
            c.execute(f"INSERT INTO members({','.join(keys)}) VALUES({','.join('?' for _ in keys)})",
                      [row[k] for k in keys])
        else:
            sets = {k: v for k, v in cols.items() if v is not None}
            sets["updated_at"] = t
            c.execute(f"UPDATE members SET {','.join(f'{k}=?' for k in sets)} WHERE member_id=?",
                      [*sets.values(), mid])
    got = get_member(db, mid)
    if got is None:  # 并发删掉：按新成员返回，不在这里抛
        return Membership(member_id=mid, team_id=team_id, display_name=display_name or "",
                          role=role or "write", status=status or "active", created_at=t, updated_at=t)
    return got


def redeem_invite(db, member_id: str, *, device_id: str | None = None, host_id: str = "",  # default-ok: 兑换邀请时的设备/核标注：不传=不绑设备、本机核
                  meta: dict[str, Any] | None = None, at: float | None = None) -> bool:
    """兑换邀请的写事务（members 的属主一侧，team/invite.py 只做编排）：invited → active、记 invite_used_at、
    把设备绑到这个成员、写一条审计 —— 一个写事务，要么全成要么全不成。
    乐观条件 status='invited'：并发两次兑换只有一次改到行，另一次返回 False（调用方报 invite_used）。"""
    t = now() if at is None else at
    with db.write() as c:
        sets = "status='active', invite_used_at=?, updated_at=?"
        args: list[Any] = [t, t]
        if meta is not None:
            sets += ", meta_json=?"
            args.append(_dumps(meta))
        n = c.execute(f"UPDATE members SET {sets} WHERE member_id=? AND status='invited'",
                      (*args, member_id)).rowcount
        if not n:
            return False
        if device_id:
            bind_devices_member(c, member_id, device_id)  # devices 的属主是 identity.auth，写入口只在那边
        audit(db, "member.join", member_id=member_id, device_id=device_id or None, at=t,
              meta={"by_invite": True})
    return True


def revoke_invite(db, member_id: str, *, by: str | None = None, at: float | None = None) -> bool:
    """撤销还没兑换的邀请：status='revoked' + invite_revoked_at（只对 invited 生效，已兑换的不动）。返回是否改到了行。"""
    t = now() if at is None else at
    with db.write() as c:
        n = c.execute("UPDATE members SET status='revoked', invite_revoked_at=?, updated_at=? "
                      "WHERE member_id=? AND status='invited'", (t, t, member_id)).rowcount
        if not n:
            return False
        audit(db, "member.invite_revoke", member_id=member_id, at=t, meta={"by": by})
    return True


def set_status(db, member_id: str, status: str, *, at: float | None = None) -> Membership:
    """改成员状态（挂起 / 恢复 / 离开）。离开时记 left_at（离开后可被重新邀请，靠新成员行或状态回 active）。
    成员不存在抛 KeyError（RPC 层转 not_found），非法状态抛 ValueError。"""
    if status not in STATUSES:
        raise ValueError(f"未知成员状态：{status}（只能是 {'/'.join(STATUSES)}）")
    t = now() if at is None else at
    left_at = t if status == "left" else None
    with db.write() as c:
        n = c.execute("UPDATE members SET status=?, updated_at=?, left_at=? WHERE member_id=?",
                      (status, t, left_at, member_id or "")).rowcount
    if not n:
        raise KeyError(member_id)
    got = get_member(db, member_id)
    assert got is not None
    return got


# ---------------------------------------------------------------- 审计

def audit(db, action: str, member_id: str | None = None, device_id: str | None = None,  # default-ok: 审计附注：不传=不记是谁（系统动作）
          target: str | None = None, result: str = AUDIT_OK, meta: dict[str, Any] | None = None, *,
          team_id: str | None = None, at: float | None = None) -> str:  # default-ok: 审计归属团队：不传=落默认团队
    """写一条审计（只记动作名、成员号、设备号、目标号和结果码，不记正文）。返回 audit_id。
    团队号优先用显式传的，其次从 member_id 反查，最后落默认团队；同一写事务里调会并进外层事务（不另开一次提交）。"""
    t = now() if at is None else at
    tid = team_id
    if tid is None and member_id:
        row = db.one("SELECT team_id FROM members WHERE member_id=?", (member_id,))
        tid = (row or {}).get("team_id") if row else None
    tid = tid or DEFAULT_TEAM_ID
    aid = new_id("aud")
    with db.write() as c:
        c.execute("INSERT INTO audit_events(audit_id, team_id, at, action, member_id, device_id, target, result, meta_json) "
                  "VALUES(?,?,?,?,?,?,?,?,?)",
                  (aid, tid, t, str(action), member_id, device_id, target, str(result), _dumps(meta)))
    return aid


def list_audit(db, *, team_id: str = DEFAULT_TEAM_ID, limit: int = 100, action: str | None = None) -> list[dict]:
    """最近若干条审计（新在前；RPC 的 audit.list 用）。只读，不做过滤以外的加工。"""
    where, args = ["team_id=?"], [team_id]
    if action:
        where.append("action=?")
        args.append(action)
    args.append(max(1, int(limit)))
    return [dict(r) for r in db.all(f"SELECT * FROM audit_events WHERE {' AND '.join(where)} ORDER BY at DESC, audit_id DESC LIMIT ?", tuple(args))]


assert set(ROLES) == {"read", "write"}, "档位枚举必须与 group_core.principal.ProjectRole 一致（6 角色已下线）"


__all__ = [
    "AUDIT_OK", "DEFAULT_TEAM_ID", "Membership", "OWNER_MEMBER_ID", "ROLES", "STATUSES",
    "audit", "bind_devices_member_in", "ensure_schema", "get_member", "list_audit", "list_members",
    "redeem_invite", "revoke_invite", "set_status", "upsert_member",
]
