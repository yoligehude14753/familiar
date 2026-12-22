# 临时 Core：独立数据目录 + 空闲端口，`python -m pam.cli serve` 子进程；provider 只有假模型（fake_model.py），其余都是真的
# （真表、真调度、真模型门、真 WS 协议）。只杀自己起的进程，用完删数据目录（PE_KEEP=1 保留，看 serve.log）。
# 选端口 / 建数据目录 / 假地址 / 删前记 host_id / 只清自己登记的 —— 都在测试 Familiar 助手 core/tests/support/temp_core.py（运行环境管理步 8）。
from __future__ import annotations

import asyncio
import json
import os
import secrets
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

import aiohttp

ROOT = Path(__file__).resolve().parents[2]
CORE_SRC, DIARY_SRC = ROOT / "core" / "src", ROOT / "diary" / "src"
sys.path.insert(0, str(ROOT / "core" / "tests" / "support"))
import temp_core  # noqa: E402

PHONE = "phone-e2e"

def free_port() -> int:
    """并行跑时每个 worker 一段互不重叠的端口，线上口永远不选（都在助手里）。"""
    return temp_core.free_port()


class RpcFail(Exception):
    pass


class Conn:
    """一条 WS 连接：登录、hello、req/res、收事件（同 e2e/mvp/run_core_b.py 的 Conn）。"""

    def __init__(self, http: aiohttp.ClientSession, url: str, password: str, node_id: str, platform: str):
        self.http, self.url, self.password, self.node_id, self.platform = http, url.rstrip("/"), password, node_id, platform
        self.token, self.ws, self.frames, self.hello = "", None, [], {}
        self._cond, self._reader, self._n = asyncio.Condition(), None, 0

    async def login(self) -> None:
        body = {"passphrase": self.password, "node_id": self.node_id, "platform": self.platform, "display_name": "测试手机"}
        async with self.http.post(self.url + "/v1/auth/login", json=body) as r:
            data = await r.json(content_type=None)
            if r.status != 200:
                raise RpcFail(f"登录失败 HTTP {r.status} {data.get('error')}")
            self.token = data["access_token"]

    async def connect(self) -> dict:
        self.ws = await self.http.ws_connect(self.url.replace("http", "ws", 1) + "/v1/ws", heartbeat=20)
        await self.ws.send_json({"type": "hello", "connection_role": "control", "access_token": self.token, "node_id": self.node_id, "platform": self.platform, "last_seq": 0})
        self.frames = []
        self._reader = asyncio.ensure_future(self._read())
        self.hello = await self.wait(lambda f: f.get("type") in ("hello_ok", "error"), 15)
        if self.hello["type"] != "hello_ok":
            raise RpcFail(f"hello 失败：{self.hello}")
        return self.hello

    async def close(self) -> None:
        if self.ws and not self.ws.closed:
            await self.ws.close()
        if self._reader:
            await asyncio.wait({self._reader}, timeout=5)

    async def _read(self) -> None:
        try:
            async for m in self.ws:
                if m.type != aiohttp.WSMsgType.TEXT:
                    continue
                async with self._cond:
                    self.frames.append(json.loads(m.data))
                    self._cond.notify_all()
        finally:
            async with self._cond:
                self._cond.notify_all()

    async def wait(self, pred: Callable[[dict], bool], timeout: float, start: int = 0) -> dict:
        end, i = time.monotonic() + timeout, start
        async with self._cond:
            while True:
                while i < len(self.frames):
                    f = self.frames[i]
                    i += 1
                    if pred(f):
                        return f
                left = end - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"{timeout:.0f}s 内没等到；最近帧：{[f.get('event') or f.get('type') for f in self.frames[-8:]]}")
                if self.ws.closed and i >= len(self.frames):
                    raise ConnectionError(f"连接已关闭 code={self.ws.close_code}")
                try:
                    await asyncio.wait_for(self._cond.wait(), left)
                except asyncio.TimeoutError:
                    pass

    def events(self, name: str) -> list[dict]:
        return [f.get("payload") or {} for f in self.frames if f.get("type") == "event" and f.get("event") == name]

    async def req(self, method: str, params: dict | None = None, timeout: float = 60) -> Any:
        self._n += 1
        rid, start = f"pe-{self._n}", len(self.frames)
        await self.ws.send_json({"type": "req", "id": rid, "method": method, "params": params or {}})
        res = await self.wait(lambda f: f.get("type") == "res" and f.get("id") == rid, timeout, start)
        if not res["ok"]:
            err = res.get("error") or {}
            raise RpcFail(f"{method} 失败：{err.get('code')} {err.get('message')}")
        return res["result"]


class TempCore:
    def __init__(self, model_url: str, python: str | None = None):
        self.model_url, self.py = model_url, python or sys.executable
        self.home = temp_core.make_home("pam-pro-e2e-")  # 假地址 familiar.env、端口、登记都在这里
        self.dir, self.port = self.home.path, self.home.port
        self.url = f"http://127.0.0.1:{self.port}"
        self.proc: subprocess.Popen | None = None
        self.password = secrets.token_urlsafe(18)
        self.core_id = "pro-e2e-" + self.dir.name.rsplit("-", 1)[-1]
        self.http: aiohttp.ClientSession | None = None
        self.phone: Conn | None = None
        self.published: list = []

    # ---------- 进程 ----------
    def env(self) -> dict:
        return temp_core.env_for(self.home, PYTHONPATH=f"{CORE_SRC}{os.pathsep}{DIARY_SRC}", PAM_MIN_DISK_GB="0", PAM_DISK_TIERS="0",
                                 PAM__ENGINES__AUTOSETUP="false", PAM_ASR_AUTOSTAGE="0")

    def _cli(self, *args: str, stdin: str | None = None) -> None:
        subprocess.run([self.py, "-m", "pam.cli", *args], env=self.env(), cwd=ROOT / "core", input=stdin, text=True, check=True,
                       stdout=subprocess.DEVNULL, timeout=120, encoding="utf-8", errors="replace")

    def init(self) -> None:
        from pam.conf.config import ROLES

        models = "\n".join(f'{r} = "fake-model"' for r in ROLES)
        (self.dir / "config.toml").write_text(
            f'[[providers]]\nname = "fake"\nbase_url = "{self.model_url}"\ntoken_file = ""\nmodels = ["*"]\n\n'
            f'[models]\n{models}\nfallback = []\n\n[structured_output]\n\n[model_options]\n\n'
            f'[locale]\nlanguage = "zh"\n\n[gateway]\nhosts = ["127.0.0.1"]\nport = {self.port}\ncore_id = "{self.core_id}"\n', encoding="utf-8")
        self._cli("init")
        self._cli("owner", "set-passphrase", "--stdin", stdin=self.password + "\n")
        self.policy()

    def policy(self, debounce: float = 2, quiet: tuple[str, str] | None = None) -> None:
        """新消息去抖默认 2 秒（线上 15 秒：同一会话连着几句照样并成一批，用例不用等那么久）；安静时段默认关，安静时段用例自己开。
        运行时覆盖 policies/proactive.toml（热改：Core 每次取参数按 mtime 复查）。quiet = (起, 止) 打开安静时段。"""
        f = self.dir / "design" / "policies" / "proactive.toml"
        f.parent.mkdir(parents=True, exist_ok=True)
        q = f'enabled = true\nstart = "{quiet[0]}"\nend = "{quiet[1]}"\n' if quiet else "enabled = false\n"
        f.write_text(f"[triggers]\nevent_debounce_seconds = {debounce}\n[quiet_hours]\nlearn = false\n{q}", encoding="utf-8")
        st = f.stat()
        os.utime(f, (st.st_atime, st.st_mtime + 2))

    async def start(self) -> None:
        log = open(self.dir / "serve.log", "ab")
        temp_core.check(self.dir)  # 带真地址的目录不许起
        self.proc = subprocess.Popen([self.py, "-m", "pam.cli", "serve", "--host", "127.0.0.1", "--port", str(self.port)], env=self.env(),
                                     cwd=ROOT / "core", stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        temp_core.register_proc(self.home, self.proc.pid)
        end = time.monotonic() + 90
        async with aiohttp.ClientSession() as s:
            while time.monotonic() < end:
                if self.proc.poll() is not None:
                    raise RuntimeError(f"临时 Core 起不来（退出码 {self.proc.returncode}）：\n{self.tail()}")
                try:
                    async with s.get(self.url + "/v1/health", timeout=aiohttp.ClientTimeout(total=2)) as r:
                        if r.status == 200:
                            cid = (await r.json(content_type=None)).get("core_id")
                            if cid != self.core_id:
                                raise RuntimeError(f"端口 {self.port} 上答话的不是这台临时 Core（{cid}）")
                            break
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    pass
                await asyncio.sleep(0.3)
            else:
                raise RuntimeError(f"临时 Core 90 秒没就绪：\n{self.tail()}")
        self.http = aiohttp.ClientSession()
        self.phone = Conn(self.http, self.url, self.password, PHONE, "android")
        await self.phone.login()
        await self.phone.connect()
        await self.phone.req("node.register", {"node_id": PHONE, "display_name": "测试手机", "platform": "android", "commands": [], "state": "foreground"})

    async def stop(self, hard: bool = False) -> None:
        if self.phone:
            try:
                await self.phone.close()
            except Exception:  # noqa: BLE001
                pass
            self.phone = None
        if self.http:
            await self.http.close()
            self.http = None
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGKILL if hard else signal.SIGINT)
            for _ in range(60):
                if self.proc.poll() is not None:
                    break
                await asyncio.sleep(0.5)
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait(10)
        self.proc = None

    async def restart(self, hard: bool = True) -> None:
        await self.stop(hard=hard)
        await self.start()

    def cleanup(self) -> None:
        temp_core.cleanup(self.home)  # PE_KEEP=1 保留；否则先记 host_id 再删，只停自己登记的进程

    def tail(self, n: int = 40) -> str:
        try:
            return "\n".join((self.dir / "serve.log").read_text(errors="replace", encoding="utf-8").splitlines()[-n:])
        except OSError:
            return ""

    def diag(self) -> str:
        """用例失败时打出来：这台临时 Core 里的触发、卡、工作单（都是用例造的假数据）。"""
        out = ["[上报回执]"] + [f"  {r}" for r in self.published]
        for title, sql in (("观察", "SELECT id, source, kind, event_class, observed_at, created_at FROM observations ORDER BY created_at"),
                           ("event.in", "SELECT COUNT(*) AS n, MIN(ts) AS first FROM events WHERE type='event.in'"),
                           ("触发", "SELECT trigger_id, kind, status, substr(reason,1,90) AS reason, created_at, handled_at FROM proactive_triggers ORDER BY created_at"),
                           ("卡", "SELECT item_id, exit, status, topic, substr(seen,1,40) AS seen, message_id, created_at FROM proactive_exits ORDER BY created_at"),
                           ("工作单", "SELECT * FROM proactive_work ORDER BY created_at")):
            try:
                rows = self.rows(sql)
            except sqlite3.Error as e:
                rows = [{"err": str(e)}]
            out.append(f"[{title}]")
            out += [f"  {r}" for r in rows]
        return "\n".join(out)

    # ---------- 读这台临时 Core 自己的库（只读）----------
    def rows(self, sql: str, args: tuple = ()) -> list[dict]:
        c = sqlite3.connect(f"file:{self.dir / 'pam.db'}?mode=ro", uri=True, timeout=10)
        c.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in c.execute(sql, args)]
        finally:
            c.close()

    # ---------- 手机通知 / 主聊天 ----------
    async def notify(self, who: str, text: str, n: int = 0) -> dict:
        """手机上一条微信通知，走真上报路径 device.data.publish。"""
        t = time.time()
        iso = time.strftime("%Y-%m-%dT%H:%M:%S+08:00", time.localtime(t))
        item = {"key": f"0|com.tencent.mm|{who}|{n or int(t * 1000)}", "package": "com.tencent.mm", "app_name": "微信", "title": who, "text": text,
                "conversation": who, "is_group": False, "messages": [{"sender": who, "text": text, "timestamp_local": iso}], "category": "msg",
                "ongoing": False, "posted_at": iso, "actions": [], "can_reply": True}
        r = await self.phone.req("device.data.publish", {"device_id": PHONE, "source": "notifications", "items": [item]})
        self.published.append(r)
        return r

    async def history(self, **p) -> list[dict]:
        return (await self.phone.req("chat.history", {"limit": 200, **p}))["messages"]

    async def cards(self) -> list[dict]:
        """主聊天里看得见的主动卡：[{pos, message_id, presentation_id, item}]，pos = 这条消息在可见消息里的位置（越大越新）。"""
        out = []
        for i, m in enumerate(await self.history()):
            for p in m.get("presentations") or []:
                if p.get("kind") != "proactive_card":
                    continue
                for it in (p.get("data") or {}).get("items") or []:
                    out.append({"pos": i, "message_id": m.get("message_id"), "presentation_id": p.get("presentation_id"), "item": it})
        return out

    async def last_pos(self) -> int:
        return len(await self.history()) - 1
