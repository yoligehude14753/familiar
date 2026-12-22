# 共享算力·分享方的成员与扣费（share 包第 1 块）：中继等回话超时撤掉刚建的成员（G-D27-43）、朋友删掉共享来源后标「已退出」并放出名额（T-260）、
# 排队中被取消 / 上游出错没回出字不扣朋友额度（T-263）、本机没有能分享出去的模型时不让建分享、请求直接回原因（T-262）。
# 跑：uv run pytest tests/test_share_lifecycle.py；不连网（假中继、假上游都在 127.0.0.1）。
from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp import web

from pam.model import model_gate
from pam.conf.config import Provider
from pam.model.llm import LLMClient
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

from share_fake_relay import FakeRelay


@pytest.fixture
def on(app, monkeypatch):
    app.modules.set("compute_share", True)
    monkeypatch.setattr("pam.compute_share.forward.MIN_REPLY", 1)
    monkeypatch.setattr(app.compute_share, "model_ready", lambda: True)
    return app


def req(sid, mid, rid="r1", **body):
    return {"t": "req", "id": rid, "share_id": sid, "member_id": mid, "body": {"messages": [{"role": "user", "content": "你好"}], **body}}


def used(app, sid) -> int:
    return app.compute_share.store.used(sid)[1]


def requests_of(app, mid) -> int:
    return app.db.one("SELECT COALESCE(SUM(requests),0) AS n FROM share_usage WHERE member_id=?", (mid,))["n"]


# ---------- G-D27-43：中继等回话超时，不留占名额的空成员 ----------
async def test_redeem_cancel_after_relay_timeout_drops_fresh_member(on):
    svc = on.compute_share
    s = svc.create("", {"total_tokens": 1000, "max_members": 1})
    ok = await svc.on_redeem({"id": "rd1", "share_id": s["share_id"], "device_id": "deva"})
    assert ok["t"] == "redeem.ok" and svc.store.seated(s["share_id"]) == 1
    svc.on_redeem_cancel({"t": "redeem.cancel", "id": "rd1"})
    assert svc.store.usage(s["share_id"]) == []  # 刚建的成员撤掉了
    other = await svc.on_redeem({"id": "rd2", "share_id": s["share_id"], "device_id": "devb"})
    assert other["t"] == "redeem.ok"  # 名额没被空成员占着；一次性链接也不算被用掉（那次兑换没发生）


async def test_redeem_cancel_keeps_member_who_was_already_in(on):
    svc = on.compute_share
    s = svc.create("", {"total_tokens": 1000})
    first = await svc.on_redeem({"id": "rd1", "share_id": s["share_id"], "device_id": "deva"})
    again = await svc.on_redeem({"id": "rd2", "share_id": s["share_id"], "device_id": "deva"})  # 同一台设备重新兑换
    svc.on_redeem_cancel({"id": "rd2"})
    assert again["member_id"] == first["member_id"] and len(svc.store.usage(s["share_id"])) == 1
    svc.on_redeem_cancel({"id": "nope"})  # 对不上的不出错


# ---------- T-260：朋友删掉共享来源 → 已退出、放出并发名额；一次性链接已经用掉，不再给第二台设备 ----------
async def test_leave_marks_left_and_one_shot_link_stays_used_up(on):
    svc = on.compute_share
    s = svc.create("", {"total_tokens": 1000, "max_members": 1})
    sid = s["share_id"]
    mid = (await svc.on_redeem({"id": "a", "share_id": sid, "device_id": "deva"}))["member_id"]
    full = await svc.on_redeem({"id": "b", "share_id": sid, "device_id": "devb"})
    assert full["t"] == "redeem.err" and full["status"] == 429
    svc.on_leave({"t": "member.leave", "share_id": sid, "member_id": mid})
    sm = svc.summary(svc.store.get(sid))
    assert sm["members"] == 0 and sm["left"] == 1 and sm["removed"]["members"] == 1
    row = svc.usage(sid)["member_usage"][0]
    assert row["left_at"] and not row["kicked_at"]
    svc.on_leave({"t": "member.leave", "share_id": sid, "member_id": mid})  # 中继补发：重复转告不出错
    # 座位空了，但这条链接已经用掉：第 2 台设备仍然进不来（以前这里会放行，同一个链接被两台设备用）
    other = await svc.on_redeem({"id": "c", "share_id": sid, "device_id": "devb"})
    assert other["t"] == "redeem.err" and other["status"] == 429 and "只给一台设备" in other["error"]
    assert svc.store.seated(sid) == 0 and svc.store.claimed_by_others(sid, "devb") is True
    # 退出的是原来那台设备：它自己回来照旧，还是原来的成员、用量接着记
    back = await svc.on_redeem({"id": "d", "share_id": sid, "device_id": "deva"})
    assert back["t"] == "redeem.ok" and back["member_id"] == mid
    assert next(m for m in svc.usage(sid)["member_usage"] if m["member_id"] == mid)["left_at"] is None


async def test_left_member_requests_are_refused(on):
    svc = on.compute_share
    s = svc.create("", {"total_tokens": 1000})
    mid = svc.store.redeem(s["share_id"], "deva")
    svc.on_leave({"share_id": s["share_id"], "member_id": mid})
    out: list[dict] = []

    async def send(f):
        out.append(f)

    await svc.forward.handle("r1", req(s["share_id"], mid), send)
    assert out[0]["t"] == "err" and "退出" in out[0]["error"] and used(on, s["share_id"]) == 0


async def test_relay_frames_reach_host_over_link(on):
    """member.leave、redeem.cancel 经中继连接转到分享方。"""
    relay = FakeRelay()
    url = await relay.start()
    svc = on.compute_share
    svc.relay = url
    stop = asyncio.Event()
    link = asyncio.ensure_future(svc.link.run(stop))
    try:
        s = svc.create("", {"total_tokens": 1000})
        for _ in range(100):
            if svc.link.connected:
                break
            await asyncio.sleep(0.05)
        mid = svc.store.redeem(s["share_id"], "deva")
        await relay.push({"t": "member.leave", "share_id": s["share_id"], "member_id": mid})
        fresh = await svc.on_redeem({"id": "rx", "share_id": s["share_id"], "device_id": "devb"})
        await relay.push({"t": "redeem.cancel", "id": "rx"})
        for _ in range(100):
            rows = {m["member_id"]: m for m in svc.store.usage(s["share_id"])}
            if rows.get(mid, {}).get("left_at") and fresh["member_id"] not in rows:
                break
            await asyncio.sleep(0.05)
        assert rows[mid]["left_at"] and fresh["member_id"] not in rows
    finally:
        stop.set()
        await link
        await relay.stop()


# ---------- T-263：排队中被取消、上游出错没回出字，不扣朋友额度 ----------
async def _upstream(mode: str):
    async def chat(r: web.Request):
        if mode == "fail":
            return web.json_response({"error": {"message": "boom"}}, status=500)
        if mode == "slow":
            await asyncio.sleep(30)
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(r)
        await resp.write(f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'content': '好'}}]}, ensure_ascii=False)}\n\n".encode())
        await resp.write(b'data: {"choices":[],"usage":{"prompt_tokens":30,"completion_tokens":20}}\n\ndata: [DONE]\n\n')
        await resp.write_eof()
        return resp

    a = web.Application()
    a.router.add_post("/v1/chat/completions", chat)
    runner = web.AppRunner(a)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/v1"


async def _real_llm(app, mode):
    runner, base = await _upstream(mode)
    prov = Provider(name="strata-local", base_url=base, models=["*"], concurrency=1)
    app.cfg.providers = [prov]
    app.cfg.probe_ttl_s = 0
    app.cfg.max_retries = 0
    app.llm = LLMClient(app.cfg)
    app.compute_share.shared_cap = 1  # 只有 1 个名额时默认不分（HOST_SOLO）；这里验排队与计费，按写了 max_shared_concurrency = 1 跑
    return runner, prov


async def test_cancel_while_queued_is_not_charged(on):
    runner, prov = await _real_llm(on, "ok")
    svc = on.compute_share
    try:
        s = svc.create("", {"total_tokens": 100_000})
        mid = svc.store.redeem(s["share_id"], "deva")
        hold = await on.llm.gate.acquire(prov, model_gate.SCHEDULED)  # 分享方自己的活占着唯一的名额
        out: list[dict] = []

        async def send(f):
            out.append(f)

        t = asyncio.ensure_future(svc.forward.handle("q1", req(s["share_id"], mid, pam_tier="background"), send))
        await asyncio.sleep(0.3)
        assert not t.done()  # 在分享方的调度里排队
        t.cancel()  # 朋友停了
        with pytest.raises(asyncio.CancelledError):
            await t
        assert used(on, s["share_id"]) == 0 and requests_of(on, mid) == 0
        on.llm.gate.release(prov, hold)
        await svc.forward.handle("q2", req(s["share_id"], mid), send)  # 真跑完的照常按上游 usage 记
        assert used(on, s["share_id"]) == 50
    finally:
        await on.llm.aclose()
        await runner.cleanup()


async def test_cancel_after_started_is_still_charged(on):
    runner, _prov = await _real_llm(on, "slow")
    svc = on.compute_share
    try:
        s = svc.create("", {"total_tokens": 100_000})
        mid = svc.store.redeem(s["share_id"], "deva")

        async def send(f):
            pass

        t = asyncio.ensure_future(svc.forward.handle("s1", req(s["share_id"], mid), send))
        await asyncio.sleep(0.3)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        assert used(on, s["share_id"]) > 0  # 已经交给模型在算：按输入估算记
    finally:
        await on.llm.aclose()
        await runner.cleanup()


async def test_upstream_error_without_output_is_not_charged(on):
    runner, _prov = await _real_llm(on, "fail")
    svc = on.compute_share
    try:
        s = svc.create("", {"total_tokens": 100_000})
        mid = svc.store.redeem(s["share_id"], "deva")
        out: list[dict] = []

        async def send(f):
            out.append(f)

        await svc.forward.handle("e1", req(s["share_id"], mid), send)
        assert out[-1]["t"] == "err" and out[-1]["status"] == 502
        assert used(on, s["share_id"]) == 0 and requests_of(on, mid) == 0
    finally:
        await on.llm.aclose()
        await runner.cleanup()


# ---------- T-262：本机没有能分享出去的模型 ----------
async def test_no_model_blocks_create_and_refuses_requests(app):
    app.modules.set("compute_share", True)
    svc = app.compute_share
    app.cfg.providers = []
    assert svc.model_ready() is False and svc.listing()["host"]["model_ready"] is False
    with pytest.raises(RpcError) as e:
        await Rpc(app, background=lambda c: None).call("share.create", {"limits": {"total_tokens": "10M"}})
    assert e.value.code == "bad_request" and "没有能分享出去的模型" in str(e.value)
    # 朋友分享给我的来源不算这台电脑的模型
    app.cfg.providers = [Provider(name="share:老王#s1", base_url="http://127.0.0.1:9/share/v1", models=["*"], user=True)]
    assert svc.model_ready() is False
    # 建分享时有模型、后来没了：朋友的请求立刻回原因，不扣额度
    app.cfg.providers = [Provider(name="strata-local", base_url="http://127.0.0.1:9/v1", models=["*"])]
    assert svc.model_ready() is True
    s = svc.create("", {"total_tokens": 1000})
    mid = svc.store.redeem(s["share_id"], "deva")
    app.cfg.providers = []
    out: list[dict] = []

    async def send(f):
        out.append(f)

    await svc.forward.handle("n1", req(s["share_id"], mid), send)
    assert out == [{"t": "err", "id": "n1", "status": 502, "error": "分享方这台电脑现在没有能用的模型", "code": "no_model"}] and used(app, s["share_id"]) == 0


def test_friend_is_told_sharer_has_no_model():
    """中继把分享方 502 的原话带给朋友：朋友那边说「分享方那台电脑没有能用的模型」，不笼统说出错了。"""
    from pam.compute_share.forward import NO_MODEL
    from pam.model.model_errors import explain, share_kind

    said = json.dumps({"error": {"code": "owner_error", "message": NO_MODEL, "reason": "no_model", "type": "familiar_share"}}, ensure_ascii=False)
    assert share_kind(said) == "share_owner_no_model" and "没有能用的模型" in explain(said)["message"]
    other = json.dumps({"error": {"code": "owner_error", "message": "分享方的模型暂时不可用", "type": "familiar_share"}}, ensure_ascii=False)
    assert share_kind(other) == "share_owner_error"


# ---------- T-266：分享创建后能改、上限一致 ----------
async def test_people_cap_is_ten_everywhere(on):
    svc = on.compute_share
    with pytest.raises(ValueError, match="最多 10 人"):
        svc.create("", {"max_members": 11})
    assert svc.listing()["host"]["max_members"] == 10
    devs = [f"dev{chr(97 + i)}" + "a" * 12 for i in range(11)]
    svc.create("", {}, "quota", "direct", devs[:10])  # 10 个可以
    with pytest.raises(ValueError, match="最多 10 个"):
        svc.create("", {}, "quota", "direct", devs)
    s = svc.create("", {"max_members": 10})
    with pytest.raises(ValueError):
        svc.update(s["share_id"], None, {"max_members": 12})
    # 以前建的超过上限的分享：改别的项不拦
    on.db.conn.execute("UPDATE share_shares SET limits=json_set(limits,'$.max_members',20) WHERE share_id=?", (s["share_id"],))
    assert svc.update(s["share_id"], "改备注", None)["label"] == "改备注"


async def test_expired_share_can_be_extended(on):
    svc = on.compute_share
    s = svc.create("", {"total_tokens": 1000, "expires_at": 9e12})
    mid = svc.store.redeem(s["share_id"], "deva")
    on.db.conn.execute("UPDATE share_shares SET limits=json_set(limits,'$.expires_at',1) WHERE share_id=?", (s["share_id"],))
    assert svc.store.get(s["share_id"])["status"] == "expired"
    with pytest.raises(ValueError, match="新的到期时间"):
        svc.update(s["share_id"], "只改备注", None)
    import time
    u = svc.update(s["share_id"], None, {"expires_at": time.time() + 86400})
    assert u["status"] == "active" and svc.store.check(s["share_id"], mid)


async def test_removed_device_cannot_be_added_back(on):
    svc = on.compute_share
    a, b = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
    s = svc.create("", {}, "unlimited", "direct", [a, b])
    svc.store.redeem(s["share_id"], a)
    svc.update(s["share_id"], None, None, allow=[b])  # 去掉 a：移出
    with pytest.raises(ValueError, match="加回来也不能再用"):
        svc.update(s["share_id"], None, None, allow=[a, b])
    assert svc.update(s["share_id"], None, None, allow=[b, "cccccccccccccccc"])["allow"] == [b, "cccccccccccccccc"]  # 加新的人照常


async def test_label_and_display_name_editable(on):
    svc = on.compute_share
    s = svc.create("旧备注", {"total_tokens": 1000}, display_name="旧署名")
    u = svc.update(s["share_id"], "新备注", None, display_name="新署名")
    assert u["label"] == "新备注" and u["display_name"] == "新署名"
    assert svc.share_frame(svc.store.get(s["share_id"]))["label"] == "新署名"  # 署名同步给中继


# ---------- T-268：只设总量、跨 0 点 ----------
async def test_total_only_share(on):
    """只设总量（没有每天上限）：每天不拦，用到总量就停，说的是总额度用完"""
    svc = on.compute_share
    s = svc.create("", {"total_tokens": 1000})
    assert s["limits"]["daily_tokens"] is None and svc.sync_frame()["shares"][0]["limits"]["daily_tokens"] is None
    mid = svc.store.redeem(s["share_id"], "deva")
    share = svc.store.get(s["share_id"])
    assert svc.store.room(share) == 1000
    svc.store.add_usage(mid, 600, 300)
    assert svc.store.room(share) == 100
    svc.store.add_usage(mid, 50, 50)
    out: list[dict] = []

    async def send(f):
        out.append(f)

    await svc.forward.handle("t1", req(s["share_id"], mid), send)
    assert out[0]["status"] == 429 and "总额度已用完" in out[0]["error"] and out[0]["code"] == "total_limit"


async def test_daily_limit_resets_after_midnight(on, monkeypatch):
    """每天上限按北京时间 0 点换天：今天用满了 429，挪到明天（now 和 time.time 一起挪）就又能用"""
    import time as _time

    from pam.compute_share import store as st

    svc = on.compute_share
    s = svc.create("", {"daily_tokens": 500, "total_tokens": 100_000})
    mid = svc.store.redeem(s["share_id"], "deva")
    base = _time.time()
    svc.store.add_usage(mid, 300, 200)
    with pytest.raises(st.Denied, match="今天的额度已用完"):
        svc.store.room(svc.store.get(s["share_id"]))
    later = base + 86400
    monkeypatch.setattr(st, "now", lambda: later)
    monkeypatch.setattr(_time, "time", lambda: later)
    assert svc.store.used(s["share_id"]) == (0, 500)  # 今天从 0 算，累计照旧
    assert svc.store.room(svc.store.get(s["share_id"])) == 500
