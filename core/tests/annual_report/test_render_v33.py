# v3.3 渲染层自检（C-render）：5 屏结构、DOM 钩子、注入 payload、零值隐藏、分位分档、双语文案。
#
# 口径全部照抄 _annual_report/CONTRACT-v3.3.md：
#   §0 铁律（5 屏 / 零值隐藏 / 去防御化 / 禁用词 / 单位统一 / 不做假 TPS）
#   §3 5 屏 DOM 与数据契约（钩子表 + 注入点 + payload 形状 + 禁止出现的四个记号）
#   §1 热力图按 heatmap_quantiles 分 4 档（不许用 tokens/max 线性分档）
#   §4-§7 P4 标签 / P5 视角的形状（渲染只读，不编数字）
#
# 说明：页面正文由模板里的应用脚本在运行时按注入 JSON 渲染，所以这里的断言分两层：
#   1) 静态层：模板/产物的结构与词表（section、钩子、禁用词、外链、脏数字、文案）；
#   2) 数据层：注入 JSON 的解析结果（payload 形状、热力图档位、零值、空态标志）。
# 真实版面（字叠、塌陷、留白）由交付时的人工截图目视验收，不放进单测。
from __future__ import annotations

import copy
import json
import math
import re
from pathlib import Path

import pytest

from pam.annual_report import render

TEMPLATE = render.TEMPLATE_PATH
DATA_ID = render.DATA_ID

# 注入块：`<script id="pam-wrapped-data" type="application/json">…</script>`
DATA_BLOCK_RE = re.compile(
    r'<script\b[^>]*\bid="' + re.escape(DATA_ID) + r'"[^>]*>(?P<body>.*?)</script>', re.S
)
COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
XMLNS_RE = re.compile(r'xmlns(?::\w+)?="http[^"]*"')
LEFTOVER_RE = re.compile(r"__PAM_[A-Z0-9_]+__")

# §0.4 禁用词黑名单（出现即 bug）。
BANNED_WORDS = (
    "AI 分身", "数字分身", "热敏小票", "跨平台武器库", "武器库", "邮票", "指挥句式",
    "含估算来源", "含代理价", "置信度", "硅谷 VC", "VC 尽调", "深夜咨询师", "确诊病历体",
    "Bonjour", "未标注模型", "某个凌晨的一次求助", "Project A", "Project B", "Project C",
)
# §3 禁止出现的四个记号（DOM 层）。
FORBIDDEN_MARKS = ("data-redact", "confidence", "radar")
# 任何 JSON 内部键名都不许印到界面上。
BANNED_KEYS = (
    "tokens.cache_hit_ratio", "cost.cache_savings_usd", "activity.latest_night",
    "tokens.total", "sessions.total", "cost.raw_cost_usd", "activity.heatmap_quantiles",
)
# §3 必含钩子。
HOOKS = (
    "bill-receipt",
    "agent-ranking", "model-ranking",
    "heatmap", "day-busiest", "day-latest",
    "themes", "prompts", "labels",
    "angle", "insights", "golden-quote", "mini-stats",
)
# 底部动作条：用户要求去掉「保存横屏海报 16:9」与「一键复制图片」，只留竖屏海报与换个视角。
SHARES = ('data-share="9:16"', "data-reangle")
# 用户要求去掉横版海报整条路径与右上角那条控制条（竖卡/横版海报 + 浅色/深色切换）：
# 这些节点、函数与钩子一个都不许再出现在产物里。
REMOVED_TOKENS = (
    "#landscape", "wide-art", "finish-wide", "paintWide", "STATE.wide",
    "data-mode", "data-theme", "#view-mode", "#theme-group", "#tools",
    'data-share="16:9"', 'data-share="copy"',
)


# ───────────────────────── 夹具 ─────────────────────────
def _heatmap(days: int = 60, dominant: bool = False) -> list[dict]:
    """60 天小热力图；dominant=True 时造「一天独大」（用来验证分位分档）。"""
    cells = []
    for i in range(days):
        month = 1 + i // 30
        day = 1 + i % 30
        tokens = 10_000_000 + i * 1_000_000
        if dominant and i == days - 1:
            tokens = 8_000_000_000
        cells.append({"date": f"2026-{month:02d}-{day:02d}", "tokens": tokens, "sessions": 1 + i % 9})
    return cells


def _fixture(dominant: bool = False) -> dict:
    """一份形状照 §1/§3-§7 的 v3.3 夹具（数字是真的自洽，不是随便编的）。"""
    heat = _heatmap(dominant=dominant)
    nonzero = sorted(c["tokens"] for c in heat if c["tokens"] > 0)

    def q(p: float) -> float:
        pos = (len(nonzero) - 1) * p
        lo = math.floor(pos)
        hi = min(lo + 1, len(nonzero) - 1)
        w = pos - lo
        return nonzero[lo] * (1 - w) + nonzero[hi] * w

    total = 114_730_000_000
    input_t, cached_t, writes_t, output_t = 7_540_000_000, 101_610_000_000, 5_210_000_000, 375_000_000
    read_base = input_t + cached_t + writes_t
    return {
        "census": {
            "schema": "pam.annual_report.census/3",
            "year": 2026, "timezone": "Asia/Shanghai", "language": "zh",
            "empty": False,
            "scan": {"agents": ["claude", "codex"], "files": 6512, "sessions": 11015,
                     "bytes": 23_000_000, "elapsed_ms": 12_400,
                     "estimated_sessions": 0, "estimated_share": 0.0},
            "tokens": {"input": input_t, "cached_input": cached_t, "cache_write": writes_t,
                       "output": output_t, "total": total,
                       "input_ratio": read_base / total, "output_ratio": output_t / total,
                       "cache_hit_ratio": cached_t / read_base, "new_input_ratio": input_t / total},
            "cost": {"usd": 153_847.0, "cache_savings_usd": 412_964.0, "raw_cost_usd": 566_811.0,
                     "currency": "USD",
                     "by_model": [
                         {"model": "claude-opus-5.5", "name": "Claude Opus 5.5", "usd": 88_011.0, "share": 0.57},
                         {"model": "gpt-6-astra", "name": "GPT-6 Astra", "usd": 19_729.0, "share": 0.13},
                         {"model": "legacy-lab-model", "name": "Legacy Lab Model", "usd": 0.0, "share": 0.0},
                     ]},
            "sessions": {"human": 4_061, "spawned": 6_954, "total": 11_015,
                         "with_usage": 10_992, "estimated": 0},
            "agents": [
                {"id": "claude", "name": "Claude Code", "sessions": 4_182, "human": 2_140,
                 "tokens": 41_400_000_000, "usd": 62_300.0, "share": 0.361},
                {"id": "codex", "name": "Codex", "sessions": 3_106, "human": 1_402,
                 "tokens": 33_900_000_000, "usd": 48_120.0, "share": 0.296},
                {"id": "pi", "name": "Pi", "sessions": 0, "human": 0, "tokens": 0, "usd": 0.0, "share": 0.0},
            ],
            "models": [
                {"id": "claude-opus-5.5", "name": "Claude Opus 5.5", "sessions": 3_918,
                 "tokens": 46_100_000_000, "usd": 88_011.0, "share": 0.402},
                {"id": "gpt-6-astra", "name": "GPT-6 Astra", "sessions": 2_640,
                 "tokens": 28_400_000_000, "usd": 19_729.0, "share": 0.248},
            ],
            "projects": {"count": 48, "top": [
                {"name": "_pm_deliverable_assets", "sessions": 2_406, "tokens": 21_000_000_000},
            ]},
            "channels": [],
            "activity": {
                "days_active": 214, "first_day": heat[0]["date"], "last_day": heat[-1]["date"],
                "streak_days": 22, "longest_session_minutes": 223,
                "busiest_day": {"date": heat[-1]["date"], "tokens": heat[-1]["tokens"],
                                "turns": 88, "sessions": 1_394, "agents": ["claude", "codex"]},
                "latest_night": {"date": "2026-12-16", "local_time": "04:25",
                                 "agent": "Claude Code", "agent_id": "claude"},
                "night_share": 0.177, "night_sessions": 1_950,
                "weekend_share": 0.31, "weekend_days": 41,
                "median_active_day_sessions": 18, "subagent_ratio": 0.631,
                "heatmap": heat,
                "heatmap_quantiles": [q(0.25), q(0.50), q(0.75), q(0.90)],
                "hourly": [4, 2, 1, 0, 1, 3, 9, 26, 58, 141, 320, 512,
                           604, 588, 690, 742, 806, 744, 612, 548, 498, 402, 288, 164],
            },
            "keywords": {"phrases": [{"phrase": "先读 CLAUDE.md 再动代码", "count": 42}]},
            "labels": [
                {"id": "grinder", "label": "真·肝帝", "desc": "连肝 22 天不带喘", "tier": "high"},
                {"id": "big_spender", "label": "千亿烧钱大户", "desc": "全年烧掉 114.73B Token", "tier": "high"},
                {"id": "multi_agent", "label": "工具收集癖", "desc": "横跨 11 款 AI Agent", "tier": "high"},
            ],
            "notes": [],
        },
        "narrative": {
            "lang": "zh", "engine": "offline", "dropped": [],
            "p1": {"headline": "2026，你在 11 个 AI Agent 上一共烧了 114.73B Token",
                   "input_line": "99.7% 都在读上下文，其中 88.9% 命中缓存",
                   "output_line": "真正写出来的只有 0.3%",
                   "bill_note": "无缓存原价约 $566,811，缓存替你省下 $412,964，折合实估 $153,847"},
            "p2": {"headline": "今年最常用的是 Claude Code 与 Codex",
                   "agent_note": "四个主力都跑了四位数个对话",
                   "model_note": "贵的那几个都花在长上下文改代码上"},
            "p3": {"headline": "2 月到 12 月几乎没停过",
                   "busiest_note": "那天几乎把一整个版本改完了",
                   "late_note": "这一天之后作息再没回到两点前"},
            "p4": {"headline": "今年在折腾 48 个项目",
                   "labels_note": "全部按客观行为触发"},
            "p5": {"angle": "diagnosis",
                   "angle_title": "2026 重度 AI 依赖确诊单",
                   "verdict_title": "慢性凌晨型重度协作依赖",
                   "insights": [
                       {"text": "全年 11,015 个对话里，有 6,954 个丢给了后台自己跑。",
                        "evidence": ["sessions.total"]},
                       {"text": "最晚的一次干到 04:25。", "evidence": ["activity.latest_night.local_time"]},
                       {"text": "缓存命中 88.9%。", "evidence": ["tokens.cache_hit_ratio"]},
                   ],
                   "golden_quote": "你不是在用 AI，你是把它当同事排班。",
                   "mini_stats": [{"label": "Token", "value": "114.73B"},
                                  {"label": "对话", "value": "10,954"}]},
        },
        "semantics": {
            "projects": [{"cwd": "/Users/u/_pm_deliverable_assets",
                          "name": "Familiar 开源发版与文档筹备", "sessions": 2_406}],
            "busiest_day": {"date": "2026-02-28", "name": "年度总结五屏改版的最后冲刺",
                            "quote": "把六屏砍成五屏，今晚必须出图"},
            "latest_night": {"date": "2026-12-16", "local_time": "04:25",
                             "name": "海报导出与间距微调", "quote": "两个比例都导出，再压一遍间距"},
        },
        "themes": {
            "themes": [{"title": "Familiar 的发版与开源筹备", "summary": "一路补齐文档", "share": 0.32},
                       {"title": "年度总结的五屏改版", "summary": "重做热力图与海报", "share": 0.24}],
            "prompts": [{"text": "先读 CLAUDE.md 再动代码", "count": 42},
                        {"text": "别改别的文件", "count": 31}],
        },
        "angles": {
            "angle": "diagnosis",
            "angle_title": "2026 重度 AI 依赖确诊单",
            "verdict_title": "慢性凌晨型重度协作依赖",
            "insights": [{"text": "全年 11,015 个对话。", "evidence": ["sessions.total"]}],
            "golden_quote": "你不是在用 AI，你是把它当同事排班。",
        },
        "lang": "zh", "theme": "auto",
    }


@pytest.fixture()
def fix() -> dict:
    return _fixture()


@pytest.fixture()
def html(fix: dict) -> str:
    return render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                              themes=fix["themes"], angles=fix["angles"])


def payload_of(html_text: str) -> dict:
    """取出注入的 JSON 并解析（顺便确认注入点只有一个、能被 JSON.parse 吃下）。"""
    found = list(DATA_BLOCK_RE.finditer(html_text))
    assert len(found) == 1, f"注入块必须恰好 1 个，实际 {len(found)} 个"
    body = found[0].group("body")
    assert LEFTOVER_RE.search(body) is None, "注入块里还有没被替换的占位符"
    return json.loads(body)


# ───────────────────────── 1. 注入与 payload ─────────────────────────
def test_template_single_injection_point() -> None:
    text = TEMPLATE.read_text(encoding="utf-8")
    assert text.count(render.PLACEHOLDER) == 1
    assert text.count('<script id="' + DATA_ID + '" type="application/json">') == 1


def test_payload_shape_is_seven_keys(fix: dict) -> None:
    payload = render.boot_payload(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                 themes=fix["themes"], angles=fix["angles"], lang="zh", theme="auto")
    assert set(payload) == {"census", "narrative", "semantics", "themes", "angles", "lang", "theme"}
    # v3.3 取消 safe / display 双轨：只剩一份 census。
    assert "display" not in payload and "safe" not in payload


def test_injected_json_is_parseable(html: str) -> None:
    payload = payload_of(html)
    assert payload["census"]["year"] == 2026
    assert payload["narrative"]["p1"]["headline"].startswith("2026")
    assert payload["semantics"]["latest_night"]["local_time"] == "04:25"
    assert payload["themes"]["themes"][0]["share"] == 0.32
    assert payload["angles"]["angle"] == "diagnosis"
    assert payload["lang"] == "zh"


def test_script_close_is_escaped(fix: dict) -> None:
    tricky = copy.deepcopy(fix)
    tricky["census"]["notes"] = ["</script><script>alert(1)</script>"]
    html_text = render.render_html(tricky["census"], tricky["narrative"], semantic=tricky["semantics"],
                                  themes=tricky["themes"], angles=tricky["angles"])
    body = DATA_BLOCK_RE.search(html_text).group("body")
    assert "</script>" not in body
    assert "<\\/" in body
    # 转义之后仍然能被 JSON 解析回来（`<\/` 在 JSON 里就是 `/`）。
    assert json.loads(body)["census"]["notes"] == ["</script><script>alert(1)</script>"]


def test_non_finite_numbers_are_zeroed(fix: dict) -> None:
    dirty = copy.deepcopy(fix)
    dirty["census"]["tokens"]["total"] = float("nan")
    dirty["census"]["cost"]["usd"] = float("inf")
    html_text = render.render_html(dirty["census"], dirty["narrative"], semantic=dirty["semantics"],
                                  themes=dirty["themes"], angles=dirty["angles"])
    payload = payload_of(html_text)
    assert payload["census"]["tokens"]["total"] == 0.0
    assert payload["census"]["cost"]["usd"] == 0.0
    assert "NaN" not in html_text and "Infinity" not in html_text


# ───────────────────────── 2. 5 屏与钩子 ─────────────────────────
def test_five_screens_only(html: str) -> None:
    for n in range(1, 6):
        assert len(re.findall(rf'<section\b[^>]*\bid="p{n}"', html)) == 1
        assert len(re.findall(rf'<section\b[^>]*\bdata-screen="{n}"', html)) == 1
    assert 'id="p6"' not in html and 'data-screen="6"' not in html
    # 5 个正片 + 1 个空态容器：正片 section 只有 5 个
    assert len(re.findall(r'<section\b[^>]*\bclass="slide"[^>]*\bid="p\d"', html)) == 5


def test_every_hook_present(html: str) -> None:
    for hook in HOOKS:
        assert f'id="{hook}"' in html, f"缺钩子 #{hook}"
    for mark in SHARES:
        assert mark in html, f"缺 {mark}"


def test_no_landscape_poster_no_control_bar(html: str) -> None:
    """用户要求去掉横版海报与那条控制条：横版整条路径 + 右上角工具栏 + 16:9/复制按钮都不许再出现。

    要保留的是竖版 5 屏本身、左右滑动/键盘翻页、`保存竖屏海报 9:16`、`换个视角`。
    删代码要删干净：不许留 `hidden` / `display:none` 的死节点。
    """
    for token in REMOVED_TOKENS:
        assert token not in html, f"用户要求去掉的东西还在：{token}"
    assert 'id="tools"' not in html and 'id="landscape"' not in html
    # 死节点也不留：没有被 hidden 藏起来的横版容器
    assert not re.search(r'<div[^>]*\bid="landscape"', html)
    assert not re.search(r'<aside[^>]*\bid="tools"', html)
    for keep in SHARES:
        assert keep in html, f"该留的被删了：{keep}"


def test_no_p6_no_redact_no_radar_no_confidence(html: str) -> None:
    for mark in FORBIDDEN_MARKS:
        assert mark not in html, f"产物里还留着 {mark}"
    assert "p6" not in html.lower()
    assert "Project A" not in html
    assert "某个凌晨的一次求助" not in html


def test_banned_words_absent(html: str) -> None:
    for word in BANNED_WORDS:
        assert word not in html, f"出现禁用词：{word}"


def test_json_keys_never_printed(html: str) -> None:
    """界面上不许出现 census 的点号键名（源码里用 get(CEN, "tokens.total") 这种取法是允许的）。"""
    text = COMMENT_RE.sub("", html)
    # 去掉应用脚本里的取值字符串，只看会进 DOM 的模板与文案
    visible = re.sub(r'<script\b.*?</script>', "", text, flags=re.S)
    for key in BANNED_KEYS:
        assert key not in visible, f"界面上印了 JSON 键名：{key}"
    for key in ("cache_hit_ratio", "raw_cost_usd", "heatmap_quantiles", "subagent_ratio"):
        assert key not in visible


# ───────────────────────── 3. 卫生：外链 / 脏数字 / emoji ─────────────────────────
def test_zero_external_links(html: str) -> None:
    stripped = XMLNS_RE.sub("", html)
    assert "http://" not in stripped
    assert "https://" not in stripped
    assert "<script src" not in html
    assert "<link " not in html.replace("<link rel=\"icon\"", "")


def test_no_dirty_numbers(html: str) -> None:
    assert "NaN" not in html
    assert "undefined" not in html
    assert "Infinity" not in html


def test_no_emoji(html: str) -> None:
    emoji = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u2B00-\u2BFF]")
    hits = emoji.findall(html)
    assert not hits, f"出现 emoji：{hits[:5]}"


def test_tabular_nums_in_place(html: str) -> None:
    assert html.count("tabular-nums") >= 5


def test_template_has_no_leftover_placeholder_syntax(html: str) -> None:
    assert LEFTOVER_RE.search(html) is None


# ───────────────────────── 4. 零值隐藏 ─────────────────────────
def test_zero_value_entries_are_filtered_in_template() -> None:
    """0 / 0% 的条目在渲染时直接不输出：模板里对价、占比、渠道都有硬过滤。"""
    text = TEMPLATE.read_text(encoding="utf-8")
    # 小票只收真实有价的模型（0 元 / 空名直接跳过）
    assert "if (!name || usd <= 0) { continue; }" in text
    # 三行注释与省钱卡都带 > 0 判断
    for guard in ('if (rawCost > 0)', 'if (saved > 0)', 'if (netCost > 0)'):
        assert guard in text, f"缺少零值隐藏判断：{guard}"
    # 占比为 0 的条形不画
    # 零值隐藏：主题占比为 0 时不画那条 bar（实现形态可以是三元表达式，只要存在 share>0 的判据即可）
    assert ('share > 0 ?' in text) or ('share <= 0' in text), '缺少主题占比的零值隐藏判断'
    # 渠道块整体不渲染（channels 为空时连容器都不出现）
    assert "channels" not in text


def test_zero_priced_model_not_in_receipt_payload_guard(fix: dict) -> None:
    """`by_model` 里 0 元的模型留在 census 里，但小票那层过滤会把它挡掉（静态确认过滤条件）。"""
    html_text = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                   themes=fix["themes"], angles=fix["angles"])
    payload = payload_of(html_text)
    zero = [m for m in payload["census"]["cost"]["by_model"] if m["usd"] == 0]
    assert zero and zero[0]["name"] == "Legacy Lab Model"
    assert "usd <= 0" in html_text


def test_raw_prompt_pool_never_enters_payload(fix: dict) -> None:
    """原话池是 themes 的输入原料，不是展示数据：注入前整键剔掉（免得用户自己写的词让禁用词扫描误报）。"""
    dirty = copy.deepcopy(fix)
    dirty["census"]["prompt_pool"] = ["我怀疑这个置信度是编的", "帮我算下置信度"]
    dirty["census"]["activity"]["samples"] = [{"text": "某个凌晨的一次求助"}]
    dirty["census"]["activity"]["quotes"] = ["含估算来源的截图"]
    dirty["themes"]["prompt_pool"] = ["硅谷 VC 视角写一段"]
    html_text = render.render_html(dirty["census"], dirty["narrative"], semantic=dirty["semantics"],
                                  themes=dirty["themes"], angles=dirty["angles"])
    payload = payload_of(html_text)
    assert "prompt_pool" not in payload["census"]
    assert "prompt_pool" not in payload["themes"]
    assert "samples" not in payload["census"]["activity"]
    assert "quotes" not in payload["census"]["activity"]
    for word in ("置信度", "含估算来源", "硅谷 VC", "某个凌晨的一次求助"):
        assert word not in html_text, f"原料漏进产物：{word}"


def test_zero_share_channels_not_rendered(fix: dict) -> None:
    """渠道块为空就整块不渲染：模板里连 channels 这个键都不读。"""
    text = TEMPLATE.read_text(encoding="utf-8")
    assert "channels" not in text


# ───────────────────────── 5. 热力图分位分档 ─────────────────────────
def test_heatmap_levels_use_quantiles_not_max() -> None:
    """造「一天独大」：线性 tokens/max 会把其余活跃日全压成 1 档，分位分档不会。"""
    fix = _fixture(dominant=True)
    html_text = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                   themes=fix["themes"], angles=fix["angles"])
    payload = payload_of(html_text)
    heat = payload["census"]["activity"]["heatmap"]
    levels = payload["census"]["activity"]["heatmap_levels"]
    assert len(levels) == len(heat)
    counts = {lv: levels.count(lv) for lv in (0, 1, 2, 3, 4)}
    # 低档仍有格子（不会被峰值日一把压平）
    assert counts[1] > 0, counts
    # 四档都被用到，才说明是按分位切开的
    assert all(counts[lv] > 0 for lv in (1, 2, 3, 4)), counts
    # 峰值日必须是最高档
    peak_index = max(range(len(heat)), key=lambda i: heat[i]["tokens"])
    assert levels[peak_index] == 4


def test_heatmap_levels_boundaries() -> None:
    """分档边界：≤P25 是 1 档，>P90 是 4 档，0 token 是 0 档。"""
    tokens = [0.0, 10.0, 20.0, 30.0, 40.0, 100.0]
    # 档位 = 1 + 「严格小于该值的分位个数」：≤P25 是 1 档，>P90 是 4 档，0 token 是 0 档。
    levels = render._heatmap_levels(tokens, [10.0, 20.0, 30.0, 40.0])
    assert levels == [0, 1, 2, 3, 4, 4]


def test_heatmap_quantiles_filled_when_missing() -> None:
    """老 census 没带分位：就地补算，不许回落成 tokens/max。"""
    census = {"tokens": {"total": 1}, "sessions": {"total": 1},
              "activity": {"heatmap": [{"date": "2026-01-01", "tokens": 5},
                                       {"date": "2026-01-02", "tokens": 50},
                                       {"date": "2026-01-03", "tokens": 500},
                                       {"date": "2026-01-04", "tokens": 5000}]}}
    payload = render.boot_payload(census, {})
    activity = payload["census"]["activity"]
    assert len(activity["heatmap_quantiles"]) == 4
    assert activity["heatmap_levels"] == [1, 2, 3, 4]


# ───────────────────────── 6. 空态 / 双语 / 皮肤 ─────────────────────────
def test_empty_state(html: str) -> None:
    assert 'id="empty-guide"' in html
    assert all(f'id="{hook}"' in html for hook in HOOKS)

    empty = {"empty": True, "sessions": {"total": 0}, "tokens": {"total": 0},
             "scan": {"files": 0, "sessions": 0, "agents": []}, "agents": [], "activity": {}}
    html_empty = render.render_html(empty, {})
    payload = payload_of(html_empty)
    assert payload["census"]["empty"] is True
    # 空盘不编数字：没有 by_model / heatmap 时不该冒出条形与格子数据
    assert payload["census"].get("activity", {}).get("heatmap_levels") in (None, [])


def test_english_vocab(fix: dict) -> None:
    html_text = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                   themes=fix["themes"], angles=fix["angles"], lang="en")
    payload = payload_of(html_text)
    assert payload["lang"] == "en"
    # 语言由应用脚本在启动时挂到 <html> 上（静态模板固定 zh）
    assert 'setAttribute("lang", "en")' in html_text
    for word in ("Annual bill / token receipt", "Top agents", "Top models",
                 "Busiest day", "Latest night", "Core themes", "Most used prompts",
                 "Personal labels", "Save 9:16 poster", "another angle"):
        assert word in html_text, f"英文词表缺：{word}"


def test_chinese_vocab(fix: dict) -> None:
    html_text = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                  themes=fix["themes"], angles=fix["angles"], lang="zh")
    # v5 正式词：P1 抬头就叫「年度账单」（旧词「Token 小票」已废，见 templates/wrapped.html 的 zh 词表）
    for word in ("年度账单", "Agent 排行", "模型排行", "年度最忙一天",
                 "年度最晚时刻", "年度核心主题", "年度高频 Prompt", "个人标签",
                 "保存竖屏海报", "换个视角"):
        assert word in html_text, f"中文词表缺：{word}"
    # 统计单位统一叫「对话」，中文正文里不再出现英文 Session
    assert "对话" in html_text
    assert " 个 Session" not in html_text and "Session 总数" not in html_text
    assert 'fSession: "对话总数"' in html_text
    assert 'msSession: "对话"' in html_text
    assert '"sessions.total": "全年对话"' in html_text
    payload = payload_of(html_text)
    visible = json.dumps({key: payload[key] for key in ("narrative", "angles", "themes", "semantics")},
                         ensure_ascii=False)
    assert "Session" not in visible


def test_lang_and_theme_normalization() -> None:
    assert render._lang("EN-us") == "en"
    assert render._lang("fr") == "zh"
    assert render._lang(None) == "zh"
    assert render._theme("DARK") == "dark"
    assert render._theme("pink") == "auto"


# ───────────────────────── 6b. 导出与五屏交互（PNG / iframe / 独立页） ─────────────────────────
FLAT_RE = re.compile(r"[ \t]*\n[ \t]*")
SUCCESS_WORDS = ("成功", "已保存", "已下载", "已生成", "下载完成", "saved", "downloaded", "success")


def flat(html_text: str) -> str:
    """把换行缩进压成单空格，断言才能贴着模板真实代码字符串写，又不被排版改动搞碎。"""
    return re.sub(r"\s+", " ", html_text)


def body_of(html_text: str, signature: str) -> str:
    """按函数签名切出函数体（到配对大括号为止），断言「这个函数里没有 X」用。"""
    at = html_text.index(signature)
    depth, start = 0, html_text.index("{", at)
    for i in range(start, len(html_text)):
        if html_text[i] == "{":
            depth += 1
        elif html_text[i] == "}":
            depth -= 1
            if depth == 0:
                return html_text[start:i + 1]
    raise AssertionError(f"函数体没闭合：{signature}")


def test_interaction_bridges(html: str) -> None:
    """桥协议：Esc / 换个视角 / 保存面板 / 翻页，一个都不能少。

    `pam: "annual-report-copy"`（一键复制图片）随用户要求去掉了，这里只留导出那条。
    """
    for bridge in ('pam: "esc"', 'pam: "annual-report-reangle"',
                   'pam: "annual-report-png"'):
        assert bridge in html, f"缺桥：{bridge}"
    assert 'pam: "annual-report-copy"' not in html, "复制图片的桥没有删干净"
    # CSP sandbox 不允许下载；嵌入页交给宿主保存，独立页展示长按/右键保存面板。
    assert "previewFile(await drawPoster(),name,ratio);" in html
    assert "长按或右键图片，即可保存原图" in html
    assert "dialog.setAttribute('open','')" in html
    assert "theblob(" not in html
    assert "createObjectURL" not in html
    assert "link.click()" not in html
    assert "if (!inViewer)" not in html
    # 复制：clipboard 那条路径跟着复制按钮一起删了
    assert "navigator.clipboard.write" not in html
    assert "ClipboardItem" not in html
    # 键盘：← → Home End
    for key in ("ArrowRight", "ArrowLeft", "Home", "End", "Escape"):
        assert key in html, f"缺按键：{key}"


def test_no_synthetic_download_paired_with_success(html: str) -> None:
    """「合成 <a download> 弹出成功提示」这条假成功路径必须彻底不存在。

    真正被禁的不是某一个函数名，而是「合成下载 + 报成功」这个组合：所以既扫全量
    download 记号，也在 share() 函数体里逐条确认提示语只有失败态。
    """
    for token in ("theblob(", "createObjectURL", "link.click()", "a.download",
                  ".download =", 'download="', "msSaveBlob", "toBlob("):
        assert token not in html, f"还在合成下载：{token}"
    share = body_of(html, "async function share()")
    assert "previewFile(await drawPoster(),name,ratio);" in share, "share() 必须走可见保存面板"
    calls = re.findall(r"toast\(([^)]+)\)", share)
    assert calls == ["T.imageFailed"], f"share() 里的提示只许是本地化失败态字段：{calls}"
    from pam.annual_report import localization
    assert localization.template_copy("zh")["imageFailed"] == "图片生成失败，请重试"
    # 全站 toast：只允许失败语义，不许出现「成功 / 已保存」这类字样。
    for call in re.findall(r"toast\((?:tr\()?'([^']*)'", html):
        lowered = call.lower()
        assert any(word in lowered for word in ("失败", "重试", "could not", "failed")), \
            f"这条提示不是失败语义：{call}"
        assert not any(word in lowered for word in SUCCESS_WORDS), f"提示在报成功：{call}"


def test_both_save_paths_exist(html: str) -> None:
    """`inViewer` 真/假两条路都得在，且都落到「可见面板」而不是下载。"""
    text = flat(html)
    assert "const inViewer = window.parent !== window;" in text
    assert ("if (inViewer) { try { dialog.showModal(); } catch (err) { "
            "dialog.setAttribute('open',''); } }") in text, "iframe 内的模态调用没了兜底"
    assert "if (!dialog.open) dialog.setAttribute('open','');" in text, "showModal 抛错后没有最终兜底"
    # 失败路径只报失败
    assert "图片生成失败，请重试" in html
    assert "dataUrl.indexOf('data:image/png;base64,') !== 0" in text, "没有校验 dataURL 就直接开面板"


def test_standalone_branch_uses_open_attribute(html: str) -> None:
    """独立页分支只靠 `open` 属性（`showModal()` 在无 allow-modals 时会抛/静默失效）。"""
    text = flat(html)
    preview = body_of(html, "function previewFile(canvas, name, ratio)")
    else_at = preview.index("} else {")
    standalone = preview[else_at:]
    assert "dialog.setAttribute('open','')" in standalone, "独立页分支没走 open 属性"
    assert "showModal()" not in standalone, "独立页分支不该再调 showModal()"
    # 关闭：close() 之后还要手工去属性，否则非模态面板关不掉
    close_body = body_of(html, "function closePanel()")
    assert "dialog.close()" in close_body
    assert "dialog.removeAttribute('open');" in close_body
    assert "el('close-save').onclick = ()=>closePanel();" in text
    assert "if (e.target === dialog) closePanel();" in text, "点遮罩关不掉"


def test_iframe_navigation_bridge(html: str) -> None:
    """iframe 内五屏翻页：本地触摸/键盘 + 宿主转发键，且不被父级吞掉。"""
    text = flat(html)
    # 触摸不被吞：横向手势交给页面自己判断，纵向拖动链不回父页
    assert "touch-action:pan-y" in text
    assert "overscroll-behavior:contain" in text
    assert "el('stage').addEventListener('touchstart'" in text
    assert "{passive:true}" in text
    assert "el('stage').addEventListener('touchcancel'" in text
    # iframe 里键盘要先拿到焦点
    assert '<main id="stage" tabindex="-1">' in html
    assert "window.focus(); el('stage').focus({ preventScroll: true });" in text
    assert "el('stage').addEventListener('pointerdown',takeFocus,{passive:true});" in text
    # 宿主转发：键 / 跳屏 / 关面板
    for bridge in ("'annual-report-key'", "'annual-report-screen'", "'annual-report-close-save'"):
        assert bridge in html, f"缺宿主→框架的桥：{bridge}"
    assert "if(n>=1 && n<=5)displayCard(n);" in text
    # 面板开着时不许偷偷翻页
    assert "if(!dialog.open && Math.abs(dx)>38" in text


# ───────────────────────── 7. 落盘与兼容 ─────────────────────────
def test_write_to_path(tmp_path: Path, fix: dict) -> None:
    target = render.write(tmp_path / "sub" / "wrapped.html", census=fix["census"],
                          narrative=fix["narrative"], semantic=fix["semantics"],
                          themes=fix["themes"], angles=fix["angles"], lang="zh", theme="dark")
    assert target.exists()
    text = target.read_text(encoding="utf-8")
    assert text == render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                      themes=fix["themes"], angles=fix["angles"],
                                      lang="zh", theme="dark")
    assert payload_of(text)["theme"] == "dark"


def test_write_rejects_unknown_keyword(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        render.write(tmp_path / "x.html", census={}, narrative={}, safe={})


def test_missing_blocks_do_not_crash() -> None:
    """语义 / 主题 / 视角全缺：照样出 5 屏，钩子齐全（缺料就不画，不抛）。"""
    html_text = render.render_html({"tokens": {"total": 1000}, "sessions": {"total": 10}},
                                   {"p1": {"headline": "只有一句标题"}})
    payload = payload_of(html_text)
    assert payload["semantics"] == {} and payload["themes"] == {} and payload["angles"] == {}
    for hook in HOOKS:
        assert f'id="{hook}"' in html_text


def test_two_calls_are_identical(fix: dict) -> None:
    a = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                           themes=fix["themes"], angles=fix["angles"])
    b = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                           themes=fix["themes"], angles=fix["angles"])
    assert a == b


# ---------------------------------------------------------------- 视觉契约（v4.2 收尾补充）
def test_quote_source_rule_survives_only_in_the_portrait_card() -> None:
    """事实兜底句不许装成他的原话：横版海报删掉后，这条口径只剩竖版一条路径。

    数据层给了 `golden_quote_source ∈ {user, fact}`（`fact` = 没有他的原话时用他数据里的一句事实兜底）。
    横版海报（`paintWide` / `#landscape`）已按用户要求整条删除，随之消失的是 `quoteIsFact` /
    `promote` 那套横版写法；竖版的 `givenIsFact` 口径必须还在，且全文只有一处引号模板。
    """
    tpl = TEMPLATE.read_text(encoding="utf-8")
    assert "golden_quote_source" in tpl, "模板没读 golden_quote_source"
    # 横版那套写法不许回流（回流说明有人把横版又抄回来了）
    assert "quoteIsFact" not in tpl and "const promote" not in tpl, "横版引语逻辑没有删干净"
    # 引号节点全文只出现一处：两套重复模板会立刻分叉
    assert tpl.count("txt('“'") == 1, "大引号出现了不止一处（有第二套模板）"


def test_fact_quote_never_takes_the_heros_place() -> None:
    """事实兜底句不占「他的话」的位置：竖版标题位改推第一条洞察（附标语与句号摘掉）。

    这条是产品口径，不是样式细节：`fact` 句只是数据陈述，占着标题位会和下面的数据带重复
    （「最晚一条记录停在 04:35」 vs 数据带的「最晚一次 04:35」），也让读者以为那是他说的话。
    横版海报（原 `promote` / `promoted` 那一半）已按用户要求删除，口径只留竖版这一份。
    """
    tpl = TEMPLATE.read_text(encoding="utf-8")
    # 竖版：算出 givenIsFact → 推第一条洞察 → 摘掉「战果：」这类小标签与句末句号
    assert re.search(r"const\s+givenIsFact\s*=\s*!!given\s*&&\s*text\(page\.golden_quote_source\)\s*===\s*'fact'", tpl)
    assert re.search(r"const\s+leadRaw\s*=\s*givenIsFact\s*\?", tpl)
    assert re.search(r"const\s+lead\s*=\s*leadRaw\.replace\(", tpl), "推进标题位的洞察没有做去标签处理"
    lead_line = tpl.split("const lead = leadRaw.replace(", 1)[1].split("\n", 1)[0]
    assert "[：:]" in lead_line and "[。．.]" in lead_line, f"去标签 / 去句末句号没做全：{lead_line!r}"
    assert re.search(r"let\s+quote\s*=\s*lead\s*\|\|\s*given", tpl), "标题位没有优先用洞察"
    # 横版那套（promote / promoted / rawQuote）跟着海报一起删了
    assert "promote" not in tpl and "rawQuote" not in tpl, "横版引语逻辑没有删干净"


def test_thousand_separator_is_never_split_across_lines() -> None:
    """`$17,472` 不许断成 `$17,` / `472`：新的字素断行把数字内逗号视为词内连接符，整段数字不拆。"""
    tpl = TEMPLATE.read_text(encoding="utf-8")
    assert "function wrapExact" in tpl, "缺少只插换行、不丢字符的统一断行器"
    assert "const isJoin = g => /^[.,'’\\-:]$/.test(g);" in tpl, "数字千分位逗号必须作为词内连接符"
    assert "isJoin(g) && i + 1 < gs.length && isWordChar(gs[i + 1])" in tpl, "逗号只有夹在数字之间才并入整词"
    assert "const wrapped = wrapExact(quote, heroW, size, fontWeight, face, -size * .045);" in tpl, "海报主引语使用统一断行器"


def test_no_toolbar_layout_left_behind() -> None:
    """右上角工具栏整块删掉后，那条为它反推位置的窄方屏 CSS 也不许留。

    原来是「900×900 这类窄方屏里工具栏按卡片顶边反推 top」的一条媒体查询；
    用户要求去掉控制条，工具栏连同 `--tool-h` / `--tool-gap` 两个旋钮一起消失，
    留着就是死规则（真机版面由交付截图验收，不放进单测）。
    """
    tpl = TEMPLATE.read_text(encoding="utf-8")
    assert "#tools" not in tpl, "工具栏 CSS 没删干净"
    assert "--tool-h" not in tpl and "--tool-gap" not in tpl, "--tool-h / --tool-gap 这两个死旋钮还在"
    # 底部动作栏的位置规则要留着（它才是现在唯一那条控制条）
    assert re.search(r"#actions\{position:fixed;bottom:max\(", tpl), "#actions 的定位规则被误删"
