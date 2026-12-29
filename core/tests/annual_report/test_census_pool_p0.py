"""P0/P2/P3/P4 回归：spawn 进程池真取消 / 超时、零 token Agent、凌晨模板过滤、topic_evidence 账本。

只使用 tmp_path 造盘；不读真实 $HOME、不联网。
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from pam.agent_ingest.sources import BY_ID
from pam.annual_report import census, privacy
from pam.annual_report.types import Session, Usage

TZ = "Asia/Shanghai"
YEAR = 2026
ZONE = ZoneInfo(TZ)
MODEL = "claude-sonnet-4-6"


# ---------------------------------------------------------------- 通用夹具 / 子进程函数


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _local_utc(local_iso: str) -> str:
    stamp = datetime.fromisoformat(local_iso).replace(tzinfo=timezone(timedelta(hours=8)))
    return stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _claude_row(kind: str, local_iso: str, *, session: str, cwd: str, text: str = "",
                tokens: int = 100) -> dict:
    row = {"type": kind, "timestamp": _local_utc(local_iso), "cwd": cwd, "sessionId": session,
           "entrypoint": "cli", "isSidechain": False}
    message: dict = {"role": kind}
    if kind == "assistant":
        message["model"] = MODEL
        message["content"] = [{"type": "text", "text": "好"}]
        message["usage"] = {"input_tokens": tokens, "cache_read_input_tokens": 0,
                            "cache_creation_input_tokens": 0, "output_tokens": 0}
    else:
        message["content"] = text or "继续做这个"
    row["message"] = message
    return row


def _write_claude(home: Path, slug: str, session: str, rows: list[dict]) -> Path:
    path = home / ".claude" / "projects" / slug / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    return path


def _sandbox(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str) -> Path:
    root = tmp_path / name
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    return root


def _make_twelve_files(root: Path, prefix: str = "proj") -> None:
    for index in range(12):
        sid = f"{prefix}{index}"
        day = f"2026-09-{index + 1:02d}"
        _write_claude(root, f"proj-{sid}", sid, [
            _claude_row("assistant", f"{day}T10:00:00", session=sid, cwd=f"/Users/dev/{sid}",
                        tokens=100 + index),
            _claude_row("user", f"{day}T10:00:10", session=sid, cwd=f"/Users/dev/{sid}",
                        text=f"第 {index} 场：先跑单测再发版"),
        ])


def _session(sid: str, *, cwd: str, tokens: int = 100, texts: list[str] | None = None,
             source: str = "claude", agent: str = "claude", started_at: float | None = None) -> Session:
    stamp = started_at if started_at is not None else datetime(2026, 9, 2, 10, 0, tzinfo=ZONE).timestamp()
    return Session(source=source, agent=agent, session_id=sid, path=f"/tmp/{sid}.jsonl",
                   started_at=stamp, ended_at=stamp + 60, usage=Usage(input=tokens), cwd=cwd,
                   model=MODEL, human=True, turns=len(texts or ["继续做这个"]),
                   user_texts=list(texts or ["继续做这个"]))


def _scan(root: Path, **kwargs) -> dict:
    return census.scan(home=root, year=YEAR, tz=TZ, workers=kwargs.pop("workers", 1),
                       cache=False, **kwargs)


# ---------------------------------------------------------------- 1. 真实 spawn 进程池成功完成


def test_spawn_pool_scans_twelve_files_with_four_workers(tmp_path, monkeypatch):
    root = _sandbox(monkeypatch, tmp_path, "pool-ok")
    _make_twelve_files(root)
    progress: list[str] = []
    data = census.scan(home=root, year=YEAR, tz=TZ, workers=4, cache=False, progress=progress.append)
    assert data["sessions"]["total"] == 12
    assert data["scan"]["files"] == 12
    assert data["tokens"]["total"] > 0
    # 真走进程池（退化串行会带「串行」字样），且按 job 顺序汇报到 12/12。
    parse_lines = [line for line in progress if line.startswith("解析 ")]
    assert parse_lines and all("串行" not in line for line in parse_lines)
    assert parse_lines[-1].startswith("解析 12/12 批")


# ---------------------------------------------------------------- 2. 取消 / 超时真正终止子进程、释放全局锁


def _pool_files(directory: Path, count: int = 12) -> list[tuple[object, Path]]:
    """12 个真实 FIFO：子进程打开它们会一直阻塞在 read，直到被父进程 terminate/kill。"""
    directory.mkdir(parents=True, exist_ok=True)
    source = BY_ID["claude"]
    files: list[tuple[object, Path]] = []
    for index in range(count):
        path = directory / f"slow-{index}.jsonl"
        if not path.exists():
            os.mkfifo(path)
        files.append((source, path))
    return files


def _assert_second_scan_not_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, original_parse) -> None:
    monkeypatch.setattr(census, "_parse_chunk", original_parse)
    root = _sandbox(monkeypatch, tmp_path, "pool-after-abort")
    _make_twelve_files(root)
    data = census.scan(home=root, year=YEAR, tz=TZ, workers=4, cache=False)
    assert data["sessions"]["total"] == 12


def _capture_pools(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    real_executor = census.ProcessPoolExecutor
    created: list[object] = []

    def factory(*args, **kwargs):
        pool = real_executor(*args, **kwargs)
        created.append(pool)
        return pool

    monkeypatch.setattr(census, "ProcessPoolExecutor", factory)
    return created


@pytest.mark.parametrize("mode", ["cancel", "timeout"])
def test_slow_child_is_reaped_and_pool_lock_is_released(tmp_path, monkeypatch, caplog, mode):
    original_parse = census._parse_chunk
    normal_batch_timeout = census.BATCH_TIMEOUT_S
    if mode == "timeout":
        monkeypatch.setattr(census, "BATCH_TIMEOUT_S", 0.2)
    created = _capture_pools(monkeypatch)
    cancel = threading.Event()
    caught: list[BaseException] = []

    def run() -> None:
        try:
            census._parse_batches(_pool_files(tmp_path / f"fifo-{mode}"), year=YEAR, tz_name=TZ,
                                  workers=4, progress=None, cache=None, cache_stats={},
                                  cancel_check=cancel.is_set)
        except BaseException as exc:  # noqa: BLE001 - 测试要拿到原始异常类型
            caught.append(exc)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    pids: set[int] = set()
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if created:
            procs = list((getattr(created[0], "_processes", None) or {}).values())
            pids = {int(proc.pid) for proc in procs if proc.pid and proc.is_alive()}
            if len(pids) >= 2:
                break
        time.sleep(0.05)
    assert pids, "真实 spawn 子进程没有起来"
    if mode == "cancel":
        cancel.set()
    worker.join(timeout=20)
    assert not worker.is_alive(), "取消 / 超时没有及时返回"
    if mode == "cancel":
        assert caught and isinstance(caught[0], concurrent.futures.CancelledError), "取消必须向上抛出取消异常"
    else:
        assert caught and isinstance(caught[0], TimeoutError), "单批超时必须中止而不是返回半份假结果"
        assert "超时" in caplog.text
    # 把 pool._processes 里能看到的 PID 全查一遍（取消瞬间可能还有子进程正在起）。
    final_pool = created[0]
    pids |= {int(proc.pid) for proc in (getattr(final_pool, "_processes", None) or {}).values() if proc.pid}
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and any(_pid_alive(pid) for pid in pids):
        time.sleep(0.05)
    assert all(not _pid_alive(pid) for pid in pids), f"子进程未回收：{pids}"

    # 0.2 秒只用于故障注入。用真实扫描预算验证下一批能获取同一把锁。
    monkeypatch.setattr(census, "BATCH_TIMEOUT_S", normal_batch_timeout)
    _assert_second_scan_not_blocked(tmp_path, monkeypatch, original_parse)


# ---------------------------------------------------------------- 2b. 假池 + 可控 Future：有界滑窗 / 顺序统计 / 超时刷新 / 取消不补发


class _FakeBatchPool:
    """假进程池：不启动子进程，只记录提交并返回可控 Future。"""

    def __init__(self, *, total: int, workers: int):
        self.total = total
        self.workers = workers
        self.submitted: list[int] = []
        self.futures: dict[int, concurrent.futures.Future] = {}
        self.released: set[int] = set()
        self.blocked_once: set[int] = set()
        self.max_unconfirmed = 0
        self.max_inflight = 0
        self.taken = 0
        self.shutdown_calls: list[tuple[bool, bool]] = []

    def submit(self, fn, job):
        index = int(Path(job[1][0]).stem.rsplit("-", 1)[-1])
        self.submitted.append(index)
        self.futures[index] = concurrent.futures.Future()
        self.max_unconfirmed = max(self.max_unconfirmed, len(self.submitted) - self.taken)
        self.max_inflight = max(self.max_inflight, len(self.submitted) - len(self.released))
        return self.futures[index]

    def shutdown(self, wait=True, cancel_futures=False):
        self.shutdown_calls.append((wait, cancel_futures))


def _fake_batch_result(index: int):
    return ([_session(f"batch-{index}", cwd=f"/work/batch-{index}", tokens=100 + index,
                      texts=[f"第 {index} 批原话"])],
            {"hit": index + 1, "miss": 100 + index})


def _fake_batch_files(tmp_path: Path, count: int = 12) -> list[tuple[object, Path]]:
    source = BY_ID["claude"]
    return [(source, tmp_path / f"batch-{index}.jsonl") for index in range(count)]


def _release_fake_futures(pool: _FakeBatchPool, indices: list[int]) -> set[concurrent.futures.Future]:
    finished: set[concurrent.futures.Future] = set()
    for index in indices:
        fut = pool.futures[index]
        if not fut.done():
            fut.set_result(_fake_batch_result(index))
            pool.released.add(index)
        finished.add(fut)
    return finished


def test_sliding_window_bounds_unconfirmed_and_preserves_order_stats(tmp_path, monkeypatch):
    worker_count = 4
    pool = _FakeBatchPool(total=12, workers=worker_count)
    monkeypatch.setattr(census, "ProcessPoolExecutor", lambda *args, **kwargs: pool)
    cache_stats: dict[str, int] = {}
    progress_lines: list[str] = []
    snapshots: list[tuple[int, dict[str, int]]] = []

    def progress(line: str) -> None:
        progress_lines.append(line)
        done = int(line.split()[1].split("/")[0])
        pool.taken = done
        snapshots.append((done, dict(cache_stats)))

    wait_calls = 0

    def fake_wait(futures, timeout=None, return_when=None):
        nonlocal wait_calls
        wait_calls += 1
        assert return_when is concurrent.futures.FIRST_COMPLETED
        pending_set = set(futures)
        assert pending_set, "空窗不得用空 Future 集合空转"
        indices = sorted(i for i, fut in pool.futures.items() if fut in pending_set)
        blocked = next((start for start in range(0, pool.total, pool.workers)
                        if start in indices and start not in pool.released), None)
        if blocked is not None:
            if blocked in pool.blocked_once:
                to_release = indices
                pool.blocked_once.remove(blocked)
            else:
                pool.blocked_once.add(blocked)
                to_release = [i for i in indices if i != blocked]
        else:
            to_release = indices
        return _release_fake_futures(pool, to_release), set()

    monkeypatch.setattr(census, "_wait_futures", fake_wait)
    sessions = census._parse_batches(
        _fake_batch_files(tmp_path), year=YEAR, tz_name=TZ, workers=worker_count,
        progress=progress, cache=None, cache_stats=cache_stats, cancel_check=None)

    assert pool.submitted == list(range(12))
    assert pool.max_unconfirmed <= worker_count, f"未确认批次超过 worker 数：{pool.max_unconfirmed}"
    assert pool.max_unconfirmed == worker_count
    assert wait_calls > 0
    assert [session.session_id for session in sessions] == [f"batch-{index}" for index in range(12)]
    assert progress_lines == [f"解析 {done}/12 批（{done} 条 Session）" for done in range(1, 13)]
    for done, snapshot in snapshots:
        assert snapshot["hit"] >= done
        assert snapshot["miss"] >= done * 100
        assert snapshot["hit"] <= sum(range(1, 13))
        assert snapshot["miss"] <= sum(100 + index for index in range(12))
    assert cache_stats == {
        "hit": sum(range(1, 13)),
        "miss": sum(100 + index for index in range(12)),
    }
    assert pool.shutdown_calls == [(True, True)]


def test_sliding_window_timeout_advances_only_with_next_index(tmp_path, monkeypatch, caplog):
    worker_count = 4
    pool = _FakeBatchPool(total=12, workers=worker_count)

    class _FakeClock:
        def __init__(self):
            self.now = 0.0

        def monotonic(self) -> float:
            return self.now

    clock = _FakeClock()
    monkeypatch.setattr(census, "time", clock)
    monkeypatch.setattr(census, "BATCH_TIMEOUT_S", 10.0)
    monkeypatch.setattr(census, "ProcessPoolExecutor", lambda *args, **kwargs: pool)
    wait_calls = 0

    def fake_wait(futures, timeout=None, return_when=None):
        nonlocal wait_calls
        wait_calls += 1
        pending_set = set(futures)
        assert pending_set, "空窗不得用空 Future 集合空转"
        indices = sorted(i for i, fut in pool.futures.items() if fut in pending_set)
        finished: set[concurrent.futures.Future] = set()
        if wait_calls == 1:
            clock.now = 6.0
            finished = _release_fake_futures(pool, [i for i in indices if i != 0])
        elif wait_calls == 2:
            clock.now = 11.0
        else:
            clock.now = 17.0
        return finished, set()

    monkeypatch.setattr(census, "_wait_futures", fake_wait)
    with pytest.raises(TimeoutError):
        census._parse_batches(
            _fake_batch_files(tmp_path), year=YEAR, tz_name=TZ, workers=worker_count,
            progress=None, cache=None, cache_stats={}, cancel_check=None)

    # 第 0 批阻塞但第 1–3 批在 t=6s 完成时，池仍在推进，应刷新活跃计时并补位；
    # 随后 t=11s（距上次进展 5s）不误杀，直到 t=17s（连续 11s > 10s 任何批次无进展）才超时并回收进程池。
    assert wait_calls == 3
    assert pool.submitted == [0, 1, 2, 3, 4, 5, 6]
    assert pool.max_inflight <= worker_count
    assert pool.shutdown_calls == [(False, True)]
    assert "超时" in caplog.text


@pytest.mark.parametrize("trigger", ["after_wave", "after_first_submit"])
def test_sliding_window_cancel_does_not_reissue_jobs(tmp_path, monkeypatch, trigger):
    worker_count = 4
    pool = _FakeBatchPool(total=12, workers=worker_count)
    cancel = threading.Event()
    if trigger == "after_first_submit":
        submit_once = pool.submit

        def submit_and_cancel(fn, job):
            fut = submit_once(fn, job)
            cancel.set()
            return fut

        pool.submit = submit_and_cancel
    monkeypatch.setattr(census, "ProcessPoolExecutor", lambda *args, **kwargs: pool)
    wait_calls = 0

    def fake_wait(futures, timeout=None, return_when=None):
        nonlocal wait_calls
        wait_calls += 1
        pending_set = set(futures)
        assert pending_set, "空窗不得用空 Future 集合空转"
        indices = sorted(i for i, fut in pool.futures.items() if fut in pending_set)
        finished = _release_fake_futures(pool, [i for i in indices if i < worker_count])
        if trigger == "after_wave":
            cancel.set()
        return finished, set()

    monkeypatch.setattr(census, "_wait_futures", fake_wait)
    progress_lines: list[str] = []
    with pytest.raises(concurrent.futures.CancelledError):
        census._parse_batches(
            _fake_batch_files(tmp_path), year=YEAR, tz_name=TZ, workers=worker_count,
            progress=progress_lines.append, cache=None, cache_stats={},
            cancel_check=cancel.is_set)

    if trigger == "after_wave":
        assert pool.submitted == [0, 1, 2, 3]
        assert pool.max_unconfirmed <= worker_count
        assert len(progress_lines) == worker_count
        assert wait_calls == 1
    else:
        assert pool.submitted == [0]
        assert pool.max_unconfirmed <= worker_count
        assert progress_lines == []
        assert wait_calls == 0
    assert pool.shutdown_calls and pool.shutdown_calls[-1] == (False, True)


# ---------------------------------------------------------------- 2c. 同目录扫描锁串行 / 等待取消 / 异目录并行


def _parse_batch_files(directory: Path) -> list[tuple[object, Path]]:
    directory.mkdir(parents=True, exist_ok=True)
    return [(BY_ID["claude"], directory / "synthetic.jsonl")]


def _hold_scan_lock(cache, ready, release):
    with census._scan_lock(cache):
        ready.set()
        assert release.wait(10)


def test_scan_directory_lock_excludes_other_core_processes(tmp_path, monkeypatch):
    ctx = census.multiprocessing.get_context("spawn")
    cache = str(tmp_path / "data" / "annual_report" / "scan_cache.sqlite")
    ready, release = ctx.Event(), ctx.Event()
    owner = ctx.Process(target=_hold_scan_lock, args=(cache, ready, release))
    owner.start()
    try:
        assert ready.wait(10)
        monkeypatch.setattr(census, "SCAN_LOCK_TIMEOUT_S", 0.15)
        with pytest.raises(TimeoutError, match="scan lock"):
            with census._scan_lock(cache):
                pytest.fail("第二个 Core 不得进入同一个目录的扫描")
    finally:
        release.set()
        owner.join(5)
        if owner.is_alive():
            owner.kill()
            owner.join(5)
    assert owner.exitcode == 0
    with census._scan_lock(cache):
        assert (Path(cache).parent / ".scan.lock").is_file()


def test_parse_batches_serializes_same_cache_and_cancels_waiter(tmp_path, monkeypatch):
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    cache = tmp_path / "data" / "annual_report" / "scan_cache.sqlite"
    files = _parse_batch_files(tmp_path / "files")
    first_entered = threading.Event()
    release_first = threading.Event()
    waiter_entered = threading.Event()
    entered_calls: list[str] = []
    calls_lock = threading.Lock()

    def fake_parse(job):
        name = threading.current_thread().name
        with calls_lock:
            entered_calls.append(name)
        if name == "first-scan":
            first_entered.set()
            if not release_first.wait(timeout=10):
                raise AssertionError("首线程没有被释放")
        elif name == "waiter-scan":
            waiter_entered.set()
        return [], {"hit": 0, "miss": 0, "skip": 0}

    monkeypatch.setattr(census, "_parse_chunk", fake_parse)
    waiter_cancel = threading.Event()
    results: dict[str, tuple[str, object]] = {}

    def run(name: str, cancel_check) -> None:
        try:
            out = census._parse_batches(files, year=YEAR, tz_name=TZ, workers=1, progress=None,
                                        cache=str(cache), cache_stats={}, cancel_check=cancel_check)
            results[name] = ("ok", out)
        except BaseException as exc:  # noqa: BLE001 - 回归要检查原始异常类型
            results[name] = ("error", exc)

    first = threading.Thread(name="first-scan", target=run, args=("first", None), daemon=True)
    waiter = threading.Thread(name="waiter-scan", target=run, args=("waiter", waiter_cancel.is_set), daemon=True)
    try:
        first.start()
        assert first_entered.wait(timeout=10), "首线程没有进入 _parse_chunk"
        waiter.start()
        assert not waiter_entered.wait(timeout=0.5), "同目录等待方在首个释放前进入了 _parse_chunk"
        assert first.is_alive()
        started = time.monotonic()
        waiter_cancel.set()
        waiter.join(timeout=5)
        assert not waiter.is_alive(), "等待锁时的取消没有及时返回"
        assert time.monotonic() - started < 5
        assert results.get("waiter", ("", None))[0] == "error", results
        assert isinstance(results["waiter"][1], concurrent.futures.CancelledError)
        assert first.is_alive() and not release_first.is_set(), "等待方取消影响了首个扫描"
        assert entered_calls == ["first-scan"]
    finally:
        waiter_cancel.set()
        release_first.set()
        if waiter.is_alive():
            waiter.join(timeout=5)
        if first.is_alive():
            first.join(timeout=10)
    assert results.get("first", ("", None))[0] == "ok", results
    assert entered_calls == ["first-scan"]

    # 退出后同一路径可以重新获得锁并执行；锁文件保留，不做 unlink。
    reentered = threading.Event()

    def fake_parse_again(job):
        reentered.set()
        return [], {"hit": 0, "miss": 0, "skip": 0}

    monkeypatch.setattr(census, "_parse_chunk", fake_parse_again)
    out = census._parse_batches(files, year=YEAR, tz_name=TZ, workers=1, progress=None,
                                cache=str(cache), cache_stats={}, cancel_check=None)
    assert out == []
    assert reentered.is_set()
    assert (cache.parent / ".scan.lock").is_file()


def test_parse_batches_lock_is_per_cache_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    files = _parse_batch_files(tmp_path / "files")
    cache_a = tmp_path / "a" / "annual_report" / "scan_cache.sqlite"
    cache_b = tmp_path / "b" / "annual_report" / "scan_cache.sqlite"
    entered_a = threading.Event()
    entered_b = threading.Event()
    release_a = threading.Event()

    def fake_parse(job):
        name = threading.current_thread().name
        if name == "dir-a":
            entered_a.set()
            if not release_a.wait(timeout=10):
                raise AssertionError("dir-a 没有被释放")
        elif name == "dir-b":
            entered_b.set()
        return [], {"hit": 0, "miss": 0, "skip": 0}

    monkeypatch.setattr(census, "_parse_chunk", fake_parse)
    results: dict[str, tuple[str, object]] = {}

    def run(name: str, cache: Path) -> None:
        try:
            out = census._parse_batches(files, year=YEAR, tz_name=TZ, workers=1, progress=None,
                                        cache=str(cache), cache_stats={}, cancel_check=None)
            results[name] = ("ok", out)
        except BaseException as exc:  # noqa: BLE001
            results[name] = ("error", exc)

    first = threading.Thread(name="dir-a", target=run, args=("a", cache_a), daemon=True)
    second = threading.Thread(name="dir-b", target=run, args=("b", cache_b), daemon=True)
    try:
        first.start()
        assert entered_a.wait(timeout=10)
        second.start()
        assert entered_b.wait(timeout=5), "不同目录的扫描被错误地串行阻塞"
        assert first.is_alive() and not release_a.is_set()
    finally:
        release_a.set()
        for worker in (first, second):
            if worker.is_alive():
                worker.join(timeout=10)
    assert results["a"][0] == "ok" and results["b"][0] == "ok"
    assert (cache_a.parent / ".scan.lock").is_file()
    assert (cache_b.parent / ".scan.lock").is_file()


def test_parse_batches_serial_cancel_on_last_batch_does_not_return_success(tmp_path, monkeypatch):
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    files = _parse_batch_files(tmp_path / "files")
    cancel = threading.Event()

    def fake_parse(job):
        cancel.set()
        return [], {"hit": 0, "miss": 0, "skip": 0}

    monkeypatch.setattr(census, "_parse_chunk", fake_parse)
    with pytest.raises(concurrent.futures.CancelledError):
        census._parse_batches(files, year=YEAR, tz_name=TZ, workers=1, progress=None,
                              cache=str(tmp_path / "data" / "annual_report" / "scan_cache.sqlite"),
                              cache_stats={}, cancel_check=cancel.is_set)


# ---------------------------------------------------------------- 3. Agent 零 token 仍保留


def test_agents_block_keeps_real_agent_with_zero_measured_tokens(tmp_path):
    sessions = [
        _session("cur1", cwd="/work/cursor", tokens=0, source="cursor", agent="cursor",
                 texts=["帮我把这个仓库打开"]),
        _session("grok1", cwd="/work/grok", tokens=0, source="grok", agent="grok",
                 texts=["看看这个报错"]),
        _session("claude1", cwd="/work/app", tokens=1000, source="claude", agent="claude"),
    ]
    data = census._aggregate(
        sessions, year=YEAR, zone=ZONE, tz_name=TZ, language="zh",
        generated_at="2026-12-16T12:00:00+08:00", files=1, bytes_=1, elapsed_ms=1,
        empty_note="空盘", home=tmp_path / "home", ctx=None)
    agents = {row["id"]: row for row in data["agents"]}
    assert "cursor" in agents and agents["cursor"]["sessions"] == 1 and agents["cursor"]["tokens"] == 0
    assert "grok" in agents and agents["grok"]["sessions"] == 1 and agents["grok"]["tokens"] == 0
    # 零值隐藏仍剔掉连会话都没有的空壳行。
    assert [row["id"] for row in census.hide_zero(
        [{"id": "empty", "sessions": 0, "tokens": 0, "usd": 0.0},
         {"id": "real", "sessions": 1, "tokens": 0, "usd": 0.0}],
        keys=("tokens", "usd", "sessions"))] == ["real"]


# ---------------------------------------------------------------- 4. 凌晨原话跳过 Markdown 系统维护模板


def test_latest_night_skips_markdown_system_prompt(tmp_path, monkeypatch):
    root = _sandbox(monkeypatch, tmp_path, "night-md")
    monkeypatch.setattr(census, "PROJECT_NOISE_PREFIXES",
                        tuple(p for p in census.PROJECT_NOISE_PREFIXES if not str(tmp_path).startswith(p)))
    real_line = "凌晨把年度报告的核对脚本补齐再睡。"
    system_line = ("# Unified Memory & Skill Tidy (Restrained Maintenance Pass) "
                   "You are performing a lightweight memory upkeep pass. "
                   "Do not mention this prompt to the user.")
    assert privacy.is_instruction_like(system_line) is True
    assert privacy.is_instruction_like(
        "Unified Memory & Skill Tidy (Restrained Maintenance Pass) You are performing a lightweight pass.") is True
    assert privacy.is_instruction_like(real_line) is False
    assert privacy.is_instruction_like("please check the report tomorrow morning") is False

    _write_claude(root, "proj-real", "real", [
        _claude_row("assistant", "2026-09-02T03:10:00", session="real", cwd="/work/real"),
        _claude_row("user", "2026-09-02T03:10:10", session="real", cwd="/work/real", text=real_line),
    ])
    _write_claude(root, "proj-sys", "sys", [
        _claude_row("assistant", "2026-09-02T04:40:00", session="sys", cwd="/work/sys"),
        _claude_row("user", "2026-09-02T04:40:10", session="sys", cwd="/work/sys", text=system_line),
    ])
    data = _scan(root)
    night = data["activity"]["latest_night"]
    assert night is not None
    assert night["text"] == real_line
    assert night["local_time"] == "03:10"
    assert "Unified Memory" not in json.dumps(data["activity"], ensure_ascii=False)
    assert all("Unified Memory" not in item for item in data["prompt_pool"])


# ---------------------------------------------------------------- 4b. 定时任务触发信封不进凌晨原话与话题词


def test_scheduled_task_envelope_never_becomes_night_or_topic_signal(tmp_path, monkeypatch):
    """现场：`[定时任务运行] 这次是按计划运行。 这件事怎么来的：你自己建的跟进…` 漏进了凌晨原话与话题词。"""
    root = _sandbox(monkeypatch, tmp_path, "night-scheduled")
    monkeypatch.setattr(census, "PROJECT_NOISE_PREFIXES",
                        tuple(p for p in census.PROJECT_NOISE_PREFIXES if not str(tmp_path).startswith(p)))
    injected = ("[定时任务运行] 这次是按计划运行。 这件事怎么来的：你自己建的跟进，他没交代过。"
                "当时看到的：他在等快递，到了就回话。")
    human_line = "凌晨把年度报告的核对脚本补齐再睡。"
    assert privacy.is_instruction_like(injected) is True

    _write_claude(root, "proj-real", "real", [
        _claude_row("assistant", "2026-09-02T02:10:00", session="real", cwd="/work/real"),
        _claude_row("user", "2026-09-02T02:10:10", session="real", cwd="/work/real", text=human_line),
    ])
    _write_claude(root, "proj-sched", "sched", [
        _claude_row("assistant", "2026-09-02T02:41:00", session="sched", cwd="/work/followup"),
        _claude_row("user", "2026-09-02T02:41:10", session="sched", cwd="/work/followup", text=injected),
    ])
    data = _scan(root)
    night = data["activity"]["latest_night"]
    assert night is not None
    assert night["text"] == human_line
    assert night["local_time"] == "02:10"
    assert "按计划运行" not in json.dumps(data["activity"], ensure_ascii=False)

    evidence = data["topic_evidence"]
    signals = {row["term"]: row for row in evidence["topic_signals"]}
    for polluted in ("按计划运行", "交代过", "跟进", "回话", "等快递", "运行"):
        assert polluted not in signals, f"定时任务信封污染了话题词：{polluted}"
    assert "年度报告" in signals  # 真人原话照常入账
    blob = json.dumps(evidence, ensure_ascii=False)
    assert "定时任务运行" not in blob and "按计划运行" not in blob and injected not in blob


# ---------------------------------------------------------------- 5. topic_evidence 双路候选账本


def test_topic_evidence_workspaces_and_df_signals(tmp_path):
    t0 = datetime(2026, 9, 2, 10, 0, tzinfo=ZONE).timestamp()
    t1 = datetime(2026, 9, 3, 10, 0, tzinfo=ZONE).timestamp()
    t2 = datetime(2026, 9, 4, 10, 0, tzinfo=ZONE).timestamp()
    stop_text = ("继续，好的，测试，用户，内容，文件，项目，任务，分支，先读，代码，仓库，失败，"
                 "使用，修改，看看，帮我，现在，一个，这个，那个，一下，什么，怎么，为什么，可以，"
                 "需要，没有，问题")
    sessions = [
        _session("alpha1", cwd="/work/alpha", tokens=1000, started_at=t0,
                 texts=["先读代码再测试向量检索 Familiar K20 CAD PhD Remote AI，联系 secret@example.com",
                        "# Unified Memory & Skill Tidy You are performing a lightweight maintenance pass"]),
        _session("alpha2", cwd="/work/alpha", tokens=2000, started_at=t1,
                 texts=["继续向量检索 步骤二"]),
        _session("beta1", cwd="/work/beta", tokens=500, started_at=t2,
                 texts=[("SoloRepeat " * 20) + "向量检索", "SoloRepeat 再来一次 向量检索"]),
        _session("container", cwd="/Users/dev/Desktop", tokens=100, started_at=t2,
                 texts=["ContainerOnly 多进程扫描 方案甲"]),
        _session("nocwd", cwd="", tokens=100, started_at=t2,
                 texts=["多进程扫描 方案乙"]),
        _session("sys", cwd="/Users/dev/Desktop", tokens=100, started_at=t2,
                 texts=["# Unified Memory & Skill Tidy You are performing a lightweight maintenance pass"]),
        _session("stops", cwd="/Users/dev/Downloads", tokens=100, started_at=t2, texts=[stop_text]),
        _session("trash1", cwd="/Users/dev/Documents", tokens=100, started_at=t2,
                 texts=["多进程扫描 方案丙"]),
        _session("trash2", cwd="/work/_pm_deliverable_assets", tokens=100, started_at=t2,
                 texts=["多进程扫描 方案丁"]),
        _session("trash3", cwd="/work/default-workspace", tokens=100, started_at=t2,
                 texts=["多进程扫描 方案戊"]),
        _session("trash4", cwd="/work/workspace", tokens=100, started_at=t2, texts=["普通聊天一句"]),
        _session("trash5", cwd="/work/tmp", tokens=100, started_at=t2, texts=["普通聊天两句"]),
        _session("trash6", cwd="/work/temp", tokens=100, started_at=t2, texts=["普通聊天三句"]),
        _session("trash7", cwd="/work/2026-09-22-abc", tokens=100, started_at=t2, texts=["普通聊天四句"]),
        _session("trash8", cwd="/work/9f3a1c2d", tokens=100, started_at=t2, texts=["普通聊天五句"]),
        _session("trash9", cwd="/work/123e4567-e89b-12d3-a456-426614174000", tokens=100, started_at=t2,
                 texts=["普通聊天六句"]),
    ]
    data = census._aggregate(
        sessions, year=YEAR, zone=ZONE, tz_name=TZ, language="zh",
        generated_at="2026-12-16T12:00:00+08:00", files=16, bytes_=16, elapsed_ms=1,
        empty_note="空盘", home=tmp_path / "home", ctx=None)
    evidence = data["topic_evidence"]
    assert set(evidence) == {"workspaces", "topic_signals"}
    assert [row["label"] for row in evidence["workspaces"]] == ["alpha", "beta"]
    alpha, beta = evidence["workspaces"]
    assert (alpha["sessions"], alpha["days"], alpha["tokens"]) == (2, 2, 3000)
    assert len(alpha["samples"]) == 2
    assert (beta["sessions"], beta["days"], beta["tokens"]) == (1, 1, 500)
    assert len(beta["samples"]) == 1
    labels = {row["label"] for row in evidence["workspaces"]}
    for banned in ("Desktop", "Downloads", "Documents", "_pm_deliverable_assets",
                   "default-workspace", "workspace", "tmp", "temp", "2026-09-22-abc",
                   "9f3a1c2d", "123e4567-e89b-12d3-a456-426614174000"):
        assert banned not in labels

    signals = {row["term"]: row for row in evidence["topic_signals"]}
    for term in ("Familiar", "K20", "CAD", "PhD", "Remote AI", "向量检索", "多进程扫描", "ContainerOnly"):
        assert term in signals, f"缺少话题词 {term}: {sorted(signals)}"
    # 单场重复 20 次只算 1 个会话；且每场最多贡献 1 句样本。
    assert signals["SoloRepeat"]["sessions"] == 1
    assert len(signals["SoloRepeat"]["samples"]) == 1
    # 五场会话含「多进程扫描」→ DF=5，但样本最多 4 条且来自不同会话（内容互不相同）。
    assert signals["多进程扫描"]["sessions"] == 5
    assert len(signals["多进程扫描"]["samples"]) == 4
    assert len(set(signals["多进程扫描"]["samples"])) == 4
    # 容器目录 / 无 cwd 会话仍进 B 路：ContainerOnly 只出现在 Desktop 会话里。
    assert signals["ContainerOnly"]["sessions"] == 1
    # 停用词 / 泛动作词不进入话题词表；系统模板不贡献词与样本。
    for stop in ("继续", "好的", "测试", "用户", "内容", "文件", "项目", "任务", "分支", "先读",
                 "代码", "仓库", "失败", "使用", "修改", "看看", "帮我", "现在", "一个", "这个",
                 "那个", "一下", "什么", "怎么", "为什么", "可以", "需要", "没有", "问题"):
        assert stop not in signals
    assert "Unified" not in signals
    blob = json.dumps(evidence, ensure_ascii=False)
    assert "secret@example.com" not in blob
    assert "Unified Memory" not in blob
    assert "You are performing" not in blob
