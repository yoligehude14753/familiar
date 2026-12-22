# 重启前排空的另外三类（M47；回合那一类仍是 pam/runtime/drain.py 的 Drain，不重写）。入口：app.job_manager.drain(deadline_s)。
# 四类都停住，health / 握手里的 restarting.drained 才为真（Drain._watch 问 Drainer.idle）：
#   任务      不再准入——现有各处的 app.drain.active() 判断（调度器、后台、主动、排队）保持，这里没有要等的东西；
#   重活      按策略表 drain 字段：wait 的等它做完，cancel 的立刻取消，ignore 的不管（jobs/heavy.py）；
#   子进程    对外动作等到拿到结果或到点。「对外」用 M27 的标记（tool_unknown.outward）：后台命令的登记项带 outward、
#             或调用方用 Drainer.outward(label) 把一件对外的活圈起来；没标的不等（照旧由关停时统一收，记被重启打断）；
#   后台循环  停在拍与拍之间：已经开始的这一拍做完，不开下一拍（jobs/bg.py 的 pause）。
# 到点还没停的列在 left 里（Drain.state()["left"]），drained 照样为真——脚本照常重启，没做完的按「被重启打断」收尾、重启后对账。
from __future__ import annotations

import contextlib
import itertools
from typing import TYPE_CHECKING, Iterator

if TYPE_CHECKING:
    from .manager import Jobs


class Drainer:
    def __init__(self, jm: "Jobs"):
        self.jm = jm
        self._outward: dict[int, str] = {}
        self._ids = itertools.count(1)

    # ---------- 对外动作圈 ----------
    @contextlib.contextmanager
    def outward(self, label: str) -> Iterator[None]:
        """把一件对外的、不能在中途掐断的活圈起来：排空会等到圈结束（或到点）。"""
        k = next(self._ids)
        self._outward[k] = label
        try:
            yield
        finally:
            self._outward.pop(k, None)

    # ---------- 开始 / 撤销 ----------
    def begin(self) -> list[str]:
        """排空开始：重活里 drain = cancel 的取消；后台循环停在拍间。返回被取消的重活键。"""
        cancelled = self.jm._heavy.drain_begin() if self.jm._heavy is not None else []
        self.jm.bg.pause()
        return cancelled

    def end(self) -> None:
        """撤销排空：循环接着转。已取消的重活不恢复（调用方重新提交同一件事时照常接上）。"""
        self.jm.bg.resume()

    # ---------- 状态 ----------
    def pending(self) -> dict[str, list[str]]:
        heavy = self.jm._heavy.drain_pending() if self.jm._heavy is not None else []
        procs = []
        pr = getattr(self.jm.app, "procs", None)
        for pid, it in list(getattr(pr, "items", {}).items()) if pr is not None else []:
            if it.get("status") == "running" and it.get("outward"):
                procs.append(str(pid))
        procs += sorted(self._outward.values())
        loops = self.jm._bg.in_beat() if self.jm._bg is not None else []
        return {"heavy": heavy, "procs": procs, "loops": loops}

    def idle(self) -> bool:
        return not any(self.pending().values())

    def left(self) -> list[str]:
        return [f"{k}:{n}" for k, names in self.pending().items() for n in names]
