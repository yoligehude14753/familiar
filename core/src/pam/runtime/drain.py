# 计划内重启前的排空（T-294；DEC-141、specs C7 §2.8.1、R3-17）：部署 / 升级 / 发版不等用户空闲，但重启前先排空，最多 2 分钟。
# 1 部署脚本叫 Core「准备重启」（给 pam serve 进程发 SIGUSR1）；各端顶部提示「服务即将重启，正在做的事会在重启后接着做」（core.restarting）。
# 2 新来的用户消息照收、进排队，不开新回合；排队的不取；调度器、后台的活不开新的。
# 3 在途的回合把这一步做完（在途的工具跑完、对外动作拿到结果）后停在下一步之前（hold），模型调用不算要等的；最多 limit_s。
# 4 都停住了（或到时限）health 报 restarting.drained:true，脚本照常重启；被关停取消的回合按「被重启打断」收尾（shutdown.begin），重启后 2 小时内接着做。
# 脚本迟迟没来重启（abort_after_s）或发了 SIGUSR2：撤销排空，停住的回合接着跑、排队的照常取。
# M47：排空扩到四类——这里的 Drain 仍只管回合；任务不再准入（各处 active() 判断）、重活 / 对外动作 / 后台循环由 jobs/drain.py 的 Drainer 管，
#   all_idle() 四类都停住才算 drained；入口 app.job_manager.drain(deadline_s)。到点还没停的列在 state()["left"]，drained 照样为真。
# 用法：app.drain.start("upgrade")；await app.drain.hold(sid)（agent._loop 每一步开头）；app.drain.active()；app.drain.state()
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from ..base import design
from ..store.db import now
from ..store.events import CORE_RESTARTING

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.drain")


def pol(key: str, default: float) -> float:
    return float(design.policy("reply").get(f"drain.{key}", default))


class Drain:
    def __init__(self, app: "App", db, bus):
        self.app, self.db, self.bus = app, db, bus
        self.since: float | None = None
        self.reason = ""
        self.deadline = 0.0
        self.drained = False
        self.parked: set[str] = set()
        self._release: asyncio.Event | None = None
        self._task: asyncio.Task | None = None
        self.extra = None  # jobs.drain.Drainer：重活 / 对外动作 / 后台循环这三类（start 时取）
        self.left_at_end: list[str] = []

    def active(self) -> bool:
        return self.since is not None

    def state(self) -> dict | None:
        """health.restarting / hello_ok.restarting：没在准备重启时 None。不用 health 的 draining（端上见 draining:true 会跳过这条入口、连不上）"""
        if not self.active():
            return None
        st = {"drained": self.drained, "reason": self.reason, "deadline_ms": int(self.deadline * 1000)}
        left = self.left()
        if left:
            st["left"] = left  # 还没停住的（turn:会话 / heavy:类型:键 / procs:… / loops:名字）
        return st

    def left(self) -> list[str]:
        ag = self.app.agent
        turns = [f"turn:{sid}" for sid in list(ag.turns.tasks()) if not (sid in self.parked or sid in ag.turns.stoppable())]
        return turns + (self.extra.left() if self.extra is not None else [])

    def all_idle(self) -> bool:
        """四类都停住：回合停在步与步之间，重活收尾，对外动作拿到结果，后台循环停在拍间（任务不再准入没有要等的）。"""
        return self.idle() and (self.extra is None or self.extra.idle())

    def start(self, reason: str = "upgrade", limit_s: float | None = None) -> dict:
        """开始排空（重复调用只回当前状态）。要在事件循环里调。"""
        if self.active():
            return self.state()
        self.since, self.reason, self.drained = now(), reason or "upgrade", False
        self.deadline = self.since + (pol("limit_s", 120) if limit_s is None else float(limit_s))
        self._release = asyncio.Event()
        jm = getattr(self.app, "job_manager", None)
        self.extra = jm.drainer if jm is not None else None
        if self.extra is not None:
            self.extra.begin()
        log.warning("准备重启（%s）：不开新回合，在途的做完这一步就停，最多等到 %.0f 秒后", self.reason, self.deadline - self.since)
        self._emit("draining")
        self._task = asyncio.get_running_loop().create_task(self._watch())
        return self.state()

    def cancel(self, why: str = "cancelled") -> None:
        """撤销排空：停住的回合接着跑，排着的话照常取。"""
        if not self.active():
            return
        log.warning("撤销准备重启（%s）", why)
        self.since, self.drained = None, False
        if self.extra is not None:
            self.extra.end()
        if self._release is not None:
            self._release.set()
        if self._task is not None and not self._task.done() and self._task is not asyncio.current_task():
            self._task.cancel()
        self._emit("cancelled")
        ag = self.app.agent
        for r in self.db.all("SELECT DISTINCT session_id AS sid FROM hybrid_inputs WHERE status='queued'"):
            ag.queue.open(r["sid"])
        pw = getattr(self.app, "proactive_work", None)
        if pw is not None:
            pw.pump()

    def idle(self) -> bool:
        """在途的回合都停在步与步之间了（模型调用中的也算可以停：取消它没有副作用，重启后整步重来）。"""
        ag = self.app.agent
        return all(sid in self.parked or sid in ag.turns.stoppable() for sid in ag.turns.tasks())

    async def hold(self, sid: str) -> None:
        """回合每一步开头调：排空中就停在这里（不再调模型、不再开工具），直到撤销排空或进程关停把这一轮取消。"""
        if not self.active() or self._release is None:
            return
        self.parked.add(sid)
        try:
            await self._release.wait()
        finally:
            self.parked.discard(sid)

    async def _watch(self) -> None:
        poll = pol("poll_s", 0.5)
        try:
            while self.active() and now() < self.deadline and not self.all_idle():
                await asyncio.sleep(poll)
            if not self.active():
                return
            self.left_at_end = self.left()
            self.drained = True
            log.warning("准备重启：可以重启了（%s）", "都停住了" if self.all_idle() else "到时限，还有没停住的：" + "、".join(self.left_at_end))
            self._emit("ready")
            await asyncio.sleep(pol("abort_after_s", 600))
            self.cancel("等了太久没有重启")
        except asyncio.CancelledError:
            pass

    def _emit(self, phase: str) -> None:
        self.bus.emit_ephemeral(CORE_RESTARTING, {"phase": phase, **(self.state() or {})})
