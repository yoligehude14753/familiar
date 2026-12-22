#!/usr/bin/env python3
# 朋友口令兑换后第一条消息的耗时探针（daheng 上跑，真模型 + 真共享通道，临时数据目录，不碰真实分享）：
# 同一个进程里起两个 Core：分享方（接 daheng 本机的推理引擎，经共享通道连出）和接收方（空数据目录、用分享方新建的口令兑换），
# 兑换后立刻（或隔 --gap 秒）在接收方主聊天发第一条消息，再发第二条，打印每一步的时间点。
# 跑法（在 daheng 的同步目录里）：cd core && uv run python scripts/share_first_message_probe.py [--gap 0] [--rounds 1] [--platform-on|--platform-off]
# 只用自己新建的临时口令，跑完撤销、删临时数据目录；口令和令牌不打印。
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("PAM_MIN_DISK_GB", "0")
os.environ.setdefault("PAM__ENGINES__AUTOSETUP", "false")
os.environ.setdefault("PAM_ASR_AUTOSTAGE", "0")

from pam.conf import familiar_env  # noqa: E402
from pam.app import App  # noqa: E402
from pam.conf.config import Provider, load_config  # noqa: E402
from pam.model.llm import LLMClient  # noqa: E402
from pam.entry.rpc import Rpc  # noqa: E402

T0 = time.monotonic()


def t() -> str:
    return f"{time.monotonic() - T0:7.2f}s"


def say(msg: str) -> None:
    print(f"[{t()}] {msg}", flush=True)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--relay", required=True, help="共享通道地址（不内置默认，避免把官方地址写进代码）")
    ap.add_argument("--engine", default="http://127.0.0.1:18099/v1")
    ap.add_argument("--model", default="qwen3.8-flash-next-gyro-gyro-s")
    ap.add_argument("--proxy", default="socks5h://127.0.0.1:18830", help="分享方连通道的出口（和 daheng 真 Core 一样）")
    ap.add_argument("--gap", type=float, default=0.0, help="兑换成功后隔多少秒再发第一条")
    ap.add_argument("--rounds", type=int, default=2, help="连发几条消息")
    ap.add_argument("--platform-off", action="store_true", help="接收方不留平台组（只有这一个共享来源）")
    ap.add_argument("--stall-first", type=int, default=0, help="接收方头 N 次发往通道的聊天请求在路上卡住（一直没有任何回应，模拟国内直连 CF 约三分之一请求卡住）")
    ap.add_argument("--no-warm", action="store_true", help="修复后的代码里关掉兑换后的预热（对比用；修复前的代码没有这个函数，自动忽略）")
    ap.add_argument("--serve", action="store_true", help="接收方像真 Core 一样跑起网关和后台循环（主动、目标、任务…），兑换后它们也会用这个共享来源")
    ap.add_argument("--port", type=int, default=18871)
    ap.add_argument("--text", default="你好，用一句话介绍一下你自己。")
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("pam.llm").setLevel(logging.INFO)
    logging.getLogger("pam.agent").setLevel(logging.INFO)

    base = Path(tempfile.mkdtemp(prefix="share1st-"))
    say(f"临时目录 {base}")
    stop = asyncio.Event()
    # ---- 分享方 ----
    ocfg = load_config(base / "owner")
    ocfg.providers = [Provider(name="daheng-qwen-local", base_url=a.engine, models=[a.model])]
    ocfg.egress_proxy = a.proxy
    ocfg.probe_ttl_s = 0
    owner = App(ocfg, llm_factory=LLMClient)
    owner.compute_share.relay = a.relay
    owner.modules.set("compute_share", True)
    familiar_env.update(ocfg.data_dir, {"PAM_SHARE_RELAY_URL": a.relay})
    link = asyncio.ensure_future(owner.compute_share.link.run(stop))
    orpc = Rpc(owner, background=lambda c: None)

    ev: list[tuple[float, str]] = []
    orig_send = owner.compute_share.link.send

    async def send(frame: dict) -> None:
        k = frame.get("t")
        if k in ("chunk", "end", "err"):
            d = (frame.get("data") or {}).get("choices") or [{}]
            delta = d[0].get("delta") or {}
            what = "role" if delta.get("role") else "content" if delta.get("content") else "notice" if frame.get("data", {}).get("pam_notice") else k
            if not ev or ev[-1][1] != what or what != "content":
                ev.append((time.monotonic(), f"owner→relay {what}"))
                say(f"分享方发出 {what}")
        await orig_send(frame)

    owner.compute_share.link.send = send  # type: ignore[method-assign]
    orig_start = owner.compute_share.forward.start

    def start(frame: dict, snd) -> None:
        say("分享方收到请求帧")
        orig_start(frame, snd)

    owner.compute_share.forward.start = start  # type: ignore[method-assign]

    import pam.model.share_receive as sr  # noqa: PLC0415

    orig_headers = sr.Device.headers

    def headers(self, method, path, body=b""):
        if path.endswith("/chat/completions"):
            say(f"接收方发请求 POST {path}，请求体 {len(body) / 1024:.0f} KB")
        return orig_headers(self, method, path, body)

    sr.Device.headers = headers  # type: ignore[method-assign]
    import pam.model.llm as llm_mod  # noqa: PLC0415

    orig_ft = llm_mod.model_gate.first_token
    seen = {"n": 0}

    def first_token(*aa, **kk):
        seen["n"] += 1
        if seen["n"] == 1:
            say("接收方收到第一块数据")
        return orig_ft(*aa, **kk)

    llm_mod.model_gate.first_token = first_token  # type: ignore[method-assign]
    try:
        s = await orpc.call("share.create", {"label": "probe", "limits": {"daily_tokens": 2_000_000, "max_members": 1, "concurrency": 1}})
        for _ in range(200):
            if owner.compute_share.link.connected:
                break
            await asyncio.sleep(0.1)
        assert owner.compute_share.link.connected, "分享方没连上通道"
        say("分享方已连上通道")
        # ---- 接收方 ----
        rcfg = load_config(base / "recv")
        familiar_env.update(rcfg.data_dir, {"PAM_SHARE_RELAY_URL": a.relay})
        rcfg.probe_ttl_s = 0
        stall_transport = None
        if a.stall_first:
            import httpx  # noqa: PLC0415

            real = httpx.AsyncHTTPTransport()
            left = {"n": a.stall_first}

            class Stall(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):  # noqa: ANN001
                    if request.url.path.endswith("/chat/completions") and left["n"] > 0:
                        left["n"] -= 1
                        say("（注入）这个聊天请求在路上卡住，没有任何回应")
                        await asyncio.sleep(3600)
                    return await real.handle_async_request(request)

            stall_transport = Stall()
        rx = App(rcfg, llm_factory=lambda cfg, **kw: LLMClient(cfg, transport=stall_transport, **kw))
        if a.no_warm and hasattr(LLMClient, "warm_share"):
            async def nowarm(self, prov):  # noqa: ANN001
                return False

            LLMClient.warm_share = nowarm  # type: ignore[method-assign]
        rx.modules.set("share_receive", True)
        rrpc = Rpc(rx, background=lambda c: None)
        t1 = time.monotonic()
        r = await rrpc.call("models.share_redeem", {"code": s["code"], "name": "probe", "add": True})
        assert r.get("ok"), r
        say(f"兑换完成，用了 {time.monotonic() - t1:.2f}s（来源 {r.get('id')}）")
        if a.platform_off:
            rx.cfg.sources = [x for x in rx.cfg.sources if x != "platform"]
        rx.model_sources.sync(force=True)
        say(f"接收方来源顺序 {rx.cfg.sources}")
        if a.serve:
            from pam.entry.gateway import serve  # noqa: PLC0415

            (base / "web").mkdir(exist_ok=True)
            asyncio.ensure_future(serve(rx, ["127.0.0.1"], a.port, base / "web", stop))
            say("接收方网关和后台循环已起")
        if a.gap:
            await asyncio.sleep(a.gap)
        sid = rx.session_store.main_session_id()
        for i in range(a.rounds):
            ev.clear()
            seen["n"] = 0
            t2 = time.monotonic()
            say(f"—— 第 {i + 1} 条消息发出")
            try:
                res = await rx.agent.run_turn(a.text if i == 0 else f"{a.text}（第 {i + 1} 次）", session_id=sid)
                txt = (res or {}).get("text") if isinstance(res, dict) else str(res)
                say(f"第 {i + 1} 条结束，用时 {time.monotonic() - t2:.2f}s，状态 {(res or {}).get('status') if isinstance(res, dict) else '?'}，回复 {str(txt)[:30]!r}")
            except Exception as e:  # noqa: BLE001
                say(f"第 {i + 1} 条失败，用时 {time.monotonic() - t2:.2f}s：{type(e).__name__}: {str(e)[:120]}")
            await asyncio.sleep(1)
    finally:
        try:
            await orpc.call("share.revoke", {"share_id": s["share_id"]})
            say("临时分享已撤销")
        except Exception as e:  # noqa: BLE001
            say(f"撤销失败：{e}")
        stop.set()
        await asyncio.sleep(1)
        link.cancel()
        shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
