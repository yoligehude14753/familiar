import asyncio, json, os, sys, time
# 用法：python relay/share/e2e.py <relay_url>；UPSTREAM=<OpenAI 兼容地址> 时分享方转给真模型（不起假上游，只跑到第一次流式请求为止的断言照样做）。
import asyncio
import json
import os
import sys
import time

import aiohttp
from aiohttp import web

sys.path.insert(0, os.path.dirname(__file__))
from ref_client import Device, Owner, Receiver, gen_code  # noqa: E402

RELAY = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8798"
# 「慢流」每块间隔：线上中继一次往返 1–8 s（国内直连 CF），慢流要撑到下一个请求到达才测得出并发 / 撤销
LOCAL = RELAY.startswith("http://127.0.0.1")
SLOW = 0.3 if LOCAL else 2.0
STALL = 2.0 if LOCAL else 5.0
WAIT = 0.3 if LOCAL else 4.0  # 发完分享方的帧，等它在中继生效
SEEN: list[dict] = []  # 假上游收到的请求体


async def fake_upstream(req: web.Request):
    b = await req.json(); SEEN.append(b)
    text = "".join(m.get("content", "") for m in b["messages"] if isinstance(m.get("content"), str))
    n = min(int(b.get("max_tokens") or 20), 20)
    slow = SLOW if "慢" in text else 0.01
    if "停" in text:
        await asyncio.sleep(STALL)  # 出字前卡住：E2E 在这段时间里断开分享方
    usage = {"prompt_tokens": 10, "completion_tokens": n, "total_tokens": 10 + n}
    if not b.get("stream"):
        return web.json_response({"id": "x", "object": "chat.completion", "model": b.get("model", "m"), "choices": [{"index": 0, "message": {"role": "assistant", "content": "好" * n}, "finish_reason": "stop"}], "usage": usage})
    r = web.StreamResponse(headers={"content-type": "text/event-stream"}); await r.prepare(req)
    try:
        await _stream(r, b, n, slow, usage)
    except ConnectionError:  # 中继撤销 / 取消时分享方断开上游，属预期
        pass
    return r


async def _stream(r, b, n, slow, usage):
    for i in range(n):
        await r.write(f'data: {json.dumps({"choices": [{"index": 0, "delta": {"content": "好"}}]}, ensure_ascii=False)}\n\n'.encode()); await asyncio.sleep(slow)
    if (b.get("stream_options") or {}).get("include_usage"):
        await r.write(f'data: {json.dumps({"choices": [], "usage": usage})}\n\n'.encode())
    await r.write(b"data: [DONE]\n\n")


OK = 0


def check(cond, what, extra=""):
    global OK
    if not cond:
        print(f"  ✗ {what} {extra}"); raise SystemExit(1)
    OK += 1; print(f"  ✓ {what}")


async def sse_text(r: aiohttp.ClientResponse) -> str:
    return (await r.read()).decode()


async def main():
    upstream = os.environ.get("UPSTREAM")
    runner = None
    if not upstream:
        app = web.Application(); app.router.add_post("/v1/chat/completions", fake_upstream)
        runner = web.AppRunner(app); await runner.setup(); await web.TCPSite(runner, "127.0.0.1", 28899).start()
        upstream = "http://127.0.0.1:28899/v1"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as s:
        h = await s.get(RELAY + "/share/health"); check(h.status == 200, "中继健康", await h.text())
        owner = Owner(RELAY, Device(), upstream, os.environ.get("UPSTREAM_KEY", ""))
        owner.settle = 0.05 if LOCAL else 3.0
        bad = await s.get(RELAY.replace("http", "ws", 1) + f"/share/host/{owner.device.device_id}?pub=x&ts=1&sig=y", headers={"Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==", "Sec-WebSocket-Version": "13"})
        check(bad.status == 403, "分享方签名不对 403 连不上")
        await owner.connect()
        await owner.ping(); await asyncio.sleep(WAIT)
        check(any(f.get("t") in ("ping", "pong") for f in owner.frames), "分享方上线（签名 WS），ping/pong 往返")
        r1, r2, r3 = (Receiver(RELAY, Device(), s) for _ in range(3))

        print("口令 A：每日 200 token")
        codeA = gen_code()
        A = await owner.create(codeA, {"daily_tokens": 200, "concurrency": 2})
        wrong = codeA[:-1] + ("0" if codeA[-1] != "0" else "1")
        st, j = await r1.redeem(wrong); check(st == 403 and j["error"]["code"] == "wrong_code" and j["error"]["message"] == "口令不对", "错口令 403「口令不对」", j)
        check(not any(f["t"] == "redeem" for f in owner.frames), "错口令不打扰分享方")
        r = await r1._req("POST", "/share/peek", {"code": codeA}, token=False); j = await r.json()
        check(r.status == 200 and j["share_id"] == A and "token" not in j and not j["joined"], "兑换前确认（peek）只回分享信息、不发 token", j)
        check(not any(f["t"] == "redeem" for f in owner.frames), "peek 不打扰分享方、不建成员")
        # 网页预检的 CORS：只有 /share/peek，允许的来源看 PEEK_ORIGINS（wrangler dev 没设 = 只有本机）
        WEB, EVIL = "http://localhost:5173", "https://evil.example"
        o = await s.options(RELAY + "/share/peek", headers={"Origin": WEB, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type,x-familiar-sig"})
        check(o.status == 204 and o.headers.get("access-control-allow-origin") == WEB and "x-familiar-sig" in o.headers.get("access-control-allow-headers", "") and "POST" in o.headers.get("access-control-allow-methods", ""), "peek 预检（OPTIONS）放行允许的来源", dict(o.headers))
        o = await s.options(RELAY + "/share/peek", headers={"Origin": EVIL, "Access-Control-Request-Method": "POST"})
        check(o.status == 403 and "access-control-allow-origin" not in o.headers, "peek 预检不放行别的来源")
        for pth in ("/share/redeem", "/share/v1/chat/completions", "/share/leave"):
            o = await s.options(RELAY + pth, headers={"Origin": WEB, "Access-Control-Request-Method": "POST"})
            check(o.status != 204 and "access-control-allow-origin" not in o.headers, f"{pth} 不开 CORS")
        r = await r1._req("POST", "/share/peek", {"code": codeA}, token=False, extra_headers={"Origin": WEB}); j = await r.json()
        check(r.status == 200 and j["share_id"] == A and r.headers.get("access-control-allow-origin") == WEB and "Date" in r.headers.get("access-control-expose-headers", ""), "peek 带允许来源时响应带 CORS 头（页面读得到）", dict(r.headers))
        r = await r1._req("POST", "/share/peek", {"code": wrong}, token=False, extra_headers={"Origin": WEB, "CF-Connecting-IP": "9.9.9.9"}); j = await r.json()
        check(r.status == 403 and j["error"]["code"] == "wrong_code" and r.headers.get("access-control-allow-origin") == WEB, "peek 错口令的错误响应也带 CORS 头，页面能读到原因", j)
        r = await r1._req("POST", "/share/peek", {"code": codeA}, token=False, extra_headers={"Origin": EVIL}); j = await r.json()
        check(r.status == 200 and "access-control-allow-origin" not in r.headers, "别的来源 peek 响应不带 CORS 头（浏览器会拦下）")
        r = await r1._req("POST", "/share/redeem", {"code": wrong}, token=False, extra_headers={"Origin": WEB, "CF-Connecting-IP": "9.9.9.8"})
        check("access-control-allow-origin" not in r.headers, "/share/redeem 响应不带 CORS 头")
        st, j = await r1.redeem(codeA.lower().replace("-", " "))
        check(st == 200 and j["token"].startswith("pst_"), "兑换成功（口令大小写 / 分隔符宽容）", j)
        mid1 = owner.members[(A, r1.device.device_id)]

        r = await r1.chat([{"role": "user", "content": "你好"}], model="gpt-x", max_tokens=8)
        body = await sse_text(r)
        check(r.status == 200 and r.headers["content-type"].startswith("text/event-stream") and "好" in body and body.rstrip().endswith("data: [DONE]"), "流式请求经分享方转发", repr(body[-200:]))
        check('"usage"' in body and "model" not in SEEN[-1] and SEEN[-1]["max_tokens"] == 8, "流尾带 usage；转给分享方的请求去掉了 model")
        req = [f for f in owner.frames if f["t"] == "req"][-1]
        check(req["member_id"] == mid1, "req 帧带分享方发的 member_id")
        st, q = await r1.quota(); check(q["usage"]["today"] == 18 and q["device_usage"]["total"] == 18, "用量按 usage 记 18", q)
        r = await r1.chat([{"role": "user", "content": "x"}], stream=False, max_tokens=5)
        j = await r.json(); check(r.status == 200 and j["choices"][0]["message"]["content"] == "好" * 5 and j["usage"]["total_tokens"] == 15, "非流式请求拼成 chat.completion", j)
        last = None
        for _ in range(40):
            r = await r1.chat([{"role": "user", "content": "x"}], max_tokens=20); last = r.status
            if r.status == 429:
                j = await r.json(); break
            await r.read()
            if not LOCAL: await asyncio.sleep(0.5)  # 线上 DO 写用量需要一点时间
        # 剩下的不够这次「输入估算 + 至少能回的」就先拒（owner_limit「剩余额度不够」），不会等用超了才 daily_limit
        check(last == 429 and j["error"]["code"] in ("owner_limit", "daily_limit") and "额度" in j["error"]["message"], "额度快用完时 429（中文原因）", j)
        st, q = await r1.quota(); check(q["usage"]["today"] <= 200, "额度硬上限：用量不超过每日 200", q["usage"])
        check(all(f["body"].get("max_tokens", 0) <= 200 for f in owner.frames if f["t"] == "req" and f["share_id"] == A), "转给分享方的 max_tokens 不超过剩余额度")

        print("签名与 token")
        body = json.dumps({"messages": []}).encode()
        hd = r1.device.headers("GET", "/share/v1/quota"); hd["Authorization"] = "Bearer " + r1.token
        bad = dict(hd); bad["X-Familiar-Sig"] = bad["X-Familiar-Sig"][:-4] + "AAAA"
        x = await s.get(RELAY + "/share/v1/quota", headers=bad); check(x.status == 401 and (await x.json())["error"]["code"] == "bad_signature", "签名不对 401")
        x = await s.get(RELAY + "/share/v1/quota", headers=hd); check(x.status == 200, "正常签名 200")
        x = await s.get(RELAY + "/share/v1/quota", headers=hd); check(x.status == 401, "同一 nonce 重放 401")
        old = r1.device.headers("GET", "/share/v1/quota", ts=int(time.time()) - 900); old["Authorization"] = "Bearer " + r1.token
        x = await s.get(RELAY + "/share/v1/quota", headers=old); check(x.status == 401, "过期时间戳 401")
        x = await s.post(RELAY + "/share/v1/chat/completions", data=body, headers={"Authorization": "Bearer " + r1.token}); check(x.status == 401, "不带签名（直接 curl）401")
        r2.token = r1.token; st, j = await r2.quota(); check(st == 401 and j["error"]["code"] == "invalid_token", "别的设备拿 token 用 401 invalid_token")

        print("口令 B：最多 1 人，踢人")
        codeB = gen_code(); B = await owner.create(codeB, limits={"max_members": 1})
        st, _ = await r2.redeem(codeB); check(st == 200, "r2 兑换 B")
        st, _ = await r2.redeem(codeB); check(st == 200, "同设备重复兑换不占名额")
        st, j = await r3.redeem(codeB); check(st == 429 and j["error"]["code"] == "redeemers_full", "人数满 429 redeemers_full")
        await owner.kick(B, r2.device.device_id)
        st, j = await r2.quota(); check(st == 401 and j["error"]["code"] == "kicked", "踢人后立即 401 kicked", j)
        st, j = await r2.redeem(codeB); check(st == 403 and j["error"]["code"] == "kicked", "被踢设备再兑换 403 kicked")

        print("口令 C：流到一半撤销")
        codeC = gen_code(); C = await owner.create(codeC, limits={"concurrency": 1})
        st, _ = await r3.redeem(codeC); check(st == 200, "r3 兑换 C")
        rs = await r3.chat([{"role": "user", "content": "慢一点"}], max_tokens=20)
        check(rs.status == 200, "慢流开始")
        await rs.content.readuntil(b"\n\n")
        busy = await r3.chat([{"role": "user", "content": "x"}])
        check(busy.status == 429 and (await busy.json())["error"]["code"] == "busy", "并发超 1 → 429 busy")
        await owner.revoke(C)
        rest = (await rs.read()).decode()
        check('"revoked"' in rest and "[DONE]" not in rest, "撤销后进行中的流立刻带错误结束", rest[-200:])
        await asyncio.sleep(WAIT)
        check(any(f["t"] == "cancel" for f in owner.frames), "中继给分享方发了 cancel")
        st, j = await r3.quota(); check(st == 401 and j["error"]["code"] == "revoked", "撤销后 401 revoked（不是「重新输入口令」的 invalid_token）", j)
        st, j = await r3.redeem(codeC); check(st == 410 and j["error"]["code"] == "revoked", "撤销后兑换 410 revoked")

        print("接收方不等了：按 X-Familiar-Req 取消，分享方收到 cancel")
        codeD = gen_code(); D = await owner.create(codeD, limits={"concurrency": 2})
        rd = Receiver(RELAY, Device(), s)
        st, _ = await rd.redeem(codeD); check(st == 200, "兑换取消测试口令")
        rid = "d" * 16
        pend = asyncio.create_task(rd._req("POST", "/share/v1/chat/completions", {"model": "any", "messages": [{"role": "user", "content": "停一下"}], "stream": True}, extra_headers={"X-Familiar-Req": rid}))
        for _ in range(50):
            if any(f["t"] == "req" and f["share_id"] == D for f in owner.frames): break
            await asyncio.sleep(0.1)
        jid = [f for f in owner.frames if f["t"] == "req" and f["share_id"] == D][-1]["id"]
        pend.cancel()  # 还没回头就放弃：中继这边看不到断开
        x = await rd._req("POST", "/share/v1/cancel", {}, extra_headers={"X-Familiar-Req": "e" * 16}); check(x.status == 200, "编号对不上的取消不报错")
        await asyncio.sleep(WAIT)
        check(not any(f["t"] == "cancel" and f["id"] == jid for f in owner.frames), "编号对不上不取消别的请求")
        x = await rd._req("POST", "/share/v1/cancel", {}, extra_headers={"X-Familiar-Req": rid}); check(x.status == 200, "取消 200")
        await asyncio.sleep(WAIT)
        check(any(f["t"] == "cancel" and f["id"] == jid for f in owner.frames) and jid not in owner.tasks, "中继给分享方发了这次请求的 cancel，分享方停了")
        await owner.revoke(D)

        print("排队：并发满时带 X-Familiar-Queue 的按先来后到放行")
        codeK = gen_code(); K = await owner.create(codeK, limits={"concurrency": 1, "max_members": 5})
        ra, rb, rc = (Receiver(RELAY, Device(), s) for _ in range(3))
        for rv in (ra, rb, rc):
            st, _ = await rv.redeem(codeK); check(st == 200, "兑换排队测试口令")
        tb, tc = "b" * 16, "c" * 16
        async def queued(rv, ticket):
            return await rv._req("POST", "/share/v1/chat/completions", {"model": "any", "messages": [{"role": "user", "content": "x"}], "stream": True, "max_tokens": 3}, extra_headers={"X-Familiar-Queue": ticket})
        rs = await ra.chat([{"role": "user", "content": "慢一点"}], max_tokens=8 if LOCAL else 2); await rs.content.readuntil(b"\n\n")  # 整段短于 QUEUE_IDLE（5s）：排队的不用中途重试
        x = await queued(rb, tb); jb = await x.json()
        check(x.status == 429 and jb["error"]["code"] == "busy" and jb["error"].get("ahead") == 0 and x.headers.get("retry-after") == "1", "并发满：第一个排队的 ahead=0、Retry-After 1", jb)
        x = await queued(rc, tc); jc = await x.json()
        check(x.status == 429 and jc["error"].get("ahead") == 1, "第二个排队的 ahead=1", jc)
        x = await rc.chat([{"role": "user", "content": "x"}]); jn = await x.json()
        check(x.status == 429 and "ahead" not in jn["error"], "不带票据的旧接收方照旧 429 busy（不给排位）", jn)
        await rs.read()
        x = await queued(rc, tc); jc = await x.json()
        check(x.status == 429 and jc["error"].get("ahead") == 1, "空出一个位：排在后面的不能插队", jc)
        x = await queued(rb, tb); await x.read(); check(x.status == 200, "空出一个位：排在最前的先进")
        x = await queued(rc, tc); await x.read(); check(x.status == 200, "轮到第二个")
        await owner.revoke(K)

        print("口令 D：分享方离线 / 重连 sync，接收方退出")
        codeD = gen_code(); D = await owner.create(codeD)
        st, _ = await r3.redeem(codeD); check(st == 200, "r3 兑换 D")
        await owner.close(); await asyncio.sleep(WAIT)
        r = await r3.chat([{"role": "user", "content": "x"}]); check(r.status == 503 and (await r.json())["error"]["code"] == "owner_offline", "分享方离线 503 owner_offline")
        st, j = await Receiver(RELAY, Device(), s).redeem(codeD); check(st == 503, "分享方离线时兑换 503")
        owner.shares[A]["revoked"] = True  # 离线期间在本机撤销 A，重连 sync 里不再带它
        await owner.connect(); await asyncio.sleep(WAIT)
        r = await r3.chat([{"role": "user", "content": "x"}], max_tokens=3); await r.read(); check(r.status == 200, "分享方重连后照常")
        st, j = await r1.quota(); check(st == 401 and j["error"]["code"] in ("revoked", "invalid_token"), "重连 sync 没带的分享按撤销处理", j)
        st, _ = await r3.leave(); check(st == 200, "接收方退出")
        st, j = await r3.quota(); check(st == 401, "退出后 token 失效")

        print("方式：席位 / 无限")
        r5, r6, r7, r8 = (Receiver(RELAY, Device(), s) for _ in range(4))
        codeS = gen_code(); await owner.create(codeS, mode="seat", limits={"max_members": 2, "daily_tokens": 1})
        for rv in (r5, r6):
            st, j = await rv.redeem(codeS); check(st == 200 and j["limits"].get("daily_tokens") is None, "兑换席位（席位不带 token 额度）", j)
        st, j = await r7.redeem(codeS); check(st == 429 and j["error"]["code"] == "redeemers_full", "席位满 429")
        rs = await r5.chat([{"role": "user", "content": "慢"}], max_tokens=20); await rs.content.readuntil(b"\n\n")
        x = await r5.chat([{"role": "user", "content": "x"}]); j = await x.json()
        check(x.status == 429 and j["error"]["code"] == "busy" and "席位" in j["error"]["message"], "同一席位第二个请求 429 busy", j)
        x = await r6.chat([{"role": "user", "content": "x"}], max_tokens=3); await x.read(); check(x.status == 200, "另一个席位同时可用")
        await rs.read()
        for i in range(3):
            x = await r5.chat([{"role": "user", "content": "x"}], max_tokens=20); await x.read()
        check(x.status == 200, "席位不计 token 额度（连发不 429）")
        codeU = gen_code(); await owner.create(codeU, mode="unlimited", limits={"total_tokens": 1})
        st, _ = await r6.redeem(codeU)
        for i in range(3):
            x = await r6.chat([{"role": "user", "content": "x"}], max_tokens=20); await x.read()
        check(st == 200 and x.status == 200, "无限方式不判 token")

        print("范围：指定的人")
        codeP = gen_code(); P = await owner.create(codeP, scope="direct", allow=[r7.device.device_id])
        n_redeem = sum(1 for f in owner.frames if f["t"] == "redeem")
        st, j = await r8.redeem(codeP); check(st == 403 and j["error"]["code"] == "wrong_code", "名单外设备兑换 403 wrong_code", j)
        check(sum(1 for f in owner.frames if f["t"] == "redeem") == n_redeem, "名单外不打扰分享方")
        st, _ = await r7.redeem(codeP); check(st == 200, "名单内设备兑换 200")
        await owner.update(P, allow=[r8.device.device_id])
        st, j = await r7.quota(); check(st == 401 and j["error"]["code"] == "kicked", "从名单去掉后立即 401", j)
        st, _ = await r8.redeem(codeP); check(st == 200, "新加进名单的设备能兑换")

        print("分享方自用并发")
        owner.max_shared_concurrency = 1; await owner.resync()
        st, _ = await r7.redeem(codeU); check(st == 200, "r7 兑换无限分享")
        rs = await r6.chat([{"role": "user", "content": "慢"}], max_tokens=20); await rs.content.readuntil(b"\n\n")
        x = await r8.chat([{"role": "user", "content": "x"}]); j = await x.json()
        check(x.status == 429 and j["error"]["code"] == "busy" and "分享方" in j["error"]["message"], "所有分享合计超自用并发上限 429 busy", j)
        await rs.read()
        owner.max_shared_concurrency = 0; await owner.resync()
        n_req = sum(1 for f in owner.frames if f["t"] == "req")
        x = await r8.chat([{"role": "user", "content": "x"}]); j = await x.json()
        check(x.status == 429 and j["error"]["code"] == "owner_limit" and "分享方自己" in j["error"]["message"], "分享方设成不分（0）：429 owner_limit，不当成不限", j)
        check(sum(1 for f in owner.frames if f["t"] == "req") == n_req, "不分时请求不转给分享方")
        owner.max_shared_concurrency = None; await owner.resync()
        x = await r8.chat([{"role": "user", "content": "x"}], max_tokens=3); await x.read(); check(x.status == 200, "上限去掉后照常")

        print("用量对账：分享方 sync / usage 帧校正中继的计数（以分享方为准，R-02）")
        codeV = gen_code(); V = await owner.create(codeV, {"daily_tokens": 100000, "concurrency": 2})
        rv = Receiver(RELAY, Device(), s); st, _ = await rv.redeem(codeV); check(st == 200, "兑换对账测试口令")
        midv = owner.members[(V, rv.device.device_id)]
        r = await rv.chat([{"role": "user", "content": "你好"}], max_tokens=8); await r.read()
        st, q = await rv.quota(); check(q["usage"]["total"] == 18 and q["device_usage"]["total"] == 18, "请求后中继计数 18（和分享方结算同一份 usage）", q)
        diffs = lambda: [f for f in owner.frames if f.get("t") == "usage.diff"]
        n0 = len(diffs())
        await owner.send_usage({V: {"today": 18, "total": 18, "members": {midv: {"today": 18, "total": 18}}}}); await asyncio.sleep(WAIT)
        check(len(diffs()) == n0, "两边一致：中继不回 usage.diff")
        await owner.send_usage({V: {"today": 5, "total": 40, "members": {midv: {"today": 5, "total": 40}}}}); await asyncio.sleep(WAIT)
        st, q = await rv.quota()
        check(q["usage"]["today"] == 5 and q["usage"]["total"] == 40 and q["device_usage"]["today"] == 5 and q["device_usage"]["total"] == 40, "两边不一致：按分享方校正整份分享和这台设备的用量", q)
        d = diffs()[-1] if len(diffs()) > n0 else None
        check(d and d["share_id"] == V and d["relay"] == {"today": 18, "total": 18} and d["host"] == {"today": 5, "total": 40}, "中继回 usage.diff 报「我原来是多少、按你的校成多少」", d)
        n1 = len(diffs())
        await owner.resync({V: {"today": 6, "total": 41, "members": {midv: {"today": 6, "total": 41}}}}); await asyncio.sleep(WAIT)
        st, q = await rv.quota(); check(q["usage"]["total"] == 41 and q["device_usage"]["today"] == 6 and len(diffs()) == n1 + 1, "重连 sync 带的用量同样校正", q)
        await owner.resync(); await asyncio.sleep(WAIT)  # 老分享方（sync 不带 usage）：什么都不动
        st, q = await rv.quota(); check(q["usage"]["total"] == 41 and len(diffs()) == n1 + 1, "老分享方不带用量字段：中继计数不动、不回 diff", q)
        rs = await rv.chat([{"role": "user", "content": "慢"}], max_tokens=10); await rs.content.readuntil(b"\n\n")
        await owner.send_usage({V: {"today": 1, "total": 1, "members": {}}}); await asyncio.sleep(WAIT)
        st, q = await rv.quota(); check(q["usage"]["total"] == 41, "有请求在跑时跳过校正（还没结算）", q)
        await rs.read(); await asyncio.sleep(WAIT)
        st, q = await rv.quota(); check(q["usage"]["total"] == 61, "请求结束后照常记 20", q)
        await owner.send_usage({V: {"today": 30, "total": 70, "members": {midv: {"today": 30, "total": 70}}}}); await asyncio.sleep(WAIT)
        st, q = await rv.quota(); check(q["usage"]["total"] == 70 and q["device_usage"]["total"] == 70, "空闲后下一次 usage 帧校正成功", q)
        await owner.revoke(V)

        print("防爆破")
        # 限速按来源（IP / 设备）计、落 DO storage 不随实例回收清零：用一个专用的来源 IP 刷，别把后面各节（心跳、重发、排队）共用的默认来源也限住
        BAD_IP = "10.66.0.1"
        r4 = Receiver(RELAY, Device(), s)
        codes = []
        for i in range(12):
            st, j = await r4.redeem(gen_code(), ip=BAD_IP); codes.append(st)
            if st == 429:
                break
        check(codes[-1] == 429 and j["error"]["code"] == "rate_limited" and "分钟" in j["error"]["message"] and len(codes) <= 11, "错口令连试后 429 rate_limited", codes)
        codeE = gen_code(); await owner.create(codeE)
        st, j = await Receiver(RELAY, Device(), s).redeem(codeE, ip=BAD_IP)
        check(st == 429, "同 IP 限速期间换设备、对的口令也 429（窗口 10 分钟）", j)
        st, j = await Receiver(RELAY, Device(), s).redeem(codeE, ip="10.66.0.2")
        check(st == 200, "换一个来源 IP，对的口令照常兑换（限速只限产生失败的来源，没有全局熔断）", j)
        # 收尾：撤销这次建的全部口令，线上验收不留能兑换的测试口令
        for sid, sh in owner.shares.items():
            if not sh["revoked"]:
                await owner.revoke(sid)
        print("心跳：分享方每 5 秒发 ping、中继自动回 pong；中继不主动发 ping（DO 才能休眠），用到时 20 秒没帧判死")
        hb = Owner(RELAY, Device(), upstream)
        await hb.connect()
        await asyncio.sleep(7)
        n_pong = sum(1 for f in hb.frames if f.get("t") == "pong")
        n_ping = sum(1 for f in hb.frames if f.get("t") == "ping")
        check(n_pong >= 1 and n_ping == 0, f"7 秒内收到 {n_pong} 次自动 pong、中继主动 ping {n_ping} 次", hb.frames)
        await asyncio.sleep(20)
        codeH = gen_code(); await hb.create(codeH, {"daily_tokens": 1000})
        st, j = await Receiver(RELAY, Device(), s).redeem(codeH)
        check(st == 200 and not hb.ws.closed, "一直发 ping 的分享方 27 秒后仍在线、可兑换", j)
        for sid, sh in hb.shares.items():
            if not sh["revoked"]: await hb.revoke(sid)
        await hb.close()
        # 半开连接：分享方停发 ping，超过 20 秒后有人兑换时判离线并断开
        hb2 = Owner(RELAY, Device(), upstream)
        await hb2.connect()
        code2 = gen_code(); await hb2.create(code2, {"daily_tokens": 1000})
        hb2.stop_pinging()
        await asyncio.sleep(23)
        t0 = time.time()
        st, j = await Receiver(RELAY, Device(), s).redeem(code2)
        for _ in range(20):
            if hb2.ws.closed: break
            await asyncio.sleep(0.5)
        check(st == 503 and hb2.ws.closed, f"停发 ping 23 秒的分享方被判离线（{st}）并断开，用时 {time.time() - t0:.0f} 秒", j)
        await hb2.close()

        print("重发：请求转给分享方、还没出字就断线，重连后重发 1 次")
        codeR = gen_code(); R = await owner.create(codeR, {"daily_tokens": 100000})
        rr = Receiver(RELAY, Device(), s); st, _ = await rr.redeem(codeR); check(st == 200, "兑换重发测试口令")
        n_req = sum(1 for f in owner.frames if f["t"] == "req")
        task = asyncio.create_task(rr.chat([{"role": "user", "content": "停一下"}], max_tokens=3))
        for _ in range(100):
            if sum(1 for f in owner.frames if f["t"] == "req") > n_req: break
            await asyncio.sleep(0.1)
        old_id = [f for f in owner.frames if f["t"] == "req"][-1]["id"]
        await owner.close(); owner.frames.append({"t": "_mark"}); await owner.connect()  # 出字前断线，马上重连
        r = await task; body = await r.text()
        reqs = [f for f in owner.frames if f["t"] == "req"]
        check(r.status == 200 and "好" in body and body.rstrip().endswith("[DONE]"), "出字前断线：重连后重发，接收方拿到完整回复", body[-120:])
        check(reqs[-1]["id"] != old_id and reqs[-1]["body"]["messages"] == reqs[-2]["body"]["messages"], "重发用新 id、同一请求体")
        # 迟到 chunk：用旧 id 往新连接发，中继应丢掉（接收方的流不受影响，且中继回 cancel）
        n_cancel = sum(1 for f in owner.frames if f["t"] == "cancel")
        await owner._send({"t": "chunk", "id": old_id, "data": {"choices": [{"index": 0, "delta": {"content": "迟到"}}]}})
        await asyncio.sleep(WAIT)
        check(sum(1 for f in owner.frames if f["t"] == "cancel") > n_cancel, "旧 id 的迟到 chunk 被丢弃，中继回 cancel")
        # 出过字再断线：不重发，带错误结束
        n_req = sum(1 for f in owner.frames if f["t"] == "req")
        rs = await rr.chat([{"role": "user", "content": "慢"}], max_tokens=20); await rs.content.readuntil(b"\n\n")
        await owner.close(); await owner.connect()
        rest = (await rs.read()).decode()
        check('"owner_offline"' in rest and "[DONE]" not in rest, "出过字再断线：不重发，流里带 owner_offline 结束", rest[-120:])
        check(sum(1 for f in owner.frames if f["t"] == "req") == n_req + 1, "出过字的请求没有重发")
        # 重发过一次、还没出字又断：不再重发，回 503
        n_req = sum(1 for f in owner.frames if f["t"] == "req")
        task = asyncio.create_task(rr.chat([{"role": "user", "content": "停一下"}], max_tokens=3))
        for k in range(2):
            for _ in range(100):
                if sum(1 for f in owner.frames if f["t"] == "req") > n_req + k: break
                await asyncio.sleep(0.1)
            await owner.close(); await owner.connect()
        r = await task; await r.read()
        await asyncio.sleep(WAIT)
        check(r.status == 503 and sum(1 for f in owner.frames if f["t"] == "req") == n_req + 2, "重发过一次又断：不再重发，回 503", r.status)
        await owner.revoke(R)

        print("排队：分享方断线时来的请求等重连")
        codeQ = gen_code()
        Q = await owner.create(codeQ, {"daily_tokens": 1000, "max_members": 5})
        rq = Receiver(RELAY, Device(), s)
        st0, _ = await rq.redeem(codeQ); check(st0 == 200, "先兑换一次（分享方在线）")
        # 分享方断线后 HOST_GRACE（10 秒，从断线那一刻算）内回来，排队的请求才会转过去：重连时刻也从断线算。
        # 线上 WAIT 4 秒 + 再等 5 秒才开始连、连到 CF 还要 1–3 秒，会超过 10 秒（0.3.9.3 线上 SR1 就是这样，本地 0.3 + 3 秒测不出）
        await owner.close(); t_off = time.time()
        async def late_reconnect():
            await asyncio.sleep(max(0, (3 if LOCAL else 6) - (time.time() - t_off)))
            await owner.connect()
        task = asyncio.create_task(late_reconnect())
        await asyncio.sleep(WAIT)
        t0 = time.time()
        r = await rq.chat([{"role": "user", "content": "x"}], max_tokens=3)
        dt = time.time() - t0
        body = await r.text()
        check(r.status == 200 and dt > 1, f"排队 {dt:.0f}s 后分享方回来，请求成功（断线后 {time.time() - t_off:.0f}s）", body[-60:])
        await task
        # 一直不回来的测试：分享方断开，接收方应在 10s 内收到 503
        await owner.close(); await asyncio.sleep(WAIT)
        t0 = time.time()
        r = await rq.chat([{"role": "user", "content": "x"}])
        dt = time.time() - t0
        check(r.status == 503 and dt < 13, f"分享方一直不回来，{dt:.0f}s 后 503 owner_offline（断线 10 秒内来的才等重连）")
        await r.read()
        t0 = time.time(); r = await rq.chat([{"role": "user", "content": "x"}]); dt = time.time() - t0
        check(r.status == 503 and dt < 3, f"断线超过 10 秒后来的请求不再等，{dt:.1f}s 就回 503 owner_offline")
        await r.read()
        st, q = await rq.quota(); check(st == 200 and q["owner_online"] is False, "离线时 quota 的 owner_online=false（各接收方看到的一致）", q)
        await owner.connect()
        await owner.revoke(Q); await owner.close()

        check(all(sh["revoked"] for sh in owner.shares.values()), f"收尾撤销本次建的 {len(owner.shares)} 个口令")
        await owner.close()
    if runner:
        await runner.cleanup()
    print(f"共享算力中继 E2E 通过 {OK} 项")


asyncio.run(main())
