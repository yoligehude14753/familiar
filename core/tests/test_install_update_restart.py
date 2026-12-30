# 独立 Core `--no-systemd --update` 的停旧进程 + 版本健康校验 + cmd_serve 版本预热回归测试。
from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam import cli
from pam.base import oscompat
from pam.conf import config as conf
from pam.entry import gateway as gateway_mod

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "install_core.sh"
POSIX_ONLY = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None or shutil.which("curl") is None,
    reason="需要 POSIX + bash + curl",
)

FAKE_PAM_SERVE = r'''#!{python}
import errno, fcntl, http.server, json, os, signal, sys, threading, time
from pathlib import Path

args = sys.argv[1:]
if "serve" not in args:
    sys.exit(0)

data_dir = Path(os.environ["PAM_HOME"])
data_dir.mkdir(parents=True, exist_ok=True)
mode = os.environ.get("FAKE_PAM_MODE", "normal")
port = int(args[args.index("--port") + 1])

# 只登记本用例临时目录下的 fake pam 真进程，供测试清理精准回收，绝不误杀外部或假 PID
spawn_log = Path(__file__).resolve().parents[4] / "spawned_pams.log"
with spawn_log.open("a", encoding="utf-8") as sf:
    sf.write(f"{{os.getpid()}}\t{{port}}\n")

# 模拟新进程启动即提前退出（如锁冲突 exit 3）
if mode == "early_exit":
    sys.stderr.write("已经有一个 Core 在跑（模拟 exit 3）\n")
    sys.stderr.flush()
    sys.exit(3)

lock_path = data_dir / "core.lock"
info_path = data_dir / "core.json"
fd = None
if mode != "no_lock_legacy":
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        if e.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
            sys.stderr.write("已经有一个 Core 在跑（core.lock 被占用）\n")
            sys.stderr.flush()
            sys.exit(3)
        raise

# 启动瞬间读取 BUILD_INFO.json 并缓存到进程内存
build_info_path = Path(__file__).resolve().parents[2] / "BUILD_INFO.json"
try:
    bi = json.loads(build_info_path.read_text(encoding="utf-8"))
except (OSError, ValueError):
    bi = {{}}
cached_version = {{"version": str(bi.get("version") or ""), "sha": str(bi.get("sha") or "")}}
if mode == "stale_version":
    cached_version = {{"version": "0.6.4.1+1", "sha": cached_version["sha"] or "0000old0"}}
elif mode == "stale_sha":
    cached_version = {{"version": cached_version["version"] or "0.6.4.3+11", "sha": "0000old0"}}

started_at_ms = int(time.time() * 1000)
if mode == "old_started_at":
    started_at_ms -= 1500

if mode == "wrong_core_json_pid":
    wrong_pid = int(os.environ["FAKE_PAM_WRONG_PID"])
    tmp = info_path.with_suffix(".tmp")
    tmp.write_text(json.dumps({{"pid": wrong_pid, "role": "serve", "cmd": "serve", "port": port, "ready": True}}), encoding="utf-8")
    os.replace(tmp, info_path)
elif mode == "not_ready":
    tmp = info_path.with_suffix(".tmp")
    tmp.write_text(json.dumps({{"pid": os.getpid(), "role": "serve", "cmd": "serve", "port": port, "ready": False}}), encoding="utf-8")
    os.replace(tmp, info_path)
elif mode == "missing_ready":
    tmp = info_path.with_suffix(".tmp")
    tmp.write_text(json.dumps({{"pid": os.getpid(), "role": "serve", "cmd": "serve", "port": port}}), encoding="utf-8")
    os.replace(tmp, info_path)
elif mode not in ("skip_core_json", "no_lock_legacy"):
    tmp = info_path.with_suffix(".tmp")
    tmp.write_text(json.dumps({{"pid": os.getpid(), "role": "serve", "cmd": "serve", "port": port, "ready": True}}), encoding="utf-8")
    os.replace(tmp, info_path)


class ReuseHTTPServer(http.server.HTTPServer):
    allow_reuse_address = True


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/v1/health":
            payload = json.dumps({{
                "ok": True,
                "core_version": cached_version,
                "started_at": started_at_ms,
            }}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, fmt, *a):
        pass


server = ReuseHTTPServer(("127.0.0.1", port), Handler)


def cleanup():
    if fd is not None:
        try:
            cur = json.loads(info_path.read_text(encoding="utf-8"))
            if cur.get("pid") == os.getpid():
                info_path.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


def on_term(_sig, _frame):
    threading.Thread(target=server.shutdown, daemon=True).start()


signal.signal(signal.SIGTERM, on_term)
signal.signal(signal.SIGINT, on_term)
try:
    server.serve_forever(poll_interval=0.05)
finally:
    server.server_close()
    cleanup()
'''


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _kill_quiet(pid: int, *, pgrp: bool = False) -> None:
    if pid <= 0:
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not _pid_alive(pid):
            return
        try:
            if pgrp:
                os.killpg(pid, sig)
            else:
                os.kill(pid, sig)
        except OSError:
            try:
                os.kill(pid, sig)
            except OSError:
                return
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and _pid_alive(pid):
            time.sleep(0.05)


def _wait_for_port(port: int, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise AssertionError(f"port {port} did not start listening within {timeout_s}s")


class _InstallEnv:
    def __init__(self, tmp_path: Path):
        self.root = tmp_path
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.data = tmp_path / "data"
        self.data.mkdir()
        (self.data / "config.toml").write_text("[gateway]\nport = 18820\n", encoding="utf-8")
        self.repo = tmp_path / "repo"
        (self.repo / "core" / ".venv" / "bin").mkdir(parents=True)
        (self.repo / "core" / "pyproject.toml").write_text('[project]\nname = "pam"\n', encoding="utf-8")

        self.pam_bin = self.repo / "core" / ".venv" / "bin" / "pam"
        self.pam_bin.write_text(FAKE_PAM_SERVE.format(python=sys.executable), encoding="utf-8")
        self.pam_bin.chmod(0o755)

        py_stub = self.repo / "core" / ".venv" / "bin" / "python"
        py_stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        py_stub.chmod(0o755)

        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self._stub("sudo", "exit 1")
        self._stub("uv", 'if [ "$1" = "--version" ]; then echo "uv stub"; fi; exit 0')
        # 缩短 bash 层 sleep（如 health 3s 轮询）：200ms 既保证并发高负载下新进程有足够启动时间（10 轮 = 2s），又保持测试快速稳定
        self._stub("sleep", f'exec "{sys.executable}" -c "import time; time.sleep(0.2)"')

        self.procs: list[subprocess.Popen] = []

    def _stub(self, name: str, body: str) -> None:
        p = self.bin / name
        p.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        p.chmod(0o755)

    def _is_our_test_pam(self, pid: int, port: int | None = None) -> bool:
        """只允许清理本用例 tmp_path 下 fake pam 登记过且命令行匹配 pam serve 的真实子进程，绝不向假 PID 发信号。"""
        if pid <= 0 or pid == os.getpid():
            return False
        spawn_log = self.root / "spawned_pams.log"
        registered_ports: set[int] = set()
        try:
            for line in spawn_log.read_text(encoding="utf-8").splitlines():
                parts = line.split("\t")
                if len(parts) == 2 and parts[0].isdigit() and int(parts[0]) == pid and parts[1].isdigit():
                    registered_ports.add(int(parts[1]))
        except OSError:
            return False
        if not registered_ports:
            return False
        if port is not None and port not in registered_ports:
            return False
        cmdline = ""
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
            if raw:
                cmdline = raw.replace(b"\x00", b" ").decode("utf-8", "replace")
        except OSError:
            pass
        if not cmdline:
            for col in ("args=", "command="):
                try:
                    out = subprocess.check_output(["ps", "-o", col, "-p", str(pid)], stderr=subprocess.DEVNULL, text=True, timeout=2)
                    if out.strip():
                        cmdline = out
                        break
                except (OSError, subprocess.SubprocessError):
                    continue
        if "pam" not in cmdline or "serve" not in cmdline:
            return False
        return any(f"--port {p}" in cmdline for p in registered_ports)

    def write_build_info(self, version: str, sha: str) -> None:
        (self.repo / "core" / "BUILD_INFO.json").write_text(
            json.dumps({"version": version, "sha": sha, "profile_id": "open", "core_update_channel": "src"}),
            encoding="utf-8",
        )

    def spawn_fake_serve(self, port: int, *, mode: str = "normal", data_dir: Path | None = None) -> subprocess.Popen:
        env = {**os.environ, "PAM_HOME": str(data_dir or self.data), "FAKE_PAM_MODE": mode}
        p = subprocess.Popen(
            [str(self.pam_bin), "serve", "--host", "127.0.0.1", "--port", str(port)],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        self.procs.append(p)
        _wait_for_port(port)
        return p

    def run_update(
        self,
        port: int,
        *,
        no_systemd: bool = True,
        extra_env: dict[str, str] | None = None,
        extra_args: list[str] | None = None,
    ) -> subprocess.CompletedProcess:
        env = {
            "HOME": str(self.home),
            "USER": "mock",
            "PATH": f"{self.bin}:{os.environ.get('PATH', os.defpath)}",
            "PAM_MIRROR": "off",
            "PAM_INSTALL_MIN_FREE_MB": "0",
            "PAM_SKIP_BROWSER": "1",
            **(extra_env or {}),
        }
        cmd = [
            "bash", str(SCRIPT),
            "--local-src", str(self.repo),
            "--data-dir", str(self.data),
            "--port", str(port),
            "--no-relay",
            *(["--no-systemd"] if no_systemd else []),
            "--update",
            *(extra_args or []),
        ]
        return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30, check=False)

    def cleanup(self) -> None:
        # 1. 仅终止测试自己真正 Popen 拉起并登记的子进程
        for p in self.procs:
            if p.poll() is None:
                _kill_quiet(p.pid, pgrp=True)
        # 2. 清理脚本 nohup 拉起的真实 fake pam 子进程：仅限本用例 spawned_pams.log 登记且命令行匹配 pam serve --port 的进程，绝不读 core.json 或杀假 PID
        spawn_log = self.root / "spawned_pams.log"
        spawned_pids: set[int] = set()
        try:
            for line in spawn_log.read_text(encoding="utf-8").splitlines():
                parts = line.split("\t")
                if len(parts) == 2 and parts[0].isdigit():
                    spawned_pids.add(int(parts[0]))
        except OSError:
            pass
        for pid in spawned_pids:
            if self._is_our_test_pam(pid):
                _kill_quiet(pid)
        for p in self.procs:
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=2)


@pytest.fixture
def env(tmp_path):
    e = _InstallEnv(tmp_path)
    try:
        yield e
    finally:
        e.cleanup()


@POSIX_ONLY
def test_update_without_pid_file_stops_old_via_core_lock_and_starts_new(env: _InstallEnv):
    """无 pam-serve.pid：仅凭 core.lock + core.json 定位旧进程、停旧、起新，并校验新版本 health 通过。"""
    port = _free_port()
    env.write_build_info("0.6.4.2+10", "1111aaaa")
    old = env.spawn_fake_serve(port)
    assert not (env.data / "pam-serve.pid").exists()
    assert json.loads((env.data / "core.json").read_text(encoding="utf-8"))["pid"] == old.pid

    # 替换为新版本的 BUILD_INFO.json 后执行 --no-systemd --update
    env.write_build_info("0.6.4.3+11", "2222bbbb")
    res = env.run_update(port)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "STEP:done:start" in res.stdout
    assert "Core 已更新到 0.6.4.3+11" in res.stdout

    # 旧进程已退出，新进程存活且写入了 pam-serve.pid 与 core.json
    assert old.wait(timeout=3) == 0 or not _pid_alive(old.pid)
    new_pid = int((env.data / "pam-serve.pid").read_text(encoding="utf-8").strip())
    assert new_pid != old.pid and _pid_alive(new_pid)
    assert json.loads((env.data / "core.json").read_text(encoding="utf-8"))["pid"] == new_pid


@POSIX_ONLY
def test_stale_core_json_without_lock_does_not_kill_reused_pid(env: _InstallEnv):
    """core.lock 未被持有时绝不采信残余 core.json（防 PID 复用误杀无关进程）。"""
    port = _free_port()
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    env.procs.append(bystander)
    (env.data / "core.lock").write_bytes(b"")
    (env.data / "core.json").write_text(
        json.dumps({"pid": bystander.pid, "role": "serve", "cmd": "serve", "port": port}),
        encoding="utf-8",
    )
    assert not (env.data / "pam-serve.pid").exists()

    env.write_build_info("0.6.4.3+11", "2222bbbb")
    res = env.run_update(port)
    assert res.returncode == 0, res.stdout + res.stderr
    assert bystander.poll() is None and _pid_alive(bystander.pid)
    new_pid = int((env.data / "pam-serve.pid").read_text(encoding="utf-8").strip())
    assert new_pid != bystander.pid and _pid_alive(new_pid)


@POSIX_ONLY
def test_locked_core_json_with_reused_non_pam_pid_aborts_without_killing(env: _InstallEnv):
    """core.lock 被持有但 core.json 中的 pid 是无关进程（含 python3 other.py pam serve 或另一 --data-dir 的 pam serve）时，等待 2s 后直接 die，绝不误杀。"""
    port = _free_port()
    other_py = env.root / "other.py"
    other_py.write_text("import time; time.sleep(60)\n", encoding="utf-8")
    # 故意带 `pam serve` 参数的无关脚本，验证 is_pam_serve_pid 不会松散匹配子串误杀
    decoy = subprocess.Popen([sys.executable, str(other_py), "pam", "serve"], start_new_session=True)
    env.procs.append(decoy)
    holder_code = (
        "import fcntl, json, os, sys, time; "
        "from pathlib import Path; "
        "d = Path(sys.argv[1]); fake_pid = int(sys.argv[2]); "
        "fd = os.open(d / 'core.lock', os.O_RDWR | os.O_CREAT, 0o600); "
        "fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); "
        "(d / 'core.json').write_text(json.dumps({'pid': fake_pid, 'role': 'serve', 'cmd': 'serve'})); "
        "time.sleep(60)"
    )
    holder = subprocess.Popen([sys.executable, "-c", holder_code, str(env.data), str(decoy.pid)], start_new_session=True)
    env.procs.append(holder)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not (env.data / "core.json").exists():
        time.sleep(0.05)

    env.write_build_info("0.6.4.3+11", "2222bbbb")
    res = env.run_update(port)
    assert res.returncode == 1, res.stdout + res.stderr
    assert "STEP:fail:start:" in res.stdout
    assert "为防误杀已中止" in res.stdout + res.stderr
    assert decoy.poll() is None and _pid_alive(decoy.pid)

    # 再测指向另一 --data-dir 的真实 pam serve：同样必须拒绝误杀
    other_data = env.root / "other-data-dir"
    other_data.mkdir()
    other_port = _free_port()
    other_pam = subprocess.Popen(
        [str(env.pam_bin), "--data-dir", str(other_data), "serve", "--host", "127.0.0.1", "--port", str(other_port)],
        env={**os.environ, "PAM_HOME": str(other_data), "FAKE_PAM_MODE": "no_lock_legacy"},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    env.procs.append(other_pam)
    _wait_for_port(other_port)
    (env.data / "core.json").write_text(json.dumps({"pid": other_pam.pid, "role": "serve", "cmd": "serve"}), encoding="utf-8")

    res2 = env.run_update(port)
    assert res2.returncode == 1, res2.stdout + res2.stderr
    assert "为防误杀已中止" in res2.stdout + res2.stderr
    assert other_pam.poll() is None and _pid_alive(other_pam.pid)


@POSIX_ONLY
@pytest.mark.parametrize("mode,expected_msg", [
    ("stale_version", "运行中版本不一致"),
    ("stale_sha", "运行中提交不一致"),
    ("old_started_at", "更早启动的旧实例"),
])
def test_health_200_with_stale_version_sha_or_started_at_fails_no_systemd(env: _InstallEnv, mode: str, expected_msg: str):
    """--no-systemd：即使 /v1/health 返回 200 OK，只要 version / sha / started_at 不符合本次启动就必须失败。"""
    port = _free_port()
    env.write_build_info("0.6.4.3+11", "2222bbbb")
    res = env.run_update(port, extra_env={"FAKE_PAM_MODE": mode})
    assert res.returncode == 1, res.stdout + res.stderr
    assert "STEP:fail:start:" in res.stdout
    assert "STEP:done:start" not in res.stdout
    assert expected_msg in res.stdout + res.stderr


@POSIX_ONLY
def test_health_200_with_old_version_fails_systemd_mode(env: _InstallEnv):
    """systemd 路径：同样校验 /v1/health 的 core_version 与 started_at，旧版本回 200 OK 失败，新版本通过。"""
    port = _free_port()
    env._stub("systemctl", "exit 0")
    env._stub("loginctl", 'if [ "$1" = "show-user" ]; then echo yes; fi; exit 0')
    env._stub("journalctl", "exit 0")
    env.write_build_info("0.6.4.2+10", "1111aaaa")
    old = env.spawn_fake_serve(port)
    # 盘上换成新版本，但 systemd 桩并未重启旧进程（模拟仍由旧进程答 /v1/health 200 OK）
    env.write_build_info("0.6.4.3+11", "2222bbbb")
    res = env.run_update(port, no_systemd=False)
    assert res.returncode == 1, res.stdout + res.stderr
    assert "STEP:fail:start:" in res.stdout
    assert "STEP:done:start" not in res.stdout
    assert "运行中版本不一致" in res.stdout + res.stderr

    # 停旧，并由 systemctl --user restart 桩在重启瞬间拉起新版本进程（started_at >= START_MS），systemd 路径应通过
    _kill_quiet(old.pid, pgrp=True)
    old.wait(timeout=3)
    env._stub("systemctl", f'''
if [ "$1" = "--user" ] && [ "$2" = "restart" ]; then
  env PAM_HOME="{env.data}" nohup "{env.pam_bin}" serve --host 127.0.0.1 --port {port} >/dev/null 2>&1 </dev/null &
fi
exit 0
''')
    res_ok = env.run_update(port, no_systemd=False)
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr
    assert "STEP:done:start" in res_ok.stdout


@POSIX_ONLY
def test_pid_file_fallback_stops_pam_serve_and_ignores_reused_non_pam_pid(env: _InstallEnv):
    """core.lock 不存在时：pam-serve.pid 指向真 pam serve 进程则停旧；指向复用的无关进程则忽略不误杀。"""
    port = _free_port()
    env.write_build_info("0.6.4.2+10", "1111aaaa")
    legacy = env.spawn_fake_serve(port, mode="no_lock_legacy")
    assert not (env.data / "core.lock").exists()
    (env.data / "pam-serve.pid").write_text(f"{legacy.pid}\n", encoding="utf-8")

    env.write_build_info("0.6.4.3+11", "2222bbbb")
    res = env.run_update(port)
    assert res.returncode == 0, res.stdout + res.stderr
    assert legacy.wait(timeout=3) == 0 or not _pid_alive(legacy.pid)
    new_pid = int((env.data / "pam-serve.pid").read_text(encoding="utf-8").strip())
    assert new_pid != legacy.pid and _pid_alive(new_pid)

    # 停掉 new_pid，把 core.lock 移走，再把无关进程 PID 写进 pam-serve.pid：绝不误杀无关进程
    _kill_quiet(new_pid)
    (env.data / "core.lock").unlink(missing_ok=True)
    (env.data / "core.json").unlink(missing_ok=True)
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    env.procs.append(bystander)
    (env.data / "pam-serve.pid").write_text(f"{bystander.pid}\n", encoding="utf-8")

    res2 = env.run_update(port)
    assert res2.returncode == 0, res2.stdout + res2.stderr
    assert bystander.poll() is None and _pid_alive(bystander.pid)
    assert "疑似 PID 复用" in res2.stderr


@POSIX_ONLY
def test_health_rejects_mismatched_core_json_pid_and_not_ready(env: _InstallEnv):
    """--no-systemd：core.json 存在时要求 pid == NEW_PID 且 ready 不为 false。"""
    port = _free_port()
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    env.procs.append(bystander)
    env.write_build_info("0.6.4.3+11", "2222bbbb")

    res = env.run_update(port, extra_env={"FAKE_PAM_MODE": "wrong_core_json_pid", "FAKE_PAM_WRONG_PID": str(bystander.pid)})
    assert res.returncode == 1, res.stdout + res.stderr
    assert "STEP:fail:start:" in res.stdout
    assert "STEP:done:start" not in res.stdout
    assert "core.json 当前 pid" in res.stdout + res.stderr
    assert bystander.poll() is None and _pid_alive(bystander.pid)

    # 清理前次测试拉起的 fake pam 进程后再测 ready=false
    prev_pid = int((env.data / "pam-serve.pid").read_text(encoding="utf-8").strip())
    if env._is_our_test_pam(prev_pid):
        _kill_quiet(prev_pid)
    (env.data / "core.json").unlink(missing_ok=True)
    (env.data / "pam-serve.pid").unlink(missing_ok=True)

    res_nr = env.run_update(port, extra_env={"FAKE_PAM_MODE": "not_ready"})
    assert res_nr.returncode == 1, res_nr.stdout + res_nr.stderr
    assert "STEP:fail:start:" in res_nr.stdout
    assert "尚未 ready" in res_nr.stdout + res_nr.stderr

    # 清理后再测 core.json 有 role=serve 且 pid==NEW_PID 但缺失 ready 字段（CoreLock.acquire 刚写完、serve_ready 前的状态）：也必须拒放行
    prev_pid2 = int((env.data / "pam-serve.pid").read_text(encoding="utf-8").strip())
    if env._is_our_test_pam(prev_pid2):
        _kill_quiet(prev_pid2)
    (env.data / "core.json").unlink(missing_ok=True)
    (env.data / "pam-serve.pid").unlink(missing_ok=True)

    res_mr = env.run_update(port, extra_env={"FAKE_PAM_MODE": "missing_ready"})
    assert res_mr.returncode == 1, res_mr.stdout + res_mr.stderr
    assert "STEP:fail:start:" in res_mr.stdout
    assert "尚未 ready" in res_mr.stdout + res_mr.stderr


@POSIX_ONLY
def test_new_process_early_exit_fails_immediately(env: _InstallEnv):
    """新启动的 pam serve 提前退出（如 exit 3）时必须立刻失败并输出 STEP:fail:start。"""
    port = _free_port()
    env.write_build_info("0.6.4.3+11", "2222bbbb")
    res = env.run_update(port, extra_env={"FAKE_PAM_MODE": "early_exit"})
    assert res.returncode == 1, res.stdout + res.stderr
    assert "STEP:fail:start:" in res.stdout
    assert "STEP:done:start" not in res.stdout
    assert "提前退出" in res.stdout + res.stderr


@POSIX_ONLY
def test_no_systemd_aborts_when_systemd_service_active_for_same_core(env: _InstallEnv):
    """NO_SYSTEMD=1：检测到同 MainPID 或同数据目录的 systemd pam-core 服务正在运行/重启时直接 die，不杀旧进程；不同数据目录不误拦。"""
    port = _free_port()
    env.write_build_info("0.6.4.2+10", "1111aaaa")
    old = env.spawn_fake_serve(port)
    env.write_build_info("0.6.4.3+11", "2222bbbb")

    # 场景 1：pam-core.service active 且 MainPID == old.pid → 直接报错且不杀 old
    env._stub("systemctl", f'''
if [ "$1" = "--user" ] && [ "$2" = "is-active" ] && [ "$3" = "pam-core.service" ]; then
  echo active; exit 0
fi
if [ "$1" = "--user" ] && [ "$2" = "show" ]; then
  echo "MainPID={old.pid}"
  echo "Environment=PAM_HOME={env.data}"
  exit 0
fi
echo inactive; exit 3
''')
    res = env.run_update(port)
    assert res.returncode == 1, res.stdout + res.stderr
    assert "STEP:fail:start:" in res.stdout
    assert "systemctl --user stop pam-core.service" in res.stdout + res.stderr
    assert old.poll() is None and _pid_alive(old.pid)

    # 场景 2：pam-core.service 属于另一个不相关数据目录（不同 MainPID、不同 PAM_HOME）→ 不误拦，正常停旧更新
    other_dir = env.root / "unrelated-data"
    other_dir.mkdir()
    env._stub("systemctl", f'''
if [ "$1" = "--user" ] && [ "$2" = "is-active" ] && [ "$3" = "pam-core.service" ]; then
  echo active; exit 0
fi
if [ "$1" = "--user" ] && [ "$2" = "show" ]; then
  echo "MainPID=0"
  echo "Environment=PAM_HOME={other_dir}"
  exit 0
fi
echo inactive; exit 3
''')
    res_ok = env.run_update(port)
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr
    assert "STEP:done:start" in res_ok.stdout


@POSIX_ONLY
def test_non_serve_lock_holder_aborts_without_killing(env: _InstallEnv):
    """core.lock 被非 serve 角色（如 daemon）持有时直接 die，绝不误杀。"""
    port = _free_port()
    holder_code = (
        "import fcntl, json, os, sys, time; "
        "from pathlib import Path; "
        "d = Path(sys.argv[1]); "
        "fd = os.open(d / 'core.lock', os.O_RDWR | os.O_CREAT, 0o600); "
        "fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); "
        "(d / 'core.json').write_text(json.dumps({'pid': os.getpid(), 'role': 'daemon', 'cmd': 'daemon'})); "
        "time.sleep(60)"
    )
    holder = subprocess.Popen([sys.executable, "-c", holder_code, str(env.data)], start_new_session=True)
    env.procs.append(holder)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not (env.data / "core.json").exists():
        time.sleep(0.05)

    env.write_build_info("0.6.4.3+11", "2222bbbb")
    res = env.run_update(port)
    assert res.returncode == 1, res.stdout + res.stderr
    assert "STEP:fail:start:" in res.stdout
    assert "非 pam serve" in res.stdout + res.stderr
    assert holder.poll() is None and _pid_alive(holder.pid)


@POSIX_ONLY
def test_transient_cli_lock_holder_is_waited_out(env: _InstallEnv):
    """core.lock 被短命 role=cli 占用时短暂等待其释放后正常完成启动。"""
    port = _free_port()
    cli_code = (
        "import fcntl, json, os, sys, time; "
        "from pathlib import Path; "
        "d = Path(sys.argv[1]); "
        "fd = os.open(d / 'core.lock', os.O_RDWR | os.O_CREAT, 0o600); "
        "fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); "
        "(d / 'core.json').write_text(json.dumps({'pid': os.getpid(), 'role': 'cli', 'cmd': 'doctor'})); "
        "time.sleep(0.4); "
        "(d / 'core.json').unlink(missing_ok=True); "
        "fcntl.flock(fd, fcntl.LOCK_UN); os.close(fd)"
    )
    cli_proc = subprocess.Popen([sys.executable, "-c", cli_code, str(env.data)], start_new_session=True)
    env.procs.append(cli_proc)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not (env.data / "core.json").exists():
        time.sleep(0.05)

    env.write_build_info("0.6.4.3+11", "2222bbbb")
    res = env.run_update(port)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "STEP:done:start" in res.stdout


@POSIX_ONLY
def test_external_watchdog_reacquiring_lock_after_stop_fails_start(env: _InstallEnv):
    """停旧进程后若外部看护立刻接管 core.lock，复探必须报错提示先停原服务。"""
    port = _free_port()
    env.write_build_info("0.6.4.2+10", "1111aaaa")
    # 先拉起真实 fake pam serve（命令行确为 .../pam serve）持锁并写 core.json
    old = env.spawn_fake_serve(port)
    # 提前起一个看护子进程阻塞在 flock(LOCK_EX)，old 一收到 SIGTERM 退出，内核立刻把锁交给看护（零竞态）
    waiter_code = (
        "import fcntl, json, os, sys, time; "
        "from pathlib import Path; "
        "d = Path(sys.argv[1]); "
        "fd = os.open(d / 'core.lock', os.O_RDWR | os.O_CREAT, 0o600); "
        "(d / '.waiter-ready').write_text('1'); "
        "fcntl.flock(fd, fcntl.LOCK_EX); "
        "(d / 'core.json').write_text(json.dumps({'pid': os.getpid(), 'role': 'serve', 'cmd': 'serve'})); "
        "time.sleep(60)"
    )
    waiter = subprocess.Popen([sys.executable, "-c", waiter_code, str(env.data)], start_new_session=True)
    env.procs.append(waiter)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not (env.data / ".waiter-ready").exists():
        time.sleep(0.05)
    assert (env.data / ".waiter-ready").exists()
    # 给 waiter 一小段时间进入内核 flock 阻塞态
    time.sleep(0.1)

    env.write_build_info("0.6.4.3+11", "2222bbbb")
    res = env.run_update(port)
    assert res.returncode == 1, res.stdout + res.stderr
    assert "STEP:fail:start:" in res.stdout
    assert "先停掉原服务" in res.stdout + res.stderr
    assert old.wait(timeout=3) == 0 or not _pid_alive(old.pid)


async def test_cmd_serve_warms_core_version_against_disk_replacement(tmp_path, monkeypatch):
    """cmd_serve 入口预热 core_version()：后续原地覆盖 BUILD_INFO.json 不导致旧进程漂移报新版本。"""
    build_info = tmp_path / "BUILD_INFO.json"
    build_info.write_text(json.dumps({"version": "0.6.4.2+10", "sha": "1111aaaa"}), encoding="utf-8")
    monkeypatch.setattr(conf.respath, "core_dir", lambda: tmp_path)
    conf.core_version.cache_clear()
    try:
        seen_after_disk_replace: dict = {}

        async def fake_serve(app, hosts, port, web_dir, stop, *, scheduler=True, ready=None, restart=None):
            # 模拟旧进程从未响应过 /v1/health，期间升级脚本原地替换了盘上的 BUILD_INFO.json
            build_info.write_text(json.dumps({"version": "0.6.4.3+11", "sha": "2222bbbb"}), encoding="utf-8")
            seen_after_disk_replace.update(conf.core_version())

        monkeypatch.setattr(gateway_mod, "resolve_web_dir", lambda app, wd: tmp_path)
        monkeypatch.setattr(gateway_mod, "serve", fake_serve)
        monkeypatch.setattr(oscompat, "on_stop_signal", lambda loop, cb: None)
        monkeypatch.setattr(oscompat, "on_posix_signal", lambda loop, sig, cb: False)

        fake_app = SimpleNamespace(
            cfg=SimpleNamespace(
                gw_hosts=["127.0.0.1"],
                gw_port=18820,
                auto_login=False,
                lan_auto=False,
                tick_s=60,
                data_dir=tmp_path,
            ),
            job_manager=SimpleNamespace(drain=lambda *a, **k: None),
            drain=SimpleNamespace(cancel=lambda *a, **k: None),
        )
        args = SimpleNamespace(host=None, port=None, web_dir=None, no_scheduler=True, core_lock=None)

        await cli.cmd_serve(fake_app, args)
        assert seen_after_disk_replace == {"version": "0.6.4.2+10", "sha": "1111aaaa"}
        assert conf.core_version() == {"version": "0.6.4.2+10", "sha": "1111aaaa"}
    finally:
        conf.core_version.cache_clear()
