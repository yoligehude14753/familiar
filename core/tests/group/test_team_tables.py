# 团队核表与迁移（Group 计划 §4.2 T-110 / T-111）：store/tables.py 的登记、team/store.py 的建表与 idempotent 迁移 M1/M2、
# 成员的增查改、审计写入，以及 identity/principal.py 的 claims → Principal（单用户核零变化）。
# 只用 pam.store.db 在 tmp_path 里开库，不起 App、不碰网络：
#   ensure_schema 跑两次表结构一致；0.6.1 老库（devices 还没有 member_id）升级后 owner 与旧设备都绑到 mem_owner；
#   audit 写进去读得出来；claims 缺字段时回落 OwnerPrincipal(mem_owner)。
from __future__ import annotations

import sqlite3

import pytest

from pam.group_core.errors import GroupError
from pam.identity.principal import resolve_from_claims
from pam.store.db import DB
from pam.team import store

GROUP_TABLES = {
    "teams", "members", "audit_events",
    # WP-02（REV-02）：project_acl 已下线（路径级 ACL 与 6 角色矩阵一起移除），这里 14 张
    "projects", "project_members",
    "iterations", "checkpoints", "it_sessions",
    "reviews", "review_findings", "review_feedback",
    "bundles", "sync_jobs", "share_links",
}


@pytest.fixture
def db(tmp_path):
    d = DB(tmp_path / "pam.db")
    yield d
    d.close()


def schema(db) -> dict[str, tuple]:
    """{对象名: (类型, 建表 / 建索引语句)} + 每张表的列：用于比较「跑两次 ensure_schema 后结构一致」。"""
    rows = db.all("SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name")
    out = {(r["type"], r["name"]): (r["sql"] or "").strip() for r in rows}
    for name in sorted({r["name"] for r in rows if r["type"] == "table"}):
        out[("columns", name)] = tuple((c["name"], c["type"], c["notnull"], c["dflt_value"]) for c in db.all(f'PRAGMA table_info("{name}")'))
    return out


def old_device(db, node_id: str, platform: str = "android") -> None:
    """0.6.1 老库里的设备行（那时还没有 member_id 这一列）。"""
    with db.write() as c:
        c.execute("INSERT INTO devices(node_id, platform, display_name, created_at) VALUES(?,?,?,?)",
                  (node_id, platform, "旧手机", 1.0))


# ---------------------------------------------------------------- 建表与迁移

def test_ensure_schema_creates_group_tables(db):
    """一次 ensure_schema 就把 14 张表都建出来（五面模块没实现也先建好，登记制要求登记了的表有人建）。"""
    store.ensure_schema(db)
    have = {r["name"] for r in db.all("SELECT name FROM sqlite_master WHERE type='table'")}
    assert GROUP_TABLES <= have, sorted(GROUP_TABLES - have)
    cols = {c["name"] for c in db.all('PRAGMA table_info("devices")')}
    assert "member_id" in cols  # 可空列，0.6.1 的语义不变
    # §3.3 要求的关键索引
    idx = {r["name"] for r in db.all("SELECT name FROM sqlite_master WHERE type='index'")}
    for name in ("ix_members_team_status", "ix_audit_events_team_at", "ix_project_members_member",
                 "ix_iterations_project_at", "ix_it_sessions_session",
                 "ix_reviews_project_it", "ix_review_findings_review", "ix_share_links_project_revoked",
                 "ix_sync_jobs_project_state"):
        assert name in idx, name


def test_ensure_schema_is_idempotent(db):
    """跑两次：不抛错、表结构与索引一字不差、也不重复插入默认团队与 mem_owner。"""
    store.ensure_schema(db)
    first = schema(db)
    members_before = db.one("SELECT COUNT(*) AS n FROM members")["n"]
    teams_before = db.one("SELECT COUNT(*) AS n FROM teams")["n"]
    store.ensure_schema(db)
    store.ensure_schema(db)
    assert schema(db) == first
    assert db.one("SELECT COUNT(*) AS n FROM members")["n"] == members_before == 1
    assert db.one("SELECT COUNT(*) AS n FROM teams")["n"] == teams_before == 1


def test_migration_binds_owner_and_old_devices(db):
    """M1 / M2：0.6.1 的 owner 升成 mem_owner（write / active），旧设备全部绑到它；已经绑过的、后加的设备不受影响。"""
    old_device(db, "dev_old", "android")
    old_device(db, "dev_mac", "macos")
    store.ensure_schema(db)
    owner = store.get_member(db, store.OWNER_MEMBER_ID)
    assert owner is not None and owner.role == "write" and owner.status == "active"
    assert owner.team_id == store.DEFAULT_TEAM_ID
    assert db.one("SELECT name FROM teams WHERE team_id=?", (store.DEFAULT_TEAM_ID,))["name"]
    for node in ("dev_old", "dev_mac"):
        assert db.one("SELECT member_id FROM devices WHERE node_id=?", (node,))["member_id"] == store.OWNER_MEMBER_ID
    # 再跑一次：不会把用户后来改绑的设备拉回来，也不会多插成员
    with db.write() as c:
        c.execute("UPDATE devices SET member_id=? WHERE node_id=?", ("mem_later", "dev_mac"))
    store.ensure_schema(db)
    assert db.one("SELECT member_id FROM devices WHERE node_id=?", ("dev_mac",))["member_id"] == "mem_later"
    assert db.one("SELECT COUNT(*) AS n FROM members")["n"] == 1


def test_migration_keeps_edited_owner(db):
    """M1 幂等：已经存在的 mem_owner（用户改过名字 / 换过角色）不被覆盖。"""
    store.ensure_schema(db)
    store.upsert_member(db, member_id=store.OWNER_MEMBER_ID, display_name="阿力", role="read")
    store.ensure_schema(db)
    m = store.get_member(db, store.OWNER_MEMBER_ID)
    assert m is not None and m.display_name == "阿力" and m.role == "read"


# ---------------------------------------------------------------- 成员与审计

def test_member_crud(db):
    """upsert_member 新建 / 只改给了的字段；list_members 按档位排序（write 在前）；set_status 记 left_at。"""
    store.ensure_schema(db)
    a = store.upsert_member(db, display_name="小李", role="write")
    assert a.member_id.startswith("mem_") and a.status == "active" and a.team_id == store.DEFAULT_TEAM_ID
    b = store.upsert_member(db, member_id=a.member_id, display_name="小李（改）")
    assert b.display_name == "小李（改）" and b.role == "write"  # 没传 role：不动
    assert store.get_member(db, a.member_id).display_name == "小李（改）"
    store.upsert_member(db, display_name="只读同事", role="read")
    order = [m.role for m in store.list_members(db)]
    assert order[0] == "write" and order.index("write") < order.index("read")
    assert [m.member_id for m in store.list_members(db, status="active")] == [m.member_id for m in store.list_members(db)]
    left = store.set_status(db, a.member_id, "left")
    assert left.status == "left" and left.left_at
    assert store.list_members(db, status="left") == [left]
    with pytest.raises(KeyError):
        store.set_status(db, "mem_nope", "active")
    with pytest.raises(ValueError):
        store.upsert_member(db, display_name="坏角色", role="boss")
    with pytest.raises(ValueError):
        store.set_status(db, a.member_id, "gone")


def test_audit_written_and_readable(db):
    """audit 是唯一写入口：写进去的行带团队号、能按时间倒序读出来；团队号可由成员反查。"""
    store.ensure_schema(db)
    m = store.upsert_member(db, display_name="小李", role="editor")
    aid = store.audit(db, "member.invite", member_id=m.member_id, device_id="dev_1", target="prj_1",
                      meta={"role": "editor"})
    assert aid.startswith("aud_")
    row = db.one("SELECT * FROM audit_events WHERE audit_id=?", (aid,))
    assert row["action"] == "member.invite" and row["member_id"] == m.member_id and row["device_id"] == "dev_1"
    assert row["target"] == "prj_1" and row["result"] == "ok" and row["team_id"] == store.DEFAULT_TEAM_ID
    store.audit(db, "team.admin", result="denied", team_id="tm_other", at=row["at"] + 1)
    got = store.list_audit(db, team_id=store.DEFAULT_TEAM_ID)
    assert [r["audit_id"] for r in got][0] == aid  # 只有本团队的、新的在前
    assert len(store.list_audit(db, team_id="tm_other")) == 1
    assert [r["action"] for r in store.list_audit(db, action="team.admin", team_id="tm_other")] == ["team.admin"]


# ---------------------------------------------------------------- Principal（T-111）

def test_claims_without_member_fall_back_to_owner():
    """单用户核零变化：claims 里没有 team_id / member_id（老令牌、0.6.1 载荷）就回落平面 A 的 local_owner(mem_owner)。"""
    p = resolve_from_claims({"host_id": "h_local", "device_id": "dev_1"})
    assert p.plane.value == "local_owner" and p.member_id == "mem_owner" and p.team_id is None
    assert p.device_id == "dev_1" and p.host_id == "h_local"
    assert resolve_from_claims(None).member_id == "mem_owner"
    assert resolve_from_claims({"member_id": "mem_x"}).plane.value == "local_owner"  # 只有一半：不猜，按平面 A 走


def test_claims_with_member_build_member_principal():
    """团队核：claims 带 team_id / member_id / device_id / role_default → 平面 B 的 team_member。"""
    p = resolve_from_claims({"team_id": "tm_local", "member_id": "mem_x", "device_id": "dev_1",
                             "role_default": "reviewer", "host_id": "h1", "display_name": "小李"})
    assert p.plane.value == "team_member" and p.team_id == "tm_local" and p.member_id == "mem_x"
    assert p.role_for("prj_1").value == "read"  # 旧 reviewer → read（迁移读取）
    assert p.display_name == "小李"
    guest = resolve_from_claims({"guest_scope": {"project_id": "prj_1"}, "host_id": "h2"})
    assert guest.plane.value == "guest" and guest.guest_scope == {"project_id": "prj_1"}


def test_claims_bad_member_state_and_wrong_core():
    """member_suspended / member_left / wrong_core 三个码都从主体解析这一处出来（下游不各自判）。"""
    base = {"team_id": "tm_local", "member_id": "mem_x", "role_default": "editor"}
    for status, code in (("suspended", "member_suspended"), ("left", "member_left")):
        with pytest.raises(GroupError) as e:
            resolve_from_claims({**base, "status": status})
        assert e.value.code == code
    with pytest.raises(GroupError) as e:
        resolve_from_claims({**base, "core_host": "aaaa"}, current_host="bbbb")
    assert e.value.code == "wrong_core"
    assert resolve_from_claims({**base, "core_host": "aaaa"}, current_host="aaaa").member_id == "mem_x"
    assert resolve_from_claims({**base, "core_host": "aaaa"}).member_id == "mem_x"  # 没给当前核：不拦


def test_tables_registered_with_group_owner():
    """登记制自检：14 张表的属主单元都是团队核 U26（不是过渡期的身份单元 U06），且登记了属主模块 / data 分类 / 建表处。
    devices 的 member_id 是登记外补的可空列（devices 仍属 U06 身份单元）。"""
    from pam.store import tables as T

    for name in GROUP_TABLES:
        t = T.face_of(name)
        assert t.owner == "U26", f"{name}: 属主单元应已迁到 U26，实际 {t.owner}"
        assert t.created_in, f"{name}: 没登记建表处"
        assert t.data in ("user", "share", "other"), name
    assert T.face_of("teams").data == "user" and T.face_of("projects").data == "share"
    assert T.face_of("share_links").data == "other"
    # 身份单元自己的表不受影响（devices 的 member_id 是团队成员绑定列，属主仍是 U06）
    assert T.face_of("devices").owner == "U06"
