# Codex rollout 解析（`<home>/.codex/sessions/YYYY/MM/DD/rollout-<ts>-<uuid>.jsonl[.zst]`）。
# 口径（CONTRACT.md §4.2 的六条考点 + CONTRACT-v4.2 §1.2/§1.3/§1.4，逐条对应下面的实现）：
#   0. **返回 `list[Session]`**（v4.2 §1.2）：一份 rollout 就是一场会话 —— 有目标年的行给 `[session]`，
#      一行都没有 / 读不动给 `[]`（I6：永不抛）；
#   1. 只有 `last_token_usage` 时，同一轮的重复快照只算一次。不同轮即便五项计数相同也要分别计入。
#   2. 有 `total_token_usage` 时**逐行做差**：第 k 行 total − 第 k−1 行 total 就是第 k 轮的回包增量，
#      第一行有可信 last 时记入该轮，累计基线只排除 total - last；没有 last 时不推算。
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
#      空模型名只回退到有记录的会话模型，只有显式占位才整轮丢掉。
# 跨年：token / 用户原话 / 时间轴按行判年，元数据（session_meta 的 originator、cwd、模型）不分年。
# 性能（v3.3 §9）：逐行先做字节级预筛，不带 token/时间/元数据标记的行不 decode 不 json.loads；
# 大块 reasoning / tool_result / world_state 行整行跳过（这些字段 codex.py 一个都不读）。
from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import tzinfo
from pathlib import Path
from typing import Any

from .. import usage_parsers
from ..pricing import is_long_context
from ..types import USER_TEXT_CAP, USER_TEXT_MAX, Session, Usage, UsageEvidence
from .common import (clean_text, iter_jsonl, project_identity_from_metadata, record_parse_error, span, text_of, to_epoch,
                     year_window, real_model)
from .jsonl_generic import ESTIMATE_CHARS, PARSE_ERRORS, round_model

log = logging.getLogger(__name__)

DEFAULT_AGENT = "codex"
HUMAN_ORIGINATORS = frozenset({"codex_cli_rs", "codex_cli", "codex_tui", "codex desktop", "codex"})
NON_HUMAN_ORIGINATORS = frozenset({"codex_exec"})  # 唯一自带「非人开」语义的 originator
NON_HUMAN_SOURCES = frozenset({"sdk-cli", "exec", "sdk"})  # source / thread_source 的整串等值判定
# source/thread_source 里出现即分身。`agent_created`：线程是 Agent 在 Desktop 里自己起的
# （真实盘面 `thread_source="agent_created_thread"` 106 个），不是用户亲手开的会话。
NON_HUMAN_FLAGS = ("subagent", "exec", "sdk", "fork_child", "agent_created")
# 会话级模型名不接受占位（§1.3.3 / §8.2）：`<synthetic>` 是错误消息、`unknown` 是客户端自己都说不知道。
# 名单只有一份 —— `common.PLACEHOLDER_MODELS`（判定 `common.placeholder_model`）；空名同样不进候选。
# 「这一轮记不记账」另走 `jsonl_generic.round_model`（= common.billing_model）：空名照记账，只有占位才丢。
_META_KEYS = ("id", "session_id", "cwd", "originator", "source", "thread_source", "subagent", "forked_from", "forked_from_id")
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
    这一轮自己报了占位名就整轮丢掉，报空名才取会话模型；未知模型不计价。
    """

    model: str
    usage: Usage
    cumulative: tuple[int, ...] = ()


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
        record_parse_error()
        return []


def _rollout_rows(path: Path) -> Iterator[dict]:
    """token_count 是累计账本。只将尚未被它覆盖的末尾直报交给同一条差分链。"""
    pending: list[dict] = []
    previous = previous_last = None
    for row in iter_jsonl(path, need=_NEED_MARKERS, skip=_SKIP_MARKERS):
        payload = row.get("payload")
        if isinstance(payload, dict):
            if row.get("type") == "token_usage_record" and "thread_token_usage" in payload and "usage" in payload:
                # 直报与随后写入的 token_count 通常是同一轮。旧客户端的两套累计基线并不总一致，
                # 不能交错相减。保留本行的模型和时间，只有未落快照的尾部才参与计量。
                pending.append({"timestamp": row.get("timestamp"), "type": "token_usage_record",
                                "payload": {"model": payload.get("model"), "info": {
                                    "total_token_usage": payload["thread_token_usage"],
                                    "last_token_usage": payload["usage"]}}})
            elif isinstance(payload.get("info"), dict) and "total_token_usage" in payload["info"]:
                info = payload["info"]
                total = info["total_token_usage"]
                for index, direct in enumerate(pending):
                    if direct["payload"]["info"]["total_token_usage"] == total:
                        reported = direct["payload"]["info"]["last_token_usage"]
                        # 同位置的快照可能仍带着上一轮 last。直报与累计差逐维一致才能替换。
                        if info.get("last_token_usage") == previous_last and reported != previous_last:
                            before, after, usage = _receipt(previous), _receipt(total), _receipt(reported)
                            if before and after and usage and after.delta(before) == usage:
                                info = dict(info, last_token_usage=reported)
                                row = dict(row, payload=dict(payload, info=info))
                        # 用直报时间归年，避免跨年延迟落盘让同一笔用量换年。
                        if reported == info.get("last_token_usage") and to_epoch(direct["timestamp"]) is not None:
                            row = dict(row, timestamp=direct["timestamp"])
                        del pending[:index + 1]
                        break
                else:
                    if total != previous:
                        pending.clear()
                previous, previous_last = total, info.get("last_token_usage")
        yield row
    yield from pending


def _parse_file(source, p: Path, *, year: int, tz: tzinfo | None) -> list[Session]:
    """单文件扫描主体：逐行记账 + 逐轮增量 → 收尾成一枚 Session 的 list。"""
    y_start, y_end = year_window(year, tz)  # 一个文件算一次，逐行只做两次浮点比较
    meta: dict[str, Any] = {}
    prev_total: _Receipt | None = None
    prev_last: _Receipt | None = None
    prev_interval: _Receipt | None = None
    pending_first_model: str | None = None
    broken_chain = False
    incomplete = False
    total_rounds: list[_Round] = []
    last_rounds: list[_Round] = []  # 口径 3 回退候选：去重后的 last 增量
    seen_last: set[tuple[str | float | None, tuple[int, ...]]] = set()
    # 相同 turn_id 可能在后面重放。旧格式缺 ID 时用上下文时间，不能用反复上报的快照时间。
    turn_scope: str | float | None = None
    saw_total = False  # 目标年内出现过 total_token_usage（决定最终走哪条口径）
    repeated_total = 0  # 与上一条完全相同的 total 快照行数（只用于 debug 账）
    times: list[float] = []
    rows_in_year = 0
    model = ""  # 这一轮当时见到的最新模型名（可能是占位名，收尾时判）
    session_model = ""  # 最近一个**真实**模型名（占位名不进来，用于 Session.model）
    cwd = ""
    project_identity = None
    item_texts: list[tuple[str, float | None]] = []  # response_item 里的用户原文与时间戳（首选）
    event_texts: list[tuple[str, float | None]] = []  # event_msg:user_message（同一句话的另一份记录，二者只取一份）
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

    for row in _rollout_rows(p):
        payload = row.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        kind = str(row.get("type") or "")
        rtype = str(payload.get("type") or "")
        project_identity = project_identity or project_identity_from_metadata(row, source=DEFAULT_AGENT)
        info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
        ts = to_epoch(row.get("timestamp") or row.get("time") or payload.get("timestamp"))
        in_year = ts is not None and y_start <= ts < y_end
        if kind == "turn_context":
            raw_turn_id = payload.get("turn_id")
            if isinstance(raw_turn_id, str) and raw_turn_id.strip():
                turn_scope = raw_turn_id.strip()
            elif raw_turn_id is None and in_year:
                turn_scope = ts

        # 「这份文件到底给没给 usage」不限年：跨年的 token 行同样证明源里有真值，
        # 年内首末差算出来是 0 时也不许退回文本估算（否则会把别的年份的正文当成本年用量）。
        total = _receipt(info.get("total_token_usage"))
        last = _receipt(info.get("last_token_usage"))
        if (total and any(total.counts)) or (last and any(last.counts)):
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

        if in_year:
            rows_in_year += 1
            times.append(ts)
        elif ts is None or ts >= y_end:
            continue

        if "total_token_usage" in info:
            if last_rounds:
                incomplete = True
            first_in_year = in_year and not saw_total
            saw_total |= in_year
            if broken_chain:
                continue
            if total is None:
                incomplete = True
                broken_chain = prev_total is not None
                continue
            if total == prev_total and rtype == "token_count" and _context_refresh(info):
                # 压缩后的上下文大小只更新窗口占用，未新增请求，也不能撤销前一轮真实回执。
                continue
            if kind == "token_usage_record" and prev_total is not None and total != prev_total:
                # 只补能逐维对上的尾部。基线不一致时不能把历史累计差当成本次调用。
                if last is None or total.delta(prev_total) != last:
                    incomplete = True
                    continue
            invalid_last = "last_token_usage" in info and (last is None or not total.contains(last))
            if prev_total is None:
                interval = last
            elif (first_in_year and total == last and total.counts[0] < prev_total.counts[0]
                  and total.counts[3] < prev_total.counts[3]):
                interval = last
            else:
                interval = total.delta(prev_total)
                if interval is None:
                    broken_chain = incomplete = True
                    continue
                if not any(interval.counts):
                    repeated_total += 1
                    if last is not None:
                        invalid_last |= prev_last is not None and last != prev_last
                        invalid_last |= prev_interval is not None and not prev_interval.contains(last)
                    if invalid_last:
                        broken_chain = incomplete = True
                        if total_rounds and total_rounds[-1].cumulative == total.counts:
                            total_rounds.pop()
                    elif last is not None:
                        # 首个累计位置可能先报 total，随后才补 last。只补本年缺报的一轮，沿用首次的模型。
                        if pending_first_model is not None and in_year and any(last.counts):
                            total_rounds.append(_Round(model=pending_first_model, usage=last.usage(), cumulative=total.counts))
                        pending_first_model = None
                        prev_last = last
                    continue
                if invalid_last or (last and not interval.contains(last)):
                    broken_chain = incomplete = True
                    if in_year and not invalid_last:
                        total_rounds.append(_Round(model=model, usage=interval.usage(unverified=True)))
                    continue
            pending_first_model = model if prev_total is None and in_year and "last_token_usage" not in info else None
            prev_total = total
            prev_last = last
            prev_interval = interval
            if invalid_last:
                incomplete = True
            elif in_year and interval and any(interval.counts):
                total_rounds.append(_Round(model=model, usage=interval.usage(), cumulative=total.counts))
            continue

        if prev_total is not None and ("last_token_usage" in info or (rtype == "token_count" and info)):
            broken_chain = incomplete = True
            continue
        if not in_year:
            continue
        if info:
            if "last_token_usage" in info:
                if last is None:
                    incomplete = True
                elif (turn_scope, last.counts) not in seen_last:
                    seen_last.add((turn_scope, last.counts))
                    last_rounds.append(_Round(model=model, usage=last.usage()))
            continue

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
            (item_texts if rtype == "message" else event_texts).append((text, float(ts) if isinstance(ts, (int, float)) else None))

    if not rows_in_year:
        log.debug("没有目标年的行，跳过：%s", p)
        return []
    if not saw_usage and not incomplete:
        # 补扫：主循环里被字节级预筛整行甩掉的工具回显（`function_call_output` / `custom_tool_call_output`）
        # 才是估算正文的大头，漏掉它们估算会低一个数量级。只在这种「源里没 usage」的文件上多读一遍；
        # 有 usage 的正常 rollout 一次都不会走到这里（§9 的预筛不受影响）。
        _collect_tool_outputs(p, y_start, y_end, keep_est)
    prompts = item_texts or event_texts  # 同一句话在两条流里各记一次：只用一份，轮次也就不会翻倍
    cleaned_pairs = [(ct, t_at) for x, t_at in prompts[:USER_TEXT_MAX] if (ct := clean_text(x))]
    texts = [ct for ct, _ in cleaned_pairs]
    user_times = tuple(t_at for _, t_at in cleaned_pairs)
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
        model=session_model,
        human=_human_of(meta),
        estimated=False,
        turns=len(prompts),
        user_texts=[t[:USER_TEXT_CAP] for t in texts],
        user_times=user_times,
        service_tier="",
        # §1.3.2 / §1.4 I4：长上下文只按**单轮**判，逐轮结论随切片下沉；会话级开关恒 False。
        long_context=False,
        project_identity=project_identity,
        project_identity_provenance=project_identity.provenance if project_identity is not None else None,
    )
    rounds = total_rounds if saw_total else last_rounds  # 口径 2 / 口径 3：二选一，绝不并行记账
    session.usage_missing = int(incomplete)
    dropped = 0
    if saw_usage:
        parent = meta.get("forked_from_id") or meta.get("forked_from")
        parent = parent if isinstance(parent, str) else ""
        rollout = meta.get("id") or meta.get("session_id")
        prefix = hashlib.sha256()
        for rnd in rounds:
            # §1.3.3：这一轮报了占位模型（`<synthetic>` / `synthetic` / `unknown`）就整轮不记账；
            round_name = round_model(rnd.model, session.model)
            if round_name is None:  # None = 显式占位（唯一允许丢账的情形）；"" = 记账但模型未知（0 价）
                dropped += 1
                continue
            key = ""
            if rnd.cumulative and rollout:
                prefix.update(repr((round_name, rnd.cumulative, rnd.usage.as_dict())).encode())
                key = f"{hashlib.sha256(parent.encode()).hexdigest() if parent else ''}:{prefix.hexdigest()}"
            session.push_slice(rnd.usage, model=round_name, long_context=_long_context(round_name, rnd.usage),
                               replay_key=key)
    elif est_texts and not incomplete:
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


_COUNTERS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens",
             "reasoning_output_tokens")
_DIMENSIONS = ("input", "cached_input", "cache_write", "output", "reasoning")


@dataclass(frozen=True)
class _Receipt:
    counts: tuple[int, ...]
    present: tuple[str, ...]

    def contains(self, part: _Receipt) -> bool:
        """扣除子回执后，剩余各维及去缓存输入、非推理输出也必须非负。"""
        return set(part.present) <= set(self.present) and _consistent(
            tuple(limit - value for limit, value in zip(self.counts, part.counts)))

    def delta(self, previous: _Receipt) -> _Receipt | None:
        if self.present != previous.present or not self.contains(previous):
            return None
        return _Receipt(tuple(now - old for now, old in zip(self.counts, previous.counts)), self.present)

    def usage(self, *, unverified: bool = False) -> Usage:
        inclusive, hit, write, output, reasoning = self.counts
        reported = tuple(dim for dim in self.present if dim != "reasoning")
        derived = ("input",) if "cached_input" in reported else ()
        return Usage(input=inclusive - hit, cached_input=hit, cache_write=write, output=output,
                     reasoning=reasoning, evidence=UsageEvidence(parser="codex", reported=reported, derived=derived,
                                                                unverified=unverified))


def _consistent(counts: tuple[int, ...]) -> bool:
    inclusive, hit, write, output, reasoning = counts
    return 0 <= hit <= inclusive and write >= 0 and 0 <= reasoning <= output


def _context_refresh(info: dict) -> bool:
    raw = info.get("last_token_usage")
    if not isinstance(raw, dict) or "model_context_window" not in info:
        return False
    # 此种 token_count 的 total_tokens 是上下文占用量，五个用量分量均显式归零。
    return (type(raw.get("total_tokens")) is int and 0 <= raw["total_tokens"] < 2**63
            and all(type(raw.get(key)) is int and raw[key] == 0 for key in _COUNTERS)
            and not (raw.get("cache_read_input_tokens") or raw.get("input_tokens_details")))


def _receipt(raw: Any) -> _Receipt | None:
    """只接受原生非负整数；缺失维度保留未报状态，不用宽松转换修补非法值。"""
    if not isinstance(raw, dict) or "input_tokens" not in raw:
        return None
    for key in (*_COUNTERS, "cache_read_input_tokens", "total_tokens"):
        if key in raw and (type(raw[key]) is not int or not 0 <= raw[key] < 2**63):
            return None
    if "cache_read_input_tokens" in raw:
        read = raw["cache_read_input_tokens"]
        if raw.get("cached_input_tokens", read) != read:
            return None
        raw = dict(raw, cached_input_tokens=read)
    details = raw.get("input_tokens_details")
    if isinstance(details, dict) and "cached_tokens" in details:
        hit = details["cached_tokens"]
        if type(hit) is not int or raw.get("cached_input_tokens", hit) != hit:
            return None
        raw = dict(raw, cached_input_tokens=hit)
    if "cached_input_tokens" not in raw:
        return None
    counts = tuple(raw.get(key, 0) for key in _COUNTERS)
    if not _consistent(counts):
        return None
    if "total_tokens" in raw and raw["total_tokens"] != counts[0] + counts[3]:
        return None
    return _Receipt(counts, tuple(dim for dim, key in zip(_DIMENSIONS, _COUNTERS) if key in raw))
