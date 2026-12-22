# 按 proto/CONTRACT.md 的最小假核心，用来在真 Core 网关就绪前联调 macOS App。
# 跑：core/.venv/bin/python macos/scripts/mock_core.py --port 18810 --core-id heyi [--roster-local 18811]
#     触发节点命令：curl -s localhost:18810/_mock/invoke -d '{"command":"fs.list","params":{"path":"~"}}'
# 需要：aiohttp（core/.venv 里有）。口令任意；GET / 返回一个演示前端页。
import argparse, asyncio, json, time, uuid
from aiohttp import web, WSMsgType

ap = argparse.ArgumentParser()
ap.add_argument("--port", type=int, default=18810)
ap.add_argument("--core-id", default="heyi")
ap.add_argument("--roster-local", type=int, default=0, help="名册里附带 mac-local 的端口")
a = ap.parse_args()

nodes: dict[str, web.WebSocketResponse] = {}
waiting: dict[str, asyncio.Future] = {}
seq = 0
log = lambda *x: print(f"[{a.core_id}]", *x, flush=True)

def auth(_):
    roster = [{"core_id": a.core_id, "url": f"http://127.0.0.1:{a.port}", "priority": 1}]
    if a.roster_local:
        roster.append({"core_id": "mac-local", "url": f"http://127.0.0.1:{a.roster_local}", "priority": 3})
    return {"access_token": "acc-" + uuid.uuid4().hex[:6], "refresh_token": "ref-" + uuid.uuid4().hex[:6],
            "expires_in": 3600, "owner_id": "owner", "roster": roster}

async def login(r):
    b = await r.json(); log("login", b.get("node_id"), b.get("platform")); return web.json_response(auth(b))
async def refresh(r):
    b = await r.json(); log("refresh", b.get("node_id")); return web.json_response(auth(b))
async def health(_): return web.json_response({"ok": True, "core_id": a.core_id})
async def index(_):
    return web.Response(content_type="text/html", text=f"""<!doctype html><meta charset=utf-8>
<h2>mock 前端 · {a.core_id}</h2><pre id=o></pre><script>
const n=window.__PAM_NATIVE__||{{}};document.getElementById('o').textContent=JSON.stringify(n,null,2);
window.addEventListener('pam-native',e=>document.getElementById('o').textContent=JSON.stringify(e.detail,null,2));
</script>""")

async def ws(r):
    global seq
    w = web.WebSocketResponse(); await w.prepare(r); node = None
    async for m in w:
        if m.type != WSMsgType.TEXT: continue
        f = json.loads(m.data); t = f.get("type")
        if t == "hello":
            node = f["node_id"]; nodes[node] = w; log("hello", node, "last_seq", f.get("last_seq"))
            await w.send_json({"type": "hello_ok", "core_id": a.core_id, "seq": seq})
        elif t == "ping":
            await w.send_json({"type": "pong"})
        elif t == "req":
            meth, p = f["method"], f.get("params", {})
            if meth == "node.register": log("node.register", [c["name"] for c in p.get("commands", [])])
            if meth == "client.invoke.result":
                fut = waiting.pop(p.get("invoke_id"), None)
                if fut and not fut.done(): fut.set_result(p)
            await w.send_json({"type": "res", "id": f["id"], "ok": True, "result": {}})
    if node and nodes.get(node) is w: nodes.pop(node)
    log("ws closed", node)
    return w

async def invoke(r):
    b = await r.json()
    if not nodes: return web.json_response({"error": "no node"}, status=404)
    w = nodes.get(b.get("node_id")) or next(iter(nodes.values()))
    iid = "inv_" + uuid.uuid4().hex[:6]; fut = asyncio.get_running_loop().create_future(); waiting[iid] = fut
    await w.send_json({"type": "invoke", "id": iid, "command": b["command"], "params": b.get("params", {}), "timeout_ms": 60000})
    try: res = await asyncio.wait_for(fut, b.get("timeout", 60))
    except asyncio.TimeoutError: return web.json_response({"error": "timeout"}, status=504)
    if "png_base64" in (res.get("result") or {}): res["result"]["png_base64"] = res["result"]["png_base64"][:40] + "…"
    return web.json_response(res)

app = web.Application()
app.add_routes([web.post("/v1/auth/login", login), web.post("/v1/auth/refresh", refresh),
                web.get("/v1/health", health), web.get("/", index), web.get("/v1/ws", ws),
                web.post("/_mock/invoke", invoke)])
web.run_app(app, host="127.0.0.1", port=a.port, print=None)
