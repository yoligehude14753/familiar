# 测试 Familiar 助手（运行环境管理步 8，docs/design/runtime-environment.md §9 / sandbox-governance.md S33）：
# 一个助手替下面七处各写一份的「选端口、建临时数据目录、起进程、清理」：
#   e2e/proactive/core_proc.py、e2e/run.sh、e2e/first_run/core_tmp.sh、relay/e2e_local.sh、web/test/own_machine_e2e.sh、
#   core/scripts/load_test.py、core/scripts/{smoke_live.sh, ws_broadcast_stress.py, win_smoke.py, cast_live_e2e.py}。
#
# 三条硬规矩（都是出过事故的）：
#   1. 地址默认全是假的：新建的数据目录里立刻写一份 familiar.env，把配置表里所有地址类变量（origin / url / urls）写成回环假地址（http://127.0.0.1:1，连不上）。
#      地址的唯一来源就是 familiar.env（进程环境变量不再是来源），所以「忽略 PAM_RELAY_URL」那种事故在这里不会发生：临时 Core 不会连上真中继、不会把测试 host_id 登记到线上。
#      要连真地址必须显式 real_relay=True / --real-relay，而且只许回环地址以外的地址出现在这个开关之后；config.toml 里写了非回环的 relay_url 也会被 check 拒绝。
#   2. 删数据目录之前先记 host_id：追加一行到 hosts.jsonl（~/.pam-test/，FAMILIAR_TEST_STATE 可换），万一这个 host_id 已经登记到哪个中继，事后能查到、能去清。
#      算不出来（没有密钥 / 依赖没装）就写 host_id=null 加原因，不是悄悄跳过。
#   3. 只清自己登记的：数据目录里必须有 .pam-test-core 标记、登记簿（~/.pam-test/homes/<run>.json）里必须有同一个 run 编号和同一个路径，才删；
#      （例外：接管旧脚本留下的、没有标记的固定目录要显式 adopt_legacy / --adopt-legacy，同样先记 host_id 再删）
#      进程只杀登记过的（pid + 起来时间都对得上才杀，pid 被别的进程复用了不会误杀）。线上端口（ONLINE_PORTS）永远不会被选中，也不会被登记。
#
# 只用标准库，Python 脚本直接 import，shell 脚本走 CLI：
#   eval "$(python3 temp_core.py new --prefix pam-e2e --shell)"   → 得到 TC_HOME、TC_PORT
#   python3 temp_core.py proc "$TC_HOME" <pid>                    登记自己起的进程
#   python3 temp_core.py down "$TC_HOME" [--keep]                 记 host_id、停登记过的进程、删目录
#   python3 temp_core.py reap                                     清掉主人已经不在了的（被硬杀后残留的）
#   python3 temp_core.py ports | is-online-port <端口> | host-id <目录>
from __future__ import annotations

import argparse
import json
import os
import random
import shlex
import shutil
import stat
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve()
CORE_DIR = HERE.parents[2]
TABLE = CORE_DIR / "src" / "pam" / "data" / "config_table.json"
MARKER = ".pam-test-core"
FAKE_URL = "http://127.0.0.1:1"  # 假地址：回环、1 号口没人听，连上就是被拒绝
LOOPBACK = ("127.0.0.1", "localhost", "[::1]", "::1")
ENDPOINT_KINDS = ("origin", "url", "urls")
# 线上 Core / 模型隧道的口：永远不选、不登记。再加口用环境变量 FAMILIAR_TEST_ONLINE_PORTS="18820,18821"。
ONLINE_PORTS = frozenset({18810, 18811, 18913, 18914, 18790, 18792, 18099})
SEGMENT = 400  # 并行 worker 各一段（20000 起、每段 400，在系统临时端口段下面）
BASE = 20000


class TempCoreError(RuntimeError):
    pass


def online_ports() -> frozenset[int]:
    extra = {int(x) for x in os.environ.get("FAMILIAR_TEST_ONLINE_PORTS", "").replace(" ", ",").split(",") if x.isdigit()}
    return ONLINE_PORTS | extra


def state_dir() -> Path:
    d = Path(os.environ.get("FAMILIAR_TEST_STATE") or "~/.pam-test").expanduser()
    for sub in ("", "ports", "homes"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    return d


def _tmp_root() -> Path:
    return Path(os.environ.get("FAMILIAR_TEST_TMP") or tempfile.gettempdir()).resolve()


# ---------------------------------------------------------------- 进程身份
def start_id(pid: int) -> str | None:
    """进程的起来时间（pid 会被复用，只认 pid 不够）；取不到 = None。"""
    try:
        r = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    s = r.stdout.strip()
    return s or None


def alive(pid: int) -> bool:
    if sys.platform == "win32":  # Windows 上 os.kill(pid, 0) 会真的结束进程；这里不判活、不清理（win_smoke 自己停自己的 Core）
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return start_id(pid) is not None


# ---------------------------------------------------------------- 端口
def _segment() -> tuple[int, int]:
    w = os.environ.get("PYTEST_XDIST_WORKER", "gw0")
    base = BASE + int(w[2:] if w[2:].isdigit() else 0) * SEGMENT
    return base, base + SEGMENT


def _port_lock(port: int) -> Path:
    return state_dir() / "ports" / f"{port}.lock"


def _lock_alive(f: Path) -> bool:
    try:
        d = json.loads(f.read_text())
    except (OSError, ValueError):
        return False
    return alive(int(d.get("pid") or 0)) and start_id(int(d["pid"])) == d.get("start")


def free_port(lo: int | None = None, hi: int | None = None, *, owner_pid: int | None = None) -> int:
    """区间 [lo, hi) 里随机挑一个：不在线上黑名单、本机能绑上、没被别的进程占着登记。登记 = 端口锁文件（主人 pid + 起来时间），
    主人没了锁自动作废。不传区间 = 本 worker 的那一段。"""
    if lo is None or hi is None:
        lo, hi = _segment()
    bad = online_ports()
    me = owner_pid or os.getpid()
    for p in random.sample(range(lo, hi), hi - lo):
        if p in bad:
            continue
        lock = _port_lock(p)
        if lock.exists() and _lock_alive(lock):
            continue
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
            except OSError:
                continue
        lock.write_text(json.dumps({"pid": me, "start": start_id(me)}))
        return p
    raise TempCoreError(f"{lo}–{hi - 1} 没有空闲端口")


def release_port(port: int) -> None:
    _port_lock(port).unlink(missing_ok=True)


# ---------------------------------------------------------------- 假地址
def endpoint_vars() -> list[str]:
    """配置表里所有地址类变量（origin / url / urls）。读表，不手写清单：表里新加一个地址，这里自动跟着假掉。"""
    try:
        groups = json.loads(TABLE.read_text(encoding="utf-8"))["groups"]
    except (OSError, ValueError, KeyError) as e:
        raise TempCoreError(f"读不了配置表 {TABLE}：{e}") from e
    return [v["name"] for g in groups for v in g.get("vars", []) if v.get("kind") in ENDPOINT_KINDS]


def is_loopback(url: str) -> bool:
    u = url.strip()
    for scheme in ("http://", "https://", "ws://", "wss://"):
        if u.startswith(scheme):
            u = u[len(scheme):]
            break
    host = u.split("/", 1)[0]
    host = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
    return host in LOOPBACK


def fake_endpoints(**overrides: str) -> dict[str, str]:
    return {**{n: FAKE_URL for n in endpoint_vars()}, **overrides}


def write_familiar_env(home: Path, values: dict[str, str]) -> None:
    lines = ["# 测试 Familiar 助手写的：地址全是回环假地址，临时 Core 不会连上任何真地址。"] + [f"{k}={v}" for k, v in sorted(values.items())]
    (home / "familiar.env").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _read_env_file(home: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        for raw in (home / "familiar.env").read_text(encoding="utf-8").splitlines():
            if raw.strip() and not raw.lstrip().startswith("#") and "=" in raw:
                k, v = raw.split("=", 1)
                out[k.strip()] = v.strip().strip("\"'")
    except OSError:
        pass
    return out


def _toml_relay_urls(home: Path) -> list[str]:
    try:
        text = (home / "config.toml").read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith("relay_url") and "=" in s:
            v = s.split("=", 1)[1].strip().strip("\"'")
            if v:
                out.append(v)
    return out


def check(home: Path | str) -> None:
    """起进程之前过一遍：familiar.env 里的地址和 config.toml 的 relay_url 必须都是回环（real_relay 的目录除外）。违反就拒绝，不起。"""
    h = Path(home)
    meta = _marker(h)
    if meta and meta.get("real_relay"):
        return
    bad = [f"familiar.env {k}={v}" for k, v in _read_env_file(h).items() if k in set(endpoint_vars()) and v and not all(is_loopback(x) for x in v.split())]
    bad += [f"config.toml relay_url={u}" for u in _toml_relay_urls(h) if not is_loopback(u)]
    if bad:
        raise TempCoreError("临时 Core 不许带真地址（要连真中继请显式 real_relay=True / --real-relay）：" + "；".join(bad))


# ---------------------------------------------------------------- 数据目录
@dataclass
class TempHome:
    path: Path
    port: int | None = None
    run: str = ""
    procs: list[int] = field(default_factory=list)

    def __str__(self) -> str:
        return str(self.path)


def _marker(home: Path) -> dict | None:
    try:
        return json.loads((home / MARKER).read_text())
    except (OSError, ValueError):
        return None


def _reg_file(run: str) -> Path:
    return state_dir() / "homes" / f"{run}.json"


def _reg_read(run: str) -> dict | None:
    try:
        return json.loads(_reg_file(run).read_text())
    except (OSError, ValueError):
        return None


def _reg_write(run: str, rec: dict) -> None:
    tmp = _reg_file(run).with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, ensure_ascii=False))
    tmp.replace(_reg_file(run))


def make_home(prefix: str = "pam-test-", *, home: str | os.PathLike | None = None, port: int | None | bool = True,
              port_range: tuple[int, int] | None = None, real_relay: bool = False, endpoints: dict[str, str] | None = None,
              fresh: bool = False, adopt_legacy: bool = False, owner_pid: int | None = None) -> TempHome:
    """建一个临时数据目录（或接管 home 指定的目录）：标记 + 登记 + 假地址 familiar.env + 选端口。
    port=True 选一个空闲口、port=一个数 = 用这个口（线上口拒绝）、port=False/None 不选。fresh=True 且目录已存在：先记 host_id 再删成空目录
    （目录要有标记，或 adopt_legacy=True 才许删）。real_relay=True：不写假地址，目录标记为「可以连真地址」。"""
    me = owner_pid or os.getpid()
    if home:
        p = Path(home).expanduser().resolve()
        if p.exists() and fresh:
            _wipe(p, adopt_legacy=adopt_legacy)
        p.mkdir(parents=True, exist_ok=True)
    else:
        p = Path(tempfile.mkdtemp(prefix=prefix, dir=str(_tmp_root()))).resolve()
    old = _marker(p)
    run = (old or {}).get("run") or uuid.uuid4().hex[:12]
    if isinstance(port, int) and not isinstance(port, bool):
        if port in online_ports():
            raise TempCoreError(f"端口 {port} 是线上口，不许用")
        use_port: int | None = port
        lock = _port_lock(port)
        if lock.exists() and _lock_alive(lock) and json.loads(lock.read_text()).get("pid") != me:
            raise TempCoreError(f"端口 {port} 已被别的测试登记占着")
        lock.write_text(json.dumps({"pid": me, "start": start_id(me)}))
    elif port:
        lo, hi = port_range or _segment()
        use_port = free_port(lo, hi, owner_pid=me)
    else:
        use_port = None
    meta = {"run": run, "owner_pid": me, "owner_start": start_id(me), "created": time.time(), "port": use_port, "real_relay": bool(real_relay)}
    (p / MARKER).write_text(json.dumps(meta))
    _reg_write(run, {"run": run, "path": str(p), "owner_pid": me, "owner_start": meta["owner_start"], "port": use_port, "procs": [],
                     "created": meta["created"]})
    if not real_relay and not (p / "familiar.env").exists():
        write_familiar_env(p, fake_endpoints(**(endpoints or {})))
    elif endpoints:
        write_familiar_env(p, {**_read_env_file(p), **endpoints})
    return TempHome(p, use_port, run)


def env_for(home: TempHome | Path | str, base: dict | None = None, **extra: str) -> dict:
    """给子进程用的环境：去掉所有 PAM_* 和代理，再放 PAM_HOME。地址不靠环境变量（familiar.env 是唯一来源），这里去掉只是防别的变量串进来。"""
    p = home.path if isinstance(home, TempHome) else Path(home)
    env = {k: v for k, v in (base if base is not None else os.environ).items()
           if not k.startswith("PAM_") and k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
    env.update({"PAM_HOME": str(p), "NO_PROXY": "127.0.0.1,localhost"})
    env.update(extra)
    return env


def register_proc(home: TempHome | Path | str, pid: int, *, owner: bool = False) -> None:
    """登记自己起的进程（先过 check：带真地址的目录不许起进程）。owner=True：这个进程就是目录的主人（脚本退出后 Core 还要活着的场景，
    如 first_run/core_tmp.sh 的 up / down 分两次调用）——它没了，reap 才会来清这个目录。"""
    h = home.path if isinstance(home, TempHome) else Path(home)
    check(h)
    meta = _marker(h)
    rec = _reg_read((meta or {}).get("run", ""))
    if not meta or not rec:
        raise TempCoreError(f"{h} 不是测试助手建的目录（没有标记 / 登记）")
    rec["procs"] = [x for x in rec["procs"] if x["pid"] != pid] + [{"pid": pid, "start": start_id(pid)}]
    if owner:
        rec["owner_pid"], rec["owner_start"] = pid, start_id(pid)
        if rec.get("port"):  # 端口锁跟着主人走（建目录的那个短命 CLI 进程早就没了）
            _port_lock(int(rec["port"])).write_text(json.dumps({"pid": pid, "start": start_id(pid)}))
    _reg_write(meta["run"], rec)
    if isinstance(home, TempHome):
        home.procs.append(pid)


def unregister_proc(home: TempHome | Path | str, pid: int) -> None:
    h = home.path if isinstance(home, TempHome) else Path(home)
    meta = _marker(h)
    rec = _reg_read((meta or {}).get("run", ""))
    if rec:
        rec["procs"] = [x for x in rec["procs"] if x["pid"] != pid]
        _reg_write(meta["run"], rec)


def _stop(rec: dict, grace: float = 8.0) -> list[int]:
    """只杀登记过、pid + 起来时间都对得上的进程；返回杀了哪些。"""
    killed: list[int] = []
    if sys.platform == "win32":
        return killed
    for pr in rec.get("procs", []):
        pid = pr["pid"]
        if not pr.get("start") or start_id(pid) != pr["start"]:
            continue  # 没了，或 pid 已被别的进程占用
        try:
            grp = os.getpgid(pid) == pid
            (os.killpg if grp else os.kill)(pid, signal.SIGTERM)
        except OSError:
            continue
        end = time.monotonic() + grace
        while time.monotonic() < end and start_id(pid) == pr["start"]:
            time.sleep(0.2)
        if start_id(pid) == pr["start"]:
            try:
                (os.killpg if grp else os.kill)(pid, signal.SIGKILL)
            except OSError:
                pass
        killed.append(pid)
    return killed


# ---------------------------------------------------------------- host_id 与清理
def host_id_of(home: Path | str, python: str | None = None) -> tuple[str | None, str | None]:
    """(host_id, 算不出的原因)。只在密钥已经存在时算（不替它生成密钥）：这台临时 Core 没起过 = 没有 host_id = 也没登记过。"""
    h = Path(home)
    if not (h / "keys" / "noise.key").is_file():
        return None, "数据目录里没有密钥（这台临时 Core 没起来过，不可能登记过）"
    code = ("import sys;from pathlib import Path;from pam.identity.keys import Keys;print(Keys(Path(sys.argv[1])).host_id)")
    env = {**os.environ, "PYTHONPATH": str(CORE_DIR / "src") + os.pathsep + os.environ.get("PYTHONPATH", "")}
    for cmd in ([python or sys.executable, "-c", code, str(h)], ["uv", "run", "--quiet", "--project", str(CORE_DIR), "python", "-c", code, str(h)]):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env)
        except (OSError, subprocess.SubprocessError) as e:
            last = f"{cmd[0]}：{e}"
            continue
        out = r.stdout.strip().splitlines()
        if r.returncode == 0 and out and len(out[-1]) == 16:
            return out[-1], None
        tail = (r.stderr or "").strip().splitlines()
        last = f"{cmd[0]} 退出码 {r.returncode}：{tail[-1] if tail else ''}"
    return None, f"算不出 host_id（{last}）"


def log_path() -> Path:
    return Path(os.environ.get("FAMILIAR_TEST_HOST_LOG") or state_dir() / "hosts.jsonl")


def record_host(home: Path, python: str | None = None) -> dict:
    hid, why = host_id_of(home, python)
    meta = _marker(home) or {}
    env = _read_env_file(home)
    row = {"ts": time.strftime("%F %T"), "host_id": hid, "reason": why, "home": str(home), "port": meta.get("port"), "run": meta.get("run"),
           "relay": env.get("PAM_RELAY_URL") or (_toml_relay_urls(home) or [None])[0], "real_relay": bool(meta.get("real_relay"))}
    f = log_path()
    f.parent.mkdir(parents=True, exist_ok=True)
    with open(f, "a", encoding="utf-8") as w:
        w.write(json.dumps(row, ensure_ascii=False) + "\n")
        w.flush()
        os.fsync(w.fileno())
    return row


def _ours(p: Path) -> tuple[bool, str]:
    meta = _marker(p)
    if not meta:
        return False, "没有 .pam-test-core 标记"
    rec = _reg_read(meta.get("run", ""))
    if not rec or rec.get("path") != str(p):
        return False, "登记簿里没有这个 run / 路径对不上"
    return True, ""


def _writable_then_retry(func, path, exc) -> None:
    if not isinstance(exc, PermissionError):
        return
    os.chmod(path, stat.S_IWRITE)
    try:
        func(path)
    except OSError:
        pass


def _wipe(p: Path, *, adopt_legacy: bool = False, python: str | None = None) -> dict | None:
    """记 host_id → 停登记过的进程 → 删目录。不是自己的目录（无标记且没 adopt_legacy、或不在临时目录下又没登记）不删。"""
    if not p.exists():
        return None
    ok, why = _ours(p)
    if not ok and not adopt_legacy:
        raise TempCoreError(f"不删 {p}：{why}")
    row = record_host(p, python)  # 先记，后删——顺序别换
    meta = _marker(p) or {}
    rec = _reg_read(meta.get("run", "")) or {}
    _stop(rec)
    if meta.get("port"):
        release_port(int(meta["port"]))
    for _ in range(20):  # Windows 上文件刚被释放时删不掉，隔一会再删
        shutil.rmtree(p, onexc=_writable_then_retry)
        if not p.exists():
            break
        time.sleep(0.5)
    if meta.get("run"):
        _reg_file(meta["run"]).unlink(missing_ok=True)
    return row


def cleanup(home: TempHome | Path | str, *, keep: bool = False, python: str | None = None) -> dict | None:
    """用完清理：先停自己登记的进程；keep=True（或 PE_KEEP=1 / E2E_KEEP=1 / KEEP=1）保留目录；否则记 host_id 再删。"""
    p = home.path if isinstance(home, TempHome) else Path(home)
    if keep or os.environ.get("PE_KEEP") == "1":
        meta = _marker(p) or {}
        rec = _reg_read(meta.get("run", "")) or {}
        _stop(rec)
        if rec:  # 保留 = 交给人看：reap 不再动它；想删再 down（还是先记 host_id）
            rec["kept"] = True
            _reg_write(meta["run"], rec)
        print(f"数据目录保留：{p}")
        return None
    return _wipe(p, python=python)


def reap() -> list[str]:
    """清掉主人（建目录的进程）已经不在了的：被硬杀 / 断电后残留的临时目录与进程。只动登记簿里有的。"""
    out: list[str] = []
    for f in sorted((state_dir() / "homes").glob("*.json")):
        try:
            rec = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if rec.get("kept"):
            continue
        pid = int(rec.get("owner_pid") or 0)
        if pid and alive(pid) and start_id(pid) == rec.get("owner_start"):
            continue
        p = Path(rec["path"])
        if p.exists() and (p / MARKER).exists():
            _wipe(p)
            out.append(str(p))
        else:
            _stop(rec)
            f.unlink(missing_ok=True)
    for lock in (state_dir() / "ports").glob("*.lock"):
        if not _lock_alive(lock):
            lock.unlink(missing_ok=True)
    return out


# ---------------------------------------------------------------- CLI
def _cli(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="测试 Familiar 助手")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new")
    n.add_argument("--prefix", default="pam-test-")
    n.add_argument("--home")
    n.add_argument("--fresh", action="store_true")
    n.add_argument("--adopt-legacy", action="store_true")
    n.add_argument("--port", type=int)
    n.add_argument("--no-port", action="store_true")
    n.add_argument("--range", nargs=2, type=int)
    n.add_argument("--real-relay", action="store_true")
    n.add_argument("--owner-pid", type=int, help="主人进程（shell 脚本传 $$：脚本没了，reap 才知道可以清）")
    n.add_argument("--shell", action="store_true")
    pr = sub.add_parser("proc")
    pr.add_argument("home")
    pr.add_argument("pid", type=int)
    pr.add_argument("--owner", action="store_true", help="这个进程就是目录主人（它没了 reap 才清）")
    d = sub.add_parser("down")
    d.add_argument("home")
    d.add_argument("--keep", action="store_true")
    d.add_argument("--adopt-legacy", action="store_true")
    ck = sub.add_parser("check")
    ck.add_argument("home")
    hi = sub.add_parser("host-id")
    hi.add_argument("home")
    sub.add_parser("reap")
    sub.add_parser("ports")
    op = sub.add_parser("is-online-port")
    op.add_argument("port", type=int)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "new":
            port: int | bool | None = False if a.no_port else (a.port if a.port else True)
            h = make_home(a.prefix, home=a.home, port=port, port_range=tuple(a.range) if a.range else None, real_relay=a.real_relay,
                          fresh=a.fresh, adopt_legacy=a.adopt_legacy, owner_pid=a.owner_pid)
            if a.shell:
                print(f"TC_HOME={shlex.quote(str(h.path))}")
                print(f"TC_PORT={h.port or ''}")
            else:
                print(json.dumps({"home": str(h.path), "port": h.port, "run": h.run}))
        elif a.cmd == "proc":
            register_proc(a.home, a.pid, owner=a.owner)
        elif a.cmd == "down":
            p = Path(a.home).expanduser().resolve()
            if a.adopt_legacy and p.exists() and not _marker(p):
                _wipe(p, adopt_legacy=True)
            else:
                cleanup(p, keep=a.keep)
        elif a.cmd == "check":
            check(a.home)
        elif a.cmd == "host-id":
            hid, why = host_id_of(a.home)
            print(hid or "")
            if not hid:
                print(why, file=sys.stderr)
                return 1
        elif a.cmd == "reap":
            for x in reap():
                print("清了", x)
        elif a.cmd == "ports":
            print(" ".join(str(p) for p in sorted(online_ports())))
        elif a.cmd == "is-online-port":
            return 0 if a.port in online_ports() else 1
    except TempCoreError as e:
        print(f"temp_core：{e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
