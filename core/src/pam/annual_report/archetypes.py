# 12 型原型 + 副标签 + 4 维雷达 + 6 枚成就邮票（契约 §7，WP-B1）。
# 口径硬约束：
#   - 纯确定性：同一份 census 必须 100% 给出同一份结果，不随机、不读时间、不读环境变量、不联网；
#   - 本模块只吃 census.py 产出的那个 dict（契约 §5 键名），缺键/空值一律当 0，绝不抛异常；
#   - 归一化基准全部写成具名常量（见下方「归一化基准」），常数改动会连带影响 12 型的分布，
#     L1 的 TraceLab 分布约束（最大单类 ≤ 35%、有效原型 ≥ 7 种）就是靠这组常量 + 阈值压出来的。
from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from typing import Any

from .types import human_tokens

# --- 归一化基准（每一项都是一个「满档」参照值，特征 = 实际值 / 满档，超档截到 1.0） ---
# night：夜间（本地 00:00–05:30）会话占比 35% 就算满档；多数人是个位数，深夜党常年 30%+。
NIGHT_FULL = 0.35
# volume：全年 token 用**对数刻度**，3.0e9 为满档（1e9 量级 ≈ 0.94，1e6 量级 ≈ 0.63）；
# 这样 1e5 与 1e6 的差距也能体现在分数上，而不是被 1e9 的巨人一把压成 0。
VOLUME_FULL_TOKENS = 3.0e9
# breadth：6 款 Agent 为满档（U04 的 6 源场景正好打满）。
BREADTH_FULL = 6.0
# autonomy：分身会话占比 65% 为满档（U04 是 1370/1438 ≈ 0.95，直接打满）。
AUTONOMY_FULL = 0.65
# cache：缓存命中率 50% 起算、95% 满档（低于 50% 说明基本没用上下文缓存，不算「守财奴」）。
CACHE_FLOOR = 0.50
CACHE_CEIL = 0.95
# streak：连肝口径走「膝盖曲线」streak/(streak+KNEE)，再按 100 天折算到满档。
# 为什么不是线性 streak/100：一周干 6 天的人会被算成 0.06，白昼/常态用户被系统性低估，
# 而 SPRINT_GHOST 的 (1-streak) 项反而白捡 0.94。膝盖曲线让「3 天」就有 0.32（常态已成立），
# 「7 天」0.54，「30 天」0.87，「100 天」正好 1.0（与 CENTURION 邮票阈值同源，雷达「节律」也在这打满）。
STREAK_KNEE = 7.0
STREAK_FULL = 100.0
# focus：单一模型占比 85% 为满档（再往上是「只用一个模型」的极端）。
FOCUS_FULL = 0.85
# write：output 占总量 1.2% 为满档。write_ratio 天然很小（缓存读体量大，§5 样例是 0.0037），
# 所以参照值不能按 100% 想，否则 1-write 会永远贴着 1，CACHE_ARCHIVIST 会稳压全场。
WRITE_FULL = 0.012
# burst：峰值单日 token 占比要按「活跃窗口」归一，否则短周期用户天然爆表——
# 只干了 6 天的人，随便哪天都占全年 15%+，0.03 的固定满档基准会把所有新用户判成冲刺型。
# 口径：峰值日 = 日均的 BURST_PEAK_MULT 倍记满档（200 个活跃日时 6/200 = 0.03，与旧基准完全一致），
# 且活跃天数不足 SPRINT_MIN_DAYS 时再乘一个「周期充分度」门（不够两周，判定不了冲刺型）。
BURST_FULL = 0.03
BURST_PEAK_MULT = 6.0
SPRINT_MIN_DAYS = 14.0
# debug：报错类词在 Top 词里占 35% 为满档。
DEBUG_FULL = 0.35
# longform：平均提问 120 字为满档；census 没直接给这个数时用下面的代理参照值（见 _longform_ratio）。
LONGFORM_FULL_CHARS = 120.0
# longform 代理权重：口头禅平均字数占 0.25（句式完整度），人均单会话 token 占 0.75（信息密度）。
LONGFORM_PROXY_PHRASE_CHARS = 6.0
LONGFORM_PROXY_TOKENS = 2_000_000.0
LONGFORM_PHRASE_WEIGHT = 0.25
LONGFORM_TOKEN_WEIGHT = 0.75
# projects：50 个项目为满档（TraceLab 里重度多开的那批人打满）。
PROJECTS_FULL = 50.0

# 副标签挑选：主判据所在的那条标签给 1.12 倍加权，避免次级特征偶然压过主标签的语义。
SUBTAG_PRIMARY_BONUS = 1.12
# 邮票最多展示 4 枚（契约 §7）。
MAX_BADGES = 4

FEATURE_KEYS: tuple[str, ...] = (
    "night", "volume", "breadth", "autonomy", "cache", "streak",
    "focus", "write", "burst", "debug", "longform", "projects",
)

# 报错类词的识别标记（小写子串匹配）。census.keywords.top 已经把代码块/堆栈/URL 剔掉了，
# 这里只负责把「跟报错有关」的词认出来，不做分词。
DEBUG_MARKERS: tuple[str, ...] = (
    "报错", "错误", "异常", "失败", "崩溃", "堆栈", "超时", "内存", "显存", "溢出",
    "泄漏", "卡住", "不生效", "没反应", "排查", "debug", "error", "exception",
    "traceback", "crash", "fail", "oom", "segfault", "bug",
)


def _num(value: Any, default: float = 0.0) -> float:
    """把 census 里的数值安全转 float：缺键 / None / 空串 / NaN / Inf 一律回 default（census 禁止 NaN）。"""
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        x = float(value)
        return x if math.isfinite(x) else default
    if isinstance(value, str):
        try:
            x = float(value.strip())
        except ValueError:
            return default
        return x if math.isfinite(x) else default
    return default


def _clamp01(x: float) -> float:
    """截到 [0, 1]：浮点误差或异常输入都不许把特征顶到区间外。"""
    if x < 0.0:
        return 0.0
    if x > 1.0:
        return 1.0
    return x


def _dig(census: dict, *path: str, default: Any = None) -> Any:
    """按键路径取 census 里的值（`_dig(c, "tokens", "total")`）；中途不是 dict 或值为 None 就给 default。"""
    cur: Any = census
    for key in path:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(key)
        if cur is None:
            return default
    return cur


def _total_tokens(census: dict) -> float:
    """全年 token 总量：优先 tokens.total，缺了就用四维相加（口径同契约 §5 第 2 条）。"""
    total = _num(_dig(census, "tokens", "total"))
    if total > 0:
        return total
    return sum(_num(_dig(census, "tokens", key)) for key in ("input", "cached_input", "cache_write", "output"))


def _session_counts(census: dict) -> tuple[float, float]:
    """(human, total) 会话数；total 缺失时用 human+spawned 兜底。"""
    human = _num(_dig(census, "sessions", "human"))
    total = _num(_dig(census, "sessions", "total"))
    if total <= 0:
        total = human + _num(_dig(census, "sessions", "spawned"))
    return human, total


def _agent_count(census: dict) -> int:
    """真正用过的 Agent 款数：只数 sessions > 0 的条目（census.agents 里可能带着 0 会话的源）。"""
    rows = _dig(census, "agents", default=[])
    if not isinstance(rows, list):
        return 0
    count = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        if _num(row.get("sessions")) > 0 or _num(row.get("tokens")) > 0:
            count += 1
    return count


def _debug_share(census: dict) -> float:
    """报错类词在 Top 词里的占比（按出现次数加权）；没有词表就是 0。"""
    rows = _dig(census, "keywords", "top", default=[])
    if not isinstance(rows, list):
        return 0.0
    total = 0.0
    hits = 0.0
    for row in rows:
        if not isinstance(row, dict):
            continue
        count = _num(row.get("count"))
        if count <= 0:
            continue
        total += count
        word = str(row.get("word") or "").lower()
        if any(marker in word for marker in DEBUG_MARKERS):
            hits += count
    if total <= 0:
        return 0.0
    return hits / total


def _longform_ratio(census: dict) -> float:
    """平均提问长度的 0..1 刻度。

    census §5 没有直接暴露「平均提问长度」，所以按两条路取：
      1) 若 census 以后补上真实值（`activity/keywords/sessions.avg_user_chars`），直接用真实值 / 120 字；
      2) 否则用两条现成信号合成：口头禅平均字数（反映句式完整度，权重 0.25）+
         人均单会话 token 的对数刻度（反映单次喂进去的信息量，权重 0.75；
         会话少、每次喂得多的人，提问本来就长）。
    两条路都是纯确定性计算，不依赖随机与时间。
    """
    for path in (("activity", "avg_user_chars"), ("keywords", "avg_user_chars"), ("sessions", "avg_user_chars")):
        real = _num(_dig(census, *path))
        if real > 0:
            return _clamp01(real / LONGFORM_FULL_CHARS)

    rows = _dig(census, "keywords", "phrases", default=[])
    lengths: list[float] = []
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            phrase = str(row.get("phrase") or "").strip()
            if phrase:
                lengths.append(float(len(phrase)))
    phrase_part = (sum(lengths) / len(lengths)) / LONGFORM_PROXY_PHRASE_CHARS if lengths else 0.0

    human, _ = _session_counts(census)
    per_session = _total_tokens(census) / human if human > 0 else 0.0
    token_part = (
        math.log10(per_session + 1.0) / math.log10(LONGFORM_PROXY_TOKENS + 1.0)
        if LONGFORM_PROXY_TOKENS > 0
        else 0.0
    )
    return _clamp01(LONGFORM_PHRASE_WEIGHT * _clamp01(phrase_part) + LONGFORM_TOKEN_WEIGHT * _clamp01(token_part))


def _streak_ratio(census: dict) -> float:
    """连肝强度的 0..1 刻度（膝盖曲线）。

    口径：raw = streak/(streak + STREAK_KNEE)，再除以 100 天处的同式取值折算到满档。
    3 天 → 0.32（「常态已成立」，不再是线性口径下的 0.03）、7 天 → 0.54、30 天 → 0.87、100 天 → 1.0。
    这样 MARATHON_MONK（0.7*streak）仍然只在真长跑上得分，而白昼/常态用户不再被 6/100 压死。
    """
    days = _num(_dig(census, "activity", "streak_days"))
    if days <= 0:
        return 0.0
    full = STREAK_FULL / (STREAK_FULL + STREAK_KNEE) if STREAK_FULL > 0 else 1.0
    return _clamp01((days / (days + STREAK_KNEE)) / full)


def _burst_ratio(census: dict, burst_raw: float) -> float:
    """峰值日集中度的 0..1 刻度（窗口归一的 peak/total）。

    两步都是纯阈值换算，公式结构不动：
      1) 满档参照随活跃天数缩放：reference = max(BURST_FULL, BURST_PEAK_MULT / days_active)，
         即「峰值日 = 日均 BURST_PEAK_MULT 倍」算满档；活跃 200 天时 reference 恰好等于 BURST_FULL，
         活跃天数少于 200 时基准抬高（窗口越短，单日占比越天然地大），超过 200 也不会低于 BURST_FULL。
      2) 周期充分度门：days_active < SPRINT_MIN_DAYS 时按比例打折（6 天 → 0.43），
         天数未知（老 census 没这个键）就不打折。
    """
    days_active = _num(_dig(census, "activity", "days_active"))
    if days_active > 0:
        reference = max(BURST_FULL, BURST_PEAK_MULT / days_active)
        gate = _clamp01(days_active / SPRINT_MIN_DAYS)
    else:
        reference = BURST_FULL
        gate = 1.0
    if reference <= 0:
        return 0.0
    return _clamp01(_clamp01(burst_raw / reference) * gate)


def features(census: dict) -> dict:
    """把 census 压成 12 个 0..1 的特征（键见 FEATURE_KEYS），供 12 型打分与雷达复用。

    各项口径：
      night   = night_share / 35%（夜间会话占比，满档 35%）
      volume  = log10(total+1) / log10(3e9+1)（全年 token，对数刻度）
      breadth = 用过的 Agent 款数 / 6
      autonomy= 分身会话占比 / 65%
      cache   = (cache_hit_ratio - 0.50) / (0.95 - 0.50)
      streak  = 连肝膝盖曲线 streak/(streak+7)，100 天处折算到 1.0
      focus   = 单一模型最高占比 / 85%
      write   = write_ratio / 1.2%（output 占总量，参照值极小，见 WRITE_FULL 注释）
      burst   = 最忙单日 token / 全年 token，按「峰值日=日均 6 倍」满档 + 周期充分度门
      debug   = 报错类词占比 / 35%
      longform= 平均提问长度 / 120 字（缺失时走 _longform_ratio 的确定性代理）
      projects= 项目数 / 50
    缺键、空 census、empty=true 都给出全 0 向量，绝不抛异常。
    """
    if not isinstance(census, dict):
        census = {}

    _, total_sessions = _session_counts(census)
    spawned = _num(_dig(census, "sessions", "spawned"))
    spawned_ratio = spawned / total_sessions if total_sessions > 0 else 0.0

    model_rows = _dig(census, "models", default=[])
    focus_raw = 0.0
    if isinstance(model_rows, list):
        for row in model_rows:
            if isinstance(row, dict):
                focus_raw = max(focus_raw, _num(row.get("share")))

    total_tokens = _total_tokens(census)
    busiest_tokens = _num(_dig(census, "activity", "busiest_day", "tokens"))
    burst_raw = busiest_tokens / total_tokens if total_tokens > 0 else 0.0

    volume_denominator = math.log10(VOLUME_FULL_TOKENS + 1.0)
    return {
        "night": _clamp01(_num(_dig(census, "activity", "night_share")) / NIGHT_FULL),
        "volume": _clamp01(math.log10(total_tokens + 1.0) / volume_denominator),
        "breadth": _clamp01(_agent_count(census) / BREADTH_FULL),
        "autonomy": _clamp01(spawned_ratio / AUTONOMY_FULL),
        "cache": _clamp01(
            (_num(_dig(census, "tokens", "cache_hit_ratio")) - CACHE_FLOOR) / (CACHE_CEIL - CACHE_FLOOR)
        ),
        "streak": _streak_ratio(census),
        "focus": _clamp01(focus_raw / FOCUS_FULL),
        "write": _clamp01(_num(_dig(census, "tokens", "write_ratio")) / WRITE_FULL),
        "burst": _burst_ratio(census, burst_raw),
        "debug": _clamp01(_debug_share(census) / DEBUG_FULL),
        "longform": _longform_ratio(census),
        "projects": _clamp01(_num(_dig(census, "projects", "count")) / PROJECTS_FULL),
    }


# --- 12 型：顺序即契约 §7 的表序，也就是平局裁决顺序（越靠前越优先） ---
ARCHETYPE_ORDER: tuple[str, ...] = (
    "NIGHT_ALCHEMIST",
    "DAYLIGHT_CRAFTSMAN",
    "SOLO_COMPANION",
    "FLEET_COMMANDER",
    "TOKEN_FURNACE",
    "CACHE_ARCHIVIST",
    "POLYGLOT_TINKERER",
    "SPRINT_GHOST",
    "MARATHON_MONK",
    "BUG_WHISPERER",
    "SHIPPER",
    "MIDNIGHT_DIPLOMAT",
)

ARCHETYPE_NAMES: dict[str, str] = {
    "NIGHT_ALCHEMIST": "深夜炼金术士",
    "DAYLIGHT_CRAFTSMAN": "白昼匠人",
    "SOLO_COMPANION": "单机独行者",
    "FLEET_COMMANDER": "舰队指挥官",
    "TOKEN_FURNACE": "算力熔炉",
    "CACHE_ARCHIVIST": "缓存守财奴",
    "POLYGLOT_TINKERER": "多语言杂食者",
    "SPRINT_GHOST": "冲刺幽灵",
    "MARATHON_MONK": "长跑苦行僧",
    "BUG_WHISPERER": "报错翻译官",
    "SHIPPER": "交付主义",
    "MIDNIGHT_DIPLOMAT": "午夜外交官",
}

# 打分公式：严格照契约 §7 的表，不许改系数、不许加项。
ARCHETYPE_FORMULAS: dict[str, Callable[[dict], float]] = {
    "NIGHT_ALCHEMIST": lambda f: 0.6 * f["night"] + 0.3 * f["volume"] + 0.1 * f["debug"],
    "DAYLIGHT_CRAFTSMAN": lambda f: 0.6 * (1 - f["night"]) + 0.25 * f["focus"] + 0.15 * f["streak"],
    "SOLO_COMPANION": lambda f: 0.7 * (1 - f["breadth"]) + 0.3 * (1 - f["volume"]),
    "FLEET_COMMANDER": lambda f: 0.75 * f["autonomy"] + 0.15 * f["breadth"] + 0.1 * f["volume"],
    "TOKEN_FURNACE": lambda f: 0.8 * f["volume"] + 0.2 * f["burst"],
    "CACHE_ARCHIVIST": lambda f: 0.7 * f["cache"] + 0.3 * (1 - f["write"]),
    "POLYGLOT_TINKERER": lambda f: 0.7 * f["breadth"] + 0.3 * f["projects"],
    "SPRINT_GHOST": lambda f: 0.6 * f["burst"] + 0.4 * (1 - f["streak"]),
    "MARATHON_MONK": lambda f: 0.7 * f["streak"] + 0.3 * (1 - f["burst"]),
    "BUG_WHISPERER": lambda f: 0.6 * f["debug"] + 0.2 * f["longform"] + 0.2 * f["volume"],
    "SHIPPER": lambda f: 0.7 * f["write"] + 0.3 * (1 - f["night"]),
    "MIDNIGHT_DIPLOMAT": lambda f: 0.5 * f["night"] + 0.3 * f["longform"] + 0.2 * f["focus"],
}

# 副标签池：(标签文本, 取值函数)。取值函数回一个 0..1 的分，取最大的那条；
# 打平时按池内顺序取前面的那条（池内第一条一律是该型的主判据标签，且带 SUBTAG_PRIMARY_BONUS 加权）。
_SUBTAG_POOLS: dict[str, tuple[tuple[str, Callable[[dict], float]], ...]] = {
    "NIGHT_ALCHEMIST": (
        ("+ 凌晨四点调间距", lambda f: f["night"]),
        ("+ 越夜越有算力", lambda f: f["volume"]),
        ("+ 玄学报错收藏家", lambda f: f["debug"]),
        ("+ 一口气问完再睡", lambda f: f["longform"]),
    ),
    "DAYLIGHT_CRAFTSMAN": (
        ("+ 九点半准时开工", lambda f: 1 - f["night"]),
        ("+ 一个模型用到底", lambda f: f["focus"]),
        ("+ 暴风吸入一整天", lambda f: f["volume"]),
        ("+ 日历上一格不缺", lambda f: f["streak"]),
    ),
    "SOLO_COMPANION": (
        ("+ 一个窗口走天下", lambda f: 1 - f["breadth"]),
        ("+ 认准一个模型", lambda f: f["focus"]),
        ("+ 没让 AI 跑过腿", lambda f: 1 - f["autonomy"]),
        ("+ 轻装上阵", lambda f: 1 - f["volume"]),
    ),
    "FLEET_COMMANDER": (
        ("+ 七个分身同时开工", lambda f: f["autonomy"]),
        ("+ 工具换着用", lambda f: f["breadth"]),
        ("+ 单子多到跑不完", lambda f: f["projects"]),
        ("+ 一个人指挥一个机房", lambda f: f["volume"]),
    ),
    "TOKEN_FURNACE": (
        ("+ 一天烧掉一座机房", lambda f: f["volume"]),
        ("+ 缓存挡不住火力", lambda f: 1 - f["cache"]),
        ("+ 多线并行喂料", lambda f: f["breadth"]),
        ("+ 死线当天最旺", lambda f: f["burst"]),
    ),
    "CACHE_ARCHIVIST": (
        ("+ 缓存命中到极致", lambda f: f["cache"]),
        ("+ 从不重复问同一句", lambda f: 1 - f["write"]),
        ("+ 上下文养得又长又稳", lambda f: f["longform"]),
        ("+ 老项目反复回炉", lambda f: f["projects"]),
    ),
    "POLYGLOT_TINKERER": (
        ("+ 五条工具链并行", lambda f: f["breadth"]),
        ("+ 项目开得比关得多", lambda f: f["projects"]),
        ("+ 每个模型都试一遍", lambda f: 1 - f["focus"]),
        ("+ 分身也养了一堆", lambda f: f["autonomy"]),
    ),
    "SPRINT_GHOST": (
        ("+ 只在死线前出现", lambda f: f["burst"]),
        ("+ 一年开机没几天", lambda f: 1 - f["streak"]),
        ("+ 来一次顶一周", lambda f: f["volume"]),
        ("+ 平时不见人影", lambda f: 1 - f["projects"]),
    ),
    "MARATHON_MONK": (
        ("+ 一百天没断过", lambda f: f["streak"]),
        ("+ 每天都不算多", lambda f: 1 - f["burst"]),
        ("+ 作息规律得像打卡", lambda f: 1 - f["night"]),
        ("+ 老项目一直续命", lambda f: f["focus"]),
    ),
    "BUG_WHISPERER": (
        ("+ 专治玄学报错", lambda f: f["debug"]),
        ("+ 一贴就是半屏日志", lambda f: f["longform"]),
        ("+ 修一个崩三个", lambda f: f["volume"]),
        ("+ 深夜排障", lambda f: f["night"]),
    ),
    "SHIPPER": (
        ("+ 写出来的比说的多", lambda f: f["write"]),
        ("+ 交付不看天色", lambda f: 1 - f["night"]),
        ("+ 手上永远有活", lambda f: f["projects"]),
        ("+ 一次说清不返工", lambda f: f["longform"]),
    ),
    "MIDNIGHT_DIPLOMAT": (
        ("+ 半夜和 AI 谈人生", lambda f: f["night"]),
        ("+ 问题比答案还长", lambda f: f["longform"]),
        ("+ 只跟一个模型聊", lambda f: f["focus"]),
        ("+ 聊到天亮才收", lambda f: f["streak"]),
    ),
}

# 雷达四轴（契约 §7）：轴名固定，值直接取特征值。
RADAR_AXES: tuple[tuple[str, str], ...] = (
    ("深度", "volume"),
    ("广度", "breadth"),
    ("节律", "streak"),
    ("自主", "autonomy"),
)


# 与各型的副标签池同序。切换语言时只换产品文案，不重算胜者、分数或雷达值。
_SUBTAGS_EN = {
    "NIGHT_ALCHEMIST": ("Tweaking spacing at 4 a.m.", "More compute after dark",
                        "Collecting mysterious errors", "One last round of questions before bed"),
    "DAYLIGHT_CRAFTSMAN": ("Starting at 9:30 sharp", "Sticking with one model",
                           "Taking it all in during the day", "A full calendar"),
    "SOLO_COMPANION": ("One window for everything", "A favorite model",
                       "Doing the work yourself", "Traveling light"),
    "FLEET_COMMANDER": ("Seven helpers working at once", "Switching between tools",
                        "A full task list", "A server room at your command"),
    "TOKEN_FURNACE": ("A day of heavy computing", "Busy even with caching",
                      "Several tasks running at once", "Busiest on deadline day"),
    "CACHE_ARCHIVIST": ("Making the most of cache hits", "Rarely repeating a question",
                        "Keeping long conversations going", "Revisiting earlier projects"),
    "POLYGLOT_TINKERER": ("Five toolchains in parallel", "Starting more projects than you close",
                          "Trying every model", "A team of helpers"),
    "SPRINT_GHOST": ("Showing up near deadlines", "A few busy days", "A week of work in a day",
                     "Quiet between bursts"),
    "MARATHON_MONK": ("A hundred days in a row", "A little each day",
                      "A steady schedule", "Keeping earlier projects going"),
    "BUG_WHISPERER": ("Solving mysterious errors", "Half a screen of logs at a time",
                      "One fix and three new bugs", "Debugging after dark"),
    "SHIPPER": ("More doing than talking", "Shipping at any hour",
                "Always something in progress", "Getting it right the first time"),
    "MIDNIGHT_DIPLOMAT": ("Talking about life with AI at midnight", "Questions longer than the answers",
                          "Talking to one model", "Chatting until dawn"),
}
_AXIS_EN = {"深度": "Depth", "广度": "Breadth", "节律": "Rhythm", "自主": "Autonomy"}


def localized_labels(result: dict, language: str) -> dict:
    key = result.get("id")
    if key not in ARCHETYPE_NAMES:
        return result
    out = dict(result)
    if "name" in out:
        out["name"] = key.replace("_", " ").title() if language == "en" else ARCHETYPE_NAMES[key]
    for (zh, _), en in zip(_SUBTAG_POOLS[key], _SUBTAGS_EN[key], strict=True):
        if out.get("subtag") in (zh, "+ " + en):
            out["subtag"] = "+ " + en if language == "en" else zh
            break
    if isinstance(out.get("radar"), list):
        labels = _AXIS_EN if language == "en" else {en: zh for zh, en in _AXIS_EN.items()}
        out["radar"] = [dict(row, axis=labels.get(row["axis"], row["axis"]))
                        if isinstance(row, dict) and "axis" in row else row for row in out["radar"]]
    return out


def score_breakdown(feat: dict) -> list[dict]:
    """按契约 §7 的 12 条公式给特征向量打分，返回按「分数降序、同分按表序」排好的 [{id, score}]。

    分数统一截到 [0, 1]（公式里的 1-x 项理论上已经落在区间内，截断只为防浮点毛刺）。
    """
    rows = [{"id": arch_id, "score": _clamp01(ARCHETYPE_FORMULAS[arch_id](feat))} for arch_id in ARCHETYPE_ORDER]
    # 稳定排序 + 原始表序：同分时先出现的一律排前面（契约的平局规则）。
    rows.sort(key=lambda row: -row["score"])
    return rows


def _best(scores: Iterable[dict]) -> str:
    """从 [{id, score}] 里挑赢家：分数最高者，同分按 ARCHETYPE_ORDER 表序取第一个（绝不用随机兜底）。"""
    best_id = ARCHETYPE_ORDER[0]
    best_score = -1.0
    seen: dict[str, float] = {}
    for row in scores:
        arch_id = str(row.get("id") or "")
        if arch_id not in ARCHETYPE_NAMES:
            continue
        seen[arch_id] = _num(row.get("score"))
    for arch_id in ARCHETYPE_ORDER:  # 固定表序遍历 → 平局天然取第一个
        score = seen.get(arch_id)
        if score is None:
            continue
        if score > best_score:
            best_score = score
            best_id = arch_id
    return best_id


def sub_tag(arch_id: str, feat: dict) -> str:
    """从该型的副标签池里挑一条：次级特征最突出的那条（主判据标签加权 1.12），平局按池内顺序。"""
    pool = _SUBTAG_POOLS.get(arch_id)
    if not pool:
        return ""
    best_label = pool[0][0]
    best_value = -1.0
    for index, (label, pick) in enumerate(pool):
        value = _num(pick(feat))
        if index == 0:
            value *= SUBTAG_PRIMARY_BONUS
        if value > best_value:
            best_value = value
            best_label = label
    return best_label


def classify(census: dict) -> dict:
    """12 型判定：返回 {id, name, confidence, scores, subtag, radar}（契约 §5 的 `archetype` 形状）。

    口径：
      - 12 条公式严格照契约 §7；赢家 = 分数最高者，平局按表序取第一个；
      - confidence = top / sum(scores)，保留 3 位小数（分数全 0 时给 0.0，不除零）；
      - scores 是全部 12 型（降序、同分按表序），渲染侧可直接画条形；
      - radar 四轴固定：深度=volume、广度=breadth、节律=streak、自主=autonomy，值保留 3 位；
      - subtag 从该型副标签池按确定性规则挑，不做随机。
    """
    feat = features(census)
    scores = score_breakdown(feat)
    winner = _best(scores)
    total = sum(row["score"] for row in scores)
    top = next((row["score"] for row in scores if row["id"] == winner), 0.0)
    confidence = top / total if total > 0 else 0.0
    return {
        "id": winner,
        "name": ARCHETYPE_NAMES[winner],
        "confidence": round(confidence, 3),
        "scores": [{"id": row["id"], "score": round(row["score"], 3)} for row in scores],
        "subtag": sub_tag(winner, feat),
        "radar": [{"axis": axis, "value": round(_clamp01(feat[key]), 3)} for axis, key in RADAR_AXES],
    }


# --- 6 枚邮票：硬阈值判 unlocked；rarity 是硬编码的展示权重（数值越大越靠前，只用来排序与截断） ---
# 定档两条依据：
#   1) 稀缺度：解锁门槛越高越靠前。CENTURION（连肝 100 天）/ TOKEN_TITAN（全年 ≥10 亿 token）在真实盘面上最少见，
#      SUBAGENT_ARMY（分身占比 ≥50%）次之，POLYGLOT（4 款工具）与 NIGHT_SHIFT（夜间 20%）最普遍。
#   2) 含金量：数值型硬指标 > 单纯「装了几款工具」。缓存命中率是口径最稳的一维（同一个人换工具也不会虚高），
#      所以 CACHE_BURNER 排在 POLYGLOT 之前——否则多装两把工具的人会把「缓存命中 88%」这种真本事挤出展示位，
#      U04 金标（§11.2 要求 CACHE_BURNER / SUBAGENT_ARMY / CENTURION 三枚同时解锁且要露出来）也就守不住。
# TOKEN_TITAN 的门槛是 tokens.total ≥ 1e9，属于稀有档（0.86，仅次于 CENTURION），不会被当成「最容易解锁的那枚」。
BADGE_RARITY: dict[str, float] = {
    "CENTURION": 0.95,
    "TOKEN_TITAN": 0.86,
    "SUBAGENT_ARMY": 0.72,
    "CACHE_BURNER": 0.62,
    "POLYGLOT": 0.55,
    "NIGHT_SHIFT": 0.30,
}

BADGE_LABELS: dict[str, str] = {
    "CACHE_BURNER": "CACHE BURNER",
    "SUBAGENT_ARMY": "SUBAGENT ARMY",
    "NIGHT_SHIFT": "NIGHT SHIFT",
    "POLYGLOT": "POLYGLOT",
    "CENTURION": "CENTURION",
    "TOKEN_TITAN": "TOKEN TITAN",
}

# 硬阈值（契约 §7 的表，一个都不许动）。
CACHE_BURNER_MIN = 0.80
SUBAGENT_ARMY_MIN = 0.50
NIGHT_SHIFT_MIN = 0.20
POLYGLOT_MIN_AGENTS = 4
CENTURION_MIN_DAYS = 100
TOKEN_TITAN_MIN_TOKENS = 1e9


def _spawned_share(census: dict) -> float:
    """分身会话占比 = spawned / total（total 为 0 时给 0，绝不除零）。"""
    _, total = _session_counts(census)
    spawned = _num(_dig(census, "sessions", "spawned"))
    return spawned / total if total > 0 else 0.0


def _cache_desc(census: dict) -> str:
    """缓存命中 88%（真实 census 数值，取整到百分位整数）。"""
    return f"缓存命中 {_num(_dig(census, 'tokens', 'cache_hit_ratio')) * 100:.0f}%"


def _spawned_desc(census: dict) -> str:
    """分身跑了 1,370 个会话（千分位用真实会话数）。"""
    return f"分身跑了 {int(round(_num(_dig(census, 'sessions', 'spawned')))):,} 条对话"


def _night_desc(census: dict) -> str:
    """34% 的活儿在凌晨干。"""
    return f"{_num(_dig(census, 'activity', 'night_share')) * 100:.0f}% 的活儿在凌晨干"


def _agents_desc(census: dict) -> str:
    """同时驾驭 6 款 Agent。"""
    return f"同时驾驭 {_agent_count(census)} 款 Agent"


def _streak_desc(census: dict) -> str:
    """连续 101 天没断。"""
    return f"连续 {int(round(_num(_dig(census, 'activity', 'streak_days'))))} 天没断"


def _tokens_desc(census: dict) -> str:
    """一年 2.45B token。"""
    return f"一年 {human_tokens(int(round(_total_tokens(census))))} token"


# (id, 判定函数, 描述函数)——顺序固定，只影响同 rarity 时的稳定排序（另有 id 兜底）。
_BADGE_SPECS: tuple[tuple[str, Callable[[dict], bool], Callable[[dict], str]], ...] = (
    ("CACHE_BURNER", lambda c: _num(_dig(c, "tokens", "cache_hit_ratio")) >= CACHE_BURNER_MIN, _cache_desc),
    ("SUBAGENT_ARMY", lambda c: _spawned_share(c) >= SUBAGENT_ARMY_MIN, _spawned_desc),
    ("NIGHT_SHIFT", lambda c: _num(_dig(c, "activity", "night_share")) >= NIGHT_SHIFT_MIN, _night_desc),
    ("POLYGLOT", lambda c: _agent_count(c) >= POLYGLOT_MIN_AGENTS, _agents_desc),
    ("CENTURION", lambda c: _num(_dig(c, "activity", "streak_days")) >= CENTURION_MIN_DAYS, _streak_desc),
    ("TOKEN_TITAN", lambda c: _total_tokens(c) >= TOKEN_TITAN_MIN_TOKENS, _tokens_desc),
)


def badges(census: dict) -> list[dict]:
    """6 枚邮票按契约 §7 的硬阈值判 unlocked，只回已解锁的，按稀缺度（硬编码 rarity，越大越稀有）
    降序排，最多 4 枚。每枚 {id,label,desc,unlocked,rarity}，desc 里的数字用真实 census 数值拼。
    """
    unlocked: list[dict] = []
    for badge_id, is_unlocked, make_desc in _BADGE_SPECS:
        if not is_unlocked(census):
            continue
        unlocked.append({
            "id": badge_id,
            "label": BADGE_LABELS[badge_id],
            "desc": make_desc(census),
            "unlocked": True,
            "rarity": BADGE_RARITY[badge_id],
        })
    # 稀缺度降序；同稀缺度用 id 兜底，保证同一份 census 的输出顺序永远一致。
    unlocked.sort(key=lambda badge: (-badge["rarity"], badge["id"]))
    return unlocked[:MAX_BADGES]
