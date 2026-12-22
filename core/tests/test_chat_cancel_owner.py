# B6 → B2 收口（A1）：chat.cancel 补 owner / epoch / lease 校验（和 chat.stream 同一处判据，_require_session_owner）。
# 验证：1 另一台 Familiar 停别人的会话被拒（owner_changed），本机那一轮没被动
#       2 持有者自己带对 epoch 能停（真的走到本机 cancel）
#       3 迟到 epoch / 不带 epoch / 租约过期都算 owner_changed；owner 是云端时谁都能停
#       4 本机设备、本机进程调用不受影响（这条校验只挡混合模式对端）
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc

PEER_OWN = {"node_id": "mac-1", "platform": "core"}  # 会话持有者这台 Familiar
PEER_OTHER = {"node_id": "mac-2", "platform": "core"}  # 另一台
DEVICE = {"node_id": "phone-1", "platform": "ios"}  # 用户自己的手机


def rpc(app):
    return Rpc(app, lambda coro: asyncio.ensure_future(coro))


def conn(who):
    return SimpleNamespace(who=who, platform=who.get("platform") or "", node_ids=set(), public=False, origin=None)


def own(app, sid, owner, epoch=3, lease=60.0):
    with app.db.write() as c:
        c.execute("INSERT INTO session_owner(session_id,owner,epoch,lease_until) VALUES(?,?,?,?)",
                  (sid, owner, epoch, time.time() + lease))


@pytest.fixture
def stops(app, monkeypatch):
    """本机 cancel 被调到几次、停的是哪个会话：校验挡住的调用不该走到这里。"""
    seen: list[str] = []

    def cancel(sid, how="user"):
        seen.append(sid)
        return True

    monkeypatch.setattr(app.agent, "cancel", cancel)
    return seen


async def test_other_peer_cannot_stop_someone_elses_session(app, stops):
    sid = app.session_store.new_session("side")
    own(app, sid, PEER_OTHER["node_id"], epoch=3)  # 这张被另一台持有
    with pytest.raises(RpcError) as e:
        await rpc(app).call("chat.cancel", {"session_id": sid, "owner_epoch": 3}, conn(PEER_OWN))
    assert e.value.code == "owner_changed" and stops == []  # 本机那一轮没被动


async def test_owner_peer_stops_its_own_session(app, stops):
    sid = app.session_store.new_session("side")
    own(app, sid, PEER_OWN["node_id"], epoch=3)
    out = await rpc(app).call("chat.cancel", {"session_id": sid, "owner_epoch": 3}, conn(PEER_OWN))
    assert out["how"] == "user" and out["stopped"] is True and stops == [sid]  # 真的走到本机 cancel


@pytest.mark.parametrize("params", [{"owner_epoch": 2}, {}, {"owner_epoch": None}], ids=["stale", "missing", "null"])
async def test_peer_with_wrong_or_missing_epoch_is_refused(app, stops, params):
    sid = app.session_store.new_session("side")
    own(app, sid, PEER_OWN["node_id"], epoch=3)
    with pytest.raises(RpcError) as e:
        await rpc(app).call("chat.cancel", {"session_id": sid, **params}, conn(PEER_OWN))
    assert e.value.code == "owner_changed" and stops == []


async def test_expired_lease_is_refused_even_for_the_owner(app, stops):
    sid = app.session_store.new_session("side")
    own(app, sid, PEER_OWN["node_id"], epoch=3, lease=-1)  # 租约已经过期（云端该把会话收回来）
    with pytest.raises(RpcError) as e:
        await rpc(app).call("chat.cancel", {"session_id": sid, "owner_epoch": 3}, conn(PEER_OWN))
    assert e.value.code == "owner_changed" and stops == []


async def test_cloud_owned_session_can_be_stopped_by_any_peer(app, stops):
    sid = app.session_store.new_session("side")
    own(app, sid, "cloud")
    out = await rpc(app).call("chat.cancel", {"session_id": sid}, conn(PEER_OTHER))
    assert out["how"] == "user" and stops == [sid]  # 那一轮不归任何 Familiar，谁都能停


async def test_local_device_and_in_process_calls_are_not_gated(app, stops):
    """本机端不受影响：会话记在别的 Familiar 名下，用户自己的手机点停止照旧（不带 owner_epoch 也行）。"""
    sid = app.session_store.new_session("side")
    own(app, sid, PEER_OTHER["node_id"], epoch=3)
    assert (await rpc(app).call("chat.cancel", {"session_id": sid}, conn(DEVICE)))["how"] == "user"
    assert (await rpc(app).call("chat.cancel", {"session_id": sid}, None))["how"] == "user"  # 进程内（命令行 / 清空对话）
    assert stops == [sid, sid]
