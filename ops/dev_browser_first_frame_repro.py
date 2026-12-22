"""N16 复现脚本：同时起 N 个 BrowserRuntime，各自 navigate 一个 data: 页后截图，统计失败。
用法（daheng 上，core 目录）：.venv/bin/python ../ops/dev_browser_first_frame_repro.py 24 [mode]
每个子进程把 Playwright 协议日志（DEBUG=pw:protocol,pw:browser）和 Chromium stderr 写到 $OUT/<i>.log。"""
import asyncio, os, subprocess, sys, tempfile, time
from pathlib import Path

N = int(sys.argv[1]) if len(sys.argv) > 1 else 24
OUT = Path(os.environ.get("OUT", tempfile.mkdtemp(prefix="n16-")))
CHILD = "--child" in sys.argv

async def one(i: int):
    from pam.browser import runtime as R
    from pam.browser.runtime import BrowserRuntime
    R.DISPLAY_BASE, R.VNC_BASE, R.WS_BASE = 400 + i * 4, 20000 + i * 4, 30000 + i * 4  # 每个进程自己的号段（同测试夹具），排除槽位冲突
    if os.environ.get("N16_CHROME_LOG"):
        from playwright.async_api import BrowserType
        orig = BrowserType.launch
        async def launch(self, **kw):
            kw["args"] = [*kw.get("args", []), "--enable-logging=stderr", "--v=0", *os.environ["N16_CHROME_LOG"].split()]
            return await orig(self, **kw)
        BrowserType.launch = launch
    root = Path(tempfile.mkdtemp(prefix=f"n16c{i}-"))
    asyncio.get_running_loop().slow_callback_duration = 0.02
    gaps, stop = [], False
    async def mon():  # 事件循环卡顿监视：start 期间循环线程最长被占多久
        last = time.perf_counter()
        while not stop:
            await asyncio.sleep(0.005); n = time.perf_counter(); gaps.append(n - last - 0.005); last = n
    mt = asyncio.create_task(mon()); await asyncio.sleep(0.05); gaps.clear()
    t0 = time.time()
    rt = await BrowserRuntime.start(f"n16-{i}", root)
    stop = True; await mt
    print(f"LAG {i} start_max_loop_stall={max(gaps)*1000:.0f}ms start={time.time()-t0:.2f}s")
    try:
        await rt.tabs[rt.active].goto("data:text/html,<h1>hello</h1><table><tr><td>a</td></tr></table>", wait_until="domcontentloaded")
        v = os.environ.get("N16_VARIANT", "base")
        pg = rt.tabs[rt.active]
        if v == "raf":
            await pg.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r())))")
        elif v == "raf1":
            await pg.evaluate("() => new Promise(r => requestAnimationFrame(() => r()))")
        elif v == "sleep":
            await asyncio.sleep(2)
        t1 = time.time()
        try:
            await rt.screenshot()
            print(f"OK {i} start={t1-t0:.2f}s")
        except Exception as e:
            print(f"FAIL {i} {str(e).splitlines()[0]}")
            sys.exit(3)
    finally:
        await rt.close()

if CHILD:
    asyncio.run(one(int(sys.argv[sys.argv.index("--child") + 1])))
else:
    OUT.mkdir(parents=True, exist_ok=True)
    ps = []
    for i in range(N):
        env = dict(os.environ, DEBUG="pw:protocol,pw:browser,pw:api")
        f = open(OUT / f"{i}.log", "w", encoding="utf-8")
        ps.append((i, subprocess.Popen([sys.executable, __file__, str(N), "--child", str(i)], stdout=f, stderr=subprocess.STDOUT, env=env), f))
    bad = 0
    for i, p, f in ps:
        rc = p.wait(); f.close()
        bad += rc != 0
    print(f"N={N} fail={bad} out={OUT}")
