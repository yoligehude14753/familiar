# 步 2：启动与每小时对账（docs/design/task-system.md）——report：只报告，不替任何 owner 改任何状态；enforce：只对重活类型（策略表 [work.kinds.*] 里有条目的）动手，其余类型仍只报告。
# 做什么：
#   1. 启动对账（why="boot"，调度器起来、各 owner 的 recover 都跑过之后叫一次）：把「上次启动留下的」job——上次在办的（Registry.prev）和上次排着没动的（活账里 boot_id 不是这次的）——
#      对到现在的现实上：现在的现实 = 先镜像一次（各 owner 的 recover 已经改过各自的表）再看。分五类：
#        resumed  owner 把它接着做了（现在在办）　　requeued  owner 放回队列了（现在排队 / 等算力）
#        failed   owner 的表里记了没做成（带原因）　cancelled  owner 的表里记了取消　　　　ended  各处都不再列出它（结果以各自的表为准）
#   2. 每小时对账（why="hourly"）：同样处理新出现的旧启动遗留（一般没有），再查「现在在办的 job 在 owner 自己的表里是不是已经有了终局」（stale，登记表还当它在办）。
# 只动自己的：只处理登记过的、boot_id 不是这次的 job（J14）；对完把这些 job 的 boot_id 记成这次（登记表自己的记账，不是状态改动），所以连续两次不重复处理、不重复报告（J13）。
# 报告：日志一行 + 并进那一份对账报告（jobs/report.py，和进程对账同一份、同一个启动编号）；没有任何内容可报的小时对账只更新内存，不写库不写日志。
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from . import delegation, outcome as owner, policy
from . import registry as R

if TYPE_CHECKING:
    from .manager import Jobs

log = logging.getLogger("pam.jobs")
MAX_ITEMS = 50
STALE_SCAN_CAP = 200


def managed(j: R.Job) -> bool:
    """对账 enforce 认的类型：走过重活入口的，或策略表里有条目的。"""
    return j.via == "heavy" or policy.known(j.kind)


class Reconciler:
    def __init__(self, jm: "Jobs"):
        self.jm = jm

    def run(self, why: str = "boot") -> dict | None:
        """对一次账。出错不抛（返回 None）：对账只是报告，不能挡启动或调度。"""
        try:
            return self._run(why)
        except Exception:
            log.warning("登记表：对账出错（只报告，不挡任何事）", exc_info=True)
            return None

    def _run(self, why: str) -> dict:
        jm = self.jm
        reg = jm.registry
        old = {jid: j for jid, j in reg.prev.items() if j.boot_id != reg.boot_id}  # 先点名：上次启动留下的（镜像一对账可能就把排着的收了，点晚了就漏）
        for jid, j in reg.jobs.items():
            if j.boot_id != reg.boot_id and jid not in old:
                old[jid] = j
        delegation.reap_stale(jm.app)  # 上一次启动留下的交办根：那一轮随进程没了，记被重启打断（owner 的 recover 已经改过各自的表，对的是「现在」）
        now = jm.clock()
        items: list[dict] = []
        counts = {"resumed": 0, "requeued": 0, "failed": 0, "cancelled": 0, "ended": 0}
        mode = policy.reconcile_mode()
        for jid, j in sorted(old.items()):
            acted = self._enforce(reg, jid, j) if mode == "enforce" and managed(j) else None
            kind_of, reason = acted or self._classify(reg, jid, j)
            counts[kind_of] += 1
            if len(items) < MAX_ITEMS:
                items.append({"job_id": jid, "kind": j.kind, "was": j.state, "now": kind_of, "reason": reason})
        for jid in list(old):
            reg.prev.pop(jid, None)
            live = reg.jobs.get(jid)
            if live is not None:
                live.boot_id = reg.boot_id  # 登记表自己的记账：这件事已经对过了
        stale = self._stale(reg)
        report = {"at": now, "why": why, "boot_id": reg.boot_id, "mode": mode, "prev": len(old), **counts, "stale": stale, "items": items}
        jm.report.note("jobs", report)
        if old or stale or why == "boot":
            jm.report.save()
        if old:
            log.info("登记表对账（%s）：上次启动留下 %s 件，接着做 %s、放回队列 %s、记没做成 %s、取消 %s、不再列出 %s；在办却已有终局 %s 件",
                     why, len(old), counts["resumed"], counts["requeued"], counts["failed"], counts["cancelled"], counts["ended"], len(stale))
        elif stale:
            log.warning("登记表对账（%s）：%s 件登记表里还在办、owner 的表里已有终局：%s", why, len(stale), ", ".join(s["job_id"] for s in stale[:5]))
        reg.save()
        return report

    def _enforce(self, reg: R.Registry, jid: str, j: R.Job) -> tuple[str, str] | None:
        """重活类型的执行（不新增状态词）：never → failed(outcome_unknown)，不重新入队（上次做到哪一步不知道，不能当没做）；
        safe → 放回队列（QUEUED，保留先来后到；等调用方重新提交同一 (kind, key) 时接上）；drop → cancelled。出错不抛。"""
        replay = policy.spec(j.kind).replay
        live = reg.jobs.get(jid)
        try:
            if replay == "safe":
                if live is not None and live.live:
                    return "requeued", "safe"
                reg.begin(j.kind, j.key, label=j.label, state=R.QUEUED, via="heavy", counts=False, enq_at=j.enq_at or None, owner=j.owner, origin=j.origin, parent=j.parent, session_id=j.session_id, delegation_id=j.delegation_id)
                return "requeued", "safe"
            target = live if live is not None and live.live else j
            if replay == "drop":
                reg.transition(target, R.CANCELLED, "dropped_on_restart", "dropped")
                return "cancelled", "dropped_on_restart"
            reg.transition(target, R.FAILED, "outcome_unknown", "outcome_unknown")
            return "failed", "outcome_unknown"
        except R.IllegalTransition:
            return None

    def _classify(self, reg: R.Registry, jid: str, j: R.Job) -> tuple[str, str]:
        live = reg.jobs.get(jid)
        if live is not None and live.live and owner.alive(self.jm.app, live) is False:  # 登记表里留着它，但 owner 重启后没接它：照 owner 的表收工
            outcome, reason = owner.of(self.jm.app, live)
            try:
                reg.finish(live, outcome, reason)
            except R.IllegalTransition:
                reg.jobs.pop(jid, None)
        elif live is not None and live.live:  # 现在活账里有它：排着 / 等算力 = 放回队列，其余 = 接着做
            return ("requeued" if live.state in (R.QUEUED, R.WAITING_COMPUTE) else "resumed"), ""
        elif not j.live and j.outcome:  # 已经收了的：照收的结果
            outcome, reason = j.outcome, j.outcome_reason
        else:  # 上次在办的、这次没人接：问 owner 自己的表怎么记的
            outcome, reason = owner.of(self.jm.app, j)
        if outcome == R.FAILED:
            return "failed", reason
        if outcome == R.CANCELLED:
            return "cancelled", reason
        return "ended", reason

    def _stale(self, reg: R.Registry) -> list[dict]:
        """登记表里还在办、owner 自己的表里已经不认的：照 owner 的表收工（原生登记漏了收尾时的兜底）；owner 记了没做成 / 取消的列进报告。"""
        out: list[dict] = []
        for j in list(reg.jobs.values())[:STALE_SCAN_CAP]:
            if j.state not in R.ACTIVE_STATES or j.kind == "turn" or owner.alive(self.jm.app, j) is not False:
                continue
            outcome, reason = owner.of(self.jm.app, j)
            if outcome in (R.FAILED, R.CANCELLED):
                out.append({"job_id": j.job_id, "state": j.state, "owner_says": outcome, "reason": reason})
            try:
                reg.finish(j, outcome, reason)
            except R.IllegalTransition:
                reg.jobs.pop(j.job_id, None)
        return out
