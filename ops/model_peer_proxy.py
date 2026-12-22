# 干什么：本机模型服务（Strata 等 OpenAI 兼容接口）前的极简鉴权反代，只放行带 `Authorization: Bearer <token>` 的 /v1/models 与 /v1/chat/completions，其余 401/404；响应按块流式转发（SSE 不缓冲）。
# 怎么跑：python3 model_peer_proxy.py（由 ops/model_peer_tunnels.sh 装成各台的 model-peer-proxy.service）；参数读环境变量 LISTEN_PORT、UPSTREAM、TOKEN_FILE。
# 需要：python3 + aiohttp。token 只从文件读，不打印、不进日志。
import hmac
import os
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout, web

LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "18097"))
UPSTREAM = os.environ.get("UPSTREAM", "http://127.0.0.1:18099")
TOKEN = Path(os.path.expanduser(os.environ.get("TOKEN_FILE", "~/.config/model-peer/token"))).read_text(encoding="utf-8").strip().encode()
ALLOWED = {("GET", "/v1/models"), ("POST", "/v1/chat/completions")}
HOP = {"host", "authorization", "connection", "keep-alive", "transfer-encoding", "te", "upgrade", "proxy-authorization",
       "content-length", "cf-connecting-ip", "cf-ipcountry", "cf-ray", "cf-visitor", "cdn-loop", "x-forwarded-for", "x-forwarded-proto"}
assert len(TOKEN) >= 32, "token 太短"


async def handle(req: web.Request) -> web.StreamResponse:
    auth = req.headers.get("Authorization", "").encode()
    if not hmac.compare_digest(auth, b"Bearer " + TOKEN):
        return web.json_response({"error": "unauthorized"}, status=401)
    if (req.method, req.path) not in ALLOWED:
        return web.json_response({"error": "not found"}, status=404)
    headers = {k: v for k, v in req.headers.items() if k.lower() not in HOP}
    s: ClientSession = req.app["session"]
    async with s.request(req.method, UPSTREAM + req.path_qs, headers=headers, data=await req.read()) as up:
        resp = web.StreamResponse(status=up.status, headers={k: v for k, v in up.headers.items() if k.lower() not in HOP})
        await resp.prepare(req)
        async for chunk in up.content.iter_any():
            await resp.write(chunk)
        await resp.write_eof()
        return resp


async def _session(app: web.Application):
    app["session"] = ClientSession(timeout=ClientTimeout(total=None, sock_connect=5), auto_decompress=False)
    yield
    await app["session"].close()


app = web.Application(client_max_size=64 * 1024 * 1024)
app.cleanup_ctx.append(_session)
app.router.add_route("*", "/{tail:.*}", handle)

if __name__ == "__main__":
    web.run_app(app, host="127.0.0.1", port=LISTEN_PORT, access_log=None, print=None)
