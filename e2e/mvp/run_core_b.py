#!/usr/bin/env python3
# 干什么：对一个已部署的 Core 跑 MVP 核心集-乙（core_b.toml），用真模型，按能力项出「过 / 不过 / 未到位 / 跳过」表，写 build/verify/mvp-core-b.md。
# 怎么跑：python3 e2e/mvp/run_core_b.py --url http://127.0.0.1:18810 [--pass-file 口令文件] [--engine-url http://127.0.0.1:18099/v1 --engine-model 名字]
#           [--engine-key-file 文件] [--engine-level full|quick] [--only id,id] [--out 报告.md] [--share]
#   以 internal 身份登录：没给口令时只能在 Core 机器上对本机回环跑（局域网来的 internal 免口令会 401，见 ops/core_tunnel.py），别的入口要 --pass-file。
#   daheng 上：~/personal-ai-muse/core/.venv/bin/python e2e/mvp/run_core_b.py --url http://127.0.0.1:18810 --engine-url http://127.0.0.1:18099/v1 --engine-model <config.toml 里的模型>
# 依赖：Python ≥ 3.11、aiohttp。口令和 key 只从文件读，不打印。
# 对在用的 Core：internal 登录（不进设备表）、只开旁聊、内容是数字和平方（不进记忆）；结束拒掉本次会话的待审批、删本次会话、吊销本次令牌。
#   不碰主聊天，不调 models.set / models.order / data.reset / data.import。
# 退出码：不过的项数。未到位、跳过只列出，不计入退出码。
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import tomllib
from pathlib import Path
from typing import Any, Callable

import aiohttp

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "ops"))
from core_tunnel import require_loopback  # noqa: E402
ROOT = HERE.parent.parent
ITEMS = tomllib.loads((HERE / "core_b.toml").read_text(encoding="utf-8"))["item"]
NONCE = os.urandom(3).hex()
SQUARES = "依次写出 1 到 {n} 每个整数的平方，每行一个，格式「n² = 值」，不要别的内容。"
CLOSE_TRIES = 3  # B9 断开前回合就已结束时最多重来几次
SRC_KEYS = ("model_source", "source_id", "served_by", "provider", "model", "model_name", "via")
EXTRA_CHECK_IDS = {  # 引擎自检后四项（models.test 的 checks[].id，pam.engine_probe）
    "engine_output_limit": ("output_limit",),
    "engine_context": ("context",),
    "engine_idle_unload": ("idle_unload",),
    "engine_cancel": ("cancel",),
}
STATE_TO = {"pass": "过", "fail": "不过", "na": "过", "unknown": "跳过"}  # na = 不适用（云端来源的闲置卸载 / 取消），按规格算过；unknown = 这次没测出


class RpcFail(Exception):
    pass


class Conn:
    """一条 WS 连接：internal 登录、hello、req/res、等事件。和 e2e/conftest.py 的 Client 同一套协议，不依赖 pytest。"""

    def __init__(self, http: aiohttp.ClientSession, url: str, password: str, node_id: str):
        self.http, self.url, self.password, self.node_id = http, url.rstrip("/"), password, node_id
        self.token, self.ws, self.frames, self.hello = "", None, [], {}
        self._cond, self._reader, self._n = asyncio.Condition(), None, 0

    async def login(self) -> None:
        if not self.password:
            require_loopback(self.url, "--url（没给口令）")
        body = {"passphrase": self.password, "node_id": self.node_id, "platform": "web", "display_name": "mvp-core-b", "internal": True}
        async with self.http.post(self.url + "/v1/auth/login", json=body) as r:
            data = await r.json(content_type=None)
            if r.status != 200:
                raise RpcFail(f"登录失败 HTTP {r.status} {data.get('error')}")
            self.token = data["access_token"]

    async def connect(self, last_seq: int = 0, epoch: str | None = None) -> dict:
        self.ws = await self.http.ws_connect(self.url.replace("http", "ws", 1) + "/v1/ws", heartbeat=20)
        # 聊天读者（同 web/src/lib/client.ts）：声明 stream v2，助手正文只经 stream.frame 推给订阅了该消息的连接
        hello = {"type": "hello", "stream_modes": ["v2"], "connection_role": "reader", "access_token": self.token,
                 "node_id": self.node_id, "platform": "web", "last_seq": last_seq}
        if epoch:
            hello["epoch"] = epoch
        await self.ws.send_json(hello)
        self.frames = []
        self.snapshot_requests: list[str] = []
        self._reader = asyncio.ensure_future(self._read())
        self.hello = await self.wait(lambda f: f.get("type") in ("hello_ok", "error"), 15)
        if self.hello["type"] != "hello_ok":
            raise RpcFail(f"hello 失败：{self.hello}")
        return self.hello

    async def close(self) -> None:
        if self.ws and not self.ws.closed:
            await self.ws.close()
        if self._reader:
            await asyncio.wait({self._reader}, timeout=5)

    async def _read(self) -> None:
        async for m in self.ws:
            if m.type != aiohttp.WSMsgType.TEXT:
                continue
            frame = json.loads(m.data)
            async with self._cond:
                self.frames.append(frame)
                self._cond.notify_all()
            self._subscribe_streams(frame)
        async with self._cond:
            self._cond.notify_all()

    def _subscribe_streams(self, frame: dict) -> None:
        """同 web 端：见到助手流式消息开始、或重连时 hello_ok.active_streams 里正在写的消息，就用 chat.stream.snapshot 订阅（快照给完整前缀，之后推增量帧）。"""
        if frame.get("type") == "hello_ok":
            identities = frame.get("active_streams") or []
        elif frame.get("event") == "delta.message_start" and (frame.get("payload") or {}).get("role") != "user" and (frame.get("payload") or {}).get("generation"):
            identities = [frame["payload"]]
        else:
            return
        for identity in identities:
            self._n += 1
            request_id = f"b-snap-{self._n}"
            self.snapshot_requests.append(request_id)
            asyncio.ensure_future(self.ws.send_json({"type": "req", "id": request_id, "method": "chat.stream.snapshot", "params": {
                "session_id": identity["session_id"], "message_id": identity["message_id"], "request_id": request_id}}))

    async def settle_snapshots(self, timeout: float = 15) -> None:
        """等发出去的订阅都有回执：回合结束的 turn_done 可能比订阅回执先到，拼正文前要等快照落进 frames。"""
        for request_id in list(self.snapshot_requests):
            await self.wait(lambda f, rid=request_id: f.get("type") == "res" and f.get("id") == rid, timeout)

    def mark(self) -> int:
        return len(self.frames)

    def last_seq(self) -> int:
        seqs = [f["seq"] for f in self.frames if f.get("type") == "event" and isinstance(f.get("seq"), int)]
        return max(seqs) if seqs else int(self.hello.get("seq") or 0)

    async def wait(self, pred: Callable[[dict], bool], timeout: float, start: int = 0) -> dict:
        end, i = time.monotonic() + timeout, start
        async with self._cond:
            while True:
                while i < len(self.frames):
                    f = self.frames[i]
                    i += 1
                    if pred(f):
                        return f
                left = end - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"{timeout:.0f}s 内没等到；最近帧：{[f.get('event') or f.get('type') for f in self.frames[-8:]]}")
                if self.ws.closed and i >= len(self.frames):
                    raise ConnectionError(f"连接已关闭 code={self.ws.close_code}")
                try:
                    await asyncio.wait_for(self._cond.wait(), left)
                except asyncio.TimeoutError:
                    pass

    async def event(self, name: str, timeout: float, start: int = 0, **match) -> dict:
        return await self.wait(lambda f: f.get("event") == name and all((f.get("payload") or {}).get(k) == v for k, v in match.items()), timeout, start)

    async def req(self, method: str, params: dict | None = None, timeout: float = 60) -> Any:
        self._n += 1
        rid, start = f"b-{self._n}", self.mark()
        await self.ws.send_json({"type": "req", "id": rid, "method": method, "params": params or {}})
        res = await self.wait(lambda f: f.get("type") == "res" and f.get("id") == rid, timeout, start)
        if not res["ok"]:
            err = res.get("error") or {}
            raise RpcFail(f"{method} 失败：{err.get('code')} {err.get('message')}")
        return res["result"]

    def text_of(self, sid: str, start: int = 0) -> str:
        return "".join(texts_by_msg(self.frames[start:], sid).values())

class Run:
    """一次跑批的共享状态：主连接、本次开过的会话、步骤日志。"""

    def __init__(self, args: argparse.Namespace, http: aiohttp.ClientSession, password: str):
        self.args, self.http, self.password = args, http, password
        self.sessions: set[str] = set()
        self.nodes: set[str] = set()
        self.log: list[str] = []
        self.c: Conn | None = None
        self.engine_result: dict | None = None
        self.engine_ctx: int | None = None
        self.first_turn: dict | None = None
        self.ingest_rows: list[dict] = []

    def step(self, msg: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        self.log.append(line)
        print("   ", line, flush=True)

    async def conn(self, tag: str) -> Conn:
        c = Conn(self.http, self.args.url, self.password, f"mvp-b-{tag}-{NONCE}")
        await c.login()
        self.nodes.add(c.node_id)
        await c.connect()
        return c

    async def turn(self, c: Conn, text: str, timeout: float) -> dict:
        """开一条新旁聊发一句，等 turn_done。返回 {sid, done, text, secs, start}。"""
        t0, start = time.monotonic(), c.mark()
        r = await c.req("chat.stream", {"text": text, "side": True})
        sid = r["session_id"]
        self.sessions.add(sid)
        done = await c.event("delta.turn_done", timeout, start, session_id=sid)
        await c.settle_snapshots()
        reply_text = c.text_of(sid, start)
        if terminal_snapshots(c.frames[start:], sid):  # 订阅前就写完的消息快照不带正文：同 web 端，以 chat.history 为准
            reply_text = "".join(turn_replies((await c.req("chat.history", {"session_id": sid, "limit": 10}))["messages"], r.get("message_id")).values())
        return {"sid": sid, "mid": r.get("message_id"), "done": done, "text": reply_text, "secs": time.monotonic() - t0, "start": start}

    async def engine(self) -> dict | None:
        """用被测 Core 的 models.test 对引擎跑一次自检（{base_url, model} 形式：纯测试，不写回任何来源）。只跑一次，各项共用。"""
        if not self.args.engine_url:
            return None
        if self.engine_result is None:
            p = {"base_url": self.args.engine_url, "model": self.args.engine_model, "level": self.args.engine_level}
            if self.args.engine_key_file:
                p["key"] = Path(self.args.engine_key_file).read_text(encoding="utf-8").strip()
            try:  # 引擎自报的上下文长度（llama.cpp / Strata 放在 data[].meta.n_ctx），只写进说明
                async with self.http.get(self.args.engine_url.rstrip("/") + "/models", timeout=aiohttp.ClientTimeout(total=10)) as h:
                    data = (await h.json(content_type=None)).get("data") or []
                self.engine_ctx = next((d.get("meta", {}).get("n_ctx") for d in data if d.get("id") == self.args.engine_model), None)
            except Exception:  # noqa: BLE001  从跑脚本的机器到不了引擎就不写
                pass
            t0 = time.monotonic()
            self.engine_result = await self.c.req("models.test", p, timeout=900)
            self.step(f"models.test level={self.engine_result.get('level')} {time.monotonic() - t0:.1f}s ok={self.engine_result.get('ok')} "
                      f"checks={[(x['id'], x.get('state', x['ok']), x['ms']) for x in self.engine_result.get('checks', [])]} model_options={self.engine_result.get('model_options')}")
            for x in self.engine_result.get("checks", [])[3:]:
                self.step(f"  {x['id']} {x.get('state')}：{x.get('detail')} "
                          f"{ {k: v for k, v in x.items() if k not in ('id', 'ok', 'state', 'detail', 'error', 'error_kind', 'error_detail', 'required', 'ms')} }")
        return self.engine_result


def history_text(m: dict) -> str:
    for k in ("text", "content"):
        if isinstance(m.get(k), str):
            return m[k]
    return ""


def stream_snapshot_of(frame: dict) -> dict | None:
    """stream.snapshot：订阅回执（res.result）或服务端主动推的快照帧。"""
    if frame.get("type") == "stream.snapshot":
        return frame
    result = frame.get("result") if frame.get("type") == "res" else None
    return result if isinstance(result, dict) and result.get("type") == "stream.snapshot" else None


def texts_by_msg(frames: list[dict], sid: str) -> dict[str, str]:
    """端上拼出来的各条助手消息正文（stream v2）：快照给完整前缀，stream.frame 按 UTF-8 字节偏移接上（有缺口就等下一份快照），
    delta.message_done / message_patch 带 text 时按它替换（Core 入库前改过正文）。"""
    out: dict[str, bytes] = {}

    def put(message_id: str, start: int, chunk: bytes) -> None:
        current = out.get(message_id, b"")
        if start <= len(current) < start + len(chunk):
            out[message_id] = current[:start] + chunk

    for f in frames:
        snapshot = stream_snapshot_of(f)
        if snapshot is not None:
            prefix = ((snapshot.get("channels") or {}).get("text") or {}).get("text")
            if snapshot.get("session_id") == sid and isinstance(prefix, str):
                put(snapshot["message_id"], 0, prefix.encode())
        elif f.get("type") == "stream.frame":
            if f.get("session_id") == sid and f.get("channel") == "text":
                put(f["message_id"], int(f.get("start") or 0), (f.get("text") or "").encode())
        elif f.get("event") in ("delta.message_done", "delta.message_patch"):
            p = f.get("payload") or {}
            if p.get("session_id") == sid and isinstance(p.get("text"), str):
                out[p.get("message_id") or ""] = p["text"].encode()
    return {message_id: body.decode("utf-8", "replace") for message_id, body in out.items()}


def terminal_snapshots(frames: list[dict], sid: str) -> set[str]:
    """订阅时这条消息已写完（快照只回终态、不带正文）的 message_id：web 端此时按 chat.history 重载这条。"""
    return {s["message_id"] for f in frames if (s := stream_snapshot_of(f)) is not None
            and s.get("session_id") == sid and s.get("state") not in ("streaming", "deleted")}


def turn_replies(hist: list[dict], user_mid: str | None) -> dict[str, str]:
    """chat.history 里这一轮（user_mid 那条用户消息之后）各条助手消息的正文，按 message_id。"""
    i = next((k for k, m in enumerate(hist) if m.get("message_id") == user_mid), -1)
    return {m["message_id"]: history_text(m).strip() for m in hist[i + 1:] if m.get("role") == "assistant" and history_text(m).strip()}


# ---------- 检查项 ----------
async def chk_in_use(r: Run) -> tuple[str, str]:
    t = await r.turn(r.c, "只回答数字：17 加 25 等于多少？", r.args.t_reply)
    r.first_turn = t
    r.step(f"首轮 status={t['done']['payload']['status']} {t['secs']:.1f}s 回复={t['text'].strip()[:30]!r}")
    if t["done"]["payload"]["status"] != "done":
        return "不过", f"真聊一轮没完成：{t['done']['payload']}"
    m = await r.c.req("models.list")
    rows = [x for x in m.get("sources", []) if x.get("in_use")]
    r.step(f"models.list in_use={m.get('in_use')} 顺序={[(x['id'], x['kind'], x.get('enabled')) for x in m.get('sources', [])]}")
    if not m.get("in_use") or len(rows) != 1 or rows[0]["id"] != m["in_use"]:
        return "不过", f"in_use={m.get('in_use')!r}，标了 in_use 的行 {[x['id'] for x in rows]}"
    row = rows[0]
    return "过", f"in_use={row['id']}（{row['kind']}，{row.get('name')} / {row.get('model')}）"


async def chk_per_reply_source(r: Run) -> tuple[str, str]:
    t = r.first_turn or await r.turn(r.c, "只回答数字：17 加 25 等于多少？", r.args.t_reply)
    found: dict[str, Any] = {}
    for f in r.c.frames[t["start"]:]:
        if f.get("event") in ("delta.message_start", "delta.message_done", "delta.turn_done") and (f.get("payload") or {}).get("session_id") == t["sid"]:
            pl = f["payload"]
            found.update({f"{f['event']}.{k}": pl[k] for k in SRC_KEYS if pl.get(k)})
            found.update({f"{f['event']}.meta.{k}": v for k, v in (pl.get("meta") or {}).items() if k in SRC_KEYS and v})
    hist = (await r.c.req("chat.history", {"session_id": t["sid"], "limit": 5}))["messages"]
    last = next((m for m in reversed(hist) if m.get("role") == "assistant"), {})
    found.update({f"history.{k}": last[k] for k in SRC_KEYS if last.get(k)})
    found.update({f"history.meta.{k}": v for k, v in (last.get("meta") or {}).items() if k in SRC_KEYS and v})
    r.step(f"助手消息字段 {sorted(last)}；来源相关 {found}")
    # 要回来还看得到（进 chat.history），且分得出是哪个来源（平台 / 共享 / 自己的 key），只有模型名不够：平台和共享可以是同一个模型
    kept = {k: v for k, v in found.items() if k.startswith("history.") and not k.endswith((".model", ".model_name"))}
    if kept:
        return "过", "；".join(f"{k}={v}" for k, v in kept.items())
    seen = "；".join(f"{k}={v}" for k, v in found.items()) or "无"
    return "未到位", f"chat.history 的助手消息没有来源字段（字段：{', '.join(sorted(last))}）；实时帧里有的：{seen}；分得出来源的只有 models.list.in_use 一个全局值"


async def chk_engine_tools(r: Run) -> tuple[str, str]:
    res = await r.engine()
    if res is None:
        return "跳过", "没给 --engine-url"
    c = next((x for x in res.get("checks", []) if x["id"] == "tools"), None)
    if c is None:
        return "未到位", "models.test 没有 tools 检查项"
    return ("过" if c["ok"] else "不过"), f"tools ok={c['ok']} {c['ms']} ms {c.get('detail') or c.get('error')}"


async def chk_engine_thinking(r: Run) -> tuple[str, str]:
    res = await r.engine()
    if res is None:
        return "跳过", "没给 --engine-url"
    c = next((x for x in res.get("checks", []) if x["id"] == "reply"), None)
    if c is None or "model_options" not in res:
        return "未到位", "models.test 没有 reply 检查或不返回 model_options"
    return ("过" if c["ok"] else "不过"), f"reply ok={c['ok']} {c['ms']} ms，正文={c.get('detail')!r}，记下的 thinking 选项={res.get('model_options') or '无需关'}"


def _extra(name: str):
    async def chk(r: Run) -> tuple[str, str]:
        res = await r.engine()
        if res is None:
            return "跳过", "没给 --engine-url"
        ids = [x["id"] for x in res.get("checks", [])]
        hit = [i for i in ids if i in EXTRA_CHECK_IDS[name]]
        if not hit:
            note = f"models.test 只有 {'/'.join(ids)} 三项，没有这一项"
            if name == "engine_context" and r.engine_ctx:
                note += f"（引擎 /v1/models 自报 n_ctx={r.engine_ctx}，Core 没实测）"
            return "未到位", note
        c = next(x for x in res["checks"] if x["id"] in hit)
        st = c.get("state") or ("pass" if c["ok"] else "fail")
        return STATE_TO.get(st, "不过"), f"{c['id']} {st}（{res.get('level')} 档，{c['ms'] / 1000:.1f}s）：{c.get('detail') or c.get('error')}"
    return chk


async def chk_cancel_after_tool(r: Run) -> tuple[str, str]:
    c, start = r.c, r.c.mark()
    res = await c.req("chat.stream", {"text": "在终端里执行 `sleep 45 && echo 结束`，执行完把输出原样告诉我，不要做别的。", "side": True})
    sid = res["session_id"]
    r.sessions.add(sid)
    try:
        tool = await c.wait(lambda f: f.get("event") in ("delta.tool_started", "approval.requested") and f["payload"].get("session_id") == sid, r.args.t_reply, start)
    except TimeoutError:
        await c.req("chat.cancel", {"session_id": sid})
        return "跳过", f"{r.args.t_reply:.0f}s 内模型没调工具（模型行为，不判工具）"
    r.step(f"{tool['event']} {tool['payload'].get('name') or tool['payload'].get('tool')}，2 秒后 chat.cancel")
    await asyncio.sleep(2)
    early = [f for f in c.frames[start:] if f.get("event") == "delta.turn_done" and f["payload"].get("session_id") == sid]
    if early:
        return "跳过", f"点停止前这一轮已经结束（{early[0]['payload'].get('status')}），没测到进行中停止"
    t0 = time.monotonic()
    await c.req("chat.cancel", {"session_id": sid})
    try:
        done = await c.event("delta.turn_done", 30, start, session_id=sid)
    except TimeoutError:
        return "不过", "chat.cancel 后 30 秒没有 turn_done"
    dt = time.monotonic() - t0
    hist = await c.req("chat.history", {"session_id": sid, "limit": 10})
    name = tool["payload"].get("name")
    cards = [t for m in hist["messages"] for t in m.get("tools") or [] if t.get("name") == name]
    kept = bool(cards)
    evs = [(f.get("event"), (f.get("payload") or {}).get("status"), (f.get("payload") or {}).get("name")) for f in c.frames[start:]
           if (f.get("payload") or {}).get("session_id") == sid and str(f.get("event", "")).startswith(("delta.tool", "delta.turn", "delta.message"))]
    tail = history_text(next((m for m in reversed(hist["messages"]) if m.get("role") == "assistant"), {}))
    r.step(f"本会话帧 {evs}；历史里的 {name} 卡 {[{k: str(v)[:120] for k, v in t.items()} for t in cards]}；停止后助手正文 {tail[:160]!r}")
    sess = await c.req("sessions.get", {"session_id": sid})
    r.step(f"turn_done status={done['payload']['status']} 用时 {dt:.1f}s；历史里有工具卡={kept}；会话 status={sess.get('status')} background={sess.get('background')}")
    bad = []
    if done["payload"]["status"] != "cancelled":
        bad.append(f"status={done['payload']['status']}")
    if dt > 15:
        bad.append(f"停下用了 {dt:.1f}s")
    if tool["event"] == "delta.tool_started" and not kept:
        bad.append("历史里没有那次工具调用")
    completed = [f["payload"] for f in c.frames[start:] if f.get("event") == "delta.tool_completed" and f["payload"].get("session_id") == sid]
    ran_ok = any(p.get("status") == "ok" for p in completed)
    if kept and not ran_ok:  # 工具没跑完就停：实时补 tool_completed(cancelled)，历史卡也是 cancelled（K9）
        if not any(p.get("status") == "cancelled" for p in completed):
            bad.append(f"工具没跑完就停了，实时没有 tool_completed(status=cancelled)（收到 {[p.get('status') for p in completed]}）")
        if any(t.get("status") != "cancelled" for t in cards):
            bad.append(f"历史里这张 {name} 卡记成 status={[t.get('status') for t in cards]}，不是 cancelled，重开会话会显示错（K9）")
    if sess.get("status") not in (None, "idle") or sess.get("background"):
        bad.append(f"会话仍在 {sess.get('status')}，后台 {sess.get('background')} 件")
    how = "工具卡标 cancelled「" + (cards[0].get("summary") or "") + "」" if cards and cards[0].get("status") == "cancelled" else "工具卡在记录里"
    return ("不过", "；".join(bad)) if bad else ("过", f"cancelled，{dt:.1f}s 停下，{how}，实时与历史一致，会话空闲")


async def chk_share_queue(r: Run) -> tuple[str, str]:
    if not r.args.share:
        return "跳过", "没给 --share：要在被测 Core 上临时开 compute_share、建分享，不对在用的 Core 做；用 ops/check_share_e2e.py 对测试 Core 跑"
    return "未到位", "--share 路径未实现：并发 N+1 排队的线上检查待接 ops/check_share_e2e.py"


async def chk_concurrency(r: Run) -> tuple[str, str]:
    k, text = r.args.parallel, SQUARES.format(n=30)
    base = await r.turn(r.c, text, r.args.t_reply)
    r.step(f"单条基线 {base['secs']:.1f}s status={base['done']['payload']['status']}")
    if base["done"]["payload"]["status"] != "done":
        return "不过", f"单条基线没完成：{base['done']['payload']}"
    conns = [await r.conn(f"p{i}") for i in range(k)]
    try:
        t0 = time.monotonic()
        outs = await asyncio.gather(*(r.turn(c, text, r.args.t_reply + base["secs"] * k) for c in conns), return_exceptions=True)
        wall = time.monotonic() - t0
    finally:
        for c in conns:
            await c.close()
    rows = []
    for o in outs:
        rows.append(f"{type(o).__name__}" if isinstance(o, Exception) else f"{o['done']['payload']['status']} {o['secs']:.1f}s")
    r.step(f"并发 {k} 条：墙钟 {wall:.1f}s；各条 {rows}")
    bad = [x for x in outs if isinstance(x, Exception) or x["done"]["payload"]["status"] != "done"]
    limit = base["secs"] * 3 + 30
    slow = [o for o in outs if not isinstance(o, Exception) and o["secs"] > limit]
    if bad:
        return "不过", f"{len(bad)}/{k} 条没完成：{rows}"
    if slow:
        return "不过", f"最慢 {max(o['secs'] for o in slow):.1f}s，超过单条 {base['secs']:.1f}s×3+30；各条 {rows}"
    return "过", f"单条 {base['secs']:.1f}s；并发 {k} 条墙钟 {wall:.1f}s，各条 {', '.join(rows)}"


async def chk_close_and_return(r: Run) -> tuple[str, str]:
    # 模型有时只写二三十行就自己停了（finish_reason=stop，首字后 0.2–0.8 s 整轮结束）：断开前已收到 turn_done、last_seq 已含它，
    # 重连本就没有可补推的，这次没测到「回复进行中断开」，换一条更长的新旁聊重来（bugs-0.3.9.2 K3 / K5）。
    # 先关连接再看收到的帧：关的过程中到的帧也算「断开前收到」
    lens = (80, 200, 400)
    for attempt in range(1, CLOSE_TRIES + 1):
        n = lens[min(attempt, len(lens)) - 1]
        c = await r.conn(f"close{attempt}")
        start = c.mark()
        res = await c.req("chat.stream", {"text": SQUARES.format(n=n), "side": True})
        sid = res["session_id"]
        r.sessions.add(sid)
        await c.wait(lambda f: bool(texts_by_msg([f], sid)), r.args.t_reply, start)  # 收到第一段正文（stream.frame 或订阅快照）
        if r.args.close_after > 0:
            await asyncio.sleep(r.args.close_after)
        epoch = c.hello.get("epoch")
        await c.close()
        pre, last = list(c.frames[start:]), c.last_seq()
        before = texts_by_msg(pre, sid)
        early = next((f for f in pre if f.get("event") == "delta.turn_done" and f["payload"].get("session_id") == sid), None)
        if early is None:
            break
        r.step(f"第 {attempt} 次（n={n}）：断开前这一轮已结束（turn_done={early['payload']['status']} seq={early['seq']}，共 {sum(map(len, before.values()))} 字，"
               f"last_seq={last} 已含它），没测到回复进行中断开，换更长的新旁聊重来")
    else:
        return "跳过", f"{CLOSE_TRIES} 次（n={'/'.join(map(str, lens))}）都在断开前就写完了，没测到回复进行中断开"
    r.step(f"第 {attempt} 次（n={n}）已收 {sum(map(len, before.values()))} 字后关掉连接（last_seq={last}），离开 {r.args.away:.0f}s")
    await asyncio.sleep(r.args.away)
    try:
        hello = await c.connect(last_seq=last, epoch=epoch)
        try:
            done = await c.event("delta.turn_done", r.args.t_reply, 0, session_id=sid)
        except TimeoutError as e:  # 分清是回合停在半路，还是已经结束却没补推
            running = any(s.get("session_id") == sid and s.get("activity") != "idle" for s in hello.get("status") or [])
            sess = await c.req("sessions.get", {"session_id": sid})
            final = turn_replies((await c.req("chat.history", {"session_id": sid, "limit": 10}))["messages"], res.get("message_id"))
            return "不过", (f"{e}；重连时 hello_ok.status 里这一轮{'还在跑' if running else '已不在跑'}，会话 status={sess.get('status')}，"
                          f"历史里这一轮助手正文 {sum(map(len, final.values()))} 字（断开前收到 {sum(map(len, before.values()))} 字）")
        await c.settle_snapshots()
        got = texts_by_msg(pre + c.frames, sid)
        final = turn_replies((await c.req("chat.history", {"session_id": sid, "limit": 10}))["messages"], res.get("message_id"))
        sess = await c.req("sessions.get", {"session_id": sid})
    finally:
        await c.close()
    # 一轮可以有几条助手消息（先写一句再调 exec.run、再写结果）：按 message_id 逐条对
    got = {m: t.strip() for m, t in got.items() if t.strip()}
    # stream v2 不补推正文：离开期间已写完的消息，重连订阅只拿到终态快照（不带正文），端上按 chat.history 重载这条（同 web 端）
    reloaded = [m for m in terminal_snapshots(c.frames, sid) if m in final and got.get(m) != final[m]]
    got.update({m: final[m] for m in reloaded})
    n_got, n_final = sum(map(len, got.values())), sum(map(len, final.values()))
    r.step(f"重连 hello_ok reset={hello.get('reset')} seq={hello.get('seq')} 补推后 turn_done={done['payload']['status']}（seq={done.get('seq')}）；"
           f"前后合计 {len(got)} 条 {n_got} 字（其中 {len(reloaded)} 条离开期间已写完、按历史重载），历史 {len(final)} 条 {n_final} 字；会话 status={sess.get('status')}")
    bad = []
    if hello.get("reset"):
        bad.append("重连被要求 reset（补推不了）")
    if done["payload"]["status"] != "done":
        bad.append(f"turn_done={done['payload']['status']}")
    if got != final:
        diff = [m for m in dict.fromkeys([*got, *final]) if got.get(m) != final.get(m)]
        bad.append(f"断开前收到的 + 补推的（{len(got)} 条 {n_got} 字）≠ 历史里的（{len(final)} 条 {n_final} 字）："
                   + "；".join(f"{m} 收到 {len(got.get(m, ''))} 字 / 历史 {len(final.get(m, ''))} 字" for m in diff[:3]))
    if not final:
        bad.append("历史里的回复是空的")
    if sess.get("status") not in (None, "idle"):
        bad.append(f"会话仍是 {sess.get('status')}")
    seqs = f"断开时 last_seq={last}，重连 hello_ok reset={hello.get('reset')} seq={hello.get('seq')}，补推 turn_done seq={done.get('seq')}"
    if bad:
        return "不过", "；".join(bad) + f"（{seqs}）"
    return "过", f"第 {attempt} 次（n={n}）断开时回合未完，离开 {r.args.away:.0f}s 后补推到 done，{len(final)} 条 {n_final} 字与历史逐条一致，会话空闲；{seqs}"


async def chk_ingest_count(r: Run) -> tuple[str, str]:
    srcs = (await r.c.req("sources.list"))["sources"]
    rows, bad = [], []
    for s in srcs:
        n = s.get("observations")
        if not isinstance(n, int) or not isinstance(s.get("items_count"), int):
            bad.append(f"{s['source']} 计数不是整数：observations={n!r} items_count={s.get('items_count')!r}")
            continue
        total = (await r.c.req("sources.observations", {"source": s["source"], "limit": 1}))["total"] if s.get("read_enabled", True) or n else 0
        rows.append(f"{s['source']}={n}" + ("" if total == n else f"（逐条查 {total}）"))
        if total != n:
            bad.append(f"{s['source']} sources.list 报 {n}，sources.observations 总数 {total}")
    r.step(f"数据源 {len(srcs)} 个：{', '.join(rows)}")
    r.ingest_rows = srcs
    if not srcs:
        return "不过", "sources.list 是空的：一个数据来源都没接上"
    if bad:
        return "不过", "；".join(bad[:4])
    live = [f"{s['source']}={s['observations']}" for s in srcs if s["observations"] > 0]
    empty = [f"{s['source']}（{s.get('permission')}/{s.get('state')}）" for s in srcs if s["observations"] == 0]
    return "过", f"{len(srcs)} 个来源，{len(live)} 个有数据：{', '.join(live)}；0 条的 {len(empty)} 个：{', '.join(empty) or '无'}（与设备上实际有的对照见核心集-丙人工步骤）"


async def chk_replay_level(r: Run) -> tuple[str, str]:
    """重放一条真实触发：主动关掉 / 调到最低时不出，恢复后出。会改主动消息设置（结束改回），只对临时 Core 做。"""
    if not r.args.temp_core:
        return "跳过", "没给 --temp-core：要临时改主动消息设置并让后台做一份产出，不对在用的 Core 做"
    c = r.c
    tid = r.args.replay_trigger
    if not tid:
        works = (await c.req("proactive.work.list", {"limit": 50}))["items"]
        tid = next((w["trigger"]["trigger_id"] for w in works if w.get("trigger", {}).get("trigger_id")), "")
    if not tid:
        return "跳过", "被测 Core 上还没有工作单可取触发；用 --replay-trigger 指定"
    s0 = await c.req("proactive.settings")
    keep = {"enabled": s0["enabled"], "snooze_until": s0.get("snooze_until") or ""}
    r.step(f"重放触发 {tid}；原设置 {keep}")
    rows, bad = [], []
    try:
        for label, patch, want in (("关掉", {"enabled": False}, "quiet"), ("暂停", {**keep, "enabled": True, "snooze_until": "2099-01-01T00:00+08:00"}, "quiet"),
                                   ("恢复", {**keep, "enabled": True, "snooze_until": ""} if not keep["enabled"] or keep["snooze_until"] else keep, "enqueued")):
            await c.req("proactive.settings.update", patch)
            res = await c.req("proactive.replay", {"trigger_id": tid, "respect_quiet": False}, timeout=r.args.t_reply)
            rows.append(f"{label}→{res['outcome']}（{res['stage']}：{(res.get('reason') or '')[:40]}）")
            if label != "恢复" and res["outcome"] != want:
                bad.append(f"{label}后重放 outcome={res['outcome']}")
            if label != "恢复" and res["stage"] != "gate":
                bad.append(f"{label}后重放还调了模型（stage={res['stage']}）")
            if label == "恢复" and res["outcome"] == "retry" and res["stage"] == "worth_it":
                return "跳过", f"恢复后过了门、进了 worth_it，但模型调用失败（{(res.get('reason') or '')[:80]}，不判工具）；{'；'.join(rows)}"
            if label == "恢复" and res["outcome"] not in ("enqueued", "quiet"):
                bad.append(f"恢复后重放 outcome={res['outcome']}：{res.get('reason')}")
            if label == "恢复" and res["outcome"] == "quiet" and res["stage"] == "gate":
                bad.append(f"恢复后还挡在门上：{res.get('reason')}")
            if label == "恢复" and res["outcome"] == "quiet":
                return "跳过", f"恢复后进了 worth_it 但模型判不做（{res.get('reason')}，模型行为不判工具）；{'；'.join(rows)}"
    finally:
        await c.req("proactive.settings.update", keep)
        r.step(f"[清理] 主动消息设置改回 {keep}")
    r.step("；".join(rows))
    return ("不过", "；".join(bad)) if bad else ("过", "；".join(rows))


CHECKS: dict[str, Callable[[Run], Any]] = {
    "in_use": chk_in_use, "per_reply_source": chk_per_reply_source,
    "engine_tools": chk_engine_tools, "engine_thinking": chk_engine_thinking,
    **{n: _extra(n) for n in EXTRA_CHECK_IDS},
    "cancel_after_tool": chk_cancel_after_tool, "share_queue": chk_share_queue,
    "concurrency": chk_concurrency, "close_and_return": chk_close_and_return, "ingest_count": chk_ingest_count,
    "replay_level": chk_replay_level,
}


async def cleanup(r: Run) -> None:
    """拒掉本次会话的待审批、删本次会话；吊销本次开过的全部连接的令牌，最后吊销自己。
    internal 登录不进设备表，但 devices.remove 对只有令牌的 node 也吊销（只看设备表会漏掉 main / p* / close*，bugs-0.3.9.2 K3）。"""
    c = await r.conn("cleanup")
    try:
        for ap in (await c.req("approvals.list"))["approvals"]:
            if ap["session_id"] in r.sessions:
                await c.req("approval.decide", {"approval_id": ap["approval_id"], "decision": "deny"})
                r.step(f"[清理] 拒绝待审批 {ap['approval_id']}")
        for sid in sorted(r.sessions - {"main"}):
            try:
                await c.req("session.delete", {"session_id": sid})
            except RpcFail as e:
                r.step(f"[清理] 删除会话 {sid} 失败：{e}")
        r.step(f"[清理] 删除会话 {len(r.sessions)} 个")
        revoked, failed = [], []
        for nid in sorted(r.nodes - {c.node_id}):
            try:
                await c.req("devices.remove", {"node_id": nid})
                revoked.append(nid)
            except RpcFail as e:
                failed.append(f"{nid}：{e}")
        r.step(f"[清理] 吊销令牌 {len(revoked)} 个 node：{', '.join(revoked) or '无'}" + (f"；失败 {failed}" if failed else ""))
        try:
            await c.req("devices.remove", {"node_id": c.node_id}, timeout=10)
        except Exception:  # noqa: BLE001  吊销自己后 Core 会关掉这条连接，响应可能收不到
            pass
    finally:
        await c.close()


async def main_async(args: argparse.Namespace) -> int:
    password = Path(args.pass_file).read_text(encoding="utf-8").strip() if args.pass_file else ""
    only = set(filter(None, (args.only or "").split(",")))
    items = [it for it in ITEMS if not only or it["id"] in only]
    rows: list[tuple[dict, str, str, float]] = []
    async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=None, sock_connect=20)) as http:
        async with http.get(args.url.rstrip("/") + "/v1/health") as h:
            health = await h.json(content_type=None)
        r = Run(args, http, password)
        ver = health.get("core_version")
        ver = f"{ver.get('version')}/{ver.get('sha')}" if isinstance(ver, dict) else str(ver)
        r.step(f"入口 {args.url} core_id={health.get('core_id')} version={ver} role={health.get('role')}")
        r.c = await r.conn("main")
        tasks0 = {t["job_id"] for t in (await r.c.req("tasks.list"))["tasks"]}
        try:
            for it in items:
                print(f"== {it['id']} {it['title']}", flush=True)
                t0 = time.monotonic()
                try:
                    st, note = await CHECKS[it["check"]](r)
                except Exception as e:  # noqa: BLE001  检查自己抛错按不过记，原样写原因
                    st, note = "不过", f"{type(e).__name__}: {str(e)[:300]}"
                rows.append((it, st, note, time.monotonic() - t0))
                print(f"   -> {st}：{note}", flush=True)
            left = [(t["job_id"], t["name"]) for t in (await r.c.req("tasks.list"))["tasks"] if t["job_id"] not in tasks0]
            if left:
                r.step(f"[注意] 跑批期间新增的定时任务（未删，确认归属后处理）：{left}")
        finally:
            await r.c.close()
            await cleanup(r)
    bad = sum(1 for _, st, _, _ in rows if st == "不过")
    lines = [f"# MVP 核心集-乙（{health.get('core_id')} {ver}，{args.url}，{time.strftime('%Y-%m-%d %H:%M')}）", "",
             "| 能力 | 检查项 | 结果 | 说明 | 用时 |", "|---|---|---|---|---|"]
    lines += [f"| {it['cap']} | {it['title']} | {st} | {note.replace('|', '/')} | {dt:.0f}s |" for it, st, note, dt in rows]
    cnt = {k: sum(1 for _, st, _, _ in rows if st == k) for k in ("过", "不过", "未到位", "跳过")}
    lines += ["", f"过 {cnt['过']}，不过 {cnt['不过']}，未到位 {cnt['未到位']}，跳过 {cnt['跳过']}，共 {len(rows)} 项。", "", "## 过程", "", "```", *r.log, "```"]
    text = "\n".join(lines) + "\n"
    out = Path(args.out) if args.out else ROOT / "build" / "verify" / "mvp-core-b.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(text)
    return bad


def main() -> int:
    ap = argparse.ArgumentParser(description="MVP 核心集-乙：对已部署 Core 跑真模型检查")
    ap.add_argument("--url", default=os.environ.get("E2E_URL", "http://127.0.0.1:18810"))
    ap.add_argument("--pass-file", default=os.environ.get("E2E_PASS_FILE", ""))
    ap.add_argument("--engine-url", default="", help="平台引擎的 OpenAI 兼容地址（给 models.test 用）")
    ap.add_argument("--engine-model", default="")
    ap.add_argument("--engine-key-file", default="")
    ap.add_argument("--engine-level", default="full", choices=("quick", "full"), help="models.test 档位：full 真生成到上限、长输入实测上下文")
    ap.add_argument("--only", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--share", action="store_true")
    ap.add_argument("--temp-core", action="store_true", help="被测的是临时 Core：允许改主动消息设置、让后台做产出（D5-replay-level）")
    ap.add_argument("--replay-trigger", default="", help="D5-replay-level 重放的触发 id（默认取最近一张工作单的触发）")
    ap.add_argument("--parallel", type=int, default=3)
    ap.add_argument("--away", type=float, default=20.0, help="关掉客户端后离开几秒")
    ap.add_argument("--close-after", type=float, default=0.0, help="B9：收到第一段正文（stream.frame / 快照）后再过几秒断开（0 = 立刻）")
    ap.add_argument("--t-reply", type=float, default=240.0)
    if "--list" in sys.argv:
        print("\n".join(f"{it['id']}\t{it['title']}" for it in ITEMS))
        return 0
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
