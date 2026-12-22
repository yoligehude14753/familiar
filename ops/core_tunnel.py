# 干什么：检查 / 冒烟 / 演示脚本连 Core 只有两种做法，二选一：在 Core 机器本机跑（地址是回环），或经 ssh 隧道走 Core 机器的回环。
#   回环只限定连接路径。命令行登录还要由主核本机进程验证数据目录与端口，使用对应实例的本机口令。
#   入口监控经 SSH 在主核执行本文件，主核的本机口令不离开主机。
# 怎么用：with core_url(url, ssh=host, port=18810) as base: ...；ssh 给了就开隧道、base 是 http://127.0.0.1:<本机空闲端口>，
#   没给 ssh 时 url 必须是回环地址（脚本在 Core 机器上跑），否则直接退出并说明怎么改。
# 需要：标准库 + 本机 ssh（BatchMode，不问口令）。
from __future__ import annotations

import contextlib
import http.client
import ipaddress
import json
import os
import socket
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

HOW = "在 Core 机器本机跑（地址用 http://127.0.0.1:<端口>），或加 ssh 主机经隧道走 Core 机器的回环"


def is_loopback(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def require_loopback(url: str, what: str = "Core 地址") -> str:
    if not is_loopback(url):
        raise SystemExit(f"{what} {url} 不是本机回环：局域网来的 internal 登录会被 Core 拒（401）。请{HOW}。")
    return url.rstrip("/")


def local_login_headers(url: str, data_dir: str | Path) -> dict[str, str]:
    """只为指定数据目录下正在服务的本机 Core 构造登录头。调用方必须禁用重定向。"""
    target = urlsplit(url)
    if (target.scheme != "http" or target.hostname not in {"127.0.0.1", "::1"} or target.username is not None
            or target.path not in ("", "/") or target.query or target.fragment or not target.port):
        raise ValueError("本机登录限直连 http://127.0.0.1:<端口> 或 http://[::1]:<端口>")
    if not data_dir:
        raise ValueError("本机登录需要指定 Core 数据目录")
    try:
        info = json.loads((Path(data_dir).expanduser() / "core.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError("无法读取本机 Core 的 core.json，请检查数据目录和运行状态") from None
    if (not isinstance(info, dict) or info.get("role") != "serve" or info.get("ready") is not True
            or info.get("stopping") or info.get("port") != target.port):
        raise ValueError("本机 Core 尚未就绪或端口与数据目录不匹配")
    token = info.get("token")
    if not isinstance(token, str) or not token.strip():
        raise ValueError("core.json 缺少本机登录凭据")
    return {"X-Pam-Local": token}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def tunnel_cmd(ssh: str, local_port: int, port: int) -> list[str]:
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ExitOnForwardFailure=yes", "-o", "ControlPath=none",
            "-N", "-L", f"127.0.0.1:{local_port}:127.0.0.1:{port}", ssh]


@contextlib.contextmanager
def core_url(url: str = "", *, ssh: str = "", port: int = 18810, wait_s: float = 20.0) -> Iterator[str]:
    """ssh 给了：开 ssh -L 到那台机器的 127.0.0.1:port，退出时关掉；没给：url 必须是回环，原样给出。"""
    if not ssh:
        yield require_loopback(url)
        return
    lp = free_port()
    proc = subprocess.Popen(tunnel_cmd(ssh, lp, port), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        end = time.monotonic() + wait_s
        while True:
            try:
                socket.create_connection(("127.0.0.1", lp), 0.2).close()
                break
            except OSError:
                if proc.poll() is not None:
                    raise SystemExit(f"ssh 隧道没开起来（ssh {ssh} 退出码 {proc.returncode}）：检查 ssh 别名和免密登录") from None
                if time.monotonic() > end:
                    raise SystemExit(f"ssh 隧道 {wait_s:.0f}s 内没通（{ssh} → 127.0.0.1:{port}）") from None
                time.sleep(0.2)
        yield f"http://127.0.0.1:{lp}"
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()


def monitor_login(port: int, body: dict, expected_core: str) -> dict:
    """在主核本机执行。直连回环，不走代理或重定向，只返回监控设备需要的字段。"""
    headers = local_login_headers(f"http://127.0.0.1:{port}", os.environ.get("PAM_HOME") or "~/.pam")
    with contextlib.closing(http.client.HTTPConnection("127.0.0.1", port, timeout=15)) as conn:
        conn.request("GET", "/v1/health")
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"health HTTP {response.status}")
        health = json.load(response)
        if not health.get("core_id") or (expected_core and health["core_id"] != expected_core):
            raise ValueError("主核身份不匹配")
        conn.request("POST", "/v1/auth/login", json.dumps(body), {**headers, "Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"login HTTP {response.status}")
        result = json.load(response)
    fields = ("access_token", "refresh_token", "expires_in", "core_pub", "host_id", "roster")
    return {"core_id": health["core_id"], **{k: result[k] for k in fields if k in result}}
