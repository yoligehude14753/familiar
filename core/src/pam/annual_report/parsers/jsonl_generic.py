# 十家「一行一个 JSON」的源：Kimi / Grok / Muse / Qoder / CodeBuddy / Cursor transcripts / OpenClaw / Pi / Droid / Copilot。
# 这些源只差字段名，所以这里是「一张字段画像表 + 一个通用取字段器」；一行都对不上就认为这份文件不认识（返回 []）。
# A3 的其它模块（antigravity / dsh / gemini / sqlite）也复用本文件里的小工具：
#   in_year / year_bounds（按 tz 的本地年过滤行内事件时间）、split_input（把各家的 input 归到「不含缓存」的口径）、
#   Ledger（会话账本：逐轮用量切片 / 轮次 / 用户原话 / 首末时间）、guarded（宽捕获 + log.debug 后返回 []）。
# 放在本文件是因为它不 import 任何兄弟解析模块，另外四个模块单方向依赖它，不会成环。
#
# v4.2 §1.2 / §1.3（解析层根部改造，所有解析器共用这一份）：
#   - 处理器一律返回 `list[Session]`（干净源给 [s]，脏文件给 []），`guarded` 负责把「单个 / None / 列表」都归一成列表；
#   - 用量不再直接堆进 `Session.usage`，而是逐轮记进 `Ledger` 的轮次队列，收尾时一轮一次 `Session.push_slice(...)`
#     —— 长上下文判定因此在**解析层**按轮做完（`pricing.is_long_context`），下游不许再拿整场累计 token 猜阈值。
from __future__ import annotations

import math
import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any, Callable

from .. import usage_parsers
from ..pricing import is_long_context
from ..types import (USER_TEXT_CAP, USER_TEXT_MAX, ProjectIdentity, ProjectIdentityProvenance, Session, Usage,
                     UsageEvidence, ZERO)
from . import common

log = logging.getLogger(__name__)

ESTIMATE_CHARS = 24_000  # 估算只吃前 2.4 万字：够定 input:output 的量级，又不让大文件把时间和内存耗光

_SPAWNED = frozenset({"sdk-cli", "sdk", "exec", "ci", "codex_exec", "subagent"})

# 解析层能预期到的失败面：脏 JSON、半截压缩包、权限、SQLite 结构变了、类型不符。
# 刻意不写 Exception / BaseException：门禁 ratchet_swallow 把「宽捕获」当技术债，这里只兜真正会遇到的几类；
# 再往上的兜底在 parsers/__init__.py 的 parse_file（lead 维护），所以「永不抛」这条整体上仍然成立。
PARSE_ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RuntimeError,
                UnicodeError, LookupError, ArithmeticError)


# ---------------------------------------------------------------- 行读取（字节级预筛）


# CONTRACT §9：单行超过这个字节数整行跳过（畸形行、内嵌整份文件的 snapshot / tool_result 行，解析它只吃内存）。
LINE_MAX = 8_000_000

# 十家源「这一行值得 json.loads」的 key 集合。这些源没有统一的必填字段（grok 只有 type/content、
# cursor 只有 role/message、Kimi 事件流是 type/part），所以判据是「任一 key 命中」而不是「必须命中某个 key」。
# `b'"token'` 故意不带收尾引号：`"token"` / `"tokens"` / `"token_usage"` 都算命中。
GENERIC_MARKS = (b'"usage"', b'"token', b'"timestamp"', b'"message"', b'"role"', b'"type"', b'"content"',
                 b'"text"', b'"model', b'"cwd"', b'"sessionId"', b'"session_id"', b'"ts"', b'"time"',
                 b'"created_at"', b'"part"')


def iter_rows(path: Path, marks: tuple[bytes, ...] = GENERIC_MARKS, *,
              max_line: int = LINE_MAX) -> Iterator[dict]:
    """逐行读 JSONL，**先做字节级预筛**：行内一个 marks 都不命中就不 decode、不 `json.loads`（CONTRACT §9）。

    预筛本身不在这里实现：直接复用 A-perf 落在 `common.iter_jsonl(need=...)` 上的那套（同一份流式读、
    zstd 单次解压、单行 > max_line 整行丢、坏行跳过）——各模块各写一份预筛只会漂。本函数只负责
    「十家源该看哪些 key」这一个判断，并把调用点统一成 `iter_rows(path)` / `iter_rows(path, CLAUDE_MARKS)`。
    """
    yield from common.iter_jsonl(path, max_line=max_line, need=marks)


# ---------------------------------------------------------------- 模型名（CONTRACT §8.2）


# 真实盘面里 Claude Code 把错误 / 合成消息写成 `model == "<synthetic>"`：它不是模型，是占位。
# 这里存小写，比较前先小写化，所以 `<Synthetic>` / `<SYNTHETIC>` 一并算占位；空串与纯空白另算。
# 这一份名单只管「能不能当**模型身份**（会话主模型候选）」；名字里带 synthetic 的其它写法（`<synthetic-x>`）
# 不许被误杀 —— 所以它比 `NON_BILLABLE_MODELS` 窄，两份名单故意的（v3.3 钉住，别合并）。
PLACEHOLDER_MODELS = frozenset({"<synthetic>"})

# CONTRACT-v4.2 §1.3.3：这些模型名的轮次**不进切片、不进 usage**。名单只有一份 —— `common.PLACEHOLDER_MODELS`，
# 即 `common.placeholder_model()` 认的那三个（大小写不敏感）。与 `PLACEHOLDER_MODELS` 的分工：
# 那一份决定「主模型候选里能不能出现它」，这一份决定「这一轮的额度记不记账」；
# **空名不在任何一份名单里**：空名是「源里没写模型名」，照记账（取会话模型；会话级也没有就记 `model=""`）。
NON_BILLABLE_MODELS = common.PLACEHOLDER_MODELS


def is_placeholder_model(model: Any) -> bool:
    """这个 model 值是不是「这段会话没有真模型」的占位符（§8.2）：`<synthetic>` / 大小写变体 / 空串 / 纯空白。

    只管「候选里能不能出现它」，**不是**「这一轮记不记账」的判定：后者是 `round_model`
    （= `common.billing_model`，空名照样记账、只有显式占位才整轮丢）。
    """
    name = str(model or "").strip()
    return not name or name.lower() in PLACEHOLDER_MODELS


def round_model(round_model_name: Any, session_model: Any) -> str | None:
    """一轮回包该记在哪个模型名下；`None` = **显式占位**、整轮不记账；`""` = 记账但模型未知（0 价）。

    口径只有一份，落在 `common.billing_model`（本函数只是它在这几个模块里的别名，别再抄第二遍）：
      1. 这一轮 `model` 是显式占位（`<synthetic>` / `synthetic` / `unknown`）→ `None`，整轮不进切片也不进 usage
         ——`<synthetic>` 是错误 / 合成消息、`unknown` 是客户端自己都说不知道的模型，按会话主模型计价等于凭空造账；
      2. 这一轮报了真模型名 → 用它（源里常常只在文件头写一次模型名，所以先看这一轮）；
      3. 这一轮 `model` 为空 → 取 `session_model`（空名不是占位：opencode 无 `modelID`、kimi 的 step.end、
         muse、codebuddy 里大量带真 usage 的轮次不写模型名，整轮丢掉就是静默丢账）；
      4. 会话级也没有 → `""`：切片 `model=""`、按未知模型 0 价，但 token 一分不少地进 `usage.total` 与切片。
    """
    return common.billing_model(round_model_name, session_model)


def main_model(counts: dict[str, int]) -> str:
    """在「模型名 → 出现次数」里挑主模型：次数最多的**真实**模型 id；一个真实的都没有 → `""`。

    空串是有意义的答案：census 把它归 unknown、按 0 价处理（§8.2），不许拿占位名去查价目表。
    平票取**先出现**的那个（dict 保持插入序 + 只用严格大于），这样同一份文件重跑结果稳定。
    """
    best, best_n = "", 0
    for name, n in counts.items():
        if n > best_n:
            best, best_n = name, n
    return best


# ---------------------------------------------------------------- 小工具


def in_year(ts: float | None, year: int, tz: tzinfo | None) -> bool:
    """行内事件时间是否落在 year 这一年的**本地年**（tz 给定时按它的本地年，None 走系统本地时区）。

    年月换算只走 common.event_year（A2 维护的同一口径），本函数只负责「空值 / 越界值不算」这层壳。
    """
    if not ts:
        return False
    try:
        return common.event_year(float(ts), tz) == year
    except (OverflowError, OSError, ValueError):
        return False


def year_bounds(year: int, tz: tzinfo | None) -> tuple[float, float]:
    """目标年的本地上下界（epoch 秒，左闭右开）：给 SQL 先剪枝用，口径与 in_year 一致。"""
    return datetime(year, 1, 1, tzinfo=tz).timestamp(), datetime(year + 1, 1, 1, tzinfo=tz).timestamp()


def basename(cwd: str) -> str:
    """cwd → 项目名（口径与 census 的 projects.count 一致：走 common.project_of，空 cwd 给 "unknown"）。"""
    return common.project_of(cwd)


# 这些文件名是「每家固定的会话文件名」，真正的会话 id 在上级目录（wire.jsonl / chat_history.jsonl …）
FIXED_SESSION_FILES = frozenset({"wire.jsonl", "chat_history.jsonl", "session.jsonl", "transcript.jsonl",
                                 ".messages.json"})


def sid_from_path(path: Path) -> str:
    """会话 id：固定文件名的源用上级目录名，其余用文件名主干（Cursor / Qoder 的文件名本身就是会话 id）。"""
    if path.name in FIXED_SESSION_FILES:
        return path.parent.name or path.stem
    return path.stem


def mtime(path: Path) -> float:
    """文件 mtime（epoch 秒）：整份文件没有行内时间时的兜底事件时间；取不到给 0（判不出年份，行会被丢掉）。"""
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _as_int(value: Any) -> int | None:
    """token 计数只接受非负整数值（int / 积分浮点 / 纯数字整数串）；bool、负数、小数、NaN/Inf、坏串一律当没有。"""
    if isinstance(value, bool) or value is None:
        return None
    max_safe = (1 << 53) - 1
    if isinstance(value, int):
        return value if 0 <= value <= max_safe else None
    if isinstance(value, float):
        return int(value) if math.isfinite(value) and 0 <= value <= max_safe and value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        if text.isascii() and text.isdigit() and len(text) <= 16:
            parsed = int(text)
            return parsed if parsed <= max_safe else None
    return None


def num(mapping: Any, *keys: str) -> int | None:
    """按顺序取第一个是数的字段；都不认识返回 None（各家 token 字段别名太多，统一从这里过）。"""
    if not isinstance(mapping, dict):
        return None
    for key in keys:
        got = _as_int(mapping.get(key))
        if got is not None:
            return got
    return None


def has_num(mapping: Any, *keys: str) -> bool:
    """这些别名里是否至少有一个是有效数值字段；用于区分显式 0 与源未上报。"""
    return any(num(mapping, key) is not None for key in keys)


def pick(obj: Any, *paths: str) -> Any:
    """按点号路径取第一个非空值（'message.content' → obj['message']['content']）；取不到返回 None。"""
    for path in paths:
        cur: Any = obj
        for seg in path.split("."):
            if not isinstance(cur, dict):
                cur = None
                break
            cur = cur.get(seg)
        if cur not in (None, "", [], {}):
            return cur
    return None


def round_key(obj: dict, idx: int, ts: float | None, *, entry_id: bool = False) -> str:
    """一行 → 这一轮的身份（§1.3.1 去重口径），只认**消息级** id，绝不拿会话级 id 当身份。

    降级链：`message.id` → `requestId` / `request_id` → `uuid` / `message.uuid` → 「过筛后的行序 + 时间戳」。
    刻意不含裸 `id`：各家把 `id` 既用在消息上也用在 `{type: session, id: …}` 这种会话/元信息行上，
    拿它当身份会把两份本来不同的回包合并（漏记真账）。最后一级行序天然唯一，所以缺 id 的行**不会被误合并**。
    """
    for kind, path in (
        ("mid", "message.id"),
        ("rid", "requestId"), ("rid", "request_id"),
        ("rid", "message.requestId"), ("rid", "message.request_id"),
        ("rid", "request.id"), ("rid", "request.request_id"),
        ("round", "roundId"), ("round", "round_id"),
        ("round", "message.roundId"), ("round", "message.round_id"),
        ("round", "round.id"), ("round", "round.round_id"),
        ("round", "message.round.id"),
        ("uid", "uuid"), ("uid", "message.uuid"),
    ):
        token = str(pick(obj, path) or "").strip()
        if token:
            return f"{kind}:{token}"
    raw_round = obj.get("round")
    if isinstance(raw_round, str) and raw_round.strip():
        return f"round:{raw_round.strip()}"
    if entry_id:
        token = str(obj.get("id") or "").strip()
        if token:
            return f"eid:{token}"
    return f"line:{idx}:{'' if ts is None else int(ts)}"


def split_input(input_tokens: int, cached_input: int) -> tuple[int, int]:
    """把源里的 input 字段归到四维口径：返回（未命中缓存的 input, 缓存读）。

    「input 一律不含缓存」是 types.Usage 的硬口径，但各家给 input 的方式不一样，实测（本机 2026-12 真实样本）：
      - DSH 的 .dsh 会话出现过 inputTokens=19 / cacheReadTokens=14919 同时出现 → 该字段本身已扣过缓存；
      - Antigravity 契约示例是 input_tokens=12000 / cache_read_tokens=8000（含缓存），实测样本反着来（2301 / 17101）；
      - qoder / codebuddy / droid / cursor transcripts 沿用 Anthropic 口径，input_tokens 也不含缓存；
      - OpenAI 族 prompt_tokens、Gemini 的 promptTokenCount、Devin 的 metrics.input_tokens 是含缓存的总量。
    判别：缓存读比 input 还大时，这个 input 必定是「已扣过缓存」，直接用；否则按含缓存扣掉。
    这条判据对上列每条实测样本都成立；唯一不用它的是 OpenCode（它的 session 合计能反证 input 已不含缓存）。
    """
    inp, cached = max(0, int(input_tokens or 0)), max(0, int(cached_input or 0))
    if not cached:
        return inp, 0
    if cached > inp:
        return inp, cached
    return inp - cached, cached


def as_sessions(value: Any) -> list[Session]:
    """把处理器的返回值归一成 `list[Session]`：None → []，单个 Session → [s]，列表 / 元组原样（只留 Session）。

    v4.2 §1.2 之后处理器一律 `-> list[Session]`，但历史实现（以及 sqlite 那类「一个文件里多条会话」的
    内部函数）还可能给单个 Session；归一化放在 `guarded` 这一个出口，上层 `census._parse_chunk` 就不必再猜形状。
    """
    if value is None:
        return []
    if isinstance(value, Session):
        return [value]
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, Session)]
    return []


def guarded(fn: Callable[..., Any], source, path: Path, *, year: int, tz: tzinfo | None = None,
            **kw) -> list[Session]:
    """跑一个处理器的内部实现，把结果归一成 `list[Session]`；预期内的失败只记 debug 后返回 []。

    A3 全部处理器都从这里进出：脏 JSON、半截 zstd、权限不足、SQLite 结构变了，一律降级成「这份文件没数据」，
    原因留在 debug 日志里。捕获的是 PARSE_ERRORS（真实的失败面，不是 Exception），最外层还有
    parsers/__init__.py 的 parse_file 兜底，所以「永不抛」这条整体上成立，同时不在门禁里记新的吞错债。
    """
    try:
        result = fn(source, Path(path), year=year, tz=tz, **kw)
    except PARSE_ERRORS:
        log.debug("annual_report 解析失败 source=%s path=%s", getattr(source, "id", "?"), path, exc_info=True)
        common.record_parse_error()
        return []
    return as_sessions(result)


# ---------------------------------------------------------------- 会话账本


@dataclass
class Ledger:
    """一个会话文件的账本：用量累加、轮次、用户原话、首末时间、认出行数。

    口径：
      - 只把「目标年内」的行喂进来；saw==0 表示这份文件对本年没有贡献（`session()` 据此返回 None）；
      - saw_usage 记录源里到底有没有给 usage：给过就用原值，一次都没给才算文本估算并标 estimated；
      - 用户原话只留前 8 条、每条 ≤400 字（types.USER_TEXT_MAX / USER_TEXT_CAP），先洗掉标签与代码块。
      - **v4.2 §1.3**：`add_usage` 记的是「一轮 API 回包」的增量，收尾时一轮一个 `UsageSlice` 交给
        `Session.push_slice`；长上下文按**这一轮自己的** input+cached 与该模型阈值判（`pricing.is_long_context`），
        不再拿整场累计 token 猜（那正是 2,144 场被整体乘 2× 的根因）。
    """

    source: str
    agent: str
    session_id: str
    path: str
    cwd: str = ""
    model: str = ""  # default-ok: 空值=未知/未提供（扫描盘面时本来就可能没有），不是安全默认值
    human: bool = True
    usage: Usage = field(default_factory=Usage)  # 收尾后的会话用量（≡ Session.usage ≡ usage_of(Session.slices)）
    turns: int = 0
    user_texts: list[str] = field(default_factory=list)  # default-ok: 空值=未知/未提供（扫描盘面时本来就可能没有），不是安全默认值
    started_at: float = 0.0
    ended_at: float = 0.0
    saw: int = 0
    saw_usage: bool = False
    service_tier: str = ""  # default-ok: 空=源里没这个档位（按标准档计费），不是安全默认值
    project_identity: ProjectIdentity | None = None
    project_identity_provenance: ProjectIdentityProvenance | None = None
    _texts: list[str] = field(default_factory=list)
    _chars: int = 0
    _models: dict[str, int] = field(default_factory=dict)  # 模型名 → 出现次数（只收真实模型，收尾按多数票定主模型）
    # 逐轮增量：(这一轮的用量, 这一轮报的模型名, 档位)。模型名收尾时再取会话主模型，见 round_model()。
    _rounds: list[tuple[Usage, str, str]] = field(default_factory=list)
    # 轮次身份 → _rounds 下标（§1.3.1 去重）：同一个 message.id 的流式多行只留 total 最大的那一份。
    _round_index: dict[str, int] = field(default_factory=dict)
    receipt_times: dict[str, float | None] = field(default_factory=dict)
    # 逻辑回合身份 → 尚无任何 usage 版本（后补完整 usage 时撤销；仅 sess 有正 usage 时计入 usage_missing）
    _missing_rounds: set[str] = field(default_factory=set)

    @classmethod
    def of(cls, source, path: Path, session_id: str | None = None) -> "Ledger":  # default-ok: 空值=解析器还不知道会话 id（由调用方补），不是安全默认值
        """按发现表条目 + 文件路径起一本账；session_id 默认走 sid_from_path，各家处理器按目录结构覆盖。"""
        return cls(source=getattr(source, "id", ""), agent=getattr(source, "agent", ""),
                   session_id=session_id or sid_from_path(path), path=str(path))

    def touch(self, ts: float | None) -> None:
        """记一次事件时间，维护会话的首末（0 / None 不算）。"""
        if not ts:
            return
        self.started_at = ts if not self.started_at else min(self.started_at, ts)
        self.ended_at = max(self.ended_at, ts)

    def user(self, ts: float | None, text: str) -> None:
        """记一条用户消息：轮次 +1，原话清洗后留前 8 条（每条 ≤400 字）。"""
        self.touch(ts)
        self.turns += 1
        raw = (text or "").strip()
        if raw:
            self._keep(raw)
            clean = common.clean_text(raw).strip()
            if clean and len(self.user_texts) < USER_TEXT_MAX:
                self.user_texts.append(clean[:USER_TEXT_CAP])

    def assistant(self, ts: float | None, text: str) -> None:
        """记一条助手消息：只更新首末时间与估算用的正文（助手原话不进 user_texts）。"""
        self.touch(ts)
        raw = (text or "").strip()
        if raw:
            self._keep(raw)

    def add_usage(self, usage: Usage | None, *, model: str = "", service_tier: str = "",  # default-ok: 空=用会话级模型/档位
                  key: str = "") -> None:  # default-ok: 空=这一轮没有身份，不去重（行序即身份，调用方一般会传）
        """登记**一轮 API 回包**的增量用量（v4.2 §1.3）；只要整份文件出现过非零用量就记下 saw_usage。

        全零的单行不代表「这份文件没给 usage」，它只是这一行没有贡献（命中缓存、被拒的请求都可能是 0）：
        所以这里只跳过入队，saw_usage 由其它行决定。真正会落到估算的，是「整份文件一行非零用量都没有」的情形
        （qoder 有些版本就是全程 0，这时整年算 0 不如按正文估算并标 estimated 来得诚实）。
        与共享层 `usage_parsers.normalize` 的分工：它只管「这些字段认不认得」（一个都认不出才 None），
        「全零算不算有 usage」是本账本的决定。

        这一轮不在这里决定模型归属：源里常常只在文件头 / 会话行写一次模型名，调用方多半也是先 note_model
        再 add_usage；模型名留到 `session()` 收尾时统一取会话主模型，才能保证「同一份文件里先出现的轮次也挂得上模型」。

        去重（§1.3.1 / I5）：`key` 给定时按身份收敛——同一个 `message.id` 的流式多行只留 **usage.total 最大**的
        那一份（并列取最后出现的一行）。为什么取大而不是取最后一行：流式中间态可能先写一份完整 usage、尾行
        只带增量字段，取大对两种写法都成立。这层放在账本而不是各家处理器里，十个 jsonl 源共用同一份去重。
        """
        if usage is None:
            return
        if key:
            self._missing_rounds.discard(key)
        ev = getattr(usage, "evidence", None)
        # 源明确上报了四维（即使全为 0）也是可核对证据，不得再凭正文估算；只有完全没有 usage 的行才走估算。
        if usage.total > 0 or (ev is not None and not ev.estimated and not ev.unverified and (ev.reported or ev.derived)):
            self.saw_usage = True
        fresh = (usage, (model or "").strip(), (service_tier or "").strip())
        slot = self._round_index.get(key) if key else None
        if slot is None:
            if key:
                self._round_index[key] = len(self._rounds)
            self._rounds.append(fresh)
            return
        # 同一逻辑回合：逐维度合并全部有效片段（较小的后补 output 也是新证据）；不能确认的非零冲突该维度留缺失。
        prev_usage, prev_model, prev_tier = self._rounds[slot]
        from ..types import merge_usage_snapshots
        self._rounds[slot] = (merge_usage_snapshots(prev_usage, usage), fresh[1] or prev_model, fresh[2] or prev_tier)

    def observe_assistant(self, *, key: str, usage: Usage | None, model: str = "",  # default-ok: 缺模型=沿用会话主模型
                          service_tier: str = "") -> None:  # default-ok: 缺档位=沿用会话档位
        """登记一条 assistant 回包：同一逻辑回合缺 usage 后又补全时，以有 usage 的版本为准。"""
        if usage is not None:
            self.add_usage(usage, model=model, service_tier=service_tier, key=key)
            if key:
                self._missing_rounds.discard(key)
            return
        if key and key not in self._round_index:
            self._missing_rounds.add(key)

    def note_model(self, model: str) -> None:
        """记一个模型名：占位符（`<synthetic>` / 空）不进候选，真实模型按出现次数累计（§8.2）。

        以前是「第一个非空就定死」，于是错误/合成消息里的 `<synthetic>` 只要出现一次就能把整段会话的模型定成它
        （v3.3 实测：355 个 Session 的主模型、凭空 $6,449）。主模型改为在 session() 里按多数票取。
        """
        model = (model or "").strip()
        if is_placeholder_model(model):
            return
        self._models[model] = self._models.get(model, 0) + 1
        if not self.model:
            self.model = model  # 直读 .model 的调用方仍能拿到一个真实模型（首个出现的）

    def note_cwd(self, cwd: str) -> None:
        """记第一个非空工作目录。"""
        cwd = (cwd or "").strip()
        if cwd and not self.cwd:
            self.cwd = cwd

    def note_sid(self, sid: str) -> None:
        """会话 id 优先用源里自报的（sessionId / session_id），没有就保持文件名主干。"""
        sid = (sid or "").strip()
        if sid:
            self.session_id = sid

    def _keep(self, text: str) -> None:
        """攒估算用的正文，总量到上限就停（估算只要量级，不需要整份会话）。"""
        if self._chars >= ESTIMATE_CHARS:
            return
        room = ESTIMATE_CHARS - self._chars
        chunk = text[:room]
        self._texts.append(chunk)
        self._chars += len(chunk)

    def session(self) -> Session | None:
        """收尾成一枚 Session：本年一行都没认出来 → None；源里没有 usage 但有正文 → 估算并标 estimated。"""
        if not self.saw:
            return None
        # 主模型：候选里次数最多的真实模型；一个真实的都没有就留空串（census 归 unknown，按 0 价）。
        # 兜底分支留给「处理器直接给 led.model 赋值」的情形，占位符照样不许出去。
        model = main_model(self._models) or ("" if is_placeholder_model(self.model) else str(self.model).strip())
        self.model = model
        session = Session(source=self.source, agent=self.agent,
                          session_id=self.session_id or Path(self.path).stem,
                          path=self.path, started_at=self.started_at, ended_at=self.ended_at or self.started_at,
                          usage=ZERO, cwd=self.cwd,
                          project=self.project_identity.name if self.project_identity is not None else "",
                          model=model, human=self.human,
                          estimated=False, turns=self.turns, user_texts=list(self.user_texts),
                          service_tier=self.service_tier,
                          project_identity=self.project_identity,
                          project_identity_provenance=self.project_identity_provenance,
                          activity_cwds=(str(self.cwd),) if self.cwd else (),
                          usage_missing=len(self._missing_rounds) if self.saw_usage else 0)
        if self.saw_usage:
            self._push_rounds(session)
        elif self._texts:
            # §1.3.4 估算轮不造假：只把估算额度记进 usage 并标 estimated，**不生成**任何切片。
            session.usage = usage_parsers.estimate(self._texts, model)  # 估算按主模型选单价
            session.estimated = session.usage.total > 0
        self.usage = session.usage  # 收尾后账本与 Session 对齐（调用方拿 led.usage 调试时看到的就是这一个数）
        return session

    def _push_rounds(self, session: Session) -> None:
        """逐轮切片：一轮一个 `UsageSlice`，长上下文按这一轮自己的 input+cached 判（§1.3.2 / §1.3.3）。"""
        keys = {slot: key for key, slot in self._round_index.items() if key in self.receipt_times}
        for slot, (usage, round_model_name, tier) in enumerate(self._rounds):
            key = keys.get(slot, "")
            name = round_model(round_model_name, session.model)
            if name is None:  # 显式占位（`<synthetic>` / `synthetic` / `unknown`）：整轮不进切片也不进 usage
                log.debug("占位模型轮次跳过 path=%s model=%r", self.path, round_model_name)
                continue
            # 注意 name 允许是 ""（这一轮与会话都没写模型名）：切片 model="" 按未知模型 0 价，token 照记不丢。
            session.push_slice(usage, model=name, service_tier=tier or session.service_tier,
                               message_key=key, timestamp=self.receipt_times.get(key),
                               long_context=is_long_context(name, usage))


# ---------------------------------------------------------------- 字段画像

# 各家字段别名的采集顺序（第一个非空值胜出）。顺序是「越具体越靠前」：
# claude 风格的行没有顶层 role/content，只有 type + message.*，所以 message.* 紧随其后；
# Copilot 的行没有 role，只有 type="user.message" + data.content。
ROLE_PATHS = ("role", "type", "data.role", "data.type", "message.role")
TEXT_PATHS = ("content", "text", "message.content", "message.text", "data.content", "data.text", "part.text")
TS_PATHS = ("timestamp", "ts", "time", "created_at", "createdAt", "data.timestamp", "data.time", "message.timestamp")
USAGE_PATHS = ("usage", "tokens", "token_usage", "message.usage", "message.tokens", "data.usage", "data.tokens",
               "metadata.metrics")
MODEL_PATHS = ("model", "model_id", "modelId", "data.model", "message.model", "data.newModel")
CWD_PATHS = ("cwd", "data.cwd", "message.cwd", "workspace", "directory", "path.cwd")
SID_PATHS = ("sessionId", "session_id", "data.sessionId")

USER_ROLES = frozenset({"user", "human", "user.message", "user_input", "prompt"})
ASSISTANT_ROLES = frozenset({"assistant", "model", "gemini", "ai", "bot", "agent", "assistant.message",
                             "assistant_message", "reasoning", "thinking"})

INPUT_KEYS = ("input_tokens", "inputTokens", "prompt_tokens", "promptTokens", "input", "prompt")
OUTPUT_KEYS = ("output_tokens", "outputTokens", "completion_tokens", "completionTokens", "output", "completion")
CACHE_READ_KEYS = ("cache_read_tokens", "cacheReadTokens", "cache_read_input_tokens", "cached_tokens",
                   "cachedInputTokens", "cached", "cache_read", "cacheRead")
CACHE_WRITE_KEYS = ("cache_write_tokens", "cacheWriteTokens", "cache_creation_input_tokens",
                    "cache_creation_tokens", "cache_write", "cacheWrite")
REASONING_KEYS = ("reasoning_tokens", "reasoningTokens", "reasoning_output_tokens", "reasoning", "thoughts")
NESTED_CACHED = (("prompt_tokens_details", "cached_tokens"), ("input_tokens_details", "cached_tokens"),
                 ("inputTokenDetails", "cacheReadTokens"), ("cache", "read"))


@dataclass(frozen=True)
class Profile:
    """一家的字段画像：role 词表 + 各字段的候选路径。

    默认值就是「十家最大公约数」；只有角色词表与路径顺序真的不一样时才逐家覆盖。
    """

    name: str  # 发现表 id（日志与调试用）
    user: frozenset[str] = USER_ROLES
    assistant: frozenset[str] = ASSISTANT_ROLES
    role_paths: tuple[str, ...] = ROLE_PATHS
    text_paths: tuple[str, ...] = TEXT_PATHS
    ts_paths: tuple[str, ...] = TS_PATHS
    usage_paths: tuple[str, ...] = USAGE_PATHS
    model_paths: tuple[str, ...] = MODEL_PATHS
    cwd_paths: tuple[str, ...] = CWD_PATHS
    sid_paths: tuple[str, ...] = SID_PATHS


PROFILES: dict[str, Profile] = {
    # Grok CLI：sessions/<cwd 编码>/<id>/chat_history.jsonl；行是 {type, content, model_id}，**没有时间戳**，
    # 所以只能退回文件 mtime（iter_files 已按 mtime 剪枝）。
    "grok": Profile("grok", model_paths=("model_id", "model", "modelId")),
    # Muse CLI：session.jsonl，聊天轮次就是 {role|message, content, timestamp} 的通用形态。
    "muse": Profile("muse"),
    # Qoder / CodeBuddy / Droid：Claude Code 同族（type=user|assistant + message.{role,content,usage}）。
    "qoder": Profile("qoder"),
    "codebuddy": Profile("codebuddy"),
    "droid": Profile("droid"),
    # Cursor 的 agent-transcripts：{role, message:{content:[{type:text,text}]}}，也没有时间戳。
    "cursor": Profile("cursor", ts_paths=("timestamp", "ts", "createdAt")),
    # OpenClaw / Pi：事件流里 type=message 带 message.role/content，另有 session / model_change 记账行。
    "openclaw": Profile("openclaw"),
    "pi": Profile("pi"),
    # GitHub Copilot CLI：type=user.message|assistant.message|session.start|session.model_change，正文在 data 里。
    "copilot": Profile("copilot"),
}


def resolve_role(obj: dict, profile: Profile) -> str:
    """一行 → 'user' / 'assistant' / ''（认不出）。type 与 role 两种写法都认。"""
    for path in profile.role_paths:
        raw = pick(obj, path)
        if not isinstance(raw, str):
            continue
        value = raw.strip().lower()
        if value in profile.user:
            return "user"
        if value in profile.assistant:
            return "assistant"
    return ""


def _cached_of(raw: dict) -> int:
    """缓存读：先看扁平别名，再看嵌套明细（prompt_tokens_details.cached_tokens 等）。"""
    flat = num(raw, *CACHE_READ_KEYS)
    if flat is not None:
        return max(0, flat)
    for outer, inner in NESTED_CACHED:
        got = num(raw.get(outer), inner)
        if got is not None:
            return max(0, got)
    return 0


def usage_from(raw: Any, *, exclusive: bool = False) -> Usage | None:
    """一个 usage / tokens 对象 → 四维 Usage；一个数都认不出返回 None。

    口径：
      - input 走 split_input 归一（各家的 input 是否含缓存不同，见那个函数的说明）；
      - output 直接用源值：Claude / OpenAI 族的 completion 已含思维链，按契约「output 含 reasoning」不重复加；
        真正把思维链单列的源（Gemini thoughts、OpenCode reasoning、Devin metrics）在各自处理器里并进 output。
    """
    if not isinstance(raw, dict):
        return None
    inp = num(raw, *INPUT_KEYS)
    out = num(raw, *OUTPUT_KEYS)
    cached = _cached_of(raw)
    write = num(raw, *CACHE_WRITE_KEYS)
    reasoning = num(raw, *REASONING_KEYS)
    cached_present = has_num(raw, *CACHE_READ_KEYS)
    if not cached_present:
        cached_present = any(num(raw.get(outer), inner) is not None for outer, inner in NESTED_CACHED)
    write_present = has_num(raw, *CACHE_WRITE_KEYS)
    any_present = (cached_present or write_present or has_num(raw, *INPUT_KEYS) or has_num(raw, *OUTPUT_KEYS)
                   or has_num(raw, *REASONING_KEYS))
    if inp is None and out is None and not cached and not write and not any_present:
        return None
    raw_inp = max(0, inp or 0)
    raw_cached = cached
    exclusive = exclusive or ("input_tokens" in raw and "cache_read_input_tokens" in raw)
    uncached, cached = (raw_inp, raw_cached) if exclusive else split_input(inp or 0, raw_cached)
    raw_input_uncached = inp is not None and (exclusive or raw_cached > raw_inp)
    derived = ("input",) if not exclusive and cached > 0 and raw_inp >= cached else ()
    reported = tuple(dim for dim, present in (
        ("input", has_num(raw, *INPUT_KEYS)),
        ("cached_input", cached_present),
        ("cache_write", write_present),
        ("output", has_num(raw, *OUTPUT_KEYS)),
    ) if present)
    return Usage(input=uncached, cached_input=cached, cache_write=max(0, write or 0),
                 output=max(0, out or 0), reasoning=max(0, reasoning or 0),
                 evidence=UsageEvidence(parser="jsonl", reported=reported, derived=derived, cache_in_input=not exclusive,
                                        raw_input=(raw_inp if inp is not None else None),
                                        raw_input_uncached=raw_input_uncached))


def spawned_line(obj: dict) -> bool:
    """这一行是否自证「不是人开的会话」：isSidechain / sdk-cli / exec / subagent 痕迹。"""
    if obj.get("isSidechain") is True:
        return True
    for key in ("entrypoint", "originator", "userType", "user_type"):
        value = str(obj.get(key) or "").strip().lower()
        if value in _SPAWNED or "subagent" in value:
            return True
    kind = str(pick(obj, "data.kind", "kind") or "").strip().lower()
    return kind in _SPAWNED


# ---------------------------------------------------------------- 通用扫描


def _walk(source, path: Path, *, year: int, tz: tzinfo | None = None, profile: Profile) -> Session | None:
    """逐行扫一份会话文件：认 role / 正文 / 时间 / usage / 模型 / cwd，按本地年过滤后记账。"""
    led = Ledger.of(source, path)
    fallback = mtime(path)
    cursor = 0.0
    seen_users: set[str] = set()  # 已计过轮次的用户消息身份（流式 / 续跑重复行不许虚增 turns，I5）
    for idx, obj in enumerate(iter_rows(path), start=1):
        if not isinstance(obj, dict):
            continue
        kind = str(obj.get("type") or "").lower()
        # 只有明确的会话头/元数据能先于年份过滤吸收：跨年续聊继承的是会话身份，不是去年普通消息里的临时目录。
        is_header = kind in {"session", "session.start", "session_meta"}
        if is_header:
            led.note_cwd(str(pick(obj, *profile.cwd_paths) or ""))
            led.note_sid(str(pick(obj, *profile.sid_paths) or ""))
            common.remember_project_identity(led, common.project_identity_from_metadata(obj, source=profile.name))
            if kind == "session":
                led.note_sid(str(obj.get("id") or ""))
        line_ts = common.to_epoch(pick(obj, *profile.ts_paths))
        if line_ts:
            cursor = line_ts
        ts = line_ts or cursor or fallback  # 行里没有时间：沿用会话里最近一次行时间，整份都没有就退回文件 mtime
        if not in_year(ts, year, tz):
            continue
        if not is_header:
            led.note_cwd(str(pick(obj, *profile.cwd_paths) or ""))
            led.note_sid(str(pick(obj, *profile.sid_paths) or ""))
            common.remember_project_identity(led, common.project_identity_from_metadata(obj, source=profile.name))
        model_name = str(pick(obj, *profile.model_paths) or "")
        led.note_model(model_name)
        key = round_key(obj, idx, ts)
        raw_usage = pick(obj, *profile.usage_paths)
        usage = usage_from(raw_usage, exclusive=profile.name in {"pi", "qoder"})
        if (profile.name == "qoder" and usage is not None and not usage.total
                and isinstance(raw_usage.get("credits"), (float, int)) and raw_usage["credits"] > 0):
            usage = None
            led.saw_usage = True
        role = resolve_role(obj, profile)
        if role == "assistant":
            assistant_key = round_key(obj, idx, ts, entry_id=True)
            if common.placeholder_model(model_name):
                if usage is not None:
                    led.add_usage(usage, model=model_name, key=assistant_key)
            else:
                # 逻辑回合级归并：同一身份后补的完整 usage 覆盖缺失版本；不同回合缺 usage 才计缺失。
                led.observe_assistant(key=assistant_key, usage=usage, model=model_name)
        elif usage is not None:
            # 这一轮自己的模型名随切片下沉（§1.3.2）；同一条 message.id 的流式重复行由账本按 total 取大去重（I5）。
            led.add_usage(usage, model=model_name, key=key)
        if not role and usage is None:
            continue  # 元信息 / 工具结果行：对「这份文件认不认得」没有贡献
        led.saw += 1
        text = common.text_of(pick(obj, *profile.text_paths))
        if role == "user":
            if key in seen_users:
                continue  # 同一条用户消息被重复写行：只算一轮
            seen_users.add(key)
            led.user(ts, text)
        elif role == "assistant":
            led.assistant(ts, text)
        if spawned_line(obj):
            led.human = False
    return led.session()


def _walk_kimi(source, path: Path, *, year: int, tz: tzinfo | None = None) -> Session | None:
    """Kimi Code 的 wire.jsonl：事件流——用户消息在 context.append_message，助手正文分片在 content.part、
    整段在 step.end 收尾；用量跟事件行一起给（有就取，没有就整体估算）。"""
    led = Ledger.of(source, path)
    fallback = mtime(path)
    cursor = 0.0
    buf: list[str] = []
    seen_users: set[str] = set()
    for idx, obj in enumerate(iter_rows(path), start=1):
        if not isinstance(obj, dict):
            continue
        kind = str(obj.get("type") or "")
        led.note_cwd(str(pick(obj, *CWD_PATHS) or ""))
        led.note_sid(str(pick(obj, *SID_PATHS) or ""))
        common.remember_project_identity(led, common.project_identity_from_metadata(obj, source="kimi"))
        if kind.lower() in {"session", "session.start", "session_meta"}:
            led.note_sid(str(obj.get("id") or ""))
        line_ts = common.to_epoch(pick(obj, *TS_PATHS))
        if line_ts:
            cursor = line_ts
        part = obj.get("part") if isinstance(obj.get("part"), dict) else {}
        if kind == "content.part" and str(part.get("type") or "") == "text":
            buf.append(str(part.get("text") or ""))  # 正文分片：跟着 step.end 的年份走，这里不做时间判断
            continue
        ts = line_ts or cursor or fallback
        if not in_year(ts, year, tz):
            if kind == "step.end":  # 跨年文件里旧年的分片不许漏到下一年
                buf.clear()
            continue
        led.note_model(str(pick(obj, *MODEL_PATHS) or ""))
        key = round_key(obj, idx, ts)
        usage = usage_from(pick(obj, *USAGE_PATHS))
        if usage is not None:
            led.add_usage(usage, model=str(pick(obj, *MODEL_PATHS) or ""), key=key)
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        origin = msg.get("origin") if isinstance(msg.get("origin"), dict) else {}
        role = str(msg.get("role") or "").lower()
        origin_kind = str(origin.get("kind") or "").lower()
        if kind == "context.append_message" and role in {"user", "human"} and origin_kind in {"", "user", "human"}:
            if key in seen_users:
                continue  # 同一条用户消息被重复写行：只算一轮
            seen_users.add(key)
            led.saw += 1
            led.user(ts, common.text_of(msg.get("content")))
        elif kind == "step.end" or (kind == "context.append_message" and role in ASSISTANT_ROLES):
            led.saw += 1
            text = "".join(buf) if kind == "step.end" else common.text_of(msg.get("content"))
            buf.clear()
            led.assistant(ts, text)
        elif usage is not None:
            led.saw += 1
        if spawned_line(obj):
            led.human = False
    return led.session()


# ---------------------------------------------------------------- 十个处理器（签名严格按契约 §4.1）


def parse_kimi(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """Kimi Code 的两个根目录（`.kimi-code/sessions` / `.kimi/sessions`）下的 wire.jsonl → `list[Session]`。

    固定文件名 `wire.jsonl` 的子目录就是会话 id，所以一个文件一条 Session；本年一行都没认出来给 `[]`，永不抛。
    """
    return guarded(_walk_kimi, source, path, year=year, tz=tz)


def parse_grok(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """Grok CLI 的 chat_history.jsonl → `list[Session]`（行内没有时间戳，退回文件 mtime 判年）。"""
    return guarded(_walk, source, path, year=year, tz=tz, profile=PROFILES["grok"])


def parse_muse(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """Muse CLI 的 session.jsonl → `list[Session]`；没有 usage 时文本估算并标 estimated（不造假切片）。"""
    return guarded(_walk, source, path, year=year, tz=tz, profile=PROFILES["muse"])


def parse_qoder(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """Qoder 的 projects/**/*.jsonl → `list[Session]`（Claude Code 同族字段，含 message.usage 逐轮切片）。"""
    return guarded(_walk, source, path, year=year, tz=tz, profile=PROFILES["qoder"])


def parse_codebuddy(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """CodeBuddy 的 projects/**/*.jsonl → `list[Session]`（Claude Code 同族字段）。"""
    return guarded(_walk, source, path, year=year, tz=tz, profile=PROFILES["codebuddy"])


def parse_cursor(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """Cursor 的 agent-transcripts/*.jsonl → `list[Session]`；没有 usage，一律文本估算（estimated=True）。"""
    return guarded(_walk, source, path, year=year, tz=tz, profile=PROFILES["cursor"])


def parse_openclaw(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """OpenClaw 的 agents/**/sessions/*.jsonl → `list[Session]`（Pi 同族事件流）。"""
    return guarded(_walk, source, path, year=year, tz=tz, profile=PROFILES["openclaw"])


def parse_pi(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """Pi 的 sessions/*.jsonl → `list[Session]`（type=message 带 message.role/content，session 行给 cwd）。"""
    return guarded(_walk, source, path, year=year, tz=tz, profile=PROFILES["pi"])


def parse_droid(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """Factory Droid 的 sessions/*.jsonl → `list[Session]`（Claude Code 同族字段）。"""
    return guarded(_walk, source, path, year=year, tz=tz, profile=PROFILES["droid"])


def parse_copilot(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """GitHub Copilot CLI 的 session-state/*.jsonl → `list[Session]`（正文在 data.content，没有 usage 就估算）。"""
    return guarded(_walk, source, path, year=year, tz=tz, profile=PROFILES["copilot"])
