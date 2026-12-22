"""运行环境登记表（设计文档 §4.1 / §9 步 2）：每个命令、浏览器窗口、附属进程「是谁的、占着哪些进程（pid + 起来时间）、什么状态」。

- 存法（§13 拍板）：kv `runtime.registry` 存一份 JSON 文档（当前登记），另追加 `<数据目录>/runtime/audit.jsonl` 记登记 / 释放 / 收走的流水；不建表。
  卸载整个数据目录一起清掉，不留残余。
- 读它做决定的只有启动对账和租约心跳（runtime/reconcile.py、env.lease_tick）。
- 落盘（M29 A1）：内存为主。一次性命令（persist=False）只进内存、不写 kv；长驻的才落盘，且合并到每秒最多写一次（SAVE_GAP_S，余下的由一个守护定时器补写）。
  正常关停时调 flush() 把没写的补上。
- 绝不抛：登记失败只记一行日志，不能因为登记坏了让命令起不来或浏览器窗口关不掉。
- 只记句柄，不记内容：命令原文、页面、输出都不进登记表和流水（L8）。命令用 proc_id 指代，浏览器用 task_id。
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..jobs import bg
from . import conf

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.runtime.registry")

KV_KEY = "runtime.registry"
AUDIT_REL = "runtime/audit.jsonl"
MAX_RECORDS = 500  # 登记表的硬上限：满了先丢「上个进程留下的、最旧的」，永不无限长
AUDIT_MAX_MB = 1.0
AUDIT_KEEP = 2
_ROTATE_EVERY = 64

SAVE_GAP_S = 1.0  # 登记表写 kv 的最小间隔：之内的改动合并，到点补写一次

STATES = ("running", "paused", "stopping", "stopped")


def _now() -> float:
    return time.time()


def proc_entry(pid: int, role: str, start: float | None, **extra: Any) -> dict:
    """一个进程句柄。start=spawn 时记的时间或 ps 推算值；None 表示没拿到（对账时不能确认 → 不收，只报告）。"""
    return {"pid": int(pid), "role": role, "start": round(start, 3) if start is not None else None, **extra}


class Registry:
    def __init__(self, app: "App", boot_id: str | None = None):
        self.app, self.db = app, app.db
        # 这个 Core 进程的身份：记录里的 boot_id 不是它就是「上次留下的」。与任务登记（jobs.registry）共用 App 上生成的那一个（M29 A2）
        bid = boot_id or getattr(app, "boot_id", None)  # boot_id 参数只给测试造「上次启动留下的」记录用
        self.boot_id = bid if isinstance(bid, str) and bid else "boot_" + uuid.uuid4().hex[:12]
        self._lock = threading.RLock()
        self._recs: dict[str, dict] | None = None
        self._n_audit = 0
        self._dirty = False
        self._last_write = float("-inf")  # time.monotonic()；第一次改动立刻写
        self._flush_wait: threading.Event | None = None  # 延迟补写的那条登记线程在等它：set = 取消这次补写（提前写掉了）
        self.writes = 0  # 写过几次 kv（测试和状态用）
        self._beats: dict[str, float] = {}  # rt_id → 最近一次心跳时刻（只放内存：5 秒一次的心跳不值得写库）

    # ---------- 存取 ----------
    def _load(self) -> dict[str, dict]:
        if self._recs is None:
            try:
                raw = self.db.kv_get(KV_KEY)
                doc = json.loads(raw) if raw else {}
                recs = doc.get("records") if isinstance(doc, dict) else None
                self._recs = {k: v for k, v in (recs or {}).items() if isinstance(v, dict)}
            except Exception:  # 坏文档当空：对账只会少报，不会误收
                log.warning("运行环境登记表读不出来，当作空表", exc_info=True)
                self._recs = {}
        return self._recs

    def _save(self, rec: dict | None = None) -> None:
        """登记表有改动：标脏并按「每秒最多写一次」落盘。rec 是被改的那一条，一次性命令（persist=False）不触发落盘。"""
        if rec is not None and not rec.get("persist", True):
            return
        with self._lock:
            self._dirty = True
            wait = self._last_write + SAVE_GAP_S - time.monotonic()
            if wait <= 0:
                self._write()
            elif self._flush_wait is None:
                ev = self._flush_wait = threading.Event()
                bg.start_thread(self._timed_flush, wait, ev, kind="runtime_flush", name="runtime.registry_flush")

    def _timed_flush(self, wait: float, cancelled: threading.Event) -> None:
        if cancelled.wait(wait):  # 到点前别处已经写掉了
            return
        try:
            self.flush()
        except Exception:
            log.warning("运行环境登记表补写失败", exc_info=True)

    def flush(self) -> None:
        """把还没写的改动写进 kv（关停时、测试里读之前调）。没有改动什么都不做。"""
        with self._lock:
            if self._dirty:
                self._write()

    def _write(self) -> None:
        recs = self._load()
        if len(recs) > MAX_RECORDS:
            old = sorted((r for r in recs.values() if r.get("boot_id") != self.boot_id), key=lambda r: r.get("updated_at", 0))
            for r in old[: len(recs) - MAX_RECORDS]:
                recs.pop(r["rt_id"], None)
        keep = {k: v for k, v in recs.items() if v.get("persist", True)}  # 一次性命令只在内存里
        ev, self._flush_wait = self._flush_wait, None
        if ev is not None:
            ev.set()
        self._last_write = time.monotonic()
        try:
            self.db.kv_set(KV_KEY, json.dumps({"v": 1, "records": keep}, ensure_ascii=False, separators=(",", ":")))
        except Exception:  # 写不进去：保持「有改动」，下一次改动 / 补写 / 关停时再写；绝不抛（本文件头：登记坏了不能让命令起不来）
            log.warning("运行环境登记表写不进去，稍后重试", exc_info=True)
            return
        self._dirty = False
        self.writes += 1

    def persist(self, rt_id: str | None, ref: str | None = None) -> None:
        """一次性命令转成长驻（转到后台）：从这刻起落盘，上次留下的才对得上账。"""
        if not rt_id:
            return
        try:
            with self._lock:
                rec = self._load().get(rt_id)
                if not rec or rec.get("persist", True):
                    return
                rec["persist"] = True
                if ref:
                    rec["ref"] = ref
                self._save(rec)
        except Exception:
            log.warning("运行环境登记转长驻失败", exc_info=True)

    def records(self) -> list[dict]:
        """当前登记的拷贝（对账 / 状态用）。"""
        with self._lock:
            return [json.loads(json.dumps(r)) for r in self._load().values()]

    def get(self, rt_id: str) -> dict | None:
        with self._lock:
            r = self._load().get(rt_id)
            return json.loads(json.dumps(r)) if r else None

    # ---------- 流水 ----------
    def audit_path(self) -> Path | None:
        d = getattr(getattr(self.app, "cfg", None), "data_dir", None)
        return Path(d) / AUDIT_REL if d else None

    def audit(self, event: str, rec: dict | None = None, **info: Any) -> None:
        """追加一行流水：时间、事件、记录的元数据（profile/kind/owner/状态）。不写命令、不写任何内容。"""
        p = self.audit_path()
        if p is None:
            return
        line = {"t": round(_now(), 3), "event": event, "boot_id": self.boot_id}
        if rec:
            line.update({k: rec.get(k) for k in ("rt_id", "profile", "kind", "owner", "ref", "state") if rec.get(k) is not None})
            pids = [e.get("pid") for e in (rec.get("handles") or {}).get("procs", [])]
            if pids:
                line["pids"] = pids
        line.update({k: v for k, v in info.items() if v is not None})
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False, separators=(",", ":")) + "\n")
            self._n_audit += 1
            if self._n_audit % _ROTATE_EVERY == 0:
                from ..store import retention

                retention.rotate_log(p, max_mb=AUDIT_MAX_MB, keep=AUDIT_KEEP)  # 和 pam-core.log 同一个轮转法
        except OSError:
            log.debug("运行环境流水写不进去", exc_info=True)

    # ---------- 写 ----------
    def register(self, profile: str, kind: str, procs: list[dict], owner: str = "self", tier: int | None = None, ref: str | None = None,
                 handles: dict | None = None, limits: dict | None = None, effective: dict | None = None, persist: bool = True) -> str | None:
        try:
            with self._lock:
                rt_id = "rt_" + uuid.uuid4().hex[:10]
                t = _now()
                rec = {"rt_id": rt_id, "profile": profile, "kind": kind, "owner": owner or "self", "tier": tier, "ref": ref, "state": "running",
                       "handles": {**(handles or {}), "procs": list(procs)}, "limits": {"declared": limits, "effective": effective},
                       "boot_id": self.boot_id, "created_at": round(t, 3), "updated_at": round(t, 3)}
                if not persist:
                    rec["persist"] = False  # 一次性命令：只在内存里，转后台时 persist() 才落盘
                # §4.1 lease：{expire_at, heartbeat_s, last_beat}；expire_at 留空 = 不按时间到期（浏览器窗口的 2 小时租约在 browser/lease.py）
                rec["lease"] = {"expire_at": None, "heartbeat_s": float(conf.value("lease.heartbeat_s", 30) or 30), "last_beat": round(t, 3)}
                self._load()[rt_id] = rec
                self._save(rec)
            self.audit("registered", rec)
            return rt_id
        except Exception:
            log.warning("运行环境登记失败（不影响运行）", exc_info=True)
            return None

    def add_procs(self, rt_id: str | None, procs: list[dict]) -> None:
        """已登记的记录上补进程（浏览器窗口的剪贴板助手是用到才起的）。同 pid 的替换。"""
        if not rt_id:
            return
        try:
            with self._lock:
                rec = self._load().get(rt_id)
                if not rec:
                    return
                have = {e["pid"]: e for e in rec["handles"]["procs"]}
                have.update({e["pid"]: e for e in procs})
                rec["handles"]["procs"] = list(have.values())
                rec["updated_at"] = round(_now(), 3)
                self._save(rec)
            self.audit("procs_added", rec)
        except Exception:
            log.warning("运行环境登记补进程失败", exc_info=True)

    def set_state(self, rt_id: str | None, state: str, reason: str | None = None) -> None:
        if not rt_id:
            return
        try:
            with self._lock:
                rec = self._load().get(rt_id)
                if not rec or rec.get("state") == state:
                    return
                rec["state"], rec["updated_at"] = state, round(_now(), 3)
                if reason is not None:
                    rec["reason"] = reason  # 最后一次状态变化的原因（§4.2 reason 字段；只放原因代号，不放内容）
                self._save(rec)
            self.audit("state", rec, reason=reason)
        except Exception:
            log.warning("运行环境登记改状态失败", exc_info=True)

    # ---------- 心跳（L2） ----------
    def beat(self, rt_id: str | None, now: float | None = None) -> bool:
        """报一次心跳。返回这条登记是不是还在、带着租约。"""
        if not rt_id:
            return False
        with self._lock:
            rec = self._load().get(rt_id)
            if not rec or not rec.get("lease"):
                return False
            self._beats[rt_id] = _now() if now is None else now
            return True

    def last_beat(self, rec: dict) -> float | None:
        lease = rec.get("lease") or {}
        b = self._beats.get(rec.get("rt_id", ""))
        return max(x for x in (b, lease.get("last_beat")) if x is not None) if (b is not None or lease.get("last_beat") is not None) else None

    def overdue(self, now: float | None = None, misses: int = 2) -> list[dict]:
        """本次启动登记的、带租约、在跑或暂停、连续 misses 次（默认 2）没报心跳的记录。上个进程留下的归对账管，不在这里。"""
        now = _now() if now is None else now
        out = []
        for r in self.records():
            lease = r.get("lease")
            if not lease or r.get("boot_id") != self.boot_id or r.get("state") not in ("running", "paused"):
                continue
            last = self.last_beat(r)
            if last is not None and now - last > misses * float(lease.get("heartbeat_s") or 30):
                out.append(r)
        return out

    def release(self, rt_id: str | None, reason: str = "exited") -> bool:
        """进程都没了：从登记表拿掉，流水里留一行。返回有没有这条。"""
        if not rt_id:
            return False
        try:
            with self._lock:
                rec = self._load().pop(rt_id, None)
                self._beats.pop(rt_id, None)
                if rec is None:
                    return False
                self._save(rec)
            self.audit("released", rec, reason=reason)
            return True
        except Exception:
            log.warning("运行环境登记释放失败", exc_info=True)
            return False

    def drop(self, rt_id: str, event: str, **info: Any) -> None:
        """对账用：不看开关（对账本身有自己的开关）拿掉一条，流水记原因（lost / stale / reaped）。"""
        try:
            with self._lock:
                rec = self._load().pop(rt_id, None)
                self._beats.pop(rt_id, None)
                if rec is None:
                    return
                self._save(rec)
            self.audit(event, rec, **info)
        except Exception:
            log.warning("运行环境登记清理失败", exc_info=True)
