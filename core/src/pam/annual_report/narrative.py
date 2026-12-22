# 叙事层 v5.0（N-narrative）：census → 5 屏「说人话」文案骨架（P1–P5）+ 禁用词自检。
# 口径（CONTRACT-v4.2 §3 / §6.2）：
#   - 只有 5 屏：p1 年度 Token 账单 / p2 最常用的 Agent 与模型 / p3 时间节律 / p4 在折腾什么 / p5 收官海报，没有 p6；
#   - 输出的 JSON 是**渲染唯一认的形状**（键名固定，render 与 judge 都按它取）；
#     `billing` 是唯一的确定性账单视图（四维 / 比例 / 成本 / 可访问文本），`dropped` 是自检台账；
#   - 卡 1（p1）只讲三件事：**总 Token、读 / 写比例、折合官方 API 价**。缓存省下的钱（`cost.cache_savings_usd`）
#     不再上屏（§3.2）：它只在内部核算里用，画面上每多一个「省了多少」就把注意力从「你烧了多少」挪开一次；
#   - P5 的视角文案**归 angles.py**（§3.1）：本模块只负责把 angles.build 的结果塞进 p5，并在缺 angles 时给一份
#     最小兜底（称号 + 副标题 + 3 句锚定数字的句子），绝不在这里另写一套四皮肤文案；
#   - `call=None` 走确定性兜底：数字全部现取 census，经 human_tokens / human_usd / pct 统一格式化，
#     措辞写大白话（「今年你在 11 个 AI Agent 上一共烧了 114.73B Token」），不许出现键名与术语腔；
#   - 自检两道：① §3.2 禁用词黑名单（含「AI 分身」「热敏小票」「Bonjour」「损友锐评」「会话」…）
#     ② 任何 census 键名路径串（`tokens.`/`cost.`/`activity.`/`sessions.` 开头）。命中就把那一句换成兜底句
#     并记进 `dropped`。给模型写的文案还要过第三道：句中每个数字都得能在 census 找到出处（数字锚定）。
from __future__ import annotations

import copy
import json
import logging
import math
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Callable

from . import billing, localization
from .census import UNNAMED_PROJECT_LABEL
from .types import (PROJECT_IDENTITY_SCHEMA, census_language, human_tokens, human_usd, pct,
                    pct_auto, to_json)

log = logging.getLogger("pam.annual_report.narrative")

# 语言（只留 zh / en，不再有六档风格；语气位改由 angles 的四套视觉皮肤承担）
LANGS: tuple[str, ...] = ("zh", "en")
DEFAULT_LANG = "zh"

# 四套视觉皮肤（CONTRACT v4.2 §3.1）：angles.py 是唯一真相源，这里只做取值归一与兜底
ANGLES: tuple[str, ...] = ("diagnosis", "roast", "hype", "magazine")
DEFAULT_ANGLE = "magazine"

DEFAULT_BUDGET = 3500          # 切片总预算（token，按估算器口径）
CHARS_PER_TOKEN = 2.2          # 估算器：字符数 / 2.2
WORD_WEIGHT = 1.3              # 估算器：词数 × 1.3
QUOTE_CHARS = 120              # 用户原话截断长度（与 census.latest_night.text 口径一致）
MODEL_CAP = 5                  # 前 5 模型
PROJECT_CAP = 5                # 前 5 项目
KEYWORD_CAP = 8                # Top 8 词
QUOTE_CAP = 3                  # ≤3 条脱敏用户原话（v3.3 不再拿原话凑屏）
BADGE_CAP = 4                  # P4 标签一句话里最多 4 个
LABEL_CAP = 5                  # P4 标签卡（narrative.labels）最多 5 条
AGENT_CAP = 6                  # 切片里最多列 6 个 Agent
CHANNEL_CAP = 4                # 渠道四类固定
# P5 迷你数字底条：上限 = 契约 §3.1 里 P5 的 5 个主字段（Token / Session / 折合 API 价 / 活跃天数 / 最晚凌晨），
# 下限 = 4——底条一排 4 格是「一眼能读完」的宽度（模板按 478px 一排均分），再少一格就变成「缺了两项」。
# 两条都是**数量契约**，不是渲染参数：`MINI_STAT_CAP` 允许多给，`MINI_STAT_FLOOR` 不许少给。
MINI_STAT_CAP = 5
MINI_STAT_FLOOR = 4

# P3 首句「几乎没停过」的准入判据（P1-3 收口）：活跃 ≥120 天 **或** 最长连肝 ≥14 天，
# 才配这句夸张话；其余一律降级成「全年有 N 天在干活」。冷启动盘（全年只干 20 天、跨两个月）
# 过去也能打中夸张句，就是因为这里只看了「有没有起止月份」，没看「撑不撑得起这句话」。
P3_HEADLINE_MIN_ACTIVE_DAYS = 120
P3_HEADLINE_MIN_STREAK_DAYS = 14

# 切片段落的优先级（越靠前越保命）：预算不够时从这个顺序的尾部开始丢
_SECTION_PRIORITY: tuple[str, ...] = ("totals", "contrast", "share", "models", "projects",
                                     "rhythm", "keywords", "archetype", "quotes")

# 截断阶梯：(片段名, 新的上限)。只降不升，逐级试探，一够预算就停。
_LADDER: tuple[tuple[str, int], ...] = (
    ("quotes", 2), ("quotes", 1), ("quotes", 0),
    ("keywords", 6), ("keywords", 4), ("keywords", 2), ("keywords", 0),
    ("badges", 2), ("badges", 0),
    ("projects", 3), ("projects", 1), ("projects", 0),
    ("models", 3), ("models", 1), ("models", 0),
    ("agents", 3), ("agents", 1),
    ("channels", 2), ("channels", 0),
)

# §3.2 禁用词黑名单：出现即为 bug（评测会扫产物，也会扫这里的兜底文案本身）。
# 前 15 条是契约原文；之后几条是明确删掉的旧形状（Project A/B/C、某个凌晨的一次求助、radar、confidence），
# 最后一条是 v4.2 新增的五个词（旧的皮肤叫法与「会话」），一并挡掉，免得旧模板残留回来。
# 「会话」一律写 `Session` 或改写成人话（「对话」「场」）——它在产品文案里会让人以为在开会。
BANNED_TERMS: tuple[str, ...] = (
    "AI 分身", "数字分身", "热敏小票", "跨平台武器库", "武器库", "邮票", "指挥句式",  # annual-words: ignore 过滤表/反例必须列举这些词，否则模型不知道要避开
    "含估算来源", "含代理价", "置信度", "硅谷 VC", "VC 尽调", "深夜咨询师", "确诊病历体", "Bonjour",  # annual-words: ignore 过滤表/反例必须列举这些词，否则模型不知道要避开
    "某个凌晨的一次求助", "Project A", "Project B", "Project C",
    "radar", "confidence",
    "损友锐评", "离谱夸夸榜", "《人物》侧写", "年度确诊单", "会话",  # annual-words: ignore v4.2 §3.2 新增禁用词必须整份列举
)

# census 键名路径串（`tokens.total` 这种写法）：只挡「前缀 + 标识符」，
# 句末的 `sessions.` 后面跟空格不算（英文叙述里 "12 sessions. Then" 是正常句子）。
KEY_PATH_RE = re.compile(
    r"\b(?:tokens|cost|sessions|activity|scan|projects|keywords|archetype|models|agents|badges|channels|privacy)"
    r"\.[A-Za-z0-9_]+"
)

# 数字形状：$1,234.56 / 99.6% / 2.45B / 101 / 2026-12-10 里的三段数字都吃得下
_NUM_RE = re.compile(r"\$?\d+(?:,\d{3})*(?:\.\d+)?(?:[ ]*(?:[%％]|[KMB]))?")
# 卡 1 的省钱口径（§3.2）：`cost.cache_savings_usd` / `cost.raw_cost_usd` 不再上屏。
# 模型照着旧模板写「无缓存原价…缓存替你省下…」的那一句，在 scrub 里换掉（数字本身对得上 census，锚定拦不住它）。
_P1_SAVINGS_RE = re.compile(r"(?:省下|省了|节省|省钱|原价|无缓存|没缓存)")
_TOKEN_CLAIM_RE = re.compile(
    r"(?i)(?:\btokens?\b[^。.!?\n]{0,16}\d|"
    r"\d[\d,.]*\s*(?:(?:[kmb]|thousand|million|billion)\b|万|亿|千)?\s*(?:tokens?|词元)\b|"
    r"(?:缓存命中|cache hit)[^。.!?\n]{0,12}\d|"
    r"\d[\d,.]*\s*%[^。.!?\n]{0,8}(?:token|cache|模型|model)|"
    r"(?:token\s*占比|token\s*share))"
)
_COST_CLAIM_RE = re.compile(
    r"(?i)(?:\$\s*\d|\bUSD\s*\d|"
    r"(?:折合|api[ -]?价|api[ -]?rate|list price|无缓存原价|without cache|缓存省下|cache savings|"
    r"saved you|省下|原价)[^。.!?\n]{0,16}[\$]?\d)"
)
# P3 的夸张句（P1-3）：只有 `p3_headline_earned` 判据通过时才能上屏。
# 模型自己写回来这一句时由 scrub 兜住——数字与键名都干净，锚定拦不住它。
_P3_STOPPED_RE = re.compile(r"(?:几乎没停过|没停过|全年无休|barely stopped|never really stopped)")
_FALLBACK_SECRET = re.compile(
    r"(?:/Users/[\w.\-]+|/home/[\w.\-]+|[A-Za-z]:\\\\?[\w.\\\-]+)"          # 绝对路径
    r"|(?:sk-[A-Za-z0-9\-_]{8,}|ghp_[A-Za-z0-9]{8,}|AKIA[0-9A-Z]{8,})"      # 常见 Key 形状
    r"|(?:\b\d{16,19}\b)"                                                  # 卡号
    r"|(?:[\w.+\-]+@[\w\-]+\.[\w.\-]+)"                                    # 邮箱
)

# 语气档位的中文说明（兜底 P5 与 Prompt 里的 {{angle_hint}} 共用；angles.py 自己的副标题优先）。
# 这里**只描述写法**，不写皮肤名：四套皮肤名（及它们旧的中文叫法）不许出现在任何用户可见文本里（§3.1）。
_TONE_LABELS: dict[str, tuple[str, str]] = {
    "diagnosis": ("diagnosis", "门诊记录口吻"),
    "roast": ("roast", "老朋友口吻"),
    "hype": ("hype", "远征叙事口吻"),
    "magazine": ("magazine", "人物稿口吻"),
}


# ---------------------------------------------------------------- 估算器
def estimate_tokens(payload: Any) -> float:
    """切片体积估算：字符数 / 2.2 + 词数 × 1.3（字符串或任意 JSON 都能喂）。"""
    text = payload if isinstance(payload, str) else to_json(payload)
    return len(text) / CHARS_PER_TOKEN + len(text.split()) * WORD_WEIGHT


# ---------------------------------------------------------------- census 取值
def _at(census: dict, *path: str) -> Any:
    """按属性路径取 census 里的值；任一层缺失返回 None（不抛）。"""
    cur: Any = census
    for part in path:
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _num(census: dict, *path: str) -> float:
    """按属性路径取数值；缺失 / None / bool / 非数字一律当 0。"""
    v = _at(census, *path)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return 0.0
    return float(v)


def _int(census: dict, *path: str) -> int:
    """取整数口径：缺失当 0，浮点截断。"""
    return int(_num(census, *path))


def _list(census: dict, *path: str) -> list:
    """取列表口径：缺失 / 类型不对当空列表。"""
    v = _at(census, *path)
    return v if isinstance(v, list) else []


def _norm_lang(lang: str) -> str:
    """语言归一：只支持 zh / en，`en-US` / `EN` / `zh-CN` 按前缀归一，其它按 zh 处理。

    render.py 的 `_lang` 也认这个前缀口径；叙事层是显式 `lang` 的第一道闸，两边不能一个认 en-US
    一个把它打回中文，否则同一份报告的数据层与模板层会说两种语言。
    """
    s = str(lang or "").strip().lower().replace("_", "-")
    if s in LANGS:
        return s
    if s.startswith("en-"):
        return "en"
    if s.startswith("zh-"):
        return "zh"
    return DEFAULT_LANG


def _census_in_lang(census: dict, lang: str) -> dict:
    """给 badges / angles 的 census 副本：只把目标语言放进副本，绝不改调用者传进来的那份。

    全组约定 RPC 在 generate / reangle 把 `census["language"]` 定成本次目标语言，badges 与 angles
    都按它出标签 / P5 文案。叙事层还多一条：函数显式传进来的 `lang` 优先于 census 里可能过期的值
    （reangle 复用落盘 census 时尤其明显）。这里用浅拷贝是因为只替换顶层 `language`；嵌套的项目名、
    用户原话等素材原样共享，一个字都不翻译。
    """
    data = dict(census) if isinstance(census, dict) else {}
    data["language"] = _norm_lang(lang)
    return data


def _norm_angle(angle: Any) -> str:
    """视角名归一：不认识的一律归到 magazine（angles 端可能传任意字符串进来）。"""
    s = str(angle or "").strip().lower()
    if s in ANGLES:
        return s
    if s:
        log.debug("未知视角 %r，按 %s 处理", angle, DEFAULT_ANGLE)
    return DEFAULT_ANGLE


def _billing_view(census: dict, lang: str) -> dict[str, Any]:
    """唯一账单事实入口：叙事 / 切片都从这里取数字，不再各自读 tokens/cost 再拼。"""
    data = census if isinstance(census, dict) else {}
    return billing.present(data.get("tokens"), data.get("cost"), lang=lang, year=data.get("year"))


def _bill_flags(census: dict) -> dict[str, bool]:
    """Token 可用性与金额可用性分开取；两者不互相替代。"""
    data = census if isinstance(census, dict) else {}
    return billing.bill_flags(data.get("tokens"), data.get("cost"))


def _ratio_display_map(view: dict[str, Any], token_available: bool) -> dict[str, str]:
    """统一展示串优先取 billing.present；旧形状视图缺字段时按同一精度规则补齐。"""
    raw = view.get("ratio_display") if isinstance(view.get("ratio_display"), dict) else {}
    out: dict[str, str] = {}
    ratios = view.get("ratios") if isinstance(view.get("ratios"), dict) else {}
    total = view.get("total") if isinstance(view.get("total"), dict) else {}
    explicit_display = isinstance(view.get("ratio_display"), dict) or isinstance(view.get("ratio_specs"), dict)
    has_denominator = bool(total.get("available")) and isinstance(total.get("value"), (int, float)) \
        and not isinstance(total.get("value"), bool) and float(total.get("value") or 0) > 0
    for key in ("input_ratio", "output_ratio", "cache_hit_ratio",
                "new_input_ratio", "read_ratio", "write_ratio"):
        shown = str(raw.get(key) or "").strip()
        if not shown and not explicit_display and token_available and has_denominator:
            value = ratios.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                shown = pct_auto(value)
        out[key] = shown
    return out


def _output_ratio_spec(tokens: Any = None, *, view: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """P1 输出占比的唯一展示 / 校验规格：同一整数分子分母、同一规范展示串与精度。"""
    if isinstance(view, dict):
        specs = view.get("ratio_specs") if isinstance(view.get("ratio_specs"), dict) else {}
        spec = specs.get("output_ratio")
        if isinstance(spec, dict) and spec.get("available") and spec.get("display"):
            return dict(spec)
        if isinstance(view.get("ratio_specs"), dict) or isinstance(view.get("ratio_display"), dict):
            return None
        ratios = view.get("ratios") if isinstance(view.get("ratios"), dict) else {}
        ratio = ratios.get("output_ratio")
        if (view.get("available") is True and isinstance(ratio, (int, float))
                and not isinstance(ratio, bool) and math.isfinite(float(ratio))):
            display = pct_auto(float(ratio))
            if display:
                digits = len(display[:-1].split(".", 1)[1]) if "." in display else 0
                return {"available": True, "numerator": None, "denominator": None,
                        "ratio": float(ratio), "display": display, "digits": digits}
        return None
    specs = billing.ratio_specs(tokens)
    spec = specs.get("output_ratio")
    return dict(spec) if isinstance(spec, dict) and spec.get("available") and spec.get("display") else None


def _shares_available_view(view: dict[str, Any]) -> bool:
    """模型 / Agent 的份额只在完整账单且全年总量可用时才算事实；未计价同样不给背书。"""
    if not isinstance(view, dict):
        return False
    cost = view.get("cost") if isinstance(view.get("cost"), dict) else {}
    return (view.get("available") is True
            and bool((view.get("total") or {}).get("available"))
            and str(cost.get("status") or "") != "unpriced"
            and int(cost.get("unpriced_tokens") or 0) == 0)


def _shares_available(census: dict) -> bool:
    """当前 census 的模型 / Agent 份额是否有完整账单口径支撑。"""
    return _shares_available_view(_billing_view(census, census_language(census)))


def _clean_quote(text: str) -> str:
    """用户原话二次脱敏：census 侧已过 privacy.clean，这里再走一遍并截断到 120 字。"""
    raw = str(text or "").strip()
    if not raw:
        return ""
    try:
        from .privacy import clean  # 延迟 import：narrative 不该在 import 期依赖隐私层
    except ImportError:
        log.debug("privacy 未落地，用户原话只用本地兜底规则遮路径与密钥形状")
        cleaned = _FALLBACK_SECRET.sub("[已隐去]", raw)
    else:
        cleaned = clean(raw)
    return str(cleaned or "").strip()[:QUOTE_CHARS]


def _thousands(n: float) -> str:
    """1,394 / 6,954：Session 数这类计数保留千分位（比 1.4K 更好核对）。"""
    return f"{int(round(n)):,}"


# ---------------------------------------------------------------- 切片（喂模型的唯一事实源）
def _quotes(census: dict) -> list[str]:
    """≤3 条脱敏用户原话：上游给了 quotes 就吃，另外把凌晨那条挂上（v3.3 只当线索，不上大字号）。"""
    out: list[str] = []
    for item in _list(census, "quotes")[:QUOTE_CAP]:
        text = _clean_quote(item if isinstance(item, str) else "")
        if text:
            out.append(text)
    latest = _at(census, "activity", "latest_night")
    if isinstance(latest, dict):
        text = _clean_quote(str(latest.get("text") or ""))
        if text and text not in out:
            out.append(text)
    return out[:QUOTE_CAP]


def _peak_hour(census: dict) -> int:
    """节律第 7 个数字：hourly 里最忙的那个小时（全 0 或没数据给 0）。"""
    hourly = _list(census, "activity", "hourly")
    best, best_v = 0, 0.0
    for hour, value in enumerate(hourly):
        v = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0
        if v > best_v:
            best, best_v = hour, v
    return best


def _projects_unnamed(census: dict) -> bool:
    """项目位是不是只剩聚合行（G2 盘面）：`projects.top` 只有 `unnamed: true` 的行、具名项目 0 个。

    这种盘面**不许**再写出 `{"count": 0, "top": [...]}` 这种自相矛盾的段：同一个结构里既说「0 个项目」
    又把那一行当项目展示，模型只能照着其中一个编。展示名只有一个来源（`census.UNNAMED_PROJECT_LABEL`），
    本模块不另写文案，模板读 `projects.top[].unnamed_label` 落盘后的那句。
    """
    rows = [row for row in _list(census, "projects", "top") if isinstance(row, dict)]
    return _int(census, "projects", "count") <= 0 and any(row.get("unnamed") for row in rows)


def _render_sections(census: dict, caps: dict[str, int]) -> dict[str, Any]:
    """按当前上限渲染全部切片段落；顺序即优先级（dict 保序）。空段落直接不出现。"""
    sections: dict[str, Any] = {}
    empty = bool(census.get("empty"))
    projects_unnamed = _projects_unnamed(census)
    view = _billing_view(census, census_language(census))
    total_available = bool(view.get("available") is True and (view.get("total") or {}).get("available"))
    ratio_display = _ratio_display_map(view, total_available)
    shares_available = _shares_available_view(view)
    totals_section = {
        "year": _int(census, "year"),
        "sessions_total": _int(census, "sessions", "total"),
        "sessions_human": _int(census, "sessions", "human"),
        "sessions_spawned": _int(census, "sessions", "spawned"),
        "agents_count": len(_list(census, "agents")),
        "projects_count": _int(census, "projects", "count"),
        "days_active": _int(census, "activity", "days_active"),
        "empty": empty,
    }
    if total_available:
        tokens_total = int(view["total"]["value"] or 0)
        totals_section["tokens_total"] = tokens_total
        totals_section["tokens_human"] = human_tokens(tokens_total)
    sections["totals"] = totals_section
    if projects_unnamed:
        # G2 盘面：**不给**「项目数」这个数（它的值是 0，模型照抄一句就是「0 个项目」，跟项目段里的聚合行打架）。
        # 项目口径只由 `sections.projects` 的 `unnamed` / `unnamed_label` 表达。
        sections["totals"].pop("projects_count", None)

    # 反差与钱：全部来自同一份 billing 视图（不完整时不输出伪精确比率 / 金额）。
    cost_view = view.get("cost") if isinstance(view.get("cost"), dict) else {}
    cost_ok = cost_view.get("available") is True
    rows_view = view.get("rows") if isinstance(view.get("rows"), list) else []
    if total_available:
        billing_rows = [f"{row.get('label')}: {row.get('compact')}"
                        for row in rows_view if isinstance(row, dict)]
    else:
        billing_rows = []
        for row in rows_view:
            if not isinstance(row, dict):
                continue
            label = str(row.get("label") or "").strip()
            status = str(row.get("status_text") or row.get("status") or "").strip()
            if label and status:
                billing_rows.append(f"{label}: {status}")
    sections["contrast"] = {
        "input_ratio_pct": ratio_display.get("input_ratio", ""),
        "output_ratio_pct": ratio_display.get("output_ratio", ""),
        "cache_hit_pct": ratio_display.get("cache_hit_ratio", ""),
        "cost_usd": str(cost_view.get("display") or "") if cost_ok else "",
        "cache_savings_usd": str((cost_view.get("cache_savings") or {}).get("display") or "") if cost_ok else "",
        "raw_cost_usd": str((cost_view.get("raw_cost") or {}).get("display") or "") if cost_ok else "",
        "billing_status": str(view.get("status") or ""),
        "billing_rows": billing_rows,
        "billing_note": str(view.get("note") or ""),
    }

    raw_tokens_total = _num(census, "tokens", "total")
    agent_share_denominator = (("tokens.total" if raw_tokens_total > 0 else "sessions.total")
                               if shares_available else "")
    by_agent = []
    for agent in _list(census, "agents")[:caps["agents"]]:
        if not isinstance(agent, dict):
            continue
        by_agent.append({"name": str(agent.get("name") or agent.get("id") or ""),
                         "share_pct": pct(float(agent.get("share") or 0)) if shares_available else "",
                         "share_denominator": agent_share_denominator,
                         "sessions": int(agent.get("sessions") or 0)})
    by_channel = []
    for channel in _list(census, "channels")[:caps["channels"]]:
        if not isinstance(channel, dict):
            continue
        by_channel.append({"id": str(channel.get("id") or ""),
                           "share_pct": pct(float(channel.get("share") or 0))
                           if shares_available else ""})
    if by_agent or by_channel:
        sections["share"] = {"by_agent": by_agent, "by_channel": by_channel}

    top_models = []
    for model in _list(census, "models")[:caps["models"]]:
        if not isinstance(model, dict):
            continue
        top_models.append({"name": str(model.get("name") or model.get("id") or ""),
                           "share_pct": pct(float(model.get("share") or 0)) if shares_available else "",
                           "share_denominator": "tokens.total" if shares_available else "",
                           "sessions": int(model.get("sessions") or 0)})
    if top_models:
        sections["models"] = top_models

    top_projects = []
    for project in _list(census, "projects", "top")[:caps["projects"]]:
        if not isinstance(project, dict):
            continue
        top_projects.append({"name": str(project.get("name") or ""),
                             "sessions": int(project.get("sessions") or 0)})
    if top_projects:
        if projects_unnamed:
            # G2 盘面（具名项目 0 个、只有聚合行）：段里**不出现 count**，只留一个口径键 + 唯一展示名。
            # 写 `{"count": 0, "top": [...]}` 会同时说「0 个项目」和「这是你的项目」，模型只能二选一编。
            sections["projects"] = {"unnamed": True, "unnamed_label": UNNAMED_PROJECT_LABEL,
                                    "top": top_projects}
        else:
            sections["projects"] = {"count": _int(census, "projects", "count"), "top": top_projects}

    busiest = _at(census, "activity", "busiest_day")
    latest = _at(census, "activity", "latest_night")
    rhythm = {
        # 完整账单才给单日精确 Token；不可用时整键省略，不传伪零。
        "days_active": _int(census, "activity", "days_active"),
        "streak_days": _int(census, "activity", "streak_days"),
        "night_share": round(_num(census, "activity", "night_share"), 4),
        "longest_session_minutes": _int(census, "activity", "longest_session_minutes"),
        "busiest_day_turns": int(_num(census, "activity", "busiest_day", "turns")),
        "peak_hour": _peak_hour(census),
        "first_day": str(_at(census, "activity", "first_day") or ""),
        "last_day": str(_at(census, "activity", "last_day") or ""),
        "busiest_day": str(busiest.get("date") or "") if isinstance(busiest, dict) else "",
        "latest_night": ({"local_time": str(latest.get("local_time") or ""),
                          "project": str(latest.get("project") or "")} if isinstance(latest, dict) else None),
    }
    if total_available:
        rhythm["busiest_day_tokens"] = int(_num(census, "activity", "busiest_day", "tokens"))
    sections["rhythm"] = rhythm

    words = []
    for item in _list(census, "keywords", "top")[:caps["keywords"]]:
        if isinstance(item, dict) and item.get("word"):
            words.append({"word": str(item["word"]), "count": int(item.get("count") or 0)})
    if words:
        sections["keywords"] = words

    archetype = _at(census, "archetype")
    if isinstance(archetype, dict) and archetype:
        # 切片必须用本轮重算出的标签；落盘 census 里可能留着旧口径的描述，不能送进提示词。
        badge_rows = _labels_raw(census, census_language(census))
        badges = []
        for badge in [b for b in badge_rows
                      if isinstance(b, dict) and b.get("unlocked", True)][:caps["badges"]]:
            badges.append({"label": str(badge.get("label") or badge.get("id") or ""),
                           "desc": str(badge.get("desc") or "")})
        sections["archetype"] = {"id": str(archetype.get("id") or ""),
                                 "name": str(archetype.get("name") or ""),
                                 "subtag": str(archetype.get("subtag") or ""),
                                 "badges": badges}

    quotes = _quotes(census)[:caps["quotes"]]
    if quotes:
        sections["quotes"] = quotes
    return sections


def slices(census: dict, budget: int = DEFAULT_BUDGET) -> dict:
    """把 census 切成给模型的「事实切片」，总量按估算器控制在 budget 以内。

    预算不够时按 _LADDER 逐级截断，再不够就从 _SECTION_PRIORITY 的尾部整段丢，totals 永远保留。
    返回的 `meta` 带 `estimated_tokens` / `truncated`，方便单测与评测对账。
    """
    census = census if isinstance(census, dict) else {}
    limit = max(200, int(budget))
    caps = {"quotes": QUOTE_CAP, "keywords": KEYWORD_CAP, "badges": BADGE_CAP,
            "projects": PROJECT_CAP, "models": MODEL_CAP, "agents": AGENT_CAP, "channels": CHANNEL_CAP}
    sections = _render_sections(census, caps)
    estimated = estimate_tokens(to_json(sections))
    truncated: list[str] = []

    for name, cap in _LADDER:
        if estimated <= limit:
            break
        if caps.get(name, -1) <= cap:
            continue
        caps[name] = cap
        sections = _render_sections(census, caps)
        estimated = estimate_tokens(to_json(sections))
        truncated.append(f"{name}→{cap}")

    for name in reversed(_SECTION_PRIORITY):
        if estimated <= limit:
            break
        if name in sections and name != "totals":
            sections.pop(name)
            estimated = estimate_tokens(to_json(sections))
            truncated.append(f"drop:{name}")

    out: dict[str, Any] = dict(sections)
    out["meta"] = {"schema": "pam.annual_report.slices/1", "budget": limit,
                   "estimated_tokens": round(estimated, 1), "truncated": truncated,
                   "empty": bool(census.get("empty"))}
    return out


# ---------------------------------------------------------------- 事实字典（五屏文案的唯一数字来源）
def _top_two(items: list) -> list[dict]:
    """按会话数（没有会话数就按 token）取前两条 Agent / 模型记录，坏条目直接跳过。"""
    rows = [item for item in items if isinstance(item, dict)]
    rows.sort(key=lambda r: (float(r.get("sessions") or 0), float(r.get("tokens") or 0)), reverse=True)
    return rows


def _month_of(day: Any) -> int:
    """'2026-02-11' → 2；取不到给 0。"""
    text = str(day or "")
    match = re.match(r"^\d{4}-(\d{1,2})-\d{1,2}$", text)
    return int(match.group(1)) if match else 0


def _day_of(day: Any) -> int:
    """'2026-12-14' → 14；取不到给 0。"""
    text = str(day or "")
    match = re.match(r"^\d{4}-\d{1,2}-(\d{1,2})$", text)
    return int(match.group(1)) if match else 0


def _join_busiest_date(day: Any, lang: str) -> str:
    """最忙那天写成给人看的日期：中文「12 月 14 日」，英文按 ISO 写；取不到给空串。"""
    month, date = _month_of(day), _day_of(day)
    if not month or not date:
        return ""
    return f"{month} 月 {date} 日" if lang == "zh" else str(day)


def _facts(census: dict, lang: str) -> dict[str, str]:
    """把 census 折成五屏文案要用的字符串事实：数字只在这里格式化一次，所以五屏数字天然一致。

    零值一律给空串（契约 §0.2 零值隐藏），调用方用 `_join` 拼，空串自然不出现在句子里。
    **不再提供「缓存省下多少钱」**（§3.2）：卡 1 只讲总 Token / 读与写的比例 / 折合官方 API 价，
    缓存省下的钱留在 census 与内部核算里，任何一句兜底文案都取不到它，也就漏不到屏上。
    """
    view = _billing_view(census, lang)
    ratios = view.get("ratios") if isinstance(view.get("ratios"), dict) else {}
    ratio_display = _ratio_display_map(view, bool(view.get("available") is True
                                                 and (view.get("total") or {}).get("available")))
    cost_view = view.get("cost") if isinstance(view.get("cost"), dict) else {}
    total_view = view.get("total") if isinstance(view.get("total"), dict) else {}
    token_available = bool(view.get("available") is True and total_view.get("available") is True)
    cost_available = bool(cost_view.get("available") is True)
    total_tokens = float(view.get("total", {}).get("value") or 0) if token_available else 0.0
    input_ratio = float(ratios.get("input_ratio") or 0.0) if ratios else 0.0
    cache_ratio = float(ratios.get("cache_hit_ratio") or 0.0) if ratios else 0.0
    output_pct = ratio_display.get("output_ratio", "") if token_available else ""
    input_pct = ratio_display.get("input_ratio", "") if token_available and input_ratio > 0 else ""
    cache_pct = ratio_display.get("cache_hit_ratio", "") if token_available and cache_ratio > 0 else ""
    ratios_available = bool(output_pct)
    output_row = next((row for row in view.get("rows") or []
                       if isinstance(row, dict) and row.get("id") == "output"), {})
    output_state = ""
    if (not ratios_available and not census.get("empty")
            and str(view.get("status") or "") != "empty"):
        if output_row.get("reported"):
            output_state = "reported"
        elif str(output_row.get("status") or "") == "missing":
            output_state = "missing"
        else:
            output_state = "incomplete"
    usd_text = ""
    known_cost = cost_view.get("known_subtotal")
    full_cost = (cost_available
                 and cost_view.get("amount") is not None
                 and known_cost is not None and float(known_cost) > 0)
    if full_cost:
        shown = str(cost_view.get("display") or "").strip()
        usd_text = shown if shown and shown != "—" else ""
    night_ratio = _num(census, "activity", "night_share")
    # 项目口径（G2）：只剩聚合行时不再给「几个项目」这个数（给了就是 0，句子会自相矛盾），
    # 换成唯一展示名 `project_label`，P4 首句因此掉到不带计数的 `p4.headline_plain`。
    projects_unnamed = _projects_unnamed(census)

    agents = _top_two(_list(census, "agents"))
    models = _top_two(_list(census, "models"))
    busiest = _at(census, "activity", "busiest_day")
    busiest_sessions_raw = _num(census, "activity", "busiest_day", "sessions")
    latest = _at(census, "activity", "latest_night")
    first_day = str(_at(census, "activity", "first_day") or "")
    last_day = str(_at(census, "activity", "last_day") or "")

    def agent_name(index: int) -> str:
        if len(agents) <= index:
            return ""
        return str(agents[index].get("name") or agents[index].get("id") or "")

    def model_name(index: int) -> str:
        if len(models) <= index:
            return ""
        return str(models[index].get("name") or models[index].get("id") or "")

    return {
        "year": str(_int(census, "year")),
        "tokens": human_tokens(total_tokens) if total_tokens else "",
        "agents": str(len(_list(census, "agents"))) if _list(census, "agents") else "",
        # 比率来自 billing.present 的统一展示串；真实零输出保留 "0.00%"，缺分母则整串为空。
        "input_pct": input_pct,
        "cache_pct": cache_pct,
        "output_pct": output_pct,
        "output_state": output_state,
        "usd": usd_text,
        "agent1": agent_name(0),
        "agent2": agent_name(1),
        "agent1_sessions": _thousands(agents[0].get("sessions") or 0) if agents else "",
        "agent2_sessions": _thousands(agents[1].get("sessions") or 0) if len(agents) > 1 else "",
        "agent1_share": pct(float(agents[0].get("share") or 0), 0)
        if _shares_available_view(view) and agents and float(agents[0].get("share") or 0) else "",
        "model1": model_name(0),
        "model2": model_name(1),
        "model1_sessions": _thousands(models[0].get("sessions") or 0)
        if models and int(models[0].get("sessions") or 0) > 0 else "",
        "model2_sessions": _thousands(models[1].get("sessions") or 0)
        if len(models) > 1 and int(models[1].get("sessions") or 0) > 0 else "",
        # 模型数量（不只是前两名）：底条替补要用「模型 N 款」这种指得到 projects/agents 同类口径的数
        "models": str(len(_list(census, "models"))) if _list(census, "models") else "",
        "model1_pct": pct(float(models[0].get("share") or 0), 0)
        if _shares_available_view(view) and models and float(models[0].get("share") or 0) else "",
        "model2_pct": pct(float(models[1].get("share") or 0), 0)
        if _shares_available_view(view) and len(models) > 1 and float(models[1].get("share") or 0) else "",
        "days": str(_int(census, "activity", "days_active")) if _int(census, "activity", "days_active") else "",
        "streak": str(_int(census, "activity", "streak_days")) if _int(census, "activity", "streak_days") else "",
        "month_from": str(_month_of(first_day)) if _month_of(first_day) else "",
        "month_to": str(_month_of(last_day)) if _month_of(last_day) else "",
        # 日期写人话：中文「12 月 14 日」，英文保留 ISO 串（都比 2026-12-14 更像给人看的）
        "busiest_date": (_join_busiest_date(busiest.get("date") if isinstance(busiest, dict) else "", lang)),
        "busiest_tokens": human_tokens(_num(census, "activity", "busiest_day", "tokens"))
        if token_available and _num(census, "activity", "busiest_day", "tokens") else "",
        "busiest_sessions": _thousands(busiest_sessions_raw) if busiest_sessions_raw > 0 else "",
        "night_pct": pct(night_ratio) if night_ratio else "",
        "latest_time": str(latest.get("local_time") or "") if isinstance(latest, dict) else "",
        "latest_project": str(latest.get("project") or "") if isinstance(latest, dict) else "",
        "projects": ("" if projects_unnamed
                     else str(_int(census, "projects", "count")) if _int(census, "projects", "count") else ""),
        "project_label": UNNAMED_PROJECT_LABEL if projects_unnamed else "",
        "sessions_total": _thousands(_num(census, "sessions", "total")) if _num(census, "sessions", "total") else "",
        "empty": "true" if census.get("empty") else "false",
        "bill_tokens_available": "true" if token_available else "",
        "bill_cost_available": "true" if cost_available else "",
    }


def _join(*parts: Any, lang: str) -> str:
    """把非空片段拼成一句话：中文用「，」，英文用 ", "；全空返回空串（零值隐藏的落地点）。"""
    sep = "，" if lang == "zh" else ", "
    return sep.join(str(p).strip() for p in parts if str(p or "").strip())


# ---------------------------------------------------------------- 兜底文案模板（说人话）
# 槽位名与输出 JSON 一一对应；模板里的占位符全部来自 _facts，所以不可能出现 census 以外的数字。
# 变体按键名登记，`_fallback_text(slot, field, facts, lang)` 负责选模板并在片段缺失时降级。
_ZH: dict[str, dict[str, str]] = {
    "p1.headline": "{year}，你在 {agents} 个 AI Agent 上一共烧了 {tokens} Token",
    "p1.headline_one_agent": "{year}，你在一个 AI Agent 上烧了 {tokens} Token",
    "p1.input_line": "{input_pct} 都在读上下文，其中 {cache_pct} 命中缓存",
    "p1.input_line_no_cache": "{input_pct} 都在读上下文",
    "p1.output_line": "真正写出来的只有 {output_pct}",
    "p1.output_line_reported_partial": "输出已上报，因账单不完整，暂无法计算占比。",
    "p1.output_line_missing": "输出未上报，暂无法计算占比。",
    "p1.output_line_incomplete": "输出未完整上报，暂无法计算占比。",
    # 卡 1 的第三句只报「折合官方 API 价」（§3.2：缓存省下的钱不再上屏）
    "p1.bill_note": "折合官方 API 价约 {usd}",
    "p2.headline": "今年最常用的是 {agent1} 与 {agent2}",
    "p2.headline_one_agent": "今年只用过 {agent1}",
    "p2.agent_note": "{agent1} 跑了 {agent1_sessions} 个对话，{agent2} 跑了 {agent2_sessions} 个",
    "p2.agent_note_one": "{agent1} 跑了 {agent1_sessions} 个对话",
    "p2.model_note": "{model1} 用于 {sessions_total} 个对话中的 {model1_sessions} 个，{model2} 用于 {sessions_total} 个对话中的 {model2_sessions} 个",
    "p2.model_note_one": "{model1} 用于 {sessions_total} 个对话中的 {model1_sessions} 个",
    "p2.model_note_counts": "{model1} 用于 {model1_sessions} 个对话，{model2} 用于 {model2_sessions} 个对话",
    "p2.model_note_one_counts": "{model1} 用于 {model1_sessions} 个对话",
    "p3.headline": "{month_from} 月到 {month_to} 月几乎没停过",
    "p3.headline_days": "全年有 {days} 天在干活",
    "p3.busiest_note": "最狠的一天是 {busiest_date}，一天烧了 {busiest_tokens} Token，连着 {streak} 天没断",
    "p3.busiest_note_nostreak": "最狠的一天是 {busiest_date}，一天烧了 {busiest_tokens} Token",
    "p3.busiest_note_date_sessions_streak": "{busiest_date}有记录。当天有 {busiest_sessions} 个对话。全年最长连着 {streak} 天没断。",
    "p3.busiest_note_date_streak": "{busiest_date}有记录。全年最长连着 {streak} 天没断。",
    "p3.busiest_note_date_sessions": "{busiest_date}有记录。当天有 {busiest_sessions} 个对话。",
    "p3.busiest_note_date": "{busiest_date}有记录。",
    "p3.busiest_note_streak": "全年最长连着 {streak} 天没断。",
    "p3.late_note": "最晚的一条记录是 {latest_time}，人还在 {latest_project}，凌晨占了 {night_pct}",
    "p3.late_note_time": "最晚的一条记录是 {latest_time}，人还在 {latest_project}",
    "p3.late_note_night": "凌晨占了 {night_pct}",
    "p3.late_note_none": "全年没有留下凌晨的记录",
    "p4.headline": "今年在折腾 {projects} 个项目",
    "p4.headline_plain": "今年在折腾什么",
    # 空态：只说实话，一个数字都不编
    "empty.p1.headline": "今年还没有对话记录，这份账单先空着",
    "empty.p2.headline": "今年还没有用过任何 AI Agent",
    "empty.p3.headline": "还没留下时间记录",
    "empty.p4.headline": "今年在折腾什么",
}

_EN: dict[str, dict[str, str]] = {
    "p1.headline": "{year}: you burned {tokens} tokens across {agents} AI agents",
    "p1.headline_one_agent": "{year}: you burned {tokens} tokens on a single AI agent",
    "p1.input_line": "{input_pct} of it was reading context, and {cache_pct} of that hit cache",
    "p1.input_line_no_cache": "{input_pct} of it was reading context",
    "p1.output_line": "Only {output_pct} actually got written out",
    "p1.output_line_reported_partial": "Output was reported, but the bill is incomplete, so the output share cannot be calculated yet.",
    "p1.output_line_missing": "Output was not reported, so the output share cannot be calculated yet.",
    "p1.output_line_incomplete": "Output was not fully reported, so the output share cannot be calculated yet.",
    "p1.bill_note": "At official API rates that is about {usd}",
    "p2.headline": "{agent1} and {agent2} did most of the work this year",
    "p2.headline_one_agent": "{agent1} was the only agent you used this year",
    "p2.agent_note": "{agent1} ran {agent1_sessions} sessions and {agent2} ran {agent2_sessions}",
    "p2.agent_note_one": "{agent1} ran {agent1_sessions} sessions",
    "p2.model_note": "{model1} was used in {model1_sessions} of {sessions_total} sessions, and {model2} was used in {model2_sessions} of {sessions_total} sessions",
    "p2.model_note_one": "{model1} was used in {model1_sessions} of {sessions_total} sessions",
    "p2.model_note_counts": "{model1} was used in {model1_sessions} sessions, and {model2} was used in {model2_sessions} sessions",
    "p2.model_note_one_counts": "{model1} was used in {model1_sessions} sessions",
    "p3.headline": "From month {month_from} to month {month_to} you barely stopped",
    "p3.headline_days": "You were active on {days} days this year",
    "p3.busiest_note": "The heaviest day was {busiest_date}: {busiest_tokens} tokens, {streak} days into an unbroken run",
    "p3.busiest_note_nostreak": "The heaviest day was {busiest_date}: {busiest_tokens} tokens",
    "p3.busiest_note_date_sessions_streak": "There are records on {busiest_date}. That day had {busiest_sessions} sessions. The longest streak this year was {streak} days.",
    "p3.busiest_note_date_streak": "There are records on {busiest_date}. The longest streak this year was {streak} days.",
    "p3.busiest_note_date_sessions": "There are records on {busiest_date}. That day had {busiest_sessions} sessions.",
    "p3.busiest_note_date": "There are records on {busiest_date}.",
    "p3.busiest_note_streak": "The longest streak this year was {streak} days.",
    "p3.late_note": "The latest record is {latest_time}, still in {latest_project}; {night_pct} of it happened after midnight",
    "p3.late_note_time": "The latest record is {latest_time}, still in {latest_project}",
    "p3.late_note_night": "{night_pct} of it happened after midnight",
    "p3.late_note_none": "No late-night records this year",
    "p4.headline": "You were building {projects} projects this year",
    "p4.headline_plain": "What you were building this year",
    "empty.p1.headline": "No sessions this year, so the bill stays blank",
    "empty.p2.headline": "No AI agent was used this year",
    "empty.p3.headline": "No timeline to show yet",
    "empty.p4.headline": "What you were building this year",
}

_TEMPLATES: dict[str, dict[str, dict[str, str]]] = {"zh": _ZH, "en": _EN}


# ---------------------------------------------------------------- P3 首句准入判据（P1-3 收口）
def _as_int(value: Any) -> int:
    """census 数字或 facts 里的数字串（"320" / "1,234 天" / "" / None）读成整数；读不出当 0。"""
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, (int, float)):
        return int(value) if math.isfinite(float(value)) else 0
    match = re.match(r"-?\d+", str(value).strip().replace(",", ""))
    return int(match.group(0)) if match else 0


def p3_headline_earned(active_days: Any, streak_days: Any) -> bool:
    """够不够格说「几乎没停过」：活跃 ≥120 天 **或** 最长连肝 ≥14 天，任一满足即可。

    口径就是 census 的 `activity.days_active` / `activity.streak_days`；缺失 / 非数字当 0，
    也就是「不够格」——空盘与极稀疏盘面因此永远走降级句，不会冒出「几乎没停过」。
    """
    return (_as_int(active_days) >= P3_HEADLINE_MIN_ACTIVE_DAYS
            or _as_int(streak_days) >= P3_HEADLINE_MIN_STREAK_DAYS)


def p3_headline_earned_from_census(census: dict) -> bool:
    """判据的 census 入口（`p3_headline_earned` 的唯一数据来源）。"""
    census = census if isinstance(census, dict) else {}
    return p3_headline_earned(_int(census, "activity", "days_active"),
                              _int(census, "activity", "streak_days"))


def p3_headline_candidates(census: dict | None, facts: dict[str, str]) -> tuple[str, ...]:
    """P3 首句的候选模板顺序——全模块唯一的「够不够格」判断点。

    够格（且起止月份齐全）才把 `p3.headline`（「几乎没停过」）放第一位；不够格时**只留**降级句
    `p3.headline_days`，不再把它排成第二备选：旧路径一凑不齐 `{days}` 就顺着备选把夸张句捡回来，
    冷启动盘（20 天、跨两个月）的实测就是这么中招的。
    """
    facts = facts if isinstance(facts, dict) else {}
    has_span = bool(str(facts.get("month_from") or "").strip() and str(facts.get("month_to") or "").strip())
    if has_span and p3_headline_earned_from_census(census or {}):
        return ("p3.headline", "p3.headline_days")
    return ("p3.headline_days",)


def p3_headline(census: dict, facts: dict[str, str], lang: str) -> str:
    """P3 首句的唯一出口：判据 → 候选 → 格式化（`offline` / `_fallback_text` 都从这里取）。"""
    return _select_slot_text("p3", "headline", facts, census, lang, ctx=None)


def _slot_candidate_keys(slot: str, field: str, facts: dict[str, str],
                         census: dict | None = None) -> tuple[str, ...]:
    """一个槽位按信息量排序的安全候选模板键（不直接产出文本）。"""
    facts = facts if isinstance(facts, dict) else {}
    candidates: dict[tuple[str, str], tuple[str, ...]] = {
        ("p1", "headline"): (("p1.headline", "p1.headline_one_agent") if facts.get("agent2") else
                             ("p1.headline_one_agent", "p1.headline")),
        ("p1", "input_line"): (("p1.input_line", "p1.input_line_no_cache") if facts.get("cache_pct") else
                               ("p1.input_line_no_cache", "p1.input_line")),
        ("p1", "output_line"): (
            ("p1.output_line",) if facts.get("output_pct") else
            ("p1.output_line_reported_partial",) if facts.get("output_state") == "reported" else
            ("p1.output_line_missing",) if facts.get("output_state") == "missing" else
            ("p1.output_line_incomplete",) if facts.get("output_state") == "incomplete" else ()
        ),
        ("p1", "bill_note"): ("p1.bill_note",),
        ("p2", "headline"): (("p2.headline", "p2.headline_one_agent") if facts.get("agent2") else
                             ("p2.headline_one_agent", "p2.headline")),
        ("p2", "agent_note"): (("p2.agent_note", "p2.agent_note_one") if facts.get("agent2_sessions") else
                               ("p2.agent_note_one", "p2.agent_note")),
        ("p2", "model_note"): (("p2.model_note", "p2.model_note_one", "p2.model_note_counts",
                                "p2.model_note_one_counts") if facts.get("model2") else
                               ("p2.model_note_one", "p2.model_note_one_counts", "p2.model_note")),
        # P3 首句不在这里写 if：够不够格由 `p3_headline_candidates` 一处定（两处取值点共用它）
        ("p3", "headline"): p3_headline_candidates(census, facts),
        ("p3", "late_note"): (("p3.late_note", "p3.late_note_time", "p3.late_note_night")
                              if facts.get("latest_time") else
                              ("p3.late_note_night", "p3.late_note_none", "p3.late_note")),
        ("p4", "headline"): (("p4.headline", "p4.headline_plain") if facts.get("projects") else
                             ("p4.headline_plain", "p4.headline")),
    }
    if (slot, field) == ("p3", "busiest_note"):
        keys: list[str] = []
        if facts.get("busiest_tokens"):
            if facts.get("streak"):
                keys.extend(("p3.busiest_note", "p3.busiest_note_nostreak"))
            else:
                keys.extend(("p3.busiest_note_nostreak", "p3.busiest_note"))
        has_date, has_sessions = bool(facts.get("busiest_date")), bool(facts.get("busiest_sessions"))
        has_streak = bool(facts.get("streak"))
        if has_date and has_sessions and has_streak:
            keys.append("p3.busiest_note_date_sessions_streak")
        if has_date and has_streak:
            keys.append("p3.busiest_note_date_streak")
        if has_date and has_sessions:
            keys.append("p3.busiest_note_date_sessions")
        if has_date:
            keys.append("p3.busiest_note_date")
        if has_streak:
            keys.append("p3.busiest_note_streak")
        return tuple(dict.fromkeys(keys))
    return candidates.get((slot, field), ())


def _candidate_texts(slot: str, field: str, facts: dict[str, str], lang: str,
                     census: dict | None = None) -> list[str]:
    """把候选模板全部落地成非空文本（保持顺序、去重），供同一闸门逐一裁决。"""
    facts = facts if isinstance(facts, dict) else {}
    table = _TEMPLATES[lang if lang in _TEMPLATES else DEFAULT_LANG]
    out: list[str] = []
    for key in _slot_candidate_keys(slot, field, facts, census):
        template = table.get(key)
        if not template:
            continue
        needed = re.findall(r"\{(\w+)\}", template)
        if any(not str(facts.get(name) or "").strip() for name in needed):
            continue
        try:
            text = template.format(**facts)
        except KeyError as exc:  # 模板要的槽位没在 _facts 里：这是模板 bug，不是数据问题
            log.warning("叙事兜底模板 %s 缺槽位 %s", key, exc)
            continue
        text = text.strip()
        if text and "{" not in text and text not in out:
            out.append(text)
    return out


def _fallback_text(slot: str, field: str, facts: dict[str, str], lang: str,
                   census: dict | None = None) -> str:
    """取兜底文案：先试最丰富的变体，片段缺失就降级，最终退回空串（宁可少一句，不编一句）。

    给了 census 时走与 scrub / offline 相同的槽位闸门，只返回通过同一事实、语言与隐私规则的候选。
    """
    if isinstance(census, dict):
        return _select_slot_text(slot, field, facts, census, lang, ctx=None)
    candidates = _candidate_texts(slot, field, facts, lang, census)
    return candidates[0] if candidates else ""


def _labels_raw(census: dict, lang: str = DEFAULT_LANG) -> list[dict[str, Any]]:
    """P4 标签原始记录：优先 badges.labels（B-badges 是唯一定义处），未落地时退回 census.badges。

    badges 按 `census["language"]` 出目标语言；这里传的是只改了顶层语言的副本，调用者的 census
    （以及其中的项目名 / 原话）不会被写回。
    """
    try:
        from . import badges  # 延迟 import：badges.py 由 B-badges 维护，未落地时不影响本模块
    except ImportError:
        log.debug("badges 未落地，P4 标签退回 census.badges")
    else:
        build = getattr(badges, "labels", None)
        if callable(build):
            try:
                rows = build(_census_in_lang(census, lang))
            except (TypeError, ValueError, KeyError, AttributeError, IndexError, RuntimeError) as exc:
                log.warning("badges.labels 调用失败，改用 census.badges：%s", exc)
            else:
                if isinstance(rows, list):
                    # badges.labels 成功返回时（包括空列表）就是最终口径；空结果也必须覆盖旧描述，
                    # 不能回退到落盘 census 里可能过期的 badges。
                    return [dict(r) for r in rows
                            if isinstance(r, dict) and str(r.get("label") or "").strip()]
    out: list[dict[str, Any]] = []
    for badge in _list(census, "badges"):
        if isinstance(badge, dict) and badge.get("unlocked", True):
            label = str(badge.get("label") or badge.get("id") or "").strip()
            if label:
                out.append({"id": str(badge.get("id") or ""), "label": label,
                            "desc": str(badge.get("desc") or "")})
    return out


def _label_rows(census: dict, lang: str = DEFAULT_LANG) -> list[dict[str, Any]]:
    """标签卡（叙事里的 `labels` 字段）：渲染端直接用，所以字段是拣干净的标量，不带 NaN。

    空盘一律给空数组：一年没有任何记录却说「你被认成 XX」是编事实。标签名 / 说明只取 badges
    按目标语言产出的那一份，叙事层不再二次翻译（改了语言就把副本交给 badges）。
    """
    if census.get("empty"):
        return []
    rows: list[dict[str, Any]] = []
    for row in _labels_raw(census, lang)[:LABEL_CAP]:
        label = str(row.get("label") or "").strip()
        if not label:
            continue
        metric = row.get("metric")
        rows.append({
            "id": str(row.get("id") or ""),
            "label": label,
            "desc": str(row.get("desc") or "").strip(),
            "tier": str(row.get("tier") or ""),
            "metric": float(metric) if isinstance(metric, (int, float)) and not isinstance(metric, bool)
            and math.isfinite(float(metric)) else None,
        })
    return rows


# ---------------------------------------------------------------- P5 兜底（视角归 angles.py）
def _p5_badge(census: dict, lang: str, facts: dict[str, str]) -> str:
    """angles 缺位时的称号下限：带年份的 6–12 字，不给四套皮肤名当标题（§3.1）。"""
    year = facts.get("year") or ""
    if lang != "zh":
        return f"The {year} record" if year else "The year in record"
    return f"{year} 年度记录" if year else "这一年的记录"


def _p5_fallback(census: dict, angle: str, lang: str, facts: dict[str, str]) -> dict[str, Any]:
    """angles.py 未落地时的最小兜底：称号 + 副标题 + 3 句锚定 census 的句子（金句留空）。

    这里**不是**第二套视角文案：只给能跑通渲染的下限，angles.build 一落地就被它接管。
    金句留空是硬口径（§3.1）：金句必须是他自己的原话，兜底层拿不到原话池，就不许编一句。
    """
    copy = localization.template_copy(lang)
    subtitle = (str(copy["neutralWithYear"]).format(year=facts["year"]) if facts.get("year")
                else str(copy["neutralPlain"]))
    badge = _p5_badge(census, lang, facts)
    if census.get("empty"):
        return {"skin": angle, "card_badge": badge, "subtitle": subtitle, "angle": angle,
                "angle_title": subtitle, "verdict_title": badge, "insights": [], "golden_quote": "",
                "mini_stats": []}
    insights: list[dict[str, Any]] = []
    if facts.get("cache_pct"):
        insights.append({
            "text": (f"{facts['cache_pct']} 的输入命中缓存" if lang == "zh"
                     else f"{facts['cache_pct']} of the input hit cache"),
            "evidence": ["tokens.cache_hit_ratio"],
        })
    if facts.get("night_pct"):
        insights.append({
            "text": (f"{facts['night_pct']} 的对话落在半夜" if lang == "zh" else
                     f"{facts['night_pct']} of sessions landed after midnight"),
            "evidence": ["activity.night_share"],
        })
    if facts.get("tokens"):
        insights.append({
            "text": _join(f"全年 {facts['tokens']} Token" if lang == "zh" else f"{facts['tokens']} tokens in a year",
                          (f"折合 {facts['usd']}" if lang == "zh" else f"about {facts['usd']}")
                          if facts.get("usd") else "", lang=lang),
            "evidence": ["tokens.total"],
        })
    return {
        "skin": angle,
        "card_badge": badge,
        "subtitle": subtitle,
        "angle": angle,
        "angle_title": subtitle,
        "verdict_title": badge,
        "insights": insights[:3],
        "golden_quote": "",
        # 兜底层不编金句（上面那条空串），来源写 `fact`：渲染层据此不给它「他的话」的位置。
        "golden_quote_source": "fact",
        "mini_stats": [],
    }


def _mini_stats(census: dict, lang: str, facts: dict[str, str]) -> list[dict[str, str]]:
    """P5 迷你数字底条：主字段 5 条 + 有值替补，零值一律不出现（契约 §0.2）。

    两段式（这才是「卡上格数」的唯一来源，渲染端只负责画）：
      1) **主字段**，顺序即上屏顺序：Token / Session / 折合 API 价 / 活跃天数 / 最晚凌晨。
         某一项在 census 里是 0 或没有（`_facts` 给空串），它就**不出现**——这是零值隐藏契约，
         不是这里在丢数据。旧实现让空值直接把条数吃掉（5 → 4 → 3），用户看到的就是「为什么少了两个」。
      2) **替补**，只在主字段不足 `MINI_STAT_FLOOR` 时按顺序顶上：项目 / Agent / 模型 / 最长连肝 /
         夜间占比 / 缓存命中。每一项都指得到 census 字段（见括号），绝不拿 0 / - / 未知 凑数：
           projects ← projects.count        agents ← len(agents)
           models   ← len(models)           streak ← activity.streak_days
           night_pct← activity.night_share  cache_pct ← tokens.cache_hit_ratio
    结果恒定：5 项全有值 → 5 条；缺「最晚凌晨」→ 4 条（已到下限，不补）；缺两项 → 补 1 条到 4 条；
    空盘 → `[]`（`empty` 盘连替补都不给：一年没有记录却印「0 天 / 1 个 Agent」比留空更假）。
    """
    if census.get("empty"):
        return []
    zh = lang == "zh"
    days = facts.get("days") or ""
    streak = facts.get("streak") or ""
    label = lambda key: localization.metric_label(lang, key)  # noqa: E731
    primary = [
        (label("token"), facts.get("tokens", "")),
        (label("sessions"), facts.get("sessions_total", "")),
        (label("cost"), facts.get("usd", "")),
        (label("active_days"),
         (f"{days} 天" if zh else f"{days} days") if days else ""),
        (label("latest"), facts.get("latest_time", "")),
    ]
    fillers = [
        (label("projects"), facts.get("projects", "")),
        (label("tools"), facts.get("agents", "")),
        (label("models"), facts.get("models", "")),
        (label("streak"),
         (f"{streak} 天" if zh else f"{streak} days") if streak else ""),
        (label("night_share"), facts.get("night_pct", "")),
        (label("cache_hit"), facts.get("cache_pct", "")),
    ]
    rows = [(label, value) for label, value in primary if value][:MINI_STAT_CAP]
    if len(rows) < MINI_STAT_FLOOR:
        taken = {label for label, _ in rows}
        for label, value in fillers:
            if len(rows) >= MINI_STAT_FLOOR:
                break
            if value and label not in taken:
                rows.append((label, value))
                taken.add(label)
    return [{"label": label, "value": value} for label, value in rows]


def _angles_module():
    """取 angles 模块（B-angles）；未落地返回 None。"""
    try:
        from . import angles as mod
    except ImportError:
        log.debug("angles 未落地，P5 走最小兜底")
        return None
    return mod


def _match_angle(census: dict, lang: str = DEFAULT_LANG) -> str:
    """让 angles.match 判视角；缺模块或判定失败都按 magazine（契约 §7 的兜底项）。

    match 也可能读 census 里的语言（例如按语言挑默认吻），所以同样只给带目标语言的副本。
    """
    mod = _angles_module()
    match = getattr(mod, "match", None) if mod is not None else None
    if not callable(match):
        return DEFAULT_ANGLE
    try:
        return _norm_angle(match(_census_in_lang(census, lang)))
    except (TypeError, ValueError, KeyError, AttributeError, IndexError, RuntimeError) as exc:
        log.warning("angles.match 失败，按 %s 处理：%s", DEFAULT_ANGLE, exc)
        return DEFAULT_ANGLE


def _build_p5(census: dict, angle: Any, *, call: Callable[[str], str] | None = None,
              semantic: dict | None = None, lang: str = DEFAULT_LANG,
              facts: dict[str, str] | None = None, context: Any = None) -> dict[str, Any]:
    """组装 P5：视角文案由 angles 负责，这里只做「取 → 归一 → 补 mini_stats」。

    `angle` 可以是：
      - 已构建好的 angles 结果 dict（含 card_badge / insights）→ 直接采用；
      - 皮肤 id 字符串 → 交给 angles.build 生成；
      - None → 交给 angles.match 判定（缺 angles 时按 magazine 兜底）。
    `context` 是 `FamiliarContext`（§6.2 软依赖）：只往下转给 angles，本模块不用它改 P1–P4 的数字。
    显式 `lang` 优先：angles 拿到的是 `census` 的副本，`language` 已改成目标语言，调用者那份不动。
    """
    facts = facts or _facts(census, lang)
    built: dict[str, Any] | None = None
    if isinstance(angle, dict):
        built = angle
    else:
        mod = _angles_module()
        if mod is not None:
            angle_id = _norm_angle(angle) if angle is not None else _match_angle(census, lang)
            build = getattr(mod, "build", None)
            if callable(build):
                try:
                    result = build(_census_in_lang(census, lang), angle_id, call=call,
                                   semantic=semantic, context=context)
                except (TypeError, ValueError, KeyError, AttributeError, IndexError, RuntimeError) as exc:
                    log.warning("angles.build 失败，P5 走最小兜底：%s", exc)
                else:
                    if isinstance(result, dict):
                        built = result
    skin = _norm_angle(built.get("skin") or built.get("angle")
                       if isinstance(built, dict) else (angle if not isinstance(angle, dict) else None))
    if built is None:
        built = _p5_fallback(census, skin, lang, facts)

    insights = []
    for item in built.get("insights") if isinstance(built.get("insights"), list) else []:
        row = item if isinstance(item, dict) else {}
        text = str(row.get("text") or "").strip()
        evidence = [str(k) for k in (row.get("evidence") or []) if isinstance(k, str)]
        if text:
            insights.append({"text": text, "evidence": evidence})
    # 称号：v5.0 的主字段是 card_badge（老产物只有 verdict_title / angle_title，按这个顺序取）
    badge = str(built.get("card_badge") or built.get("verdict_title") or "").strip()
    subtitle = str(built.get("subtitle") or "").strip()
    return {
        # skin 只控视觉（§3.1）：它不上屏，渲染按它选皮肤
        "skin": _norm_angle(built.get("skin") or built.get("angle") or skin),
        "card_badge": badge,
        "subtitle": subtitle,
        "angle": _norm_angle(built.get("angle") or skin),  # 老字段：= skin 的副本
        "angle_title": subtitle,                            # 老字段：卡片标题位，v5.0 画的是副标题
        "verdict_title": badge,                             # 老字段：= card_badge（前端兜底读它）
        "insights": insights[:3],
        "golden_quote": str(built.get("golden_quote") or ""),
        # 金句来源（§3.1）：`user` = 他的原话，`fact` = 拿他数据里的事实兜底。渲染层按它决定
        # 这句话能不能占「他的话」那一块——两处都带，才不会出现 narrative 与 angles 各说一套。
        "golden_quote_source": _quote_source_of(built.get("golden_quote_source")),
        "mini_stats": _mini_stats(census, lang, facts),
    }


# ---------------------------------------------------------------- 确定性兜底（call 缺失 / 解析失败 / 评测）
def _quote_source_of(*sources: Any) -> str:
    """金句来源归一：`fact` = 事实兜底句（不许占「他的话」的位置），其余一律 `user`。

    认不出的值（老数据 / 模型自己编的键）按 `user` 处理：那是最保守的一侧——只有明确标了 `fact`
    才降级，绝不把一句真原话误当成事实句藏起来。
    """
    for source in sources:
        value = str(source or "").strip().lower()
        if value in ("fact", "user"):
            return value
    return "user"


def offline(census: dict, *, angle: Any = None, lang: str = DEFAULT_LANG,
            semantic: dict | None = None, themes: dict | None = None,
            context: Any = None) -> dict:
    """确定性兜底：五屏文案全部由 census 数字拼出来，措辞是大白话，engine=offline。

    `semantic` / `themes` / `context` 只是往下传给 angles（视角文案可以引用人话项目名、主题与 Familiar 画像），
    P1–P4 一律不碰它们——这四屏只许写 census 里的数字。
    本函数不调模型（P5 也只用 angles 的确定性兜底），保证评测与单测可复现。
    """
    census = census if isinstance(census, dict) else {}
    lang = _norm_lang(lang)
    facts = _facts(census, lang)
    ctx = _slot_context(census, lang)

    def pick(slot: str, field: str) -> str:
        return _select_slot_text(slot, field, facts, census, lang, ctx=ctx, themes=themes)

    billing_view = ctx["view"]
    labels = copy.deepcopy(ctx["final_labels"])
    out = {
        "lang": lang,
        "engine": "offline",
        "billing": billing_view,
        "p1": {"headline": pick("p1", "headline"),
               "input_line": pick("p1", "input_line"),
               "output_line": pick("p1", "output_line"),
               "bill_note": pick("p1", "bill_note")},
        "p2": {"headline": pick("p2", "headline"),
               "agent_note": pick("p2", "agent_note"),
               "model_note": pick("p2", "model_note")},
        # P3 首句走唯一出口：够格才许说「几乎没停过」，否则一律「全年有 N 天在干活」
        "p3": {"headline": pick("p3", "headline"),
               "busiest_note": pick("p3", "busiest_note"),
               "late_note": pick("p3", "late_note")},
        # labels_note 留空：标签名与说明由下面的 `labels` 数组上屏，同一屏不重复念一遍（拿不准的宁愿不写）
        "p4": {"headline": pick("p4", "headline"),
               "labels_note": ""},
        # 标签卡：渲染端按 label 小字 + desc 一行画，这里是它的数据源（badges.labels 的转发）
        "labels": labels,
        "p5": _build_p5(census, angle, call=None, semantic=semantic, lang=lang, facts=facts,
                        context=context),
        "dropped": [],
    }
    if census.get("empty"):
        table = _TEMPLATES[lang]
        out["p1"]["headline"] = table["empty.p1.headline"]
        out["p2"]["headline"] = table["empty.p2.headline"]
        out["p3"]["headline"] = table["empty.p3.headline"]
        out["p4"]["headline"] = table["empty.p4.headline"]
        # 空盘不贴标签：一年没有任何记录却说「你被认成 XX」是编事实
        out["labels"] = []
        out["labels"] = []
    return out


# ---------------------------------------------------------------- 禁用词 / 键名 / 数字锚定自检
def banned_hits(text: str, language: str = "zh") -> list[str]:
    """扫一段文案：返回命中的旧模板禁用词与 census 键名路径串；不做跨语言词禁杀。"""
    raw = str(text or "")
    hits = [term for term in BANNED_TERMS if term and term in raw]
    hits.extend(KEY_PATH_RE.findall(raw))
    return hits


def _slot_texts(narrative: dict) -> list[tuple[str, str]]:
    """列出叙事里所有「给人看」的槽位：(槽位 id, 文案)，自检与替换都按这张表走。"""
    rows: list[tuple[str, str]] = []
    for slot, fields in (("p1", ("headline", "input_line", "output_line", "bill_note")),
                         ("p2", ("headline", "agent_note", "model_note")),
                         ("p3", ("headline", "busiest_note", "late_note")),
                         ("p4", ("headline", "labels_note"))):
        block = narrative.get(slot) if isinstance(narrative.get(slot), dict) else {}
        for field in fields:
            value = block.get(field)
            if isinstance(value, str) and value.strip():
                rows.append((f"{slot}.{field}", value))
    p5 = narrative.get("p5") if isinstance(narrative.get("p5"), dict) else {}
    # card_badge 是主标题，verdict_title 与它同值，angle_title 与 subtitle 同值；这些展示键逐个扫描
    for field in ("card_badge", "subtitle", "angle_title", "verdict_title", "golden_quote"):
        value = p5.get(field)
        if isinstance(value, str) and value.strip():
            rows.append((f"p5.{field}", value))
    for index, item in enumerate(p5.get("insights") if isinstance(p5.get("insights"), list) else []):
        if isinstance(item, dict) and str(item.get("text") or "").strip():
            rows.append((f"p5.insights[{index}]", str(item["text"])))
    for index, item in enumerate(p5.get("mini_stats") if isinstance(p5.get("mini_stats"), list) else []):
        if isinstance(item, dict):
            rows.append((f"p5.mini_stats[{index}].label", str(item.get("label") or "")))
            rows.append((f"p5.mini_stats[{index}].value", str(item.get("value") or "")))
    for index, item in enumerate(narrative.get("labels") if isinstance(narrative.get("labels"), list) else []):
        if isinstance(item, dict):
            rows.append((f"labels[{index}].label", str(item.get("label") or "")))
            rows.append((f"labels[{index}].desc", str(item.get("desc") or "")))
    return rows


def public_texts(narrative: dict) -> dict[str, str]:
    """会出现在页面上的文案（槽位 id → 文案）。`evidence` 这类内部路径不在里面，评测扫文案时用这张表。"""
    return {slot_id: text for slot_id, text in _slot_texts(narrative if isinstance(narrative, dict) else {})}


def self_check(narrative: dict) -> list[str]:
    """对已产出的叙事做一次自检：返回 [(槽位, 命中词)] 的清单，空清单 = 禁用词与键名 0 命中。"""
    rows: list[tuple[str, str]] = []
    language = _norm_lang(str((narrative or {}).get("lang") or DEFAULT_LANG)) if isinstance(narrative, dict) else DEFAULT_LANG
    for slot_id, text in public_texts(narrative).items():
        for hit in banned_hits(text, language):
            rows.append((slot_id, hit))
    return rows


def _num_forms(value: Any) -> set[str]:
    """一个标量在文案里可能出现的全部数字写法（整数/千分位/human_tokens/pct/human_usd）。"""
    if isinstance(value, bool) or value is None:
        return set()
    out: set[str] = set()
    if isinstance(value, int):
        out.update({f"{value}", f"{value:,}", human_tokens(value)})
    elif isinstance(value, float):
        out.update({f"{value:g}", f"{value:.2f}", f"{value:.1f}", pct(value, 0), pct(value, 1)})
        out.update({f"{value:,.2f}", f"{value:,.0f}", human_usd(value)})
        if abs(value) >= 1000:
            out.add(human_tokens(int(value)))
    elif isinstance(value, str):
        out.update(_NUM_RE.findall(value))
        # 日期串（2026-12-10）里的年 / 月 / 日也要能用：「2 月到 12 月」这种句子就是靠它站住
        for part in re.findall(r"\d+", value):
            out.add(part.lstrip("0") or "0")
    return {_norm_num(x) for x in out}


def _norm_num(token: str) -> str:
    """数字归一：去掉 $ 千分位空格与全角百分号，K/M/B 统一大写。"""
    t = str(token).strip().replace("$", "").replace(",", "").replace(" ", "").replace("％", "%")
    if t and t[-1] in "kKmMbB":
        t = t[:-1] + t[-1].upper()
    return t


def _claim_pool_census(census: dict) -> dict:
    """账单 Token 不可用时，从通用数字允许池里剔除原始精确 Token 数（不把已知小计当可引用事实）。"""
    if not isinstance(census, dict):
        return census
    flags = _bill_flags(census)
    if flags.get("tokens") and flags.get("cost"):
        return census
    data = dict(census)
    if not flags.get("tokens"):
        tokens = dict(data.get("tokens")) if isinstance(data.get("tokens"), dict) else None
        if isinstance(tokens, dict):
            for key in ("input", "cached_input", "cache_write", "output", "reasoning", "total",
                        "input_ratio", "output_ratio", "cache_hit_ratio", "new_input_ratio",
                        "read_ratio", "write_ratio"):
                if key in tokens:
                    tokens[key] = None
            data["tokens"] = tokens
        activity = dict(data.get("activity")) if isinstance(data.get("activity"), dict) else None
        if isinstance(activity, dict):
            busiest = activity.get("busiest_day")
            if isinstance(busiest, dict) and "tokens" in busiest:
                busiest = dict(busiest)
                busiest["tokens"] = None
                activity["busiest_day"] = busiest
            if isinstance(activity.get("heatmap"), list):
                activity["heatmap"] = [
                    ({**cell, "tokens": None} if isinstance(cell, dict) and "tokens" in cell else cell)
                    for cell in activity["heatmap"]
                ]
            if "heatmap_quantiles" in activity:
                activity["heatmap_quantiles"] = []
            data["activity"] = activity
        for key in ("agents", "models"):
            rows = data.get(key)
            if isinstance(rows, list):
                data[key] = [
                    ({**row, "tokens": None, "share": None}
                     if isinstance(row, dict) and ("tokens" in row or "share" in row) else row)
                    for row in rows
                ]
        projects = dict(data.get("projects")) if isinstance(data.get("projects"), dict) else None
        if isinstance(projects, dict) and isinstance(projects.get("top"), list):
            projects["top"] = [
                ({**row, "tokens": None} if isinstance(row, dict) and "tokens" in row else row)
                for row in projects["top"]
            ]
            data["projects"] = projects
    if not flags.get("cost"):
        cost = dict(data.get("cost")) if isinstance(data.get("cost"), dict) else None
        if isinstance(cost, dict):
            for key in ("usd", "cache_savings_usd", "raw_cost_usd", "unpriced_tokens"):
                if key in cost:
                    cost[key] = None
            if "by_model" in cost:
                cost["by_model"] = []
            data["cost"] = cost
    return data


def _allowed_numbers(census: dict) -> set[str]:
    """全文允许出现的数字池：census 里每个标量的各种写法 + 列表条数 + 字符串里的数字片段。"""
    out: set[str] = {"0"}  # 0 永远能说（没有就是没有，这是诚实口径）

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            out.update(_num_forms(len(node)))
            for value in node:
                walk(value)
        else:
            out.update(_num_forms(node))

    walk(_claim_pool_census(census) if isinstance(census, dict) else {})
    return out


_SCALAR_RE = re.compile(r"^(-?\d+(?:\.\d+)?)(%|[KMB])?$")


def _scalar_of(token: str) -> tuple[float, str] | None:
    """'2.45B' → (2.45, 'B')；'99.7%' → (99.7, '%')；解析不了给 None。"""
    match = _SCALAR_RE.match(_norm_num(token))
    if not match:
        return None
    return float(match.group(1)), (match.group(2) or "")


def _values_of(allowed: set[str]) -> list[float]:
    """把「允许出现的数字写法」反解成数值池：给容差比对用（angles 那边只传写法集合过来）。"""
    out: list[float] = [0.0]
    for token in allowed:
        parsed = _scalar_of(token)
        if parsed is None:
            continue
        number, unit = parsed
        out.append(number)
        if unit == "%":
            out.append(number / 100.0)
        elif unit == "B":
            out.append(number * 1e9)
        elif unit == "M":
            out.append(number * 1e6)
        elif unit == "K":
            out.append(number * 1e3)
    return out


_BILL_CLAIM_RE = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?")
_ZH_OUTPUT_REPORTED_RE = re.compile(
    r"输出(?:侧)?(?:数据|用量|Token|token|词元)?(?:也|都|仍|还|确实|已经|已)*上报"
)
_ZH_OUTPUT_UNREPORTED_RE = re.compile(
    r"输出(?:侧)?(?:数据|用量|Token|token|词元)?(?:也|都|仍|还|并|均|完全)?"
    r"(?:未|没|没有)(?:有)?(?:上报|记录|计入|留下|提供)"
    r"|(?:未|没|没有)(?:有)?(?:收到|看到|读到|记录)?"
    r"输出(?:侧)?(?:数据|用量|Token|token|词元)"
    r"|输出(?:侧)?(?:数据|用量|Token|token|词元)?(?:缺失|缺报)"
)
_EN_OUTPUT_REPORTED_RE = re.compile(
    r"\boutput(?:\s+(?:side|data|usage|tokens?))?\s+"
    r"(?:(?:was|is|were|are|has been|have been)\s+)?"
    r"(?:(?:also|still|already)\s+)?(?:reported|recorded|logged)\b",
    re.I,
)
_EN_OUTPUT_UNREPORTED_RE = re.compile(
    r"\boutput(?:\s+(?:side|data|usage|tokens?))?\s+"
    r"(?:(?:was|is|were|are|has been|have been)\s+)?(?:(?:also|still|either)\s+)?"
    r"(?:not|never)\s+(?:reported|recorded|logged)\b"
    r"|\boutput(?:\s+(?:side|data|usage|tokens?))?\s+"
    r"(?:wasn't|isn't|weren't|aren't|hasn't been|haven't been)\s+"
    r"(?:reported|recorded|logged)\b"
    r"|\bno\s+output(?:\s+(?:side|data|usage|tokens?))?\s+"
    r"(?:(?:was|is|has been)\s+)?(?:reported|recorded|logged)\b"
    r"|\b(?:unreported|missing)\s+output(?:\s+(?:side|data|usage|tokens?))?\b"
    r"|\boutput(?:\s+(?:side|data|usage|tokens?))?\s+"
    r"(?:is|was|are|were|remains?)\s+(?:missing|absent|unreported)\b",
    re.I,
)
_ZH_LEDGER_EMPTY_RE = re.compile(
    r"账面(?:上|这一栏|这一块)?\s*(?:没有|没|未)(?:留下|有|看到|记下|记到)?"
    r"(?:任何)?(?:数字|账目|记录数|可读数字)"
    r"|账面(?:上|这一栏|这一块)?\s*(?:是|仍|还是)?\s*(?:空|空的|空白)"
)
_EN_LEDGER_EMPTY_RE = re.compile(
    r"\b(?:no|not any)\s+(?:figure|number|numbers|figures|amount|entry|entries)\s+"
    r"(?:(?:remains?|is|are|was|were|left)\s+)?(?:on|in)?\s*the\s+ledger\b"
    r"|\bthe\s+ledger\s+(?:carries|has|contains|shows|left|remains)\s+no\s+"
    r"(?:figure|number|numbers|figures|entry|entries)\b"
    r"|\b(?:an?\s+)?empty\s+ledger\b"
    r"|\b(?:the\s+)?ledger\s+(?:is|remains|stays)\s+empty\b",
    re.I,
)


def _billing_has_known_values(view: dict) -> bool:
    """账单不完整时，是否仍有已知分项用量或已计价小计可承认。"""
    rows = view.get("rows") if isinstance(view.get("rows"), list) else []
    for row in rows:
        if not isinstance(row, dict) or row.get("id") == "total":
            continue
        known = row.get("known_sum")
        if (row.get("reported") or row.get("derived")
                or (isinstance(known, (int, float)) and not isinstance(known, bool) and known > 0)):
            return True
    cost = view.get("cost") if isinstance(view.get("cost"), dict) else {}
    if cost.get("has_priced_usage"):
        return True
    known_subtotal = cost.get("known_subtotal")
    shown = str(cost.get("known_subtotal_display") or "").strip()
    return (isinstance(known_subtotal, (int, float)) and not isinstance(known_subtotal, bool)
            and shown not in ("", "—"))


def _false_bill_state_claim(text: str, view: dict) -> bool:
    """「输出未上报」「账面没数字」等状态句必须与确定性账单视图一致。"""
    raw = str(text or "")
    if not raw:
        return False
    rows = view.get("rows") if isinstance(view.get("rows"), list) else []
    output_row = next((row for row in rows
                       if isinstance(row, dict) and row.get("id") == "output"), {})
    reported = bool(output_row.get("reported"))
    claims_reported = bool(_ZH_OUTPUT_REPORTED_RE.search(raw) or _EN_OUTPUT_REPORTED_RE.search(raw))
    claims_unreported = bool(_ZH_OUTPUT_UNREPORTED_RE.search(raw)
                             or _EN_OUTPUT_UNREPORTED_RE.search(raw))
    if reported and claims_unreported:
        return True
    if not reported and claims_reported:
        return True
    if _billing_has_known_values(view) and (
            _ZH_LEDGER_EMPTY_RE.search(raw) or _EN_LEDGER_EMPTY_RE.search(raw)):
        return True
    return False


def _billing_output_ratio(view: dict) -> dict[str, Any] | None:
    """账单视图里的输出占比规格（分子 / 分母 / 规范展示串 / 精度）；不可用时返回 None。"""
    return _output_ratio_spec(view=view)


def _output_ratio_claims_ok(text: str, ratio: dict[str, Any] | float | None) -> bool:
    """`p1.output_line` 只认账单输出占比的规范展示精度，不能拿模型 / Agent 榜单 share 顶替。"""
    if isinstance(ratio, dict):
        spec = ratio
    elif isinstance(ratio, (int, float)) and not isinstance(ratio, bool) and math.isfinite(float(ratio)):
        display = pct_auto(float(ratio))
        digits = len(display[:-1].split(".", 1)[1]) if "." in display else 0
        spec = {"available": bool(display), "display": display, "digits": digits,
                "ratio": float(ratio), "numerator": None, "denominator": None}
    else:
        return False
    if not spec.get("available") or not spec.get("display"):
        return False
    for match in _CLAIM_NUM_RE.finditer(str(text or "")):
        raw = match.group(0)
        parsed = _claim_scalar(raw)
        if parsed is None:
            return False
        _number, unit = parsed
        if unit != "%" or not _ratio_display_matches(raw, spec):
            return False
    return True


def bill_claim_ok(text: Any, census: dict) -> bool:
    """金额须等于折合 API 价；账单状态句（输出是否上报 / 是否否认已有账目）也须与账单视图一致。"""
    raw = str(text or "")
    data = census if isinstance(census, dict) else {}
    view = _billing_view(data, census_language(data))
    cost_view = view.get("cost") if isinstance(view.get("cost"), dict) else {}
    claims = _BILL_CLAIM_RE.findall(raw)
    if claims:
        if cost_view.get("available") is not True:
            return False
        usd = cost_view.get("known_subtotal")
        if usd is None:
            usd = cost_view.get("amount")
        if not isinstance(usd, (int, float)) or isinstance(usd, bool) or not usd:
            return False
        allowed = _num_forms(float(usd))
        if not all(_norm_num(token) in allowed for token in claims):
            return False
    return not _false_bill_state_claim(raw, view)


def project_count_claim_ok(text: Any, census: dict) -> bool:
    """项目数量归结构化数据：文案里点名“N 个项目 / N projects”时必须等于 projects.count。"""
    raw = str(text or "")
    claims = _project_count_claims(raw)
    if not claims:
        return True
    count = _int(census, "projects", "count") if isinstance(census, dict) else 0
    return all(claimed == count for claimed in claims)


def _numbers_ok(text: str, allowed: set[str], values: list[float] | None = None) -> bool:
    """句中的每个数字都得在允许池里（精确写法优先，退一步允许 0.5% 的取整误差）。

    精确写法覆盖 human_tokens / pct / human_usd 的全部形态；容差只是给模型四舍五入留的余地
    （114.73B ↔ 114.7B），编出来的数字照样过不去。

    `values` 不传时就地从 `allowed` 反解（angles.py 用的是两参数写法，这里保持对齐）。
    """
    pool = values if values is not None else _values_of(allowed)
    for token in _NUM_RE.findall(str(text or "")):
        norm = _norm_num(token)
        if norm in allowed:
            continue
        parsed = _scalar_of(token)
        if parsed is None:
            return False
        number, unit = parsed
        candidates = [number]
        if unit == "%":
            candidates = [number, number / 100.0]
        elif unit == "B":
            candidates = [number * 1e9]
        elif unit == "M":
            candidates = [number * 1e6]
        elif unit == "K":
            candidates = [number * 1e3]
        if not any(abs(c - v) <= max(0.005 * abs(v), 0.51) for c in candidates for v in pool):
            return False
    return True


# ---------------------------------------------------------------- 事实绑定：数字 / 单位 / 指标 / evidence
# `_numbers_ok` 只回答“这个数字是否在 census 的某个角落出现过”；下面这层把句子里的
# 「多少 + 什么单位 + 在说哪个指标」解析成确定性声明，再绑定到唯一对应的 census 路径。
# 例子：420 个对话 -> sessions.total；210 天有记录 -> activity.days_active；
# 32 天没断 -> activity.streak_days；2.45B Token -> tokens.total；$76,092 -> cost.usd。
# 单位、指标、证据路径任一错位都拒绝整句；日期 / 时间 / 比例 / 年份按各自的事实类型校验。
_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")
_CLOCK_RE = re.compile(r"(?<!\d)((?:[01]?\d|2[0-3]):[0-5]\d)(?!\d)")
_CN_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]")
_CN_MONTH_RE = re.compile(r"(?<!\d)(\d{1,2})\s*月")
_CLAUSE_BREAKS = "，,；;。！？!?\n"
_CLAIM_NUM_RE = re.compile(
    r"\$?\d+(?:,\d{3})*(?:\.\d+)?(?:\s*(?:[%％]|[KMB]\b|thousand\b|million\b|billion\b|千|万|亿))?",
    re.I,
)
_MULTIPLIER = {
    "": 1.0, "k": 1e3, "thousand": 1e3, "千": 1e3,
    "m": 1e6, "million": 1e6, "万": 1e4,
    "b": 1e9, "billion": 1e9, "亿": 1e8,
}


def _claim_scalar(token: str) -> tuple[float, str] | None:
    """中文/英文数量级与 K/M/B 统一成可比数值；百分号保留比例语义。"""
    text = str(token or "").strip().replace("$", "").replace(",", "").replace("％", "%")
    match = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*(%|[KMB]|thousand|million|billion|千|万|亿)?", text, re.I)
    if not match:
        return None
    number = float(match.group(1))
    raw_unit = (match.group(2) or "").lower()
    if raw_unit == "%":
        return number, "%"
    factor = _MULTIPLIER.get(raw_unit, 1.0)
    value = number * factor
    if not raw_unit:
        return number, ""
    if abs(value) >= 1e9:
        return value / 1e9, "B"
    if abs(value) >= 1e6:
        return value / 1e6, "M"
    if abs(value) >= 1e3:
        return value / 1e3, "K"
    return value, ""

_PROJECT_NUM = r"(?:\d[\d,]*(?:\.\d+)?|[零〇一二两三四五六七八九十百]+)"
_PROJECT_WORD = (r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|"
                 r"eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty)")
_PROJECT_COUNT_PATTERNS = (
    re.compile(r"(?i)(" + _PROJECT_NUM + r"|" + _PROJECT_WORD + r")\s*(?:个)?\s*项目"),
    re.compile(r"(?i)\b(" + _PROJECT_NUM + r"|" + _PROJECT_WORD + r")\s+projects?\b"),
    re.compile(r"(?i)(?:项目|projects?)\s*(?:总数|数量|数|count|total)\s*(?:是|为|有|达到|[：:=])?\s*(\d[\d,]*)"),
    re.compile(r"(?i)(?:项目|projects?)\s*[：:]\s*(\d[\d,]*)"),
)
_ZH_COUNT_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
                    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_EN_COUNT_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19, "twenty": 20,
}


def _count_token_value(token: str) -> int | None:
    raw = str(token or "").strip().lower().replace(",", "")
    if not raw:
        return None
    if raw.isdigit():
        return int(raw)
    if raw in _EN_COUNT_WORDS:
        return _EN_COUNT_WORDS[raw]
    if all(char in _ZH_COUNT_DIGITS or char in "十百" for char in raw):
        if raw == "百":
            return 100
        total, current = 0, 0
        for char in raw:
            if char == "百":
                current = (current or 1) * 100
                total += current
                current = 0
            elif char == "十":
                current = (current or 1) * 10
                total += current
                current = 0
            else:
                current = _ZH_COUNT_DIGITS.get(char, 0)
        return total + current
    return None


def _project_count_claims(text: Any) -> list[int]:
    """句子里所有“N 个项目 / N projects”的 N（中英文数词 / 阿拉伯数字都认）。"""
    raw = str(text or "")
    counts: list[int] = []
    seen_spans: set[tuple[int, int]] = set()
    for pattern in _PROJECT_COUNT_PATTERNS:
        for match in pattern.finditer(raw):
            if match.span() in seen_spans:
                continue
            seen_spans.add(match.span())
            value = _count_token_value(match.group(1))
            if value is not None:
                counts.append(value)
    return counts


def _numeric_value(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _candidate(path: str, value: Any, kind: str, support: set[str] | None = None) -> dict[str, Any] | None:
    number = _numeric_value(value)
    if number is None:
        return None
    return {"path": path, "value": number, "kind": kind,
            "support": set(support or {path})}


def _ratio_display_matches(raw: str, spec: dict[str, Any]) -> bool:
    """按账单规范展示精度匹配百分比（不借用全局容差；多写一位小数也不接受）。"""
    token = _norm_num(raw)
    if not token.endswith("%"):
        return False
    digits = spec.get("digits")
    display = str(spec.get("display") or "").strip()
    if not isinstance(digits, int) or isinstance(digits, bool) or digits < 0:
        return False
    if not display.endswith("%") or not spec.get("available"):
        return False
    number = token[:-1]
    if not re.fullmatch(r"-?\d+(?:\.\d+)?", number):
        return False
    fraction = number.split(".", 1)[1] if "." in number else ""
    if len(fraction) > digits:
        return False
    try:
        claim = Decimal(number)
        canonical = Decimal(display[:-1].replace(",", "").strip())
        quantum = Decimal(1).scaleb(-digits)
        return (claim.quantize(quantum, rounding=ROUND_HALF_UP)
                == canonical.quantize(quantum, rounding=ROUND_HALF_UP))
    except InvalidOperation:
        return False


def _claim_matches(raw: str, unit: str, number: float, expected: float, kind: str,
                   *, ratio_spec: dict[str, Any] | None = None) -> bool:
    """一个数字声明是否真的等于目标路径的值：类型、单位和容差都在这里收口。"""
    if kind == "ratio":
        if ratio_spec is not None:
            return unit == "%" and _ratio_display_matches(raw, ratio_spec)
        if unit == "%":
            claim = number / 100.0
        elif unit == "" and -0.000001 <= number <= 1.000001:
            claim = number
        else:
            return False
        return abs(claim - expected) <= max(abs(expected) * 0.005, 0.0005)
    if kind == "count":
        return unit == "" and abs(number - expected) <= 1e-9
    if kind == "tokens":
        if unit in {"K", "M", "B"}:
            factor = {"K": 1e3, "M": 1e6, "B": 1e9}[unit]
            claim = number * factor
            return abs(claim - expected) <= max(abs(expected) * 0.005, 0.5)
        if unit:
            return False
        return abs(number - expected) <= 0.5
    if kind == "cost":
        return unit == "" and (
            _norm_num(raw) in _num_forms(expected)
            or abs(number - expected) <= max(abs(expected) * 0.00001, 0.51)
        )
    return False


def _date_time_facts(census: dict) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    dates: list[tuple[str, str]] = []
    times: list[tuple[str, str]] = []

    def walk(node: Any, prefix: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, f"{prefix}{key}.")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{prefix}{index}.")
        elif isinstance(node, str):
            path = prefix[:-1]
            match = _ISO_DATE_RE.fullmatch(node.strip())
            if match:
                year, month, day = (int(part) for part in match.groups())
                dates.append((path, f"{year:04d}-{month:02d}-{day:02d}"))
            clock = _CLOCK_RE.fullmatch(node.strip())
            if clock:
                times.append((path, clock.group(1).zfill(5)))

    walk(census if isinstance(census, dict) else {}, "")
    return dates, times


def _mentioned_rows(clause: str, census: dict, key: str) -> list[dict]:
    low = str(clause or "").casefold()
    rows = _list(census, key)
    out: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        names = [str(row.get(name) or "").strip().casefold() for name in ("name", "id")]
        if any(name and name in low for name in names):
            out.append(row)
    return out


def _token_candidates(census: dict, clause: str) -> tuple[list[dict[str, Any]], set[str]] | None:
    if not _bill_flags(census).get("tokens"):
        return [], set()
    low = clause.casefold()
    support_total = {"tokens.total"}
    if re.search(r"最忙的一天|最狠的一天|单日|一天烧了|一天用了|heaviest day|busiest day|single day|one day", low):
        item = _candidate("activity.busiest_day.tokens", _at(census, "activity", "busiest_day", "tokens"),
                          "tokens", {"activity.busiest_day.tokens", "activity.busiest_day"})
        if item:
            return [item], item["support"]
    if re.search(r"cached[ _-]?input|缓存读取|命中缓存的输入", low):
        item = _candidate("tokens.cached_input", _at(census, "tokens", "cached_input"),
                          "tokens", {"tokens.cached_input"})
        return ([item], item["support"]) if item else ([], set())
    if re.search(r"cache[ _-]?write|缓存写入", low):
        item = _candidate("tokens.cache_write", _at(census, "tokens", "cache_write"),
                          "tokens", {"tokens.cache_write"})
        return ([item], item["support"]) if item else ([], set())
    if re.search(r"\boutput\b|写出|输出(?:的)?\s*(?:token|词元)|真正写出来", low):
        item = _candidate("tokens.output", _at(census, "tokens", "output"),
                          "tokens", {"tokens.output"})
        return ([item], item["support"]) if item else ([], set())
    if re.search(r"\binput\b|新输入|输入(?:的)?\s*(?:token|词元)|fresh input", low):
        item = _candidate("tokens.input", _at(census, "tokens", "input"),
                          "tokens", {"tokens.input"})
        return ([item], item["support"]) if item else ([], set())
    agents = _mentioned_rows(clause, census, "agents")
    if len(agents) == 1:
        index = _list(census, "agents").index(agents[0])
        support = {"agents.count", "tokens.total"}
        item = _candidate(f"agents[{index}].tokens", agents[0].get("tokens"), "tokens", support)
        return ([item], item["support"]) if item else ([], set())
    models = _mentioned_rows(clause, census, "models")
    if len(models) == 1:
        index = _list(census, "models").index(models[0])
        support = {"models.count", "tokens.total"}
        item = _candidate(f"models[{index}].tokens", models[0].get("tokens"), "tokens", support)
        return ([item], item["support"]) if item else ([], set())
    item = _candidate("tokens.total", _at(census, "tokens", "total"), "tokens", support_total)
    return ([item], item["support"]) if item else ([], set())


def _session_candidates(census: dict, clause: str, whole: str, rel_start: int = -1,
                        rel_end: int = -1) -> tuple[list[dict[str, Any]], set[str]] | None:
    low = clause.casefold()
    before = clause[:rel_start].casefold() if rel_start >= 0 else ""
    after = clause[rel_end:].casefold() if rel_end >= 0 else ""
    # 分数型次数句：21 个对话中的 17 个 / 17 of 21 sessions。分母只能是全年对话总数。
    denominator = bool(
        re.match(r"^\s*(?:个|场)?\s*(?:对话|会话)\s*中的\s*\d", after)
        or re.search(r"\bof\s*$", before)
    )
    if denominator:
        item = _candidate("sessions.total", _at(census, "sessions", "total"),
                          "count", {"sessions.total"})
        return ([item], item["support"]) if item else ([], set())
    numerator = bool(
        re.search(r"(?:中的|of)\s*$", before)
        or re.match(r"^\s+of\s+\d[\d,]*\s+(?:sessions?|conversations?|dialogues?)\b", after)
    )
    if numerator:
        resolved = {}
        for _s, _e, key, index, row, _alias in _row_mentions(clause, census):
            resolved[(key, index)] = row
        if not resolved:
            whole_resolved = {}
            for _s, _e, key, index, row, _alias in _row_mentions(whole, census):
                whole_resolved[(key, index)] = row
            if len(whole_resolved) == 1:
                resolved = whole_resolved
        if len(resolved) == 1:
            (key, index), row = next(iter(resolved.items()))
            support = {f"{key}[{index}].sessions", "sessions.total"}
            item = _candidate(f"{key}[{index}].sessions", row.get("sessions"),
                              "count", support)
            return ([item], item["support"]) if item else ([], set())
    if re.search(r"最忙的一天|最狠的一天|单日|当天|当日|那天|"
                 r"busiest day|heaviest day|single day|peak day|that day|same day", low):
        item = _candidate("activity.busiest_day.sessions",
                          _at(census, "activity", "busiest_day", "sessions"),
                          "count", {"activity.busiest_day.sessions", "activity.busiest_day"})
        return ([item], item["support"]) if item else ([], set())
    if re.search(r"\bacross\b|\btotal\b|\boverall\b|\bin all\b|一共|总共|全年.*(?:对话|会话)", low):
        item = _candidate("sessions.total", _at(census, "sessions", "total"),
                          "count", {"sessions.total"})
        return ([item], item["support"]) if item else ([], set())
    resolved = {}
    mentions = _row_mentions(clause, census)
    for _s, _e, key, index, row, _alias in mentions:
        resolved[(key, index)] = row
    if len(resolved) > 1 and rel_start >= 0:
        before = [item for item in mentions if item[1] <= rel_start]
        after = [item for item in mentions if item[0] >= rel_end]
        chosen = max(before, key=lambda item: item[1]) if before else (
            min(after, key=lambda item: item[0]) if after else None)
        if chosen is not None:
            resolved = {(chosen[2], chosen[3]): chosen[4]}
    if len(resolved) == 1:
        (key, index), row = next(iter(resolved.items()))
        if key == "agents":
            support = {f"agents[{index}].sessions", f"agents[{index}].human", "agents.count"}
            items = [item for item in (
                _candidate(f"agents[{index}].sessions", row.get("sessions"), "count", support),
                _candidate(f"agents[{index}].human", row.get("human"), "count", support),
            ) if item]
            return items, support
        support = {f"models[{index}].sessions", "models.count"}
        item = _candidate(f"models[{index}].sessions", row.get("sessions"), "count", support)
        return ([item], item["support"]) if item else ([], set())
    if re.search(r"后台|子\s*agent|subagent|spawned|handed to the background|delegated|派活", low):
        item = _candidate("sessions.spawned", _at(census, "sessions", "spawned"),
                          "count", {"sessions.spawned"})
        return ([item], item["support"]) if item else ([], set())
    if re.search(r"人工|human sessions?|自己开", low):
        item = _candidate("sessions.human", _at(census, "sessions", "human"),
                          "count", {"sessions.human"})
        return ([item], item["support"]) if item else ([], set())
    item = _candidate("sessions.total", _at(census, "sessions", "total"),
                      "count", {"sessions.total"})
    return ([item], item["support"]) if item else ([], set())


_DAY_DURATION_CONFLICT_RE = re.compile(
    r"停留|逗留|时长|连续在线|持续在线|最长在线|在线时长|连续使用|连续挂机"
    r"|在线(?!活跃|有记录|打卡|在干活)|没下线|不下线|未下线|没掉线|不掉线|未掉线|没断线|不断线|未断线"
    r"|连续[^，,。；;]{0,10}(?:在线|挂机|使用时长)|(?:在线|挂机)[^，,。；;]{0,10}(?:连续|最长|时长)"
    r"|(?:单场|单次)[^，,。；;]{0,10}(?:连续|最长|持续|跨度|时长|停留|在线)"
    r"|\b(?:stay|stays|stayed|staying)\b|\bduration\b"
    r"|\bonline\b|\bnon[-\s]?stop\b|\bwithout\s+(?:logging\s+off|going\s+offline|disconnecting)\b"
    r"|\bnever\s+(?:logged\s+off|went\s+offline|disconnected)\b"
    r"|\blongest\s+continuous\s+(?:stay|session|stretch|period|use|span)\b"
    r"|\bcontinuous(?:ly)?\s+(?:online|stay|use|usage|session)\b"
    r"|\bcontinuous\s+days?\s+online\b|\bdays?\s+(?:online|in\s+(?:a\s+|one\s+)?(?:single\s+)?session)\b"
    r"|\b(?:longest\s+)?(?:single[-\s]+)?session\s+(?:span|stretch|duration|length|lasted|ran|was)\b"
    r"|\b(?:session|sitting)\s+(?:lasted|ran|spanned)\b",
    re.I,
)


def _day_candidates(census: dict, clause: str, rel_start: int = -1,
                    rel_end: int = -1) -> tuple[list[dict[str, Any]], set[str]]:
    low = clause.casefold()
    # 停留 / 在线时长 / 单场时长说的是会话跨度，不能拿来给自然日连续天数 streak_days 背书。
    if _DAY_DURATION_CONFLICT_RE.search(low):
        return [], set()
    streak_re = re.compile(r"最长连续|最长连着|最长连肝|最长连|连续|连肝|没断|不断|"
                           r"\bstreak\b|unbroken|consecutive|in a row|\bstraight\b")
    active_re = re.compile(r"活跃|有记录|在干活|留下记录|记录簿|on record|active|days? present|left a trace|on watch")
    streak_at = min((m for m in streak_re.finditer(low)), key=lambda m: m.start(), default=None)
    active_at = min((m for m in active_re.finditer(low)), key=lambda m: m.start(), default=None)
    if streak_at is not None and active_at is not None:
        # 「最长连续有记录 32 天」「连续活跃 32 天」「连续 32 天有记录」里，
        # 活跃只是连续天数的宾语，不能因为离数字更近就抢成 days_active。
        if (active_at.start() >= streak_at.end()
                and not low[streak_at.end():active_at.start()].strip()):
            active_at = None
        elif (rel_start >= 0 and rel_end >= 0 and streak_at.start() < rel_start
              and active_at.start() >= rel_end and active_at.start() - rel_end <= 12):
            active_at = None

    def distance(match: re.Match[str] | None) -> float:
        if match is None:
            return float("inf")
        if rel_start < 0:
            return float(match.start())
        return min(abs(match.start() - rel_start), abs(match.end() - rel_end))

    if streak_at is not None and distance(streak_at) <= distance(active_at):
        item = _candidate("activity.streak_days", _at(census, "activity", "streak_days"),
                          "count", {"activity.streak_days"})
        return ([item], item["support"]) if item else ([], set())
    if active_at is not None:
        item = _candidate("activity.days_active", _at(census, "activity", "days_active"),
                          "count", {"activity.days_active"})
        return ([item], item["support"]) if item else ([], set())
    items = [item for item in (
        _candidate("activity.days_active", _at(census, "activity", "days_active"),
                   "count", {"activity.days_active"}),
        _candidate("activity.streak_days", _at(census, "activity", "streak_days"),
                   "count", {"activity.streak_days"}),
    ) if item]
    return items, {"activity.days_active", "activity.streak_days"}


_SENTENCE_BREAK_RE = re.compile(r"(?:[。！？!?\n]|(?<!\d)\.(?=\s|$))")
_PERCENT_TOKEN_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?\s*[%％]")


def _sentence_bounds(text: str, pos: int) -> tuple[int, int]:
    start, end = 0, len(text)
    for boundary in _SENTENCE_BREAK_RE.finditer(text):
        if boundary.end() <= pos:
            start = boundary.end()
        elif boundary.start() >= pos:
            end = boundary.start()
            break
    return start, end


_SHARE_PATH_RE = re.compile(r"^(models|agents)\[\d+\]\.share$")
_ZH_FULL_YEAR_TOKEN_BEFORE_RE = re.compile(
    r"全年(?:的)?\s*(?:Token|token|词元)\s*(?:总量|总数|总额|用量)?\s*"
    r"(?:的|中|里|当中)?\s*(?:份额|占比|比例)?\s*"
    r"(?:是|为|达到|达|占了?|：|:|=)?\s*$",
    re.I,
)
_ZH_FULL_YEAR_TOKEN_AFTER_RE = re.compile(
    r"^\s*(?:的|属于|来自|占|是)?\s*全年(?:的)?\s*(?:Token|token|词元)\s*"
    r"(?:总量|总数|总额|用量)?\s*(?:份额|占比|比例)?",
    re.I,
)
_EN_YEAR_RE = r"(?:year(?:['’]s)?|full[-\s]?year(?:['’]s)?|whole[-\s]?year(?:['’]s)?|all[-\s]?year(?:['’]s)?|annual)"
_EN_FULL_YEAR_TOKEN_AFTER_RE = re.compile(
    r"^\s*(?:of|in|from)?\s*(?:(?:the|all|your|total)\s+)*"
    r"(?:(?:" + _EN_YEAR_RE + r")\s+(?:total\s+)?tokens?\b(?:\s+(?:total|usage|used))?"
    r"|(?:total\s+)?tokens?\b(?:\s+(?:total|usage|used))?\s+"
    r"(?:for|in|across)\s+(?:the\s+)?(?:" + _EN_YEAR_RE + r")\b)",
    re.I,
)
_EN_FULL_YEAR_TOKEN_BEFORE_RE = re.compile(
    r"(?:share|percentage|proportion|ratio)\s+of\s+(?:(?:the|all|your|total)\s+)*"
    + _EN_YEAR_RE + r"\s+(?:total\s+)?tokens?\b(?:\s+(?:total|usage))?\s*"
    r"(?:is|was|are|were|at|=|:|of)?\s*$",
    re.I,
)
_ZH_FRONTED_YEAR_TOKEN_RE = re.compile(
    r"^\s*(?:在\s*)?全年(?:的)?\s*(?:Token|token|词元)\s*(?:里|中|当中|内)?\s*[,，]",
    re.I,
)
_EN_FRONTED_YEAR_TOKEN_RE = re.compile(
    r"^\s*(?:of|from|among)\s+(?:(?:the|all|your|total)\s+)*"
    + _EN_YEAR_RE + r"\s+(?:total\s+)?tokens?\b\s*[,，]",
    re.I,
)
_MODEL_TOOL_MISNAME_RE = re.compile(r"工具|\btools?\b", re.I)
_ALLOWED_MODEL_TOOL_LABEL_RE = re.compile(
    r"(?:主力)?模型\s*(?:与|和|及|/|、|&|＆)\s*工具"
    r"|工具\s*(?:与|和|及|/|、|&|＆)\s*模型"
    r"|\bmodels?\s*(?:&|and|/)\s*tools?\b|\btools?\s*(?:&|and|/)\s*models?\b",
    re.I,
)
_NEGATED_TOOL_RE = re.compile(
    r"不是工具|并非工具|不算工具|\bnot\s+(?:a\s+)?tools?\b|\bisn['’]t\s+(?:a\s+)?tools?\b",
    re.I,
)


def _share_claim_reason(raw_text: str, start: int, end: int,
                        matched: list[dict[str, Any]]) -> str:
    """模型 / Agent 的 Token 份额声明必须写清全年 Token 分母；模型不得被称作工具。"""
    share_paths = [str(candidate.get("path") or "") for candidate in matched
                   if _SHARE_PATH_RE.match(str(candidate.get("path") or ""))]
    if not share_paths:
        return ""
    seg_start, seg_end = _sentence_bounds(raw_text, start)
    sentence = raw_text[seg_start:seg_end]
    before = raw_text[seg_start:start]
    after = raw_text[end:seg_end]
    has_denominator = bool(
        _ZH_FULL_YEAR_TOKEN_BEFORE_RE.search(before)
        or _ZH_FULL_YEAR_TOKEN_AFTER_RE.match(after)
        or _EN_FULL_YEAR_TOKEN_BEFORE_RE.search(before)
        or _EN_FULL_YEAR_TOKEN_AFTER_RE.match(after)
        or _ZH_FRONTED_YEAR_TOKEN_RE.match(sentence)
        or _EN_FRONTED_YEAR_TOKEN_RE.match(sentence)
    )
    if not has_denominator:
        return "模型 / Agent 份额缺少全年 Token 分母"
    if any(path.startswith("models[") for path in share_paths):
        cleaned = _ALLOWED_MODEL_TOOL_LABEL_RE.sub(" ", sentence)
        cleaned = _NEGATED_TOOL_RE.sub(" ", cleaned)
        if _MODEL_TOOL_MISNAME_RE.search(cleaned):
            return "模型份额句把模型误称为工具"
    return ""


def _dialogue_percent(raw_text: str, start: int, end: int) -> bool:
    """百分比是否在说「对话占比」；按整句识别前置分母，名称绑定另由整句负责。"""
    after = raw_text[end:end + 64]
    before = raw_text[max(0, start - 64):start]
    if re.match(r"(?i)^\s*(?:的|of\s+)?(?:(?:all|the|your|total|annual|year'?s)\s+)*"
                r"(?:tokens?|词元|负载|load|usage|cost|费用|上下文|context)\b", after):
        return False
    unit = r"(?:对话|会话)"
    modifiers = r"(?:(?:全年|所有|全部|总)\s*)?"
    if (re.match(r"^\s*(?:的|属于|来自|用于|用在|落在|发生在)?\s*" + modifiers + unit, after)
            or re.match(r"^\s*(?:和|与|及|、|,|，|and)\s*\d+(?:\.\d+)?\s*[%％]\s*"
                        r"(?:的|属于|来自|用于|用在|落在|发生在)?\s*" + modifiers + unit,
                        after, re.I)):
        return True
    if re.search(unit + r"(?:总数|数量)?\s*(?:(?:中|里)\s*)?(?:的\s*)?"
                 r"(?:(?:占比|比例|份额|权重)\s*)?"
                 r"(?:占到|占|为|是|有|达到|达)?\s*[:：=]?\s*$", before):
        return True
    en_unit = r"(?:sessions?|conversations?|dialogues?)"
    en_modifiers = r"(?:(?:all|the|your|total|year'?s|annual)\s+)*"
    if (re.match(r"(?i)^\s*(?:of\s+)?" + en_modifiers + en_unit + r"\b", after)
            or re.match(r"(?i)^\s*(?:and|,|，)\s*\d+(?:\.\d+)?\s*[%％]\s*(?:of\s+)?"
                        + en_modifiers + en_unit + r"\b", after)):
        return True
    if re.search(r"(?i)" + en_unit + r"(?:\s+(?:share|ratio|proportion|percentage))?\s*"
                 r"(?:is|was|are|were|at|of|:|=)?\s*$", before):
        return True

    seg_start, seg_end = _sentence_bounds(raw_text, start)
    sentence = raw_text[seg_start:seg_end]
    prefix = raw_text[seg_start:start]
    if re.match(r"^\s*(?:在\s*)?(?:(?:所有|全部|全年|这些|你的)\s*)?"
                r"(?:\d[\d,]*\s*(?:个|场)?\s*)?(?:对话|会话)\s*(?:中|里|当中)\s*"
                r"(?:[，,：:；;]|$)", prefix):
        return True
    if re.search(r"(?i)(?:^|[,，；;。])\s*(?:of|among|across|within|in|out\s+of)\s+"
                 r"(?:(?:all|the|your|total|these|those|our|annual|year'?s)\s+)*"
                 r"(?:\d[\d,]*\s+)?(?:sessions|conversations|dialogues)\b[^,，。]{0,80}[,，]",
                 prefix):
        return True
    if re.search(r"(?i)\b(?:share|percentage|proportion|ratio)\s+of\s+"
                 r"(?:(?:all|the|your|total|these|those|our|annual|year'?s)\s+)*"
                 r"(?:sessions|conversations|dialogues)\b", prefix):
        return True
    return False


def _row_mentions(text: str, census: dict) -> list[tuple[int, int, str, int, dict, str]]:
    low = text.casefold()
    raw: list[tuple[int, int, str, int, dict, str]] = []
    for key in ("agents", "models"):
        for index, row in enumerate(_list(census, key)):
            if not isinstance(row, dict):
                continue
            aliases = {str(row.get(field) or "").strip().casefold()
                       for field in ("name", "id")}
            for alias in aliases:
                if not alias:
                    continue
                start = 0
                while True:
                    pos = low.find(alias, start)
                    if pos < 0:
                        break
                    raw.append((pos, pos + len(alias), key, index, row, alias))
                    start = pos + len(alias)
    chosen: list[tuple[int, int, str, int, dict, str]] = []
    for candidate in sorted(raw, key=lambda item: (-(item[1] - item[0]), item[0])):
        if any(not (candidate[1] <= other[0] or other[1] <= candidate[0]) for other in chosen):
            continue
        chosen.append(candidate)
    chosen.sort(key=lambda item: item[0])
    out: list[tuple[int, int, str, int, dict, str]] = []
    for candidate in chosen:
        if not any(candidate[:4] == other[:4] for other in out):
            out.append(candidate)
    return out


def _dialogue_share_target(raw_text: str, claim_start: int, claim_end: int,
                           census: dict) -> tuple[int, int, str, int, dict, str] | None:
    """按同一句里的名称和顺序给对话百分比找唯一对象；对象不明返回 None。"""
    seg_start, seg_end = _sentence_bounds(raw_text, claim_start)
    segment = raw_text[seg_start:seg_end]
    mentions = [(m[0] + seg_start, m[1] + seg_start, m[2], m[3], m[4], m[5])
                for m in _row_mentions(segment, census)]
    if not mentions:
        return None
    percents = [(m.start() + seg_start, m.end() + seg_start)
                for m in _PERCENT_TOKEN_RE.finditer(segment)]
    current = (claim_start, claim_end)
    if percents:
        for percent in percents:
            if percent[0] <= claim_start < percent[1]:
                current = percent
                break
    rows = {(m[2], m[3]) for m in mentions}
    mentions_before = bool(percents) and all(m[1] <= p[0] for m in mentions for p in percents)
    claims_before = bool(percents) and all(p[1] <= m[0] for p in percents for m in mentions)
    if len(percents) == len(mentions) and (mentions_before or claims_before):
        index = min(range(len(percents)), key=lambda idx: abs(percents[idx][0] - current[0]))
        return mentions[index]
    if len(rows) > 1 and (mentions_before or claims_before):
        return None

    def distance(mention: tuple[int, int, str, int, dict, str], percent: tuple[int, int]) -> int:
        if mention[1] <= percent[0]:
            return percent[0] - mention[1]
        if percent[1] <= mention[0]:
            return mention[0] - percent[1]
        return 0

    scored = sorted(((distance(m, current), m) for m in mentions), key=lambda item: item[0])
    best = scored[0][0]
    winners = {(m[2], m[3]): m for dist, m in scored if dist == best}
    if len(winners) != 1:
        return None
    return next(iter(winners.values()))


def _dialogue_share_candidates(census: dict, whole: str, start: int,
                               end: int) -> tuple[list[dict[str, Any]], set[str]]:
    target = _dialogue_share_target(whole, start, end, census)
    if target is None:
        return [], set()
    _mstart, _mend, key, index, row, _alias = target
    total = _num(census, "sessions", "total")
    sessions = _num(row, "sessions")
    support = {f"{key}[{index}].sessions", "sessions.total"}
    if total <= 0 or not math.isfinite(total) or not math.isfinite(sessions):
        return [], support
    item = _candidate(f"{key}[{index}].session_share", sessions / total, "ratio", support)
    return ([item], item["support"]) if item else ([], set())


def _percent_candidates(census: dict, clause: str, *, whole: str = "",
                        claim_start: int = -1,
                        claim_end: int = -1) -> tuple[list[dict[str, Any]], set[str]]:
    low = clause.casefold()
    tokens_ok = bool(_bill_flags(census).get("tokens"))
    token_specs = billing.ratio_specs(census.get("tokens")) if tokens_ok else {}
    if re.search(r"缓存命中|命中缓存|cache[ -]?hit|hit cache", low):
        if not tokens_ok:
            return [], set()
        spec = token_specs.get("cache_hit_ratio")
        if not isinstance(spec, dict) or not spec.get("available"):
            return [], set()
        item = _candidate("tokens.cache_hit_ratio", spec.get("ratio"),
                          "ratio", {"tokens.cache_hit_ratio"})
        if item:
            item["ratio_spec"] = spec
        return ([item], item["support"]) if item else ([], set())
    if re.search(r"凌晨|半夜|夜间|夜里|after midnight|at night|night share|overnight", low):
        item = _candidate("activity.night_share", _at(census, "activity", "night_share"),
                          "ratio", {"activity.night_share"})
        return ([item], item["support"]) if item else ([], set())
    if re.search(r"周末|weekend", low):
        item = _candidate("activity.weekend_share", _at(census, "activity", "weekend_share"),
                          "ratio", {"activity.weekend_share"})
        return ([item], item["support"]) if item else ([], set())
    if re.search(r"读上下文|读入|reading context|read context|input ratio|输入占比|新输入|fresh input|input share", low):
        if not tokens_ok:
            return [], set()
        spec = token_specs.get("input_ratio")
        if not isinstance(spec, dict) or not spec.get("available"):
            return [], set()
        item = _candidate("tokens.input_ratio", spec.get("ratio"),
                          "ratio", {"tokens.input_ratio"})
        if item:
            item["ratio_spec"] = spec
        return ([item], item["support"]) if item else ([], set())
    if re.search(r"写(?:了)?出来|写出|written out|output ratio|output share|真正写出", low):
        spec = _output_ratio_spec(census.get("tokens"))
        if not spec:
            return [], set()
        item = _candidate("tokens.output_ratio", spec.get("ratio"), "ratio",
                          {"tokens.output_ratio"})
        if item:
            item["ratio_spec"] = spec
            return ([item], item["support"])
        return [], set()
    if re.search(r"后台|子\s*agent|subagent|spawned|delegated|派活", low):
        item = _candidate("activity.subagent_ratio", _at(census, "activity", "subagent_ratio"),
                          "ratio", {"activity.subagent_ratio"})
        return ([item], item["support"]) if item else ([], set())
    full_text = whole or clause
    start = claim_start if claim_start >= 0 else max(full_text.find("%"), full_text.find("％"))
    end = claim_end if claim_end >= 0 else (start + 1 if start >= 0 else -1)
    if start >= 0 and _dialogue_percent(full_text, start, end):
        return _dialogue_share_candidates(census, full_text, start, end)
    shares_ok = _shares_available(census)
    models = _mentioned_rows(clause, census, "models")
    if models:
        if not shares_ok:
            return [], set()
        rows = _list(census, "models")
        items = []
        for row in models:
            index = rows.index(row)
            item = _candidate(f"models[{index}].share", row.get("share"), "ratio",
                              {"models.count", "tokens.total"})
            if item:
                items.append(item)
        return items, {"models.count", "tokens.total"}
    agents = _mentioned_rows(clause, census, "agents")
    if agents:
        if not shares_ok:
            return [], set()
        rows = _list(census, "agents")
        items = []
        for row in agents:
            index = rows.index(row)
            item = _candidate(f"agents[{index}].share", row.get("share"), "ratio",
                              {"agents.count", "sessions.total"})
            if item:
                items.append(item)
        return items, {"agents.count", "sessions.total"}
    if re.search(r"主力|模型|\bmodel\b|model share|of the load|carried|leaned on", low):
        if not shares_ok:
            return [], set()
        items = []
        for index, row in enumerate(_list(census, "models")):
            if isinstance(row, dict):
                item = _candidate(f"models[{index}].share", row.get("share"), "ratio",
                                  {"models.count", "tokens.total"})
                if item:
                    items.append(item)
        return items, {"models.count", "tokens.total"}
    # 没有更细的指标词时，只允许百分比匹配比例字段；绝不拿计数 / Token / 天数顶替。
    items: list[dict[str, Any]] = []
    support: set[str] = set()
    ratio_fields: list[tuple[str, Any, str, dict[str, Any] | None]] = []
    if tokens_ok:
        for key in ("cache_hit_ratio", "input_ratio", "new_input_ratio", "output_ratio"):
            spec = token_specs.get(key)
            if isinstance(spec, dict) and spec.get("available"):
                ratio_fields.append((f"tokens.{key}", spec.get("ratio"), f"tokens.{key}", spec))
    ratio_fields.extend((
        ("activity.night_share", _at(census, "activity", "night_share"), "activity.night_share", None),
        ("activity.weekend_share", _at(census, "activity", "weekend_share"), "activity.weekend_share", None),
        ("activity.subagent_ratio", _at(census, "activity", "subagent_ratio"), "activity.subagent_ratio", None),
    ))
    for path, value, key, spec in ratio_fields:
        item = _candidate(path, value, "ratio", {key})
        if item:
            if spec is not None:
                item["ratio_spec"] = spec
            items.append(item)
            support.update(item["support"])
    if shares_ok:
        for index, row in enumerate(_list(census, "models")):
            if isinstance(row, dict):
                item = _candidate(f"models[{index}].share", row.get("share"), "ratio",
                                  {"models.count", "tokens.total"})
                if item:
                    items.append(item)
                    support.update(item["support"])
        for index, row in enumerate(_list(census, "agents")):
            if isinstance(row, dict):
                item = _candidate(f"agents[{index}].share", row.get("share"), "ratio",
                                  {"agents.count", "sessions.total"})
                if item:
                    items.append(item)
                    support.update(item["support"])
    return items, support


def _topic_support(text: str, census: dict) -> set[str]:
    """句中出现但没有带数字的指标词也可为附加 evidence 提供语义边界。"""
    low = str(text or "").casefold()
    support: set[str] = set()
    if re.search(r"\b(?:sessions?|conversations?|prompts?)\b|对话|场", low):
        support.update({"sessions.total", "sessions.human", "sessions.spawned"})
    if re.search(r"\btokens?\b|词元", low):
        support.update({"tokens.total", "tokens.input", "tokens.output",
                        "tokens.cached_input", "tokens.cache_write", "tokens.cache_hit_ratio"})
    if re.search(r"\b(?:agents?|tools?)\b|智能体|工具", low):
        support.update({"agents.count", "sessions.total", "sessions.spawned"})
    if re.search(r"\bmodels?\b|模型", low):
        support.update({"models.count", "tokens.total"})
    if re.search(r"\bprojects?\b|项目", low):
        support.update({"projects.count", "projects.top.count"})
    duration_conflict = bool(_DAY_DURATION_CONFLICT_RE.search(low))
    if (re.search(r"活跃|有记录|连肝|连续|天|\bdays?\b|streak|active|on record", low)
            and not duration_conflict):
        support.update({"activity.days_active", "activity.streak_days"})
    if re.search(r"分钟|时长|停留|跨度|\bduration\b|\bminutes?\b|\bstay(?:s|ed|ing)?\b|"
                 r"\bsession\s+(?:span|length)\b|"
                 r"\blongest\s+continuous\s+(?:stay|session|stretch|period|use|span)\b", low):
        support.add("activity.longest_session_minutes")
    if re.search(r"账单|花费|费用|折合|美元|\bcost\b|\bspent\b|ledger|bill|\$", low):
        support.add("cost.usd")
    if re.search(r"缓存|cache", low):
        support.update({"tokens.cache_hit_ratio", "tokens.total"})
    if re.search(r"凌晨|半夜|最晚|after midnight|latest night|overnight", low):
        support.update({"activity.night_share", "activity.latest_night.local_time",
                        "activity.latest_night"})
    if re.search(r"周末|weekend", low):
        support.add("activity.weekend_share")
    if re.search(r"最忙|最狠|单日|busiest|heaviest|single day", low):
        support.update({"activity.busiest_day.date", "activity.busiest_day.sessions",
                        "activity.busiest_day.tokens", "activity.busiest_day"})
    if re.search(r"日期|月|日|date|month|day", low):
        support.update(path for path, _value in _date_time_facts(census)[0])
    # 句中点到真实项目名时，项目证据可以为其背景背书。
    for row in _list(census, "projects", "top"):
        if isinstance(row, dict) and str(row.get("name") or "").strip():
            name = str(row["name"]).strip().casefold()
            if name in low:
                support.update({"projects.count", "projects.top.count"})
    return support


def _fallback_number_ok(raw: str, allowed: set[str], values: list[float]) -> bool:
    """未带指标/单位的数字仍按既有允许池校验；有 K/M/B 后缀时按绝对量比对，不把单位丢掉。"""
    norm = _norm_num(raw)
    if norm in allowed:
        return True
    parsed = _scalar_of(raw)
    if parsed is None:
        return False
    number, unit = parsed
    if unit == "%":
        candidates = [number / 100.0]
    elif unit == "B":
        candidates = [number * 1e9]
    elif unit == "M":
        candidates = [number * 1e6]
    elif unit == "K":
        candidates = [number * 1e3]
    else:
        candidates = [number]
    return any(abs(candidate - real) <= max(0.005 * abs(real), 0.51)
               for candidate in candidates for real in values)


def fact_claim_reason(text: Any, census: Any, *, evidence: Any = None) -> str:
    """数字 / 单位 / 指标 / evidence 的确定性绑定；返回空串表示全部成立。

    这不是“数字是否在 census 某处出现”的全池搜索：每个带指标或单位的数字只认它
    对应的那条路径。`evidence` 给出时，每条声明都必须有对应证据，且附加证据也必须
    落在这句真正说到的指标范围内。
    """
    raw_text = str(text or "")
    census = census if isinstance(census, dict) else {}
    if not raw_text.strip():
        return ""
    flags = _bill_flags(census)
    allowed = _allowed_numbers(census)
    values = _allowed_values(census)
    claims: list[dict[str, Any]] = []

    # 1) 收集日期 / 时间（先标保护区间，避免 2026-12-14、04:25 的碎片被当成独立计数）。
    protected: list[tuple[int, int]] = []
    dates, times = _date_time_facts(census)
    time_values = {value for _path, value in times}
    def _date_support(item_value: str, start: int, end: int) -> set[str]:
        support = {path for path, item in dates if item == item_value}
        around = raw_text[max(0, start - 24):min(len(raw_text), end + 24)].casefold()
        if re.search(r"最忙|最狠|单日|busiest|heaviest|peak day|single day", around):
            support = {path for path in support if path.startswith("activity.busiest_day")}
        return support

    for match in _ISO_DATE_RE.finditer(raw_text):
        protected.append(match.span())
        year, month, day = (int(part) for part in match.groups())
        value = f"{year:04d}-{month:02d}-{day:02d}"
        support = _date_support(value, match.start(), match.end())
        if not support:
            return f"日期无对应事实：{match.group(0)}"
        claims.append({"kind": "date", "support": support, "raw": match.group(0)})
    for match in _CN_DATE_RE.finditer(raw_text):
        if any(start <= match.start() and match.end() <= end for start, end in protected):
            continue
        protected.append(match.span())
        month, day = int(match.group(1)), int(match.group(2))
        support = _date_support("", match.start(), match.end()) or {
            path for path, item in dates if int(item[5:7]) == month and int(item[8:10]) == day}
        around = raw_text[max(0, match.start() - 24):min(len(raw_text), match.end() + 24)].casefold()
        if re.search(r"最忙|最狠|单日|busiest|heaviest|peak day|single day", around):
            support = {path for path in support if path.startswith("activity.busiest_day")}
        if not support:
            return f"日期无对应事实：{match.group(0)}"
        claims.append({"kind": "date", "support": support, "raw": match.group(0)})
    for match in _CN_MONTH_RE.finditer(raw_text):
        if any(start <= match.start() and match.end() <= end for start, end in protected):
            continue
        protected.append(match.span())
        month = int(match.group(1))
        support = {path for path, item in dates if int(item[5:7]) == month}
        if not support:
            return f"月份无对应事实：{match.group(0)}"
        claims.append({"kind": "date", "support": support, "raw": match.group(0)})
    for match in _CLOCK_RE.finditer(raw_text):
        if any(start <= match.start() and match.end() <= end for start, end in protected):
            continue
        protected.append(match.span())
        value = match.group(1).zfill(5)
        if value not in time_values:
            return f"时间无对应事实：{match.group(1)}"
        support = {path for path, item in times if item == value}
        claims.append({"kind": "time", "support": support, "raw": match.group(1)})

    # 2) 词数项目声明（中英文数词都能进绑定，不靠阿拉伯数字一条路）。
    project_count_values = _project_count_claims(raw_text)
    if project_count_values:
        count = _int(census, "projects", "count")
        for claimed in project_count_values:
            if claimed != count:
                return f"项目数量与 census 不一致：{claimed} != {count}"
        claims.append({"kind": "projects", "support": {"projects.count"}})

    # 3) 逐 token 解析指标 / 单位；保护区间里的数字留给上面的日期 / 时间声明。
    for match in _CLAIM_NUM_RE.finditer(raw_text):
        start, end = match.span()
        if any(lo <= start and end <= hi for lo, hi in protected):
            continue
        raw = match.group(0)
        parsed = _claim_scalar(raw)
        if parsed is None:
            return f"数字无法解析：{raw}"
        number, unit = parsed
        clause_start = max(raw_text.rfind(char, 0, start) for char in _CLAUSE_BREAKS) + 1
        rights = [raw_text.find(char, end) for char in _CLAUSE_BREAKS]
        clause_end = min((pos for pos in rights if pos >= 0), default=len(raw_text))
        raw_clause = raw_text[clause_start:clause_end]
        leading = len(raw_clause) - len(raw_clause.lstrip())
        clause = raw_clause.strip()
        rel_start, rel_end = start - clause_start - leading, end - clause_start - leading
        low = clause.casefold()
        before = raw_text[max(0, start - 12):start]
        tail = raw_text[end:end + 36]
        currency = (raw.lstrip().startswith("$")
                    or bool(re.search(r"(?i)(?:US?\$|\bUSD|美元|美金)\s*$", before))
                    or bool(re.match(r"(?i)^\s*(?:USD|US\$|美元|美金|dollars?)\b", tail)))
        prefix_claim = raw_text[clause_start:start].strip().casefold()
        fixed: tuple[str, str, str] | None = None  # (metric, path, kind)
        if currency:
            fixed = ("cost", "cost.usd", "cost")
        elif unit == "%" or raw.rstrip().endswith("%"):
            fixed = ("percent", "", "ratio")
        elif re.match(r"(?i)^\s*[- ]?\s*(?:个)?\s*tokens?\b", tail):
            fixed = ("tokens", "", "tokens")
        elif re.match(r"(?i)^\s+of\s+\d[\d,]*\s+(?:sessions?|conversations?|dialogues?)\b", tail):
            fixed = ("sessions", "", "count")
        elif re.match(r"(?i)^\s*(?:个|场|次|条)?\s*(?:对话|场(?!景)|sessions?\b|conversations?\b)", tail):
            fixed = ("sessions", "", "count")
        elif re.match(r"(?i)^\s*(?:个|款)?\s*(?:AI\s*)?(?:Agents?|智能体)", tail):
            fixed = ("agents", "", "count")
        elif re.match(r"(?i)^\s*(?:个|款)?\s*(?:models?\b|模型)", tail):
            fixed = ("models", "", "count")
        elif re.match(r"(?i)^\s*(?:个|款)?\s*(?:projects?\b|项目)", tail):
            fixed = ("projects", "", "count")
        elif re.match(r"(?i)^\s*(?:个)?\s*(?:活跃(?:天|日)(?:数)?|active[\s-]+days?\b)", tail):
            fixed = ("days", "", "count")
        elif re.match(r"(?i)^\s+(?:(?:consecutive|straight|unbroken|active)\s+)+days?\b", tail):
            fixed = ("days", "", "count")
        elif re.match(r"(?i)^\s*[- ]?\s*(?:个)?\s*(?:days?\b|天|日(?![期]))", tail):
            fixed = ("days", "", "count")
        elif re.match(r"(?i)^\s*(?:分钟|minutes?\b)", tail):
            fixed = ("minutes", "", "count")
        elif (re.match(r"^\s*个\s*(?:丢给|留给|跑了|派给)", tail)
              or re.match(r"^\s*个(?=\s*(?:[，,。.!！?？；;]|$))", tail)):
            if re.search(r"后台|子\s*agent|subagent|spawned|派活|delegated", low):
                fixed = ("sessions", "", "count")
            else:
                mentioned = {(key, index) for _s, _e, key, index, _row, _alias
                             in _row_mentions(clause, census)}
                if not mentioned:
                    mentioned = {(key, index) for _s, _e, key, index, _row, _alias
                                 in _row_mentions(raw_text, census)}
                if len(mentioned) == 1 and re.search(r"对话|session|conversation|跑了|ran|用于|used", raw_text, re.I):
                    fixed = ("sessions", "", "count")
        elif re.match(r"(?i)^\s*(?:个)?\s*(?:场|sessions?\b|conversations?\b)", tail):
            fixed = ("sessions", "", "count")
        elif re.search(
                r"(?i)(?:总\s*)?(?:tokens?|词元)\s*(?:总数|总量|用量|消耗|count|total|used)?\s*(?:是|为|有|达到|：|:|=)?\s*$",
                prefix_claim):
            fixed = ("tokens", "", "tokens")
        elif re.search(
                r"(?i)(?:总会话|对话|sessions?|conversations?)\s*(?:总数|总量|数量|数|count|total)?\s*"
                r"(?:是|为|有|达到|：|:|=)?\s*$", prefix_claim):
            fixed = ("sessions", "", "count")
        elif re.search(
                r"(?i)(?:活跃(?:天|日)(?:数)?|active\s+days?|最长(?:连肝|连续)|longest\s+streak|streak)"
                r"\s*(?:是|为|有|达到|：|:|=)?\s*$", prefix_claim):
            fixed = ("days", "", "count")
        elif re.search(r"(?i)(?:agents?|智能体)\s*(?:总数|数量|数|count|total)?\s*(?:是|为|有|：|:|=)?\s*$",
                       prefix_claim):
            fixed = ("agents", "", "count")
        elif re.search(r"(?i)(?:models?|模型)\s*(?:总数|数量|数|count|total)?\s*(?:是|为|有|：|:|=)?\s*$",
                       prefix_claim):
            fixed = ("models", "", "count")
        elif re.search(
                r"(?i)(?:账单|花费|费用|花掉了|花了|折合|cost|spent|bill|usd|美元|美金)"
                r"\s*(?:是|为|有|约|about|was|is|：|:|=)?\s*$", prefix_claim):
            fixed = ("cost", "", "cost")

        if fixed is not None:
            metric, path, kind = fixed
            if metric == "cost":
                kind = "cost"
                if flags.get("cost"):
                    candidates = [item for item in (
                        _candidate("cost.usd", _at(census, "cost", "usd"), "cost", {"cost.usd"}),
                    ) if item]
                    support = {"cost.usd"}
                else:
                    candidates, support = [], set()
            elif metric == "percent":
                candidates, support = _percent_candidates(
                    census, clause, whole=raw_text, claim_start=start, claim_end=end)
            elif metric == "tokens":
                resolved = _token_candidates(census, clause)
                candidates, support = resolved if resolved is not None else ([], set())
            elif metric == "sessions":
                resolved = _session_candidates(census, clause, raw_text, rel_start, rel_end)
                candidates, support = resolved if resolved is not None else ([], set())
            elif metric == "days":
                candidates, support = _day_candidates(census, clause, rel_start, rel_end)
            elif metric == "projects":
                item = _candidate("projects.count", _at(census, "projects", "count"),
                                  "count", {"projects.count"})
                candidates, support = ([item], item["support"]) if item else ([], set())
            elif metric == "agents":
                item = _candidate("agents.count", float(len(_list(census, "agents"))),
                                  "count", {"agents.count"})
                candidates, support = ([item], item["support"]) if item else ([], set())
            elif metric == "models":
                item = _candidate("models.count", float(len(_list(census, "models"))),
                                  "count", {"models.count"})
                candidates, support = ([item], item["support"]) if item else ([], set())
            elif metric == "minutes":
                item = _candidate("activity.longest_session_minutes",
                                  _at(census, "activity", "longest_session_minutes"),
                                  "count", {"activity.longest_session_minutes"})
                candidates, support = ([item], item["support"]) if item else ([], set())
            else:
                candidates, support = [], set()
            if not candidates:
                return f"指标没有可用事实：{metric}"
            matched = [candidate for candidate in candidates
                       if _claim_matches(raw, unit, number, candidate["value"], kind,
                                         ratio_spec=candidate.get("ratio_spec"))]
            if not matched:
                return f"数字与指标不匹配：{raw.strip()} / {metric}"
            if metric == "percent":
                share_reason = _share_claim_reason(raw_text, start, end, matched)
                if share_reason:
                    return share_reason
            claims.extend({"kind": kind, "support": set(candidate["support"]), "raw": raw}
                          for candidate in matched)
            continue

        # 没有指标词的 K/M/B 数字仍按绝对量比对；没有单位的数字走既有全池容差。
        if unit in {"K", "M", "B", "%"} and not _fallback_number_ok(raw, allowed, values):
            return f"数字不在事实池：{raw}"
        if unit == "" and not _fallback_number_ok(raw, allowed, values):
            return f"数字不在事实池：{raw}"

    # 4) evidence 不是“在白名单里”就够：逐条声明都要有对应证据，附加证据也要落在本句指标域内。
    if evidence is not None:
        keys = [str(key) for key in (evidence if isinstance(evidence, (list, tuple)) else [evidence])
                if isinstance(key, str) and key.strip()]
        if claims:
            key_set = set(keys)
            # 每一条独立声明都必须被证据覆盖；只有一条证据不能替另一条指标背书。
            for claim in claims:
                if not (key_set & claim["support"]):
                    return "证据与句中指标不一致"
            union = set().union(*(claim["support"] for claim in claims)) | _topic_support(raw_text, census)
            if any(key not in union for key in keys):
                return "证据与本句指标域不一致"
        elif keys:
            topics = _topic_support(raw_text, census)
            if topics and any(key not in topics for key in keys):
                return "证据与本句话题不一致"
    return ""


def language_allow_terms(census: Any, *extra: Any) -> tuple[str, ...]:
    """给字段级语言校验用的专名 / 品牌 / 原话词典（从当前 census 取，不靠猜语言）。"""
    terms: list[str] = []
    data = census if isinstance(census, dict) else {}

    def add(value: Any) -> None:
        if isinstance(value, str):
            text = value.strip()
            if text:
                terms.append(text)

    for key in ("agents", "models"):
        for row in _list(data, key):
            if isinstance(row, dict):
                add(row.get("name"))
                add(row.get("id"))
    for row in _list(data, "projects", "top"):
        if isinstance(row, dict):
            add(row.get("name"))
    for path in (("activity", "busiest_day"), ("activity", "latest_night")):
        row = _at(data, *path)
        if isinstance(row, dict):
            add(row.get("project"))
            add(row.get("name"))
            add(row.get("quote"))
            add(row.get("text"))
    for key in ("prompt_pool", "quotes"):
        for item in _list(data, key):
            if isinstance(item, str):
                add(item)
    latest = _at(data, "activity", "latest_night")
    if isinstance(latest, dict):
        add(latest.get("text"))
        add(latest.get("quote"))
    for item in extra:
        if isinstance(item, str):
            add(item)
        elif isinstance(item, (list, tuple, set)):
            for value in item:
                add(value)
    return tuple(dict.fromkeys(terms))


def _allowed_values(census: dict) -> list[float]:
    """数字池的数值形态（给容差比对用）：所有标量 + 由 pct 反推的比例值。"""
    out: list[float] = [0.0]

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            out.append(float(len(node)))
            for value in node:
                walk(value)
        elif isinstance(node, bool) or node is None:
            return
        elif isinstance(node, (int, float)):
            out.append(float(node))
        elif isinstance(node, str):
            for token in _NUM_RE.findall(node):
                parsed = _scalar_of(token)
                if parsed is None:
                    continue
                number, unit = parsed
                out.append(number)
                if unit == "%":
                    out.append(number / 100.0)
                elif unit == "B":
                    out.append(number * 1e9)
                elif unit == "M":
                    out.append(number * 1e6)
                elif unit == "K":
                    out.append(number * 1e3)

    walk(_claim_pool_census(census) if isinstance(census, dict) else {})
    return out


def _strict_identity(census: dict) -> bool:
    projects = census.get("projects") if isinstance(census.get("projects"), dict) else {}
    return (projects.get("identity_schema") == PROJECT_IDENTITY_SCHEMA
            or any(isinstance(row, dict) and row.get("project_id") for row in (projects.get("top") or [])))


def _project_copy_conflict(text: str, census: dict) -> bool:
    """当前口径下，模型文案不得改项目数、不得在无项目时把零散记录写成项目。"""
    if not _strict_identity(census):
        return False
    value = str(text or "")
    if UNNAMED_PROJECT_LABEL in value:
        return False
    count = _int(census, "projects", "count")
    if any(claimed != count for claimed in _project_count_claims(value)):
        return True
    return count <= 0 and bool(re.search(r"项目|\bprojects?\b", value, re.I))


def _copies_raw_theme_title(text: Any, themes: dict | None) -> bool:
    """零散记录盘面：仅拦整句照搬主题名和 D-02 实测的已知残句拼接。

    比对对象只来自本次 themes 文档；整句照搬忽略外层空白、引号、大小写和句末标点。
    已知残句是实测把「零散记录」与「主要在 <主题名>」硬拼（主题名落在「在…」后悬空）；
    完整句里自然出现主题名不属于这两种情况，必须保留。
    """
    if not isinstance(themes, dict):
        return False
    rows = themes.get("themes")
    if not isinstance(rows, list):
        return False

    edge_punctuation = " \t\r\n\"'“”‘’「」『』《》()（）[]【】。.!！?？…"

    def fold(value: Any) -> str:
        raw = re.sub(r"\s+", " ", str(value or "").strip()).casefold()
        return raw.strip(edge_punctuation).strip()

    body = fold(text)
    if not body:
        return False
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = fold(row.get("title"))
        if not title:
            continue
        if body == title:
            return True
        # D-02 原实测残句：「这一年留下的零散记录，主要在排障上的来回」。
        incomplete_frame = (
            r"(?:这一年(?:里)?留下的|这一年的)?零散记录[，,]\s*(?:主要)?在\s*"
            + re.escape(title)
        )
        if re.fullmatch(incomplete_frame, body):
            return True
    return False


def _label_row_key(row: dict) -> tuple[str, str, str, str]:
    """标签卡行的口径键：id / 文案 / 说明 / 档位任一不同都算旧标签。"""
    return (str(row.get("id") or "").strip(), str(row.get("label") or "").strip(),
            str(row.get("desc") or "").strip(), str(row.get("tier") or "").strip())


def _labels_note_ok(text: str, labels: list[dict]) -> bool:
    """P4 的 labels_note 只能复述本轮最终标签；旧标签、未知标签或没有标签时的非空句都清掉。"""
    note = str(text or "").strip()
    if not note:
        return True
    if re.search(r"本次读到的记录里有\s*(?:一|1)\s*款\s*(?:AI\s*)?Agent|"
                 r"(?:1|one)\s+AI\s+agent\s+in\s+the\s+records?\s+read|"
                 r"横跨\s*\d+\s*款\s*AI\s*Agent|\bAcross\s+\d+\s+AI\s+agents\b",
                 note, re.I):
        return False
    if not labels:
        return False
    allowed = {str(row.get("label") or "").strip().casefold() for row in labels
               if isinstance(row, dict) and str(row.get("label") or "").strip()}
    try:
        from . import badges
        known_raw = getattr(badges, "KNOWN_LABELS", ())
        known = [str(name) for name in known_raw if isinstance(name, str) and name.strip()]
    except ImportError:
        known = []
    known = list(dict.fromkeys(known + [str(row.get("label") or "").strip() for row in labels
                                       if isinstance(row, dict) and str(row.get("label") or "").strip()]))
    low = note.casefold()
    occupied = [False] * len(low)
    mentioned: list[str] = []
    # 长标签先认领区间，避免「千亿烧钱大户」里的「烧钱大户」被同时算成另一个标签。
    for name in sorted(known, key=len, reverse=True):
        needle = name.casefold()
        start = 0
        while needle:
            index = low.find(needle, start)
            if index < 0:
                break
            end = index + len(needle)
            if not any(occupied[index:end]):
                mentioned.append(needle)
                occupied[index:end] = [True] * len(needle)
            start = end
    if any(name not in allowed for name in mentioned):
        return False
    # 冒号前允许是称号前缀（如「白昼匠人：」），冒号后的正文只能由最终标签组成。
    body = low
    for colon in ("：", ":"):
        if colon in body:
            body = body.split(colon, 1)[1]
            break
    for name in sorted(allowed, key=len, reverse=True):
        body = body.replace(name, " ")
    return re.sub(r"[\W_]+", "", body) == ""


def _slot_context(census: dict, lang: str) -> dict[str, Any]:
    """一次可展示事实视图：Token / 金额可用性分开，比例规格、语言词表、数字池都从这里取。"""
    view = _billing_view(census, lang)
    total = view.get("total") if isinstance(view.get("total"), dict) else {}
    cost = view.get("cost") if isinstance(view.get("cost"), dict) else {}
    return {
        "lang": lang,
        "view": view,
        "tokens_ok": bool(view.get("available") is True and total.get("available") is True),
        "cost_ok": bool(cost.get("available") is True),
        "output_spec": _billing_output_ratio(view),
        "allowed": _allowed_numbers(census),
        "values": _allowed_values(census),
        "language_terms": language_allow_terms(census),
        "final_labels": copy.deepcopy(_label_rows(census, lang))[:LABEL_CAP],
    }


def _bill_claim_bad(text: str, ctx: dict[str, Any]) -> bool:
    """账单不完整时禁止精确 Token / 成本声明；Token 缺量 / 金额缺价分开判定。"""
    if not ctx.get("tokens_ok") and _TOKEN_CLAIM_RE.search(text):
        return True
    if not ctx.get("cost_ok") and _COST_CLAIM_RE.search(text):
        return True
    return False


def _slot_reason(slot: str, field: str, text: str, census: dict,
                 ctx: dict[str, Any], *, anchor_numbers: bool = True,
                 themes: dict | None = None) -> str:
    """模型 / 兜底共用的字段闸门：空串 = 通过；否则返回首次拒绝原因。"""
    lang = ctx["lang"]
    hits = banned_hits(text, lang)
    if hits:
        return f"禁用词或键名：{hits[0]}"
    if _project_copy_conflict(text, census):
        return "项目口径冲突"
    if _bill_claim_bad(text, ctx):
        return "账单不完整却声明精确 Token 或金额"
    if not localization.field_language_ok(text, lang, allowed_terms=ctx["language_terms"]):
        return "字段语言不符"
    if slot == "p1" and not bill_claim_ok(text, census):
        return "金额或账单状态不符"
    if slot == "p1" and field == "output_line" and ctx.get("output_spec") is not None:
        spec = ctx.get("output_spec")
        if not _output_ratio_claims_ok(text, spec):
            return "输出占比不符合规范展示精度"
    if slot == "p4" and not project_count_claim_ok(text, census):
        return "项目数量与 census 不一致"
    if (anchor_numbers and slot == "p4" and field == "headline"
            and _projects_unnamed(census) and _copies_raw_theme_title(text, themes)):
        return "照搬原始主题短语"
    if slot == "p4" and field == "labels_note" and not _labels_note_ok(text, ctx["final_labels"]):
        return "标签句与最终标签不一致"
    if slot == "p1" and _P1_SAVINGS_RE.search(text):
        return "P1 不得写缓存省钱或原价"
    if (slot == "p3" and _P3_STOPPED_RE.search(text)
            and not p3_headline_earned_from_census(census)):
        return "P3 夸张句无准入资格"
    if anchor_numbers:
        fact_reason = fact_claim_reason(text, census)
        if fact_reason:
            return f"事实不符：{fact_reason}"
        if not _numbers_ok(text, ctx["allowed"], ctx["values"]):
            return "数字不在事实池"
    return ""


def _select_slot_text(slot: str, field: str, facts: dict[str, str], census: dict, lang: str,
                      ctx: dict[str, Any] | None, *, themes: dict | None = None) -> str:
    """逐一选择通过同一事实 / 语言 / 隐私闸门的候选；全不合格才退到契约允许的空串。"""
    ctx = ctx or _slot_context(census, lang)
    for candidate in _candidate_texts(slot, field, facts, lang, census):
        if not _slot_reason(slot, field, candidate, census, ctx,
                            anchor_numbers=True, themes=themes):
            return candidate
    return ""


def scrub(narrative: dict, census: dict, *, anchor_numbers: bool = True,
          themes: dict | None = None) -> dict:
    """自检并替换：返回 {"narrative":…, "dropped":[…], "rejections":[…]}。

    规则：
      - 命中禁用词 / census 键名路径串的那一句 → 换成兜底句（同一槽位），槽位 id 记进 dropped；
      - `anchor_numbers=True`（模型写的文案）时，句中出现 census 里找不到的数字 → 同样换兜底；
      - 零散记录盘面的模型 `p4.headline` 整句照搬主题名或命中已知残句结构 → 换回既有离线兜底；
      - P5 的句子由 angles 负责，这里只挡禁用词与键名；insight 被挡就整条丢掉，全丢光才用兜底视角。
      - 被拒槽位的替换不是把旧 base 原样塞回，而是用同一闸门逐一选择安全候选；候选必须自身通过
        同一校验，二次 validate / scrub 不再新增拒绝。
    """
    census = census if isinstance(census, dict) else {}
    data = copy.deepcopy(narrative) if isinstance(narrative, dict) else {}
    lang = _norm_lang(str(data.get("lang") or DEFAULT_LANG))
    # 兜底视角**不许**拿 p5 自己当输入（F8 实测：脏的 card_badge / insights 会原样被兜底句接回来，
    # 于是禁用词照样上屏，dropped 记了却没人修）。这里只给 census，由 angles 的确定性分支重算一遍。
    fallback = offline(census, angle=None, lang=lang)
    facts = _facts(census, lang)
    ctx = _slot_context(census, lang)
    final_labels = copy.deepcopy(fallback.get("labels") or [])[:LABEL_CAP]
    ctx["final_labels"] = final_labels
    language_terms = ctx["language_terms"]

    dropped: list[str] = []
    rejections: list[dict[str, str]] = []

    def refuse(slot_id: str, reason: str) -> None:
        rejections.append({"slot": slot_id, "reason": reason})
        log.debug("叙事 %s 被拒绝（%s），改用安全候选", slot_id, reason)

    for slot, fields in (("p1", ("headline", "input_line", "output_line", "bill_note")),
                         ("p2", ("headline", "agent_note", "model_note")),
                         ("p3", ("headline", "busiest_note", "late_note")),
                         ("p4", ("headline", "labels_note"))):
        block = data.get(slot) if isinstance(data.get(slot), dict) else {}
        for field in fields:
            raw = block.get(field)
            text = raw if isinstance(raw, str) else ""
            replacement = _select_slot_text(slot, field, facts, census, lang, ctx=ctx, themes=themes)
            if not text.strip():
                block[field] = replacement
                continue
            if slot == "p1" and field == "output_line" and ctx.get("output_spec") is None:
                reason = "" if text.strip() == replacement.strip() else "输出占比不可用"
            else:
                reason = _slot_reason(slot, field, text, census, ctx,
                                      anchor_numbers=anchor_numbers, themes=themes)
            if not reason:
                block[field] = text
                continue
            refuse(f"{slot}.{field}", reason)
            dropped.append(f"{slot}.{field}")
            block[field] = replacement
        data[slot] = {field: str(block.get(field) or "") for field in fields}

    p5_in = data.get("p5") if isinstance(data.get("p5"), dict) else {}
    p5_base = fallback["p5"]

    def p5_insight_ok(text: str, evidence: list[str]) -> bool:
        return not (
            banned_hits(text, lang) or _bill_claim_bad(text, ctx)
            or _project_copy_conflict(text, census)
            or not localization.field_language_ok(text, lang, allowed_terms=language_terms)
            or not bill_claim_ok(text, census) or not project_count_claim_ok(text, census)
            or fact_claim_reason(text, census, evidence=evidence)
        )

    clean_insights: list[dict[str, Any]] = []
    for index, item in enumerate(p5_in.get("insights") if isinstance(p5_in.get("insights"), list) else []):
        row = item if isinstance(item, dict) else {}
        text = str(row.get("text") or "").strip()
        evidence = [str(k) for k in (row.get("evidence") or []) if isinstance(k, str)]
        if text and not p5_insight_ok(text, evidence):
            refuse(f"p5.insights[{index}]", "P5 insight 未通过禁用词 / 账单 / 语言 / 事实校验")
            dropped.append(f"p5.insights[{index}]")
            continue
        if text:
            clean_insights.append({"text": text,
                                   "evidence": evidence})
    if not clean_insights and p5_base.get("insights"):
        safe_base: list[dict[str, Any]] = []
        for item in p5_base.get("insights") or []:
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "").strip()
            evidence = [str(k) for k in (item.get("evidence") or []) if isinstance(k, str)]
            if text and p5_insight_ok(text, evidence):
                safe_base.append({"text": text, "evidence": evidence})
        clean_insights = safe_base[:3]
        if p5_in.get("insights"):
            dropped.append("p5.insights")

    # 称号与副标题：card_badge 是主字段，verdict_title 必须与它逐字相同（§3.1 字段契约）
    badge = _scrub_p5_field(p5_in, "card_badge", p5_base, dropped, "p5.card_badge", lang,
                            census=census, allowed_terms=language_terms, ctx=ctx, refuse=refuse)
    if not badge:
        badge = _scrub_p5_field(p5_in, "verdict_title", p5_base, dropped, "p5.verdict_title", lang,
                                census=census, allowed_terms=language_terms, ctx=ctx, refuse=refuse)
    subtitle = _scrub_p5_field(p5_in, "subtitle", p5_base, dropped, "p5.subtitle", lang,
                               census=census, allowed_terms=language_terms, ctx=ctx, refuse=refuse)
    data["p5"] = {
        "skin": _norm_angle(p5_in.get("skin") or p5_in.get("angle") or p5_base.get("skin")),
        "card_badge": badge,
        "subtitle": subtitle,
        "angle": _norm_angle(p5_in.get("angle") or p5_in.get("skin") or p5_base.get("angle")),
        "angle_title": subtitle,
        "verdict_title": badge,
        "insights": clean_insights[:3],
        "golden_quote": _scrub_p5_field(p5_in, "golden_quote", p5_base, dropped, "p5.golden_quote",
                                        lang, skip_language=True, ctx=ctx, refuse=refuse),
        "golden_quote_source": _quote_source_of(p5_in.get("golden_quote_source"),
                                                       p5_base.get("golden_quote_source")),
        "mini_stats": copy.deepcopy(p5_base.get("mini_stats") or []),
    }
    # 标签卡：一条一条过闸（标签名与说明都会上屏），与最终 badges 不符的旧行留痕后丢弃；
    # 最终数组始终取本轮重算出的标签（空列表也覆盖旧值），模型/旧缓存不能把旧标签带回来。
    expected_labels = {_label_row_key(row): row for row in final_labels if isinstance(row, dict)}
    for index, item in enumerate(data.get("labels") if isinstance(data.get("labels"), list) else []):
        row = item if isinstance(item, dict) else {}
        text = f"{row.get('label') or ''} {row.get('desc') or ''}"
        if (not str(row.get("label") or "").strip() or banned_hits(text, lang)
                or not localization.field_language_ok(text, lang, allowed_terms=language_terms)
                or _label_row_key(row) not in expected_labels):
            dropped.append(f"labels[{index}]")
    data["labels"] = copy.deepcopy(final_labels)
    data["lang"] = lang
    data.setdefault("engine", "llm")
    return {"narrative": data, "dropped": dropped, "rejections": rejections}


def _scrub_p5_field(p5_in: dict, field: str, p5_base: dict, dropped: list[str], slot_id: str,
                    language: str = "zh", *,
                    ctx: dict[str, Any] | None,
                    census: dict | None = None,
                    allowed_terms: tuple[str, ...] = (), skip_language: bool = False,
                    refuse: Callable[[str, str], None] | None = None) -> str:
    """P5 的单个文本字段：过同一禁用词 / 账单 / 语言 / 事实闸门；坏句换安全候选并记 dropped。"""
    if ctx is None and isinstance(census, dict):
        ctx = _slot_context(census, language)

    def reason(value: str) -> str:
        if banned_hits(value, language):
            return "禁用词或键名"
        if skip_language:
            return ""
        if ctx is not None and _bill_claim_bad(value, ctx):
            return "账单不完整却声明精确 Token 或金额"
        if not localization.field_language_ok(value, language, allowed_terms=allowed_terms):
            return "字段语言不符"
        if census is not None:
            if not bill_claim_ok(value, census):
                return "金额或账单状态不符"
            fact_reason = fact_claim_reason(value, census)
            if fact_reason:
                return f"事实不符：{fact_reason}"
        return ""

    text = p5_in.get(field)
    if isinstance(text, str) and text.strip():
        why = reason(text)
        if not why:
            return text.strip()
        if refuse is not None:
            refuse(slot_id, why)
        dropped.append(slot_id)
    for candidate in (p5_base.get(field), ""):
        if isinstance(candidate, str) and candidate.strip() and not reason(candidate.strip()):
            return candidate.strip()
    return ""


def validate(narrative: dict, census: dict) -> dict:
    """向后对齐别名：v1 的 `validate` 在这里就是 v3.3 的 `scrub`（返回同样的 {"narrative","dropped"}）。"""
    return scrub(narrative, census, anchor_numbers=False)


# ---------------------------------------------------------------- 提示词
_PROMPT_PREFIXES = ("tokens.", "cost.", "sessions.", "scan.", "activity.", "projects.",
                    "keywords.", "archetype.", "models.count", "agents.count", "badges.count")


def _prompt_keys(census: dict) -> str:
    """给模型看的键目录（它不该写键名，但 P5 的 evidence 要对着这套路径引用；这里只作对照表）。"""
    keys = sorted(k for k in evidence_index(census) if k.startswith(_PROMPT_PREFIXES))
    return "、".join(keys[:60]) if keys else "（空）"


def prompt(census: dict, lang: str = DEFAULT_LANG, *, angle: Any = None,
           semantic: dict | None = None, themes: dict | None = None) -> str:
    """拼一次生成用的完整提示词：主模板（内嵌切片 JSON + 视角与主题线索）。

    模型只被要求写 P1–P4（P5 归 angles）；切片是唯一事实源，切片里没有的数字不许写。
    """
    from ..prompts import render  # 延迟 import：避免 import narrative 时就把提示词加载器拉起来

    census = census if isinstance(census, dict) else {}
    lang = _norm_lang(lang)
    cut = slices(census)
    angle_id = _norm_angle(angle) if not isinstance(angle, dict) else _norm_angle(angle.get("angle"))
    _, angle_label = _TONE_LABELS[angle_id]
    theme_titles = [str(t.get("title") or "") for t in (themes or {}).get("themes", [])
                    if isinstance(t, dict)] if isinstance(themes, dict) else []
    project_names = [str(p.get("name") or "") for p in (semantic or {}).get("projects", [])
                     if isinstance(p, dict)] if isinstance(semantic, dict) else []
    rendered = render(
        "steps/annual_report",
        slices=to_json(cut),
        lang=lang,
        year=str(_int(census, "year")),
        empty="true" if census.get("empty") else "false",
        budget=str(cut["meta"]["budget"]),
        estimated=str(cut["meta"]["estimated_tokens"]),
        max_agents=str(min(len(_list(census, "agents")), AGENT_CAP)),
        evidence_keys=_prompt_keys(census),
        angle_hint=f"{angle_label}（{angle_id}）",
        themes_hint="、".join(x for x in theme_titles[:6] if x) or "（还没有）",
        projects_hint="、".join(x for x in project_names[:6] if x) or "（还没有）",
        localization_rules=localization.prompt_rules("narrative", lang),
    )
    view = _billing_view(census, lang)
    if (not census.get("empty") and not view.get("available")
            and str(view.get("status") or "") != "empty"):
        rendered = rendered.replace(
            "- `p1.input_line`：读 vs 缓存（`input_ratio_pct` + `cache_hit_pct`）；"
            "`p1.output_line`：真正写出来的比例（`output_ratio_pct`）。",
            "- `p1.input_line`：账单不完整、切片没有比例时留空，不补 0；"
            "`p1.output_line`：按切片的输出上报状态说明是否已上报及暂无法计算占比，不写比例。",
        )
        rendered = rendered.replace(
            "`output_ratio_pct` 是「真正写出来」的比例，",
            "`output_ratio_pct` 为空表示占比不可计算，",
        )
        rendered = rendered.replace(
            "- `p1.headline`：总量 + Agent 款数，一句话（例：「2026，你在 11 个 AI Agent 上一共烧了 114.73B Token」）。",
            "- `p1.headline`：切片没有精确总量时留空，不写总 Token、不补 0；"
            "有精确总量时照切片写总量 + Agent 款数。",
        )
        rendered = rendered.replace(
            "- `p1.bill_note`：只写折合官方 API 价（`cost_usd`），一句话说完；省下的钱与原价不许提。",
            "- `p1.bill_note`：只写切片给出的折合官方 API 价（`cost_usd`）；切片没有完整金额时留空，"
            "不补 0；省下的钱与原价不许提。",
        )
        if lang == "zh":
            rendered += (
                "\n\n账单不完整时的补充规则（优先于上文字段说明）：切片没有精确总量或比例时，"
                "不要写总 Token，不要补 0，也不要编造占比；`p1.output_line` 按切片中的输出上报状态来写，"
                "输出已上报就写“输出已上报，因账单不完整，暂无法计算占比。”，只有输出确实缺报才写输出未上报。"
            )
        else:
            rendered += (
                "\n\nAdditional rule for an incomplete bill (overrides the field notes above): "
                "when the slices omit an exact total or share, never write a token total, substitute 0, "
                "or invent a ratio. Write `p1.output_line` from the slice's reported state for output: "
                "when output was reported, say that output was reported but the bill is incomplete so "
                "the output share cannot be calculated yet; say output was not reported only when it truly was not."
            )
    return rendered


# ---------------------------------------------------------------- 生成
def _angle_key(angle: Any) -> str:
    """缓存键里的视角部分：传 dict 就用它自带的 angle，传字符串就归一，None 记 auto。"""
    if isinstance(angle, dict):
        return _norm_angle(angle.get("angle"))
    if angle is None:
        return "auto"
    return _norm_angle(angle)


def _cache_key(angle: Any, lang: str) -> str:
    """缓存键：视角 + 语言（换视角不该重扫盘、也不该重调模型）。"""
    return f"{_angle_key(angle)}@{lang}"


_STAGE_SHAPES = ("p1", "p2", "p3", "p4")


class _CompatStageDocument(dict):
    """D 接口未合并时的同形载体：仍是普通映射，诊断只挂属性。"""

    def __init__(self, *args: Any, stage_diagnostic: dict | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._stage_diagnostic = dict(stage_diagnostic) if isinstance(stage_diagnostic, dict) else None


def _stage_parse_detail(raw: Any, stage: str = "narrative") -> dict[str, Any]:
    """走 D 的 llm.stage_parse_detail；在 D 未合并的工作树里用兼容实现返回同形结果。"""
    from . import llm
    detail_fn = getattr(llm, "stage_parse_detail", None)
    if callable(detail_fn):
        detail = detail_fn(raw, stage)
        if isinstance(detail, dict):
            return detail
    if isinstance(raw, dict):
        data = raw
    elif raw is None or not isinstance(raw, str) or not raw.strip():
        return {"data": None, "parse_result": "empty_body", "fallback_reason": "empty_body"}
    else:
        try:
            parser = getattr(llm, "parse_stage_json", None)
            if callable(parser):
                data = parser(raw, stage)
            else:
                parse_json = getattr(llm, "parse_json", None)
                if callable(parse_json):
                    data = parse_json(raw)
                else:
                    start, end = raw.find("{"), raw.rfind("}")
                    data = json.loads(raw[start:end + 1]) if start >= 0 and end > start else None
        except (TypeError, ValueError, KeyError, IndexError, AttributeError, RuntimeError):
            data = None
        if data is None:
            reason = "truncated" if "{" in raw and raw.count("{") > raw.count("}") else "invalid_json"
            return {"data": None, "parse_result": reason, "fallback_reason": reason}
    if isinstance(data, dict) and any(isinstance(data.get(key), dict) for key in _STAGE_SHAPES):
        return {"data": data, "parse_result": "ok", "fallback_reason": None}
    return {"data": None, "parse_result": "schema_mismatch", "fallback_reason": "schema_mismatch"}


def _load_stage_json(text: Any, stage: str = "narrative") -> dict | None:
    """按阶段解析 JSON：优先 D 的 llm.parse_stage_json(raw, stage)，未合并时兼容 llm.parse_json。"""
    from . import llm
    parser = getattr(llm, "parse_stage_json", None)
    if callable(parser):
        try:
            data = parser(text, stage)
        except (TypeError, ValueError, KeyError, IndexError, AttributeError, RuntimeError) as exc:
            log.debug("叙事 %s JSON 解析失败：%s", stage, type(exc).__name__)
            return None
        return data if isinstance(data, dict) else None
    return _stage_parse_detail(text, stage).get("data")


def _stage_make_diagnostic(stage: str, **kwargs: Any) -> dict[str, Any]:
    from . import llm
    fn = getattr(llm, "make_stage_diagnostic", None)
    if callable(fn):
        return fn(stage, **kwargs)
    return {
        "stage": stage,
        "attempted": bool(kwargs.get("attempted", False)),
        "finish_reason": kwargs.get("finish_reason") or None,
        "body_length": max(0, int(kwargs.get("body_length") or 0)),
        "parse_result": str(kwargs.get("parse_result") or "not_attempted"),
        "accepted_slots": max(0, int(kwargs.get("accepted_slots") or 0)),
        "fallback_reason": kwargs.get("fallback_reason") or None,
    }


def _stage_skipped_diagnostic(stage: str, reason: str) -> dict[str, Any]:
    from . import llm
    fn = getattr(llm, "skipped_stage_diagnostic", None)
    if callable(fn):
        return fn(stage, reason)
    return _stage_make_diagnostic(stage, attempted=False, fallback_reason=reason)


def _stage_attach(doc: dict[str, Any], diagnostic: dict[str, Any] | None) -> dict[str, Any]:
    from . import llm
    fn = getattr(llm, "attach_stage_diagnostic", None)
    if callable(fn):
        return fn(doc, diagnostic)
    return _CompatStageDocument(doc, stage_diagnostic=diagnostic)


def _stage_read(doc: Any) -> dict[str, Any] | None:
    from . import llm
    fn = getattr(llm, "stage_diagnostic", None)
    if callable(fn):
        value = fn(doc)
        if isinstance(value, dict):
            return value
    if isinstance(doc, _CompatStageDocument) and isinstance(getattr(doc, "_stage_diagnostic", None), dict):
        return dict(doc._stage_diagnostic)
    if isinstance(doc, dict) and isinstance(doc.get("_stage_diagnostic"), dict):
        return dict(doc["_stage_diagnostic"])
    return None


def _stage_invoke(call: Callable[..., Any], prompt_text: str, *, retry: bool = False) -> Any:
    from . import llm
    fn = getattr(llm, "invoke_stage_call", None)
    if callable(fn):
        return fn(call, prompt_text, retry=retry)
    system = getattr(llm, "JSON_ONLY_SYSTEM", "")
    try:
        return call(prompt_text, system=system)
    except TypeError:
        return call(prompt_text)


def _stage_finish_reason(call: Any) -> str | None:
    from . import llm
    fn = getattr(llm, "call_finish_reason", None)
    if callable(fn):
        return fn(call)
    value = getattr(call, "finish_reason", None)
    return value.strip() if isinstance(value, str) and value.strip() else None


def _stage_error_kind(call: Any) -> str | None:
    from . import llm
    fn = getattr(llm, "call_error_kind", None)
    if callable(fn):
        return fn(call)
    for attr in ("last_error_kind", "error_kind", "_last_error_kind"):
        value = getattr(call, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _stage_is_privacy_error(error: BaseException) -> bool:
    from . import llm
    fn = getattr(llm, "is_privacy_error", None)
    if callable(fn):
        return bool(fn(error))
    names = [cls.__name__.lower() for cls in type(error).__mro__]
    return any("privacy" in name for name in names) or "privacy" in str(error).lower()


def _narrative_repair_prompt(census: dict[str, Any], lang: str) -> str:
    """一次短结构修复：只给脱敏切片与必需 JSON 形状，不混入评审 / 评分指令。"""
    cut = slices(census)
    facts = to_json(cut)
    if lang == "en":
        return (
            "The previous reply did not contain a complete usable JSON object. "
            "Reply now with exactly one complete JSON object only: no explanation, reasoning, or code fences.\n"
            f"Use only this desensitized fact slice:\n{facts}\n"
            "Required shape: "
            '{"p1":{"headline":"...","input_line":"...","output_line":"...","bill_note":"..."},'
            '"p2":{"headline":"...","agent_note":"...","model_note":"..."},'
            '"p3":{"headline":"...","busiest_note":"...","late_note":"..."},'
            '"p4":{"headline":"...","labels_note":"..."}}\n'
            "Use only facts present in the slice; omit unsupported clauses and do not output p5."
        )
    return (
        "上一次回复没有形成完整可用的 JSON 对象。现在只返回一个完整、配平的 JSON 对象："
        "不要解释、思考过程或代码围栏。\n"
        f"只依据下面这份已脱敏事实切片：\n{facts}\n"
        "必需形状："
        '{"p1":{"headline":"...","input_line":"...","output_line":"...","bill_note":"..."},'
        '"p2":{"headline":"...","agent_note":"...","model_note":"..."},'
        '"p3":{"headline":"...","busiest_note":"...","late_note":"..."},'
        '"p4":{"headline":"...","labels_note":"..."}}\n'
        "只写切片中有依据的内容，缺依据就省略相应分句；不要输出 p5。"
    )


def _load_json(text: Any) -> dict | None:
    """兼容旧调用名：叙事阶段统一走 D 的结构化解析入口。"""
    return _load_stage_json(text, "narrative")


def _stitch(payload: dict, fallback: dict) -> dict:
    """模型 JSON → 五屏形状：只接收 P1–P4 的文案字段，缺的槽位用兜底补（等 scrub 逐句裁决）。

    这里只做 trim / 取字段，不猜语法或改写句子；零散记录照搬主题标题的窄兜底在 scrub。
    P5 一律用 fallback 里的（= angles 的结果）：契约 §7 把视角文案的归属划给 angles.py，
    模型自己写的那份即使返回了也不采纳。
    """
    out = copy.deepcopy(fallback)
    out["engine"] = "llm"
    for slot, fields in (("p1", ("headline", "input_line", "output_line", "bill_note")),
                         ("p2", ("headline", "agent_note", "model_note")),
                         ("p3", ("headline", "busiest_note", "late_note")),
                         ("p4", ("headline", "labels_note"))):
        incoming = payload.get(slot)
        if not isinstance(incoming, dict):
            continue
        for field in fields:
            value = incoming.get(field)
            if isinstance(value, str) and value.strip():
                out[slot][field] = value.strip()
    return out


def build(census: dict, *, call: Callable[[str], str] | None = None, cache: dict | None = None,
          angle: Any = None, semantic: dict | None = None, themes: dict | None = None,
          lang: str = DEFAULT_LANG, context: Any = None, angles_payload: Any = None) -> dict:
    """产出 5 屏叙事 JSON（渲染唯一认的形状）。

    - `cache` 里已有同皮肤同语言的结果 → 直接返回副本（换皮肤不重扫盘、不重调模型）；
    - `call=None` → 确定性兜底（评测、单测、没有模型时都走这条路），`engine="offline"`；
    - `call` 给出模型输出：解析成功则只取 P1–P4 文案，再过 `scrub`（禁用词 / 键名 / 数字锚定），
      被换掉的槽位记进 `dropped`；解析失败退回兜底并保持 `engine="offline"`；
    - `angle` 可以是皮肤 id、已构建的 angles 结果 dict，或 None（交给 angles.match 判定）；
      P5 的文案永远来自 angles（或本模块的最小兜底），这个函数自己不写视角文案；
    - `context` 是 `FamiliarContext`（§6.2 软依赖）：只往 angles 转，P1–P4 不受影响。
    """
    census = census if isinstance(census, dict) else {}
    lang = _norm_lang(lang)
    if angles_payload is not None:
        angle = angles_payload
    key = _cache_key(angle, lang)
    if isinstance(cache, dict):
        hit = cache.get(key)
        if isinstance(hit, dict):
            cached_diag = _stage_read(hit)
            plain = copy.deepcopy(dict(hit))
            plain.pop("_stage_diagnostic", None)
            return _stage_attach(plain, cached_diag)

    fallback = offline(census, angle=angle, lang=lang, semantic=semantic, themes=themes, context=context)
    dropped: list[str] = []
    diagnostic: dict[str, Any]
    if call is None or census.get("empty"):
        checked = scrub(fallback, census, anchor_numbers=False)
        narrative = checked["narrative"]
        dropped = checked["dropped"]
        reason = "no_material" if census.get("empty") else "not_configured"
        diagnostic = _stage_skipped_diagnostic("narrative", reason)
    else:
        state: dict[str, Any] = {
            "attempted": False, "finish_reason": None, "body_length": 0,
            "parse_result": "not_attempted", "fallback_reason": None,
        }

        def attempt(prompt_text: str, *, repair: bool) -> tuple[dict | None, str | None]:
            state["attempted"] = True
            try:
                raw = _stage_invoke(call, prompt_text, retry=repair)
            except (TypeError, ValueError, KeyError, IndexError, AttributeError,
                    RuntimeError, OSError, StopIteration) as error:
                state["finish_reason"] = _stage_finish_reason(call)
                state["body_length"] = 0
                state["parse_result"] = "not_attempted"
                reason = "privacy_denied" if _stage_is_privacy_error(error) else "service_error"
                state["fallback_reason"] = reason
                log.warning("叙事模型调用失败（%s），退回兜底", type(error).__name__)
                return None, reason
            state["finish_reason"] = _stage_finish_reason(call)
            state["body_length"] = len(raw) if isinstance(raw, str) else 0
            error_kind = _stage_error_kind(call) if raw is None else None
            if error_kind:
                state["parse_result"] = "not_attempted"
                reason = "privacy_denied" if "privacy" in error_kind.lower() else "service_error"
                state["fallback_reason"] = reason
                log.warning("叙事模型调用失败（%s），退回兜底", error_kind)
                return None, reason
            detail = _stage_parse_detail(raw, "narrative")
            state["parse_result"] = str(detail.get("parse_result") or "invalid_json")
            data = detail.get("data") if isinstance(detail.get("data"), dict) else None
            reason = detail.get("fallback_reason")
            if (data is None and state["finish_reason"] == "length"
                    and state["parse_result"] in {"empty_body", "invalid_json"}):
                state["parse_result"] = "truncated"
                reason = "truncated"
            state["fallback_reason"] = reason
            return data, reason

        payload, reason = attempt(
            prompt(census, lang, angle=angle, semantic=semantic, themes=themes), repair=False)
        if payload is None and reason in {"empty_body", "truncated", "invalid_json", "schema_mismatch"}:
            payload, reason = attempt(_narrative_repair_prompt(census, lang), repair=True)
        if payload is None:
            log.warning("叙事模型回包不可用（%s），退回兜底", reason or "unknown")
            checked = scrub(fallback, census, anchor_numbers=False)
            narrative = checked["narrative"]
            dropped = checked["dropped"]
            diagnostic = _stage_make_diagnostic(
                "narrative", attempted=state["attempted"], finish_reason=state["finish_reason"],
                body_length=state["body_length"], parse_result=state["parse_result"],
                accepted_slots=0, fallback_reason=state["fallback_reason"])
        else:
            provided: list[str] = []
            for slot, fields in (("p1", ("headline", "input_line", "output_line", "bill_note")),
                                 ("p2", ("headline", "agent_note", "model_note")),
                                 ("p3", ("headline", "busiest_note", "late_note")),
                                 ("p4", ("headline", "labels_note"))):
                incoming = payload.get(slot)
                if not isinstance(incoming, dict):
                    continue
                for field in fields:
                    value = incoming.get(field)
                    if isinstance(value, str) and value.strip():
                        provided.append(f"{slot}.{field}")
            narrative = _stitch(payload, fallback)
            # P5 的文案归 angles：模型给了 P1–P4 之后，把同一次 call 交给 angles.build 写视角，
            # 这样 P5 也有机会用模型（angles 自己决定要不要用）；angle 传的是已构建结果时直接用那份。
            narrative["p5"] = _build_p5(census, angle, call=call, semantic=semantic, lang=lang,
                                        context=context)
            checked = scrub(narrative, census, anchor_numbers=True, themes=themes)
            narrative = checked["narrative"]
            dropped = checked["dropped"]
            dropped_set = set(dropped)
            accepted = sum(1 for slot_id in provided if slot_id not in dropped_set)
            fallback_reason = state["fallback_reason"]
            if state["parse_result"] == "ok":
                if accepted == 0 and not provided:
                    fallback_reason = "schema_mismatch"
                elif accepted < len(provided) or accepted == 0:
                    fallback_reason = "fact_rejected"
                else:
                    fallback_reason = None
            diagnostic = _stage_make_diagnostic(
                "narrative", attempted=state["attempted"], finish_reason=state["finish_reason"],
                body_length=state["body_length"], parse_result=state["parse_result"],
                accepted_slots=accepted, fallback_reason=fallback_reason)
    narrative["dropped"] = list(dict.fromkeys(dropped))
    # 账单视图是确定性事实：放在模型文案之后挂回，模型回包不能改写四维 / 比例 / 成本。
    narrative["billing"] = _billing_view(census, lang)
    if isinstance(cache, dict):
        cache[key] = _stage_attach(copy.deepcopy(narrative), copy.deepcopy(diagnostic))
    return _stage_attach(narrative, diagnostic)


# ---------------------------------------------------------------- 证据白名单（P5 evidence 校验用）
def evidence_index(census: dict) -> set[str]:
    """白名单：census 里可以拿来当依据的属性路径（点号路径，如 cost.cache_savings_usd）。

    口径与 v1 一致（angles.py 的 evidence 校验吃同一套）：
      - dict 递归展开到标量；list 不展开元素内部路径，改给「条目数」派生键（agents.count …）；
      - 值为 None 的键不登记（activity.latest_night 为 null 时引用它本来就没有依据）；
      - 只登记 census 里真实存在的东西，模型编出来的键（tokens.projected_2031）自然进不来。
    """
    out: set[str] = set()

    def walk(node: Any, prefix: str) -> None:
        if not isinstance(node, dict):
            return
        for key, value in node.items():
            path = f"{prefix}{key}"
            if isinstance(value, dict):
                walk(value, path + ".")
            elif isinstance(value, list):
                out.add(path + ".count")
            elif value is not None:
                out.add(path)

    walk(census if isinstance(census, dict) else {}, "")
    return out
