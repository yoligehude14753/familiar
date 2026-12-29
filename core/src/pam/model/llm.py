# 模型调用：OpenAI 风格 /v1/chat/completions，流式 SSE 增量 + 工具调用增量拼接，
# 超时、退避重试、按角色 fallback 模型 / 多 relay、按角色 reasoning_effort；chat_json 给管线用（解析失败重试一次）。
# MetaFilter：relay 偶尔把英文思考句混进正文开头（"I should look this up before answering."），流式过滤掉。
# 半截续写：对话类回复 finish_reason=stop 却停在半行（pam.cutoff），带上已写的整行续写（最多 max_rounds 次）接着推（policies/reply.toml cut_continue）。
# 结构化：chat(response_format={"type":"json_schema",...}) 交给支持语法约束的上游（heyi Strata/llama.cpp 实测支持）；
# pam.llm_json.extract（取 JSON 的唯一入口）/ inline_calls.parse_pseudo_calls 兜住 Qwen 常见错格式（代码块包裹、前后带话、文本里的伪工具调用）。
# 出口代理（pam.egress）：海外服务商经 [llm] egress_proxy 出去，国内 / 本机直连；按代理各建一个连接池。失败分类见 pam.model_errors（LLMError.kind）。
# 用法：llm = LLMClient(cfg); r = await llm.chat(messages, role="chat", tools=[...], on_text=cb)
from __future__ import annotations

import asyncio
import contextlib
import contextvars
from contextlib import contextmanager
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Awaitable, Callable, Iterator

import httpx

from . import engine_probe, llm_json, model_gate, model_profile, system_fold, thinking
from .resource_lease_peer import ResourceLeaseLostUnknown, ResourceLeaseUnavailable
from ..base import cutoff, design, image_fit, turn_context
from ..guard import egress
from ..store import ledger
from ..store.db import write_off_loop
from .. import prompts
from . import context_fit, context_budget
from .compute_kind import (OWN, RANK, SHARE, PAID, background_chain, is_local_url,
                           is_verified_local_platform_provider, non_local_source_name, provider_kind, share_blocked_for_bg)
from .inline_calls import _HEADER as _ATEM_HEADER
from ..conf.config import NO_SOURCE, PLATFORM, SRC_PREFIX, Config
from .model_errors import classify, share_ahead, share_code
from .runtime_health import RuntimeHealth, classify_failure, NETWORK_COOL_S, FailureEffect
from ..base.model_ports import SourcePolicy, UsageSink, probe_messages
from .tokens import estimate, estimate_budget, estimate_prompt, make_request_budget_counter
from .vision_route import is_image_fault

class CtxLimit(Enum):
    UNKNOWN = "unknown"


TextCB = Callable[[str], Awaitable[None] | None]
RETRYABLE = {408, 409, 425, 429, 500, 502, 503, 504, 529}
# 共享算力来源（Provider.sign）走 CF 中继，国内直连约三分之一请求超时：没出字之前连不上 / 超时 / 中继等分享方超时，
# 在同一来源上按这个退避再试 2 次（每次重新签名），之后才冷却换下一个来源（docs/cloud-pc-share-network.md §4-3）
SHARE_RETRY = (0.5, 1.5)
# 共享并发满（中继 429 busy）且没有别的来源可换：在这条来源上排队，按 Retry-After 重试，最多等这么久；同一个请求带同一张排队票（X-Familiar-Queue），中继据此排先后
SHARE_QUEUE_S = 60.0
BG_NO_SHARE = "后台的活（主动判断、定时任务…）默认不用朋友分享的算力，这台没有自己的模型；在 设置 › 模型 里给这个来源开「后台也用」后才会用"
IDLE_NO_SHARE = "闲时的活（记忆整理和摘要、Familiar 自己的常驻目标）不用朋友分享的算力，这台没有自己的模型，先不做"
# 上游限流（429，非共享来源）且后面没有别的路、别的模型可换：按 Retry-After（没有就按模型门的指数退避）在同一条路上等，累计最多这么久、最多这么多次，
# 不占 max_retries。长任务、两件事同时跑时上游几秒的限流不该让整轮失败（T7 + T8 同时跑，首轮被 429 打断）
RATE_LIMIT_WAIT_S, RATE_LIMIT_TRIES = 90.0, 8
# 来源出错后冷却多久（秒）：key 不对 / 没权限、额度用完的，下一条照样会错，先跳过它用下一个，设置 › 模型 的列表上打标；
# 编辑保存成功立即解除（LLMClient.uncool）。已知明确阻塞的来源普通聊天不再重试；到期后由单飞恢复资格验证。
SOURCE_COOL_S = {"auth": 1800.0, "forbidden": 1800.0, "quota": 3600.0, "rate": 30.0}
# 共享来源后面还有别的来源时，等第一块的上限（中继判分享方离线 / 没响应要时间，别让用户干等 60 s 才换）
SHARE_FIRST_TOKEN_S = 25.0
# 共享请求发出后多久还没收到任何一块数据就当它卡在路上，收掉重发一次：分享方一收到请求就先回一帧（角色帧，排队时回排位提示），
# 所以请求到了分享方，几秒内这边必有第一块；国内直连 CF 约三分之一请求卡住（连接、上传都可能），不重发就要干等到首字时限（K20 N-4：兑换后第一句话 25 秒才报超时，点重试几秒就回）。
# 重发只发生在一块数据都没收到之前，不会重复出字；重发用新的请求编号，旧的先按编号收掉（SHARE_CANCEL_WAIT_S 内等它收完，免得并发只有 1 的分享里新请求撞上还没收掉的旧请求）
SHARE_HEAD_S = 10.0
SHARE_WARM_S = 15.0  # 兑换后预热连接最多等这么久（后台做，不挡兑换结果）
SHARE_CANCEL_WAIT_S = 3.0
# 冷启动 CPU 实测最慢一轮 60 秒处理 2048 token。按 32 token/s 估算，
# 仅补足超过普通首块时限的工作量，最多按 15 分钟的冷输入计。
LOCAL_PREFILL_TPS = 32
LOCAL_PREFILL_CAP_S = 900


def _prefill_extra_s(tokens: int, first_s: float) -> float:
    return max(0.0, min(LOCAL_PREFILL_CAP_S, tokens / LOCAL_PREFILL_TPS) - first_s)


async def _local_stream_lines(lines, first: asyncio.Timeout, read_s: float):
    """HTTP 的读时限在请求发出时固定。预填结束后每次读下一行恢复普通空闲时限。"""
    while True:
        async with asyncio.timeout(read_s if first.when() is None else None):
            line = await anext(lines, None)
        if line is None:
            return
        yield line


# 用户自己发起的聊天和任务按他在 设置 › 模型 排的顺序走（含朋友共享的来源）；后台回合（主动、定时任务、工作流、钩子 …）和管线角色
# （记忆整理、动态、日记 …）按 compute_kind.background_chain：自己的 → 朋友的 → 付费的，有朋友的就不用付费的、只有自己的时付费照 D9 要同意（用户 11-11，取代 S8 的「后台不用共享」）。
# 例外（用户 11-13）：闲时档（模型门 IDLE，SCHED-IDLE 第 6 档）一律不走朋友的——不花朋友额度、不占朋友那边的并发；只有朋友的算力时闲时的活先不做（IDLE_NO_SHARE）。
# 朋友那边的并发由中继排队（_gated），前台让路由调用方管。SHARE_OK 由 Agent 在每一轮开始时按回合来源设（share_scope），子 agent / handoff 继承发起它的那一轮
SHARE_ROLES = frozenset({"chat", "subagent", "tasks", "diagnostic"})  # compaction 不在：压缩整步（flush + 摘要）按后台来源规则，两步一致（P2-10）
SHARE_USER_ORIGINS = frozenset({"chat", "feed"})
# 沿用发起方的：子 agent、父轮结束后交回结果的 handoff。其余（主动、定时任务、工作流、钩子、灵感、待办自动续跑、点子执行、会话间投递 …）一律不用
SHARE_INHERIT_ORIGINS = frozenset({"subagent", "handoff"})
SHARE_OK: contextvars.ContextVar[bool | None] = contextvars.ContextVar("pam_share_ok", default=None)
# 这一轮开始的时间：兑换晚于它的共享来源这一轮不用（兑换前就在跑的长任务不会悄悄改走朋友的额度，S11）；子 agent / handoff 沿用发起方的
SHARE_SINCE: contextvars.ContextVar[float] = contextvars.ContextVar("pam_share_since", default=0.0)
# 自主多 Agent / 子任务 / 工作流作用域：沿 contextvars 自动透传到嵌套 kind_call / pipeline / llm.chat（付费防火墙硬闸）
AUTO_EXPANDED: contextvars.ContextVar[bool] = contextvars.ContextVar("pam_auto_expanded", default=False)
# 排队时告诉这一轮的会话（agent.status.note）：note({"ahead": n | None}) 开始 / 更新，note(None) 结束
WAIT_NOTE: contextvars.ContextVar[Callable[[dict | None], None] | None] = contextvars.ContextVar("pam_wait_note", default=None)
# 回复停在半截时自动续写的角色（policies/reply.toml cut_continue）：只管给人看的自由文本，管线 / 结构化输出 / models.test 不续
CUT_CONTINUE_ROLES = frozenset({"chat", "subagent"})
# 撞上下文超长（含静默超限）时（docs/design/context-budget.md §8.2）：聊天类角色有回合层兜底（强制压缩后重试），这一层记下上限就上抛 kind="context"；
# 来源测试（test）要的是引擎自己的回答，也直接上抛，不在这一层裁剪重试（否则引擎拒了之后重试被本地拒，报出来的就成了 Familiar 自己的计量）；
# 其余管线类角色（flush、compaction、feed、ideas …）没有回合层，仍在这一层按学到的上限裁剪后同一条路重试一次
CHAT_CONTEXT_ROLES = frozenset({"chat", "subagent", "tasks", "goals", "test", "diagnostic"})
# 学到的上限 = 撞超长那次请求 estimate_budget 的这个比例（token），与已有值取小
LEARNED_CTX_RATIO = 0.6
# 学到的上限落在 <data_dir>/<这个文件>：{"后端名|模型": token 上限}；LLMClient 只拿得到 cfg，没有库连接
LEARNED_CTX_FILE = "model_ctx_learned.json"
# 静默超限（pi 做法）：finish_reason == "length"、几乎没有输出、输入 token 达到生效窗口的这个比例
SILENT_OVERFLOW_INPUT_RATIO = 0.95
SILENT_OVERFLOW_MAX_OUTPUT_TOKENS = 4
log = logging.getLogger("pam.llm")


def share_scope(origin: str, note: Callable[[dict | None], None] | None = None) -> None:
    """一轮开始时调（在这一轮自己的 task 里）：用户发起的回合可以用共享来源，子 agent / handoff 沿用发起方的，其余回合默认不用。"""
    if origin in SHARE_USER_ORIGINS:
        SHARE_OK.set(True)
        SHARE_SINCE.set(time.time())
    elif origin not in SHARE_INHERIT_ORIGINS:
        SHARE_OK.set(False)
    set_wait_note(note)


def set_wait_note(note: Callable[[dict | None], None] | None) -> None:
    """设这一轮排队时告诉会话的回调（在这一轮自己的 task 里调；同 share_scope 里设的那个）。"""
    WAIT_NOTE.set(note)


@contextmanager
def auto_expanded_scope(enabled: bool = True):
    """把当前异步作用域标记为自主扩展（subagent / workflow / 无限模式多 Agent），嵌套调用自动走付费防火墙。"""
    tok = AUTO_EXPANDED.set(bool(enabled or AUTO_EXPANDED.get()))
    try:
        yield
    finally:
        AUTO_EXPANDED.reset(tok)


def share_allowed(role: str) -> bool:
    if role == "diagnostic":  # 用户主动发起的指定来源诊断：不要求后台分享授权
        return True
    return SHARE_OK.get() is not False and role in SHARE_ROLES


def idle_now() -> bool:
    """这次调用明确排在闲时档（管线 level(tier())、常驻目标那一圈 enter_turn(background="low")、历史回读…）。
    只认设过的档：没设档、按角色猜成后台的（端上点了按钮直接调的那类）不算，免得只有朋友算力的人点了没反应。"""
    p = turn_context.PRIORITY.get()
    return p is not None and p >= model_gate.IDLE


# 出处：nanoMuse nanomuse/llm/openai_chat.py 请求体积 debug 行（GPL-3.0-or-later，commit f86708a）
def request_size_line(body: dict) -> str:
    """「chat request: N bytes, M messages, K with images」：图片是 base64 内联的，413 时看它就知道是不是图撑大的。"""
    msgs = body.get("messages") or []
    imgs = sum(1 for m in msgs if isinstance(m.get("content"), list) and any(isinstance(p, dict) and p.get("type") == "image_url" for p in m["content"]))
    return f"chat request: {len(json.dumps(body, ensure_ascii=False, default=str).encode())} bytes, {len(msgs)} messages, {imgs} with images"


SMALL_WINDOW_MAX_TOKENS = 49152  # 与提示词 / 工具 schema 小窗口裁剪同一档：<=48K 才启用工具结果与参数降级


def _merge_wire_content(first: Any, second: Any) -> Any:
    """合并相邻同角色消息的 content：两边都是字符串时拼字符串，任一边是多段 list 时保持多段结构。"""
    if isinstance(first, str) and isinstance(second, str):
        if not first:
            return second
        if not second:
            return first
        return first + "\n\n" + second

    def parts(content: Any) -> list[Any]:
        if isinstance(content, str):
            return [{"type": "text", "text": content}] if content else []
        if isinstance(content, list):
            return [dict(part) if isinstance(part, dict) else part for part in content]
        if content is None:
            return []
        return [{"type": "text", "text": str(content)}]

    merged: list[Any] = []
    for part in parts(first) + parts(second):
        if (merged and isinstance(part, dict) and part.get("type") == "text"
                and isinstance(merged[-1], dict) and merged[-1].get("type") == "text"):
            prev = merged[-1]
            prev_text = str(prev.get("text") or "")
            text = str(part.get("text") or "")
            merged[-1] = {**prev, "text": prev_text + ("\n\n" if prev_text and text else "") + text}
        else:
            merged.append(part)
    return merged


def _has_tool_calls(message: dict) -> bool:
    calls = message.get("tool_calls")
    if not calls:
        return False
    if isinstance(calls, str):
        try:
            calls = json.loads(calls)
        except ValueError:
            return True
    return bool(calls)


def coalesce_wire_roles(messages: list[dict]) -> list[dict]:
    """严格角色服务商（supports_consecutive_user=false）的最终线上规范化：
    相邻 user 合并成一条（字符串 / 多段内容都保留）；相邻且都不带 tool_calls 的 assistant 合并成一条。
    任何带 tool_calls 的 assistant 都不合并，工具调用与紧跟的 tool 结果配对保持不变；不改入参。"""
    out: list[dict] = []
    for message in messages:
        if not isinstance(message, dict):
            out.append(message)
            continue
        role = message.get("role")
        if out and isinstance(out[-1], dict) and out[-1].get("role") == role:
            prev = out[-1]
            if role == "user":
                out[-1] = {**prev, "content": _merge_wire_content(prev.get("content"), message.get("content"))}
                continue
            if role == "assistant" and not _has_tool_calls(prev) and not _has_tool_calls(message):
                out[-1] = {**prev, "content": _merge_wire_content(prev.get("content"), message.get("content"))}
                continue
        out.append(message)
    return out


class LLMError(Exception):
    def __init__(self, msg: str, status: int | None = None, kind: str | None = None, host: str = "", proxied: bool = False):
        super().__init__(msg)
        self.status = status
        self.cool: float | None = None  # Provider.cool 给的冷却秒数（共享算力来源）：有值就冷却这条路、立即换下一个
        self.kind = kind or classify(status, msg)  # pam.model_errors 的类型：connect / proxy / auth / quota / region …
        self.host = host  # 出错的服务商域名（给用户的说明里用；不含路径和 key）
        self.proxied = proxied  # 这次请求经了出口代理
        self.foreign = bool(host) and not egress.is_direct_host(host)  # 海外服务商：连不上时提示配出口代理
        # paid_fallback_needs_ok：主力来源都不可用、后面只剩用户付费来源时带上
        self.paid_source: dict | None = None  # 被拦下的第一个付费来源 {id, name}
        self.primary: dict | None = None  # 主力（顺序里第一个免费来源）{id, name}
        self.inner: BaseException | None = None  # 主力那边的原始错误（说明里讲主力出了什么问题）
        self.blocked: bool = False  # 已形成明确来源阻塞：外层整次调用重试不再把失败链重跑一遍
        self.result_unknown: bool = False  # 上游模型请求已启动、但租约丢失，不能自动重试或换来源


# 这一轮是不是用户在前台等着的对话回合（Agent.run_turn 设）：付费来源被拦下时，前台在失败说明里问，后台（定时任务、记忆整理…）在主聊天里提示一次
FOREGROUND: contextvars.ContextVar[bool] = contextvars.ContextVar("pam_llm_foreground", default=False)


@contextlib.contextmanager
def foreground(on: bool) -> Iterator[None]:
    """这一段里（含期间派生的 task）按前台 / 非前台算：Agent.run_turn 建回合 task 时设，出来还原。"""
    tok = FOREGROUND.set(on)
    try:
        yield
    finally:
        FOREGROUND.reset(tok)


def is_foreground() -> bool:
    return FOREGROUND.get()


def _transport_err(prov, e: BaseException, proxy: str | None) -> LLMError:
    """httpx 传输层异常 → LLMError：代理本身连不上记 proxy，其余按异常类型分（connect / timeout / network）。"""
    host = egress.host_of(prov.base_url)
    name = type(e).__name__
    kind = None
    if isinstance(e, httpx.ProxyError):
        kind = "connect"  # 代理连上了，代理那头连不上服务商（SOCKS 回连接失败 / CONNECT 回非 200）
    elif isinstance(e, httpx.ConnectError | httpx.ConnectTimeout):
        kind = "proxy" if proxy else "connect"  # 经代理时 TCP 只连代理本身：连不上就是代理没起 / 隧道断了
    msg = f"{prov.name} 连不上：{name}" if kind in ("connect", "proxy") else name
    if proxy:
        msg += f"（经出口代理 {egress.redact(proxy)}）"
    return LLMError(msg, None, kind, host, bool(proxy))


_REASON_KIND = {
    "network": "network", "upstream": "upstream", "auth": "auth", "forbidden": "forbidden", "quota": "quota",
    "rate": "rate", "owner_offline": "share_offline", "relay_down": "share_relay_down", "busy": "share_busy",
    "daily_limit": "share_daily", "device_daily_limit": "share_daily", "total_limit": "share_total",
    "owner_limit": "share_owner_busy", "owner_error": "share_owner_error", "invalid_token": "share_invalid",
    "revoked": "share_revoked", "kicked": "share_kicked", "expired": "share_expired", "vision": "vision",
    "credential_unreadable": "credential_unreadable", "credential_missing": "credential_missing",
    "module_off": "share_module_off", "disabled": "source_gone", "not_available": "source_gone",
    "probing": "sources_unavailable",
}


def reason_error_kind(reason: str | None) -> str:
    return _REASON_KIND.get(str(reason or ""), "unknown")



@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str

    def args(self) -> dict:
        try:
            v = json.loads(self.arguments or "{}")
            return v if isinstance(v, dict) else {"_value": v}
        except json.JSONDecodeError:
            return {"_raw": self.arguments}


@dataclass
class LLMResult:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    model: str = ""
    usage: dict = field(default_factory=dict)
    # 单次实际模型请求的上下文占用（续写时各次请求各自覆盖，不与 usage 的累计计费用量混在一起）
    context_usage: dict = field(default_factory=dict)
    finish_reason: str | None = None
    provider: str = ""
    from_reasoning: bool = False  # content 为空、正文是拿 reasoning_content 顶上的（没关 thinking 的信号，models.test 用）
    fallback_from: tuple[str, str | None] | None = None  # 排在前面的共享来源没用上、换了别的来源答：(provider 名, 中继错误码或 None=冷却中)，聊天里注明（S13）
    reasoning: str = ""  # 这次的思考全文（reasoning_content / reasoning / 正文里的 <think>）：只给人看，不回填进上下文
    request_id: str = field(default_factory=lambda: secrets.token_hex(16))  # 本地请求身份，不依赖来源的工具编号


class StreamAccumulator:
    """拼接 SSE chunk：content 增量、tool_calls 按 index 拼参数并按 id 去重（retro R7），
    接受 choices=[] 的 usage-only 尾帧（retro E5）。"""

    def __init__(self):
        self.request_id = secrets.token_hex(16)
        self.text = ""
        self.reasoning = ""  # reasoning 模型的 reasoning_content；content 全空时兜底用
        self.r_added = ""  # 上一个 chunk 新增的思考（推给端）
        self.c_added = False  # 上一个 chunk 带了工具调用增量（思考到此结束）
        self.model = ""
        self.usage: dict = {}
        self.finish_reason: str | None = None
        self._calls: dict[int, dict] = {}
        self._id_to_index: dict[str, int] = {}
        self._raw_index_of: dict[str, int | None] = {}
        self._alias: dict[int, int] = {}
        self._dup: set[int] = set()
        self._last_tool_idx: int | None = None

    def feed(self, chunk: dict) -> str:
        """返回本 chunk 新增的文本。"""
        if chunk.get("model"):
            self.model = chunk["model"]
        if chunk.get("usage"):
            self.usage = chunk["usage"]
        added = ""
        self.r_added, self.c_added = "", False
        for ch in chunk.get("choices") or []:
            delta = ch.get("delta") or ch.get("message") or {}
            c = delta.get("content")
            if isinstance(c, str) and c:
                self.text += c
                added += c
            rc = delta.get("reasoning_content") or delta.get("reasoning")
            if isinstance(rc, str) and rc:
                self.reasoning += rc
                self.r_added += rc
            for tc in delta.get("tool_calls") or []:
                self.c_added = True
                self._feed_tool(tc)
            if ch.get("finish_reason"):
                self.finish_reason = ch["finish_reason"]
        return added

    def _feed_tool(self, tc: dict) -> None:
        raw_index = tc.get("index")
        has_index = isinstance(raw_index, int) and not isinstance(raw_index, bool)
        fn = tc.get("function") or {}
        tid = tc.get("id")
        routed_by_id = False
        if tid and tid in self._id_to_index:
            # 同一 index 交错/复用（并行调用都写 index=0，或多个调用 id 共用一个 index 轮换增量）：
            # 带 call id 的增量永远优先按 id 路由，避免参数拼到别的工具调用上。
            known_idx = self._id_to_index[tid]
            original_raw = self._raw_index_of.get(tid)
            if has_index and original_raw is not None and raw_index != original_raw:
                if raw_index not in self._alias:
                    self._alias[raw_index] = known_idx
                self._dup.add(raw_index)
                return
            idx = known_idx
            raw = raw_index if has_index else idx
            routed_by_id = True
        elif has_index:
            idx = raw = raw_index
        else:
            # 有的上游完全不发 index（或发 null）：按 id / 已有调用状态推断归属，绝不把 None 塞进 _calls 让 sorted() 崩掉
            if tid:
                idx = len(self._calls)
            elif fn.get("name"):
                last = self._last_tool_idx
                prev = self._calls.get(last, {}) if last is not None else {}
                if last is not None and prev.get("name") and _complete_json(prev.get("arguments", "")):
                    idx = len(self._calls)
                elif last is not None:
                    idx = last
                else:
                    idx = len(self._calls)
            else:
                idx = self._last_tool_idx if self._last_tool_idx is not None else 0
            raw = idx
        if not routed_by_id and idx in self._alias:
            idx = self._alias[idx]
        if idx in self._dup:
            return
        held = self._calls.get(idx)
        if tid and held and held["id"] and held["id"] != tid:
            # 另一个 id 占着这个 index（有的上游并行调用每个都写 index=0）：这是新的一个调用，不拼到前一个里；
            # 之后没带 id 的增量归给它（同一 index 的调用是一个接一个流出来的）
            idx = max(self._calls) + 1
            self._alias[raw] = idx
        slot = self._calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
        if tid:
            slot["id"] = tid
            self._id_to_index[tid] = idx
            self._raw_index_of[tid] = raw_index if has_index else None
        if fn.get("name"):
            # 有的上游一次给全名，有的分段；全名重复出现时不重复拼
            if not slot["name"] or not slot["name"].endswith(fn["name"]):
                slot["name"] += fn["name"]
        args = fn.get("arguments")
        if isinstance(args, dict):
            slot["arguments"] = json.dumps(args, ensure_ascii=False)
        elif isinstance(args, str):
            if args and slot["arguments"] and _complete_json(slot["arguments"]) and args == slot["arguments"]:
                self._last_tool_idx = idx
                return  # 整段参数被重复发了一次
            slot["arguments"] += args
        self._last_tool_idx = idx

    def reasoning_fallback(self) -> str:
        """content 为 null/空、没有工具调用、但有 reasoning_content：把 reasoning 当正文（Qwen 未关 thinking 时会这样）。"""
        if self.text.strip() or not self.reasoning.strip() or any(s["name"] for s in self._calls.values()):
            return ""
        self.text = self.reasoning.strip()
        return self.text

    def result(self) -> LLMResult:
        calls = []
        for i in sorted(self._calls):
            s = self._calls[i]
            if not s["name"]:
                continue
            calls.append(ToolCall(id=s["id"] or f"call_{i}", name=s["name"], arguments=s["arguments"] or "{}"))
        return LLMResult(text=self.text, tool_calls=calls, model=self.model, usage=self.usage, finish_reason=self.finish_reason,
                         request_id=self.request_id)


# 元叙述句段：以拉丁字母为主，且带第一人称 / 指称用户（"I'll draft…", "The user wants…", "Let me…"）
_PERSONAL = re.compile(r"\b(?:I|I'm|I'll|I've|I'd|me|my|let me|let's|we|the user|user's)\b", re.I)
_LATIN = re.compile(r"[A-Za-z]")
_CJKCH = re.compile(r"[一-鿿぀-ヿ가-힯]")
_SEG = re.compile(r"[.!?。！？](?=\s|$|[一-鿿])\s*|\n+")


def _latin_seg(seg: str) -> bool:
    lat, cjk = len(_LATIN.findall(seg)), len(_CJKCH.findall(seg))
    return lat >= 12 and lat >= 2 * cjk


class MetaFilter:
    """缓冲回复开头的英文为主的句段（不放行），直到出现中文为主的正文句段：
    - 被缓冲的句段里有第一人称 / 指称用户（"I'll draft…", "The user wants…"）→ 整体当元叙述丢掉，正文放行；否则一起放行。
    - 流结束还没出现中文正文：有工具调用且含第一人称 → 丢掉；否则（纯英文对话）原样保留。"""

    LIMIT = 6000

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self.buf = ""
        self.held = ""
        self.decided = not enabled
        self.out = ""

    def feed(self, chunk: str) -> str:
        if self.decided:
            self.out += chunk
            return chunk
        self.buf += chunk
        return self._try()

    def _release(self, text: str) -> str:
        self.decided = True
        self.out += text
        return text

    def _body(self) -> str:
        text = self.buf
        self.buf = ""
        if _PERSONAL.search(self.held):
            text = text.lstrip()
        else:
            text = self.held + text
        self.held = ""
        return self._release(text)

    def _try(self) -> str:
        # ATEM 通道头可能跨片。分句前检查完整开头，连同思考段原样交给 InlineCalls。
        prefix = self.held + self.buf
        if len(prefix) > self.LIMIT or _ATEM_HEADER.match(prefix):
            self.buf = self.held = ""
            return self._release(prefix)
        while True:
            m = _SEG.search(self.buf)
            head = self.buf.lstrip()
            if not m:
                if head and not _LATIN.match(head):  # 正文以中文 / 符号开头
                    return self._body()
                return ""
            seg = self.buf[: m.end()]
            if not seg.strip() or _latin_seg(seg):
                self.held += seg
                self.buf = self.buf[m.end():]
                continue
            return self._body()

    def finish(self, has_tool_calls: bool) -> str:
        if self.decided:
            return ""
        self.decided = True
        rest = self.held + self.buf
        if self.buf.strip() and not _latin_seg(self.buf):
            text = self.buf.lstrip() if _PERSONAL.search(self.held) else rest
        else:
            text = "" if (has_tool_calls and _PERSONAL.search(rest)) else rest
        self.out += text
        self.buf = self.held = ""
        return text


def _chunk_error(chunk: dict, prov, token: str | None) -> LLMError | None:
    """流里（或整块返回里）的 {"error": …} 帧 → LLMError；不是错误帧返回 None。流和非流两条路共用，免得一条路认、另一条把错误当空回复。"""
    if "error" not in chunk or chunk.get("choices"):
        return None
    from .model_sources import scrub

    err = scrub(str(chunk["error"]), token or "")
    # Strata 的 response_format 输出没过上游 JSON 校验：同样的请求重发多半一样，交给调用方降级（422 不在 RETRYABLE）
    e = LLMError(f"stream error: {err[:300]}", 422 if "structured_output_failed" in err else 502)
    if prov is not None and prov.cool:  # 共享算力：流里的 revoked / kicked / 额度用完
        e.cool = prov.cool(e.status, json.dumps(chunk, ensure_ascii=False))
    return e


def _reply_json(text: str) -> Any:
    """chat_json 的解析：先 llm_json.extract；取不到按 json.loads 抛 ValueError（parse_with_retry 靠它把错误信息带进重问提示），整段是标量 / null 的返回那个值。"""
    v = llm_json.extract(text)
    if v is not None:
        return v
    return json.loads((text or "").strip())


def _complete_json(s: str) -> bool:
    try:
        json.loads(s)
        return True
    except json.JSONDecodeError:
        return False


def _result_text(res: "LLMResult") -> str:
    """这次回复实际输出的文字（正文 + 工具调用参数）：上游没给用量时估输出用。"""
    return (res.text or "") + "".join(f"{c.name}{c.arguments}" for c in (res.tool_calls or []))


def _stamp_usage(res: "LLMResult", model: str) -> None:
    """回合层把 usage 写进助手消息 meta.usage 做上下文计量（context-budget.md §5.2）：prompt_tokens / completion_tokens 用上游回报的原值
    （不拿估算顶替，engine_probe 按回报校准），另记这次实际用的模型标识（换了模型分词器不同，回报不能沿用）。
    LLMResult.model 是上游回包里的名字（可能是改写后的上游模型名），usage["model"] 是 Core 这边的模型标识。"""
    res.usage = {**(res.usage or {}), "model": model}


_USAGE_DETAILS_SCHEMA = "pam.usage-details/1"
_CACHE_READ_PATHS = (
    ("prompt_tokens_details", "cached_tokens"),
    ("input_tokens_details", "cached_tokens"),
    ("prompt_cache_hit_tokens",),
)


def _cache_usage_meta(usage: dict | None) -> dict[str, Any]:
    """从一次上游回包里摘出缓存读的必要证据，供 usage 表落盘。

    只认已明确是「命中量」的字段；OpenAI/DeepSeek 类响应的 `prompt_tokens` 是含缓存读的总输入。
    不保存完整回包，只保存规范化口径、来源字段名与冲突状态。明确的 0 保留；多个同义字段值不同、
    负值/布尔/非整数、含读口径下 cached > prompt、或无法确认 prompt 总量时，cached 列留 NULL，
    明细只记冲突。没有命中字段时不写明细。缓存写不在本次抓取范围，列保持 NULL。
    """
    empty = {"cached_input_tokens": None, "cache_write_tokens": None, "usage_details_json": None}
    if not isinstance(usage, dict):
        return empty
    fields: list[str] = []
    values: list[int] = []
    malformed = False
    for path in _CACHE_READ_PATHS:
        node: Any = usage
        present = True
        bad_shape = False
        for key in path:
            if not isinstance(node, dict):
                # 外层明细字段存在但不是对象（如 prompt_tokens_details="bad"）：也是坏证据，不能当没看见。
                malformed = True
                bad_shape = True
                present = False
                break
            if key not in node:
                present = False
                break
            node = node[key]
        if not present or node is None:
            if bad_shape:
                fields.append(".".join(path))
            continue
        fields.append(".".join(path))
        if type(node) is int and node >= 0:
            values.append(node)
        else:
            malformed = True
    if not fields:
        return empty
    # 一个合法别名 + 一个非法别名同样是证据冲突；值为 null 的占位不当作上报。
    prompt = usage.get("prompt_tokens")
    prompt_ok = type(prompt) is int and prompt >= 0
    consistent = bool(values) and not malformed and len(set(values)) == 1
    fits_prompt = consistent and prompt_ok and values[0] <= prompt
    if not (consistent and fits_prompt):
        details = {
            "schema": _USAGE_DETAILS_SCHEMA,
            "cache_in_input": None,
            "reported": [],
            "derived": [],
            "conflicts": ["cached_input"],
            "source_fields": fields,
        }
        return {**empty, "usage_details_json": json.dumps(details, ensure_ascii=False, sort_keys=True, separators=(",", ":"))}
    details = {
        "schema": _USAGE_DETAILS_SCHEMA,
        "cache_in_input": True,
        "reported": ["cached_input"],
        "derived": [],
        "conflicts": [],
        "source_fields": fields,
    }
    return {
        "cached_input_tokens": values[0],
        "cache_write_tokens": None,
        "usage_details_json": json.dumps(details, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
    }


def _timing(att: dict) -> dict:
    """这一次上游尝试的用时（毫秒）：dur_ms = 进模型门后发出请求到现在，ttft_ms = 到上游第一块数据（model_gate.first_token 记的那个时刻）；没收到首字 = None。"""
    t0, e = att.get("t0"), att.get("e")
    if t0 is None:
        return {}
    now = (e.clk if e is not None else time.monotonic)()
    ttft = None if e is None or e.first_at is None else max(0, round((e.first_at - t0) * 1000))
    return {"ttft_ms": ttft, "dur_ms": max(round((now - t0) * 1000), ttft or 0)}


def _deny_cloud_images() -> bool:
    """没拿到调用方的图片外发授权时：非 OWN 来源不能收到原图（OWN 本地/平台来源由 request_plan 放行）。"""
    return False


def _allow_test_cloud_images() -> bool:
    """诊断 / 测试角色是用户主动发起的来源自检（请求只带合成测试图），边界显式放行。"""
    return True


def _only_synthetic_probe_images(messages: list[dict]) -> bool:
    """诊断/测试角色只在消息里确实只带自检合成图时免回调，普通用户真实图片仍须显式图片外发授权。"""
    from .model_sources import test_image
    from .vision_route import image_urls

    urls = image_urls(messages)
    if not urls:
        return False
    probe = test_image()
    return all(url == probe for url in urls)


class NullImages:
    """没有看图适配时（测试、脚本）：消息原样发。"""

    async def prepare(self, messages: list[dict], model: str, context: dict | None = None) -> list[dict]:
        return messages

    def failed(self, model: str, messages: list[dict], err: BaseException) -> None:
        return None


class NullSources:
    """没有来源管理时的默认端口（SourcePolicy）：什么都不同步、没有付费来源、没有朋友共享。"""

    managed = False

    def __init__(self) -> None:
        self.images = NullImages()

    def sync(self, force: bool = False) -> None:
        return None

    def source_info(self, model: str) -> dict | None:
        return None

    def paid_policy(self) -> str:
        return "ask"  # B10 C37：与 ModelSources 同口径，没有来源簿时也不默认放行付费

    def on_paid_block(self, err: BaseException, role: str = "chat") -> None:
        return None

    def lost_share(self, model: str) -> dict | None:
        return None

    def on_share_lost_bg(self, lost: dict, err: BaseException) -> None:
        return None

    def ctx_chars(self, model: str) -> int:
        return 0

    def call_identity(self, prov, model: str) -> dict | None:
        return None

    def rebind_call_identity(self, identity: dict, *, allow_user_key_change: bool = False) -> dict | None:
        return None

    def provider_identities(self) -> dict[str, str]:
        return {}

    def paid_backup(self, model: str) -> bool:
        return False

    def source_order(self) -> list[dict]:
        return []

    def observe_health(self, prov, model: str, event: str) -> None:
        return None

    def platform_chat_target(self, save: dict | None = None) -> dict | None:
        return None


class NullUsage:
    """没有记账时的默认端口（UsageSink）：不记，后台候选原样放行。"""

    def record(self, source: str, kind: str, model: str, usage: dict | None, bg: bool, preempted: bool = False, **meta: Any) -> int | None:
        return None

    def bg_filter(self, models: list[str]) -> tuple[list[str], str | None, str | None]:
        return models, None, None


class LLMClient:
    def __init__(self, cfg: Config, transport: httpx.AsyncBaseTransport | None = None, *, sources: SourcePolicy | None = None,
                 usage: UsageSink | None = None, gate: model_gate.ModelGate | None = None):
        """sources / usage / gate 构造时给齐（X30，不再事后赋值）：来源策略（pam.model_sources）、用量去向（pam.bg_paid / background）、模型门。
        不给就用什么都不做的默认实现 / 自建一个门：构造完即可用。"""
        self.cfg = cfg
        self._transport = transport
        self.sources: SourcePolicy = sources if sources is not None else NullSources()
        self.usage: UsageSink = usage if usage is not None else NullUsage()
        self.gate = gate if gate is not None else model_gate.ModelGate()  # 模型门：按后端记名额、按档排队、出错整个后端一起退避（pam.model_gate）
        self._down: dict[str, float] = {}  # provider / provider|模型 -> 冷却到期（monotonic）
        self.down_why: dict[str, str] = {}  # 同样的键 -> 冷却原因
        self.health = RuntimeHealth(self._down, self.down_why)
        self._generation = ""
        self._provider_identities: dict[str, str] | None = None
        self._call_prefix = secrets.token_hex(4)
        self._call_seq = 0
        self._served_generation: dict[str, str] = {}
        self._ctx_learned: dict[str, int] = self._load_learned_ctx()  # 「后端名|模型」-> 撞过「上下文超长」后学到的上限（token，落在 LEARNED_CTX_FILE）
        self._ctx_lock = threading.Lock()
        self._caps_cache: dict[str, dict[str, bool]] = {}
        self._caps_generation: str | None = None
        self._caps_pref_sig: tuple | None = None
        self._caps_fn_key: object | None = None
        self._caps_source_raw: str | None = None
        self._pools: dict[str | None, tuple[Any, httpx.AsyncClient]] = {}  # 代理 URL（None = 直连）-> (事件循环, 连接池)
        self._rtt: dict[str, float] = {}  # provider -> 最近探测延迟（秒，inf = 探测失败）
        self._probed: dict[tuple, float] = {}  # provider 组 -> 上次探测时刻
        self._probing: asyncio.Task | None = None
        self._bg: set[asyncio.Task] = set()  # 发出去不等的共享取消（_share_cancel），留着引用免得被回收
        self.served: dict[str, tuple[str, str, float]] = {}  # role -> (模型/别名, provider, 时刻)：设置 › 模型 显示「正在使用」（本类自己记，不是接线）
        self._generation = self.config_generation()
        snap = getattr(self.sources, "provider_identities", None)
        if callable(snap):
            try:
                self._provider_identities = dict(snap() or {})
            except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):  # 来源尚未装配好
                self._provider_identities = None

    def _provider_caps(self, model: str) -> dict[str, bool]:
        """当前来源 / 模型的对话协议能力（与 Agent 同一口径）：读来源声明与配置偏好，不看 model_options。"""
        pref = getattr(self.cfg, "system_fold_pref", None) or {}
        try:
            pref_sig = tuple(sorted((str(k), bool(v)) for k, v in pref.items())) if isinstance(pref, dict) else ()
        except (AttributeError, TypeError, ValueError):
            pref_sig = ()
        generation = self._generation
        fn = getattr(self.sources, "chat_provider_caps", None)
        fn_key = getattr(fn, "__func__", fn)
        raw_source = getattr(self.sources, "_raw", None)
        raw_changed = isinstance(raw_source, str) and raw_source != self._caps_source_raw
        if generation != self._caps_generation or pref_sig != self._caps_pref_sig or fn_key is not self._caps_fn_key or raw_changed:
            self._caps_cache.clear()
            self._caps_generation = generation
            self._caps_pref_sig = pref_sig
            self._caps_fn_key = fn_key
            self._caps_source_raw = raw_source if isinstance(raw_source, str) else None
        cached = self._caps_cache.get(model)
        if cached is not None:
            return dict(cached)
        if callable(fn):
            try:
                caps = fn(model)
                if isinstance(caps, dict):
                    out = {"supports_system": True, "supports_consecutive_user": True, **caps}
                    self._caps_cache[model] = dict(out)
                    return out
            except (ImportError, AttributeError, TypeError, ValueError, KeyError, RuntimeError):
                pass
        # 没有来源管理（测试 / 脚本）时按配置偏好判定；连续 user 能力只来自来源声明，默认支持。
        try:
            pref = getattr(self.cfg, "system_fold_pref", None) or {}
            key = thinking.pref_key(model)
            folded = bool(pref.get(key, pref.get(model))) if isinstance(pref, dict) else False
        except (AttributeError, TypeError, ValueError, KeyError, RuntimeError):
            folded = False
        out = {"supports_system": not folded, "supports_consecutive_user": True}
        self._caps_cache[model] = dict(out)
        return out

    def _client(self, proxy: str | None = None) -> httpx.AsyncClient:
        """共享连接池（keep-alive）：agent 工具循环一轮多次调模型，复用连接省掉每次的 TCP（+SSH channel）建连。按事件循环、按出口代理缓存。"""
        loop = asyncio.get_running_loop()
        got = self._pools.get(proxy)
        if got and got[0] is loop and not got[1].is_closed:
            return got[1]
        if got:
            self._retire(got)  # 事件循环换了（测试、脚本里常见）：旧池不能留着漏连接
        timeout = httpx.Timeout(self.cfg.read_timeout_s, connect=self.cfg.connect_timeout_s)
        limits = httpx.Limits(max_connections=max(1, int(model_gate.pol("http_pool", 32))), max_keepalive_connections=8, keepalive_expiry=60)
        # 不继承系统代理（retro E12）：出口代理只来自配置；测试注入的 transport 优先（这时不经代理）
        c = httpx.AsyncClient(timeout=timeout, limits=limits, trust_env=False, transport=self._transport,
                              proxy=proxy if self._transport is None else None)
        self._pools[proxy] = (loop, c)
        return c

    @staticmethod
    def _retire(old: tuple[Any, httpx.AsyncClient]) -> None:
        """换掉旧的连接池前把它关了：关闭必须在它自己的事件循环里跑；那个循环已经关了，连接随它一起没了，没什么可关。"""
        loop0, c0 = old
        if c0.is_closed or loop0.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(c0.aclose(), loop0)
        except RuntimeError:  # 循环正好在这时关了
            pass

    def proxy_of(self, prov) -> str | None:
        return egress.proxy_for(self.cfg, prov)

    def http(self, prov) -> httpx.AsyncClient:
        """这个来源的共享连接池（按它的出口代理）：给 /models 探测、引擎自检这类直接发 HTTP 的调用方，不用摸私有成员。"""
        return self._client(self.proxy_of(prov))

    async def embeddings(self, prov, model: str, texts: list[str]) -> httpx.Response:
        """POST <base_url>/embeddings（带这个来源的 key、走它的出口代理）；过不过模型门由调用方包（memory._embed）。"""
        tok = prov.read_token()
        return await self.http(prov).post(f"{prov.base_url}/embeddings", json={"model": model, "input": texts},
                                          headers={"Authorization": f"Bearer {tok}"} if tok else {})

    def clone_for_test(self, cfg: Config, *, usage: UsageSink | None = None, sources: SourcePolicy | None = None) -> "LLMClient":
        """来源「测试」用的客户端：自己的配置（只含被测目标），共享同一个模型门与传输层；记账出口由调用方显式传入。"""
        clone_cfg = replace(cfg, read_timeout_s=min(cfg.read_timeout_s, cfg.total_timeout_s),
                            first_token_timeout_s=min(cfg.first_token_timeout_s, cfg.total_timeout_s))
        return LLMClient(clone_cfg, transport=self._transport, gate=self.gate, usage=usage, sources=sources)

    async def aclose(self) -> None:
        pools, self._pools = self._pools, {}
        for _, c in pools.values():
            if not c.is_closed:
                await c.aclose()

    # ---------- 多路径：并发探测同一模型的各条路，按实测延迟排序 ----------
    async def _probe_one(self, prov) -> None:
        headers = {}
        token = prov.read_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        t0 = time.monotonic()
        try:
            r = await self._client(self.proxy_of(prov)).get(f"{prov.base_url}/models", headers=headers, timeout=self.cfg.probe_timeout_s)
            ok = r.status_code < 500
        except (httpx.HTTPError, httpx.InvalidURL, AttributeError, OSError, RuntimeError, TypeError, ValueError):  # 探测失败不影响正式请求
            ok = False
        # 探测不通只排到最后，不进冷却：慢路（heyi→daheng 的 18098 走 DERP，/models 常要 2–15 s）探测超时不等于不能用，
        # 进冷却会让本机 Strata 被停时无路可切（11-05 那 10 次「均失败：ReadError」就是这样，18098 一次没试）
        self._rtt[prov.name] = (time.monotonic() - t0) if ok else float("inf")

    async def _probe(self, provs: list) -> None:
        self._probed[tuple(p.name for p in provs)] = time.monotonic()
        await asyncio.gather(*(self._probe_one(p) for p in provs), return_exceptions=True)

    async def rank(self, provs: list) -> list:
        """多条路时按探测延迟排序（同为未知时保持配置顺序）。从没探过：等这一次并发探测（受 probe_timeout_s 限制）；
        过期：后台刷新，本次用旧结果。只有一条路或 probe_ttl_s<=0 时不探测。"""
        if len(provs) < 2 or self.cfg.probe_ttl_s <= 0:
            return provs
        key = tuple(p.name for p in provs)
        at = self._probed.get(key)
        if at is None:
            await self._probe(provs)
        elif time.monotonic() - at > self.cfg.probe_ttl_s and not (self._probing and not self._probing.done()):
            self._probing = asyncio.ensure_future(self._probe(provs))
        order = {p.name: i for i, p in enumerate(provs)}

        def key(p):  # 不通的排最后；延迟按 50 ms 分档（档内保持配置顺序，避免为几毫秒抖动来回换路）
            r = self._rtt.get(p.name, 0.0)
            return (r == float("inf"), 0 if r == float("inf") else int(r / 0.05), order[p.name])
        return sorted(provs, key=key)

    def config_generation(self) -> str:
        """当前生效后端配置的代次：改地址 / 凭据 / 模型映射会换代；单纯调整顺序不换代。"""
        fn = getattr(self.sources, "generation", None)
        if callable(fn):
            try:
                return str(fn() or "")
            except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):  # 来源尚未装配好时退回配置指纹
                pass
        parts: list[str] = []
        for p in self.cfg.providers:
            token = p.token_file
            try:
                stamp = f"{token.stat().st_mtime_ns}:{token.stat().st_size}" if token and token.is_file() else ""
            except OSError:
                stamp = ""
            parts.append("|".join((p.name, p.base_url, ",".join(p.models),
                                   ",".join(f"{k}={v}" for k, v in sorted(p.upstream.items())),
                                   p.proxy, str(bool(p.user)), str(bool(p.sign)), stamp)))
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]

    def _maybe_generation(self) -> str:
        """同步后检查配置代次；只按实际变化的来源 / Provider 路径失效对应冷却（重排不清，替换一条分享不清别的 LAN）。"""
        gen = self.config_generation()
        if gen and gen != self._generation:
            self._caps_cache.clear()
            self._caps_generation = None
            snap_fn = getattr(self.sources, "provider_identities", None)
            cur = None
            if callable(snap_fn):
                try:
                    cur = dict(snap_fn() or {})
                except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):  # 来源尚未装配好时退回全清
                    cur = None
            if cur is None or self._provider_identities is None:
                self._down.clear()
                self.down_why.clear()
                self.health.meta.clear()
            else:
                changed = {name for name in set(self._provider_identities) | set(cur)
                           if self._provider_identities.get(name) != cur.get(name)}
                self.health.invalidate(changed)
            self._provider_identities = cur
            self._generation = gen
        return self._generation

    def _new_call_owner(self) -> str:
        self._call_seq += 1
        return f"{self._call_prefix}:{self._call_seq}"

    def _basic_identity(self, prov, mdl: str) -> dict:
        name = str(getattr(prov, "name", "") or "")
        endpoint = str(getattr(prov, "base_url", "") or "").strip().rstrip("/")
        alias = str(mdl or "")
        wire = prov.upstream_model(alias) if hasattr(prov, "upstream_model") else alias
        structure = hashlib.sha256(json.dumps({"name": name, "endpoint": endpoint, "alias": alias, "wire": wire,
                                               "user": bool(getattr(prov, "user", False)),
                                               "sign": bool(getattr(prov, "sign", None))},
                                              sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
        stamp = ""
        tf = getattr(prov, "token_file", None)
        try:
            if tf is not None and tf.is_file():
                st = tf.stat()
                stamp = f"{st.st_mtime_ns}:{st.st_size}"
        except OSError:
            stamp = ""
        version = hashlib.sha256(json.dumps({"structure": structure, "stamp": stamp,
                                              "upstream": sorted((str(k), str(v)) for k, v in (getattr(prov, "upstream", {}) or {}).items()),
                                              "models": sorted(str(x) for x in (getattr(prov, "models", []) or []))},
                                             sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]
        sid = name.rsplit("#", 1)[-1] if name.startswith(("user:", "share:")) and "#" in name else "platform"
        return {"provider": name, "model": alias, "source_id": sid,
                "kind": "share" if getattr(prov, "sign", None) else ("user" if getattr(prov, "user", False) else "platform"),
                "structure": structure, "version": version, "_policy": False}

    def _call_identity(self, prov, mdl: str) -> dict:
        fn = getattr(self.sources, "call_identity", None)
        if callable(fn):
            try:
                got = fn(prov, mdl)
            except (AttributeError, KeyError, NotImplementedError, OSError, RuntimeError, TypeError, ValueError):  # 来源实现没有该方法 / 假端口：改用基础身份
                got = None
            if isinstance(got, dict) and got.get("provider") and got.get("version"):
                out = dict(got)
                out["_policy"] = True
                return out
        return self._basic_identity(prov, mdl)

    def _identity_current(self, identity: dict | None, *, allow_user_key_change: bool = False) -> dict | None:
        """当前配置是否仍对应这次调用的来源身份；返回当前身份（用户仅换 key 时可更新到新凭据）。"""
        if not isinstance(identity, dict) or not identity.get("provider"):
            return None
        if identity.get("_frozen"):
            allow_user_key_change = False
        if identity.get("_policy") and getattr(self.sources, "managed", False):
            fn = getattr(self.sources, "rebind_call_identity", None)
            if callable(fn):
                try:
                    cur = fn(identity, allow_user_key_change=allow_user_key_change)
                except (AttributeError, KeyError, NotImplementedError, OSError, RuntimeError, TypeError, ValueError):
                    cur = None
                if not isinstance(cur, dict):
                    return None
                out = dict(cur)
                out["_policy"] = True
                return out
            return None
        name, model = str(identity.get("provider") or ""), str(identity.get("model") or "")
        p = next((x for x in self.cfg.providers if x.name == name), None)
        if p is None:
            return None
        cur = self._basic_identity(p, model)
        if cur.get("version") == identity.get("version"):
            return cur
        if allow_user_key_change and identity.get("kind") in ("user", "provider") \
                and getattr(p, "user", False) and not getattr(p, "sign", None) \
                and cur.get("structure") == identity.get("structure"):
            return cur
        return None

    def _owns_leases(self, leases: list | None) -> bool:
        """本次调用仍持有领到的探测资格；被接管后即使后继操作已完成，旧结果也不得覆盖新结果。"""
        if not leases:
            return True
        return all(self.health.lease_result_current(lease) for lease in leases)

    def served_chat(self) -> tuple[str, str, float] | None:
        """最近一次真实聊天成功且仍属于当前配置代次的 (模型, provider, 时刻)。"""
        got = self.served.get("chat")
        if not got:
            return None
        if self._served_generation.get("chat") != self._generation:
            return None
        return got

    def provider_health(self, provider: str, model: str | None) -> dict:
        now = time.monotonic()
        keys = [provider, *([f"{provider}|{model}"] if model else [])]
        return self.health.state(keys, now=now, generation=self._generation)

    def _route_status(self, prov, mdl: str) -> tuple[str, str | None, float, list[str]]:
        """只读判断一条路径的健康与仍需要探测的键（不领取租约）。"""
        now = time.monotonic()
        keys = [prov.name, f"{prov.name}|{mdl}"]
        active = [k for k in keys if self.health.until(k) > now]
        if active:
            k = max(active, key=lambda x: self.health.until(x))
            return "cooling", self.health.why.get(k), self.health.until(k), []
        leased = next((k for k in keys if self.health.probe_active(k, now=now)), None)
        if leased is not None:
            rec = self.health.meta.get(leased) or {}
            return "probing", rec.get("reason"), 0.0, []
        recovering = [k for k in keys if self.health.needs_probe(k, now=now)]
        return "eligible", None, 0.0, recovering

    def route_block(self, prov, mdl: str) -> tuple[str, str | None, float]:
        """(eligible / cooling / probing, reason, retry_at)；只读，不领取任何探测租约。"""
        status, why, retry_at, _recovering = self._route_status(prov, mdl)
        return status, why, retry_at

    def acquire_route(self, prov, mdl: str, *, owner: str, generation: str, acquire: bool = True,
                      ttl: float = 30.0) -> tuple[str, str | None, float, list]:
        """读健康并（可选）领取这条路径需要的全部恢复资格；需要后端键和路由键时一次性领取，不留半份。"""
        status, why, retry_at, recovering = self._route_status(prov, mdl)
        if status != "eligible" or not recovering:
            return status, why, retry_at, []
        if not acquire:
            return "eligible", None, 0.0, []
        if not owner:
            return "probing", "owner_required", 0.0, []
        leases = self.health.acquire_probes(recovering, str(generation or ""), owner, ttl)
        if leases is None:
            reason = next(((self.health.meta.get(k) or {}).get("reason") for k in recovering), None)
            return "probing", reason, 0.0, []
        return "eligible", None, 0.0, leases

    def has_eligible_model(self, model: str, now: float | None = None, *, role: str | None = None,
                           bg: bool | None = None, no_share: bool = False) -> bool:
        """至少有一条符合权限、凭据、付费授权与运行健康的后端路径（和 chat / 后台 pick 共用同一套资格）。"""
        now = time.monotonic() if now is None else now
        explicit = role in ("diagnostic", "test")
        if self.sources.managed and not explicit:
            info = self.sources.source_info(model) or {}
            if info.get("paid") and (self.sources.paid_policy() or "ask") != "allow":
                if self._is_paid_backup(model, info, self._ordered_sources(), False):
                    return False
        bg_flag = False if explicit else (bool(bg) if bg is not None else (False if role is None else not share_allowed(role)))
        for p in self.cfg.providers_for(model):
            if not explicit:
                ok, _cred = self._credential_states(p)
                if not ok:
                    continue
                if (no_share or idle_now()) and getattr(p, "sign", None):
                    continue
                if bg_flag and self.bg_share_blocked(p, model):
                    continue
            keys = [p.name, f"{p.name}|{model}"]
            if any(self.health.until(k) > now for k in keys):
                continue
            if any(self.health.probe_active(k, now=now) for k in keys):
                continue
            return True
        return False

    def down_until(self, name: str) -> float:
        """provider / 路由冷却到期（monotonic，0 = 没在冷却）。"""
        return self.health.until(name)

    def down_reason(self, name: str) -> str | None:
        """provider 正在冷却的原因（auth / forbidden / quota / rate）；没在冷却或原因不明为 None。"""
        return self.health.reason(name)

    def cool(self, name: str, why: str, seconds: float) -> None:
        self.health.cool([name], why, seconds, generation=self._generation)

    def cool_route(self, prov, mdl: str, why: str, seconds: float, *, scope: str = "backend",
                   identity: dict | None = None, leases: list | None = None) -> None:
        if identity is not None and self._identity_current(identity, allow_user_key_change=bool(getattr(prov, "user", False) and not getattr(prov, "sign", None))) is None:
            return
        if not self._owns_leases(leases):
            return
        keys = [prov.name] if scope == "backend" else [f"{prov.name}|{mdl}"] if scope == "route" else [prov.name, f"{prov.name}|{mdl}"]
        self.health.cool(keys, why, seconds, generation=self._generation)
        self._notify_health(prov, mdl, why)

    def uncool(self, name: str) -> None:
        """来源改好了（编辑保存成功）：立即解除冷却，不等到期。"""
        for k in [k for k in self._down if k == name or k.startswith(name + "|")]:
            self.health.uncool([k], generation=self._generation)
        self.down_why.pop(name, None)

    def _route_keys(self, prov, mdl: str) -> list[str]:
        return [prov.name, f"{prov.name}|{mdl}"]

    def _notify_health(self, prov, mdl: str, event: str) -> None:
        fn = getattr(self.sources, "observe_health", None)
        if callable(fn):
            try:
                fn(prov, mdl, event)
            except Exception:  # 健康通知不阻断调用
                log.exception("source observe_health")

    def _mark_success(self, prov, mdl: str, role: str, *, identity: dict | None = None,
                      leases: list | None = None) -> bool:
        if identity is not None:
            cur = self._identity_current(identity, allow_user_key_change=bool(getattr(prov, "user", False) and not getattr(prov, "sign", None)))
            if cur is None:
                return False
            identity = cur
        if not self._owns_leases(leases):
            return False
        gen = self._maybe_generation()
        self.health.success(self._route_keys(prov, mdl), generation=gen)
        observe = getattr(self.sources, "observe_success", None)
        if callable(observe):
            obs_role = role if role == "diagnostic" or (role == "chat" and SHARE_OK.get() is not False) else "background"
            try:
                observe(prov, mdl, obs_role, identity=identity)
            except TypeError:
                try:
                    observe(prov, mdl, obs_role)
                except Exception:
                    log.exception("source observe_success")
            except Exception:  # 健康通知不阻断已成功的回复
                log.exception("source observe_success")
        if role == "chat":
            self._served_generation[role] = gen
        self._notify_health(prov, mdl, "healthy")
        return True

    def _apply_failure(self, prov, mdl: str, err: BaseException, *, has_alt: bool = True, force: FailureEffect | None = None,
                       identity: dict | None = None, leases: list | None = None) -> FailureEffect | None:
        eff = force or classify_failure(err, provider=prov, model=mdl, has_alt=has_alt)
        if eff is None or eff.seconds is None or eff.seconds <= 0:
            return eff
        if identity is not None:
            cur = self._identity_current(identity, allow_user_key_change=bool(getattr(prov, "user", False) and not getattr(prov, "sign", None)))
            if cur is None:
                return eff
        if not self._owns_leases(leases):
            return eff
        keys = [prov.name] if eff.scope == "backend" else [f"{prov.name}|{mdl}"] if eff.scope == "route" else [prov.name, f"{prov.name}|{mdl}"]
        self.health.cool(keys, eff.reason, eff.seconds, generation=self._generation)
        self._notify_health(prov, mdl, eff.reason)
        return eff

    def _learned_ctx_path(self):
        data_dir = getattr(self.cfg, "data_dir", None)
        return data_dir / LEARNED_CTX_FILE if data_dir else None

    def _load_learned_ctx(self) -> dict[str, int]:
        path = self._learned_ctx_path()
        if path is None or not path.is_file():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning("学到的上下文上限 %s 读不了，按没有处理", path)
            return {}
        if not isinstance(raw, dict):
            return {}
        return {str(key): int(value) for key, value in raw.items() if isinstance(value, int) and not isinstance(value, bool) and value > 0}

    def _save_learned_ctx(self) -> None:
        path = self._learned_ctx_path()
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path = path.with_name(path.name + ".tmp")
            temporary_path.write_text(json.dumps(self._ctx_learned, ensure_ascii=False, sort_keys=True), encoding="utf-8")
            os.replace(temporary_path, path)
        except OSError:
            log.warning("学到的上下文上限写不进 %s，只在内存里生效", path, exc_info=True)

    def remember_ctx(self, provider_name: str, model: str, limit_tokens: int) -> int:
        """记下「这个后端 × 这个模型」一次最多读多少 token：与已有值取小、落盘，返回生效值。不同后端互不影响。"""
        key = f"{provider_name}|{model}"
        limit_tokens = max(1, int(limit_tokens))
        with self._ctx_lock:
            previous = self._ctx_learned.get(key)
            learned = min(previous, limit_tokens) if previous else limit_tokens
            if learned != previous:
                self._ctx_learned[key] = learned
                self._save_learned_ctx()
        return learned

    def observe_ctx(self, provider_name: str, model: str, prompt_tokens: int) -> int:
        """真实请求用 prompt_tokens 成功跑通：实测值高于已学到的上限时向上学习，不能只降不升。"""
        key = f"{provider_name}|{model}"
        observed = max(1, int(prompt_tokens))
        with self._ctx_lock:
            previous = self._ctx_learned.get(key)
            learned = max(previous or 0, observed)
            if learned != previous:
                self._ctx_learned[key] = learned
                self._save_learned_ctx()
        return learned

    def _note_success_usage(self, prov, model: str, usage: dict | None) -> None:
        """记录一次成功请求的实际 prompt_tokens：高于当前生效窗口时同时抬高学到的上限与偏小的引擎自报。"""
        if not isinstance(usage, dict):
            return
        prompt_tokens = usage.get("prompt_tokens")
        if not isinstance(prompt_tokens, int) or isinstance(prompt_tokens, bool) or prompt_tokens <= 0:
            return
        current = model_profile.context_window(self.cfg, model, self.learned_ctx(model))
        if prompt_tokens <= current:
            return
        provider = next((p for p in self.cfg.providers_for(model) if p.name == prov.name), None)
        if provider is None:
            return
        self.observe_ctx(prov.name, model, prompt_tokens)
        for attr in ("engine_ctx", "context_window", "catalog_ctx", "max_context"):
            value = getattr(provider, attr, None)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < int(value) < prompt_tokens:
                setattr(provider, attr, prompt_tokens)

    def _learn_ctx(self, provider_name: str, model: str, messages: list[dict], tools: list[dict] | None) -> int:
        """撞了超长：按这次请求预算估算的六成记下上限。"""
        return self.remember_ctx(provider_name, model, int(estimate_budget(messages, tools) * LEARNED_CTX_RATIO))

    def learned_ctx(self, model: str) -> int | None:
        """这个模型撞超长后学到的上限（token，所有后端里取最小；没撞过为 None）：给预算层（model_profile / context_budget）用。"""
        values = [limit for key, limit in self._ctx_learned.items() if key.rsplit("|", 1)[-1] == model]  # 后端名是用户起的、可能带「|」，按最后一个切
        return min(values) if values else None

    def ctx_limit(self, model: str) -> int | CtxLimit:
        """这个模型一次能读多少 token（CtxLimit.UNKNOWN = 未知）：来源测试测出的（字数换算成 token）和撞过超长后学到的取小。"""
        tested_chars = self.sources.ctx_chars(model)
        tested_tokens = int(tested_chars / engine_probe.CHARS_PER_TOKEN) if tested_chars else 0
        limits = [limit for limit in (tested_tokens, self.learned_ctx(model)) if limit]
        return min(limits) if limits else CtxLimit.UNKNOWN

    def _silent_overflow(self, res: LLMResult, model: str, sent: list[dict], tools: list[dict] | None) -> bool:
        """静默超限（pi 做法）：上游以 length 收尾、几乎没有输出，而输入已接近生效窗口——当成上下文超长处理。"""
        if res.finish_reason != "length" or res.text.strip() or res.tool_calls:
            return False
        usage = res.usage or {}
        completion_tokens = usage.get("completion_tokens")
        if isinstance(completion_tokens, int) and completion_tokens > SILENT_OVERFLOW_MAX_OUTPUT_TOKENS:
            return False
        prompt_tokens = usage.get("prompt_tokens")
        if not isinstance(prompt_tokens, int) or prompt_tokens <= 0:
            prompt_tokens = estimate_budget(sent, tools)
        window = model_profile.context_window(self.cfg, model, self.learned_ctx(model))
        return prompt_tokens >= window * SILENT_OVERFLOW_INPUT_RATIO

    def _ordered_sources(self) -> list[dict]:
        if not getattr(self.sources, "managed", False):
            return []
        fn = getattr(self.sources, "source_order", None)
        if callable(fn):
            try:
                got = fn()
            except (AttributeError, KeyError, NotImplementedError, OSError, RuntimeError, TypeError, ValueError):  # 旧来源端口没有完整顺序
                got = None
            if isinstance(got, list) and got:
                return [x for x in got if isinstance(x, dict)]
        return []

    def _is_paid_backup(self, mdl: str, info: dict, ordered: list[dict], free_seen_before: bool) -> bool:
        if not info.get("paid"):
            return False
        if ordered:
            fn = getattr(self.sources, "paid_backup", None)
            if callable(fn):
                try:
                    val = fn(mdl)
                    if isinstance(val, bool):
                        return val
                except (AttributeError, KeyError, NotImplementedError, OSError, RuntimeError, TypeError, ValueError):
                    pass
            sid = info.get("id")
            seen = False
            for src in ordered:
                if src.get("id") == sid:
                    return seen
                if not src.get("paid"):
                    seen = True
            return False
        return free_seen_before

    def _model_unlimited_eligible(self, mdl: str, info: dict | None = None) -> bool:
        """这个候选是否只走可信本地免费 / 明确朋友共享（W2-T4 费用防火墙；未知 own / localhost 代理不算）。"""
        info = info if isinstance(info, dict) else (self.sources.source_info(mdl) or {})
        if "unlimited_eligible" in info:
            return bool(info.get("unlimited_eligible"))
        provs = self.cfg.providers_for(mdl)
        if not provs:
            return not bool(info.get("paid"))
        from .compute_kind import is_unlimited_eligible

        return all(is_unlimited_eligible(p) for p in provs)

    def _credential_states(self, prov) -> tuple[bool, str]:
        tf = getattr(prov, "token_file", None)
        if tf is None:
            return True, "not_required"
        try:
            exists = tf.is_file()
        except OSError:
            exists = False
        if not exists:
            return False, "missing"
        try:
            token = prov.read_token()
        except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
            token = None
        return (True, "readable") if token else (False, "unreadable")

    def request_plan(self, role: str, model: str | None, *, allow_cloud_images: Callable[[], bool] | None,
                     bg: bool | None = None, no_share: bool = False,
                     has_images: bool = False,
                     fallback: bool = True, models_override: list[str] | None = None,
                     auto_expanded: bool = False) -> dict:
        """统一请求级候选：完整授权顺序 ordered / 可执行 eligible / 需付费确认 held / 跳过 skipped / 已尝试 attempted。
        所有上层（chat、后台 pick/has_eligible_model、图片转述）共用这一份资格与付费边界。
        auto_expanded=True（自主多 Agent / 无限模式扩展）：硬拦非可信本地免费 / 明确朋友共享的来源（除非用户点名了这个模型），
        绝不会退到付费 key；全部本地来源都不可用时走既有 held 错误路径，不偷偷烧付费额度。
        allow_cloud_images 无默认：调用边界必须显式决定；has_images 且没有授权回调时，非 OWN 来源按拒绝处理。"""
        auto_expanded = bool(auto_expanded or AUTO_EXPANDED.get())
        explicit_check = role in ("diagnostic", "test")
        bg_flag = False if explicit_check else (not share_allowed(role) if bg is None else bool(bg))
        managed = bool(getattr(self.sources, "managed", False))
        policy = (self.sources.paid_policy() if managed else "allow") or "allow"
        ordered = self._ordered_sources()
        ordered_by_id = {str(s.get("id")): s for s in ordered}

        # 1. 候选模型：有完整来源顺序时按用户顺序展开（保留凭据失效 / 分享撤销等身份）；没有时沿用旧 candidates。
        filtered_here = False
        pref_platform: dict | None = None
        if models_override is not None:
            model_slots = [m for m in dict.fromkeys(models_override) if m]
        elif ordered:
            filtered_here = True
            if not fallback:
                target = model or self.cfg.model_for(role)
                if target == NO_SOURCE:
                    raise LLMError("平台模型已停用，其余模型来源都不可用", None, "no_source")
                model_slots = [target]
            else:
                pref_t = None
                if role == "chat" and model is None and not bg_flag and not explicit_check and PLATFORM in ordered_by_id:
                    fn_t = getattr(self.sources, "platform_chat_target", None)
                    if callable(fn_t):
                        try:
                            pref_t = fn_t()
                        except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
                            pref_t = None
                seen: set[str] = set()
                groups: list[list[str]] = []
                for src in ordered:
                    if src.get("id") == PLATFORM:
                        items = [self.cfg.base_model_for(role), *self.cfg.role_fallback.get(role, []), *self.cfg.fallback]
                        # 平台偏好只重排 platform 组内的候选，不把 platform 提到全局来源顺序之前。
                        if isinstance(pref_t, dict) and pref_t.get("alias"):
                            pa = str(pref_t["alias"])
                            if pa in items:
                                items = [pa, *[m for m in items if m != pa]]
                            else:
                                items = [pa, *items]
                            pref_platform = pref_t
                        group: list[str] = []
                        for m in items:
                            if m and m not in seen:
                                seen.add(m)
                                group.append(m)
                        groups.append(group)
                    else:
                        m = SRC_PREFIX + str(src.get("id"))
                        if m not in seen:
                            seen.add(m)
                            groups.append([m])
                model_slots = [m for group in groups for m in group]
                if not model_slots:
                    raise LLMError("平台模型已停用，其余模型来源都不可用", None, "no_source")
                if model and not explicit_check and not self.cfg.is_disabled(model):
                    if model in model_slots:
                        model_slots = [model, *[m for m in model_slots if m != model]]
                    else:
                        model_slots = [model, *model_slots]
        else:
            if fallback:
                model_slots = self.candidates(role, model, bg=bg_flag, no_share=no_share)
            else:
                target = model or self.cfg.model_for(role)
                if target == NO_SOURCE:
                    raise LLMError("平台模型已停用，其余模型来源都不可用", None, "no_source")
                model_slots = [target]
        if models_override is not None and not explicit_check:
            filtered_here = True

        def _slot_kind(m: str) -> str:
            if ordered:
                sid = m[len(SRC_PREFIX):] if m.startswith(SRC_PREFIX) else PLATFORM
                src = ordered_by_id.get(sid)
                if src is not None:
                    if src.get("kind") == "share":
                        return SHARE
                    return PAID if src.get("paid") else OWN
            provs = self.cfg.providers_for(m)
            kinds = {provider_kind(p) for p in provs}
            return OWN if OWN in kinds else SHARE if SHARE in kinds else PAID if kinds else OWN

        # 2. 角色 / 后台 / 分享 / 闲时限制：只在完整顺序本地展开过（或显式指定候选）时应用，避免和 candidates() 重复过滤。
        if filtered_here and not explicit_check:
            if no_share or idle_now():
                kept = [m for m in model_slots if _slot_kind(m) != SHARE]
                if not kept and model_slots:
                    raise LLMError(IDLE_NO_SHARE if idle_now() else f"这一步（{role}）不用朋友分享的算力，又没有别的来源", None, "no_source" if no_share and not idle_now() else "share_reserved")
                model_slots = kept
            if bg_flag:
                def _slot_blocked(m: str) -> bool:
                    sid_ = m[len(SRC_PREFIX):] if m.startswith(SRC_PREFIX) else PLATFORM
                    if ordered:
                        e_ = ordered_by_id.get(sid_)
                        if e_ is None or e_.get("blocked_reason"):
                            return True
                    return not self.cfg.providers_for(m)
                blocked_slots = [m for m in model_slots if _slot_blocked(m)]
                live_slots = [m for m in model_slots if m not in blocked_slots]
                if live_slots:
                    kinds = {m: _slot_kind(m) for m in live_slots}
                    shared = any(k == SHARE for k in kinds.values())
                    keep = [m for m in live_slots if not (shared and kinds[m] == PAID)]
                    ordered_bg = sorted(keep, key=lambda m: RANK.get(kinds[m], 3))
                    ordered_bg = self._bg_share_filter(role, ordered_bg)
                    kept, why, kind = self.usage.bg_filter(ordered_bg)
                    if not kept:
                        err = LLMError(why or f"后台调用（{role}）没有可用的来源", None, kind or "no_source")
                        lost = next((x for x in (self.sources.lost_share(m) for m in live_slots) if x), None)
                        if lost is None:
                            lost = next((x for x in (self.sources.lost_share(m) for m in model_slots) if x), None)
                        if lost:
                            try:
                                self.sources.on_share_lost_bg(lost, err)
                            except Exception:
                                log.exception("on_share_lost_bg")
                        raise err
                    if kept and ordered_bg and kept[0] != ordered_bg[0] and (getattr(self.cfg, "bg_first_pref", None) or {}).get(thinking.pref_key(ordered_bg[0])) is True:
                        kept = [ordered_bg[0], *[m for m in kept if m != ordered_bg[0]]]
                    model_slots = [*kept, *[m for m in model_slots if m in blocked_slots and m not in kept]]
                else:
                    model_slots = [*blocked_slots]
            else:
                since = SHARE_SINCE.get()
                if since:
                    kept = [m for m in model_slots if m == model or not self._share_after(m, since)]
                    if not kept:
                        raise LLMError("这一轮是在兑换共享算力之前开始的，不改用朋友的额度；重新发一条消息就会用上", None, "share_background")
                    model_slots = kept

        # 3. 逐候选展开 Provider 路径，先定付费备用授权，再检查权限 / 凭据 / 健康。
        paths: list[dict] = []
        skipped: list[dict] = []
        held: list[dict] = []
        by_model: dict[str, list[dict]] = {m: [] for m in model_slots}
        held_models: set[str] = set()
        blocked_models: set[str] = set()
        auto_blocked: list[dict] = []
        free_seen_before = False
        for mdl in model_slots:
            info = self.sources.source_info(mdl) or {}
            sid = info.get("id") or (mdl[len(SRC_PREFIX):] if mdl.startswith(SRC_PREFIX) else PLATFORM)
            name = info.get("name") or mdl
            paid = bool(info.get("paid"))
            entry = ordered_by_id.get(sid) if ordered else None
            auto_block = False
            blocked_paid = False
            if auto_expanded and not explicit_check:
                explicit_choice = bool(model and mdl == model and not self.cfg.is_disabled(model))
                if ordered:
                    real_source = entry is not None
                elif sid == PLATFORM or not mdl.startswith(SRC_PREFIX):
                    # 平台组：必须真的开着且有 provider 才算一个来源；未配置 / 停用的 platform 壳不是被拦的付费来源。
                    real_source = bool(self.cfg.platform_on() and self.cfg.providers_for(mdl))
                else:
                    real_source = bool(self.cfg.providers_for(mdl))
                if real_source and not explicit_choice and not self._model_unlimited_eligible(mdl, info):
                    auto_block = True
                    # 只有真正的付费/带 key 用户来源才作为「被拦下的付费来源」上报；
                    # 未验证的本地代理 / 未知端点只按不可信来源跳过，绝不把平台壳报成付费来源。
                    blocked_paid = bool(paid or (info.get("kind") == "user" and info.get("has_key")))
            skip_hold = bool(model and fallback and not bg_flag and not explicit_check and not self.cfg.is_disabled(model) and mdl == model)
            paid_bk = (not explicit_check and policy != "allow" and not skip_hold
                       and self._is_paid_backup(mdl, info, ordered, free_seen_before))
            blocked_entry = None
            if ordered:
                if entry is None:
                    if not explicit_check:
                        reason = "disabled" if self.cfg.is_disabled(mdl) else "not_available"
                        blocked_entry = {"id": sid, "kind": info.get("kind") or "user", "name": name, "model": info.get("model") or "",
                                         "paid": paid, "credential_state": "not_required", "state": None,
                                         "blocked_reason": reason, "blocked_msg": reason}
                elif entry.get("blocked_reason"):
                    blocked_entry = entry
            if auto_block or (paid and paid_bk):
                hs = self.provider_health(next((p.name for p in self.cfg.providers_for(mdl)), ""), mdl) if hasattr(self, "provider_health") and self.cfg.providers_for(mdl) else {"state": "unknown"}
                is_held = bool((not auto_block) or blocked_paid)
                rec = {"id": sid, "source_id": sid, "source_name": name, "model": mdl, "name": name,
                       "paid": bool(paid or (auto_block and blocked_paid)),
                       "paid_backup": bool((not auto_block) or blocked_paid),
                       "credential_state": (entry or {}).get("credential_state", "unknown"),
                       "health": hs, "retry_at": None,
                       "blocked_reason": "paid_fallback_needs_ok" if is_held else "auto_expanded_blocked",
                       "blocked_kind": "paid_fallback_needs_ok" if is_held else "source_blocked",
                       "provider": None, "prov": None,
                       "alias": mdl, "wire_model": info.get("model") or mdl, "source_identity": None,
                       "eligible": False, "held": is_held, "attempted": False}
                if auto_block:
                    rec["auto_expanded_blocked"] = True
                    auto_blocked.append(rec)
                if is_held:
                    held_models.add(mdl)
                    held.append(rec)
                else:
                    blocked_models.add(mdl)
                paths.append(rec)
                skipped.append(rec)
                continue
            if not paid:
                free_seen_before = True
            if blocked_entry is not None:
                reason = str(blocked_entry.get("blocked_reason") or "unknown")
                kind = reason_error_kind(reason)
                if reason in ("credential_missing", "credential_unreadable", "module_off"):
                    kind = reason
                if blocked_entry.get("kind") == "share" and reason in ("credential_missing", "credential_unreadable"):
                    kind = "share_invalid"
                    reason = "invalid_token"
                msg = str(blocked_entry.get("blocked_msg") or "")
                rec = {"id": sid, "source_id": sid, "source_name": name, "model": mdl, "name": name, "paid": paid,
                       "paid_backup": False, "credential_state": blocked_entry.get("credential_state"),
                       "health": {"state": "unknown", "reason": reason, "retry_at": 0.0}, "retry_at": None,
                       "blocked_reason": reason, "blocked_kind": kind, "blocked_msg": msg,
                       "provider": None, "prov": None, "alias": mdl,
                       "wire_model": blocked_entry.get("model") or info.get("model") or mdl,
                       "source_identity": None, "eligible": False, "held": False, "attempted": False}
                paths.append(rec)
                skipped.append(rec)
                continue
            provs = self.cfg.providers_for(mdl)
            if not provs:
                reason = "disabled" if (not explicit_check and self.cfg.is_disabled(mdl)) else "not_available"
                rec = {"id": sid, "source_id": sid, "source_name": name, "model": mdl, "name": name, "paid": paid,
                       "paid_backup": False, "credential_state": "not_required",
                       "health": {"state": "unknown", "reason": reason, "retry_at": 0.0}, "retry_at": None,
                       "blocked_reason": reason, "blocked_kind": reason_error_kind(reason), "blocked_msg": "",
                       "provider": None, "prov": None, "alias": mdl, "wire_model": info.get("model") or mdl,
                       "source_identity": None, "eligible": False, "held": False, "attempted": False}
                paths.append(rec)
                skipped.append(rec)
                continue
            for prov in provs:
                cred_ok, cred = self._credential_states(prov)
                ident = self._call_identity(prov, mdl)
                hstate = self.provider_health(prov.name, mdl) if hasattr(self, "provider_health") else {"state": "unknown"}
                rec = {"id": sid, "source_id": sid, "source_name": name, "model": mdl, "name": name,
                       "provider": prov.name, "prov": prov, "alias": mdl, "wire_model": prov.upstream_model(mdl),
                       "preferred": bool(pref_platform and sid == PLATFORM and prov.name == pref_platform.get("provider_name")
                                         and mdl == pref_platform.get("alias") and prov.upstream_model(mdl) == pref_platform.get("wire_model")),
                       "source_identity": ident, "paid": paid, "paid_backup": bool(paid and paid_bk),
                       "credential_state": cred, "health": hstate, "retry_at": None,
                       "blocked_reason": None, "blocked_kind": None, "blocked_msg": "",
                       "eligible": False, "held": False, "attempted": False}
                reason = reason_kind = None
                if has_images and provider_kind(prov) != OWN and (allow_cloud_images is None or not allow_cloud_images()):
                    reason, reason_kind = "image_denied", "image"
                elif explicit_check:
                    rec["eligible"] = True
                elif (no_share or idle_now()) and getattr(prov, "sign", None):
                    reason, reason_kind = "share_reserved", "share_reserved"
                elif bg_flag and self.bg_share_blocked(prov, mdl):
                    reason, reason_kind = "share_reserved", "share_reserved"
                elif not cred_ok:
                    reason = "credential_missing" if cred == "missing" else "credential_unreadable"
                    reason_kind = reason
                else:
                    status, why, retry_at = self.route_block(prov, mdl)
                    if status == "eligible":
                        rec["eligible"] = True
                    else:
                        reason = why or ("probing" if status == "probing" else "blocked")
                        reason_kind = reason_error_kind(reason)
                        rec["retry_at"] = int(time.time() * 1000 + max(0.0, retry_at - time.monotonic()) * 1000) if retry_at else None
                if rec["eligible"]:
                    by_model[mdl].append(rec)
                    paths.append(rec)
                else:
                    rec["blocked_reason"], rec["blocked_kind"] = reason, reason_kind
                    paths.append(rec)
                    skipped.append(rec)

        models = [m for m in model_slots if m not in held_models and m not in blocked_models]
        primary = None
        primary_error = None
        lost = None
        if held:
            first_held = held[0]
            if ordered:
                prev = None
                for src in ordered:
                    if src.get("id") == first_held["source_id"]:
                        break
                    if not src.get("paid"):
                        prev = src
                if prev is not None:
                    primary = {"id": prev.get("id", ""), "name": prev.get("name") or prev.get("id") or ""}
                    br = prev.get("blocked_reason")
                    if prev.get("kind") == "share":
                        lost = self.sources.lost_share(first_held["model"])
                        if lost is None and br:
                            code = br if br in ("revoked", "kicked", "expired", "invalid_token") else "invalid_token"
                            msg = prev.get("blocked_msg") or (f"共享来源「{primary['name']}」现在不可用")
                            lost = {"id": primary["id"], "name": primary["name"], "state": code, "state_msg": msg,
                                    "kind": reason_error_kind(code)}
                        if lost:
                            primary_error = {"kind": lost.get("kind") or "share_error", "message": lost.get("state_msg") or ""}
                    elif br:
                        primary_error = {"kind": reason_error_kind(br) if br in _REASON_KIND else br,
                                         "message": f"模型来源「{primary['name']}」暂时不可用（{br}）"}
            else:
                if models:
                    info0 = self.sources.source_info(models[0]) or {}
                    primary = {"id": info0.get("id", ""), "name": info0.get("name") or models[0]}
                lost = next((x for x in (self.sources.lost_share(m) for m in held_models) if x), None)
                if lost:
                    primary_error = {"kind": lost.get("kind") or "share_error", "message": lost.get("state_msg") or ""}
        if lost is None and ordered:
            # 付费被拦下时，前面失效的分享保留它的真实失败原因（即使不是最近的 blocked 状态）
            lost = next((x for x in (self.sources.lost_share(m) for m in held_models) if x), None)
            if lost and primary is None:
                primary = {"id": lost.get("id", ""), "name": lost.get("name") or ""}
            if lost and primary_error is None:
                primary_error = {"kind": lost.get("kind") or "share_error", "message": lost.get("state_msg") or ""}
        # 全部来源都已被停用 / 失效（例如只剩被移出的分享且平台停用）：保持旧 no_source 语义
        if not held and models and not any(by_model.values()):
            any_provider = any(p.get("provider") for p in paths if p.get("model") in models)
            if not any_provider:
                raise LLMError("现在没有能用的模型来源：平台模型已停用，其余来源暂时都用不了（各来源的状态见 设置 › 模型）。到那里打开平台模型或换个来源。",
                               None, "no_source")
        return {"ordered": ordered, "models": models, "model_slots": model_slots, "paths": paths,
                "eligible": [p for p in paths if p.get("eligible")], "held": held, "skipped": skipped,
                "auto_blocked": auto_blocked,
                "by_model": by_model, "policy": policy, "lost": lost, "primary": primary,
                "primary_error": primary_error, "explicit_check": explicit_check, "bg": bg_flag,
                "preferred_platform": pref_platform, "auto_expanded": bool(auto_expanded)}

    def candidates(self, role: str, model: str | None = None, bg: bool | None = None, no_share: bool = False) -> list[str]:
        """这次调用按顺序试的模型。bg：是不是后台调用（不给按 share_allowed(role) 判断；后台开工前预查时显式给 True）。
        no_share：只留有不是朋友分享的路的候选（读图），见 chat。"""
        bg = not share_allowed(role) if bg is None else bg
        if model and role not in ("test", "diagnostic") and self.cfg.is_disabled(model):  # 诊断要测关着的来源，不在此列
            log.info("点名的模型 %s 所在来源已关闭，改按来源顺序选（role=%s）", model, role)
            model = None
        first = model or self.cfg.model_for(role)
        out = [first]
        # 有用户来源（R24.4）：按来源顺序整条链兜底；没有：同原逻辑，本模型 + role_fallback + fallback
        rest = self.cfg.chain_for(role) if self.cfg.sources else [*self.cfg.role_fallback.get(role, []), *self.cfg.fallback]
        for m in rest:
            if m not in out:
                out.append(m)
        if out == [NO_SOURCE]:
            raise LLMError("平台模型已停用，其余模型来源都不可用", None, "no_source")
        if no_share:  # 自己的在前、用户的付费 key 在后（同 background_chain，只是朋友的路不算）；钉了的模型还能用就仍在第一位
            kinds = {m: {provider_kind(p) for p in self.cfg.providers_for(m) if not p.sign} for m in out}
            kept = sorted((m for m in out if kinds[m]), key=lambda m: OWN not in kinds[m])
            if model in kept:
                kept = [model, *[m for m in kept if m != model]]
            if not kept:
                raise LLMError(f"这一步（{role}）不用朋友分享的算力，又没有别的来源", None, "no_source")
            if not bg:
                return kept
            out = kept  # 后台照样过付费 key 的开关和每日上限
        if idle_now():
            # 闲时档（记忆整理和摘要、Familiar 自己的常驻目标、历史回读…，SCHED-IDLE 第 6 档）没人在等：不花朋友的额度，也不占朋友那边的并发
            provs = {m: self.cfg.providers_for(m) for m in out}
            mine = [m for m in out if any(not p.sign for p in provs[m])]
            if not mine and any(p.sign for ps in provs.values() for p in ps):
                raise LLMError(IDLE_NO_SHARE, None, "share_reserved")
            out = mine or out
        if not bg:
            since = SHARE_SINCE.get()
            if not since:
                return out
            kept = [m for m in out if m == model or not self._share_after(m, since)]
            if not kept:
                raise LLMError("这一轮是在兑换共享算力之前开始的，不改用朋友的额度；重新发一条消息就会用上", None, "share_background")
            return kept
        out = self._bg_share_filter(role, out)  # 朋友分享的来源默认不给后台用（H-02 / D-PRO-22）
        # 后台：调用方点名的模型也按 自己的 > 朋友的 > 付费的 排（同类里点名的在前），再去掉现在不能给后台用的（T-066 / T-076）
        chain = background_chain(self.cfg, out)
        kept, why, kind = self.usage.bg_filter(chain)
        # 排第一的（点名的 / 用户来源顺序里的头一个）所在来源在设置 › 模型 里手动开了「后台也优先用它」、又过了后台闸（付费开关 / 每日上限）：保持第一。
        # 默认不开：后台仍「自己的 > 朋友的 > 付费的」（T-066），点名的付费模型也排在本机来源后面——这是 proactive.judge 钉了公网来源仍落本机 Qwen 的根因
        if kept and out[0] in kept and kept[0] != out[0] and (getattr(self.cfg, "bg_first_pref", None) or {}).get(thinking.pref_key(out[0])) is True:
            kept = [out[0], *[m for m in kept if m != out[0]]]
        if not kept:
            err = LLMError(why or f"后台调用（{role}）没有可用的来源", None, kind or "no_source")
            # 朋友的共享失效、只剩没开给后台的付费 key：后台停下，主聊天里说一次（T-075）
            lost = next((x for x in (self.sources.lost_share(m) for m in chain) if x), None)
            if lost:
                try:
                    self.sources.on_share_lost_bg(lost, err)
                except Exception:  # 提示发不出不影响报错
                    log.exception("on_share_lost_bg")
            raise err
        return kept

    def bg_share_blocked(self, prov, model: str) -> bool:
        """后台调用里这条路不能走：朋友分享的来源（非官方免费算力），用户没在 设置 › 模型 给它开「后台也用」。"""
        return bool(getattr(prov, "friend", False)) and not (getattr(self.cfg, "bg_share_pref", None) or {}).get(model)  # 候选级的判断见 compute_kind.share_blocked_for_bg

    def _bg_share_filter(self, role: str, models: list[str]) -> list[str]:
        """后台候选里去掉只有被挡的朋友分享路的模型；去完一个都不剩（只有朋友的算力）就停，说明白怎么开。没有 provider 服务的候选不动（由调用方报错）。"""
        kept = [m for m in models if not share_blocked_for_bg(self.cfg, m)]
        if not kept and models:
            raise LLMError(BG_NO_SHARE, None, "share_reserved")
        return kept

    def _share_after(self, model: str, since: float) -> bool:
        provs = self.cfg.providers_for(model)
        return bool(provs) and all(p.sign and p.since > since for p in provs)

    @staticmethod
    def _share_queue(prov, has_alt: bool) -> dict | None:
        """共享来源、又没有别的来源可换：这一次请求排队用的票（X-Familiar-Queue）和截止时刻；别的情况不排队（None）。"""
        if not prov.sign or has_alt:
            return None
        return {"ticket": secrets.token_hex(8), "deadline": time.monotonic() + SHARE_QUEUE_S, "note": WAIT_NOTE.get(), "waited": False}

    async def _gated(self, prov, call: Callable[[], Awaitable[LLMResult]], queue: dict | None, **run_kw) -> LLMResult:
        """过一次模型门调一次上游（一次上游请求占一次名额）。queue 不为空时共享并发满（中继 429 busy）就排队：名额先还回去，
        在门外按 Retry-After 等（最多 SHARE_QUEUE_S 秒），再重新排门、带同一张排队票重发；期间经 WAIT_NOTE 告诉这一轮的会话排在第几。
        旧中继不给排位（ahead 为 None）也照样排。等不到就把最后那次 busy 抛出去（按共享正忙说明）。"""
        try:
            while True:
                try:
                    return await self.gate.run(prov, call, **run_kw)
                except ResourceLeaseLostUnknown as e:
                    unknown = LLMError(
                        f"模型请求已启动，但共享资源租约丢失，结果未知（{e}）", None, "resource_lease_unknown"
                    )
                    unknown.result_unknown = True
                    raise unknown from e
                except ResourceLeaseUnavailable as e:
                    raise LLMError(f"共享模型资源暂不可用，未发送请求（{e}）", None,
                                    "resource_lease_unavailable") from e
                except LLMError as e:
                    left = queue["deadline"] - time.monotonic() if queue is not None else 0.0
                    if queue is None or share_code(str(e)) != "busy" or left <= 0:
                        raise
                    try:
                        delay = float(getattr(e, "retry_after", None) or 2)
                    except ValueError:
                        delay = 2.0
                    if queue["note"]:
                        queue["note"]({"ahead": share_ahead(str(e))})
                    queue["waited"] = True
                    await asyncio.sleep(max(0.5, min(5.0, delay, left)))
        finally:
            if queue is not None and queue["waited"] and queue["note"]:
                queue["note"](None)
                queue["waited"] = False

    @staticmethod
    async def _resumed(res: LLMResult, join, sofar: dict, on_text) -> LLMResult:
        """断流后接着出的那次：还扣着的字推出去，正文 = 这次调用推给调用方的全部（前半段 + 接上的）。接的那次从头换了说法时不接，只留前半段。"""
        tail, dropped = join.finish()
        if tail:
            sofar["text"] += tail
            r = on_text(tail)
            if asyncio.iscoroutine(r):
                await r
        if dropped:
            log.warning("断流后接着出的那次从头重写了，不接：%r", (res.text or "")[:60])
        res.text = sofar["text"]
        return res

    async def _continue_cut(self, role: str, prov, has_alt: bool, mdl: str, messages: list[dict], tools, cb, temperature, max_tokens,
                            tool_choice, eff, response_format, res: LLMResult, think: dict | None = None, echo: bool = False, *,
                            bg: bool = False, prio: int | None = None, row: int | None = None,
                            identity: dict | None = None, leases: list | None = None) -> LLMResult:
        """finish_reason=stop 但正文明显停在半截（cutoff.looks_cut）：带上已写的正文续写，最多 reply.cut_continue.max_rounds 次。
        续写的字接着推给 on_text（去掉从头重写的部分）；续写失败、整段不接就保留原结果。只管对话类自由文本回复（bugs-0.3.9.2 K6）。
        每次续写是一次单独的上游请求：各自过一次模型门（已经吐过字，不可撤）、各记一行账（continues 指回被续写那次的 row）；
        续写被取消照常往上抛，已经发出去的这段按输入 + 已收到的字估一行 cancelled。返回的 usage 是这次调用合计的（给调用方看）。"""
        if not res.context_usage:
            res.context_usage = {k: res.usage[k] for k in ("prompt_tokens", "completion_tokens")
                                 if isinstance((res.usage or {}).get(k), int) and not isinstance((res.usage or {}).get(k), bool)}
        pol = design.policy("reply")
        if (role not in CUT_CONTINUE_ROLES or response_format or not pol.get("cut_continue.enabled", True)):
            return res
        for n in range(int(pol.get("cut_continue.max_rounds", 1))):
            why = cutoff.looks_cut(res.text) if res.finish_reason == "stop" and not res.tool_calls else None
            if why is None:
                return res
            log.warning("回复停在半截（%s，finish_reason=stop，%d 字），续写第 %d 次", why, len(res.text), n + 1)  # 不记正文：日志会随问题报告发出
            join = cutoff.Joiner(res.text)

            async def jcb(t: str, _j=join) -> None:
                out = _j.feed(t)
                if out:
                    await cb(out)

            # 停在半行时只把整行交回去：带着「11² =」续写，模型常从下一行写起（得到「11² = 12² =」）；半行由 Joiner 按重叠去掉
            head = res.text.rstrip()
            if why != "code_fence" and "\n" in head and head[:head.rindex("\n")].strip():
                head = head[:head.rindex("\n")]
            more = [*messages, {"role": "assistant", "content": head},
                    {"role": "user", "content": prompts.render("blocks/turn_directives/cut_continue").strip()}]
            queue = self._share_queue(prov, has_alt)
            att = {"t0": None, "e": None}
            gen = self._maybe_generation()

            async def _more(more=more, jcb=jcb, queue=queue, att=att) -> LLMResult:
                cur_id = self._identity_current(identity, allow_user_key_change=bool(prov.user and not prov.sign)) if identity is not None else None
                if identity is not None and cur_id is None:
                    raise LLMError(f"来源 {prov.name} 在续写前换了来源身份 / 会话，这次不继续旧调用", None, "source_gone")
                if identity is not None and prov.sign and cur_id.get("version") != identity.get("version"):
                    raise LLMError(f"分享来源 {prov.name} 在续写前重新兑换，这次不继续旧会话", None, "source_gone")
                if leases is not None and not self._owns_leases(leases):
                    raise LLMError(f"来源 {prov.name} 的恢复资格已过期并被其他请求接走", None, "source_gone")
                turn_context.PRIORITY.set(prio)
                att["e"] = model_gate.ENTRY.get()
                att["t0"] = (att["e"].clk if att["e"] is not None else time.monotonic)()
                async with asyncio.timeout(self.cfg.total_timeout_s):
                    return await self._once(prov.base_url, self._token_now(prov, mdl=mdl, generation=gen, identity=cur_id), mdl, more, tools, jcb, temperature, max_tokens, tool_choice, eff,
                                            None, meta_filter=True, wire_model=prov.upstream_model(mdl), prov=prov,
                                            first_token_s=self.cfg.first_token_timeout_s,
                                            headers_extra={"X-Familiar-Queue": queue["ticket"]} if queue else None, think=think, echo=echo)

            try:
                nxt = await self._gated(prov, _more, queue, prio=prio, preemptible=lambda: False, cost=estimate_prompt(more, tools))
            except asyncio.CancelledError:
                # 被续写的那次早已记过；续写这段发出去了也没收完：按发出去的输入 + 已收到的字记一笔，不能随取消一起丢（还在门口排队时取消没发出去，不记）
                if att["t0"] is not None:
                        await self._account_off_loop(prov, mdl, role, bg, status="cancelled", sent=more, tools=tools, out=join.out, prio=prio, continues=row, **_timing(att))
                raise
            except (LLMError, httpx.HTTPError, TimeoutError) as e:
                if join.out:
                    await self._account_off_loop(prov, mdl, role, bg, status="failed", sent=more, tools=tools, out=join.out, prio=prio, continues=row, **_timing(att))
                if isinstance(e, LLMError) and getattr(e, "kind", None) in ("context", "too_long"):
                    # 续写撞上上下文超限（context / too_long）：不能吞掉当半截回复交回去。先记已发出的部分，再原样抛给上层
                    # （overflow_retry 据此压缩 / 重试），由调用方决定怎么收尾；其他失败照旧保留原回复。
                    raise
                log.warning("续写失败，保留半截的回复：%s", str(e)[:200])
                return res
            silent = self._silent_overflow(nxt, mdl, more, tools)
            if silent:
                # 续写这半次也是真实花掉的上游请求：按失败记账，再把上下文超长抛给 overflow_retry（不能当成功续写交回去）。
                await self._account_off_loop(prov, mdl, role, bg, status="failed", usage=nxt.usage, sent=more, tools=tools, out=_result_text(nxt),
                                             prio=prio, continues=row, **_timing(att))
                raise LLMError("续写时输入接近上下文窗口、没有输出（finish_reason=length），按上下文超长处理", None, "context")
            if identity is None or self._identity_current(identity) is not None:
                self._note_success_usage(prov, mdl, nxt.usage)
            await self._account_off_loop(prov, mdl, role, bg, status="ok", usage=nxt.usage, sent=more, tools=tools, out=_result_text(nxt), prio=prio,
                          continues=row, **_timing(att))
            tail, dropped = join.finish()
            if tail:
                await cb(tail)
            usage = {k: (res.usage or {}).get(k, 0) + v for k, v in (nxt.usage or {}).items() if isinstance(v, int)}
            single_context = {k: nxt.usage[k] for k in ("prompt_tokens", "completion_tokens")
                              if isinstance((nxt.usage or {}).get(k), int) and not isinstance((nxt.usage or {}).get(k), bool)}
            if dropped and not nxt.tool_calls:
                log.warning("续写是从头重写或没写出东西，不接（续写 %d 字）", len(nxt.text))
                if res.usage and usage:
                    res.usage = usage  # 续写的 token 已经花了，照样算在这次调用上
                return res
            res = LLMResult(text=res.text + join.out, tool_calls=nxt.tool_calls, model=nxt.model or res.model, usage=usage or res.usage,
                            context_usage=single_context or res.context_usage,
                            finish_reason=nxt.finish_reason, from_reasoning=res.from_reasoning, reasoning=res.reasoning,
                            request_id=nxt.request_id)
        return res

    def _hold_paid(self, cands: list[str]) -> tuple[list[str], list[dict], str, dict | None]:
        """排在免费来源后面的用户付费来源：用户没选「自动改用」就拿出候选（完整来源顺序口径，供旧调用 / 测试直接使用）。"""
        if not self.sources.managed:
            return cands, [], "allow", None
        policy = self.sources.paid_policy() or "ask"
        if policy == "allow":
            return cands, [], policy, None
        ordered = self._ordered_sources()
        keep, held, behind, lost = [], [], False, None
        for m in cands:
            info = self.sources.source_info(m) or {}
            paid = bool(info.get("paid"))
            is_backup = self._is_paid_backup(m, info, ordered, behind)
            gone = self.sources.lost_share(m) if paid and is_backup else None
            if paid and (is_backup or gone):
                lost = lost or gone
                if not any(h.get("id") == info.get("id") for h in held):
                    held.append(info)
                continue
            if not paid:
                behind = True
            keep.append(m)
        return keep, held, policy, lost

    async def chat(
        self,
        messages: list[dict],
        *,
        role: str = "chat",
        tools: list[dict] | None = None,
        on_text: TextCB | None = None,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tool_choice: str | dict | None = None,
        effort: str | None = None,
        response_format: dict | None = None,
        fallback: bool = True,
        no_share: bool = False,
        allow_cloud_images: Callable[[], bool] | None = None,
        structured_tool: tuple[dict, str | dict] | None = None,
        on_reasoning: Callable[[str | None], Awaitable[None] | None] | None = None,
        think: bool | str | None = None,
        think_off: bool = False,
        timeout_s: float | None = None,
        auto_expanded: bool = False,
    ) -> LLMResult:
        """think_off=True：这次调用显式关思考（llm_kinds 的 thinking = off），不看设置里的思考模式开关，按这家模型自己的关法发（thinking.off）。
        timeout_s：这一次请求（发出到收完）最多等多久，只收紧不放宽 total_timeout_s；排队等模型门的时间不算。
        no_share：不许走朋友分享的来源（读图），候选和每个候选的路都滤掉朋友的，降级也一样。
        allow_cloud_images: live permission for sending image bytes to a paid provider；None 在边界只允许 OWN 来源收图（诊断/测试自检除外，
        显式放行合成测试图），需要外发云/付费/分享来源的调用方必须传授权回调。
        think="off"：一步出一小段 JSON 的调用（thinking.off）：认得出关法的模型显式关思考，不看设置里的开关。
        think=False：同 think="off"（thinking.off 是同一个实现）：显式关思考、不看设置里的开关（手机操作器、浏览器 agent 的每一步这类一步一调的小调用，见 thinking.phone_steps / browser_steps）。
        on_reasoning：思考增量逐块推给它；一段思考结束（开始写正文 / 调工具 / 这次请求结束或失败换路）时推一次 None。
        思考不算「已输出」：推过思考后出错照样换路重来（端上多一段思考）。
        structured_tool=(工具, tool_choice)：带 json_schema 的 response_format 时，实际调用的来源只支持工具交结果（cfg.structured_mode = tool）
        就改用这个工具交，不再带 json_schema（按每个候选各自判断，回退到别的来源时跟着换）。"""
        from ..conf import switches

        switches.check()  # 后台功能的活（switches.scope）在每次调模型前看一眼总开关：关了就不调（SwitchedOff 由作业入口接住）
        self.sources.sync()
        generation = self._maybe_generation()
        ensure_cd = getattr(self.sources, "ensure_share_cooldowns", None)
        if callable(ensure_cd):
            try:
                ensure_cd()
            except Exception:
                log.exception("restore share cooldowns")
        if not any(m.get("role") == "user" for m in messages):
            messages = messages + [{"role": "user", "content": "继续。"}]  # retro R13：至少一条 user
        last_err: Exception | None = None
        tried_any = False
        prio = model_gate.guess(role)
        diagnostic = role == "diagnostic"
        explicit_check = role in ("diagnostic", "test")
        bg = False if diagnostic else not share_allowed(role)
        skipped: list[tuple[str, str | None]] = []  # 没用上的共享来源（冷却中跳过 / 这次出错），回复上注明为什么换了来源
        errs: dict[str, Exception] = {}  # 候选模型（来源）-> 它最后的错：都不行时逐个说
        blocked_sources: list[dict] = []  # 因明确健康阻塞而没发请求的来源：不能说成「刚刚试过」
        attempted_models: set[str] = set()
        orig = messages
        has_images = image_fit.has_images(orig)
        # 边界显式决定：调用方没给 live 授权回调时，图片默认只允许 OWN/本地来源接收；需要发往云/付费/分享来源必须显式传回调。
        # 诊断/测试自检仅在确实是合成测试图时显式放行，避免普通用户真实图片借诊断/测试角色绕过图片外发授权。
        cloud_images = allow_cloud_images
        if has_images and cloud_images is None:
            cloud_images = (_allow_test_cloud_images
                            if explicit_check and _only_synthetic_probe_images(orig) else _deny_cloud_images)

        def can_send_to(provider) -> bool:
            return not (has_images and provider_kind(provider) != OWN and not cloud_images())

        auto_expanded = bool(auto_expanded or AUTO_EXPANDED.get())
        plan = self.request_plan(role, model, allow_cloud_images=cloud_images, bg=bg, no_share=no_share, has_images=has_images,
                                 fallback=fallback, auto_expanded=auto_expanded)
        cands = plan["models"]
        held = plan["held"]
        policy = plan["policy"]
        lost = plan["lost"]
        auto_held = [h for h in held if h.get("auto_expanded_blocked")] if auto_expanded else []
        auto_blocked = list(plan.get("auto_blocked") or []) if auto_expanded else []

        def _raise_auto_blocked(inner: Exception | None) -> None:
            primary = plan.get("primary") or (self.sources.source_info(cands[0]) if cands else None) or {}
            if auto_held:
                src = auto_held[0]
                final = LLMError(
                    f"自动扩展只允许使用可信本地免费算力，没有改用付费来源「{src.get('name', '')}」：{inner or '本地免费来源当前不可用'}",
                    getattr(inner, "status", None), "paid_fallback_needs_ok")
                final.paid_source = {"id": src.get("id", ""), "name": src.get("name", "")}
            else:
                # 没有真正的付费来源被拦：不把未知本地代理 / 平台壳伪装成付费来源。
                final = LLMError(
                    f"自动扩展只允许使用可信本地免费算力，当前没有可用的可信本地来源：{inner or '本地免费来源当前不可用'}",
                    getattr(inner, "status", None), "no_source")
            final.primary = {"id": primary.get("id", ""), "name": primary.get("name", "")}
            final.inner = inner
            raise final

        if auto_expanded and not cands and (auto_held or auto_blocked):
            _raise_auto_blocked(plan.get("primary_error") and
                                LLMError(plan["primary_error"].get("message") or "本地免费来源不可用", None,
                                         plan["primary_error"].get("kind") or "unknown"))
        if not cands and not held and has_images and not cloud_images():
            raise LLMError("No permitted provider for original image", 415, "image")
        if not cands and held and policy != "ask":
            if lost:
                raise LLMError(lost.get("state_msg") or str(lost.get("state") or ""), None, lost.get("kind") or "share_error")
            if plan.get("primary_error"):
                pe = plan["primary_error"]
                raise LLMError(pe.get("message") or "没有可用的模型来源", None, pe.get("kind") or "unknown")

        sofar = {"text": ""}  # 这次调用已经推给调用方的正文：中途断流后重试 / 换来源时带上它接着往下写（T-165）
        # 用户当面等着、只剩最后一条路（G-C8-05）：首字也限时，限流等待和连接重试都截在同一个时限里，到点照实报「模型不可用」，不让他干等几分钟
        solo_s = float(getattr(self.cfg, "solo_first_token_timeout_s", 30) or 0) if prio <= model_gate.USER else 0.0
        solo_until: float | None = None
        resource_lease_blocked: set[str] = set()
        for ci, mdl in enumerate(cands):
            # 结构化输出按这次实际调用的来源选：只支持工具交结果的来源不带 json_schema
            rf, c_tools, c_choice = response_format, tools, tool_choice
            if structured_tool and response_format and response_format.get("type") == "json_schema" and self.cfg.structured_mode(mdl) != "json_schema":
                rf, c_tools, c_choice = None, [structured_tool[0]], structured_tool[1]
            err_before = last_err
            # 用户来源之间（R24.4）：还有下一个来源就算有备用路，502/503、连不上立即切，不在这条路上退避重试
            # 「有备用」只算真有后端的候选：平台组一个后端都没有（新装的 Core）时，排在共享后面的平台模型不是备用，
            # 否则只有一个共享来源也被当成有备用、首字被截到 SHARE_FIRST_TOKEN_S，兑换后的第一句话撞上慢一点的路就报超时
            # 备用只算统一候选里真实可尝试的后端路径：权限、后台/图片、健康、付费确认全部纳入同一判断。
            more_models = any(plan["by_model"].get(m) for m in cands[ci + 1:])
            rankable: list = [p["prov"] for p in plan["by_model"].get(mdl, [])]
            model_blocked: list[dict] = []
            for path in plan["paths"]:
                if path.get("model") != mdl or path.get("eligible") or path.get("held"):
                    continue
                prov = path.get("prov")
                reason = path.get("blocked_reason")
                rec = {"id": path.get("source_id") or "", "name": path.get("source_name") or mdl,
                       "kind": path.get("blocked_kind") or reason_error_kind(reason),
                       "reason_code": reason, "attempted": False, "retry_at": path.get("retry_at")}
                if not any(b["id"] == rec["id"] and b["reason_code"] == rec["reason_code"] for b in blocked_sources):
                    blocked_sources.append(rec)
                    model_blocked.append(rec)
                if prov is not None and getattr(prov, "sign", None):
                    skipped.append((prov.name, None))
            provs = await self.rank(rankable)
            pref_p = plan.get("preferred_platform") if isinstance(plan.get("preferred_platform"), dict) else None
            if pref_p and pref_p.get("alias") == mdl and pref_p.get("provider_name"):
                provs = sorted(provs, key=lambda p, _n=pref_p["provider_name"]: 0 if p.name == _n else 1)
            live: list = list(provs)
            if not live and model_blocked:
                rec = model_blocked[0]
                last_err = LLMError(f"模型来源「{rec['name']}」暂不可用（{rec['reason_code'] or '当前不可尝试'}）",
                                    None, rec["kind"])
                last_err.unavailable_sources = [rec]
                errs[mdl] = last_err
                continue
            # 只有这个模型确实还有可执行路径时才做图片转述，避免先替已阻塞/被付费策略拦下的来源发辅助模型请求。
            # 图片外发授权（allow_cloud_images）只决定转述来源能否收到原图，不能因为调用方显式给了回调就跳过转述。
            img_ctx = {"role": role, "bg": bg, "no_share": no_share, "allow_cloud_images": cloud_images, "outer_model": mdl}
            messages = await self.sources.images.prepare(orig, mdl, context=img_ctx) if has_images and not no_share else orig
            for pi, prov in enumerate(live):
                resource_id = getattr(getattr(prov, "resource", None), "resource_id", None)
                if resource_id in resource_lease_blocked:
                    continue
                has_alt = pi + 1 < len(live) or more_models
                call = {"identity": self._call_identity(prov, mdl), "owner": self._new_call_owner(), "leases": []}

                def af(err, _prov=prov, _call=call, **kw):
                    return self._apply_failure(_prov, mdl, err, identity=_call.get("result_identity") or _call["identity"], leases=_call["leases"], **kw)

                def cr(why_, sec_, *, scope="backend", _prov=prov, _call=call):
                    return self.cool_route(_prov, mdl, why_, sec_, scope=scope, identity=_call.get("result_identity") or _call["identity"], leases=_call["leases"])

                if prov.token_file and not prov.token_file.is_file():
                    last_err = LLMError(f"provider {prov.name} 的 token 文件不存在或为空：{prov.token_file}")
                    af(last_err, has_alt=has_alt, force=FailureEffect("credential_missing", 0.0, "backend"))
                    continue
                if not explicit_check:
                    status, why, retry_at, leases = self.acquire_route(prov, mdl, owner=call["owner"], generation=generation, acquire=True)
                    if status != "eligible":
                        info = self.sources.source_info(mdl) or {}
                        reason = why or ("probing" if status == "probing" else None)
                        rec = {"id": info.get("id", ""), "name": info.get("name") or mdl, "kind": reason_error_kind(reason),
                               "reason_code": reason, "attempted": False,
                               "retry_at": int(time.time() * 1000 + max(0.0, retry_at - time.monotonic()) * 1000) if retry_at else None}
                        if not any(b["id"] == rec["id"] and b["reason_code"] == rec["reason_code"] for b in blocked_sources):
                            blocked_sources.append(rec)
                            model_blocked.append(rec)
                        if prov.sign:
                            skipped.append((prov.name, None))
                        continue
                    call["leases"] = leases
                if not has_alt and solo_s > 0 and solo_until is None:
                    # 朋友的共享：请求体要经中继交给分享方、等它回第一块才有响应头，跨境链路上正常也要二三十秒；
                    # 中继自己到点会明确回 owner_timeout，这边按普通首字时限等，不提前放弃
                    solo_until = time.monotonic() + (max(solo_s, self.cfg.first_token_timeout_s)
                                                     if prov.sign or is_local_url(prov.base_url) else solo_s)
                tried_any = True
                attempted_models.add(mdl)
                share_retry = 0  # 共享来源在同一条路上已经快速重试了几次
                ctx_cut = False  # 撞了「上下文超长」后已按学到的长度裁过一次
                rl_waited, rl_n = 0.0, 0  # 这条路上因 429 已等了多久、等了几次（不占 max_retries）

                try:
                    for attempt in range(self.cfg.max_retries + 1 + (len(SHARE_RETRY) if prov.sign else RATE_LIMIT_TRIES)):
                        streamed = {"any": bool(sofar["text"])}
                        backed = False  # 这次出错已经记过后端退避
                        join = cutoff.Joiner(sofar["text"]) if sofar["text"] else None  # 接着出：去掉从头重抄的、和结尾重叠的字
                        att = {"text": "", "t0": None, "e": None}  # 这一次上游尝试收到的正文（记账：中途断流 / 取消按已收到的估输出）；sofar 是跨尝试累计的
                        redo = {"of": None}  # 这次尝试在模型门里被撤下重做时，前一笔被撤下的 usage 行（redo_of）

                        async def _cb(t: str, _j=join, _att=att) -> None:
                            _att["text"] += t
                            if on_text:  # 只有真推给调用方的文字才算「已输出」；没有 on_text（管线、定时任务）中途断流可以换路重来
                                if _j is not None and not (t := _j.feed(t)):
                                    return
                                streamed["any"] = True
                                sofar["text"] += t
                                r = on_text(t)
                                if asyncio.iscoroutine(r):
                                    await r

                        eff = None if mdl in self.cfg.model_options else (effort or self.cfg.effort_for(role))
                        # 设置 › 模型「思考模式」：按这家的开关字段改写请求（policies/trace.toml）；调用方写了 think=False 的不改
                        if think_off:
                            tpatch, echo = thinking.off(self.cfg, mdl, provider=prov), False
                        else:
                            tpatch, echo = ((thinking.off(self.cfg, mdl, provider=prov), False) if think == "off" else (thinking.off(self.cfg, mdl, provider=prov), False) if think is False
                                            else thinking.patch(self.cfg, mdl, role, response_format, provider=prov))
                        rseen = {"open": False}

                        async def _rcb(t: str | None, _r=rseen) -> None:
                            if on_reasoning is None or (t is None and not _r["open"]):
                                return
                            _r["open"] = t is not None
                            r = on_reasoning(t)
                            if asyncio.iscoroutine(r):
                                await r

                        sent = messages if join is None else [*messages, {"role": "assistant", "content": sofar["text"]},
                                                              {"role": "user", "content": prompts.render("blocks/turn_directives/cut_continue").strip()}]
                        solo_left = max(0.01, solo_until - time.monotonic()) if solo_until is not None and not has_alt else None

                        queue = self._share_queue(prov, has_alt)  # 这次请求排队用同一张票：并发满时在门外等、再排门重发（_gated）

                        async def _go(prov=prov, has_alt=has_alt, mdl=mdl, _cb=_cb, eff=eff, messages=messages, sent=sent, join=join, think=tpatch, echo=echo,
                                      _rcb=_rcb, solo_left=solo_left, _att=att, _redo=redo, rf=rf, c_tools=c_tools, c_choice=c_choice, queue=queue,
                                      _call=call) -> LLMResult:
                            _call["result_identity"] = None  # 发送前尚未固定本次结果身份
                            if not can_send_to(prov):  # Permission may change while the request is queued.
                                raise LLMError("Cloud image permission is off", 415, "image")
                            if not explicit_check:
                                now_m = time.monotonic()
                                active = [(k, self.health.why.get(k)) for k in self._route_keys(prov, mdl)
                                          if self.health.until(k) > now_m]
                                blocked_now = next(((k, why) for k, why in active if why != "rate"), None)
                                if blocked_now is not None:
                                    raise LLMError(f"模型来源在排队期间已阻塞（{blocked_now[1] or 'blinded'}）", None, "source_gone")
                                if not self._owns_leases(_call["leases"]):
                                    st_, _why_, _retry_, leases_ = self.acquire_route(prov, mdl, owner=_call["owner"], generation=generation, acquire=True)
                                    if st_ != "eligible":
                                        raise LLMError(f"来源 {prov.name} 的恢复资格已过期并被其他请求接走", None, "source_gone")
                                    _call["leases"] = leases_
                            if not explicit_check and self.sources.managed:
                                cur_policy = self.sources.paid_policy() or "ask"
                                _info = self.sources.source_info(mdl) or {}
                                _skip_hold = bool(model and fallback and not bg and not self.cfg.is_disabled(model) and mdl == model)
                                if _info.get("paid") and cur_policy != "allow" and not _skip_hold and self._is_paid_backup(mdl, _info, self._ordered_sources(), False):
                                    raise LLMError("排队期间付费授权已变化，不再自动使用付费来源", None, "paid_fallback_needs_ok")
                            cur_id = self._identity_current(_call["identity"], allow_user_key_change=bool(prov.user and not prov.sign))
                            if cur_id is None:
                                raise LLMError(f"来源 {prov.name} 在排队时换了来源身份 / 会话，这次不用旧调用", None, "source_gone")
                            if prov.sign and cur_id.get("version") != _call["identity"].get("version"):
                                raise LLMError(f"分享来源 {prov.name} 在排队时重新兑换，这次不用旧会话", None, "source_gone")
                            _call["identity"] = cur_id
                            turn_context.PRIORITY.set(prio)  # 自己的 task 里：发给朋友分享时带上档位（_once 的 pam_tier）
                            _att["e"] = model_gate.ENTRY.get()  # 这次在途调用：首字时刻由 model_gate.first_token() 记在它上面；被撤下重做时每次重新取
                            _att["t0"] = (_att["e"].clk if _att["e"] is not None else time.monotonic)()
                            actual_identity = dict(_call["identity"])
                            token = self._token_now(prov, mdl=mdl, generation=generation, explicit_check=explicit_check, identity=_call["identity"],
                                                    identity_out=actual_identity)  # 进了门再读 key：排队时用户删了来源或换了 key，不带旧 key 发出去
                            _call["identity"] = actual_identity
                            # 请求已经发出后，结果只属于实际使用的凭据版本；之后换 key 不得重绑旧结果。
                            _call["result_identity"] = {**actual_identity, "_frozen": True}
                            try:
                                async with asyncio.timeout(min(self.cfg.total_timeout_s, timeout_s) if timeout_s else self.cfg.total_timeout_s) as total:
                                    first_s = (min(self.cfg.first_token_timeout_s, SHARE_FIRST_TOKEN_S) if prov.sign else self.cfg.first_token_timeout_s) if has_alt else solo_left
                                    local_chat = (role == "chat" and prio <= model_gate.USER and not prov.sign
                                                  and getattr(prov, "engine_confirmed", False) and is_local_url(prov.base_url)
                                                  and not self.proxy_of(prov))
                                    res = await self._once(prov.base_url, token, mdl, sent, c_tools, _cb, temperature, max_tokens, c_choice, eff,
                                                           rf, meta_filter=role in ("chat", "subagent"), wire_model=prov.upstream_model(mdl), prov=prov,
                                                           first_token_s=first_s, headers_extra={"X-Familiar-Queue": queue["ticket"]} if queue else None,
                                                           think=think, echo=echo, rcb=_rcb if on_reasoning else None,
                                                           may_send=lambda: can_send_to(prov),
                                                           local_limits=(total, timeout_s) if local_chat else None)
                            except asyncio.CancelledError:
                                # 被当面说话撤下（模型门排回去重做）或调用方取消（用户停了、这一圈被叫停）：请求已经发出去，上游多半已经按输入计了费，
                                # 已经流出来的字也算输出——按实际消耗记一笔（没有上游用量，估算，estimated=1）；被撤下的记 preempted，重做那次的 redo_of 指回它
                                cut = "preempted" if self.gate.was_preempted(asyncio.current_task()) else "cancelled"
                                row = await self._account_off_loop(prov, mdl, role, bg, status=cut, sent=sent, tools=tools, out=_att["text"], redo_of=_redo["of"], prio=prio, **_timing(_att))
                                if cut == "preempted":
                                    _redo["of"] = row
                                raise
                            finally:
                                await _rcb(None)
                            if join is not None:
                                res = await self._resumed(res, join, sofar, on_text)
                            return res

                        try:
                            # 过模型门：按后端名额排队；被用户当面说话撤掉的（还没吐字）门里自己排回去重做
                            res = await self._gated(prov, _go, queue, prio=prio, preemptible=lambda s=streamed: not s["any"],
                                                    cost=estimate_prompt(sent, c_tools))  # 按每分钟字数限流（tpm）扣：估这次发出去的输入
                            self.gate.ok(prov)
                            # 记账：上游给了用量就用它，没有就按已收到的字估（estimated=1）；写入只有 usage.record 一处，调用点不再自己记
                            row = await self._account_off_loop(prov, mdl, role, bg, status="ok", usage=res.usage, sent=sent, tools=tools, out=_result_text(res),
                                                redo_of=redo["of"], prio=prio, **_timing(att))
                            if self._silent_overflow(res, mdl, sent, c_tools):
                                # 上游没报错、却以 length 收尾且几乎没输出：输入已顶满窗口，按上下文超长走下面同一套分流
                                raise LLMError(f"{prov.name} 输入接近上下文窗口、没有输出（finish_reason=length），按上下文超长处理",
                                               None, "context", egress.host_of(prov.base_url), bool(self.proxy_of(prov)))
                            done_identity = call.get("result_identity") or call["identity"]
                            ok_mark = self._mark_success(prov, mdl, role, identity=done_identity, leases=call["leases"])
                            if ok_mark:
                                self._note_success_usage(prov, mdl, res.usage)
                            # 半截续写在门外：每次续写各占一次名额、各记一行（continues 指回上面这行）
                            res = await self._continue_cut(role, prov, has_alt, mdl, messages, c_tools, _cb, temperature, max_tokens, c_choice,
                                                           eff, rf, res, tpatch, echo, bg=bg, prio=prio, row=row,
                                                           identity=done_identity, leases=call["leases"])
                            res.provider = prov.name
                            _stamp_usage(res, mdl)
                            res.fallback_from = next(((n, c) for n, c in skipped if n != prov.name), None)
                            if SHARE_OK.get() is not False and ok_mark:  # 「正在使用」只跟用户发起的回合：后台一轮走了别的来源不改它
                                self.served[role] = (mdl, prov.name, time.time())
                                self._served_generation[role] = generation
                            return res
                        except asyncio.CancelledError:
                            raise
                        except LLMError as e:
                            if e.kind == "too_long":
                                last_err = e
                                af(e)
                                break
                            last_err = e
                            if e.kind == "resource_lease_unknown":
                                # Provider request began, then lease ownership was lost. The upstream outcome
                                # cannot be recovered, so stop the whole candidate chain without retry/fallback.
                                af(e)
                                raise
                            if e.kind == "resource_lease_unavailable":
                                if resource_id:
                                    resource_lease_blocked.add(resource_id)
                                af(e)
                                break
                            # 记账：已经出了字、或超时 / 断开（请求发出去、上游可能还在算）的失败按已发出的输入 + 已收到的输出估一笔；上游明确拒绝（4xx / 5xx 状态、连不上）没算，不记
                            if att["text"] or (not prov.sign and e.status is None and e.kind == "timeout"):
                                await self._account_off_loop(prov, mdl, role, bg, status="failed", sent=sent, tools=tools, out=att["text"], redo_of=redo["of"], prio=prio, **_timing(att))
                            if streamed["any"]:  # 已经出了半段：下一次（同一条路重试或换来源）带着已写的接着往下写，不从头重放
                                log.warning("%s 流到一半出错（已出 %d 字），接着出：%s", prov.name, len(sofar["text"]), str(e)[:200])
                            if e.kind in ("source_gone", "config"):
                                af(e)
                                break
                            if image_fit.has_images(messages) and is_image_fault(e):
                                # 和带的图有关：说明按「去掉这张图重试」讲；这些图本会话不再带给这个模型，再发一次就只送文字
                                if e.kind not in ("vision", "share_too_large"):
                                    e.kind = "image"
                                try:
                                    self.sources.images.failed(mdl, messages, e)
                                except Exception:  # 记不下不影响报错
                                    log.exception("images.failed")
                            if prov.sign:
                                skipped.append((prov.name, share_code(str(e)) or ("relay_down" if e.kind == "share_relay_down" else None)))
                            if prov.sign and share_retry < len(SHARE_RETRY) and "owner_timeout" in str(e):
                                await asyncio.sleep(SHARE_RETRY[share_retry])
                                share_retry += 1
                                continue
                            if e.cool is not None:
                                # 共享算力来源（share_receive.cool_seconds）：额度用完冷却到明天 0 点、被踢 / 撤销一直冷却、不在线 60 s；立即用下一个来源
                                af(e, has_alt=has_alt,
                                                    force=FailureEffect(str(share_code(str(e)) or e.kind.removeprefix("share_") or "share_error"),
                                                                        float(e.cool), "source"))
                                break
                            if e.kind == "vision":
                                # 视觉服务端出错（图片编码器挂了 / 起不来；有的服务连纯文字也一起失败）：同一张图重发多半一样，
                                # 冷却这条「来源 × 模型」、立即换下一条路 / 下一个模型；都不行时最后的报错按 vision 说明
                                log.warning("%s 的视觉服务出错，冷却 %.0f s 并换路：%s", prov.name, image_fit.cool_s(), str(e)[:200])
                                cr("vision", image_fit.cool_s(), scope="route")
                                break
                            if e.kind == "context":
                                # 上下文超长：记下「这个后端 × 模型」大约能读多少 token（这次预算估算的六成，与已有值取小，落盘）
                                request_tokens = estimate_budget(messages, c_tools)
                                learned = self._learn_ctx(prov.name, mdl, messages, c_tools)
                                af(e)
                                if role in CHAT_CONTEXT_ROLES:
                                    # 聊天类：不在这一层裁，交给回合层强制压缩后重试（context-budget.md §8.2）
                                    log.warning("%s 上下文超长（约 %d token，学到上限 %d），交回合层压缩", prov.name, request_tokens, learned)
                                    overflow = LLMError(str(e), e.status, "context", e.host, e.proxied)
                                    overflow.learned_ctx = learned
                                    raise overflow from e
                                if not ctx_cut:
                                    # 管线类没有回合层：按学到的上限删掉较早的对话，在同一条路上再试一次
                                    ctx_cut = True
                                    # 下一次仍在 _once_body 按新窗口组装、整组裁剪和检查。
                                    continue
                                break
                            why = e.kind if e.kind in ("auth", "forbidden", "quota") else None
                            if why and not prov.sign:
                                # key 不对 / 没权限 / 额度用完：下一条照样错，冷却这个来源（列表打标），立即换下一个
                                af(e, force=FailureEffect(why, SOURCE_COOL_S[why], "backend"))
                                break
                            if e.status in (401, 403):
                                af(e)
                                break  # 换 provider
                            if e.status == 502 and "Connection refused" in str(e):
                                cr("upstream", NETWORK_COOL_S, scope="route")  # relay 上游没起：这个模型冷却
                                break
                            if e.status is not None and e.status not in RETRYABLE:
                                af(e)
                                break  # 400/404 等：换 provider / 模型
                            if e.status == 429 or (e.status is not None and e.status >= 500 and not prov.sign):
                                # 后端限流 / 出错：整个后端一起退避（模型门），别的后台调用也在门口等，不各自狂重试
                                delay = self.gate.backoff(prov, e.status, getattr(e, "retry_after", None))
                                backed = True
                            else:
                                delay = 0.0
                            rl_cap = RATE_LIMIT_WAIT_S if solo_until is None else min(RATE_LIMIT_WAIT_S, rl_waited + solo_until - time.monotonic())
                            if e.status == 429 and not prov.sign:
                                # 限流：列表打标；还有别的路 / 别的来源就冷却这条、立即换，不在被限流的路上等
                                af(e, force=FailureEffect(
                                    "rate", max(delay, SOURCE_COOL_S["rate"]) if has_alt else max(delay, 1.0), "route"))
                                if has_alt:
                                    break
                            if e.status == 429 and pi + 1 == len(live) and ci + 1 == len(cands) and not prov.sign and rl_waited < rl_cap:
                                delay = max(1.0, min(delay, rl_cap - rl_waited))
                                log.warning("%s 限流（429），%.0f s 后在同一条路上重试（已等 %.0f s）", prov.name, delay, rl_waited)
                                await self._pause(prio, delay)
                                rl_waited += delay
                                rl_n += 1
                                continue
                            if has_alt and e.status in (502, 503):
                                # 自建 Strata 引擎被停/重启时回 503（heyi 卡被外部 H3 队列借走就是这样）：
                                # 有备用路就立即切过去并冷却这条路，不在正在重启的引擎上退避重试
                                cr("upstream", NETWORK_COOL_S, scope="backend")
                                break
                        except httpx.PoolTimeout as e:
                            # 等本机连接池的空位超时（G-C2-19）：是本机这边同时发的太多，不是这条路坏了——不冷却路线、不记后端退避；
                            # 在同一条路上再排一次，次数用完换下一条
                            last_err = _transport_err(prov, e, self.proxy_of(prov))
                            log.warning("%s 等连接池空位超时（runs.toml model.http_pool），不算这条路故障", prov.name)
                            if attempt - share_retry - rl_n < self.cfg.max_retries:
                                continue
                            af(last_err)
                            break
                        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ProxyError) as e:
                            last_err = _transport_err(prov, e, self.proxy_of(prov))
                            if prov.sign:
                                skipped.append((prov.name, None))
                            if prov.sign and share_retry < len(SHARE_RETRY):
                                await asyncio.sleep(SHARE_RETRY[share_retry])
                                share_retry += 1
                                continue
                            if has_alt or attempt - rl_n >= self.cfg.max_retries:
                                af(last_err, has_alt=has_alt)
                                break  # 还有别的路就直接换下一个 provider
                            # 最后一条路：隧道重连常有几秒空档，按退避重试（连接没建立，不会重复输出）
                        except (httpx.HTTPError, TimeoutError) as e:
                            if att["text"] or (not prov.sign and isinstance(e, (httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError, TimeoutError))):
                                await self._account_off_loop(prov, mdl, role, bg, status="failed", sent=sent, tools=tools, out=att["text"], redo_of=redo["of"], prio=prio, **_timing(att))
                            last_err = _transport_err(prov, e, self.proxy_of(prov)) if isinstance(e, httpx.HTTPError) else \
                                LLMError(type(e).__name__, None, "timeout", egress.host_of(prov.base_url), bool(self.proxy_of(prov)))
                            if streamed["any"]:
                                log.warning("%s 流到一半断了（已出 %d 字），接着出：%s", prov.name, len(sofar["text"]), str(last_err)[:200])
                            if prov.sign:
                                skipped.append((prov.name, "owner_timeout" if isinstance(e, TimeoutError) else None))
                            if prov.sign and share_retry < len(SHARE_RETRY) and isinstance(e, httpx.TransportError):  # 总超时不再试
                                await asyncio.sleep(SHARE_RETRY[share_retry])
                                share_retry += 1
                                continue
                            if solo_until is not None and not has_alt and isinstance(e, (httpx.TimeoutException, TimeoutError)):
                                af(last_err)
                                break  # 用户等着的最后一条路超时：不再重试，马上告诉他模型不可用
                            if has_alt and isinstance(e, (httpx.TransportError, TimeoutError)):
                                # 路径级故障且还有别的路（隧道端口在但上游断开 / 上游不回）：秒切，不在坏路上退避重试。
                                # 断开类先立即重试一次（连接池里的旧连接可能刚被对端关掉），超时类直接切
                                if attempt == 0 and not isinstance(e, (httpx.TimeoutException, TimeoutError)):
                                    continue
                                # 超时（首字总时限 / 读超时）不硬判网络故障、不冷却后端：慢本地推理模型冷启动 / 长思考会被误杀；
                                # 统一交给 classify_failure（timeout 不污染来源健康），只有明确的连接类故障才冷却。
                                af(last_err, has_alt=True)
                                break
                        if solo_until is not None and not has_alt and time.monotonic() >= solo_until:
                            break  # 最后一条路的时限用完了：照实报错
                        if attempt - share_retry - rl_n < self.cfg.max_retries:
                            if backed:
                                await self._pause(prio, self.gate.cooling(prov))
                            else:
                                await self._pause(prio, self.gate.backoff(prov, getattr(last_err, "status", None), getattr(last_err, "retry_after", None)))
                        else:
                            # 重试耗尽后，明确的传输 / 网关不可用同样进入冷却（覆盖最后一条路的 ReadError）。
                            af(last_err or LLMError("请求失败"), has_alt=has_alt)
                            break
                finally:
                    for _lease in list(call["leases"]):
                        self.health.release_probe(_lease)
            if last_err is not None and last_err is not err_before:
                errs[mdl] = last_err
        if not tried_any and last_err is None:
            last_err = LLMError("没有 provider 服务这些模型")
        if auto_expanded and (auto_held or auto_blocked):
            inner = last_err
            if inner is None and plan.get("primary_error"):
                pe = plan["primary_error"]
                inner = LLMError(pe.get("message") or "本地免费来源不可用", None, pe.get("kind") or "unknown")
            _raise_auto_blocked(inner)
        if held and policy == "ask":
            # 主力都不行、后面只剩用户付费 key：不自动用，问用户一次（答了记在 models.paid_fallback）。
            # 主力是失效的朋友共享时（T-075），原因按共享失效的说法讲
            if last_err is None and plan.get("primary_error"):
                pe = plan["primary_error"]
                last_err = LLMError(pe.get("message") or "主力来源不可用", None, pe.get("kind") or "unknown")
            if lost and (last_err is None or not cands):
                first = lost
                last_err = LLMError(lost.get("state_msg") or str(lost.get("state") or ""), None, lost.get("kind") or "share_error")
            else:
                first = plan.get("primary") or (self.sources.source_info(cands[0]) if cands else None) or lost or {}
            final = LLMError(f"主力来源「{first.get('name', '')}」不可用，没有自动改用付费来源「{held[0].get('name', '')}」：{last_err}",
                             getattr(last_err, "status", None), "paid_fallback_needs_ok")
            final.paid_source = {"id": held[0].get("id", ""), "name": held[0].get("name", "")}
            final.primary = {"id": first.get("id", ""), "name": first.get("name", "")}
            final.inner = last_err
            try:
                self.sources.on_paid_block(final, role)
            except Exception:  # 提示发不出不影响报错
                log.exception("on_paid_block")
            raise final
        if held and lost and not cands:  # 选过「不换」：照共享失效的原因报，不改用付费 key
            raise LLMError(lost.get("state_msg") or str(lost.get("state") or ""), None, lost.get("kind") or "share_error")
        if blocked_sources and not attempted_models:
            final = LLMError(str(last_err), getattr(last_err, "status", None), getattr(last_err, "kind", None))
        else:
            final = LLMError(f"所有模型/provider 均失败：{last_err}", getattr(last_err, "status", None), getattr(last_err, "kind", None))
        final.host, final.proxied, final.foreign = (getattr(last_err, "host", ""), getattr(last_err, "proxied", False), getattr(last_err, "foreign", False))
        unavailable = list(blocked_sources)
        for m, e in errs.items():
            if m not in attempted_models:
                continue
            info = self.sources.source_info(m) or {}
            sid = info.get("id", "")
            if any(u.get("id") == sid and u.get("attempted") for u in unavailable):
                continue
            reason = getattr(e, "kind", None)
            unavailable.append({"id": sid, "kind": reason or "unknown", "reason_code": reason,
                                "attempted": True, "retry_at": None,
                                "name": info.get("name") or m})
        if unavailable:
            final.unavailable_sources = unavailable
            final.blocked = not attempted_models and bool(blocked_sources)
        attempted_errs = [(m, e) for m, e in errs.items() if m in attempted_models]
        if len(attempted_errs) > 1 and self.sources.managed:  # 只把真实尝试过的来源错误放进 per_source；冷却跳过的不能说成「试过」
            final.per_source = [((self.sources.source_info(m) or {}).get("name") or m, e) for m, e in attempted_errs]
        raise final

    async def _account_off_loop(self, *args, **kwargs) -> int | None:
        """取消也要等本次记账结束，避免重试或结算越过这笔用量。"""
        at = time.time()
        worker = asyncio.create_task(write_off_loop(self._account, *args, at=at, **kwargs))
        cancelled = None
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError as exc:
                cancelled = exc
        if cancelled is not None:
            raise cancelled
        return worker.result()

    def _account(self, prov, mdl: str, role: str | None, bg: bool, *, status: str = "ok", usage: dict | None = None, sent: list[dict] | None = None,
                 tools: list[dict] | None = None, out: str = "", redo_of: int | None = None, prio: int | None = None,
                 ttft_ms: int | None = None, dur_ms: int | None = None, continues: int | None = None,
                 at: float | None = None) -> int | None:
        """记账的唯一出口（ledger.py）：一次上游尝试实际消耗的 token，按来源（来源 id、自己的 / 朋友的 / 付费的）、前台 / 后台。
        上游给了用量（朋友分享的是分享方结算的那份）就用它；没有就按发出去的消息 + 工具估输入、按已收到的字估输出，estimated=1。返回 usage 行号。"""
        if (ledger.CTX.get() or {}).get("settled_elsewhere"):  # 朋友代跑的由分享方结算那一步记（compute_share.store.add_usage）
            return None
        try:
            cache_meta = _cache_usage_meta(usage)
            u = dict(usage or {})
            est = not (int(u.get("prompt_tokens") or 0) or int(u.get("completion_tokens") or 0))
            if est:
                u = {"prompt_tokens": estimate_prompt(sent, tools) if sent is not None else 0, "completion_tokens": estimate(out) if out else 0}
            elif out and not int(u.get("completion_tokens") or 0):
                u["completion_tokens"] = estimate(out)  # 上游只给了输入用量、没给输出：已经收到的字不能记成 0
                est = True
            name = (prov.name or "").strip()
            if name.startswith("test#"):
                sid = "diagnostic"
            elif name.startswith(("user:", "share:")) and "#" in name:
                sid = name.rsplit("#", 1)[-1]
            elif is_verified_local_platform_provider(prov):
                sid = f"platform:{name}" if name else "platform"
            else:
                sid = f"platform:{name or 'remote'}"
                # tunnel 等名称本身永久排除。仅中性名称可能被本机引擎复用，需另存本次归属。
                if name and not non_local_source_name(name):
                    details = json.loads(cache_meta["usage_details_json"] or "{}")
                    details.update(schema=_USAGE_DETAILS_SCHEMA, platform_local=False)
                    cache_meta["usage_details_json"] = json.dumps(details, separators=(",", ":"))
            return self.usage.record(sid, provider_kind(prov), mdl, u, bg, status == "preempted", status=status, estimated=est, redo_of=redo_of,
                                     role=role, tier=prio, ttft_ms=ttft_ms, dur_ms=dur_ms,
                                     continues=continues, at=at, **cache_meta)
        except Exception:  # 记不下用量不影响这次调用
            log.exception("source usage")
            return None

    def _token_now(self, prov, mdl: str, generation: str | None = None, *, explicit_check: bool = False,
                   identity: dict | None = None, identity_out: dict | None = None) -> str | None:
        """进了模型门、真要发之前读 key：先把排队期间改过的来源应用上；用户来源被删了或改了地址就不发（key 只发往存它时的地址）。
        分享重新兑换是新的授权会话，旧调用不得自动消费新兑换的额度。mdl 必须由调用方显式传入（不得为 None/空）。"""
        if not isinstance(mdl, str) or not mdl:
            raise ValueError("_token_now requires an explicit model")
        if prov.user:
            self.sources.sync()
        if identity is not None:
            allow = bool(prov.user and not prov.sign)
            cur = self._identity_current(identity, allow_user_key_change=allow)
            if cur is None:
                raise LLMError(f"来源 {prov.name} 在排队时换了来源身份 / 会话，这次不用旧调用", None, "source_gone")
            if prov.sign and cur.get("version") != identity.get("version"):
                raise LLMError(f"分享来源 {prov.name} 在排队时重新兑换，这次不用旧会话", None, "source_gone")
            if isinstance(identity_out, dict):
                identity_out.clear()
                identity_out.update(cur)
        if not prov.user and generation is not None and self._maybe_generation() != generation:
            raise LLMError(f"来源 {prov.name} 在排队时配置变了，这次不用旧目标", None, "source_gone")
        if prov.user and mdl and self.cfg.is_disabled(mdl) and not explicit_check:
            raise LLMError(f"来源 {prov.name} 在排队时被停用，这次不用它", None, "source_gone")
        if prov.user and not any(
                p.name == prov.name and p.base_url == prov.base_url
                and (mdl is None or (p.serves(mdl) and p.upstream_model(mdl) == prov.upstream_model(mdl)))
                for p in self.cfg.providers):
            raise LLMError(f"来源 {prov.name} 在排队时被删掉、停用或改了模型/地址，这次不再用它", None, "source_gone")
        token = prov.read_token()
        if prov.token_file and not token:
            raise LLMError(f"provider {prov.name} 的 token 文件不存在或为空：{prov.token_file}", None, "config")
        return token

    @staticmethod
    async def _pause(prio: int, delay: float) -> None:
        """出错后再试前等一等：用户当面说话不在模型门口等退避，自己在这里等；其余调用下次进门时由门等到退避结束（大家一起等，不重复等）。"""
        if prio <= model_gate.USER and delay > 0:
            await asyncio.sleep(delay)

    async def _once(self, base, token, model, messages, tools, cb, temperature, max_tokens, tool_choice=None, effort=None,
                    response_format=None, meta_filter: bool = True, wire_model: str | None = None, prov=None,
                    first_token_s: float | None = None, headers_extra: dict | None = None, think: dict | None = None, echo: bool = False,
                    rcb: Callable[[str | None], Awaitable[None]] | None = None,
                    may_send: Callable[[], bool] | None = None,
                    local_limits: tuple[asyncio.Timeout, float | None] | None = None) -> LLMResult:
        # first_token_s：到第一块数据（响应头 + 第一条 SSE data）为止的时限，超时抛 TimeoutError 由 chat 换路；收到后不再限（总时长归 total_timeout_s）。
        # 思考增量也算数据：开着思考时首字晚，不会因此被当成连不上
        share = prov is not None and prov.sign is not None
        # 共享来源且首字时限够重发一次：先只等 SHARE_HEAD_S，一块数据都没有就收掉重发，第二次等到首字时限用完
        tries = 2 if share and first_token_s and first_token_s >= SHARE_HEAD_S + 5 else 1
        t0 = time.monotonic()
        noted = None  # 重发时写在状态行上的那句：第一块文字到了 / 这次调用结束就收起
        try:
            for n in range(tries):
                rid = secrets.token_hex(8) if share else None
                hx = {**(headers_extra or {}), "X-Familiar-Req": rid} if rid else headers_extra
                limit = first_token_s if first_token_s and first_token_s > 0 else None
                if tries == 2:
                    limit = SHARE_HEAD_S if n == 0 else max(5.0, first_token_s - (time.monotonic() - t0))
                send_cb = cb
                if noted is not None:
                    async def send_cb(t: str, _cb=cb) -> None:
                        nonlocal noted
                        if noted is not None:
                            noted(None)
                            noted = None
                        await _cb(t)
                try:
                    async with asyncio.timeout(limit) as first:
                        return await self._once_body(base, token, model, messages, tools, send_cb, temperature, max_tokens, tool_choice, effort,
                                                     response_format, meta_filter, wire_model, prov, first, hx, think, echo, rcb, may_send, local_limits)
                except (asyncio.CancelledError, TimeoutError, httpx.TransportError) as e:
                    gone = self._share_cancel(base, token, prov, rid) if rid is not None else None
                    if n + 1 >= tries or not isinstance(e, TimeoutError) or not first.expired():
                        raise
                    log.warning("%s：%.0f 秒没收到第一块数据，收掉这个请求重发一次", prov.name, SHARE_HEAD_S)
                    if noted is None and (told := WAIT_NOTE.get()):
                        told({"resend": True})  # 状态行写一句「通道有点慢，正在重新发出」
                        noted = told
                    try:
                        await asyncio.wait_for(asyncio.shield(gone), SHARE_CANCEL_WAIT_S)
                    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):  # 收不掉也照发：中继那边的上限照样兜底
                        pass
        finally:
            if noted is not None:
                noted(None)
        raise AssertionError("unreachable")  # pragma: no cover

    async def warm_share(self, prov) -> bool:
        """兑换成功后、第一句话发出之前：用聊天会用的同一个连接池向通道要一次额度（签名请求、不占额度、不进分享方的模型），
        把到通道的 TCP / TLS 先建好（国内到 CF 一次握手要 1–8 s，第一句话不再替它买单），也顺便确认通道和这个会话是通的。
        返回通不通；失败不改任何状态（失效、被撤销由后面的真请求按原因码处理）。"""
        if prov is None or prov.sign is None:
            return False
        url = f"{prov.base_url}/quota"
        headers = prov.sign("GET", url, b"")
        if token := prov.read_token():
            headers["Authorization"] = f"Bearer {token}"
        t0 = time.monotonic()
        try:
            async with asyncio.timeout(SHARE_WARM_S):
                r = await self._client(self.proxy_of(prov)).get(url, headers=headers)
            spent = (time.monotonic() - t0) * 1000
            # 预热的意义就是量出「到通道的 TCP+TLS 要多久」：这条日志是 P15「第一次很慢」时唯一能对的数（原来只有 debug 级）
            log.info("共享算力：预热 %s 用了 %.0f ms（HTTP %s）", prov.name, spent, r.status_code)
            return r.status_code < 500
        except (httpx.HTTPError, httpx.InvalidURL, ImportError, AttributeError, OSError, RuntimeError, TypeError, ValueError):
            log.info("共享算力：预热 %s 失败（%.0f ms，连接或通道超时 / 拒绝）", prov.name, (time.monotonic() - t0) * 1000, exc_info=True)
            return False

    def _share_cancel(self, base: str, token: str | None, prov, rid: str) -> "asyncio.Task":
        """不等这次共享请求了：告诉中继按 rid 收掉，分享方跟着停。中继在回头之前收不到这边断开，不明说它会一直做完、照算额度。
        不等结果、出错不管（中继那边的上限照样兜底）。"""
        async def go() -> None:
            url = f"{base}/cancel"
            headers = {"Content-Type": "application/json", "X-Familiar-Req": rid, **prov.sign("POST", url, b"{}")}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            try:
                async with asyncio.timeout(15):
                    await self._client(self.proxy_of(prov)).post(url, headers=headers, content=b"{}")
            except (httpx.HTTPError, httpx.InvalidURL, ImportError, AttributeError, OSError, RuntimeError, TypeError, ValueError):
                log.debug("share cancel %s failed", rid, exc_info=True)

        t = asyncio.get_running_loop().create_task(go())
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)
        return t

    async def _once_body(self, base, token, model, messages, tools, cb, temperature, max_tokens, tool_choice, effort,
                         response_format, meta_filter, wire_model, prov, first, headers_extra=None, think=None, echo=False, rcb=None,
                         may_send: Callable[[], bool] | None = None,
                         local_limits: tuple[asyncio.Timeout, float | None] | None = None) -> LLMResult:
        from .model_sources import scrub

        # model 是配置里的名字（model_options 按它查）；wire_model 是发给上游的真实模型名（用户来源的别名 src:<id> -> 上游模型）
        if image_fit.has_images(messages):  # 图片规整到这个模型安全的尺寸（policies/vision.toml / [image_limits]）
            messages = await asyncio.to_thread(image_fit.fit_messages, messages, image_fit.limits_for(self.cfg, model, wire_model))
        if self._provider_caps(model).get("supports_system") is False:  # 这个来源会丢掉 role=system：系统提示并入第一条用户消息（来源能力或设置 › 模型 手动开）
            messages = system_fold.fold(messages)
        messages = thinking.echo_messages(messages, echo)  # 本轮工具往来那几步的思考：要交回的服务商改名 reasoning_content，其余去掉
        body: dict[str, Any] = {"model": wire_model or model, "messages": messages, "stream": True}
        if response_format:
            body["response_format"] = response_format
        if tools:
            body["tools"] = tools
            body["tool_choice"] = tool_choice or "auto"
        if effort:
            body["reasoning_effort"] = effort
        body.update(self.cfg.model_options.get(model, {}))  # 例：Qwen 的 chat_template_kwargs.enable_thinking=false
        thinking.merge(body, think)  # 「思考模式」开关盖过上面那行里的思考字段（只对对话类角色，见 thinking.patch）
        if temperature is not None:
            body["temperature"] = temperature
        if max_tokens:
            body["max_tokens"] = max_tokens
        if prov is not None and prov.sign:
            body["pam_tier"] = model_gate.wire_name(model_gate.guess("share"))  # 分享方按这一档和他自己的请求同档排（compute_share.forward）
        budget = context_budget.budget_for(self.cfg, model, self.learned_ctx(model))
        reserve = max(budget.reserve, int(body.get("max_tokens") or 0), int(body.get("max_completion_tokens") or 0))
        fields = {k: v for k, v in body.items() if k not in ("messages", "tools")}
        lang = self.cfg.language

        def note_for(dropped):
            return {"role": "user", "content": context_fit.dropped_note(dropped, lang)} if dropped else None

        def with_note(kept, dropped):
            note = note_for(dropped)
            if note is None:
                return kept
            at = next((i for i, m in enumerate(kept) if m.get("role") != "system"), len(kept))
            return kept[:at] + [note] + kept[at:]

        def make_measure(rows):
            counter = None

            def measure(kept, dropped):
                nonlocal counter
                if not dropped:
                    return estimate_budget(kept, body.get("tools"), request_fields=fields)
                if counter is None:
                    counter = make_request_budget_counter(rows, body.get("tools"), request_fields=fields)
                return counter(kept, note_for(dropped))

            return measure

        limit = budget.window - reserve
        kept, dropped, over = context_fit.fit(body["messages"], limit, measure=make_measure(body["messages"]), tools_only=True)
        if over and budget.window <= SMALL_WINDOW_MAX_TOKENS:
            # 删完可删的旧工具组仍超（典型：最后一组里的超大工具结果 / 超大工具调用参数）：
            # 只在请求副本上按窗口比例裁剪 oversized 工具结果与 assistant.tool_calls 参数，再按原口径重算一次；
            # 正常大小（未超单条上限）的内容原样保留，库里的历史行不动。
            prepared, pruned = context_fit.prune_tool_results(body["messages"], budget.window, lang=lang)
            if pruned:
                kept, dropped, over = context_fit.fit(prepared, limit, measure=make_measure(prepared), tools_only=True)
        if over:
            raise LLMError(f"input about {budget.window - reserve + over} tokens / window {budget.window} / reserve {reserve}: too long", kind="too_long")
        body["messages"] = with_note(kept, dropped)
        if self._provider_caps(model).get("supports_consecutive_user") is False:
            body["messages"] = coalesce_wire_roles(body["messages"])
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        acc = StreamAccumulator()
        # 元叙述过滤只用于对话类自由文本回复；管线与结构化输出（JSON）原样保留，否则会截断 JSON
        mf = MetaFilter(self.cfg.strip_meta_preamble and meta_filter and not response_format)
        tf = thinking.ThinkStreamFilter() if meta_filter and not response_format else None  # 正文里的 <think>…</think> 当思考分出去
        raw_cb = cb
        ropen = {"on": False}

        async def think_out(t: str) -> None:
            if rcb is not None and t:
                ropen["on"] = True
                await rcb(t)

        async def think_end() -> None:
            if rcb is not None and ropen["on"]:
                ropen["on"] = False
                await rcb(None)

        async def cb(t: str) -> None:
            if tf is not None:
                t, th = tf.feed(t)
                if th:
                    await think_out(th)
            if t.strip():
                await think_end()
            kept = mf.feed(t) if t else ""
            if kept:
                await raw_cb(kept)

        async def finish() -> LLMResult:
            if tf is not None:
                vis, th = tf.flush()
                if th:
                    await think_out(th)
                if vis:
                    await cb(vis)
            await think_end()
            if acc.finish_reason is None and not (acc.text or acc.reasoning or acc._calls):
                # 一块内容都没收到、也没有结束标记：连接被掐了或网关吐了空壳，不是「模型回了个空回复」。当上游坏响应抛出去，走重试 / 换路
                raise LLMError("upstream_bad_body: 上游没有返回任何内容就结束了", 502, "upstream_bad_body", egress.host_of(url), bool(proxy))
            fb = acc.reasoning_fallback()
            if fb:
                await cb(fb)
            res = acc.result()
            res.from_reasoning = bool(fb)
            res.reasoning = "\n".join(x for x in (acc.reasoning.strip(), (tf.reasoning if tf is not None else None) or "") if x)
            tail = mf.finish(bool(res.tool_calls))
            if tail:
                await raw_cb(tail)
            res.text = mf.out
            res.model = res.model or wire_model or model
            return res

        async def fed(chunk: dict) -> str:
            added = acc.feed(chunk)
            if acc.r_added:
                await think_out(acc.r_added)
            if acc.c_added:
                await think_end()
            if added:
                await cb(added)
            return added

        # 共享连接池；SSE 每到一行就解析转发（aiter_lines 按到达的网络块切行，不攒缓冲），首块不等
        url = f"{base}/chat/completions"
        send: dict[str, Any] = {"json": body}
        prefill = 0.0
        if local_limits:
            # 按裁剪后的真实输入计，含系统文本和工具定义。首块、HTTP 读和整次请求
            # 三处都要容纳同一段预填；不改共享连接池、连接超时或调用方给定的上限。
            total, caller_limit = local_limits
            tokens = estimate_budget(body["messages"], body.get("tools"), request_fields=fields)
            prefill = _prefill_extra_s(tokens, self.cfg.first_token_timeout_s)
            if prefill:
                if not caller_limit:
                    total.reschedule(total.when() + prefill)
                # solo=0 不另设首块上限，仍要让 HTTP 读覆盖长输入。
                first.reschedule(first.when() + prefill if first.when() is not None else total.when())
                read_s = max(self.cfg.read_timeout_s, min(total.when(), first.when()) - asyncio.get_running_loop().time())
                send["timeout"] = httpx.Timeout(self.cfg.read_timeout_s, connect=self.cfg.connect_timeout_s, read=read_s)
        if prov is not None and prov.sign:  # 共享算力：签名要覆盖请求体原样字节，自己序列化
            raw_body = json.dumps(body, ensure_ascii=False).encode()
            headers.update(prov.sign("POST", url, raw_body))
            headers.update(headers_extra or {})
            send = {"content": raw_body}
        proxy = self.proxy_of(prov) if prov is not None else None
        if log.isEnabledFor(logging.DEBUG):
            log.debug("%s", request_size_line(body))
        if may_send is not None and not may_send():
            raise LLMError("Cloud image permission is off", 415, "image")
        async with self._client(proxy).stream("POST", url, headers=headers, **send) as resp:
            if resp.status_code >= 400:
                if resp.status_code == 413:  # 中继 / 上游嫌请求太大：记下多大、几条带图，日志里就能看出是哪条撑大的
                    log.warning("HTTP 413 from %s: %s", egress.host_of(url), request_size_line(body))
                raw = scrub((await resp.aread()).decode("utf-8", "replace"), token or "")[:500]
                err = LLMError(f"HTTP {resp.status_code}: {raw}", resp.status_code, None, egress.host_of(url), bool(proxy))
                err.retry_after = resp.headers.get("retry-after")
                if prov is not None and prov.cool:
                    err.cool = prov.cool(resp.status_code, raw)
                if prov is not None and prov.sign and share_code(raw) is None and (resp.status_code == 429 or resp.status_code >= 500):
                    err.kind = "share_relay_down"  # 不是中继自己的错误格式（CF 额度用完、网关出错）：中继整体用不了，不说成对方离线
                raise err
            ctype = resp.headers.get("content-type", "")
            if "text/event-stream" not in ctype:
                raw_body = await resp.aread()
                try:
                    data = json.loads(raw_body)
                except ValueError:
                    raise LLMError("upstream_bad_body: response is not valid JSON", 502, "upstream_bad_body", egress.host_of(url), bool(proxy)) from None
                if not isinstance(data, dict):
                    raise LLMError("upstream_bad_body: response is not a JSON object", 502, "upstream_bad_body", egress.host_of(url), bool(proxy))
                if err := _chunk_error(data, prov, token):  # 200 + {"error": …}：以前当成空回复成功返回
                    raise err
                first.reschedule(None)
                model_gate.first_token()  # 整块回来的也算收到首字：活跃并发里从预填充转成生成
                await fed(data)
                return await finish()
            lines = resp.aiter_lines()
            if prefill:
                lines = _local_stream_lines(lines, first, self.cfg.read_timeout_s)
            noticed = None
            saw_done = False
            try:
                async for line in lines:
                    line = line.strip()
                    if not line.startswith("data:"):
                        continue  # 注释行 ": ping" 等
                    data = line[5:].strip()
                    if prefill and first.when() is not None:
                        # 热缓存命中时不把未用掉的预填额度留给生成。
                        total.reschedule(min(total.when(), asyncio.get_running_loop().time() + self.cfg.total_timeout_s))
                    first.reschedule(None)  # 上游开始回了：之后只受 total_timeout_s / read_timeout_s 限制
                    model_gate.first_token()  # 活跃并发：从预填充转成流式生成（只第一次有效）
                    if data == "[DONE]":
                        saw_done = True
                        # 读完剩下的 chunked 结尾再退出：中途 break 会让 httpx 关掉连接，连接池就复用不了（bench 实测 10 次调用建 10 个连接）
                        try:
                            async with asyncio.timeout(2):
                                async for _ in lines:
                                    pass
                        except (TimeoutError, httpx.HTTPError):
                            pass
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(chunk, dict):
                        continue  # data: 123 / "ok" / [] 这类不是增量帧的东西：忽略（以前 "error" in 123 会抛 TypeError 冒出 chat 的错误分类）
                    if err := _chunk_error(chunk, prov, token):
                        raise err
                    if prov is not None and prov.sign and chunk.get("pam_notice"):
                        told = WAIT_NOTE.get()  # 分享方那边在排队 / 被撤下重做：这一轮的状态行写一句（后台面板也看得到），出字后收起
                        if told:
                            told({"text": str(chunk["pam_notice"])[:80]})
                            noticed = told
                    if await fed(chunk) and noticed:
                        noticed(None)
                        noticed = None
            finally:
                if noticed:
                    noticed(None)
            if not saw_done and acc.finish_reason is None and (acc.text or acc.reasoning or acc._calls):
                # 流到一半正常 EOF、既没有 [DONE] 也没有 finish_reason：不是完整回复，交给原重试 / 记账 / 续传路径
                raise httpx.RemoteProtocolError("peer closed connection without sending complete message body", request=resp.request)
        return await finish()

    async def chat_json(self, messages: list[dict], *, role: str, model: str | None = None, kind: str | None = None) -> Any:
        """要求模型只输出 JSON；解析失败带错误重问（默认 1 次，第二次还不行抛 ValueError）。
        次数 / 带不带错误 / 退避读 kind 的 KindCfg.retry（kind 不给就用默认：重问 1 次、带上上一次的输出和错误）。
        chat_json 只做形状重问，不做整次重试（call_retry 不读）；调用本身抛错直接抛。"""
        from .llm_kinds import kind_cfg

        msgs = list(messages)
        hint = "\n\n只输出一个合法 JSON，不要任何解释或 Markdown 围栏。"
        if not msgs:
            msgs = [{"role": "user", "content": hint.strip()}]
        elif isinstance(msgs[0].get("content"), list):  # 多段内容（图 + 字）：补在最后一段文字后面，没有文字段就加一段
            parts = [dict(x) if isinstance(x, dict) else x for x in msgs[0]["content"]]
            tx = next((x for x in reversed(parts) if isinstance(x, dict) and x.get("type") == "text"), None)
            if tx is not None:
                tx["text"] = (tx.get("text") or "") + hint
            else:
                parts.append({"type": "text", "text": hint.strip()})
            msgs[0] = {**msgs[0], "content": parts}
        else:
            msgs[0] = {**msgs[0], "content": (msgs[0].get("content") or "") + hint}

        cfg = kind_cfg(None, kind) if kind else None
        kw = cfg.json_kwargs(getattr(getattr(self, "cfg", None), "data_dir", None)) if cfg is not None else {}  # 两个开关都没开（默认）= 空：请求和以前完全一样

        async def call(t: llm_json.Try) -> str:
            res = await self.chat(msgs + t.fix, role=role, model=model, **kw)
            if cfg is not None and cfg.apply_params and res.finish_reason == "length":
                # 上游自己把输出截断了（我们这侧不设输出上限）：半截 JSON 带错误重问只会再被截断，所以不重问；整段还能解析就照用，解析不了就交给调用点（JsonTruncated）去跳过这一件
                try:
                    _reply_json(res.text)
                except ValueError:
                    llm_json.note(kind, "truncated")
                    raise llm_json.JsonTruncated(f"{kind} 的输出被上游截断（finish_reason=length）") from None
            return res.text

        with ledger.scope(kind=kind):  # 这一段里的模型调用记账带上类别
            out = await llm_json.parse_with_retry(call, retry=cfg.retry if cfg is not None else None, default=llm_json.Policy(max=1, feedback=True),
                                                  parse=_reply_json)
        if not out.ok:
            raise out.exc or ValueError("; ".join(out.errs))
        return out.data

    async def probe(self, model: str) -> tuple[bool, str, float]:
        """真实短问答探活（retro R2）：问 17+25，判断答案含 42。"""
        from . import kind_call
        from .llm_kinds import kind_cfg

        t0 = time.monotonic()
        try:
            r = await kind_call.chat(self, kind_cfg(None, "source.probe"), probe_messages(), role="chat", model=model, fallback=False)
            ok = "42" in r.text
            return ok, f"{r.text.strip()[:40]} via {r.provider}", time.monotonic() - t0
        except (LLMError, AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError) as e:
            return False, f"{type(e).__name__}: {str(e)[:200]}", time.monotonic() - t0
