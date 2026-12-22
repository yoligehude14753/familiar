#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WP-08 / Suite T5：读写混合长程压测（soak_rw）——并发账本写入 + 检视任务（含故意超时/取消）+ 只读访客查询。

这是什么：
  一段可控时长的读写混合压测。W 个写线程并发往 `<project>/.familiar/iterations.jsonl` 追加 add 行（真账本、
  真文件锁、真 fsync），M 个读线程反复整份读回（只读字节、逐行 JSON 解析，模拟访客查询），K 个检视 worker
  每轮起一个**子进程**跑检视，并按任务序号人为制造一次超时、一次取消、一次正常完成。结束后逐条算清
  5 条不变量，原始指标落盘到项目受控目录 `<repo>/.familiar-bench/runs/<run_id>/`：
    summary.json    这一轮的配置、计数、延迟分位、不变量结论、明细样本
    timeline.jsonl  每事件一行（写时 flush，父进程中途崩了也能拿到已有轨迹）
  以及被压的 bench 项目本身（project/）、检视子进程的工作副本（scratch/review-<n>/）。

为什么坚持写进项目受控目录、硬拒 /tmp：
  /tmp、/var/tmp、/dev/shm 与 $TMPDIR 是「可被系统随时清、也可能被别人预置同名文件」的地方。压测产物
  要拿来复盘（丢行、坏行、僵尸版本的具体样本都在这儿），落在临时目录里等于把证据交给清理策略；更糟的是
  落在共享的 /tmp 里，别人放一个同名路径就能把写入引到别的账本上。所以本脚本在**动手之前**就归一化
  `--out-root` / `--run-id`，一旦解析结果落在禁写区（含 `$TMPDIR` 及其子目录）就直接退出码 4、只打一行
  `bench_out_forbidden`；跑完再比对 `/tmp`、`/var/tmp`、`/dev/shm` 的目录快照，新增且命中 `soak_rw`/
  `bench`/`run-` 名字的记为 `tmp_hits`，写进 `no_tmp_output`。

口径（逐条都在结束时真算，不写死 true）：
  1) 0 丢行：`rows_planned == rows_acked`，最终账本按 `row_id` 去重后每个计划过的 `row_id` 恰好出现一次。
     `rows_planned` 在**追加之前**加一（记录意图）、`rows_acked` 加上追加器返回的行数，所以写失败必然
     表现为 planned > acked，不会被「成功了才计 planned」这种写法掩盖。
  2) 0 JSONL 损坏：最终账本逐行 `json.loads`，`bad_lines` 必须为 0，且解析出的行数必须等于文件有效行数
     （有 pam 时用 `pam.iteration.ledger.read_events()`，它自己就跳过坏行）。
  3) 0 死锁：所有 worker 线程在 `duration + 30s` 内 join 完（超时的线程名记进 `join_timeouts`）；
     `lock_errors == 0`；单次写等待最大值 < 5s；进程整体 wall time ≤ `duration + 60s`。
  4) 账本 0 僵尸版本：对事件流做 fold（有 pam 用 `pam.iteration.ledger.fold()`，否则本文件的兜底 fold），
     再按四条硬指标查：同一 `version` 出现多次、同一 `it_id` 出现多次、`add` 行 `parent` 非空却指向不存在的
     `it_id`、`patch` 行的 `target_it_id` 找不到。命中项全部列进 `zombie_versions`，必须为空。
  5) `/tmp` 零输出：见上（快照差分 + 输出目录禁写区判定）。

依赖：
  只用标准库；`pam` 是**可选**依赖（`PYTHONPATH=core/src` 引得到就用，引不到就整份走本文件的兜底实现，
  `ledger_impl` 在 summary 里标 `pam` 还是 `stdlib`）。兜底实现是等价的 `fcntl.flock` + `os.write` + `os.fsync`
  追加器 + 逐行读回 + 最小 fold，语义对齐 `pam.iteration.ledger`：跨进程排他锁、拿不到锁按轮询重试、
  写成功才 fsync、读回容忍坏行。

CLI：
  soak_rw.py --duration 45 --writers 6 --readers 8 --reviews 4
             [--run-id ID] [--out-root DIR] [--project DIR] [--seed N]
             [--review-timeout 2.0] [--writer-sleep 0.0] [--reader-sleep 0.05]
             [--review-cancel-after 0.05] [--progress-every 5] [--quiet]
  soak_rw.py --review-child <scratch_project_dir>     # 子模式：跑一次检视，正常结束退出 0

退出码：
  0  全部不变量通过
  3  参数错（非法值、run-id 含路径分隔符等）
  4  输出目录落在 /tmp 一类禁写区（打印 `bench_out_forbidden`）
  5  不变量失败（stderr 列出失败项）
  1  压测过程本身崩了（未预期异常）

stdout 约定：结束时**总是**打一行 `SUMMARY_JSON: {...}`（紧凑 JSON），pytest 直接解析这一行。
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:  # POSIX 跨进程文件锁：兜底追加器靠它；Windows 上没有 fcntl，退化成只有进程内锁
    import fcntl
except ImportError:  # pragma: no cover - 只在 Windows 触发
    fcntl = None  # type: ignore[assignment]

try:  # pam 是可选依赖：有就用仓库实现（真锁 + 真 schema 校验），没有就走本文件的兜底
    from pam.iteration import ledger as _pam_ledger
except Exception:  # noqa: BLE001 - 任何导入失败都只意味着「这台机器没有 pam」
    _pam_ledger = None

try:  # 域错误：只有 pam 在时才有真身，其他分支只用到 .code
    from pam.group_core.errors import GroupError
except Exception:  # noqa: BLE001

    class GroupError(Exception):  # type: ignore[no-redef]
        """pam 不在时的同名替身：保留 `.code`，让写者线程的 except 分支统一处理。"""

        def __init__(self, code: str, detail: str = "") -> None:
            super().__init__(f"{code}: {detail}")
            self.code = code
            self.detail = detail


# ---------------------------------------------------------------- 常量

LEDGER_IMPL = (
    "pam"
    if (_pam_ledger is not None and hasattr(_pam_ledger, "append_events_sync"))
    else "stdlib"
)
BENCH_ROW_PREFIX = "bench-"
PROJECT_ID = "bench_proj"
SESSION_ID = "sess_bench"
DELIVERABLE_REL = "交付物/bench.md"
LEDGER_REL = ".familiar/iterations.jsonl"
LOCK_TIMEOUT = 2.0  # 写者单次抢锁上限（秒）：与 §3 WP-08 的 2.0 对齐
LOCK_RETRIES = 3
FORCED_TIMEOUT_S = 0.01  # 序号 %3==0 的检视：故意极小，必须超时
MAX_LOCK_WAIT_S = 5.0  # 单次写等待超过这个数就按「疑似死锁」判
JOIN_GRACE_S = 30.0  # 线程 join 宽限（不变量 3 的 deadline）
WALL_GRACE_S = 60.0  # 进程整体 wall time 宽限
CHILD_MIN_RUNTIME_S = (
    0.35  # 检视子进程最短运行时：parent 的 0.01s 超时与 0.05s 取消才抓得住
)
COPY_CAP_BYTES = (
    4 * 1024 * 1024
)  # scratch 副本里账本的截取上限（长跑时账本可到几百 MB，整份复制会拖死 IO）
BAD_SAMPLE_MAX = 10
FORBIDDEN_ROOTS = ("/tmp", "/var/tmp", "/dev/shm")
TMP_SCAN_DIRS = ("/tmp", "/var/tmp", "/dev/shm")


# ---------------------------------------------------------------- 时间与路径小工具


def _now_iso() -> str:
    """本地时区、秒级 ISO8601（账本行 `at` 与 timeline `ts` 共用同一口径）。"""
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _now_stamp() -> str:
    """UTC 时间戳（run_id 用，避免跨时区/夏令时重名）。"""
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")


def _repo_root() -> Path:
    """仓库根：先问 git，问不到就按本文件位置上溯两级（tools/group/ → 根）。"""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(Path(__file__).resolve().parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return Path(proc.stdout.strip()).resolve()
    except (OSError, subprocess.SubprocessError):
        pass
    return Path(__file__).resolve().parents[2]


def _forbidden_roots() -> list[Path]:
    """禁写区：三个共享临时目录 + `$TMPDIR`（macOS 上 TMPDIR 落在 /var/folders 下）。"""
    roots: list[Path] = []
    for raw in (*FORBIDDEN_ROOTS, os.environ.get("TMPDIR", "")):
        if not raw:
            continue
        try:
            roots.append(Path(raw).resolve())
        except OSError:
            continue
    return roots


def _under(path: Path, root: Path) -> bool:
    """path 是否等于 root 或落在 root 之下（两边都已 resolve，符号链接跟着走）。"""
    return path == root or root in path.parents


def _is_forbidden(path: Path) -> bool:
    """归一化后是否命中禁写区。"""
    try:
        resolved = path.resolve()
    except OSError:
        return False
    return any(_under(resolved, root) for root in _forbidden_roots())


def _snapshot_tmp() -> dict[str, set[str]]:
    """抓一次临时目录的文件名快照（目录不存在就跳过，不报错）。"""
    snap: dict[str, set[str]] = {}
    for raw in TMP_SCAN_DIRS:
        try:
            snap[raw] = set(os.listdir(raw))
        except OSError:
            snap[raw] = set()
    return snap


def _tmp_diff(before: dict[str, set[str]], after: dict[str, set[str]]) -> list[str]:
    """快照差分：新增且名字里带 soak_rw/bench/run- 的条目才算本脚本的嫌疑产物。"""
    hits: list[str] = []
    for raw, names in after.items():
        for name in sorted(names - before.get(raw, set())):
            low = name.lower()
            if "soak_rw" in low or "bench" in low or "run-" in low:
                hits.append(f"{raw}/{name}")
    return hits


# ---------------------------------------------------------------- 指标容器


def _pct(sorted_vals: list[float], q: float) -> float:
    """最近秩分位（样本少时也不插值编数）。"""
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    idx = min(len(sorted_vals) - 1, max(0, int(round(q * (len(sorted_vals) - 1)))))
    return sorted_vals[idx]


class _Latency:
    """线程安全的延迟样本桶（毫秒）。"""

    def __init__(self) -> None:
        self._vals: list[float] = []
        self._lock = threading.Lock()

    def add(self, ms: float) -> None:
        with self._lock:
            self._vals.append(float(ms))

    def max_ms(self) -> float:
        with self._lock:
            return max(self._vals) if self._vals else 0.0

    def stats(self) -> dict[str, float]:
        with self._lock:
            vals = sorted(self._vals)
        if not vals:
            return {"p50": 0.0, "p95": 0.0, "max": 0.0, "n": 0}
        return {
            "p50": round(statistics.median(vals), 3),
            "p95": round(_pct(vals, 0.95), 3),
            "max": round(vals[-1], 3),
            "n": len(vals),
        }


class _Stats:
    """线程安全计数器：所有 summary.counters 都从这里出，不各自维护一份。"""

    def __init__(self) -> None:
        self._c: Counter[str] = Counter()
        self._lock = threading.Lock()

    def inc(self, name: str, n: int = 1) -> None:
        with self._lock:
            self._c[name] += n

    def get(self, name: str) -> int:
        with self._lock:
            return int(self._c[name])

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return dict(self._c)


class _Timeline:
    """timeline.jsonl 追加器：每事件一行 + flush，父进程中途挂掉也留得下已有轨迹。"""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(path, "w", encoding="utf-8")
        self._lock = threading.Lock()
        self.lines = 0

    def write(
        self, role: str, op: str, ok: bool, latency_ms: float, **extra: Any
    ) -> None:
        rec: dict[str, Any] = {
            "ts": _now_iso(),
            "role": role,
            "op": op,
            "ok": bool(ok),
            "latency_ms": round(float(latency_ms), 3),
        }
        rec.update(extra)
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":"), default=str)
        with self._lock:
            try:
                self._fh.write(line + "\n")
                self._fh.flush()
                self.lines += 1
            except (OSError, ValueError):
                pass  # 盘满/已关：压测指标不能反过来把线程炸掉

    def close(self) -> None:
        with self._lock:
            try:
                self._fh.flush()
                os.fsync(self._fh.fileno())
            except (OSError, ValueError):
                pass
            try:
                self._fh.close()
            except (OSError, ValueError):
                pass


# ---------------------------------------------------------------- 兜底追加器 / 读回 / fold（无 pam 时）


class _LockBusy(Exception):
    """内部信号：这一轮没拿到跨进程锁（对外统一翻译成 GroupError("ledger_busy")）。"""


def _stdlib_append_once(path: Path, payload: str, lock_timeout: float) -> int:
    """O_APPEND + flock + fsync 落一次载荷；拿不到锁抛 _LockBusy。返回写入行数。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        deadline = time.monotonic() + max(0.0, float(lock_timeout))
        if fcntl is not None:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise _LockBusy() from None
                    time.sleep(0.005)
        try:
            # 上一轮若崩在半行里，先补一个换行，避免两次写入粘成一行
            size = os.lseek(fd, 0, os.SEEK_END)
            prefix = ""
            if size:
                os.lseek(fd, size - 1, os.SEEK_SET)
                prefix = "" if os.read(fd, 1) == b"\n" else "\n"
            body = (prefix + payload).encode("utf-8")
            written = 0
            while written < len(body):
                written += os.write(fd, body[written:])
            os.fsync(fd)  # 账本是真相：不 fsync 等于把这一行交给页缓存
        finally:
            if fcntl is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
    finally:
        os.close(fd)
    return payload.count("\n")


def _stdlib_append(
    path: Path, rows: list[dict[str, Any]], *, lock_timeout: float, retries: int
) -> int:
    """兜底追加：等价 `pam.iteration.ledger.append_events_sync` 的锁/重试/fsync 语义。"""
    payload = "".join(
        json.dumps(row, ensure_ascii=False, separators=(",", ":"), default=str) + "\n"
        for row in rows
    )
    if not payload:
        return 0
    attempts = max(1, int(retries))
    for attempt in range(attempts):
        try:
            return _stdlib_append_once(path, payload, lock_timeout)
        except _LockBusy:
            if attempt == attempts - 1:
                raise GroupError(
                    "ledger_busy",
                    f"{path.name} 在 {lock_timeout}s × {attempts} 次内没拿到写锁",
                ) from None
    return 0  # 不会走到：循环末次必 return 或 raise


def _append_rows(path: Path, row: dict[str, Any]) -> int:
    """写一行到账本：有 pam 走 pam（真 schema 校验 + flock + fsync），没有走兜底实现。"""
    if LEDGER_IMPL == "pam":
        return int(
            _pam_ledger.append_events_sync(
                path, row, lock_timeout=LOCK_TIMEOUT, retries=LOCK_RETRIES
            )  # type: ignore[union-attr]
        )
    return _stdlib_append(path, [row], lock_timeout=LOCK_TIMEOUT, retries=LOCK_RETRIES)


def _scan_ledger_bytes(data: bytes) -> dict[str, Any]:
    """读时扫描：区分「末行半行」（并发 append 的正常现象）与「中间行损坏」（真损坏）。"""
    out: dict[str, Any] = {
        "rows": 0,
        "bad_mid": 0,
        "short": 0,
        "max_seq": -1,
        "samples": [],
    }
    if not data:
        return out
    text = data.decode("utf-8", errors="replace")
    lines = text.split("\n")
    tail_partial = not text.endswith("\n")
    if not tail_partial:
        lines = lines[:-1]
    last = len(lines) - 1
    for i, line in enumerate(lines):
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except ValueError:
            if tail_partial and i == last:
                out["short"] += 1  # 写者正在写这一行的尾巴：正常，不算损坏
            else:
                out["bad_mid"] += 1
                if len(out["samples"]) < BAD_SAMPLE_MAX:
                    out["samples"].append({"line": i + 1, "raw": s[:200]})
            continue
        if not isinstance(obj, dict):
            out["bad_mid"] += 1
            if len(out["samples"]) < BAD_SAMPLE_MAX:
                out["samples"].append({"line": i + 1, "raw": s[:200]})
            continue
        out["rows"] += 1
        seq = obj.get("seq")
        if isinstance(seq, int) and seq > out["max_seq"]:
            out["max_seq"] = seq
    return out


def _read_events_stdlib(
    path: Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """兜底读回：坏行跳过并记行号，不抛异常（对齐 ledger.read_events 的容忍语义）。"""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return [], []
    except OSError as exc:
        return [], [{"line": 0, "raw": "", "error": f"read_failed: {exc}"}]
    events: list[dict[str, Any]] = []
    bad: list[dict[str, Any]] = []
    for lineno, line in enumerate(
        data.decode("utf-8", errors="replace").split("\n"), start=1
    ):
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except ValueError as exc:
            bad.append({"line": lineno, "raw": s[:200], "error": f"json: {exc}"})
            continue
        if not isinstance(obj, dict):
            bad.append({"line": lineno, "raw": s[:200], "error": "not_object"})
            continue
        events.append(obj)
    return events, bad


def _fold_stdlib(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """兜底最小 fold：add 建记录、patch 合并（不改身份字段）、tombstone 丢记录。"""
    records: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    tombstoned: set[str] = set()
    immutable = {
        "op",
        "it_id",
        "at",
        "by",
        "session_id",
        "version",
        "parent",
        "project_id",
        "checkpoint",
    }
    for ev in events:
        if not isinstance(ev, dict):
            continue
        op = ev.get("op") or "add"
        it_id = ev.get("it_id")
        if op == "add" and isinstance(it_id, str) and it_id:
            if it_id in records:
                for key, val in ev.items():
                    if key not in immutable:
                        records[it_id][key] = val
            else:
                records[it_id] = dict(ev)
                order.append(it_id)
        elif op == "patch":
            target = ev.get("target_it_id")
            if isinstance(target, str) and target in records:
                for key, val in ev.items():
                    if key not in immutable:
                        records[target][key] = val
        elif op == "tombstone":
            target = ev.get("target_it_id") or it_id
            if isinstance(target, str) and target:
                tombstoned.add(target)
    return [records[it] for it in order if it not in tombstoned]


def _read_events(path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """最终读回：有 pam 用 pam 的 read_events（同一份真相必须共用一个解析器）。"""
    if LEDGER_IMPL == "pam":
        events, bad = _pam_ledger.read_events(path)  # type: ignore[union-attr]
        return [dict(e) for e in events], [dict(b) for b in bad]
    return _read_events_stdlib(path)


def _fold(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """最终 fold：有 pam 用 pam 的 fold，否则用兜底。"""
    if LEDGER_IMPL == "pam":
        return [dict(r) for r in _pam_ledger.fold(events)]  # type: ignore[union-attr]
    return _fold_stdlib(events)


# ---------------------------------------------------------------- 检视子进程


def _copy_capped(src: Path, dst: Path, cap: int) -> None:
    """按行边界截取尾部复制超大文件（长跑时账本能到几百 MB，整份复制会把 scratch 撑爆）。"""
    size = src.stat().st_size
    if size <= cap:
        shutil.copyfile(src, dst)
        return
    with open(src, "rb") as fh:
        fh.seek(size - cap)
        head = fh.read()
    cut = head.find(b"\n")
    with open(dst, "wb") as fh:
        fh.write(head[cut + 1 :] if cut >= 0 else b"")


def _prepare_scratch(project_dir: Path, scratch: Path) -> None:
    """检视子进程的工作副本：清掉上一轮、只复制账本/会话/交付物（子进程不该碰真项目）。"""
    if scratch.exists():
        shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(parents=True, exist_ok=True)
    fam_src = project_dir / ".familiar"
    if fam_src.is_dir():
        fam_dst = scratch / ".familiar"
        fam_dst.mkdir(parents=True, exist_ok=True)
        for item in fam_src.rglob("*"):
            if item.is_dir():
                (fam_dst / item.relative_to(fam_src)).mkdir(parents=True, exist_ok=True)
            elif item.is_file():
                target = fam_dst / item.relative_to(fam_src)
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    _copy_capped(item, target, COPY_CAP_BYTES)
                except OSError:
                    continue  # 写者正在改写/替换：这一份副本少个文件不影响检视结论
    deliv = project_dir / DELIVERABLE_REL
    if deliv.is_file():
        (scratch / "交付物").mkdir(parents=True, exist_ok=True)
        try:
            shutil.copyfile(deliv, scratch / DELIVERABLE_REL)
        except OSError:
            pass


def _spawn_review(scratch: Path) -> subprocess.Popen[bytes]:
    """起一个检视子进程：cwd 就是工作副本，stdout/stderr 都收走（父进程自己判退出码）。"""
    argv = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--review-child",
        str(scratch),
    ]
    return subprocess.Popen(
        argv,
        cwd=str(scratch),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def _run_with_timeout(scratch: Path, timeout: float) -> tuple[str, int]:
    """超时语义：到点 kill + wait，返回 (status, returncode)。"""
    proc = _spawn_review(scratch)
    try:
        proc.communicate(timeout=timeout)
        return ("ok" if proc.returncode == 0 else "failed"), int(proc.returncode or 0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()  # 收尸：不等这一下就会留僵尸
        return "timeout", int(proc.returncode or -9)


def _run_with_cancel(scratch: Path, cancel_after: float) -> tuple[str, int]:
    """取消语义：等 cancel_after 后 terminate，超时仍不退就 kill；无论如何都 wait 收尸。"""
    proc = _spawn_review(scratch)
    deadline = time.monotonic() + max(0.0, cancel_after)
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        time.sleep(0.005)
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.communicate(timeout=3.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
        return "cancelled", int(proc.returncode or -15)
    proc.communicate()
    return ("ok" if proc.returncode == 0 else "failed"), int(proc.returncode or 0)


def _run_review_child(target: str) -> int:
    """子模式：对给定目录跑一次只读检视，正常结束退出 0。

    子进程只用标准库（不 import pam），所以不必带 PYTHONPATH；最短运行 CHILD_MIN_RUNTIME_S 保证父进程
    的 0.01s 超时与 0.05s 取消都能真实命中，而不是「子进程太快、超时测不出来」。
    """
    root = Path(target)
    started = time.monotonic()
    findings: dict[str, Any] = {"root": str(root)}

    try:
        project = json.loads(
            (root / ".familiar/project.json").read_text(encoding="utf-8")
        )
        findings["project_id"] = project.get("project_id")
    except (OSError, ValueError):
        findings["project_id"] = None

    try:
        index = json.loads(
            (root / ".familiar/sessions/index.json").read_text(encoding="utf-8")
        )
        findings["sessions"] = len(index.get("sessions") or [])
    except (OSError, ValueError):
        findings["sessions"] = 0

    try:
        events, bad = _read_events_stdlib(root / LEDGER_REL)
        findings["events"] = len(events)
        findings["bad_lines"] = len(bad)
        findings["records"] = len(_fold_stdlib(events))
        findings["max_seq"] = max(
            (int(e.get("seq", -1)) for e in events if isinstance(e.get("seq"), int)),
            default=-1,
        )
    except OSError:
        findings["events"] = 0

    try:
        text = (root / DELIVERABLE_REL).read_text(encoding="utf-8")
        findings["deliverable_lines"] = len(text.splitlines())
    except OSError:
        findings["deliverable_lines"] = 0

    # 模拟规则引擎耗时：父进程要靠这段窗口制造超时/取消
    while time.monotonic() - started < CHILD_MIN_RUNTIME_S:
        time.sleep(0.01)
    findings["elapsed_s"] = round(time.monotonic() - started, 3)
    print(
        "REVIEW_CHILD_OK: "
        + json.dumps(findings, ensure_ascii=False, separators=(",", ":")),
        flush=True,
    )
    return 0


# ---------------------------------------------------------------- 压测上下文


class _Ctx:
    """一次压测的共享状态：路径、指标、停止信号、计划过的 row_id。"""

    def __init__(
        self,
        *,
        run_id: str,
        out_dir: Path,
        project_dir: Path,
        timeline: _Timeline,
        seed: int,
        cancel_after: float,
        review_timeout: float,
        writer_sleep: float,
        reader_sleep: float,
    ) -> None:
        self.run_id = run_id
        self.out_dir = out_dir
        self.project_dir = project_dir
        self.ledger_path = project_dir / LEDGER_REL
        self.deliverable = project_dir / DELIVERABLE_REL
        self.scratch_root = out_dir / "scratch"
        self.timeline = timeline
        self.stats = _Stats()
        self.lat_write = _Latency()
        self.lat_read = _Latency()
        self.lat_review = _Latency()
        self.stop = threading.Event()
        self.rng = random.Random(seed)
        self.cancel_after = float(cancel_after)
        self.review_timeout = float(review_timeout)
        self.writer_sleep = float(writer_sleep)
        self.reader_sleep = float(reader_sleep)
        self.planned_ids: set[str] = set()
        self.plan_lock = threading.Lock()
        self._review_seq = 0
        self._seq_lock = threading.Lock()

    def plan_row(self, row_id: str) -> None:
        with self.plan_lock:
            self.planned_ids.add(row_id)

    def next_review_seq(self) -> int:
        with self._seq_lock:
            self._review_seq += 1
            return self._review_seq


# ---------------------------------------------------------------- 角色实现


def _bench_row(widx: int, seq: int, rng: random.Random) -> dict[str, Any]:
    """一行 add：字段按 §3.2 冻结行给全，`parent` 一律 null（写者各写各的独立迭代）。"""
    row_id = f"{BENCH_ROW_PREFIX}{widx}-{seq}"
    return {
        "op": "add",
        "it_id": f"it_bench_{widx}_{seq}",
        "project_id": PROJECT_ID,
        "version": f"v-{widx}-{seq}",
        "parent": None,
        "at": _now_iso(),
        "by": f"bench-writer-{widx}",
        "session_id": SESSION_ID,
        "checkpoint": {
            "id": f"ck-{widx}-{seq}",
            "prompt": "soak_rw 压测写入",
            "inputs": [{"path": DELIVERABLE_REL, "present": True}],
            "model": {"id": "bench-echo", "profile": "soak"},
            "tools_allowed": [],
            "external_actions": [],
        },
        "changes": [
            {
                "path": DELIVERABLE_REL,
                "op": "modify",
                "bytes": rng.randint(0, 4096),
                "summary": "压测轮次更新",
            }
        ],
        "summary": f"bench 写入 {row_id}",
        "flags": [],
        "visibility": "team",
        "row_id": row_id,
        "seq": seq,
    }


def _writer_worker(widx: int, ctx: _Ctx) -> None:
    """写者：循环 append add 行；异常一律进 timeline + 计数，线程绝不静默死掉。"""
    seq = 0
    try:
        while not ctx.stop.is_set():
            seq += 1
            row = _bench_row(widx, seq, ctx.rng)
            row_id = row["row_id"]
            ctx.plan_row(row_id)  # 先记意图再写：写失败就是真丢行，不会被统计掩盖
            ctx.stats.inc("rows_planned")
            t0 = time.monotonic()
            try:
                acked = _append_rows(ctx.ledger_path, row)
                dt = (time.monotonic() - t0) * 1000.0
                ctx.stats.inc("rows_acked", acked)
                ctx.stats.inc("write_ok")
                ctx.lat_write.add(dt)
                ctx.timeline.write(
                    "writer", "append", True, dt, worker=widx, row_id=row_id, rows=acked
                )
                if seq % 25 == 0:
                    _refresh_deliverable(ctx, widx, seq)
            except GroupError as exc:
                dt = (time.monotonic() - t0) * 1000.0
                code = str(getattr(exc, "code", "unknown"))
                ctx.stats.inc("errors")
                if code == "ledger_busy":
                    ctx.stats.inc("lock_errors")
                ctx.lat_write.add(dt)
                ctx.stats.inc("write_failed")
                ctx.timeline.write(
                    "writer",
                    "append",
                    False,
                    dt,
                    worker=widx,
                    row_id=row_id,
                    error=code,
                    detail=str(exc)[:200],
                )
            except Exception as exc:  # noqa: BLE001 - 写者线程的任何异常都必须被记下来，不能静默死掉
                dt = (time.monotonic() - t0) * 1000.0
                ctx.stats.inc("errors")
                ctx.stats.inc("write_failed")
                ctx.lat_write.add(dt)
                ctx.timeline.write(
                    "writer",
                    "append",
                    False,
                    dt,
                    worker=widx,
                    row_id=row_id,
                    error=type(exc).__name__,
                    detail=str(exc)[:200],
                )
            if ctx.writer_sleep > 0:
                time.sleep(ctx.writer_sleep * (0.5 + ctx.rng.random()))
    except Exception as exc:  # noqa: BLE001 - 兜住循环外的意外（例如内存/路径故障）
        ctx.stats.inc("writer_thread_crash")
        ctx.timeline.write(
            "writer", "crash", False, 0.0, worker=widx, error=type(exc).__name__
        )


def _refresh_deliverable(ctx: _Ctx, widx: int, seq: int) -> None:
    """改写交付物（给检视读的内容确实随写入轮次更新），原子替换避免检视读到半份。"""
    body = "\n".join(
        [
            "# Bench 交付物",
            "",
            f"- run_id: {ctx.run_id}",
            f"- 最近写入者: bench-writer-{widx}",
            f"- 最近序号: {seq}",
            f"- 已计划行数: {ctx.stats.get('rows_planned')}",
            f"- 已确认行数: {ctx.stats.get('rows_acked')}",
            f"- 更新时间: {_now_iso()}",
            "",
            "本文件由 tools/group/soak_rw.py 的写线程每 25 行重写一次，供检视子进程读取。",
            "",
        ]
    )
    tmp = ctx.deliverable.with_name(f".bench.md.{widx}.tmp")
    try:
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, ctx.deliverable)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


def _reader_worker(ridx: int, ctx: _Ctx) -> None:
    """读者：整份只读回账本 + 顺手读一次 project.json（会话索引进 index 里），模拟访客只读查询。"""
    prev_max = -1
    try:
        while not ctx.stop.is_set():
            t0 = time.monotonic()
            ok = True
            try:
                data = ctx.ledger_path.read_bytes()
                scanned = _scan_ledger_bytes(data)
                dt = (time.monotonic() - t0) * 1000.0
                ctx.lat_read.add(dt)
                if scanned["short"]:
                    ctx.stats.inc("reads_short")
                else:
                    ctx.stats.inc("reads_ok")
                if scanned["bad_mid"]:
                    ctx.stats.inc("bad_lines_live", scanned["bad_mid"])
                    for sample in scanned["samples"][:2]:
                        ctx.timeline.write(
                            "reader",
                            "scan",
                            False,
                            dt,
                            reader=ridx,
                            bad_lines=scanned["bad_mid"],
                            sample=str(sample["raw"])[:120],
                        )
                max_seq = scanned["max_seq"]
                if prev_max >= 0 and max_seq >= 0 and max_seq < prev_max:
                    # 已经读到的最大 seq 又变小了：文件被截断/替换，读回语义已不可信
                    ctx.stats.inc("read_max_regressions")
                    ctx.timeline.write(
                        "reader",
                        "scan",
                        False,
                        dt,
                        reader=ridx,
                        max_seq=max_seq,
                        prev_max=prev_max,
                    )
                if max_seq > prev_max:
                    prev_max = max_seq
                ok = not scanned["bad_mid"]
                ctx.timeline.write(
                    "reader",
                    "scan",
                    ok,
                    dt,
                    reader=ridx,
                    rows=scanned["rows"],
                    short=scanned["short"],
                )

                t1 = time.monotonic()
                try:
                    json.loads(
                        (ctx.project_dir / ".familiar/project.json").read_text(
                            encoding="utf-8"
                        )
                    )
                    bundle = ctx.project_dir / ".familiar/bundle.json"
                    if bundle.is_file():  # 没有就跳过，不假装读过
                        json.loads(bundle.read_text(encoding="utf-8"))
                    ctx.stats.inc("reads_ok")
                    ctx.timeline.write(
                        "reader",
                        "query",
                        True,
                        (time.monotonic() - t1) * 1000.0,
                        reader=ridx,
                    )
                except (OSError, ValueError) as exc:
                    ctx.stats.inc("read_query_failed")
                    ctx.timeline.write(
                        "reader",
                        "query",
                        False,
                        (time.monotonic() - t1) * 1000.0,
                        reader=ridx,
                        error=type(exc).__name__,
                    )
            except OSError as exc:
                ctx.stats.inc("read_errors")
                ctx.timeline.write(
                    "reader",
                    "scan",
                    False,
                    (time.monotonic() - t0) * 1000.0,
                    reader=ridx,
                    error=type(exc).__name__,
                    detail=str(exc)[:200],
                )
            if ctx.reader_sleep > 0:
                time.sleep(ctx.reader_sleep * (0.5 + ctx.rng.random()))
    except Exception as exc:  # noqa: BLE001 - 读线程崩溃同样要留痕
        ctx.stats.inc("reader_thread_crash")
        ctx.timeline.write(
            "reader", "crash", False, 0.0, reader=ridx, error=type(exc).__name__
        )


def _review_task(ctx: _Ctx, n: int, slot: dict[str, Path | None]) -> None:
    """跑一次检视：序号 %3 决定超时/取消/正常，三条路径都要 wait 收尸。

    `slot` 是这一条检视 worker 的「上一轮工作副本」占位：每轮换一个新 `review-<n>` 目录，先把上一轮的
    删掉。既保住 `scratch/review-<n>/` 的落盘形态，又不会让长跑攒出成百上千份账本副本把盘吃掉。
    """
    scratch = ctx.scratch_root / f"review-{n}"
    previous = slot.get("dir")
    if previous is not None and previous != scratch:
        shutil.rmtree(previous, ignore_errors=True)
    slot["dir"] = scratch
    t0 = time.monotonic()
    mode = n % 3
    status = "failed"
    rc = -1
    cfg = {"mode": mode, "seq": n}
    try:
        _prepare_scratch(ctx.project_dir, scratch)
        if mode == 0:
            status, rc = _run_with_timeout(scratch, FORCED_TIMEOUT_S)
        elif mode == 1:
            status, rc = _run_with_cancel(scratch, ctx.cancel_after)
        else:
            status, rc = _run_with_timeout(scratch, ctx.review_timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        status = "failed"
        ctx.timeline.write(
            "review",
            "task",
            False,
            (time.monotonic() - t0) * 1000.0,
            error=type(exc).__name__,
            detail=str(exc)[:200],
            **cfg,
        )
        ctx.stats.inc("review_failed")
        return

    dt = (time.monotonic() - t0) * 1000.0
    ctx.lat_review.add(dt)
    if status == "ok":
        ctx.stats.inc("review_ok")
    elif status == "timeout":
        ctx.stats.inc("review_timeout")
    elif status == "cancelled":
        ctx.stats.inc("review_cancelled")
    else:
        ctx.stats.inc("review_failed")
    ctx.timeline.write(
        "review",
        "task",
        status == "ok",
        dt,
        status=status,
        returncode=rc,
        scratch=str(scratch),
        **cfg,
    )


def _review_worker(widx: int, ctx: _Ctx) -> None:
    """检视 worker：--duration 内一轮接一轮跑检视子进程（每轮一个独立的工作副本，只留最近一份）。"""
    slot: dict[str, Path | None] = {"dir": None}
    try:
        while not ctx.stop.is_set():
            _review_task(ctx, ctx.next_review_seq(), slot)
            if ctx.stop.is_set():
                break
            time.sleep(0.01)
    except Exception as exc:  # noqa: BLE001 - worker 崩溃要留痕，不能让不变量口径看不见
        ctx.stats.inc("review_thread_crash")
        ctx.timeline.write(
            "review", "crash", False, 0.0, worker=widx, error=type(exc).__name__
        )


# ---------------------------------------------------------------- bench 项目与最终核对


def _write_bench_project(project_dir: Path, run_id: str) -> None:
    """生成被压的 bench 项目：project.json / 会话索引 / 空账本 / 交付物。"""
    fam = project_dir / ".familiar"
    (fam / "sessions").mkdir(parents=True, exist_ok=True)
    (project_dir / "交付物").mkdir(parents=True, exist_ok=True)

    (fam / "project.json").write_text(
        json.dumps(
            {
                "schema": "familiar.project/1",
                "project_id": PROJECT_ID,
                "name": "Soak RW Bench",
                "created_at": _now_iso(),
                "run_id": run_id,
                "visibility": "team",
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (fam / "sessions" / "index.json").write_text(
        json.dumps(
            {
                "schema": "familiar.sessions/1",
                "sessions": [
                    {
                        "session_id": SESSION_ID,
                        "visibility": "team",
                        "started_at": _now_iso(),
                        "iterations": 0,
                    }
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (fam / "sessions" / f"{SESSION_ID}.jsonl").write_text(
        json.dumps(
            {"session_id": SESSION_ID, "event": "open", "at": _now_iso()},
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    ledger = fam / "iterations.jsonl"
    if not ledger.exists():
        ledger.write_text(
            "", encoding="utf-8"
        )  # 空账本先立起来：读者第一轮就有东西可读
    (project_dir / DELIVERABLE_REL).write_text(
        "# Bench 交付物\n\n压测中，写线程每 25 行重写一次。\n", encoding="utf-8"
    )


def _scan_final(ledger_path: Path) -> dict[str, Any]:
    """最终账本扫描：坏行样本、bench 行、按 row_id 的重复计数。"""
    result: dict[str, Any] = {
        "lines_ok": 0,
        "bad_lines": 0,
        "bad_samples": [],
        "bench_rows": 0,
        "row_id_counts": Counter(),
    }
    try:
        data = ledger_path.read_bytes()
    except FileNotFoundError:
        return result
    text = data.decode("utf-8", errors="replace")
    lines = text.split("\n")
    if text.endswith("\n"):
        lines = lines[:-1]
    for lineno, line in enumerate(lines, start=1):
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except ValueError as exc:
            result["bad_lines"] += 1
            if len(result["bad_samples"]) < BAD_SAMPLE_MAX:
                result["bad_samples"].append(
                    {"line": lineno, "raw": s[:200], "error": f"json: {exc}"}
                )
            continue
        if not isinstance(obj, dict):
            result["bad_lines"] += 1
            if len(result["bad_samples"]) < BAD_SAMPLE_MAX:
                result["bad_samples"].append(
                    {"line": lineno, "raw": s[:200], "error": "not_object"}
                )
            continue
        result["lines_ok"] += 1
        row_id = obj.get("row_id")
        if isinstance(row_id, str) and row_id.startswith(BENCH_ROW_PREFIX):
            result["bench_rows"] += 1
            result["row_id_counts"][row_id] += 1
    return result


def _zombie_report(
    events: list[dict[str, Any]], records: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """四条硬指标查僵尸版本：重复 version、重复 it_id、孤儿 parent、孤儿 patch target。"""
    zombies: list[dict[str, Any]] = []
    versions = Counter(
        e.get("version") for e in events if isinstance(e.get("version"), str)
    )
    for version, count in versions.items():
        if count > 1:
            zombies.append({"kind": "dup_version", "version": version, "count": count})
    it_ids = Counter(
        e.get("it_id")
        for e in events
        if isinstance(e.get("it_id"), str) and e.get("it_id")
    )
    for it_id, count in it_ids.items():
        if count > 1:
            zombies.append({"kind": "dup_it_id", "it_id": it_id, "count": count})

    known: set[str] = {
        e["it_id"]
        for e in events
        if e.get("op") == "add" and isinstance(e.get("it_id"), str)
    }
    for ev in events:
        op = ev.get("op")
        if op == "add":
            parent = ev.get("parent")
            if isinstance(parent, str) and parent and parent not in known:
                zombies.append(
                    {
                        "kind": "orphan_parent",
                        "it_id": ev.get("it_id"),
                        "parent": parent,
                    }
                )
        elif op == "patch":
            target = ev.get("target_it_id")
            if not (isinstance(target, str) and target in known):
                zombies.append(
                    {
                        "kind": "orphan_patch_target",
                        "it_id": ev.get("it_id"),
                        "target_it_id": target,
                    }
                )

    folded = {r.get("it_id") for r in records if isinstance(r, dict)}
    # fold 后的记录数必须等于 add 行数（本脚本不写 patch/tombstone；一旦出现说明混进了别的写法）
    add_rows = sum(1 for e in events if e.get("op") == "add")
    if len(folded) != add_rows:
        zombies.append(
            {"kind": "fold_mismatch", "records": len(folded), "add_rows": add_rows}
        )
    return zombies


# ---------------------------------------------------------------- CLI


class _BadArgs(Exception):
    """参数错：main 里统一翻译成退出码 3。"""


class _Parser(argparse.ArgumentParser):
    """argparse 默认 error 退 2；本脚本约定参数错是 3，所以接管 error。"""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise _BadArgs(message)


def _build_parser() -> argparse.ArgumentParser:
    p = _Parser(
        prog="soak_rw.py",
        description="WP-08 / Suite T5 读写混合长程压测：并发账本写入 + 检视（含故意超时/取消）+ 只读访客查询",
    )
    p.add_argument(
        "--duration", type=float, default=45.0, help="压测时长（秒），必须 > 0"
    )
    p.add_argument("--writers", type=int, default=6, help="写线程数，必须 >= 1")
    p.add_argument("--readers", type=int, default=8, help="读线程数，必须 >= 1")
    p.add_argument("--reviews", type=int, default=4, help="检视 worker 数，必须 >= 1")
    p.add_argument(
        "--run-id", default=None, help="本次运行 id（默认 run-<UTC时间戳>-<6位hex>）"
    )
    p.add_argument(
        "--out-root",
        default=None,
        help="输出根目录（默认 <repo>/.familiar-bench/runs）",
    )
    p.add_argument(
        "--project",
        default=None,
        help="bench 项目目录（默认 <out-root>/<run-id>/project）",
    )
    p.add_argument("--seed", type=int, default=0, help="随机种子")
    p.add_argument(
        "--review-timeout", type=float, default=2.0, help="正常检视的超时（秒）"
    )
    p.add_argument(
        "--review-cancel-after",
        type=float,
        default=0.05,
        help="取消型检视在多少秒后 terminate",
    )
    p.add_argument(
        "--writer-sleep",
        type=float,
        default=0.0,
        help="每次写成功后让出的大致秒数（带 ±50%% 抖动）",
    )
    p.add_argument(
        "--reader-sleep",
        type=float,
        default=0.05,
        help="每次读完让出的大致秒数（带 ±50%% 抖动）",
    )
    p.add_argument(
        "--progress-every", type=float, default=5.0, help="进度打印间隔（秒），<=0 关闭"
    )
    p.add_argument("--quiet", action="store_true", help="不打印进度")
    p.add_argument(
        "--review-child", default=None, metavar="SCRATCH_DIR", help=argparse.SUPPRESS
    )
    return p


def _validate(args: argparse.Namespace) -> None:
    """把参数错误挡在动手之前（退出码 3）。"""
    if args.duration <= 0:
        raise _BadArgs("--duration 必须 > 0")
    if args.writers < 1:
        raise _BadArgs("--writers 必须 >= 1")
    if args.readers < 1:
        raise _BadArgs("--readers 必须 >= 1")
    if args.reviews < 1:
        raise _BadArgs("--reviews 必须 >= 1")
    if args.review_timeout <= 0:
        raise _BadArgs("--review-timeout 必须 > 0")
    if args.review_cancel_after < 0:
        raise _BadArgs("--review-cancel-after 必须 >= 0")
    if args.writer_sleep < 0 or args.reader_sleep < 0:
        raise _BadArgs("--writer-sleep / --reader-sleep 必须 >= 0")
    if args.run_id is not None:
        rid = args.run_id
        if not rid or "/" in rid or "\\" in rid or rid in (".", ".."):
            raise _BadArgs("--run-id 必须是单个路径片段（不含 / \\ ，不能是 . 或 ..）")


def _default_run_id() -> str:
    """run-<UTC时间戳>-<6位hex>：时间戳给人看、hex 防同一秒内并发重名。"""
    return f"run-{_now_stamp()}-{os.urandom(3).hex()}"


def _print_progress(ctx: _Ctx, elapsed: float) -> None:
    s = ctx.stats
    print(
        f"PROGRESS: t={elapsed:.1f}s planned={s.get('rows_planned')} acked={s.get('rows_acked')} "
        f"reads_ok={s.get('reads_ok')} short={s.get('reads_short')} "
        f"review_ok={s.get('review_ok')} timeout={s.get('review_timeout')} cancel={s.get('review_cancelled')} "
        f"lock_errors={s.get('lock_errors')}",
        file=sys.stderr,
        flush=True,
    )


# ---------------------------------------------------------------- 主流程


def main(argv: list[str] | None = None) -> int:
    """压测入口：参数 → 禁写区闸门 → 起线程 → 停 → 算不变量 → 落盘 summary + SUMMARY_JSON。"""
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
        if args.review_child:
            return _run_review_child(args.review_child)
        _validate(args)
    except _BadArgs as exc:
        print(f"bad_args: {exc}", file=sys.stderr)
        return 3

    started_wall = time.monotonic()
    started_at = _now_iso()
    repo = _repo_root()
    run_id = args.run_id or _default_run_id()
    out_root = (
        Path(args.out_root).expanduser()
        if args.out_root
        else repo / ".familiar-bench" / "runs"
    )
    out_dir = out_root / run_id
    project_dir = (
        Path(args.project).expanduser() if args.project else out_dir / "project"
    )

    # 闸门：输出目录归一化后落在 /tmp 一类禁写区就直接退 4，连目录都不建
    for candidate in (out_root, out_dir, project_dir):
        if _is_forbidden(candidate):
            print(
                f"bench_out_forbidden: {candidate} 落在禁写区 {[str(r) for r in _forbidden_roots()]}，"
                "压测产物必须留在项目受控目录",
                file=sys.stderr,
            )
            print(
                "SUMMARY_JSON: "
                + json.dumps(
                    {"run_id": run_id, "error": "bench_out_forbidden"},
                    ensure_ascii=False,
                )
            )
            return 4

    tmp_before = _snapshot_tmp()
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "scratch").mkdir(parents=True, exist_ok=True)
        _write_bench_project(project_dir, run_id)
    except OSError as exc:
        print(f"io_error: {exc}", file=sys.stderr)
        return 1

    timeline = _Timeline(out_dir / "timeline.jsonl")
    ctx = _Ctx(
        run_id=run_id,
        out_dir=out_dir,
        project_dir=project_dir,
        timeline=timeline,
        seed=args.seed,
        cancel_after=args.review_cancel_after,
        review_timeout=args.review_timeout,
        writer_sleep=args.writer_sleep,
        reader_sleep=args.reader_sleep,
    )
    timeline.write(
        "harness",
        "start",
        True,
        0.0,
        run_id=run_id,
        ledger_impl=LEDGER_IMPL,
        pid=os.getpid(),
        duration=args.duration,
        writers=args.writers,
        readers=args.readers,
        reviews=args.reviews,
    )

    threads: list[threading.Thread] = []
    for i in range(args.writers):
        threads.append(
            threading.Thread(
                target=_writer_worker, args=(i, ctx), name=f"writer-{i}", daemon=True
            )
        )
    for i in range(args.readers):
        threads.append(
            threading.Thread(
                target=_reader_worker, args=(i, ctx), name=f"reader-{i}", daemon=True
            )
        )
    for i in range(args.reviews):
        threads.append(
            threading.Thread(
                target=_review_worker, args=(i, ctx), name=f"review-{i}", daemon=True
            )
        )

    for th in threads:
        th.start()

    # 主线程只做计时与进度，不参与读写（否则不变量 3 的 wall time 口径会被自己搅乱）
    next_progress = args.progress_every if args.progress_every > 0 else float("inf")
    while True:
        elapsed = time.monotonic() - started_wall
        if elapsed >= args.duration:
            break
        time.sleep(min(0.05, max(0.0, args.duration - elapsed)))
        elapsed = time.monotonic() - started_wall
        if elapsed >= next_progress and not args.quiet:
            _print_progress(ctx, elapsed)
            next_progress += args.progress_every

    ctx.stop.set()
    join_deadline = started_wall + args.duration + JOIN_GRACE_S
    join_timeouts: list[str] = []
    for th in threads:
        th.join(timeout=max(0.0, join_deadline - time.monotonic()))
        if th.is_alive():
            join_timeouts.append(th.name)

    wall_s = time.monotonic() - started_wall
    ended_at = _now_iso()
    timeline.write(
        "harness",
        "stop",
        True,
        wall_s * 1000.0,
        wall_s=round(wall_s, 3),
        join_timeouts=join_timeouts,
    )
    timeline.close()

    # ---- 最终核对（每条不变量都真算）
    ledger_path = ctx.ledger_path
    final = _scan_final(ledger_path)
    events, bad = _read_events(ledger_path)
    records = _fold(events)

    planned = ctx.stats.get("rows_planned")
    acked = ctx.stats.get("rows_acked")
    counts: Counter[str] = final["row_id_counts"]
    found_ids = set(counts)
    with ctx.plan_lock:
        planned_ids = set(ctx.planned_ids)
    rows_found = final["bench_rows"]
    rows_missing = len(planned_ids - found_ids)
    rows_dup = sum(count - 1 for count in counts.values() if count > 1)
    unplanned = sorted(found_ids - planned_ids)

    no_lost_rows = (
        planned == acked
        and rows_missing == 0
        and rows_dup == 0
        and rows_found == planned
        and not unplanned
    )
    no_corrupt_jsonl = (
        final["bad_lines"] == 0 and len(bad) == 0 and len(events) == final["lines_ok"]
    )

    lock_errors = ctx.stats.get("lock_errors")
    max_lock_wait_s = ctx.lat_write.max_ms() / 1000.0
    no_deadlock = (
        not join_timeouts
        and lock_errors == 0
        and max_lock_wait_s < MAX_LOCK_WAIT_S
        and wall_s <= args.duration + WALL_GRACE_S
    )

    zombies = _zombie_report(events, records)
    no_zombie_version = not zombies

    tmp_after = _snapshot_tmp()
    tmp_hits = _tmp_diff(tmp_before, tmp_after)
    out_dir_forbidden = _is_forbidden(out_dir)
    no_tmp_output = not tmp_hits and not out_dir_forbidden

    invariants = {
        "no_lost_rows": bool(no_lost_rows),
        "no_corrupt_jsonl": bool(no_corrupt_jsonl),
        "no_deadlock": bool(no_deadlock),
        "no_zombie_version": bool(no_zombie_version),
        "no_tmp_output": bool(no_tmp_output),
    }

    counters = {
        "rows_planned": planned,
        "rows_acked": acked,
        "rows_found": rows_found,
        "rows_missing": rows_missing,
        "rows_dup": rows_dup,
        "unplanned_rows": len(unplanned),
        "bad_lines": final["bad_lines"],
        "bad_lines_live": ctx.stats.get("bad_lines_live"),
        "events_total": len(events),
        "lines_ok": final["lines_ok"],
        "records_folded": len(records),
        "reads_ok": ctx.stats.get("reads_ok"),
        "reads_short": ctx.stats.get("reads_short"),
        "read_errors": ctx.stats.get("read_errors"),
        "read_query_failed": ctx.stats.get("read_query_failed"),
        "read_max_regressions": ctx.stats.get("read_max_regressions"),
        "review_ok": ctx.stats.get("review_ok"),
        "review_timeout": ctx.stats.get("review_timeout"),
        "review_cancelled": ctx.stats.get("review_cancelled"),
        "review_failed": ctx.stats.get("review_failed"),
        "lock_errors": lock_errors,
        "write_failed": ctx.stats.get("write_failed"),
        "errors": ctx.stats.get("errors"),
        "deadlocks": len(join_timeouts),
        "timeline_lines": timeline.lines,
    }

    summary = {
        "run_id": run_id,
        "started_at": started_at,
        "ended_at": ended_at,
        "duration_s": round(wall_s, 3),
        "config": {
            "duration": args.duration,
            "writers": args.writers,
            "readers": args.readers,
            "reviews": args.reviews,
            "seed": args.seed,
            "review_timeout": args.review_timeout,
            "review_cancel_after": args.review_cancel_after,
            "writer_sleep": args.writer_sleep,
            "reader_sleep": args.reader_sleep,
            "out_root": str(out_root),
            "project": str(project_dir),
            "pid": os.getpid(),
            "python": sys.version.split()[0],
            "platform": sys.platform,
        },
        "ledger_impl": LEDGER_IMPL,
        "counters": counters,
        "latency_ms": {
            "write": ctx.lat_write.stats(),
            "read": ctx.lat_read.stats(),
            "review": ctx.lat_review.stats(),
        },
        "invariants": invariants,
        "zombie_versions": zombies,
        "bad_line_samples": final["bad_samples"],
        "tmp_hits": tmp_hits,
        "join_timeouts": join_timeouts,
        "max_lock_wait_s": round(max_lock_wait_s, 3),
        "artifacts": {
            "dir": str(out_dir),
            "summary": str(out_dir / "summary.json"),
            "timeline": str(out_dir / "timeline.jsonl"),
            "project": str(project_dir),
        },
    }

    summary_path = out_dir / "summary.json"
    try:
        summary_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    except OSError as exc:
        print(f"io_error: 写 summary 失败：{exc}", file=sys.stderr)
        return 1

    print(
        "SUMMARY_JSON: "
        + json.dumps(summary, ensure_ascii=False, separators=(",", ":"), default=str)
    )
    failed = [name for name, ok in invariants.items() if not ok]
    if failed:
        print("INVARIANT_FAILED: " + ", ".join(failed), file=sys.stderr)
        print(
            "details: "
            + json.dumps(
                {
                    "rows_planned": planned,
                    "rows_acked": acked,
                    "rows_missing": rows_missing,
                    "rows_dup": rows_dup,
                    "unplanned_rows": unplanned[:5],
                    "bad_lines": final["bad_lines"],
                    "bad_samples": final["bad_samples"][:3],
                    "zombie_versions": zombies[:5],
                    "tmp_hits": tmp_hits,
                    "join_timeouts": join_timeouts,
                    "lock_errors": lock_errors,
                    "max_lock_wait_s": round(max_lock_wait_s, 3),
                    "wall_s": round(wall_s, 3),
                    "out_dir_forbidden": out_dir_forbidden,
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 5
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
