#!/usr/bin/env python3
# 干什么：对一个临时 Core 跑 MVP T8（调研出 PPT）：上传附件、在主聊天发原话、等这一轮结束，再发第二句；全部事件存 jsonl，
#   结束后导出 chat.history、artifacts.list、pptx 的 artifacts.versions / 分享链接，写 summary.json 供人工按 7 个阶段判。
#   --stop：另开一条旁聊发同一句，等到第 N 个联网步骤后 chat.cancel，记停止汇报。
# 怎么跑（只对临时 Core，不对线上）：python3 e2e/mvp/run_t8.py --url http://127.0.0.1:<端口> --file 附件.md --out 目录 [--stop-after 3] [--skip-main]
# 依赖：aiohttp；协议同 run_core_b.Conn。
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_core_b import Conn  # noqa: E402

ASK = "我想在自己电脑上用本地模型跑 personal agent，该用哪个 harness？结合我附的这份材料，给我做一份能发给团队的 PPT。"
FOLLOW = "别给我星标数，我要看真实踩坑"
WEB = ("web_search", "web_fetch.open", "web_fetch", "browser.browse", "web_fetch.find", "web_fetch.cite")


def dump(c: Conn, path: Path, start: int = 0) -> None:
    with path.open("a", encoding="utf-8") as f:
        for fr in c.frames[start:]:
            f.write(json.dumps({"t": time.time(), **fr}, ensure_ascii=False) + "\n")


async def turn(c: Conn, items: list, out: Path, tag: str, timeout: float, sid: str | None = None, side: bool = False) -> dict:
    start = c.mark()
    t0 = time.time()
    params: dict = {"items": items}
    if sid:
        params["session_id"] = sid
    if side:
        params["side"] = True
    ack = await c.req("chat.stream", params)
    sid = ack["session_id"]
    print(f"[{tag}] 已发出 session={sid}", flush=True)
    seen = start
    while True:
        try:
            done = await c.event("delta.turn_done", 30, seen, session_id=sid)
            break
        except TimeoutError:
            for fr in c.frames[seen:]:
                p = fr.get("payload") or {}
                if fr.get("event") == "delta.tool_started" and p.get("session_id") == sid:
                    w = p.get("web") or {}
                    print(f"  {time.time() - t0:6.0f}s 开始 {p.get('name')} {w.get('query') or w.get('url') or p.get('doing') or ''}"[:200], flush=True)
            seen = c.mark()
            if time.time() - t0 > timeout:
                raise
    for fr in c.frames[seen:]:
        p = fr.get("payload") or {}
        if fr.get("event") == "delta.tool_started" and p.get("session_id") == sid:
            print(f"  开始 {p.get('name')}", flush=True)
    dump(c, out / f"{tag}.jsonl", start)
    secs = time.time() - t0
    print(f"[{tag}] 结束 status={done['payload'].get('status')} 用时 {secs:.0f}s", flush=True)
    return {"session_id": sid, "secs": secs, "status": done["payload"].get("status"), "start": start}


def steps(c: Conn, start: int, sid: str) -> list[dict]:
    out = []
    for fr in c.frames[start:]:
        p = fr.get("payload") or {}
        if fr.get("event") == "delta.tool_completed" and p.get("session_id") == sid:
            out.append({"name": p.get("name"), "status": p.get("status"), "web": p.get("web"), "summary": (p.get("summary") or "")[:200]})
    return out


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--file", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--timeout", type=float, default=2400)
    ap.add_argument("--stop-after", type=int, default=0, help="旁聊里第几个联网步骤完成后点停止；0 不测")
    ap.add_argument("--skip-main", action="store_true")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    summary: dict = {}
    async with aiohttp.ClientSession() as http:
        c = Conn(http, a.url, "t8-local", "t8-drive")
        await c.login()
        await c.connect()
        if not a.skip_main:
            form = aiohttp.FormData()
            form.add_field("file", Path(a.file).read_bytes(), filename=Path(a.file).name, content_type="text/markdown")
            async with http.post(a.url + "/v1/files", data=form, headers={"Authorization": f"Bearer {c.token}"}) as r:
                fid = (await r.json())["files"][0]["file_id"]
            t1 = await turn(c, [{"type": "text", "text": ASK}, {"type": "file", "file_id": fid}], out, "round1", a.timeout)
            summary["round1"] = {**t1, "steps": steps(c, t1["start"], t1["session_id"]), "text": c.text_of(t1["session_id"], t1["start"])}
            t2 = await turn(c, [{"type": "text", "text": FOLLOW}], out, "round2", a.timeout, sid=t1["session_id"])
            summary["round2"] = {**t2, "steps": steps(c, t2["start"], t2["session_id"]), "text": c.text_of(t2["session_id"], t2["start"])}
            summary["history"] = await c.req("chat.history", {"session_id": t1["session_id"], "limit": 200})
            arts = (await c.req("artifacts.list", {})).get("artifacts") or []
            summary["artifacts"] = arts
            for x in arts:
                if x.get("ext") == "pptx":
                    x["versions"] = await c.req("artifacts.versions", {"artifact_id": x["artifact_id"]})
                    x["share"] = await c.req("artifacts.share", {"artifact_id": x["artifact_id"]})
        if a.stop_after:
            start = c.mark()
            ack = await c.req("chat.stream", {"text": ASK.replace("结合我附的这份材料，", ""), "side": True})
            sid, n = ack["session_id"], 0
            while n < a.stop_after:
                f = await c.wait(lambda f: f.get("event") == "delta.tool_completed" and (f.get("payload") or {}).get("session_id") == sid
                                 and (f["payload"].get("name") in WEB), 900, c.mark())
                n += 1
                print(f"[stop] 第 {n} 个联网步骤 {f['payload'].get('name')}", flush=True)
            await asyncio.sleep(3)
            t_stop = time.time()
            await c.req("chat.cancel", {"session_id": sid})
            done = await c.event("delta.turn_done", 120, start, session_id=sid)
            await asyncio.sleep(8)
            dump(c, out / "stop.jsonl", start)
            hist = await c.req("chat.history", {"session_id": sid, "limit": 100})
            summary["stop"] = {"session_id": sid, "status": done["payload"].get("status"), "stop_to_done_s": round(time.time() - t_stop, 1),
                               "steps": steps(c, start, sid), "history": hist}
        (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        await c.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
