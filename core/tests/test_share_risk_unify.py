# 算力共享三条风险统一处理（docs/design/share-risk-unify.md）的 Core 侧测试：
#   三本账对账（R-02）：分享方账（share_usage）为准，sync / usage 帧把用量带给中继，中继按它校正并回 usage.diff；
#   朋友自报档位（R-07）：分享方压到不高于第 3 档，各种怪档位也不能越过，不带档位的老客户端照常；
#   兑换方对账只拿「这台设备自己」的用量比，不再拿整份分享的合计。
# 中继（relay/share/worker.js）侧的校正与按来源限速，用 relay/share/e2e_local.sh、relay/share/e2e_ratelimit.sh 本地端到端验。
from __future__ import annotations

import asyncio
import time

import pytest
from share_fake_relay import FakeRelay
from test_compute_share import _friend_tiers, on, req, rpc, run_req, tiny_reply  # noqa: F401

from pam.model import model_gate
from pam.compute_share.store import Denied, day


# ---------- 分享方的账：快照 ----------
async def test_usage_snapshot_is_the_owner_ledger_per_share_and_member(on, fake_llm):  # noqa: F811
    svc = on.compute_share
    s = svc.create("", {"daily_tokens": 100_000, "total_tokens": 1_000_000})
    a, b = svc.store.redeem(s["share_id"], "dev-a"), svc.store.redeem(s["share_id"], "dev-b")
    await run_req(on, req(s["share_id"], a, rid="r1"))
    await run_req(on, req(s["share_id"], a, rid="r2"))
    await run_req(on, req(s["share_id"], b, rid="r3"))
    svc.store.add_usage(b, 40, 0, status="cancelled", estimated=True)  # 取消 / 出错的估算也在这本账里
    # 一条昨天的：计入累计，不计入今天
    on.db.conn.execute("INSERT INTO share_usage(member_id,day,prompt_tokens,completion_tokens,requests,last_at) VALUES(?,?,?,?,1,?)",
                       (a, "2020-01-01", 100, 100, time.time()))
    snap = svc.store.usage_snapshot(s["share_id"])
    assert snap["day"] == day() and snap["share_id"] == s["share_id"]
    assert snap["today"] == 3 * 15 + 40 and snap["total"] == 3 * 15 + 40 + 200
    assert snap["members"] == {a: {"today": 30, "total": 230}, b: {"today": 55, "total": 55}}
    assert snap["today"] == sum(m["today"] for m in snap["members"].values())


async def test_sync_frame_carries_usage_but_share_put_does_not(on, fake_llm):  # noqa: F811
    """sync 带分享方这边的用量（中继据此校正）；share.put 不带（它在请求在跑时也会发，不该触发校正）；老字段都还在（老中继照常认）。"""
    svc = on.compute_share
    s = svc.create("", {"daily_tokens": 100_000})
    mid = svc.store.redeem(s["share_id"], "dev-a")
    await run_req(on, req(s["share_id"], mid))
    [sh] = svc.sync_frame()["shares"]
    assert sh["usage"]["today"] == 15 and sh["usage"]["members"][mid] == {"today": 15, "total": 15}
    assert {"share_id", "code_hash", "pw", "mode", "scope", "allow", "limits", "kicked"} <= set(sh)
    assert "usage" not in svc.share_frame(svc.store.get(s["share_id"]))
    uf = svc.usage_frame()
    assert uf["t"] == "usage" and uf["shares"][0]["share_id"] == s["share_id"] and uf["shares"][0]["total"] == 15


# ---------- 一次性链接：第 2 台设备兑不进来，账上不多一条 ----------
async def test_one_shot_refusal_does_not_touch_the_ledger(on, fake_llm):  # noqa: F811
    """默认一次性（人数 1）：第 2 台设备兑换被拒后，分享方这本账（sync / usage 帧带给中继的那份）一点没变。"""
    svc, r = on.compute_share, rpc(on)
    s = await r.call("share.create", {})
    assert s["limits"]["max_members"] == 1
    first = svc.store.redeem(s["share_id"], "dev-a")
    await run_req(on, req(s["share_id"], first))
    snap = svc.store.usage_snapshot(s["share_id"])
    with pytest.raises(Denied) as e:
        svc.store.redeem(s["share_id"], "dev-b")
    assert e.value.status == 429 and "只给一台设备" in str(e.value)
    assert svc.store.usage_snapshot(s["share_id"]) == snap  # 中继收到的账没多出一个人
    assert svc.sync_frame()["shares"][0]["usage"] == snap
    assert len(svc.usage(s["share_id"])["member_usage"]) == 1


# ---------- 链路：周期发 usage 帧，收 usage.diff ----------
async def test_link_pushes_usage_and_records_relay_diff(on, fake_llm, monkeypatch):  # noqa: F811
    import pam.compute_share.link as lk

    monkeypatch.setattr(lk, "PING_S", 0.1)
    monkeypatch.setattr(lk, "USAGE_PUSH_S", 0.3)
    relay = FakeRelay()
    url = await relay.start()
    svc = on.compute_share
    svc.relays, svc.relay = [url], url
    s = svc.create("", {"daily_tokens": 100_000})
    mid = svc.store.redeem(s["share_id"], "dev-a")
    stop = asyncio.Event()
    link = asyncio.ensure_future(svc.link.run(stop))

    async def until(pred, secs=8.0):
        for _ in range(int(secs / 0.05)):
            if pred():
                return True
            await asyncio.sleep(0.05)
        return False

    try:
        assert await until(lambda: any(f["t"] == "sync" for f in relay.frames))
        sync = next(f for f in relay.frames if f["t"] == "sync")
        assert sync["shares"][0]["usage"]["total"] == 0  # 连上时就把这边的账带过去
        assert not any(f["t"] == "usage" for f in relay.frames)  # 没变化不重复发
        await run_req(on, req(s["share_id"], mid))  # 朋友代跑一次：账变了
        assert await until(lambda: any(f["t"] == "usage" for f in relay.frames))
        u = next(f for f in relay.frames if f["t"] == "usage")["shares"][0]
        assert (u["share_id"], u["today"], u["total"], u["members"][mid]) == (s["share_id"], 15, 15, {"today": 15, "total": 15})
        # 中继回报「我的计数不一样，已按你的校正」：记下来，usage.reconcile 里能看到
        await relay.push({"t": "usage.diff", "share_id": s["share_id"], "host": {"today": 15, "total": 15}, "relay": {"today": 9, "total": 12}})
        assert await until(lambda: s["share_id"] in svc.relay_diff)
        d = svc.relay_diff[s["share_id"]]
        assert d["diff"] == {"today": 6, "total": 3} and d["corrected"] is True
        rec = on.ledger.reconcile()
        assert rec["share_relay"]["connected"] is True
        [row] = rec["share_relay"]["corrected"]
        assert row["share_id"] == s["share_id"] and row["host"] == {"today": 15, "total": 15} and row["relay"] == {"today": 9, "total": 12}
        assert rec["ok"] is True  # 已校正的中继差额只是「发生过什么」，不让对账报警
    finally:
        stop.set()
        await asyncio.wait_for(link, 5)
        await relay.stop()


async def test_usage_diff_frames_from_a_bad_relay_are_ignored(on):
    svc = on.compute_share
    for bad in ({"t": "usage.diff"}, {"t": "usage.diff", "share_id": "x", "host": "no", "relay": 3}, {"t": "usage.diff", "share_id": "", "host": {}, "relay": {}}):
        svc.on_usage_diff(bad)
    assert svc.relay_diff == {}
    svc.on_usage_diff({"t": "usage.diff", "share_id": "x", "host": {"today": "7", "total": None}, "relay": {}})  # 缺项按 0，不抛
    assert svc.relay_diff["x"]["diff"] == {"today": 7, "total": 0}


def test_reconcile_share_relay_is_empty_without_module(app):
    rec = app.ledger.reconcile()
    assert rec["share_relay"]["corrected"] == [] and rec["ok"] is True


# ---------- 兑换方：对账拿这台设备自己的用量 ----------
async def test_reconcile_share_in_compares_device_usage_not_whole_share(app):
    from pam.store import ledger

    ledger.insert(app.db, role="chat", model="m", prompt=60, completion=40, session_id="", source="share_in", source_id="s1", origin="chat")
    items = {"items": [{"id": "s1", "type": "share", "name": "老王", "quota": {"usage": {"today": 5000, "total": 9000}, "device_usage": {"today": 100, "total": 100},
                                                                              "at": int(time.time())}}], "order": ["s1"]}
    app.model_sources._load = lambda: items  # 只读这一份
    [r] = app.ledger.reconcile()["share_in"]["relay_reported"]
    assert (r["today"], r["device_today"], r["ledger_today"]) == (5000, 100, 100)
    assert r["diff_today"] == 0  # 以前拿 5000（整份分享合计）去减，多人共用一个口令时永远对不上


# ---------- R-07：朋友自报的档位 ----------
async def test_weird_claimed_tiers_never_beat_third_tier(on, fake_llm):  # noqa: F811
    """怪档位（大小写、带空格、数字、数组、对象、空串）：认不出的按交办再压到第 3 档，不抛错、不越过上限。"""
    svc, r = on.compute_share, rpc(on)
    s = await r.call("share.create", {})
    mid = svc.store.redeem(s["share_id"], "dev1")
    seen = []

    async def hook(_m):
        seen.append(model_gate.priority())

    fake_llm.hook = hook
    for i, tier in enumerate(("USER", " user", 0, 1, ["user"], {"x": 1}, "", True)):
        out = await run_req(on, {**req(s["share_id"], mid, rid=f"w{i}"), "body": {"messages": [{"role": "user", "content": "你好"}], "pam_tier": tier}})
        assert out[-1]["t"] == "end", (tier, out)
    assert seen == [model_gate.SCHEDULED] * 8


async def test_tier_in_frame_top_level_is_ignored_and_old_clients_work(on, fake_llm):  # noqa: F811
    """档位只认请求体里的 pam_tier（relay 白名单过滤过的）；帧顶层带的不认。老客户端不带档位 = 按交办 → 第 3 档，照常能用。"""
    svc, r = on.compute_share, rpc(on)
    s = await r.call("share.create", {})
    mid = svc.store.redeem(s["share_id"], "dev1")
    seen = []

    async def hook(_m):
        seen.append(model_gate.priority())

    fake_llm.hook = hook
    out = await run_req(on, {**req(s["share_id"], mid, rid="t1"), "pam_tier": "user"})
    assert out[-1]["t"] == "end"
    out = await run_req(on, req(s["share_id"], mid, rid="t2"))  # 老客户端：什么都不带
    assert out[-1]["t"] == "end"
    assert seen == [model_gate.SCHEDULED, model_gate.SCHEDULED]


async def test_owner_own_tiers_stay_ahead_of_any_friend_claim(on, fake_llm):  # noqa: F811
    seen = await _friend_tiers(on, fake_llm, ("user", "delegated", "scheduled"))
    assert all(p > model_gate.DELEGATED > model_gate.USER for p in seen)  # 分享方自己的当面（1）和交办（2）永远排在朋友前面


def test_bad_share_max_tier_policy_falls_back_to_third_tier(monkeypatch):
    real = model_gate.pol
    monkeypatch.setattr(model_gate, "pol", lambda k, d: "不是档名" if k == "share_max_tier" else real(k, d))
    assert model_gate.friend_tier(model_gate.USER) == model_gate.SCHEDULED  # 策略写错也退回默认，不会变成「不设上限」


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
