"""回合里一步的「边写边推」（U13，从 agent._loop 拆出，X28c）：当前气泡、思考流、分条、标签过滤、同义短句扣留、正文里的伪工具调用。
只依赖传进来的 agent（用它的 bus / app / turn_phase），不 import agent。"""
from __future__ import annotations

import asyncio
import logging
from collections import deque
from types import SimpleNamespace
from typing import Any

from ..guard import credentials, safety
from ..conf import switches
from ..chat import user_input
from ..store.db import storage_failure, new_id
from ..model.llm import LLMError
from ..model.model_errors import explain
from ..base import locale as i18n
from . import reply
from ..model import reasoning as thinkflow
from . import reactions as rx
from ..store.events import DELTA_MESSAGE_DONE, DELTA_MESSAGE_START, DELTA_TEXT_APPEND
from ..base.stream import DeltaCoalescer, SecretCoalescer
from ..model.inline_calls import InlineCalls

log = logging.getLogger("pam.agent")
_HOLD_UNSET = object()




class StreamEvents:
    """同一步里，合帧器和定时器共用一列事件。工作线程只做 SQL，通知仍回到事件循环。"""

    def __init__(self, streams):
        self.streams = streams
        self.pending = deque()
        self.writer = None

    def emit(self, kind, payload):
        self.pending.append((kind, payload))
        # 只有正常写完才能接下一批。失败或取消的任务留给 drain，后续正文不能绕过失败的开始事件。
        if self.writer is None or (self.writer.done() and not self.writer.cancelled() and self.writer.exception() is None):
            self.writer = asyncio.create_task(self._write())

    async def _write(self):
        while self.pending:
            kind, payload = self.pending[0]
            await self.streams.emit(kind, payload)
            self.pending.popleft()

    async def drain(self):
        while self.writer:
            task = self.writer
            await asyncio.shield(task)
            if task is self.writer:
                break


class StepStream:
    """一步里「模型边写边推给端」的那一摊：当前气泡、思考流、<message_break/> 分段、标签过滤、同义短句扣留、正文里的伪工具调用。
    agent._loop 的每一步建一个；on_text 交给模型调用，close() 在调用结束（无论成败）时把扣着的尾巴推出去。"""

    def __init__(self, ag: Any, r: SimpleNamespace, step: int, labels: set, filt: Any, *, hold: Any = _HOLD_UNSET) -> None:
        """filt：情绪标签 [[soul:x]] 的过滤器（agent 传进来，turn_stream 不 import soul）。
        hold：调用方已在工作线程算好的签名 emoji 扣留器（persona.stream_hold 会查库，异步路径必须提前算）；不传时照旧现算。"""
        sid, ctx, uid, bmode, state = r.sid, r.ctx, r.uid, r.bmode, r.state
        mid = new_id("msg")
        cur = {"mid": mid, "text": "", "parts": [], "shown": "", "sent": "", "sent_parts": {}}  # sent：真推给端的，live_segments 用
        state["_cur"] = cur
        events = StreamEvents(ag.streams)
        cur["events"] = events
        think = thinkflow.StepThinking(ag.app, sid, mid, step, lambda: ag.turn_phase(sid, "thinking", emit=events.emit), emit=events.emit)
        cur["think"] = think
        ctx.turn["step_no"] = step  # 工具事件带上第几步，端上把思考和工具按步排在一起
        ag.turn_phase(sid, "thinking", emit=events.emit)

        def open_seg(_cur=cur, _step=step) -> None:
            """开一个气泡：delta.message_start + 新的 delta 合并器（pam.stream：首块立即推，之后每 delta_coalesce_ms 一帧）。"""
            _mid = _cur["mid"]
            events.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": _mid, "role": "assistant", "reply_to_message_id": uid, "step": _step,
                                                "origin": ctx.origin, "turn_id": uid, **({"segment": len(_cur["parts"])} if _cur["parts"] else {})})
            _cur["co"] = SecretCoalescer(DeltaCoalescer(lambda t, _m=_mid: events.emit(DELTA_TEXT_APPEND, {"session_id": sid, "message_id": _m, "text": t}),
                                                        window_ms=ag.app.cfg.delta_coalesce_ms), safety.StreamRedactor(ag.app.redactor, i18n.effective(ag.app)))

        open_seg()
        brk = reply.BreakStream(split=bmode == "split") if bmode != "raw" else None
        ehold = ag.app.persona.stream_hold(sid) if hold is _HOLD_UNSET else hold  # 签名 emoji 流式时就扣下（F40），入库前 _enforce 再补标点

        def seg_end(_cur=cur, _e=ehold) -> None:
            """一段正文流完：签名 emoji 扣留器的半截推出去。"""
            if _e:
                x = _e.flush()
                if x:
                    _cur["shown"] += x
                    to_co(x)

        def to_co(x: str, _cur=cur) -> None:
            if x:
                _cur["sent"] += x
                _cur["co"].push(x)

        def push(t: str, _cur=cur, _brk=brk) -> None:
            """推给端：遇到 <message_break/> 结束当前气泡、开下一个（B:reply-style，docs/design/reply.md）。"""
            for x in (_brk.feed(t) if _brk else [t]):
                if x is reply.BREAK:
                    seg_end()
                    _cur["co"].flush()
                    events.emit(DELTA_MESSAGE_DONE, {"session_id": sid, "message_id": _cur["mid"], "status": "complete",
                                                       "summary": ag.app.redactor.redact(_cur["sent"].strip(), i18n.effective(ag.app))[:120], "model": None})
                    _cur["parts"].append((_cur["mid"], _cur["shown"]))
                    _cur["sent_parts"][_cur["mid"]] = _cur["sent"]
                    ag.app.reactions.hold(_cur["mid"], ctx.turn_id or "")  # 端上已可点，库里要等这一步写完：期间的点表情先等它（RC-DATA-3）
                    _cur["mid"], _cur["shown"], _cur["sent"] = new_id("msg"), "", ""
                    open_seg()
                elif x:
                    x = ehold.feed(x) if ehold else x
                    if x:
                        _cur["shown"] += x
                        to_co(x)

        def push_flush(_brk=brk) -> None:
            if _brk:
                for x in _brk.flush():
                    push_raw(x)

        def push_raw(x: str, _cur=cur) -> None:
            x = ehold.feed(x) if ehold else x
            _cur["shown"] += x
            to_co(x)

        rfilt = rx.ReplyTagFilter(labels)  # [[reply:…]] 与本步给过的 [u……] 标签不推给端（RC-QUOTE-8）

        def emit(x: str, _push=push) -> None:
            if x:
                _push(x)

        inline = InlineCalls()  # Qwen 偶尔把工具调用写进正文：调用体和孤立标签不推给端，事后转成真工具调用（pam.inline_calls）

        async def on_text(t: str, _cur=cur, _f=filt, _r=rfilt, _emit=emit, _flush=push_flush, _ic=inline) -> None:
            await events.drain()
            _cur["text"] += t
            if t.strip():
                ag.turn_phase(sid, "writing", emit=events.emit)
            vis = _ic.feed(t)
            if vis:
                _emit(_r.feed(_f.feed(vis)))
            if _ic.after and not _cur.get("held"):  # 正文里写出了一个完整调用：之后的文字是没等工具结果写的，这一段到此为止
                _cur["held"] = True
                _emit(_r.feed(_f.flush()) + _r.flush())
                _flush()
                seg_end()
                _cur["co"].flush()
            await events.drain()


        def close(complete: bool = True) -> None:
                rest = inline.finish()
                if rest:
                    emit(rfilt.feed(filt.feed(rest)))
                if complete:
                    emit(rfilt.feed(filt.flush()) + rfilt.flush())
                push_flush()
                seg_end()
                cur["co"].flush()
        self.cur, self.think, self.inline, self.on_text = cur, think, inline, on_text
        self._close = close
        self.events = events

    async def close(self, complete: bool = True) -> None:
        """complete=False（被停 / 出错）：过滤器里扣着的标签残片（[[、[[so、[[reply:ab）丢掉，不当正文推出、不进半截回复。"""
        self._close(complete)
        await self.events.drain()


def redact_input(app, text: str, hidden_input: bool, input_meta: dict | None, origin: str) -> tuple[str, dict | None, str | None]:
    """用户这句话入库、起标题、发给模型之前：密码 / 验证码 / key 换占位；补上输入来源字段。"""
    # 入口（user_input.prepare）已打过码，这里是为不走入口、也不带 hidden_input 的直接调用方留的（打过的再打是幂等的）：
    # comm.py、hooks.py、tasks.py、subagents.py、proactive*.py、loops.py、chat_rpc.py / user_input.py 的斜杠命令分支——逐个确认它们的文字不会含用户打的密码之前不删
    if not hidden_input:  # 用户发来的密码 / 验证码：入库、起标题、发给模型前都换成占位（credentials；入口已换过的看 input_meta）
        text, masked = credentials.redact(text)
        if masked:
            input_meta = {**(input_meta or {}), "credential_masked": list(dict.fromkeys(list((input_meta or {}).get("credential_masked") or []) + masked))}
        text = app.redactor.redact(text, i18n.effective(app))  # DEC-130：贴进来的 key 换成代号，模型拿代号用（执行工具时换回）
    # 来源字段（user_input）：统一入口已盖过章的照用；直接 run_turn 的用户回合按通道补（chat → 打字）；隐藏输入没有来源
    src = None if hidden_input else (user_input.of(input_meta) or user_input.default_source(origin, hidden_input))
    if src is not None and user_input.of(input_meta) is None:
        input_meta = {**(input_meta or {}), user_input.META_KEY: src}
    return text, input_meta, src


async def wait_inner(app, inner: asyncio.Task, state: dict) -> None:
    """等回合里的 task 跑完；按结果（取消 / 总开关关 / 出错）写状态和给用户的说明。"""
    try:
        await asyncio.wait({inner})  # 不用 wait_for（retro G10）
        if inner.cancelled() or isinstance(inner.exception(), switches.SwitchedOff):  # 后台的回合跑到一半总开关关了：按停下记
            state["status"] = "cancelled"
        elif inner.exception():
            state["status"] = "error"
            state["error"] = app.redactor.mask_text(f"{type(inner.exception()).__name__}: {inner.exception()}", i18n.effective(app))  # 上游回包可能带 key：turn_done、日志、events 表都用遮过的
            log.error("turn error: %s", state["error"])
            if isinstance(inner.exception(), LLMError):  # 模型调用失败：给用户的说明按类型（连不上 / key 不对 / 额度 / 地区），原始错误留在 error 里当详情
                info = explain(inner.exception(), i18n.effective(app))
                state["error_kind"], state["error_message"] = info["kind"], info["message"]
                if info.get("source"):  # paid_fallback_needs_ok：端上问「换成 X / 不换」
                    state["paid_ask"] = {"source": info["source"], "primary": info.get("primary") or {}}
            elif kind := storage_failure(inner.exception()):
                state["error_kind"], state["error_message"] = "storage", i18n.t(f"turn.storage_{kind}", i18n.effective(app))
    except asyncio.CancelledError:
        inner.cancel()
        await asyncio.wait({inner})
        state["status"] = "cancelled"
        raise
