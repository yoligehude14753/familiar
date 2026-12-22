# 一份对账报告（M47）：进程对账（runtime/reconcile.py）和任务对账（jobs/reconcile.py）各自的判定逻辑不变，结果并进同一份记录，
# 带同一个启动编号（app.boot_id，M29 已统一）。读取口只有这里：app.job_manager.report.last() / .part("runtime" | "jobs") / .history()。
# 落库：kv `reconcile.report`，最近 KEEP 份（每次启动一份，同一次启动里进程、任务两部分往同一份里写）。旧键 `jobs.reconcile.report` 启动时删一次（boot 表第一步）。
from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .manager import Jobs

log = logging.getLogger("pam.jobs")
REPORT_KV = "reconcile.report"
OLD_REPORT_KV = "jobs.reconcile.report"
KEEP = 10
PARTS = ("runtime", "jobs")


class Report:
    def __init__(self, jm: "Jobs"):
        self.jm = jm
        self._cur: dict | None = None

    def _boot_id(self) -> str:
        return str(getattr(self.jm.app, "boot_id", "") or "")

    def note(self, part: str, rep: dict | None) -> None:
        """记一部分结果（只在内存里；落库用 save）。"""
        if part not in PARTS:
            raise ValueError(f"对账报告只有 {PARTS}：{part!r}")
        bid = self._boot_id()
        if self._cur is None or self._cur.get("boot_id") != bid:
            self._cur = {"boot_id": bid, "at": self.jm.clock(), "runtime": None, "jobs": None}
        self._cur[part] = rep

    def part(self, name: str) -> dict | None:
        return None if self._cur is None else self._cur.get(name)

    def last(self) -> dict | None:
        return self._cur

    def history(self) -> list[dict]:
        try:
            v = json.loads(self.jm.app.db.kv_get(REPORT_KV) or "[]")
        except (ValueError, TypeError):
            return []
        return v if isinstance(v, list) else []

    def save(self) -> None:
        """把这一次启动的这一份落库（同一个启动编号只占一份，后写的覆盖先写的）。出错不抛。"""
        if self._cur is None:
            return
        try:
            rows = [r for r in self.history() if isinstance(r, dict) and r.get("boot_id") != self._cur["boot_id"]]
            rows = rows[-(KEEP - 1):] + [self._cur]
            self.jm.app.db.kv_set(REPORT_KV, json.dumps(rows, ensure_ascii=False, default=str))
        except Exception:
            log.warning("对账报告写不进库（日志里有）", exc_info=True)

    def drop_old_key(self) -> bool:
        """旧键 jobs.reconcile.report：启动时删一次。"""
        try:
            db: Any = self.jm.app.db
            if db.kv_get(OLD_REPORT_KV) is None:
                return False
            db.kv_set(OLD_REPORT_KV, None)
            return True
        except Exception:
            log.warning("旧对账报告键删不掉", exc_info=True)
            return False
