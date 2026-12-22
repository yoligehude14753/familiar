# 桌面混合执行验证的实验台：在 Mac 上编排「Mac 本地核（hybrid）+ 另一台机器上的云端核」两个真实 Core 进程，
# 经 ssh 端口转发连接（转发进程都由本脚本自己起、自己按 pid 收，不用 pkill），再用 WS 客户端扮演三个端（Mac 壳 / 手机 / 第三方机器）。
# 用法：由 run_scenarios.py 使用：  lab = await Lab.up(cloud="daheng")  …  await lab.down()
# 依赖：aiohttp；e2e/conftest.py 里的 Client（只 import，不改）；每台机器上同步好的仓库副本（见 README.md）。
from __future__ import annotations

import asyncio
import json
import os
import secrets
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
E2E = REPO / "e2e"
sys.path.insert(0, str(E2E))
sys.path.insert(0, str(REPO / "core" / "tests" / "support"))
sys.path.insert(0, str(REPO / "ops"))
os.environ.setdefault("E2E_URL", "http://127.0.0.1:1")  # conftest 读环境变量；本脚本的 Client 都显式给 url
from conftest import Client, RpcFail  # noqa: E402
import temp_core as tc  # noqa: E402
from core_tunnel import require_loopback  # noqa: E402

OUT = HERE / "out"
MACHINES = {
    "mac": {"kind": "local", "python": os.environ.get("N07_MAC_PYTHON") or str(REPO / "core" / ".venv" / "bin" / "python"), "core": str(REPO / "core"), "ctl": str(HERE / "ctl.py")},
    "daheng": {"kind": "ssh", "host": "daheng", "base": os.environ.get("PAM_E2E_DAHENG_BASE", "~/pam-remote-test/claude-fix-hybrid-s3l"), "py": "core/.venv/bin/python", "win": False},
    "win": {"kind": "ssh", "host": "sunny-far", "base": r"C:\pam-verify\src", "py": r"..\venv\Scripts\python.exe", "win": True,
            "env": {"FAMILIAR_TEST_STATE": r"C:\pam-verify\state", "FAMILIAR_TEST_TMP": r"C:\pam-verify\tmp", "PYTHONUTF8": "1"}, "fixed_port": 18899},
    "sunny": {"kind": "ssh", "host": "sunny-far", "base": r"C:\Users\anyut\pam-n07", "py": r"core\.venv\Scripts\python.exe", "win": True},
}


class Mach:
    def __init__(self, name: str):
        self.name, self.cfg = name, dict(MACHINES[name])
        if self.cfg["kind"] == "ssh" and not self.cfg["win"] and self.cfg["base"].startswith("~"):  # 展开成绝对路径（参数里不能留 $HOME）
            home = subprocess.run(["ssh", self.cfg["host"], "echo $HOME"], capture_output=True, text=True, encoding="utf-8", timeout=60).stdout.strip()
            self.cfg["base"] = home + self.cfg["base"][1:]

    @property
    def local(self) -> bool:
        return self.cfg["kind"] == "local"

    def _argv(self, args: list[str]) -> list[str]:
        c = self.cfg
        if self.local:
            return [c["python"], c["ctl"], *args]
        if c["win"]:  # Windows OpenSSH 默认 shell 是 cmd：cd /d + 双引号参数
            base = c["base"]
            q = " ".join('"' + a.replace('"', '\\"') + '"' for a in args)
            envs = "".join(f'set "{k}={v}" && ' for k, v in c.get("env", {}).items())
            return ["ssh", c["host"], f'cd /d {base} && {envs}{base}\\{c["py"]} e2e\\desk_hybrid\\ctl.py {q}']
        q = " ".join(shlex.quote(a) for a in args)
        idle = f'N07_IDLE_SECONDS={shlex.quote(os.environ["N07_IDLE_SECONDS"])} ' if os.environ.get("N07_IDLE_SECONDS") else ""
        return ["ssh", c["host"], f'cd {c["base"]} && ulimit -n 65536 && {idle}{c["py"]} e2e/desk_hybrid/ctl.py {q}']

    def sync(self) -> None:
        """把 e2e/desk_hybrid 同步到远端副本（核代码由 remote_test.sh / 部署步骤同步；这里只同步本目录的脚本，每次开跑前做一遍）。"""
        if self.local:
            return
        c = self.cfg
        if c["win"]:
            subprocess.run(["scp", "-q", *map(str, HERE.glob("*.py")), f'{c["host"]}:{c["base"].replace(chr(92), "/")}/e2e/desk_hybrid/'], check=True, timeout=300)
        else:
            subprocess.run(["rsync", "-a", "--exclude", "out", "--exclude", "__pycache__", str(HERE) + "/", f'{c["host"]}:{c["base"]}/e2e/desk_hybrid/'], check=True, timeout=300)

    def ctl(self, *args: str, timeout: float = 180):
        r = subprocess.run(self._argv(list(args)), capture_output=True, text=True, encoding="utf-8", timeout=timeout)
        lines = [x for x in r.stdout.strip().splitlines() if x.strip().startswith(("{", "["))]
        if r.returncode or not lines:
            raise RuntimeError(f"{self.name} ctl {args[0]} 失败 rc={r.returncode}\n{r.stdout[-800:]}\n{r.stderr[-800:]}")
        return json.loads(lines[-1])

    def python_args(self) -> list[str]:
        c = self.cfg
        if self.local:
            return ["--python", c["python"], "--core", c["core"]]
        base = c["base"]
        if c["win"]:
            return ["--python", f'{base}\\{c["py"]}', "--core", f"{base}\\core"]
        return ["--python", f'{base}/{c["py"]}', "--core", f"{base}/core"]

    def fetch(self, remote_path: str) -> bytes:
        if self.local:
            return Path(remote_path).read_bytes()
        cmd = f'type "{remote_path}"' if self.cfg["win"] else f"cat {shlex.quote(remote_path)}"
        r = subprocess.run(["ssh", self.cfg["host"], cmd], capture_output=True, timeout=120)
        if r.returncode:
            raise RuntimeError(f"取文件失败 {remote_path}: {r.stderr[-300:]!r}")
        return r.stdout


@dataclass
class Node:
    name: str
    mach: Mach
    home: str
    port: int
    pid: int
    url: str = ""  # 本脚本访问它的地址（远端的经 ssh 转发）
    extra: dict = field(default_factory=dict)

    def export(self, tag: str, sessions: list[str]) -> dict:
        OUT.mkdir(exist_ok=True)
        if self.mach.local:
            dest = OUT / f"{tag}-{self.name}.json"
            self.mach.ctl("export", "--home", self.home, "--out", str(dest), "--sessions", ",".join(sessions))
            return json.loads(dest.read_text(encoding="utf-8"))
        sep = "\\" if self.mach.cfg["win"] else "/"
        remote = f"{self.home}{sep}export-{tag}.json"
        self.mach.ctl("export", "--home", self.home, "--out", remote, "--sessions", ",".join(sessions))
        raw = self.mach.fetch(remote)
        dest = OUT / f"{tag}-{self.name}.json"
        dest.write_bytes(raw)
        return json.loads(raw.decode("utf-8"))

    def logs(self) -> dict:
        return self.mach.ctl("logs", "--home", self.home)

    def sql(self, query: str) -> list[dict]:
        if self.mach.local:  # 本机直接读，不起子进程
            import sqlite3
            db = sqlite3.connect(f"file:{Path(self.home) / 'pam.db'}?mode=ro", uri=True, timeout=30)
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute(query)]
        return self.mach.ctl("sql", "--home", self.home, "--sql", query)  # type: ignore[return-value]

    def search(self, term: str) -> dict:
        return self.mach.ctl("search", "--home", self.home, "--term", term)


class Tunnel:
    """ssh -N -L（reverse=True 时 -R：远端口 → 本机口）：本脚本起、本脚本收（按 pid），断开 / 重连用来模拟「桌面端断网」。
    internal 登录只走这条隧道的本机回环端口（与 ops/core_tunnel.py 同一做法：经 ssh 走 Core 机器的回环，不拿局域网地址免口令登录）；
    这里不用 core_tunnel.core_url，是因为要在场景中途手动断开 / 重连隧道。"""

    def __init__(self, host: str, local_port: int, remote_port: int, reverse: bool = False):
        self.host, self.lp, self.rp, self.reverse = host, local_port, remote_port, reverse
        self.proc: subprocess.Popen | None = None

    def up(self) -> None:
        if self.proc and self.proc.poll() is None:
            return
        self.proc = subprocess.Popen(["ssh", "-N", "-o", "ControlPath=none", "-o", "ControlMaster=no", "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=10", *(["-R", f"{self.rp}:127.0.0.1:{self.lp}"] if self.reverse else ["-L", f"{self.lp}:127.0.0.1:{self.rp}"]), self.host],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.monotonic() + 20
        while time.monotonic() < end:
            if self.proc.poll() is not None:
                raise RuntimeError(f"ssh 转发起不来 {self.host}:{self.rp}")
            if self.reverse:
                time.sleep(2)
                return
            try:
                import socket
                with socket.create_connection(("127.0.0.1", self.lp), timeout=1):
                    return
            except OSError:
                time.sleep(0.3)
        raise RuntimeError("ssh 转发 20 秒内没通")

    def down(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None


class C(Client):
    """测试端：本机回环的内部登录（不进设备表），空口令（Core 默认 auto_login）。"""

    async def login(self) -> None:
        require_loopback(self.url, "测试 Core 地址")  # internal 登录只走本机回环 / ssh 转发（ops/core_tunnel.py 的规矩）
        body = {"passphrase": "", "node_id": self.node_id, "platform": self.platform, "display_name": f"n07-{self.node_id}", "internal": True}
        r = await self.http.post(self.url + "/v1/auth/login", json=body)
        data = await r.json()
        assert r.status == 200, f"登录失败 HTTP {r.status} {data.get('error')}"
        self.token = data["access_token"]


class Lab:
    node_id = "mac-n07"

    def __init__(self, cloud_machine: str, desk: str = "mac"):
        self.cm = Mach(cloud_machine)
        self.mac = Mach(desk)
        self.cloud: Node
        self.local: Node
        self.link_tunnel: Tunnel  # Mac 核 → 云端核（模拟网络）
        self.phone_tunnel: Tunnel  # 第三个端 → 云端核（始终在）
        self.desk_tunnel: Tunnel | None  # 编排端 → 远端桌面核（桌面端不在本机时）
        self.reach_tunnel: Tunnel | None  # 远端桌面机 → 编排端的 link_tunnel 口（桌面端不在本机时）
        self.http: aiohttp.ClientSession
        self.clients: list[C] = []

    @classmethod
    async def up(cls, cloud: str = "daheng", desk: str = "mac") -> "Lab":
        lab = cls(cloud, desk)
        lab.cloud = lab.local = lab.link_tunnel = lab.phone_tunnel = lab.desk_tunnel = lab.reach_tunnel = None
        lab.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120))
        try:
            lab.cm.sync()
            key = secrets.token_hex(32)
            info = lab.cm.ctl("new", "--role", "cloud", "--node-id", lab.node_id, "--key", key, *lab.cm.python_args(), "--tag", "cloud")
            lab.cloud = Node("cloud", lab.cm, info["home"], info["port"], info["pid"], extra=info)
            host = lab.cm.cfg.get("host", "")
            lp1, lp2 = tc.free_port(), tc.free_port()
            lab.link_tunnel, lab.phone_tunnel = Tunnel(host, lp1, lab.cloud.port), Tunnel(host, lp2, lab.cloud.port)
            lab.link_tunnel.up()
            lab.phone_tunnel.up()
            lab.cloud.url = f"http://127.0.0.1:{lp2}"
            fixed = lab.mac.cfg.get("fixed_port", 0)
            cloud_url = f"http://127.0.0.1:{lp1}"
            if not lab.mac.local:
                lab.mac.sync()
                rp = tc.free_port()
                lab.reach_tunnel = Tunnel(lab.mac.cfg["host"], lp1, rp, reverse=True)
                lab.reach_tunnel.up()
                cloud_url = f"http://127.0.0.1:{rp}"
            info = lab.mac.ctl("new", "--role", "local", "--node-id", lab.node_id, "--key", key, *lab.mac.python_args(),
                               "--cloud-url", cloud_url, "--tag", "mac", "--port", str(fixed))
            url = f"http://127.0.0.1:{info['port']}"
            if not lab.mac.local:
                lp3 = tc.free_port()
                lab.desk_tunnel = Tunnel(lab.mac.cfg["host"], lp3, info["port"])
                lab.desk_tunnel.up()
                url = f"http://127.0.0.1:{lp3}"
            lab.local = Node("mac", lab.mac, info["home"], info["port"], info["pid"], url=url, extra=info)
        except BaseException:
            await lab.down()
            raise
        return lab

    async def client(self, node: Node, node_id: str, platform: str) -> C:
        c = C(self.http, node_id, platform, url=node.url)
        await c.login()
        await c.connect()
        self.clients.append(c)
        return c

    async def desktop(self, method: str, params: dict | None = None) -> dict:
        r = await self.http.post(self.local.url + "/v1/desktop", json={"method": method, "params": params or {}})
        data = await r.json()
        if r.status != 200:
            raise RuntimeError(f"{method} HTTP {r.status} {data}")
        return data

    async def down(self, keep: bool = False) -> dict:
        res = {}
        for c in self.clients:
            try:
                await c.close()
            except Exception:  # noqa: BLE001
                pass
        await self.http.close()
        for t in (self.link_tunnel, self.phone_tunnel, self.desk_tunnel, self.reach_tunnel):
            if t:
                t.down()
                tc.release_port(t.lp)
        if keep:
            return {"kept": [n.home for n in (self.local, self.cloud) if n]}
        for n in (self.local, self.cloud):
            if n is None:
                continue
            try:
                n.mach.ctl("stop", "--home", n.home)
                res[n.name] = n.mach.ctl("down", "--home", n.home)
            except Exception as e:  # noqa: BLE001
                res[n.name] = {"error": str(e)[:300]}
        return res
