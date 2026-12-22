# 一步模型调用里的思考过程（设计 docs/design/trace.md）：LLMClient 的 on_reasoning 逐块喂进来，
# 推 delta.reasoning（和正文同一套 seq、会话归属、密钥遮盖与合帧），一段结束推 delta.reasoning_done（带开始 / 结束时刻，端上写「思考了 N 秒」），
# 攒成 blocks 存进这一步的助手消息 meta.reasoning，chat.history 取回。只给人看：不进下一轮给模型的上下文（同轮工具往来要交回的服务商见 thinking.echo）。
# 用法：t = StepThinking(app, sid, mid, step, on_start)；llm.chat(..., on_reasoning=t.feed)；t.end()；meta["reasoning"] = t.meta()
from __future__ import annotations

import time
from typing import TYPE_CHECKING, Callable

from ..base import design, locale as i18n
from ..guard import safety
from ..store.db import new_id
from ..store.events import DELTA_REASONING, DELTA_REASONING_DONE
from ..base.stream import DeltaCoalescer, SecretCoalescer
from ..base.textclip import clip_middle

if TYPE_CHECKING:
    from ..app import App


def enabled() -> bool:
    return bool(design.policy("trace").get("reasoning.enabled", True))


def _ms() -> int:
    return int(time.time() * 1000)


class StepThinking:
    def __init__(self, app: "App", sid: str, mid: str, step: int, on_start: Callable[[], None] | None = None, emit=None):
        self.app, self.sid, self.mid, self.step = app, sid, mid, step
        self.cfg, self.bus = app.cfg, app.bus
        self.on_start = on_start
        self.emit = emit or self.bus.emit
        self.lang = i18n.effective(app)
        self.blocks: list[dict] = []  # 已结束的：{id, text, started_at, ended_at}
        self.cur: dict | None = None  # 正在流的：{id, raw, sent, started_at, co}

    def feed(self, t: str | None) -> None:
        if t is None:
            self.end()
            return
        if not t or not enabled():
            return
        if self.cur is None:
            rid, started = new_id("rsn"), _ms()

            def emit(x: str, _rid=rid, _st=started) -> None:
                if self.cur is not None and self.cur["id"] == _rid:
                    self.cur["sent"] += x
                self.emit(DELTA_REASONING, {"session_id": self.sid, "message_id": self.mid, "reasoning_id": _rid, "step": self.step,
                                            "started_at": _st, "text": x})

            co = SecretCoalescer(DeltaCoalescer(emit, window_ms=self.cfg.delta_coalesce_ms), safety.StreamRedactor(self.app.redactor, self.lang))
            self.cur = {"id": rid, "raw": "", "sent": "", "started_at": started, "co": co}
            if self.on_start:
                self.on_start()
        self.cur["raw"] += t
        self.cur["co"].push(t)

    def _text(self, raw: str) -> str:
        cap = int(design.policy("trace").get("reasoning.max_chars", 20000))
        text = self.app.redactor.redact(raw.strip(), self.lang)
        return clip_middle(text, cap * 3 // 4, cap // 4, self.lang) if cap > 0 else text

    def end(self) -> None:
        c, self.cur = self.cur, None
        if c is None:
            return
        c["co"].flush()
        ended = _ms()
        text = self._text(c["raw"])
        if text:
            self.blocks.append({"id": c["id"], "text": text, "started_at": c["started_at"], "ended_at": ended})
        self.emit(DELTA_REASONING_DONE, {"session_id": self.sid, "message_id": self.mid, "reasoning_id": c["id"], "step": self.step,
                                         "started_at": c["started_at"], "ended_at": ended, "duration_ms": max(0, ended - c["started_at"]),
                                         "chars": len(text)})

    def live(self) -> list[dict]:
        """chat.history 回合进行中的快照：已结束的几段 + 正在流的那段（ended_at 为 null）。"""
        out = [view(b, self.step) for b in self.blocks]
        if self.cur is not None:
            self.cur["co"].flush()  # 只取真推给端的（遮盖器扣着的尾巴之后作为 seq 更大的 delta.reasoning 推出），快照之后的增量接得上
            if self.cur["sent"].strip():
                out.append(view({"id": self.cur["id"], "text": self.cur["sent"], "started_at": self.cur["started_at"], "ended_at": None}, self.step))
        return out

    def meta(self) -> list[dict]:
        """存进助手消息 meta.reasoning 的样子。"""
        self.end()
        return [{**b, "step": self.step} for b in self.blocks]


def view(b: dict, step: int | None = None) -> dict:
    """给端上的一段思考：{reasoning_id, text, started_at, ended_at, duration_ms, step}。"""
    st, en = b.get("started_at"), b.get("ended_at")
    s = b.get("step", step)
    return {"reasoning_id": b.get("id"), "text": b.get("text") or "", "started_at": st, "ended_at": en,
            "duration_ms": (en - st) if isinstance(st, int) and isinstance(en, int) else None, **({"step": s} if s is not None else {})}


def echo_text(meta: dict) -> str:
    return "\n".join(b.get("text") or "" for b in meta.get("reasoning") or [] if isinstance(b, dict)).strip()
