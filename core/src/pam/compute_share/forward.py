# 共享算力转发（proto/CONTRACT.md「共享算力 v1」分享方链路）：relay 转来的 OpenAI chat 请求交给本机 llm（app.llm.chat，平台组 / Strata，
# 不走用户自己的 API 来源、不 fallback 到别的模型），逐块回 OpenAI 流式 chunk，结束时按上游 usage（没有就估算）记账；排队中被取消、上游出错没回出字的不记。
# 权限范围：口令兑换方只能用这一个模型。relay 帧只有 redeem / req / cancel 三种（link.py），req 只进 llm.chat，不碰 Core 的 RPC、文件、工具、记忆；
# 请求里的 tools 只交给模型、Core 不执行；消息内容只许文字和内联图片（check_content）。
# 朋友自报的 pam_tier 在这里压到不高于 runs.toml model.share_max_tier（默认第 3 档 scheduled），不挤占本机用户的 1、2 档。
# 并发三层：整个分享 limits.concurrency；席位方式每人同时 1 个；这台分享方所有分享合计 max_shared_concurrency（给分享方自己留并发）。max_tokens 截到剩余额度，避免一次请求把额度冲穿。撤销 / 踢人时 cancel_share / cancel_member 立刻停掉在跑的请求，撤销回 401、移出回 403（朋友那边分得清「已停止」和「已被移出」）。
# 本机名额满（这份分享的并发或分出去的合计）时排队等，给朋友那端发排在第几（_wait_slot），不立即回正忙。
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Awaitable, Callable

from ..store import ledger
from ..model import model_gate
from ..model.tokens import estimate
from ..model.llm import LLMError
from .load import Load
from .store import Denied

log = logging.getLogger("pam.compute_share")
NO_MODEL = "分享方这台电脑现在没有能用的模型"
KICKED = "你已被分享方移出这个分享"
HOST_SOLO = "分享方的模型正忙：那台电脑的模型同时只能处理 1 个请求，现在先留给分享方自己用"
QUEUE_S = 60.0  # 本机名额满时最多排这么久（中继按每份分享的并发已经排过一次，到这里还满多半只等几秒）
BUSY_NOTICE = "分享方正忙，稍后继续"  # 朋友的请求被分享方当面说话撤下、排回去时发给朋友那端（chunk 顶层 pam_notice）
FLUSH_S = 0.05  # 流式正文按 50 ms 合并成一帧再发：一次回复从几百帧降到几十帧，relay（CF Durable Object）免费额度按消息数算
Send = Callable[[dict], Awaitable[None]]
MAX_BODY = 1024 * 1024
ROLES = {"system", "user", "assistant", "tool"}


PROMPT_MARGIN = 1.1  # 输入估算的余量（估算偏少时也不冲穿额度）
MIN_REPLY = 256       # 剩下的额度至少要够回这么多 token 才接这个请求
REPLY_HOLD = 16384    # 计量的分享里，没写 max_tokens 的请求按这么多预留输出（不然一个请求就占住全部剩余额度，并发的进不来）


def check_content(c) -> None:
    """消息内容只许文字和内联图片（data:image/…）。带 http(s) 地址的 image_url / 文件 / 音频不放行：
    推理服务会自己去拉这个地址，等于让兑换方借分享方的机器访问它的内网。"""
    if c is None or isinstance(c, str):
        return
    if not isinstance(c, list):
        raise Denied(400, "content 只能是字符串或内容块数组")
    for part in c:
        kind = part.get("type") if isinstance(part, dict) else None
        if kind == "text" and isinstance(part.get("text"), str):
            continue
        url = (part.get("image_url") or {}).get("url") if kind == "image_url" and isinstance(part.get("image_url"), dict) else None
        if isinstance(url, str) and url.startswith("data:image/"):
            continue
        raise Denied(400, "共享算力只支持文字和内联图片（data:image/…），不支持网址图片、文件和音频")


def clean_body(body) -> dict:
    if not isinstance(body, dict):
        raise Denied(400, "请求体必须是 JSON 对象")
    if len(json.dumps(body, ensure_ascii=False)) > MAX_BODY:
        raise Denied(413, "请求太大（上限 1 MB）")
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not msgs or not all(isinstance(m, dict) and m.get("role") in ROLES for m in msgs):
        raise Denied(400, "messages 必须是非空数组，role 只能是 system / user / assistant / tool")
    for m in msgs:
        check_content(m.get("content"))
    out = {"messages": msgs}
    for k in ("tools", "tool_choice", "temperature", "max_tokens", "response_format"):
        if body.get(k) is not None:
            out[k] = body[k]
    if "max_tokens" in out and (isinstance(out["max_tokens"], bool) or not isinstance(out["max_tokens"], int) or out["max_tokens"] <= 0):
        raise Denied(400, "max_tokens 必须是正整数")
    return out


def cached_of(u: dict) -> int:
    """上游 usage 里命中 KV 缓存的输入 token（含在 prompt_tokens 里）：OpenAI / vLLM / SGLang 写 prompt_tokens_details.cached_tokens，DeepSeek 写 prompt_cache_hit_tokens。"""
    d = u.get("prompt_tokens_details")
    n = (d.get("cached_tokens") if isinstance(d, dict) else None) or u.get("prompt_cache_hit_tokens") or 0
    return int(n) if isinstance(n, (int, float)) and not isinstance(n, bool) and n > 0 else 0


def clamp(pt: int, ct: int, hold: int) -> tuple[int, int]:
    """上游报的用量比预留多（估算偏少）时按预留记：额度上限不会被冲穿。hold=0 表示不限额。"""
    if hold and pt + ct > hold:
        pt = min(pt, hold)
        ct = hold - pt
    return pt, ct


class Forwarder:
    def __init__(self, svc):
        self.svc = svc
        self.tasks: dict[str, tuple[asyncio.Task, str, str]] = {}  # req id -> (task, share_id, member_id)
        self.active: dict[str, int] = {}  # share_id -> 在跑的请求数
        self.active_member: dict[str, int] = {}  # member_id -> 在跑的请求数
        self.killed: dict[str, tuple[int, str]] = {}  # 因撤销 / 踢人 / 朋友退出被停掉的 req id -> 回给朋友的 (状态, 原因)
        self.waiting: list[str] = []  # 本机名额满时排队等的 req id，先来先进
        self._freed = asyncio.Event()
        self.reserved: dict[str, int] = {}  # share_id -> 在跑的请求预留的 token（输入估算 + max_tokens）：并发时合起来也不冲穿额度
        self.load = Load()  # 最近 5 分钟的峰值 / 平均 / 排队统计（只在内存里，给界面看；准入只看上面这些瞬时数）

    @property
    def running(self) -> dict[str, int]:
        """从模型门实际未退出的请求派生，重排、重试退避不算执行。"""
        gate = getattr(self.svc.app.llm, "gate", None)
        owners = {e.owner for lane in getattr(gate, "lanes", {}).values() for e in lane.inflight
                  if e.task is not None and not e.task.done()}
        counts: dict[str, int] = {}
        for rid, (_, sid, _) in self.tasks.items():
            if f"share:{rid}" in owners:
                counts[sid] = counts.get(sid, 0) + 1
        return counts

    def start(self, frame: dict, send: Send) -> None:
        rid = str(frame.get("id") or "")
        if not rid or rid in self.tasks:
            return
        t = asyncio.ensure_future(self.handle(rid, frame, send))
        self.tasks[rid] = (t, str(frame.get("share_id") or ""), str(frame.get("member_id") or ""))
        t.add_done_callback(lambda _t: self.tasks.pop(rid, None))

    def cancel(self, rid: str) -> None:
        if rid in self.tasks:
            self.tasks[rid][0].cancel()

    def _kill(self, pred, status: int = 401, why: str = "分享方已停止这个分享") -> None:
        for rid, (t, sid, mid) in list(self.tasks.items()):
            if pred(sid, mid):
                self.killed[rid] = (status, why)
                t.cancel()

    def cancel_share_all(self) -> None:
        """和 relay 断开：在跑的请求都停掉（回应已经送不出去）。"""
        for t, _sid, _mid in list(self.tasks.values()):
            t.cancel()

    def cancel_share(self, share_id: str) -> None:
        self._kill(lambda sid, mid: sid == share_id)

    def cancel_member(self, share_id: str, member_id: str, status: int = 403, why: str = KICKED) -> None:
        """移出（403，朋友那边说「已被移出」）；朋友自己退出时调用方传 401。"""
        self._kill(lambda sid, mid: sid == share_id and mid == member_id, status, why)

    def _bump(self, sid: str, mid: str, d: int) -> None:
        """在跑数加减一（放行 +1 / 结束 -1，成对：只在 handle 里 try 前后各一次）。同步记进滑动窗口统计。"""
        self.active[sid] = max(0, self.active.get(sid, 0) + d)
        self.active_member[mid] = max(0, self.active_member.get(mid, 0) + d)
        self.load.set(sid, self.active[sid], sum(self.active.values()))

    def waiting_of(self, sid: str | None = None) -> int:
        """此刻在本机排队等名额的请求数（整台机器 / 某一份分享）；放行后在模型门里等名额的另算（active − running）。"""
        if sid is None:
            return len(self.waiting)
        return sum(1 for rid in self.waiting if rid in self.tasks and self.tasks[rid][1] == sid)

    def forget_share(self, share_id: str) -> None:
        """分享被删掉：它在这里的空计数不再留着（还有在跑的不动，它们结束时自己减回去）。"""
        if not self.active.get(share_id):
            self.active.pop(share_id, None)
            if not self.reserved.get(share_id):
                self.reserved.pop(share_id, None)
            self.load.shares.pop(share_id, None)

    async def _tell_killed(self, rid: str, send: Send) -> None:
        """请求是被撤销 / 移出 / 朋友退出停掉的：回朋友原因（401 / 403），并把登记的原因拿掉。排队中被停掉也走这里。"""
        if rid in self.killed:
            status, why = self.killed.pop(rid)
            try:
                await send({"t": "err", "id": rid, "status": status, "error": why})
            except ConnectionError:
                pass

    async def _wait_slot(self, rid: str, sid: str, cap: int | None, send: Send) -> None:
        """这份分享的并发或这台电脑分出去的合计满了：排队等空位，不立即回「正忙」（产品定义「满了就排队、显示排在第几」）。
        排队时给朋友那端发 pam_notice 写排在第几（位次变了再发）；等满 QUEUE_S 还没轮到回 429。
        host_cap 每轮循环重新读取（有效容量会随分享方负载 / 降档变化），不沿用进入等待前的快照。"""
        def host_cap() -> int | None:
            return self.svc.borrowed_cap(self.svc.max_shared_concurrency())  # 每轮重算：容量变了 / 自己一有活排队就退回分享名额

        def full(hc: int | None) -> bool:
            return (cap is not None and self.active.get(sid, 0) >= cap) or (hc is not None and sum(self.active.values()) >= hc)

        hc = host_cap()
        if hc is not None and hc <= 0:  # 分享方的有效容量掉到 0（单槽留给本机自己 / 降档到 1 且本机在用）：立刻回，不白等一分钟
            raise Denied(429, HOST_SOLO)
        if not full(hc) and not self.waiting:
            return
        self.waiting.append(rid)
        t0 = time.monotonic()
        told, deadline, outcome = -1, t0 + QUEUE_S, "gone"  # outcome：ok 轮到了 / busy 排满没轮上 / gone 排着排着被撤了或断了
        try:
            while True:
                hc = host_cap()
                if hc is not None and hc <= 0:  # 等的时候有效容量掉成 0：立即快速失败，不再耗完整个排队时限
                    outcome = "busy"
                    raise Denied(429, HOST_SOLO)
                ahead = self.waiting.index(rid)
                if not full(hc) and ahead == 0:
                    outcome = "ok"
                    return
                if ahead != told:
                    told = ahead
                    note = f"分享方那边正忙，前面还有 {ahead} 个请求，稍等…" if ahead else "分享方那边正忙，你排在下一个，稍等…"
                    await send({"t": "chunk", "id": rid, "data": {"id": f"chatcmpl-{rid}", "object": "chat.completion.chunk", "created": int(time.time()),
                                                                 "model": self.svc.model(), "choices": [{"index": 0, "delta": {}, "finish_reason": None}],
                                                                 "pam_notice": note}})
                left = deadline - time.monotonic()
                if left <= 0:
                    outcome = "busy"
                    raise Denied(429, "分享方那边一直很忙，排了一分钟还没轮到，请稍后再试")
                self._freed.clear()
                try:
                    await asyncio.wait_for(self._freed.wait(), min(left, 1.0))
                except TimeoutError:
                    pass
        finally:
            self.waiting.remove(rid)
            self._freed.set()
            self.load.waited(sid, time.monotonic() - t0, outcome)

    async def handle(self, rid: str, frame: dict, send: Send) -> None:
        sid, mid = str(frame.get("share_id") or ""), str(frame.get("member_id") or "")
        store = self.svc.store
        try:
            if not self.svc.on():
                raise Denied(503, "分享方已暂停共享算力")
            share = store.check(sid, mid)
            if not self.svc.model_ready():
                raise Denied(502, NO_MODEL, "no_model")
            # 朋友自报的档位分享方不照单全收：压到 runs.toml model.share_max_tier（默认第 3 档），朋友不能挤占分享方本机用户的 1、2 档（R-07）
            tier = model_gate.friend_tier(model_gate.tier_of((frame.get("body") or {}).get("pam_tier") if isinstance(frame.get("body"), dict) else None))
            body = clean_body(frame.get("body"))
            cap = share["limits"]["concurrency"]
            if self.svc.max_shared_concurrency() == 0:  # 这台机器的模型同时只能处理 1 个：留给分享方自己（pam.concurrency.friends）
                raise Denied(429, HOST_SOLO)
            await self._wait_slot(rid, sid, cap, send)
            if share["mode"] == "seat" and self.active_member.get(mid, 0) >= 1:
                raise Denied(429, "这个席位已经有一个请求在跑，请等它结束")
            room = store.room(share)
            # 工具定义也算输入（接收方的 agent 每次都带几十个工具，常比对话本身还大）；估算往多了算，留 PROMPT_MARGIN
            prompt_est = estimate(json.dumps(body["messages"], ensure_ascii=False)) + estimate(json.dumps(body.get("tools") or [], ensure_ascii=False))
            prompt_est = int(prompt_est * PROMPT_MARGIN)
            hold = 0
            if room is not None:
                room -= self.reserved.get(sid, 0)
                if prompt_est + MIN_REPLY > room:
                    raise Denied(429, f"剩余额度不够这次请求（还剩约 {max(0, room)} 额度，这次约要 {prompt_est + MIN_REPLY}）", "owner_quota_short")
                body["max_tokens"] = min(body.get("max_tokens") or REPLY_HOLD, room - prompt_est)
                hold = prompt_est + body["max_tokens"]
        except Denied as e:
            await send({"t": "err", "id": rid, "status": e.status, "error": str(e), **({"code": e.code} if e.code else {})})
            return
        except asyncio.CancelledError:  # 还在排队、没放行就被撤销 / 移出 / 断线：没占过名额，只回原因、清掉登记
            await self._tell_killed(rid, send)
            raise
        out: list[str] = []
        started = [False]  # 排到模型名额、真正开始算了没有
        settled = [False]  # 这个请求的用量已经记过账：一个请求只记一次（记完才发 end，发 end 时断线不能让下面的出错分支再记一遍）
        created, model = int(time.time()), self.svc.model()

        def on_start() -> None:
            started[0] = True  # 仅用于取消时的用量结算；执行数读取模型门

        def chunk(delta: dict, finish: str | None = None) -> dict:
            return {"id": f"chatcmpl-{rid}", "object": "chat.completion.chunk", "created": created, "model": model,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}

        buf: list[str] = []
        last = [time.monotonic()]

        async def flush() -> None:
            if buf:
                text = "".join(buf)
                buf.clear()
                await send({"t": "chunk", "id": rid, "data": chunk({"content": text})})
            last[0] = time.monotonic()

        async def on_text(t: str) -> None:
            out.append(t)
            buf.append(t)
            if time.monotonic() - last[0] >= FLUSH_S:
                await flush()

        self._bump(sid, mid, +1)  # 放行：从这里到 finally 成对（中间没有会抛的东西）
        self.reserved[sid] = self.reserved.get(sid, 0) + hold
        try:
            await send({"t": "chunk", "id": rid, "data": chunk({"role": "assistant"})})

            async def busy() -> None:  # 模型门已经等请求退出，重排前移除执行计数
                await send({"t": "chunk", "id": rid, "data": {**chunk({}), "pam_notice": BUSY_NOTICE}})

            # 活跃并发里记成朋友的（和分享方自己的分开统计、借用时按它认）
            with model_gate.preempt_hook(busy), model_gate.start_hook(on_start), model_gate.as_friend(), model_gate.task_scope(f"share:{rid}"):
                # settled_elsewhere：这次调用的用量由下面 store.add_usage 按给朋友结算的数记（usage 表 source=share_out），llm.chat 不再自己记一份
                with model_gate.level(tier), ledger.scope(origin="share_serve", settled_elsewhere=True, kind="share.forward"):  # 朋友的请求和分享方自己的同档平等、先来先到（朋友当面 = 自己当面）；老版本不带档位按交办
                    res = await self.svc.app.llm.chat(body["messages"], role="share", model=model, fallback=False, on_text=on_text,
                                                      tools=body.get("tools"), tool_choice=body.get("tool_choice"),
                                                      temperature=body.get("temperature"), max_tokens=body.get("max_tokens"),
                                                      response_format=body.get("response_format"))
            await flush()
            if res.tool_calls:
                tcs = [{"index": i, "id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
                       for i, c in enumerate(res.tool_calls)]
                await send({"t": "chunk", "id": rid, "data": chunk({"tool_calls": tcs})})
            await send({"t": "chunk", "id": rid, "data": chunk({}, res.finish_reason or ("tool_calls" if res.tool_calls else "stop"))})
            u = res.usage or {}
            pt = int(u.get("prompt_tokens") or prompt_est)
            ct = int(u.get("completion_tokens") or estimate(res.text or "".join(out)))
            pt, ct = clamp(pt, ct, hold)
            cached = min(cached_of(u), pt)
            store.add_usage(mid, pt, ct, cached, estimated=not (u.get("prompt_tokens") and u.get("completion_tokens")), model=model)
            settled[0] = True
            await send({"t": "end", "id": rid, "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct,
                                                         "prompt_tokens_details": {"cached_tokens": cached}}})
        except asyncio.CancelledError:
            if started[0] and not settled[0]:  # 还在分享方的调度里排队就被取消（朋友停了、被移出、断线）：模型一个字没算，不扣；已记过账的不再记
                store.add_usage(mid, *clamp(prompt_est, estimate("".join(out)), hold), status="cancelled", estimated=True, model=model)
            await self._tell_killed(rid, send)
            raise
        except (LLMError, Exception) as e:  # noqa: BLE001  上游细节（地址等）只进日志
            log.warning("共享算力请求 %s 失败：%r", rid, e)
            if out and not settled[0]:  # 上游出错：没回出字的不扣；回到一半断了的按已经回出的算；已经记过账（只是最后发 end 时断了）的不再记
                store.add_usage(mid, *clamp(prompt_est, estimate("".join(out)), hold), status="failed", estimated=True, model=model)
            try:
                await send({"t": "err", "id": rid, "status": 502, "error": "分享方的模型暂时不可用"})
            except ConnectionError:  # 朋友那头已经断了：没人收，不当成又一个错误
                pass
        finally:
            self._freed.set()
            self._bump(sid, mid, -1)
            self.reserved[sid] = self.reserved.get(sid, 0) - hold
            self.svc.app.bus.emit("share.updated", {"share_id": sid, "usage": True})  # 详情页的用量、「正在用」跟着刷新
