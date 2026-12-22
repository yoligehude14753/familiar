# WS 冒烟客户端：对已启动的 `pam serve` 走一遍 登录 → hello → chat.stream（等到 delta.turn_done）→ feed.list → ideas.list → last_seq 续推。
# 用法：uv run python scripts/ws_smoke.py --url http://127.0.0.1:18810 --passphrase-file FILE [--text "你好"]
# 需要：aiohttp；口令从文件读（不打印），token 不打印。成功输出 WS SMOKE OK，失败非零退出。
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import sys
import time

import aiohttp


async def until(ws, frames, pred, timeout):
    end = time.monotonic() + timeout
    while True:
        for f in frames:
            if pred(f):
                return f
        left = end - time.monotonic()
        if left <= 0:
            raise TimeoutError(f"等不到期望的帧；最近：{[f.get('event') or f.get('type') for f in frames][-10:]}")
        msg = await ws.receive(timeout=left)
        if msg.type != aiohttp.WSMsgType.TEXT:
            raise ConnectionError(f"连接关闭：{msg.type}")
        frames.append(json.loads(msg.data))


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:18810")
    ap.add_argument("--passphrase-file", required=True)
    ap.add_argument("--text", default="用一句话告诉我你是谁。")
    ap.add_argument("--timeout", type=float, default=240)
    a = ap.parse_args()
    pw = open(a.passphrase_file, encoding="utf-8").read().strip()
    ws_url = a.url.replace("http", "ws", 1) + "/v1/ws"
    async with aiohttp.ClientSession(trust_env=False) as s:
        r = await s.post(a.url + "/v1/auth/login", json={"passphrase": pw, "node_id": "ws-smoke", "platform": "web", "display_name": "ws_smoke"})
        tok = await r.json()
        assert r.status == 200, f"登录失败 {r.status} {tok}"
        print(f"[login] ok owner_id={tok['owner_id']} expires_in={tok['expires_in']} roster={tok['roster']}")
        n = 0

        async def req(ws, frames, method, params=None, timeout=60):
            nonlocal n
            n += 1
            rid = f"r{n}"
            await ws.send_json({"type": "req", "id": rid, "method": method, "params": params or {}})
            res = await until(ws, frames, lambda f: f.get("type") == "res" and f.get("id") == rid, timeout)
            assert res["ok"], f"{method} 失败：{res.get('error')}"
            return res["result"]

        ws = await s.ws_connect(ws_url)
        frames: list[dict] = []
        await ws.send_json({"type": "hello", "access_token": tok["access_token"], "node_id": "ws-smoke", "platform": "web", "last_seq": 0})
        hello = await until(ws, frames, lambda f: f.get("type") in ("hello_ok", "error"), 10)
        assert hello["type"] == "hello_ok", hello
        print(f"[hello] {hello}")
        await ws.send_json({"type": "ping"})
        await until(ws, frames, lambda f: f.get("type") == "pong", 10)
        t0 = time.monotonic()
        res = await req(ws, frames, "chat.stream", {"text": a.text})
        sid = res["session_id"]
        done = await until(ws, frames, lambda f: f.get("event") == "delta.turn_done" and f["payload"].get("session_id") == sid, a.timeout)
        text = "".join(f["payload"]["text"] for f in frames if f.get("event") == "delta.text_append" and f["payload"].get("session_id") == sid)
        cnt = collections.Counter(f["event"] for f in frames if f.get("type") == "event")
        print(f"[chat.stream] {res} → turn_done status={done['payload']['status']} {time.monotonic() - t0:.1f}s")
        print(f"[chat.stream] 回复：{text.strip()[:200]}")
        print(f"[chat.stream] 事件：{dict(cnt)}")
        assert done["payload"]["status"] == "done" and text.strip(), "回复为空或未完成"
        feed = await req(ws, frames, "feed.list")
        print(f"[feed.list] editions={len(feed['editions'])} units={sum(len(e['units']) for e in feed['editions'])}")
        ideas = await req(ws, frames, "ideas.list")
        print(f"[ideas.list] ideas={len(ideas['ideas'])}" + (f" 首条：{ideas['ideas'][0]['title']}" if ideas["ideas"] else ""))
        st = await req(ws, frames, "core.status")
        print(f"[core.status] core_id={st['core_id']} role={st['role']} chat={st['models']['chat']} relay_ok={st['relay_ok']}")
        mid_seq = [f["seq"] for f in frames if f.get("type") == "event"][0]
        await ws.close()
        # 续推：带 last_seq 重连，应补推之后的事件直到 turn_done
        ws2 = await s.ws_connect(ws_url)
        f2: list[dict] = []
        await ws2.send_json({"type": "hello", "access_token": tok["access_token"], "node_id": "ws-smoke", "platform": "web", "last_seq": mid_seq})
        await until(ws2, f2, lambda f: f.get("type") == "hello_ok", 10)
        await until(ws2, f2, lambda f: f.get("seq") == done["seq"], 30)
        replay = [f["seq"] for f in f2 if f.get("type") == "event"]
        assert replay[0] == mid_seq + 1 and len(replay) == len(set(replay)), "续推不连续或有重复"
        print(f"[resume] last_seq={mid_seq} → 补推 {len(replay)} 条（{replay[0]}…{replay[-1]}）")
        await ws2.close()
    print("WS SMOKE OK")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
