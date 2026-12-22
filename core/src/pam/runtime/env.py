"""运行环境的统一入口：命令 / 浏览器窗口 / 工作流脚本各自在起进程的那一处调一下这里（登记、事件、对账、池子都从这里走）。

所有方法都先看开关、全程不抛：关着时和没这个模块一样；登记坏了绝不影响命令和窗口。挂在 app.runtime_env 上。
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from ..base import oscompat
from ..jobs import bg
from . import conf, pools, procinfo
from . import vars as vars_
from .registry import Registry, proc_entry

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.runtime.env")


class RuntimeEnv:
    def __init__(self, app: "App"):
        self.app = app
        vars_.bind(app)  # 变量归并（步 5）：模块级读取点也要找得到数据目录和迁移记录
        self.registry = Registry(app)
        # 浏览器窗口池（上限见 pools.window_capacity，满了排队不拒绝）
        self.window_pool = pools.WindowPool(lambda: pools.window_capacity(app), lambda: float(conf.value("browser_pool.queue_timeout_s", 1800) or 0))

    # ---------- 命令（procs.run） ----------
    def cmd_spawned(self, item: dict, proc: Any, ctx: Any = None) -> str | None:
        """命令起来后登记：pid 是独立进程组的组长（对账收孤儿时靠它认进程组），起来时间用 item["started_at"]（spawn 当刻记的）。"""
        try:
            owner = getattr(ctx, "job_id", None) or "self"
            declared, eff = pools.limits_for(self.app, "cmd")
            rt_id = self.registry.register("cmd", "exec", [proc_entry(proc.pid, "cmd", item.get("started_at"), pgid=proc.pid)], owner=owner,
                                           ref=item.get("proc_id"), tier=item.get("tier") if isinstance(item.get("tier"), int) else None, limits=declared, effective=eff,
                                           persist=False)  # 一次性命令只进内存；转到后台（cmd_backgrounded）才落盘
            item["rt_id"] = rt_id
            return rt_id
        except Exception:
            log.warning("命令登记失败（不影响运行）", exc_info=True)
            return None

    def cmd_backgrounded(self, item: dict) -> None:
        """命令转到后台了：它是长驻的，从这刻起登记落盘（上次留下的才对得上账）。"""
        self.registry.persist(item.get("rt_id"), ref=item.get("proc_id"))

    def release(self, rt_id: str | None, reason: str = "exited") -> None:
        self.registry.release(rt_id, reason)

    # ---------- 工作流脚本进程（workflows._execute） ----------
    def workflow_spawned(self, rid: str, proc: Any, session_id: str | None = None) -> str | None:
        """工作流脚本子进程归「命令」档（§13 拍板：工作流脚本子进程进命令沙箱）。这里只登记；真正进沙箱是 workflows 里的 runtime.toml workflow.sandbox（默认关）。"""
        return self.registry.register("cmd", "workflow", [proc_entry(proc.pid, "workflow", time.time(), pgid=None)], ref=rid)

    # ---------- 浏览器窗口（browser.manager） ----------
    async def browser_started(self, e: Any, rt: Any) -> str | None:
        """窗口开好后登记它起的全部进程：虚拟显示三件套、Playwright driver、driver 的直接子进程（Chromium 或它外面的壳）。"""
        if getattr(e, "target", "local") == "phone" or not hasattr(rt, "proc_handles"):
            return None
        try:
            h = rt.proc_handles()
            rows = await asyncio.to_thread(procinfo.snapshot)
            procs = [dict(p) for p in h.get("procs", [])]
            by = procinfo.index(rows)
            homes: list[str] = []
            drv = h.get("driver_pid")
            if drv:
                row = by.get(drv)
                procs.append(proc_entry(drv, "driver", row.start if row else None))
                for r in procinfo.descendants(rows, drv):
                    if r.ppid == drv:
                        procs.append(proc_entry(r.pid, r.role if r.role != "other" else "browser_root", r.start))
                    if r.profile_dir and r.profile_dir not in homes:
                        homes.append(r.profile_dir)
            procs = list({p["pid"]: p for p in procs}.values())  # 同 pid 只留一条
            handles = {k: v for k, v in h.items() if k not in ("procs", "driver_pid")}
            if homes:
                handles["profile_dirs"] = homes
            declared, eff = pools.limits_for(self.app, "browser")
            rt_id = self.registry.register("browser", "window", procs, owner=getattr(e, "job_id", None) or "self", ref=e.task.task_id, handles=handles,
                                           limits=declared, effective=eff)
            e.rt_id = rt_id
            if rt_id and hasattr(rt, "on_aux_spawn"):
                rt.on_aux_spawn = lambda pid, role, start, rt_id=rt_id: self.registry.add_procs(rt_id, [proc_entry(pid, role, start)])
            return rt_id
        except Exception:
            log.warning("浏览器窗口登记失败（不影响运行）", exc_info=True)
            return None

    def browser_closing(self, e: Any) -> None:
        self.registry.set_state(getattr(e, "rt_id", None), "stopping")

    def browser_closed(self, e: Any, clean: bool = True) -> None:
        """close 走完才释放；没走完（异常 / 被取消）保持 stopping——进程可能还在，留给对账（C10：关不干净不能当没事）。"""
        rt_id = getattr(e, "rt_id", None)
        if not rt_id:
            return
        if clean:
            self.registry.release(rt_id, "closed")
            e.rt_id = None
        else:
            self.registry.set_state(rt_id, "stopping", reason="close_incomplete")

    def browser_killed(self, e: Any) -> None:
        """强杀只表示已请求停止；没有退出确认时保留登记。"""
        self.registry.set_state(getattr(e, "rt_id", None), "stopping", reason="kill_requested")

    # ---------- 任务到终态（jobs.registry 调进来） ----------
    STOP_OUTCOMES = ("cancelled", "failed", "expired")

    def release_owner(self, job_id: str, outcome: str, block: bool = False) -> list[str]:
        """任务到终态：把它名下（本次启动登记的）环境登记全部释放。取消 / 失败 / 过期的，登记过且起来时间对得上的进程一起停（oscompat.stop_tree）；
        正常结束 / 并入的不停进程（转到后台的命令比发起它的那一回合活得久，跑完自己会释放登记）。停进程放在后台线程里，不挡调用方；
        block=True 等它做完（测试用）。返回被处理的 rt_id。不抛。"""
        if not job_id or job_id == "self":
            return []
        try:
            mine = [r for r in self.registry.records() if r.get("owner") == job_id and r.get("boot_id") == self.registry.boot_id]
            if not mine:
                return []
            stop = outcome in self.STOP_OUTCOMES
            ids = [r["rt_id"] for r in mine]
            for r in mine:
                self.registry.set_state(r["rt_id"], "stopping" if stop else r.get("state", "running"), reason=f"owner_{outcome}" if stop else None)
            if not stop:
                return []
            t = bg.start_thread(self._stop_owned, mine, outcome, kind="runtime_release", name=f"rt-release-{job_id}")  # 停进程是阻塞调用：登记线程，不挡调用方
            if block:
                t.join(10)
            return ids
        except Exception:
            log.warning("任务终态释放环境登记失败（不影响运行）", exc_info=True)
            return []

    def _stop_owned(self, recs: list[dict], outcome: str) -> None:
        for r in recs:
            try:
                roots = [int(e["pid"]) for e in r["handles"]["procs"] if procinfo.same_start(e.get("start"), procinfo.start_of(int(e["pid"])))]
                if not roots or oscompat.stop_trees(roots, grace_s=0.3):
                    self.registry.release(r["rt_id"], f"owner_{outcome}")
            except Exception:
                log.warning("停 %s 名下的进程失败", r.get("rt_id"), exc_info=True)

    # ---------- 心跳（L2） ----------
    def beat(self, rt_id: str | None) -> bool:
        """远端环境（手机、云电脑）报心跳的入口；本机起的由 lease_tick 代报。"""
        return self.registry.beat(rt_id)

    def lease_tick(self, now: float | None = None, alive: Any = None, killer: Any = None) -> list[dict]:
        """做一轮心跳：本次启动登记的、带租约的记录，只要它的进程里还有活的（或根本没有进程可查）就替它报一次；
        然后把连续两次没报的判 lost——登记里拿掉、给 owner 发 lease.lost（owner 的状态不动，L6）；runtime.toml lease.reap 开着且进程其实还在时，
        只收「登记过 + 起来时间对得上」的。返回这一轮判丢的记录。不抛。"""
        try:
            from . import events, reconcile

            alive = alive or procinfo.alive
            for r in self.registry.records():
                if not r.get("lease") or r.get("boot_id") != self.registry.boot_id or r.get("state") not in ("running", "paused"):
                    continue
                pids = [int(p["pid"]) for p in r["handles"]["procs"]]
                if not pids or any(alive(p) for p in pids):
                    self.registry.beat(r["rt_id"], now)
            lost = self.registry.overdue(now)
            for r in lost:
                alive_now = [e for e in r["handles"]["procs"] if alive(int(e["pid"]))]
                reaped = []
                if alive_now and conf.value("lease.reap", False):
                    kill = killer or reconcile.default_killer
                    for e in alive_now:
                        if procinfo.same_start(e.get("start"), procinfo.start_of(int(e["pid"]))) and kill(e, r):
                            reaped.append(e["pid"])
                elif alive_now:
                    log.warning("运行环境 %s（%s）心跳停了但进程还在，没收（runtime.toml lease.reap 关着）", r["rt_id"], r.get("profile"))
                self.registry.drop(r["rt_id"], "lost", reason="heartbeat_missed", reaped=reaped or None)
                events.emit(self.app, events.LEASE_LOST, r.get("owner") or "self", r["rt_id"], reason="heartbeat_missed", profile=r.get("profile"))
            return lost
        except Exception:
            log.warning("心跳检查失败（不影响运行）", exc_info=True)
            return []

    def lease_every(self) -> float:
        """心跳巡检的间隔（秒）：gateway 里经 app.job_manager.loop 登记，先等一个间隔再做一拍（线程里 lease_tick）。"""
        return max(1.0, min(float(conf.value("lease.heartbeat_s", 30) or 30), 10.0))

    # ---------- 磁盘到「只读」档（L9：已有的环境 paused，不收进程） ----------
    def disk_level_changed(self, old: str, new: str) -> None:
        """diskspace.state 发现档位变了时调：到 readonly → 本次启动登记的、在跑的环境标 paused 并给 owner 发事件 lease.paused；离开 readonly → 恢复。
        只标状态、不动任何进程（§4.4：「暂停：不收进程」）。不抛。"""
        try:
            from . import events

            mine = [r for r in self.registry.records() if r.get("boot_id") == self.registry.boot_id]
            if new == "readonly" and old != "readonly":
                for r in mine:
                    if r.get("state") == "running":
                        self.registry.set_state(r["rt_id"], "paused", reason="disk_readonly")
                        events.emit(self.app, events.LEASE_PAUSED, r.get("owner") or "self", r["rt_id"], reason="disk_readonly", profile=r.get("profile"))
            elif old == "readonly" and new != "readonly":
                for r in mine:
                    if r.get("state") == "paused" and r.get("reason") == "disk_readonly":
                        self.registry.set_state(r["rt_id"], "running", reason="disk_recovered")
        except Exception:
            log.warning("磁盘档位变化时更新登记失败（不影响运行）", exc_info=True)

    # ---------- 浏览器窗口池 ----------
    async def window_acquire(self, e: Any) -> None:
        """开本机窗口前拿一个名额：满了排队（不拒绝），排队太久抛 pools.PoolTimeout。"""
        from ..model import model_gate

        await self.window_pool.acquire(e.task.task_id, tier=model_gate.priority())

    def window_release(self, e: Any) -> None:
        """窗口关了 / 没开成：还名额（没拿过名额也安全）。"""
        try:
            self.window_pool.release(e.task.task_id)
        except Exception:
            log.debug("window_release", exc_info=True)

    # ---------- 重启对账 ----------
    def reconcile(self, reap: bool | None = None) -> dict:
        """做一次对账并记下报告。reap 要同时满足「调用方要求」和「runtime.toml reconcile.reap 开着（默认开）」才会真收；不传 reap 时跟 runtime.toml。"""
        from . import reconcile as rc

        allowed = bool(conf.value("reconcile.reap", True))
        want = allowed if reap is None else bool(reap) and allowed
        rep = rc.run(self, reap=want)
        self.app.job_manager.report.note("runtime", rep)  # 对账报告只有一份（jobs/report.py）：进程对账是它的 runtime 部分
        return rep

    def boot(self) -> dict | None:
        """gateway.serve 启动时调一次（在 procs.recover 之后）：做一次启动对账。不抛。"""
        self._log_effective()
        try:
            from . import reconcile as rc

            rep = self.reconcile()
            self.app.job_manager.report.save()
            level = logging.WARNING if rep["orphans"] or rep["residue"] or rep["reaped"] else logging.INFO
            log.log(level, "运行环境对账：%s%s", rc.summary(rep), "（自动收了登记过且对得上的）" if rep["reaped"] else "（只报告，没动进程）")
            return rep
        except Exception:
            log.warning("运行环境对账失败（不影响启动）", exc_info=True)
            return None

    def _log_effective(self) -> None:
        """启动时把「写了但没生效」的限额记一行警告（§5.4 规则 4：没生效要直说）。只读 cgroup 文件，不起进程。"""
        try:
            for kind in ("cmd", "browser"):
                declared, eff = pools.limits_for(self.app, kind)
                bad = pools.not_effective(eff or {})
                if bad:
                    log.warning("资源限额没生效（%s）：%s", "命令" if kind == "cmd" else "浏览器", "；".join(bad))
        except Exception:
            log.debug("effective 采样失败", exc_info=True)

    def pools_status(self) -> dict:
        """各池占用、每条登记的用量、限额写的 / 实际生效的。"""
        usage = pools.sample_usage(self.registry.records())
        return {"pools": pools.snapshot(self.app, self, usage), "usage": usage,
                "limits": {k: {"declared": (d := pools.limits_for(self.app, k))[0], "effective": d[1]} for k in ("cmd", "browser")},
                "window_queue": self.window_pool.snapshot()}

    def _recent_events(self) -> list[dict]:
        """最近交给任务登记的环境事件（任务登记那边留的小环；任务管理器没开就没有）。"""
        jobs = getattr(self.app, "job_manager", None)
        reg = jobs.peek() if jobs is not None and hasattr(jobs, "peek") else None
        return list(getattr(reg, "env_events", [])[-20:]) if reg is not None else []

    def status(self) -> dict:
        from . import nesting

        return {"boot_id": self.registry.boot_id, "records": [
                    {k: r.get(k) for k in ("rt_id", "profile", "kind", "owner", "ref", "state", "boot_id", "created_at")} | {"pids": [e["pid"] for e in r["handles"]["procs"]]}
                    for r in self.registry.records()],
                "last_reconcile": self.app.job_manager.report.part("runtime"), "events": self._recent_events(), "pools": self.pools_status(), "nesting": nesting.report(self.app)}

    def close(self) -> None:
        """Core 正常关停：登记表里还没写的补写一次。不抛。"""
        try:
            self.registry.flush()
        except Exception:
            log.warning("关停时补写登记表失败", exc_info=True)


def services() -> list:
    from ..base.lifecycle import Service

    def lease_watch(app, ctx) -> None:
        env = app.runtime_env
        ctx.jm.loop("lease_watch", lambda: ctx.jm.thread(env.lease_tick, kind="runtime_lease"), every_s=env.lease_every, first_delay_s=env.lease_every, stop=ctx.stop)

    return [Service("runtime_env.lease_watch", "U08-runtime-exec", "background", lease_watch, kind="loop", needs_gateway=True)]
