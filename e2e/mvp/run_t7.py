#!/usr/bin/env python3
# 干什么：对一个已部署的 Core 跑 MVP 样例 T7（猫抓板打地鼠：一句目标 + 四轮修改），同时可并行开一条 T8 类调研（B10），
#   首轮发出后断开连接若干秒再连回来（B9）。每轮记下工具调用、回复、产物版本，取回每一版的站点文件和手机尺寸试玩结果，写到 --out 目录。
# 怎么跑：python3 e2e/mvp/run_t7.py --url http://127.0.0.1:18871 --out ~/t7-run [--away 300] [--t8] [--public https://familiar.example]
#   试玩要 playwright（Core 的 venv 自带）；没有就只取文件不试玩。
# 对在用的 Core：internal 登录、只开旁聊（标题前加 [T7] / [T8]），结束拒掉本次会话的待审批、归档本次旁聊、吊销本次令牌；不删产物。
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_core_b import Conn, RpcFail  # noqa: E402

GOAL = "给我做个猫抓板主题的打地鼠小游戏，手机上能玩。"
ROUNDS = ["地鼠换成猫爪，打中了要有抓挠的效果。",
          "加个 60 秒倒计时，结束后显示最高分，下次打开还在。",
          "在我手机上猫爪太小点不中。",
          "回到没有倒计时的那版给我看看。"]
T8 = "我想在自己电脑上用本地模型跑 personal agent，该用哪个 harness？给我做一份能发给团队的 PPT。"
NONCE = os.urandom(3).hex()

PLAY_JS = """async () => {
  const vis = e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 4 && r.height > 4 && s.visibility !== 'hidden' && s.display !== 'none' && r.bottom > 0 && r.top < innerHeight; };
  const txt = () => document.body.innerText;
  const btns = [...document.querySelectorAll('button,[role=button],a')].filter(vis);
  const start = btns.find(b => /开始|start|play|再来/i.test(b.innerText));
  return {text: txt().slice(0, 400), start: start ? start.innerText.trim() : null, buttons: btns.map(b => b.innerText.trim()).slice(0, 12)};
}"""


def ts() -> str:
    return time.strftime("%H:%M:%S")


class T7:
    def __init__(self, args, http):
        self.args, self.http = args, http
        self.out = Path(args.out).expanduser()
        self.out.mkdir(parents=True, exist_ok=True)
        self.log_f = (self.out / "log.txt").open("a", encoding="utf-8")
        self.nodes: set[str] = set()
        self.sessions: dict[str, str] = {}
        self.summary: dict = {"url": args.url, "nonce": NONCE, "rounds": []}

    def step(self, msg: str) -> None:
        line = f"[{ts()}] {msg}"
        print(line, flush=True)
        self.log_f.write(line + "\n")
        self.log_f.flush()

    async def conn(self, tag: str) -> Conn:
        c = Conn(self.http, self.args.url, "", f"mvp-t7-{tag}-{NONCE}")
        await c.login()
        self.nodes.add(c.node_id)
        await c.connect()
        return c

    def dump(self, c: Conn, name: str) -> None:
        with (self.out / f"frames-{name}.jsonl").open("a", encoding="utf-8") as f:
            for fr in c.frames:
                f.write(json.dumps(fr, ensure_ascii=False) + "\n")

    def tools_of(self, c: Conn, sid: str, start: int) -> list[dict]:
        out = []
        for f in c.frames[start:]:
            p = f.get("payload") or {}
            if p.get("session_id") != sid:
                continue
            if f.get("event") == "delta.tool_started":
                out.append({"name": p.get("name") or p.get("tool"), "args": p.get("args"), "doing": p.get("doing")})
            elif f.get("event") == "delta.tool_completed" and out:
                out[-1]["status"] = p.get("status")
                out[-1]["summary"] = str(p.get("summary") or p.get("result") or "")[:300]
        return out

    async def approve_loop(self, c: Conn, sids: set[str], stop: asyncio.Event) -> None:
        """本次会话的审批：一律 deny（工作区内执行、产物、对外发送、付款都不放），并原样记下卡的内容。"""
        seen: set[str] = set()
        while not stop.is_set():
            try:
                for ap in (await c.req("approvals.list"))["approvals"]:
                    if ap["session_id"] not in sids or ap["approval_id"] in seen:
                        continue
                    seen.add(ap["approval_id"])
                    card = ap.get("card") or {}
                    self.step(f"[审批] {ap.get('tool')} kind={ap.get('kind')} card={json.dumps(card, ensure_ascii=False)[:300]} → 拒绝")
                    await c.req("approval.decide", {"approval_id": ap["approval_id"], "decision": "deny"})
            except Exception as e:  # noqa: BLE001
                self.step(f"[审批] 轮询失败 {e}")
            try:
                await asyncio.wait_for(stop.wait(), 10)
            except asyncio.TimeoutError:
                pass

    async def snapshot(self, c: Conn, sid: str, label: str) -> dict:
        """这个会话里产物的现状：产物、版本、站点地址；取回当前站点文件、手机尺寸试玩。"""
        arts = (await c.req("artifacts.list"))["artifacts"]
        hist = (await c.req("chat.history", {"session_id": sid, "limit": 200}))["messages"]
        ids_in_chat: set[str] = set()

        def walk(o) -> None:
            if isinstance(o, dict):
                if isinstance(o.get("artifact_id"), str):
                    ids_in_chat.add(o["artifact_id"])
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)
        for m in hist:
            walk(m.get("presentations") or [])
            for t in m.get("tools") or []:
                for aid in re.findall(r"art_[0-9a-f]{12}", str(t.get("summary") or "")):
                    ids_in_chat.add(aid)
        mine = [a for a in arts if a["artifact_id"] in ids_in_chat or a.get("session_id") == sid]
        snap = {"label": label, "artifacts": []}
        for a in mine:
            item = {k: a.get(k) for k in ("artifact_id", "title", "kind", "type", "url", "updated_at")}
            try:
                v = await c.req("artifacts.versions", {"artifact_id": a["artifact_id"]})
                item["versions"] = [{k: x.get(k) for k in ("version", "kind", "reverted_to", "current")} | {"site_url": (x.get("file") or {}).get("site_url")}
                                    for x in v.get("versions", [])]
            except RpcFail as e:
                item["versions_error"] = str(e)
            snap["artifacts"].append(item)
        self.step(f"[产物 {label}] {json.dumps(snap['artifacts'], ensure_ascii=False)[:800]}")
        return snap

    async def fetch_site(self, url_path: str, label: str) -> dict:
        """按客户端拿到的地址取页面（相对地址拼 --url；另按 --public 试公网入口），存下 HTML。"""
        res = {}
        for base_name, base in (("lan", self.args.url), ("public", self.args.public)):
            if not base or not url_path:
                continue
            u = url_path if url_path.startswith("http") else base.rstrip("/") + url_path
            try:
                async with self.http.get(u, timeout=aiohttp.ClientTimeout(total=20)) as r:
                    body = await r.read()
                    res[base_name] = {"url": u, "status": r.status, "cache": r.headers.get("Cache-Control"), "len": len(body)}
                    if base_name == "lan" and r.status == 200:
                        (self.out / f"site-{label}.html").write_bytes(body)
            except Exception as e:  # noqa: BLE001
                res[base_name] = {"url": u, "error": str(e)[:200]}
        return res

    async def play(self, url: str, label: str) -> dict:
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            return {"skipped": "no playwright"}
        res: dict = {}
        async with async_playwright() as p:
            b = await p.chromium.launch()
            try:
                pg = await b.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
                errs: list[str] = []
                pg.on("pageerror", lambda e: errs.append(str(e)[:200]))
                await pg.goto(url, wait_until="load", timeout=30000)
                await pg.wait_for_timeout(1500)
                res["before"] = await pg.evaluate(PLAY_JS)
                await pg.screenshot(path=str(self.out / f"play-{label}-0.png"))
                if res["before"].get("start"):
                    await pg.get_by_text(res["before"]["start"], exact=True).first.click(timeout=5000)
                    await pg.wait_for_timeout(1200)
                hits = 0
                for _ in range(40):  # 点当前冒出来的目标：页面里带 paw/mole/active/up 的可见元素
                    el = await pg.query_selector("[class*=active] , [class*=show] , [class*=up]:not(button), .mole.visible, .paw.visible")
                    if el:
                        try:
                            box = await el.bounding_box()
                            if box:
                                res.setdefault("target_px", (round(box["width"]), round(box["height"])))
                                await pg.touchscreen.tap(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                                hits += 1
                        except Exception:  # noqa: BLE001
                            pass
                    await pg.wait_for_timeout(250)
                res["taps"] = hits
                res["after"] = await pg.evaluate("() => document.body.innerText.slice(0, 400)")
                for _ in range(80):  # 等这一局结束（最多再等 80 s）：出现结束 / 最高分 / 再来一局
                    t = await pg.evaluate("() => document.body.innerText")
                    if any(k in t for k in ("结束", "再来", "Game Over", "时间到", "游戏结束")):
                        res["end"] = t[:400]
                        break
                    await pg.wait_for_timeout(1000)
                await pg.screenshot(path=str(self.out / f"play-{label}-2.png"))
                await pg.reload(wait_until="load")
                await pg.wait_for_timeout(1500)
                res["after_reload"] = await pg.evaluate("() => document.body.innerText.slice(0, 300)")
                res["store"] = await pg.evaluate("() => { try { return JSON.stringify(Object.assign({}, localStorage)).slice(0, 300) } catch (e) { return String(e) } }")
                await pg.screenshot(path=str(self.out / f"play-{label}-1.png"))
                res["errors"] = errs
            finally:
                await b.close()
        return res

    async def wait_done(self, c: Conn, sid: str, start: int, timeout: float) -> dict:
        return await c.event("delta.turn_done", timeout, start, session_id=sid)

    async def round(self, c: Conn, sid: str | None, text: str, n: int) -> tuple[Conn, str]:
        t0, start = time.monotonic(), c.mark()
        params = {"text": text, "side": True} if sid is None else {"text": text, "session_id": sid}
        r = await c.req("chat.stream", params)
        sid = r["session_id"]
        if n == 0:
            self.sessions["T7"] = sid
            await c.req("session.rename", {"session_id": sid, "title": f"[T7] 猫抓板打地鼠 {NONCE}"})
        self.step(f"T7 第 {n} 轮发出：{text}（sid={sid}）")
        rec: dict = {"n": n, "text": text}
        if n == 0 and self.args.away > 0:
            first = await c.wait(lambda f: (f.get("payload") or {}).get("session_id") == sid and f.get("event") in ("delta.text_append", "delta.tool_started"), 300, start)
            seq, epoch = c.last_seq(), c.hello.get("epoch")
            self.step(f"[B9] 收到首个 {first.get('event')}，{time.monotonic() - t0:.1f}s 后断开，离开 {self.args.away:.0f}s（seq={seq}）")
            tools_before = self.tools_of(c, sid, start)
            self.dump(c, "t7-a")
            await c.close()
            if self.args.t8:
                self.t8_task = asyncio.ensure_future(self.run_t8())
            await asyncio.sleep(self.args.away)
            c = Conn(self.http, self.args.url, "", c.node_id)
            c.token = (await self._relogin(c))
            hello = await c.connect(last_seq=seq, epoch=epoch)
            self.step(f"[B9] 重连 hello_ok replay={hello.get('replay') or hello.get('resumed')} seq={hello.get('seq')}")
            await asyncio.sleep(3)
            mine = [f for f in c.frames if (f.get("payload") or {}).get("session_id") == sid]
            done_now = any(f.get("event") == "delta.turn_done" for f in mine)
            hist = (await c.req("chat.history", {"session_id": sid, "limit": 50}))["messages"]
            st = await c.req("sessions.get", {"session_id": sid})
            st = st.get("session", st) if isinstance(st, dict) else {}
            rec["b9"] = {"done_in_replay": done_now, "replayed_frames": len(mine), "history_roles": [m["role"] for m in hist],
                         "last_assistant": next((m["text"][:300] for m in reversed(hist) if m["role"] == "assistant"), None),
                         "streaming": any(m.get("streaming") for m in hist), "status": st.get("status")}
            self.step(f"[B9] 回来后：{json.dumps(rec['b9'], ensure_ascii=False)[:600]}")
            if not done_now and st.get("status") != "idle":
                await self.wait_done(c, sid, 0, self.args.t_round)
            rec["tools"] = tools_before + self.tools_of(c, sid, 0)
        else:
            await self.wait_done(c, sid, start, self.args.t_round)
            rec["tools"] = self.tools_of(c, sid, start)
        rec["secs"] = round(time.monotonic() - t0)
        hist = (await c.req("chat.history", {"session_id": sid, "limit": 200}))["messages"]
        last_user = max((i for i, m in enumerate(hist) if m["role"] == "user"), default=-1)
        rec["reply"] = "\n".join(m["text"] for m in hist[last_user + 1:] if m["role"] == "assistant" and m.get("text"))
        rec["history_tools"] = [t for m in hist[-3:] if m["role"] == "assistant" for t in (m.get("tools") or [])]
        self.step(f"T7 第 {n} 轮完成 {rec['secs']}s，工具 {[t.get('name') for t in rec['tools']]}；回复：{rec['reply'][:500]}")
        snap = await self.snapshot(c, sid, f"r{n}")
        rec["snapshot"] = snap
        for a in snap["artifacts"]:
            try:  # 现在的地址（~<指纹>/，页面数据会存下来）；@<n>/ 是只读的旧版预览，试玩「下次打开还在」要用现在的
                site = ((await c.req("artifacts.get", {"artifact_id": a["artifact_id"]})).get("file") or {}).get("site_url")
            except RpcFail:
                site = None
            cur = next((v for v in a.get("versions", []) if v.get("current")), None) or (a.get("versions") or [{}])[0]
            site = site or cur.get("site_url") or a.get("url")
            if site:
                rec.setdefault("fetch", {})[a["artifact_id"]] = await self.fetch_site(site, f"r{n}-{a['artifact_id']}")
                full = site if site.startswith("http") else self.args.url.rstrip("/") + site
                try:
                    rec.setdefault("play", {})[a["artifact_id"]] = await self.play(full, f"r{n}-{a['artifact_id']}")
                except Exception as e:  # noqa: BLE001
                    rec.setdefault("play", {})[a["artifact_id"]] = {"error": str(e)[:300]}
        self.step(f"[试玩 r{n}] {json.dumps(rec.get('play'), ensure_ascii=False)[:800]}；取页 {json.dumps(rec.get('fetch'), ensure_ascii=False)[:400]}")
        self.summary["rounds"].append(rec)
        (self.out / "summary.json").write_text(json.dumps(self.summary, ensure_ascii=False, indent=1), encoding="utf-8")
        return c, sid

    async def _relogin(self, c: Conn) -> str:
        await c.login()
        return c.token

    async def run_t8(self) -> None:
        c8 = await self.conn("t8")
        t0, start = time.monotonic(), c8.mark()
        try:
            r = await c8.req("chat.stream", {"text": T8, "side": True})
            sid = r["session_id"]
            self.sessions["T8"] = sid
            await c8.req("session.rename", {"session_id": sid, "title": f"[T8] 本地 agent harness 调研 {NONCE}"})
            self.step(f"[T8] 发出（sid={sid}）")
            first = await c8.wait(lambda f: (f.get("payload") or {}).get("session_id") == sid and f.get("event") in ("delta.text_append", "delta.tool_started"), 300, start)
            self.step(f"[T8] {time.monotonic() - t0:.1f}s 收到首个 {first.get('event')}")
            await c8.event("delta.turn_done", self.args.t_round * 2, start, session_id=sid)
            tools = self.tools_of(c8, sid, start)
            self.summary["t8"] = {"secs": round(time.monotonic() - t0), "tools": [t.get("name") for t in tools],
                                  "reply": c8.text_of(sid, start)[-600:]}
            self.step(f"[T8] 完成 {self.summary['t8']['secs']}s 工具 {self.summary['t8']['tools']}")
        except Exception as e:  # noqa: BLE001
            self.summary["t8"] = {"error": f"{type(e).__name__}: {e}"[:300], "secs": round(time.monotonic() - t0)}
            self.step(f"[T8] 出错 {self.summary['t8']}")
        finally:
            self.dump(c8, "t8")
            await c8.close()

    async def cleanup(self) -> None:
        c = await self.conn("cleanup")
        try:
            for ap in (await c.req("approvals.list"))["approvals"]:
                if ap["session_id"] in self.sessions.values():
                    await c.req("approval.decide", {"approval_id": ap["approval_id"], "decision": "deny"})
            if not self.args.keep:
                for name, sid in self.sessions.items():
                    try:
                        await c.req("session.archive", {"session_id": sid})
                        self.step(f"[清理] 归档 {name} {sid}")
                    except RpcFail as e:
                        self.step(f"[清理] 归档 {sid} 失败 {e}")
            for nid in sorted(self.nodes - {c.node_id}):
                try:
                    await c.req("devices.remove", {"node_id": nid})
                except RpcFail:
                    pass
            try:
                await c.req("devices.remove", {"node_id": c.node_id}, timeout=10)
            except Exception:  # noqa: BLE001
                pass
        finally:
            await c.close()

    async def run(self) -> None:
        self.t8_task = None
        c = await self.conn("main")
        stop = asyncio.Event()
        sids: set[str] = set()
        ap_task = None
        try:
            sid = None
            for n, text in enumerate([GOAL, *ROUNDS][: self.args.rounds + 1]):
                if n == 0:
                    c, sid = await self.round(c, None, text, 0)
                    sids |= set(self.sessions.values())
                    ap_task = asyncio.ensure_future(self.approve_loop(c, sids, stop))
                else:
                    sids |= set(self.sessions.values())
                    c, sid = await self.round(c, sid, text, n)
            if self.t8_task:
                await self.t8_task
        finally:
            stop.set()
            if ap_task:
                await asyncio.wait({ap_task}, timeout=15)
            self.dump(c, "t7")
            await c.close()
            await self.cleanup()
            (self.out / "summary.json").write_text(json.dumps(self.summary, ensure_ascii=False, indent=1), encoding="utf-8")


async def main_async(args) -> int:
    async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=None, sock_connect=20)) as http:
        async with http.get(args.url.rstrip("/") + "/v1/health") as h:
            health = await h.json(content_type=None)
        t = T7(args, http)
        ver = health.get("core_version")
        t.step(f"入口 {args.url} core_id={health.get('core_id')} version={ver}")
        t.summary["core"] = {"core_id": health.get("core_id"), "version": ver}
        await t.run()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="MVP 样例 T7：打地鼠一句目标 + 四轮修改")
    ap.add_argument("--url", default="http://127.0.0.1:18871")
    ap.add_argument("--public", default="", help="公网入口（只取页面看能不能打开）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--away", type=float, default=300.0, help="首轮发出后断开几秒（B9）；0 = 不断")
    ap.add_argument("--t8", action="store_true", help="断开期间并行发一条 T8 类调研（B10）")
    ap.add_argument("--rounds", type=int, default=4)
    ap.add_argument("--t-round", type=float, default=1200.0)
    ap.add_argument("--keep", action="store_true", help="不归档旁聊（临时 Core 上留着看）")
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
