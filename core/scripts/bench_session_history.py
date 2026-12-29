#!/usr/bin/env python3
# 用途：在临时库里合成主会话历史数据，校验 SessionStore.history(limit=-1) 的活跃消息顺序，并计时/计数 SQLite VM 步数。
# 运行示例：cd core && HOME=<tmp> TMPDIR=<tmp> PYTHONPATH=$PWD/src:$PWD/../diary/src python scripts/bench_session_history.py --rows 1000 --repeats 3 --source-root "$PWD/.."
# 依赖：Python 3.12 标准库 + 本仓 pam.store.db.DB、pam.chat.session_store.SessionStore（由外部 PYTHONPATH 导入）。
import argparse
import hashlib
import json
import math
import platform
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

LIMIT_BYTES = 2 * 1024 * 1024 * 1024
INSERT_SQL = (
    "INSERT INTO messages(message_id,session_id,role,content,compacted,created_at) "
    "VALUES(?,?,?,?,?,?)"
)
ACTIVE_COUNT = 40
PAIR_COUNT = ACTIVE_COUNT // 2
OTHER_COUNT = 10


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _windows_peak_rss_bytes() -> int:
    """Windows 没有 resource 模块：用 psapi 的 PeakWorkingSetSize（字节）。"""
    import ctypes
    from ctypes import wintypes

    class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    kernel32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), wintypes.DWORD]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
    counters = PROCESS_MEMORY_COUNTERS()
    counters.cb = ctypes.sizeof(counters)
    if not psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        raise RuntimeError("无法读取 Windows 峰值 RSS")
    return int(counters.PeakWorkingSetSize)


def peak_rss_bytes() -> int:
    if sys.platform == "win32":
        return _windows_peak_rss_bytes()
    import resource  # Windows 没有这个模块：延迟导入，避免 import 阶段就 ModuleNotFoundError

    raw = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    if sys.platform == "darwin":
        return raw
    if sys.platform.startswith("linux"):
        return raw * 1024
    raise RuntimeError(f"不支持的平台，无法换算峰值 RSS：{sys.platform}")


def file_sizes(db_path: Path) -> dict:
    sizes = {}
    for key, suffix in (("db_bytes", ""), ("wal_bytes", "-wal"), ("shm_bytes", "-shm")):
        p = Path(str(db_path) + suffix)
        sizes[key] = p.stat().st_size if p.exists() else 0
    sizes["total_bytes"] = sizes["db_bytes"] + sizes["wal_bytes"] + sizes["shm_bytes"]
    return sizes


def enforce_limits(db_path: Path, stage: str) -> dict:
    sizes = file_sizes(db_path)
    rss = peak_rss_bytes()
    if sizes["total_bytes"] >= LIMIT_BYTES:
        raise RuntimeError(f"{stage}：库+wal+shm 达到 {sizes['total_bytes']} 字节，未低于 2GiB")
    if rss >= LIMIT_BYTES:
        raise RuntimeError(f"{stage}：峰值 RSS 达到 {rss} 字节，未低于 2GiB")
    return {"sizes": sizes, "peak_rss_bytes": rss}


def make_id(domain: str, index: int) -> str:
    digest = hashlib.sha256(f"familiar-064-bench-history|{domain}|{index}".encode("utf-8")).hexdigest()
    return "msg_" + digest[:20]


def git_head(source_root: Path) -> "str | None":
    if not (source_root / ".git").exists():  # git archive 导出的源码没有 HEAD
        return None
    return subprocess.check_output(["git", "-C", str(source_root), "rev-parse", "HEAD"], text=True, encoding="utf-8").strip()


def nearest_rank_ms(samples_ms: list, p: float) -> float:
    ordered = sorted(samples_ms)
    k = max(1, math.ceil(p / 100.0 * len(ordered)))
    return round(ordered[min(k, len(ordered)) - 1], 6)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="session history 单项性能基准")
    parser.add_argument("--rows", type=int, required=True, help="主会话总行数（100..1000000）")
    parser.add_argument("--repeats", type=int, required=True, help="独立计时次数（>=1）")
    parser.add_argument("--source-root", type=Path, required=True, help="仓库根目录")
    parser.add_argument("--batch", type=int, default=5000, help="每批 executemany 行数（1..5000，默认 5000）")
    args = parser.parse_args()
    if not (100 <= args.rows <= 1_000_000):
        parser.error("--rows 必须在 100..1000000 之间")
    if args.repeats < 1:
        parser.error("--repeats 必须 >=1")
    if not (1 <= args.batch <= 5000):
        parser.error("--batch 必须在 1..5000 之间")
    if not args.source_root.is_dir():
        parser.error(f"--source-root 不是目录：{args.source_root}")
    return args


def main() -> int:
    args = parse_args()
    source_root = args.source_root.resolve()
    rows = args.rows
    repeats = args.repeats
    batch = args.batch

    import pam.chat.session_store as session_store_module
    import pam.store.db as db_module

    db_file = (source_root / "core" / "src" / "pam" / "store" / "db.py").resolve()
    session_store_file = (source_root / "core" / "src" / "pam" / "chat" / "session_store.py").resolve()
    actual_db = Path(db_module.__file__).resolve()
    actual_session_store = Path(session_store_module.__file__).resolve()
    if actual_db != db_file or actual_session_store != session_store_file:
        raise RuntimeError(f"导入路径与目标源码 {source_root} 不符：{actual_db}, {actual_session_store}")

    script_path = Path(__file__).resolve()
    meta = {
        "source_root": str(source_root),
        "source_git_head": git_head(source_root),
        "source_db_path": str(db_file),
        "source_db_sha256": sha256_file(db_file),
        "source_session_store_path": str(session_store_file),
        "source_session_store_sha256": sha256_file(session_store_file),
        "script_path": str(script_path),
        "script_sha256": sha256_file(script_path),
        "python_version": platform.python_version(),
        "sqlite_version": sqlite3.sqlite_version,
        "rows": rows,
        "repeats": repeats,
        "batch": batch,
        "active_rows": ACTIVE_COUNT,
        "other_rows": OTHER_COUNT,
    }

    main_sid = "main"
    other_sid = "ses_bench_history_other"
    # 相邻两条消息同一时间戳，活跃消息在整段历史中均匀分布；散列 ID 让字典序不同于 rowid 顺序。
    starts = [2 * ((2 * k + 1) * (rows // 2) // (2 * PAIR_COUNT)) for k in range(PAIR_COUNT)]
    active = {i for start in starts for i in (start, start + 1)}
    expected_active = [(make_id("main", i), i // 2 + 1, 0) for i in sorted(active)]
    expected_tail = [(make_id("main", i), i // 2 + 1, int(i not in active)) for i in range(rows - ACTIVE_COUNT, rows)]

    def validate(items, expected=expected_active):
        got = [(r["message_id"], r["created_at"], r["compacted"]) for r in items]
        if len(got) != ACTIVE_COUNT or got != expected or any(r["session_id"] != main_sid for r in items):
            raise AssertionError(f"history 数量、会话或顺序错误，返回 {len(got)} 条")

    def seed_row(i):
        if i >= rows:
            return make_id("other", i - rows), other_sid, "user", "x", 0, starts[0] // 2 + 1
        return make_id("main", i), main_sid, "assistant" if i % 2 else "user", "x", int(i not in active), i // 2 + 1

    with tempfile.TemporaryDirectory(prefix="familiar-bench-session-history-") as tmp:
        db_path = Path(tmp) / "bench.db"
        db = None
        try:
            db = db_module.DB(db_path)
            store = session_store_module.SessionStore(None, db, None)
            if store.main_session_id() != main_sid:
                raise RuntimeError("主会话 id 不是 main")
            made_other = store.new_session(
                kind="side", title="bench-history-other", session_id=other_sid, notify=False
            )
            if made_other != other_sid:
                raise RuntimeError("第二会话创建失败")

            t_insert_start = time.perf_counter_ns()
            total = rows + OTHER_COUNT
            for batch_start in range(0, total, batch):
                batch_end = min(batch_start + batch, total)
                params = [seed_row(i) for i in range(batch_start, batch_end)]
                with db.write() as cx:
                    cx.executemany(INSERT_SQL, params)
                enforce_limits(db_path, f"插入批次 {batch_start}..{batch_end}")
            insert_ns = time.perf_counter_ns() - t_insert_start
            validate(store.history(main_sid, limit=-1))  # 预热，断言不计入独立读耗时
            samples_ms = []
            for _ in range(repeats):
                t0 = time.perf_counter_ns()
                result_rows = store.history(main_sid, limit=-1)
                elapsed_ns = time.perf_counter_ns() - t0
                validate(result_rows)
                samples_ms.append(elapsed_ns / 1_000_000.0)

            tail40 = store.history(main_sid, limit=ACTIVE_COUNT, include_compacted=True)
            validate(tail40, expected_tail)

            # 单独一次同步 snapshot 读连接，精确累计同一 store.history 调用的 VM 步数。
            vm_steps = 0
            vm_rows = None

            def progress_callback() -> int:
                nonlocal vm_steps
                vm_steps += 1
                return 0

            with db.snapshot():
                reader = db._tl.snap
                if reader is None:
                    raise RuntimeError("snapshot 没有提供 reader")
                reader.set_progress_handler(progress_callback, 1)
                try:
                    vm_rows = store.history(main_sid, limit=-1)
                finally:
                    reader.set_progress_handler(None, 0)
            validate(vm_rows)
            if vm_steps <= 0:
                raise AssertionError("VM 步数计数为 0")

            final_check = enforce_limits(db_path, "输出前")
            sizes = final_check["sizes"]
            peak_rss = final_check["peak_rss_bytes"]
            result = {
                **meta,
                "insert_ms": round(insert_ns / 1_000_000.0, 6),
                "db_bytes": sizes["db_bytes"],
                "wal_bytes": sizes["wal_bytes"],
                "shm_bytes": sizes["shm_bytes"],
                "db_total_bytes": sizes["total_bytes"],
                "peak_rss_bytes": peak_rss,
                "rss_unit": "bytes" if sys.platform in ("darwin", "win32") else "bytes(kB*1024)",
                "samples_ms": [round(x, 6) for x in samples_ms],
                "p50_ms": nearest_rank_ms(samples_ms, 50),
                "p95_ms": nearest_rank_ms(samples_ms, 95),
                "vm_steps": vm_steps,
                "include_compacted_tail_count": len(tail40),
            }
        finally:
            if db is not None:
                db.close()

    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
