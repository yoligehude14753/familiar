# stream.py 单元测试：DeltaCoalescer 流式合并、hold [[widget、flush、max_chars backpressure。
# 跑：uv run pytest tests/test_stream_core.py
from __future__ import annotations

import asyncio

import pytest

from pam.base.stream import HOLD_MAX, DeltaCoalescer, _held_tail


# ---------- _held_tail ----------

def test_held_tail_no_open_bracket():
    assert _held_tail("hello world") == -1


def test_held_tail_single_trailing_bracket():
    # 尾部单个 [ 也会 hold（可能是 [[ 的前半截）
    # _held_tail 返回 len-1 (即末尾 [ 的下标)，不返回 -1
    result = _held_tail("foo[")
    assert result == len("foo[") - 1


def test_held_tail_finds_unclosed_double_bracket():
    # 尾部有 [[ 且后面没有 ]][2]
    assert _held_tail("text [[widget:but") == 5


def test_held_tail_ignores_closed_double_bracket():
    assert _held_tail("[[widget:x]]") == -1


def test_held_tail_too_long_is_not_held():
    # [[ 后面超过 HOLD_MAX 字符，不再 hold（直接全放）
    buf = "x" * 10 + "[[" + "y" * (HOLD_MAX + 1)
    assert _held_tail(buf) == -1


# ---------- DeltaCoalescer：window=0 立即推 ----------

def test_push_window_zero_emits_immediately():
    out: list[str] = []
    co = DeltaCoalescer(out.append, window_ms=0)
    co.push("hello")
    assert out == ["hello"]


def test_push_window_zero_multiple_emits_separately():
    out: list[str] = []
    co = DeltaCoalescer(out.append, window_ms=0)
    co.push("a")
    co.push("b")
    assert out == ["a", "b"]


# ---------- DeltaCoalescer：window 攒批 ----------

async def test_push_window_accumulates_then_flush():
    """第一次 push 立即发，后续在窗口内攒批，flush 全放。"""
    out: list[str] = []
    co = DeltaCoalescer(out.append, window_ms=2000)
    co.push("a")               # 第一次立即发
    assert out == ["a"]
    co.push("b")               # 在窗口内，攒批
    co.push("c")               # 继续攒
    co.flush()                 # 放出 b+c
    assert "".join(out) == "abc"


async def test_flush_releases_all():
    out: list[str] = []
    co = DeltaCoalescer(out.append, window_ms=2000)
    co.push("chunk1")          # 立即发
    co.push("chunk2")          # 在窗口内，攒着
    co.flush()
    assert "".join(out) == "chunk1chunk2"


def test_flush_empty_is_noop():
    out: list[str] = []
    co = DeltaCoalescer(out.append, window_ms=1000)
    co.flush()
    assert out == []


def test_push_empty_string_ignored():
    out: list[str] = []
    co = DeltaCoalescer(out.append, window_ms=0)
    co.push("")
    assert out == []


# ---------- DeltaCoalescer：max_chars 触发提前放出 ----------

async def test_max_chars_triggers_flush_before_window():
    """第一次 push 立即发；后续在窗口内，buf 超 max_chars 时立即发。"""
    out: list[str] = []
    co = DeltaCoalescer(out.append, window_ms=2000, max_chars=5)
    co.push("abc")              # 第一次立即发（前沿原则）
    assert out == ["abc"]
    co.push("de")               # 在窗口内，buf="de"，len=2 < 5 → 攒
    co.push("fgh")              # buf="defgh"，len=5 >= max_chars → 立即发
    assert "".join(out) == "abcdefgh"


async def test_max_chars_holds_tail_widget():
    """buf 达到 max_chars 时，尾部 [[ 依然被 hold。"""
    out: list[str] = []
    co = DeltaCoalescer(out.append, window_ms=2000, max_chars=10)
    co.push("x" * 3)           # 第一次立即发
    co.push("y" * 5 + "[[")    # 在窗口内：buf="yyyyy[["(7)，< 10，攒
    co.push("z" * 3)           # buf="yyyyy[[zzz"(10)，>= max_chars，hold [[ 开始点
    # 此时 _held_tail 找到 [[ 在 buf 中的位置，放出 [[之前的部分
    co.flush()
    assert "[[" in "".join(out)  # [[ 最终都放出来了


# ---------- DeltaCoalescer：异步窗口到期 ----------

async def test_window_timer_releases_accumulated():
    """第一次 push 立即发，第二次在窗口内攒批，sleep 后定时器触发。"""
    out: list[str] = []
    co = DeltaCoalescer(out.append, window_ms=20)  # 20 ms 窗口
    co.push("a")               # 第一次立即发
    assert out == ["a"]
    co.push("b")               # 第二次在窗口内，等定时器
    assert "b" not in "".join(out)
    await asyncio.sleep(0.05)  # 过窗口
    assert "".join(out) == "ab"


async def test_window_timer_resets_after_push():
    out: list[str] = []
    co = DeltaCoalescer(out.append, window_ms=30)
    co.push("a")               # 立即发
    assert "".join(out) == "a"
    await asyncio.sleep(0.04)
    co.push("b")               # b 在窗口内，等定时器
    await asyncio.sleep(0.05)
    assert "".join(out) == "ab"


# ---------- DeltaCoalescer：尾部 widget hold ----------

async def test_held_widget_released_on_flush():
    import time
    out: list[str] = []
    co = DeltaCoalescer(out.append, window_ms=2000)
    co.last = time.monotonic()
    co.push("[[widget:foo")  # 在窗口内，尾部 [[ 不闭合
    assert out == []
    co.flush()
    assert "".join(out) == "[[widget:foo"


async def test_held_widget_released_when_closed():
    import time
    out: list[str] = []
    co = DeltaCoalescer(out.append, window_ms=2000)
    co.last = time.monotonic()
    co.push("[[widget:foo")  # hold
    co.last = time.monotonic()
    co.push("]]")  # 闭合 → [[ 已消失，buf 正常发出或在窗口内
    co.flush()  # 保证全部放出
    assert "".join(out) == "[[widget:foo]]"


async def test_held_tail_only_holds_short_unclosed():
    import time
    out: list[str] = []
    co = DeltaCoalescer(out.append, window_ms=2000, max_chars=10000)
    co.last = time.monotonic()
    long_unclosed = "a" * 100 + "[[" + "b" * 200  # [[ 后太长，不 hold
    co.push(long_unclosed)
    co.flush()
    assert "".join(out) == long_unclosed
