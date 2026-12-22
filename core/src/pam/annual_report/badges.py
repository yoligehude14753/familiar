# P4「个人标签」（CONTRACT v3.3 §4）：把 census 的客观行为指标判成 8 类硬标签 + 兜底事实标签。
# 口径要点：
#   - 阈值逐条照 §4 表（中档 / 高档分开）；改阈值等于改契约，动之前先看契约；
#   - 单指标独立触发、可叠加；一条都没命中的空盘回 []（P4 只显示主题与 Prompt 两块）；
#   - 用户可见的说法只有「个人标签」，输出里不出现任何展示类黑名单措辞；
#   - desc 一律用 census 真实数值拼（human_tokens / human_usd / pct），渲染只展示 label + desc；
#   - label/desc 跟 census["language"] 走：en 用英文原生说法，其余（含缺键）中文；判定、阈值、
#     排序与 metric 数值与语言无关，中英同一盘面必须回同样的 id / 数值 / 顺序。
#   - 老盘面缺 §1 新增字段（weekend_share / subagent_ratio / busiest_day.sessions …）时，
#     按同一定义从 heatmap 与 sessions 兜底推导：能算才算，算不出就当该条不可用，不猜不编。
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from datetime import date

from . import billing
from .types import human_tokens, human_usd, pct

MAX_LABELS = 5  # 一屏最多 5 条标签（§4「3–5 个」的上限）
MAX_FACTS = 2  # 兜底最多补 2 条事实标签（§4 steady_calm 行）
HEAVY_MIN = 2  # 重度命中不足这个数才启动兜底（§4「重度命中 <2 时」）
ZH = "zh"
EN = "en"
DEEP_NIGHT_START = 3 * 60  # 03:00，高档夜猫子要的「03:00–05:30 记录」起点（分钟）
DEEP_NIGHT_END = 5 * 60 + 30  # 05:30，同一记录的终点

# 8 类硬标签，顺序 = §4 表的顺序（同档同超出量时按这个顺序兜底，保证输出确定）。
HEAVY_IDS = (
    "grinder",
    "night_owl",
    "big_spender",
    "multi_agent",
    "orchestrator",
    "cache_saver",
    "weekend_worker",
    "burst_sprinter",
)
FALLBACK_ID = "steady_calm"  # 兜底汇总项：evaluate 里一条，labels 里按事实拆成具体标签
ALL_IDS = HEAVY_IDS + (FALLBACK_ID,)
# 所有规则可能产出的标签名（中英两套）。叙事校验 labels_note 时用它识别「旧标签」，
# 避免模型复述已经被新口径淘汰的标签名；改规则文案时同步维护这份全集。
KNOWN_LABELS = frozenset({
    "真·肝帝", "稳稳天天肝", "True Grindmaster", "Steady Daily Grinder",
    "凌晨四点在岗", "夜猫子", "On Duty at 4 A.M.", "Night Owl",
    "千亿烧钱大户", "十亿级烧钱大户", "烧钱大户", "Token 大户",
    "Hundred-Billion Token Burner", "Billion-Token Spender", "Big Spender", "Token Heavyweight",
    "工具收集癖", "多开党", "Tool Collector", "Multi-Agent Runner",
    "赛博包工头", "Cyber Foreman", "缓存省钱王", "Cache Savings Champ",
    "周末不休", "Weekend Warrior", "突击赶工王", "Deadline Sprinter",
    "规律作息", "专一党", "到点下班", "读得多写得少",
    "Regular Hours", "Single-Agent Loyalist", "Off the Clock", "Reads More Than Writes",
})


@dataclass(frozen=True)
class _Facts:
    """判标签要用到的全部指标；None = 该指标在本盘面取不到（对应标签就不判，绝不拿 0 顶上）。"""

    days_active: float | None = None
    streak_days: float | None = None
    night_share: float | None = None
    night_sessions: float | None = None
    latest_night_time: str = ""
    tokens_total: float | None = None
    raw_cost_usd: float | None = None
    raw_cost_display: str = ""
    cache_hit_ratio: float | None = None
    cache_savings_usd: float | None = None
    active_agents: float | None = None  # multi_agent 重度口径：只数 sessions >=5 的 Agent
    reported_agents: float | None = None  # 实际报告明细里的 Agent 款数（不套重度阈值）
    subagent_ratio: float | None = None
    subagent_sessions: float | None = None
    weekend_share: float | None = None
    weekend_days: float | None = None
    median_day_sessions: float | None = None
    busiest_day_sessions: float | None = None
    busiest_day_date: str = ""
    input_ratio: float | None = None
    session_total: float | None = None  # default-ok: 空=该盘面没有总量，判据里按 0 处理
    lang: str = ZH  # 文案语言：只影响 label/desc，判定、阈值、排序与数值都不随它变


@dataclass(frozen=True)
class _Verdict:
    """一条标签的判定结果。metric 恒为该条指标的真实数值（没命中也给，便于回指 census 排查）。"""

    hit: bool
    tier: str  # "high" / "mid" / ""（未命中或兜底标签）
    metric: float
    label: str = ""
    desc: str = ""
    excess: float = 0.0  # 离阈值的相对超出量，只剩排序用；未命中恒 0


# ---------------------------------------------------------------- 读数小工具


def _num(value: object) -> float | None:
    """census 里的值 → float；bool / None / 字符串 / NaN / inf 一律当「不可用」。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _block(census: object, key: str) -> dict:
    """取 census 的一个子块；类型不对就给空 dict（坏数据不该炸渲染）。"""
    value = census.get(key) if isinstance(census, dict) else None
    return value if isinstance(value, dict) else {}


def _over(value: float | None, threshold: float) -> float | None:
    """相对超出量 value/threshold - 1；指标缺失或阈值非正 → None（不判这条）。"""
    if value is None or threshold <= 0:
        return None
    return value / threshold - 1.0


def _pick(candidates: list[tuple[float, float]]) -> tuple[float, float] | None:
    """取超出量最大的那条 (超出量, 真实数值)；同值留靠前的（表内顺序固定，结果确定）。"""
    best: tuple[float, float] | None = None
    for excess, value in candidates:
        if best is None or excess > best[0]:
            best = (excess, value)
    return best


def _or(candidates: list[tuple[float | None, float | None]]) -> tuple[float, float] | None:
    """OR 判定（「A 或 B」）：过线（超出量 ≥0）的分支里取最大者；一条都没过线 → None。"""
    alive = [(excess, value) for excess, value in candidates if excess is not None and value is not None]
    best = _pick(alive)
    if best is None or best[0] < 0:
        return None
    return best


def _nearest(candidates: list[tuple[float | None, float | None]]) -> float:
    """未命中时要报给 evaluate 的真实数值：取离阈值最近那条指标的读数。"""
    alive = [(excess, value) for excess, value in candidates if excess is not None and value is not None]
    best = _pick(alive)
    return float(best[1]) if best is not None else 0.0


def _and(branches: list[float | None]) -> float | None:
    """AND 判定（「A 且 B」）：全部过线才算命中，超出量取最紧的那条；缺任何一条指标都不判。"""
    alive = [value for value in branches if value is not None]
    if not alive or len(alive) != len(branches):
        return None
    return min(alive)


def _comma(value: float | None) -> str:
    """1234567 → '1,234,567'（Session 数与契约文案样例的口径一致）。"""
    return f"{int(value or 0):,}"


def _mmdd(iso_day: str) -> str:
    """'2026-12-14' → '12-14'（§4 文案样例的日期写法）；解析不了就原样回，绝不炸。"""
    try:
        return date.fromisoformat(iso_day).strftime("%m-%d")
    except ValueError:
        return iso_day


def _language(census: object) -> str:
    """文案语言只看 census["language"]：明确是 en 才出英文，其余（含缺键 / 坏值）一律中文。"""
    if isinstance(census, dict) and census.get("language") == EN:
        return EN
    return ZH


def _text(facts: _Facts, zh: str, en: str) -> str:
    """同一事实的两种原生说法；数值与阈值由调用方用同一份 facts 拼好再进来。"""
    return en if facts.lang == EN else zh


def _join(facts: _Facts, parts: list[str]) -> str:
    """中文用全角逗号，英文用逗号 + 空格——分隔符也是目标语言的一部分。"""
    return (", " if facts.lang == EN else "，").join(parts)


def _deep_night(facts: _Facts) -> bool:
    """有没有落在 03:00–05:30 的真人记录（latest_night 是 00:00–05:30 窗口里最晚的那条）。"""
    hour, _, minute = (facts.latest_night_time or "").partition(":")
    if not hour.isdigit() or not minute.isdigit():
        return False
    return DEEP_NIGHT_START <= int(hour) * 60 + int(minute) <= DEEP_NIGHT_END


# ---------------------------------------------------------------- 从 census 抽指标


def _active_agents(census: object) -> float | None:
    """≥5 个 Session 的 Agent 数（仅用于 §4 multi_agent 重度口径）；Agent 块没法算时退化成出现过的款数。"""
    agents = census.get("agents") if isinstance(census, dict) else None
    if isinstance(agents, list) and agents:
        counts = [_num(agent.get("sessions")) if isinstance(agent, dict) else None for agent in agents]
        known = [count for count in counts if count is not None]
        if not known:
            return float(len(agents))
        return float(sum(1 for count in known if count >= 5))
    scan_agents = _block(census, "scan").get("agents")
    if isinstance(scan_agents, list) and scan_agents:
        return float(len(scan_agents))
    return None


def _reported_agents(census: object) -> float | None:
    """报告统计里的实际 Agent 款数（不套 ≥5 的阈值，供全量断言用）。

    只认 census.agents 这份报告明细：列表缺失、任一行形状不完整、没有可用身份或
    会话数无法确认是正数时都回 None。宁可不生成标签，也不拿未知或重度计数冒充实际款数。
    """
    agents = census.get("agents") if isinstance(census, dict) else None
    if not isinstance(agents, list) or not agents:
        return None
    seen: set[str] = set()
    for agent in agents:
        if not isinstance(agent, dict):
            return None
        identity = next(
            (str(agent.get(key)).strip() for key in ("id", "name")
             if isinstance(agent.get(key), str) and agent.get(key).strip()),
            "",
        )
        sessions = _num(agent.get("sessions"))
        if not identity or sessions is None or sessions <= 0 or identity in seen:
            return None
        seen.add(identity)
    return float(len(seen))


def _heatmap_facts(census: dict) -> tuple[float | None, float | None, float | None, float | None, str]:
    """从 activity.heatmap 兜底推「周末占比 / 周末天数 / 单日 Session 中位数 / 单日峰值」。

    heatmap 是 [{date, tokens, sessions}]（§1）；只对 sessions > 0 的日子算（零值不参与），
    日期坏掉的那天不进周末统计，但照旧计入总量——两种口径都不会造出假数字。
    """
    rows = _block(census, "activity").get("heatmap")
    if not isinstance(rows, list):
        return (None, None, None, None, "")
    weekend_sessions = 0.0
    weekend_days = 0
    per_day: list[tuple[str, float]] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        day = item.get("date")
        count = _num(item.get("sessions"))
        if not isinstance(day, str) or count is None or count <= 0:
            continue
        per_day.append((day, count))
        try:
            weekday = date.fromisoformat(day).weekday()
        except ValueError:
            continue
        if weekday >= 5:
            weekend_sessions += count
            weekend_days += 1
    if not per_day:
        return (None, None, None, None, "")
    total = sum(count for _, count in per_day)
    share = weekend_sessions / total if total > 0 else None
    median = float(statistics.median([count for _, count in per_day]))
    busiest_day, busiest = sorted(per_day, key=lambda row: (-row[1], row[0]))[0]
    return (share, float(weekend_days), median, busiest, busiest_day)


def _facts(census: dict) -> _Facts:
    """把 census 读成一组指标；§1 新增字段缺失时按同一定义兜底推导，推不出就留 None。"""
    tokens = _block(census, "tokens")
    cost = _block(census, "cost")
    activity = _block(census, "activity")
    sessions = _block(census, "sessions")
    language = _language(census)
    year = census.get("year") if isinstance(census, dict) and isinstance(census.get("year"), int) else None
    bill = billing.present(tokens, cost, lang=language, year=year)
    total_block = bill.get("total") if isinstance(bill.get("total"), dict) else {}
    total_tokens = _num(total_block.get("value")) if total_block.get("available") is True else None
    cost_view = bill.get("cost") if isinstance(bill.get("cost"), dict) else {}
    cost_complete = cost_view.get("available") is True and cost_view.get("has_priced_usage") is True
    raw_block = cost_view.get("raw_cost") if isinstance(cost_view.get("raw_cost"), dict) else {}
    raw_cost = _num(raw_block.get("value")) if cost_complete else None
    raw_cost_display = str(raw_block.get("display") or "") if raw_cost is not None else ""
    savings_block = cost_view.get("cache_savings") if isinstance(cost_view.get("cache_savings"), dict) else {}
    cache_savings = _num(savings_block.get("value")) if cost_complete else None
    ratios = bill.get("ratios") if isinstance(bill.get("ratios"), dict) else None
    cache_hit = _num(ratios.get("cache_hit_ratio")) if ratios else None
    input_ratio = _num(ratios.get("input_ratio")) if ratios else None

    session_total = _num(sessions.get("total"))
    if session_total is None:
        session_total = _num(_block(census, "scan").get("sessions"))

    night_share = _num(activity.get("night_share"))
    night_sessions = _num(activity.get("night_sessions"))
    if night_share is None and night_sessions is not None and session_total:
        night_share = night_sessions / session_total
    if night_sessions is None and night_share is not None and session_total:
        night_sessions = float(round(night_share * session_total))

    subagent_sessions = _num(activity.get("subagent_sessions"))
    if subagent_sessions is None:
        subagent_sessions = _num(sessions.get("spawned"))
    subagent_ratio = _num(activity.get("subagent_ratio"))
    if subagent_ratio is None and subagent_sessions is not None and session_total:
        subagent_ratio = subagent_sessions / session_total

    weekend_share = _num(activity.get("weekend_share"))
    weekend_days = _num(activity.get("weekend_days"))
    median_day = _num(activity.get("median_active_day_sessions"))
    busiest_block = activity.get("busiest_day")
    busiest_sessions = _num(busiest_block.get("sessions")) if isinstance(busiest_block, dict) else None
    busiest_date = ""
    if isinstance(busiest_block, dict) and isinstance(busiest_block.get("date"), str):
        busiest_date = busiest_block["date"]
    if weekend_share is None or weekend_days is None or median_day is None or busiest_sessions is None:
        h_share, h_days, h_median, h_busiest, h_date = _heatmap_facts(census)
        if weekend_share is None:
            weekend_share = h_share
        if weekend_days is None:
            weekend_days = h_days
        if median_day is None:
            median_day = h_median
        if busiest_sessions is None and h_busiest is not None:
            # 计数与日期必须同源：census 的 busiest_day.date 是 Token 最忙日，跟 Session 峰值日不是一天。
            busiest_sessions = h_busiest
            busiest_date = h_date

    latest = activity.get("latest_night")
    latest_time = ""
    if isinstance(latest, dict) and isinstance(latest.get("local_time"), str):
        latest_time = latest["local_time"]

    return _Facts(
        days_active=_num(activity.get("days_active")),
        streak_days=_num(activity.get("streak_days")),
        night_share=night_share,
        night_sessions=night_sessions,
        latest_night_time=latest_time,
        tokens_total=total_tokens,
        raw_cost_usd=raw_cost,
        raw_cost_display=raw_cost_display,
        cache_hit_ratio=cache_hit,
        cache_savings_usd=cache_savings,
        active_agents=_active_agents(census),
        reported_agents=_reported_agents(census),
        subagent_ratio=subagent_ratio,
        subagent_sessions=subagent_sessions,
        weekend_share=weekend_share,
        weekend_days=weekend_days,
        median_day_sessions=median_day,
        busiest_day_sessions=busiest_sessions,
        busiest_day_date=busiest_date,
        input_ratio=input_ratio,
        session_total=session_total,
        lang=language,
    )


# ---------------------------------------------------------------- 8 类硬标签的判定


def _grinder_desc(facts: _Facts) -> str:
    """连肝与全年天数都够就一起说，只有一条够就只说那条——两个数都是真的。"""
    parts: list[str] = []
    if facts.streak_days is not None and facts.streak_days >= 7:
        parts.append(_text(facts, f"连肝 {int(facts.streak_days)} 天不带喘",
                           f"{int(facts.streak_days)}-day streak, no breaks"))
    if facts.days_active is not None and facts.days_active >= 60:
        parts.append(_text(facts, f"全年 {int(facts.days_active)} 天在干活",
                           f"active {int(facts.days_active)} days this year"))
    return _join(facts, parts)


def _rule_grinder(facts: _Facts) -> _Verdict:
    """grinder：days_active ≥60 / 连肝 ≥7 算中档，≥150 / ≥14 算高档（两者取更狠的那条）。"""
    mid = _or([(_over(facts.days_active, 60), facts.days_active), (_over(facts.streak_days, 7), facts.streak_days)])
    high = _or([(_over(facts.days_active, 150), facts.days_active),
                (_over(facts.streak_days, 14), facts.streak_days)])
    if high is not None:
        return _Verdict(True, "high", high[1], _text(facts, "真·肝帝", "True Grindmaster"),
                        _grinder_desc(facts), high[0])
    if mid is not None:
        return _Verdict(True, "mid", mid[1], _text(facts, "稳稳天天肝", "Steady Daily Grinder"),
                        _grinder_desc(facts), mid[0])
    return _Verdict(False, "", _nearest([(_over(facts.days_active, 60), facts.days_active),
                                         (_over(facts.streak_days, 7), facts.streak_days)]))


def _night_desc(facts: _Facts) -> str:
    """「17.7% 在半夜，最晚 04:25」；没有清晰到点的记录就说半夜 Session 数。"""
    parts: list[str] = []
    if facts.night_share is not None:
        parts.append(_text(facts, f"{pct(facts.night_share)} 在半夜",
                           f"{pct(facts.night_share)} of sessions after dark"))
    if _deep_night(facts):
        parts.append(_text(facts, f"最晚 {facts.latest_night_time}",
                           f"latest {facts.latest_night_time}"))
    elif facts.night_sessions is not None:
        parts.append(_text(facts, f"{_comma(facts.night_sessions)} 个对话在半夜",
                           f"{_comma(facts.night_sessions)} sessions after dark"))
    return _join(facts, parts)


def _rule_night_owl(facts: _Facts) -> _Verdict:
    """night_owl：≥10% 且 ≥10 次算中档；≥15% 且有 03:00–05:30 记录算高档。"""
    metric = float(facts.night_share) if facts.night_share is not None else 0.0
    high = _over(facts.night_share, 0.15)
    mid = _and([_over(facts.night_share, 0.10), _over(facts.night_sessions, 10)])
    if high is not None and high >= 0 and _deep_night(facts):
        return _Verdict(True, "high", metric, _text(facts, "凌晨四点在岗", "On Duty at 4 A.M."),
                        _night_desc(facts), high)
    if mid is not None and mid >= 0:
        return _Verdict(True, "mid", metric, _text(facts, "夜猫子", "Night Owl"),
                        _night_desc(facts), mid)
    return _Verdict(False, "", metric)


def _spender_label(facts: _Facts) -> str:
    """高档的花钱标签按真实量级给，别拿 10B 硬叫「千亿」。"""
    total = facts.tokens_total or 0.0
    if total >= 100_000_000_000:
        return _text(facts, "千亿烧钱大户", "Hundred-Billion Token Burner")
    if total >= 1_000_000_000:
        return _text(facts, "十亿级烧钱大户", "Billion-Token Spender")
    return _text(facts, "烧钱大户", "Big Spender")


def _spender_desc(facts: _Facts) -> str:
    parts: list[str] = []
    if facts.tokens_total is not None:
        parts.append(_text(facts, f"全年 {human_tokens(facts.tokens_total)} Token",
                           f"{human_tokens(facts.tokens_total)} tokens this year"))
    if facts.raw_cost_usd is not None and facts.raw_cost_usd > 0:
        raw_text = facts.raw_cost_display or human_usd(facts.raw_cost_usd)
        if raw_text and raw_text != "—":
            parts.append(_text(facts, f"无缓存原价 {raw_text}",
                               f"{raw_text} at uncached rates"))
    return _join(facts, parts)


def _rule_big_spender(facts: _Facts) -> _Verdict:
    """big_spender：≥100M Token 或 ≥$500 算中档；≥10B 或 ≥$10,000 算高档。"""
    mid = _or([(_over(facts.tokens_total, 1e8), facts.tokens_total), (_over(facts.raw_cost_usd, 500.0), facts.raw_cost_usd)])
    high = _or([(_over(facts.tokens_total, 1e10), facts.tokens_total),
                (_over(facts.raw_cost_usd, 10_000.0), facts.raw_cost_usd)])
    if high is not None:
        return _Verdict(True, "high", high[1], _spender_label(facts), _spender_desc(facts), high[0])
    if mid is not None:
        return _Verdict(True, "mid", mid[1], _text(facts, "Token 大户", "Token Heavyweight"),
                        _spender_desc(facts), mid[0])
    return _Verdict(False, "", _nearest([(_over(facts.tokens_total, 1e8), facts.tokens_total),
                                         (_over(facts.raw_cost_usd, 500.0), facts.raw_cost_usd)]))


def _rule_multi_agent(facts: _Facts) -> _Verdict:
    """multi_agent：≥5 个 Session 的 Agent 数 ≥3 算中档，≥6 算高档。"""
    metric = float(facts.active_agents) if facts.active_agents is not None else 0.0
    high = _over(facts.active_agents, 6)
    mid = _over(facts.active_agents, 3)
    desc = _text(facts, f"有 {int(metric)} 款 Agent 各使用了至少 5 次",
                 f"{int(metric)} AI agents with at least 5 sessions each")
    if high is not None and high >= 0:
        return _Verdict(True, "high", metric, _text(facts, "工具收集癖", "Tool Collector"), desc, high)
    if mid is not None and mid >= 0:
        return _Verdict(True, "mid", metric, _text(facts, "多开党", "Multi-Agent Runner"), desc, mid)
    return _Verdict(False, "", metric)


def _rule_orchestrator(facts: _Facts) -> _Verdict:
    """orchestrator：后台 Session 占比 ≥25% 且 ≥50 个（单档）。"""
    metric = float(facts.subagent_ratio) if facts.subagent_ratio is not None else 0.0
    excess = _and([_over(facts.subagent_ratio, 0.25), _over(facts.subagent_sessions, 50)])
    if excess is None or excess < 0:
        return _Verdict(False, "", metric)
    desc = _text(facts,
                 f"{_comma(facts.subagent_sessions)} 个对话丢给后台（占 {pct(facts.subagent_ratio or 0.0)}）",
                 f"{_comma(facts.subagent_sessions)} sessions handed to the background "
                 f"({pct(facts.subagent_ratio or 0.0)})")
    return _Verdict(True, "mid", metric, _text(facts, "赛博包工头", "Cyber Foreman"), desc, excess)


def _rule_cache_saver(facts: _Facts) -> _Verdict:
    """cache_saver：缓存命中 ≥70% 且省下 ≥$500（单档）。"""
    metric = float(facts.cache_hit_ratio) if facts.cache_hit_ratio is not None else 0.0
    excess = _and([_over(facts.cache_hit_ratio, 0.70), _over(facts.cache_savings_usd, 500.0)])
    if excess is None or excess < 0:
        return _Verdict(False, "", metric)
    # v4.2 §3.2：省钱数不再上屏（缓存金额只用于内部对账），标签只说「命中率」这个事实。
    desc = _text(facts, f"缓存命中 {pct(facts.cache_hit_ratio or 0.0)}，大部分输入走缓存",
                 f"{pct(facts.cache_hit_ratio or 0.0)} cache hit rate, most input served from cache")
    return _Verdict(True, "mid", metric, _text(facts, "缓存省钱王", "Cache Savings Champ"), desc, excess)


def _rule_weekend_worker(facts: _Facts) -> _Verdict:
    """weekend_worker：周末 Session 占比 ≥28% 且 ≥12 天（单档）。"""
    metric = float(facts.weekend_share) if facts.weekend_share is not None else 0.0
    excess = _and([_over(facts.weekend_share, 0.28), _over(facts.weekend_days, 12)])
    if excess is None or excess < 0:
        return _Verdict(False, "", metric)
    desc = _text(facts,
                 f"{pct(facts.weekend_share or 0.0)} 的对话落在周末（{int(facts.weekend_days or 0)} 天）",
                 f"{pct(facts.weekend_share or 0.0)} of sessions on weekends "
                 f"({int(facts.weekend_days or 0)} days)")
    return _Verdict(True, "mid", metric, _text(facts, "周末不休", "Weekend Warrior"), desc, excess)


def _rule_burst_sprinter(facts: _Facts) -> _Verdict:
    """burst_sprinter：单日 Session / 平日中位数 ≥8 倍 且 单日 ≥30 个（单档）。"""
    ratio: float | None = None
    if facts.busiest_day_sessions is not None and facts.median_day_sessions:
        ratio = facts.busiest_day_sessions / facts.median_day_sessions
    metric = float(ratio) if ratio is not None else 0.0
    excess = _and([_over(ratio, 8.0), _over(facts.busiest_day_sessions, 30.0)])
    if excess is None or excess < 0:
        return _Verdict(False, "", metric)
    day = _mmdd(facts.busiest_day_date) if facts.busiest_day_date else _text(facts, "最忙那天", "the busiest day")
    desc = _text(facts,
                 f"{day} 单日 {_comma(facts.busiest_day_sessions)} 个对话（平时的 {metric:.1f} 倍）",
                 f"{_comma(facts.busiest_day_sessions)} sessions on {day} ({metric:.1f}x the usual day)")
    return _Verdict(True, "mid", metric, _text(facts, "突击赶工王", "Deadline Sprinter"), desc, excess)


_HEAVY_RULES = {
    "grinder": _rule_grinder,
    "night_owl": _rule_night_owl,
    "big_spender": _rule_big_spender,
    "multi_agent": _rule_multi_agent,
    "orchestrator": _rule_orchestrator,
    "cache_saver": _rule_cache_saver,
    "weekend_worker": _rule_weekend_worker,
    "burst_sprinter": _rule_burst_sprinter,
}


# ---------------------------------------------------------------- 兜底事实标签


def _fact_row(fact_id: str, label: str, desc: str, metric: float | None) -> dict:
    """兜底标签都是既成事实，不带档位（tier 恒空串），metric 填判定用的那个真实数。"""
    return {"id": fact_id, "label": label, "desc": desc, "tier": "", "metric": float(metric or 0.0)}


def _has_activity(facts: _Facts) -> bool:
    """盘面有没有真东西：会话数 / Token / 活跃天数全空或全 0 → 不产兜底标签（§0 零值隐藏）。"""
    for value in (facts.session_total, facts.tokens_total, facts.days_active):
        if value is not None and value > 0:
            return True
    return False


def _fact_rows(facts: _Facts) -> list[dict]:
    """兜底：只放真发生过的事，最多 2 条（§4 steady_calm 行的四条判据，顺序即优先级）。"""
    if not _has_activity(facts):
        return []
    rows: list[dict] = []
    if facts.night_share is not None and facts.night_share < 0.05:
        rows.append(_fact_row(FALLBACK_ID, _text(facts, "规律作息", "Regular Hours"),
                              _text(facts, f"半夜只占 {pct(facts.night_share)}，作息基本在白天",
                                    f"Only {pct(facts.night_share)} after dark, mostly daytime"),
                              facts.night_share))
    if facts.reported_agents is not None and facts.reported_agents == 1:
        rows.append(_fact_row("steady_calm_focus", _text(facts, "专一党", "Single-Agent Loyalist"),
                              _text(facts, "本次读到的记录里有 1 款 Agent",
                                    "1 AI agent in the records read"),
                              facts.reported_agents))
    if facts.weekend_share is not None and facts.weekend_share < 0.15:
        rows.append(_fact_row("steady_calm_offwork", _text(facts, "到点下班", "Off the Clock"),
                              _text(facts, f"周末只占 {pct(facts.weekend_share)}，该休息就休息",
                                    f"Only {pct(facts.weekend_share)} on weekends, time off is time off"),
                              facts.weekend_share))
    if facts.input_ratio is not None and facts.input_ratio >= 0.90:
        rows.append(_fact_row("steady_calm_reader", _text(facts, "读得多写得少", "Reads More Than Writes"),
                              _text(facts, f"喂进去的上下文占 {pct(facts.input_ratio)}，自己写的很少",
                                    f"{pct(facts.input_ratio)} of input is context, little written by hand"),
                              facts.input_ratio))
    return rows[:MAX_FACTS]


# ---------------------------------------------------------------- 对外接口


def _verdicts(census: dict) -> tuple[dict[str, _Verdict], list[dict]]:
    """判全部 9 项，并把兜底标签拆成可渲染的行（兜底只在重度命中 <2 时才启用）。"""
    facts = _facts(census)
    verdicts = {rule_id: _HEAVY_RULES[rule_id](facts) for rule_id in HEAVY_IDS}
    heavy_hits = sum(1 for verdict in verdicts.values() if verdict.hit)
    fact_rows = [] if heavy_hits >= HEAVY_MIN else _fact_rows(facts)
    verdicts[FALLBACK_ID] = _Verdict(hit=bool(fact_rows), tier="", metric=float(len(fact_rows)))
    return verdicts, fact_rows


def evaluate(census: dict) -> dict:
    """逐条判 9 类标签，回 {id: {"hit": bool, "tier": "mid"|"high"|"", "metric": float}}。

    - 8 类硬标签 + 兜底汇总项 `steady_calm`（hit = 兜底是否启用，metric = 命中的事实标签条数）；
    - `metric` 恒为该条判定的真实数值（如 streak_days / night_share / subagent_ratio），
      未命中时也给实测值（取离阈值最近的那条指标），拿不到指标才回 0.0；
    - 空盘 / 缺指标 → 全部 hit=False，不抛异常（P4 靠 labels() 回空列表来隐藏整块）。
    """
    verdicts, _ = _verdicts(census)
    return {
        rule_id: {
            "hit": verdict.hit,
            "tier": verdict.tier if verdict.hit else "",
            "metric": float(verdict.metric),
        }
        for rule_id, verdict in verdicts.items()
    }


def labels(census: dict) -> list[dict]:
    """P4 要展示的个人标签：[{id, label, desc, tier, metric}]，按显著度排序，最多 5 条。

    - 语言跟 `census["language"]`：`en` 出英文原生 label/desc，其余出中文；两者用同一份 facts 判定；
    - 高档排在中档前面；同档按「离阈值的相对超出量」降序，还并列就按 §4 表内顺序；
    - 重度命中 <2 时补最多 2 条兜底事实标签（排在最后）；重度命中 ≥2 就不补（§4 门槛）；
    - 一条都不成立（空盘 / 指标全缺）→ 回 []，P4 只显示主题与 Prompt；
    - 3–5 条是目标区间：薄盘面（重度命中不足 + 事实条件也不成立）会少于 3 条，宁缺不编。
    """
    verdicts, fact_rows = _verdicts(census)
    hits = [(rule_id, verdict) for rule_id, verdict in verdicts.items() if verdict.hit and rule_id in HEAVY_IDS]
    hits.sort(key=lambda item: (0 if item[1].tier == "high" else 1, -item[1].excess, HEAVY_IDS.index(item[0])))
    rows = [
        {"id": rule_id, "label": verdict.label, "desc": verdict.desc, "tier": verdict.tier,
         "metric": float(verdict.metric)}
        for rule_id, verdict in hits[:MAX_LABELS]
    ]
    rows.extend(fact_rows)
    return rows
