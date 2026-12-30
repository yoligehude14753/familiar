# 年度报告渲染层（v3）：把一份 census 与叙事 / 语义 / 主题 / 视角注入「自包含 6 屏 HTML」。
# 口径（渲染契约见 docs/design/annual-report.md；五屏结构由 narrative 给出，这里只做纯展示）：
#   - 6 屏：p1 年度账单 · p2 年度搭档 · p3 时间节律 · p4 年度人格 · p5 Agent Computer · p6 岁末来信；
#     没有脱敏开关、没有雷达图、没有置信度；
#   - templates/wrapped.html 是唯一渲染源：纯自包含、零外链、零 `<script src=`；
#   - 唯一注入点是 `<script id="pam-wrapped-data" type="application/json">__PAM_WRAPPED_DATA__</script>`，
#     payload 形状固定为 `{census, narrative, semantics, themes, angles, lang, theme}`（safe/display 双轨已取消）；
#   - 注入前把 `</` 转义成 `<\/`，另外把 `<!`、U+2028、U+2029 也转义：前者防脚本标签被提前截断，
#     后三者是 HTML 解析器与 JS 词法里的老坑（`<!--` 会进 script data double escaped 状态）；
#   - 数字全部来自注入 JSON，前端不写死任何假数据；非有限浮点（NaN / ±Infinity）先归零，
#     所以产物里不可能出现 `NaN` / `undefined` / `Infinity`；
#   - v4.2 收口两处数据契约：`agents[]` / `models[]` 的每一行必须带非空 `brand_id`（缺 / 空时按
#     `pricing.agent_brand_id()` / `model_brand_id()` 现算一次，再不行取 `id`）；P5 的
#     `golden_quote_source` 只认 `user` / `fact`，金句为空时两个字段一起归空（渲染层整块隐藏）；
#   - 热力图分档不交给前端线性比值：这里按 `activity.heatmap_quantiles`（P25/P50/P75/P90，只取 tokens>0 的日期）
#     算出 `activity.heatmap_levels`（0 = 当天没记录，1..4 = 四档），前端只照档位上色；分位缺失时就地补算。
#   - 图标（v5）：`census.brands = {agent: {brand_id: 标}, model: {brand_id: 标}}`，**只注入本次盘面真的出现过
#     的 brand_id**（标本身在 `brand_marks.py`，模板只按 brand_id 精确查这张注入表，再不看名字猜）。
from __future__ import annotations

import base64
import hashlib
import json
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import localization, privacy, semantics
from .billing import public_price_source
from .brand_marks import has_mark, mark_for
from .census import UNNAMED_PROJECT_LABEL, _strip_harness_injected, _year_days
from .pricing import BRAND_UNKNOWN, agent_brand_id, model_brand_id
from .privacy import PROMPT_EVENT_INDEX_KEY
from .themes import is_english_prompt
from .types import cutoff_metadata

# 注入点。模板里必须恰好出现一次。
PLACEHOLDER = "__PAM_WRAPPED_DATA__"
# 注入的 JSON 挂在哪个 id 上（模板与测试共用这一个常量）。
DATA_ID = "pam-wrapped-data"
_DATA_SCRIPT_RE = re.compile(
    r'<script\b[^>]*\bid=["\']' + re.escape(DATA_ID) + r'["\'][^>]*>(.*?)</script>',
    re.S | re.I,
)
# 模板可见文案单独从 localization 注入到渲染脚本之前；报告数据 payload 的七键契约不变。
COPY_PLACEHOLDER = "__PAM_WRAPPED_COPY__"

# ── 渲染脚本：内联一份（默认，单文件自包含）+ 可选外置一份（同源切出，内容 hash 命名）──
# 模板里这两个标记之间是**唯一源**：产物内联的就是这段原文，`write(..., sidecar=True)` 切出去的
# `<hash>.render.js` 也是这段原文（逐字节相同），不存在「两份要同步的逻辑」。
RENDER_SCRIPT_ID = "pam-wrapped-render"
SRC_BEGIN = "/*@pam-render:src-begin*/"
SRC_END = "/*@pam-render:src-end*/"
# 引导里探测的那个文件名。默认替换成空串 = 纯内联、不做任何探测请求。
SIDECAR_PLACEHOLDER = "__PAM_WRAPPED_SIDECAR__"
# 外置脚本的落盘前缀 / 后缀：`wrapped.<sha256 前 16 位>.render.js`（同源、相对路径、内容寻址）。
SIDECAR_PREFIX = "wrapped."
SIDECAR_SUFFIX = ".render.js"
# 内容寻址的脚本可以永久缓存；服务端照这个头回就能吃到 immutable（同源、无 CDN）。
SIDECAR_CACHE_CONTROL = "public, max-age=31536000, immutable"

THEMES = ("auto", "light", "dark")
LANGS = ("zh", "en")
# 热力图的四档分位：P25 / P50 / P75 / P90。
QUANTILES = (0.25, 0.50, 0.75, 0.90)
# 金句来源闭集（与 angles.GOLDEN_QUOTE_SOURCES 同一份枚举，这里自己列一份，免得渲染层拉起视角层）：
# `user` = 他自己说过的话（用引号）；`fact` = 他数据里的事实句（换一种引号 / 标注，不许冒充原话）。
QUOTE_SOURCES = ("user", "fact")

TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / "wrapped.html"
ASSETS_PATH = Path(__file__).resolve().parent / "assets"

# 静态 WebP 资源占位符。机身图按 P5 的实际机型只内嵌一张。
_ASSET_PLACEHOLDERS: tuple[tuple[str, str], ...] = (
    ("__PAM_ASSET_MILI_2X2__", "mili_sprite_2x2.webp"),
    ("__PAM_ASSET_MILI_EXTRA__", "mili_extra_3x1.webp"),
    ("__PAM_ASSET_MILI_PEEK__", "mili_peek.webp"),
    ("__PAM_ASSET_MILI_DUO__", "mili_duo.webp"),
    ("__PAM_ASSET_DEVICE_MILI__", "device_mili.webp"),
    ("__PAM_ASSET_DEVICE_LONG_MILI__", "device_long_mili.webp"),
)


@lru_cache(maxsize=1)
def _load_v3_assets() -> dict[str, str]:
    """内嵌静态 WebP，长机身插图尚未随包提供时沿用紧凑机身。"""
    assets: dict[str, str] = {}
    for placeholder, filename in _ASSET_PLACEHOLDERS:
        path = ASSETS_PATH / filename
        if filename == "device_long_mili.webp" and not path.is_file():
            path = ASSETS_PATH / "device_mili.webp"
        raw = path.read_bytes()
        assets[placeholder] = "data:image/webp;base64," + base64.b64encode(raw).decode("ascii")
    return assets

# `<` 开头的危险序列：先换 `</`（契约要求的形态），再处理 `<!` 与行分隔符。
_ESCAPES: tuple[tuple[str, str], ...] = (
    ("</", "<\\/"),
    ("<!", "<\\u0021"),
    ("\u2028", "\\u2028"),
    ("\u2029", "\\u2029"),
)
# 残留占位符（除注入点之外任何一个都算模板 bug）。
_LEFTOVER = re.compile(r"__PAM_[A-Z0-9_]+__")
_JS_KEY = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")

# 原始原话池：themes / semantics 的**输入原料**，不是展示数据。
# 带进 payload 会把用户自己写过的词（哪怕他写过「置信度」）一起塞进 HTML，让禁用词扫描误报，所以渲染层整键剔掉。
_DROP_KEYS = frozenset({
    "prompt_pool", "first_prompts", "sample_prompts", "prompt_samples",
    "samples", "quotes", "raw_samples", "raw_quotes",
    PROMPT_EVENT_INDEX_KEY,
})


def _scrub(value: Any) -> Any:
    """递归剔掉原始原话池（_DROP_KEYS），并把所有映射里的 price_source 投影为公开白名单。"""
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            if key in _DROP_KEYS:
                continue
            out[key] = public_price_source(v) if key == "price_source" else _scrub(v)
        return out
    if isinstance(value, (list, tuple)):
        return [_scrub(v) for v in value]
    return value


def _finite(value: Any) -> Any:
    """递归把非有限浮点归零（census 契约禁止 NaN / Infinity 进 JSON，渲染层兜最后一道）。"""
    if isinstance(value, float):
        return value if math.isfinite(value) else 0.0
    if isinstance(value, Mapping):
        return {str(k): _finite(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(v) for v in value]
    return value


def _number(census: Mapping[str, Any], path: str) -> float:
    """按 `a.b.c` 取一个数值，取不到或不是数字都算 0（只用于判空，不参与展示）。"""
    cur: Any = census
    for part in path.split("."):
        if not isinstance(cur, Mapping):
            return 0.0
        cur = cur.get(part)
    if isinstance(cur, bool) or not isinstance(cur, (int, float)):
        return 0.0
    return float(cur)


def _looks_empty(census: Mapping[str, Any]) -> bool:
    """没会话、没 token、没 agent 就算空盘：0 会话时其余字段按契约给 0/空数组。"""
    if _number(census, "sessions.total") > 0 or _number(census, "tokens.total") > 0:
        return False
    return not census.get("agents")


def _brand_rows(rows: Any, resolve: Any) -> Any:
    """给 `agents[]` / `models[]` 的每一行补一个非空 `brand_id`（v4.2 §2）。

    数据层（`census.py`）是 brand_id 的唯一真相源；实测有 1/16 的盘面这一格缺 / 空（老 census、
    手工 / 夹具构造、被丢掉的字段），前端拿到空就没法查图标。这里按同一个闭集表**现算一次**：
    行上有非空 `brand_id` 就照用（数据层优先，渲染层不猜），缺了才 `pricing.agent_brand_id()` /
    `pricing.model_brand_id()` 补，连表都认不出（`unknown`）就取这一行自己的 `id`——
    前端永远有一张能查的牌，绝不出现空 `brand_id`。
    """
    if not isinstance(rows, (list, tuple)):
        return rows
    out: list[Any] = []
    for row in rows:
        if not isinstance(row, Mapping):
            out.append(row)
            continue
        patched = {str(key): value for key, value in row.items()}
        brand = str(patched.get("brand_id") or "").strip()
        if not brand or brand == BRAND_UNKNOWN:
            key = str(patched.get("id") or patched.get("name") or "").strip()
            computed = str(resolve(key) or "").strip() if key else ""
            brand = computed if computed and computed != BRAND_UNKNOWN else key or BRAND_UNKNOWN
        patched["brand_id"] = brand
        out.append(patched)
    return out


def _brands(data: dict[str, Any]) -> dict[str, Any]:
    """census 里的两张榜都过一遍 `_brand_rows`（只动 `agents` / `models` 两个键，其余原样）。"""
    for key, resolve in (("agents", agent_brand_id), ("models", model_brand_id)):
        if key in data:
            data[key] = _brand_rows(data[key], resolve)
    return data


def _brand_marks_of(rows: Any, kind: str) -> dict[str, Any]:
    """把一列榜单收成 `{brand_id: 标}`：**只收这一列的 brand_id、只收闭集里有的**。

    库里 45 枚标（Agent 29 + unknown、模型 14 + unknown）不全塞进产物——一台机器一年也就用到十来个
    Agent / 几个模型族，全注入等于把一份静态图库塞进每个 HTML。模板那边轮不到精确命中时依次退：
    只为老产物留的旧正则 → `unknown` 中性标 → 字母兜底。
    收的键一定是数据层的 brand_id 原样（`claude_code` / `anthropic`），agent 与 model 两列分开收，
    同一个名字落在两列里也是两张标（`agent:claude_code` ≠ `model:anthropic`）。

    有闭集认不出的行时（`_brand_rows` 把 brand_id 取成了行 id），额外补一枚 `unknown` 中性标：
    前端拿行 id 查不到就退到它，画一枚中性圆环，比落成首字母更像个标，也不假装是某个品牌。

    没有这种行时**不补** `unknown`：这一侧注入的键集合必须正好等于该榜单上出现过的 brand_id 集合
    （多一个 `unknown` 就是多塞一枚没人用的标）。
    """
    table: dict[str, Any] = {}
    if not isinstance(rows, (list, tuple)):
        return table
    unrouted = False
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        brand = str(row.get("brand_id") or "").strip()
        if not brand or brand in table:
            continue
        if not has_mark(kind, brand):
            # 闭集认不出的行（`_brand_rows` 取成了行 id）：不按这个键注入，最后补一枚中性标。
            unrouted = True
            continue
        table[brand] = mark_for(kind, brand)
    if unrouted:
        table[BRAND_UNKNOWN] = mark_for(kind, BRAND_UNKNOWN)
    return table


def _brands_block(data: dict[str, Any], *, ranking: str = "all") -> dict[str, Any]:
    """`{agent: {…}, model: {…}}`：两侧命名空间分开，键是 brand_id 原样。

    挂在 `census.brands` 而不是 payload 顶层：payload 的顶层键集是冻结契约（`{census, narrative,
    semantics, themes, angles, lang, theme}` 七个，`test_render*` 都在断言它），图标表是渲染期查表用的
    数据，跟 census 一起走这块，不另开顶层键。
    """
    def marks(key: str, kind: str) -> dict[str, Any]:
        rows = data.get(key)
        if ranking == "all" or not isinstance(rows, list):
            return _brand_marks_of(rows, kind)
        # paint2 先滤掉无效行，再按可用的统计量排名。旧版无账单视图，保留两种榜首。
        ranked = []
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            names = {str(value or "").strip().lower() for value in (row.get("name"), row.get("id") or row.get("model"))}
            if names == {""} or names & {"unknown", "synthetic", "<synthetic>", "未标注模型"}:
                continue
            if _number(row, "tokens") > 0 or _number(row, "sessions") > 0:
                ranked.append(row)
        ranked.sort(key=lambda row: _number(row, "sessions"), reverse=True)
        selected = ranked[:5] if ranking != "tokens" else []
        if ranking != "sessions":
            ranked.sort(key=lambda row: _number(row, "tokens"), reverse=True)
            selected.extend(ranked[:5])
        return _brand_marks_of(selected, kind)

    return {"agent": marks("agents", "agent"), "model": marks("models", "model")}


def _census(value: Any) -> dict[str, Any]:
    """归一化 census：非映射就当空盘，并补齐 `empty` 布尔位 + 热力图档位。

    `generated_at` 保留原始采集时间供核对和来信落款使用，缺失时不补当前时钟。
    """
    data: dict[str, Any] = dict(value) if isinstance(value, Mapping) else {}
    raw_generated = data.get("generated_at")
    generated_at = raw_generated.strip() if isinstance(raw_generated, str) else ""
    data["generated_at"] = generated_at
    data["cutoff"] = cutoff_metadata()
    flag = data.get("empty")
    data["empty"] = flag if isinstance(flag, bool) else _looks_empty(data)
    data = _brands(_with_heatmap_levels(_finite(_scrub(data))))
    # 访客重渲染直接读取旧 HTML，未经过本版 census 的事件筛选。
    activity = data.get("activity")
    night = activity.get("latest_night") if isinstance(activity, dict) else None
    if isinstance(night, dict) and "text" in night:
        text = _strip_harness_injected(night["text"])
        night["text"] = "" if privacy.is_non_evidence_text(text) else text
    data["brands"] = _brands_block(data)
    return data


def _quantile_point(values: Sequence[float], q: float) -> float:
    """线性插值分位（只给非零序列用；values 必须已升序）。"""
    if not values:
        return 0.0
    if len(values) == 1:
        return float(values[0])
    pos = (len(values) - 1) * q
    low = int(math.floor(pos))
    high = min(low + 1, len(values) - 1)
    weight = pos - low
    return float(values[low]) * (1.0 - weight) + float(values[high]) * weight


def _heatmap_levels(tokens: Sequence[float], quantiles: Sequence[float],
                    sessions: Sequence[int] | None = None) -> list[int]:
    """把每天的 tokens 按四档分位打级：0 = 当天没记录，1..4 = 递增档位。

    分档只用 `activity.heatmap_quantiles`（P25/P50/P75/P90），绝不再用 `tokens / maxTok` 线性比：
    单日峰值一天的盘面用线性比会把其余所有活跃日压成 1 档，全年起伏就死了。
    对于只有真实对话但没有实测 token（如 Cursor 历史活跃日）的日期，按有对话日的中位数给 1–2 档，
    不画成 0 档黑格。
    """
    cuts = sorted(float(v) for v in quantiles if isinstance(v, (int, float)) and float(v) > 0)
    if len(cuts) < len(QUANTILES):
        # 分位缺失（老 census / 合成夹具）：只对 tokens > 0 的日期就地补算。
        nonzero = sorted(float(v) for v in tokens if isinstance(v, (int, float)) and float(v) > 0)
        cuts = [_quantile_point(nonzero, q) for q in QUANTILES]
    active_sessions = sorted(int(s) for s in (sessions or ()) if isinstance(s, (int, float)) and not isinstance(s, bool) and int(s) > 0)
    session_median = 0.0
    if active_sessions:
        mid = len(active_sessions) // 2
        session_median = float(active_sessions[mid]) if len(active_sessions) % 2 else (active_sessions[mid - 1] + active_sessions[mid]) / 2.0
    levels: list[int] = []
    for idx, raw in enumerate(tokens):
        value = float(raw) if isinstance(raw, (int, float)) else 0.0
        if value <= 0:
            sess = int(sessions[idx]) if sessions is not None and idx < len(sessions) and isinstance(sessions[idx], (int, float)) and not isinstance(sessions[idx], bool) else 0
            levels.append((1 if sess <= session_median else 2) if sess > 0 else 0)
            continue
        level = 1
        for cut in cuts:
            if value > cut:
                level += 1
        levels.append(min(4, level))
    return levels


def _with_heatmap_levels(data: dict[str, Any]) -> dict[str, Any]:
    """在 `activity` 里补一份与 `heatmap` 等长的档位数组（前端只读它上色）。"""
    activity = data.get("activity")
    if not isinstance(activity, Mapping):
        return data
    heatmap = activity.get("heatmap")
    if not isinstance(heatmap, list) or not heatmap:
        return data
    tokens: list[float] = []
    sessions: list[int] = []
    for cell in heatmap:
        raw = cell.get("tokens") if isinstance(cell, Mapping) else 0
        tokens.append(float(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else 0.0)
        raw_s = cell.get("sessions") if isinstance(cell, Mapping) else 0
        sessions.append(int(raw_s) if isinstance(raw_s, (int, float)) and not isinstance(raw_s, bool) else 0)
    quantiles = activity.get("heatmap_quantiles")
    cuts = list(quantiles) if isinstance(quantiles, (list, tuple)) else []
    patched = dict(activity)
    # 旧版报告可能只保存了逐日数据。沿用采集时的口径：按场次计活跃，按用量选最忙日。
    daily = {cell["date"]: (count, usage) for cell, count, usage in zip(heatmap, sessions, tokens)
             if isinstance(cell, Mapping) and isinstance(cell.get("date"), str) and cell["date"]}
    active = sorted(day for day, (count, _) in daily.items() if count > 0)
    if active:
        from .census import _longest_run
        if not patched.get("days_active"):
            patched["days_active"] = len(active)
        if not patched.get("streak_days"):
            patched["streak_days"] = len(_longest_run(active))
    if daily and not (patched.get("busiest_day") or {}).get("date"):
        busiest = min(daily, key=lambda day: (-daily[day][1], day))
        if daily[busiest][1] > 0:
            patched["busiest_day"] = {"date": busiest}
    patched["heatmap_quantiles"] = [_finite(float(c)) for c in cuts if isinstance(c, (int, float))] or \
        [_quantile_point(sorted(t for t in tokens if t > 0), q) for q in QUANTILES]
    patched["heatmap_levels"] = _heatmap_levels(tokens, patched["heatmap_quantiles"], sessions)
    data = dict(data)
    data["activity"] = patched
    return data


def _narrative(value: Any, lang: str) -> dict[str, Any]:
    """归一化叙事：非映射给空字典；文案缺了就是缺，界面不回填假字符串。"""
    data: dict[str, Any] = dict(value) if isinstance(value, Mapping) else {}
    data["lang"] = lang
    return _finite(_scrub(data))


def _block(value: Any, key: str) -> dict[str, Any]:
    """语义 / 主题 / 视角三块：非映射一律给空字典（模板按「没料就不画」处理）。"""
    if isinstance(value, Mapping):
        return _finite(_scrub(dict(value)))
    return {}


def _angles_block(value: Any) -> dict[str, Any]:
    """P5 视角块：补一道金句来源的收口（v4.2 §3.1）。

    - `golden_quote` 有内容 → `golden_quote_source` 必须是 `user` / `fact` 之一，认不出按 `user` 处理
      （v4.2 之前只可能装他的真原话，事实句是这一版才有的兜底）；
    - `golden_quote` 空 / 缺 → 两个字段都归空串，模板据此整块隐藏（不留空引语位这个空壳）；
    - 整个视角块是空字典 → 原样回空字典（没料就是没料，不塞空壳键）。
    """
    data = _block(value, "angles")
    if not data:
        return data
    quote = str(data.get("golden_quote") or "").strip()
    source = str(data.get("golden_quote_source") or "").strip()
    data["golden_quote"] = quote
    data["golden_quote_source"] = (source if source in QUOTE_SOURCES else "user") if quote else ""
    # 岁末短来信：原样保留正文（含 2–3 小段的 \n\n），不做破坏性裁剪 / 换行折叠。
    letter = data.get("letter")
    if isinstance(letter, str) and letter.strip():
        data["letter"] = letter
    elif "letter" in data:
        data.pop("letter", None)
    return data


def _lang(value: Any) -> str:
    """界面语言只认 zh / en；`en-US`、`EN` 之类按前两位归到 en，其余一律 zh。"""
    text = str(value or "").strip().lower()
    return "en" if text.startswith("en") else "zh"


def _theme(value: Any) -> str:
    """皮肤只认 auto / light / dark；认不出回退 auto（跟着宿主深浅色走）。"""
    text = str(value or "").strip().lower()
    return text if text in THEMES else "auto"


def _ensure_v3_angles(angles_block: dict[str, Any], census_block: Mapping[str, Any],
                      semantic_block: Mapping[str, Any], topics: Mapping[str, Any],
                      language: str) -> None:
    """补齐 P4 年度人格 / P5 Agent Computer 的展示层数据。

    优先复用调用方已有的 `angles["persona_v3"]` / `angles["hardware_v3"]`，其次退回
    `census` 里同名键；都缺失且盘面非空时用确定性构建器补齐（不调用 LLM）。
    """
    for key, builder_name in (("persona_v3", "persona_v3"), ("hardware_v3", "hardware_v3")):
        existing = angles_block.get(key)
        if not isinstance(existing, Mapping):
            existing = census_block.get(key)
        if isinstance(existing, Mapping):
            angles_block[key] = _finite(_scrub(dict(existing)))
            if key == "hardware_v3":
                from . import hardware_v3

                card = angles_block[key]
                card["footer_note"] = ""
                # 访客重渲染旧年报时，按原来的统计重建旧配置列和任务列，不重新采集。
                labels = [str(row[0]) for row in card.get("facts") or [] if isinstance(row, list) and row]
                evidence = card["evidence"] if isinstance(card.get("evidence"), dict) else {}
                outer = census_block.get("detected_machine")
                raw_local = census_block.get("hardware_local")
                id_sources = (evidence, outer, raw_local)
                machine = hardware_v3._local_machine(evidence, outer=outer)
                local = card.get("mode") == "local"
                column = ("本地推理", "Local Runs") if local else ("流畅并发", "Streams")
                measured = evidence.get("task_count" if local else "workstation_tier")
                copy = [str(card.get(k, "")) for k in ("title", "lead", "panel_title", "body")]
                values = [str(row[1]) for row in card.get("facts") or [] if isinstance(row, list) and len(row) > 1]
                # 旧卡的最高频任务也可能叫“本地推理”，仅凭列名识别不出它显示的是分项数。
                stale_local = False
                if local:
                    en = language == "en"
                    title = hardware_v3.LOCAL_TITLE_EN if en else hardware_v3.LOCAL_TITLE
                    form = hardware_v3._device_form(evidence)
                    if form == "compact":
                        form = hardware_v3._device_form(machine)
                    has_specs = measured is not None or bool(evidence.get("device_model") or machine)
                    stale_local = card.get("title") != title or (has_specs and card.get("device_form") != form)
                    if ("machine" in evidence or any(k in evidence for k in hardware_v3._MACHINE_NAMES)
                            or any(hardware_v3._mentions_machine(str(evidence.get(k) or ""), *id_sources)
                                   for k in ("device_model", "top_task_label", "top_task_label_en"))):
                        stale_local = True
                    if measured is not None:
                        total = hardware_v3._compact_count(hardware_v3._as_int(measured), en)
                        stale_local = stale_local or len(values) < 3 or values[2] != total
                # 带宽的单位有斜杠，其他字段仍按原规则检查。
                values = [v for v in values if not re.fullmatch(r"\d+(?:\.\d+)? [GT]B/s", v)]
                visible = " ".join(copy + labels + values)
                if local and any(privacy.is_sensitive_project(str(value or "")) for value in (
                        visible, evidence.get("top_task_label"), evidence.get("top_task_label_en"))):
                    stale_local = True
                if (stale_local or (measured and labels and labels[-1] not in column)
                        or hardware_v3._PRIVATE_COPY.search(visible) or hardware_v3._mentions_machine(visible, *id_sources)):
                    angles_block[key] = hardware_v3.build_hardware(
                        dict(census_block), dict(semantic_block), dict(topics),
                        local_hardware=evidence if local else None, detected_machine=machine, lang=language)
                elif machine is not None:
                    evidence["detected_machine"] = hardware_v3._machine_specs(machine, language, *id_sources)
            continue
        if census_block.get("empty"):
            continue
        if builder_name == "persona_v3":
            from . import persona_v3 as builder_module
            value = builder_module.build_persona(dict(census_block), dict(semantic_block),
                                                 dict(topics), lang=language)
        else:
            from . import hardware_v3 as builder_module
            value = builder_module.build_hardware(dict(census_block), dict(semantic_block),
                                                 dict(topics), lang=language)
        angles_block[key] = _finite(_scrub(value))


def _trim_project_names(census: dict, semantic: dict, angles: dict) -> None:
    """只缩短卡片生成后留在 HTML 里的超长项目名和项目 ID 副本，不改原始统计、计数、引文或来信。"""
    def short(name: Any) -> Any:
        return name[:63] + "…" if isinstance(name, str) and len(name) > 64 else name

    def short_id(raw_id: Any) -> Any:
        if isinstance(raw_id, str) and len(raw_id) > 64:
            digest = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()[:12]
            return f"{raw_id[:48]}#{digest}"
        return raw_id

    projects = census.get("projects")
    for rows in (projects.get("top") if isinstance(projects, dict) else None, semantic.get("projects")):
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    if "name" in row:
                        row["name"] = short(row["name"])
                    if "id" in row:
                        row["id"] = short_id(row["id"])
                    if "record_id" in row:
                        row["record_id"] = short_id(row["record_id"])
    activity = census.get("activity")
    if isinstance(activity, dict):
        for key in ("busiest_day", "latest_night"):
            row = activity.get(key)
            if isinstance(row, dict):
                if "project" in row:
                    row["project"] = short(row["project"])
                if "project_id" in row:
                    row["project_id"] = short_id(row["project_id"])
    persona = angles.get("persona_v3")
    evidence = persona.get("evidence") if isinstance(persona, dict) else None
    signals = evidence.get("signals") if isinstance(evidence, dict) else None
    if isinstance(signals, dict):
        if isinstance(signals.get("top_projects"), list):
            signals["top_projects"] = [short(name) for name in signals["top_projects"]]
        night = signals.get("latest_night")
        if isinstance(night, dict):
            if "project" in night:
                night["project"] = short(night["project"])
            if "project_id" in night:
                night["project_id"] = short_id(night["project_id"])


def boot_payload(census: Any, narrative: Any, *, semantic: Any = None, themes: Any = None,
                 angles: Any = None, lang: str = "zh", theme: str = "auto",
                 include_full_letter: bool = True) -> dict[str, Any]:
    """组装注入用的 JSON：`{census, narrative, semantics, themes, angles, lang, theme}` 七个键。

    只有一份 census（v3.3 取消 safe / display 双轨）；`semantics` 是入参 `semantic` 的落地键名。
    """
    language = _lang(lang)
    topics = _block(themes, "themes")
    if isinstance(topics.get("prompts"), list):
        topics["prompts"] = [row for row in topics["prompts"] if isinstance(row, dict)
                             and (not localization.is_raw_request(row.get("text"))
                                  or (language == "en" and is_english_prompt(row)))]
    census_block = _census(census)
    narrative_block = _narrative(narrative, language)
    semantic_block = _block(semantic, "semantics")
    # 语义层允许用泛称保留日期。卡片缺原话时，只能展示具体任务名。
    night = semantic_block.get("latest_night")
    if isinstance(night, dict):
        name = str(night.get("name") or "").strip()
        # 旧盘面可能把聚合标签当路径，再给末段加上任务名后缀。
        base = name.removesuffix(" 的事").removesuffix(" work")
        if name in (semantics.DEFAULT_NIGHT, semantics.DEFAULT_NIGHT_EN) or privacy.is_placeholder_project(base) or base in (
            UNNAMED_PROJECT_LABEL, *UNNAMED_PROJECT_LABEL.split("/"),
            localization.unnamed_project_label("zh"), localization.unnamed_project_label("en"),
        ):
            night.pop("name", None)
    angles_block = _angles_block(angles)
    _ensure_v3_angles(angles_block, census_block, semantic_block, topics, language)
    _trim_project_names(census_block, semantic_block, angles_block)
    # 旧报告也只注入整理后的卡片，不保留原始设备快照和重复的旧文案。
    for key in ("hardware_v3", "hardware_local", "detected_machine"):
        census_block.pop(key, None)
    p5 = narrative_block.get("p5")
    p5 = p5 if isinstance(p5, dict) else {}
    raw_letter = angles_block.get("letter") or p5.get("letter")
    include = include_full_letter is True
    if angles_block.get("letter") or not include:
        p5.pop("letter", None)
    angles_block["letter_full_included"] = include
    if include:
        angles_block.pop("letter_export_default_hidden", None)
    else:
        # 旧版也在 p5 保存正文和摘录。访客只收到一份摘录，不能把另一份留在 JSON 里。
        angles_block["letter_export_default_hidden"] = True
        angles_block.pop("letter", None)
        old_preview = p5.pop("letter_preview", None)
        if not angles_block.get("letter_preview") and isinstance(old_preview, str):
            angles_block["letter_preview"] = old_preview
    if isinstance(raw_letter, str) and raw_letter.strip():
        from .angles import LETTER_PREVIEW_MAX_LINES, _letter_copy, _preview_rows, extract_letter_preview
        preview = str(angles_block.get("letter_preview") or "")
        if language == "en":
            raw_letter = _letter_copy(raw_letter, language)
            if include and "letter" in angles_block:
                angles_block["letter"] = raw_letter
            preview = _letter_copy(preview, language)
        if not preview.strip() or _preview_rows(preview) > LETTER_PREVIEW_MAX_LINES:
            opening = raw_letter if include else raw_letter.strip().splitlines()[0]
            preview = extract_letter_preview(opening, language)
        if not include:
            from .angles import _clean_letter, _preview_clip, _preview_len
            # 摘录可能规范化标点和日期、重新换行。短来信若整封放得下，只交付开头。
            letter = _clean_letter(raw_letter, language)
            if letter and "".join(letter.split()) in "".join(_clean_letter(preview, language).split()):
                preview = re.split(r"\n|(?<=[。！？!?])|(?<=\.)\s+", letter, maxsplit=1)[0]
                if preview == letter:
                    preview = _preview_clip(letter, language, _preview_len(letter, language) // 2)
        angles_block["letter_preview"] = preview
    return {
        "census": census_block,
        "narrative": narrative_block,
        "semantics": semantic_block,
        "themes": topics,
        "angles": angles_block,
        "lang": language,
        "theme": _theme(theme),
    }


def _tag() -> str:
    """注入点标签：`<script id=<DATA_ID> type=application/json>`；模板里必须恰好出现一次。"""
    return '<script id="' + DATA_ID + '" type="application/json">'


def _dumps(payload: Mapping[str, Any]) -> str:
    """序列化成可安全放进 `<script type="application/json">` 的文本（不转义中文，禁 NaN）。"""
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    for old, new in _ESCAPES:
        raw = raw.replace(old, new)
    return raw


def _js_literal(value: Any) -> str:
    """把本地化词表写成脚本可直接读取的 JS 字面量（键名保留可读格式，字符串安全转义）。"""
    if isinstance(value, Mapping):
        parts: list[str] = []
        for key, item in value.items():
            name = str(key)
            label = name if _JS_KEY.match(name) else json.dumps(name, ensure_ascii=False)
            parts.append(f"{label}: {_js_literal(item)}")
        return "{" + ", ".join(parts) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_js_literal(item) for item in value) + "]"
    raw = json.dumps(value, ensure_ascii=False)
    for old, new in _ESCAPES:
        raw = raw.replace(old, new)
    return raw


def _asset_js_uri(uri: str) -> str:
    """把 data URI 安全放进 JS 双引号字符串，同时避免 base64 里偶然出现 NaN / Infinity / undefined。"""
    safe = uri.replace("\\", "\\\\").replace('"', '\\"')
    for token, escaped in (("NaN", "N\\x61N"), ("Infinity", "\\x49nfinity"), ("undefined", "\\x75ndefined")):
        while token in safe:
            safe = safe.replace(token, escaped, 1)
    return safe


def template_text() -> str:
    """读模板原文（每次读盘：开发期改模板不用重启）。"""
    return TEMPLATE_PATH.read_text(encoding="utf-8")


def render_script_source(text: str | None = None) -> str:
    """模板里那段渲染脚本的原文（两个标记之间，含标记本身）。

    这是**唯一源**：产物内联的就是它，`write(..., sidecar=True)` 落盘的外置脚本也是它——
    内联与外置逐字节相同，不存在第二份逻辑要同步。标记是 JS 注释，所以切出来的这段本身就是
    一个能直接跑完整页面的脚本（`(function(){…})();`）。

    模板结构被改坏（标记丢了一个 / 顺序反了）时直接抛：宁可生成失败，也不要产出一份
    「外置脚本和内联不是同一份」的产物。
    """
    source = template_text() if text is None else text
    start = source.find(SRC_BEGIN)
    end = source.find(SRC_END)
    if start < 0 or end < 0 or end < start:
        raise RuntimeError(f"模板里的渲染脚本标记不全（{SRC_BEGIN} / {SRC_END}）：{TEMPLATE_PATH}")
    return source[start:end + len(SRC_END)]


def sidecar_name(source: str) -> str:
    """外置脚本的文件名：`wrapped.<sha256 前 16 位>.render.js`（内容寻址，同源相对路径）。"""
    return SIDECAR_PREFIX + hashlib.sha256(source.encode("utf-8")).hexdigest()[:16] + SIDECAR_SUFFIX


def sidecar_path_for(path: str | Path, source: str) -> Path:
    """某个产物 HTML 对应的外置脚本路径（同目录）。"""
    return Path(path).expanduser().with_name(sidecar_name(source))


def render_html(census: Any, narrative: Any, *, semantic: Any = None, themes: Any = None,
                angles: Any = None, lang: str = "zh", theme: str = "auto",
                sidecar: bool | str = False, include_full_letter: bool = True) -> str:
    """渲染 5 屏自包含 HTML。

    口径：
      - `census` 只有一份（v3.3 取消 safe / display 双轨），热力图档位在这里算好再注入；
      - `narrative` 是 P1–P5 文案骨架，缺字段就是缺，不补假文案；
      - `semantic`（语义项目名 / 最忙日 / 最晚凌晨）、`themes`（年度主题 + 高频 Prompt）、
        `angles`（P5 视角）各自是独立块，缺了就少一块，不留空壳；
      - `lang` 决定模板里两套词表用哪套，`theme` 决定初始皮肤（auto = 跟随宿主 prefers-color-scheme）；
      - `sidecar`：**默认 False**，探测点换成空串——产物里不留任何探测，纯单文件自包含；
        传 True 时写进内容 hash 文件名（配合 `write(..., sidecar=True)` 落盘的那份外置脚本），
        传字符串则按给定文件名写（给自建静态服务用）。不管哪种，产物里那份内联逻辑都在：
        外置脚本只是加速，取不到就改用内联脚本。
      - 返回值是完整 HTML 文本，含 5 个 `<section id="pN">`、零外链、单点注入的 JSON。
    """
    payload = boot_payload(census, narrative, semantic=semantic, themes=themes, angles=angles,
                           lang=lang, theme=theme, include_full_letter=include_full_letter)
    html, _ = _render_document(payload, sidecar)
    return html


def guest_html(body: bytes, *, include_full_letter: bool = False) -> bytes | None:
    """访客和导出默认只含摘录。无法解析的年报拒绝交付，普通 HTML 原样返回。"""
    if not isinstance(body, (bytes, bytearray)):
        return None
    raw = bytes(body)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        if b"pam-wrapped-data" in raw:
            return None
        return raw
    found = list(_DATA_SCRIPT_RE.finditer(text))
    if not found:
        return None if "pam-wrapped-data" in text else raw
    if len(found) != 1:
        return None
    try:
        payload = json.loads(found[0].group(1))
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("census"), dict):
        return None
    try:
        html = render_html(
            payload.get("census"),
            payload.get("narrative") or {},
            semantic=payload.get("semantics") or {},
            themes=payload.get("themes") or {},
            angles=payload.get("angles") or {},
            lang=payload.get("lang") or "zh",
            theme=payload.get("theme") or "auto",
            include_full_letter=include_full_letter,
        )
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RuntimeError,
            UnicodeError, LookupError, ArithmeticError, ImportError):
        return None
    if not isinstance(html, str) or not html:
        return None
    return html.encode("utf-8")


def _inline_census(payload: Mapping[str, Any]) -> dict[str, Any]:
    """保留完整统计和榜单，只把 HTML 需要的图标与热图档位写进文件。"""
    data = dict(payload["census"])
    billing = (payload.get("narrative") or {}).get("billing")
    usage = data.get("tokens") or {}
    ranking = "both"
    if isinstance(billing, Mapping) and isinstance(usage, Mapping):
        total = billing.get("total")
        exact = (isinstance(total, Mapping) and total.get("available") is True and _number(total, "value") > 0
                 and not (usage.get("estimated") or usage.get("estimated_sessions") or _number(data, "scan.estimated_sessions"))
                 and usage.get("status") not in ("estimated", "partial", "missing", "unverified"))
        ranking = "tokens" if exact else "sessions"
    data["brands"] = _brands_block(data, ranking=ranking)
    activity = data.get("activity")
    year = str(data.get("year") or "")
    if isinstance(activity, Mapping) and re.fullmatch(r"[1-9]\d{3}", year):
        heat = activity.get("heatmap")
        levels = activity.get("heatmap_levels") or []
        # 省略日期后模板按日历下标取色。先把档位映射回日期，缺日或重日仍保留原表。
        if isinstance(heat, list) and len(heat) in (365, 366) and len(levels) == len(heat):
            days = _year_days(int(year))
            by_day = {row["date"]: level for row, level in zip(heat, levels)
                      if isinstance(row, Mapping) and isinstance(row.get("date"), str)}
            if len(days) == len(heat) and by_day.keys() == set(days):
                data["activity"] = dict(activity, heatmap_levels=[by_day[day] for day in days])
                del data["activity"]["heatmap"]
    return data


def _render_document(payload: Mapping[str, Any], sidecar: bool | str) -> tuple[str, str | None]:
    """从同一次模板读取生成 HTML 和需要落盘的脚本，避免模板更新时文件名与内容错配。"""
    text = template_text()
    count = text.count(PLACEHOLDER)
    if count != 1:
        raise RuntimeError(f"模板注入点必须恰好出现一次，实际 {count} 次：{TEMPLATE_PATH}")
    # 注入点必须挂在约定的标签上（id 与 render.DATA_ID 一致），否则前端脚本取不到数据。
    if text.count(_tag()) != 1:
        raise RuntimeError(f"模板里的注入标签必须是 {_tag()}…</script>，且恰好一次：{TEMPLATE_PATH}")
    if text.count(SIDECAR_PLACEHOLDER) != 1:
        raise RuntimeError(f"模板里的 sidecar 探测点必须恰好出现一次：{SIDECAR_PLACEHOLDER}")
    if text.count(COPY_PLACEHOLDER) != 1:
        raise RuntimeError(f"模板里的文案注入点必须恰好出现一次：{COPY_PLACEHOLDER}")
    language = payload.get("lang")
    former = json.loads((Path(__file__).resolve().parents[1] / "data" / "pre_rename_identity.json").read_text(encoding="utf-8"))["product_names"]
    copy_js = _js_literal({**localization.template_copy(language), "former_brands": former})
    localized = text.replace(COPY_PLACEHOLDER, copy_js, 1)
    if language == "en":
        localized = localized.replace('<html lang="zh"', '<html lang="en"', 1)
    assets = _load_v3_assets()
    angles = payload.get("angles") or {}
    hw = angles.get("hardware_v3") or {}
    evidence = hw.get("evidence")
    form = hw.get("device_form") or (evidence.get("device_form") if isinstance(evidence, Mapping) else None)
    unused = {"__PAM_ASSET_DEVICE_MILI__" if form == "long_box" else "__PAM_ASSET_DEVICE_LONG_MILI__"}
    if (angles.get("persona_v3") or {}).get("art") not in ("dispatch", "collect", "lab"):
        unused.add("__PAM_ASSET_MILI_EXTRA__")
    for placeholder, _filename in _ASSET_PLACEHOLDERS:
        if placeholder not in localized:
            raise RuntimeError(f"模板里缺少静态资源占位符：{placeholder}")
        localized = localized.replace(placeholder, "" if placeholder in unused else _asset_js_uri(assets[placeholder]))
    html = localized.replace(PLACEHOLDER, _dumps({**payload, "census": _inline_census(payload)}))
    script = render_script_source(text) if sidecar is True else None
    name = sidecar_name(script) if script is not None else (str(sidecar) if sidecar else "")
    html = html.replace(SIDECAR_PLACEHOLDER, name)
    leftover = _LEFTOVER.search(html)
    if leftover is not None:
        raise RuntimeError(f"模板里还有必须替换的占位符：{leftover.group(0)}")
    return html, script


def write(path: str | Path, sidecar: bool = False, include_full_letter: bool = True, **kw: Any) -> Path:
    """渲染并落盘，返回写出的路径。

    用法：`write(p, census=…, narrative=…, semantic=…, themes=…, angles=…, lang="zh", theme="auto")`；
    父目录自动创建；参数名写错直接抛 TypeError（不静默吞，免得拿空报告当成生成成功）。

    `sidecar=True` 时同目录多落一份 `wrapped.<hash>.render.js`（内容与该产物内联的那段脚本逐字节相同）。
    产物本身**照样自包含**：拷走 HTML 单独打开会走内联脚本，不依赖这个文件；它只是给「HTTP 提供 +
    允许缓存」的场景省掉内联脚本的重复解析 / 编译。默认 False = 只落单文件，行为与 v3.3 一致。
    服务端给它回 `Cache-Control: SIDECAR_CACHE_CONTROL`（文件名带内容 hash，可以永久缓存）。

    返回产物 HTML 的路径。外置脚本路径按 `sidecar_path_for(target, script)` 计算。
    """
    allowed = {"census", "narrative", "semantic", "themes", "angles", "lang", "theme"}
    unknown = sorted(set(kw) - allowed)
    if unknown:
        raise TypeError("write() 不认识的参数：" + "、".join(unknown))
    kw["include_full_letter"] = include_full_letter
    payload = boot_payload(kw.pop("census", None), kw.pop("narrative", None), **kw)
    html, script = _render_document(payload, bool(sidecar))
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    if script is not None:
        sidecar_path_for(target, script).write_bytes(script.encode("utf-8"))
    target.write_bytes(html.encode("utf-8"))
    return target
