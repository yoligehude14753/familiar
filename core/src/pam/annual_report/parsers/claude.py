# Claude Code 会话解析（`<home>/.claude/projects/<slug>/<uuid>.jsonl`）。
# 口径（CONTRACT-v4.2 §1 + CONTRACT.md §4.2 + U03/U06）：
#   - **逐轮切片**（§1.3，本轮整改点）：每一条带 usage 的 assistant 行 = 一轮 API 回包，各自算一份 `UsageSlice`，
#     长上下文由 `pricing.is_long_context(该轮模型, 该轮用量)` 逐轮判定后随切片下沉；`Session.long_context` 永远 False，
#     不许再拿整场累计 token 反推（那就是 2,144 场被整体乘 2 倍的根因）；
#   - **逐轮去重**（§1.3.1）：Claude Code 的流式回包会把同一条消息写多行，按 `message.id` → `requestId` → `uuid`
#     → 「行号 + 时间戳」的次序定身份，同一身份只留**最终 / 最大**那份 usage（total 最大；并列取最后出现的一行）。
#     实测未去重会把总量吹到 1.8×–2.1×，`turns` 也必须不被流式重复行虚增；
#   - 四维直接映射 assistant 行的 message.usage：input_tokens / cache_read_input_tokens /
#     cache_creation_input_tokens / output_tokens；input_tokens 本身不含缓存读，所以照搬（不扣缓存）；
#   - 占位模型（`<synthetic>` / `synthetic` / `unknown`）的轮次不进切片、不进 usage（§1.3.3）；
#     **空模型名不跳过**：这一轮没写模型名 → 取会话主模型；会话级也没有 → 切片 `model=""` 按未知模型 0 价，
#     但 token 一分不少地进 `usage.total` 与切片（按「空名 = 占位」整轮丢掉就是静默丢账）；
#   - 主模型（v3.3 §8.2）：跳过占位名（`<synthetic>` / `synthetic` / `unknown` / 空，与 §1.3.3 同一份名单），
#     取出现次数最多的真实模型；一个真实模型都没有就留空串（census 归 unknown、按 0 价），绝不把占位名当模型交出去；
#   - human = 没有 isSidechain 主干行 且 entrypoint 不在 {sdk-cli, sdk, exec, ci}；
#   - turns = 用户的真人消息条数（子 Agent 的 isSidechain 行、tool_result 行、流式重复行都不算）；
#   - 时间轴只取主干行（sidechain 是子 Agent 的消息，会把 ended_at 拖到凌晨，U03 的 04:18 干扰行就是这一手）。
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import tzinfo
from pathlib import Path

from ..pricing import is_long_context
from ..types import USER_TEXT_CAP, USER_TEXT_MAX, Session, Usage, UsageEvidence, merge_usage_snapshots
from .common import (as_count, billing_model, clean_text, placeholder_model, project_identity_from_metadata, span,
                     record_parse_error, text_of, to_epoch, year_window, real_model)
from .jsonl_generic import PARSE_ERRORS, iter_rows, main_model

log = logging.getLogger(__name__)

DEFAULT_AGENT = "claude"
# 这些入口不是人在键盘上敲的：sdk 调用、脚本执行、CI 跑批（U06 里 75% 的会话就是这类）
NON_HUMAN_ENTRYPOINTS = frozenset({"sdk-cli", "sdk", "exec", "ci"})
# 契约里 Session.service_tier 只留这四档；Claude 侧的 "standard" 归到空串
# 四档里 standard 是「不放大」的显式档：切片上必须写成字面量 standard，**不能**写空串——
# 空串的语义是「沿用会话档位」，一个会话里只要有一轮 priority、其余轮次就会被跟着按 ×2 计价（v4.2 §1.3 的坑）。
SERVICE_TIERS = frozenset({"standard", "priority", "ultrafast", "flex"})
# 占位模型（§1.3.3）：这些名字的轮次是错误 / 合成 / 未标注消息，既不是模型也不是账单，整轮跳过。
# 名单只有一份 —— `common.PLACEHOLDER_MODELS`，判定走 `common.placeholder_model` / `common.billing_model`。
# 空串**不在**名单里：`common.real_model` 返回 "" 只表示「不参与主模型多数票」，不代表这一轮不记账。

# 字节级预筛的 key（CONTRACT §9）：一行里一个都不命中 → 直接不 json.loads。
# 前四个是 §9 点名的 info key（`b'"token'` 故意不带收尾引号，`"token"` / `"tokens"` / `"token_usage"` 都算命中）；
# 后四个是 Claude Code 的引导 / 元信息行可能带的字段——丢了它们会丢 cwd、sessionId、entrypoint（human 判定要用）。
CLAUDE_MARKS = (b'"message"', b'"timestamp"', b'"usage"', b'"token',
                b'"cwd"', b'"sessionId"', b'"session_id"', b'"entrypoint"')


@dataclass(frozen=True)
class _Round:
    """一轮 API 回包的候选账：同一身份（message.id 等）的多行里，只留 usage.total 最大的那一份。"""

    model: str  # default-ok: 空=这一行没写模型名（收尾时取会话主模型照记账，不是「整轮跳过」）
    service_tier: str  # default-ok: 空=沿用会话档位（standard / 未标注）
    usage: Usage


def parse(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """Claude Code 单个会话文件 → list[Session]（契约 §1.2）：签到给 `[session]`，没有目标年 / 读不动给 `[]`。

    永不抛（I6）：脏 JSON、半截文件、坏时间戳都在既有风格里吞掉，原因记 debug；整份文件的失败面
    收在最外层一次 `PARSE_ERRORS` 兜底，逐轮的长上下文判定另有局部兜底（详见 `_long_context`）。

    year / tz 是**行内事件时间**的过滤口径（`year_window` 的 [起, 止) 区间，与 common.event_year 一致）：
    跨年文件里 2025 的行既不进四维、也不进 turns/user_texts，更不会留下切片。
    """
    try:
        return _parse_file(source, Path(path), year=year, tz=tz)
    except PARSE_ERRORS:
        log.debug("annual_report claude 解析失败 path=%s", path, exc_info=True)
        record_parse_error()
        return []


def _row_cwd(row: dict, message: dict) -> str:
    return str(row.get("cwd") or message.get("cwd") or "").strip()


def _parse_file(source, p: Path, *, year: int, tz: tzinfo | None) -> list[Session]:
    """一个 Claude 文件可能在同一 session 内切换 cwd：按真实活动目录拆成多段 Session，每段独立保留来源；
    多目录文件无归属的记录只保留计量，不保留正文或项目。"""
    rows = []
    y_start, y_end = year_window(year, tz)
    groups: dict[str, list[dict]] = {}
    missing = []
    for row in iter_rows(p, CLAUDE_MARKS):
        message = row.get("message") if isinstance(row.get("message"), dict) else {}
        # 分目录前只保留后面会读取的正文。工具回显、图片和助手输出不随整份文件驻留。
        row.pop("toolUseResult", None)
        if message:
            if row.get("type") == "user" or (message.get("role") or row.get("role")) == "user":
                message["content"] = text_of(message.get("content"))
            else:
                message.pop("content", None)
        rows.append(row)
        ts = to_epoch(row.get("timestamp") or row.get("time") or message.get("timestamp"))
        if ts is None or not (y_start <= ts < y_end):
            continue
        cwd = _row_cwd(row, message)
        if not cwd:
            missing.append(row)
            continue
        groups.setdefault(cwd, []).append(row)
    if len(groups) > 1:
        out: list[Session] = []
        for cwd, group_rows in groups.items():
            parsed = _parse_group(source, p, year=year, tz=tz, _rows=group_rows, _cwd=cwd)
            out.extend(parsed)
        for item in _parse_group(source, p, year=year, tz=tz, _rows=missing) if missing else ():
            if item.slices:
                out.append(Session(source=item.source, agent=item.agent, path=item.path, session_id=p.stem,
                                   started_at=item.started_at, ended_at=item.ended_at, human=False,
                                   usage=item.usage, slices=item.slices, model=item.model,
                                   activity_cwds=tuple(groups)))
        return out
    # 即使目标年只有一个目录，也固定为那个目录：跨年文件里更早年份的 cwd 不能先占位覆盖今年来源。
    only_cwd = next(iter(groups)) if groups else ""
    return _parse_group(source, p, year=year, tz=tz, _rows=rows, _cwd=only_cwd) if rows else []


def _parse_group(source, p: Path, *, year: int, tz: tzinfo | None,
                 _rows: list[dict] | None = None, _cwd: str = "") -> list[Session]:
    """单文件/单目录段扫描主体：逐行记账 + 逐轮去重 → 收尾成一枚 Session 的 list。"""
    y_start, y_end = year_window(year, tz)  # 一个文件算一次，逐行只做两次浮点比较
    rounds: dict[str, _Round] = {}  # 轮次身份 → 该轮最好的那份 usage（dict 保序 = 首次出现的时间顺序）
    timestamps = {}
    seen_turns: set[str] = set()  # 已计过轮次的用户消息身份（流式 / 续跑重复行不许虚增 turns）
    main_times: list[float] = []
    all_times: list[float] = []
    texts: list[str] = []
    turns = 0
    main_rows = 0
    rows_in_year = 0
    cwd = _cwd
    user_times: list[float] = []
    models: dict[str, int] = {}  # 真实模型名 → 出现次数（占位名不进来，见 §8.2）
    model_rows: set[str] = set()  # 已参与多数票的轮次身份（同一轮重复行不重复投票）
    session_id = ""
    main_entrypoint = ""
    any_entrypoint = ""
    service_tier = ""
    project_identity = None
    dropped_placeholder = 0
    usage_rows = 0  # 目标年内带 usage 的 assistant 行数（去重前），只用来打一行 debug 账
    missing_turns: set[str] = set()  # 目标年内缺 usage 的逻辑回合（同一 message.id 后补 usage 会撤销）

    source_rows = _rows if _rows is not None else list(iter_rows(p, CLAUDE_MARKS))
    for idx, row in enumerate(source_rows, start=1):  # 预筛过再解析，§9；idx 是过筛后的行序
        kind = str(row.get("type") or "")
        message = row.get("message") if isinstance(row.get("message"), dict) else {}
        role = str(message.get("role") or row.get("role") or "")
        side = bool(row.get("isSidechain") or row.get("is_sidechain"))

        cwd = cwd or str(row.get("cwd") or message.get("cwd") or "")
        project_identity = project_identity or project_identity_from_metadata(row, source=DEFAULT_AGENT)
        session_id = session_id or str(row.get("sessionId") or row.get("session_id") or "")
        entry = str(row.get("entrypoint") or row.get("entryPoint") or "")
        if entry:
            any_entrypoint = entry
            if not side:
                main_entrypoint = entry

        ts = to_epoch(row.get("timestamp") or row.get("time") or message.get("timestamp"))
        in_year = ts is not None and y_start <= ts < y_end
        if in_year:
            rows_in_year += 1
            all_times.append(ts)
            if not side:
                main_times.append(ts)

        key = _round_key(row, message, idx, ts)
        raw_usage = message.get("usage")
        if not isinstance(raw_usage, dict):
            raw_usage = row.get("usage")
        has_usage = isinstance(raw_usage, dict) and bool(_reported_dims(raw_usage))

        if kind == "assistant" or role == "assistant":
            name = str(message.get("model") or row.get("model") or "").strip()
            if key not in model_rows:  # 同一轮的多行只投一票，否则流式重复会把多数票刷歪
                model_rows.add(key)
                if real_model(name):  # 占位名（`<synthetic>` / `synthetic` / `unknown` / 空）不参与多数票
                    models[name] = models.get(name, 0) + 1
            if not side:
                main_rows += 1
            if has_usage and in_year:
                usage_rows += 1
                if not placeholder_model(name):  # 只有显式占位整轮不记账；空名照记（收尾时取会话主模型）
                    tier = _tier_of(raw_usage)
                    timestamps.setdefault(key, ts)
                    _keep_round(rounds, key, _Round(model=name, service_tier=tier, usage=_usage_of(raw_usage)))
                    missing_turns.discard(key)
                    if tier:
                        service_tier = tier
                else:
                    dropped_placeholder += 1  # §1.3.3：显式占位模型的轮次不进切片、不进 usage
            elif in_year and not placeholder_model(name):
                if key not in rounds:
                    missing_turns.add(key)
            continue
        if kind == "user" or role == "user":
            if not side:
                main_rows += 1
            if not in_year or side:
                continue  # 子 Agent 的提示词不是用户原话
            if key in seen_turns:
                continue  # 同一条用户消息被重复写行：只算一轮
            seen_turns.add(key)
            text = text_of(message.get("content") if message else row.get("content"))
            if not text.strip():
                continue  # tool_result / 空消息不算一轮
            turns += 1
            if len(texts) < USER_TEXT_MAX:  # 只清洗前 8 条：后面的只数轮次，省掉每条的清洗开销
                cleaned = clean_text(text)
                if cleaned:
                    texts.append(cleaned[:USER_TEXT_CAP])
                    user_times.append(float(ts))

    if not rows_in_year:
        log.debug("没有目标年的行，跳过：%s", p)
        return []
    entrypoint = (main_entrypoint or any_entrypoint).strip().lower()
    times = main_times or all_times
    started, ended = span(times)
    model = main_model(models)
    session = Session(
        source=str(getattr(source, "id", "") or DEFAULT_AGENT),
        agent=str(getattr(source, "agent", "") or DEFAULT_AGENT),
        session_id=session_id or p.stem,
        path=str(p),
        started_at=started,
        ended_at=ended,
        usage=Usage(),  # 只由 push_slice 累加：I1（usage ≡ usage_of(slices)）靠这一条维持
        cwd=cwd,
        project=project_identity.name if project_identity is not None else "",
        model=model,
        human=main_rows > 0 and entrypoint not in NON_HUMAN_ENTRYPOINTS,
        estimated=False,
        turns=turns,
        user_texts=texts,
        service_tier=service_tier,
        long_context=False,  # §1.6：逐轮判定已下沉到切片，绝不再拿整场累计 token 推它
        project_identity=project_identity,
        project_identity_provenance=project_identity.provenance if project_identity is not None else None,
        usage_missing=len(missing_turns),
        activity_cwds=(str(cwd),) if cwd else (),
        user_times=tuple(user_times),
    )
    for key, rnd in rounds.items():
        # 这一轮自己有模型就用它；空名取会话主模型；会话级也没有 → ""（未知模型 0 价，token 一分不少照记）
        name = billing_model(rnd.model, model)
        if name is None:  # 显式占位：整轮不记账（上游已挡过，这里收尾再兜一次）
            dropped_placeholder += 1
            continue
        session.push_slice(rnd.usage, model=name, service_tier=rnd.service_tier,
                           message_key=key, timestamp=timestamps[key],
                           long_context=_long_context(name, rnd.usage))
    if dropped_placeholder or len(rounds) < usage_rows:
        # 去重 / 占位跳过都发生了：留一行账，日后核账（1.84×–2.13× 的重复计数就靠它回看）
        log.debug("claude 逐轮去重 path=%s：带 usage 行 %d → 入账轮次 %d（占位模型跳过 %d）",
                  p, usage_rows, len(rounds), dropped_placeholder)
    return [session]


# ---------------------------------------------------------------- 逐轮去重（§1.3.1）


def _round_key(row: dict, message: dict, idx: int, ts: float | None) -> str:
    """这一行的轮次身份：`message.id` → `requestId` → `uuid` → 「行号 + 时间戳」（§1.3.1 的降级链）。

    身份带类型前缀，避免 `message.id` 与 `uuid` 撞成同一个值；三级 id 全缺时用「过筛后的行序 + 时间戳」，
    它天然唯一，因此**不会**把两条本来就不同的消息误合并——宁可漏合并，也不许把真账压掉。
    """
    for kind, value in (("mid", message.get("id")), ("rid", row.get("requestId") or row.get("request_id")),
                        ("uid", row.get("uuid"))):
        token = str(value or "").strip()
        if token:
            return f"{kind}:{token}"
    return f"line:{idx}:{'' if ts is None else int(ts)}"


def _keep_round(rounds: dict[str, _Round], key: str, fresh: _Round) -> None:
    """同一身份的流式多行只留**最终 / 最大**那份 usage：total 更大就换掉；并列取最后出现的一行。

    为什么要「最大」而不是「最后一行非空」：流式中间态可能先写一份已完整的 usage、尾行反而只带增量字段；
    按 total 取大对两种写法都成立，并列时取后出现的（后出现的那行更接近最终态）。
    """
    prev = rounds.get(key)
    if prev is None:
        rounds[key] = fresh
        return
    # 同一消息 ID 的后续行逐维度合并：后补 output 等即使 total 较小也必须更新，缺的维度继承先前证据。
    rounds[key] = _Round(model=fresh.model or prev.model, service_tier=fresh.service_tier or prev.service_tier,
                         usage=merge_usage_snapshots(prev.usage, fresh.usage))


def _tier_of(raw: dict) -> str:
    """usage 里的 service_tier → 契约四档之一；`standard` / `default` / `auto` 归成字面量 standard。

    为什么不能归成空串：空串在 `Session.push_slice` 里的语义是「沿用会话档位」，于是同一个会话里
    只要有一轮 priority，剩下的 standard 轮次也会按 priority ×2 计价——档位必须逐轮写死。
    真的认不出（空 / 其它）才返回空串，那种情况沿用会话级值才是对的口径。
    """
    tier = str(raw.get("service_tier") or "").strip().lower()
    if tier in ("standard", "default", "auto"):
        return "standard"
    return tier if tier in SERVICE_TIERS else ""


def _long_context(model: str, usage: Usage) -> bool:
    """这一轮是否按长上下文计价：阈值与判定全走 `pricing.is_long_context`，解析层不自己写数字。

    价目快照缺失 / 覆盖文件坏掉时 `long_threshold` 可能抛：这里降级成「不是长上下文」并记 debug，
    只影响这一片的档位，不许因为一次查价把整份会话的切片全丢掉（I6）。
    """
    try:
        return is_long_context(model, usage)
    except PARSE_ERRORS:
        log.debug("annual_report claude 长上下文判定失败 model=%r", model, exc_info=True)
        return False


_USAGE_KEYS = {
    "input": "input_tokens",
    "cached_input": "cache_read_input_tokens",
    "cache_write": "cache_creation_input_tokens",
    "output": "output_tokens",
}


def _valid_count(value: object) -> bool:
    """只有真实的非负有限数值（含数字字符串）才算源上报；None / bool / {} 空对象 / N/A 等一律不算。"""
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, int):
        return 0 <= value <= ((1 << 53) - 1)
    if isinstance(value, float):
        number = value
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return False
    else:
        return False
    # token 计数是非负整数；0.7 / -1 / NaN / Infinity 都不是可上报的确定数量。
    return math.isfinite(number) and 0 <= number <= ((1 << 53) - 1) and number.is_integer()


def _reported_dims(raw: dict) -> tuple[str, ...]:
    return tuple(dim for dim, key in _USAGE_KEYS.items() if _valid_count(raw.get(key)))


def _usage_of(raw: dict) -> Usage:
    """Claude 的 usage 对象 → 四维：只记录真实有效的字段；空 usage / N/A 不能冒充已上报。"""
    reported = _reported_dims(raw)
    return Usage(
        input=as_count(raw.get("input_tokens")) if _valid_count(raw.get("input_tokens")) else 0,
        cached_input=as_count(raw.get("cache_read_input_tokens")) if _valid_count(raw.get("cache_read_input_tokens")) else 0,
        cache_write=as_count(raw.get("cache_creation_input_tokens")) if _valid_count(raw.get("cache_creation_input_tokens")) else 0,
        output=as_count(raw.get("output_tokens")) if _valid_count(raw.get("output_tokens")) else 0,
        evidence=UsageEvidence(parser="claude", reported=reported),
    )
