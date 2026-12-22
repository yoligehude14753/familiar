# 邀请链接（Group 计划 §4.2 T-112）：生成 → 兑换（成员激活 + 设备绑定 + 审计）→ 撤销；
# 过期 / 复用 / 跨团队 / 别的核 四个错误码；撤销后兑换失败。只用 pam.store.db 在 tmp_path 里开库。
# 断言的重点：库里只有 token 的哈希；兑换是一次性的（并发条件 status='invited'）；设备与成员的绑定落库。
from __future__ import annotations

import pytest

from pam.group_core.errors import GroupError
from pam.store.db import DB
from pam.team import invite, store


@pytest.fixture
def db(tmp_path):
    d = DB(tmp_path / "pam.db")
    store.ensure_schema(d)
    yield d
    d.close()


def device(db, node_id: str, platform: str = "android") -> None:
    with db.write() as c:
        c.execute("INSERT INTO devices(node_id, platform, display_name, created_at) VALUES(?,?,?,?)",
                  (node_id, platform, "新手机", 1.0))


def code(fn, *a, **kw) -> str:
    with pytest.raises(GroupError) as e:
        fn(*a, **kw)
    return e.value.code


# ---------------------------------------------------------------- 生成

def test_create_invite_returns_link_and_stores_hash_only(db):
    """create_invite 返回 {token, url, expires_at, member_id}；库里只有 sha256，明文 token 一行都找不到。"""
    out = invite.create_invite(db, team_id=store.DEFAULT_TEAM_ID, role="write", ttl_s=1800, created_by="mem_owner")
    # 四个键是现在的契约（team/rpc.py 的 member.invite 直接把 member_id 交给端：a1fcdd0d「项目邀请直接返回对应成员标识，
    # 不再按姓名匹配」——端上拿它把人挂到项目成员上，不能靠显示名反查）。少了它端上就只能猜。
    assert set(out) == {"token", "url", "expires_at", "member_id"}
    token = out["token"]
    assert len(token) >= 40 and out["url"].endswith("#" + token)
    assert out["expires_at"] > 0
    m = invite.peek(db, token)
    assert m is not None and m.status == "invited" and m.role == "write" and m.invited_by == "mem_owner"
    assert out["member_id"] == m.member_id  # 返回的成员号就是库里预建的那一行
    assert m.invite_expires_at == out["expires_at"]
    assert token not in {r["invite_sha"] for r in db.all("SELECT invite_sha FROM members") if r["invite_sha"]}
    # 邀请本身留一条审计（动作名 + 角色，不记 token）
    actions = [r["action"] for r in store.list_audit(db)]
    assert "member.invite" in actions
    assert invite.peek(db, "not-a-token") is None
    with pytest.raises(ValueError):
        invite.create_invite(db, role="boss")
    with pytest.raises(ValueError):
        invite.create_invite(db, ttl_s=0)


# ---------------------------------------------------------------- 兑换

def test_redeem_activates_member_and_binds_device(db):
    """兑换：invited → active、写 invite_used_at、设备绑到该成员、写 member.join 审计。"""
    device(db, "dev_new")
    out = invite.create_invite(db, role="write", created_by="mem_owner")
    m = invite.redeem(db, out["token"], device_id="dev_new", host_id="h_local")
    assert m.status == "active" and m.invite_used_at and m.member_id != store.OWNER_MEMBER_ID
    assert db.one("SELECT member_id FROM devices WHERE node_id=?", ("dev_new",))["member_id"] == m.member_id
    assert "member.join" in [r["action"] for r in store.list_audit(db)]
    # 设备行还不存在也能绑：兑换顺手把它建出来（同一件事）
    out2 = invite.create_invite(db, role="viewer")
    m2 = invite.redeem(db, out2["token"], device_id="dev_second", host_id="h_local")
    assert db.one("SELECT member_id FROM devices WHERE node_id=?", ("dev_second",))["member_id"] == m2.member_id


def test_redeem_twice_is_invite_used(db):
    """一次性：同一枚 token 第二次兑换回 invite_used；被用过的那一行状态不会退回去。"""
    device(db, "dev_new")
    out = invite.create_invite(db, role="write")
    first = invite.redeem(db, out["token"], device_id="dev_new")
    assert code(invite.redeem, db, out["token"], device_id="dev_new") == "invite_used"
    assert store.get_member(db, first.member_id).status == "active"
    assert len([r for r in store.list_audit(db) if r["action"] == "member.join"]) == 1


def test_redeem_expired(db):
    """过期回 invite_expired；库里那一行还是 invited，不会被当成用过。"""
    out = invite.create_invite(db, role="write", ttl_s=60)
    with db.write() as c:
        c.execute("UPDATE members SET invite_expires_at=? WHERE invite_sha=?",
                  (1.0, invite._digest(out["token"])))
    assert code(invite.redeem, db, out["token"], device_id="dev_late") == "invite_expired"
    assert invite.peek(db, out["token"]).status == "invited"
    assert code(invite.redeem, db, "garbage-token", device_id="dev_late") == "invite_expired"


def test_redeem_wrong_team(db):
    """这台设备已经属于别的团队：回 wrong_team，不把成员和设备硬并过去。"""
    store.ensure_schema(db)  # M1 造出 mem_owner（team_id = tm_local）
    device(db, "dev_owner")
    db.one("SELECT 1")  # 读一次，确认库还在
    store.bind_devices_member_in(db)  # M2：把 dev_owner 绑给 mem_owner
    out = invite.create_invite(db, team_id="tm_other", role="write")
    assert code(invite.redeem, db, out["token"], device_id="dev_owner") == "wrong_team"
    assert invite.peek(db, out["token"]).status == "invited"


def test_redeem_wrong_core(db):
    """邀请被拿到另一台团队核上兑换：回 wrong_core（one-core-per-user），不静静换核。"""
    device(db, "dev_x")
    out = invite.create_invite(db, role="write")
    m = invite.peek(db, out["token"])
    store.upsert_member(db, member_id=m.member_id, meta={"core_host": "core_a"})
    assert code(invite.redeem, db, out["token"], device_id="dev_x", host_id="core_b") == "wrong_core"
    assert invite.redeem(db, out["token"], device_id="dev_x", host_id="core_a").status == "active"


def test_redeem_member_suspended_or_left(db):
    """成员身份被挂起 / 已离开：兑换被拒（member_suspended / member_left），成员行原样保留。"""
    out = invite.create_invite(db, role="write")
    m = invite.peek(db, out["token"])
    store.set_status(db, m.member_id, "suspended")
    assert code(invite.redeem, db, out["token"], device_id="dev_1") == "member_suspended"
    store.set_status(db, m.member_id, "left")
    assert code(invite.redeem, db, out["token"], device_id="dev_1") == "member_left"


# ---------------------------------------------------------------- 撤销

def test_revoke_blocks_redeem(db):
    """撤销后兑换失败（invite_expired），且撤销是幂等的：第二次、撤销已兑换的都回 False。"""
    out = invite.create_invite(db, role="write")
    assert invite.revoke(db, out["token"], by="mem_owner") is True
    assert invite.peek(db, out["token"]).status == "revoked"
    assert code(invite.redeem, db, out["token"], device_id="dev_1") == "invite_expired"
    assert invite.revoke(db, out["token"]) is False
    assert invite.revoke(db, "no-such-token") is False
    assert "member.invite_revoke" in [r["action"] for r in store.list_audit(db)]
    # 已兑换的邀请撤销不了（成员照常是 active）
    device(db, "dev_ok")
    out2 = invite.create_invite(db, role="write")
    m = invite.redeem(db, out2["token"], device_id="dev_ok")
    assert invite.revoke(db, out2["token"]) is False
    assert store.get_member(db, m.member_id).status == "active"
