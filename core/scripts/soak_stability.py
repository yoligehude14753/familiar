# 干什么：0.6.4 稳定性长跑入口：单 pam.cli 子进程 + 单 WS Client + 本机假模型，按单调绝对时间做旁聊回合、健康/资源采样与纯校验，写独占目录 samples.jsonl/summary.json。
# 怎么跑：cd core && python scripts/soak_stability.py --seconds 12 --interval 2 --out <全新目录> [--expect-sha <完整40位>]（秒数与间隔须为正，默认 12s/2s 不开长跑）。
# 需要什么：本仓 core/src 与 ../diary/src 可导入、aiohttp、load_test/mock_llm/temp_core；只用回环假地址，不连真模型/真中继，不写正文与凭证。
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import time
import tomllib
import uuid
from pathlib import Path

import aiohttp

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import load_test  # noqa: E402
import temp_core  # noqa: E402
from mock_llm import MockLLM  # noqa: E402

GIT_SHA_RE = re.compile(r"[0-9a-f]{40}")
# 默认 access 有效期 12 小时。用同一临时节点定期续签，避免长跑在第 12 小时自然过期。
RENEW_SECONDS = 6 * 3600
MIN_COMPACTION_ROUNDS = 36


class SoakError(RuntimeError):
    pass


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _positive(v) -> bool:
    return _num(v) and v > 0


def expected_round_count(seconds: float, interval: float) -> int:
    return max(1, int(math.ceil(seconds / interval - 1e-9)))


def timing_tolerance(interval: float) -> float:
    return max(1.0, min(10.0, interval * 0.1))


def normalize_expect_sha(value: str | None) -> str | None:
    if value is None:
        return None
    s = str(value).strip().lower()
    if not GIT_SHA_RE.fullmatch(s):
        raise SoakError("--expect-sha 必须是完整 40 位十六进制")
    return s


def validate_history(messages, marker: str) -> None:
    """当前轮标记必须出现在最近 6 条里的唯一 user 消息中，且紧随其后是非空 assistant。"""
    if not isinstance(messages, list) or not messages:
        raise SoakError("history empty")
    if len(messages) > 6:
        raise SoakError("history exceeds recent 6")
    hits = [i for i, m in enumerate(messages)
            if isinstance(m, dict) and m.get("role") == "user" and marker in str(m.get("text") or "")]
    if len(hits) != 1:
        raise SoakError("current marker user missing from history")
    j = hits[0] + 1
    if j >= len(messages):
        raise SoakError("assistant reply missing from history")
    nxt = messages[j]
    if not isinstance(nxt, dict) or nxt.get("role") != "assistant" or not str(nxt.get("text") or "").strip():
        raise SoakError("assistant reply empty in history")


def validate_turn(turn_result, calls_before: int, calls_after: int) -> None:
    if not isinstance(turn_result, dict) or turn_result.get("ok") is not True:
        raise SoakError("turn failed")
    if not isinstance(turn_result.get("sid"), str) or not turn_result["sid"]:
        raise SoakError("turn missing session")
    if not _int(calls_before) or not _int(calls_after) or calls_after <= calls_before:
        raise SoakError("mock model not called")


def validate_end_state(db_path, *, sid: str, run_id: str, planned_rounds: int) -> dict:
    """独立只读 sqlite(mode=ro) 连接核对本轮用户标记与压缩落库；只返回计数，不向结果带出正文或摘要。"""
    if not _int(planned_rounds) or planned_rounds < 1:
        raise SoakError("bad planned rounds")
    if not isinstance(run_id, str) or not run_id:
        raise SoakError("missing run id")
    if not isinstance(sid, str) or not sid:
        raise SoakError("missing session id")
    try:
        conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    except sqlite3.Error as e:
        raise SoakError("end state db open failed") from e
    try:
        try:
            rows = conn.execute(
                "SELECT substr(content,1,80) FROM messages WHERE session_id=? AND role='user' ORDER BY created_at, rowid",
                (sid,)).fetchall()
            compactions = conn.execute(
                "SELECT COUNT(*) FROM compactions WHERE session_id=? AND replaced>0 "
                "AND trim(COALESCE(summary_text,''))!=''", (sid,)).fetchone()[0]
            failures = conn.execute(
                "SELECT COUNT(*) FROM events WHERE type='delta.compaction_done' "
                "AND json_extract(payload,'$.session_id')=? "
                "AND (json_extract(payload,'$.failed')=1 OR json_extract(payload,'$.error')=1)",
                (sid,)).fetchone()[0]
        except sqlite3.Error as e:
            raise SoakError("end state query failed") from e
    finally:
        conn.close()
    prefix = f"SOAK-{run_id}-"
    expected = [f"{prefix}{i:04d}" for i in range(1, planned_rounds + 1)]
    found = []
    for (content,) in rows:
        text = str(content or "")
        if text.startswith(prefix):
            found.append(text.split("\n", 1)[0].strip())
    if len(found) != len(expected) or len(set(found)) != len(expected) or set(found) != set(expected):
        raise SoakError(f"user marker missing or duplicated expected={len(expected)} found={len(found)} unique={len(set(found))}")
    if found != expected:
        raise SoakError("user marker order mismatch")
    if failures:
        raise SoakError(f"compaction failures {failures}")
    if planned_rounds >= MIN_COMPACTION_ROUNDS and compactions < 1:
        raise SoakError("compaction not observed")
    return {"marker_messages": len(found), "compactions": int(compactions), "compaction_failures": int(failures)}


def validate_samples(samples, *, seconds: float, interval: float, expect_sha: str | None = None,
                     expect_pid: int | None = None, expect_started_at: int | None = None,
                     expect_health_sha: str | None = None) -> dict:
    """校验整段采样的完整性/时长/节奏/业务回执/身份与版本稳定；未传 expect_sha 明确为 unpinned。"""
    if not _positive(seconds) or not _positive(interval):
        raise SoakError("seconds and interval must be positive")
    expect = normalize_expect_sha(expect_sha)
    if not isinstance(samples, list) or not samples:
        raise SoakError("samples missing")
    rounds = expected_round_count(seconds, interval)
    if len(samples) != rounds + 1:
        raise SoakError(f"sample count {len(samples)} != expected {rounds + 1}")
    tol = timing_tolerance(interval)
    base_pid, base_started, base_sha = expect_pid, expect_started_at, expect_health_sha
    prev_seq = prev_mock = None
    prev_progress = prev_elapsed = -1.0
    for i, s in enumerate(samples):
        if not isinstance(s, dict):
            raise SoakError("sample not object")
        is_end = i == len(samples) - 1
        if s.get("kind") != ("end" if is_end else "round"):
            raise SoakError("sample kind mismatch")
        elapsed = s.get("elapsed_s")
        if not _num(elapsed) or elapsed < 0:
            raise SoakError("bad elapsed_s")
        if i and elapsed - prev_elapsed > interval + tol:
            raise SoakError("health sample interval too long")
        if elapsed < prev_elapsed:
            raise SoakError("elapsed_s regressed")
        prev_elapsed = elapsed
        progress = s.get("progress")
        if not _num(progress) or not (0 <= progress <= 1):
            raise SoakError("bad progress")
        if progress < prev_progress:
            raise SoakError("progress regressed")
        prev_progress = progress
        if not is_end:
            if s.get("round") != i + 1:
                raise SoakError("round number gap")
            tick = s.get("tick_s")
            if not _num(tick) or tick < 0 or abs(tick - i * interval) > tol:
                raise SoakError(f"interval too long or tick off schedule at round {i + 1}")
            for key in ("turn_ok", "history_ok", "assistant_nonempty", "model_called"):
                if s.get(key) is not True:
                    raise SoakError(f"round {i + 1} {key} failed")
            lat = s.get("latency_ms")
            if not _num(lat) or lat < 0:
                raise SoakError("bad latency_ms")
            calls = s.get("mock_calls")
            if not _int(calls) or calls < 0:
                raise SoakError("bad mock_calls")
            if prev_mock is None and calls <= 0:
                raise SoakError("mock model not called")
            if prev_mock is not None and calls <= prev_mock:
                raise SoakError("mock calls did not grow")
            prev_mock = calls
        else:
            if elapsed < seconds - 1e-9:
                raise SoakError("incomplete duration")
            if elapsed > seconds + tol:
                raise SoakError("end sample delayed")
            if progress < 1.0 - 1e-9:
                raise SoakError("end progress incomplete")
            calls = s.get("mock_calls")
            if not _int(calls) or calls < 0 or (prev_mock is not None and calls < prev_mock):
                raise SoakError("bad end mock_calls")
        pid = s.get("pid")
        if not _int(pid) or pid <= 0:
            raise SoakError("bad pid")
        if base_pid is None:
            base_pid = pid
        elif pid != base_pid:
            raise SoakError("pid changed")
        if s.get("proc_poll") is not None:
            raise SoakError("core process exited")
        rss = s.get("rss_kib")
        if not _int(rss) or rss <= 0:
            raise SoakError("bad rss_kib")
        if not _positive(s.get("db_bytes")):
            raise SoakError("bad db_bytes")
        wal = s.get("db_wal_bytes")
        if not _int(wal) or wal < 0:
            raise SoakError("bad db_wal_bytes")
        health = s.get("health")
        if not isinstance(health, dict) or health.get("ok") is not True:
            raise SoakError("health not ok")
        hsha = health.get("sha")
        if not isinstance(hsha, str) or not hsha:
            raise SoakError("health sha missing")
        if base_sha is None:
            base_sha = hsha
        elif hsha != base_sha:
            raise SoakError("health sha changed")
        if expect is not None and hsha != expect[:8]:
            raise SoakError("health sha mismatch")
        started = health.get("started_at")
        if not _int(started) or started <= 0:
            raise SoakError("bad started_at")
        if base_started is None:
            base_started = started
        elif started != base_started:
            raise SoakError("started_at changed")
        seq = health.get("seq")
        if not _int(seq) or seq < 0:
            raise SoakError("bad health seq")
        if prev_seq is not None and seq < prev_seq:
            raise SoakError("health seq regressed")
        prev_seq = seq
    return {
        "pin_mode": "sha" if expect else "unpinned",
        "pinned": bool(expect),
        "frozen": bool(expect),
        "rounds": rounds,
        "samples": len(samples),
        "duration_s": prev_elapsed,
        "health_sha": base_sha,
        "pid": base_pid,
        "started_at": base_started,
    }


def check_config(core, mock_port: int) -> None:
    cfg_path = core.dir / "config.toml"
    upd_path = core.dir / "design" / "policies" / "update.toml"
    try:
        cfg = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
        upd = tomllib.loads(upd_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise SoakError("config or update policy unreadable") from e
    sources = cfg.get("sources") or {}
    for key in ("default_read", "default_sync", "media_text_default"):
        if sources.get(key) is not False:
            raise SoakError(f"[sources] {key} must be false")
    for key in ("lan_auto", "relay_auto"):
        if (cfg.get("gateway") or {}).get(key) is not False:
            raise SoakError(f"[gateway] {key} must be false")
    if (cfg.get("engines") or {}).get("autosetup") is not False:
        raise SoakError("[engines] autosetup must be false")
    models = cfg.get("models") or {}
    if models.get("chat") != "mock-model" or models.get("fallback") != []:
        raise SoakError("models must use only mock-model")
    providers = cfg.get("providers")
    want_url = f"http://127.0.0.1:{mock_port}/v1"
    if (not isinstance(providers, list) or len(providers) != 1 or not isinstance(providers[0], dict)
            or providers[0].get("name") != "mock" or providers[0].get("base_url") != want_url
            or providers[0].get("token_file") != "" or providers[0].get("models") != ["*"]):
        raise SoakError("providers must be only 127.0.0.1 MockLLM")
    if upd.get("enabled") is not False:
        raise SoakError("update.toml enabled must be false")


def make_child_env(home: Path) -> dict:
    # 只传启动所需的环境，不让模型凭据、代理、其他应用的数据根或 git 覆盖项串进来。
    return temp_core.env_for(home, base={"PATH": os.environ.get("PATH", os.defpath)},
                             HOME=str(home), PYTHONDONTWRITEBYTECODE="1",
                             PYTHONPATH=os.pathsep.join([str(ROOT / "src"), str(ROOT.parent / "diary" / "src")]))


def _git(args: list[str]) -> str:
    if not (ROOT.parent / ".git").exists():
        raise SoakError("git metadata unavailable for --expect-sha")
    try:
        return subprocess.check_output(["git", "-C", str(ROOT.parent), *args], encoding="utf-8", timeout=15,
                                       env={"PATH": os.environ.get("PATH", os.defpath), "GIT_OPTIONAL_LOCKS": "0"}).strip()
    except subprocess.CalledProcessError as e:
        raise SoakError(f"git {' '.join(args)} failed (exit {e.returncode})") from e
    except OSError as e:
        raise SoakError(f"git {' '.join(args)} failed ({type(e).__name__})") from e


def verify_git_pin(expect_sha: str) -> str:
    head = _git(["rev-parse", "HEAD"]).lower()
    if not head:
        raise SoakError("git metadata unavailable for --expect-sha")
    if head != expect_sha:
        raise SoakError("git HEAD does not match --expect-sha")
    if _git(["status", "--porcelain", "--untracked-files=normal", "--", "core", "diary", "VERSION"]):
        raise SoakError("git source tree is not clean")
    return head


def extract_health(payload) -> dict:
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        raise SoakError("health not ok")
    cv = payload.get("core_version")
    sha = cv.get("sha") if isinstance(cv, dict) else None
    started_at, seq = payload.get("started_at"), payload.get("seq")
    if not isinstance(sha, str) or not sha:
        raise SoakError("health sha missing")
    if not _int(started_at) or started_at <= 0:
        raise SoakError("health started_at missing")
    if not _int(seq) or seq < 0:
        raise SoakError("health seq missing")
    return {"ok": True, "sha": sha, "started_at": started_at, "seq": seq}


async def fetch_health(session: aiohttp.ClientSession, port: int) -> dict:
    url = f"http://127.0.0.1:{port}/v1/health"
    try:
        async with session.get(url, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=5)) as r:
            if r.status != 200:
                raise SoakError(f"health HTTP {r.status}")
            data = await r.json(content_type=None)
    except SoakError:
        raise
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
        raise SoakError(f"health error {type(e).__name__}") from e
    return extract_health(data)


async def wait_ready(proc: subprocess.Popen, session: aiohttp.ClientSession, port: int, timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    last = "not ready"
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise SoakError(f"core exited during startup rc={proc.poll()}")
        try:
            return await fetch_health(session, port)
        except SoakError as e:
            last = str(e)
        await asyncio.sleep(0.1)
    raise SoakError(f"core startup timeout: {last}")


def _valid_rss_kib(val: int, message: str = "rss invalid") -> int:
    if val <= 0:
        raise SoakError(message)
    return val


def _windows_tasklist_rss_kib(pid: int) -> int:
    try:
        r = subprocess.run(["tasklist", "/FI", f"PID eq {int(pid)}", "/FO", "CSV", "/NH"], capture_output=True,
                           encoding="utf-8", errors="replace", timeout=5)
    except (OSError, subprocess.SubprocessError) as e:
        raise SoakError("tasklist rss failed") from e
    if r.returncode != 0:
        raise SoakError("tasklist rss failed")
    for line in r.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        cols: list[str] = []
        if line.startswith('"'):
            try:
                cols = next(csv.reader([line]))
            except (csv.Error, StopIteration):
                cols = []
        if len(cols) < 2:
            parts = line.split()
            if len(parts) >= 5:
                cols = [parts[0], parts[1], parts[2], parts[3], " ".join(parts[4:])]
            else:
                cols = parts
        if len(cols) < 5 or not cols[1].strip().isdigit() or int(cols[1].strip()) != int(pid):
            continue
        digits = re.sub(r"[^\d]", "", cols[-1])
        if digits:
            return _valid_rss_kib(int(digits))
    raise SoakError("tasklist rss parse failed")


def _windows_wmi_rss_kib(pid: int) -> int:
    cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
           f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').WorkingSetSize"]
    try:
        r = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError) as e:
        raise SoakError("wmi rss failed") from e
    if r.returncode != 0:
        raise SoakError("wmi rss failed")
    m = re.search(r"\d+", r.stdout or "")
    if not m:
        raise SoakError("wmi rss parse failed")
    return _valid_rss_kib(int(m.group()) // 1024)


def _windows_rss_kib(pid: int) -> int:
    try:
        return _windows_tasklist_rss_kib(pid)
    except SoakError:
        return _windows_wmi_rss_kib(pid)


def _proc_rss_kib(pid: int) -> int:
    try:
        text = Path(f"/proc/{int(pid)}/status").read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        raise SoakError("ps unavailable and /proc rss unreadable") from e
    m = re.search(r"^VmRSS:\s+(\d+)\s+kB", text, re.M)
    if not m:
        raise SoakError("rss parse failed")
    return _valid_rss_kib(int(m.group(1)))


def ps_rss_kib(pid: int) -> int:
    if sys.platform == "win32":
        return _windows_rss_kib(pid)
    try:
        r = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, encoding="utf-8", timeout=5)
    except (PermissionError, FileNotFoundError):
        return _proc_rss_kib(pid)
    except (OSError, subprocess.SubprocessError) as e:
        raise SoakError("ps failed") from e
    if r.returncode != 0:
        raise SoakError("ps failed")
    try:
        val = int(r.stdout.strip().split()[0])
    except (ValueError, IndexError) as e:
        raise SoakError("ps rss parse failed") from e
    return _valid_rss_kib(val, "ps rss invalid")


def db_wal_bytes(core) -> int:
    try:
        return (core.dir / "pam.db-wal").stat().st_size
    except FileNotFoundError:
        return 0
    except OSError as e:
        raise SoakError("wal stat failed") from e


async def sleep_until(target: float) -> None:
    while True:
        remain = target - time.monotonic()
        if remain <= 0:
            return
        await asyncio.sleep(min(remain, 1.0))


async def stop_core(proc: subprocess.Popen, timeout: float = 30.0) -> int | None:
    if proc.poll() is None:
        try:
            proc.terminate()
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and proc.poll() is None:
            await asyncio.sleep(0.1)
        if proc.poll() is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and proc.poll() is None:
                await asyncio.sleep(0.1)
    if proc.poll() is None:
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
    return proc.poll()


def turn_text(marker: str) -> str:
    return f"{marker}\n" + ("合成压测文本" * 400)  # 2400 字，>= 每轮 2000 字


async def verify_history_async(cl, sid: str, marker: str, timeout: float = 30.0) -> None:
    last = None
    for attempt in range(5):
        r = await cl.req("chat.history", {"session_id": sid, "limit": 6}, timeout)
        if not r.get("ok"):
            raise SoakError("chat.history rpc failed")
        res = r.get("result")
        msgs = res.get("messages") if isinstance(res, dict) else None
        try:
            validate_history(msgs, marker)
            return
        except SoakError as e:
            last = e
            if attempt < 4:
                await asyncio.sleep(0.2)
    raise last or SoakError("history verification failed")


def write_jsonl(fh, obj: dict) -> None:
    fh.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
    fh.flush()


def write_summary(out_dir: Path, summary: dict) -> None:
    tmp = out_dir / "summary.json.tmp"
    tmp.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(out_dir / "summary.json")


async def execute(args, samples_fh, summary: dict, failures: list[str]) -> None:
    expect_sha = args.expect_sha
    mock = core = proc = log_fh = client = health = None
    try:
        if not expect_sha and (ROOT.parent / ".git").exists():  # 未固定版本时允许 git archive
            summary["head_sha"] = _git(["rev-parse", "HEAD"]) or None
        if expect_sha:
            summary["head_sha"] = verify_git_pin(expect_sha)
            summary["git_clean"] = True
        mock = await MockLLM(port=0, ttft_ms=20, token_ms=1, tokens=12).start()
        core = load_test.Core(mock.port, context_policy=load_test.COMPACTION_POLICY)
        check_config(core, mock.port)
        temp_core.check(core.dir)
        health = aiohttp.ClientSession(trust_env=False)
        cmd = [sys.executable, "-m", "pam.cli", "--data-dir", str(core.dir), "serve",
               "--host", "127.0.0.1", "--port", str(core.port), "--no-scheduler"]
        log_fh = open(core.dir / "core.log", "w", encoding="utf-8")
        proc = core.proc = subprocess.Popen(cmd, cwd=ROOT, stdout=log_fh, stderr=subprocess.STDOUT, env=make_child_env(core.dir))
        temp_core.register_proc(core.home, proc.pid)
        summary["pid"] = proc.pid
        initial = await wait_ready(proc, health, core.port)
        if expect_sha and initial["sha"] != expect_sha[:8]:
            raise SoakError("health sha does not match --expect-sha")
        summary["health_sha"] = initial["sha"]
        summary["started_at"] = initial["started_at"]
        client = load_test.Client(core, "soak")
        if (await client.connect()).get("type") != "hello_ok":
            raise SoakError("websocket handshake failed")
        sid = None
        run_id = summary["run_id"] = uuid.uuid4().hex[:10]
        t0 = time.monotonic()
        wall_start = summary["started_unix_s"] = time.time()
        renew_at = t0 + RENEW_SECONDS
        summary["renewals"] = 0
        tol = timing_tolerance(args.interval)
        planned = expected_round_count(args.seconds, args.interval)
        summary["planned_rounds"] = planned
        turn_timeout = max(30.0, min(180.0, args.interval * 5.0))
        samples = []
        for i in range(planned + 1):
            end = i == planned
            due = t0 + (args.seconds if end else i * args.interval)
            await sleep_until(due)
            started = time.monotonic()
            if started - due > tol or abs((time.time() - wall_start) - (started - t0)) > tol:
                raise SoakError(f"tick {i} late or wall-clock gap detected")
            rec = {"kind": "end" if end else "round", "round": None if end else i + 1,
                   "tick_s": round(started - t0, 6), "latency_ms": None}
            # 在每个固定采样点先检查健康，避免把上一轮模型延迟误记为本轮掉线。
            health_start = time.monotonic()
            h = await fetch_health(health, core.port)
            elapsed = time.monotonic() - t0
            if h["sha"] != initial["sha"] or h["started_at"] != initial["started_at"]:
                raise SoakError("Core version or started_at changed")
            if proc.poll() is not None:
                raise SoakError(f"core exited rc={proc.returncode}")
            rec.update(elapsed_s=round(elapsed, 6), unix_s=time.time(), progress=round(min(1.0, elapsed / args.seconds), 6),
                       health_ms=round(1000 * (time.monotonic() - health_start), 3), health=h,
                       pid=proc.pid, proc_poll=proc.returncode, rss_kib=ps_rss_kib(proc.pid),
                       db_bytes=(core.dir / "pam.db").stat().st_size, db_wal_bytes=db_wal_bytes(core))
            if not end:
                if started >= renew_at:
                    await core.token(client.node_id)
                    renew_at = started + RENEW_SECONDS
                    summary["renewals"] += 1
                marker = f"SOAK-{run_id}-{i + 1:04d}"
                calls0 = mock.calls
                async with asyncio.timeout(turn_timeout):
                    result = await load_test.turn(client, turn_text(marker), sid=sid, side=sid is None, timeout=turn_timeout)
                    validate_turn(result, calls0, mock.calls)
                    if sid is not None and sid != result["sid"]:
                        raise SoakError("session changed")
                    sid = result["sid"]
                    await verify_history_async(client, sid, marker)
                client.drop()
                rec.update(latency_ms=round(result["total_ms"], 3), ttft_ms=result["ttft_ms"], turn_ok=True, history_ok=True,
                           assistant_nonempty=True, model_called=True, input_chars=len(turn_text(marker)))
            rec["mock_calls"] = mock.calls
            if expect_sha:
                verify_git_pin(expect_sha)
            samples.append(rec)
            write_jsonl(samples_fh, rec)
            summary.update(samples=len(samples), duration_s=rec["elapsed_s"], mock_calls=mock.calls,
                           completed_rounds=min(i + 1, planned))
        validate_samples(samples, seconds=args.seconds, interval=args.interval, expect_sha=expect_sha,
                         expect_pid=proc.pid, expect_started_at=initial["started_at"], expect_health_sha=initial["sha"])
        latencies = [r["latency_ms"] for r in samples[:-1]]
        ttfts = [r["ttft_ms"] for r in samples[:-1] if r["ttft_ms"] is not None]
        summary.update(turn_p95_ms=load_test.pct(latencies, 95), turn_max_ms=round(max(latencies), 1),
                       ttft_samples=len(ttfts), ttft_p95_ms=load_test.pct(ttfts, 95),
                       health_p95_ms=load_test.pct([r["health_ms"] for r in samples], 95),
                       rss_peak_kib=max(r["rss_kib"] for r in samples),
                       rss_delta_kib=samples[-1]["rss_kib"] - samples[0]["rss_kib"],
                       db_bytes=samples[-1]["db_bytes"], wal_peak_bytes=max(r["db_wal_bytes"] for r in samples))
        end_state = validate_end_state(core.dir / "pam.db", sid=sid, run_id=run_id, planned_rounds=planned)
        summary.update(end_state)
    except SoakError as e:
        failures.append(str(e))
    except Exception as e:  # noqa: BLE001  不把外部返回/异常正文写进结果
        failures.append(type(e).__name__)
    finally:
        if client is not None:
            try:
                await client.close()
            except Exception:  # noqa: BLE001
                failures.append("client close failed")
        if health is not None:
            try:
                await health.close()
            except Exception:  # noqa: BLE001
                failures.append("health session close failed")
        if proc is not None:
            # 自己还没发停止信号就退出（哪怕 rc=0）也算异常换进程
            if proc.poll() is not None:
                failures.append(f"core exited before stop rc={proc.poll()}")
            try:
                rc = await stop_core(proc)
            except Exception as e:  # noqa: BLE001
                rc = None
                failures.append(f"core stop failed {type(e).__name__}")
            summary["core_exit_code"] = rc
            if rc != 0:
                failures.append(f"core exit code {rc}")
        if log_fh is not None:
            try:
                log_fh.close()
            except Exception:  # noqa: BLE001
                pass
        if core is not None:
            try:
                kept = os.environ.pop("PE_KEEP", None)
                try:
                    temp_core.cleanup(core.home, keep=False)
                finally:
                    if kept is not None:
                        os.environ["PE_KEEP"] = kept
            except Exception as e:  # noqa: BLE001
                failures.append(f"cleanup failed {type(e).__name__}")
        if mock is not None:
            try:
                await mock.stop()
            except Exception:  # noqa: BLE001
                failures.append("mock stop failed")


def _positive_arg(value: str) -> float:
    try:
        v = float(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError("必须是正数") from e
    if not math.isfinite(v) or v <= 0:
        raise argparse.ArgumentTypeError("必须是正数")
    return v


def _sha_arg(value: str) -> str:
    try:
        return normalize_expect_sha(value) or ""
    except SoakError as e:
        raise argparse.ArgumentTypeError(str(e)) from e


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Familiar Core 稳定性长跑（假地址、假模型、单 Client）")
    ap.add_argument("--seconds", type=_positive_arg, default=12.0, help="总时长秒数（支持 18000/86400，须为正；默认 12）")
    ap.add_argument("--interval", type=_positive_arg, default=2.0, help="每轮间隔秒数（须为正；默认 2）")
    ap.add_argument("--out", required=True, help="全新的独占输出目录")
    ap.add_argument("--expect-sha", type=_sha_arg, default=None, help="固定完整 40 位 git HEAD；不传为 unpinned")
    return ap.parse_args(argv)


async def amain(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    out_dir = Path(args.out).expanduser()
    try:
        out_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        print(f"错误：输出目录必须全新：{out_dir}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"错误：无法创建输出目录 {type(e).__name__}", file=sys.stderr)
        return 2
    summary = {
        "status": "failed", "pin_mode": "sha" if args.expect_sha else "unpinned",
        "pinned": bool(args.expect_sha), "frozen": False, "expected_sha": args.expect_sha,
        "seconds": args.seconds, "interval": args.interval, "health_sha": None,
        "planned_rounds": expected_round_count(args.seconds, args.interval),
        "completed_rounds": 0, "samples": 0, "duration_s": None,
        "pid": None, "started_at": None, "mock_calls": None,
    }
    failures: list[str] = []
    try:
        samples_fh = (out_dir / "samples.jsonl").open("w", encoding="utf-8")
    except OSError as e:
        print(f"错误：无法写 samples.jsonl {type(e).__name__}", file=sys.stderr)
        return 2
    try:
        await execute(args, samples_fh, summary, failures)
    finally:
        samples_fh.close()
    summary["status"] = "ok" if not failures else "failed"
    summary["frozen"] = bool(args.expect_sha) and summary["status"] == "ok"
    summary["failures"] = failures
    write_summary(out_dir, summary)
    if failures:
        print(f"soak failed pin_mode={summary['pin_mode']}: " + "；".join(failures), file=sys.stderr)
        return 1
    print(f"soak ok pin_mode={summary['pin_mode']} rounds={summary['completed_rounds']} "
          f"samples={summary['samples']} duration_s={summary['duration_s']} out={out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(amain()))
