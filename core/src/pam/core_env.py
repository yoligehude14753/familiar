"""本机核（Mac / Windows「在这台电脑上运行」）的 Python 依赖环境：按 uv.lock 装进 <runtime>/envs/<锁的哈希>，装好才切过去。
docs/design/deps-mirror.md。只用标准库、不 import pam：由启动脚本（macos/scripts/run_core.sh、windows/src/local-core.ts）直接按文件路径跑。

  python core_env.py ensure --uv UV --project <Core>/core --runtime <数据目录>/runtime [--wheels <Core>/wheels] [--policy-override F]
      stdout 只打一行：这次用哪个 python 起 Core。依次试：安装包带的 wheel（有才用，不联网）→ policy deps.toml 的索引（PyPI / 清华 / 阿里云），
      索引按实测速度排：各取一次同一个小文件的前 speed_probe_bytes 字节，快的先用，取不到的跳过；装的过程中 slow_window_s 秒里
      uv 缓存涨不到 slow_min_kbps 就停下换下一个源（已下好的包在 uv 缓存里，不重下），最后一个源不因为慢被停。
      都装不上：用上一版装好的环境（<runtime>/envs 里最新的 .ready）起，
      <runtime>/deps-status.json 记 ok=false、缺哪些包和重装的命令行，Core 读它在端上提示一句、联网后后台补装；连上一版也没有才失败（退出码 3）。
  python core_env.py bundle --project <repo>/core --out <Core>/wheels --platform <pip 平台标签>
      打包的构建选项（默认关，发版不带）：把这一版的依赖 wheel 下进包里（按锁文件的哈希校验），之后升级先用它装，不联网。
  python core_env.py seed-pack --python <cpython 目录> --venv <预装好的 venv> --lock <uv.lock> --out <runtime-seed.tar.gz>
      打包机上跑一次（要 3.12 的 Python 与装齐了的 venv）：把解释器整棵树与 site-packages 打成一个种子文件。
  python core_env.py ensure … --seed <runtime-seed.tar.gz>
      再给一个离线种子：解开成这一版环境就用（0 网络）；没有种子、种子不是这一版 uv.lock / 不是这台机器的、
      解开起不来，照旧按索引用 deps-mirror 增量补装，端的感受不变。
  python core_env.py ensure … --seed-dir <已解压的种子目录>
      单遍落位（P2：187s 三遍解压 → 一次解压）：壳（windows/src/local-core.ts）用系统 tar 把整个种子一次解到
      <runtime>/envs/<哈希>.stage，再拿 <stage>/<python_rel> 跑这一条。这里**不再碰 tar**：把 python/ 与
      packages/ 放进这一版环境，POSIX 建符号链接，Windows 用包里的 uv 在最终路径建真 venv。
      import pam 自检过了才写 .ready。与 --seed 的区别只有一个：解压那一步已经在壳里做完了。

依赖只装第三方包（uv export --no-emit-project --no-emit-local）；pam 与 agent-diary 由启动脚本的 PYTHONPATH 指到包内源码，
不在这台机器上构建，所以也不需要从索引下构建后端。
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import ast
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import tomllib
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterator

POLICY = Path(__file__).resolve().parent / "prompts" / "policies" / "deps.toml"
DEFAULTS: dict[str, Any] = {
    "indexes": [{"name": "PyPI", "simple": "https://pypi.org/simple", "files": "https://files.pythonhosted.org/packages"}],
    "python_mirrors": [""],
    "probe_timeout_s": 5,
    "speed_probe": "",
    "speed_probe_bytes": 262144,
    "slow_window_s": 60,
    "slow_min_kbps": 30,
    "http_timeout_s": 60,
    "keep_envs": 2,
}
READY = ".ready"
STATUS = "deps-status.json"
# 离线种子（seed-pack / ensure --seed）：tar.gz 里三样——manifest.json、python/（解释器整棵树）、packages/（venv 的 site-packages）。
SEED_MANIFEST = "manifest.json"
SEED_PYTHON = "python"
SEED_PACKAGES = "packages"
SEED_SOURCE = "离线种子"
# pam 的源码根（本文件在 <Core>/core/src/pam/ 下）：解开种子后的自检要 import pam，和启动脚本的 PYTHONPATH 一样，
# 环境里不装 pam 本身（它是 PYTHONPATH 指过去的）。
PAM_SRC = Path(__file__).resolve().parents[1]

# 测试换成假的：probe(url, 字节数, timeout) -> (字节/秒, 失败原因；空串 = 通)；run(argv, env) -> (退出码, 输出尾巴)；
# sync(argv, env, guard) -> (退出码, 输出尾巴, 是否因为太慢被停)，guard = (看哪些目录涨没涨, 窗口秒数, 窗口里至少涨多少字节) 或 None
Probe = Callable[[str, int, float], tuple[float, str]]
Run = Callable[[list[str], dict[str, str]], tuple[int, str]]
Guard = tuple[list[Path], float, int]
Sync = Callable[[list[str], dict[str, str], "Guard | None"], tuple[int, str, bool]]


def load_policy(override: Path | None = None) -> dict[str, Any]:
    p = dict(DEFAULTS)
    for f in (POLICY, override):
        if f and f.is_file():
            try:
                p.update(tomllib.loads(f.read_text(encoding="utf-8")))
            except (OSError, tomllib.TOMLDecodeError) as e:
                print(f"读不了 {f}：{e}，用默认值", file=sys.stderr)
    return p


def _lock_digest(lock: Path) -> str:
    return hashlib.sha256(lock.read_bytes()).hexdigest()[:12]


def lock_hash(project: Path) -> str:
    return _lock_digest(project / "uv.lock")


# 平台在 import 时定死一次：单测要在 POSIX 上把 Windows 那一支也跑一遍（monkeypatch core_env._IS_WIN），
# 各处判断都走这个常量，别一半 os.name 一半常量（不然测出来的布局和真机不是一套）。
_IS_WIN = os.name == "nt"


def env_python(env: Path) -> Path:
    return env / ("Scripts/python.exe" if _IS_WIN else "bin/python")


def _probe(url: str, nbytes: int, timeout: float) -> tuple[float, str]:
    """取 url 的前 nbytes 字节（Range），timeout 秒为止；返回实测速度。一个字节都没取到算不通。"""
    t0, got = time.monotonic(), 0
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "familiar-core-env", "Range": f"bytes=0-{max(0, nbytes - 1)}"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            while got < nbytes and time.monotonic() - t0 < timeout:
                chunk = r.read(min(65536, nbytes - got))
                if not chunk:
                    break
                got += len(chunk)
    except Exception as e:  # noqa: BLE001 —— 任何失败都只是「这个源不通 / 中途断了」
        if not got:
            return 0.0, str(getattr(e, "reason", e))[:120]
    if not got:
        return 0.0, "没有返回数据"
    return got / max(time.monotonic() - t0, 1e-3), ""


def probe_url(ix: dict[str, Any], policy: dict[str, Any]) -> str:
    """测速取的文件：files + speed_probe（各镜像同一路径）；policy 没写 speed_probe 时退回取索引页 simple/pip/。"""
    rel = str(policy.get("speed_probe") or "").lstrip("/")
    if rel and ix.get("files"):
        return str(ix["files"]).rstrip("/") + "/" + rel
    return str(ix.get("simple") or "").rstrip("/") + "/pip/"


def rank(policy: dict[str, Any], probe: Probe, tried: list[str], log: Callable[[str], None]) -> list[dict[str, Any]]:
    """policy 的索引各测一次速（同时测，最多 probe_timeout_s 秒），按速度从快到慢返回；不通的记进 tried、不返回。一样快按 policy 顺序。"""
    ixs = [ix for ix in policy.get("indexes") or [] if ix.get("simple")]
    nbytes, timeout = int(policy.get("speed_probe_bytes", 262144)), float(policy.get("probe_timeout_s", 5))
    res: list[tuple[float, str]] = [(0.0, "没测")] * len(ixs)

    def one(i: int) -> None:
        res[i] = probe(probe_url(ixs[i], policy), nbytes, timeout)

    ts = [threading.Thread(target=one, args=(i,), daemon=True) for i in range(len(ixs))]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout + 5)
    ok = []
    for i, ix in enumerate(ixs):
        name = str(ix.get("name") or ix["simple"])
        speed, why = res[i]
        if why:
            tried.append(f"连不上{name}（{why}）")
            log(tried[-1])
        else:
            ok.append((-speed, i, ix))
            log(f"{name} 测速 {speed / 1024:.0f} KB/s")
    return [ix for _, _, ix in sorted(ok, key=lambda x: (x[0], x[1]))]


def cache_bytes(d: Path) -> int:
    total = 0
    for root, _, files in os.walk(d):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def _sync(argv: list[str], env: dict[str, str], guard: Guard | None) -> tuple[int, str, bool]:
    """跑 uv pip sync；给了 guard 时每个窗口看一次 uv 缓存加新环境一共涨了多少（下载中的包也落在缓存的临时目录里，
    最后往环境里装的那一段看环境目录），涨不够就停掉它。"""
    try:
        p = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    except OSError as e:
        return 127, str(e), False
    buf: list[str] = []
    reader = threading.Thread(target=lambda: buf.append(p.stdout.read() if p.stdout else ""), daemon=True)
    reader.start()
    slow = False
    if guard:
        dirs, window, need = guard
        size = lambda: sum(cache_bytes(d) for d in dirs)  # noqa: E731
        base = size()
        while True:
            try:
                p.wait(timeout=window)
                break
            except subprocess.TimeoutExpired:
                now = size()
                if now - base < need:
                    slow = True
                    p.kill()
                    p.wait()
                    break
                base = now
    p.wait()
    reader.join(5)
    return p.returncode, "".join(buf)[-2000:], slow


def uv_cache(uv: str, env: dict[str, str], run: Run) -> Path | None:
    if env.get("UV_CACHE_DIR"):
        return Path(env["UV_CACHE_DIR"])
    rc, out = run([uv, "cache", "dir"], env)
    lines = out.strip().splitlines()
    return Path(lines[-1].strip()) if rc == 0 and lines else None


def _run(argv: list[str], env: dict[str, str]) -> tuple[int, str]:
    try:
        r = subprocess.run(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    except OSError as e:
        return 127, str(e)
    return r.returncode, r.stdout[-2000:]


@contextlib.contextmanager
def file_lock(path: Path) -> Iterator[None]:
    """同一台机器上两个启动（launchd 重启 + App 里点安装）不同时往一个目录装。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as f:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            while True:
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    time.sleep(1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def ready_envs(runtime: Path, exclude: str = "") -> list[Path]:
    """装好过的环境，新的在前：envs/*/.ready。"""
    found: list[tuple[float, Path]] = []
    envs = runtime / "envs"
    if envs.is_dir():
        for d in envs.iterdir():
            if d.name != exclude and (d / READY).is_file() and env_python(d).exists():
                found.append(((d / READY).stat().st_mtime, d))
    return [d for _, d in sorted(found, key=lambda x: -x[0])]


def _marker_true(marker: str) -> bool:
    """requirements 行尾的环境标记，按这台机器粗算（只用来列「缺哪些包」，算不出就当要装）。"""
    ns = {"sys_platform": sys.platform, "platform_system": {"win32": "Windows", "darwin": "Darwin"}.get(sys.platform, "Linux"),
          "platform_python_implementation": "CPython", "implementation_name": "cpython", "os_name": os.name,
          "python_version": "%d.%d" % sys.version_info[:2], "python_full_version": "%d.%d.%d" % sys.version_info[:3],
          "platform_machine": os.uname().machine if hasattr(os, "uname") else "AMD64", "extra": ""}
    try:
        return bool(_eval_marker(ast.parse(marker.strip(), mode="eval").body, ns))
    except Exception:  # noqa: BLE001  语法不认识（含任何不在白名单里的写法）：当要装
        return True


def _eval_marker(n: ast.AST, ns: dict):
    """只认环境标记会用到的写法：and / or / not、比较（== != < <= > >= in not in）、字符串常量、命名空间里的名字；其余一律抛 ValueError，不执行任何代码。"""
    if isinstance(n, ast.Constant) and isinstance(n.value, str):
        return n.value
    if isinstance(n, ast.Name) and n.id in ns:
        return ns[n.id]
    if isinstance(n, ast.BoolOp):
        vals = (_eval_marker(v, ns) for v in n.values)
        return all(vals) if isinstance(n.op, ast.And) else any(vals)
    if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
        return not _eval_marker(n.operand, ns)
    if isinstance(n, ast.Compare):
        ops = {ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b, ast.Lt: lambda a, b: _ver(a) < _ver(b), ast.LtE: lambda a, b: _ver(a) <= _ver(b),
               ast.Gt: lambda a, b: _ver(a) > _ver(b), ast.GtE: lambda a, b: _ver(a) >= _ver(b), ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b}
        left = _eval_marker(n.left, ns)
        for op, right_n in zip(n.ops, n.comparators):
            right = _eval_marker(right_n, ns)
            if type(op) not in ops or not ops[type(op)](left, right):
                if type(op) not in ops:
                    raise ValueError("不认的比较")
                return False
            left = right
        return True
    raise ValueError(f"环境标记里不认的写法：{type(n).__name__}")


def _ver(v: str):
    """版本串按数字段比（3.9 < 3.12）；比不了的抛错，走「当要装」。"""
    return tuple(int(x) for x in str(v).split("."))


def wanted(req_text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in req_text.splitlines():
        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)\s*(?:;\s*([^\\]+))?", line)
        if m and (not m[3] or _marker_true(m[3].strip())):
            out[re.sub(r"[-_.]+", "-", m[1]).lower()] = m[2]
    return out


def installed(python: Path, run: Run) -> dict[str, str]:
    code = "import importlib.metadata as m, json; print(json.dumps({d.metadata['Name']: d.version for d in m.distributions()}))"
    rc, out = run([str(python), "-c", code], dict(os.environ))
    try:
        got = json.loads(out.strip().splitlines()[-1]) if rc == 0 else {}
    except (ValueError, IndexError):
        got = {}
    return {re.sub(r"[-_.]+", "-", str(k)).lower(): str(v) for k, v in got.items()}


def missing(req_text: str, python: Path, run: Run) -> list[str]:
    have = installed(python, run)
    return sorted(f"{n}=={v}" for n, v in wanted(req_text).items() if have.get(n) != v)


def write_status(runtime: Path, st: dict[str, Any]) -> None:
    tmp = runtime / (STATUS + ".tmp")
    tmp.write_text(json.dumps({**st, "at": int(time.time())}, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, runtime / STATUS)


def prune(runtime: Path, keep: int, current: Path) -> None:
    """留这一版和最近的上一版；装到一半没标 .ready 的目录也清掉。"""
    keepers = {current} | set(ready_envs(runtime, exclude=current.name)[: max(0, keep - 1)])
    envs = runtime / "envs"
    for d in envs.iterdir() if envs.is_dir() else ():
        if d.is_dir() and d not in keepers:
            if _IS_WIN and Path(sys.executable).resolve().is_relative_to(d.resolve()):
                continue  # 壳会在当前进程退出后清掉引导解释器所在的 .stage
            shutil.rmtree(d, ignore_errors=True)
        elif d.suffix == ".txt" and d.stem not in {k.name for k in keepers}:
            d.unlink(missing_ok=True)


def ensure(uv: str, project: Path, runtime: Path, wheels: Path | None, policy: dict[str, Any], *,
           probe: Probe = _probe, run: Run = _run, log: Callable[[str], None] = lambda s: print(s, file=sys.stderr),
           retry: list[str] | None = None, sync: Sync = _sync, seed: Path | None = None,
           seed_dir: Path | None = None) -> Path:
    """返回这次用的 python；没有能用的环境抛 RuntimeError（原因给人看）。
    seed：离线种子（seed-pack 打的 tar.gz），解开就用、不联网；用不上照旧按索引用 deps-mirror 装。
    seed_dir：已经解好的种子目录（壳用系统 tar 一次解出来的 .stage）：跳过二次解压，直接原地落位（P2）。
      两个都给时 seed_dir 优先——壳解好之后不会再传 --seed。
    retry：再跑一次这个 ensure 的命令行，用上一版环境起时记进 deps-status.json，Core 联网后照它在后台补装（deps_status.start）。"""
    runtime.mkdir(parents=True, exist_ok=True)
    h = lock_hash(project)
    target = runtime / "envs" / h
    tried: list[str] = []
    with file_lock(runtime / "envs" / ".lock"):
        if (target / READY).is_file() and env_python(target).exists():
            write_status(runtime, {"ok": True, "env": h, "wanted": h, "source": _old_source(runtime)})
            return env_python(target)
        env = dict(os.environ)
        env["UV_HTTP_TIMEOUT"] = str(policy.get("http_timeout_s", 60))
        env.pop("VIRTUAL_ENV", None)
        if seed_dir is not None or seed is not None:
            source = ""
            if seed_dir is not None and not Path(seed_dir).is_dir():
                tried.append(f"没有解好的种子目录（{seed_dir}）")
                log(tried[-1])
            elif seed is not None and seed_dir is None and not seed.is_file():
                tried.append(f"没有离线种子（{seed}）")
            else:
                source = _seed_install(target, seed, h, uv, env, run, tried, log, seed_dir=seed_dir)
            if source:
                (target / READY).write_text(source, encoding="utf-8")
                write_status(runtime, {"ok": True, "env": h, "wanted": h, "source": source})
                prune(runtime, int(policy.get("keep_envs", 2)), target)
                log(f"离线种子已解开（{source}）：{target}")
                return env_python(target)
        req_file = runtime / "envs" / f"{h}.txt"
        rc, out = run([uv, "export", "--project", str(project), "--frozen", "--no-dev", "--no-emit-project", "--no-emit-local",
                       "--format", "requirements-txt", "--no-header", "-q", "-o", str(req_file)], env)
        if rc != 0 or not req_file.is_file():
            raise RuntimeError(f"读不了依赖清单（uv export 退出码 {rc}）：{out.strip()[-300:]}")
        req_text = req_file.read_text(encoding="utf-8")
        source = _install(uv, target, req_file, wheels, policy, env, probe, run, sync, tried, log)
        if source:
            (target / READY).write_text(source, encoding="utf-8")
            write_status(runtime, {"ok": True, "env": h, "wanted": h, "source": source})
            prune(runtime, int(policy.get("keep_envs", 2)), target)
            log(f"依赖已装好（{source}）：{target}")
            return env_python(target)
        shutil.rmtree(target, ignore_errors=True)
        reason = "；".join(tried) or "没有可用的下载源"
        prev = ready_envs(runtime, exclude=h)
        if not prev:
            write_status(runtime, {"ok": False, "env": "", "wanted": h, "reason": reason, "missing": []})
            raise RuntimeError(f"装不上 Core 的依赖，也没有上一版的环境可用：{reason}")
        py = env_python(prev[0])
        miss = missing(req_text, py, run)
        write_status(runtime, {"ok": False, "env": prev[0].name, "wanted": h, "reason": reason, "missing": miss, "retry": retry or []})
        log(f"这一版的依赖没装上（{reason}），先用上一版的环境 {prev[0]} 起；缺 {', '.join(miss) or '（版本不同）'}")
        return py


def _old_source(runtime: Path) -> str:
    try:
        return str(json.loads((runtime / STATUS).read_text(encoding="utf-8")).get("source", ""))
    except (OSError, ValueError):
        return ""


def _install(uv: str, target: Path, req: Path, wheels: Path | None, policy: dict[str, Any], env: dict[str, str],
             probe: Probe, run: Run, sync: Sync, tried: list[str], log: Callable[[str], None]) -> str:
    """建空环境，依次换源 uv pip sync（按锁文件的哈希校验）；返回装成功的源名，都不行返回空串。"""
    shutil.rmtree(target, ignore_errors=True)
    rc, out = run([uv, "venv", "--no-project", "--python", sys.executable, "-q", str(target)], env)
    if rc != 0:
        tried.append(f"建环境失败：{out.strip()[-200:]}")
        return ""
    base = [uv, "pip", "sync", str(req), "--python", str(env_python(target)), "--require-hashes", "-q"]
    if wheels and wheels.is_dir() and any(wheels.glob("*.whl")):
        rc, out, _ = sync([*base, "--offline", "--no-index", "--find-links", str(wheels)], env, None)
        if rc == 0:
            return "安装包"
        tried.append(f"安装包里的依赖不全（{_tail(out)}）")
        log(tried[-1])
    order = rank(policy, probe, tried, log)
    window = float(policy.get("slow_window_s", 60))
    need = int(float(policy.get("slow_min_kbps", 30)) * 1024 * window)
    cache = uv_cache(uv, env, run) if len(order) > 1 and window > 0 and need > 0 else None
    for i, ix in enumerate(order):
        name, url = str(ix.get("name") or ix["simple"]), str(ix["simple"])
        guard = ([cache, target], window, need) if cache is not None and i < len(order) - 1 else None
        log(f"从{name}装依赖")
        rc, out, slow = sync([*base, "--index-url", url], env, guard)
        if rc == 0 and not slow:
            return name
        if slow:
            tried.append(f"从{name}下载太慢（{window:.0f} 秒不到 {need // 1024} KB），换下一个")
        else:
            tried.append(f"从{name}下载失败（{_tail(out)}）")
        log(tried[-1])
    return ""


def _tail(out: str) -> str:
    lines = [x.strip() for x in out.strip().splitlines() if x.strip()]
    return (lines[-1] if lines else "没有输出")[:160]


def bundle(uv: str, project: Path, out: Path, platform: str, python_version: str = "3.12", run: Run = _run) -> int:
    """打包时下这一版的 wheel（只要二进制包，按锁文件哈希校验）。下不全返回非零，调用方决定要不要拦打包。
    pip download 按打包机算环境标记：只给某个系统的包（如 sys_platform == 'linux'）在 Mac 上打 Mac / Windows 包时同样不下，正好。"""
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    req = out / "requirements.txt"
    env = dict(os.environ)
    rc, msg = run([uv, "export", "--project", str(project), "--frozen", "--no-dev", "--no-emit-project", "--no-emit-local",
                   "--format", "requirements-txt", "--no-header", "-q", "-o", str(req)], env)
    if rc != 0:
        print(f"uv export 失败：{msg}", file=sys.stderr)
        return rc
    abi = "cp" + python_version.replace(".", "")
    rc, msg = run([uv, "tool", "run", "--from", "pip", "pip", "download", "-q", "--progress-bar", "off", "--only-binary=:all:", "--platform", platform,
                   "--python-version", python_version, "--implementation", "cp", "--abi", abi, "--abi", "abi3", "--abi", "none",
                   "-r", str(req), "-d", str(out)], env)
    if rc != 0:
        print(f"下载 wheel 失败：{msg}", file=sys.stderr)
    return rc


def _arch() -> str:
    return platform.machine()


def _python_rel(root: Path) -> str:
    """解释器在 python 目录里的相对路径：posix 是 bin/python3.12，Windows 是顶层的 python.exe。"""
    names = ("python.exe",) if os.name == "nt" else ("bin/python3.12", "bin/python3", "bin/python")
    return next((n for n in names if (root / n).is_file()), "")


def _site_packages(venv: Path) -> Path | None:
    """venv 的第三方包目录：posix 是 lib/python3.x/site-packages，Windows 是 Lib/site-packages。"""
    cands = [venv / "Lib" / "site-packages", *sorted(venv.glob("lib/python3*/site-packages"))]
    return next((p for p in cands if p.is_dir()), None)


def seed_pack(python: Path, venv: Path, lock: Path, out: Path, run: Run = _run) -> int:
    """把预装好的 3.12 与它的 site-packages 打成一个种子文件（发包的机器上有网，跑一次就够）。

    tar 里三样：manifest.json（lock_hash / platform / arch / python_rel / python_version）、python/（解释器整棵树）、
    packages/（venv 的 site-packages）。用户机器上 ensure --seed 解开就能起 Core，全程不联网。"""
    rel = _python_rel(python)
    if not rel:
        print(f"找不到 Python 解释器：{python}", file=sys.stderr)
        return 2
    pkgs = _site_packages(venv)
    if pkgs is None:
        print(f"找不到 site-packages：{venv}", file=sys.stderr)
        return 2
    rc, ver = run([str(python / rel), "-c", "import sys; print('%d.%d.%d' % sys.version_info[:3])"], dict(os.environ))
    version = (ver.strip().splitlines() or [""])[-1].strip()
    if rc != 0 or not re.fullmatch(r"3\.\d+\.\d+", version):
        print(f"问不出这个 Python 的版本（退出码 {rc}）：{ver.strip()[-200:]}", file=sys.stderr)
        return 2
    man = {"lock_hash": _lock_digest(lock), "platform": sys.platform, "arch": _arch(),
           "python_rel": f"{SEED_PYTHON}/{rel}", "python_version": version}
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    with tarfile.open(tmp, "w:gz") as tf:
        data = json.dumps(man, ensure_ascii=False, indent=1).encode()
        head = tarfile.TarInfo(SEED_MANIFEST)
        head.size, head.mode, head.mtime = len(data), 0o644, int(time.time())
        tf.addfile(head, io.BytesIO(data))
        tf.add(python, arcname=SEED_PYTHON)
        tf.add(pkgs, arcname=SEED_PACKAGES)
    os.replace(tmp, out)
    print(out)
    return 0


def _write_pyvenv_cfg(env: Path, python_rel: str, version: str) -> None:
    """POSIX 这一支自己写 pyvenv.cfg：home 必须是**解压后本地 python 的绝对路径**（NEW-10①）：照打包机的路径写死，
    换台机器、换个数据目录就起不来。解压的根目录换了（.tmp → envs/<哈希>）就照现位置重写一次。
    Windows 的 pyvenv.cfg 由 uv 建 venv 时写（带 `uv = …` 等键，windows/src/firewall.ts 靠它认启动器），
    那边用 _rebase_pyvenv_cfg 只改里面的绝对路径，不整份重写。"""
    home = (env / python_rel).parent.resolve()
    (env / "pyvenv.cfg").write_text(f"home = {home}\ninclude-system-site-packages = false\nversion = {version}\n", encoding="utf-8")


def _link_python(env: Path, python_rel: str) -> Path:
    """<env>/bin/python 指到解压出来的本地 python：相对符号链接（整棵树搬到哪都能用）。

    只走 POSIX 这一支。Windows 上**不能**往 Scripts\\ 里 copy2 一份种子里的裸 python.exe（RC-235e2e02 的真机 bug）：
    python312.dll / vcruntime140*.dll 留在 <env>\\python\\ 里、Scripts\\ 没有同名文件 → 子进程 0xC0000135
    （STATUS_DLL_NOT_FOUND，stderr 为空）；就算 DLL 找得到，裸解释器也不读 pyvenv.cfg，sys.prefix 会变成 Scripts\\，
    于是找不到本环境的 Lib\\site-packages。Windows 那边由 _unpack_as_venv() 用 uv 建真 venv。"""
    src = env / python_rel
    py = env_python(env)
    py.parent.mkdir(parents=True, exist_ok=True)
    if _IS_WIN:
        raise RuntimeError("Windows 的 python 由 uv 建 venv 产出（Scripts\\python.exe 是启动器），不在这里拷贝")
    os.symlink(os.path.relpath(src, py.parent), py)
    return py


def _absorb_packages(src: Path, dest: Path) -> None:
    """把种子里的 packages/（打包机上那个 venv 的 site-packages）并进这一版环境的 site-packages。
    目标可能已经在了（uv 建 venv 会先造一个空的 Lib\\site-packages）：同名条目以种子的为准；
    得逐个搬，shutil.move 往已存在的目录上搬会嵌一层。"""
    dest.mkdir(parents=True, exist_ok=True)
    for child in src.iterdir():
        tgt = dest / child.name
        if tgt.is_dir() and not tgt.is_symlink():
            shutil.rmtree(tgt)
        elif tgt.exists() or tgt.is_symlink():
            tgt.unlink()
        shutil.move(str(child), str(tgt))
    src.rmdir()


def _rebase_pyvenv_cfg(cfg: Path, old: Path, new: Path) -> None:
    """pyvenv.cfg 里指向「当时那个目录」的绝对路径改成现位置：uv 建 venv 时按当时的绝对路径写 home
    （种子目录 → envs/<哈希>），home 错了就找不到 python312.dll 与 base 的 Lib。"""
    o, n = str(old), str(new)
    lines = []
    for line in cfg.read_text(encoding="utf-8").splitlines():
        key, sep, val = line.partition("=")
        v = val.strip()
        if sep and os.path.isabs(v) and os.path.normcase(v).startswith(os.path.normcase(o)):
            line = f"{key}= {n}{v[len(o):]}"
        lines.append(line)
    cfg.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _seed_check(py: Path, run: Run) -> bool:
    """解开的 python 真能起：跑一句 import pam（pam 不在环境里，和启动脚本一样由 PYTHONPATH 指源码）。"""
    env = dict(os.environ)
    if (PAM_SRC / "pam" / "__init__.py").is_file():
        env["PYTHONPATH"] = os.pathsep.join([str(PAM_SRC), env["PYTHONPATH"]]) if env.get("PYTHONPATH") else str(PAM_SRC)
    rc, _ = run([str(py), "-c", "import pam"], env)
    return rc == 0


def _stage_tree(stage: Path, archive: Path | None, src: Path | None) -> None:
    """把种子树摊到 stage（python/ 与 packages/ 两块）：给了 src（已经解好的目录）就**搬**过去，否则解 tar。

    搬 = 同一块盘上就是 rename：几百兆的解释器树不复制、也不解第二遍（P2 的 187s 里有两遍是白解的）。
    搬空之后 src 只剩空壳，由调用方（壳的 finally）自己清；src 就是 stage 时原地用，什么都不做。"""
    if src is not None:
        if src.resolve() == stage.resolve():
            return
        stage.mkdir(parents=True, exist_ok=True)
        for name in (SEED_PYTHON, SEED_PACKAGES):
            s, d = src / name, stage / name
            if not s.exists():
                continue
            if d.is_dir() and not d.is_symlink():
                shutil.rmtree(d, ignore_errors=True)
            elif d.exists() or d.is_symlink():
                d.unlink()
            shutil.move(str(s), str(d))
        return
    if archive is None:
        raise RuntimeError("既没有种子包，也没有解好的种子目录")
    with tarfile.open(archive, "r:gz") as tf:
        tf.extractall(stage, filter="data")  # data：解压时不许写到 stage 外面（绝对路径、../）


def _unpack_posix(env: Path, tree: Path, rel: str, version: str) -> None:
    """POSIX：解释器整棵树搬进这一版环境 → 包并到 lib/python3.x/site-packages → bin/python 相对符号链接 → 自己写 pyvenv.cfg。
    tree 是已经摊好 python/ + packages/ 的目录（解 tar 或搬 --seed-dir 都一样）。这一支在 V2（Mac 14/14）验过，形状不动。"""
    tag = ".".join(version.split(".")[:2])
    if not (tree / rel).is_file():
        raise RuntimeError(f"种子里没有 {rel}")
    dest = env / SEED_PYTHON
    if dest.is_dir() and not dest.is_symlink():
        shutil.rmtree(dest, ignore_errors=True)
    shutil.move(str(tree / SEED_PYTHON), str(dest))
    _absorb_packages(tree / SEED_PACKAGES, env / "lib" / f"python{tag}" / "site-packages")
    _link_python(env, rel)
    _write_pyvenv_cfg(env, rel, version)


def _unpack_as_venv(env: Path, tree: Path, rel: str, uv: str, uv_env: dict[str, str], run: Run) -> None:
    """Windows：用**包里的 uv** 以种子里的解释器为基在 <env> 建一个真 venv →
    解释器整棵树搬进 <env>\\python、包并进 Lib\\site-packages → pyvenv.cfg 的 home rebase 到新位置。

    uv venv 产出的 <env>\\Scripts\\python.exe 是 venv 启动器（venv 模块产出 262,144 B；llmin 上 uv 0.13.15 是 46,592 B），
    它读 pyvenv.cfg 的 home 找 python312.dll、把 sys.prefix 设成 <env>、base_prefix 设成 home —— 这才是能跑的那个。
    uv 拒绝往非空目录里建 venv（"A directory already exists at"），所以解释器树先摊在旁边的 tree（.stage）里、
    在空目录 <env> 里建，再把解释器放进来。
    版本号的形状在 manifest 那关已经校验过，这里不再拼 Lib/python3.x。"""
    if not (tree / rel).is_file():
        raise RuntimeError(f"种子里没有 {rel}")
    if not uv:
        raise RuntimeError("没有 uv，建不了 venv")
    # --no-project：不读 cwd 的 pyproject；--python 给的是具体文件路径，不会触发 uv 去装 Python
    rc, out = run([uv, "venv", "--no-project", "--python", str(tree / rel), str(env)], uv_env)
    if rc != 0 or not env_python(env).is_file():
        raise RuntimeError(f"uv 建 venv 失败（退出码 {rc}）：{_tail(out)}")
    python = tree / SEED_PYTHON
    if Path(sys.executable).resolve().is_relative_to(python.resolve()):
        # 壳用种子里的 python.exe 跑着当前进程。保留它及已加载的 DLL，进程退出后由壳清理。
        shutil.copytree(python, env / SEED_PYTHON)
    else:
        shutil.move(str(python), str(env / SEED_PYTHON))
    _absorb_packages(tree / SEED_PACKAGES, env / "Lib" / "site-packages")
    _rebase_pyvenv_cfg(env / "pyvenv.cfg", tree, env)


def _seed_install(target: Path, archive: Path | None, want: str, uv: str, uv_env: dict[str, str], run: Run,
                  tried: list[str], log: Callable[[str], None], seed_dir: Path | None = None) -> str:
    """把离线种子落成 envs/<锁哈希> 这一版环境，0 网络；返回来源名（"离线种子"），用不上返回空串。

    两条入口，落位那半段是同一份：
    - `--seed <tar.gz>`：这里自己解一遍 tar（摊到 .stage）；
    - `--seed-dir <目录>`：壳已经用系统 tar 一次解好了（<runtime>/envs/<哈希>.stage），这里**不再碰 tar**，
      直接使用已解开的 python/ 与 packages/。
    POSIX 自检后原子改名。Windows 在安装锁内直接组装并自检最终路径，避免改名刚运行过的 venv
    时被拒绝访问（WinError 5）。两者都由 ensure 在自检成功后才写 .ready。
    用不上（没有种子 / 不是这一版 uv.lock / 不是这台机器和架构的 / 解开起不来）就把原因记进 tried，
    调用方照旧按索引用 deps-mirror 增量补装，端的感受不变。"""
    def skip(why: str) -> str:
        tried.append(f"离线种子用不上（{why}）")
        log(tried[-1])
        return ""

    src = Path(seed_dir) if seed_dir is not None else None
    if src is not None and not src.is_dir():
        return skip(f"没有解好的种子目录（{src}）")
    if src is None and archive is None:
        return skip("既没有种子包，也没有解好的种子目录")
    try:
        if src is not None:
            man = json.loads((src / SEED_MANIFEST).read_text(encoding="utf-8"))
        else:
            with tarfile.open(archive, "r:gz") as tf:
                fp = tf.extractfile(SEED_MANIFEST)
                man = json.loads(fp.read()) if fp is not None else {}
    except (OSError, tarfile.TarError, ValueError) as e:
        return skip(f"读不了 {src / SEED_MANIFEST if src is not None else archive}：{e}")
    if not isinstance(man, dict):
        return skip("种子里没有 manifest.json")
    if man.get("lock_hash") != want:
        return skip("种子里的依赖不是这一版（uv.lock 变了）")
    if (man.get("platform"), man.get("arch")) != (sys.platform, _arch()):
        return skip(f"种子是 {man.get('platform')}/{man.get('arch')} 的，这台是 {sys.platform}/{_arch()}")
    rel, version = str(man.get("python_rel") or ""), str(man.get("python_version") or "")
    if not re.fullmatch(r"3\.\d+\.\d+", version):
        return skip(f"种子里的 Python 版本读不出来（{version or '空'}）")
    dest = target if _IS_WIN else target.with_name(target.name + ".tmp")
    stage = target.with_name(target.name + ".stage")  # 摊种子的地方（Windows 必须空目录：uv 不往非空目录建 venv）
    if _IS_WIN and src is not None and src.resolve().is_relative_to(dest.resolve()):
        raise RuntimeError(f"解压目录不能放在待安装的环境里：{src}")
    if _IS_WIN and dest.exists():
        # ensure 已排除可复用的 .ready 环境。若残留目录被占用，保留本地错误，不能混装或去下载。
        shutil.rmtree(dest)
    elif not _IS_WIN and (src is None or dest.resolve() != src.resolve()):
        shutil.rmtree(dest, ignore_errors=True)
    external_tree = _IS_WIN and src is not None
    if not external_tree and (src is None or src.resolve() != stage.resolve()):
        shutil.rmtree(stage, ignore_errors=True)
    try:
        if not external_tree:
            _stage_tree(stage, archive, src)
        if _IS_WIN:
            _unpack_as_venv(dest, src or stage, rel, uv, uv_env, run)
        else:
            _unpack_posix(dest, stage, rel, version)
        if not _seed_check(env_python(dest), run):
            raise RuntimeError(f"解开的 python 起不来（{(dest / rel).name} -c 'import pam' 退出码非零）")
    except (OSError, RuntimeError, tarfile.TarError) as e:
        shutil.rmtree(dest, ignore_errors=True)
        if _IS_WIN and isinstance(e, PermissionError):
            raise
        return skip(str(e))
    finally:
        if not external_tree:
            shutil.rmtree(stage, ignore_errors=True)
    if not _IS_WIN:
        shutil.rmtree(target, ignore_errors=True)  # 上一轮没标 .ready 的半成品：改名要的是一块空地
        os.replace(dest, target)
        _write_pyvenv_cfg(target, rel, version)  # 自检过的是同一份树，这里只把 home 换成最终位置的绝对路径
    return SEED_SOURCE


def main(argv: list[str] | None = None) -> int:
    os.environ.setdefault("PYTHONUTF8", "1")  # 本脚本按文件路径直接执行（不 import pam）：自己的输出和 uv 起的 Python 子进程都按 UTF-8
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    for st in (sys.stdout, sys.stderr):
        if hasattr(st, "reconfigure") and (st.encoding or "").lower().replace("-", "") != "utf8":
            st.reconfigure(encoding="utf-8", errors="backslashreplace")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("ensure")
    e.add_argument("--uv", required=True)
    e.add_argument("--project", required=True, type=Path)
    e.add_argument("--runtime", required=True, type=Path)
    e.add_argument("--wheels", type=Path)
    e.add_argument("--seed", type=Path)  # 离线种子（seed-pack 打的）：有就先用它，用不上照旧按索引装
    # 已经解好的种子目录（壳用系统 tar 一次解到 runtime/envs/<哈希>.stage）：跳过二次解压，直接原地落位（P2）
    e.add_argument("--seed-dir", type=Path)
    e.add_argument("--policy-override", type=Path)
    b = sub.add_parser("bundle")
    b.add_argument("--uv", default="uv")
    b.add_argument("--project", required=True, type=Path)
    b.add_argument("--out", required=True, type=Path)
    b.add_argument("--platform", required=True)
    b.add_argument("--python-version", default="3.12")
    s = sub.add_parser("seed-pack")
    s.add_argument("--python", required=True, type=Path)
    s.add_argument("--venv", required=True, type=Path)
    s.add_argument("--lock", required=True, type=Path)
    s.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    if a.cmd == "bundle":
        return bundle(a.uv, a.project, a.out, a.platform, a.python_version)
    if a.cmd == "seed-pack":
        return seed_pack(a.python, a.venv, a.lock, a.out)
    again = [sys.executable, "-I", str(Path(__file__).resolve()), *(sys.argv[1:] if argv is None else argv)]
    try:
        py = ensure(a.uv, a.project, a.runtime, a.wheels, load_policy(a.policy_override), retry=again,
                    seed=a.seed, seed_dir=a.seed_dir)
    except RuntimeError as err:
        print(str(err), file=sys.stderr)
        return 3
    print(py)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
