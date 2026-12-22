# 邀请链接（Group 计划 §4.2 T-112；决策 D-02「邀请优先、30 分钟 TTL」）：生成 / 兑换 / 撤销。
# 语义（复用现有 pairing 语义，不另造一套）：
#   create_invite 现生成一枚 token（secrets.token_urlsafe(32)），库里只存它的 sha256（members.invite_sha），
#                 并预建一行 status='invited' 的成员；链接 30 分钟有效，role 就是兑换后拿到的角色。
#   redeem        一次性兑换：invited → active、写 invite_used_at、把设备绑到这个成员、写一条审计，
#                 全在 team/store.py 的一个写事务里（并发两次兑换只有一次改到行）。
#                 过期 → invite_expired，用过的 → invite_used，设备已在别的团队 → wrong_team，别的核签的 → wrong_core。
#   revoke        撤销还没兑换的邀请：status='revoked'，再兑换按 invite_expired 拒（链接不再有效）。
# 明文 token 只在 create_invite 的返回值里出现一次，之后库里查不到（丢了就重新生成）。
# 本文件不写 SQL：members / devices / audit_events 的写入全部走 team/store.py 与 identity/auth.py 的属主函数（X20）。
# 用法：
#   inv = create_invite(db, team_id="tm_local", role="editor", created_by="mem_owner")
#   inv["url"], inv["expires_at"]
#   m = redeem(db, inv["token"], device_id="dev_1", host_id=app.keys.host_id)
from __future__ import annotations

import hashlib
import secrets

from ..conf.config import url_scheme
from ..group_core.errors import GroupError
from ..store.db import now
from . import store
from .store import Membership

TTL_S = 1800  # 30 分钟（与 pairing 的 PAIRING_TTL_S 同一个数量级、同一个语义）
TOKEN_BYTES = 32  # token_urlsafe(32) ≈ 43 个字符，够抗猜


def _digest(token: str) -> str:
    """库里只存这个：token 的 sha256（和 auth 的令牌同一套，泄露库也拿不到链接）。"""
    return hashlib.sha256((token or "").encode()).hexdigest()


def _url(token: str) -> str:
    """深链：<scheme>://invite#<token>（scheme 随包，正式版 familiar）。端上认 invite 这条路就地兑换。"""
    return f"{url_scheme()}://invite#{token}"


def create_invite(db, *, team_id: str = store.DEFAULT_TEAM_ID, role: str = "write", ttl_s: int = TTL_S,
                  created_by: str | None = None, display_name: str = "") -> dict:
    """生成一枚邀请：返回 {token, url, expires_at, member_id}。库里只落 token 的哈希与预建的成员行（status=invited）。
    role 只能是 read | write（旧 6 角色按迁移表归一）；ttl_s ≤ 0 抛 ValueError（不留永不过期的链接）。"""
    from ..group_core.principal import tier_of

    tier = tier_of(role)
    if tier is None:
        raise ValueError(f"未知角色：{role}（只能是 {'/'.join(store.ROLES)}）")
    role = tier.value
    if int(ttl_s) <= 0:
        raise ValueError("邀请有效期必须大于 0 秒")
    token = secrets.token_urlsafe(TOKEN_BYTES)
    expires_at = now() + int(ttl_s)
    member = store.upsert_member(db, team_id=team_id, role=role, status="invited", display_name=display_name,
                                 invite_sha=_digest(token), invite_expires_at=expires_at, invited_by=created_by)
    store.audit(db, "member.invite", member_id=member.member_id, target=team_id,
                meta={"role": role, "ttl_s": int(ttl_s), "by": created_by})
    return {"token": token, "url": _url(token), "expires_at": expires_at, "member_id": member.member_id}


def peek(db, token: str) -> Membership | None:
    """按 token 看这枚邀请对应的成员行（不改任何状态；给「这个链接还有效吗」这类只读用）。"""
    row = db.one("SELECT * FROM members WHERE invite_sha=?", (_digest(token),)) if token else None
    return Membership.from_row(row) if row else None


def redeem(db, token: str, *, device_id: str, host_id: str = "") -> Membership:  # default-ok: 签发核：空=本机（单用户核）
    """兑换邀请（一次性）：激活成员、绑定设备、写审计。失败一律抛 GroupError：
    invite_expired（不存在 / 过期 / 被撤销）、invite_used（已兑换过）、
    member_suspended / member_left（这个成员身份当前不可用）、wrong_team（这台设备已属于别的团队）、
    wrong_core（这枚邀请是别的 Core 签的）。"""
    m = peek(db, token)
    if m is None:  # 令牌没登记过：当过期处理，不区分「从没存在」和「早就过期」（不泄露库里有没有）
        raise GroupError("invite_expired", "邀请链接不存在或已过期")
    if m.invite_used_at is not None or m.status == "active":
        raise GroupError("invite_used", f"成员 {m.member_id} 已经兑换过这枚邀请")
    if m.status == "suspended":
        raise GroupError("member_suspended")
    if m.status == "left":
        raise GroupError("member_left")
    if m.status == "revoked" or m.invite_revoked_at is not None:
        raise GroupError("invite_expired", "邀请链接已被撤销")
    if m.invite_expires_at is not None and m.invite_expires_at <= now():
        raise GroupError("invite_expired", f"邀请已于 {int(m.invite_expires_at)} 过期")

    dev = db.one("SELECT member_id FROM devices WHERE node_id=?", (device_id,)) if device_id else None
    if dev and dev["member_id"]:
        other = store.get_member(db, dev["member_id"])
        if other is not None and other.team_id != m.team_id:
            raise GroupError("wrong_team", f"设备 {device_id} 已属于团队 {other.team_id}")
    bound = str(m.meta.get("core_host") or "")
    if bound and host_id and bound != host_id:
        raise GroupError("wrong_core", f"邀请属于 {bound}，当前是 {host_id}")

    meta = {**m.meta, **({"core_host": host_id} if host_id else {})}
    if not store.redeem_invite(db, m.member_id, device_id=device_id, host_id=host_id, meta=meta):
        raise GroupError("invite_used", f"成员 {m.member_id} 已经兑换过这枚邀请")
    got = store.get_member(db, m.member_id)
    return got if got is not None else m


def revoke(db, token: str, *, by: str | None = None) -> bool:
    """撤销还没兑换的邀请（status='revoked'）。已兑换的、已撤销的、没这枚 token 的都返回 False（幂等、不报错）。"""
    m = peek(db, token)
    return bool(m is not None and store.revoke_invite(db, m.member_id, by=by))


__all__ = ["TTL_S", "create_invite", "peek", "redeem", "revoke"]
