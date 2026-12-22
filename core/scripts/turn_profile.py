#!/usr/bin/env python3
# 用法：cd core && PYTHONPATH=src:tests python scripts/turn_profile.py <label> [轮数]
# 一次插桩 profile：进程内 App + 假模型（零延迟），连发 N 轮 chat.stream，量每轮 Core 自身耗时并 cProfile 事件循环线程。
import asyncio, cProfile, io, os, pstats, sys, tempfile, time
from pathlib import Path

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.update(PAM_DEV_PROVIDERS="1", PAM_ASR_AUTOSTAGE="0")
N = int(sys.argv[2]) if len(sys.argv) > 2 else 30
label = sys.argv[1]

from conftest import FakeLLM  # noqa: E402
from pam.app import App  # noqa: E402
from pam.conf.config import load_config  # noqa: E402
from pam.entry.rpc import Rpc  # noqa: E402

try:
    from pam.turn import vet
    vet.DEFAULTS["enabled"] = False
except Exception:  # noqa: BLE001
    pass


async def main():
    d = Path(tempfile.mkdtemp(prefix="pam-prof-"))
    cfg = load_config(d / "pam")
    cfg.include_machine_status = False
    cfg.relay_auto = False
    llm = FakeLLM()
    llm.responder = lambda m, role, tools: "好的，这是一条模拟回复。" * 3
    t0 = time.perf_counter()
    app = App(cfg, llm=llm)
    llm.ledger = getattr(app, "ledger", None)
    app.init()
    init_s = time.perf_counter() - t0
    jobs = []
    r = Rpc(app, background=lambda c: jobs.append(asyncio.ensure_future(c)) or jobs[-1])

    async def one(i):
        t = time.perf_counter()
        await r.call("chat.stream", {"text": f"第{i}轮"})
        await asyncio.sleep(0.005)
        while app.agent.busy("main"):
            await asyncio.sleep(0.002)
        return (time.perf_counter() - t) * 1000

    for i in range(3):
        await one(i)  # 预热
    pr = cProfile.Profile()
    ts = []
    pr.enable()
    for i in range(N):
        ts.append(await one(i + 10))
    pr.disable()
    ts.sort()
    print(f"[{label}] app.init={init_s:.2f}s  turns={N}  per-turn ms: p50={ts[len(ts)//2]:.1f} p95={ts[int(len(ts)*.95)-1]:.1f} mean={sum(ts)/len(ts):.1f}")
    for key in ("tottime", "cumulative"):
        s = io.StringIO()
        st = pstats.Stats(pr, stream=s).sort_stats(key)
        st.print_stats(28)
        print(f"--- top by {key}")
        print("\n".join(l[:170] for l in s.getvalue().splitlines()[4:40]))
    sys.stdout.flush(); os._exit(0)


asyncio.run(main())
