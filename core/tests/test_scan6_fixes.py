# 全量扫描·核心 6（claude/scan-core-6-browser-identity）的四组根治修复的回归：
# G1 共享算力的写类接口一律只给本人设备（create / update / delete 以前漏了）；
# G2 共享算力一个请求只记一次账（记完才发 end，发 end 时断线不能再记一遍）；
# G3 刷新令牌认领与作废是同一句 SQL（并发两次刷新只有一次签发）；
# G4 听写登记跟着识别那一路一起收尾（连接不断也不无限累积）。
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc
from pam.identity.auth import AuthError
from pam.voice import service as voice_service
from pam.voice.service import Dictation, VoiceService


@pytest.fixture(autouse=True)
def tiny_reply(monkeypatch):
    monkeypatch.setattr("pam.compute_share.forward.MIN_REPLY", 1)


@pytest.fixture
def on(app, monkeypatch):
    app.modules.set("compute_share", True)
    monkeypatch.setattr(app.compute_share, "model_ready", lambda: True)
    monkeypatch.setattr(app.compute_share, "machine_slots", lambda: 8)
    return app


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def conn(who):
    return SimpleNamespace(who=who, platform=who.get("platform") or "", node_ids=set(), public=False, origin=None)


OWNER = {"node_id": "mac-1", "platform": "macos", "display_name": "mac"}
INTERNAL = {"node_id": "script-1", "platform": "web", "internal": True}
CORE = {"node_id": "core-1", "platform": "core"}


# ---------- G1 ----------
@pytest.mark.parametrize("method,params", [
    ("share.create", {"mode": "unlimited"}),
    ("share.update", {"share_id": "s_none", "label": "x"}),
    ("share.delete", {"share_id": "s_none"}),
])
async def test_share_write_routes_are_owner_device_only(on, method, params):
    r = rpc(on)
    for who in (INTERNAL, CORE):
        with pytest.raises(RpcError) as e:
            await r.call(method, params, conn(who))
        assert e.value.code in ("forbidden", "denied"), (method, who)
    try:  # 本人设备过了身份这一关（后面各接口自己的参数 / 不存在的失败不算）
        await r.call(method, params, conn(OWNER))
    except RpcError as e:
        assert e.code != "forbidden"
    except Exception:  # noqa: BLE001
        pass


async def test_share_create_by_internal_login_leaves_no_share(on):
    with pytest.raises(RpcError):
        await rpc(on).call("share.create", {"mode": "unlimited"}, conn(INTERNAL))
    assert on.compute_share.store.all() == []


# ---------- G2 ----------
async def test_usage_recorded_once_when_link_drops_while_sending_end(on):
    svc = on.compute_share
    s = svc.create("", {"total_tokens": 1_000_000})
    mid = svc.store.redeem(s["share_id"], "abcdefghijklmnop")
    sent: list[dict] = []

    async def send(f):
        if f["t"] == "end":
            raise ConnectionError("link dropped")
        sent.append(f)

    frame = {"t": "req", "id": "r1", "share_id": s["share_id"], "member_id": mid, "body": {"messages": [{"role": "user", "content": "你好"}]}}
    await svc.forward.handle("r1", frame, send)
    row = on.db.one("SELECT SUM(requests) AS n FROM share_usage WHERE member_id=?", (mid,))
    assert row["n"] == 1  # 去掉 settled 标记会是 2：记完账后发 end 抛错，出错分支又按估算记一遍


async def test_normal_request_still_recorded_once_and_end_sent(on):
    svc = on.compute_share
    s = svc.create("", {"total_tokens": 1_000_000})
    mid = svc.store.redeem(s["share_id"], "abcdefghijklmnop")
    out: list[dict] = []

    async def send(f):
        out.append(f)

    frame = {"t": "req", "id": "r2", "share_id": s["share_id"], "member_id": mid, "body": {"messages": [{"role": "user", "content": "你好"}]}}
    await svc.forward.handle("r2", frame, send)
    assert out[-1]["t"] == "end"
    assert on.db.one("SELECT SUM(requests) AS n FROM share_usage WHERE member_id=?", (mid,))["n"] == 1


# ---------- G3 ----------
def _login(app, node="n1"):
    return app.auth.login(node, "android", "phone", local=True)


async def test_refresh_token_is_claimed_atomically(app, monkeypatch):
    out = _login(app)
    rt = out["refresh_token"]
    stale = app.auth._row(rt, "refresh")
    first = app.auth.refresh(rt, "n1")
    assert first["refresh_token"] != rt
    # 并发里「后到的那一次」已经读过 revoked=0 的旧行才轮到写：模拟这个交错
    monkeypatch.setattr(app.auth, "_row", lambda token, kind: stale)
    with pytest.raises(AuthError) as e:
        app.auth.refresh(rt, "n1")
    assert e.value.code == "unauthorized"
    live = app.db.one("SELECT COUNT(*) AS n FROM auth_tokens WHERE node_id='n1' AND kind='refresh' AND revoked=0")["n"]
    assert live == 1  # 只有第一次签的那枚还活着


async def test_refresh_normal_rotation_still_works(app):
    out = _login(app)
    a = app.auth.refresh(out["refresh_token"], "n1")
    b = app.auth.refresh(a["refresh_token"], "n1")
    assert app.auth.check_access(b["access_token"])["node_id"] == "n1"
    with pytest.raises(AuthError):
        app.auth.refresh(out["refresh_token"], "n1")  # 用过的不能再用


# ---------- G4 ----------
class _Stream:
    def __init__(self, closed=False):
        self.closed, self.error = closed, "idle" if closed else None

    def close(self):
        self.closed = True


def _svc_with(*streams):
    svc = VoiceService(SimpleNamespace())
    owner = object()
    for s in streams:
        d = Dictation(svc, owner, 16000, None)
        d.stream = s
        svc.dictations[d.id] = d
    return svc


def test_prune_drops_closed_dictation_after_grace_and_keeps_live_ones(monkeypatch):
    live, dead = _Stream(), _Stream(closed=True)
    svc = _svc_with(live, dead)
    t = [1000.0]
    monkeypatch.setattr(voice_service.time, "monotonic", lambda: t[0])
    svc.prune()
    assert len(svc.dictations) == 2  # 刚收尾：留着，端上晚点 finish 还能收到「空闲超时」
    t[0] += voice_service.PRUNE_GRACE_S + 1
    svc.prune()
    assert [d.stream for d in svc.dictations.values()] == [live]


def test_open_dictation_prunes_leaked_entries(monkeypatch):
    svc = _svc_with(_Stream(closed=True))
    t = [0.0]
    monkeypatch.setattr(voice_service.time, "monotonic", lambda: t[0])
    svc.prune()
    t[0] += voice_service.PRUNE_GRACE_S + 1
    monkeypatch.setattr(voice_service, "get_stream_asr", lambda app: SimpleNamespace(open=lambda *a, **k: _Stream()))
    svc.open_dictation(SimpleNamespace(send=None), 16000)
    assert len(svc.dictations) == 1
