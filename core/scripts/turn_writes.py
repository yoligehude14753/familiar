#!/usr/bin/env python3
# 用法：cd core && PYTHONPATH=src:tests python scripts/turn_writes.py <label> [轮数]
# 数一轮 chat.stream 里每个属主函数各开了几次写事务（DB.write 的进入次数，嵌套并进外层的不算），按「属主函数 ← 上一层」聚合。
# 进程内 App + 假模型（零延迟），只数写库、不计时。稳定线和集成线各跑一次对比。
import asyncio, collections, os, sys, tempfile, threading
from pathlib import Path

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.update(PAM_DEV_PROVIDERS="1", PAM_ASR_AUTOSTAGE="0")
label = sys.argv[1]
N = int(sys.argv[2]) if len(sys.argv) > 2 else 10

from conftest import FakeLLM  # noqa: E402
from pam.store import db as dbmod  # noqa: E402
from pam.app import App  # noqa: E402
from pam.conf.config import load_config  # noqa: E402
from pam.entry.rpc import Rpc  # noqa: E402

try:
    from pam.turn import vet
    vet.DEFAULTS["enabled"] = False
except Exception:  # noqa: BLE001
    pass

COUNT: collections.Counter = collections.Counter()
ARMED = False
_orig = dbmod.DB.write


def _site() -> str:
    f = sys._getframe(2)
    names = []
    while f is not None and len(names) < 2:
        fn = f.f_code.co_filename
        if fn != dbmod.__file__ and not fn.endswith(("contextlib.py", "asyncio/events.py", "threading.py")):
            short = fn.rsplit("/src/", 1)[-1] if "/src/" in fn else fn.rsplit("/", 1)[-1]
            names.append(f"{short}:{f.f_code.co_name}")
        f = f.f_back
    return " <- ".join(names) or "?"


def counting_write(self):
    if ARMED:
        COUNT[("" if not self.conn.in_transaction else "(嵌套) ") + _site()] += 1
    return _orig(self)


dbmod.DB.write = counting_write


async def main():
    global ARMED
    d = Path(tempfile.mkdtemp(prefix="pam-wr-"))
    cfg = load_config(d / "pam")
    cfg.include_machine_status = False
    cfg.relay_auto = False
    llm = FakeLLM()
    llm.responder = lambda m, role, tools: "好的，这是一条模拟回复。" * 3
    app = App(cfg, llm=llm)
    llm.ledger = getattr(app, "ledger", None)
    app.init()
    jobs = []
    r = Rpc(app, background=lambda c: jobs.append(asyncio.ensure_future(c)) or jobs[-1])

    async def one(i, **kw):
        res = await r.call("chat.stream", {"text": f"第{i}轮", **kw})
        await asyncio.sleep(0.005)
        while app.agent.busy(kw.get("session_id") or "main") and not kw.get("side"):
            await asyncio.sleep(0.002)
        await asyncio.sleep(0.3)
        return res

    for i in range(3):
        await one(i)
    await asyncio.sleep(0.5)

    def report(tag, n):
        global COUNT
        total = sum(COUNT.values())
        outer = sum(v for k, v in COUNT.items() if not k.startswith("(嵌套)"))
        print(f"[{label}] {tag}: turns={n} 写库进入 {total / n:.1f}/轮（其中独立事务 {outer / n:.1f}）")
        for site, c in COUNT.most_common(30):
            print(f"  {c / n:5.1f}/轮  {site}")
        COUNT = collections.Counter()
        sys.stdout.flush()

    ARMED = True
    for i in range(N):
        await one(i + 10)
    ARMED = False
    report("主会话", N)
    ARMED = True
    sids = []
    for i in range(N):
        res = await one(i + 100, side=True)
        sids.append((res or {}).get("session_id"))
    ARMED = False
    report("侧聊（每轮新会话）", N)
    sid = sids[0]
    if sid:
        ARMED = True
        for i in range(N):
            await one(i + 200, side=True, session_id=sid)
        ARMED = False
        report("侧聊（同一会话续聊）", N)
    os._exit(0)


asyncio.run(main())
