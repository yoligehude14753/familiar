# usage 口径归一（WP-A2）：各家原始 usage → types.Usage；源里根本没有 usage 时按文本估算；估算来源清单。
# 口径见 CONTRACT.md §4.3：
#   - estimate：~4 字符/token，input:output = 8:1，cached = 0（只有 raw 里一个可用字段都没有时才用它）；
#   - normalize：吃各家字段别名（Claude 的 cache_read_input_tokens、OpenAI 的 prompt_tokens/…_details.cached_tokens、
#     DSH 的 inputTokens、OpenCode 的 tokens.cache.read 等），统一成「input 不含缓存」的四维；
#     哪家的 input 含缓存不写死：先看 provider 表，再看命中字段名，最后一条兜底是「cached 比 input 还大 → 这份数据
#     自己已经扣过缓存」，三种判据都来自实测样本（见下方 EXCLUSIVE_SOURCES 与 _already_exclusive 的注释）；
#   - is_estimated_source：只给 census 拼 notes 用（「含估算来源：Cursor」），不参与计费判断。
from __future__ import annotations

import json
import logging
from typing import Any

from ..store.ledger import _nullable_count as _strict_count
from .parsers.common import as_count
from .types import Usage, UsageEvidence

log = logging.getLogger(__name__)

# 这些源的会话文件里没有 token 数（或经常没有），census 要在 P1 标注「含估算」
ESTIMATED_SOURCES = frozenset({"cursor", "cursor_db", "muse", "cline", "gemini"})
# input **不含**缓存读、直接照搬的源：
#   claude / anthropic —— Anthropic 官方口径，input_tokens 天生不含缓存（契约 §4.2 Claude 行）；
#   opencode —— message.data.tokens 的 total = input + cache.read + cache.write + output + reasoning（实测样本
#     10854 = 8951 + 1792 + 0 + 69 + 42），input 已不含缓存，再扣一次会凭空少算 cache.read。
# 其余源（codex / dsh / antigravity / gemini …）按契约 §4.2 各自写明的那句「input − cached」处理。
EXCLUSIVE_SOURCES = frozenset({"claude", "anthropic", "opencode"})
CHAR_PER_TOKEN = 4  # 粗估：4 字符 ≈ 1 token（中英混排的经验值，只用于「源里没有 usage」的会话）
OUTPUT_RATIO = 8  # input:output = 8:1

_INPUT_KEYS = ("input_tokens", "inputTokens", "prompt_tokens", "promptTokens", "uncached_input_tokens", "input", "tokens_in")
_CACHED_KEYS = ("cached_input_tokens", "cachedInputTokens", "cache_read_input_tokens", "cacheReadInputTokens",
                "cached_tokens", "cachedTokens", "cache_read_tokens", "cacheReadTokens", "cache_read", "cacheRead")
_WRITE_KEYS = ("cache_creation_input_tokens", "cacheCreationInputTokens", "cache_write_input_tokens",
               "cacheWriteInputTokens", "cache_creation_tokens", "cache_write_tokens", "cacheWriteTokens", "cache_write")
_OUTPUT_KEYS = ("output_tokens", "outputTokens", "completion_tokens", "completionTokens", "output", "tokens_out")
_REASON_KEYS = ("reasoning_output_tokens", "reasoningOutputTokens", "reasoning_tokens", "reasoningTokens", "reasoning")
# Anthropic 专属字段名：出现它们就说明这份 raw 已经是「input 不含缓存」的口径
_ANTHROPIC_KEYS = frozenset({"cache_read_input_tokens", "cache_creation_input_tokens"})
_USAGE_DETAILS_SCHEMA = "pam.usage-details/1"


def _row_field(row: Any, key: str) -> tuple[bool, Any]:
    """从 dict / sqlite3.Row 取一个可缺列、可 NULL 的字段：返回（列是否存在，值）。"""
    try:
        return True, row[key]
    except (KeyError, IndexError, TypeError):
        return False, None


def familiar_usage(row: Any) -> tuple[Usage, UsageEvidence] | None:
    """Familiar `pam.db.usage` 一行 → ``(Usage, UsageEvidence)``；不抛、不猜、不把 NULL 当上报。

    持久层 ``prompt_tokens`` 保存源里原值（OpenAI/DeepSeek 兼容口径下含缓存读），
    ``cached_input_tokens`` 与 ``usage_details_json`` 由模型回包的唯一捕获出口写入。
    ``usage_details_json`` 的口径：``schema=pam.usage-details/1``，
    ``cache_in_input=True`` 表示 prompt 含读；``reported`` 是已上报维，
    ``source_fields`` 是命中的原始字段名，``conflicts`` 非空表示同义字段冲突或值非法。

    - 新行且口径/证据合法：含读时 ``cached_input`` reported，``input=prompt-cached`` 为 derived
      （读为 0 时新输入就是原总输入，直接 reported）；明确 0 保留；输出按原值，reasoning 已含在 output。
    - 旧行/缺证据/冲突：数值 ``input`` 只保留历史总输入，evidence 不声明 input 或 cached_input 已上报；
      ``raw_input`` 留原总输入，``conflicts`` 标不可拆分。调用方仍可据 evidence 判缺失。
    - 没有 prompt/completion 两个基本字段时返回 None；未知缓存写保持未声明，不补 0。
    """
    if row is None:
        return None
    prompt_present, prompt_raw = _row_field(row, "prompt_tokens")
    output_present, output_raw = _row_field(row, "completion_tokens")
    if not prompt_present and not output_present:
        return None
    prompt_n = as_count(prompt_raw)
    output_n = as_count(output_raw)
    prompt_ok = prompt_present and _strict_count(prompt_raw) is not None
    output_ok = output_present and _strict_count(output_raw) is not None
    _, estimated_raw = _row_field(row, "estimated")
    estimated = bool(estimated_raw)

    cached_present, cached_raw = _row_field(row, "cached_input_tokens")
    write_present, write_raw = _row_field(row, "cache_write_tokens")
    cached_n = _strict_count(cached_raw) if cached_present else None
    write_n = _strict_count(write_raw) if write_present else None

    _, details_raw = _row_field(row, "usage_details_json")
    details: dict = {}
    if isinstance(details_raw, dict):
        details = details_raw
    elif isinstance(details_raw, str) and details_raw.strip():
        try:
            parsed = json.loads(details_raw)
            details = parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            details = {}
    details_ok = str(details.get("schema") or "") == _USAGE_DETAILS_SCHEMA
    declared = details.get("reported") if isinstance(details.get("reported"), list) else []
    declared_set = {item for item in declared if isinstance(item, str)}
    raw_conflicts = details.get("conflicts") if details_ok else []
    conflicts = {item for item in raw_conflicts if isinstance(item, str)} if isinstance(raw_conflicts, list) else set()
    cache_in = details.get("cache_in_input") if details_ok else None
    cache_in_known = cache_in is True or cache_in is False

    reported: list[str] = []
    derived: list[str] = []
    conflicts_out: list[str] = []
    new_input: int | None = None
    cached_used = 0
    write_used = 0
    raw_input: int | None = prompt_n if prompt_ok else None
    cache_in_input = False
    raw_input_uncached = False

    # 缓存写是独立维度：只有列值合法且明细明确声明已上报才计入；本次未实现缓存写抓取。
    write_ok = bool(details_ok and "cache_write" in declared_set and write_n is not None and "cache_write" not in conflicts)
    if details_ok and "cache_write" in declared_set and write_n is None:
        conflicts_out.append("cache_write")
    if write_ok:
        write_used = write_n or 0
        reported.append("cache_write")

    # 新口径：只有完整证据链才拆分；缺明细的裸列不能自行解释成含读或不含读。
    cache_valid = bool(details_ok and cache_in_known and "cached_input" in declared_set and cached_n is not None
                       and "cached_input" not in conflicts and not (conflicts & {"cached_input", "input"}))
    if cache_valid and cache_in is True and prompt_ok and (cached_n or 0) <= prompt_n:
        cached_used = cached_n or 0
        reported.append("cached_input")
        if cached_used > 0:
            new_input = prompt_n - cached_used
            derived.append("input")  # 新输入由总输入扣缓存读得到，不把含读总输入再报成独立新输入
        else:
            new_input = prompt_n  # 明确零：无需扣减，原总输入就是新输入
            reported.append("input")
        cache_in_input = True
        raw_input_uncached = False
    elif cache_valid and cache_in is False and prompt_ok:
        cached_used = cached_n or 0
        new_input = prompt_n
        cache_in_input = False
        reported.extend(("input", "cached_input"))
        raw_input_uncached = True
    else:
        new_input = prompt_n  # 仅保留历史总输入数值；不加入 reported/derived
        if cached_raw is not None or (details_ok and ("cached_input" in declared_set or "cached_input" in conflicts)):
            conflicts_out.extend(("input", "cached_input"))

    if output_ok:
        reported.append("output")
    # core 维度顺序稳定，去重；冲突维度同时从 reported/derived 过滤（即使明细声明与列值互相矛盾）。
    conflict_tuple = tuple(dict.fromkeys(conflicts_out))
    conflict_set = set(conflict_tuple)
    order = ("input", "cached_input", "cache_write", "output")
    reported_tuple = tuple(d for d in order if d in reported and d not in conflict_set)
    derived_tuple = tuple(d for d in order if d in derived and d not in conflict_set and d not in reported_tuple)
    evidence = UsageEvidence(
        parser="familiar",
        reported=reported_tuple,
        derived=derived_tuple,
        estimated=estimated,
        conflicts=conflict_tuple,
        cache_in_input=cache_in_input,
        raw_input=raw_input,
        raw_input_uncached=raw_input_uncached,
    )
    usage = Usage(
        input=new_input if new_input is not None else prompt_n,
        cached_input=cached_used,
        cache_write=write_used,
        output=output_n,
        evidence=evidence,
    )
    return usage, evidence


def estimate(texts: list[str], model: str = "") -> Usage:  # default-ok: 空值=未知/未提供（扫描盘面时本来就可能没有），不是安全默认值
    """按文本估 token：~4 字符/token，input:output = 8:1，cached = 0。

    只给「源里没有 usage」的会话兜底（Cursor / Cline / Muse 这类），估出来的会话要标 estimated=True。
    model 目前不参与换算（各家分词差异留给以后），只为调用方签名稳定。
    """
    chars = sum(len(t) for t in texts or [] if t)
    if chars <= 0:
        return Usage()
    tokens_in = round(chars / CHAR_PER_TOKEN)
    return Usage(input=tokens_in, output=round(tokens_in / OUTPUT_RATIO))


def normalize(raw: dict, provider: str) -> Usage | None:
    """各家原始 usage 字典 → 四维 Usage（input 已扣掉缓存读）；一个可认字段都没有返回 None。

    provider 用发现表的 source id（claude / codex / dsh / opencode / …）。三条判据依次生效：
      1. provider 在 EXCLUSIVE_SOURCES（claude / anthropic / opencode）→ input 照搬；
      2. raw 命中 Anthropic 专属字段名（cache_read_input_tokens / cache_creation_input_tokens）→ input 照搬；
      3. cached > input → 这份数据自己已经扣过缓存（含缓存的 input 不可能比 cached 小），照搬；
    都不成立才按「input 含缓存」减掉 cached（codex / dsh / antigravity 的常规形态）。
    """
    if not isinstance(raw, dict):
        return None
    values: dict[str, int] = {}
    matched: dict[str, str] = {}  # 每维命中的别名，用来判口径
    for target, keys in (("input", _INPUT_KEYS), ("cached", _CACHED_KEYS), ("cache_write", _WRITE_KEYS),
                         ("output", _OUTPUT_KEYS), ("reasoning", _REASON_KEYS)):
        for key in keys:
            value = _num(raw.get(key))
            if value is not None:
                values[target] = value
                matched[target] = key
                break
    if "cached" not in values:
        value = _nested(raw, (("prompt_tokens_details", "cached_tokens"), ("input_tokens_details", "cached_tokens"),
                              ("cache", "read"), ("cache", "read_tokens")))
        if value is not None:
            values["cached"] = value
    if "cache_write" not in values:
        value = _nested(raw, (("cache", "write"), ("cache", "write_tokens"), ("cache", "creation")))
        if value is not None:
            values["cache_write"] = value
    if not values:
        log.debug("没有可认的 usage 字段（provider=%s）：%s", provider, sorted(raw)[:12])
        return None
    cached = values.get("cached", 0)
    tokens_in = values.get("input", 0)
    if not _already_exclusive(provider, matched, tokens_in, cached):
        tokens_in = max(0, tokens_in - cached)  # OpenAI 一族的 input 含缓存读
    return Usage(input=max(0, tokens_in), cached_input=cached, cache_write=values.get("cache_write", 0),
                 output=values.get("output", 0), reasoning=values.get("reasoning", 0))


def _already_exclusive(provider: str, matched: dict[str, str], tokens_in: int, cached: int) -> bool:
    """这份 raw 的 input 是否已经不含缓存读（三条判据见 normalize 的 docstring）。

    cached > input 这条是实测兜底：.dsh 里出现过 inputTokens=19 / cacheReadTokens=14919、antigravity 里出现过
    input_tokens=2301 / cache_read_tokens=17101 —— 含缓存口径下 cached 不可能大于 input，只能是已经扣过的。
    """
    if str(provider or "").strip().lower() in EXCLUSIVE_SOURCES:
        return True
    if matched.get("cached") in _ANTHROPIC_KEYS or matched.get("input") == "uncached_input_tokens":
        return True  # 字段名本身就在说「不含缓存」
    return cached > tokens_in


def is_estimated_source(source_id: str) -> bool:
    """这条源是否「经常没有 usage、要靠文本估算」（census 的 notes 与 estimated_share 标注用）。"""
    return str(source_id or "").strip().lower() in ESTIMATED_SOURCES


def _nested(raw: dict, paths: tuple[tuple[str, str], ...]) -> int | None:
    """取嵌套字段（prompt_tokens_details.cached_tokens / cache.read …）；都没有返回 None。"""
    for outer, inner in paths:
        node = raw.get(outer)
        if isinstance(node, dict):
            value = _num(node.get(inner))
            if value is not None:
                return value
    return None


def _num(value) -> int | None:
    """宽松取数：bool / None 不算；数字与数字字符串都收；负值归 0。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return max(0, int(value))
    if isinstance(value, str) and value.strip():
        try:
            return max(0, int(float(value.strip())))
        except ValueError:
            return None
    return None
