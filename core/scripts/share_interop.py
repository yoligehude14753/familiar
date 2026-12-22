# 干什么：分享方 Core（真 compute_share 模块 + 真 LLMClient，上游是本机假模型）对真共享算力中继（relay/share/worker.js，wrangler dev）跑一遍
#         create → 兑换（错口令 / 对口令）→ 流式请求 → 超限 429 → 踢人 → 撤销后 401；接收方用 relay/share/ref_client.py 的 Receiver（带设备签名）。
# 怎么跑（core/ 下）：先在 relay/share 起 npx wrangler@4 dev --port 8799，然后 uv run python scripts/share_interop.py http://127.0.0.1:8799 <ref_client.py 路径>
# 需要：本机 wrangler dev；不连外网，不起本机模型。
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from conftest import FakeLLM  # noqa: E402
from test_compute_share import _fake_upstream  # noqa: E402

from pam.app import App  # noqa: E402
from pam.conf.config import Provider, load_config  # noqa: E402
from pam.model.llm import LLMClient  # noqa: E402
from pam.entry.rpc import Rpc  # noqa: E402


def load_ref(path: str):
    spec = importlib.util.spec_from_file_location("ref_client", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def sse_text(raw: str) -> tuple[str, dict | None, dict | None]:
    text, usage, err = "", None, None
    for ln in raw.split("\n"):
        if not ln.startswith("data: {"):
            continue
        c = json.loads(ln[6:])
        err = c.get("error") or err
        usage = c.get("usage") or usage
        for ch in c.get("choices") or []:
            text += (ch.get("delta") or {}).get("content") or ""
    return text, usage, err


async def main(relay: str, ref_path: str) -> int:
    ref = load_ref(ref_path)
    d = Path(tempfile.mkdtemp()) / "pam"
    cfg = load_config(d)
    cfg.include_machine_status = False
    app = App(cfg, llm=FakeLLM())
    app.init()
    up, base = await _fake_upstream()
    app.cfg.providers = [Provider(name="strata-local", base_url=base, models=["*"])]
    app.cfg.probe_ttl_s = 0
    app.llm = LLMClient(app.cfg)
    svc, rpc = app.compute_share, Rpc(app, background=lambda c: None)
    svc.relay = relay
    app.modules.set("compute_share", True)
    stop = asyncio.Event()
    link = asyncio.ensure_future(svc.link.run(stop))
    ok = True

    def step(name, status, msg, want=None):
        nonlocal ok
        good = want is None or status == want
        ok &= good
        print(f"{'✓' if good else '✗'} {name:<16} {status} {msg}")

    try:
        for _ in range(100):
            if svc.link.connected:
                break
            await asyncio.sleep(0.05)
        step("分享方连上中继", 200 if svc.link.connected else 0, svc.identity.host_id, 200)
        s = await rpc.call("share.create", {"label": "interop", "limits": {"daily_tokens": 100, "max_members": 2}})
        step("share.create", 200, s["code"], 200)
        await asyncio.sleep(0.3)
        async with aiohttp.ClientSession() as h:
            rx = ref.Receiver(relay, ref.Device(None), h)
            st, j = await rx.redeem("FAMILIAR-0000-0000-0000-0000")
            step("兑换 错口令", st, j.get("error", {}).get("message"), 403)
            st, j = await rx.redeem(s["code"].lower())
            step("兑换", st, f"owner_online={j.get('owner_online')}", 200)
            for i, want in ((1, 200), (2, 200), (3, 429)):
                r = await rx.chat([{"role": "user", "content": "你好"}])
                raw = await r.text()
                if r.status == 200:
                    text, usage, err = sse_text(raw)
                    step(f"请求 {i}", 200 if not err else 0, f"{text} | usage {usage and usage.get('total_tokens')}" if not err else err, want)
                else:
                    step(f"请求 {i}", r.status, json.loads(raw)["error"]["message"], want)
            u = await rpc.call("share.usage", {"share_id": s["share_id"]})
            step("share.usage", 200, f"today={u['today_tokens']} members={u['members']}", 200)
            rx2 = ref.Receiver(relay, ref.Device(None), h)
            st, _ = await rx2.redeem(s["code"])
            step("兑换 B", st, "", 200)
            mid_b = next(m["member_id"] for m in (await rpc.call("share.usage", {"share_id": s["share_id"]}))["member_usage"]
                         if m["member_id"] != u["member_usage"][0]["member_id"])
            await rpc.call("share.kick", {"share_id": s["share_id"], "member_id": mid_b})
            await asyncio.sleep(0.3)
            r = await rx2.chat([{"role": "user", "content": "你好"}])
            step("踢掉 B 后请求", r.status, (await r.json())["error"]["message"], 401)
            ra, rc = ref.Receiver(relay, ref.Device(None), h), ref.Receiver(relay, ref.Device(None), h)
            d = await rpc.call("share.create", {"mode": "seat", "scope": "direct", "allow": [ra.device.device_id]})
            await asyncio.sleep(0.3)
            st, j = await rc.redeem(d["code"])
            step("指定的人 名单外", st, j.get("error", {}).get("message"), 403)
            st, _ = await ra.redeem(d["code"])
            step("指定的人 名单内", st, "直接生效，不用分享方审批", 200)
            r = await ra.chat([{"role": "user", "content": "你好"}])
            step("席位 请求", r.status, sse_text(await r.text())[0], 200)
            await rpc.call("share.revoke", {"share_id": s["share_id"]})
            await asyncio.sleep(0.3)
            r = await rx.chat([{"role": "user", "content": "你好"}])
            step("撤销后请求", r.status, (await r.json())["error"]["message"], 401)
    finally:
        stop.set()
        await asyncio.wait_for(link, 5)
        await up.cleanup()
        await app.llm.aclose()
        await app.close()
    print("SHARE INTEROP OK" if ok else "SHARE INTEROP FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1], sys.argv[2])))
