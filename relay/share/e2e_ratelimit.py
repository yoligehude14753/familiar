# 兑换防爆破的本机端到端（R-08，配合 e2e_ratelimit.sh：wrangler dev 起中继，分两段，中间把中继整个重启一次）。
# 用法：python relay/share/e2e_ratelimit.py phase1|phase2 <relay_url> <state_dir>
#   phase1：同一来源连错被限（错误码 / 提示 / Retry-After 不变）→ 别的来源照常兑换 → 650 次失败分散在 130 个来源上，新来源照样能兑换（没有全局熔断）→ 留一个失败了 6 次的来源
#   phase2（中继进程重启之后，DO storage 里的计数还在）：被限的来源仍被限 → 失败了 6 次的来源再错 4 次就被限（计数没清零）→ 新来源照常兑换
import asyncio
import json
import os
import sys
import time
from pathlib import Path

import aiohttp

sys.path.insert(0, os.path.dirname(__file__))
from ref_client import Device, Owner, Receiver, gen_code  # noqa: E402

PHASE, RELAY, STATE = sys.argv[1], sys.argv[2].rstrip("/"), Path(sys.argv[3])
OK = 0


def check(cond, what, extra=""):
    global OK
    if not cond:
        print(f"  ✗ {what} {extra}"); raise SystemExit(1)
    OK += 1; print(f"  ✓ {what}")


async def wrong(s, ip, n=1):
    """从来源 ip 用 n 个全新设备各错一次口令，回最后一次的 (状态码, 体, 头)。"""
    for _ in range(n):
        r = Receiver(RELAY, Device(), s)
        resp = await r._req("POST", "/share/redeem", {"code": gen_code()}, token=False, extra_headers={"CF-Connecting-IP": ip})
        out = (resp.status, await resp.json(), resp.headers)
    return out


async def good(s, ip, code):
    r = Receiver(RELAY, Device(), s)
    return await r.redeem(code, ip=ip)


async def main():
    STATE.mkdir(parents=True, exist_ok=True)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as s:
        owner = Owner(RELAY, Device(STATE / "owner.key"), "http://127.0.0.1:1/v1")
        owner.settle = 0.05
        await owner.connect()
        if PHASE == "phase1":
            code = gen_code(); sid = await owner.create(code, {"daily_tokens": 100000})
            (STATE / "share.json").write_text(json.dumps({"code": code, "sid": sid}), encoding="utf-8")
            print("同一来源连错被限（错误码 / 提示 / Retry-After 不变）")
            for i in range(10):
                st, j, _ = await wrong(s, "10.1.0.1")
                check(st == 403 and j["error"]["code"] == "wrong_code", f"第 {i + 1} 次错口令 403 wrong_code", j)
            st, j, h = await wrong(s, "10.1.0.1")
            check(st == 429 and j["error"]["code"] == "rate_limited" and j["error"]["type"] == "familiar_share" and "分钟后再试" in j["error"]["message"] and int(h["Retry-After"]) > 0,
                  "第 11 次 429 rate_limited，提示「请 N 分钟后再试」，带 Retry-After", (st, j, dict(h)))
            st, j = await good(s, "10.1.0.1", code)
            check(st == 429, "被限的来源连对的口令也兑换不了", j)
            print("别的来源不受影响")
            st, j = await good(s, "10.1.0.2", code)
            check(st == 200 and j["token"].startswith("pst_"), "另一个来源照常兑换", j)
            print("没有全局熔断：650 次失败分散在 130 个来源（每个 5 次，都没到各自的上限）")
            t0 = time.time()
            for b in range(0, 130, 26):
                await asyncio.gather(*(wrong(s, f"10.2.{i // 250}.{i % 250 + 1}", 5) for i in range(b, b + 26)))
            dt = time.time() - t0
            check(dt < 60, f"650 次失败在 {dt:.0f} 秒内发完（以前全局每分钟 600 次就停所有人）")
            st, j = await good(s, "10.3.0.1", code)
            check(st == 200, "之后新来源用对的口令照常兑换（以前这里是 429）", j)
            st, j, _ = await wrong(s, "10.3.0.2")
            check(st == 403 and j["error"]["code"] == "wrong_code", "新来源错口令是 403 wrong_code，不是 429", j)
            print("留一个失败了 6 次的来源，给重启后的段落接着数")
            await wrong(s, "10.1.0.3", 6)
        else:
            st = json.loads((STATE / "share.json").read_text(encoding="utf-8"))
            await owner.create(st["code"], {"daily_tokens": 100000}, share_id=st["sid"])
            print("中继重启之后：计数落在 storage，没有清零")
            stt, j, h = await wrong(s, "10.1.0.1")
            check(stt == 429 and j["error"]["code"] == "rate_limited", "重启前被限的来源仍被限", (stt, j))
            for i in range(4):
                stt, j, _ = await wrong(s, "10.1.0.3")
                check(stt == 403, f"重启前失败过 6 次的来源接着数：第 {7 + i} 次 403", j)
            stt, j, _ = await wrong(s, "10.1.0.3")
            check(stt == 429 and j["error"]["code"] == "rate_limited", "累计到 10 次（跨重启）后被限", j)
            stt, j = await good(s, "10.4.0.1", st["code"])
            check(stt == 200, "新来源仍能兑换", j)
        await owner.close()
    print(f"防爆破 E2E {PHASE} 通过 {OK} 项")


asyncio.run(main())
