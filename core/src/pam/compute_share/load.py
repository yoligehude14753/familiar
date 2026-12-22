# 共享算力·分享方的负载统计：只在内存里，不写盘，不记请求内容，只记「几个」和「几点」。
# 准入控制仍然看瞬时占用（forward._wait_slot：此刻 active ≥ 上限就排队），这里是给人看的：现在几个、最近 WINDOW_S 秒里最多几个、平均几个、
# 有几次得排队、最长等了多久、有几次排满了没轮上。口径是一个时间窗里的截面，不是一个时刻的点。
# 每个量只在变化时记一个点（Gauge），窗外的点随手丢，只留一个窗口起点之前的锚点；一份分享一个 Gauge、整台机器一个，几十个点以内。
# 用法：load = Load(); load.admit(sid, +1) / (sid, -1)；load.waited(sid, 秒, 结果)；load.host_stats() / load.share_stats(sid)
from __future__ import annotations

import time
from collections import deque
from typing import Callable

WINDOW_S = 300.0  # 展示用的时间窗：最近 5 分钟（准入不看它）
EVENTS_MAX = 512  # 窗内排队事件最多留这么多条（超了丢最老的；窗外的本来就会丢）


class Gauge:
    """一个计数随时间的变化：只在变的时候记 (时刻, 值)；峰值 / 平均按「这一段时间里每个值各占多久」算（时间加权），不是按采样次数。"""

    def __init__(self, clock: Callable[[], float]):
        self.clock = clock
        self.born = clock()
        self.v = 0
        self.pts: deque[tuple[float, int]] = deque([(self.born, 0)])

    def set(self, v: int) -> None:
        if v == self.v:
            return
        t = self.clock()
        self.v = v
        self.pts.append((t, v))
        self._trim(t)

    def _trim(self, t: float) -> None:
        cut = t - WINDOW_S
        while len(self.pts) >= 2 and self.pts[1][0] <= cut:  # 第二个点已经在窗外：第一个点只剩「窗口开头是什么值」的作用，再往前的都不要
            self.pts.popleft()

    def stats(self, window: float = WINDOW_S) -> tuple[int, float]:
        """(窗内最高, 窗内平均)；窗口不超过这个量存在的时间（刚起来的头几十秒不拿没存在过的时间摊薄平均）。"""
        t = self.clock()
        lo = max(t - window, self.born)
        span = t - lo
        if span <= 0:
            return self.v, float(self.v)
        peak, area = self.v, 0.0
        pts = list(self.pts)
        for i, (t0, v) in enumerate(pts):
            t1 = pts[i + 1][0] if i + 1 < len(pts) else t
            a, b = max(t0, lo), min(t1, t)
            if b > a:
                area += v * (b - a)
                peak = max(peak, v)
        return peak, area / span

    def idle(self) -> bool:
        """当前是 0 且最近一次变化已经在窗外：可以丢掉了（分享被删、很久没人用）。"""
        return self.v == 0 and self.clock() - self.pts[-1][0] > WINDOW_S


class Load:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self.host = Gauge(clock)
        self.shares: dict[str, Gauge] = {}
        self.events: deque[tuple[float, str, float, str]] = deque(maxlen=EVENTS_MAX)  # (时刻, share_id, 等了几秒, ok / busy / gone)

    def set(self, sid: str, share_n: int, host_n: int) -> None:
        """一份分享的在跑数、整台机器合计的在跑数变了（放行 / 结束时调）。"""
        g = self.shares.get(sid)
        if g is None:
            g = self.shares[sid] = Gauge(self.clock)
        g.set(share_n)
        self.host.set(host_n)
        if len(self.shares) > 64:  # 删过很多份分享：把窗外的空闲量清掉
            self.shares = {k: v for k, v in self.shares.items() if not v.idle()}

    def waited(self, sid: str, seconds: float, outcome: str) -> None:
        """一个请求在本机排过队：等了几秒、最后结果（ok 轮到了 / busy 排满一分钟没轮上 / gone 排着排着被撤了）。"""
        self.events.append((self.clock(), sid, max(0.0, seconds), outcome))

    def _recent(self, sid: str | None = None) -> list[tuple[float, str, float, str]]:
        cut = self.clock() - WINDOW_S
        while self.events and self.events[0][0] < cut:
            self.events.popleft()
        return [e for e in self.events if sid is None or e[1] == sid]

    @staticmethod
    def _wait_part(ev: list) -> dict:
        return {"queued": len(ev), "wait_max_s": round(max((e[2] for e in ev), default=0.0), 1), "busy": sum(1 for e in ev if e[3] == "busy")}

    def host_stats(self) -> dict:
        peak, avg = self.host.stats()
        return {"window_s": int(WINDOW_S), "active_peak": peak, "active_avg": round(avg, 1), **self._wait_part(self._recent())}

    def share_stats(self, sid: str) -> dict:
        g = self.shares.get(sid)
        peak, avg = g.stats() if g is not None else (0, 0.0)
        return {"active_peak": peak, "active_avg": round(avg, 1), **self._wait_part(self._recent(sid))}
