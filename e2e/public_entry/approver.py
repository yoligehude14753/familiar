# 公网入口实测的配套脚本：从局域网以普通设备身份登录 heyi（批准登录、移除设备 internal 令牌做不了），替测试设备批准「新设备登录」、测完清掉测试设备；
# 每次跑完都把自己这台移除，不留在设备表里。
# 只认显式给出的确认码，不批别的请求；只删 node_id 以 smoke- / emu- 开头的设备，绝不碰用户的真实设备。
# 跑：core/.venv/bin/python e2e/public_entry/approver.py [--url http://10.10.11.198:18810] approve <6 位码>
#     core/.venv/bin/python e2e/public_entry/approver.py cleanup <node_id>...    # devices.remove：吊销令牌、删节点登记
#     core/.venv/bin/python e2e/public_entry/approver.py devices                 # 看设备表（核对清理结果）
#     core/.venv/bin/python e2e/public_entry/approver.py delete-session <sid>    # 删测试开的旁聊
import argparse, asyncio, json
import aiohttp

NODE = "smoke-approver"
PREFIXES = ("smoke-", "emu-")


async def rpc_session(url: str):
    s = aiohttp.ClientSession()
    r = await (await s.post(url + "/v1/auth/login", json={"passphrase": "", "node_id": NODE, "platform": "web",
                                                           "display_name": "公网入口实测（批准用）", "rejoin": True})).json()
    if "access_token" not in r:
        raise SystemExit(f"登录失败：{r}")
    ws = await s.ws_connect(url.replace("http", "ws", 1) + "/v1/ws")
    cur = (await (await s.get(url + "/v1/health", headers={"Authorization": "Bearer " + r["access_token"]})).json()).get("seq", 0)
    await ws.send_json({"type": "hello", "connection_role": "control", "access_token": r["access_token"], "node_id": NODE, "platform": "web", "last_seq": cur})
    hello = await ws.receive_json()
    if hello.get("type") != "hello_ok":
        raise SystemExit(f"hello 失败：{hello}")
    n = 0

    async def call(method: str, params: dict) -> dict:
        nonlocal n
        n += 1
        rid = f"a{n}"
        await ws.send_json({"type": "req", "id": rid, "method": method, "params": params})
        while True:
            f = await ws.receive_json(timeout=20)
            if f.get("type") == "res" and f.get("id") == rid:
                if not f.get("ok", True) or f.get("error"):
                    raise RuntimeError(f"{method}: {f.get('error')}")
                return f.get("result") or {}
    return s, ws, call


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://10.10.11.198:18810")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a1 = sub.add_parser("approve"); a1.add_argument("code")
    a1.add_argument("--wait", type=float, default=60, help="等这个码出现的秒数")
    a2 = sub.add_parser("cleanup"); a2.add_argument("node_ids", nargs="+")
    sub.add_parser("devices")
    a4 = sub.add_parser("delete-session"); a4.add_argument("session_ids", nargs="+")
    a = ap.parse_args()
    s, ws, call = await rpc_session(a.url.rstrip("/"))
    try:
        if a.cmd == "approve":
            loop = asyncio.get_running_loop(); end = loop.time() + a.wait
            while True:
                # 新 Core 只给候选 code_choices（屏幕上那个在其中），旧 Core 给 code；允许要带上这个码
                hit = [r for r in (await call("login_requests.list", {}))["requests"] if a.code in (r.get("code_choices") or [r.get("code")])]
                if hit:
                    await call("login_requests.decide", {"request_id": hit[0]["request_id"], "allow": True, "code": a.code})
                    print("已批准", json.dumps(hit[0], ensure_ascii=False))
                    break
                if loop.time() > end:
                    raise SystemExit(f"{a.wait:.0f} s 内没等到确认码 {a.code}")
                await asyncio.sleep(2)
        elif a.cmd == "cleanup":
            for nid in a.node_ids:
                if not nid.startswith(PREFIXES):
                    print("跳过（不是测试设备）：", nid); continue
                await call("devices.remove", {"node_id": nid})
                print("已移除", nid)
        elif a.cmd == "devices":
            for d in (await call("devices.list", {}))["devices"]:
                print(d["node_id"], d.get("platform"), d.get("name"), "online" if d.get("online") else "offline")
        elif a.cmd == "delete-session":
            for sid in a.session_ids:
                try: await call("session.delete", {"session_id": sid}); print("已删旁聊", sid)
                except RuntimeError as e: print("跳过", sid, e)  # 已删 / 不存在
    finally:
        try: await call("devices.remove", {"node_id": NODE})  # 批准用的这台：吊销自己的令牌、移出设备表
        except Exception as e: print("批准身份已移除", type(e).__name__)  # 移除后 Core 以 4401 关掉本连接
        await ws.close(); await s.close()


asyncio.run(main())
