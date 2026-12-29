# 年度人格 v3（展示层）：六类使用习惯的确定性信号提取、判定与文案生成。
#
# 设计红线（设计包「人格对照.json」+ README.txt + V3_CONTRACT.md 2.1）：
#   - 不修改 census 原有 12 型 archetype；这里只消费 census（优先 persona_signals，缺失时退回历史
#     v33 census 的可核实字段），产出独立的 persona_v3 展示层；
#   - 仅凭晚睡不能判 NIGHT_DEPLOY：必须真的出现「深夜 00–05 点 + 本地模型/部署/量化调试」的对话交叉；
#   - 仅用不同工具分工不足以判 TOOL_EXPLORER：必须真的在同一具名项目里切换 Agent / 模型家族；
#   - 没有明确已授权收藏源（collection_items/plugins 默认 0）不判 DIGITAL_COLLECTOR；
#   - 稀疏 / 极轻度 / 证据不足（如活跃 1–6 天、纯遥测无跨时段交叉证据）诚实降级为
#     OBSERVED_HABIT / art="neutral"，只展示确实践测到的数字，绝不使用预览样例数字；
#   - facts 100% 由确定性实测数字生成（最多 2 项），LLM 只允许润色 copy，且必须过长度、句数、
#     隐私清洗与数字溯源校验，不通过就回退确定性文案。
from __future__ import annotations

import json
import math
import re
from datetime import date
from typing import Any, Callable

from . import localization, privacy
from .semantics import BROKEN_PATH, normalize_report_copy, report_metric_error

PERSONA_ORDER: tuple[str, ...] = (
    "MULTI_WINDOW", "NIGHT_DEPLOY", "DIGITAL_COLLECTOR",
    "DETAIL_REVIEWER", "WORKFLOW_BUILDER", "TOOL_EXPLORER",
)

PERSONA_META: dict[str, dict[str, str]] = {
    "MULTI_WINDOW": {
        "name": "多窗指挥官", "art": "dispatch",
        "line": "一个人在电脑前，三个项目在开工。",
    },
    "NIGHT_DEPLOY": {
        "name": "深夜部署师", "art": "night",
        "line": "睡前再跑一个模型，就一个。",
    },
    "DIGITAL_COLLECTOR": {
        "name": "数字囤货家", "art": "collect",
        "line": "现在用不上，未来的我会感谢我。",
    },
    "DETAIL_REVIEWER": {
        "name": "细节纠察员", "art": "artist",
        "line": "AI 说改好了，你把两版叠在了一起。",
    },
    "WORKFLOW_BUILDER": {
        "name": "自动化筑巢师", "art": "maker",
        "line": "同一件事做两遍，第三遍就交给脚本。",
    },
    "TOOL_EXPLORER": {
        "name": "工具试飞员", "art": "lab",
        "line": "方案刚定，隔壁又发了个新工具。",
    },
}


PERSONA_META_EN: dict[str, dict[str, str]] = {
    "MULTI_WINDOW": {
        "name": "Multi-Window Commander", "art": "dispatch",
        "line": "One person at the desk, three projects running in parallel.",
    },
    "NIGHT_DEPLOY": {
        "name": "Midnight Deployer", "art": "night",
        "line": "One last local model run before bed — just one.",
    },
    "DIGITAL_COLLECTOR": {
        "name": "Digital Archivist", "art": "collect",
        "line": "Not needed today, but future me will be glad I saved it.",
    },
    "DETAIL_REVIEWER": {
        "name": "Pixel-Level Reviewer", "art": "artist",
        "line": "AI said it was fixed, so you overlaid both versions to check.",
    },
    "WORKFLOW_BUILDER": {
        "name": "Workflow Architect", "art": "maker",
        "line": "Do it twice by hand; the third time belongs to a script.",
    },
    "TOOL_EXPLORER": {
        "name": "Tool Test Pilot", "art": "lab",
        "line": "Plan barely locked in, and there is already a new tool to try.",
    },
}

OBSERVED_ID = "OBSERVED_HABIT"
OBSERVED_ART = "neutral"

# 全局防误判门槛：少于 7 个活跃日或对话太薄，一律诚实降级（用户明确要求 1–6 天不硬判）。
MIN_DAYS_FOR_PERSONA = 7
MIN_SESSIONS_FOR_PERSONA = 8
COPY_MAX_WIDTH = 80  # 契约 ≤80 全角
COPY_LLM_MAX_WIDTH = 78  # 给 LLM 的硬上限（任务书要求 ≤78 全角）
PERSONA_COPY_CONTRACT: dict[str, Any] = {
    "min_sentences": 1,
    "max_sentences": 3,
    "min_width": 8.0,
    "max_width": COPY_LLM_MAX_WIDTH,
}
HARDWARE_LEAD_MAX_WIDTH = 22
HARDWARE_BODY_MAX_WIDTH = 62

# ---------------------------------------------------------------- 文本判据（census 扫描与历史 census 共用）

_CODE_FENCE_RE = re.compile(r"```.*?```", re.S)
_INLINE_CODE_RE = re.compile(r"`[^`]{1,240}`")
_URL_RE = re.compile(r"https?://\S+", re.I)
_FILE_TOKEN_RE = re.compile(
    r"\S+\.(?:py|js|ts|tsx|jsx|json|md|html|htm|css|scss|go|rs|java|c|cpp|h|hpp|sh|yaml|yml|toml|lock)\b",
    re.I,
)
_STACK_LINE_RE = re.compile(
    r"^(?:Traceback \(most recent call last\)|File \".+\", line \d+|at [\w.$]+\(|"
    r"Caused by:|[\w.]+(?:Error|Exception):|npm ERR!|error TS\d+)",
    re.I,
)
_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?]+")
_NUM_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
_CN_NUM_RE = re.compile(r"[零〇一二两三四五六七八九十百千万]+")
_MD_RESIDUE_RE = re.compile(r"(?:\*\*|__|^#{1,6}\s|^\s*[-*]\s|`|\[[^\]]*\]\([^)]*\))")
_PLACEHOLDER_RE = re.compile(
    r"(?:TODO|FIXME|TBD|lorem ipsum|\{\{[^}]*\}\}|\{[A-Za-z_][A-Za-z0-9_]*\}|"
    r"示例文案|示例数据|预览样例|占位|demo\s*only|preview\s*only)",
    re.I,
)

# 细节偏差：先认明确「偏差/遗漏/错位」短语，再要求「可核对细节域 + 偏差线索」同时出现；
# 单纯报错 / traceback / 改稿偏好不在此列。
_DETAIL_STRONG_RE = re.compile(
    r"漏掉|遗漏|缺了|少了一个|少了一处|少了个|多了一个|多了一处|偏了|偏左|偏右|偏上|偏下|歪了|"
    r"错字|错别字|写错|填错|算错|换错|对不齐|没对齐|未对齐|显示不全|"
    r"被截断|截断了|溢出|位置不对|颜色不对|大小不对|数字不对|"
    r"单位不对|顺序不对|排版不对|图标不对|图标错|文案不对|文字不对|"
    r"overflow(?:ing|s|ed)?|truncat(?:ing|ed|es|ion)?|dangling|misaligned|not aligned|left out|"
    r"out of bounds|off[- ]by\b|typo\b|"
    r"missing (?:icon|image|button|text|label|value|unit|number|spacing|margin|padding)|"
    r"wrong (?:icon|image|button|text|label|value|unit|number|color|colour|size|position|"
    r"margin|padding|alignment|spelling|date|time|price)",
    re.I,
)
_DETAIL_DOMAIN_RE = re.compile(
    r"像素|px|边距|间距|内边距|外边距|padding|margin|overflow|溢出|图标|icon|字号|字体|"
    r"font(?:[- ]?size)?|对齐|align(?:ment)?|单位|unit|数值|value|排版|layout|typography|"
    r"拼写|spelling|typo|换行|缩进|indent|截断|truncat|色值|圆角|radius|边框|border|宽度|高度|"
    r"位置|顺序|标点|大小写|按钮|button|卡片|card|导航|navbar|页脚|页头|header|footer|"
    r"阴影|shadow|线宽|截图|screenshot|数字|number|日期|date|时间|time|金额|price|图片|image|"
    r"界面|页面|屏幕|菜单|弹窗|留白|栏|screen|page|grid|bento|taskbar|menu|modal|dialog",
    re.I,
)
_DETAIL_CUE_RE = re.compile(
    r"错|不对|应该(?:是|为|在|用)|漏|缺|偏|多了一|少了一|歪|糊|溢出|截断|重叠|遮挡|不一致|"
    r"不匹配|对不上|不齐|换错|写错|丢了|不见了|重复了|被挡|"
    r"fix|wrong|missing|overflow|truncat|off by|misalign|too (?:low|high|left|right|big|small|far|close)|"
    r"not align|broken",
    re.I,
)

# 自动化 / 工作流：强词单独成立；脚本 / skill 这类弱词必须带自动化或迭代线索，
# 避免把「装了个 skill」「写个一次性脚本」当成持续打磨。
_WORKFLOW_STRONG_RE = re.compile(
    r"自动化|自动执行|自动运行|自动备份|自动同步|自动生成|自动触发|定时任务|定时跑|定时执行|"
    r"定时备份|做成.{0,8}自动|改成.{0,8}自动|\bcron\b|\bpipeline\b|流水线|\bhook\b|钩子|"
    r"\bCI\b|github actions|工作流|\bworkflow\b|批处理|一键|自启动|开机自启|\blaunchd\b|"
    r"\bsystemd\b|pre-commit|post-commit|\bmakefile\b|\bdaemon\b|\bwatchdog\b",
    re.I,
)
_WORKFLOW_WEAK_RE = re.compile(r"脚本|\bscript\b|\.sh\b|\bskill\b|技能", re.I)
_WORKFLOW_CUE_RE = re.compile(
    r"自动|定时|每次|以后|后续|重复|迭代|持续|长期|固化|固定|串起来|接上|流程|不用手动|省事|"
    r"批量|一键|封装|复用|帮我写|写个|写一个|搭|做一个|加个|加上|接入|整合|改造|"
    r"scheduled|recurring|every time|each time|instead of|manual|automate|automation|reuse|iterate",
    re.I,
)

# 本地模型 / 本地部署迹象：渠道 local 由 channels.classify 另判，这里管原话里的本地折腾词。
_LOCAL_MODEL_RE = re.compile(
    r"本地部署|本地模型|本地推理|跑本地|模型跑|量化|显存|省显存|显存够|\bvram\b|"
    r"\bollama\b|\bvllm\b|llama(?:[.\-]?cpp)?|\bmlx\b|lm[- ]?studio|\bgguf\b|\bggml\b|"
    r"\bq[2-8]_k\b|\b4090\b|\b4080\b|\b4070\b|\b3090\b|\b2080\b|\baum\b|\boom\b|"
    r"out of memory|local model|local llm|local inference|quantiz|text-generation-webui|"
    r"llamafile|localai",
    re.I,
)


def _match_text(raw: Any) -> str:
    """把一段用户原话洗成判据可看的纯文本：去代码块 / 行内代码 / URL / 文件路径 / 堆栈行。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    text = _CODE_FENCE_RE.sub(" ", text)
    text = _INLINE_CODE_RE.sub(" ", text)
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or _STACK_LINE_RE.match(stripped):
            continue
        lines.append(stripped)
    text = "\n".join(lines)
    text = _URL_RE.sub(" ", text)
    text = _FILE_TOKEN_RE.sub(" ", text)
    return text.strip()


def local_model_text_hit(text: Any) -> bool:
    """原话里是否出现本地部署 / 量化 / 显存 / ollama / vllm / llama / mlx / 4090 / OOM 等迹象。"""
    body = _match_text(text)
    if not body:
        return False
    return bool(_LOCAL_MODEL_RE.search(body))


def scan_text_signals(text: Any) -> tuple[bool, bool, bool]:
    """一次清洗 → (细节偏差, 自动化工作流, 本地模型)。census 扫描与历史 census 提取共用同一把尺子。"""
    body = _match_text(text)
    if not body:
        return False, False, False
    detail = bool(_DETAIL_STRONG_RE.search(body)) or bool(
        _DETAIL_DOMAIN_RE.search(body) and _DETAIL_CUE_RE.search(body))
    workflow = bool(_WORKFLOW_STRONG_RE.search(body)) or bool(
        _WORKFLOW_WEAK_RE.search(body) and _WORKFLOW_CUE_RE.search(body))
    local = bool(_LOCAL_MODEL_RE.search(body))
    return detail, workflow, local


# ---------------------------------------------------------------- 基础工具


def _as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            return default
        return max(0, int(value))
    if isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return default
        return max(0, int(number)) if math.isfinite(number) else default
    return default


def _as_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(float(value)) else default
    if isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return default
        return number if math.isfinite(number) else default
    return default


def _opt_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _opt_list(value: Any) -> list:
    return value if isinstance(value, list) else []


def fullwidth_len(text: Any) -> float:
    """按全角宽度计数：CJK / 全角符号算 1，ASCII 算 0.5。"""
    total = 0.0
    for ch in str(text or ""):
        total += 1.0 if ord(ch) > 127 else 0.5
    return total


def _clean_copy(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _scrub_ok(text: str) -> bool:
    """隐私清洗幂等校验：任何会被 scrub_text 改写的文本都不允许上卡。"""
    try:
        return privacy.scrub_text(text) == text
    except (AttributeError, TypeError, ValueError, KeyError, IndexError, OSError, RuntimeError,
            UnicodeError, LookupError, ArithmeticError):  # 隐私校验器坏掉按不通过处理
        return False


def _collect_texts(census: dict) -> list[str]:
    """历史 census 的原话池（prompt_pool 可能是字符串或带 text 的对象），去重保序。"""
    out: list[str] = []
    seen: set[str] = set()
    for entry in _opt_list(census.get("prompt_pool")):
        raw = entry.get("text") if isinstance(entry, dict) else entry
        if not isinstance(raw, str):
            continue
        text = normalize_report_copy(raw.strip())
        if not text or text in seen:
            continue
        if BROKEN_PATH.search(text) or privacy.MACHINE_TOKEN.search(text) or privacy.is_non_evidence_text(text):
            continue
        seen.add(text)
        out.append(text)
    return out


def _names_from_rows(rows: Any, limit: int = 5) -> list[str]:
    out: list[str] = []
    for row in _opt_list(rows):
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or row.get("id") or "").strip()
        if name and name not in out:
            out.append(name)
        if len(out) >= limit:
            break
    return out


def _project_names(census: dict, semantics: dict | None = None) -> list[str]:
    names: list[str] = []
    projects = _opt_dict(census.get("projects"))
    if projects.get("unnamed") is True and _as_int(projects.get("count")) == 0:
        return names
    for row in _opt_list(projects.get("top")):
        if not isinstance(row, dict) or row.get("unnamed") is True:
            continue
        name = normalize_report_copy(str(row.get("name") or "").strip())
        if name and name not in names:
            names.append(name)
    for row in _opt_list(_opt_dict(semantics).get("projects")):
        if not isinstance(row, dict) or row.get("unnamed") is True:
            continue
        name = normalize_report_copy(str(row.get("name") or "").strip())
        if name and name not in names:
            names.append(name)
    return names


def _theme_titles(themes: dict | None) -> list[str]:
    out: list[str] = []
    for row in _opt_list(_opt_dict(themes).get("themes")):
        if not isinstance(row, dict):
            continue
        title = normalize_report_copy(str(row.get("title") or "").strip())
        if title and title not in out:
            out.append(title)
    return out


_AVAILABILITY_KEYS: tuple[str, ...] = (
    "peak_parallel_agents", "max_daily_projects", "max_daily_agents", "multi_agent_project_days",
    "same_project_tool_switches", "local_model_sessions_all", "local_model_sessions",
    "local_model_nights", "night_local_hours",
    "detail_review_hits", "detail_review_projects", "workflow_automation_hits", "workflow_projects",
    "workflow_max_project_days", "collection_items", "collection_plugins",
)


def _night_evidence(activity: dict) -> dict | None:
    night = activity.get("latest_night")
    if not isinstance(night, dict):
        return None
    return {key: normalize_report_copy(value) if key in {"text", "project"} and isinstance(value, str) else value
            for key, value in night.items()}


def _active_days(activity: dict) -> int:
    return _as_int(activity.get("days_active")) or sum(
        1 for row in _opt_list(activity.get("heatmap")) if isinstance(row, dict)
        and (_as_int(row.get("sessions")) > 0 or _as_int(row.get("tokens")) > 0)
    )


def _fallback_signals(census: dict, semantics: dict | None, themes: dict | None) -> dict:
    """历史 v33 census（无 persona_signals）可核实字段的派生信号。

    能证的（活跃天数、工具/模型/项目数、原话池里的细节/自动化/本地词命中）照实给；
    证不了的（对话区间重叠峰值、单日多项目、同项目切换、深夜本地交集、收藏）保持 0 并标 availability=False，
    绝不靠猜补数。
    """
    activity = _opt_dict(census.get("activity"))
    sessions = _opt_dict(census.get("sessions"))
    tokens = _opt_dict(census.get("tokens"))
    projects = _opt_dict(census.get("projects"))
    agents = _opt_list(census.get("agents"))
    models = _opt_list(census.get("models"))
    channels = _opt_list(census.get("channels"))

    days_active = _active_days(activity)
    sessions_total = _as_int(sessions.get("total"))
    if sessions_total <= 0:
        sessions_total = sum(_as_int(row.get("sessions")) for row in agents if isinstance(row, dict))

    prompt_texts = _collect_texts(census)
    detail_hits = workflow_hits = local_prompt_hits = 0
    for text in prompt_texts:
        detail, workflow, local = scan_text_signals(text)
        detail_hits += 1 if detail else 0
        workflow_hits += 1 if workflow else 0
        local_prompt_hits += 1 if local else 0

    # 明确已授权的收藏源才读；浏览 / 缓存 / 普通 artifacts 不计。
    collection_items = 0
    collection_plugins = 0
    collection_authorized = False
    collection = census.get("collection")
    if isinstance(collection, dict) and collection.get("authorized") is True:
        collection_authorized = True
        collection_items = _as_int(collection.get("items"))
        collection_plugins = _as_int(collection.get("plugins"))

    top_agents = _names_from_rows(agents)
    top_models = _names_from_rows(models)
    project_names = _project_names(census, semantics)
    local_channel = any(
        isinstance(row, dict) and str(row.get("id") or "") == "local"
        and (_as_float(row.get("share")) > 0 or _as_float(row.get("usd")) > 0)
        for row in channels
    )

    night_hours = [_as_int(x) for x in _opt_list(activity.get("hourly"))[:5]]
    if len(night_hours) < 5:
        night_hours += [0] * (5 - len(night_hours))

    latest_night = _night_evidence(activity)
    latest_night_local_hit = False
    if latest_night:
        ltime = str(latest_night.get("local_time") or "").strip()
        m_hour = re.match(r"^(\d{1,2}):\d{2}", ltime)
        if m_hour and 0 <= int(m_hour.group(1)) <= 5:
            if local_model_text_hit(latest_night.get("text")):
                latest_night_local_hit = True

    projects_count = _as_int(projects.get("count"))
    model_rows = [row for row in models if isinstance(row, dict)]
    active_models_count = sum(1 for row in model_rows if _as_int(row.get("sessions")) >= 2)
    if active_models_count == 0 and model_rows:
        active_models_count = sum(1 for row in model_rows if _as_int(row.get("tokens")) > 0)
    pigeonhole_min_models = (
        math.ceil(active_models_count / projects_count)
        if projects_count >= 1 and active_models_count > 0 else 0
    )

    signals: dict[str, Any] = {
        "source": "leg" + "acy_fields",
        "measured": False,
        "has_persona_signals": False,
        # 对话级信号：历史 census 没有逐对话区间 / 原话归属，只能留 0 并明确标不可用。
        "peak_parallel_agents": 0,
        "max_daily_projects": 0,
        "max_daily_agents": 0,
        "multi_agent_project_days": 0,
        "same_project_tool_switches": 0,
        "local_model_sessions_all": 0,
        "local_model_sessions": 0,
        "local_model_nights": 0,
        "night_local_hours": [0, 0, 0, 0, 0],
        "detail_review_hits": int(detail_hits),
        "detail_review_projects": 0,
        "workflow_automation_hits": int(workflow_hits),
        "workflow_projects": 0,
        "workflow_max_project_days": 0,
        "collection_items": int(collection_items),
        "collection_plugins": int(collection_plugins),
        # 可从历史 census 核实的派生事实
        "days_active": int(days_active),
        "sessions_total": int(sessions_total),
        "human_sessions": _as_int(sessions.get("human")),
        "spawned_sessions": _as_int(sessions.get("spawned")),
        "subagent_ratio": _as_float(activity.get("subagent_ratio")),
        "night_sessions": _as_int(activity.get("night_sessions")),
        "night_share": _as_float(activity.get("night_share")),
        "night_hours": night_hours,
        "latest_night": latest_night,
        "latest_night_local_hit": bool(latest_night_local_hit),
        "agents_count": len([row for row in agents if isinstance(row, dict)]),
        "models_count": len(model_rows),
        "active_models_count": int(active_models_count),
        "pigeonhole_min_models_per_project": int(pigeonhole_min_models),
        "projects_count": int(projects_count),
        "top_agents": top_agents,
        "top_models": top_models,
        "top_projects": project_names[:5],
        "themes": _theme_titles(themes),
        "prompt_count": len(prompt_texts),
        "tokens_total": _as_int(tokens.get("total")),
        "local_channel": bool(local_channel),
        "local_model_prompt_hits": int(local_prompt_hits),
        "collection_authorized": bool(collection_authorized),
        "availability": {
            "peak_parallel_agents": False,
            "max_daily_projects": False,
            "max_daily_agents": False,
            "multi_agent_project_days": False,
            "same_project_tool_switches": False,
            "local_model_sessions_all": False,
            "local_model_sessions": False,
            "local_model_nights": False,
            "night_local_hours": False,
            "detail_review_hits": bool(prompt_texts),
            "detail_review_projects": False,
            "workflow_automation_hits": bool(prompt_texts),
            "workflow_projects": False,
            "workflow_max_project_days": False,
            "collection_items": bool(collection_authorized),
            "collection_plugins": bool(collection_authorized),
        },
    }
    return signals


def extract_signals(census: dict, semantics: dict | None = None, themes: dict | None = None) -> dict:
    """提取人格判定信号。

    优先读取 census["persona_signals"]（扫描期由 Session 列表确定性算出）；没有时对历史 v33
    census 走 `_fallback_signals`，并把「实测可用」与「缺席不可用」分别写进 availability，绝不硬凑。
    """
    census = census if isinstance(census, dict) else {}
    raw = census.get("persona_signals")
    if isinstance(raw, dict) and raw:
        activity = _opt_dict(census.get("activity"))
        sessions = _opt_dict(census.get("sessions"))
        tokens = _opt_dict(census.get("tokens"))
        projects = _opt_dict(census.get("projects"))
        agents = _opt_list(census.get("agents"))
        models = _opt_list(census.get("models"))
        availability: dict[str, bool] = {}
        for key in _AVAILABILITY_KEYS:
            availability[key] = key in raw and raw.get(key) is not None
        hours_raw = raw.get("night_local_hours")
        if isinstance(hours_raw, (list, tuple)) and hours_raw:
            hours = [_as_int(x) for x in hours_raw]
        else:
            hours = [0, 0, 0, 0, 0]
            availability["night_local_hours"] = availability["night_local_hours"] and bool(hours_raw)
        if "night_local_hours" in raw and not isinstance(hours_raw, (list, tuple)):
            availability["night_local_hours"] = False

        # 收藏字段：census 侧只会在明确授权收藏源时写非零；这里仍要求带授权标记或来自实测字段。
        collection_authorized = bool(raw.get("collection_authorized")) or bool(
            _as_int(raw.get("collection_items")) > 0 or _as_int(raw.get("collection_plugins")) > 0)

        days_active = _active_days(activity)
        sessions_total = _as_int(sessions.get("total"))
        if sessions_total <= 0:
            sessions_total = sum(_as_int(row.get("sessions")) for row in agents if isinstance(row, dict))
        night_hours = [_as_int(x) for x in _opt_list(activity.get("hourly"))[:5]]
        if len(night_hours) < 5:
            night_hours += [0] * (5 - len(night_hours))

        signals: dict[str, Any] = {
            "source": "persona_signals",
            "measured": True,
            "has_persona_signals": True,
            "peak_parallel_agents": _as_int(raw.get("peak_parallel_agents")),
            "max_daily_projects": _as_int(raw.get("max_daily_projects")),
            "max_daily_agents": _as_int(raw.get("max_daily_agents")),
            "multi_agent_project_days": _as_int(raw.get("multi_agent_project_days")),
            "same_project_tool_switches": _as_int(raw.get("same_project_tool_switches")),
            "local_model_sessions_all": _as_int(raw.get("local_model_sessions_all")),
            "local_model_sessions": _as_int(raw.get("local_model_sessions")),
            "local_model_nights": _as_int(raw.get("local_model_nights")),
            "night_local_hours": hours,
            "detail_review_hits": _as_int(raw.get("detail_review_hits")),
            "detail_review_projects": _as_int(raw.get("detail_review_projects")),
            "workflow_automation_hits": _as_int(raw.get("workflow_automation_hits")),
            "workflow_projects": _as_int(raw.get("workflow_projects")),
            "workflow_max_project_days": _as_int(raw.get("workflow_max_project_days")),
            "collection_items": _as_int(raw.get("collection_items")),
            "collection_plugins": _as_int(raw.get("collection_plugins")),
            "collection_authorized": bool(collection_authorized),
            "days_active": int(days_active),
            "sessions_total": int(sessions_total),
            "human_sessions": _as_int(sessions.get("human")),
            "spawned_sessions": _as_int(sessions.get("spawned")),
            "subagent_ratio": _as_float(activity.get("subagent_ratio")),
            "night_sessions": _as_int(activity.get("night_sessions")),
            "night_share": _as_float(activity.get("night_share")),
            "night_hours": night_hours,
            "latest_night": _night_evidence(activity),
            "agents_count": len([row for row in agents if isinstance(row, dict)]),
            "models_count": len([row for row in models if isinstance(row, dict)]),
            "projects_count": _as_int(projects.get("count")),
            "top_agents": _names_from_rows(agents),
            "top_models": _names_from_rows(models),
            "top_projects": _project_names(census, semantics)[:5],
            "themes": _theme_titles(themes),
            "prompt_count": len(_opt_list(census.get("prompt_pool"))),
            "tokens_total": _as_int(tokens.get("total")),
            "local_channel": any(
                isinstance(row, dict) and str(row.get("id") or "") == "local"
                and (_as_float(row.get("share")) > 0 or _as_float(row.get("usd")) > 0)
                for row in _opt_list(census.get("channels"))
            ),
            "local_model_prompt_hits": 0,
            "availability": availability,
        }
        return signals
    return _fallback_signals(census, semantics, themes)


# ---------------------------------------------------------------- 判定


def _observed_name_and_line(signals: dict) -> tuple[str, str]:
    days = signals.get("days_active", 0)
    sessions = signals.get("sessions_total", 0)
    agents = signals.get("agents_count", 0)
    projects = signals.get("projects_count", 0)
    if days <= 0 and sessions <= 0:
        return "刚开启的记录", "这一页还空着，等下一次敲键盘再写。"
    if days < MIN_DAYS_FOR_PERSONA or sessions < MIN_SESSIONS_FOR_PERSONA:
        if days <= 2:
            return "刚开启的协作", "故事才刚起了个头，先把这几笔真实记录留好。"
        if agents <= 1 and projects <= 1:
            return "专注单线节奏", "这一年不急着铺开，先把一条线走深。"
        return "稳步推进中", "这一年不声不响，手上的活一直在往前走。"
    if agents >= 4 or projects >= 12:
        return "多线探索期", "这一年试过不少工具和项目，还在找最顺手的那条线。"
    if agents <= 1:
        return "专注单线节奏", "这一年只认准一套工具，把一件事做深。"
    return "稳步推进中", "这一年步子不快，但手上的活一直在往前走。"


def _score_personas(signals: dict) -> tuple[dict[str, float], dict[str, bool]]:
    """6 类打分与硬阈值资格。资格=严门槛；分数只用于排序与展示，资格不足的一律压在阈值下。"""
    days = int(signals.get("days_active", 0))
    sessions = int(signals.get("sessions_total", 0))
    measured = bool(signals.get("measured"))
    scores: dict[str, float] = {pid: 0.0 for pid in PERSONA_ORDER}
    eligible: dict[str, bool] = {pid: False for pid in PERSONA_ORDER}

    # 全局样本门槛：稀疏 / 极轻度 / 空盘不进入任何分型。
    sample_ok = days >= MIN_DAYS_FOR_PERSONA and sessions >= MIN_SESSIONS_FOR_PERSONA

    # ---- MULTI_WINDOW：真实对话区间重叠，或历史 census 里可核实的子代理高并发派发
    peak = int(signals.get("peak_parallel_agents", 0))
    max_projects = int(signals.get("max_daily_projects", 0))
    max_agents = int(signals.get("max_daily_agents", 0))
    multi_days = int(signals.get("multi_agent_project_days", 0))
    spawned = int(signals.get("spawned_sessions", 0))
    subagent_ratio = _as_float(signals.get("subagent_ratio"))
    agents_count = int(signals.get("agents_count", 0))
    projects_count = int(signals.get("projects_count", 0))
    multi_measured_ok = (
        sample_ok and measured
        and peak >= 2 and max_projects >= 2 and max_agents >= 2
        and (multi_days >= 2 or (peak >= 3 and multi_days >= 1))
    )
    multi_fields_ok = (
        sample_ok and not measured
        and spawned >= 100 and subagent_ratio >= 0.35
        and agents_count >= 3 and projects_count >= 5
    )
    if multi_measured_ok:
        eligible["MULTI_WINDOW"] = True
        scores["MULTI_WINDOW"] = round(min(1.0,
            0.62 + 0.08 * min(4, peak - 1) + 0.05 * min(4, max_projects - 1)
            + 0.04 * min(6, multi_days)), 3)
    elif multi_fields_ok:
        eligible["MULTI_WINDOW"] = True
        scores["MULTI_WINDOW"] = round(min(0.92,
            0.62 + 0.12 * min(1.0, subagent_ratio) + 0.03 * min(5, agents_count - 2)
            + 0.015 * min(4, projects_count // 10)), 3)
    else:
        scores["MULTI_WINDOW"] = round(min(0.35, 0.08 * peak + 0.02 * multi_days), 3)

    # ---- NIGHT_DEPLOY：深夜 00–05 本地模型/显存调试交叉，晚睡本身绝不算
    local_sessions = int(signals.get("local_model_sessions", 0))
    local_nights = int(signals.get("local_model_nights", 0))
    night_share = _as_float(signals.get("night_share"))
    night_sessions = int(signals.get("night_sessions", 0))
    local_prompt_hits = int(signals.get("local_model_prompt_hits", 0))
    latest_night_local = bool(signals.get("latest_night_local_hit"))
    night_measured_ok = sample_ok and measured and local_nights >= 2 and local_sessions >= 3
    night_fields_ok = (
        sample_ok and not measured
        and night_share >= 0.15 and night_sessions >= 20
        and (
            (latest_night_local and local_prompt_hits >= 2)
            or (bool(signals.get("local_channel")) and night_share >= 0.25 and local_prompt_hits >= 2)
        )
    )
    if night_measured_ok:
        eligible["NIGHT_DEPLOY"] = True
        hours = signals.get("night_local_hours") or []
        focus = max(hours) if hours else 0
        concentration = (focus / local_sessions) if local_sessions else 0.0
        scores["NIGHT_DEPLOY"] = round(min(1.0, 0.62
            + 0.04 * min(8, local_nights) + 0.02 * min(15, local_sessions)
            + 0.08 * concentration), 3)
    elif night_fields_ok:
        eligible["NIGHT_DEPLOY"] = True
        scores["NIGHT_DEPLOY"] = round(min(0.94,
            0.68 + (0.14 if latest_night_local else 0.0)
            + 0.03 * min(4, local_prompt_hits)), 3)
    else:
        scores["NIGHT_DEPLOY"] = round(min(0.30, night_share * 0.6 + 0.02 * local_sessions), 3)

    # ---- DIGITAL_COLLECTOR：只认明确已授权收藏源的去重计数；默认 0 不判
    items = int(signals.get("collection_items", 0))
    plugins = int(signals.get("collection_plugins", 0))
    collection_total = items + plugins
    collection_ok = (
        sample_ok and signals.get("has_persona_signals")
        and collection_total >= 15 and (items >= 5 or plugins >= 3)
    )
    if collection_ok:
        eligible["DIGITAL_COLLECTOR"] = True
        scores["DIGITAL_COLLECTOR"] = round(min(1.0, 0.62 + 0.38 * min(1.0, collection_total / 100.0)), 3)
    else:
        scores["DIGITAL_COLLECTOR"] = round(min(0.30, collection_total / 150.0), 3)

    # ---- DETAIL_REVIEWER：明确可核对细节偏差；普通报错/改稿不计
    detail_hits = int(signals.get("detail_review_hits", 0))
    detail_projects = int(signals.get("detail_review_projects", 0))
    detail_ok = sample_ok and detail_hits >= 3 and (
        detail_projects >= 2 or detail_hits >= 4 or (detail_projects >= 1 and detail_hits >= 3))
    if detail_ok:
        eligible["DETAIL_REVIEWER"] = True
        scores["DETAIL_REVIEWER"] = round(min(1.0, 0.62
            + 0.04 * min(10, detail_hits) + 0.06 * min(6, detail_projects)), 3)
    else:
        scores["DETAIL_REVIEWER"] = round(min(0.30, 0.06 * detail_hits), 3)

    # ---- WORKFLOW_BUILDER：跨期迭代自动化流程（历史 census 仅认跨月多项目的持续自动化原话）
    workflow_hits = int(signals.get("workflow_automation_hits", 0))
    workflow_projects = int(signals.get("workflow_projects", 0))
    workflow_days = int(signals.get("workflow_max_project_days", 0))
    workflow_measured_ok = (
        sample_ok and measured and workflow_hits >= 3 and workflow_days >= 2
    )
    workflow_fields_ok = (
        sample_ok and not measured and workflow_hits >= 5 and days >= 30 and projects_count >= 3
    )
    if workflow_measured_ok:
        eligible["WORKFLOW_BUILDER"] = True
        scores["WORKFLOW_BUILDER"] = round(min(1.0, 0.62
            + 0.05 * min(8, workflow_hits) + 0.04 * min(8, workflow_days)
            + 0.04 * min(5, workflow_projects)), 3)
    elif workflow_fields_ok:
        eligible["WORKFLOW_BUILDER"] = True
        scores["WORKFLOW_BUILDER"] = round(min(0.84, 0.62 + 0.035 * min(6, workflow_hits)), 3)
    else:
        scores["WORKFLOW_BUILDER"] = round(min(0.30, 0.05 * workflow_hits + 0.04 * workflow_days), 3)

    # ---- TOOL_EXPLORER：同一具名项目里反复换 Agent / 模型家族；历史 census 仅认鸽巢原理必证同项目 ≥3 次切换
    switches = int(signals.get("same_project_tool_switches", 0))
    models_count = int(signals.get("models_count", 0))
    active_models = int(signals.get("active_models_count", 0))
    pigeonhole_models = int(signals.get("pigeonhole_min_models_per_project", 0))
    tool_measured_ok = sample_ok and measured and switches >= 3
    tool_fields_ok = (
        sample_ok and not measured
        and projects_count >= 1 and sessions >= 50
        and active_models >= 5 and pigeonhole_models >= 4
    )
    if tool_measured_ok:
        eligible["TOOL_EXPLORER"] = True
        scores["TOOL_EXPLORER"] = round(min(1.0, 0.62
            + 0.07 * min(6, switches - 2) + 0.04 * min(6, max(agents_count, models_count))), 3)
    elif tool_fields_ok:
        eligible["TOOL_EXPLORER"] = True
        scores["TOOL_EXPLORER"] = round(min(0.88,
            0.64 + 0.05 * min(4, pigeonhole_models - 3)
            + 0.02 * min(6, active_models - 4)), 3)
    else:
        scores["TOOL_EXPLORER"] = round(min(0.30, 0.06 * switches), 3)

    return scores, eligible


def classify_persona(census: dict, semantics: dict | None = None, themes: dict | None = None, *,
                     lang: str = "zh") -> dict:
    """按 6 类严谨阈值分类；证据不足返回 OBSERVED_HABIT（matched=False, art="neutral"）。"""
    signals = extract_signals(census, semantics, themes)
    scores, eligible = _score_personas(signals)
    days = int(signals.get("days_active", 0))
    sessions = int(signals.get("sessions_total", 0))

    # 纯遥测且没有任何可核实的原话/交叉证据：不硬判。
    has_any_evidence = any(eligible.values())
    if has_any_evidence:
        # 只在达标的类里挑最高分；并列按 PERSONA_ORDER 固定顺序。
        best = max(PERSONA_ORDER, key=lambda pid: (scores.get(pid, 0.0), -PERSONA_ORDER.index(pid)))
        meta = PERSONA_META[best]
        reason = (f"Your activity matched {PERSONA_META_EN[best]['name']} with a score of {scores[best]:.2f}."
                  if lang == "en" else f"命中 {best}：实测信号达到该类门槛（{scores[best]:.2f}）。")
        return {
            "id": best,
            "matched": True,
            "name": meta["name"],
            "art": meta["art"],
            "line": meta["line"],
            "scores": scores,
            "signals": signals,
            "reason": reason,
        }

    name, line = _observed_name_and_line(signals)
    if days < MIN_DAYS_FOR_PERSONA or sessions < MIN_SESSIONS_FOR_PERSONA:
        reason = ("There are too few active days or sessions to identify a pattern." if lang == "en" else
                  f"活跃 {days} 天 / {sessions} 场对话，样本偏轻或时间跨度不足，"
                  f"诚实展示已观察到的习惯，不强行分型。")
    elif not signals.get("has_persona_signals"):
        reason = ("The records lack details about overlapping sessions and tool changes within a project."
                  if lang == "en" else "历史 census 缺少对话级交叉信号（区间重叠/同项目切换等），不拿工具总数硬凑分型。")
    else:
        reason = ("Your activity did not match any of the six patterns closely enough."
                  if lang == "en" else "已观察到的信号没有达到六类中任何一类的严格门槛，不强行分型。")
    return {
        "id": OBSERVED_ID,
        "matched": False,
        "name": name,
        "art": OBSERVED_ART,
        "line": line,
        "scores": scores,
        "signals": signals,
        "reason": reason,
    }


# ---------------------------------------------------------------- facts / 确定性文案


def _fmt_hour_range(hours: list[int]) -> str:
    if not hours:
        return ""
    peak = max(range(len(hours)), key=lambda i: hours[i])
    if hours[peak] <= 0:
        return ""
    lo, hi = peak, peak
    threshold = max(1, max(hours) * 0.35)
    while lo > 0 and hours[lo - 1] >= threshold:
        lo -= 1
    while hi + 1 < len(hours) and hours[hi + 1] >= threshold:
        hi += 1
    return f"{lo:02d}–{hi + 1:02d} 时"


def _observed_name_and_line_en(signals: dict) -> tuple[str, str]:
    days = int(signals.get("days_active", 0))
    sessions = int(signals.get("sessions_total", 0))
    if days <= 0 and sessions <= 0:
        return "Fresh Logbook", "This page is still blank, waiting for your next session."
    if days < MIN_DAYS_FOR_PERSONA or sessions < MIN_SESSIONS_FOR_PERSONA:
        return "Light & Focused", "Only a few sessions so far — keeping the readout honest."
    return "Steady Rhythm", "Consistent real-world usage without forcing a label."


_FACT_LABEL_EN: dict[str, str] = {
    "并行 Agent 峰值": "Peak parallel agents",
    "单日最多推进项目": "Peak projects in one day",
    "子代理并行占比": "Background agent share",
    "多线推进项目": "Active projects",
    "协同 AI Agent": "AI agents used",
    "深夜调试本地模型": "Late-night local model runs",
    "本地部署集中时段": "Peak local-model hours",
    "深夜本地模型对话": "Late-night local sessions",
    "夜间对话占比": "Late-night session share",
    "最晚显存排障": "Latest late-night session",
    "深夜对话记录": "Late-night sessions",
    "收藏资料与灵感": "Saved notes & references",
    "收藏模型与插件": "Saved models & plugins",
    "指出细节偏差": "Detail fixes flagged",
    "复核过的项目": "Projects reviewed",
    "搭建自动化流程": "Automated workflows",
    "同一流程最多迭代": "Longest workflow iteration",
    "持续迭代跨度": "Active iteration span",
    "同一任务切换方案": "Plan switches on same task",
    "用过的 AI Agent": "AI agents used",
    "用过的模型": "Models used",
    "高频对比模型": "Models compared",
    "集中验证项目": "Projects tested",
    "活跃天数": "Active days",
    "用过 AI Agent": "AI agents used",
    "记录对话": "Recorded sessions",
}


def _localize_fact_en(label: str, value: str) -> list[str]:
    en_label = _FACT_LABEL_EN.get(label, label)
    val = value
    for zh_u, en_u in ((" 款", ""), (" 个", ""), (" 次", "x"), (" 场", ""), (" 晚", " nights"),
                       (" 条", ""), (" 天", " d"), (" 时", ":00")):
        if val.endswith(zh_u):
            val = val[:-len(zh_u)] + en_u
            break
    return [en_label, val]


def _build_facts(persona_id: str, matched: bool, signals: dict, *, lang: str = "zh") -> list[list[str]]:
    """facts 只从确定性实测信号生成，最多 2 项；没有支撑就少给或不给。"""
    facts: list[list[str]] = []
    if matched:
        if persona_id == "MULTI_WINDOW":
            peak = int(signals.get("peak_parallel_agents", 0))
            projects = int(signals.get("max_daily_projects", 0))
            if peak >= 2:
                facts.append(["并行 Agent 峰值", f"{peak} 款"])
                if projects >= 2:
                    facts.append(["单日最多推进项目", f"{projects} 个"])
            else:
                ratio = _as_float(signals.get("subagent_ratio"))
                proj_cnt = int(signals.get("projects_count", 0))
                agents_cnt = int(signals.get("agents_count", 0))
                if ratio > 0:
                    facts.append(["子代理并行占比", f"{ratio * 100:.1f}%"])
                if proj_cnt > 0:
                    facts.append(["多线推进项目", f"{proj_cnt} 个"])
                elif agents_cnt > 0:
                    facts.append(["协同 AI Agent", f"{agents_cnt} 款"])
        elif persona_id == "NIGHT_DEPLOY":
            nights = int(signals.get("local_model_nights", 0))
            sessions = int(signals.get("local_model_sessions", 0))
            if nights >= 1:
                facts.append(["深夜调试本地模型", f"{nights} 晚"])
                hour_range = _fmt_hour_range(list(signals.get("night_local_hours") or []))
                if hour_range:
                    facts.append(["本地部署集中时段", hour_range])
                elif sessions >= 1:
                    facts.append(["深夜本地模型对话", f"{sessions} 场"])
            else:
                night_share = _as_float(signals.get("night_share"))
                night_sessions = int(signals.get("night_sessions", 0))
                latest = signals.get("latest_night") if isinstance(signals.get("latest_night"), dict) else {}
                ltime = str(latest.get("local_time") or "").strip()
                if night_share > 0:
                    facts.append(["夜间对话占比", f"{night_share * 100:.1f}%"])
                if ltime:
                    facts.append(["最晚显存排障", ltime])
                elif night_sessions > 0:
                    facts.append(["深夜对话记录", f"{night_sessions} 场"])
        elif persona_id == "DIGITAL_COLLECTOR":
            items = int(signals.get("collection_items", 0))
            plugins = int(signals.get("collection_plugins", 0))
            if items > 0:
                facts.append(["收藏资料与灵感", f"{items} 条"])
            if plugins > 0:
                facts.append(["收藏模型与插件", f"{plugins} 个"])
        elif persona_id == "DETAIL_REVIEWER":
            hits = int(signals.get("detail_review_hits", 0))
            projects = int(signals.get("detail_review_projects", 0))
            if hits > 0:
                facts.append(["指出细节偏差", f"{hits} 次"])
            if projects > 0:
                facts.append(["复核过的项目", f"{projects} 个"])
        elif persona_id == "WORKFLOW_BUILDER":
            hits = int(signals.get("workflow_automation_hits", 0))
            days_max = int(signals.get("workflow_max_project_days", 0))
            days_active = int(signals.get("days_active", 0))
            if hits > 0:
                facts.append(["搭建自动化流程", f"{hits} 条"])
            if days_max > 0:
                facts.append(["同一流程最多迭代", f"{days_max} 天"])
            elif days_active > 0:
                facts.append(["持续迭代跨度", f"{days_active} 天"])
        elif persona_id == "TOOL_EXPLORER":
            switches = int(signals.get("same_project_tool_switches", 0))
            agents_count = int(signals.get("agents_count", 0))
            models_count = int(signals.get("models_count", 0))
            active_models = int(signals.get("active_models_count", 0)) or models_count
            proj_cnt = int(signals.get("projects_count", 0))
            if switches > 0:
                facts.append(["同一任务切换方案", f"{switches} 次"])
                if agents_count > 0:
                    facts.append(["用过的 AI Agent", f"{agents_count} 款"])
                elif models_count > 0:
                    facts.append(["用过的模型", f"{models_count} 款"])
            else:
                if active_models > 0:
                    facts.append(["高频对比模型", f"{active_models} 款"])
                if proj_cnt > 0:
                    facts.append(["集中验证项目", f"{proj_cnt} 个"])
    if not facts:
        # 降级 / 兜底：只展示可证实的活跃天数、工具数或对话数，绝不使用预览样例数字。
        days = int(signals.get("days_active", 0))
        agents_count = int(signals.get("agents_count", 0))
        sessions = int(signals.get("sessions_total", 0))
        if days > 0:
            facts.append(["活跃天数", f"{days} 天"])
        if agents_count > 0:
            facts.append(["用过 AI Agent", f"{agents_count} 款"])
        elif sessions > 0 and len(facts) < 2:
            facts.append(["记录对话", f"{sessions} 场"])
    out = facts[:2]
    if str(lang or "zh").strip().lower() == "en":
        return [_localize_fact_en(a, b) for a, b in out]
    return out


def _top_project(signals: dict) -> str:
    for name in _opt_list(signals.get("top_projects")):
        cleaned = privacy.scrub_text(str(name or "").strip())
        if cleaned and not _PLACEHOLDER_RE.search(cleaned):
            return cleaned
    return ""


def _deterministic_copy(persona_id: str, matched: bool, signals: dict, lang: str = "zh") -> str:
    """确定性观察文案：每个数字都来自实测信号；降级态只描述真实记录到的轻度习惯。"""
    en = str(lang or "zh").lower() == "en"
    days = int(signals.get("days_active", 0))
    sessions = int(signals.get("sessions_total", 0))
    agents_count = int(signals.get("agents_count", 0))
    project = _top_project(signals)

    if not matched:
        if en:
            if days <= 0 and sessions <= 0:
                text = "No activity is recorded yet. This page stays honest and waits for the next session."
            elif days < MIN_DAYS_FOR_PERSONA or sessions < MIN_SESSIONS_FOR_PERSONA:
                text = (f"You recorded {days} day(s) and {sessions} session(s) this year, "
                        f"using {agents_count} AI agent(s). Here is the habit the record shows.")
            else:
                text = (f"You were active on {days} days across {sessions} sessions with "
                        f"{agents_count} agent(s). Your own rhythm comes through in the record.")
        else:
            if days <= 0 and sessions <= 0:
                text = "这一年还没有留下可核实的记录，这一页先空着，等下一次敲键盘再写。"
            elif days < MIN_DAYS_FOR_PERSONA or sessions < MIN_SESSIONS_FOR_PERSONA:
                text = (f"这一年留下了 {days} 天、{sessions} 场对话的记录，用过 {agents_count} 款 Agent。"
                        f"先从这里记着的习惯说起。")
            else:
                text = (f"这一年有 {days} 天在干活、{sessions} 场对话，碰过 {agents_count} 款 Agent。"
                        f"你的用法里有自己的节奏，先按这些真实记录来写。")
        return privacy.scrub_text(text)

    if persona_id == "MULTI_WINDOW":
        peak = int(signals.get("peak_parallel_agents", 0))
        projects = int(signals.get("max_daily_projects", 0))
        multi_days = int(signals.get("multi_agent_project_days", 0))
        if peak >= 2:
            if en:
                text = (f"At peak, {peak} agents were really running at the same time, and one day moved "
                        f"{projects} named projects forward. Across {multi_days} days, the windows truly overlapped.")
            else:
                where = f"，比如「{project}」" if project else ""
                text = (f"最多的时候，你有 {peak} 个 Agent 的对话真的撞在同一段时间里，"
                        f"忙的那天推进了 {projects} 个具名项目{where}。有 {multi_days} 天都是这样多线交叉，不是错觉。")
        else:
            spawned = int(signals.get("spawned_sessions", 0))
            ratio_pct = round(_as_float(signals.get("subagent_ratio")) * 100.0, 1)
            proj_cnt = int(signals.get("projects_count", 0))
            if en:
                text = (f"You spawned {spawned} parallel subagent sessions ({ratio_pct}% of the year) "
                        f"across {agents_count} agents and {proj_cnt} projects. Multiple threads moved together.")
            else:
                text = (f"这一年你派出了 {spawned} 场子代理并行对话（占 {ratio_pct}%），"
                        f"横跨 {agents_count} 款 Agent 和 {proj_cnt} 个项目。多条线同时往前推，不是单窗排队。")
    elif persona_id == "NIGHT_DEPLOY":
        nights = int(signals.get("local_model_nights", 0))
        local_sess = int(signals.get("local_model_sessions", 0))
        hour_range = _fmt_hour_range(list(signals.get("night_local_hours") or []))
        if nights >= 1:
            if en:
                text = (f"Across {nights} late night(s), you kept working on local models between midnight and 5 a.m., "
                        f"with {local_sess} session(s) touching local deployment or debugging.")
            else:
                when = f"，集中在 {hour_range}" if hour_range else ""
                text = (f"这一年有 {nights} 个深夜，你在 00–05 点之间还在碰本地模型或部署调试{when}。"
                        f"一共 {local_sess} 场这样的对话，不只是普通晚睡，是模型还在跑。")
        else:
            night_pct = round(_as_float(signals.get("night_share")) * 100.0, 1)
            night_sess = int(signals.get("night_sessions", 0))
            latest = signals.get("latest_night") if isinstance(signals.get("latest_night"), dict) else {}
            ltime = str(latest.get("local_time") or "").strip()
            if en:
                text = (f"{night_pct}% of your year ({night_sess} sessions) ran at night, "
                        f"with GPU and memory troubleshooting logged as late as {ltime or 'past midnight'}.")
            else:
                at_txt = f"，最晚凌晨 {ltime} 还在查显存与推理环境" if ltime else ""
                text = (f"这一年你夜间对话占了 {night_pct}%（{night_sess} 场）{at_txt}。"
                        f"不只是普通晚睡，是本地显存和模型还在跑。")
    elif persona_id == "DIGITAL_COLLECTOR":
        items = int(signals.get("collection_items", 0))
        plugins = int(signals.get("collection_plugins", 0))
        if en:
            text = (f"You collected {items} item(s) and {plugins} model/plugin(s) from authorized sources. "
                    f"Not browsing, not cache — real saves for future you.")
        else:
            text = (f"在已授权的收藏源里，你攒下了 {items} 条资料与灵感、{plugins} 个模型与插件。"
                    f"浏览和缓存不算数，这些是真的留给未来自己的存货。")
    elif persona_id == "DETAIL_REVIEWER":
        hits = int(signals.get("detail_review_hits", 0))
        projects = int(signals.get("detail_review_projects", 0))
        if en:
            text = (f"You pointed out verifiable tiny mismatches {hits} time(s)"
                    + (f" across {projects} project(s)" if projects else "")
                    + ". Pixels, labels, spacing — the small errors did not slip past.")
        else:
            proj_txt = f"分布在 {projects} 个项目里" if projects else ""
            text = (f"这一年你指出了 {hits} 次可核对的细小偏差{proj_txt}：像素、边距、图标或错字。"
                    f"普通报错不算，你抓的是 AI 说「改好了」之后还差的那一点。")
    elif persona_id == "WORKFLOW_BUILDER":
        hits = int(signals.get("workflow_automation_hits", 0))
        days_max = int(signals.get("workflow_max_project_days", 0))
        projects = int(signals.get("workflow_projects", 0))
        if days_max > 0:
            if en:
                text = (f"You built or iterated automation {hits} time(s) across {projects} project(s), "
                        f"with one workflow stretched over {days_max} day(s). Repetition became a script.")
            else:
                proj_txt = f"，横跨 {projects} 个项目" if projects else ""
                text = f"这一年你搭过或迭代过 {hits} 次自动化流程{proj_txt}，同一条流程最长跨了 {days_max} 天。"
        else:
            if en:
                text = (f"Across {days} active days, you repeatedly turned manual steps into automation ({hits} times). "
                        f"Repetition became a reusable workflow.")
            else:
                text = f"活跃的 {days} 天里，你把定时任务、自启动与工作流反复固化下来（共 {hits} 处记录）。"
    else:  # TOOL_EXPLORER
        switches = int(signals.get("same_project_tool_switches", 0))
        if switches > 0:
            if en:
                text = (f"Inside the same project you switched agents or model families {switches} time(s), "
                        f"trying {agents_count} agent(s) in total. Different tools on different projects did not count.")
            else:
                where = f"在「{project}」这样的项目里" if project else "在同一个项目里"
                text = (f"{where}，你换过 {switches} 次 Agent 或模型家族，总数碰过 {agents_count} 款 Agent。"
                        f"不是各管一摊的分工，是同一件事反复试不同方案。")
        else:
            active_models = int(signals.get("active_models_count", 0)) or int(signals.get("models_count", 0))
            proj_cnt = int(signals.get("projects_count", 0))
            if en:
                text = (f"Across just {proj_cnt} project(s) and {sessions} sessions, you rotated through "
                        f"{active_models} distinct models. Same work, new contenders tested side by side.")
            else:
                text = (f"你的 {sessions} 场对话集中在 {proj_cnt} 个项目里，却轮番上阵了 {active_models} 款模型。"
                        f"不是各管一摊的分工，是同一件事反复试不同方案。")
    return privacy.scrub_text(text)


# ---------------------------------------------------------------- 数字溯源 / LLM 校验

_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}


def _cn_to_number(token: str) -> int | None:
    total = 0
    section = 0
    number = 0
    for ch in token:
        if ch in _CN_DIGITS:
            number = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            if unit == 10000:
                section = (section + number) * unit
                total += section
                section = 0
                number = 0
            else:
                if number == 0:
                    number = 1
                section += number * unit
                number = 0
        else:
            return None
    return total + section + number


def _number_forms(value: Any) -> tuple[set[str], list[float]]:
    forms: set[str] = set()
    floats: list[float] = []
    try:
        number = float(value)
    except (TypeError, ValueError):
        return forms, floats
    if not math.isfinite(number):
        return forms, floats
    floats.append(number)
    candidates = {number, round(number), round(number, 1), round(number, 2)}
    for item in candidates:
        if not math.isfinite(item):
            continue
        if float(item).is_integer():
            forms.add(str(int(item)))
        forms.add(f"{item:g}")
    raw = str(value).strip().rstrip("%")
    if raw:
        forms.add(raw.lstrip("0") or "0")
    return forms, floats


def number_pool(census: dict, extra: Any = ()) -> tuple[set[str], list[float]]:
    """可回指的实测数字池：census 关键字段 + persona_signals + extra（事实 / 信号）。"""
    tokens: set[str] = set()
    floats: list[float] = []
    for small in (1, 2, 3):
        tokens.add(str(small))
        floats.append(float(small))

    stack: list[Any] = []
    if isinstance(census, dict):
        for key in ("year", "tokens", "cost", "sessions", "agents", "models", "projects", "channels",
                    "activity", "keywords", "prompt_pool", "persona_signals", "hardware_local",
                    "semantics", "themes", "signals"):
            if key in census:
                stack.append(census.get(key))
    for item in extra if isinstance(extra, (list, tuple, set)) else (extra,):
        if isinstance(item, str):
            for match in _NUM_RE.findall(item):
                match = match.replace(",", "")
                tokens.add(match)
                f, _ = _number_forms(match)
                tokens |= f
        else:
            stack.append(item)

    def walk(obj: Any, depth: int = 0) -> None:
        if depth > 8 or obj is None or isinstance(obj, bool):
            return
        if isinstance(obj, (int, float)):
            forms, values = _number_forms(obj)
            tokens.update(forms)
            floats.extend(values)
            return
        if isinstance(obj, str):
            for match in _NUM_RE.findall(obj):
                match = match.replace(",", "")
                tokens.add(match)
                tokens.add(match.rstrip("0") or "0" if "." in match else match)
                forms, values = _number_forms(match)
                tokens.update(forms)
                floats.extend(values)
            return
        if isinstance(obj, dict):
            for value in obj.values():
                walk(value, depth + 1)
            return
        if isinstance(obj, (list, tuple, set)):
            for value in obj:
                walk(value, depth + 1)

    for item in stack:
        walk(item)

    # 比率允许自然口语取整（16.9% → 17% / 16.9%）
    if isinstance(census, dict):
        activity = _opt_dict(census.get("activity"))
        for key in ("night_share", "weekend_share", "subagent_ratio"):
            ratio = _as_float(activity.get(key))
            if ratio > 0:
                pct = ratio * 100.0
                for value in (round(pct, 1), round(pct)):
                    forms, values = _number_forms(value)
                    tokens.update(forms)
                    floats.extend(values)
    return tokens, floats


def numbers_ok(text: str, pool: tuple[set[str], list[float]]) -> bool:
    """文本中每个阿拉伯数字（及常见中文数字量词）都必须能回指实测数字池。"""
    tokens, floats = pool
    allowed_numbers: set[float] = set()
    for value in floats:
        allowed_numbers.add(float(value))
        allowed_numbers.add(float(round(value)))
        allowed_numbers.add(float(round(value, 1)))
        allowed_numbers.add(float(round(value, 2)))
    for raw in _NUM_RE.findall(text or ""):
        clean = raw.replace(",", "")
        if clean in tokens or raw in tokens:
            continue
        try:
            value = float(clean)
        except ValueError:
            return False
        if value in allowed_numbers:
            continue
        if "." in clean and clean.rstrip("0").rstrip(".") in tokens:
            continue
        return False
    for token in _CN_NUM_RE.findall(text or ""):
        value = _cn_to_number(token)
        if value is None:
            return False
        if value in (0, 1, 2, 3):
            continue
        if float(value) not in allowed_numbers and str(value) not in tokens:
            return False
    return True


def _sentence_count(text: str) -> int:
    parts = [part.strip() for part in _SENTENCE_SPLIT_RE.split(text) if part.strip()]
    return len(parts)


def _unwrap_llm_copy(raw: Any) -> str:
    """从模型回包里解包纯文本：容忍模型误包 JSON 或外层引号，绝不把原始 JSON 塞进文案。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    if text.startswith("```"):
        text = re.sub(r"^```(?:json|text)?\s*|\s*```$", "", text, flags=re.I | re.S).strip()
    if text.startswith("{") and text.endswith("}"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                for key in ("copy", "observation", "text", "body", "summary"):
                    val = obj.get(key)
                    if isinstance(val, str) and val.strip():
                        text = val.strip()
                        break
        except ValueError:
            pass
    for left, right in (('"', '"'), ("“", "”"), ("'", "'"), ("「", "」")):
        if len(text) >= 2 and text.startswith(left) and text.endswith(right):
            text = text[1:-1].strip()
    return text


def _strip_subtitle(copy: str, subtitle: str) -> str:
    """正文里若原样复述了页面副标题，去掉这一句并收口残留标点。"""
    value = str(copy or "")
    line = str(subtitle or "").strip()
    if not value or not line or line not in value:
        return value.strip()
    value = re.sub(r"(?:[—–\-－~～]{1,}\s*)?" + re.escape(line), "", value)
    value = re.sub(r"[，,、；;：:]\s*([。！？!?])", r"\1", value)
    value = re.sub(r"([。！？!?])\1+", r"\1", value)
    value = re.sub(r"[—–\-－~～，,、；;：:\s]+$", "", value).strip()
    if value and value[-1] not in "。！？!?.":
        value += "。"
    return value.strip()


_DAY_COUNT = re.compile(
    r"(\d+|[一二两三四五六七八九十百零]+)\s*(?:个?活跃日|天|(?:active |consecutive )?days?\b)", re.I)
_VOLUME = re.compile(
    r"(?:\d[\d,.]*|[一二两三四五六七八九十百千万亿]+)\s*(?:[场次个款种轮万亿]|[kmb])?\s*"
    r"(?:对话|聊天|工具|搭档|智能体|agents?|tokens?|chats?|sessions?|conversations?)"
    r"|(?:对话|聊天|token|agent)\s*总[数量]|(?:聊|对话)了?\s*\d+\s*[场轮次]", re.I)


def _usage_periods_ok(text: str, activity: dict, numbers: set[str]) -> bool:
    """按用途校验天数。只有经日期或热力图核实的派生量才能进入本句数字池。"""
    active = _active_days(activity)
    streak = _as_int(activity.get("streak_days"))
    for sentence in re.split(r"[。！？；!?\n;]|\.(?!\d)", text):
        for match in _DAY_COUNT.finditer(sentence):
            days = int(match[1]) if match[1].isdigit() else _cn_to_number(match[1])
            before, after = sentence[:match.start()], sentence[match.end():]
            consecutive = (re.search(r"(?:连续|连着|连跑|最长连)(?:活跃|有记录)?\s*$", before)
                           or "consecutive" in match[0].lower()
                           or re.match(r"\s*(?:没断|未中断|in a row|straight|streak)", after, re.I))
            if consecutive:
                if days != streak:
                    return False
            elif ("活跃日" in match[0] or "active" in match[0].lower()
                  or re.search(r"(?:活跃|有记录)\s*$", before) or re.match(r"\s*(?:活跃|有记录)", after)):
                if days != active:
                    return False
            # 「最长连续 4 天，全年共 19 场」的两个口径独立，逗号本身不切断「这 4 天，跑了 19 场」。
            following = re.split(r"[,，]\s*(?:全年|今年|这一年|year[- ]round|this year)", after, 1, flags=re.I)[0]
            preceding = re.split(r"[，,]", before)[-1] if consecutive else before
            volumes = _VOLUME.findall(preceding + " " + following)
            if not volumes or days == active:
                continue
            if consecutive:
                start, end = activity.get("streak_start"), activity.get("streak_end")
                if not start or not end:
                    return False
                rows = [r for r in _opt_list(activity.get("heatmap")) if isinstance(r, dict)
                        and start <= str(r.get("date")) <= end]
                if len(rows) != streak:
                    return False
                count = sum(_as_int(r.get("sessions")) for r in rows)
                session_count = rf"(?:{count}\s*(?:[场次个轮]?\s*(?:对话|聊天)|chats?|sessions?|conversations?)|(?:聊|对话)了?\s*{count}\s*[场轮次])"
                if not all(re.fullmatch(session_count, v, re.I) for v in volumes):
                    return False
                numbers.add(str(count))
            else:
                try:
                    first = date.fromisoformat(str(activity.get("first_day")))
                    last = date.fromisoformat(str(activity.get("last_day")))
                except ValueError:
                    return False
                if days != (last - first).days + 1:
                    return False
                numbers.add(str(days))
    return True


def llm_text_ok(text: Any, *, census: dict, max_width: float, lang: str = "zh",
                min_sentences: int | None = None, max_sentences: int | None = None,
                min_width: float | None = None, extra_numbers: Any = (), extra_numbers_only: bool = False) -> bool:
    """LLM 文案过闸：非空、无占位/markdown/JSON壳、隐私清洗幂等、数字可溯源、长度与句数达标。"""
    value = _clean_copy(_unwrap_llm_copy(text))
    if not value:
        return False
    if value.startswith("{") or value.startswith("[") or '":' in value:
        return False
    if _PLACEHOLDER_RE.search(value) or _MD_RESIDUE_RE.search(value):
        return False
    if "\n" in str(_unwrap_llm_copy(text) or "").strip():
        return False
    if BROKEN_PATH.search(value) or privacy.MACHINE_TOKEN.search(value) or report_metric_error(value) or not _scrub_ok(value):
        return False
    if localization.is_raw_request(value):
        return False
    width = fullwidth_len(value)
    if width > max_width:
        return False
    if min_width is not None and width < min_width:
        return False
    if min_sentences is not None or max_sentences is not None:
        count = _sentence_count(value)
        if min_sentences is not None and count < min_sentences:
            return False
        if max_sentences is not None and count > max_sentences:
            return False
    if lang == "en":
        from .narrative import _verbatim_quotes, language_allow_terms
        if not localization.field_language_ok(
                value, lang, allowed_terms=language_allow_terms(census, language=lang),
                quote_pool=_verbatim_quotes(census, language=lang)):
            return False
    pool = number_pool({} if extra_numbers_only else census, extra=extra_numbers)
    if not _usage_periods_ok(value, _opt_dict(census.get("activity")), pool[0]):
        return False
    if not numbers_ok(value, pool):
        return False
    return True


def _llm_prompt_persona(persona_id: str, matched: bool, signals: dict, facts: list[list[str]],
                        census: dict, semantics: dict | None, themes: dict | None, lang: str) -> str:
    meta = PERSONA_META.get(persona_id)
    persona_desc = (f"{meta['name']}（{persona_id}）" if meta and matched
                    else f"观察到的日常习惯（{persona_id}），不强行分型")
    projects = _project_names(census, semantics)[:4]
    themes_list = _theme_titles(themes)[:4]
    prompts = _collect_texts(census)[:4]
    facts_text = "；".join(f"{label}={value}" for label, value in facts) or "（仅活跃天数/工具数）"
    contract = PERSONA_COPY_CONTRACT
    language_line = ("Write in natural English using second person 'you'." if lang == "en"
                     else "用自然中文、第二人称「你」来写（严禁用「我」指代用户）。")
    return (
        "你在为 Familiar 2026 年度报告第 04 页写一段「具体观察」。\n"
        f"人格/状态：{persona_desc}\n"
        f"必须遵守的实测事实：{facts_text}\n"
        f"可参考的真实项目：{'、'.join(projects) if projects else '无'}\n"
        f"真实主题：{'、'.join(themes_list) if themes_list else '无'}\n"
        f"真实原话（只作语气参考，禁止整句照抄）：{'；'.join(prompts) if prompts else '无'}\n"
        "要求：\n"
        "0. 页面副标题已单独展示，正文不要再复述副标题。\n"
        f"1. {language_line}{contract['min_sentences']}-{contract['max_sentences']} 句话，"
        f"口语克制、有画面感，至少 {int(contract['min_width'])} 个全角字符且总宽度不超过 "
        f"{int(contract['max_width'])} 个全角字符（中文 1 字=1，英文半角=0.5）。\n"
        "2. 只能使用上面出现过的数字和真实信息，严禁编造项目名、对话、次数或预览样例数字。\n"
        "3. 只输出这一段纯文本观察文案，不要 JSON、不要 Markdown、不要标题、不要外层引号、不要换行或解释。\n"
    )


def build_persona(census: dict, semantics: dict | None = None, themes: dict | None = None, *,
                  call: Callable[[str], str] | None = None, lang: str = "zh") -> dict:
    """生成 V3_CONTRACT.md 2.1 的 persona_v3 dict。

    id / matched / name / art / line 与 facts 全由确定性逻辑产出；传入 call 时只尝试润色 copy，
    且必须通过长度、句数、隐私清洗与数字溯源校验，不通过自动回退确定性文案（engine="deterministic"）。
    """
    language = "en" if str(lang or "").strip().lower() == "en" else "zh"
    decision = classify_persona(census, semantics, themes, lang=language)
    persona_id = str(decision.get("id") or OBSERVED_ID)
    matched = bool(decision.get("matched"))
    signals = _opt_dict(decision.get("signals"))
    facts = _build_facts(persona_id, matched, signals, lang=language)
    deterministic_copy = _deterministic_copy(persona_id, matched, signals, language)
    if language == "en":
        if matched and persona_id in PERSONA_META_EN:
            disp_name = PERSONA_META_EN[persona_id]["name"]
            disp_line = PERSONA_META_EN[persona_id]["line"]
        else:
            disp_name, disp_line = _observed_name_and_line_en(signals)
    else:
        disp_name = str(decision.get("name") or "")
        disp_line = str(decision.get("line") or "")
    deterministic_copy = _strip_subtitle(normalize_report_copy(deterministic_copy), disp_line)
    if fullwidth_len(deterministic_copy) > COPY_MAX_WIDTH:
        deterministic_copy = deterministic_copy[:int(COPY_MAX_WIDTH)]  # 极端兜底，正常模板远短于上限

    copy = deterministic_copy
    engine = "deterministic"
    if callable(call):
        prompt = _llm_prompt_persona(persona_id, matched, signals, facts, census, semantics, themes, language)
        try:
            raw = call(prompt)
        except (AttributeError, TypeError, ValueError, KeyError, IndexError, OSError, RuntimeError,
                UnicodeError, LookupError, ArithmeticError, ImportError):  # LLM 失败一律回退确定性文案
            raw = ""
        extra_numbers = [f"{a} {b}" for a, b in facts] + [
            f"{k}={v}" for k, v in signals.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool)
        ]
        cleaned_raw = _strip_subtitle(localization.format_prose(_unwrap_llm_copy(raw), normalize_report_copy), disp_line)
        contract = PERSONA_COPY_CONTRACT
        if llm_text_ok(cleaned_raw, census=census, max_width=contract["max_width"], lang=language,
                        min_sentences=contract["min_sentences"],
                        max_sentences=contract["max_sentences"],
                        min_width=contract["min_width"], extra_numbers=extra_numbers):
            copy = _clean_copy(cleaned_raw)
            engine = "llm"

    return {
        "id": persona_id,
        "matched": matched,
        "name": disp_name,
        "art": str(decision.get("art") or OBSERVED_ART),
        "line": privacy.scrub_text(disp_line),
        "copy": copy,
        "facts": facts,
        "evidence": {
            "scores": decision.get("scores") or {},
            "signals": signals,
            "reason": str(decision.get("reason") or ""),
        },
        "engine": engine,
    }
