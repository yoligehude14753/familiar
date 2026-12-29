"""年度报告的唯一年度账单口径（W11）。

四维 token（``input / cached_input / cache_write / output``）相加得到 ``total``；比例、
缓存节省、成本与价格快照都由这里统一定义。``census`` 只调用本模块生成 ``tokens`` /
``cost``；叙事、票据、图表、可访问文本与聊天摘要读取同一份事实，不再各自做加减或猜零点。

关键语义：
  - ``reported``：来源确实给出了这一维（显式 0 也算已上报）；
  - ``available``：这一维在当前汇总里可判定（直接上报或由已报字段推得；缺失 / 估算 /
    旧缓存没有证据都不算 available）；
  - 旧的数字键（``tokens.input`` 等、``tokens.total``）继续保留，代表“已知数值小计”
    服务既有客户端；新消费方必须同时看 ``available`` / ``dimensions`` / ``billing.rows``。
"""
from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from .pricing import PriceBook, model_brand_id, normalize_model, round_money
from .types import Session, Usage, UsageEvidence, human_tokens, pct_auto, pct_counts

BILL_DIMS: tuple[str, ...] = ("input", "cached_input", "cache_write", "output")
BILL_TOTAL = "total"
FORMULA = "input + cached_input + cache_write + output = total"
INCOMPLETE_FORMULA = "known subtotal includes unsplit input; exact total/ratios withheld"
VIEW_SCHEMA = "pam.annual_report.billing.view/1"

STATUS_LABELS: dict[str, dict[str, str]] = {
    "zh": {
        "reported": "已上报",
        "derived": "按四项汇总",
        "partial": "部分未上报",
        "missing": "未上报",
        "estimated": "估算",
        "unverified": "旧缓存·无法判定",
        "empty": "无记录",
        "conflict": "来源不一致",
        "priced": "已计价",
        "unpriced": "待估算",
    },
    "en": {
        "reported": "reported",
        "derived": "derived from components",
        "partial": "partly not reported",
        "missing": "not reported",
        "estimated": "estimated",
        "unverified": "unverified cache - unverified",
        "empty": "no records",
        "conflict": "source total mismatch",
        "priced": "priced",
        "unpriced": "estimated rates",
    },
}

VIEW_LABELS: dict[str, dict[str, str]] = {
    "zh": {
        "input": "新输入",
        "cached_input": "缓存读取",
        "cache_write": "缓存写入",
        "output": "输出",
        "total": "总计",
        "known_total": "已知小计",
        "cost_label": "按参考价折算",
        "cost_subtotal": "已计价小计",
        "savings": "Prompt 缓存替你省下",
        "raw": "无缓存原价约",
        "snapshot": "价格快照 {as_of}",
        "caption_complete": "Token 账单 · 四项合计",
        "caption_incomplete": "年度用量账单",
        "caption_empty": "暂无已上报的 Token 账单",
        "title": "年度账单",
        "aria_prefix": "{year} 年度账单：",
        "aria_prefix_no_year": "年度账单：",
        "aria_empty": "暂无已上报的用量。",
        "aria_ratios": "输入侧占比 {input}；命中缓存 {hit}；输出占比 {output}。",
        "aria_cost": "已计价小计 {usd}；无缓存原价 {raw}；缓存省下 {saved}。",
        "aria_cost_subtotal": "已计价小计 {usd}。",
        "aria_cost_unavailable": "费用未能完整计价。",
    },
    "en": {
        "input": "Fresh input",
        "cached_input": "Cache read",
        "cache_write": "Cache write",
        "output": "Output",
        "total": "Total",
        "known_total": "Recorded usage",
        "cost_label": "Reference rates",
        "cost_subtotal": "Estimated cost",
        "savings": "Prompt cache saved you",
        "raw": "Without cache",
        "snapshot": "Price snapshot {as_of}",
        "caption_complete": "TOKEN BILL · FOUR COMPONENTS",
        "caption_incomplete": "TOKEN BILL",
        "caption_empty": "NO REPORTED TOKEN BILL YET",
        "title": "Annual bill",
        "aria_prefix": "{year} annual bill: ",
        "aria_prefix_no_year": "Annual bill: ",
        "aria_empty": "No reported usage yet.",
        "aria_ratios": "Input side {input}; cache hit {hit}; output {output}.",
        "aria_cost": "Estimated cost {usd}; without cache {raw}; cache savings {saved}.",
        "aria_cost_subtotal": "Estimated cost {usd}.",
        "aria_cost_unavailable": "Cost is incomplete.",
    },
}


def _safe_ratio(value: float, base: float) -> float:
    return float(value) / float(base) if base else 0.0


_RATIO_KEYS: tuple[str, ...] = (
    "input_ratio", "output_ratio", "cache_hit_ratio",
    "new_input_ratio", "read_ratio", "write_ratio",
)


def _ratio_specs(
    dims: list[dict[str, Any]],
    total_cell: dict[str, Any],
    ratios: dict[str, float] | None,
    token_available: bool,
    *,
    structured: bool = False,
) -> dict[str, dict[str, Any]]:
    """把账单比例折成统一展示规格（分子 / 分母 / 规范展示串 / 精度）。

    结构化账单的四项整数齐全且守恒时，六项比例统一由整数分子 / 真分母经 `pct_counts()` 算一次，
    绝不再依赖 tokens 上预舍入的 ratio 字段；分母为 0 / 缺项 ⇒ unavailable 且 display 为空，
    分子 0 + 有效分母 ⇒ `0.00%`。只有没有 dimensions 的旧形状在整数明细不齐时才回退旧比例兼容。
    """
    total_value = total_cell.get("value") if token_available else None
    dim_values: list[int | None] = []
    for dim in dims:
        value = dim.get("value")
        if isinstance(value, int) and not isinstance(value, bool):
            dim_values.append(value)
        else:
            dim_values.append(None)
    all_dims_known = (
        len(dim_values) == len(BILL_DIMS)
        and all(value is not None and value >= 0 for value in dim_values)
    )
    counts_ok = (
        token_available
        and isinstance(total_value, int) and not isinstance(total_value, bool)
        and total_value > 0
        and all_dims_known
        and sum(int(value or 0) for value in dim_values) == total_value
    )
    ratio_map = ratios if token_available and isinstance(ratios, dict) else {}
    pairs: dict[str, tuple[int, int]] = {}
    if counts_ok:
        raw = {dim: int(dim_values[index] or 0) for index, dim in enumerate(BILL_DIMS)}
        input_side = raw["input"] + raw["cached_input"] + raw["cache_write"]
        total_int = int(total_value)
        pairs = {
            "input_ratio": (input_side, total_int),
            "output_ratio": (raw["output"], total_int),
            "cache_hit_ratio": (raw["cached_input"], input_side),
            "new_input_ratio": (raw["input"], total_int),
            "read_ratio": (raw["cached_input"] + raw["cache_write"], total_int),
            "write_ratio": (raw["output"], total_int),
        }
    elif structured or not token_available:
        # 结构化账单四项不齐 / 合计不一致，或账单不可用：比例一律不可用，绝不回退旧 ratio 字段。
        return {key: {"available": False, "display": "", "digits": 0} for key in _RATIO_KEYS}

    specs: dict[str, dict[str, Any]] = {}
    for key in _RATIO_KEYS:
        if key in pairs:
            numerator, denominator = pairs[key]
            display, digits = pct_counts(numerator, denominator)
            ratio_value = (float(numerator) / float(denominator)) if denominator else None
            spec: dict[str, Any] = {
                "available": bool(display),
                "numerator": numerator,
                "denominator": denominator,
                "display": display,
                "digits": digits,
            }
            if ratio_value is not None:
                spec["ratio"] = ratio_value
            specs[key] = spec
            continue
        # 仅旧形状（无 dimensions）整数明细不齐时保留预舍入比例兼容。
        has_denominator = (
            token_available
            and isinstance(total_value, int) and not isinstance(total_value, bool)
            and total_value > 0
        )
        raw_ratio = ratio_map.get(key) if has_denominator else None
        valid_ratio = (
            isinstance(raw_ratio, (int, float)) and not isinstance(raw_ratio, bool)
            and math.isfinite(float(raw_ratio))
        )
        display = pct_auto(raw_ratio) if valid_ratio else ""
        digits = 0
        if display.endswith("%") and "." in display:
            digits = len(display[:-1].split(".", 1)[1])
        spec = {
            "available": bool(display),
            "display": display,
            "digits": digits,
        }
        if valid_ratio:
            spec["ratio"] = float(raw_ratio)
        specs[key] = spec
    return specs


def ratio_specs(tokens: Any) -> dict[str, dict[str, Any]]:
    """只从 tokens 计算展示规格（供叙事事实闸门绑定同一分子 / 分母）。"""
    token_map = tokens if isinstance(tokens, dict) else {}
    structured = isinstance(token_map.get("dimensions"), dict)
    if structured:
        dims, ratios, total_cell, _status, token_available = _structured_tokens_view(token_map)
    else:
        dims, ratios, total_cell, _status, token_available = _unverified_tokens_view(token_map)
    return _ratio_specs(dims, total_cell, ratios, token_available, structured=structured)


def bill_flags(tokens: Any, cost: Any) -> dict[str, bool]:
    """独立返回 Token 与金额可用性；与 ``present()`` 共用同一份完整性判据。"""
    token_map = tokens if isinstance(tokens, dict) else {}
    structured = isinstance(token_map.get("dimensions"), dict)
    if structured:
        *_rest, token_available = _structured_tokens_view(token_map)
    else:
        *_rest, token_available = _unverified_tokens_view(token_map)
    state = _cost_completeness(tokens, cost, token_available=bool(token_available), structured=structured)
    return {"tokens": bool(token_available), "cost": bool(state["available"])}


def _cost_completeness(tokens: Any, cost: Any, *, token_available: bool,
                       structured: bool | None = None) -> dict[str, Any]:
    """账单成本的唯一完整性判据：``bill_flags()`` / ``present()`` / RPC 都读这一份。

    - 缺少价格 / 未计价 / 缺量 / 估算 / 旧缓存不可判定 → ``available=False``（绝不冒充完整 ``$0.00``）；
    - 明确已计价且金额就是 0（含空盘明确零）→ ``available=True``、``$0.00``；
    - 结构化 Token 四项缺失 / 不守恒时，残留的“完整成本”一并降级，但已计价小计仍保留。
    """
    token_map = tokens if isinstance(tokens, dict) else {}
    cost_map = cost if isinstance(cost, dict) else {}
    if structured is None:
        structured = isinstance(token_map.get("dimensions"), dict)
    token_available = bool(token_available)
    cost_structured = bool(cost_map) and (
        structured or any(key in cost_map for key in ("available", "priced", "status", "price_source"))
    )
    if not cost_map:
        return {"available": False, "priced": False, "status": "missing",
                "has_priced_usage": False, "known_cost_available": False,
                "structured": structured, "cost_structured": False}

    def _number(value: Any) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
            return None
        try:
            out = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return out if math.isfinite(out) else None

    usd_number = _number(cost_map.get("usd")) or 0.0
    savings_number = _number(cost_map.get("cache_savings_usd")) or 0.0
    raw_by_model = cost_map.get("by_model") if isinstance(cost_map.get("by_model"), list) else []
    explicit_priced = cost_map.get("has_priced_usage")
    if isinstance(explicit_priced, bool):
        has_priced_usage = explicit_priced
    else:
        # 旧账单里只有模型名和零金额的行不能证明有计价用量。
        has_priced_usage = usd_number > 0 or savings_number > 0 or (_number(cost_map.get("priced_tokens")) or 0) > 0 or any(
            isinstance(row, dict) and row.get("priced") is not False and row.get("pricing_status") != "unpriced"
            and not row.get("estimated") and (row.get("priced") is True or (_number(row.get("usd")) or 0) > 0
                                              or row.get("below_cent") is True)
            for row in raw_by_model)

    raw_status = str(cost_map.get("status") or "").strip()
    raw_available = bool(cost_map.get("available", True))
    raw_priced = bool(cost_map.get("priced", raw_available))
    unpriced_tokens = int(cost_map.get("unpriced_tokens") or 0)
    complete_statuses = {"priced", "reported", "derived", "complete"}
    incomplete_statuses = {"unpriced", "missing", "partial", "estimated", "unverified", "conflict"}
    if raw_status:
        status = raw_status
    elif raw_available:
        status = "priced" if raw_priced else "unpriced"
    else:
        status = "missing"
    malformed = bool(structured and not token_available)
    if malformed and status in complete_statuses:
        status = "partial"
    if cost_structured:
        if status == "empty":
            available = bool(raw_available and raw_priced and unpriced_tokens == 0 and not malformed)
        else:
            available = bool(
                raw_available and raw_priced and not malformed
                and status not in incomplete_statuses and unpriced_tokens == 0
            )
    else:
        # 旧形状没有 available/priced/status 字段时按历史口径视为可用；显式不可用 / 缺价一律降级。
        available = bool(raw_available and not malformed)
        if raw_status in incomplete_statuses or unpriced_tokens > 0:
            available = False
        if "priced" in cost_map and cost_map.get("priced") is False:
            available = False
    # 旧账单可能没有总状态，明确未计价的用量行仍能否定“完整计价”。
    if any(isinstance(row, dict) and (row.get("priced") is False or row.get("pricing_status") == "unpriced")
           and (_number(row.get("tokens")) or 0) > 0 for row in raw_by_model):
        available = False
        status = "unpriced"
    elif not available:
        if unpriced_tokens > 0 and (cost_structured or "priced" in cost_map or raw_status):
            status = "unpriced"
        elif raw_status in complete_statuses:
            status = "partial"
        elif not raw_status and not raw_available:
            status = "missing"
    priced = bool(available and raw_priced)
    known_cost_available = bool(has_priced_usage)
    if status == "empty" and not has_priced_usage:
        known_cost_available = False
    if status in ("unpriced", "missing") and not has_priced_usage:
        known_cost_available = False
    return {
        "available": available,
        "priced": priced,
        "status": status,
        "has_priced_usage": has_priced_usage,
        "known_cost_available": known_cost_available,
        "structured": structured,
        "cost_structured": cost_structured,
    }


def _format_int(value: int | None) -> str:
    return "—" if value is None else f"{int(value):,}"


def _decimal_amount(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value or 0))


def _exact_part(obj: Any, exact_attr: str, fallback_attr: str) -> Decimal:
    """取未舍入的精确金额；支持外部对象只带 float 字段的形状。"""
    exact = getattr(obj, exact_attr, None)
    if isinstance(exact, Decimal):
        return exact
    fallback = getattr(obj, fallback_attr, None)
    if isinstance(fallback, Decimal):
        return fallback
    return _decimal_amount(fallback)


def _format_money(value: float | int | Decimal | None) -> str:
    """Core 的金额展示：与 chat / receipt 用同一舍入。>=1000 取整到元，否则两位小数。"""
    if value is None:
        return "—"
    amount = _decimal_amount(value)
    if not amount.is_finite():
        amount = Decimal(0)
    sign = "-" if amount < 0 else ""
    abs_value = abs(amount)
    if abs_value >= 1000:
        rounded = round_money(abs_value, 0)
        return f"${sign}{rounded:,.0f}"
    rounded = round_money(abs_value, 2)
    return f"${sign}{rounded:,.2f}"


def _format_money_unverified(value: float | int | None) -> str:
    """旧形状 census 沿用既有 ``human_usd`` 展示（大额取整、小额两位），避免升级时旧夹具口径漂移。"""
    if value is None:
        return "—"
    amount = float(value)
    return f"${amount:,.2f}" if abs(amount) < 1 else f"${amount:,.0f}"


def _lang(lang: str | None) -> str:
    return "en" if str(lang or "").strip().lower().startswith("en") else "zh"


def _records_of(session: Session) -> list[tuple[Usage, UsageEvidence | None]]:
    """一场会话 → 用量证据记录。显式 0 保留证据；缺失 usage 不补成 0。"""
    if session.estimated:
        return [(session.usage or Usage(), UsageEvidence(parser="estimated", estimated=True))]
    out: list[tuple[Usage, UsageEvidence | None]] = []
    for item in session.slices:
        evidence = item.usage.evidence
        if evidence is None:
            # 测试 / 外部直接构造的当前结构 Session：四维数字是显式给出的。
            evidence = UsageEvidence(parser="session", reported=BILL_DIMS)
        out.append((item.usage, evidence))
    for evidence in session.zero_usage_evidence:
        out.append((Usage(), evidence))
    missing = max(0, int(session.usage_missing or 0))
    if missing:
        out.extend((Usage(), None) for _ in range(missing))
    if not session.slices and not session.zero_usage_evidence and not missing:
        usage = session.usage or Usage()
        if usage.total or usage.reasoning:
            evidence = usage.evidence or UsageEvidence(parser="session", reported=BILL_DIMS)
            out.append((usage, evidence))
        elif usage.evidence is not None and not usage.evidence.unverified:
            out.append((usage, usage.evidence))
    if not out:
        # 没有逐轮记录、没有显式零证据、也没有估算的非估算会话（例如只有用户说了一句、没有 assistant 回包）：
        # 仍是一条未计量证据，不能让同组里其它完整会话把总额伪装成“已上报的完整账单”。
        out.append((Usage(), None))
    return out


def build_tokens(sessions: Sequence[Session]) -> dict[str, Any]:
    """会话列表 → ``census.tokens``（四维 / total / 保留比例 / reported-available 语义）。"""
    records: list[tuple[Usage, UsageEvidence | None]] = []
    estimated_sessions = unverified_sessions = missing_sessions = 0
    for session in sessions:
        recs = _records_of(session)
        records.extend(recs)
        if session.estimated:
            estimated_sessions += 1
        if any(ev is not None and ev.unverified for _u, ev in recs):
            unverified_sessions += 1
        if any(ev is None for _u, ev in recs) or any(
                ev is not None and not ev.unverified and not ev.estimated and not ev.reported and not ev.derived
                for _u, ev in recs):
            missing_sessions += 1

    total_records = len(records)
    known_sum = {dim: 0 for dim in BILL_DIMS}
    counts = {
        dim: {"reported": 0, "derived": 0, "missing": 0, "estimated": 0, "unverified": 0}
        for dim in BILL_DIMS
    }
    for usage, evidence in records:
        for dim in BILL_DIMS:
            value = max(0, int(getattr(usage, dim, 0) or 0))
            if evidence is None:
                counts[dim]["missing"] += 1
                continue
            if evidence.estimated:
                counts[dim]["estimated"] += 1
                continue
            if evidence.unverified:
                counts[dim]["unverified"] += 1
                continue
            conflicts = set(evidence.conflicts)
            reported = set(evidence.reported)
            derived = set(evidence.derived)
            if dim in conflicts:
                counts[dim]["missing"] += 1
            elif dim in derived:
                counts[dim]["derived"] += 1
                known_sum[dim] += value
            elif dim in reported:
                counts[dim]["reported"] += 1
                known_sum[dim] += value
            else:
                counts[dim]["missing"] += 1

    dimensions: dict[str, dict[str, Any]] = {}
    dim_statuses: list[str] = []
    for dim in BILL_DIMS:
        c = counts[dim]
        if total_records == 0:
            available, reported, derived, value = True, False, False, 0
            status = "empty"
        else:
            available = (c["reported"] + c["derived"] == total_records)
            reported = available and c["reported"] == total_records and c["derived"] == 0
            derived = available and c["derived"] > 0
            value = known_sum[dim] if available else None
            if available:
                status = "reported" if reported else "derived"
            elif c["unverified"] == total_records:
                status = "unverified"
            elif c["estimated"] == total_records:
                status = "estimated"
            elif c["missing"] == total_records:
                status = "missing"
            else:
                status = "partial"
        dim_statuses.append(status)
        dimensions[dim] = {
            "value": int(value) if value is not None else None,
            "known_sum": int(known_sum[dim]),
            "reported": bool(reported),
            "available": bool(available),
            "derived": bool(derived),
            "status": status,
            "records": int(total_records),
            "reported_records": int(c["reported"]),
            "derived_records": int(c["derived"]),
            "missing_records": int(c["missing"]),
            "estimated_records": int(c["estimated"]),
            "unverified_records": int(c["unverified"]),
        }

    unsplit = sum(usage.unsplit_input() for usage, evidence in records if evidence and not evidence.estimated)
    total_available = all(dimensions[dim]["available"] for dim in BILL_DIMS) and unsplit == 0
    total_value = sum(int(dimensions[dim]["value"] or 0) for dim in BILL_DIMS) if total_available else None
    total_known = sum(int(dimensions[dim]["known_sum"]) for dim in BILL_DIMS) + unsplit
    if total_records == 0:
        total_status = "empty"
    elif total_available:
        total_status = "derived"
    elif all(status == "unverified" for status in dim_statuses):
        total_status = "unverified"
    elif all(status == "estimated" for status in dim_statuses):
        total_status = "estimated"
    elif all(status == "missing" for status in dim_statuses):
        total_status = "missing"
    else:
        total_status = "partial"
    dimensions[BILL_TOTAL] = {
        "value": int(total_value) if total_value is not None else None,
        "known_sum": int(total_known),
        "reported": False,
        "available": bool(total_available),
        "derived": bool(total_available),
        "status": total_status,
        "records": int(total_records),
        "reported_records": 0,
        "derived_records": int(total_records if total_available else 0),
        "missing_records": int(sum(counts[dim]["missing"] for dim in BILL_DIMS)),
        "estimated_records": int(sum(counts[dim]["estimated"] for dim in BILL_DIMS)),
        "unverified_records": int(sum(counts[dim]["unverified"] for dim in BILL_DIMS)),
    }

    all_reported = total_records > 0 and all(dimensions[dim]["status"] == "reported" for dim in BILL_DIMS)
    if total_records == 0:
        status = "empty"
        reported = False
    elif total_available:
        status = "reported" if all_reported else "derived"
        reported = all_reported
    elif all(state == "unverified" for state in dim_statuses):
        status, reported = "unverified", False
    elif all(state == "estimated" for state in dim_statuses):
        status, reported = "estimated", False
    elif all(state == "missing" for state in dim_statuses):
        status, reported = "missing", False
    else:
        status, reported = "partial", False

    raw_sum = known_sum
    total_tokens = total_known
    input_side = raw_sum["input"] + raw_sum["cached_input"] + raw_sum["cache_write"]
    ratios: dict[str, float | None]
    if total_available:
        ratios = {
            "input_ratio": round(_safe_ratio(input_side, total_tokens), 4),
            "output_ratio": round(_safe_ratio(raw_sum["output"], total_tokens), 4),
            "cache_hit_ratio": (round(_safe_ratio(raw_sum["cached_input"], input_side), 4)
                                if input_side else (0.0 if total_records == 0 else None)),
            "new_input_ratio": round(_safe_ratio(raw_sum["input"], total_tokens), 4),
            "read_ratio": round(_safe_ratio(raw_sum["cached_input"] + raw_sum["cache_write"], total_tokens), 4),
            "write_ratio": round(_safe_ratio(raw_sum["output"], total_tokens), 4),
        }
    else:
        ratios = {key: None for key in ("input_ratio", "output_ratio", "cache_hit_ratio",
                                         "new_input_ratio", "read_ratio", "write_ratio")}

    block: dict[str, Any] = {
        "input": int(raw_sum["input"]),
        "cached_input": int(raw_sum["cached_input"]),
        "cache_write": int(raw_sum["cache_write"]),
        "output": int(raw_sum["output"]),
        "total": int(total_tokens),
        "measured_tokens": total_known,
        "unsplit_input": unsplit,
        "measured_cached_input": known_sum["cached_input"],
        "cached_input_share": round(known_sum["cached_input"] / total_known, 6) if total_known else None,
        "estimated_tokens": sum(session.usage.total for session in sessions if session.estimated),
        **ratios,
        "available": bool(total_available),
        "reported": bool(reported),
        "status": status,
        "formula": FORMULA if total_available else INCOMPLETE_FORMULA,
        "dimensions": dimensions,
        "records": int(total_records),
        "sessions": int(len(sessions)),
        "estimated_sessions": int(estimated_sessions),
        "missing_sessions": int(missing_sessions),
        "unverified_sessions": int(unverified_sessions),
    }
    return block


def build_cost(sessions: Sequence[Session], book: PriceBook, *, tokens: dict[str, Any] | None = None,
               prices: Sequence[Any] | None = None, coverage_complete: bool = True) -> dict[str, Any]:
    """会话 + 价目快照 → ``census.cost``（有价小计 / 未计价模型 / 价格来源 / 正确舍入）。"""
    token_facts = tokens if isinstance(tokens, dict) else build_tokens(sessions)
    session_prices = list(prices) if prices is not None else [book.price_session(session) for session in sessions]

    usd_exact = Decimal(0)
    savings_exact = Decimal(0)
    long_context_sessions = 0
    unpriced_tokens = 0
    proxy_tokens = 0
    unpriced_models: set[str] = set()
    model_rows: dict[str, dict[str, Any]] = {}
    usage_tokens: Counter[str] = Counter()
    usage_sessions: Counter[str] = Counter()
    tiers: Counter[str] = Counter()

    for session, priced in zip(sessions, session_prices):
        # census.models 用这些场次打破同量并列，包括没有实测用量的场次。
        if priced.by_slice:
            usage_sessions.update({piece.model for piece in priced.by_slice})
        else:
            usage_sessions[normalize_model(session.model or "") or "unknown"] += 1
        if session.estimated:
            continue
        session_usd = _exact_part(priced, "usd_exact", "usd")
        usd_exact += session_usd
        session_savings = _exact_part(priced, "cache_savings_usd_exact", "cache_savings_usd")
        savings_exact += session_savings
        if priced.long_context_slices:
            long_context_sessions += 1
        tier = str(session.service_tier or "").strip().lower()
        if tier:
            tiers[tier] += 1
        seen_models: set[str] = set()
        if priced.by_slice:
            for piece in priced.by_slice:
                usage_tokens[piece.model] += int(piece.tokens)
                if piece.unpriced_tokens:
                    unpriced_tokens += piece.unpriced_tokens
                    unpriced_models.add(piece.model)
                    if book.is_proxied(piece.model):
                        proxy_tokens += piece.unpriced_tokens
                    if piece.unpriced_tokens == piece.tokens:
                        continue
                row = model_rows.setdefault(
                    piece.model, {"usd": Decimal(0), "savings": Decimal(0), "sessions": 0, "tokens": 0})
                row["usd"] += _exact_part(piece, "usd_exact", "usd")
                row["savings"] += _exact_part(piece, "cache_savings_usd_exact", "cache_savings_usd")
                row["tokens"] += int(piece.tokens) - piece.unpriced_tokens
                if piece.model not in seen_models:
                    seen_models.add(piece.model)
                    row["sessions"] += 1
        else:
            session_usage = session.measured_usage()
            # 没有实际计量（缺 usage / 仅零证据）的场次不能凭已知价模型名造出一行 $0.00。
            if session_usage.total or session_usage.reasoning:
                canonical = normalize_model(session.model or "") or "unknown"
                usage_tokens[canonical] += int(session_usage.total)
                row = model_rows.setdefault(
                    canonical, {"usd": Decimal(0), "savings": Decimal(0), "sessions": 0, "tokens": 0})
                row["usd"] += session_usd
                row["savings"] += session_savings
                row["tokens"] += int(session_usage.total)
                row["sessions"] += 1
                if not book.is_priced(canonical):
                    unpriced_tokens += int(session_usage.total)
                    if session_usage.total:
                        unpriced_models.add(canonical)

    usd_rounded = round_money(usd_exact)
    savings_rounded = round_money(savings_exact)
    raw_rounded = round_money(usd_exact + savings_exact)

    priced_rows: list[tuple[str, dict[str, Any]]] = [
        (canonical, row) for canonical, row in sorted(model_rows.items(), key=lambda kv: (-kv[1]["usd"], kv[0]))
        if book.is_priced(canonical)
        and (row["tokens"] > 0 or row["usd"] > 0 or row["savings"] > 0)
    ]
    priced_tokens = sum(int(row["tokens"]) for _, row in priced_rows)
    # 票据按全部用量排名（含未计价模型），同量时沿用 census.models 的场次和名称顺序。
    # 在截取费用榜之前用 Decimal 合计第四名起的费用，只对合计舍入一次。
    hidden = {"unknown", "<synthetic>", "synthetic", "未标注模型"}
    visible = (m for m, count in usage_tokens.items() if count > 0 and m.strip().lower() not in hidden
               and book.display_name(m).strip().lower() not in hidden)
    usage_top = sorted(visible, key=lambda m: (-usage_tokens[m], -usage_sessions[m], m))[:3]
    tail = [row["usd"] for name, row in priced_rows if name not in usage_top]
    tail_exact = sum(tail, Decimal(0))
    tail_usd = round_money(tail_exact)
    bases = {book.price_basis(name) for name, _ in priced_rows}
    basis = next(iter(bases)) if len(bases) == 1 else "mixed" if bases else "unpriced"
    by_model: list[dict[str, Any]] = []
    token_top = [item for item in priced_rows if item[0] in usage_top]
    selected: list[tuple[str, dict[str, Any]]] = []
    for item in (*priced_rows[:5], *token_top):
        if item[0] not in {name for name, _ in selected}:
            selected.append(item)
    for canonical, row in selected:
        rounded_row_usd = round_money(row["usd"])
        below_cent = row["usd"] > 0 and rounded_row_usd == 0
        by_model.append({
            "model": canonical,
            "name": book.display_name(canonical),
            "usd": rounded_row_usd,
            "priced": True,
            "below_cent": below_cent,
            "usd_display": "<$0.01" if below_cent else _format_money(rounded_row_usd),
            "tokens": int(row["tokens"]),
            "sessions": int(row["sessions"]),
            "brand_id": model_brand_id(canonical),
            "share": round(_safe_ratio(row["usd"], usd_exact), 4) if usd_exact else 0.0,
            "proxied": book.proxied_from(canonical),
            "price_basis": book.price_basis(canonical),
        })

    token_status = str(token_facts.get("status") or "missing")
    if not sessions:
        cost_status = "empty"
        cost_available = True
        cost_priced = True
    elif token_status == "empty":
        cost_status = "missing"
        cost_available = False
        cost_priced = False
    elif unpriced_tokens > 0:
        cost_status = "unpriced"
        cost_available = False
        cost_priced = False
    elif token_status == "unverified":
        cost_status = "unverified"
        cost_available = False
        cost_priced = False
    elif token_status == "estimated":
        cost_status = "estimated"
        cost_available = False
        cost_priced = False
    elif not token_facts.get("available", False):
        cost_status = "partial"
        cost_available = False
        cost_priced = False
    else:
        cost_status = "priced"
        cost_available = True
        cost_priced = True
    if not coverage_complete:
        # 聚合 / 设备覆盖不完整：未知部分不是 0，费用不能宣告为完整账单；已知小计字段原样保留。
        cost_available = False
        cost_priced = False
        if cost_status in {"priced", "reported", "derived", "complete", "empty"}:
            cost_status = "partial"

    return {
        "usd": usd_rounded,
        "cache_savings_usd": savings_rounded,
        "raw_cost_usd": raw_rounded,
        "currency": str(getattr(book, "currency", "") or "USD"),
        "by_model": by_model,
        "long_context_sessions": int(long_context_sessions),
        "service_tiers": {tier: int(count) for tier, count in sorted(tiers.items(), key=lambda kv: (-kv[1], kv[0]))},
        "available": bool(cost_available),
        "priced": bool(cost_priced),
        "status": cost_status,
        "price_source": book.snapshot(),
        "price_basis": basis,
        "proxy_tokens": proxy_tokens,
        "priced_tokens": priced_tokens,
        "priced_share": round(priced_tokens / (priced_tokens + unpriced_tokens), 6) if priced_tokens + unpriced_tokens else None,
        "priced_subtotal": usd_rounded if priced_tokens else None,
        "has_priced_usage": bool(priced_rows),
        "below_cent": usd_exact > 0 and usd_rounded == 0,
        "usage_tail": {"top": usage_top, "usd": tail_usd if tail else None, "below_cent": tail_exact > 0 and tail_usd == 0},
        "unpriced_tokens": int(unpriced_tokens),
        "unpriced_models": sorted(unpriced_models),
        "rounding": "half_up_2dp",
    }


def build_billing(sessions: Sequence[Session], book: PriceBook | None = None, *,
                  prices: Sequence[Any] | None = None,
                  coverage_complete: bool = True) -> tuple[dict[str, Any], dict[str, Any]]:
    """唯一账单入口：返回 ``(tokens_block, cost_block)``；census 直接使用这两个结构化事实。"""
    price_book = book or PriceBook.load()
    tokens = build_tokens(sessions)
    if not coverage_complete and tokens.get("available") is not False:
        # 远端覆盖不完整时未知部分是缺失证据而不是 0：Token 合计与比例同样不能宣告完整，保留已知小计。
        tokens = build_tokens([*sessions, Session(
            source="unknown",
            agent="unknown",
            session_id="__ingest_coverage_incomplete__",
            path="",
            started_at=0.0,
            ended_at=0.0,
            usage_missing=1,
        )])
    cost = build_cost(sessions, price_book, tokens=tokens, prices=prices,
                      coverage_complete=coverage_complete)
    return tokens, cost


# ---------------------------------------------------------------- 展示视图（叙事 / 票据 / 无障碍 / 聊天共用）


def _unverified_tokens_view(tokens: Any) -> tuple[list[dict[str, Any]], dict[str, Any] | None, dict[str, Any], str, bool]:
    """旧形状 census（没有 dimensions 元数据）保留读取：只复述已有数字 / 键，不重算新口径。"""
    raw = tokens if isinstance(tokens, dict) else {}

    def num(key: str) -> Any:
        value = raw.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value
        return None

    have_dims = all(num(dim) is not None for dim in BILL_DIMS)
    explicit_available = raw.get("available") if isinstance(raw.get("available"), bool) else None
    dims_allowed = explicit_available is not False
    dims: list[dict[str, Any]] = []
    for dim in BILL_DIMS:
        value = int(num(dim)) if num(dim) is not None else None
        if have_dims or value is not None:
            dims.append({"value": value, "known_sum": int(value or 0), "reported": True,
                         "available": bool(dims_allowed), "derived": False,
                         "status": "reported" if dims_allowed else str(raw.get("status") or "partial"),
                         "records": 1,
                         "has_known": True})
        else:
            dims.append({"value": None, "known_sum": 0, "reported": False,
                         "available": False, "derived": False, "status": "missing", "records": 1,
                         "has_known": False})
    total_num = num("total")
    if total_num is None and have_dims:
        total_num = sum(int(num(dim) or 0) for dim in BILL_DIMS)
    total_available = (explicit_available is not False and total_num is not None
                       and (have_dims or raw.get("total") is not None))
    total_value = int(total_num) if total_available else None
    total_known = sum(int(d.get("known_sum") or 0) for d in dims)
    explicit_status = str(raw.get("status") or "").strip()
    total_cell = {"value": total_value, "known_sum": total_known, "reported": False,
                  "available": bool(total_available), "derived": bool(total_available),
                  "status": ("derived" if total_available else
                             (explicit_status if explicit_available is False and explicit_status
                              and explicit_status != "reported" else "missing")),
                  "records": 1,
                  "has_known": any(bool(dim.get("has_known")) for dim in dims)}
    ratios: dict[str, float] | None = None
    if total_available:
        input_ratio = raw.get("input_ratio", raw.get("read_ratio", 0.0))
        output_ratio = raw.get("output_ratio", raw.get("write_ratio", 0.0))
        ratios = {
            "input_ratio": float(input_ratio or 0.0),
            "output_ratio": float(output_ratio or 0.0),
            "cache_hit_ratio": float(raw.get("cache_hit_ratio") or 0.0),
            "new_input_ratio": float(raw.get("new_input_ratio") or 0.0),
            "read_ratio": float(raw.get("read_ratio", input_ratio) or 0.0),
            "write_ratio": float(raw.get("write_ratio", output_ratio) or 0.0),
        }
    status = ("empty" if total_available and not raw else
              ("reported" if total_available else
               (explicit_status if explicit_available is False and explicit_status
                and explicit_status != "reported" else "missing")))
    return dims, ratios, total_cell, str(status), bool(total_available)


def _structured_tokens_view(tokens: dict[str, Any]) -> tuple[
        list[dict[str, Any]], dict[str, float] | None, dict[str, Any], str, bool]:
    dims_map = tokens.get("dimensions") if isinstance(tokens.get("dimensions"), dict) else {}
    dims: list[dict[str, Any]] = []
    for dim in BILL_DIMS:
        cell = dims_map.get(dim) if isinstance(dims_map.get(dim), dict) else {}
        reported_records = int(cell.get("reported_records") or 0)
        derived_records = int(cell.get("derived_records") or 0)
        dims.append({
            "value": cell.get("value") if isinstance(cell.get("value"), int) else None,
            "known_sum": int(cell.get("known_sum") or 0),
            "reported": bool(cell.get("reported")),
            "available": bool(cell.get("available")),
            "derived": bool(cell.get("derived")),
            "status": str(cell.get("status") or "missing"),
            "records": int(cell.get("records") or 0),
            "has_known": bool(reported_records or derived_records),
        })
    total_cell_raw = dims_map.get(BILL_TOTAL) if isinstance(dims_map.get(BILL_TOTAL), dict) else {}
    all_dims_available = all(
        dim.get("available") is True
        and isinstance(dim.get("value"), int) and not isinstance(dim.get("value"), bool)
        for dim in dims
    )
    total_raw_value = total_cell_raw.get("value")
    dims_sum = sum(int(dim["value"]) for dim in dims) if all_dims_available else None
    total_available = (
        int(tokens.get("unsplit_input") or 0) == 0
        and
        bool(total_cell_raw.get("available"))
        and all_dims_available
        and isinstance(total_raw_value, int) and not isinstance(total_raw_value, bool)
        and dims_sum == total_raw_value
    )
    raw_total_status = str(total_cell_raw.get("status") or "")
    if total_available:
        total_status = raw_total_status or "derived"
    else:
        total_status = (raw_total_status if raw_total_status in
                        {"partial", "estimated", "unverified", "missing", "empty"}
                        else "partial")
    total_cell = {
        "value": total_cell_raw.get("value") if isinstance(total_cell_raw.get("value"), int) else None,
        "known_sum": sum(int(dim.get("known_sum") or 0) for dim in dims) + int(tokens.get("unsplit_input") or 0),
        "reported": False,
        "available": total_available,
        "derived": bool(total_available and total_cell_raw.get("derived", total_available)),
        "status": total_status,
        "records": int(total_cell_raw.get("records") or 0),
        "has_known": bool(tokens.get("unsplit_input")) or any(bool(dim.get("has_known")) for dim in dims),
    }
    ratios: dict[str, float] | None = None
    if total_available:
        keys = ("input_ratio", "output_ratio", "cache_hit_ratio", "new_input_ratio", "read_ratio", "write_ratio")
        ratios = {key: float(tokens.get(key) or 0.0) for key in keys}
    raw_status = str(tokens.get("status") or "missing")
    status = (raw_status if total_available or raw_status in
              {"partial", "estimated", "unverified", "missing", "empty"} else "partial")
    return dims, ratios, total_cell, status, total_available


_PUBLIC_PRICE_SOURCE_KEYS = ("currency", "as_of")


def public_price_source(raw: Any) -> dict[str, Any]:
    """把任意历史形态的 price_source 投影成可公开的元数据白名单。

    旧缓存可能带内部来源、文件路径或表统计；只保留公开字段里的字符串标量，不复制未知键。
    """
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, Any] = {}
    for key in _PUBLIC_PRICE_SOURCE_KEYS:
        value = raw.get(key)
        if isinstance(value, str):
            out[key] = value
    return out


def scrub_price_sources(value: Any) -> Any:
    """递归复制视图，并把所有映射里的 price_source 统一投影为公开白名单。"""
    if isinstance(value, Mapping):
        return {
            key: public_price_source(item) if key == "price_source" else scrub_price_sources(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [scrub_price_sources(item) for item in value]
    return value


def present(tokens: Any, cost: Any, lang: str = "zh", year: int | None = None) -> dict[str, Any]:
    """``tokens`` / ``cost`` 事实 → 叙事、票据、无障碍、聊天共用的确定性展示视图。"""
    language = _lang(lang)
    labels = VIEW_LABELS[language]
    status_labels = STATUS_LABELS[language]
    token_map = tokens if isinstance(tokens, dict) else {}
    cost_map = cost if isinstance(cost, dict) else {}
    structured = isinstance(token_map.get("dimensions"), dict)
    money = _format_money if structured else _format_money_unverified
    if structured:
        dims, ratios, total_cell, status, token_available = _structured_tokens_view(token_map)
    else:
        dims, ratios, total_cell, status, token_available = _unverified_tokens_view(token_map)
    specs = _ratio_specs(dims, total_cell, ratios, token_available, structured=structured)
    ratio_display = {key: specs[key]["display"] for key in _RATIO_KEYS}
    ratios_view: dict[str, float | None] | None = None
    if token_available:
        ratios_view = {}
        for key in _RATIO_KEYS:
            spec = specs[key]
            value = spec.get("ratio")
            ratios_view[key] = (round(float(value), 4)
                                if spec.get("available") and isinstance(value, (int, float))
                                and not isinstance(value, bool) else None)

    rows: list[dict[str, Any]] = []
    for idx, dim in enumerate(BILL_DIMS):
        cell = dims[idx]
        state = str(cell["status"])
        value = cell["value"] if cell["available"] else None
        rows.append({
            "id": dim,
            "label": labels[dim],
            "value": int(value) if value is not None else None,
            "known_sum": int(cell["known_sum"]),
            "display": _format_int(value) if value is not None else "—",
            "compact": human_tokens(value) if value is not None else "—",
            "reported": bool(cell["reported"]),
            "available": bool(cell["available"]),
            "derived": bool(cell["derived"]),
            "status": state,
            "status_text": status_labels.get(state, state),
        })
    total_value = total_cell["value"] if total_cell["available"] else None
    has_known_total = bool(total_cell.get("has_known"))
    shown_total = total_value if total_value is not None else (total_cell["known_sum"] if has_known_total else None)
    total_state = str(total_cell["status"])
    total_row = {
        "id": BILL_TOTAL,
        "label": labels["total"] if total_cell["available"] else labels["known_total"],
        "value": int(total_value) if total_value is not None else None,
        "known_sum": int(total_cell["known_sum"]),
        "display": _format_int(shown_total),
        "compact": human_tokens(shown_total) if shown_total is not None else "—",
        "reported": False,
        "available": bool(total_cell["available"]),
        "derived": bool(total_cell["derived"]),
        "status": total_state,
        "status_text": status_labels.get(total_state, total_state),
    }
    rows.append(total_row)

    # ---- cost view -------------------------------------------------------
    def _amount_number(value: Any) -> Decimal | None:
        if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
            return None
        amount = _decimal_amount(value)
        return amount if amount.is_finite() else None

    cost_state = _cost_completeness(token_map, cost_map, token_available=bool(token_available),
                                    structured=structured)
    cost_structured = bool(cost_state["cost_structured"])
    if cost_structured:
        money = _format_money
    cost_available = bool(cost_state["available"])
    cost_priced = bool(cost_state["priced"])
    cost_status = str(cost_state["status"])
    usd_number = _amount_number(cost_map.get("usd"))
    savings_number = _amount_number(cost_map.get("cache_savings_usd"))
    raw_number = _amount_number(cost_map.get("raw_cost_usd"))
    if cost_structured:
        usd_value = round_money(usd_number if usd_number is not None else Decimal(0))
        savings_value = round_money(savings_number if savings_number is not None else Decimal(0))
        raw_value = round_money(raw_number if raw_number is not None else Decimal(0))
    else:
        usd_value = float(usd_number or 0.0)
        savings_value = float(savings_number or 0.0)
        raw_value = float(raw_number or 0.0)
    raw_by_model = cost_map.get("by_model") if isinstance(cost_map.get("by_model"), list) else []
    by_model_view: list[dict[str, Any]] = []
    for item in raw_by_model:
        if not isinstance(item, dict):
            continue
        row = scrub_price_sources(item)
        row_usd = _amount_number(row.get("usd"))
        if row.get("priced") is False or row.get("pricing_status") == "unpriced" or row.get("estimated"):
            row.update(usd=None, below_cent=False, usd_display="未计价" if language == "zh" else "Unpriced")
        elif row_usd is not None:
            row_value = round_money(row_usd) if cost_structured else float(row_usd)
            row["usd"] = row_value
            row["below_cent"] = round_money(row_usd) == 0 and (row_usd > 0 or row.get("below_cent") is True)
            row["usd_display"] = "<$0.01" if row["below_cent"] else money(row_value)
        else:
            row["usd_display"] = "未计价" if language == "zh" else "Unpriced"
        by_model_view.append(row)
    has_priced_usage = bool(cost_state["has_priced_usage"])
    below_cent = has_priced_usage and round_money(usd_value) == 0 and (
        cost_map.get("below_cent") is True or (usd_number is not None and usd_number > 0))
    usd_display = "<$0.01" if below_cent else money(usd_value)
    known_cost_available = bool(cost_state["known_cost_available"])
    complete_cost_available = bool(cost_available and has_priced_usage)
    # 只要账单里有任何已计价 / 同家族折算金额（by_model / has_priced_usage / 正的小计），
    # 主账单就展示真实折算总额，绝不再用 "—" 占位；覆盖部分未拆分 / 存在未计价模型的大库。
    has_known_figure = bool(has_priced_usage or known_cost_available)
    display_available = bool(cost_available or has_known_figure)
    if has_known_figure and cost_status in ("missing", "empty"):
        cost_status = "priced" if cost_priced else "partial"
    details_available = bool(complete_cost_available or has_known_figure)
    known_figure_available = bool(known_cost_available or has_known_figure)
    raw_price_source = cost_map.get("price_source")
    price_source = public_price_source(raw_price_source)
    has_price_source = isinstance(raw_price_source, Mapping) and bool(raw_price_source)
    if not has_price_source and "raw_cost_usd" not in cost_map and isinstance(cost_map.get("usd"), (int, float)):
        # 旧形状 census 只存了 usd / savings：只读展示里补原价，不写回 census。
        raw_value = round_money(usd_value + savings_value)
    as_of = str(price_source.get("as_of") or "")
    price_snapshot = labels["snapshot"].format(as_of=as_of) if as_of else ""
    unpriced_tokens = int(cost_map.get("unpriced_tokens") or 0)
    # 面向用户的账单不再拼接防御性免责长文：没有分项 / 未计价等状态已由结构化字段表达，
    # 页面上只呈现真实数字，不用一长串说明盖住账单。
    cost_note = ""
    note_text = ""

    caption = (labels["caption_empty"] if status == "empty"
               else labels["caption_complete"] if token_available
               else labels["caption_incomplete"])

    # ---- accessible text -------------------------------------------------
    prefix = (labels["aria_prefix"].format(year=int(year)) if year is not None
              else labels["aria_prefix_no_year"])
    if status == "empty" and int(total_cell.get("records") or 0) == 0:
        accessible = prefix + labels["aria_empty"]
    else:
        bits = [f"{row['label']} {row['compact']} Token" if row["compact"] != "—"
                else f"{row['label']} {row['status_text']}" for row in rows]
        accessible = prefix + "；".join(bits) if language == "zh" else prefix + "; ".join(bits)
        if language == "zh":
            accessible += "。"
        else:
            accessible += ". "
        if token_available and (total_value or 0) > 0 and ratio_display.get("input_ratio"):
            r_text = labels["aria_ratios"].format(
                input=ratio_display.get("input_ratio", ""),
                hit=ratio_display.get("cache_hit_ratio", ""),
                output=ratio_display.get("output_ratio", ""),
            )
            accessible += r_text + (" " if language == "en" else "")
        if cost_map:
            if complete_cost_available:
                accessible += labels["aria_cost"].format(
                    usd=usd_display, raw=money(raw_value),
                    saved=money(savings_value))
            elif has_priced_usage:
                accessible += labels["aria_cost_subtotal"].format(
                    usd=usd_display)
            elif unpriced_tokens > 0:
                pass  # 只有未计价模型：只读未计价说明，不给 $0.00 的“已计价”小计。
            elif cost_available:
                pass  # 完整空盘 / 明确零证据：没有已计价用量，不编 $0.00 的金额句。
            else:
                accessible += labels["aria_cost_unavailable"]
        if price_snapshot:
            accessible += (" " if language == "en" else "") + price_snapshot + ("。" if language == "zh" else ".")
        # 不再把免责声明拼进无障碍文本（状态与数字已在前面逐行说明）。
    accessible_title = labels["title"]

    cost_view = {
        **{key: cost_map[key] for key in ("price_basis", "proxy_tokens", "priced_tokens", "priced_share", "priced_subtotal",
                                         "usage_tail") if key in cost_map},
        "below_cent": below_cent,
        "available": bool(display_available),
        "priced": bool(cost_priced),
        "status": cost_status,
        "currency": str(cost_map.get("currency") or price_source.get("currency") or "USD"),
        "label": labels["cost_label"],
        "subtotal_label": labels["cost_subtotal"],
        "amount": float(usd_value) if display_available else None,
        "known_subtotal": float(usd_value) if known_figure_available else None,
        "has_priced_usage": bool(has_priced_usage),
        "display": usd_display if display_available else "—",
        "known_subtotal_display": usd_display if known_figure_available else "—",
        "by_model": by_model_view,
        "cache_savings": {"value": float(savings_value) if details_available else None,
                          "display": money(savings_value) if details_available else "—",
                          "label": labels["savings"], "available": bool(details_available)},
        "raw_cost": {"value": float(raw_value) if details_available else None,
                     "display": money(raw_value) if details_available else "—",
                     "label": labels["raw"], "available": bool(details_available)},
        "price_source": price_source,
        "price_snapshot": price_snapshot,
        "unpriced_models": list(cost_map.get("unpriced_models") or []),
        "unpriced_tokens": unpriced_tokens,
        "note": cost_note,
    }

    return {
        "schema": VIEW_SCHEMA,
        **{key: token_map[key] for key in ("measured_tokens", "measured_cached_input", "cached_input_share",
                                         "estimated_tokens", "estimated_sessions", "missing_sessions", "sessions")
           if key in token_map},
        "status": status,
        "available": bool(token_available),
        "reported": (bool(token_available and token_map.get("reported", token_available))
                     if structured else bool(token_available)),
        "formula": FORMULA if token_available else INCOMPLETE_FORMULA,
        "caption": caption,
        "rows": rows,
        "total": total_row,
        "ratios": ratios_view,
        "ratio_display": ratio_display,
        "ratio_specs": specs,
        "cost": cost_view,
        "by_model": by_model_view,
        "price_snapshot": price_snapshot,
        "note": note_text,
        "receipt": {
            "state": ("empty" if status == "empty" and not unpriced_tokens
                      else "complete" if token_available and complete_cost_available
                      else "unpriced" if unpriced_tokens > 0 or cost_status == "unpriced"
                      else "partial"),
            "status": status,
            "cost_status": cost_status,
            "note": note_text,
            "known_subtotal_display": _format_int(shown_total),
        },
        "accessible_title": accessible_title,
        "accessible": accessible,
    }
