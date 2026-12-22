# 三个「整份 JSON」的源：Gemini CLI（chats/session-*.json）、Hermes（sessions/session_*.json）、Cline（*.messages.json）。
# 口径（CONTRACT-v4.2 §1.2 / §1.3）：
#   - 三家正文都在 messages 数组里，只有字段名不同（type/role、content、timestamp/ts、tokens/无）；
#   - 处理器一律返回 `list[Session]`（一个文件一条 Session）：本年一条都认不出来 / 脏文件 → `[]`，永不抛（I6）；
#   - 用量**逐轮**进 `Ledger`：一轮 API 回包一个 `UsageSlice`，长上下文按**这一轮自己的** input+cached 与
#     该轮模型阈值判（`pricing.is_long_context`，收尾时由 `Ledger._push_rounds` 做），`Session.long_context` 恒 False；
#   - 同一条消息的流式重复行（同一个 id）只留 `usage.total` 最大的那份（§1.3.1 / I5），turns 也不虚增；
#   - **显式占位**模型（`<synthetic>` / `synthetic` / `unknown`）的轮次不进切片、不进 usage（§1.3.3）；
#     空模型名不跳过：取会话主模型照记账，会话级也没有就记 `model=""`（未知模型 0 价），token 一分不少；
#   - Gemini 的 tokens 是 {input, output, cached, thoughts, tool, total}：input（promptTokenCount）含
#     cachedContentTokenCount，所以 input 要扣掉 cached 才是「未命中缓存的输入」；thoughts（思维链）单列，
#     按契约并进 output 并留 reasoning；
#   - 一份文件里完全没给 usage 的（Cline 永远是这种；Gemini / Hermes 现实盘面里也常见）走
#     `usage_parsers.estimate` 并标 estimated=True，**不生成任何切片**（§1.3.4 估算轮不造假）；
#   - 时间轴：行内事件时间按 tz 的本地年过滤；消息行没有时间字段时沿用「会话起点 → 已见过的最近一条行时间」，
#     整份都没有就退回文件 mtime。Hermes 的真实文件正是这种情况——顶层只有 `session_start` / `last_updated`，
#     `messages[]` 里一条时间字段都没有，只认 `created_at` 就会让整份文件的时间戳全为 0、被年份过滤全部丢掉。
from __future__ import annotations

import logging
from datetime import tzinfo
from pathlib import Path

from ..types import Session, Usage, UsageEvidence
from . import common
from .jsonl_generic import Ledger, guarded, has_num, in_year, mtime, num, split_input

log = logging.getLogger(__name__)

# 会话起点 / 末次的字段别名（三家写法不同，实测：Gemini `startTime`+`lastUpdated`、
# Hermes `session_start`+`last_updated`、老夹具 / 别家导出用 `created_at` / `id`）。
START_KEYS = ("startTime", "session_start", "started_at", "created_at", "createdAt", "start_time", "timestamp")
END_KEYS = ("lastUpdated", "last_updated", "ended_at", "endTime", "end_time")
SID_KEYS = ("sessionId", "session_id", "id")
CWD_KEYS = ("cwd", "projectPath", "workspace", "directory")
# 消息自己的时间字段：Gemini 有（timestamp），Hermes 的真实文件**没有**（靠上面的 cursor 兜）
MSG_TIME_KEYS = ("timestamp", "ts", "time", "created_at")
MSG_MODEL_KEYS = ("model", "model_id", "modelId")


def parse_gemini(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """Gemini CLI 的 chats/session-*.json → `list[Session]`；坏文件 / 空文件 / 本年无贡献返回 `[]`，永不抛。"""
    return guarded(_chats, source, path, year=year, tz=tz)


def parse_hermes(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """Hermes 的 session_*.json → `list[Session]`；没有 tokens 的消息走文本估算并标 estimated。"""
    return guarded(_hermes, source, path, year=year, tz=tz)


def parse_cline(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """Cline 的 *.messages.json（[{role, content, ts}]）→ `list[Session]`；源里从来没有 usage，一律估算。"""
    return guarded(_cline, source, path, year=year, tz=tz)


# ---------------------------------------------------------------- 小工具


def _first(mapping, keys: tuple[str, ...]):
    """按顺序取第一个非空字段值（空串 / None / 空容器都算没有）；取不到返回 None。"""
    if not isinstance(mapping, dict):
        return None
    for key in keys:
        value = mapping.get(key)
        if value not in (None, ""):
            return value
    return None


def _first_epoch(mapping, keys: tuple[str, ...]) -> float:
    """按顺序取第一个能认成时间的字段 → epoch 秒；一个都认不出返回 0.0（= 没有时间）。"""
    for key in keys:
        got = common.to_epoch(mapping.get(key)) if isinstance(mapping, dict) else None
        if got:
            return got
    return 0.0


def _key_of(msg: dict, idx: int, ts: float | None) -> str:
    """一条消息的轮次身份（§1.3.1 去重）：这三家的消息级 id 就在顶层（Gemini / Hermes 的 `id`、Cline 的 `uuid`）。

    降级链：`id` → `uuid` → `requestId` → 「过筛后的行序 + 时间戳」。最后一级天然唯一，所以缺 id 的消息
    **不会被误合并**（宁可漏合并，也不许把两份真账压成一份）。
    """
    for kind, key in (("mid", "id"), ("uid", "uuid"), ("rid", "requestId")):
        token = str(msg.get(key) or "").strip()
        if token:
            return f"{kind}:{token}"
    return f"line:{idx}:{'' if ts is None else int(ts)}"


def _tokens(raw) -> Usage | None:
    """一份 tokens 对象 → 四维 Usage（input 扣缓存读，思维链并进 output 并单留 reasoning）。"""
    if not isinstance(raw, dict):
        return None
    inp = num(raw, "input", "input_tokens", "inputTokens", "prompt")
    out = num(raw, "output", "output_tokens", "outputTokens", "completion")
    cached = num(raw, "cached", "cache_read", "cache_read_tokens", "cached_tokens") or 0
    extra = num(raw, "thoughts", "reasoning", "reasoning_tokens") or 0
    if inp is None and out is None and not cached:
        return None
    raw_inp = max(0, inp or 0)
    uncached, cached = split_input(inp or 0, cached)
    derived: list[str] = []
    if cached > 0 and raw_inp >= cached:
        derived.append("input")
    if out is None and extra is not None:
        derived.append("output")
    reported = tuple(dim for dim, present in (
        ("input", has_num(raw, "input", "input_tokens", "inputTokens", "prompt")),
        ("cached_input", has_num(raw, "cached", "cache_read", "cache_read_tokens", "cached_tokens")),
        ("output", has_num(raw, "output", "output_tokens", "outputTokens", "completion")),
    ) if present)
    return Usage(input=uncached, cached_input=cached, output=max(0, out or 0) + max(0, extra),
                 reasoning=max(0, extra),
                 evidence=UsageEvidence(parser="gemini", reported=reported, derived=tuple(derived)))


def _role_of(msg: dict) -> str:
    """一条消息 → 'user' / 'assistant' / ''：Gemini 用 type（user|gemini|info|error），另两家用 role。"""
    for key in ("type", "role"):
        value = str(msg.get(key) or "").strip().lower()
        if value in {"user", "human"}:
            return "user"
        if value in {"gemini", "model", "assistant", "ai", "bot"}:
            return "assistant"
    return ""


def _mark_end(led: Ledger, doc, year: int, tz: tzinfo | None) -> None:
    """用文件级的「末次更新」补 ended_at（只在它落在目标年时补，跨年字段不许把时间轴拖出本年）。"""
    end = _first_epoch(doc, END_KEYS)
    if end and in_year(end, year, tz):
        led.touch(end)


def _messages(led: Ledger, msgs, *, start: float, fallback: float, year: int, tz: tzinfo | None) -> None:
    """messages 数组 → 账本：认人话 / 模型回话，有 tokens 就按轮记账、没有就交给整体估算。"""
    cursor = start or fallback  # 没有行内时间的消息沿用会话起点：Hermes 真实文件全靠这一条
    seen_users: set[str] = set()  # 已计过轮次的用户消息身份（流式 / 续跑重复行不许虚增 turns，I5）
    for idx, msg in enumerate(msgs, start=1):
        if not isinstance(msg, dict):
            continue
        stamp = common.to_epoch(_first(msg, MSG_TIME_KEYS))
        if stamp:
            cursor = stamp
        ts = stamp or cursor
        if not in_year(ts, year, tz):
            continue
        model = str(_first(msg, MSG_MODEL_KEYS) or "").strip()
        led.note_model(model)  # 占位名不进候选（§8.2）
        key = _key_of(msg, idx, ts)
        usage = _tokens(msg.get("tokens") if msg.get("tokens") is not None else msg.get("usage"))
        if usage is not None:
            # 这一轮自己的模型名随切片下沉（§1.3.2）；同一 id 的流式重复行由账本按 total 取大去重（I5）。
            led.add_usage(usage, model=model, key=key)
        role = _role_of(msg)
        if not role:
            continue  # info / error / tool 这些记账消息：不是会话轮次
        text = common.text_of(msg.get("content"))
        if role == "user":
            if key in seen_users:
                continue  # 同一条用户消息被重复写行：只算一轮
            seen_users.add(key)
            led.saw += 1
            led.user(ts, text)
        else:
            led.saw += 1
            led.assistant(ts, text)


# ---------------------------------------------------------------- 三家实现


def _chats(source, path: Path, *, year: int, tz: tzinfo | None = None) -> Session | None:
    """Gemini CLI：{sessionId, startTime, lastUpdated, messages:[{id, type, timestamp, content, model?, tokens?}]}。"""
    doc = common.read_json(path)
    if not isinstance(doc, dict):
        log.debug("gemini 会话不是 JSON 对象 path=%s", path)
        return None
    msgs = doc.get("messages")
    if not isinstance(msgs, list):
        return None
    led = Ledger.of(source, path, session_id=str(_first(doc, SID_KEYS) or path.stem))
    led.note_model(str(_first(doc, MSG_MODEL_KEYS) or ""))
    led.note_cwd(str(_first(doc, CWD_KEYS) or ""))
    common.remember_project_identity(led, common.project_identity_from_metadata(doc, source="gemini"))
    _messages(led, msgs, start=_first_epoch(doc, START_KEYS), fallback=mtime(path), year=year, tz=tz)
    _mark_end(led, doc, year, tz)
    return led.session()


def _hermes(source, path: Path, *, year: int, tz: tzinfo | None = None) -> Session | None:
    """Hermes：{session_id, session_start, last_updated, model, messages:[{role, content, tokens?}]}。

    实测真实文件（`~/.hermes/sessions/session_*.json`，10 份）的字段就是上面这套：起步时间叫
    **`session_start`**（不是 `created_at`），且 `messages[]` 里**没有任何时间字段**。所以时间轴要
    ① 认 `session_start` 一族别名；② 消息没有行内时间时沿用会话起点（`_messages` 的 cursor），
    否则整份文件的时间全是 0，年份过滤把每一行都丢掉，`saw == 0` → 这条会话根本不产出（修复前 0 条 Session 的根因）。
    """
    doc = common.read_json(path)
    if not isinstance(doc, dict):
        log.debug("hermes 会话不是 JSON 对象 path=%s", path)
        return None
    msgs = doc.get("messages")
    if not isinstance(msgs, list):
        return None
    led = Ledger.of(source, path, session_id=str(_first(doc, SID_KEYS) or path.stem))
    led.note_model(str(_first(doc, MSG_MODEL_KEYS) or ""))
    led.note_cwd(str(_first(doc, CWD_KEYS) or ""))
    common.remember_project_identity(led, common.project_identity_from_metadata(doc, source="hermes"))
    _messages(led, msgs, start=_first_epoch(doc, START_KEYS), fallback=mtime(path), year=year, tz=tz)
    _mark_end(led, doc, year, tz)
    return led.session()


def _cline(source, path: Path, *, year: int, tz: tzinfo | None = None) -> Session | None:
    """Cline：顶层就是 [{role, content, ts}]；少数版本外面再包一层 {messages:[…]}，两种都认。"""
    doc = common.read_json(path)
    msgs = doc.get("messages") if isinstance(doc, dict) else doc
    if not isinstance(msgs, list):
        log.debug("cline 会话结构不认识 path=%s", path)
        return None
    led = Ledger.of(source, path, session_id=_cline_id(path))
    start = 0.0
    if isinstance(doc, dict):
        led.note_cwd(str(_first(doc, CWD_KEYS) or ""))
        led.note_model(str(_first(doc, MSG_MODEL_KEYS) or ""))
        common.remember_project_identity(led, common.project_identity_from_metadata(doc, source="cline"))
        start = _first_epoch(doc, START_KEYS)
    _messages(led, msgs, start=start, fallback=mtime(path), year=year, tz=tz)
    if isinstance(doc, dict):
        _mark_end(led, doc, year, tz)
    return led.session()


def _cline_id(path: Path) -> str:
    """会话 id：<id>.messages.json 去掉后缀；消息放在 <id>/ 目录下时取目录名。"""
    name = path.name
    if name.endswith(".messages.json"):
        return name[: -len(".messages.json")] or path.parent.name
    return path.parent.name or path.stem
