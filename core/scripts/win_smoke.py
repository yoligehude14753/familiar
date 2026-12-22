# Core 启动冒烟（主要给 Windows 用：CI 全在 Mac 上，Windows 只能在真机上手动跑）。
# 照 Windows 客户端「在这台电脑上运行」的做法：全新临时数据目录 → pam.conf.deploy_config 写 win-solo 配置 → pam serve 只听 127.0.0.1 →
# 等 /v1/health → 免口令登录 → WS hello → chat.stream 发一句（没配模型也行，看到回合开始 / 报没有模型就算到了调模型那一步）→
# 正常停止（Windows 发 CTRL_BREAK，POSIX 发 SIGTERM）→ 再启动、再登录 → 像客户端那样强制结束（Windows taskkill /F）→ 再启动 → 停止。
# 每次启动的日志里出现 Traceback 就算失败。成功最后一行输出 WIN SMOKE OK，失败非零退出。
# 用法（在 core/ 目录，用装好依赖的那个 Python）：
#   Windows：set PYTHONPATH=<仓库>\core\src;<仓库>\diary\src  然后用装好依赖的环境（core_env.py ensure 打印的那个 python，
#            或 uv sync 出来的 venv）跑  <python.exe> scripts\win_smoke.py --port 18977
#   Mac / Linux：uv run python scripts/win_smoke.py --port 18977
# 选项：--data-dir 指定数据目录（默认新建临时目录，跑完删掉；--keep 保留）；--no-utf8 不设 PYTHONUTF8（只靠 -X utf8，验证 -I 等场景下也是 UTF-8）；--bare 连 -X utf8 也不带（console script `pam` / 手敲 python -m pam.cli 的样子，验证全靠显式 encoding 也能起、日志中文不乱码）。
# 环境默认补 PAM__ENGINES__AUTOSETUP=false（不让测试 Core 接管本机真实模型引擎）；调用方显式设了别的值才保留。
# 不连任何外部 Core，不下载 Chromium（PAM_BROWSER_AUTOINSTALL=0），Playwright 浏览器目录指到数据目录里。
from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

WINDOWS = sys.platform == "win32"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests" / "support"))
import temp_core  # noqa: E402  测试 Familiar 助手（运行环境管理步 8）；只用标准库，Windows 上也能跑

PY_FLAGS = ["-X", "utf8"]  # 同 windows/src/local-core.ts：Python 一律 UTF-8 模式
NODE = "win-solo"


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def core_env(data: Path, port: int, utf8: bool) -> dict:
    env = temp_core.env_for(data)  # PAM_* 一律不继承（含 PAM_HA_CONFIG），再放 PAM_HOME；地址在 familiar.env（假地址）
    env.update({"PAM_NODE_ID": NODE, "PAM_STANDALONE": "1", "PAM_PORT": str(port),
                "PAM_BROWSER_AUTOINSTALL": "0", "PLAYWRIGHT_BROWSERS_PATH": str(data / "ms-playwright")})
    env.setdefault("PAM__ENGINES__AUTOSETUP", "false")  # 禁用本机引擎发现：调用者不用记得
    env.pop("PYTHONUTF8", None)
    if utf8:
        env["PYTHONUTF8"] = "1"
    return env


def pam_argv(*args: str) -> list[str]:
    return [sys.executable, *PY_FLAGS, "-m", "pam.cli", *args]  # 同 windows/src/local-core.ts serveCommand


def health(port: int) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/health", timeout=3) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None


class Core:
    def __init__(self, data: Path, port: int, env: dict, n: int):
        self.data, self.port, self.env = data, port, env
        self.log = data / f"smoke-serve-{n}.log"
        self.proc: subprocess.Popen | None = None

    def start(self, timeout: float) -> None:
        # Windows：自成进程组、和本脚本共用控制台，CTRL_BREAK 才送得到（正常停止）
        kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {"start_new_session": True}
        with open(self.log, "wb") as out:
            self.proc = subprocess.Popen(pam_argv("serve", "--host", "127.0.0.1", "--port", str(self.port)), env=self.env,
                                         stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, **kw)
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if self.proc.poll() is not None:
                raise SystemExit(f"Core 启动后退出了（退出码 {self.proc.returncode}），日志 {self.log}：\n{self.tail()}")
            h = health(self.port)
            if h and h.get("ok") and h.get("role") == "primary":
                log(f"健康检查通过：{time.monotonic() - t0:.1f}s pid={self.proc.pid} core_id={h.get('core_id')} auto_login={h.get('auto_login')}")
                return
            time.sleep(0.5)
        raise SystemExit(f"Core {timeout:.0f}s 内没有就绪，日志 {self.log}：\n{self.tail()}")

    def stop(self, force: bool, timeout: float = 30) -> int | None:
        p = self.proc
        assert p is not None
        if force:  # 客户端停本机核的方式（windows/src/local-core.ts kill）
            if WINDOWS:
                subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
            else:
                os.killpg(p.pid, signal.SIGKILL)
        elif WINDOWS:
            p.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            p.send_signal(signal.SIGTERM)
        try:
            code = p.wait(timeout)
        except subprocess.TimeoutExpired:
            raise SystemExit(f"Core {timeout:.0f}s 内没有退出，日志 {self.log}：\n{self.tail()}") from None
        for _ in range(40):  # 端口放开
            if health(self.port) is None:
                break
            time.sleep(0.25)
        log(f"已停止（{'强制结束' if force else '正常停止'}），退出码 {code}")
        return code

    def tail(self, n: int = 40) -> str:
        try:
            return "\n".join(self.log.read_text(encoding="utf-8", errors="replace").splitlines()[-n:])
        except OSError:
            return ""

    def check_log(self) -> None:
        text = self.log.read_text(encoding="utf-8", errors="strict")  # 不是 UTF-8 会在这里报错：日志编码不对
        if "Traceback (most recent call last)" in text:
            raise SystemExit(f"日志里有异常栈：{self.log}\n{self.tail(60)}")


async def flow(port: int, text: str, timeout: float) -> None:
    import aiohttp

    base = f"http://127.0.0.1:{port}"
    async with aiohttp.ClientSession(trust_env=False) as s:
        r = await s.post(base + "/v1/auth/login", json={"passphrase": "", "node_id": "win-smoke", "platform": "web", "display_name": "win_smoke"})
        tok = await r.json()
        assert r.status == 200 and tok.get("access_token"), f"登录失败 {r.status} {tok.get('error') if isinstance(tok, dict) else ''}"
        log(f"登录成功 owner_id={tok.get('owner_id')}")
        ws = await s.ws_connect(base.replace("http", "ws", 1) + "/v1/ws")
        # hello 必须声明 stream_modes: v2：聊天读者不带它会被 store/stream_v2.py 的 check_hello 判 client_too_old
        # （12-10 流式重写后加的，只有 control 连接与 Core 互联免）；这里就是网页读者，与 windows/src 的 WS 握手同一份声明。
        await ws.send_json({"type": "hello", "access_token": tok["access_token"], "node_id": "win-smoke", "platform": "web", "last_seq": 0, "stream_modes": ["v2"]})
        frames: list[dict] = []

        async def until(pred, wait):
            end = time.monotonic() + wait
            while True:
                for f in frames:
                    if pred(f):
                        return f
                left = end - time.monotonic()
                if left <= 0:
                    raise SystemExit(f"等不到期望的帧；最近：{[f.get('event') or f.get('type') for f in frames][-12:]}")
                m = await ws.receive(timeout=left)
                if m.type != aiohttp.WSMsgType.TEXT:
                    raise SystemExit(f"WS 断开：{m.type}")
                frames.append(json.loads(m.data))

        hello = await until(lambda f: f.get("type") in ("hello_ok", "error"), 15)
        assert hello["type"] == "hello_ok", hello
        log("WS hello_ok")
        await ws.send_json({"type": "req", "id": "r1", "method": "chat.stream", "params": {"text": text}})
        res = await until(lambda f: f.get("type") == "res" and f.get("id") == "r1", 30)
        if not res.get("ok"):
            log(f"chat.stream 被拒：{res.get('error')}（没配模型时也算走到了调模型这一步）")
        else:
            sid = res["result"]["session_id"]
            ev = await until(lambda f: f.get("type") == "event" and (f.get("payload") or {}).get("session_id") == sid
                             and str(f.get("event", "")).startswith("delta."), timeout)
            log(f"chat.stream 已受理 session={sid}，回合事件 {ev.get('event')}")
            done = [f for f in frames if f.get("event") == "delta.turn_done" and f["payload"].get("session_id") == sid]
            if not done:
                try:
                    done = [await until(lambda f: f.get("event") == "delta.turn_done" and f["payload"].get("session_id") == sid, timeout)]
                except SystemExit:
                    done = []
            if done:
                p = done[0]["payload"]
                log(f"回合结束 status={p.get('status')} error={str(p.get('error') or '')[:120]}")
        await ws.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18977)
    ap.add_argument("--data-dir")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--no-utf8", action="store_true")
    ap.add_argument("--bare", action="store_true", help="不带 -X utf8、也不设 PYTHONUTF8")
    ap.add_argument("--text", default="你好，用一句话介绍你自己。")
    ap.add_argument("--start-timeout", type=float, default=120)
    ap.add_argument("--turn-timeout", type=float, default=60)
    a = ap.parse_args()
    if health(a.port) is not None:
        raise SystemExit(f"127.0.0.1:{a.port} 上已经有服务，换一个 --port")
    if a.port in temp_core.online_ports():
        raise SystemExit(f"端口 {a.port} 是线上口，换一个 --port")
    th = temp_core.make_home("pam-smoke-", home=a.data_dir, port=a.port)  # 假地址 familiar.env + 标记 + 登记；--data-dir 给的目录只标记、不删
    data = th.path
    if a.bare:
        PY_FLAGS.clear()
        a.no_utf8 = True
    env = core_env(data, a.port, utf8=not a.no_utf8)
    log(f"平台 {sys.platform}，Python {sys.version.split()[0]}，数据目录 {data}，端口 {a.port}，PYTHONUTF8={'1' if not a.no_utf8 else '未设'}")
    try:
        r = subprocess.run([sys.executable, *PY_FLAGS, "-m", "pam.conf.deploy_config", NODE, "--config", str(data / "config.toml"), "--port", str(a.port)],
                           env=env, capture_output=True, timeout=120)
        if r.returncode != 0:
            raise SystemExit(f"deploy_config 失败（{r.returncode}）：{r.stdout.decode('utf-8', 'replace')}{r.stderr.decode('utf-8', 'replace')}")
        log("deploy_config 写好 config.toml")
        temp_core.check(data)  # 带真地址的不许起
        n = 0
        for stop_force in (False, True, False):
            n += 1
            c = Core(data, a.port, env, n)
            c.start(a.start_timeout)
            asyncio.run(flow(a.port, a.text, a.turn_timeout))
            c.stop(force=stop_force)
            c.check_log()
        log(f"三轮启动 / 登录 / 发消息 / 停止都过了；日志 {data}")
        print("WIN SMOKE OK", flush=True)
        return 0
    finally:
        temp_core.release_port(a.port)
        temp_core.cleanup(th, keep=bool(a.keep or a.data_dir))  # 先记 host_id 再删；--keep / --data-dir 保留


if __name__ == "__main__":
    sys.exit(main())
