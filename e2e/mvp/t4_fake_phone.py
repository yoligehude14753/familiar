#!/usr/bin/env python3
# 干什么：T4「相册来了一批素材」场景验证用的假安卓节点，只连临时 Core（不要对在用的 Core 跑）。按真机的协议：登录、node.register 相册命令、
#   device.data.publish 上报相册新增（photos 条目同 MediaRows.item），回 photos.search / upload / upload_status / save / save_status：
#   upload 从素材副本目录读原文件，视频和 >8 MB 的走 /v1/uploads 分块续传、其余 /v1/files（同 PhotosCommands）；save 按 url 下载产物存进 --phone-dir 下的
#   Movies/Familiar 等目录（同 MediaRows.saveDir）。之后等主动产出交付、记下预览卡，--reply 非空时在卡上回一句（chat.stream reply_to=卡），等第二版。
#   全程把关键事件写进 --out（JSON），给 t4-chain 报告逐阶段取证。
# 怎么跑：python3 e2e/mvp/t4_fake_phone.py --url http://127.0.0.1:<端口> --media <素材副本目录> --meta photos.json --phone-dir <目录> --out evidence.json \
#           [--reply "再剪个 15 秒的"] [--wait-work 5400] [--wait-reply 3600]
#   photos.json：[{photo_id, media, name, mime, size, taken_at, album, source, duration_ms, width, height, location}]（ffprobe 预先读好）。
# 依赖：Python ≥ 3.11、aiohttp。令牌不打印。
from __future__ import annotations

import argparse
import asyncio
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiohttp

CHUNKED_FROM = 8 * 1024 * 1024
SAVE_DIRS = {"video/": "Movies/Familiar/", "image/": "Pictures/Familiar/"}


def stamp() -> str:
    return datetime.now().strftime("%H:%M:%S")


class Phone:
    def __init__(self, http: aiohttp.ClientSession, a: argparse.Namespace):
        self.http, self.a = http, a
        self.url = a.url.rstrip("/")
        self.meta: list[dict] = json.loads(Path(a.meta).read_text(encoding="utf-8"))
        self.by_id = {m["photo_id"]: m for m in self.meta}
        self.token, self.ws, self.n = "", None, 0
        self.pending: dict[str, asyncio.Future] = {}
        self.events: list[dict] = []
        self.uploads: dict[str, dict] = {}
        self.saves: dict[str, dict] = {}
        self.log: list[dict] = []
        self.cond = asyncio.Condition()

    def note(self, what: str, **kw: Any) -> None:
        row = {"at": stamp(), "what": what, **kw}
        self.log.append(row)
        print(json.dumps(row, ensure_ascii=False)[:400], flush=True)

    # ---------- 连接 ----------
    async def login(self) -> None:
        body = {"passphrase": "", "node_id": self.a.node_id, "platform": "android", "display_name": "T4 测试手机", "device_family": "phone"}
        async with self.http.post(self.url + "/v1/auth/login", json=body) as r:
            d = await r.json(content_type=None)
            assert r.status == 200, f"登录失败 HTTP {r.status} {d.get('error')}"
            self.token = d["access_token"]

    async def connect(self) -> None:
        self.ws = await self.http.ws_connect(self.url.replace("http", "ws", 1) + "/v1/ws", heartbeat=20, max_msg_size=0)
        await self.ws.send_json({"type": "hello", "connection_role": "control", "access_token": self.token, "node_id": self.a.node_id, "platform": "android", "last_seq": 0})
        asyncio.ensure_future(self._read())
        f = await self.wait(lambda e: e.get("type") in ("hello_ok", "error"), 15)
        assert f["type"] == "hello_ok", f

    async def _read(self) -> None:
        async for m in self.ws:
            if m.type != aiohttp.WSMsgType.TEXT:
                continue
            f = json.loads(m.data)
            if f.get("type") == "res" and f.get("id") in self.pending:
                self.pending.pop(f["id"]).set_result(f)
                continue
            if f.get("type") == "invoke":
                asyncio.ensure_future(self._answer(f))
            async with self.cond:
                self.events.append(f)
                self.cond.notify_all()

    async def wait(self, pred, timeout: float, start: int = 0) -> dict:
        end, i = time.monotonic() + timeout, start
        async with self.cond:
            while True:
                while i < len(self.events):
                    i += 1
                    if pred(self.events[i - 1]):
                        return self.events[i - 1]
                left = end - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"{timeout:.0f}s 内没等到")
                try:
                    await asyncio.wait_for(self.cond.wait(), left)
                except asyncio.TimeoutError:
                    pass

    async def req(self, method: str, params: dict | None = None, timeout: float = 120) -> dict:
        self.n += 1
        rid = f"t4_{self.n}"
        fut = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        await self.ws.send_json({"type": "req", "id": rid, "method": method, "params": params or {}})
        f = await asyncio.wait_for(fut, timeout)
        if not f.get("ok", True) or f.get("error"):
            raise RuntimeError(f"{method}: {f.get('error')}")
        return f.get("result") or {}

    # ---------- 节点命令 ----------
    COMMANDS = {
        "photos.search": ({"media": "string", "limit": "integer", "start_date": "string", "end_date": "string"}, [], 30000),
        "photos.meta_summary": ({"start_date": "string", "end_date": "string"}, [], 30000),
        "photos.upload": ({"photo_ids": "array"}, ["photo_ids"], 30000),
        "photos.upload_status": ({"upload_id": "string"}, ["upload_id"], 10000),
        "photos.save": ({"url": "string", "name": "string", "mime": "string", "size": "integer"}, ["url", "name"], 30000),
        "photos.save_status": ({"save_id": "string"}, ["save_id"], 10000),
    }

    async def register(self) -> None:
        cmds = [{"name": n, "description": n, "timeout_ms": t,
                 "params_schema": {"type": "object", "properties": {k: {"type": v} for k, v in props.items()}, "required": req}}
                for n, (props, req, t) in self.COMMANDS.items()]
        await self.req("node.register", {"node_id": self.a.node_id, "display_name": "T4 测试手机", "platform": "android", "commands": cmds,
                                         "permissions": {"photos": "granted", "notifications": "granted", "background": "granted"}})

    async def _answer(self, f: dict) -> None:
        cmd, p = f.get("command"), f.get("params") or {}
        self.note("invoke", command=cmd, params={k: v for k, v in p.items() if k != "url"} | ({"url": p["url"]} if "url" in p else {}))
        try:
            res = await getattr(self, "c_" + cmd.replace(".", "_"))(p)
            ok, err = True, None
        except Exception as e:  # noqa: BLE001
            res, ok, err = None, False, {"code": "internal", "message": str(e)}
        await self.req("client.invoke.result", {"invoke_id": f["id"], "ok": ok, "result": res, **({"error": err} if err else {})})

    def _row(self, m: dict) -> dict:
        return {k: m[k] for k in ("photo_id", "media", "name", "mime", "size", "taken_at", "album", "source", "width", "height") if k in m} | \
               {"duration_sec": round(m.get("duration_ms", 0) / 1000)}

    async def c_photos_search(self, p: dict) -> dict:
        rows = [self._row(m) for m in self.meta][: int(p.get("limit") or 50)]
        return {"photos": rows, "count": len(rows), "total": len(self.meta)}

    async def c_photos_meta_summary(self, p: dict) -> dict:
        return {"total": len(self.meta), "videos": sum(m["media"] == "video" for m in self.meta), "albums": [{"album": "Camera", "count": len(self.meta)}]}

    async def c_photos_upload(self, p: dict) -> dict:
        ids = [str(x) for x in p.get("photo_ids") or []]
        bad = [i for i in ids if i not in self.by_id]
        if not ids or bad:
            raise ValueError(f"photo_ids 不对：{bad or '空'}")
        uid = f"pu_{len(self.uploads) + 1}"
        self.uploads[uid] = {"upload_id": uid, "status": "running", "done": 0, "total": len(ids), "files": [], "errors": []}
        asyncio.ensure_future(self._upload(uid, ids))
        return {"upload_id": uid, "status": "running", "total": len(ids)}

    async def _upload(self, uid: str, ids: list[str]) -> None:
        j = self.uploads[uid]
        for pid in ids:
            m = self.by_id[pid]
            t0 = time.monotonic()
            try:
                f = await (self._chunked(m) if m["media"] == "video" or m["size"] > CHUNKED_FROM else self._multipart(m))
                j["files"].append({"photo_id": pid, "file_id": f["file_id"], "name": m["name"], "mime": m["mime"], "size": m["size"]})
                self.note("uploaded", photo_id=pid, name=m["name"], size=m["size"], secs=round(time.monotonic() - t0, 1), file_id=f["file_id"])
            except Exception as e:  # noqa: BLE001
                j["errors"].append({"photo_id": pid, "error": str(e)[:300]})
                self.note("upload_failed", photo_id=pid, error=str(e)[:300])
            j["done"] += 1
        j["status"] = "done" if not j["errors"] else ("partial" if j["files"] else "failed")

    def _auth(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    async def _multipart(self, m: dict) -> dict:
        data = aiohttp.FormData()
        data.add_field("file", open(Path(self.a.media) / m["name"], "rb"), filename=m["name"], content_type=m["mime"])
        async with self.http.post(self.url + "/v1/files", data=data, headers=self._auth()) as r:
            d = await r.json(content_type=None)
            if r.status != 200:
                raise RuntimeError(f"/v1/files HTTP {r.status} {d.get('error')}")
            return (d.get("files") or [d])[0]

    async def _chunked(self, m: dict) -> dict:
        async with self.http.post(self.url + "/v1/uploads", json={"name": m["name"], "size": m["size"]}, headers=self._auth()) as r:
            d = await r.json(content_type=None)
            if r.status != 200:
                raise RuntimeError(f"/v1/uploads HTTP {r.status} {d.get('error')}")
        upid, off, chunk = d["upload_id"], int(d.get("offset") or 0), min(int(d.get("chunk_size") or 8 << 20), 16 << 20)
        with open(Path(self.a.media) / m["name"], "rb") as fh:
            while off < m["size"]:
                fh.seek(off)
                body = fh.read(chunk)
                async with self.http.put(f"{self.url}/v1/uploads/{upid}?offset={off}", data=body, headers=self._auth()) as r:
                    d = await r.json(content_type=None)
                    if r.status == 409:
                        off = int(d["offset"])
                        continue
                    if r.status != 200:
                        raise RuntimeError(f"PUT /v1/uploads HTTP {r.status} {d.get('error')}")
                    off = int(d["offset"])
                    if d.get("file"):
                        return d["file"]
        raise RuntimeError("传满了却没拿到 file")

    async def c_photos_upload_status(self, p: dict) -> dict:
        j = self.uploads.get(str(p.get("upload_id")))
        if not j:
            raise ValueError("没有这个 upload_id")
        return dict(j)

    async def c_photos_save(self, p: dict) -> dict:
        url, name, mime = str(p.get("url") or ""), str(p.get("name") or ""), str(p.get("mime") or "application/octet-stream")
        if not url.startswith("/v1/artifacts/") or not name:
            raise ValueError("url 只认 /v1/artifacts/<id>/file，name 必填")
        rel = next((d for k, d in SAVE_DIRS.items() if mime.startswith(k)), "Download/Familiar/")
        sid = f"ps_{len(self.saves) + 1}"
        self.saves[sid] = {"save_id": sid, "status": "running", "name": name, "relative_path": rel}
        asyncio.ensure_future(self._save(sid, url, name, rel))
        return {"save_id": sid, "status": "running", "name": name, "relative_path": rel}

    async def _save(self, sid: str, url: str, name: str, rel: str) -> None:
        j = self.saves[sid]
        try:
            dest = Path(self.a.phone_dir) / rel / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():  # 同 MediaStore：重名加后缀，不覆盖已存的第一版
                dest = dest.with_name(f"{dest.stem} ({int(time.time())}){dest.suffix}")
            async with self.http.get(self.url + url, headers=self._auth()) as r:
                if r.status != 200:
                    raise RuntimeError(f"下载 HTTP {r.status}")
                with open(dest, "wb") as fh:
                    async for b in r.content.iter_chunked(1 << 20):
                        fh.write(b)
            j.update(status="done", result={"name": dest.name, "relative_path": rel, "uri": f"file://{dest}", "size": dest.stat().st_size})
            self.note("saved_to_phone", path=str(dest), size=dest.stat().st_size)
        except Exception as e:  # noqa: BLE001
            j.update(status="failed", error=str(e)[:300])
            self.note("save_failed", error=str(e)[:300])

    async def c_photos_save_status(self, p: dict) -> dict:
        j = self.saves.get(str(p.get("save_id")))
        if not j:
            raise ValueError("没有这个 save_id")
        return dict(j)

    # ---------- 场景 ----------
    async def publish(self) -> None:
        now = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        items = [{k: v for k, v in m.items() if v is not None} | {"added_at": now} for m in self.meta]
        r = await self.req("device.data.publish", {"device_id": self.a.node_id, "source": "photos", "items": items})
        self.note("published", count=len(items), result=r)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--node-id", default="t4-phone")
    ap.add_argument("--media", required=True)
    ap.add_argument("--meta", required=True)
    ap.add_argument("--phone-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--reply", default="")
    ap.add_argument("--wait-work", type=float, default=5400)
    ap.add_argument("--wait-reply", type=float, default=3600)
    ap.add_argument("--no-publish", action="store_true", help="重连续跑：不再上报相册（第一阶段已过）")
    a = ap.parse_args()
    ev: dict[str, Any] = {"started": stamp()}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_read=600)) as http:
        ph = Phone(http, a)
        try:
            await ph.login()
            await ph.connect()
            await ph.register()
            ph.note("registered")
            mark = len(ph.events)
            if not a.no_publish:
                await ph.publish()
            done = await ph.wait(lambda e: e.get("event") == "proactive.work_updated" and e["payload"].get("status") in ("done", "failed", "skipped"),
                                 a.wait_work, mark)
            ev["work_event"] = done.get("payload")
            ph.note("work_event", event=done.get("event"), payload=done.get("payload"))
            card = await ph.wait(lambda e: e.get("event") == "proactive.work_updated" and e["payload"].get("change") == "delivered", 600, mark)
            ev["card_event"] = card.get("payload")
            hist = await ph.req("chat.history", {"limit": 20})
            cards = [(m["message_id"], p) for m in hist.get("messages", []) for p in m.get("presentations") or [] if p.get("kind") == "proactive_card"]
            ev["card"] = cards[-1][1] if cards else None
            ev["card_message"] = next((m["text"] for m in hist.get("messages", []) if cards and m["message_id"] == cards[-1][0]), None)
            ph.note("card", card=ev["card"], text=ev["card_message"])
            if a.reply and cards:
                m2 = len(ph.events)
                r = await ph.req("chat.stream", {"text": a.reply, "reply_to": cards[-1][1]["id"]})
                ph.note("replied", ack=r)
                fin = await ph.wait(lambda e: e.get("event") == "delta.turn_done" and e["payload"].get("session_id") == r.get("session_id"), a.wait_reply, m2)
                ev["reply_end"] = fin.get("payload")
                hist = await ph.req("chat.history", {"limit": 10})
                ev["reply_messages"] = [{"role": m["role"], "text": m["text"][:2000], "tools": [t["name"] for t in m.get("tools") or []],
                                         "presentations": [p.get("kind") for p in m.get("presentations") or []]} for m in hist.get("messages", [])[-4:]]
                ph.note("reply_done", messages=ev["reply_messages"])
        except Exception as e:  # noqa: BLE001
            ev["error"] = f"{type(e).__name__}: {e}"
            ph.note("error", error=ev["error"])
        finally:
            ev["log"], ev["uploads"], ev["saves"] = ph.log, ph.uploads, ph.saves
            ev["phone_files"] = sorted(str(p.relative_to(a.phone_dir)) + f" ({p.stat().st_size})" for p in Path(a.phone_dir).rglob("*") if p.is_file())
            Path(a.out).write_text(json.dumps(ev, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if "error" not in ev else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
