# 共享算力三方联调：真分享方 Core（compute_share）+ 真中继（wrangler dev 或线上）+ 真接收方 Core（share_receive / model_sources）。
# 一次性链接（默认人数 1、30 天到期、share_url）：兑换 → 加入使用顺序 → 接收方真聊天一次；
# 指定的人（名单里的设备）直接兑换加入；撤销后接收方标失效、删 token。
# 跑法：先 cd relay/share && npx wrangler@4 dev --port 8798，再 SHARE_RELAY=http://127.0.0.1:8798 uv run pytest -q tests/test_share_e2e_relay.py。
# 只在设了 SHARE_RELAY 时跑，CI 里跳过。
from __future__ import annotations

import asyncio
import os
import time

import pytest

RELAY = os.environ.get("SHARE_RELAY", "").rstrip("/")
pytestmark = pytest.mark.skipif(not RELAY, reason="需要 SHARE_RELAY（共享算力中继地址）")


async def _wait(pred, n=200, dt=0.05):
    for _ in range(n):
        if await pred():
            return True
        await asyncio.sleep(dt)
    return False


async def test_owner_relay_receiver(app, tmp_path, monkeypatch):
    from test_compute_share import _fake_upstream, rpc  # noqa: PLC0415

    import pam.model.model_sources as ms_mod  # noqa: PLC0415
    from pam.conf import familiar_env  # noqa: PLC0415
    from pam.app import App  # noqa: PLC0415
    from pam.conf.config import Provider, load_config  # noqa: PLC0415
    from pam.model.llm import LLMClient  # noqa: PLC0415
    from pam.entry.rpc import Rpc  # noqa: PLC0415

    # 分享方
    up, base = await _fake_upstream()
    app.cfg.providers = [Provider(name="strata-local", base_url=base, models=["*"])]
    app.cfg.probe_ttl_s = 0
    app.llm = LLMClient(app.cfg)
    svc = app.compute_share
    svc.relay = RELAY
    app.modules.set("compute_share", True)
    stop = asyncio.Event()
    link = asyncio.ensure_future(svc.link.run(stop))
    # 接收方：另一个数据目录、另一把设备密钥
    monkeypatch.setattr(ms_mod, "APPROVAL_POLL", 0.5)
    cfg = load_config(tmp_path / "recv")
    familiar_env.update(cfg.data_dir, {"PAM_SHARE_RELAY_URL": RELAY})  # 兑换方的通道地址写在它自己的 familiar.env 里
    cfg.probe_ttl_s = 0
    cfg.max_retries = 0
    rx = App(cfg, llm_factory=LLMClient)
    rx.modules.set("share_receive", True)
    rr = Rpc(rx, background=lambda c: None)
    try:
        s = await rpc(app).call("share.create", {"label": "小宇", "mode": "quota", "limits": {"total_tokens": "10M"}})
        # 不传人数 / 到期：一次性链接（1 台设备）、30 天后到期，并给出官方链接
        assert s["limits"]["max_members"] == 1 and s["share_url"].startswith("https://") and s["share_url"].endswith("#" + s["code"]), s
        assert abs(s["limits"]["expires_at"] - (time.time() + 30 * 86400)) < 120, s["limits"]
        assert await _wait(lambda: asyncio.sleep(0, svc.link.connected)), "分享方 Core 没连上中继"
        await asyncio.sleep(0.3)
        # 接收方整条链接粘进来就能兑换（分享方给的就是这条 share_url）
        r = await rr.call("models.share_redeem", {"code": s["share_url"], "name": "接收方的 Mac", "add": True})
        assert r["ok"], r
        row = (await rr.call("models.list", {}))["sources"][0]
        assert r["added"] and row["id"] == r["id"], (r, row)
        assert row["kind"] == "share", row  # 名字：分享方 Core 不把备注名发给 relay，这里是「共享算力」
        res = await rx.llm.chat([{"role": "user", "content": "你好"}], role="chat")
        assert res.text == "你好，我是分享方的模型" and res.provider.startswith("share:"), (res.text, res.provider)
        u = await rpc(app).call("share.usage", {"share_id": s["share_id"]})
        assert u["members"] == 1 and u["total_tokens"] > 0, u
        assert u["member_usage"][0]["device"] == rx.model_sources.share.device.device_id[-6:] and "name" not in u["member_usage"][0], u

        # 指定的人：名单填接收方「我的共享 ID」，直接生效（用户 11-06 定：不要分享方审批）
        d = await rpc(app).call("share.create", {"label": "阿青", "scope": "direct", "mode": "seat", "allow": [rx.model_sources.share.device.device_id]})
        await asyncio.sleep(0.3)
        r = await rr.call("models.share_redeem", {"code": d["code"], "name": "接收方的 Mac"})  # 不带 add：先预览再确认
        assert r["ok"], r  # 中继不回 mode，席位 / 无限分不清记 None
        await rr.call("models.share_add", {"pending_id": r["pending_id"]})
        assert sum(1 for x in (await rr.call("models.list", {}))["sources"] if x["kind"] == "share") == 2

        # 撤销公开那份：挪到第一位再聊天，接收方这一份标失效、删 token，同一轮自动用下一个（阿青的席位）
        order = [x["id"] for x in (await rr.call("models.list", {}))["sources"]]
        await rr.call("models.order", {"order": [row["id"]] + [i for i in order if i != row["id"]]})
        await rpc(app).call("share.revoke", {"share_id": s["share_id"]})
        await asyncio.sleep(0.3)
        res = await rx.llm.chat([{"role": "user", "content": "你好"}], role="chat")
        assert res.text == "你好，我是分享方的模型" and res.provider.startswith("share:") and row["id"] not in res.provider, res.provider
        gone = next(x for x in (await rr.call("models.list", {}))["sources"] if x["id"] == row["id"])
        assert gone["state"] in ("revoked", "invalid_token"), gone
        assert not rx.model_sources.key_file(row["id"]).exists()
    finally:
        stop.set()
        await asyncio.wait_for(link, 5)
        await up.cleanup()
        await app.llm.aclose()
        await rx.llm.aclose()
        await rx.close()
