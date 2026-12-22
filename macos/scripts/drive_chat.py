# 联调驱动：以另一台设备身份登录 Core，发一条主聊天，打印流式 delta 和工具调用；App 界面同步显示同一条回复。
# 跑：core/.venv/bin/python macos/scripts/drive_chat.py --url http://127.0.0.1:18810 [--side] "消息"
#   /v1/auth/login 只剩本机回环免登录（drv-chat 是内部节点名）：--url 只能是本机回环，经 ssh 隧道走回环；
#   --side 发到新建的支线会话，不进用户的主聊天
# 需要：aiohttp（core/.venv 里有）。另打印 devices.list，确认 macOS 节点在线。
import argparse, asyncio, json, sys, time
from pathlib import Path
import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))
from core_tunnel import require_loopback  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--url", default="http://127.0.0.1:18810")
ap.add_argument("--side", action="store_true")
ap.add_argument("--timeout", type=float, default=180)
ap.add_argument("text")
a = ap.parse_args()
require_loopback(a.url, "--url（/v1/auth/login 只剩本机回环免登录）")


async def main():
    async with aiohttp.ClientSession() as s:
        r = await (await s.post(a.url + "/v1/auth/login", json={"node_id": "drv-chat", "platform": "web", "display_name": "联调驱动", "internal": True})).json()
        cur = (await (await s.get(a.url + "/v1/health")).json()).get("seq", 0)  # 只看新事件，不要补推
        ws = await s.ws_connect(a.url.replace("http", "ws", 1) + "/v1/ws")
        # 聊天读者（同 web/src/lib/client.ts）：声明 stream v2；助手消息一开始就订阅，正文按 stream.frame 的字节偏移拼，终态带 text 时以它为准
        await ws.send_json({"type": "hello", "stream_modes": ["v2"], "connection_role": "reader", "access_token": r["access_token"], "node_id": "drv-chat", "platform": "web", "last_seq": cur})
        print("hello:", (await ws.receive_json()).get("type"))
        await ws.send_json({"type": "req", "id": "d1", "method": "devices.list", "params": {}})
        await ws.send_json({"type": "req", "id": "c1", "method": "chat.stream", "params": {"text": a.text, **({"side": True} if a.side else {})}})
        t0, mid, sid = time.time(), None, None
        reply_bytes: dict[str, bytes] = {}  # 助手 message_id → 已拼好的正文（UTF-8 字节）
        reply_session: dict[str, str] = {}

        def put_text(message_id: str, start: int, chunk: bytes) -> None:
            current = reply_bytes.get(message_id, b"")
            if start > len(current) or start + len(chunk) <= len(current):
                return  # 有缺口（丢帧）或已经有了：等快照 / 终态补
            reply_bytes[message_id] = current[:start] + chunk
            print(".", end="", flush=True)

        def accept_snapshot(snapshot: dict) -> None:
            prefix = ((snapshot.get("channels") or {}).get("text") or {}).get("text")
            if isinstance(prefix, str):
                put_text(snapshot["message_id"], 0, prefix.encode())

        def reply_text() -> str:
            return "".join(body.decode("utf-8", "replace") for message_id, body in reply_bytes.items() if reply_session.get(message_id) == sid)

        while time.time() - t0 < a.timeout:
            try: f = await ws.receive_json(timeout=a.timeout)
            except Exception as e: print("ws:", e); break
            if f.get("type") == "res":
                if isinstance(f.get("result"), dict) and f["result"].get("type") == "stream.snapshot":
                    accept_snapshot(f["result"]); continue
                print("res", f["id"], json.dumps(f.get("result") or f.get("error"), ensure_ascii=False)[:400])
                if f["id"] == "c1": mid, sid = (f.get("result") or {}).get("message_id"), (f.get("result") or {}).get("session_id")
            elif f.get("type") == "stream.frame" and f.get("channel") == "text":
                reply_session[f["message_id"]] = f.get("session_id")
                put_text(f["message_id"], int(f.get("start") or 0), (f.get("text") or "").encode())
            elif f.get("type") == "stream.snapshot":
                accept_snapshot(f)
            elif f.get("type") == "event":
                ev, p = f["event"], f.get("payload", {})
                if ev == "delta.message_start" and p.get("role") != "user" and p.get("generation"):
                    reply_session[p["message_id"]] = p.get("session_id")
                    await ws.send_json({"type": "req", "id": "snap-" + p["message_id"], "method": "chat.stream.snapshot",
                                        "params": {"session_id": p["session_id"], "message_id": p["message_id"], "request_id": "snap-" + p["message_id"]}})
                if mid is None: continue
                if ev in ("delta.message_done", "delta.message_patch") and isinstance(p.get("text"), str):
                    reply_session[p["message_id"]] = p.get("session_id")
                    reply_bytes[p["message_id"]] = p["text"].encode()
                elif ev in ("delta.tool_started", "delta.tool_completed"):
                    print(f"\n{ev}", json.dumps(p, ensure_ascii=False)[:300])
                elif ev == "delta.turn_done" and p.get("session_id") == sid: break
        text = reply_text()
        if not text and sid:  # 订阅前这条消息就写完了（快照只回终态、不带正文）：同 web 端，以持久历史为准
            await ws.send_json({"type": "req", "id": "h1", "method": "chat.history", "params": {"session_id": sid, "limit": 10}})
            while True:
                f = await ws.receive_json(timeout=10)
                if f.get("type") == "res" and f["id"] == "h1":
                    history = (f.get("result") or {}).get("messages") or []
                    user_index = next((index for index, message in enumerate(history) if message.get("message_id") == mid), -1)
                    text = "".join(message.get("text") or "" for message in history[user_index + 1:] if message.get("role") == "assistant")
                    break
        print("\n回复：", text[:800], f"\n用时 {time.time()-t0:.1f}s")
        if a.side and sid:  # 跑完删掉自己开的旁聊，不在用户的旁聊列表里留联调会话（F39）；session.delete 由 sessions-rpc 提供
            await ws.send_json({"type": "req", "id": "del", "method": "session.delete", "params": {"session_id": sid}})
            while True:
                f = await ws.receive_json(timeout=10)
                if f.get("type") == "res" and f["id"] == "del":
                    print("删除旁聊", sid, "ok" if f.get("ok") else f.get("error")); break


asyncio.run(main())
