# DSH（DeepSeek Harness）：<家目录>/.dsh/sessions/<项目 slug>/<会话 uuid>/session.v<版本>.jsonl.zstd。
# 口径（CONTRACT.md §4.2，且对着本机真实会话核对过）：
#   - 首行 type=session 带 id / cwd / createdAt(毫秒) / delegationDepth；版本号会升（v4 → v5 …），所以只认 session.* 前缀；
#   - 其余行 {type, seq, time(毫秒), data}：user/message 的 data.source.kind 是 user / human / agent-instructions /
#     runtime-context / skill-catalog …，**只有 user / human 且 delegationDepth==0 的才算人打的字**（注入的上下文不算）；
#   - assistant/message 的 data.usage 是 {inputTokens, outputTokens, totalTokens, cacheReadTokens[, cacheWriteTokens]}，
#     一行 = 一次 API 回包；
#   - time / createdAt 都是**毫秒**，交给 common.to_epoch 落成 epoch 秒，再按 tz 的本地年过滤。
#
# v4.2 §1.2 / §1.3（本轮改造）：
#   - 返回值改成 `list[Session]`（干净源 `[s]`，脏文件 `[]`），归一化走 jsonl_generic.guarded；
#   - 用量不再堆进 `Session.usage`，而是**逐轮**交给 `Ledger.add_usage`，收尾时一轮一个 `UsageSlice`；
#     长上下文由 `pricing.is_long_context(该轮模型, 该轮用量)` 逐轮判定，`Session.long_context` 恒 False；
#   - **四维不许重复累加**（本机账单 4× 虚高的可疑点之一）。本机真实盘面（4519 份会话、311,749 条
#     assistant/message）的实测结论写在 `_usage()` 里：`inputTokens` 本身就不含缓存读，
#     `inputTokens + cacheReadTokens + outputTokens == totalTokens` 逐行成立，
#     所以四维是**照搬相加**，绝不能再走一次 split_input 把缓存从 input 里扣第二遍；
#   - 同一轮被写多行（流式 / 续写）时按 §1.3.1 去重：`message.id` → `requestId` → `(turn, step)` → 「行号 + 时间戳」，
#     同一身份只留 usage.total 最大的那一份（并列取最后出现的）。
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import tzinfo
from pathlib import Path

from ..types import Session, Usage, UsageEvidence
from . import common
from .jsonl_generic import Ledger, guarded, has_num, in_year, num, split_input

log = logging.getLogger(__name__)

DEFAULT_AGENT = "dsh"
# 只有这两种 kind 是人打的字；其余（time-context / runtime-context / skill-catalog / agent-instructions /
# tool-jobs / subagent-settled …）都是客户端注入的上下文，既不算 turns 也不进估算正文。
HUMAN_KINDS = frozenset({"user", "human"})


@dataclass(frozen=True)
class _Round:
    """一轮 API 回包的候选账：同一身份的多行里只留 usage.total 最大的那一份（§1.3.1）。"""

    model: str  # default-ok: 空=这一行没写模型名（收尾时取会话主模型；会话级也没有就记空串）
    usage: Usage


def parse(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """DSH 的一个会话（`.jsonl.zstd`，版本号不写死）→ `list[Session]`（§1.2）。

    签到给 `[session]`；坏压缩包 / 空文件 / 没有目标年的行 → `[]`，永不抛（I6）。
    `.zstd` 解压仍然走 `common.iter_jsonl` 那条路（有 zstandard 模块就用它，没有就退回 zstd CLI），
    所以压缩归档与解压后的 `.jsonl` 两种形态读法完全一致。
    """
    return guarded(_session, source, path, year=year, tz=tz)


def _usage(raw) -> Usage | None:
    """assistant/message 的 data.usage → 四维 Usage（**不重复累加**，见下面两段实测口径）。

    一、四维怎么来的（本机 4519 份真实会话、311,749 条回包全量实测）：
        `inputTokens + cacheReadTokens + outputTokens == totalTokens` 在每一条有 usage 的行上都成立
        （抽样 19,815/19,815），也就是说 **DSH 的 inputTokens 已经扣过缓存读了**。
        所以这里把 inputTokens 直接当 `input`、cacheReadTokens 当 `cached_input`，四维相加正好等于源里的
        totalTokens；一旦再走一次 `split_input`，那 3,643 条「缓存很小但非零」的行会被扣第二遍，
        白丢 1,870 万 token 并把它们错记成缓存读——这正是「四维被重复/错位累加」的可疑点。

    二、部分记录的 inputTokens 包含缓存读。写缓存始终单列，先把写缓存与输出计入总账，
        只有总量证明输入包含读缓存时才拆分。没有 totalTokens 时沿用 split_input 的判据。
    """
    if not isinstance(raw, dict):
        return None
    inp = num(raw, "inputTokens", "input_tokens", "promptTokens")
    out = num(raw, "outputTokens", "output_tokens", "completionTokens")
    cached = num(raw, "cacheReadTokens", "cache_read_tokens", "cachedTokens") or 0
    write = num(raw, "cacheWriteTokens", "cache_write_tokens") or 0
    reasoning = num(raw, "reasoningTokens", "reasoning_tokens") or 0
    if inp is None and out is None and not cached and not write:
        return None
    inp, out = max(0, inp or 0), max(0, out or 0)
    cached, write = max(0, cached), max(0, write)
    total = num(raw, "totalTokens", "total_tokens")
    derived: tuple[str, ...] = ()
    if total is None:
        # 源里没给总账：老口径（缓存比 input 还大就说明 input 已扣过缓存，否则按含缓存扣）
        inp, cached = split_input(inp, cached)
    elif inp + write + out == total and 0 < cached <= inp:
        inp -= cached
        derived = ("input",)
    reported = tuple(dim for dim, present in (
        ("input", has_num(raw, "inputTokens", "input_tokens", "promptTokens")),
        ("cached_input", has_num(raw, "cacheReadTokens", "cache_read_tokens", "cachedTokens")),
        ("cache_write", has_num(raw, "cacheWriteTokens", "cache_write_tokens")),
        ("output", has_num(raw, "outputTokens", "output_tokens", "completionTokens")),
    ) if present)
    return Usage(input=inp, cached_input=cached, cache_write=write, output=out,
                 reasoning=max(0, reasoning),
                 evidence=UsageEvidence(parser="dsh", reported=reported, derived=derived))


def _round_key(msg: dict, data: dict, idx: int, ts: float | None) -> str:
    """这一行的轮次身份（§1.3.1 的降级链）：`message.id` → `requestId` → `(turn, step)` → 「行号 + 时间戳」。

    为什么 `(turn, step)` 可以当身份：DSH 的一个 step 就是一次模型调用（实测 311,749 条回包，
    同一 `(turn, step)` 只出现一次，`message.id` 零重复），所以同 step 的多行只可能是同一次调用的分片。
    带类型前缀是为了让 `message.id` 与 `requestId` 撞不成同一个值；末级用「过筛后的行序 + 时间戳」，
    它天然唯一，因此不会把两条本来就不同的消息误合并——宁可漏合并，也不许把真账压掉。
    """
    for tag, value in (("mid", msg.get("id")), ("rid", data.get("requestId") or data.get("request_id"))):
        token = str(value or "").strip()
        if token:
            return f"{tag}:{token}"
    turn, step = data.get("turn"), data.get("step")
    if turn is not None or step is not None:
        return f"step:{turn}:{step}"
    return f"line:{idx}:{'' if ts is None else int(ts)}"


def _session(source, path: Path, *, year: int, tz: tzinfo | None = None) -> Session | None:
    """逐行扫 DSH 事件流：会话行给 cwd / 委托深度，用户行给人话，助手行给用量与回复。"""
    led = Ledger.of(source, path, session_id=path.parent.name or path.stem)
    depth = 0
    rounds: dict[str, _Round] = {}
    timestamps = {}
    for idx, obj in enumerate(common.iter_jsonl(path), start=1):
        if not isinstance(obj, dict):
            continue
        kind = str(obj.get("type") or "")
        data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
        ts = common.to_epoch(obj.get("time") if obj.get("time") is not None else obj.get("createdAt"))
        if kind == "session":
            depth = num(obj, "delegationDepth") or 0
            led.note_cwd(str(obj.get("cwd") or ""))
            common.remember_project_identity(led, common.project_identity_from_metadata(obj, source=DEFAULT_AGENT))
            led.note_sid(str(obj.get("id") or ""))
            led.note_model(str(obj.get("model") or ""))
        if not in_year(ts, year, tz):
            continue
        if kind == "session":
            led.saw += 1
            led.touch(ts)
            continue
        if kind == "user/message":
            src = data.get("source") if isinstance(data.get("source"), dict) else {}
            if str(src.get("kind") or "").strip().lower() in HUMAN_KINDS and depth == 0:
                led.saw += 1
                # 用户正文在 data.content（实测只有这一处：`{"content":[{type:text,text:…}], "role":"user"}`）
                led.user(ts, common.text_of(data.get("content")))
            continue  # 注入的上下文（agent-instructions / runtime-context / skill-catalog）不是人打的字，也不进估算
        if kind == "assistant/message":
            msg = data.get("message") if isinstance(data.get("message"), dict) else {}
            src = msg.get("source") if isinstance(msg.get("source"), dict) else {}
            model = str(msg.get("model") or src.get("model") or "")
            led.note_model(model)
            usage = _usage(data.get("usage"))
            if usage is not None:
                # 同一身份只留**最终 / 最大**那份 usage：total 更大就换掉，并列取最后出现的一行
                # （流式中间态可能先写一份已完整的 usage、尾行反而只带增量字段；按 total 取大对两种写法都成立）
                key = _round_key(msg, data, idx, ts)
                timestamps.setdefault(key, ts)
                prev = rounds.get(key)
                if prev is None or usage.total >= prev.usage.total:
                    rounds[key] = _Round(model=model.strip(), usage=usage)
            led.saw += 1
            led.assistant(ts, common.text_of(msg.get("content")))
            continue
        if kind in {"turn/end", "step/end"}:
            led.touch(ts)  # 只有边界行也给会话首末时间一个证据
    # 去重后的每一轮交给账本，收尾时由 Ledger 一轮一个 UsageSlice（长上下文逐轮判，§1.3.2）
    for key, rnd in rounds.items():
        led.add_usage(rnd.usage, model=rnd.model, key=key)
        led.receipt_times[key] = timestamps[key]
    led.human = led.human and depth == 0  # delegationDepth>0 = 父会话派出来的分身会话
    return led.session()
