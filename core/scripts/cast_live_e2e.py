# 干什么：本机核云电脑（cast 模式：Chromium 新 headless + CDP 画面流）端到端实测，不耗真模型、不碰用户数据：
#   临时 PAM_HOME 起 pam serve（auto 模式，Mac / Windows 上即 cast）→ selfcheck → 脚本化假模型让主 agent 派 browser.browse 打开本地测试页 →
#   连 /v1/browser/screencast 收 JPEG 帧 → 没接管时输入被拒 → takeover → 经画面流点按钮（页面回调本地服务器）→ 键盘输入 + 剪贴板粘贴 / 复制 →
#   地址栏导航 → 点上传框走 file_chooser + /v1/files + set_files → 点下载链接进 browser.file.list → release → 任务收尾。
# 怎么跑：cd core && uv run python scripts/cast_live_e2e.py   （PAM_BROWSER_MODE 不设；输出每一步 OK / FAIL，失败退出码 1）
# 需要：Playwright Chromium 已装（uv run playwright install chromium）
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import aiohttp
from aiohttp import web

sys.path.insert(0, str(Path(__file__).parent))
from mock_llm import MockLLM  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests" / "support"))
import temp_core  # noqa: E402  测试 Familiar 助手（运行环境管理步 8）

ROOT = Path(__file__).resolve().parents[1]
VIEW = (1280, 800)
hits: list[str] = []


def free_port() -> int:
    return temp_core.free_port()


PAGE = """<!doctype html><title>cast-e2e</title><body style="margin:0;font:16px sans-serif">
<button id=b style="position:absolute;left:100px;top:100px;width:200px;height:80px"
  onclick="fetch('/hit/click');document.cookie='cast_login=1; max-age=3600; path=/';document.title='clicked'">点我</button>
<input id=i style="position:absolute;left:100px;top:300px;width:300px;height:30px" oninput="document.title='typed:'+this.value">
<input id=f type=file style="position:absolute;left:100px;top:400px;width:300px;height:30px"
  onchange="fetch('/hit/upload-'+encodeURIComponent(this.files[0].name))">
<a id=d href="/dl/report.txt" download style="position:absolute;left:100px;top:500px;font-size:24px">下载</a>
</body>"""


async def page_server(port: int) -> web.AppRunner:
    async def index(_):
        return web.Response(text=PAGE, content_type="text/html")

    async def hit(req):
        hits.append(req.match_info["what"])
        return web.Response(text="ok")

    async def dl(_):
        return web.Response(body=b"cast e2e download\n", headers={"Content-Disposition": "attachment; filename=report.txt"})

    async def second(_):
        hits.append("nav")
        return web.Response(text="<title>second</title><h1>second</h1>", content_type="text/html")

    a = web.Application()
    a.router.add_get("/", index)
    a.router.add_get("/hit/{what}", hit)
    a.router.add_get("/dl/report.txt", dl)
    a.router.add_get("/second", second)
    r = web.AppRunner(a, access_log=None)
    await r.setup()
    await web.TCPSite(r, "127.0.0.1", port).start()
    return r


class ScriptLLM(MockLLM):
    """主 agent：派一个 browse；浏览器 worker：observe → cooldown（等用户接管）→ report。"""

    def __init__(self, url: str):
        super().__init__(0, ttft_ms=50, token_ms=0, tokens=4)
        self.url, self.browsed = url, False

    def _plan(self, body: dict) -> dict:
        msgs = body.get("messages") or []
        tools = {t["function"]["name"] for t in body.get("tools") or []}
        rf = body.get("response_format")
        if rf or body.get("tool_choice") not in (None, "auto"):
            return super()._plan(body)
        tool_results = [m for m in msgs if m.get("role") == "tool"]
        if "browser__observe" in tools:
            if not tool_results:
                return {"call": ("browser__observe", {"tab": "t1"})}
            if len(tool_results) == 1:
                return {"call": ("browser__cooldown", {"tab": "t1", "seconds": 600})}
            return {"call": ("browser__report", {"status": "completed", "summary": "测试页已打开，用户接管操作过。"})}
        if not self.browsed and msgs and msgs[-1].get("role") == "user":  # 主 agent 的工具是按需加载的：直接点名调用
            self.browsed = True
            return {"call": ("browser__browse", {"task_id": "new", "task": f"打开 {self.url} 等我操作", "url": self.url, "title": "cast e2e"})}
        return {"text": "好的。", "n": 1}


async def viewer_page(ck, base: str, tid: str, tok: str, pport: int) -> None:
    """真浏览器打开 vnc 页（客户端同款 embed=1）：cast.js 画出画面 → pamBrowser.takeover() → 点画布上的按钮 → 地址栏导航。"""
    from urllib.parse import quote

    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        b = await pw.chromium.launch(headless=True)
        try:
            pg = await (await b.new_context(viewport={"width": 1280, "height": 840})).new_page()
            await pg.goto(f"{base}/v1/browser/vnc?task={quote(tid)}&embed=1#access_token={tok}")
            await pg.wait_for_function("() => { const c = document.querySelector('#screen canvas'); return c && c.width > 100; }", timeout=60000)
            ck("vnc 页用 cast 查看器画出画面（没有 noVNC canvas）", await pg.evaluate("document.querySelectorAll('#screen canvas').length") == 1)
            await pg.evaluate("window.pamBrowser.takeover()")
            await pg.wait_for_function("() => [...document.querySelectorAll('#screen form')].some(f => f.parentElement.style.display === 'flex')", timeout=30000)
            await asyncio.sleep(2)  # 视口跟随查看器尺寸后的新帧
            n0 = hits.count("click")
            box = await pg.evaluate("""() => { const c = document.querySelector('#screen canvas'), r = c.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }""")
            # 远端视口 = fit_size(查看器 1280×840) = 1280×840；画布按比例 contain 显示
            rw, rh = 1280, 840
            sc = min(box[2] / rw, box[3] / rh)
            x = box[0] + (box[2] - rw * sc) / 2 + 200 * sc
            y = box[1] + (box[3] - rh * sc) / 2 + 140 * sc
            await pg.mouse.click(x, y)
            for _ in range(40):
                if hits.count("click") > n0:
                    break
                await asyncio.sleep(0.25)
            ck("查看页里点画布 → 远端按钮被点到", hits.count("click") > n0, f"canvas={box}")
            nav0 = hits.count("nav")
            await pg.fill("#screen form input", f"127.0.0.1:{pport}/second")
            await pg.press("#screen form input", "Enter")
            for _ in range(40):
                if hits.count("nav") > nav0:
                    break
                await asyncio.sleep(0.25)
            ck("查看页导航栏输入网址", hits.count("nav") > nav0)
            await pg.click("#screen button[aria-label]")  # ← 后退
            await asyncio.sleep(1)
        finally:
            await b.close()


class Check:
    def __init__(self):
        self.fails = 0

    def __call__(self, name: str, ok: bool, detail: str = "") -> bool:
        print(f"{'OK  ' if ok else 'FAIL'} {name}" + (f"  — {detail}" if detail else ""), flush=True)
        self.fails += 0 if ok else 1
        return ok


async def main() -> int:
    ck = Check()
    pport = free_port()
    pr = await page_server(pport)
    url = f"http://127.0.0.1:{pport}/"
    llm = await ScriptLLM(url).start()
    th = temp_core.make_home("pam-cast-e2e-")  # 假地址 familiar.env、端口、登记
    home, port = th.path, th.port
    (home / "config.toml").write_text(
        f'[[providers]]\nname = "mock"\nbase_url = "http://127.0.0.1:{llm.port}/v1"\ntoken_file = ""\nmodels = ["*"]\n\n'
        '[models]\nchat = "mock-model"\nfallback = []\n\n[models.effort]\n\n[feed]\ninclude_machine_status = false\n', encoding="utf-8")
    env = temp_core.env_for(th, PYTHONPATH=str(ROOT / "src"))  # PAM_* 一律不继承（含 PAM_BROWSER_MODE：要 auto 模式）
    log = open(home / "core.log", "w", encoding="utf-8")
    temp_core.check(home)
    proc = subprocess.Popen([sys.executable, "-m", "pam.cli", "--data-dir", str(home), "serve", "--host", "127.0.0.1", "--port", str(port), "--no-scheduler"],
                            cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, env=env)
    temp_core.register_proc(th, proc.pid)
    base = f"http://127.0.0.1:{port}"
    t0 = time.monotonic()
    try:
        async with aiohttp.ClientSession() as s:
            for _ in range(600):
                try:
                    async with s.get(f"{base}/v1/health") as r:
                        if r.status == 200:
                            break
                except aiohttp.ClientError:
                    pass
                await asyncio.sleep(0.2)
            else:
                ck("Core 启动", False, f"看 {home}/core.log")
                return 1
            tok = (await (await s.post(f"{base}/v1/auth/login", json={"node_id": "cast-e2e", "platform": "web", "display_name": "e2e"})).json())["access_token"]
            H = {"Authorization": f"Bearer {tok}"}
            for _ in range(3):  # 机器很忙时 8 s 预算里起不来 Playwright 驱动会报 unverified（检查超时），重试
                sc = await (await s.get(f"{base}/v1/browser/selfcheck", headers=H)).json()
                if sc["status"] != "unverified":
                    break
            ck("selfcheck verified", sc["status"] == "ok", f"{sc}")

            frames: list[dict] = []
            n = 0
            ws = None

            async def connect():  # 查看页那一段不读这条连接，心跳会超时：之后重连
                nonlocal ws
                if ws is not None:
                    await ws.close()
                frames.clear()
                ws = await s.ws_connect(f"{base.replace('http', 'ws')}/v1/ws")
                await ws.send_json({"type": "hello", "access_token": tok, "last_seq": -1})
                await until(lambda f: f.get("type") == "hello_ok", 10)

            async def until(pred, timeout):
                end = asyncio.get_running_loop().time() + timeout
                i = 0
                while True:
                    while i < len(frames):
                        if pred(frames[i]):
                            return frames[i]
                        i += 1
                    m = await ws.receive(timeout=max(0.1, end - asyncio.get_running_loop().time()))
                    if m.type != aiohttp.WSMsgType.TEXT:
                        raise RuntimeError(f"ws {m.type}")
                    frames.append(json.loads(m.data))

            async def call(method, params=None):
                nonlocal n
                n += 1
                rid = f"r{n}"
                await ws.send_json({"type": "req", "id": rid, "method": method, "params": params or {}})
                f = await until(lambda x: x.get("type") == "res" and x.get("id") == rid, 60)
                if not f["ok"]:
                    raise RuntimeError(f"{method}: {f['error']}")
                return f["result"]

            await connect()
            ctx = await call("computer.context")
            ck("computer.context vnc_available（本机能出实时画面）", ctx["vnc_available"] is True)
            await call("chat.stream", {"text": "帮我打开测试页"})
            card = await until(lambda f: f.get("event") == "delta.presentation" and f["payload"].get("kind") == "browser_task", 120)
            tid = card["payload"]["data"]["browserTask"]["browser_task_id"]
            ck("browse 派出任务卡", bool(tid), tid)
            rec = (await until(lambda f: f.get("event") == "delta.presentation" and f["payload"].get("kind") == "browser_task"
                               and f["payload"]["data"]["browserTask"].get("stream_protocol") == "cdp-screencast"
                               and f["payload"]["data"]["browserTask"].get("steps"), 240))["payload"]["data"]["browserTask"]
            ck("卡片 vnc_available + stream_protocol=cdp-screencast", rec["vnc_available"] is True, f"steps={len(rec['steps'])}")
            att = await call("browser_stream.attach", {"browser_task_id": tid})
            ck("browser_stream.attach protocol=cdp-screencast", att["available"] and att["protocol"] == "cdp-screencast", att["ws_path"])
            page = await (await s.get(f"{base}/v1/browser/vnc?task={tid}")).text()
            js = await s.get(f"{base}/v1/browser/cast.js")
            ck("vnc 页带 cast 查看器", "/v1/browser/cast.js" in page and js.status == 200)

            cast = await s.ws_connect(f"{base.replace('http', 'ws')}{att['ws_path']}&access_token={tok}", max_msg_size=16 * 1024 * 1024)
            got = {"frames": 0, "meta": None, "last": b"", "errors": []}
            new_frame = asyncio.Event()

            async def reader():
                async for m in cast:
                    if m.type == aiohttp.WSMsgType.BINARY:
                        got["frames"] += 1
                        got["last"] = m.data
                        new_frame.set()
                    elif m.type == aiohttp.WSMsgType.TEXT:
                        d = json.loads(m.data)
                        if d.get("t") == "meta":
                            got["meta"] = d
                        else:
                            got["errors"].append(d)

            rd = asyncio.ensure_future(reader())

            async def wait_frame(timeout=30):
                new_frame.clear()
                await asyncio.wait_for(new_frame.wait(), timeout)

            await wait_frame(60)
            ck("收到画面帧（JPEG）", got["last"][:2] == b"\xff\xd8", f"{len(got['last'])} B meta={got['meta']}")
            for _ in range(40):
                if got["meta"] and (got["meta"]["w"], got["meta"]["h"]) == VIEW:
                    break
                await asyncio.sleep(0.25)
            ck("帧尺寸 = 视口 1280×800", bool(got["meta"]) and (got["meta"]["w"], got["meta"]["h"]) == VIEW, f"{got['meta']}")

            def at(x, y):
                return {"x": x / VIEW[0], "y": y / VIEW[1]}

            async def click(x, y):
                await cast.send_str(json.dumps({"t": "mouse", "e": "down", **at(x, y), "button": 0, "clicks": 1}))
                await cast.send_str(json.dumps({"t": "mouse", "e": "up", **at(x, y), "button": 0, "clicks": 1}))

            await click(200, 140)
            await asyncio.sleep(1.5)
            ck("没接管时点击被拒", "click" not in hits and any(e.get("code") == "view_only" for e in got["errors"]))

            to = await call("browser_task.takeover", {"browser_task_id": tid, "viewer": {"width": VIEW[0], "height": VIEW[1]}})
            ck("takeover", to["lease"]["control_owner"] == "user")
            n0 = got["frames"]
            await click(200, 140)
            for _ in range(40):
                if "click" in hits:
                    break
                await asyncio.sleep(0.25)
            ck("接管后经画面流点击：页面回调到达", "click" in hits, f"hits={hits}")
            await asyncio.sleep(1)
            ck("页面变化后有新帧", got["frames"] > n0, f"{n0} → {got['frames']}")
            tabs = (await call("browser_task.tab_list", {"browser_task_id": tid}))["tabs"]
            ck("标题变成 clicked", any(t["title"] == "clicked" for t in tabs), f"{tabs}")

            await click(250, 315)
            for ch in "ab":
                await cast.send_str(json.dumps({"t": "key", "keysym": ord(ch)}))
            await asyncio.sleep(0.8)  # 按键走画面流连接、粘贴走 RPC：先等按键落地
            await call("browser_task.clipboard.paste", {"browser_task_id": tid, "text": "粘贴", "takeover_id": to["lease"]["takeover_id"]})
            await asyncio.sleep(0.8)
            tabs = (await call("browser_task.tab_list", {"browser_task_id": tid}))["tabs"]
            ck("键盘 + 粘贴进输入框", any(t["title"] == "typed:ab粘贴" for t in tabs), f"{tabs}")
            await cast.send_str(json.dumps({"t": "key", "keysym": 0xffe3, "down": True}))  # Ctrl（Mac 上当 ⌘）+A 全选
            await cast.send_str(json.dumps({"t": "key", "keysym": ord("a")}))
            await cast.send_str(json.dumps({"t": "key", "keysym": 0xffe3, "down": False}))
            await asyncio.sleep(0.5)
            cp = await call("browser_task.clipboard.copy", {"browser_task_id": tid, "takeover_id": to["lease"]["takeover_id"]})
            ck("复制回设备（选中文字）", cp["text"] == "ab粘贴", f"{cp}")

            await click(250, 415)  # 上传框
            fc = None
            for _ in range(40):
                fc = (await call("browser_task.get", {"browser_task_id": tid}))["task"].get("file_chooser")
                if fc:
                    break
                await asyncio.sleep(0.25)
            ck("点上传框：卡片出 file_chooser", bool(fc), f"{fc}")
            form = aiohttp.FormData()
            form.add_field("file", b"hello cast\n", filename="mine.txt", content_type="text/plain")
            up = await (await s.post(f"{base}/v1/files", data=form, headers=H)).json()
            fid = up["files"][0]["file_id"]
            r = await call("browser_task.set_files", {"browser_task_id": tid, "file_ids": [fid]})
            for _ in range(40):
                if any(h.startswith("upload-") for h in hits):
                    break
                await asyncio.sleep(0.25)
            ck("文件从设备传进网页", r.get("outcome") == "uploaded" and "upload-mine.txt" in hits, f"{r.get('outcome')} hits={hits}")

            await click(130, 512)  # 下载链接
            files = []
            for _ in range(60):
                files = (await call("browser.file.list", {"browser_task_id": tid}))["files"]
                if files:
                    break
                await asyncio.sleep(0.25)
            ck("网页下载进工作区并可取回", bool(files) and files[0]["name"].endswith("report.txt"), f"{files}")
            if files:
                r = await s.get(f"{base}/v1/browser/file?task={tid}&path={files[0]['workspace_path']}", headers=H)
                ck("GET /v1/browser/file 取回下载", r.status == 200 and (await r.read()) == b"cast e2e download\n")

            await cast.send_str(json.dumps({"t": "nav", "kind": "goto", "url": f"127.0.0.1:{pport}/second"}))
            for _ in range(40):
                if "nav" in hits:
                    break
                await asyncio.sleep(0.25)
            ck("地址栏导航", "nav" in hits, f"errors={got['errors'][-2:]}")
            await cast.send_str(json.dumps({"t": "nav", "kind": "back"}))
            await asyncio.sleep(1.5)
            await viewer_page(ck, base, tid, tok, pport)
            await connect()

            rel = await call("browser_task.release", {"browser_task_id": tid, "takeover_id": to["lease"]["takeover_id"]})
            ck("release 交还 agent", rel["lease"]["control_owner"] == "agent")
            for _ in range(240):
                st = (await call("browser_task.get", {"browser_task_id": tid}))["task"]
                if st["status"] == "completed":
                    break
                await asyncio.sleep(0.5)
            ck("交还后 agent 接着做完", st["status"] == "completed", st["status"])
            await cast.close()
            rd.cancel()
            await call("browser_task.end_and_release", {"browser_task_id": tid})
            prof = home / "browser" / "profiles" / "default.json"
            ck("登录态（cookie）存进默认档案", prof.is_file() and "cast_login" in prof.read_text(encoding="utf-8"))
            await ws.close()
    except Exception as ex:  # noqa: BLE001
        ck("e2e 异常", False, f"{type(ex).__name__}: {ex}（Core 日志 {home}/core.log）")
    finally:
        proc.terminate()
        try:
            proc.wait(30)
        except subprocess.TimeoutExpired:
            proc.kill()
        await llm.stop()
        await pr.cleanup()
        temp_core.release_port(pport)
        temp_core.cleanup(th, keep=bool(ck.fails))  # 全过：先记 host_id 再删；有失败：保留（路径在下面打出来）
    print(f"\n{'全部通过' if not ck.fails else f'{ck.fails} 项失败'}（{time.monotonic() - t0:.0f} s，PAM_HOME={home}）")
    return 1 if ck.fails else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
