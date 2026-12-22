# 真分享方 Core（compute_share 模块 + 真 LLMClient）连真共享算力中继（wrangler dev 或线上），兑换方用 relay/share/ref_client.py 签名：
# 上线 → 错口令 403 → 兑换 → 流式请求 → 把每日额度改到已用量（share.update）后 429 → 指定的人名单内 200 / 名单外 403 → 撤销后 401 → 撤销后兑换 410 → 错口令限速 429；另外验用量对账（分享方多记一笔，中继被校正）。
# 跑法（需要 compute_share 已在 core 里）：bash relay/share/e2e_local.sh core（会把本文件放进 core/tests 跑，跑完删掉）。
# 只在设了 SHARE_RELAY 时跑，CI 里跳过。
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import aiohttp
import pytest

RELAY = os.environ.get("SHARE_RELAY", "")
pytestmark = pytest.mark.skipif(not RELAY, reason="需要 SHARE_RELAY（共享算力中继地址）")
sys.path.insert(0, str(Path(os.environ.get("SHARE_REF", Path(__file__).resolve().parents[2] / "relay" / "share"))))


async def test_core_owner_via_real_relay(app):
    from ref_client import Device, Receiver, gen_code  # noqa: PLC0415
    from test_compute_share import _fake_upstream, rpc  # noqa: PLC0415

    from pam.conf.config import Provider  # noqa: PLC0415
    from pam.model.llm import LLMClient  # noqa: PLC0415

    up, base = await _fake_upstream()  # 每次回 usage 50
    app.cfg.providers = [Provider(name="strata-local", base_url=base, models=["*"])]
    app.cfg.probe_ttl_s = 0
    app.llm = LLMClient(app.cfg)
    svc = app.compute_share
    svc.relay = RELAY.rstrip("/")
    app.modules.set("compute_share", True)
    import pam.compute_share.link as lk  # noqa: PLC0415

    old_push, lk.USAGE_PUSH_S = lk.USAGE_PUSH_S, 0.3  # 用量对账帧的间隔缩短（线上 30 秒）
    stop = asyncio.Event()
    link = asyncio.ensure_future(svc.link.run(stop))
    try:
        # 额度先给足：分享方按「输入估算 + 至少 256 token 回复」预留额度才放行（S11 硬上限），只给 100 第一条就会 429 owner_limit
        # 分享方只在有分享时才连中继（link.py）：先建分享，再等连上
        s = await rpc(app).call("share.create", {"label": "e2e", "limits": {"daily_tokens": 100_000, "max_members": 2}})
        for _ in range(100):
            if svc.link.connected:
                break
            await asyncio.sleep(0.05)
        assert svc.link.connected, "分享方 Core 没连上中继"
        await asyncio.sleep(0.3)
        async with aiohttp.ClientSession() as h:
            rv = Receiver(RELAY, Device(), h)
            st, j = await rv.redeem(s["code"][:-1] + ("0" if s["code"][-1] != "0" else "1"))
            assert (st, j["error"]["code"]) == (403, "wrong_code"), j
            st, j = await rv.redeem(s["code"].lower())
            assert st == 200, j
            texts = []
            for _ in range(2):
                r = await rv.chat([{"role": "user", "content": "你好"}])
                raw = await r.text()
                assert r.status == 200, raw
                texts.append("".join(c["choices"][0]["delta"].get("content", "") for c in
                                     (json.loads(x[5:]) for x in raw.split("\n") if x.startswith("data: {")) if c.get("choices")))
                assert raw.rstrip().endswith("data: [DONE]")
            assert texts[0] == "你好，我是分享方的模型"
            await rpc(app).call("share.update", {"share_id": s["share_id"], "limits": {"daily_tokens": 100}})  # 改到正好用完
            await asyncio.sleep(0.3)
            r = await rv.chat([{"role": "user", "content": "你好"}])
            j = await r.json()
            assert r.status == 429 and "额度" in j["error"]["message"], j
            st, q = await rv.quota()
            assert q["usage"]["today"] == 100, q
            u = await rpc(app).call("share.usage", {"share_id": s["share_id"]})
            assert u["today_tokens"] == 100 and u["members"] == 1, u  # 两边各计一份，对得上
            # 用量对账（以分享方为准）：正常完成的请求两边一直一样，中继没有校正过；
            # 分享方这边多记一笔中继没见过的（取消 / 出错的估算）→ 下一帧 usage 把中继的计数校到分享方的数，分享方记下差额
            await asyncio.sleep(1.0)
            assert svc.relay_diff == {}, svc.relay_diff
            mid = (await rpc(app).call("share.usage", {"share_id": s["share_id"]}))["member_usage"][0]["member_id"]
            svc.store.add_usage(mid, 30, 0, status="cancelled", estimated=True)
            for _ in range(60):
                if s["share_id"] in svc.relay_diff:
                    break
                await asyncio.sleep(0.1)
            assert svc.relay_diff[s["share_id"]]["diff"]["total"] == 30, svc.relay_diff
            st, q = await rv.quota()
            assert q["usage"]["today"] == 130 and q["device_usage"]["today"] == 130, q
            assert app.ledger.reconcile()["share_relay"]["corrected"][0]["share_id"] == s["share_id"]
            # 指定的人：名单内设备直接兑换（不需要分享方审批），名单外 403
            rv2, rv3 = Receiver(RELAY, Device(), h), Receiver(RELAY, Device(), h)
            d = await rpc(app).call("share.create", {"display_name": "小宇", "scope": "direct", "allow": [rv2.device.device_id], "mode": "unlimited"})
            await asyncio.sleep(0.3)
            st, j = await rv3.redeem(d["code"])
            assert (st, j["error"]["code"]) == (403, "wrong_code"), j
            st, j = await rv2.redeem(d["code"])
            assert st == 200 and j["label"] == "小宇", j
            r = await rv2.chat([{"role": "user", "content": "你好"}])
            assert r.status == 200, await r.text()
            await r.read()
            await rpc(app).call("share.revoke", {"share_id": d["share_id"]})  # 收尾：不留能兑换的测试口令
            await rpc(app).call("share.revoke", {"share_id": s["share_id"]})
            await asyncio.sleep(0.3)
            r = await rv.chat([{"role": "user", "content": "你好"}])
            assert r.status == 401, await r.text()
            st, j = await Receiver(RELAY, Device(), h).redeem(s["code"])
            assert (st, j["error"]["code"]) == (410, "revoked"), j
            bad = Receiver(RELAY, Device(), h)
            seen = [(await bad.redeem(gen_code()))[0] for _ in range(11)]
            assert seen[-1] == 429, seen
    finally:
        lk.USAGE_PUSH_S = old_push
        stop.set()
        await asyncio.wait_for(link, 5)
        await up.cleanup()
        await app.llm.aclose()
