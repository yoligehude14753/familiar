# Codex rollout 解析（`<home>/.codex/sessions/YYYY/MM/DD/rollout-<ts>-<uuid>.jsonl[.zst]`）。
# 口径（CONTRACT.md §4.2 的六条考点 + CONTRACT-v4.2 §1.2/§1.3/§1.4，逐条对应下面的实现）：
#   0. **返回 `list[Session]`**（v4.2 §1.2）：一份 rollout 就是一场会话 —— 有目标年的行给 `[session]`，
#      一行都没有 / 读不动给 `[]`（I6：永不抛）；
#   1. `last_token_usage` 按快照签名 (input, cached, cache_write, output, reasoning) 去重，重复行只算一次；
#   2. 有 `total_token_usage` 时**逐行做差**：第 k 行 total − 第 k−1 行 total 就是第 k 轮的回包增量，
#      第一行 total 只作基线、不记账。telescoping 之后逐轮之和恒等于「最后一个 total − 第一个 total」
#      （contract §4.2 考点 2 的原口径），而**基线里已经含 fork 重放的前缀**，所以 fork 出来的文件
#      不会把父会话的历史再算一遍；
#   3. 没有 total 时才回退到「去重后的 last 增量求和」；**两条路径绝不并行记账**（否则同一份账算两遍：
#      fork 文件里那条巨大的 `last_token_usage` 就是被这么双算的）；
#   4. Codex 的 input 含缓存 → Usage.input = input − cached_input；
#   5. 人开 / 分身按 originator + source + thread_source + payload.subagent 判（v4.2 未改，见 _human_of）；
#   6. **单轮**长上下文（v4.2 §1.3.2，本轮整改点）：每轮各自 `pricing.is_long_context(这一轮的模型, 这一轮的增量)`
#      后随切片下沉；`Session.long_context` 恒 False —— 不再拿「单次调用峰值 + 窗口」反推会话级开关，
#      也不许拿整场累计 token 猜阈值（那正是 2,144 场被整体乘 2× 的根因）；
#   7. 整份文件一个非零 usage 都没有（HF 轨迹形态，见下面 _HF_TRAJECTORY_NOTE）→ 按正文估 token 并标
#      estimated=True，**不生成任何切片**（§1.3.4：估算轮不造假，账单里不许出现无模型的幽灵切片）；
#   8. 占位模型（`<synthetic>` / `synthetic` / 空 / `unknown`）的轮次不进切片、不进 usage（§1.3.3）；
#      空模型名走「这一轮的模型 → 会话模型 → gpt-5.6」兜底（考点 5），只有显式占位才整轮丢掉。
# 跨年：token / 用户原话 / 时间轴按行判年，元数据（session_meta 的 originator、cwd、模型）不分年。
# 性能（v3.3 §9）：逐行先做字节级预筛，不带 token/时间/元数据标记的行不 decode 不 json.loads；
# 大块 reasoning / tool_result / world_state 行整行跳过（这些字段 codex.py 一个都不读）。
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import tzinfo
from pathlib import Path
from typing import Any

from .. import usage_parsers
from ..pricing import is_long_context
from ..types import USER_TEXT_CAP, USER_TEXT_MAX, Session, Usage, UsageEvidence
from .common import (as_count, clean_text, iter_jsonl, project_identity_from_metadata, span, text_of, to_epoch,
                     year_window, real_model)
from .jsonl_generic import ESTIMATE_CHARS, PARSE_ERRORS, round_model

log = logging.getLogger(__name__)

DEFAULT_AGENT = "codex"
DEFAULT_MODEL = "gpt-5.6"  # 契约 §4.2 考点 5 的兜底：拿不到模型名时按 gpt-5.6 计价
HUMAN_ORIGINATORS = frozenset({"codex_cli_rs", "codex_cli", "codex_tui", "codex desktop", "codex"})
NON_HUMAN_ORIGINATORS = frozenset({"codex_exec"})  # 唯一自带「非人开」语义的 originator
NON_HUMAN_SOURCES = frozenset({"sdk-cli", "exec", "sdk"})  # source / thread_source 的整串等值判定
# source/thread_source 里出现即分身。`agent_created`：线程是 Agent 在 Desktop 里自己起的
# （真实盘面 `thread_source="agent_created_thread"` 106 个），不是用户亲手开的会话。
NON_HUMAN_FLAGS = ("subagent", "exec", "sdk", "fork_child", "agent_created")
# 会话级模型名不接受占位（§1.3.3 / §8.2）：`<synthetic>` 是错误消息、`unknown` 是客户端自己都说不知道。
# 名单只有一份 —— `common.PLACEHOLDER_MODELS`（判定 `common.placeholder_model`）；空名同样不进候选。
# 「这一轮记不记账」另走 `jsonl_generic.round_model`（= common.billing_model）：空名照记账，只有占位才丢。
_META_KEYS = ("id", "session_id", "cwd", "originator", "source", "thread_source", "subagent", "forked_from")
_UUID_RE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)

# HF 轨迹形态（israellaguan/codex-tool-use-trajectories 的 `traces/**` 子集，hydrate 成 rollout 后的长相）：
#   {"timestamp","type":"session_meta","payload":{"id","timestamp","cwd","originator":"Codex Desktop",
#     "model_provider","base_instructions":{"text":…},"trajectory":{"id","turn_id","segment","segments_total",
#     "thread_source","agent_role","task_source","n_tool_calls","n_failed_calls","flags"}}}
#   {"…","type":"turn_context","payload":{"turn_id","cwd","model":"gpt-5.5","effort":"medium"}}
#   {"…","type":"response_item","payload":{"type":"message","role":"user|assistant","content":[…]}}
#   {"…","type":"response_item","payload":{"type":"function_call","name","arguments","call_id"}}
#   {"…","type":"response_item","payload":{"type":"function_call_output","call_id","output"}}
#   {"…","type":"event_msg","payload":{"type":"task_started"|"user_message"|"task_complete"}}
# 关键差异：**一行 `event_msg:token_count` 都没有**（`info.last_token_usage` / `total_token_usage` 全缺），
# 也没有任何自定义 usage / tokens 字段（cd "$HOME/.codex/sessions" 里 33 个文件 grep 不到 usage 相关键）；
# 上游 trajectories.eval.jsonl 的 messages 只有 role + content，同样没有 token 数。
# 所以这一族只能是「源里确实没有 usage」，按第 7 条走文本估算；字段别名再多也读不出源里没有的数。
_HF_TRAJECTORY_NOTE = "HF 轨迹形态 rollout：无 token_count / 无 usage 字段，走文本估算并标 estimated"
# 估算正文要收哪些字段：工具调用的参数与回显是 Codex 上下文的大头（实测同一条轨迹回显是消息正文的 13 倍），
# 只数消息正文会把估算系统性压低一个数量级。`reasoning` 是密文、`world_state` 是环境快照，二者都不收。
_ESTIMATE_CALL_TYPES = frozenset({"function_call", "custom_tool_call", "local_shell_call"})
_ESTIMATE_OUTPUT_TYPES = frozenset({"function_call_output", "custom_tool_call_output", "local_shell_call_output"})
# 补扫时仍旧整行甩掉的两类大块：`reasoning` 是密文（估不了字数）、`world_state` 是环境快照（不是上下文）。
# 只按 `"type":"x"` 精确匹配，不用 `"snapshot"` 这种裸词——工具回显正文里出现这个词不该让它整行被丢掉。
_ESTIMATE_SKIP_MARKERS = (b'"type":"reasoning"', b'"type": "reasoning"',
                          b'"type":"world_state"', b'"type": "world_state"')

# §9 字节级预筛：一行里连这些片段都没有，就不可能带 token / 时间 / 元数据 / 用户原话，直接不解析。
# 片段一律写成裸词（不带两侧引号）：真实键名是 `last_token_usage` / `total_token_usage` / `token_count`，
# 写成 `b'"token"'` 一个都命中不了。命中多了只是少筛几条，命中少了会丢数据，所以宁可松。
# 顺序也是性能：`any()` 短路，`timestamp` 是每行都有的第一个键，放最前面 = 第一条就命中（实测按原顺序
# 把 usage/token 排前面，一行要多扫两遍全文，200 个文件反而慢 1.9 倍）。最后一个 `model` 是给老 rollout 留的：
# turn_context 行只靠它提供模型名。
_NEED_MARKERS = (b"timestamp", b"token", b"usage", b"session_meta", b"response_item", b"model")
# 整行丢掉的行：这些字段 codex.py 一律不读（reasoning 是密文、tool 回显是输出、world_state 是环境快照）。
# 类型值按 `"type":"x"` 精确匹配（紧凑与带空格的写法都列上）；写成裸露的 `"x"` 会误伤正文恰好整句是这个词的消息。
_SKIP_MARKERS = (
    b'"function_call_output"', b'"custom_tool_call_output"', b'"tool_result"', b'"snapshot"',
    b'"type":"reasoning"', b'"type": "reasoning"',
    b'"type":"item_completed"', b'"type": "item_completed"',
    b'"type":"world_state"', b'"type": "world_state"',
)


@dataclass(frozen=True)
class _Round:
    """一轮 API 回包的增量账：`usage` 是这一轮自己的 token（不是累计），`model` 是这一轮当时的模型名。

    `model` 允许是占位名 / 空串 —— 是不是真能记账留到收尾时由 `jsonl_generic.round_model` 判（§1.3.3）：
    这一轮自己报了占位名就整轮丢掉，报空名才取会话模型（考点 5：会话级没有真模型时它就是 gpt-5.6）。
    """

    model: str  # default-ok: 空=这一行没写模型名，收尾时取会话模型（会话级无真模型时是 gpt-5.6），不是安全默认值
    usage: Usage


def parse(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """Codex 单个 rollout（可压缩）→ `list[Session]`（契约 §1.2）：有目标年的行给 `[session]`，脏文件 / 没目标年给 `[]`。

    永不抛（I6）：脏 JSON、半截压缩包、坏时间戳都在 `iter_jsonl` 的既有风格里吞掉，整份文件的失败面收在
    这里一次 `PARSE_ERRORS` 兜底；逐轮的长上下文判定另有局部兜底（见 `_long_context`）。

    year / tz 是**行内事件时间**的过滤口径（`year_window` 的 [起, 止) 区间）：跨年文件里 2025 的 token 行
    既不进基线也不进增量、也不进 turns/user_texts —— 所以同一个文件在 2025 / 2026 跑两遍得到不同的账。
    """
    try:
        return _parse_file(source, Path(path), year=year, tz=tz)
    except PARSE_ERRORS:
        log.debug("annual_report codex 解析失败 path=%s", path, exc_info=True)
        return []


def _parse_file(source, p: Path, *, year: int, tz: tzinfo | None) -> list[Session]:
    """单文件扫描主体：逐行记账 + 逐轮增量 → 收尾成一枚 Session 的 list。"""
    y_start, y_end = year_window(year, tz)  # 一个文件算一次，逐行只做两次浮点比较
    meta: dict[str, Any] = {}
    prev_total: list[int] | None = None  # 上一条 total 快照；None = 还没见到基线
    total_rounds: list[_Round] = []  # 口径 2：total 逐行增量（第一个 total 只作基线）
    last_rounds: list[_Round] = []  # 口径 3 回退候选：去重后的 last 增量
    seen_last: set[tuple[int, ...]] = set()  # last_token_usage 快照签名（去重）
    saw_total = False  # 目标年内出现过 total_token_usage（决定最终走哪条口径）
    repeated_total = 0  # 与上一条完全相同的 total 快照行数（只用于 debug 账）
    times: list[float] = []
    rows_in_year = 0
    model = ""  # 这一轮当时见到的最新模型名（可能是占位名，收尾时判）
    session_model = ""  # 最近一个**真实**模型名（占位名不进来，用于 Session.model）
    cwd = ""
    project_identity = None
    item_texts: list[str] = []  # response_item 里的用户原文（首选）
    event_texts: list[str] = []  # event_msg:user_message（同一句话的另一份记录，二者只取一份）
    saw_usage = False  # 整份文件（不限年）有没有给过非零 usage：给过就绝不估算，见下面的赋值处
    est_texts: list[str] = []  # 文本估算用的正文（只有 saw_usage 为假时才会被消费）
    est_chars = 0  # 采样到的正文字符数，上限 ESTIMATE_CHARS
    est_total = 0  # **全文**正文总字符数（不设上限）：估算要按它外推，见 _scale_estimate

    def keep_est(text: str) -> bool:
        """攒估算正文：采样到 ESTIMATE_CHARS 就停，但**字数照常累计**（外推要用全文的量）。

        返回「采样还有没有余量」，调用方按它决定还要不要再拼字符串。
        """
        nonlocal est_chars, est_total
        if not text:
            return est_chars < ESTIMATE_CHARS
        est_total += len(text)
        if text and est_chars < ESTIMATE_CHARS:
            chunk = text[:ESTIMATE_CHARS - est_chars]
            est_texts.append(chunk)
            est_chars += len(chunk)
        return est_chars < ESTIMATE_CHARS

    for row in iter_jsonl(p, need=_NEED_MARKERS, skip=_SKIP_MARKERS):
        payload = row.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        kind = str(row.get("type") or "")
        rtype = str(payload.get("type") or "")
        project_identity = project_identity or project_identity_from_metadata(row, source=DEFAULT_AGENT)
        info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
        ts = to_epoch(row.get("timestamp") or row.get("time") or payload.get("timestamp"))
        in_year = ts is not None and y_start <= ts < y_end

        # 「这份文件到底给没给 usage」不限年：跨年的 token 行同样证明源里有真值，
        # 年内首末差算出来是 0 时也不许退回文本估算（否则会把别的年份的正文当成本年用量）。
        if not saw_usage and _has_usage(info):
            saw_usage = True

        if kind == "session_meta" or rtype == "session_meta":
            project_identity = project_identity or project_identity_from_metadata(
                payload, source=DEFAULT_AGENT, field_prefix="payload")
            for key in _META_KEYS:
                value = payload.get(key)
                if value not in (None, "", [], {}):
                    meta.setdefault(key, value)
        if not cwd:
            cwd = str(payload.get("cwd") or "")
        name = _model_of(payload, info)
        if name:
            model = name  # 这一轮当时的模型名（可能是占位，收尾时 round_model 判掉）
            if real_model(name):
                session_model = name  # 会话级模型只收真实名（§8.2：绝不把占位名当模型交出去）

        if not in_year:
            continue
        rows_in_year += 1
        if ts is not None:
            times.append(ts)

        if info:
            # 口径 2：total 逐行做差。第一个 total 只作基线（fork 重放的前缀就在基线里，不记账）；
            # 与上一行完全相同的 total（同一条快照被写多行）差值是全零，天然只记一次。
            total = info.get("total_token_usage")
            if isinstance(total, dict):
                snap = _fields(total)
                reported = _reported_fields(total)
                saw_total = True
                prev = prev_total
                prev_total = snap
                if prev is None:
                    log.debug("total 基线（fork 重放的前缀不记账）：%s", p)
                else:
                    delta = [max(0, snap[i] - prev[i]) for i in range(5)]
                    if any(delta):
                        total_rounds.append(_Round(model=model, usage=_usage_of(delta, reported=reported)))
                    else:
                        repeated_total += 1
            # 口径 3 的回退候选：last 本身就是「这一轮的增量」，按快照签名去重后一轮一条。
            # 只有在目标年内一个 total 都没有时才会被采用（两条路径绝不并行记账）。
            last = info.get("last_token_usage")
            if isinstance(last, dict):
                snap_last = _fields(last)
                last_reported = _reported_fields(last)
                sig = tuple(snap_last)
                if sig in seen_last:
                    log.debug("重复的 last_token_usage 快照跳过：%s", p)
                else:
                    seen_last.add(sig)
                    last_rounds.append(_Round(model=model, usage=_usage_of(snap_last, reported=last_reported)))
            continue  # token_count 行不是用户消息

        if rtype == "message" and str(payload.get("role") or "").lower() == "user":
            text = text_of(payload.get("content"))
        elif rtype == "message":
            # 助手原话不进 user_texts，但它是估算正文的一部分（HF 轨迹里助手消息是输出量的唯一线索）。
            keep_est(text_of(payload.get("content")))
            text = ""
        elif rtype in _ESTIMATE_CALL_TYPES:
            # 工具调用参数（`arguments` 是 JSON 串，`input` 是 custom_tool_call 的字段名）。
            keep_est(str(payload.get("arguments") or payload.get("input") or ""))
            text = ""
        elif rtype == "user_message":
            text = text_of(payload.get("message") or payload.get("text"))
        else:
            text = ""
        if text.strip():
            keep_est(text)
            (item_texts if rtype == "message" else event_texts).append(text)

    if not rows_in_year:
        log.debug("没有目标年的行，跳过：%s", p)
        return []
    if not saw_usage:
        # 补扫：主循环里被字节级预筛整行甩掉的工具回显（`function_call_output` / `custom_tool_call_output`）
        # 才是估算正文的大头，漏掉它们估算会低一个数量级。只在这种「源里没 usage」的文件上多读一遍；
        # 有 usage 的正常 rollout 一次都不会走到这里（§9 的预筛不受影响）。
        _collect_tool_outputs(p, y_start, y_end, keep_est)
    prompts = item_texts or event_texts  # 同一句话在两条流里各记一次：只用一份，轮次也就不会翻倍
    texts = [t for t in (clean_text(x) for x in prompts[:USER_TEXT_MAX]) if t]
    started, ended = span(times)
    session_uuid = str(meta.get("id") or meta.get("session_id") or "")
    if not session_uuid:
        found = _UUID_RE.search(p.name)
        session_uuid = found.group(1) if found else p.stem
    session = Session(
        source=str(getattr(source, "id", "") or DEFAULT_AGENT),
        agent=str(getattr(source, "agent", "") or DEFAULT_AGENT),
        session_id=session_uuid,
        path=str(p),
        started_at=started,
        ended_at=ended,
        usage=Usage(),  # 只由 push_slice 累加 / 估算分支直接赋值：I1（usage ≡ usage_of(slices)）靠这一条维持
        cwd=cwd,
        project=project_identity.name if project_identity is not None else "",
        model=session_model or DEFAULT_MODEL,  # 考点 5：拿不到真实模型名时按 gpt-5.6 计价
        human=_human_of(meta),
        estimated=False,
        turns=len(prompts),
        user_texts=[t[:USER_TEXT_CAP] for t in texts],
        service_tier="",
        # §1.3.2 / §1.4 I4：长上下文只按**单轮**判，逐轮结论随切片下沉；会话级开关恒 False。
        long_context=False,
        project_identity=project_identity,
        project_identity_provenance=project_identity.provenance if project_identity is not None else None,
    )
    rounds = total_rounds if saw_total else last_rounds  # 口径 2 / 口径 3：二选一，绝不并行记账
    dropped = 0
    if saw_usage:
        for rnd in rounds:
            # §1.3.3：这一轮报了占位模型（`<synthetic>` / `synthetic` / `unknown`）就整轮不记账；
            # 报空名则取会话模型（考点 5：会话级没有真模型时是 gpt-5.6），空名本身不构成「无模型的幽灵切片」。
            round_name = round_model(rnd.model, session.model)
            if round_name is None:  # None = 显式占位（唯一允许丢账的情形）；"" = 记账但模型未知（0 价）
                dropped += 1
                continue
            session.push_slice(rnd.usage, model=round_name, long_context=_long_context(round_name, rnd.usage))
    elif est_texts:
        # §1.3.4 估算轮不造假：只把估算额度记进 usage 并标 estimated，**不生成**任何切片
        # （否则账单里会出现一条没有模型的幽灵切片，按 unknown 价计费）。
        session.usage = _scale_estimate(usage_parsers.estimate(est_texts, session.model), est_chars, est_total)
        session.estimated = session.usage.total > 0
        log.debug("%s（%s）：全文 %d 字（采样 %d）→ 估 %d token",
                  _HF_TRAJECTORY_NOTE, p.name, est_total, est_chars, session.usage.total)
    if dropped or repeated_total or (saw_usage and len(rounds) > len(session.slices)):
        # 逐轮去重 / 占位跳过都发生了：留一行账，日后核账（fork 双算与幽灵切片就靠它回看）。
        log.debug("codex 逐轮切片 path=%s：口径=%s 轮次 %d → 入切片 %d（占位跳过 %d，重复 total 行 %d）",
                  p, "total 逐行差" if saw_total else "last 去重求和", len(rounds), len(session.slices),
                  dropped, repeated_total)
    return [session]


def _scale_estimate(sample: Usage, sample_chars: int, total_chars: int) -> Usage:
    """采样估算 → 全文外推：`estimate()` 只吃前 ESTIMATE_CHARS 字，剩下的按字数比等比放大。

    不做外推的话，一份 15 次工具调用的轨迹和一份 51 次的会估成同一个数（都撞到采样上限），
    R02 那 33 个 Session 就会长成一模一样的 6750 token —— 报里「哪个月最费」这类角度全成噪音。
    外推用的是全文正文字数，所以量级对得上；比例系数沿用 estimate 的 4 字符/token 与 8:1。
    """
    if sample_chars <= 0 or total_chars <= sample_chars:
        return sample
    scale = total_chars / sample_chars
    return Usage(input=round(sample.input * scale), cached_input=sample.cached_input,
                 cache_write=sample.cache_write, output=round(sample.output * scale),
                 reasoning=sample.reasoning)


def _model_of(payload: dict, info: dict) -> str:
    """这一行声明的模型名：`payload.model`（turn_context / response_item）→ `info.model`；没有给空串。"""
    name = payload.get("model")
    if isinstance(name, str) and name.strip():
        return name.strip()
    inner = info.get("model")
    if isinstance(inner, str) and inner.strip():
        return inner.strip()
    return ""


def _long_context(model: str, usage: Usage) -> bool:
    """这一轮是否按长上下文计价：阈值与判定全走 `pricing.is_long_context`，解析层不自己写数字。

    价目快照缺失 / 覆盖文件坏掉时 `long_threshold` 可能抛：降级成「不是长上下文」并记 debug，
    只影响这一片的档位，不许因为一次查价把整份会话的切片全丢掉（I6）。
    """
    try:
        return is_long_context(model, usage)
    except PARSE_ERRORS:
        log.debug("annual_report codex 长上下文判定失败 model=%r", model, exc_info=True)
        return False


def _has_usage(info: dict) -> bool:
    """`info` 里有没有任何一维非零 usage（`total_token_usage` / `last_token_usage` 任一即可）。

    全零不算：有些客户端照样会写 `token_count` 行但每一维都是 0（qoder 那种形态），
    这时整年按 0 记与按正文估算，后者的量级更接近真实（同 Ledger.add_usage 的判据）。
    """
    for key in ("total_token_usage", "last_token_usage"):
        raw = info.get(key)
        if isinstance(raw, dict) and any(_fields(raw)):
            return True
    return False


def _collect_tool_outputs(path: Path, y_start: float, y_end: float, keep_est: Callable[[str], bool]) -> None:
    """补扫被字节级预筛甩掉的工具回显行，把正文喂给估算（只在源里没 usage 时调用）。

    主循环已经收过消息正文与调用参数；这里只补 `function_call_output` / `custom_tool_call_output` 的 `output`
    ——这些行因为动辄几 KB 被 `_SKIP_MARKERS` 整行跳过，而它们恰好是 Codex 上下文的大头。
    行内时间仍按本地年判：跨年的旧轨迹不许算进本年的估算。

    这一遍**不提前收工**：外推要的是全文正文字数，中途 break 会把字数统计截断。代价是这类
    「无 usage」文件多读一遍（密文 reasoning 与环境快照仍由 skip 标记整行甩掉，不 decode），
    有 usage 的正常 rollout 一次都不会走到这里。
    """
    for row in iter_jsonl(path, skip=_ESTIMATE_SKIP_MARKERS):
        payload = row.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        if str(payload.get("type") or "") not in _ESTIMATE_OUTPUT_TYPES:
            continue
        ts = to_epoch(row.get("timestamp") or row.get("time") or payload.get("timestamp"))
        if ts is not None and not y_start <= ts < y_end:
            continue
        keep_est(str(payload.get("output") or payload.get("content") or ""))


def _human_of(meta: dict) -> bool:
    """人开 vs 分身（CONTRACT-v3.3 §8.1）。

    判「非人开」只认这几个显式签名：`originator == "codex_exec"`、`source`/`thread_source` 等于
    `sdk-cli`/`exec`/`sdk`、`thread_source == "subagent"`、`payload.subagent` 非空；
    另外 source/thread_source 里出现 `subagent|exec|sdk|fork_child|agent_created` 子串也算分身——
    本机真实盘面的 `source` 常常是 `{"subagent": {"thread_spawn": {...}}}` 这种对象（`_flat` 压平后才能命中），
    `thread_source` 还有 `agent_created_thread`（Agent 在 Desktop 里自己起的线程，不是用户亲手开的）。

    `originator` 落在 human 集合里（v3.3 补进 `Codex Desktop` / `Codex`，此前 2,901 个 Codex Desktop
    Session 全被判成 human=0 就是这个表漏了）且上面几条都不成立 → 人开。

    契约外的 originator（真实盘面还有 `remote-ai` 36 个、`T3 Code` 1 个）按**真人**处理：用户自己发起的
    远端 / 第三方客户端任务仍是他亲手开的会话，只有上面那些显式分身签名才不给算人。
    """
    if meta.get("subagent"):  # payload.subagent 非空：老版本把分身标记写在这一层
        return False
    origin = _flat(meta.get("originator"))
    if origin in NON_HUMAN_ORIGINATORS:
        return False
    source = _flat(meta.get("source"))
    thread = _flat(meta.get("thread_source"))
    if source in NON_HUMAN_SOURCES or thread in NON_HUMAN_SOURCES:
        return False
    if any(flag in f"{source} {thread}" for flag in NON_HUMAN_FLAGS):
        return False
    if origin in HUMAN_ORIGINATORS:
        return True
    if not origin:  # 很老的 rollout 没有 originator 字段：按人开算（v3.0 老行为）
        return True
    # 契约外 originator（本机真实盘面有 remote-ai / T3 Code）：按真人处理，记一行日志等下次补表
    log.debug("契约外 originator=%r（source=%r thread_source=%r），按真人处理", origin, source, thread)
    return True


def _flat(value: Any) -> str:
    """source / thread_source 可能是字符串或 `{"subagent": {"thread_spawn": …}}` 这类对象：
    键和值一起压成小写串再查子串（真实盘面的分身标记就写在**键**上：`source.subagent.thread_spawn`）。"""
    if isinstance(value, str):
        return value.strip().lower()
    if isinstance(value, dict):
        return " ".join(f"{_flat(k)} {_flat(v)}" for k, v in value.items()).strip()
    if isinstance(value, (list, tuple)):
        return " ".join(_flat(v) for v in value).strip()
    return ""


def _fields(raw: dict) -> list[int]:
    """token 快照 → [input(含缓存), cached, cache_write, output, reasoning]，缺字段按 0。"""
    cached = raw.get("cached_input_tokens")
    if cached is None:
        cached = raw.get("cache_read_input_tokens")
    return [as_count(raw.get("input_tokens")), as_count(cached), as_count(raw.get("cache_write_input_tokens")),
            as_count(raw.get("output_tokens")), as_count(raw.get("reasoning_output_tokens"))]


def _reported_fields(raw: dict) -> tuple[str, ...]:
    """这一份 token 快照实际带了哪些四维字段（显式 0 也算带了）。"""
    cached = raw.get("cached_input_tokens")
    if cached is None:
        cached = raw.get("cache_read_input_tokens")
    out: list[str] = []
    if raw.get("input_tokens") is not None:
        out.append("input")
    if cached is not None:
        out.append("cached_input")
    if raw.get("cache_write_input_tokens") is not None:
        out.append("cache_write")
    if raw.get("output_tokens") is not None:
        out.append("output")
    return tuple(out)


def _usage_of(fields: list[int], *, reported: tuple[str, ...] | None = None) -> Usage:
    """[input(含缓存), cached, cache_write, output, reasoning] → 一轮的四维用量。

    考点 3：Codex 的 `input_tokens` **含**缓存命中，所以 `Usage.input = input − cached`；
    `output` 已含 reasoning（`reasoning` 另留一维，重复计费由 pricing 侧决定，不在这里扣）。
    """
    present = reported if reported is not None else ("input", "cached_input", "cache_write", "output")
    derived = ("input",) if "input" in present and "cached_input" in present else ()
    return Usage(input=max(0, fields[0] - fields[1]), cached_input=fields[1], cache_write=fields[2],
                 output=fields[3], reasoning=fields[4],
                 evidence=UsageEvidence(parser="codex", reported=present, derived=derived))
