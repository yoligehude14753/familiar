# 干什么：用真 ShareLink（core/src/pam/compute_share/link.py）以临时分享方身份长连共享算力中继，同时开「经出口」和「直连」两条，统计掉线次数、不可用时长、握手耗时。
#   每条用自己的临时身份（不同 share_host_id，互不顶掉、不碰正式分享方），只发空 sync + ping，不影响线上分享。
# 怎么跑：cd core && uv run python ../ops/probe_share_link.py --relay https://share.yoliyoli.uk --proxy socks5h://127.0.0.1:18830 [--minutes 30]
# 需要：core 依赖（aiohttp、aiohttp-socks）；--proxy 是 SOCKS5/HTTP 出口（heyi 上 familiar-egress.service 的 127.0.0.1:18830）。
import argparse
import asyncio
import logging
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import aiohttp

from pam.compute_share.link import Identity, ShareLink


class Svc:
    def __init__(self, relay: str, relay_proxy: str, egress: str, data_dir: Path):
        self.relay = relay
        self.identity = Identity(data_dir)
        self.app = SimpleNamespace(cfg=SimpleNamespace(relay_proxy=relay_proxy, egress_proxy=egress))
        self.forward = SimpleNamespace(cancel_share_all=lambda: None)

    def on(self): return True
    def relay_url(self): return self.relay
    def next_relay(self): pass
    def sync_frame(self): return {"t": "sync", "host": {"max_shared_concurrency": None}, "shares": []}
    async def on_redeem(self, f): return {"t": "redeem.err", "id": f.get("id"), "error": "probe"}


class Probe(ShareLink):
    """真 ShareLink；登记自己建的 ClientSession，好把每次 ws_connect 记到这条上。"""
    owner: dict = {}

    def __init__(self, svc, name):
        super().__init__(svc)
        self.name, self.dials, self.hs, self.downs, self.fails, self.down_total, self.vias = name, [], [], 0, 0, 0.0, {}

    async def _run(self, stop, routes, sessions):
        for r, s in sessions.items():
            Probe.owner[id(s)] = (self, "直连" if r is None else "出口")
        await super()._run(stop, routes, sessions)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--relay", required=True)
    ap.add_argument("--proxy", required=True)
    ap.add_argument("--minutes", type=float, default=30)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    tmp = Path(tempfile.mkdtemp(prefix="share-probe-"))
    links = [Probe(Svc(a.relay, rp, "", tmp / n), n) for n, rp in (("经出口", a.proxy), ("直连", "direct"))]
    orig = aiohttp.ClientSession.ws_connect

    def spy(self, *x, **k):
        lk, via = Probe.owner.get(id(self), (None, ""))
        if lk:
            lk.dials.append((time.monotonic(), via))
        return orig(self, *x, **k)

    aiohttp.ClientSession.ws_connect = spy
    stop = asyncio.Event()
    tasks = [asyncio.create_task(lk.run(stop)) for lk in links]
    # 每 0.1 s 看一次 connected：连上 / 断开的跳变算握手耗时、掉线次数、不可用时长（从开跑算起，没连上的时间都算不可用）
    t0 = time.monotonic()
    t_end = t0 + a.minutes * 60
    prev = {lk.name: False for lk in links}
    since = {lk.name: t0 for lk in links}
    while time.monotonic() < t_end:
        await asyncio.sleep(0.1)
        t = time.monotonic()
        for lk in links:
            c = lk.connected
            if c and not prev[lk.name]:
                lk.down_total += t - since[lk.name]
                dt, via = lk.dials[-1] if lk.dials else (t, "?")
                lk.hs.append(t - dt)
                lk.vias[via] = lk.vias.get(via, 0) + 1
                logging.info("[%s] 连上（经 %s）握手 %.2f s", lk.name, via, t - dt)
            elif prev[lk.name] and not c:
                lk.downs += 1
                since[lk.name] = t
                logging.info("[%s] 掉线", lk.name)
            prev[lk.name] = c
    stop.set()
    await asyncio.gather(*tasks, return_exceptions=True)
    t = time.monotonic()
    for lk in links:
        if not prev[lk.name]:
            lk.down_total += t - since[lk.name]
        hs = sorted(lk.hs)
        p50 = f"{hs[len(hs) // 2]:.2f}" if hs else "-"
        mx = f"{hs[-1]:.2f}" if hs else "-"
        print(f"RESULT {lk.name}: {a.minutes:g} 分钟 拨号 {len(lk.dials)} 次、连上 {len(hs)} 次、掉线 {lk.downs} 次、不可用合计 {lk.down_total:.1f} s；"
              f"握手 p50 {p50} s / max {mx} s；连上时的出口 {lk.vias}")


asyncio.run(main())
