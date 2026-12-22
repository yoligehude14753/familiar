# 回复流的 delta 合并（docs/archive/network-optimization.md §2.2）：首块立即推，之后按时间窗（默认 40 ms）或字节阈值合批，
# 把每 token 一条的 delta.text_append（每条一行 events 表 + 一个 WS 帧）降到每窗一条；结束 / 工具调用 / 取消前 flush 保证顺序与完整。
# 卡片 token `[[widget:…]]` 被切在两窗之间时，尾部未闭合的 `[[` 片段先扣住（≤ HOLD_MAX 字），闭合或确认不是 token 再放（cards-widgets W05）；flush() 全放。
# 用法：co = DeltaCoalescer(lambda t: bus.emit(DELTA_TEXT_APPEND, {..., "text": t}), window_ms=40); co.push(t); co.flush()
from __future__ import annotations

import asyncio
import time
from typing import Callable

HOLD_MAX = 64


def _held_tail(buf: str) -> int:
    """尾部可能是半截 `[[…` 的起点下标；没有返回 -1。"""
    i = buf.rfind("[[")
    if i >= 0 and "]]" not in buf[i:] and len(buf) - i <= HOLD_MAX:
        return i
    return len(buf) - 1 if buf.endswith("[") else -1


class DeltaCoalescer:
    """前沿立即 + 后沿定时：距上次推送超过窗口就立刻推（首块、慢速输出不加延迟），否则攒到窗口到期或超过 max_chars。"""

    def __init__(self, emit: Callable[[str], object], window_ms: float = 40, max_chars: int = 512):
        self.emit = emit
        self.window = max(0.0, window_ms) / 1000
        self.max_chars = max_chars
        self.buf = ""
        self.last = 0.0
        self._timer: asyncio.TimerHandle | None = None

    def push(self, text: str) -> None:
        if not text:
            return
        self.buf += text
        if self.window <= 0 or len(self.buf) >= self.max_chars or time.monotonic() - self.last >= self.window:
            self._release(hold=True)
        elif self._timer is None:
            delay = self.window - (time.monotonic() - self.last)
            self._timer = asyncio.get_running_loop().call_later(max(0.0, delay), self._release, True)

    def flush(self) -> None:
        """段落 / 工具调用 / 结束前：全部放出。"""
        self._release(hold=False)

    def _release(self, hold: bool) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        cut = _held_tail(self.buf) if hold else -1
        text, self.buf = (self.buf[:cut], self.buf[cut:]) if cut >= 0 else (self.buf, "")
        if text:
            self.last = time.monotonic()
            self.emit(text)


class SecretCoalescer:
    """DeltaCoalescer 前面先过一道密钥遮盖（safety.StreamRedactor）：可能是半截密钥的尾巴扣到它结束再推，flush 时全放。"""

    def __init__(self, co: DeltaCoalescer, red):
        self.co, self.red = co, red

    def push(self, text: str) -> None:
        self.co.push(self.red.feed(text))

    def flush(self) -> None:
        self.co.push(self.red.flush())
        self.co.flush()
